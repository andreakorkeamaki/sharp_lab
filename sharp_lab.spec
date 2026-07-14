import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

if sys.platform == "darwin":
    from PyInstaller.building.osx import BUNDLE


datas = collect_data_files("sharp_lab")
hiddenimports = collect_submodules("webview")


a = Analysis(
    ["src/sharp_lab/__main__.py"],
    pathex=["src"],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [] if sys.platform == "darwin" else a.binaries,
    [] if sys.platform == "darwin" else a.datas,
    [],
    name="Sharp Lab",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    exclude_binaries=sys.platform == "darwin",
)

if sys.platform == "darwin":
    collected = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=True,
        name="Sharp Lab",
    )
    app = BUNDLE(
        collected,
        name="Sharp Lab.app",
        bundle_identifier="com.andreakorkeamaki.sharplab",
        info_plist={
            "CFBundleDisplayName": "Sharp Lab",
            "CFBundleShortVersionString": "0.2.0",
            "NSHighResolutionCapable": True,
        },
    )
