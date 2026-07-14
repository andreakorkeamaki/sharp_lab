from __future__ import annotations

from array import array
from dataclasses import dataclass
import math
import os
from pathlib import Path
import platform
import shutil
import struct
import sys
import tempfile
import threading
from typing import Iterable
import zipfile

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, PointerProperty, StringProperty
from bpy.types import AddonPreferences, Operator, Panel, PropertyGroup
from bpy_extras.io_utils import ImportHelper


_ADDON_DIR = Path(__file__).resolve().parent
_ADDON_PARENT_DIR = _ADDON_DIR.parent
_VENDOR_DIR = _ADDON_DIR / "vendor"
_BUNDLED_RUNTIME_DIR = _ADDON_DIR / "runtime_template"
parent_path = str(_ADDON_PARENT_DIR)
if parent_path not in sys.path:
    sys.path.insert(0, parent_path)
if _VENDOR_DIR.exists():
    vendor_path = str(_VENDOR_DIR)
    if vendor_path not in sys.path:
        sys.path.insert(0, vendor_path)

from sharp_lab.downloads import ProgressCallback, download_to_path  # noqa: E402
from sharp_lab.sharp.integration import DEFAULT_MODEL_FILENAME, SharpIntegrationService  # noqa: E402


bl_info = {
    "name": "Sharp Lab",
    "author": "Andrea Korkeamaki",
    "version": (0, 2, 0),
    "blender": (4, 0, 0),
    "location": "View3D > Sidebar > Sharp Lab",
    "description": "Run Apple SHARP and import preserved Gaussian attributes with an ellipsoid preview.",
    "category": "Import-Export",
}


_MODEL_DOWNLOAD_STATE = {
    "lock": threading.Lock(),
    "active": False,
    "message": "",
    "downloaded": 0,
    "total": None,
    "percent": 0.0,
    "error": "",
    "result_path": "",
    "runtime_path": "",
    "executable_path": "",
}

_RELEASE_REPOSITORY = "andreakorkeamaki/sharp_lab"
_MODEL_LICENSE_URL = (
    "https://github.com/apple/ml-sharp/blob/"
    "1eaa046834b81852261262b41b0919f5c1efdd2e/LICENSE_MODEL"
)
_SH_C0 = 0.28209479177387814
_PLY_STRUCT_CODES = {
    "char": "b",
    "uchar": "B",
    "int8": "b",
    "uint8": "B",
    "short": "h",
    "ushort": "H",
    "int16": "h",
    "uint16": "H",
    "int": "i",
    "uint": "I",
    "int32": "i",
    "uint32": "I",
    "float": "f",
    "float32": "f",
    "double": "d",
    "float64": "d",
}


def _addon_name() -> str:
    return __package__ or "sharp_lab_blender"


def _addon_prefs(context: bpy.types.Context) -> "SharpLabAddonPreferences":
    return context.preferences.addons[_addon_name()].preferences


def _workspace_root(raw_path: str) -> Path:
    root = Path(raw_path).expanduser()
    return root.resolve() if raw_path.strip() else (Path.home() / "sharp_lab_blender").resolve()


def _runs_dir(workspace_root: Path) -> Path:
    return workspace_root / "runs"


def _runtime_root(workspace_root: Path) -> Path:
    return workspace_root / "runtime"


def _report_lines(message: str) -> list[str]:
    return [line.strip() for line in message.splitlines() if line.strip()]


@dataclass(frozen=True)
class _RunResult:
    run_id: str
    ply_path: Path


@dataclass(frozen=True)
class _GaussianPlyData:
    count: int
    positions: array
    scales: array
    rotations: array
    eulers: array
    colors: array
    opacities: array


def _set_model_download_state(**updates: object) -> None:
    with _MODEL_DOWNLOAD_STATE["lock"]:
        _MODEL_DOWNLOAD_STATE.update(updates)


def _get_model_download_state() -> dict[str, object]:
    with _MODEL_DOWNLOAD_STATE["lock"]:
        return dict(_MODEL_DOWNLOAD_STATE)


def _reset_model_download_state() -> None:
    _set_model_download_state(
        active=False,
        message="",
        downloaded=0,
        total=None,
        percent=0.0,
        error="",
        result_path="",
        runtime_path="",
        executable_path="",
    )


def _runtime_executable_name() -> str:
    return "run-sharp.exe" if os.name == "nt" else "run-sharp"


def _runtime_executable_candidates(runtime_dir: Path) -> list[Path]:
    if os.name == "nt":
        names = ("run-sharp.exe", "run-sharp.bat", "run-sharp.cmd")
    else:
        names = ("run-sharp",)
    return [runtime_dir / name for name in names]


def _runtime_executable_path(runtime_dir: Path) -> Path:
    candidates = _runtime_executable_candidates(runtime_dir)
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


def _runtime_checkpoint_path(runtime_dir: Path) -> Path:
    return runtime_dir / "models" / DEFAULT_MODEL_FILENAME


def _configured_runtime_path(prefs: "SharpLabAddonPreferences") -> Path:
    if prefs.executable_path.strip():
        return Path(prefs.executable_path).expanduser()
    return _runtime_executable_path(_runtime_root(_workspace_root(prefs.workspace_path)))


def _configured_checkpoint_path(prefs: "SharpLabAddonPreferences") -> Path:
    if prefs.checkpoint_path.strip():
        return Path(prefs.checkpoint_path).expanduser()
    if prefs.executable_path.strip():
        return Path(prefs.executable_path).expanduser().parent / "models" / DEFAULT_MODEL_FILENAME
    return _runtime_checkpoint_path(_runtime_root(_workspace_root(prefs.workspace_path)))


def _setup_status(prefs: "SharpLabAddonPreferences") -> dict[str, object]:
    runtime_path = _configured_runtime_path(prefs)
    checkpoint_path = _configured_checkpoint_path(prefs)
    runtime_ready = runtime_path.exists()
    checkpoint_ready = checkpoint_path.exists()
    return {
        "runtime_path": runtime_path,
        "checkpoint_path": checkpoint_path,
        "bundled_runtime": _bundled_runtime_available(),
        "runtime_ready": runtime_ready,
        "checkpoint_ready": checkpoint_ready,
        "setup_complete": runtime_ready and checkpoint_ready,
    }


def _set_setup_completed(prefs: "SharpLabAddonPreferences", completed: bool) -> None:
    prefs.setup_completed = completed


def _bundled_runtime_available() -> bool:
    return any(candidate.exists() for candidate in _runtime_executable_candidates(_BUNDLED_RUNTIME_DIR))


def _addon_version_tag() -> str:
    return "v" + ".".join(str(part) for part in bl_info["version"])


def _runtime_platform_slug() -> str:
    if os.name == "nt":
        return "windows-x64"
    machine = platform.machine().lower()
    return "macos-arm64" if machine in {"arm64", "aarch64"} else "macos-x64"


def _release_runtime_archive_url() -> str:
    tag = _addon_version_tag()
    platform_slug = _runtime_platform_slug()
    filename = f"sharp-lab-runtime-{platform_slug}-{tag}.zip"
    return f"https://github.com/{_RELEASE_REPOSITORY}/releases/download/{tag}/{filename}"


def _safe_extract_zip(archive_path: Path, destination: Path) -> None:
    with zipfile.ZipFile(archive_path) as archive:
        destination = destination.resolve()
        for member in archive.infolist():
            target = (destination / member.filename).resolve()
            if target != destination and destination not in target.parents:
                raise RuntimeError(f"Unsafe runtime archive member path: {member.filename}")
        archive.extractall(destination)


def _find_runtime_dir(extract_dir: Path) -> Path:
    direct = extract_dir / "runtime"
    if direct.is_dir():
        return direct
    addon_template = extract_dir / "sharp_lab_blender" / "runtime_template"
    if addon_template.is_dir():
        return addon_template

    candidates = [
        path
        for path in extract_dir.rglob("*")
        if path.is_dir() and path.name in {"runtime", "runtime_template"}
    ]
    if not candidates:
        raise RuntimeError("The downloaded SHARP runtime archive did not contain a runtime folder.")
    return sorted(candidates, key=lambda path: len(path.parts))[0]


def _install_runtime_from_release_archive(
    runtime_dir: Path,
    progress_callback: ProgressCallback | None = None,
) -> Path:
    workspace_root = runtime_dir.parent
    staging_dir = workspace_root / "runtime.installing"
    workspace_root.mkdir(parents=True, exist_ok=True)
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)

    with tempfile.TemporaryDirectory(dir=workspace_root) as temp_dir_name:
        temp_dir = Path(temp_dir_name)
        archive_path = temp_dir / "runtime.zip"
        extract_dir = temp_dir / "extract"
        extract_dir.mkdir(parents=True, exist_ok=True)

        download_to_path(_release_runtime_archive_url(), archive_path, progress_callback=progress_callback)
        _safe_extract_zip(archive_path, extract_dir)
        runtime_source = _find_runtime_dir(extract_dir)
        shutil.copytree(runtime_source, staging_dir)

    if runtime_dir.exists():
        shutil.rmtree(runtime_dir, ignore_errors=True)
    staging_dir.replace(runtime_dir)
    _repair_posix_runtime_permissions(runtime_dir)
    return runtime_dir.resolve()


def _runtime_is_portable(runtime_dir: Path) -> bool:
    if os.name == "nt":
        launcher = runtime_dir / "run-sharp.cmd"
        standalone = runtime_dir / "sharp-runtime" / "sharp-runtime.exe"
        if launcher.exists() and standalone.exists():
            return True
        python_exe = runtime_dir / "python" / "tools" / "python.exe"
        if not launcher.exists() or not python_exe.exists():
            return False
        try:
            launcher_text = launcher.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        return r"%PYTHON_DIR%\tools\python.exe" in launcher_text

    launcher = runtime_dir / "run-sharp"
    standalone = runtime_dir / "sharp-runtime" / "sharp-runtime"
    return launcher.exists() and standalone.exists()


def _repair_posix_runtime_permissions(runtime_dir: Path) -> None:
    if os.name == "nt":
        return

    for launcher in _runtime_executable_candidates(runtime_dir):
        if launcher.exists():
            launcher.chmod(0o755)

    standalone_dir = runtime_dir / "sharp-runtime"
    if standalone_dir.exists():
        for path in standalone_dir.rglob("*"):
            if path.is_file() and (path.name == "sharp-runtime" or path.suffix in {"", ".dylib", ".so"}):
                path.chmod(path.stat().st_mode | 0o111)


def _install_or_copy_runtime_template(
    runtime_dir: Path,
    progress_callback: ProgressCallback | None = None,
) -> Path:
    workspace_root = runtime_dir.parent
    staging_dir = workspace_root / "runtime.installing"
    workspace_root.mkdir(parents=True, exist_ok=True)
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)

    if _bundled_runtime_available():
        shutil.copytree(_BUNDLED_RUNTIME_DIR, staging_dir)
        if runtime_dir.exists():
            shutil.rmtree(runtime_dir, ignore_errors=True)
        staging_dir.replace(runtime_dir)
        _repair_posix_runtime_permissions(runtime_dir)
        return runtime_dir.resolve()

    return _install_runtime_from_release_archive(runtime_dir, progress_callback=progress_callback)


def _ensure_workspace_runtime(
    context: bpy.types.Context,
    progress_callback: ProgressCallback | None = None,
) -> Path:
    prefs = _addon_prefs(context)
    configured_executable = Path(prefs.executable_path).expanduser() if prefs.executable_path.strip() else None
    if configured_executable is not None and configured_executable.exists():
        runtime_dir = configured_executable.parent.resolve()
        _repair_posix_runtime_permissions(runtime_dir)
        prefs.executable_path = str(configured_executable.resolve())
        checkpoint_path = _configured_checkpoint_path(prefs)
        if checkpoint_path.exists():
            prefs.checkpoint_path = str(checkpoint_path.resolve())
        return runtime_dir

    workspace_root = _workspace_root(prefs.workspace_path)
    runtime_dir = _runtime_root(workspace_root)
    runtime_executable = _runtime_executable_path(runtime_dir)
    if runtime_executable.exists() and _runtime_is_portable(runtime_dir):
        _repair_posix_runtime_permissions(runtime_dir)
        prefs.executable_path = str(runtime_executable)
        checkpoint_path = _runtime_checkpoint_path(runtime_dir)
        if checkpoint_path.exists():
            prefs.checkpoint_path = str(checkpoint_path)
        return runtime_dir

    runtime_dir = _install_or_copy_runtime_template(runtime_dir, progress_callback=progress_callback)

    runtime_executable = _runtime_executable_path(runtime_dir)
    prefs.executable_path = str(runtime_executable)
    checkpoint_path = _runtime_checkpoint_path(runtime_dir)
    if checkpoint_path.exists():
        prefs.checkpoint_path = str(checkpoint_path)
    return runtime_dir


def _build_service(context: bpy.types.Context, ensure_runtime: bool = False) -> SharpIntegrationService:
    prefs = _addon_prefs(context)
    workspace_root = _workspace_root(prefs.workspace_path)
    runs_dir = _runs_dir(workspace_root)
    runs_dir.mkdir(parents=True, exist_ok=True)

    executable = Path(prefs.executable_path).expanduser() if prefs.executable_path.strip() else None
    if ensure_runtime and (executable is None or not executable.exists()):
        runtime_dir = _ensure_workspace_runtime(context)
        executable = _runtime_executable_path(runtime_dir)
    checkpoint = Path(prefs.checkpoint_path).expanduser() if prefs.checkpoint_path.strip() else None
    return SharpIntegrationService(
        runs_dir=runs_dir,
        executable=executable,
        checkpoint=checkpoint,
        default_device=prefs.default_device,
    )


def _build_download_service(executable: Path, checkpoint: Path | None, default_device: str) -> SharpIntegrationService:
    return SharpIntegrationService(
        runs_dir=None,
        executable=executable,
        checkpoint=checkpoint,
        default_device=default_device,
    )


def _ensure_model_checkpoint(
    context: bpy.types.Context,
    progress_callback=None,
) -> Path:
    prefs = _addon_prefs(context)
    runtime_dir = _ensure_workspace_runtime(context, progress_callback=progress_callback)
    checkpoint = _configured_checkpoint_path(prefs)
    if checkpoint.exists():
        prefs.checkpoint_path = str(checkpoint.resolve())
        _set_setup_completed(prefs, True)
        return checkpoint.resolve()

    if not prefs.accept_model_license:
        raise RuntimeError(
            "Accept the Apple SHARP non-commercial research model license in Add-on Preferences before downloading."
        )

    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    prefs.checkpoint_path = str(checkpoint)
    executable = _configured_runtime_path(prefs)
    service = _build_download_service(executable, checkpoint, prefs.default_device)
    downloaded = service.download_default_checkpoint(progress_callback=progress_callback)
    prefs.checkpoint_path = str(downloaded)
    _set_setup_completed(prefs, True)
    return downloaded


def _read_gaussian_ply(filepath: Path) -> _GaussianPlyData | None:
    with filepath.open("rb") as handle:
        first_line = handle.readline()
        if first_line.rstrip(b"\r\n") != b"ply":
            raise RuntimeError(f"Not a valid PLY file: {filepath.name}")

        format_name = ""
        vertex_count = 0
        current_element = ""
        properties: list[tuple[str, str]] = []
        while True:
            raw_line = handle.readline()
            if not raw_line:
                raise RuntimeError("PLY header is truncated.")
            line = raw_line.decode("ascii").strip()
            parts = line.split()
            if not parts:
                continue
            if parts[0] == "format" and len(parts) >= 2:
                format_name = parts[1]
            elif parts[0] == "element" and len(parts) == 3:
                current_element = parts[1]
                if current_element == "vertex":
                    vertex_count = int(parts[2])
            elif parts[0] == "property" and current_element == "vertex":
                if len(parts) != 3 or parts[1] == "list":
                    raise RuntimeError("Gaussian PLY list properties are not supported.")
                properties.append((parts[1], parts[2]))
            elif parts[0] == "end_header":
                break

        property_names = [name for _, name in properties]
        required = {
            "x", "y", "z",
            "f_dc_0", "f_dc_1", "f_dc_2",
            "opacity",
            "scale_0", "scale_1", "scale_2",
            "rot_0", "rot_1", "rot_2", "rot_3",
        }
        if not required.issubset(property_names):
            return None
        if vertex_count <= 0:
            raise RuntimeError("Gaussian PLY contains no vertices.")

        positions = array("f")
        scales = array("f")
        rotations = array("f")
        eulers = array("f")
        colors = array("f")
        opacities = array("f")

        def append_vertex(values: tuple[float, ...] | list[float]) -> None:
            record = dict(zip(property_names, values))
            x, y, z = (float(record[name]) for name in ("x", "y", "z"))
            scale = tuple(math.exp(max(-20.0, min(20.0, float(record[f"scale_{index}"])))) for index in range(3))
            quaternion = tuple(float(record[f"rot_{index}"]) for index in range(4))
            quaternion = _normalize_quaternion(quaternion)
            alpha = _sigmoid(float(record["opacity"]))
            rgb = tuple(
                max(0.0, min(1.0, 0.5 + _SH_C0 * float(record[f"f_dc_{index}"])))
                for index in range(3)
            )

            positions.extend((x, y, z))
            scales.extend(scale)
            rotations.extend(quaternion)
            eulers.extend(_quaternion_to_euler_xyz(quaternion))
            colors.extend((*rgb, alpha))
            opacities.append(alpha)

        if format_name == "ascii":
            for _ in range(vertex_count):
                line = handle.readline()
                if not line:
                    raise RuntimeError("Gaussian PLY vertex data is truncated.")
                values = [float(value) for value in line.split()]
                if len(values) != len(properties):
                    raise RuntimeError("Gaussian PLY vertex property count is invalid.")
                append_vertex(values)
        elif format_name in {"binary_little_endian", "binary_big_endian"}:
            try:
                codes = "".join(_PLY_STRUCT_CODES[data_type] for data_type, _ in properties)
            except KeyError as exc:
                raise RuntimeError(f"Unsupported Gaussian PLY scalar type: {exc.args[0]}") from exc
            record_struct = struct.Struct(("<" if format_name == "binary_little_endian" else ">") + codes)
            for _ in range(vertex_count):
                payload = handle.read(record_struct.size)
                if len(payload) != record_struct.size:
                    raise RuntimeError("Gaussian PLY vertex data is truncated.")
                append_vertex(record_struct.unpack(payload))
        else:
            raise RuntimeError(f"Unsupported PLY format: {format_name}")

    return _GaussianPlyData(
        count=vertex_count,
        positions=positions,
        scales=scales,
        rotations=rotations,
        eulers=eulers,
        colors=colors,
        opacities=opacities,
    )


def _normalize_quaternion(quaternion: tuple[float, ...]) -> tuple[float, float, float, float]:
    magnitude = math.sqrt(sum(component * component for component in quaternion))
    if magnitude <= 1e-12:
        return (1.0, 0.0, 0.0, 0.0)
    return tuple(component / magnitude for component in quaternion)  # type: ignore[return-value]


def _quaternion_to_euler_xyz(quaternion: tuple[float, ...]) -> tuple[float, float, float]:
    w, x, y, z = quaternion
    sin_x = 2.0 * (w * x + y * z)
    cos_x = 1.0 - 2.0 * (x * x + y * y)
    angle_x = math.atan2(sin_x, cos_x)

    sin_y = 2.0 * (w * y - z * x)
    angle_y = math.copysign(math.pi / 2.0, sin_y) if abs(sin_y) >= 1.0 else math.asin(sin_y)

    sin_z = 2.0 * (w * z + x * y)
    cos_z = 1.0 - 2.0 * (y * y + z * z)
    angle_z = math.atan2(sin_z, cos_z)
    return angle_x, angle_y, angle_z


def _sigmoid(value: float) -> float:
    if value >= 0:
        exponent = math.exp(-min(value, 60.0))
        return 1.0 / (1.0 + exponent)
    exponent = math.exp(max(value, -60.0))
    return exponent / (1.0 + exponent)


def _store_point_attribute(mesh, name: str, data_type: str, field: str, values: array) -> None:
    attribute = mesh.attributes.new(name=name, type=data_type, domain="POINT")
    attribute.data.foreach_set(field, values)


def _create_gaussian_material(filepath: Path):
    material = bpy.data.materials.new(name=f"{filepath.stem} Gaussian Material")
    material.use_nodes = True
    if hasattr(material, "surface_render_method"):
        material.surface_render_method = "DITHERED"
    elif hasattr(material, "blend_method"):
        material.blend_method = "HASHED"

    nodes = material.node_tree.nodes
    links = material.node_tree.links
    principled = next((node for node in nodes if node.type == "BSDF_PRINCIPLED"), None)
    if principled is None:
        principled = nodes.new("ShaderNodeBsdfPrincipled")
    attribute = nodes.new("ShaderNodeAttribute")
    attribute.attribute_name = "sharp_color"
    links.new(attribute.outputs["Color"], principled.inputs["Base Color"])
    if "Alpha" in principled.inputs:
        links.new(attribute.outputs["Alpha"], principled.inputs["Alpha"])
    if "Roughness" in principled.inputs:
        principled.inputs["Roughness"].default_value = 0.65
    return material


def _create_gaussian_nodes(obj, material) -> None:
    modifier = obj.modifiers.new(name="Sharp Gaussian Preview", type="NODES")
    node_group = bpy.data.node_groups.new("Sharp Gaussian Preview", "GeometryNodeTree")
    modifier.node_group = node_group
    node_group.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    node_group.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")

    nodes = node_group.nodes
    links = node_group.links
    group_input = nodes.new("NodeGroupInput")
    group_output = nodes.new("NodeGroupOutput")
    mesh_to_points = nodes.new("GeometryNodeMeshToPoints")
    mesh_to_points.mode = "VERTICES"
    mesh_to_points.inputs["Radius"].default_value = 1.0
    ico_sphere = nodes.new("GeometryNodeMeshIcoSphere")
    ico_sphere.inputs["Radius"].default_value = 1.0
    ico_sphere.inputs["Subdivisions"].default_value = 1
    set_material = nodes.new("GeometryNodeSetMaterial")
    set_material.inputs["Material"].default_value = material
    instance_on_points = nodes.new("GeometryNodeInstanceOnPoints")

    scale_attribute = nodes.new("GeometryNodeInputNamedAttribute")
    scale_attribute.data_type = "FLOAT_VECTOR"
    scale_attribute.inputs["Name"].default_value = "sharp_scale"
    rotation_attribute = nodes.new("GeometryNodeInputNamedAttribute")
    rotation_attribute.data_type = "FLOAT_VECTOR"
    rotation_attribute.inputs["Name"].default_value = "sharp_euler"

    links.new(group_input.outputs["Geometry"], mesh_to_points.inputs["Mesh"])
    links.new(mesh_to_points.outputs["Points"], instance_on_points.inputs["Points"])
    links.new(ico_sphere.outputs["Mesh"], set_material.inputs["Geometry"])
    links.new(set_material.outputs["Geometry"], instance_on_points.inputs["Instance"])
    links.new(scale_attribute.outputs["Attribute"], instance_on_points.inputs["Scale"])
    try:
        euler_to_rotation = nodes.new("FunctionNodeEulerToRotation")
    except RuntimeError:
        euler_to_rotation = None
    if euler_to_rotation is not None:
        links.new(rotation_attribute.outputs["Attribute"], euler_to_rotation.inputs["Euler"])
        links.new(euler_to_rotation.outputs["Rotation"], instance_on_points.inputs["Rotation"])
    else:
        links.new(rotation_attribute.outputs["Attribute"], instance_on_points.inputs["Rotation"])
    links.new(instance_on_points.outputs["Instances"], group_output.inputs["Geometry"])


def _create_gaussian_object(filepath: Path, data: _GaussianPlyData) -> None:
    mesh = bpy.data.meshes.new(name=f"{filepath.stem} Gaussians")
    mesh.vertices.add(data.count)
    mesh.vertices.foreach_set("co", data.positions)
    mesh.update()

    _store_point_attribute(mesh, "sharp_scale", "FLOAT_VECTOR", "vector", data.scales)
    _store_point_attribute(mesh, "sharp_rotation", "FLOAT_COLOR", "color", data.rotations)
    _store_point_attribute(mesh, "sharp_euler", "FLOAT_VECTOR", "vector", data.eulers)
    _store_point_attribute(mesh, "sharp_color", "FLOAT_COLOR", "color", data.colors)
    _store_point_attribute(mesh, "sharp_opacity", "FLOAT", "value", data.opacities)

    obj = bpy.data.objects.new(filepath.stem, mesh)
    obj["sharp_lab_source"] = str(filepath.resolve())
    obj["sharp_lab_gaussian_count"] = data.count
    bpy.context.collection.objects.link(obj)
    material = _create_gaussian_material(filepath)
    _create_gaussian_nodes(obj, material)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def _import_ply(filepath: Path) -> None:
    gaussian_data = _read_gaussian_ply(filepath)
    if gaussian_data is not None:
        _create_gaussian_object(filepath, gaussian_data)
        return

    if hasattr(bpy.ops.wm, "ply_import"):
        bpy.ops.wm.ply_import(filepath=str(filepath))
        return
    if hasattr(bpy.ops.import_mesh, "ply"):
        bpy.ops.import_mesh.ply(filepath=str(filepath))
        return
    raise RuntimeError("This Blender build does not expose a PLY import operator.")


def _first_ply_path(record) -> Path:
    if not record.ply_files:
        raise RuntimeError("SHARP completed but did not produce any PLY files.")
    return Path(record.output_dir) / record.ply_files[0]


def _run_sharp(context: bpy.types.Context, input_path: Path) -> _RunResult:
    service = _build_service(context)
    record = service.predict(input_path, device=_addon_prefs(context).default_device)
    return _RunResult(run_id=record.run_id, ply_path=_first_ply_path(record))


class SharpLabAddonPreferences(AddonPreferences):
    bl_idname = _addon_name()

    executable_path: StringProperty(
        name="SHARP Executable",
        subtype="FILE_PATH",
        description="Path to run-sharp or run-sharp.exe",
        default="",
    )
    checkpoint_path: StringProperty(
        name="Checkpoint",
        subtype="FILE_PATH",
        description="Optional path to the SHARP checkpoint file",
        default="",
    )
    workspace_path: StringProperty(
        name="Workspace",
        subtype="DIR_PATH",
        description="Directory where Sharp Lab stores SHARP runs for Blender",
        default="~/sharp_lab_blender",
    )
    default_device: EnumProperty(
        name="Device",
        items=(
            ("auto", "Auto", "Let Apple SHARP select CUDA, MPS, or CPU"),
            ("cpu", "CPU", "Run SHARP on the CPU"),
            ("mps", "MPS", "Run SHARP on Apple Metal"),
            ("cuda", "CUDA", "Run SHARP on CUDA"),
        ),
        default="auto",
    )
    accept_model_license: BoolProperty(
        name="Accept Apple Model License",
        description="I accept the non-commercial research license for the Apple SHARP model",
        default=False,
    )
    setup_completed: BoolProperty(
        name="Setup Completed",
        description="Whether the bundled runtime and model checkpoint have been prepared",
        default=False,
    )

    def draw(self, context: bpy.types.Context) -> None:
        layout = self.layout
        layout.label(text="Bundled builds fill these paths automatically on first run.", icon="INFO")
        layout.use_property_split = True
        layout.prop(self, "executable_path")
        layout.prop(self, "checkpoint_path")
        layout.prop(self, "workspace_path")
        layout.prop(self, "default_device")
        layout.prop(self, "accept_model_license")
        license_link = layout.operator("wm.url_open", text="Read Apple Model License", icon="URL")
        license_link.url = _MODEL_LICENSE_URL


class SharpLabSceneProperties(PropertyGroup):
    input_path: StringProperty(
        name="Input",
        subtype="FILE_PATH",
        description="Image file or folder to process with SHARP",
        default="",
    )
    last_run_id: StringProperty(
        name="Last Run",
        default="",
    )
    last_ply_path: StringProperty(
        name="Last PLY",
        default="",
    )
    auto_import: BoolProperty(
        name="Import PLY After Run",
        description="Import the generated PLY into the current scene automatically",
        default=True,
    )
    status_message: StringProperty(
        name="Status",
        default="",
    )
    model_download_active: BoolProperty(
        name="Model Download Active",
        default=False,
    )
    model_download_percent: FloatProperty(
        name="Model Download Percent",
        default=0.0,
        min=0.0,
        max=100.0,
        subtype="PERCENTAGE",
    )
    model_download_detail: StringProperty(
        name="Model Download Detail",
        default="",
    )


class SHARPLAB_OT_pick_image(Operator, ImportHelper):
    bl_idname = "sharplab.pick_image"
    bl_label = "Choose Image"
    bl_description = "Choose the source image to process"

    filename_ext = ""
    filter_glob: StringProperty(
        default="*.jpg;*.jpeg;*.png;*.heic;*.heif;*.tif;*.tiff;*.webp",
        options={"HIDDEN"},
    )

    def execute(self, context: bpy.types.Context) -> set[str]:
        context.scene.sharp_lab.input_path = self.filepath
        return {"FINISHED"}


class SHARPLAB_OT_pick_folder(Operator, ImportHelper):
    bl_idname = "sharplab.pick_folder"
    bl_label = "Choose Folder"
    bl_description = "Choose the source folder to process"

    filename_ext = ""
    use_filter_folder = True
    filter_glob: StringProperty(default="", options={"HIDDEN"})

    def execute(self, context: bpy.types.Context) -> set[str]:
        selected = self.filepath or self.directory
        context.scene.sharp_lab.input_path = selected
        return {"FINISHED"}


class SHARPLAB_OT_run(Operator):
    bl_idname = "sharplab.run"
    bl_label = "Run SHARP"
    bl_description = "Run Apple SHARP on the selected input"

    def execute(self, context: bpy.types.Context) -> set[str]:
        props = context.scene.sharp_lab
        prefs = _addon_prefs(context)
        input_raw = props.input_path.strip()
        if not input_raw:
            self.report({"ERROR"}, "Choose an input image or folder first.")
            return {"CANCELLED"}

        input_path = Path(input_raw).expanduser()
        if not input_path.exists():
            self.report({"ERROR"}, f"Input path does not exist: {input_path}")
            return {"CANCELLED"}

        if not getattr(prefs, "accept_model_license", False):
            self.report({"ERROR"}, "Accept the Apple model license in Add-on Preferences first.")
            return {"CANCELLED"}

        progress_started = False
        try:
            runtime_dir = _ensure_workspace_runtime(context)
            executable = _configured_runtime_path(prefs)
            prefs.executable_path = str(executable)
            checkpoint = _configured_checkpoint_path(prefs)
            if not checkpoint.exists():
                props.status_message = "Downloading Apple SHARP model before the first run..."
                self.report({"INFO"}, "Downloading Apple SHARP model before the first run.")
                context.window_manager.progress_begin(0, 100)
                progress_started = True

                def progress_callback(downloaded: int, total: int | None) -> None:
                    percent = round(downloaded / total * 100, 1) if total else 0.0
                    props.model_download_active = True
                    props.model_download_percent = percent
                    props.model_download_detail = (
                        f"{downloaded:,} / {total:,} bytes" if total else f"{downloaded:,} bytes"
                    )
                    context.window_manager.progress_update(int(percent))

                checkpoint = _ensure_model_checkpoint(context, progress_callback=progress_callback)
                props.model_download_active = False
                props.model_download_percent = 100.0
                props.model_download_detail = ""
                props.status_message = f"Apple SHARP model ready at {checkpoint}."
            else:
                prefs.checkpoint_path = str(checkpoint.resolve())
                _set_setup_completed(prefs, True)

            props.status_message = "Running SHARP..."
            result = _run_sharp(context, input_path)
            props.last_run_id = result.run_id
            props.last_ply_path = str(result.ply_path)
            props.status_message = f"SHARP run {result.run_id} completed."
            if props.auto_import:
                _import_ply(result.ply_path)
        except Exception as exc:  # Blender operators need surfaced UI errors.
            props.status_message = str(exc)
            for line in _report_lines(str(exc))[:3]:
                self.report({"ERROR"}, line)
            return {"CANCELLED"}
        finally:
            if progress_started:
                context.window_manager.progress_end()
                props.model_download_active = False

        self.report({"INFO"}, f"SHARP run {result.run_id} completed.")
        return {"FINISHED"}


class SHARPLAB_OT_download_model(Operator):
    bl_idname = "sharplab.download_model"
    bl_label = "Download Model"
    bl_description = "Download the Apple SHARP checkpoint into the configured runtime"

    _timer: bpy.types.Timer | None = None

    def _redraw(self, context: bpy.types.Context) -> None:
        for window in context.window_manager.windows:
            screen = window.screen
            if screen is None:
                continue
            for area in screen.areas:
                area.tag_redraw()

    def _sync_state(self, context: bpy.types.Context) -> dict[str, object]:
        props = context.scene.sharp_lab
        prefs = _addon_prefs(context)
        state = _get_model_download_state()
        props.model_download_active = bool(state["active"])
        props.model_download_percent = float(state["percent"])
        total = state["total"]
        downloaded = int(state["downloaded"])
        if total:
            detail = f"{downloaded:,} / {int(total):,} bytes"
        elif downloaded:
            detail = f"{downloaded:,} bytes"
        else:
            detail = ""
        message = str(state["message"])
        props.model_download_detail = detail
        props.status_message = message or props.status_message
        if state["executable_path"]:
            prefs.executable_path = str(state["executable_path"])
        if state["result_path"]:
            prefs.checkpoint_path = str(state["result_path"])
            _set_setup_completed(prefs, True)
        return state

    def _finish(self, context: bpy.types.Context) -> set[str]:
        wm = context.window_manager
        props = context.scene.sharp_lab
        state = self._sync_state(context)
        if self._timer is not None:
            wm.event_timer_remove(self._timer)
            self._timer = None
        wm.progress_end()
        props.model_download_active = False
        self._redraw(context)

        if state["error"]:
            for line in _report_lines(str(state["error"]))[:3]:
                self.report({"ERROR"}, line)
            _reset_model_download_state()
            return {"CANCELLED"}

        if state["result_path"]:
            self.report({"INFO"}, "Apple SHARP model downloaded.")
        _reset_model_download_state()
        return {"FINISHED"}

    def modal(self, context: bpy.types.Context, event: bpy.types.Event) -> set[str]:
        if event.type != "TIMER":
            return {"PASS_THROUGH"}

        state = self._sync_state(context)
        context.window_manager.progress_update(int(float(state["percent"])))
        self._redraw(context)
        if not state["active"]:
            return self._finish(context)
        return {"RUNNING_MODAL"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        props = context.scene.sharp_lab
        prefs = _addon_prefs(context)
        state = _get_model_download_state()
        if state["active"]:
            self.report({"INFO"}, "The Apple SHARP model download is already running.")
            return {"CANCELLED"}

        workspace_root = _workspace_root(prefs.workspace_path)
        runtime_dir = _runtime_root(workspace_root)
        configured_executable = Path(prefs.executable_path).expanduser() if prefs.executable_path.strip() else None
        configured_checkpoint = Path(prefs.checkpoint_path).expanduser() if prefs.checkpoint_path.strip() else None
        default_device = prefs.default_device

        if configured_executable and configured_executable.exists():
            runtime_dir = configured_executable.parent.resolve()
            checkpoint = configured_checkpoint or _runtime_checkpoint_path(runtime_dir)
            if checkpoint.exists():
                prefs.executable_path = str(configured_executable.resolve())
                prefs.checkpoint_path = str(checkpoint.resolve())
                _set_setup_completed(prefs, True)
                props.status_message = "Apple SHARP model is ready."
                self.report({"INFO"}, "Sharp Lab is already set up.")
                return {"FINISHED"}

        workspace_runtime_executable = _runtime_executable_path(runtime_dir)
        if workspace_runtime_executable.exists() and _runtime_is_portable(runtime_dir):
            checkpoint = configured_checkpoint or _runtime_checkpoint_path(runtime_dir)
            if checkpoint.exists():
                prefs.executable_path = str(workspace_runtime_executable.resolve())
                prefs.checkpoint_path = str(checkpoint.resolve())
                _set_setup_completed(prefs, True)
                props.status_message = "Apple SHARP model is ready."
                self.report({"INFO"}, "Sharp Lab is already set up.")
                return {"FINISHED"}

        if not getattr(prefs, "accept_model_license", False):
            self.report({"ERROR"}, "Accept the Apple model license in Add-on Preferences before setup.")
            return {"CANCELLED"}

        _reset_model_download_state()
        props.model_download_active = True
        props.model_download_percent = 0.0
        props.model_download_detail = ""
        props.status_message = "Starting Sharp Lab setup..."

        def runtime_progress_callback(downloaded: int, total: int | None) -> None:
            percent = round(downloaded / total * 100, 1) if total else 0.0
            _set_model_download_state(
                downloaded=downloaded,
                total=total,
                percent=percent,
                message=f"Downloading SHARP runtime... {percent:.1f}%" if total else "Downloading SHARP runtime...",
            )

        def model_progress_callback(downloaded: int, total: int | None) -> None:
            percent = round(downloaded / total * 100, 1) if total else 0.0
            _set_model_download_state(
                downloaded=downloaded,
                total=total,
                percent=percent,
                message=f"Downloading Apple SHARP model... {percent:.1f}%" if total else "Downloading Apple SHARP model...",
            )

        def worker() -> None:
            try:
                executable = configured_executable
                prepared_runtime_dir = runtime_dir
                if executable is None or not executable.exists():
                    _set_model_download_state(message="Preparing SHARP runtime...", percent=0.0)
                    prepared_runtime_dir = _install_or_copy_runtime_template(runtime_dir, runtime_progress_callback)
                    executable = _runtime_executable_path(prepared_runtime_dir)

                checkpoint = configured_checkpoint or _runtime_checkpoint_path(prepared_runtime_dir)
                if checkpoint.exists():
                    _set_model_download_state(
                        active=False,
                        error="",
                        result_path=str(checkpoint.resolve()),
                        executable_path=str(executable.resolve()),
                        runtime_path=str(prepared_runtime_dir.resolve()),
                        percent=100.0,
                        message="Sharp Lab setup completed.",
                    )
                    return

                checkpoint.parent.mkdir(parents=True, exist_ok=True)
                service = _build_download_service(executable, checkpoint, default_device)
                checkpoint_path = service.download_default_checkpoint(progress_callback=model_progress_callback)
            except Exception as exc:
                _set_model_download_state(active=False, error=str(exc), message=str(exc))
                return
            _set_model_download_state(
                active=False,
                error="",
                result_path=str(checkpoint_path),
                executable_path=str(executable.resolve()),
                runtime_path=str(prepared_runtime_dir.resolve()),
                percent=100.0,
                message="Sharp Lab setup completed.",
            )

        _set_model_download_state(active=True, message="Starting Sharp Lab setup...")
        threading.Thread(target=worker, daemon=True).start()
        wm = context.window_manager
        wm.progress_begin(0, 100)
        self._timer = wm.event_timer_add(0.2, window=context.window)
        wm.modal_handler_add(self)
        self._redraw(context)
        return {"RUNNING_MODAL"}


class SHARPLAB_OT_import_last_ply(Operator):
    bl_idname = "sharplab.import_last_ply"
    bl_label = "Import Last PLY"
    bl_description = "Import the PLY generated by the latest SHARP run"

    def execute(self, context: bpy.types.Context) -> set[str]:
        ply_raw = context.scene.sharp_lab.last_ply_path.strip()
        if not ply_raw:
            self.report({"ERROR"}, "No generated PLY is available yet.")
            return {"CANCELLED"}

        ply_path = Path(ply_raw).expanduser()
        if not ply_path.exists():
            self.report({"ERROR"}, f"PLY file not found: {ply_path}")
            return {"CANCELLED"}

        try:
            _import_ply(ply_path)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}

        self.report({"INFO"}, f"Imported {ply_path.name}")
        return {"FINISHED"}


class SHARPLAB_OT_open_preferences(Operator):
    bl_idname = "sharplab.open_preferences"
    bl_label = "Open Add-on Preferences"
    bl_description = "Open Blender preferences for this add-on"

    def execute(self, context: bpy.types.Context) -> set[str]:
        bpy.ops.preferences.addon_show(module=_addon_name())
        return {"FINISHED"}


class SHARPLAB_PT_panel(Panel):
    bl_label = "Sharp Lab"
    bl_idname = "SHARPLAB_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Sharp Lab"

    def draw(self, context: bpy.types.Context) -> None:
        layout = self.layout
        props = context.scene.sharp_lab
        prefs = _addon_prefs(context)
        setup = _setup_status(prefs)
        configured_runtime = setup["runtime_path"]
        configured_checkpoint = setup["checkpoint_path"]
        bundled_runtime = bool(setup["bundled_runtime"])
        runtime_ready = bool(setup["runtime_ready"])
        checkpoint_ready = bool(setup["checkpoint_ready"])

        if not setup["setup_complete"]:
            setup_box = layout.box()
            setup_box.label(text="Sharp Lab Setup", icon="PREFERENCES")
            setup_box.label(text="Prepare the local runtime and Apple SHARP model once.")
            setup_box.label(text=f"Bundled Runtime: {'included' if bundled_runtime else 'missing'}")
            if runtime_ready:
                setup_box.label(text=f"Runtime: ready ({configured_runtime.name})")
            elif bundled_runtime:
                setup_box.label(text="Runtime: will be copied to your workspace")
            else:
                setup_box.label(text="Runtime: missing from this add-on package")
            setup_box.label(text=f"Model: {'ready' if checkpoint_ready else 'will be downloaded'}")
            setup_box.label(text=f"Workspace: {_workspace_root(prefs.workspace_path)}")
            setup_box.prop(prefs, "accept_model_license")
            setup_box.operator(
                "sharplab.download_model",
                icon="IMPORT",
                text="Set Up Sharp Lab" if not props.model_download_active else "Setting Up...",
            )
            setup_box.operator("sharplab.open_preferences", text="Advanced Settings", icon="PREFERENCES")

            if props.model_download_active or props.model_download_percent > 0:
                progress_box = layout.box()
                progress_box.label(text="Setup Progress")
                progress_box.prop(props, "model_download_percent", text="")
                if props.model_download_detail:
                    progress_box.label(text=props.model_download_detail)

            if props.status_message:
                info_box = layout.box()
                info_box.label(text="Status")
                for line in _report_lines(props.status_message)[:3]:
                    info_box.label(text=line)
            return

        col = layout.column(align=True)
        col.prop(props, "input_path")
        row = col.row(align=True)
        row.operator("sharplab.pick_image", text="Image")
        row.operator("sharplab.pick_folder", text="Folder")

        col = layout.column(align=True)
        col.prop(props, "auto_import")
        col.operator("sharplab.run", icon="PLAY")

        status_box = layout.box()
        status_box.label(text="Configuration")
        status_box.label(text=f"Bundled Runtime: {'included' if bundled_runtime else 'not needed'}")
        if runtime_ready:
            status_box.label(text=f"Runtime: ready ({configured_runtime.name})")
        elif bundled_runtime:
            status_box.label(text="Runtime: will prepare automatically")
        else:
            status_box.label(text="Runtime: missing")
        status_box.label(text=f"Model: {'ready' if checkpoint_ready else 'will download on run'}")
        status_box.label(text=f"Workspace: {_workspace_root(prefs.workspace_path)}")
        status_box.operator(
            "sharplab.download_model",
            icon="URL",
            text="Download Model" if not props.model_download_active else "Downloading Model...",
        )
        status_box.operator("sharplab.open_preferences", text="Edit Preferences", icon="PREFERENCES")

        if props.model_download_active or props.model_download_percent > 0:
            progress_box = layout.box()
            progress_box.label(text="Model Download")
            progress_box.prop(props, "model_download_percent", text="")
            if props.model_download_detail:
                progress_box.label(text=props.model_download_detail)

        if props.status_message:
            info_box = layout.box()
            info_box.label(text="Status")
            for line in _report_lines(props.status_message)[:3]:
                info_box.label(text=line)

        if props.last_run_id:
            result_box = layout.box()
            result_box.label(text=f"Last Run: {props.last_run_id}")
            if props.last_ply_path:
                result_box.label(text=Path(props.last_ply_path).name)
                result_box.operator("sharplab.import_last_ply", icon="IMPORT")


_CLASSES: Iterable[type] = (
    SharpLabAddonPreferences,
    SharpLabSceneProperties,
    SHARPLAB_OT_pick_image,
    SHARPLAB_OT_pick_folder,
    SHARPLAB_OT_run,
    SHARPLAB_OT_download_model,
    SHARPLAB_OT_import_last_ply,
    SHARPLAB_OT_open_preferences,
    SHARPLAB_PT_panel,
)


def register() -> None:
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.sharp_lab = PointerProperty(type=SharpLabSceneProperties)


def unregister() -> None:
    del bpy.types.Scene.sharp_lab
    for cls in reversed(tuple(_CLASSES)):
        bpy.utils.unregister_class(cls)
