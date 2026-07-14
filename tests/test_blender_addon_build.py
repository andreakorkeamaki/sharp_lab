from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile


ROOT = Path(__file__).resolve().parents[1]


def _load_module(name: str, relative_path: str):
    module_path = ROOT / relative_path
    spec = importlib.util.spec_from_file_location(name, module_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


MAC_BUILDER = _load_module("build_blender_addon_script", "scripts/build_blender_addon.py")
WINDOWS_BUILDER = _load_module("build_blender_addon_windows_script", "scripts/build_blender_addon_windows.py")


class BlenderAddonBuildTests(unittest.TestCase):
    def test_mac_builder_copies_runtime_dir_and_drops_bundled_models(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            runtime_dir = Path(temp_dir) / "runtime"
            (runtime_dir / ".venv" / "bin").mkdir(parents=True)
            (runtime_dir / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
            (runtime_dir / "run-sharp").write_text("#!/bin/sh\n", encoding="utf-8")
            (runtime_dir / "models").mkdir()
            (runtime_dir / "models" / "sharp.pt").write_text("model", encoding="utf-8")

            destination = Path(temp_dir) / "copied-runtime"
            MAC_BUILDER._copy_runtime_from_directory(runtime_dir, destination)

            self.assertTrue((destination / "run-sharp").exists())
            self.assertFalse((destination / "models" / "sharp.pt").exists())

    def test_mac_builder_can_create_lightweight_addon_without_runtime_template(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = Path(temp_dir) / "sharp-lab-blender-addon-macos.zip"

            MAC_BUILDER.build(output_path=output_path, include_runtime_template=False)

            with zipfile.ZipFile(output_path) as archive:
                names = archive.namelist()

            self.assertIn("sharp_lab_blender/__init__.py", names)
            self.assertIn("sharp_lab/__init__.py", names)
            self.assertFalse(any(name.startswith("sharp_lab_blender/runtime_template/") for name in names))

    def test_windows_builder_creates_portable_runtime_from_runtime_dir(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            runtime_dir = temp_root / "runtime"
            standalone = runtime_dir / "sharp-runtime"
            standalone.mkdir(parents=True)
            (standalone / "sharp-runtime.exe").write_bytes(b"exe")
            (runtime_dir / "run-sharp.cmd").write_text(
                '"%RUNTIME_DIR%\\sharp-runtime\\sharp-runtime.exe" %*\n',
                encoding="utf-8",
            )
            (runtime_dir / "build-info.json").write_text('{"name":"runtime"}', encoding="utf-8")
            (runtime_dir / "licenses").mkdir()
            (runtime_dir / "licenses" / "README.md").write_text("license", encoding="utf-8")

            destination = temp_root / "portable-runtime"
            WINDOWS_BUILDER._reset_dir(WINDOWS_BUILDER.BUILD_ROOT)
            WINDOWS_BUILDER.build_portable_runtime(
                destination,
                runtime_source_dir=runtime_dir,
            )

            self.assertTrue((destination / "sharp-runtime" / "sharp-runtime.exe").exists())
            self.assertTrue((destination / "run-sharp.cmd").exists())


if __name__ == "__main__":
    unittest.main()
