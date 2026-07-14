# Sharp Lab

Sharp Lab is a local desktop workflow around [Apple SHARP](https://github.com/apple/ml-sharp). It turns an image or folder of images into Gaussian-splat PLY files, tracks every run, previews the result offline, and exports edited or lighter copies.

Sharp Lab does not contain its own ML model. It runs the pinned Apple `sharp predict` CLI locally through PyTorch and keeps the generated artifacts in a user-controlled workspace.

## What is included

- Desktop Studio and browser fallback
- real automatic device selection through Apple SHARP: CUDA, then MPS, then CPU
- asynchronous job queue with persistent status, live logs, cancellation, and recovery-friendly manifests
- offline Three.js and Spark viewer; no runtime CDN dependency
- image picker, drag and drop, or direct local path input
- run history and streamed/byte-range artifact delivery
- orientation export that updates PLY positions and Gaussian quaternions
- importance-aware PLY pruning with spatial coverage
- portable `.splat` export
- Blender add-on that parses and preserves Gaussian scale, rotation, color, and opacity attributes and builds an instanced ellipsoid preview
- signing-aware release workflow for supported architectures, checksums, CycloneDX runtime SBOM, and clean-archive smoke tests

## Model license

The Sharp Lab source is MIT licensed. Apple’s SHARP checkpoint has a separate [Apple Machine Learning Research Model License](https://github.com/apple/ml-sharp/blob/1eaa046834b81852261262b41b0919f5c1efdd2e/LICENSE_MODEL).

The model is restricted to non-commercial research use and is not licensed for product or commercial service development. Sharp Lab displays this restriction and requires explicit acceptance before it downloads or uses the checkpoint. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Recommended downloads

The download page is built from `docs/` and points to one recommended full package per platform:

- `sharp-lab-macos-arm64-<tag>.zip` for Apple Silicon
- `sharp-lab-windows-x64-<tag>.zip` for 64-bit Windows

Runtime-only, Python, Blender, checksum, and runtime-SBOM files remain available as advanced assets on GitHub Releases. Intel Macs are intentionally not advertised: Apple SHARP pins PyTorch 2.8, whose published macOS wheels are ARM64-only.

Tagged macOS releases use Developer ID signing and notarization when all Apple secrets are configured; otherwise CI applies an ad-hoc signature and labels the result as an unsigned preview in the release notes. Windows uses Authenticode when its certificate secrets are configured and is otherwise published unsigned. This keeps downloadable test builds available without presenting them as notarized production binaries.

## Source installation

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .[dev]
sharp-lab desktop
```

Useful CLI commands:

```bash
sharp-lab sharp status
sharp-lab sharp license-status
sharp-lab sharp accept-model-license --yes
sharp-lab sharp predict --input /path/to/image.jpg
sharp-lab sharp predict --input /path/to/images --device mps
sharp-lab sharp runs
sharp-lab studio
sharp-lab desktop
```

The old discovery/preprocess/export experiment is no longer exposed by the public CLI. The Studio and `sharp predict` now share one run model and one output workspace.

## Configuration

Sharp Lab reads `sharp_lab.toml` or `sharp_lab.json`. The default configuration is local-only:

```toml
[paths]
workspace = "./workspace"
runs = "./workspace/runs"

[sharp]
executable = "./runtime/run-sharp"
checkpoint = "./models/sharp_2572gikvuh.pt"
default_device = "auto"

[web]
host = "127.0.0.1"
port = 4173
allow_remote = false
```

`auto` delegates device choice to Apple SHARP. A non-loopback server binding is rejected unless `web.allow_remote` is explicitly enabled. The write API also checks request origin and JSON size.

When launched from a signed macOS `.app`, mutable data is written to `~/Library/Application Support/Sharp Lab`; on Windows it is written below `%LOCALAPPDATA%\Sharp Lab`. Application and runtime bundles remain unchanged.

## Run layout

```text
workspace/runs/<run-id>/
├── run.json
├── sharp.log
└── output/
    ├── source.ply
    ├── source-oriented-....ply
    ├── source-decimated-....ply
    └── source.splat
```

`run.json` is written atomically and records queued, running, completed, failed, cancelled, or interrupted state. Only one inference runs at a time so multiple UI requests do not contend for the GPU.

## Blender

The add-on no longer treats a SHARP file as a generic mesh-only PLY. It parses the SHARP Gaussian schema and stores:

- `sharp_scale`
- `sharp_rotation`
- `sharp_euler`
- `sharp_color`
- `sharp_opacity`

Geometry Nodes use those attributes for an anisotropic ellipsoid preview. This preserves and exposes the Gaussian data, but it is still a Blender preview representation rather than a photorealistic replacement for a dedicated Gaussian rasterizer.

The add-on uses the same automatic device behavior and requires model-license acceptance before first-time model setup.

## Development and verification

```bash
python -m unittest discover -s tests -v
python -m compileall -q src scripts blender_addon
node --check src/sharp_lab/ui/static/app.js
node --check src/sharp_lab/ui/static/setup.js
```

CI runs the tests on Python 3.9, 3.11, and 3.12. Tagged release jobs additionally:

1. build a relocatable PyInstaller Apple SHARP runtime;
2. build Apple Silicon and Windows desktop packages;
3. when certificates are configured, sign the embedded runtime before signing/notarizing the complete macOS app and sign both Windows executables; otherwise produce the explicitly unsigned preview described above;
4. produce SHA-256 checksum files;
5. extract the full archives into fresh temporary directories;
6. run application and runtime smoke checks from the moved locations.

## Project layout

```text
src/sharp_lab/                 application, runtime integration, PLY tools, local server
src/sharp_lab/ui/static/       offline Studio and setup UI
blender_addon/                 Blender integration
scripts/                       runtime, archive, add-on, and smoke-test builders
docs/                          download landing page
tests/                         unit and integration-style tests with fake runtimes
```
