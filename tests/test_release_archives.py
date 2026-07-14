from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import zipfile


ROOT = Path(__file__).resolve().parents[1]


def load_module():
    module_path = ROOT / "scripts" / "build_release_archives.py"
    spec = importlib.util.spec_from_file_location("build_release_archives_test", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_runtime(runtime: Path, os_name: str) -> None:
    standalone = runtime / "sharp-runtime"
    standalone.mkdir(parents=True)
    if os_name == "windows":
        (standalone / "sharp-runtime.exe").write_bytes(b"runtime")
        (runtime / "run-sharp.cmd").write_text("@echo off\n", encoding="utf-8")
    else:
        executable = standalone / "sharp-runtime"
        executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        executable.chmod(0o755)
        launcher = runtime / "run-sharp"
        launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        launcher.chmod(0o755)
    (runtime / "sbom.cdx.json").write_text(
        json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1}),
        encoding="utf-8",
    )


class ReleaseArchiveTests(unittest.TestCase):
    def test_windows_full_archive_has_runtime_manifest_checksums_and_sbom(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            dist = root / "dist"
            runtime = root / "runtime"
            dist.mkdir()
            write_runtime(runtime, "windows")
            (dist / "Sharp Lab.exe").write_bytes(b"app")
            addon = dist / "sharp-lab-blender-addon-windows-v0.2.0.zip"
            addon.write_bytes(b"addon")
            argv = [
                "build_release_archives.py",
                "--dist-dir", str(dist),
                "--runtime-dir", str(runtime),
                "--platform-slug", "windows-x64",
                "--os-name", "windows",
                "--ref-name", "v0.2.0",
                "--ref-type", "tag",
                "--repository", "example/sharp-lab",
                "--blender-addon", str(addon),
            ]

            with mock.patch.object(sys, "argv", argv):
                self.assertEqual(module.main(), 0)

            archive_path = dist / "sharp-lab-windows-x64-v0.2.0.zip"
            with zipfile.ZipFile(archive_path) as archive:
                names = set(archive.namelist())
                manifest = json.loads(
                    archive.read("sharp-lab-windows-x64-v0.2.0/sharp_lab.release.json")
                )
            self.assertIn("sharp-lab-windows-x64-v0.2.0/runtime/sbom.cdx.json", names)
            self.assertTrue(manifest["runtime_archive_sha256"])
            self.assertTrue(manifest["blender_addon_sha256"])
            self.assertTrue((dist / "sharp-lab-runtime-windows-x64-v0.2.0-sbom.cdx.json").is_file())
            checksums = (dist / "SHA256SUMS-windows-x64.txt").read_text(encoding="utf-8")
            self.assertIn("sharp-lab-windows-x64-v0.2.0.zip", checksums)
            self.assertIn("-sbom.cdx.json", checksums)

    def test_macos_prepare_happens_before_package_only(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            dist = root / "dist"
            runtime = root / "runtime"
            app_resources = dist / "Sharp Lab.app" / "Contents" / "Resources"
            app_resources.mkdir(parents=True)
            write_runtime(runtime, "macos")
            addon = dist / "sharp-lab-blender-addon-macos-v0.2.0.zip"
            addon.write_bytes(b"addon")
            base_argv = [
                "build_release_archives.py",
                "--dist-dir", str(dist),
                "--runtime-dir", str(runtime),
                "--platform-slug", "macos-arm64",
                "--os-name", "macos",
                "--ref-name", "v0.2.0",
                "--ref-type", "tag",
                "--repository", "example/sharp-lab",
                "--blender-addon", str(addon),
            ]

            with mock.patch.object(sys, "argv", [*base_argv, "--prepare-app"]):
                self.assertEqual(module.main(), 0)
            prepared_manifest = (app_resources / "sharp_lab.release.json").read_bytes()
            self.assertTrue((app_resources / "runtime" / "run-sharp").is_file())

            def portable_test_zip(source_root: Path, archive_path: Path) -> None:
                module.write_zip(source_root, archive_path, arc_root=Path(source_root.name))

            with mock.patch.object(module, "write_macos_release_zip", side_effect=portable_test_zip):
                with mock.patch.object(sys, "argv", [*base_argv, "--package-only"]):
                    self.assertEqual(module.main(), 0)

            self.assertEqual((app_resources / "sharp_lab.release.json").read_bytes(), prepared_manifest)
            self.assertTrue((dist / "sharp-lab-macos-arm64-v0.2.0.zip").is_file())


if __name__ == "__main__":
    unittest.main()
