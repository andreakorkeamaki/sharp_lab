from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Smoke-test a built Sharp Lab release archive.")
    parser.add_argument("archive")
    parser.add_argument("--os-name", required=True, choices=("macos", "windows"))
    parser.add_argument("--expect-runtime", action="store_true")
    return parser.parse_args()


def extract_archive(archive: Path, destination: Path, os_name: str) -> None:
    if os_name == "macos":
        subprocess.run(["ditto", "-x", "-k", str(archive), str(destination)], check=True)
        return
    with zipfile.ZipFile(archive) as handle:
        handle.extractall(destination)


def find_release_root(destination: Path) -> Path:
    children = [path for path in destination.iterdir() if path.is_dir()]
    if len(children) != 1:
        raise RuntimeError(f"Expected one release root, found {len(children)}.")
    return children[0]


def run_help(command: list[str], cwd: Path) -> None:
    process = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=60, check=False)
    if process.returncode != 0:
        output = process.stderr.strip() or process.stdout.strip()
        raise RuntimeError(f"Smoke command failed ({process.returncode}): {output}")


def main() -> int:
    args = parse_args()
    archive = Path(args.archive).resolve()
    if not archive.is_file():
        raise FileNotFoundError(archive)

    with tempfile.TemporaryDirectory(prefix="sharp-lab-smoke-") as temp_dir_name:
        destination = Path(temp_dir_name)
        extract_archive(archive, destination, args.os_name)
        root = find_release_root(destination)
        for required in ("README.md", "LICENSE", "THIRD_PARTY_NOTICES.md"):
            if not (root / required).is_file():
                raise RuntimeError(f"Release is missing {required}.")

        if args.os_name == "macos":
            app = root / "Sharp Lab.app"
            executable = app / "Contents" / "MacOS" / "Sharp Lab"
            manifest_path = app / "Contents" / "Resources" / "sharp_lab.release.json"
            runtime = app / "Contents" / "Resources" / "runtime"
            run_help([str(executable), "--help"], cwd=executable.parent)
        else:
            executable = root / "Sharp Lab.exe"
            manifest_path = root / "sharp_lab.release.json"
            runtime = root / "runtime"
            run_help([str(executable), "--help"], cwd=root)

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not manifest.get("runtime_archive_sha256"):
            raise RuntimeError("Release manifest does not contain a runtime SHA-256.")
        if args.expect_runtime:
            if not runtime.is_dir():
                raise RuntimeError("Full release is missing its runtime.")
            if not (runtime / "sbom.cdx.json").is_file():
                raise RuntimeError("Full release runtime is missing its CycloneDX SBOM.")
            launcher = runtime / ("run-sharp.cmd" if args.os_name == "windows" else "run-sharp")
            command = ["cmd.exe", "/c", str(launcher), "--help"] if args.os_name == "windows" else [str(launcher), "--help"]
            run_help(command, cwd=runtime)
        elif runtime.exists():
            raise RuntimeError("Lite release unexpectedly contains the full runtime.")

    print(f"smoke test passed: {archive.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
