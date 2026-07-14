from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock


def load_build_runtime_module():
    module_path = Path(__file__).resolve().parents[1] / "scripts" / "build_ml_sharp_runtime.py"
    spec = importlib.util.spec_from_file_location("build_ml_sharp_runtime", module_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BuildMlSharpRuntimeTests(unittest.TestCase):
    def test_write_launchers_use_relocatable_standalone_runtime(self) -> None:
        module = load_build_runtime_module()

        with tempfile.TemporaryDirectory() as temp_dir:
            runtime_dir = Path(temp_dir)

            module.write_launchers(runtime_dir)

            windows_launcher = (runtime_dir / "run-sharp.cmd").read_text(encoding="utf-8")
            posix_launcher = (runtime_dir / "run-sharp").read_text(encoding="utf-8")

            self.assertIn('"%RUNTIME_DIR%\\sharp-runtime\\sharp-runtime.exe" %*', windows_launcher)
            self.assertNotIn(".venv", windows_launcher)
            self.assertIn('exec "$RUNTIME_DIR/sharp-runtime/sharp-runtime" "$@"', posix_launcher)
            self.assertNotIn(".venv", posix_launcher)

    def test_write_sbom_creates_cyclonedx_package_inventory(self) -> None:
        module = load_build_runtime_module()
        packages = [{"name": "torch", "version": "2.7.0"}, {"name": "sharp", "version": "1.0.0"}]

        with tempfile.TemporaryDirectory() as temp_dir:
            runtime_dir = Path(temp_dir)
            with mock.patch.object(
                module.subprocess,
                "run",
                return_value=SimpleNamespace(stdout=json.dumps(packages)),
            ) as subprocess_run:
                module.write_sbom(
                    Path("/build/python"),
                    runtime_dir,
                    "https://github.com/apple/ml-sharp.git",
                    "abc123",
                )

            subprocess_run.assert_called_once()
            payload = json.loads((runtime_dir / "sbom.cdx.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["bomFormat"], "CycloneDX")
            self.assertEqual([entry["name"] for entry in payload["components"]], ["sharp", "torch"])


if __name__ == "__main__":
    unittest.main()
