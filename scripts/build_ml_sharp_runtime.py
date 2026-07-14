from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

DEFAULT_REPO_URL = "https://github.com/apple/ml-sharp.git"
DEFAULT_REPO_REF = "1eaa046834b81852261262b41b0919f5c1efdd2e"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build a self-contained ml-sharp runtime for release bundles.")
    parser.add_argument("--runtime-dir", required=True, help="Directory where the runtime bundle should be written.")
    parser.add_argument("--repo-url", default=DEFAULT_REPO_URL, help="Git URL for the apple/ml-sharp source.")
    parser.add_argument("--repo-ref", default=DEFAULT_REPO_REF, help="Git ref or commit to check out.")
    parser.add_argument("--source-dir", help="Use a local ml-sharp checkout instead of cloning.")
    parser.add_argument("--torch-index-url", help="Optional PyTorch wheel index, for example a pinned CUDA index.")
    return parser.parse_args()


def run(command: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    command_env = os.environ.copy()
    if env:
        command_env.update(env)
    subprocess.run(command, cwd=cwd, env=command_env, check=True)


def clone_source(repo_url: str, repo_ref: str, source_dir: Path) -> None:
    run(["git", "clone", "--filter=blob:none", repo_url, str(source_dir)])
    run(["git", "checkout", repo_ref], cwd=source_dir)


def prepare_source_tree(args: argparse.Namespace) -> tuple[Path, bool]:
    if args.source_dir:
        return Path(args.source_dir).expanduser().resolve(), False

    temp_dir = Path(tempfile.mkdtemp(prefix="ml-sharp-source-"))
    source_dir = temp_dir / "ml-sharp"
    clone_source(args.repo_url, args.repo_ref, source_dir)
    return source_dir, True


def venv_python(venv_dir: Path) -> Path:
    if sys.platform == "win32":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def sharp_entrypoint(venv_dir: Path) -> Path:
    if sys.platform == "win32":
        return venv_dir / "Scripts" / "sharp.exe"
    return venv_dir / "bin" / "sharp"


def write_launchers(runtime_dir: Path) -> None:
    posix_launcher = runtime_dir / "run-sharp"
    posix_launcher.write_text(
        """#!/bin/sh
set -eu

RUNTIME_DIR="$(CDPATH= cd -- "$(dirname "$0")" && pwd)"
if [ -n "${SHARP_LAB_CACHE_DIR:-}" ]; then
  CACHE_ROOT="$SHARP_LAB_CACHE_DIR"
elif [ -n "${XDG_CACHE_HOME:-}" ]; then
  CACHE_ROOT="$XDG_CACHE_HOME/sharp-lab"
else
  CACHE_ROOT="$HOME/.cache/sharp-lab"
fi
export XDG_CACHE_HOME="$CACHE_ROOT"
export TORCH_HOME="$CACHE_ROOT/torch"
export MPLCONFIGDIR="$CACHE_ROOT/matplotlib"

exec "$RUNTIME_DIR/sharp-runtime/sharp-runtime" "$@"
""",
        encoding="utf-8",
    )
    posix_launcher.chmod(0o755)

    windows_launcher = runtime_dir / "run-sharp.cmd"
    windows_launcher.write_text(
        """@echo off
setlocal
set "RUNTIME_DIR=%~dp0"
if "%RUNTIME_DIR:~-1%"=="\\" set "RUNTIME_DIR=%RUNTIME_DIR:~0,-1%"
if not defined SHARP_LAB_CACHE_DIR (
  if defined LOCALAPPDATA (
    set "SHARP_LAB_CACHE_DIR=%LOCALAPPDATA%\\Sharp Lab\\Cache"
  ) else (
    set "SHARP_LAB_CACHE_DIR=%TEMP%\\Sharp Lab\\Cache"
  )
)
set "XDG_CACHE_HOME=%SHARP_LAB_CACHE_DIR%"
set "TORCH_HOME=%SHARP_LAB_CACHE_DIR%\\torch"
set "MPLCONFIGDIR=%SHARP_LAB_CACHE_DIR%\\matplotlib"

"%RUNTIME_DIR%\\sharp-runtime\\sharp-runtime.exe" %*
""",
        encoding="utf-8",
    )


def copy_runtime_metadata(
    source_dir: Path,
    runtime_dir: Path,
    repo_url: str,
    repo_ref: str,
    torch_index_url: str | None = None,
) -> None:
    licenses_dir = runtime_dir / "licenses"
    licenses_dir.mkdir(parents=True, exist_ok=True)
    for filename in ("LICENSE", "LICENSE_MODEL", "ACKNOWLEDGEMENTS", "README.md"):
        source_path = source_dir / filename
        if source_path.exists():
            shutil.copy2(source_path, licenses_dir / filename)

    build_info = {
        "repo_url": repo_url,
        "repo_ref": repo_ref,
        "source_dir": str(source_dir),
        "runtime_kind": "pyinstaller-onedir",
        "torch_index_url": torch_index_url,
    }
    (runtime_dir / "build-info.json").write_text(json.dumps(build_info, indent=2), encoding="utf-8")


def write_sbom(python_bin: Path, runtime_dir: Path, repo_url: str, repo_ref: str) -> None:
    """Write a portable CycloneDX inventory before the temporary build environment is removed."""
    completed = subprocess.run(
        [str(python_bin), "-m", "pip", "list", "--format=json"],
        check=True,
        capture_output=True,
        text=True,
    )
    packages = json.loads(completed.stdout)
    components = [
        {
            "type": "library",
            "name": package["name"],
            "version": package["version"],
            "purl": f"pkg:pypi/{package['name'].lower().replace('_', '-')}@{package['version']}",
        }
        for package in sorted(packages, key=lambda item: item["name"].lower())
    ]
    payload = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "component": {
                "type": "application",
                "name": "sharp-runtime",
                "version": repo_ref,
                "externalReferences": [{"type": "vcs", "url": repo_url}],
            }
        },
        "components": components,
    }
    (runtime_dir / "sbom.cdx.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")


def build_runtime(
    source_dir: Path,
    runtime_dir: Path,
    repo_url: str,
    repo_ref: str,
    torch_index_url: str | None = None,
) -> None:
    if runtime_dir.exists():
        shutil.rmtree(runtime_dir)
    runtime_dir.mkdir(parents=True)

    venv_dir = runtime_dir / ".build-venv"
    cache_dir = runtime_dir / ".build-cache"
    build_env = {
        "PIP_CACHE_DIR": str(cache_dir / "pip"),
        "MPLCONFIGDIR": str(cache_dir / "matplotlib"),
        "PYINSTALLER_CONFIG_DIR": str(cache_dir / "pyinstaller"),
        "XDG_CACHE_HOME": str(cache_dir / "xdg"),
    }
    run([sys.executable, "-m", "venv", "--copies", str(venv_dir)])
    python_bin = venv_python(venv_dir)

    run([str(python_bin), "-m", "pip", "install", "--upgrade", "pip"], env=build_env)
    run(
        [str(python_bin), "-m", "pip", "install", "-r", "requirements.txt"],
        cwd=source_dir,
        env=build_env,
    )
    run([str(python_bin), "-m", "pip", "install", str(source_dir)], env=build_env)
    if torch_index_url:
        run(
            [
                str(python_bin),
                "-m",
                "pip",
                "install",
                "--upgrade",
                "--force-reinstall",
                "torch",
                "torchvision",
                "--index-url",
                torch_index_url,
            ],
            env=build_env,
        )
    run([str(python_bin), "-m", "pip", "install", "pyinstaller>=6.0"], env=build_env)
    run([str(sharp_entrypoint(venv_dir)), "--help"], env=build_env)
    write_sbom(python_bin, runtime_dir, repo_url, repo_ref)

    bootstrap = runtime_dir / "sharp_bootstrap.py"
    bootstrap.write_text(
        """from sharp.cli import main_cli

if __name__ == "__main__":
    main_cli()
""",
        encoding="utf-8",
    )
    dist_dir = runtime_dir / ".pyinstaller-dist"
    work_dir = runtime_dir / ".pyinstaller-work"
    run(
        [
            str(python_bin),
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onedir",
            "--name",
            "sharp-runtime",
            "--distpath",
            str(dist_dir),
            "--workpath",
            str(work_dir),
            "--specpath",
            str(work_dir),
            "--collect-all",
            "sharp",
            "--collect-all",
            "torch",
            "--collect-all",
            "torchvision",
            "--collect-all",
            "scipy",
            "--collect-all",
            "plyfile",
            str(bootstrap),
        ],
        env=build_env,
    )
    shutil.move(str(dist_dir / "sharp-runtime"), str(runtime_dir / "sharp-runtime"))
    shutil.rmtree(venv_dir)
    shutil.rmtree(dist_dir, ignore_errors=True)
    shutil.rmtree(work_dir, ignore_errors=True)
    shutil.rmtree(cache_dir, ignore_errors=True)
    bootstrap.unlink(missing_ok=True)
    write_launchers(runtime_dir)
    copy_runtime_metadata(
        source_dir,
        runtime_dir,
        repo_url=repo_url,
        repo_ref=repo_ref,
        torch_index_url=torch_index_url,
    )
    launcher = runtime_dir / ("run-sharp.cmd" if sys.platform == "win32" else "run-sharp")
    if sys.platform == "win32":
        run(["cmd.exe", "/c", str(launcher), "--help"], cwd=runtime_dir)
    else:
        run([str(launcher), "--help"], cwd=runtime_dir)


def main() -> int:
    args = parse_args()
    runtime_dir = Path(args.runtime_dir).expanduser().resolve()
    source_dir, should_cleanup = prepare_source_tree(args)

    try:
        build_runtime(
            source_dir,
            runtime_dir,
            repo_url=args.repo_url,
            repo_ref=args.repo_ref,
            torch_index_url=args.torch_index_url,
        )
    finally:
        if should_cleanup:
            shutil.rmtree(source_dir.parent, ignore_errors=True)

    print(runtime_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
