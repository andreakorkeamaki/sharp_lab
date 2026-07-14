from __future__ import annotations

import io
import json
import math
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sharp_lab.config import SharpLabConfig
from sharp_lab.downloads import download_to_path, sha256_path
from sharp_lab.licensing import MODEL_LICENSE_VERSION, ModelLicenseService
from sharp_lab.sharp import SharpIntegrationService
from sharp_lab.sharp.ply import decimate_ply, export_splat, transform_ply


class FakeDownloadResponse(io.BytesIO):
    def __init__(self, payload: bytes) -> None:
        super().__init__(payload)
        self.headers = {"Content-Length": str(len(payload))}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def write_gaussian_records(path: Path, records: list[str]) -> None:
    header = [
        "ply",
        "format ascii 1.0",
        f"element vertex {len(records)}",
        "property float x",
        "property float y",
        "property float z",
        "property float f_dc_0",
        "property float f_dc_1",
        "property float f_dc_2",
        "property float opacity",
        "property float scale_0",
        "property float scale_1",
        "property float scale_2",
        "property float rot_0",
        "property float rot_1",
        "property float rot_2",
        "property float rot_3",
        "end_header",
    ]
    path.write_text("\n".join([*header, *records]) + "\n", encoding="ascii")


def write_gaussian_ply(path: Path) -> None:
    write_gaussian_records(
        path,
        [
            "1 0 0 0 0 0 -10 -5 -5 -5 1 0 0 0",
            "0 1 0 0.5 -0.5 0 10 0 0 0 1 0 0 0",
        ],
    )


def write_fake_sharp(path: Path, sleep_seconds: int = 0) -> None:
    path.write_text(
        f"""#!/bin/sh
set -eu
output_dir=""
input_path=""
echo "Loading model checkpoint"
while [ "$#" -gt 0 ]; do
  case "$1" in
    -i) input_path="$2"; shift 2 ;;
    -o) output_dir="$2"; shift 2 ;;
    *) shift ;;
  esac
done
sleep {sleep_seconds}
mkdir -p "$output_dir"
printf 'ply\nformat ascii 1.0\nelement vertex 1\nproperty float x\nproperty float y\nproperty float z\nend_header\n0 0 0\n' > "$output_dir/result.ply"
echo "Saved result.ply"
""",
        encoding="utf-8",
    )
    path.chmod(0o755)


class StabilizationTests(unittest.TestCase):
    def test_default_device_is_real_auto(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = SharpLabConfig.default(Path(temp_dir))
            self.assertEqual(config.sharp.default_device, "auto")

            root = Path(temp_dir)
            input_path = root / "image.jpg"
            input_path.write_bytes(b"image")
            executable = root / "run-sharp"
            write_fake_sharp(executable)
            service = SharpIntegrationService(root / "runs", executable, default_device="auto")
            run = service.predict(input_path)
            self.assertEqual(run.device, "auto")
            self.assertEqual(run.command[run.command.index("--device") + 1], "default")

    def test_async_run_streams_state_and_can_be_cancelled(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            input_path = root / "image.jpg"
            input_path.write_bytes(b"image")
            executable = root / "run-sharp"
            write_fake_sharp(executable, sleep_seconds=10)
            service = SharpIntegrationService(root / "runs", executable, default_device="auto")

            queued = service.start_predict(input_path)
            deadline = time.time() + 3
            current = queued
            while time.time() < deadline:
                current = service.get_run(queued.run_id)
                if current.status == "running":
                    break
                time.sleep(0.02)
            self.assertEqual(current.status, "running")
            deadline = time.time() + 1
            while time.time() < deadline:
                if "Loading model checkpoint" in service.read_run_log(queued.run_id)["text"]:
                    break
                time.sleep(0.02)
            service.cancel_run(queued.run_id)

            deadline = time.time() + 3
            while time.time() < deadline:
                current = service.get_run(queued.run_id)
                if current.status == "cancelled":
                    break
                time.sleep(0.02)
            self.assertEqual(current.status, "cancelled")
            log = service.read_run_log(queued.run_id)
            self.assertIn("Loading model checkpoint", log["text"])

    def test_run_ids_do_not_collide(self) -> None:
        service = SharpIntegrationService()
        image = Path("same-image.jpg")
        self.assertNotEqual(service._create_run_id(image), service._create_run_id(image))

    def test_incomplete_manifest_is_recovered_after_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            input_path = root / "image.jpg"
            input_path.write_bytes(b"image")
            executable = root / "run-sharp"
            write_fake_sharp(executable)
            service = SharpIntegrationService(root / "runs", executable)
            queued = service._prepare_run(input_path, device="auto")

            restarted = SharpIntegrationService(root / "runs", executable)
            recovered = restarted.get_run(queued.run_id)
            self.assertEqual(recovered.status, "interrupted")
            self.assertEqual(recovered.stage, "interrupted")
            self.assertIn("previous Sharp Lab session", recovered.error)

    def test_importance_pruning_keeps_stronger_gaussian(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source.ply"
            output = root / "output.ply"
            write_gaussian_ply(source)
            result = decimate_ply(source, output, 0.5)
            self.assertEqual(result.strategy, "importance")
            self.assertTrue(output.read_text(encoding="ascii").splitlines()[-1].startswith("0 1 0"))

    def test_importance_pruning_preserves_spatial_coverage(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source.ply"
            output = root / "output.ply"
            write_gaussian_records(
                source,
                [
                    "0 0 0 0 0 0 12 0 0 0 1 0 0 0",
                    "0.1 0 0 0 0 0 11 0 0 0 1 0 0 0",
                    "10 0 0 0 0 0 -2 0 0 0 1 0 0 0",
                    "10.1 0 0 0 0 0 -1 0 0 0 1 0 0 0",
                ],
            )

            decimate_ply(source, output, 0.5)

            kept = output.read_text(encoding="ascii").split("end_header\n", 1)[1].splitlines()
            self.assertEqual(len(kept), 2)
            self.assertTrue(any(line.startswith("0 ") for line in kept))
            self.assertTrue(any(line.startswith("10.1 ") for line in kept))

    def test_orientation_export_rotates_positions_and_quaternions(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source.ply"
            output = root / "oriented.ply"
            write_gaussian_ply(source)
            transform_ply(source, output, (0.0, 0.0, 90.0))
            values = [float(value) for value in output.read_text(encoding="ascii").splitlines()[-2].split()]
            self.assertAlmostEqual(values[0], 0.0, places=5)
            self.assertAlmostEqual(values[1], 1.0, places=5)
            self.assertAlmostEqual(values[10], math.sqrt(0.5), places=5)
            self.assertAlmostEqual(values[13], math.sqrt(0.5), places=5)

    def test_splat_export_uses_32_bytes_per_gaussian(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source.ply"
            output = root / "source.splat"
            write_gaussian_ply(source)
            result = export_splat(source, output)
            self.assertEqual(result.gaussians, 2)
            self.assertEqual(output.stat().st_size, 64)
            first = struct.unpack("<3f3f4B4B", output.read_bytes()[:32])
            self.assertAlmostEqual(first[0], 1.0)

    def test_model_license_acceptance_is_versioned(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            service = ModelLicenseService(Path(temp_dir))
            self.assertFalse(service.status().accepted)
            accepted = service.accept()
            self.assertTrue(accepted.accepted)
            payload = json.loads(service.acceptance_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["license_version"], MODEL_LICENSE_VERSION)

    def test_download_checksum_is_verified(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "asset.bin"
            payload = b"verified payload"
            with mock.patch("sharp_lab.downloads.urlopen", return_value=FakeDownloadResponse(payload)):
                download_to_path(
                    "https://example.invalid/asset",
                    destination,
                    expected_sha256="3aac0a1146ffe55bac7c05f61401fb1e7e4e6a94110b91585c646fe8cf745f28",
                )
            self.assertEqual(sha256_path(destination), "3aac0a1146ffe55bac7c05f61401fb1e7e4e6a94110b91585c646fe8cf745f28")

    def test_studio_has_no_runtime_cdn_imports(self) -> None:
        static = Path(__file__).resolve().parents[1] / "src" / "sharp_lab" / "ui" / "static"
        source = (static / "index.html").read_text(encoding="utf-8") + (static / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("cdnjs.cloudflare.com", source)
        self.assertNotIn("cdn.jsdelivr.net", source)
        self.assertNotIn("sparkjs.dev/releases", source)
        self.assertTrue((static / "vendor" / "three" / "three.module.js").exists())
        self.assertTrue((static / "vendor" / "three" / "three.core.js").exists())
        self.assertTrue((static / "vendor" / "spark" / "spark.module.js").exists())


if __name__ == "__main__":
    unittest.main()
