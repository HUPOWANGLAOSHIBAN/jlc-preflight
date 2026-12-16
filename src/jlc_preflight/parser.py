"""Parsers for JLCEDA ``.eprj3`` archives and plain JSON exports.

The parser intentionally accepts a small, documented, vendor-neutral project
shape (components, BOM lines and nets).  It never executes archive content and
applies size/entry limits before reading members.
"""

from __future__ import annotations

import json
import math
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

MAX_PROJECT_BYTES = 100 * 1024 * 1024
MAX_ZIP_ENTRIES = 2_000
MAX_ZIP_TOTAL_BYTES = 100 * 1024 * 1024
MAX_JSON_BYTES = 32 * 1024 * 1024

_MISSING = object()
_ZIP_SIGNATURES = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")

_COMPONENT_KEYS = ("components", "parts", "items")
_BOM_KEYS = ("bom", "bomItems", "bom_items", "billOfMaterials", "BOM")
_NET_KEYS = ("nets",)
_PAYLOAD_KEYS = _COMPONENT_KEYS + _BOM_KEYS + _NET_KEYS
_BOM_NESTED_KEYS = ("items", "rows", "lines", "entries", "bom")
_DESIGNATOR_KEYS = (
    "designator", "designators", "ref", "refs", "refdes", "reference",
    "references", "referenceDesignator",
)
_FOOTPRINT_KEYS = ("footprint", "package", "footprintName", "packageName")
_LCSC_KEYS = (
    "lcsc", "lcscPart", "lcscPartNumber", "lcsc_number", "lcscId",
    "jlcpcbPart", "jlcpcb_part", "jlcPart",
)
_QUANTITY_KEYS = ("quantity", "qty", "count", "amount")


class PreflightError(Exception):
    """Base exception with a stable machine-readable error code."""

    code = "PREFLIGHT_ERROR"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


class ProjectParseError(PreflightError):
    """Raised when a project file is malformed or unsupported."""

    code = "PARSE_ERROR"


class ProjectIOError(PreflightError):
    """Raised when a project file cannot be accessed."""

    code = "IO_ERROR"


@dataclass(frozen=True)
class Component:
    index: int
    designator: str
    name: str = ""
    footprint: str = ""
    lcsc: str = ""
    quantity: int | float | None = None
    library: str = ""
    mpn: str = ""
    manufacturer: str = ""
    category: str = ""
    description: str = ""


@dataclass(frozen=True)
class BomItem:
    index: int
    designators: tuple[str, ...]
    name: str = ""
    footprint: str = ""
    lcsc: str = ""
    quantity: int | float | None = None
    library: str = ""
    mpn: str = ""
    manufacturer: str = ""
    description: str = ""


@dataclass(frozen=True)
class Net:
    name: str
    pins: tuple[str, ...] = ()


@dataclass(frozen=True)
class ParsedProject:
    path: Path
    source_format: str
    source_members: tuple[str, ...] = ()
    project_name: str = ""
    board_name: str = ""
    revision: str = ""
    author: str = ""
    tool: str = ""
    metadata: dict[str, str] = field(default_factory=dict)
    components: tuple[Component, ...] = ()
    bom_items: tuple[BomItem, ...] = ()
    nets: tuple[Net, ...] = ()
    warnings: tuple[str, ...] = ()
    bom_declared: bool = False


def _lookup(mapping: Mapping[str, Any], keys: tuple[str, ...]) -> tuple[Any, str | None]:
    """Look up a key in a case-insensitive way, preserving preferred aliases."""
    for key in keys:
        if key in mapping:
            return mapping[key], key
    lowered = {str(k).lower(): k for k in mapping.keys()}
    for key in keys:
        actual = lowered.get(key.lower())
        if actual is not None:
            return mapping[actual], actual
    return _MISSING, None


def _text(value: Any) -> str:
    if value is None or isinstance(value, (dict, list, tuple, set, bytes)):
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value).strip()
    return ""


def _first_text(mapping: Mapping[str, Any], keys: tuple[str, ...]) -> str:
    value, _ = _lookup(mapping, keys)
    return _text(value) if value is not _MISSING else ""


def _as_view(entry: Mapping[str, Any]) -> dict[str, Any]:
    """Merge a few common nested attribute bags without overriding direct keys."""
    view: dict[str, Any] = {str(k): v for k, v in entry.items()}
    for bag_key in ("properties", "attributes", "fields", "params"):
        bag = entry.get(bag_key)
        if isinstance(bag, Mapping):
            for key, value in bag.items():
                view.setdefault(str(key), value)
    return view


def _normalize_quantity(value: Any) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        match = re.match(r"^[+-]?\d+(?:\.\d+)?", value.strip())
        if not match:
            return None
        number = float(match.group(0))
    else:
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _extract_quantity(view: Mapping[str, Any]) -> int | float | None:
    value, _ = _lookup(view, _QUANTITY_KEYS)
    return _normalize_quantity(value) if value is not _MISSING else None


def _extract_lcsc(view: Mapping[str, Any]) -> str:
    value, _ = _lookup(view, _LCSC_KEYS)
    text = _text(value) if value is not _MISSING else ""
    if not text:
        supplier = _first_text(view, ("supplier", "vendor", "distributor")).lower()
        if any(token in supplier for token in ("lcsc", "jlc", "立创")):
            value, _ = _lookup(
                view,
                ("supplierId", "supplierPartId", "supplierPart", "supplierPartNumber"),
            )
            text = _text(value) if value is not _MISSING else ""
    if re.fullmatch(r"\d+", text):
        return f"C{text}"
    if re.fullmatch(r"[cC]\d+", text):
        return f"C{text[1:]}"
    return text.strip()


def _extract_common(view: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "name": _first_text(view, ("name", "value", "partName", "part", "comment", "model")),
        "footprint": _first_text(view, _FOOTPRINT_KEYS),
        "lcsc": _extract_lcsc(view),
        "quantity": _extract_quantity(view),
        "library": _first_text(view, ("library", "lib", "source", "libraryName")),
        "mpn": _first_text(view, (
            "mpn", "manufacturerPartNumber", "manufacturer_part", "partNumber",
        )),
        "manufacturer": _first_text(view, ("manufacturer", "mfr", "brand")),
        "description": _first_text(view, ("description", "desc", "comment")),
    }


def _normalize_designator(value: str) -> str:
    return value.strip()


def _split_references(value: Any) -> tuple[str, ...]:
    if isinstance(value, (list, tuple)):
        pieces: list[str] = []
        for item in value:
            pieces.extend(_split_references(item))
        return tuple(pieces)
    text = _text(value)
    if not text:
        return ()
    return tuple(
        part.strip()
        for part in re.split(r"[,;\s，；、]+", text)
        if part.strip()
    )


def _normalize_pin(value: Any) -> str:
    if isinstance(value, Mapping):
        reference = _first_text(value, ("reference", "ref", "designator", "component"))
        pin = _first_text(value, ("pin", "pad", "number", "terminal"))
        if reference and pin:
            if pin.startswith(reference + ".") or pin.startswith(reference + "-"):
                return pin
            return f"{reference}.{pin}"
        return pin or reference
    return _text(value)


def _parse_pins(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        raw_items: list[Any] = [
            part for part in re.split(r"[,;\s，；]+", value) if part.strip()
        ]
    elif isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    elif isinstance(value, Mapping):
        raw_items = [value]
    else:
        return ()
    pins: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        pin = _normalize_pin(item)
        if pin and pin not in seen:
            seen.add(pin)
            pins.append(pin)
    return tuple(pins)


def _select_payload(root: Mapping[str, Any]) -> Mapping[str, Any]:
    if not any(_lookup(root, (key,))[0] is not _MISSING for key in _PAYLOAD_KEYS):
        for wrapper in ("data", "projectData", "project_data", "content"):
            nested = root.get(wrapper)
            if isinstance(nested, Mapping) and any(
                _lookup(nested, (key,))[0] is not _MISSING for key in _PAYLOAD_KEYS
            ):
                return nested
    return root


def _looks_like_component(entry: Any) -> bool:
    if not isinstance(entry, Mapping):
        return False
    view = _as_view(entry)
    fields = _DESIGNATOR_KEYS + _FOOTPRINT_KEYS + _LCSC_KEYS + ("name", "value")
    return any(_lookup(view, (key,))[0] is not _MISSING for key in fields)


def _document_payload_score(document: Any) -> int:
    if isinstance(document, Mapping):
        payload = _select_payload(document)
        score = 0
        for keys, weight in (
            (_COMPONENT_KEYS, 10),
            (_BOM_KEYS, 6),
            (_NET_KEYS, 2),
        ):
            value, _ = _lookup(payload, keys)
            if value is not _MISSING and isinstance(value, (list, Mapping)):
                score += weight
        return score
    if isinstance(document, list) and document:
        valid_count = sum(1 for item in document if _looks_like_component(item))
        if valid_count == len(document):
            return 10
        if valid_count:
            return 6
    return 0


def _decode_json(data: bytes) -> Any:
    try:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = data.decode("utf-16")
        else:
            text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ProjectParseError(
            f"JSON 文本不是有效的 UTF-8/UTF-16 编码：{exc}",
            code="INVALID_ENCODING",
        ) from exc

    def reject_constant(value: str) -> None:
        raise ValueError(f"非法 JSON 常量: {value}")

    try:
        return json.loads(text, parse_constant=reject_constant)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ProjectParseError(f"JSON 语法错误：{exc}", code="INVALID_JSON") from exc


def _zip_name_score(member_name: str) -> int:
    lowered = member_name.replace("\\", "/").lower()
    base = lowered.rsplit("/", 1)[-1]
    score = 0
    if base in {"project.json", "board.json", "design.json", "schematic.json"}:
        score += 30
    elif any(token in lowered for token in ("project", "schematic", "board", "design")):
        score += 15
    if "bom" in lowered:
        score += 5
    if lowered.startswith("__macosx/") or "/._" in lowered:
        score -= 100
    return score


def _components_from(raw: Any, warnings: list[str]) -> tuple[Component, ...]:
    if raw is _MISSING or raw is None:
        return ()
    if not isinstance(raw, list):
        raise ProjectParseError(
            "components/parts 字段必须是数组", code="INVALID_SCHEMA"
        )
    components: list[Component] = []
    for position, entry in enumerate(raw, start=1):
        if not isinstance(entry, Mapping):
            warnings.append(f"第 {position} 个元件条目不是对象，已忽略。")
            continue
        view = _as_view(entry)
        common = _extract_common(view)
        designator = _normalize_designator(
            _first_text(view, _DESIGNATOR_KEYS)
        )
        components.append(
            Component(
                index=len(components) + 1,
                designator=designator,
                name=common["name"],
                footprint=common["footprint"],
                lcsc=common["lcsc"],
                quantity=common["quantity"],
                library=common["library"],
                mpn=common["mpn"],
                manufacturer=common["manufacturer"],
                category=_first_text(view, ("category", "type", "kind")),
                description=common["description"],
            )
        )
    return tuple(components)


def _bom_from(raw: Any, warnings: list[str]) -> tuple[BomItem, ...]:
    if raw is _MISSING or raw is None:
        return ()
    if isinstance(raw, Mapping):
        nested, _ = _lookup(raw, _BOM_NESTED_KEYS)
        raw = nested if nested is not _MISSING else _MISSING
    if raw is _MISSING or raw is None:
        return ()
    if not isinstance(raw, list):
        raise ProjectParseError(
            "bom 字段必须是数组或包含 items 的对象", code="INVALID_SCHEMA"
        )
    items: list[BomItem] = []
    for position, entry in enumerate(raw, start=1):
        if not isinstance(entry, Mapping):
            warnings.append(f"第 {position} 条 BOM 记录不是对象，已忽略。")
            continue
        view = _as_view(entry)
        common = _extract_common(view)
        references: list[str] = []
        seen: set[str] = set()
        for key in _DESIGNATOR_KEYS:
            value, _ = _lookup(view, (key,))
            if value is _MISSING:
                continue
            for ref in _split_references(value):
                norm = _normalize_designator(ref)
                if norm and norm not in seen:
                    seen.add(norm)
                    references.append(norm)
        items.append(
            BomItem(
                index=len(items) + 1,
                designators=tuple(references),
                name=common["name"],
                footprint=common["footprint"],
                lcsc=common["lcsc"],
                quantity=common["quantity"],
                library=common["library"],
                mpn=common["mpn"],
                manufacturer=common["manufacturer"],
                description=common["description"],
            )
        )
    return tuple(items)


def _nets_from(raw: Any, warnings: list[str]) -> tuple[Net, ...]:
    if raw is _MISSING or raw is None:
        return ()
    entries: list[Any]
    if isinstance(raw, Mapping):
        entries = [{"name": name, "pins": pins} for name, pins in raw.items()]
    elif isinstance(raw, list):
        entries = raw
    else:
        raise ProjectParseError("nets 字段必须是数组或对象", code="INVALID_SCHEMA")

    nets: list[Net] = []
    for position, entry in enumerate(entries, start=1):
        if not isinstance(entry, Mapping):
            warnings.append(f"第 {position} 个网络条目不是对象，已忽略。")
            continue
        view = _as_view(entry)
        name = _first_text(view, ("name", "net", "netName", "label"))
        if not name:
            warnings.append(f"第 {position} 个网络缺少名称，已忽略。")
            continue
        raw_pins, _ = _lookup(view, ("pins", "nodes", "connections", "members", "terminals"))
        pins = _parse_pins(raw_pins) if raw_pins is not _MISSING else ()
        nets.append(Net(name=name, pins=pins))
    return tuple(nets)


def _metadata_from(
    root: Mapping[str, Any],
    payload: Mapping[str, Any],
    project_obj: Mapping[str, Any],
) -> dict[str, str]:
    metadata: dict[str, str] = {}
    for source in (
        root.get("metadata"), root.get("meta"),
        payload.get("metadata"), payload.get("meta"),
        project_obj,
    ):
        if not isinstance(source, Mapping):
            continue
        for key, value in source.items():
            if isinstance(value, (str, int, float, bool)):
                text = _text(value)
                if text:
                    metadata[str(key)] = text
    return metadata


def _normalize_document(
    document: Any,
    *,
    path: Path,
    source_format: str,
    source_members: tuple[str, ...],
) -> ParsedProject:
    warnings: list[str] = []
    root: Mapping[str, Any] = {}
    payload: Mapping[str, Any] = {}
    components_raw: Any = _MISSING
    bom_raw: Any = _MISSING
    nets_raw: Any = _MISSING

    if isinstance(document, list):
        components_raw = document
    elif isinstance(document, Mapping):
        root = document
        payload = _select_payload(root)
        components_raw, _ = _lookup(payload, _COMPONENT_KEYS)
        bom_raw, _ = _lookup(payload, _BOM_KEYS)
        nets_raw, _ = _lookup(payload, _NET_KEYS)
    else:
        raise ProjectParseError(
            "工程 JSON 顶层必须是对象或元件数组", code="UNRECOGNIZED_PROJECT"
        )

    project_value = payload.get("project", root.get("project"))
    if isinstance(project_value, Mapping):
        project_obj: Mapping[str, Any] = _as_view(project_value)
        project_name_fallback = ""
    elif isinstance(project_value, str):
        project_obj = {}
        project_name_fallback = project_value.strip()
    else:
        project_obj = {}
        project_name_fallback = ""

    metadata = _metadata_from(root, payload, project_obj)
    if project_name_fallback:
        metadata.setdefault("projectName", project_name_fallback)
    if not project_obj and project_name_fallback == "" and isinstance(project_value, str):
        metadata.setdefault("name", project_value.strip())

    project_name = project_name_fallback or _first_text(
        project_obj, ("name", "projectName", "title", "nameZh")
    )
    if not project_name:
        project_name = _first_text(payload, ("projectName", "project_name", "title"))
    if not project_name:
        project_name = metadata.get("projectName") or metadata.get("name") or metadata.get("title", "")

    board_value = payload.get("board", root.get("board"))
    board_name = _text(board_value) if not isinstance(board_value, Mapping) else ""
    if isinstance(board_value, Mapping):
        board_view = _as_view(board_value)
        board_name = _first_text(board_view, ("name", "boardName", "title"))
    if not board_name:
        board_name = metadata.get("boardName") or metadata.get("board") or ""

    revision = _first_text(project_obj, ("revision", "rev", "version"))
    if not revision:
        revision = metadata.get("revision") or metadata.get("rev") or metadata.get("version") or ""
    author = _first_text(project_obj, ("author", "designer", "owner", "creator"))
    if not author:
        author = metadata.get("author") or metadata.get("designer", "")
    tool = _first_text(root, ("generator", "tool", "createdBy")) or _first_text(
        payload, ("generator", "tool", "createdBy")
    )

    components = _components_from(components_raw, warnings)
    bom_items = _bom_from(bom_raw, warnings)
    nets = _nets_from(nets_raw, warnings)
    if project_name:
        metadata.setdefault("projectName", project_name)
    if board_name:
        metadata.setdefault("boardName", board_name)

    return ParsedProject(
        path=path,
        source_format=source_format,
        source_members=source_members,
        project_name=project_name,
        board_name=board_name,
        revision=revision,
        author=author,
        tool=tool,
        metadata=metadata,
        components=components,
        bom_items=bom_items,
        nets=nets,
        warnings=tuple(warnings),
        bom_declared=bom_raw is not _MISSING,
    )


def _read_archive(path: Path, raw: bytes) -> ParsedProject:
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ProjectParseError("文件不是合法的 ZIP 工程包", code="INVALID_ZIP") from exc

    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ProjectParseError(
                f"ZIP 条目数量超过上限 {MAX_ZIP_ENTRIES}，拒绝解析", code="ARCHIVE_LIMIT"
            )
        total_size = sum(max(0, info.file_size) for info in infos)
        if total_size > MAX_ZIP_TOTAL_BYTES:
            raise ProjectParseError(
                "ZIP 解压后总大小超过 100 MiB 上限，拒绝解析", code="ARCHIVE_LIMIT"
            )

        candidates: list[tuple[int, int, str, Mapping[str, Any] | list[Any]]] = []
        parse_failures: list[str] = []
        for order, info in enumerate(infos):
            name = info.filename.replace("\\", "/")
            if info.is_dir() or not name.lower().endswith(".json"):
                continue
            base = name.rsplit("/", 1)[-1]
            if name.startswith("__MACOSX/") or base.startswith("._"):
                continue
            if info.flag_bits & 0x1:
                parse_failures.append(f"{name}: 加密条目，已跳过")
                continue
            if info.file_size > MAX_JSON_BYTES:
                parse_failures.append(f"{name}: JSON 文件过大，已跳过")
                continue
            try:
                member_data = archive.read(info)
            except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
                parse_failures.append(f"{name}: 读取失败 ({exc})")
                continue
            try:
                document = _decode_json(member_data)
            except ProjectParseError as exc:
                parse_failures.append(f"{name}: {exc}")
                continue
            score = _document_payload_score(document)
            if score <= 0:
                parse_failures.append(f"{name}: 未识别到工程字段")
                continue
            candidates.append((score + _zip_name_score(name), -order, name, document))

    if not candidates:
        detail = "；".join(parse_failures[:3])
        if detail:
            raise ProjectParseError(
                f"ZIP 内未找到可用的工程 JSON：{detail}",
                code="ARCHIVE_NO_PROJECT_JSON",
            )
        raise ProjectParseError(
            "ZIP 内没有 .json 工程文件", code="ARCHIVE_NO_PROJECT_JSON"
        )

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    _, _, member_name, document = candidates[0]
    return _normalize_document(
        document,
        path=path,
        source_format="zip",
        source_members=(member_name,),
    )


def parse_project(path: str | Path) -> ParsedProject:
    """Parse a ``.eprj3`` project from a ZIP archive or a plain JSON export.

    Errors are always raised as :class:`PreflightError` subclasses so callers
    can report them without losing control flow.
    """
    project_path = Path(path).expanduser()
    try:
        resolved = project_path.resolve(strict=False)
    except OSError as exc:
        raise ProjectIOError(f"无法解析工程路径 {project_path}：{exc}") from exc

    if not resolved.exists():
        raise ProjectIOError("工程文件不存在", code="FILE_NOT_FOUND")
    if not resolved.is_file():
        raise ProjectIOError("工程路径不是普通文件", code="NOT_A_FILE")
    try:
        size = resolved.stat().st_size
    except OSError as exc:
        raise ProjectIOError(f"无法获取工程文件信息：{exc}") from exc
    if size == 0:
        raise ProjectParseError("工程文件为空", code="EMPTY_FILE")
    if size > MAX_PROJECT_BYTES:
        raise ProjectParseError(
            "工程文件超过 100 MiB 上限，拒绝解析", code="FILE_TOO_LARGE"
        )
    try:
        raw = resolved.read_bytes()
    except OSError as exc:
        raise ProjectIOError(f"读取工程文件失败：{exc}") from exc

    if raw.startswith(_ZIP_SIGNATURES):
        return _read_archive(resolved, raw)

    document = _decode_json(raw)
    if _document_payload_score(document) <= 0:
        raise ProjectParseError(
            "JSON 中未找到 components/parts/bom/nets 等工程字段",
            code="UNRECOGNIZED_PROJECT",
        )
    return _normalize_document(
        document,
        path=resolved,
        source_format="json",
        source_members=("inline-json",),
    )
