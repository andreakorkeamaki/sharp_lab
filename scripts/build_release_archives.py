from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import zipfile


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build signed-ready Sharp Lab release archives.")
    parser.add_argument("--dist-dir", default="dist")
    parser.add_argument("--runtime-dir", default="runtime")
    parser.add_argument("--platform-slug", required=True, help="macos-arm64 or windows-x64")
    parser.add_argument("--os-name", required=True, choices=("macos", "windows"))
    parser.add_argument("--ref-name", required=True)
    parser.add_argument("--ref-type", default="tag")
    parser.add_argument("--repository", required=True)
    parser.add_argument("--blender-addon", help="Optional platform add-on zip already built in dist/.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--prepare-app",
        action="store_true",
        help="Create the runtime archive and inject runtime/manifest before macOS code signing.",
    )
    modes.add_argument(
        "--package-only",
        action="store_true",
        help="Reuse the prepared runtime archive and signed app without mutating its contents.",
    )
    return parser.parse_args()


def sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_zip(source_root: Path, archive_path: Path, arc_root: Path | None = None) -> None:
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        for path in sorted(source_root.rglob("*")):
            relative = path.relative_to(source_root)
            archive_name = (arc_root / relative if arc_root else relative).as_posix()
            if path.is_symlink():
                info = zipfile.ZipInfo(archive_name)
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(info, os.readlink(path))
            elif path.is_file():
                archive.write(path, arcname=archive_name)


def write_macos_release_zip(source_root: Path, archive_path: Path) -> None:
    """Use ditto so notarization tickets, resource forks, and executable modes survive packaging."""
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    archive_path.unlink(missing_ok=True)
    subprocess.run(
        ["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(source_root), str(archive_path)],
        check=True,
    )


def copy_common_files(destination: Path) -> None:
    for filename in ("README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "sharp_lab.example.json"):
        source = Path(filename)
        if source.exists():
            shutil.copy2(source, destination / source.name)


def release_url(repository: str, ref_name: str, filename: str, ref_type: str) -> str | None:
    if ref_type != "tag":
        return None
    return f"https://github.com/{repository}/releases/download/{ref_name}/{filename}"


def write_manifest(
    path: Path,
    *,
    build_flavor: str,
    runtime_url: str | None,
    runtime_sha256: str,
    blender_url: str | None,
    blender_sha256: str | None,
    args: argparse.Namespace,
) -> None:
    payload = {
        "build_flavor": build_flavor,
        "runtime_install_mode": "archive",
        "runtime_archive_url": runtime_url,
        "runtime_archive_sha256": runtime_sha256,
        "sharp_source_url": "https://github.com/apple/ml-sharp/archive/1eaa046834b81852261262b41b0919f5c1efdd2e.zip",
        "sharp_repo_url": "https://github.com/apple/ml-sharp.git",
        "sharp_repo_ref": "1eaa046834b81852261262b41b0919f5c1efdd2e",
        "model_url": "https://ml-site.cdn-apple.com/models/sharp/sharp_2572gikvuh.pt",
        "blender_addon_url": blender_url,
        "blender_addon_sha256": blender_sha256,
        "release_repository": args.repository,
        "release_version": args.ref_name,
        "studio_path": "/studio",
        "setup_path": "/setup",
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def prepare_app_bundle(
    release_root: Path,
    *,
    include_runtime: bool,
    manifest: dict[str, object],
    dist_dir: Path,
    runtime_dir: Path,
    os_name: str,
) -> None:
    release_root.mkdir(parents=True, exist_ok=True)
    copy_common_files(release_root)
    if os_name == "macos":
        source_app = dist_dir / "Sharp Lab.app"
        if not source_app.is_dir():
            raise FileNotFoundError(f"PyInstaller did not produce {source_app}.")
        target_app = release_root / source_app.name
        shutil.copytree(source_app, target_app, symlinks=True)
        resources = target_app / "Contents" / "Resources"
        resources.mkdir(parents=True, exist_ok=True)
        if include_runtime:
            target_runtime = resources / "runtime"
            if not target_runtime.exists():
                shutil.copytree(runtime_dir, target_runtime, symlinks=True)
        (resources / "sharp_lab.release.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return

    source_executable = dist_dir / "Sharp Lab.exe"
    if not source_executable.is_file():
        raise FileNotFoundError(f"PyInstaller did not produce {source_executable}.")
    shutil.copy2(source_executable, release_root / source_executable.name)
    if include_runtime:
        shutil.copytree(runtime_dir, release_root / "runtime", symlinks=True)
    (release_root / "sharp_lab.release.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def main() -> int:
    args = parse_args()
    dist_dir = Path(args.dist_dir).resolve()
    runtime_dir = Path(args.runtime_dir).resolve()
    if not runtime_dir.is_dir():
        raise FileNotFoundError(f"Runtime directory not found: {runtime_dir}")

    runtime_asset_name = f"sharp-lab-runtime-{args.platform_slug}-{args.ref_name}.zip"
    runtime_archive = dist_dir / runtime_asset_name
    if args.package_only:
        if not runtime_archive.is_file():
            raise FileNotFoundError(f"Prepared runtime archive not found: {runtime_archive}")
    else:
        runtime_staging = dist_dir / f".runtime-{args.platform_slug}"
        shutil.rmtree(runtime_staging, ignore_errors=True)
        shutil.copytree(runtime_dir, runtime_staging / "runtime", symlinks=True)
        write_zip(runtime_staging, runtime_archive)
        shutil.rmtree(runtime_staging)
    runtime_sha256 = sha256_path(runtime_archive)
    runtime_url = release_url(args.repository, args.ref_name, runtime_asset_name, args.ref_type)
    sbom_source = runtime_dir / "sbom.cdx.json"
    sbom_asset = dist_dir / f"sharp-lab-runtime-{args.platform_slug}-{args.ref_name}-sbom.cdx.json"
    if sbom_source.is_file():
        shutil.copy2(sbom_source, sbom_asset)

    blender_path = Path(args.blender_addon).resolve() if args.blender_addon else None
    blender_sha256 = sha256_path(blender_path) if blender_path and blender_path.exists() else None
    blender_url = (
        release_url(args.repository, args.ref_name, blender_path.name, args.ref_type)
        if blender_path and blender_path.exists()
        else None
    )

    scratch_manifest = dist_dir / f".sharp-lab-manifest-{args.platform_slug}.json"
    write_manifest(
        scratch_manifest,
        build_flavor="full",
        runtime_url=runtime_url,
        runtime_sha256=runtime_sha256,
        blender_url=blender_url,
        blender_sha256=blender_sha256,
        args=args,
    )
    manifest = json.loads(scratch_manifest.read_text(encoding="utf-8"))
    scratch_manifest.unlink()

    if args.prepare_app:
        if args.os_name != "macos":
            raise RuntimeError("--prepare-app is only needed for the signed macOS app bundle.")
        source_app = dist_dir / "Sharp Lab.app"
        if not source_app.is_dir():
            raise FileNotFoundError(f"PyInstaller did not produce {source_app}.")
        resources = source_app / "Contents" / "Resources"
        resources.mkdir(parents=True, exist_ok=True)
        bundled_runtime = resources / "runtime"
        shutil.rmtree(bundled_runtime, ignore_errors=True)
        shutil.copytree(runtime_dir, bundled_runtime, symlinks=True)
        (resources / "sharp_lab.release.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        print(runtime_archive)
        print(source_app)
        return 0

    if args.package_only and args.os_name == "macos":
        prepared_resources = dist_dir / "Sharp Lab.app" / "Contents" / "Resources"
        if not (prepared_resources / "runtime").is_dir() or not (prepared_resources / "sharp_lab.release.json").is_file():
            raise RuntimeError("The macOS app must be prepared before signing and --package-only.")

    asset_stem = f"sharp-lab-{args.platform_slug}-{args.ref_name}"
    release_root = dist_dir / asset_stem
    archive_path = dist_dir / f"{asset_stem}.zip"
    shutil.rmtree(release_root, ignore_errors=True)
    prepare_app_bundle(
        release_root,
        include_runtime=True,
        manifest=manifest,
        dist_dir=dist_dir,
        runtime_dir=runtime_dir,
        os_name=args.os_name,
    )
    if args.os_name == "macos":
        write_macos_release_zip(release_root, archive_path)
    else:
        write_zip(release_root, archive_path, arc_root=Path(asset_stem))
    built_archives: list[Path] = [runtime_archive, archive_path]

    checksums = dist_dir / f"SHA256SUMS-{args.platform_slug}.txt"
    checksum_targets = [*built_archives]
    if sbom_asset.is_file():
        checksum_targets.append(sbom_asset)
    if blender_path and blender_path.exists():
        checksum_targets.append(blender_path)
    checksums.write_text(
        "".join(f"{sha256_path(path)}  {path.name}\n" for path in checksum_targets),
        encoding="utf-8",
    )
    printable_paths = [*built_archives]
    if sbom_asset.is_file():
        printable_paths.append(sbom_asset)
    printable_paths.append(checksums)
    for path in printable_paths:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
