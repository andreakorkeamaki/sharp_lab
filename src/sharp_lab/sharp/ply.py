from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import shutil
import struct


PLY_SCALAR_TYPES = {
    "char": ("b", 1),
    "uchar": ("B", 1),
    "int8": ("b", 1),
    "uint8": ("B", 1),
    "short": ("h", 2),
    "ushort": ("H", 2),
    "int16": ("h", 2),
    "uint16": ("H", 2),
    "int": ("i", 4),
    "uint": ("I", 4),
    "int32": ("i", 4),
    "uint32": ("I", 4),
    "float": ("f", 4),
    "float32": ("f", 4),
    "double": ("d", 8),
    "float64": ("d", 8),
}


@dataclass(frozen=True)
class PlyElement:
    name: str
    count: int
    properties: tuple[str, ...]
    property_names: tuple[str, ...]


@dataclass(frozen=True)
class ParsedPlyHeader:
    lines: tuple[str, ...]
    line_ending: str
    data_offset: int
    format_name: str
    elements: tuple[PlyElement, ...]

    @property
    def vertex_element(self) -> PlyElement:
        for element in self.elements:
            if element.name == "vertex":
                return element
        raise ValueError("PLY file does not define a vertex element.")


@dataclass(frozen=True)
class DecimatedPly:
    source_path: Path
    output_path: Path
    original_vertices: int
    decimated_vertices: int
    ratio: float
    strategy: str


@dataclass(frozen=True)
class TransformedPly:
    source_path: Path
    output_path: Path
    vertices: int
    rotation_degrees: tuple[float, float, float]


@dataclass(frozen=True)
class ExportedSplat:
    source_path: Path
    output_path: Path
    gaussians: int


def decimate_ply(
    source_path: Path,
    output_path: Path,
    ratio: float,
    strategy: str = "importance",
) -> DecimatedPly:
    if ratio <= 0 or ratio >= 1:
        raise ValueError("Decimation ratio must be between 0 and 1.")
    if strategy not in {"importance", "uniform"}:
        raise ValueError("Decimation strategy must be 'importance' or 'uniform'.")

    with source_path.open("rb") as handle:
        header = _read_header(handle)
        vertex_element = header.vertex_element
        original_vertices = vertex_element.count
        decimated_vertices = max(1, math.floor(original_vertices * ratio))

        if original_vertices <= 1:
            shutil.copy2(source_path, output_path)
            return DecimatedPly(
                source_path=source_path,
                output_path=output_path,
                original_vertices=original_vertices,
                decimated_vertices=original_vertices,
                ratio=ratio,
                strategy=strategy,
            )

        if decimated_vertices >= original_vertices:
            decimated_vertices = original_vertices - 1

        if header.format_name == "ascii":
            vertex_lines = [handle.readline() for _ in range(original_vertices)]
            tail = handle.read()
            kept_indices = _build_kept_indices(
                original_vertices,
                decimated_vertices,
                importance=_ascii_importance_data(vertex_lines, header.vertex_element)
                if strategy == "importance"
                else None,
            )
            kept_vertices = [vertex_lines[index] for index in kept_indices]
        else:
            vertex_size = _vertex_record_size(header.vertex_element, header.format_name)
            vertex_blob = handle.read(original_vertices * vertex_size)
            if len(vertex_blob) != original_vertices * vertex_size:
                raise ValueError("PLY vertex data is truncated.")
            tail = handle.read()
            kept_indices = _build_kept_indices(
                original_vertices,
                decimated_vertices,
                importance=_binary_importance_data(vertex_blob, header.vertex_element, header.format_name)
                if strategy == "importance"
                else None,
            )
            kept_vertices = [
                vertex_blob[index * vertex_size:(index + 1) * vertex_size]
                for index in kept_indices
            ]

    rebuilt_header = _rewrite_vertex_count(header, len(kept_vertices))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("wb") as handle:
        handle.write(rebuilt_header)
        for vertex in kept_vertices:
            handle.write(vertex)
        handle.write(tail)

    return DecimatedPly(
        source_path=source_path,
        output_path=output_path,
        original_vertices=original_vertices,
        decimated_vertices=len(kept_vertices),
        ratio=ratio,
        strategy=strategy,
    )


def transform_ply(
    source_path: Path,
    output_path: Path,
    rotation_degrees: tuple[float, float, float],
) -> TransformedPly:
    rotation = _quaternion_from_euler_xyz(tuple(math.radians(value) for value in rotation_degrees))
    with source_path.open("rb") as handle:
        header = _read_header(handle)
        vertex = header.vertex_element
        required = {"x", "y", "z"}
        if not required.issubset(vertex.property_names):
            raise ValueError("PLY transform requires x, y, and z vertex properties.")

        if header.format_name == "ascii":
            records = [handle.readline() for _ in range(vertex.count)]
            if any(not record for record in records):
                raise ValueError("PLY vertex data is truncated.")
            transformed_records = [
                _transform_ascii_record(record, vertex, rotation)
                for record in records
            ]
        else:
            vertex_size = _vertex_record_size(vertex, header.format_name)
            blob = handle.read(vertex.count * vertex_size)
            if len(blob) != vertex.count * vertex_size:
                raise ValueError("PLY vertex data is truncated.")
            transformed_records = _transform_binary_records(blob, vertex, header.format_name, rotation)
        tail = handle.read()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("wb") as handle:
        handle.write(_rewrite_vertex_count(header, vertex.count))
        for record in transformed_records:
            handle.write(record)
        handle.write(tail)

    return TransformedPly(
        source_path=source_path,
        output_path=output_path,
        vertices=vertex.count,
        rotation_degrees=rotation_degrees,
    )


def export_splat(source_path: Path, output_path: Path) -> ExportedSplat:
    with source_path.open("rb") as handle:
        header = _read_header(handle)
        vertex = header.vertex_element
        required = {
            "x", "y", "z",
            "f_dc_0", "f_dc_1", "f_dc_2",
            "opacity",
            "scale_0", "scale_1", "scale_2",
            "rot_0", "rot_1", "rot_2", "rot_3",
        }
        if not required.issubset(vertex.property_names):
            raise ValueError("PLY does not contain the Gaussian attributes required for .splat export.")

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("wb") as output:
            if header.format_name == "ascii":
                for _ in range(vertex.count):
                    record = handle.readline()
                    if not record:
                        raise ValueError("PLY vertex data is truncated.")
                    values = [float(value) for value in record.split()]
                    output.write(_pack_splat_record(values, vertex))
            else:
                record_struct = _vertex_struct(vertex, header.format_name)
                for _ in range(vertex.count):
                    record = handle.read(record_struct.size)
                    if len(record) != record_struct.size:
                        raise ValueError("PLY vertex data is truncated.")
                    output.write(_pack_splat_record(list(record_struct.unpack(record)), vertex))

    return ExportedSplat(source_path=source_path, output_path=output_path, gaussians=vertex.count)


def _read_header(handle) -> ParsedPlyHeader:
    lines: list[str] = []
    line_ending = "\n"
    while True:
        line = handle.readline()
        if not line:
            raise ValueError("PLY header is truncated.")
        decoded = line.decode("ascii")
        if line.endswith(b"\r\n"):
            line_ending = "\r\n"
        stripped = decoded.rstrip("\r\n")
        lines.append(stripped)
        if stripped == "end_header":
            break

    if not lines or lines[0] != "ply":
        raise ValueError("File is not a valid PLY document.")

    format_name = ""
    elements: list[PlyElement] = []
    current_name: str | None = None
    current_count = 0
    current_properties: list[str] = []
    current_property_names: list[str] = []

    for line in lines[1:]:
        if not line:
            continue
        parts = line.split()
        keyword = parts[0]
        if keyword == "format":
            if len(parts) < 2:
                raise ValueError("PLY format declaration is invalid.")
            format_name = parts[1]
            if format_name not in {"ascii", "binary_little_endian", "binary_big_endian"}:
                raise ValueError(f"Unsupported PLY format: {format_name}")
        elif keyword == "element":
            if current_name is not None:
                elements.append(
                    PlyElement(
                        current_name,
                        current_count,
                        tuple(current_properties),
                        tuple(current_property_names),
                    )
                )
            if len(parts) != 3:
                raise ValueError("PLY element declaration is invalid.")
            current_name = parts[1]
            current_count = int(parts[2])
            current_properties = []
            current_property_names = []
        elif keyword == "property":
            if current_name is None:
                raise ValueError("PLY property is declared before any element.")
            if len(parts) >= 2 and parts[1] == "list":
                raise ValueError("PLY list properties are not supported for decimation.")
            if len(parts) != 3:
                raise ValueError("PLY property declaration is invalid.")
            current_properties.append(parts[1])
            current_property_names.append(parts[2])
        elif keyword == "end_header":
            break

    if current_name is not None:
        elements.append(
            PlyElement(
                current_name,
                current_count,
                tuple(current_properties),
                tuple(current_property_names),
            )
        )

    if not format_name:
        raise ValueError("PLY header is missing a format declaration.")

    face_elements = [element for element in elements if element.name == "face" and element.count > 0]
    if face_elements:
        raise ValueError("PLY decimation does not support face elements.")

    return ParsedPlyHeader(
        lines=tuple(lines),
        line_ending=line_ending,
        data_offset=handle.tell(),
        format_name=format_name,
        elements=tuple(elements),
    )


def _rewrite_vertex_count(header: ParsedPlyHeader, vertex_count: int) -> bytes:
    rewritten_lines = []
    for line in header.lines:
        if line.startswith("element vertex "):
            rewritten_lines.append(f"element vertex {vertex_count}")
        else:
            rewritten_lines.append(line)
    return header.line_ending.join(rewritten_lines).encode("ascii") + header.line_ending.encode("ascii")


def _vertex_record_size(element: PlyElement, format_name: str) -> int:
    if format_name == "ascii":
        raise ValueError("ASCII PLY records do not use a fixed record size.")

    size = 0
    for property_type in element.properties:
        try:
            _, type_size = PLY_SCALAR_TYPES[property_type]
        except KeyError as exc:
            raise ValueError(f"Unsupported PLY property type: {property_type}") from exc
        size += type_size
    return size


def _build_kept_indices(
    vertex_count: int,
    target_count: int,
    importance: tuple[list[float], list[tuple[float, float, float]]] | None = None,
) -> list[int]:
    if target_count >= vertex_count:
        return list(range(vertex_count))

    if importance is not None:
        scores, positions = importance
        if len(scores) == vertex_count and len(positions) == vertex_count:
            return _spatial_importance_indices(scores, positions, target_count)

    kept: list[int] = []
    previous = -1
    for index in range(target_count):
        candidate = int(index * vertex_count / target_count)
        if candidate <= previous:
            candidate = previous + 1
        if candidate >= vertex_count:
            candidate = vertex_count - 1
        kept.append(candidate)
        previous = candidate
    return kept


def _spatial_importance_indices(
    scores: list[float],
    positions: list[tuple[float, float, float]],
    target_count: int,
) -> list[int]:
    """Keep the strongest Gaussian per spatial cell, then fill remaining capacity by importance."""
    grid_resolution = max(1, math.ceil(target_count ** (1.0 / 3.0)))
    minima = tuple(min(position[axis] for position in positions) for axis in range(3))
    maxima = tuple(max(position[axis] for position in positions) for axis in range(3))
    spans = tuple(maxima[axis] - minima[axis] for axis in range(3))
    cell_best: dict[tuple[int, int, int], int] = {}

    for index, position in enumerate(positions):
        cell = tuple(
            min(
                grid_resolution - 1,
                max(
                    0,
                    int((position[axis] - minima[axis]) / spans[axis] * grid_resolution)
                    if spans[axis] > 1e-12
                    else 0,
                ),
            )
            for axis in range(3)
        )
        previous = cell_best.get(cell)
        if previous is None or scores[index] > scores[previous]:
            cell_best[cell] = index

    spatial_candidates = [
        index
        for _cell, index in sorted(cell_best.items(), key=lambda item: _morton_key(item[0]))
    ]
    if len(spatial_candidates) > target_count:
        selected = _uniform_subset(spatial_candidates, target_count)
    else:
        selected = list(spatial_candidates)

    if len(selected) < target_count:
        selected_set = set(selected)
        remaining = sorted(
            (index for index in range(len(scores)) if index not in selected_set),
            key=lambda index: scores[index],
            reverse=True,
        )
        selected.extend(remaining[:target_count - len(selected)])
    return sorted(selected)


def _uniform_subset(values: list[int], target_count: int) -> list[int]:
    return [values[math.floor(index * len(values) / target_count)] for index in range(target_count)]


def _morton_key(cell: tuple[int, int, int]) -> int:
    key = 0
    max_bits = max(cell).bit_length()
    for bit in range(max_bits):
        for axis, value in enumerate(cell):
            key |= ((value >> bit) & 1) << (bit * 3 + axis)
    return key


def _ascii_importance_data(
    records: list[bytes],
    element: PlyElement,
) -> tuple[list[float], list[tuple[float, float, float]]] | None:
    indices = _importance_property_indices(element)
    if indices is None:
        return None
    opacity_index, scale_indices, position_indices = indices
    scores: list[float] = []
    positions: list[tuple[float, float, float]] = []
    for record in records:
        values = record.split()
        if len(values) != len(element.properties):
            raise ValueError("PLY vertex property count is invalid.")
        opacity = float(values[opacity_index])
        scale_sum = sum(float(values[index]) for index in scale_indices)
        scores.append(_log_sigmoid(opacity) + scale_sum)
        positions.append(tuple(float(values[index]) for index in position_indices))
    return scores, positions


def _binary_importance_data(
    blob: bytes,
    element: PlyElement,
    format_name: str,
) -> tuple[list[float], list[tuple[float, float, float]]] | None:
    indices = _importance_property_indices(element)
    if indices is None:
        return None
    opacity_index, scale_indices, position_indices = indices
    record_struct = _vertex_struct(element, format_name)
    scores: list[float] = []
    positions: list[tuple[float, float, float]] = []
    for values in record_struct.iter_unpack(blob):
        opacity = float(values[opacity_index])
        scale_sum = sum(float(values[index]) for index in scale_indices)
        scores.append(_log_sigmoid(opacity) + scale_sum)
        positions.append(tuple(float(values[index]) for index in position_indices))
    return scores, positions


def _importance_property_indices(
    element: PlyElement,
) -> tuple[int, tuple[int, int, int], tuple[int, int, int]] | None:
    names = element.property_names
    required = ("opacity", "scale_0", "scale_1", "scale_2", "x", "y", "z")
    if not all(name in names for name in required):
        return None
    return (
        names.index("opacity"),
        tuple(names.index(name) for name in required[1:4]),
        tuple(names.index(name) for name in required[4:7]),
    )  # type: ignore[return-value]


def _log_sigmoid(value: float) -> float:
    if value >= 0:
        return -math.log1p(math.exp(-min(value, 60.0)))
    return value - math.log1p(math.exp(max(value, -60.0)))


def _vertex_struct(element: PlyElement, format_name: str) -> struct.Struct:
    endian = "<" if format_name == "binary_little_endian" else ">"
    try:
        codes = "".join(PLY_SCALAR_TYPES[property_type][0] for property_type in element.properties)
    except KeyError as exc:
        raise ValueError(f"Unsupported PLY property type: {exc.args[0]}") from exc
    return struct.Struct(endian + codes)


def _quaternion_from_euler_xyz(rotation_radians: tuple[float, float, float]) -> tuple[float, float, float, float]:
    half_x, half_y, half_z = (value / 2.0 for value in rotation_radians)
    cos_x, cos_y, cos_z = math.cos(half_x), math.cos(half_y), math.cos(half_z)
    sin_x, sin_y, sin_z = math.sin(half_x), math.sin(half_y), math.sin(half_z)
    return _normalize_quaternion(
        (
            cos_x * cos_y * cos_z - sin_x * sin_y * sin_z,
            sin_x * cos_y * cos_z + cos_x * sin_y * sin_z,
            cos_x * sin_y * cos_z - sin_x * cos_y * sin_z,
            cos_x * cos_y * sin_z + sin_x * sin_y * cos_z,
        )
    )


def _normalize_quaternion(quaternion: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    magnitude = math.sqrt(sum(component * component for component in quaternion))
    if magnitude <= 1e-12:
        return (1.0, 0.0, 0.0, 0.0)
    return tuple(component / magnitude for component in quaternion)  # type: ignore[return-value]


def _quaternion_product(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    lw, lx, ly, lz = left
    rw, rx, ry, rz = right
    return _normalize_quaternion(
        (
            lw * rw - lx * rx - ly * ry - lz * rz,
            lw * rx + lx * rw + ly * rz - lz * ry,
            lw * ry - lx * rz + ly * rw + lz * rx,
            lw * rz + lx * ry - ly * rx + lz * rw,
        )
    )


def _rotate_vector(
    rotation: tuple[float, float, float, float],
    vector: tuple[float, float, float],
) -> tuple[float, float, float]:
    w, x, y, z = rotation
    vx, vy, vz = vector
    tx = 2.0 * (y * vz - z * vy)
    ty = 2.0 * (z * vx - x * vz)
    tz = 2.0 * (x * vy - y * vx)
    return (
        vx + w * tx + (y * tz - z * ty),
        vy + w * ty + (z * tx - x * tz),
        vz + w * tz + (x * ty - y * tx),
    )


def _transform_values(
    values: list[float],
    element: PlyElement,
    rotation: tuple[float, float, float, float],
) -> list[float]:
    names = element.property_names
    x_index, y_index, z_index = (names.index(axis) for axis in ("x", "y", "z"))
    transformed_position = _rotate_vector(
        rotation,
        (float(values[x_index]), float(values[y_index]), float(values[z_index])),
    )
    values[x_index], values[y_index], values[z_index] = transformed_position

    rotation_names = tuple(f"rot_{index}" for index in range(4))
    if all(name in names for name in rotation_names):
        rotation_indices = tuple(names.index(name) for name in rotation_names)
        source_rotation = _normalize_quaternion(tuple(float(values[index]) for index in rotation_indices))
        transformed_rotation = _quaternion_product(rotation, source_rotation)
        for index, value in zip(rotation_indices, transformed_rotation):
            values[index] = value
    return values


def _transform_ascii_record(
    record: bytes,
    element: PlyElement,
    rotation: tuple[float, float, float, float],
) -> bytes:
    values = [float(value) for value in record.split()]
    if len(values) != len(element.properties):
        raise ValueError("PLY vertex property count is invalid.")
    transformed = _transform_values(values, element, rotation)
    return (" ".join(f"{value:.9g}" for value in transformed) + "\n").encode("ascii")


def _transform_binary_records(
    blob: bytes,
    element: PlyElement,
    format_name: str,
    rotation: tuple[float, float, float, float],
) -> list[bytes]:
    record_struct = _vertex_struct(element, format_name)
    transformed_records: list[bytes] = []
    for unpacked in record_struct.iter_unpack(blob):
        values = _transform_values(list(unpacked), element, rotation)
        transformed_records.append(record_struct.pack(*values))
    return transformed_records


def _pack_splat_record(values: list[float], element: PlyElement) -> bytes:
    names = element.property_names
    value_by_name = {name: float(values[index]) for index, name in enumerate(names)}
    position = tuple(value_by_name[name] for name in ("x", "y", "z"))
    scales = tuple(
        math.exp(max(-20.0, min(20.0, value_by_name[f"scale_{index}"])))
        for index in range(3)
    )
    color = tuple(
        _to_byte(0.5 + 0.28209479177387814 * value_by_name[f"f_dc_{index}"])
        for index in range(3)
    )
    alpha = _to_byte(_sigmoid(value_by_name["opacity"]))
    quaternion = _normalize_quaternion(
        tuple(value_by_name[f"rot_{index}"] for index in range(4))  # type: ignore[arg-type]
    )
    encoded_rotation = tuple(_to_byte(component * 0.5 + 0.5) for component in quaternion)
    return struct.pack("<3f3f4B4B", *position, *scales, *color, alpha, *encoded_rotation)


def _sigmoid(value: float) -> float:
    if value >= 0:
        exponent = math.exp(-min(value, 60.0))
        return 1.0 / (1.0 + exponent)
    exponent = math.exp(max(value, -60.0))
    return exponent / (1.0 + exponent)


def _to_byte(value: float) -> int:
    return max(0, min(255, round(value * 255.0)))
