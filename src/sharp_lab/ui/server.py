from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
import logging
from pathlib import Path
import time
from typing import Any
import uuid
from urllib.parse import parse_qs, quote, unquote, urlparse

from sharp_lab.app import SharpLabApplication

LOGGER = logging.getLogger(__name__)
STATIC_ROOT = files("sharp_lab.ui").joinpath("static")
MAX_JSON_BYTES = 64 * 1024
MAX_INPUT_UPLOAD_BYTES = 100 * 1024 * 1024
SUPPORTED_INPUT_EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".webp"}


class SharpLabHTTPServer(ThreadingHTTPServer):
    def __init__(self, server_address: tuple[str, int], app: SharpLabApplication) -> None:
        host = server_address[0]
        if not app.config.web.allow_remote and host not in {"127.0.0.1", "localhost", "::1"}:
            raise RuntimeError(
                "Sharp Lab refuses non-loopback binding unless web.allow_remote is explicitly enabled."
            )
        self.app = app
        super().__init__(server_address, SharpLabRequestHandler)


class SharpLabRequestHandler(BaseHTTPRequestHandler):
    server: SharpLabHTTPServer

    def do_HEAD(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self._send_json({"status": "ok"}, send_body=False)
            return
        if parsed.path == "/api/config":
            self._send_json(self._build_config_payload(), send_body=False)
            return
        if parsed.path == "/api/runs":
            self._send_json({"runs": [self._serialize_run(run) for run in self.server.app.sharp_runs()]}, send_body=False)
            return
        if parsed.path == "/api/release":
            self._send_json(self.server.app.release_status(), send_body=False)
            return
        if parsed.path.startswith("/api/setup/downloads/"):
            try:
                payload = self._download_status_payload(parsed.path)
            except FileNotFoundError:
                self.send_error(HTTPStatus.NOT_FOUND, "Not found")
                return
            self._send_json(payload, send_body=False)
            return
        if parsed.path.startswith("/artifacts/"):
            self._serve_artifact(parsed.path, send_body=False)
            return
        if parsed.path.startswith("/assets/"):
            self._serve_static(parsed.path.removeprefix("/assets/"), send_body=False)
            return
        if parsed.path in {"/", "/index.html", "/studio", "/setup", "/blender-addon"}:
            self._serve_static(_resolve_page(self.server.app, parsed.path), send_body=False)
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/config":
            self._send_json(self._build_config_payload())
            return
        if parsed.path == "/api/runs":
            self._send_json({"runs": [self._serialize_run(run) for run in self.server.app.sharp_runs()]})
            return
        if parsed.path.startswith("/api/runs/"):
            if self._handle_run_get(parsed.path, parsed.query):
                return
        if parsed.path == "/api/release":
            self._send_json(self.server.app.release_status())
            return
        if parsed.path.startswith("/api/setup/downloads/"):
            try:
                payload = self._download_status_payload(parsed.path)
            except FileNotFoundError:
                self.send_error(HTTPStatus.NOT_FOUND, "Not found")
                return
            self._send_json(payload)
            return
        if parsed.path == "/health":
            self._send_json({"status": "ok"})
            return
        if parsed.path.startswith("/artifacts/"):
            self._serve_artifact(parsed.path)
            return
        if parsed.path.startswith("/assets/"):
            self._serve_static(parsed.path.removeprefix("/assets/"))
            return
        if parsed.path in {"/", "/index.html", "/studio", "/setup", "/blender-addon"}:
            self._serve_static(_resolve_page(self.server.app, parsed.path))
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_POST(self) -> None:
        if not self._validate_write_origin():
            return
        parsed = urlparse(self.path)
        if parsed.path == "/api/inputs":
            self._handle_input_upload(parsed.query)
            return
        if parsed.path == "/api/setup/install-runtime":
            self._handle_install_runtime()
            return
        if parsed.path == "/api/setup/download-checkpoint":
            self._handle_download_checkpoint()
            return
        if parsed.path == "/api/setup/accept-model-license":
            self._send_json(
                {"model_license": self.server.app.accept_model_license()},
                status=HTTPStatus.CREATED,
            )
            return
        if parsed.path == "/api/setup/download-blender-addon":
            self._handle_download_blender_addon()
            return
        if parsed.path == "/api/setup/enable-cuda":
            self._handle_enable_cuda()
            return

        if parsed.path == "/api/predict":
            self._handle_predict()
            return

        if parsed.path.startswith("/api/runs/") and parsed.path.endswith("/cancel"):
            self._handle_cancel_run(parsed.path)
            return

        if parsed.path.startswith("/api/runs/") and parsed.path.endswith("/decimate"):
            self._handle_decimate(parsed.path)
            return

        if parsed.path.startswith("/api/runs/") and parsed.path.endswith("/transform"):
            self._handle_transform(parsed.path)
            return

        if parsed.path.startswith("/api/runs/") and parsed.path.endswith("/export"):
            self._handle_export(parsed.path)
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_OPTIONS(self) -> None:
        self.send_error(HTTPStatus.FORBIDDEN, "Cross-origin requests are not allowed")

    def log_message(self, format: str, *args: Any) -> None:
        LOGGER.info("%s - %s", self.client_address[0], format % args)

    def _build_config_payload(self) -> dict[str, object]:
        status = self.server.app.sharp_status()
        bound_host, bound_port = self.server.server_address[:2]
        return {
            "workspace": str(self.server.app.config.paths.workspace),
            "runs_dir": str(self.server.app.config.paths.runs),
            "sharp": status,
            "release": self.server.app.release_status(),
            "blender_addon": self.server.app.blender_addon_status(),
            "cuda": self.server.app.cuda_status(),
            "model_license": self.server.app.model_license_status(),
            "web": {
                "host": bound_host,
                "port": bound_port,
                "allow_remote": self.server.app.config.web.allow_remote,
            },
        }

    def _serialize_run(self, run: Any) -> dict[str, object]:
        payload = run.to_dict() if hasattr(run, "to_dict") else dict(run)
        payload["viewer_urls"] = [
            f"/artifacts/{payload['run_id']}/{quote(filename, safe='')}"
            for filename in payload.get("ply_files", [])
        ]
        payload["export_urls"] = [
            f"/artifacts/{payload['run_id']}/{quote(filename, safe='')}"
            for filename in payload.get("export_files", [])
        ]
        return payload

    def _read_json(self) -> dict[str, object]:
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise ValueError("Content-Type must be application/json.")
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("Content-Length is invalid.") from exc
        if content_length < 0 or content_length > MAX_JSON_BYTES:
            raise ValueError("JSON request body is too large.")
        raw = self.rfile.read(content_length) if content_length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Request body is not valid JSON.") from exc
        if not isinstance(payload, dict):
            raise ValueError("JSON request body must be an object.")
        return payload

    def _validate_write_origin(self) -> bool:
        fetch_site = self.headers.get("Sec-Fetch-Site", "").lower()
        if fetch_site in {"cross-site", "same-site"}:
            self._send_json({"error": "Cross-origin write request rejected."}, status=HTTPStatus.FORBIDDEN)
            return False

        origin = self.headers.get("Origin")
        if not origin:
            return True
        parsed_origin = urlparse(origin)
        request_host = self.headers.get("Host", "")
        if parsed_origin.scheme not in {"http", "https"} or parsed_origin.netloc != request_host:
            self._send_json({"error": "Request origin does not match Sharp Lab."}, status=HTTPStatus.FORBIDDEN)
            return False
        return True

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; style-src 'self'; "
            "img-src 'self' data: blob:; connect-src 'self' data: blob:; worker-src 'self' blob:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
        )

    def _send_json(
        self,
        payload: dict[str, object],
        status: HTTPStatus = HTTPStatus.OK,
        send_body: bool = True,
    ) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self._send_security_headers()
        self.end_headers()
        if send_body:
            self.wfile.write(data)

    def _serve_static(self, relative_path: str, send_body: bool = True) -> None:
        relative = relative_path or "index.html"
        target = STATIC_ROOT.joinpath(relative)
        if not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Static asset not found")
            return

        data = target.read_bytes()
        content_type = _guess_content_type(target.name)
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self._send_security_headers()
        if relative.startswith("vendor/"):
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        self.end_headers()
        if send_body:
            self.wfile.write(data)

    def _serve_artifact(self, path: str, send_body: bool = True) -> None:
        parts = [part for part in path.split("/") if part]
        if len(parts) != 3:
            self.send_error(HTTPStatus.NOT_FOUND, "Artifact not found")
            return

        _, run_id, filename = parts
        try:
            artifact = self.server.app.sharp_service.artifact_path(run_id, unquote(filename))
        except FileNotFoundError:
            self.send_error(HTTPStatus.NOT_FOUND, "Artifact not found")
            return

        file_size = artifact.stat().st_size
        start, end, partial = self._resolve_byte_range(file_size)
        content_length = max(0, end - start + 1)
        self.send_response(HTTPStatus.PARTIAL_CONTENT if partial else HTTPStatus.OK)
        self.send_header("Content-Type", _guess_content_type(artifact.name))
        self.send_header("Content-Length", str(content_length))
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        self._send_security_headers()
        self.end_headers()
        if send_body:
            with artifact.open("rb") as handle:
                handle.seek(start)
                remaining = content_length
                while remaining:
                    chunk = handle.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

    def _resolve_byte_range(self, file_size: int) -> tuple[int, int, bool]:
        if file_size <= 0:
            return 0, -1, False
        range_header = self.headers.get("Range", "").strip()
        if not range_header:
            return 0, max(0, file_size - 1), False
        if not range_header.startswith("bytes=") or "," in range_header:
            return 0, max(0, file_size - 1), False
        range_value = range_header.removeprefix("bytes=")
        start_raw, separator, end_raw = range_value.partition("-")
        if not separator:
            return 0, max(0, file_size - 1), False
        try:
            if start_raw:
                start = int(start_raw)
                end = int(end_raw) if end_raw else file_size - 1
            else:
                suffix_length = int(end_raw)
                start = max(0, file_size - suffix_length)
                end = file_size - 1
        except ValueError:
            return 0, max(0, file_size - 1), False
        if start < 0 or start >= file_size or end < start:
            return 0, max(0, file_size - 1), False
        return start, min(end, file_size - 1), True

    def _handle_predict(self) -> None:
        try:
            payload = self._read_json()
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        input_path_raw = payload.get("input_path")
        if not isinstance(input_path_raw, str) or not input_path_raw.strip():
            self._send_json({"error": "input_path is required."}, status=HTTPStatus.BAD_REQUEST)
            return

        device_raw = payload.get("device")
        device = device_raw.strip() if isinstance(device_raw, str) and device_raw.strip() else None

        try:
            run = self.server.app.start_sharp_predict(Path(input_path_raw).expanduser(), device=device)
        except Exception as exc:
            LOGGER.exception("SHARP predict request failed")
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        self._send_json({"run": self._serialize_run(run)}, status=HTTPStatus.ACCEPTED)

    def _handle_input_upload(self, query: str) -> None:
        query_values = parse_qs(query)
        filename_raw = query_values.get("filename", [""])[0]
        filename = Path(unquote(filename_raw)).name
        if not filename or Path(filename).suffix.lower() not in SUPPORTED_INPUT_EXTENSIONS:
            self._send_json({"error": "Choose a supported image file."}, status=HTTPStatus.BAD_REQUEST)
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            content_length = 0
        if content_length <= 0 or content_length > MAX_INPUT_UPLOAD_BYTES:
            self._send_json(
                {"error": "Image upload must be between 1 byte and 100 MB."},
                status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            )
            return

        upload_root = self.server.app.config.paths.workspace / "inputs"
        batch_name = f"{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
        batch_dir = upload_root / batch_name
        batch_dir.mkdir(parents=True, exist_ok=False)
        destination = batch_dir / filename
        temporary_path = destination.with_suffix(destination.suffix + ".part")

        remaining = content_length
        try:
            with temporary_path.open("wb") as handle:
                while remaining:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise RuntimeError("Image upload ended before the declared content length.")
                    handle.write(chunk)
                    remaining -= len(chunk)
            temporary_path.replace(destination)
        except Exception as exc:
            temporary_path.unlink(missing_ok=True)
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return

        self._send_json(
            {"input": {"path": str(destination.resolve()), "filename": filename, "size": content_length}},
            status=HTTPStatus.CREATED,
        )

    def _handle_run_get(self, path: str, query: str) -> bool:
        parts = [part for part in path.split("/") if part]
        if len(parts) not in {3, 4} or parts[:2] != ["api", "runs"]:
            return False
        run_id = unquote(parts[2])
        try:
            if len(parts) == 4 and parts[3] == "log":
                query_values = parse_qs(query)
                offset_raw = query_values.get("offset", ["0"])[0]
                try:
                    offset = int(offset_raw)
                except ValueError:
                    self._send_json({"error": "offset must be an integer."}, status=HTTPStatus.BAD_REQUEST)
                    return True
                self._send_json({"log": self.server.app.sharp_run_log(run_id, offset=offset)})
                return True
            if len(parts) == 3:
                self._send_json({"run": self._serialize_run(self.server.app.sharp_run(run_id))})
                return True
        except FileNotFoundError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
            return True
        return False

    def _handle_cancel_run(self, path: str) -> None:
        parts = [part for part in path.split("/") if part]
        if len(parts) != 4:
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")
            return
        run_id = unquote(parts[2])
        try:
            run = self.server.app.cancel_sharp_run(run_id)
        except FileNotFoundError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
            return
        except RuntimeError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.CONFLICT)
            return
        self._send_json({"run": self._serialize_run(run)}, status=HTTPStatus.ACCEPTED)

    def _handle_download_checkpoint(self) -> None:
        try:
            task = self.server.app.start_model_download()
        except Exception as exc:
            LOGGER.exception("SHARP checkpoint download failed")
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        self._send_json(
            {
                "task": task,
                "sharp": self.server.app.sharp_status(),
            },
            status=HTTPStatus.ACCEPTED,
        )

    def _handle_install_runtime(self) -> None:
        try:
            task = self.server.app.start_runtime_install()
        except Exception as exc:
            LOGGER.exception("SHARP runtime install failed")
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        self._send_json(
            {
                "task": task,
                "sharp": self.server.app.sharp_status(),
                "release": self.server.app.release_status(),
            },
            status=HTTPStatus.ACCEPTED,
        )

    def _handle_download_blender_addon(self) -> None:
        try:
            task = self.server.app.start_blender_addon_download()
        except Exception as exc:
            LOGGER.exception("Blender add-on download failed")
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        self._send_json(
            {
                "task": task,
                "blender_addon": self.server.app.blender_addon_status(),
                "release": self.server.app.release_status(),
            },
            status=HTTPStatus.ACCEPTED,
        )

    def _handle_enable_cuda(self) -> None:
        try:
            task = self.server.app.start_cuda_enablement()
        except Exception as exc:
            LOGGER.exception("CUDA runtime enablement failed")
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        self._send_json(
            {
                "task": task,
                "cuda": self.server.app.cuda_status(),
                "sharp": self.server.app.sharp_status(),
            },
            status=HTTPStatus.ACCEPTED,
        )

    def _handle_decimate(self, path: str) -> None:
        parts = [part for part in path.split("/") if part]
        if len(parts) != 4:
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")
            return

        _, _, run_id, _ = parts
        try:
            payload = self._read_json()
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        filename = payload.get("filename")
        ratio_raw = payload.get("ratio")
        strategy = str(payload.get("strategy", "importance"))
        if not isinstance(filename, str) or not filename.strip():
            self._send_json({"error": "filename is required."}, status=HTTPStatus.BAD_REQUEST)
            return

        try:
            ratio = float(ratio_raw)
        except (TypeError, ValueError):
            self._send_json({"error": "ratio must be a number between 0 and 1."}, status=HTTPStatus.BAD_REQUEST)
            return

        try:
            run, decimation = self.server.app.sharp_decimate(
                run_id,
                filename=filename.strip(),
                ratio=ratio,
                strategy=strategy,
            )
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        except FileNotFoundError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
            return
        except Exception as exc:
            LOGGER.exception("SHARP decimation request failed")
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        self._send_json(
            {"run": self._serialize_run(run), "decimation": decimation},
            status=HTTPStatus.CREATED,
        )

    def _handle_transform(self, path: str) -> None:
        parts = [part for part in path.split("/") if part]
        if len(parts) != 4:
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")
            return

        run_id = unquote(parts[2])
        try:
            payload = self._read_json()
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        filename = payload.get("filename")
        rotation_raw = payload.get("rotation_degrees")
        if not isinstance(filename, str) or not filename.strip():
            self._send_json({"error": "filename is required."}, status=HTTPStatus.BAD_REQUEST)
            return
        if not isinstance(rotation_raw, list) or len(rotation_raw) != 3:
            self._send_json({"error": "rotation_degrees must contain x, y, and z."}, status=HTTPStatus.BAD_REQUEST)
            return
        try:
            rotation = tuple(float(value) for value in rotation_raw)
            run, transform = self.server.app.sharp_transform(
                run_id,
                filename=filename.strip(),
                rotation_degrees=rotation,
            )
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        except FileNotFoundError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
            return
        except Exception as exc:
            LOGGER.exception("SHARP transform request failed")
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        self._send_json(
            {"run": self._serialize_run(run), "transform": transform},
            status=HTTPStatus.CREATED,
        )

    def _handle_export(self, path: str) -> None:
        parts = [part for part in path.split("/") if part]
        if len(parts) != 4:
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")
            return
        run_id = unquote(parts[2])
        try:
            payload = self._read_json()
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return

        filename = payload.get("filename")
        output_format = payload.get("format", "splat")
        if not isinstance(filename, str) or not filename.strip():
            self._send_json({"error": "filename is required."}, status=HTTPStatus.BAD_REQUEST)
            return
        try:
            run, export_record = self.server.app.sharp_export_format(
                run_id,
                filename=filename.strip(),
                output_format=str(output_format),
            )
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        except FileNotFoundError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
            return
        except Exception as exc:
            LOGGER.exception("SHARP export request failed")
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        serialized = self._serialize_run(run)
        export_index = run.export_files.index(export_record["output_file"])
        export_record["url"] = serialized["export_urls"][export_index]
        self._send_json(
            {"run": serialized, "export": export_record},
            status=HTTPStatus.CREATED,
        )

    def _download_status_payload(self, path: str) -> dict[str, object]:
        kind = path.removeprefix("/api/setup/downloads/").strip("/")
        if kind not in {"runtime", "model", "blender-addon", "cuda"}:
            raise FileNotFoundError(f"Unknown download kind: {kind}")
        return {
            "task": self.server.app.download_status(kind),
            "sharp": self.server.app.sharp_status(),
            "release": self.server.app.release_status(),
            "blender_addon": self.server.app.blender_addon_status(),
            "cuda": self.server.app.cuda_status(),
        }


def serve(app: SharpLabApplication, host: str, port: int) -> None:
    server = SharpLabHTTPServer((host, port), app)
    LOGGER.info("sharp_lab web UI listening on http://%s:%s", host, port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOGGER.info("Stopping sharp_lab web UI")
    finally:
        server.server_close()


def _guess_content_type(filename: str) -> str:
    lower_name = filename.lower()
    if lower_name.endswith(".html"):
        return "text/html; charset=utf-8"
    if lower_name.endswith(".css"):
        return "text/css; charset=utf-8"
    if lower_name.endswith(".js"):
        return "application/javascript; charset=utf-8"
    if lower_name.endswith(".json"):
        return "application/json; charset=utf-8"
    if lower_name.endswith((".ply", ".splat")):
        return "application/octet-stream"
    return "application/octet-stream"


def _resolve_page(app: SharpLabApplication, path: str) -> str:
    if path == "/setup":
        return "setup.html"
    if path == "/blender-addon":
        return "blender-addon.html"
    if path == "/studio":
        return "index.html"
    if path == "/":
        return "setup.html" if app.release.is_lite else "index.html"
    return "index.html"
