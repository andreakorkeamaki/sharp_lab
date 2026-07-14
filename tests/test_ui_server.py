import json
import sys
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sharp_lab.app import SharpLabApplication
from sharp_lab.config import SharpLabConfig
from sharp_lab.sharp import SharpRunRecord
from sharp_lab.ui.server import SharpLabHTTPServer, SharpLabRequestHandler, _resolve_page


class UIServerTests(unittest.TestCase):
    def test_local_http_contract_covers_origin_license_range_and_bound_port(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = SharpLabConfig.default(Path(temp_dir))
            app = SharpLabApplication(config)
            artifact = config.paths.runs / "run-1" / "output" / "result.ply"
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(b"0123456789")
            server = SharpLabHTTPServer(("localhost", 0), app)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            port = int(server.server_address[1])
            base_url = f"http://localhost:{port}"
            try:
                with urlopen(f"{base_url}/api/config", timeout=3) as response:
                    payload = json.loads(response.read())
                    self.assertEqual(payload["web"]["port"], port)
                    self.assertFalse(payload["model_license"]["accepted"])
                    content_security_policy = response.headers["Content-Security-Policy"]
                    self.assertIn("'wasm-unsafe-eval'", content_security_policy)
                    self.assertIn("connect-src 'self' data: blob:", content_security_policy)

                cross_origin = Request(
                    f"{base_url}/api/setup/accept-model-license",
                    method="POST",
                    headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
                )
                with self.assertRaises(HTTPError) as error_context:
                    urlopen(cross_origin, timeout=3)
                self.assertEqual(error_context.exception.code, 403)

                same_origin = Request(
                    f"{base_url}/api/setup/accept-model-license",
                    method="POST",
                    headers={"Origin": base_url, "Sec-Fetch-Site": "same-origin"},
                )
                with urlopen(same_origin, timeout=3) as response:
                    accepted = json.loads(response.read())
                self.assertTrue(accepted["model_license"]["accepted"])

                byte_range = Request(
                    f"{base_url}/artifacts/run-1/result.ply",
                    headers={"Range": "bytes=2-5"},
                )
                with urlopen(byte_range, timeout=3) as response:
                    self.assertEqual(response.status, 206)
                    self.assertEqual(response.headers["Content-Range"], "bytes 2-5/10")
                    self.assertEqual(response.read(), b"2345")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)

    def test_serialize_run_url_encodes_artifact_filenames(self) -> None:
        run = SharpRunRecord(
            run_id="20260311T150747Z-splat-3",
            input_path="/tmp/input.jpg",
            output_dir="/tmp/output",
            ply_files=["splat#3 final.ply"],
            device="cpu",
            command=["run-sharp", "predict"],
            return_code=0,
            status="completed",
            created_at="2026-03-11T15:07:47+00:00",
            duration_seconds=1.0,
            log_path="/tmp/sharp.log",
            error=None,
        )

        payload = SharpLabRequestHandler._serialize_run(None, run)

        self.assertEqual(
            payload["viewer_urls"],
            ["/artifacts/20260311T150747Z-splat-3/splat%233%20final.ply"],
        )

    def test_resolve_page_serves_blender_addon_download_page(self) -> None:
        self.assertEqual(_resolve_page(None, "/blender-addon"), "blender-addon.html")


if __name__ == "__main__":
    unittest.main()
