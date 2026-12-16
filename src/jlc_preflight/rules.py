"""Deterministic preflight rules and BOM audit logic."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable

from .parser import ParsedProject

SEVERITY_ORDER = {"ERROR": 0, "WARNING": 1, "INFO": 2}
REF_CLEAN_RE = re.compile(r"[^A-Z0-9_]+")
GROUND_RE = re.compile(r"^(?:[ADPSE]?GND[A-Z0-9]*|VSS[A-Z0-9]*|0V|EARTH|CHASSIS)$")
POWER_PREFIX_RE = re.compile(r"^(?:VCC|VDD|VIN|VOUT|VBUS)[_-]?(?=\d)")
POWER_V_RE = re.compile(r"^(\d+(?:[._]\d+)?)V$")
POWER_VSPLIT_RE = re.compile(r"^(\d+)V(\d+)?$")


@dataclass(frozen=True)
class Finding:
    rule_id: str
    severity: str
    category: str
    title: str
    message: str
    suggestion: str
    targets: tuple[str, ...] = ()
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "category": self.category,
            "title": self.title,
            "message": self.message,
            "suggestion": self.suggestion,
            "targets": list(self.targets),
            "evidence": self.evidence,
        }


@dataclass
class PreflightResult:
    project: ParsedProject
    findings: list[Finding]
    bom_audit: dict[str, Any]
    strict: bool = False

    @property
    def counts(self) -> dict[str, int]:
        counts = {"ERROR": 0, "WARNING": 0, "INFO": 0}
        for finding in self.findings:
            counts[finding.severity] = counts.get(finding.severity, 0) + 1
        return counts

    @property
    def preflight_passed(self) -> bool:
        return self.counts["ERROR"] == 0

    @property
    def gate_passed(self) -> bool:
        return self.preflight_passed and (not self.strict or self.counts["WARNING"] == 0)

    def snapshot(self) -> dict[str, Any]:
        counts = self.counts
        project = self.project
        return {
            "project": {
                "name": project.project_name,
                "board": project.board_name,
                "revision": project.revision,
                "author": project.author,
                "tool": project.tool,
                "source_format": project.source_format,
                "source_members": list(project.source_members),
                "path": str(project.path),
                "component_count": len(project.components),
                "bom_line_count": len(project.bom_items),
                "net_count": len(project.nets),
                "metadata": dict(project.metadata),
            },
            "summary": {
                "errors": counts["ERROR"],
                "warnings": counts["WARNING"],
                "infos": counts["INFO"],
                "total": len(self.findings),
                "passed": self.preflight_passed,
                "gate_passed": self.gate_passed,
                "strict": self.strict,
            },
            "findings": [finding.to_dict() for finding in self.findings],
            "bom_audit": self.bom_audit,
            "nets": [{"name": net.name, "pins": list(net.pins)} for net in project.nets],
            "parser_warnings": list(project.warnings),
        }


def canonical_ref(value: str) -> str:
    return REF_CLEAN_RE.sub("", value.strip().upper())


def valid_positive_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return float(value).is_integer() and value > 0


def effective_quantity(value: Any) -> float:
    return float(value) if valid_positive_number(value) else 1.0


def classify_power_net(name: str) -> tuple[str, str] | None:
    """Return (family, canonical_rail) for common power-net names."""
    clean = re.sub(r"[\s+\-]+", "_", name.strip().upper()).strip("_")
    if not clean:
        return None
    if GROUND_RE.fullmatch(clean):
        return ("ground", "GROUND")
    candidate = clean.replace("_", "")
    candidate = POWER_PREFIX_RE.sub("", candidate)
    match = POWER_V_RE.fullmatch(candidate)
    if match:
        voltage = float(match.group(1).replace("_", "."))
        return ("positive", f"{voltage:g}V")
    match = POWER_VSPLIT_RE.fullmatch(candidate)
    if match:
        fractional = match.group(2) or "0"
        voltage = float(f"{match.group(1)}.{fractional}")
        return ("positive", f"{voltage:g}V")
    return None

def assignment_key(value: str) -> str:
    """Return a comparison key only for an assigned designator."""
    raw = value.strip()
    if not raw or "?" in raw or "？" in raw:
        return ""
    return canonical_ref(raw)


def build_bom_audit(project: ParsedProject) -> dict[str, Any]:
    groups: dict[str, list[Any]] = defaultdict(list)
    ordered_keys: list[str] = []
    for component in project.components:
        key = assignment_key(component.designator)
        if key:
            if key not in groups:
                ordered_keys.append(key)
            groups[key].append(component)

    seen: dict[str, list[int]] = defaultdict(list)
    unknown_entries: list[dict[str, Any]] = []
    invalid_lines: list[int] = []
    mismatches: list[dict[str, Any]] = []
    mismatch_keys: set[str] = set()

    for item in project.bom_items:
        if not item.designators:
            invalid_lines.append(item.index)
            continue
        line_keys: list[str] = []
        for raw_ref in item.designators:
            key = assignment_key(raw_ref)
            if not key or key in line_keys:
                continue
            line_keys.append(key)
            seen[key].append(item.index)
            if key not in groups:
                unknown_entries.append(
                    {"bom_index": item.index, "designator": raw_ref, "key": key}
                )
        if item.quantity is not None:
            expected = 0.0
            has_component = False
            for key in line_keys:
                for component in groups.get(key, ()):
                    has_component = True
                    expected += effective_quantity(component.quantity)
            if has_component and float(item.quantity) != expected:
                mismatch = {
                    "bom_index": item.index,
                    "designators": list(item.designators),
                    "bom_quantity": item.quantity,
                    "expected_quantity": expected,
                }
                mismatches.append(mismatch)
                mismatch_keys.update(line_keys)

    duplicates = [
        {"designator": key, "bom_indexes": indexes}
        for key, indexes in seen.items()
        if len(indexes) > 1
    ]

    missing_keys = [key for key in ordered_keys if key not in seen]
    first_display: dict[str, str] = {}
    for component in project.components:
        key = assignment_key(component.designator)
        if key and key not in first_display:
            first_display[key] = component.designator.strip()

    rows: list[dict[str, Any]] = []
    matched_count = 0
    for component in project.components:
        key = assignment_key(component.designator)
        bom_indexes = list(seen.get(key, ())) if key else []
        bom_quantities = [project.bom_items[index - 1].quantity for index in bom_indexes]
        if key:
            matched_count += 1 if bom_indexes else 0
        if not key:
            status, issue = "unassigned", "位号为空或处于待定状态，无法与 BOM 匹配"
        elif not bom_indexes:
            status, issue = "missing", "BOM 中缺少该元件的采购记录"
        elif key in mismatch_keys:
            status, issue = "mismatch", "BOM 数量与元件数量不一致"
        elif len(bom_indexes) > 1:
            status, issue = "duplicate", "BOM 中同一元件出现多条记录"
        else:
            status, issue = "ok", ""
        rows.append({
            "component_index": component.index,
            "designator": component.designator,
            "name": component.name,
            "footprint": component.footprint,
            "lcsc": component.lcsc,
            "quantity": component.quantity,
            "in_bom": bool(key and bom_indexes),
            "bom_indexes": bom_indexes,
            "bom_quantities": bom_quantities,
            "status": status,
            "issue": issue,
        })

    return {
        "total_components": len(project.components),
        "bom_lines": len(project.bom_items),
        "matched_components": matched_count,
        "missing_designators": [first_display[key] for key in missing_keys],
        "unknown_entries": unknown_entries,
        "duplicate_bom_entries": duplicates,
        "quantity_mismatches": mismatches,
        "invalid_bom_lines": invalid_lines,
        "component_rows": rows,
    }

def _format_number(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{float(value):g}"
    return "未知" if value is None else str(value)


class RuleEngine:
    """Run all hard checks and return sorted findings plus BOM audit data."""

    def __init__(self, strict: bool = False) -> None:
        self.strict = bool(strict)

    def evaluate(self, project: ParsedProject) -> PreflightResult:
        audit = build_bom_audit(project)
        findings: list[Finding] = []
        findings.extend(self._component_checks(project))
        findings.extend(self._bom_checks(project, audit))
        findings.extend(self._net_checks(project))
        findings.sort(
            key=lambda f: (
                SEVERITY_ORDER.get(f.severity, 99), f.rule_id, f.targets, f.message
            )
        )
        return PreflightResult(
            project=project,
            findings=findings,
            bom_audit=audit,
            strict=self.strict,
        )

    def _component_checks(self, project: ParsedProject) -> list[Finding]:
        findings: list[Finding] = []
        if not project.components:
            findings.append(Finding(
                rule_id="PROJECT_EMPTY", severity="ERROR", category="工程结构",
                title="工程没有任何元件",
                message="工程已成功解析，但元件列表为空，无法执行打样前检查。",
                suggestion="确认导出范围包含原理图/BOM，或检查 components/parts 字段是否为空。",
                targets=(), evidence={},
            ))
            return findings

        groups: dict[str, list[Any]] = defaultdict(list)
        for component in project.components:
            display = component.designator.strip() or f"元件 #{component.index}"
            key = assignment_key(component.designator)
            if not key:
                findings.append(Finding(
                    rule_id="UNASSIGNED_DESIGNATOR", severity="ERROR",
                    category="位号完整性", title="存在未完成的元件位号",
                    message=f"第 {component.index} 个元件的位号“{component.designator or '空'}”为空或仍包含问号。",
                    suggestion="在原理图中完成位号标注（Annotation）后重新导出工程。",
                    targets=(f"元件 #{component.index}",),
                    evidence={"component_index": component.index, "designator": component.designator},
                ))
            else:
                groups[key].append(component)

            if not component.footprint.strip():
                findings.append(Finding(
                    rule_id="MISSING_FOOTPRINT", severity="ERROR", category="封装完整性",
                    title="元件缺少封装", message=f"位号 {display} 未提供 PCB 封装/封装名。",
                    suggestion="为该元件绑定正确封装，并核对引脚间距、焊盘与装配方向。",
                    targets=(display,), evidence={"component_index": component.index, "name": component.name},
                ))
            if component.quantity is not None and not valid_positive_number(component.quantity):
                findings.append(Finding(
                    rule_id="INVALID_QUANTITY", severity="ERROR", category="数量一致性",
                    title="元件数量不是正整数", message=f"位号 {display} 的数量为 {_format_number(component.quantity)}，不满足正整数要求。",
                    suggestion="检查原理图多单元器件数量或导出字段，将 quantity/qty 修正为正整数。",
                    targets=(display,), evidence={"component_index": component.index, "quantity": component.quantity},
                ))
            if not component.lcsc.strip():
                findings.append(Finding(
                    rule_id="MISSING_LCSC", severity="WARNING", category="供应链完整性",
                    title="元件缺少立创编号", message=f"位号 {display}（{component.name or '未命名'}）没有 LCSC 立创商城编号。",
                    suggestion="在物料属性中补充立创商城编号（C 开头），或在 BOM 中标注为不贴片/自备料。",
                    targets=(display,), evidence={"component_index": component.index, "name": component.name},
                ))
            if not component.mpn.strip():
                findings.append(Finding(
                    rule_id="MISSING_MPN", severity="INFO", category="可制造性信息",
                    title="元件缺少制造商料号", message=f"位号 {display}（{component.name or '未命名'}）未填写 MPN，跨供应商替代时辨识度较低。",
                    suggestion="如已知精确料号，建议补充 MPN 与制造商；阻容等通用件可按团队规范处理。",
                    targets=(display,), evidence={"component_index": component.index, "name": component.name},
                ))

        for key, entries in groups.items():
            if len(entries) > 1:
                indexes = [component.index for component in entries]
                findings.append(Finding(
                    rule_id="DUPLICATE_DESIGNATOR", severity="ERROR", category="位号完整性",
                    title="位号重复", message=f"位号 {key} 被 {len(entries)} 个元件重复使用（元件序号：{indexes}）。",
                    suggestion="重新标注重复位号，确保每个元件实例在原理图和 PCB 中唯一。",
                    targets=tuple(component.designator.strip() for component in entries),
                    evidence={"designator": key, "component_indexes": indexes, "count": len(entries)},
                ))
        return findings

    def _bom_checks(self, project: ParsedProject, audit: dict[str, Any]) -> list[Finding]:
        findings: list[Finding] = []
        if not project.components:
            return findings
        if not project.bom_items:
            detail = "未找到 bom/bomItems 字段" if not project.bom_declared else "BOM 字段没有有效记录"
            findings.append(Finding(
                rule_id="BOM_MISSING", severity="ERROR", category="BOM 完整性",
                title="工程缺少 BOM 数据",
                message=f"{detail}，无法生成采购清单或核对贴片数量。",
                suggestion="导出 BOM，或在工程 JSON 中提供有效的 bom 数组。",
                targets=("BOM",), evidence={"bom_declared": project.bom_declared},
            ))
            return findings

        invalid_lines = audit["invalid_bom_lines"]
        if invalid_lines:
            findings.append(Finding(
                rule_id="BOM_INVALID_ENTRY", severity="ERROR", category="BOM 完整性",
                title="BOM 记录缺少位号",
                message=f"以下 BOM 行没有有效位号：{invalid_lines}。",
                suggestion="为每条 BOM 记录填写 designator/designators，或删除空行。",
                targets=tuple(f"BOM #{index}" for index in invalid_lines),
                evidence={"bom_indexes": invalid_lines},
            ))

        missing = audit["missing_designators"]
        if missing:
            findings.append(Finding(
                rule_id="BOM_MISSING_ENTRY", severity="ERROR", category="BOM 完整性",
                title="部分元件缺少 BOM 采购记录",
                message=f"{len(missing)} 个元件未出现在 BOM 中：{'、'.join(missing)}。",
                suggestion="补齐 BOM 行并核对位号、数量和立创编号，避免漏贴或漏采。",
                targets=tuple(missing),
                evidence={"missing_designators": list(missing), "bom_lines": len(project.bom_items)},
            ))

        unknown = audit["unknown_entries"]
        if unknown:
            details = "、".join(f"第 {entry['bom_index']} 行 {entry['designator']}" for entry in unknown)
            targets = tuple(dict.fromkeys(entry["designator"] for entry in unknown))
            findings.append(Finding(
                rule_id="BOM_UNKNOWN_DESIGNATOR", severity="WARNING", category="BOM 一致性",
                title="BOM 引用了工程中不存在的位号",
                message=f"BOM 中的未知位号：{details}。",
                suggestion="确认 BOM 是否来自旧版本，并与当前工程重新同步。",
                targets=targets, evidence={"entries": unknown},
            ))

        duplicates = audit["duplicate_bom_entries"]
        if duplicates:
            details = "；".join(
                f"{item['designator']} 出现在 BOM 行 {item['bom_indexes']}" for item in duplicates
            )
            findings.append(Finding(
                rule_id="BOM_DUPLICATE_ENTRY", severity="WARNING", category="BOM 一致性",
                title="BOM 中同一元件出现多条记录", message=details,
                suggestion="合并重复行，或明确区分贴片与自备料，避免采购数量重复累计。",
                targets=tuple(item["designator"] for item in duplicates),
                evidence={"duplicates": duplicates},
            ))

        for mismatch in audit["quantity_mismatches"]:
            references = "、".join(mismatch["designators"])
            findings.append(Finding(
                rule_id="BOM_QTY_MISMATCH", severity="ERROR", category="BOM 一致性",
                title="BOM 数量与元件数量不一致",
                message=(
                    f"BOM 第 {mismatch['bom_index']} 行（{references}）数量为 "
                    f"{_format_number(mismatch['bom_quantity'])}，对应元件有效数量合计为 "
                    f"{_format_number(mismatch['expected_quantity'])}。"
                ),
                suggestion="核对 multi-part 单元与 BOM 展开规则，使采购数量等于贴片数量。",
                targets=tuple(mismatch["designators"]), evidence=dict(mismatch),
            ))
        return findings

    def _net_checks(self, project: ParsedProject) -> list[Finding]:
        findings: list[Finding] = []
        if not project.nets:
            findings.append(Finding(
                rule_id="NO_NETS", severity="INFO", category="连接性信息",
                title="工程未提供网络表",
                message="未解析到 nets 字段，因此未执行电源网络命名与连接性检查。",
                suggestion="如需连接性检查，请导出包含 nets 的 JSON。",
                targets=(), evidence={},
            ))
            return findings

        rail_groups: dict[tuple[str, str], list[str]] = defaultdict(list)
        for net in project.nets:
            classified = classify_power_net(net.name)
            if classified and net.name not in rail_groups[classified]:
                rail_groups[classified].append(net.name)
        for (family, rail), names in sorted(rail_groups.items()):
            if len(names) > 1:
                label = "地网络" if family == "ground" else f"{rail} 电源域"
                findings.append(Finding(
                    rule_id="POWER_NET_NAMING", severity="WARNING", category="电源网络命名",
                    title="同一电源域出现多个网络名",
                    message=f"{label}出现多个网络名：{'、'.join(names)}。若本应相连，会被当成不同网络。",
                    suggestion="核对电源拓扑，统一本应等电位的网络名；刻意分区时保留隔离说明。",
                    targets=tuple(names),
                    evidence={"family": family, "rail": rail, "names": list(names)},
                ))

        for net in project.nets:
            if not net.pins:
                findings.append(Finding(
                    rule_id="NET_WITHOUT_PINS", severity="INFO", category="连接性信息",
                    title="网络未列出引脚", message=f"网络 {net.name} 没有提供连接引脚，无法核对连接关系。",
                    suggestion="确认导出是否包含网络节点；如不需要连接性检查可忽略。",
                    targets=(net.name,), evidence={"pin_count": 0},
                ))
            elif len(net.pins) == 1:
                findings.append(Finding(
                    rule_id="NET_SINGLE_PIN", severity="INFO", category="连接性信息",
                    title="网络仅连接一个引脚", message=f"网络 {net.name} 仅列出 1 个引脚：{net.pins[0]}。",
                    suggestion="若它是测试点或悬空网络可忽略，否则请检查是否漏连。",
                    targets=(net.name,), evidence={"pins": list(net.pins)},
                ))
        return findings
