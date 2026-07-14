from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Callable, Optional
from urllib.parse import unquote, urlparse
import zipfile

from sharp_lab.downloads import ProgressCallback, download_to_path
from sharp_lab.sharp.integration import DEFAULT_MODEL_URL

RELEASE_MANIFEST_FILE = "sharp_lab.release.json"
DEFAULT_NUGET_URL = "https://aka.ms/nugetclidl"
DEFAULT_PYTHON_PACKAGE = "python"
DEFAULT_PYTHON_VERSION = "3.11.9"
DEFAULT_SHARP_REPO_URL = "https://github.com/apple/ml-sharp.git"
DEFAULT_SHARP_REPO_REF = "1eaa046834b81852261262b41b0919f5c1efdd2e"
DEFAULT_SHARP_SOURCE_URL = f"https://github.com/apple/ml-sharp/archive/{DEFAULT_SHARP_REPO_REF}.zip"
DEFAULT_RELEASE_REPOSITORY = "andreakorkeamaki/sharp_lab"
DEFAULT_RELEASE_VERSION = "v0.2.0"
DEFAULT_PYTORCH_CUDA_INDEX_URL = "https://download.pytorch.org/whl/cu128"
CUDA_RUNTIME_MARKER = "cuda-runtime.json"


StatusCallback = Callable[[str, Optional[float], Optional[str]], None]


@dataclass(frozen=True)
class ReleaseManifest:
    build_flavor: str = "full"
    runtime_install_mode: str = "archive"
    runtime_archive_url: str | None = None
    runtime_archive_sha256: str | None = None
    python_nuget_url: str | None = None
    python_package: str = DEFAULT_PYTHON_PACKAGE
    python_version: str = DEFAULT_PYTHON_VERSION
    sharp_source_url: str = DEFAULT_SHARP_SOURCE_URL
    sharp_source_sha256: str | None = None
    sharp_repo_url: str = DEFAULT_SHARP_REPO_URL
    sharp_repo_ref: str = DEFAULT_SHARP_REPO_REF
    model_url: str = DEFAULT_MODEL_URL
    model_sha256: str | None = None
    blender_addon_url: str | None = None
    blender_addon_sha256: str | None = None
    release_repository: str = DEFAULT_RELEASE_REPOSITORY
    release_version: str = DEFAULT_RELEASE_VERSION
    studio_path: str = "/studio"
    setup_path: str = "/setup"

    @classmethod
    def load(cls, base_dir: Path) -> "ReleaseManifest":
        manifest_path = base_dir / RELEASE_MANIFEST_FILE
        if not manifest_path.exists():
            bundled_manifest = _bundled_release_manifest_path()
            if bundled_manifest is not None:
                manifest_path = bundled_manifest
        if not manifest_path.exists():
            return cls()

        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        return cls(
            build_flavor=str(payload.get("build_flavor", "full")).lower(),
            runtime_install_mode=str(payload.get("runtime_install_mode", "archive")).lower(),
            runtime_archive_url=payload.get("runtime_archive_url"),
            runtime_archive_sha256=payload.get("runtime_archive_sha256"),
            python_nuget_url=payload.get("python_nuget_url"),
            python_package=str(payload.get("python_package", DEFAULT_PYTHON_PACKAGE)),
            python_version=str(payload.get("python_version", DEFAULT_PYTHON_VERSION)),
            sharp_source_url=str(payload.get("sharp_source_url", DEFAULT_SHARP_SOURCE_URL)),
            sharp_source_sha256=payload.get("sharp_source_sha256"),
            sharp_repo_url=str(payload.get("sharp_repo_url", DEFAULT_SHARP_REPO_URL)),
            sharp_repo_ref=str(payload.get("sharp_repo_ref", DEFAULT_SHARP_REPO_REF)),
            model_url=str(payload.get("model_url", DEFAULT_MODEL_URL)),
            model_sha256=payload.get("model_sha256"),
            blender_addon_url=payload.get("blender_addon_url"),
            blender_addon_sha256=payload.get("blender_addon_sha256"),
            release_repository=str(payload.get("release_repository", DEFAULT_RELEASE_REPOSITORY)),
            release_version=str(payload.get("release_version", DEFAULT_RELEASE_VERSION)),
            studio_path=str(payload.get("studio_path", "/studio")),
            setup_path=str(payload.get("setup_path", "/setup")),
        )

    @property
    def is_lite(self) -> bool:
        return self.build_flavor == "lite"

    @property
    def landing_path(self) -> str:
        return self.setup_path if self.is_lite else self.studio_path

    @property
    def can_install_runtime(self) -> bool:
        if self.runtime_install_mode == "windows-local":
            return os.name == "nt"
        if self.runtime_install_mode == "archive":
            return bool(self.runtime_archive_url)
        return False

    @property
    def blender_addon_download_url(self) -> str | None:
        if self.blender_addon_url:
            return self.blender_addon_url

        platform_slug = _platform_slug()
        if platform_slug not in {"macos", "windows"}:
            return None

        filename = f"sharp-lab-blender-addon-{platform_slug}-{self.release_version}.zip"
        return f"https://github.com/{self.release_repository}/releases/download/{self.release_version}/{filename}"

    @property
    def can_download_blender_addon(self) -> bool:
        return bool(self.blender_addon_download_url)

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["landing_path"] = self.landing_path
        payload["can_install_runtime"] = self.can_install_runtime
        payload["can_download_runtime"] = self.can_install_runtime
        payload["blender_addon_download_url"] = self.blender_addon_download_url
        payload["can_download_blender_addon"] = self.can_download_blender_addon
        return payload


class BlenderAddonDownloadService:
    def __init__(self, root_dir: Path) -> None:
        self.root_dir = root_dir.resolve()
        self.addon_dir = self.root_dir / "blender_addon"

    def status(self, manifest: ReleaseManifest) -> dict[str, object]:
        url = manifest.blender_addon_download_url
        expected_path = self.expected_path(manifest) if url else None
        return {
            "available": bool(url),
            "downloaded": bool(expected_path and expected_path.exists()),
            "url": url,
            "path": str(expected_path) if expected_path else None,
            "folder": str(self.addon_dir),
        }

    def expected_path(self, manifest: ReleaseManifest) -> Path | None:
        url = manifest.blender_addon_download_url
        if not url:
            return None
        return self.addon_dir / _filename_from_url(url, fallback=f"sharp-lab-blender-addon-{_platform_slug()}.zip")

    def download_from_manifest(
        self,
        manifest: ReleaseManifest,
        progress_callback: ProgressCallback | None = None,
    ) -> Path:
        url = manifest.blender_addon_download_url
        if not url:
            raise RuntimeError("This build does not declare a Blender add-on download URL.")

        self.addon_dir.mkdir(parents=True, exist_ok=True)
        destination = self.expected_path(manifest)
        if destination is None:
            raise RuntimeError("Could not resolve a Blender add-on download path.")

        partial = destination.with_suffix(destination.suffix + ".download")
        partial.unlink(missing_ok=True)
        download_to_path(
            url,
            partial,
            progress_callback=progress_callback,
            expected_sha256=manifest.blender_addon_sha256,
        )
        partial.replace(destination)
        return destination.resolve()


class CudaRuntimeService:
    def __init__(self, root_dir: Path) -> None:
        self.root_dir = root_dir.resolve()
        self.runtime_dir = self.root_dir / "runtime"

    def status(self) -> dict[str, object]:
        python_exe = self._python_executable()
        marker_path = self.runtime_dir / CUDA_RUNTIME_MARKER
        marker = _load_json_file(marker_path) if marker_path.exists() else None
        build_info = _load_json_file(self.runtime_dir / "build-info.json") or {}
        torch_index_url = str(build_info.get("torch_index_url") or "")
        standalone_cuda = (
            os.name == "nt"
            and (self.runtime_dir / "sharp-runtime" / "sharp-runtime.exe").exists()
            and "/cu" in torch_index_url
        )
        return {
            "available": os.name == "nt" and python_exe is not None,
            "enabled": bool(marker and marker.get("torch_cuda")) or standalone_cuda,
            "preconfigured": standalone_cuda,
            "runtime_path": str(self.runtime_dir),
            "python": str(python_exe) if python_exe else None,
            "marker": str(marker_path),
            "torch_version": marker.get("torch_version") if marker else None,
            "torch_cuda": marker.get("torch_cuda") if marker else None,
            "index_url": torch_index_url or DEFAULT_PYTORCH_CUDA_INDEX_URL,
        }

    def enable_cuda(
        self,
        *,
        index_url: str = DEFAULT_PYTORCH_CUDA_INDEX_URL,
        status_callback: StatusCallback | None = None,
    ) -> Path:
        if os.name != "nt":
            raise RuntimeError("CUDA runtime enablement is only available on Windows.")

        python_exe = self._python_executable()
        if python_exe is None:
            raise RuntimeError("Install the Windows SHARP runtime before enabling NVIDIA CUDA.")

        runner = RuntimeInstallService(self.root_dir)
        runner._status(
            status_callback,
            "Installing NVIDIA CUDA PyTorch wheels.",
            10,
            "This can download several GB from download.pytorch.org.",
        )
        runner._run(
            [
                str(python_exe),
                "-m",
                "pip",
                "install",
                "--upgrade",
                "--force-reinstall",
                "torch",
                "torchvision",
                "torchaudio",
                "--index-url",
                index_url,
            ],
            cwd=self.runtime_dir,
            status_callback=status_callback,
            progress_percent=40,
            status_message="Installing NVIDIA CUDA PyTorch wheels.",
            stream_output=True,
            output_parser=_parse_install_output_line,
        )

        runner._status(status_callback, "Validating CUDA-enabled PyTorch.", 92)
        process = subprocess.run(
            [
                str(python_exe),
                "-c",
                (
                    "import json, torch; "
                    "print(json.dumps({'torch_version': torch.__version__, 'torch_cuda': torch.version.cuda}))"
                ),
            ],
            cwd=self.runtime_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        if process.returncode != 0:
            output = process.stderr.strip() or process.stdout.strip() or "Could not import PyTorch after CUDA install."
            raise RuntimeError(output)

        output_lines = [line.strip() for line in process.stdout.splitlines() if line.strip()]
        if not output_lines:
            raise RuntimeError("Could not read CUDA validation output from PyTorch.")
        payload = json.loads(output_lines[-1])
        if not payload.get("torch_cuda"):
            raise RuntimeError("PyTorch installed successfully, but it is still not a CUDA build.")

        marker_path = self.runtime_dir / CUDA_RUNTIME_MARKER
        marker_payload = {
            "torch_version": payload["torch_version"],
            "torch_cuda": payload["torch_cuda"],
            "index_url": index_url,
        }
        marker_path.write_text(json.dumps(marker_payload, indent=2), encoding="utf-8")
        runner._status(status_callback, "NVIDIA CUDA runtime enabled.", 100)
        return self.runtime_dir.resolve()

    def _python_executable(self) -> Path | None:
        candidates = [
            self.runtime_dir / "python" / "tools" / "python.exe",
            self.runtime_dir / ".venv" / "Scripts" / "python.exe",
        ]
        for candidate in candidates:
            if candidate.exists():
                return candidate.resolve()
        return None


class RuntimeInstallService:
    def __init__(self, root_dir: Path) -> None:
        self.root_dir = root_dir.resolve()

    def install_from_manifest(
        self,
        manifest: ReleaseManifest,
        progress_callback: ProgressCallback | None = None,
        status_callback: StatusCallback | None = None,
    ) -> Path:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        install_mode = manifest.runtime_install_mode
        if install_mode == "windows-local":
            if os.name != "nt":
                raise RuntimeError("Windows local bootstrap is only available on Windows.")
            return self._install_windows_local(
                manifest,
                progress_callback=progress_callback,
                status_callback=status_callback,
            )
        if install_mode == "archive":
            runtime_archive_url = manifest.runtime_archive_url
            if not runtime_archive_url:
                raise RuntimeError("This build does not declare a runtime download URL.")
            return self.install_from_url(
                runtime_archive_url,
                progress_callback=progress_callback,
                expected_sha256=manifest.runtime_archive_sha256,
            )
        raise RuntimeError(f"Unsupported runtime install mode: {install_mode}")

    def install_from_url(
        self,
        url: str,
        progress_callback: ProgressCallback | None = None,
        expected_sha256: str | None = None,
    ) -> Path:
        runtime_dir = self.root_dir / "runtime"
        staging_dir = self.root_dir / "runtime.installing"
        self.root_dir.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(dir=self.root_dir) as temp_dir_name:
            temp_dir = Path(temp_dir_name)
            archive_path = temp_dir / "runtime.zip"
            extract_dir = temp_dir / "extract"
            extract_dir.mkdir(parents=True, exist_ok=True)

            download_to_path(
                url,
                archive_path,
                progress_callback=progress_callback,
                expected_sha256=expected_sha256,
            )

            with zipfile.ZipFile(archive_path) as archive:
                _safe_extract_zip(archive, extract_dir)

            runtime_source = _find_runtime_dir(extract_dir)

            if staging_dir.exists():
                shutil.rmtree(staging_dir)
            shutil.copytree(runtime_source, staging_dir)
            if runtime_dir.exists():
                shutil.rmtree(runtime_dir)
            staging_dir.replace(runtime_dir)

        return runtime_dir.resolve()

    def _install_windows_local(
        self,
        manifest: ReleaseManifest,
        *,
        progress_callback: ProgressCallback | None = None,
        status_callback: StatusCallback | None = None,
    ) -> Path:
        runtime_dir = self.root_dir / "runtime"
        staging_dir = self.root_dir / "runtime.installing"
        if staging_dir.exists():
            shutil.rmtree(staging_dir)
        staging_dir.mkdir(parents=True, exist_ok=True)

        try:
            with tempfile.TemporaryDirectory(dir=self.root_dir) as temp_dir_name:
                temp_dir = Path(temp_dir_name)

                self._status(status_callback, "Downloading Python bootstrap tool.", 5)
                nuget_path = temp_dir / "nuget.exe"
                download_to_path(
                    manifest.python_nuget_url or DEFAULT_NUGET_URL,
                    nuget_path,
                    progress_callback=progress_callback,
                )

                self._status(status_callback, "Installing local Python runtime.", 20)
                python_root = temp_dir / "python"
                self._run(
                    [
                        str(nuget_path),
                        "install",
                        manifest.python_package,
                        "-Version",
                        manifest.python_version,
                        "-ExcludeVersion",
                        "-OutputDirectory",
                        str(python_root),
                    ],
                    cwd=temp_dir,
                    status_callback=status_callback,
                    progress_percent=20,
                    status_message="Installing local Python runtime.",
                )

                python_exe = python_root / manifest.python_package / "tools" / "python.exe"
                if not python_exe.exists():
                    raise RuntimeError(f"Python bootstrap did not produce {python_exe}.")

                self._status(status_callback, "Ensuring pip is available.", 35)
                self._run(
                    [str(python_exe), "-m", "ensurepip", "--upgrade"],
                    cwd=temp_dir,
                    allow_failure=True,
                    status_callback=status_callback,
                    progress_percent=35,
                    status_message="Ensuring pip is available.",
                )
                self._run(
                    [str(python_exe), "-m", "pip", "install", "--upgrade", "pip"],
                    cwd=temp_dir,
                    status_callback=status_callback,
                    progress_percent=35,
                    status_message="Ensuring pip is available.",
                    stream_output=True,
                    output_parser=_parse_install_output_line,
                )

                self._status(status_callback, "Downloading pinned Apple SHARP source.", 45)
                source_archive = temp_dir / "ml-sharp.zip"
                download_to_path(
                    manifest.sharp_source_url,
                    source_archive,
                    progress_callback=progress_callback,
                    expected_sha256=manifest.sharp_source_sha256,
                )

                source_dir = temp_dir / "ml-sharp-source"
                source_dir.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(source_archive) as archive:
                    _safe_extract_zip(archive, source_dir)
                sharp_source_root = _find_single_repo_root(source_dir)

                self._status(status_callback, "Installing SHARP dependencies.", 65)
                requirements_path = sharp_source_root / "requirements.txt"
                if requirements_path.exists():
                    self._run(
                        [str(python_exe), "-m", "pip", "install", "-r", str(requirements_path)],
                        cwd=sharp_source_root,
                        status_callback=status_callback,
                        progress_percent=65,
                        status_message="Installing SHARP dependencies.",
                        stream_output=True,
                        output_parser=_parse_install_output_line,
                    )

                self._status(status_callback, "Installing SHARP into the local runtime.", 82)
                self._run(
                    [str(python_exe), "-m", "pip", "install", str(sharp_source_root)],
                    cwd=sharp_source_root,
                    status_callback=status_callback,
                    progress_percent=82,
                    status_message="Installing SHARP into the local runtime.",
                    stream_output=True,
                    output_parser=_parse_install_output_line,
                )

                self._status(status_callback, "Writing local launchers.", 92)
                shutil.copytree(python_root / manifest.python_package, staging_dir / "python", dirs_exist_ok=True)
                _write_local_launchers(staging_dir)
                _copy_runtime_metadata(sharp_source_root, staging_dir, manifest)

                self._status(status_callback, "Validating runtime installation.", 97)
                self._run(
                    ["cmd.exe", "/c", str(staging_dir / "run-sharp.cmd"), "--help"],
                    cwd=staging_dir,
                    status_callback=status_callback,
                    progress_percent=97,
                    status_message="Validating runtime installation.",
                )

                if runtime_dir.exists():
                    shutil.rmtree(runtime_dir)
                staging_dir.replace(runtime_dir)
        except Exception:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise

        self._status(status_callback, "Runtime installation completed.", 100)
        return runtime_dir.resolve()

    def _run(
        self,
        command: list[str],
        *,
        cwd: Path,
        allow_failure: bool = False,
        status_callback: StatusCallback | None = None,
        progress_percent: float | None = None,
        status_message: str | None = None,
        stream_output: bool = False,
        output_parser: Callable[[str], str | None] | None = None,
    ) -> None:
        if stream_output and status_callback is not None:
            self._run_streaming(
                command,
                cwd=cwd,
                allow_failure=allow_failure,
                status_callback=status_callback,
                progress_percent=progress_percent,
                status_message=status_message,
                output_parser=output_parser,
            )
            return

        process = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)
        if process.returncode == 0 or allow_failure:
            return
        output = process.stderr.strip() or process.stdout.strip() or f"Command exited with code {process.returncode}."
        raise RuntimeError(output)

    def _run_streaming(
        self,
        command: list[str],
        *,
        cwd: Path,
        allow_failure: bool,
        status_callback: StatusCallback,
        progress_percent: float | None,
        status_message: str | None,
        output_parser: Callable[[str], str | None] | None,
    ) -> None:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )

        output_lines: list[str] = []
        last_detail: str | None = None

        if process.stdout is not None:
            for raw_line in process.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                output_lines.append(line)
                detail = output_parser(line) if output_parser is not None else _normalize_install_output_line(line)
                if detail:
                    last_detail = detail
                    self._status(status_callback, status_message or detail, progress_percent, detail if status_message else None)

        return_code = process.wait()
        if return_code == 0 or allow_failure:
            return

        output = last_detail or "\n".join(output_lines[-6:]) or f"Command exited with code {return_code}."
        raise RuntimeError(output)

    def _status(
        self,
        status_callback: StatusCallback | None,
        message: str,
        percent: float | None,
        detail: str | None = None,
    ) -> None:
        if status_callback is not None:
            status_callback(message, percent, detail)


def _normalize_install_output_line(line: str) -> str | None:
    cleaned = " ".join(line.strip().split())
    if not cleaned:
        return None
    return cleaned[:160]


def _parse_install_output_line(line: str) -> str | None:
    cleaned = _normalize_install_output_line(line)
    if not cleaned:
        return None

    prefixes = (
        "Collecting ",
        "Downloading ",
        "Using cached ",
        "Installing collected packages",
        "Building wheel for ",
        "Getting requirements to build wheel",
        "Preparing metadata ",
        "Successfully installed ",
    )
    if cleaned.startswith(prefixes):
        return cleaned[:160]

    if " MB)" in cleaned or " GB)" in cleaned or " kB)" in cleaned or " KB)" in cleaned:
        return cleaned[:160]

    if cleaned.startswith("Requirement already satisfied:"):
        return cleaned[:160]

    return None


def _platform_slug() -> str:
    if os.name == "nt":
        return "windows"
    if os.name == "posix" and os.uname().sysname == "Darwin":
        return "macos"
    return "linux"


def _bundled_release_manifest_path() -> Path | None:
    if not getattr(sys, "frozen", False):
        return None
    executable = Path(sys.executable).resolve()
    if sys.platform == "darwin":
        if executable.parent.name != "MacOS" or executable.parent.parent.name != "Contents":
            return None
        candidate = executable.parent.parent / "Resources" / RELEASE_MANIFEST_FILE
    else:
        candidate = executable.parent / RELEASE_MANIFEST_FILE
    return candidate.resolve() if candidate.exists() else None


def _filename_from_url(url: str, fallback: str) -> str:
    parsed = urlparse(url)
    name = unquote(Path(parsed.path).name)
    if not name or name in {".", ".."}:
        return fallback
    return name


def _load_json_file(path: Path) -> dict[str, object] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _safe_extract_zip(archive: zipfile.ZipFile, destination: Path) -> None:
    destination = destination.resolve()
    for member in archive.infolist():
        member_path = (destination / member.filename).resolve()
        if member_path != destination and destination not in member_path.parents:
            raise RuntimeError(f"Unsafe archive member path: {member.filename}")
    archive.extractall(destination)


def _find_runtime_dir(extract_dir: Path) -> Path:
    direct = extract_dir / "runtime"
    if direct.is_dir():
        return direct

    candidates = [path for path in extract_dir.rglob("runtime") if path.is_dir()]
    if not candidates:
        raise RuntimeError("The downloaded runtime archive did not contain a runtime/ folder.")
    if len(candidates) == 1:
        return candidates[0]

    exact_children = [path for path in candidates if path.parent == extract_dir]
    if exact_children:
        return exact_children[0]
    return sorted(candidates, key=lambda path: len(path.parts))[0]


def _find_single_repo_root(extract_dir: Path) -> Path:
    directories = [path for path in extract_dir.iterdir() if path.is_dir()]
    if len(directories) == 1:
        return directories[0]
    if (extract_dir / "requirements.txt").exists():
        return extract_dir
    raise RuntimeError("Could not determine the extracted SHARP source directory.")


def _write_local_launchers(runtime_dir: Path) -> None:
    bootstrap = runtime_dir / "sharp_bootstrap.py"
    bootstrap.write_text(
        """from sharp.cli import main_cli

if __name__ == "__main__":
    main_cli()
""",
        encoding="utf-8",
    )

    windows_launcher = runtime_dir / "run-sharp.cmd"
    windows_launcher.write_text(
        """@echo off
setlocal
set "RUNTIME_DIR=%~dp0"
if "%RUNTIME_DIR:~-1%"=="\\" set "RUNTIME_DIR=%RUNTIME_DIR:~0,-1%"
set "PYTHON_DIR=%RUNTIME_DIR%\\python"
set "XDG_CACHE_HOME=%RUNTIME_DIR%\\.cache"
set "TORCH_HOME=%RUNTIME_DIR%\\.cache\\torch"
set "MPLCONFIGDIR=%RUNTIME_DIR%\\.cache\\matplotlib"

"%PYTHON_DIR%\\tools\\python.exe" "%RUNTIME_DIR%\\sharp_bootstrap.py" %*
""",
        encoding="utf-8",
    )

    posix_launcher = runtime_dir / "run-sharp"
    posix_launcher.write_text(
        """#!/bin/sh
set -eu

RUNTIME_DIR="$(CDPATH= cd -- "$(dirname "$0")" && pwd)"
PYTHON_DIR="$RUNTIME_DIR/python"
export XDG_CACHE_HOME="$RUNTIME_DIR/.cache"
export TORCH_HOME="$RUNTIME_DIR/.cache/torch"
export MPLCONFIGDIR="$RUNTIME_DIR/.cache/matplotlib"

exec "$PYTHON_DIR/tools/python.exe" "$RUNTIME_DIR/sharp_bootstrap.py" "$@"
""",
        encoding="utf-8",
    )
    posix_launcher.chmod(0o755)


def _copy_runtime_metadata(source_dir: Path, runtime_dir: Path, manifest: ReleaseManifest) -> None:
    licenses_dir = runtime_dir / "licenses"
    licenses_dir.mkdir(parents=True, exist_ok=True)
    for filename in ("LICENSE", "LICENSE_MODEL", "ACKNOWLEDGEMENTS", "README.md"):
        source_path = source_dir / filename
        if source_path.exists():
            shutil.copy2(source_path, licenses_dir / filename)

    build_info = {
        "sharp_repo_url": manifest.sharp_repo_url,
        "sharp_repo_ref": manifest.sharp_repo_ref,
        "sharp_source_url": manifest.sharp_source_url,
        "python_package": manifest.python_package,
        "python_version": manifest.python_version,
    }
    (runtime_dir / "build-info.json").write_text(json.dumps(build_info, indent=2), encoding="utf-8")
