from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import logging
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid

from sharp_lab.downloads import ProgressCallback, download_to_path
from sharp_lab.sharp.ply import decimate_ply, export_splat, transform_ply

LOGGER = logging.getLogger(__name__)
DEFAULT_MODEL_FILENAME = "sharp_2572gikvuh.pt"
DEFAULT_MODEL_URL = "https://ml-site.cdn-apple.com/models/sharp/sharp_2572gikvuh.pt"
WINDOWS_REPLACE_RETRIES = 10
WINDOWS_REPLACE_DELAY_SECONDS = 0.35


@dataclass
class SharpRunRecord:
    run_id: str
    input_path: str
    output_dir: str
    ply_files: list[str]
    device: str
    command: list[str]
    return_code: int
    status: str
    created_at: str
    duration_seconds: float
    log_path: str
    error: str | None = None
    stage: str = "completed"
    progress: float | None = 100.0
    started_at: str | None = None
    completed_at: str | None = None
    export_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class SharpDecimationRecord:
    run_id: str
    source_file: str
    output_file: str
    ratio: float
    original_vertices: int
    decimated_vertices: int
    output_path: str
    strategy: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class SharpTransformRecord:
    run_id: str
    source_file: str
    output_file: str
    rotation_degrees: tuple[float, float, float]
    vertices: int
    output_path: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class SharpExportRecord:
    run_id: str
    source_file: str
    output_file: str
    format: str
    gaussians: int
    output_path: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass
class _ActiveRun:
    cancel_event: threading.Event = field(default_factory=threading.Event)
    process: subprocess.Popen | None = None
    thread: threading.Thread | None = None


class SharpIntegrationService:
    """Boundary for local Apple SHARP execution and run tracking."""

    def __init__(
        self,
        runs_dir: Path | None = None,
        executable: Path | None = None,
        checkpoint: Path | None = None,
        default_device: str = "auto",
    ) -> None:
        self.runs_dir = runs_dir
        self.executable = executable
        self.checkpoint = checkpoint
        self.default_device = default_device
        self._active_runs: dict[str, _ActiveRun] = {}
        self._active_lock = threading.RLock()
        self._run_slot = threading.Semaphore(1)
        self._recover_interrupted_runs()

    def _recover_interrupted_runs(self) -> None:
        """Close manifests left active by a previous process without discarding their logs."""
        if self.runs_dir is None or not self.runs_dir.exists():
            return

        for manifest_path in self.runs_dir.glob("*/run.json"):
            try:
                payload = json.loads(manifest_path.read_text(encoding="utf-8"))
                record = SharpRunRecord(**payload)
            except (OSError, json.JSONDecodeError, TypeError):
                continue
            if record.status not in {"queued", "running"}:
                continue
            record.status = "interrupted"
            record.stage = "interrupted"
            record.progress = None
            record.return_code = -1
            record.error = "The previous Sharp Lab session ended before this run completed."
            record.completed_at = datetime.now(timezone.utc).isoformat()
            self._write_manifest(manifest_path.parent, record)

    def plan_submission(self, bundle_dir: Path) -> dict[str, object]:
        assets_dir = bundle_dir / "assets"
        asset_count = len([path for path in assets_dir.iterdir()]) if assets_dir.exists() else 0
        return {
            "status": "planned",
            "bundle_dir": str(bundle_dir),
            "asset_count": asset_count,
            "next_steps": [
                "Validate export metadata",
                "Attach SHARP-specific annotations",
                "Implement authenticated upload workflow",
            ],
        }

    def installation_status(self) -> dict[str, object]:
        executable_path = self._resolve_executable_path()
        executable_exists = bool(executable_path and executable_path.exists())
        checkpoint_exists = bool(self.checkpoint and self.checkpoint.exists())
        preferred_checkpoint = self.preferred_checkpoint_path()
        can_download_checkpoint = executable_exists and preferred_checkpoint is not None
        model_cache_dir = self.preferred_model_cache_dir()
        checkpoint_mode = "bundled"
        checkpoint_hint = "The bundled SHARP checkpoint is ready."
        runtime_ready = executable_exists
        predict_ready = executable_exists and (checkpoint_exists or self.checkpoint is None)

        if not executable_exists:
            checkpoint_mode = "runtime-missing"
            checkpoint_hint = "Add the SHARP runtime before this app can run predictions."
        elif checkpoint_exists:
            checkpoint_mode = "bundled"
            checkpoint_hint = "The SHARP checkpoint is bundled locally."
        elif self.checkpoint is not None and can_download_checkpoint:
            checkpoint_mode = "download-required"
            checkpoint_hint = "Download the Apple SHARP model into the configured checkpoint path before predicting."
        elif can_download_checkpoint:
            checkpoint_mode = "download-available"
            checkpoint_hint = (
                "Download the Apple SHARP model now, or let the SHARP CLI download it automatically on the first run."
            )
        elif self.checkpoint is None:
            checkpoint_mode = "auto-download"
            checkpoint_hint = (
                "The SHARP CLI will download the model checkpoint automatically on the first prediction run."
            )
        else:
            checkpoint_mode = "configured-missing"
            checkpoint_hint = "The configured checkpoint path does not exist."

        return {
            "executable": str(executable_path) if executable_path else None,
            "checkpoint": str(self.checkpoint) if self.checkpoint else None,
            "preferred_checkpoint": str(preferred_checkpoint) if preferred_checkpoint else None,
            "executable_exists": executable_exists,
            "checkpoint_exists": checkpoint_exists,
            "runtime_ready": runtime_ready,
            "predict_ready": predict_ready,
            "checkpoint_mode": checkpoint_mode,
            "checkpoint_hint": checkpoint_hint,
            "model_cache_dir": str(model_cache_dir),
            "can_download_checkpoint": can_download_checkpoint,
            "default_model_url": DEFAULT_MODEL_URL,
            "default_device": self.default_device,
        }

    def preferred_checkpoint_path(self) -> Path | None:
        if self.checkpoint is not None:
            return self.checkpoint.resolve()
        executable_path = self._resolve_executable_path()
        if executable_path is None:
            return None
        return (executable_path.resolve().parent / "models" / DEFAULT_MODEL_FILENAME).resolve()

    def preferred_model_cache_dir(self) -> Path:
        executable_path = self._resolve_executable_path()
        if executable_path is None:
            return (Path.home() / ".cache" / "torch" / "hub" / "checkpoints").resolve()
        return (executable_path.resolve().parent / ".cache" / "torch" / "hub" / "checkpoints").resolve()

    def download_default_checkpoint(
        self,
        url: str = DEFAULT_MODEL_URL,
        progress_callback: ProgressCallback | None = None,
        expected_sha256: str | None = None,
    ) -> Path:
        executable_path = self._resolve_executable_path()
        if executable_path is None or not executable_path.exists():
            raise RuntimeError("The SHARP runtime is not installed on this machine yet.")

        target_path = self.preferred_checkpoint_path()
        if target_path is None:
            raise RuntimeError("Could not determine where to save the SHARP checkpoint.")

        target_path.parent.mkdir(parents=True, exist_ok=True)
        file_descriptor, temp_name = tempfile.mkstemp(dir=target_path.parent)
        temp_path = Path(temp_name)
        try:
            os.close(file_descriptor)
            download_to_path(
                url,
                temp_path,
                progress_callback=progress_callback,
                expected_sha256=expected_sha256,
            )
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise

        self._replace_checkpoint_file(temp_path, target_path)
        self.checkpoint = target_path.resolve()
        LOGGER.info("Downloaded SHARP checkpoint to %s", self.checkpoint)
        return self.checkpoint

    def _replace_checkpoint_file(self, source_path: Path, target_path: Path) -> None:
        attempts = WINDOWS_REPLACE_RETRIES if os.name == "nt" else 1
        last_error: OSError | None = None

        for attempt in range(attempts):
            try:
                os.replace(source_path, target_path)
                return
            except OSError as exc:
                last_error = exc
                if os.name != "nt":
                    break
                if attempt == attempts - 1:
                    break
                time.sleep(WINDOWS_REPLACE_DELAY_SECONDS)

        source_path.unlink(missing_ok=True)
        if last_error is not None:
            raise RuntimeError(
                f"Could not save the Apple SHARP model to {target_path}: {last_error}"
            ) from last_error
        raise RuntimeError(f"Could not save the Apple SHARP model to {target_path}.")

    def predict(self, input_path: Path, device: str | None = None) -> SharpRunRecord:
        record = self._prepare_run(input_path, device=device)
        active = self._register_active_run(record.run_id)
        completed = self._execute_prepared_run(record, active)
        if completed.status != "completed":
            raise RuntimeError(completed.error or "SHARP prediction failed.")
        return completed

    def start_predict(self, input_path: Path, device: str | None = None) -> SharpRunRecord:
        record = self._prepare_run(input_path, device=device)
        active = self._register_active_run(record.run_id)
        thread = threading.Thread(
            target=self._execute_prepared_run,
            args=(record, active),
            name=f"sharp-lab-{record.run_id}",
            daemon=True,
        )
        active.thread = thread
        thread.start()
        return record

    def cancel_run(self, run_id: str) -> SharpRunRecord:
        with self._active_lock:
            active = self._active_runs.get(run_id)
            if active is None:
                run = self.get_run(run_id)
                if run.status in {"completed", "failed", "cancelled", "interrupted"}:
                    return run
                raise RuntimeError(f"Run {run_id} is not active in this Sharp Lab session.")
            active.cancel_event.set()
            process = active.process

        if process is not None and process.poll() is None:
            try:
                if os.name == "nt":
                    process.terminate()
                else:
                    os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        return self.get_run(run_id)

    def read_run_log(self, run_id: str, offset: int = 0, limit: int = 65536) -> dict[str, object]:
        run = self.get_run(run_id)
        log_path = Path(run.log_path)
        if not log_path.exists():
            return {"offset": 0, "next_offset": 0, "text": "", "complete": run.status not in {"queued", "running"}}

        file_size = log_path.stat().st_size
        safe_offset = max(0, min(int(offset), file_size))
        safe_limit = max(1, min(int(limit), 262144))
        with log_path.open("rb") as handle:
            handle.seek(safe_offset)
            payload = handle.read(safe_limit)
        return {
            "offset": safe_offset,
            "next_offset": safe_offset + len(payload),
            "text": payload.decode("utf-8", errors="replace"),
            "complete": run.status not in {"queued", "running"},
        }

    def _prepare_run(self, input_path: Path, device: str | None) -> SharpRunRecord:
        executable_path = self._resolve_executable_path()
        if self.runs_dir is None or executable_path is None:
            raise RuntimeError("SHARP service is not configured for local runs.")
        if not input_path.exists():
            raise FileNotFoundError(f"Input path does not exist: {input_path}")
        if not executable_path.exists():
            raise FileNotFoundError(f"SHARP executable not found: {executable_path}")
        if self.checkpoint is not None and not self.checkpoint.exists():
            raise FileNotFoundError(f"SHARP checkpoint not found: {self.checkpoint}")

        run_id = self._create_run_id(input_path)
        run_dir = self.runs_dir / run_id
        output_dir = run_dir / "output"
        log_path = run_dir / "sharp.log"
        run_dir.mkdir(parents=True, exist_ok=False)
        output_dir.mkdir(parents=True, exist_ok=True)
        log_path.touch()

        chosen_device = (device or self.default_device or "auto").strip().lower()
        if chosen_device not in {"auto", "default", "cpu", "mps", "cuda"}:
            raise ValueError(f"Unsupported SHARP device: {chosen_device}")
        sharp_device = "default" if chosen_device in {"auto", "default"} else chosen_device
        command = [
            str(executable_path),
            "predict",
            "-i",
            str(input_path),
            "-o",
            str(output_dir),
            "--device",
            sharp_device,
        ]
        if self.checkpoint is not None:
            command.extend(["-c", str(self.checkpoint)])

        created_at = datetime.now(timezone.utc).isoformat()
        record = SharpRunRecord(
            run_id=run_id,
            input_path=str(input_path.resolve()),
            output_dir=str(output_dir.resolve()),
            ply_files=[],
            device="auto" if chosen_device in {"auto", "default"} else chosen_device,
            command=command,
            return_code=-1,
            status="queued",
            created_at=created_at,
            duration_seconds=0.0,
            log_path=str(log_path.resolve()),
            error=None,
            stage="queued",
            progress=0.0,
        )
        self._write_manifest(run_dir, record)
        return record

    def _register_active_run(self, run_id: str) -> _ActiveRun:
        active = _ActiveRun()
        with self._active_lock:
            self._active_runs[run_id] = active
        return active

    def _execute_prepared_run(self, record: SharpRunRecord, active: _ActiveRun) -> SharpRunRecord:
        run_dir = Path(record.log_path).parent
        output_dir = Path(record.output_dir)
        started = 0.0
        acquired_slot = False
        output_lines: list[str] = []

        try:
            self._run_slot.acquire()
            acquired_slot = True
            if active.cancel_event.is_set():
                return self._finish_cancelled(record, run_dir, started)

            started_at = datetime.now(timezone.utc)
            started = time.perf_counter()
            record.status = "running"
            record.stage = "launching"
            record.progress = None
            record.started_at = started_at.isoformat()
            self._write_manifest(run_dir, record)

            LOGGER.info("Running SHARP command: %s", " ".join(record.command))
            with Path(record.log_path).open("a", encoding="utf-8", buffering=1) as log_handle:
                process = subprocess.Popen(
                    record.command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    start_new_session=os.name != "nt",
                    creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0,
                )
                with self._active_lock:
                    active.process = process

                if process.stdout is not None:
                    for line in process.stdout:
                        log_handle.write(line)
                        output_lines.append(line.rstrip())
                        inferred_stage = self._infer_stage(line)
                        if inferred_stage and inferred_stage != record.stage:
                            record.stage = inferred_stage
                            self._write_manifest(run_dir, record)
                    process.stdout.close()

                return_code = process.wait()

            if active.cancel_event.is_set():
                return self._finish_cancelled(record, run_dir, started, return_code=return_code)

            record.return_code = return_code
            record.duration_seconds = round(time.perf_counter() - started, 3)
            record.ply_files = sorted(path.name for path in output_dir.glob("*.ply"))
            record.completed_at = datetime.now(timezone.utc).isoformat()
            if return_code == 0 and record.ply_files:
                record.status = "completed"
                record.stage = "completed"
                record.progress = 100.0
                record.error = None
            else:
                record.status = "failed"
                record.stage = "failed"
                record.progress = None
                record.error = self._extract_error(return_code, output_lines, record.ply_files)
            self._write_manifest(run_dir, record)
            return record
        except Exception as exc:
            record.return_code = record.return_code if record.return_code >= 0 else -1
            record.duration_seconds = round(time.perf_counter() - started, 3) if started else 0.0
            record.status = "cancelled" if active.cancel_event.is_set() else "failed"
            record.stage = record.status
            record.progress = None
            record.error = "Run cancelled by the user." if active.cancel_event.is_set() else str(exc)
            record.completed_at = datetime.now(timezone.utc).isoformat()
            self._write_manifest(run_dir, record)
            return record
        finally:
            if acquired_slot:
                self._run_slot.release()
            with self._active_lock:
                self._active_runs.pop(record.run_id, None)

    def _finish_cancelled(
        self,
        record: SharpRunRecord,
        run_dir: Path,
        started: float,
        return_code: int = -1,
    ) -> SharpRunRecord:
        record.return_code = return_code
        record.duration_seconds = round(time.perf_counter() - started, 3) if started else 0.0
        record.status = "cancelled"
        record.stage = "cancelled"
        record.progress = None
        record.error = "Run cancelled by the user."
        record.completed_at = datetime.now(timezone.utc).isoformat()
        self._write_manifest(run_dir, record)
        return record

    def _infer_stage(self, line: str) -> str | None:
        normalized = line.lower()
        if "download" in normalized:
            return "downloading-model"
        if "load" in normalized and ("model" in normalized or "checkpoint" in normalized):
            return "loading-model"
        if "predict" in normalized or "inference" in normalized or "processing" in normalized:
            return "predicting"
        if "writ" in normalized or "sav" in normalized or ".ply" in normalized:
            return "writing-output"
        return None

    def _resolve_executable_path(self) -> Path | None:
        if self.executable is None:
            return None
        if self.executable.exists():
            self.executable = self.executable.resolve()
            return self.executable

        parent = self.executable.parent
        if os.name == "nt":
            candidate_names = ("run-sharp.exe", "run-sharp.bat", "run-sharp.cmd")
        else:
            candidate_names = ("run-sharp",)

        for candidate_name in candidate_names:
            candidate = parent / candidate_name
            if candidate.exists():
                self.executable = candidate.resolve()
                return self.executable
        return self.executable

    def list_runs(self) -> list[SharpRunRecord]:
        if self.runs_dir is None or not self.runs_dir.exists():
            return []

        records: list[SharpRunRecord] = []
        for manifest_path in sorted(self.runs_dir.glob("*/run.json"), reverse=True):
            try:
                payload = json.loads(manifest_path.read_text(encoding="utf-8"))
                records.append(SharpRunRecord(**payload))
            except (OSError, json.JSONDecodeError, TypeError) as exc:
                LOGGER.warning("Skipping unreadable run manifest %s: %s", manifest_path, exc)
        return records

    def get_run(self, run_id: str) -> SharpRunRecord:
        if self.runs_dir is None:
            raise RuntimeError("SHARP runs directory is not configured.")

        manifest_path = self.runs_dir / run_id / "run.json"
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise FileNotFoundError(f"Run manifest not found for {run_id}.") from exc
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Run manifest is unreadable for {run_id}.") from exc
        return SharpRunRecord(**payload)

    def artifact_path(self, run_id: str, filename: str) -> Path:
        if self.runs_dir is None:
            raise RuntimeError("SHARP runs directory is not configured.")
        candidate = (self.runs_dir / run_id / "output" / filename).resolve()
        output_root = (self.runs_dir / run_id / "output").resolve()
        if output_root not in candidate.parents:
            raise FileNotFoundError("Artifact path escapes the run directory.")
        if not candidate.exists() or not candidate.is_file():
            raise FileNotFoundError(f"Artifact not found: {filename}")
        return candidate

    def decimate_run(
        self,
        run_id: str,
        filename: str,
        ratio: float,
        strategy: str = "importance",
    ) -> tuple[SharpRunRecord, SharpDecimationRecord]:
        run = self.get_run(run_id)
        if filename not in run.ply_files:
            raise FileNotFoundError(f"Run {run_id} does not contain {filename}.")

        source_path = self.artifact_path(run_id, filename)
        ratio_percent = round(ratio * 100, 2)
        ratio_slug = str(int(ratio_percent)) if ratio_percent.is_integer() else str(ratio_percent).replace(".", "-")
        output_name = f"{source_path.stem}-decimated-{ratio_slug}{source_path.suffix}"
        output_path = source_path.with_name(output_name)
        decimated = decimate_ply(source_path, output_path, ratio, strategy=strategy)

        if output_name not in run.ply_files:
            run.ply_files.append(output_name)
            self._write_manifest(self.runs_dir / run_id, run)

        decimation = SharpDecimationRecord(
            run_id=run_id,
            source_file=filename,
            output_file=output_name,
            ratio=ratio,
            original_vertices=decimated.original_vertices,
            decimated_vertices=decimated.decimated_vertices,
            output_path=str(output_path.resolve()),
            strategy=decimated.strategy,
        )
        refreshed_run = self.get_run(run_id)
        return refreshed_run, decimation

    def transform_run(
        self,
        run_id: str,
        filename: str,
        rotation_degrees: tuple[float, float, float],
    ) -> tuple[SharpRunRecord, SharpTransformRecord]:
        run = self.get_run(run_id)
        if filename not in run.ply_files:
            raise FileNotFoundError(f"Run {run_id} does not contain {filename}.")
        if any(not math.isfinite(value) for value in rotation_degrees):
            raise ValueError("Rotation values must be finite numbers.")

        source_path = self.artifact_path(run_id, filename)
        rotation_slug = "-".join(str(round(value, 3)).replace(".", "p").replace("-", "m") for value in rotation_degrees)
        output_name = f"{source_path.stem}-oriented-{rotation_slug}{source_path.suffix}"
        output_path = source_path.with_name(output_name)
        transformed = transform_ply(source_path, output_path, rotation_degrees)

        if output_name not in run.ply_files:
            run.ply_files.append(output_name)
            self._write_manifest(self.runs_dir / run_id, run)

        transform = SharpTransformRecord(
            run_id=run_id,
            source_file=filename,
            output_file=output_name,
            rotation_degrees=rotation_degrees,
            vertices=transformed.vertices,
            output_path=str(output_path.resolve()),
        )
        return self.get_run(run_id), transform

    def export_run(
        self,
        run_id: str,
        filename: str,
        output_format: str,
    ) -> tuple[SharpRunRecord, SharpExportRecord]:
        run = self.get_run(run_id)
        if filename not in run.ply_files:
            raise FileNotFoundError(f"Run {run_id} does not contain {filename}.")
        normalized_format = output_format.lower().lstrip(".")
        if normalized_format != "splat":
            raise ValueError("Supported export formats: splat.")

        source_path = self.artifact_path(run_id, filename)
        output_name = f"{source_path.stem}.splat"
        output_path = source_path.with_name(output_name)
        exported = export_splat(source_path, output_path)
        if output_name not in run.export_files:
            run.export_files.append(output_name)
            self._write_manifest(self.runs_dir / run_id, run)

        export_record = SharpExportRecord(
            run_id=run_id,
            source_file=filename,
            output_file=output_name,
            format="splat",
            gaussians=exported.gaussians,
            output_path=str(output_path.resolve()),
        )
        return self.get_run(run_id), export_record

    def _create_run_id(self, input_path: Path) -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        slug = input_path.stem if input_path.is_file() else input_path.name
        safe_slug = "".join(character.lower() if character.isalnum() else "-" for character in slug).strip("-")
        safe_slug = safe_slug or "sharp-run"
        return f"{stamp}-{safe_slug}-{uuid.uuid4().hex[:6]}"

    def _write_manifest(self, run_dir: Path, record: SharpRunRecord) -> None:
        manifest_path = run_dir / "run.json"
        temporary_path = run_dir / "run.json.tmp"
        temporary_path.write_text(json.dumps(record.to_dict(), indent=2), encoding="utf-8")
        temporary_path.replace(manifest_path)

    def _extract_error(self, return_code: int, output_lines: list[str], ply_files: list[str]) -> str:
        if return_code != 0:
            output = "\n".join(line for line in output_lines[-8:] if line).strip()
            return output or f"SHARP exited with code {return_code}."
        if not ply_files:
            return "SHARP completed without producing any .ply output files."
        return "Unknown SHARP execution failure."
