from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Mapping

from . import __version__
from .rules import PreflightResult

SCHEMA_VERSION = "1.0"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _as_advice_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {"status": "disabled", "enabled": False, "provider": "", "model": "", "content": "", "message": "", "error": ""}
    if hasattr(value, "to_dict"):
        return dict(value.to_dict())
    if isinstance(value, Mapping):
        return dict(value)
    return {"status": "failed", "enabled": True, "error": "INVALID_ADVICE_OBJECT", "message": ""}


def build_report(
    result: PreflightResult,
    ai_advice: Any = None,
    *,
    generated_at: str | None = None,
) -> dict[str, Any]:
    snap = result.snapshot()
    summary = dict(snap["summary"])
    status = "pass" if result.gate_passed else "fail"
    summary["status"] = status
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "preflight_report",
        "tool": {"name": "jlc-preflight", "version": __version__},
        "generated_at": generated_at or _utc_now(),
        "input": {"path": str(result.project.path), "source_format": result.project.source_format},
        "strict": result.strict,
        "status": status,
        "summary": summary,
        "project": snap["project"],
        "findings": snap["findings"],
        "bom_audit": snap["bom_audit"],
        "nets": snap["nets"],
        "parser_warnings": snap["parser_warnings"],
        "ai_advisor": _as_advice_dict(ai_advice),
    }


def build_error_report(
    project_path: Any,
    error: BaseException,
    *,
    generated_at: str | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    code = str(getattr(error, "code", "UNEXPECTED_ERROR"))
    message = str(getattr(error, "message", str(error)))
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "error_report",
        "tool": {"name": "jlc-preflight", "version": __version__},
        "generated_at": generated_at or _utc_now(),
        "input": {"path": str(project_path), "source_format": None},
        "strict": strict,
        "status": "error",
        "error": {"code": code, "type": type(error).__name__, "message": message},
    }


def render_json(report: Mapping[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2) + "\n"


def _one_line(value: Any) -> str:
    return str(value).replace("\r", " ").replace("\n", " ").strip()


def _code(value: Any) -> str:
    return "`" + _one_line(value).replace("`", "'") + "`"


def _cell(value: Any) -> str:
    return _one_line(value).replace("|", "\\|")


def _qty(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return f"{value:g}"
    return _one_line(value)


def _render_overview(report: Mapping[str, Any]) -> list[str]:
    project = report.get("project", {})
    source = report.get("input", {})
    strict = bool(report.get("strict"))
    members = ", ".join(project.get("source_members", [])) or "—"
    rows = [
        ("工程名称", project.get("name") or "未提供"),
        ("单板名称", project.get("board") or "未提供"),
        ("版本", project.get("revision") or "未提供"),
        ("导出格式", project.get("source_format") or "未知"),
        ("解析成员", members),
        ("输入文件", source.get("path") or report.get("input", {}).get("path") or "—"),
        ("检查模式", "严格模式" if strict else "标准模式"),
    ]
    lines = ["## 工程概览", "", "| 项目 | 内容 |", "| --- | --- |"]
    lines.extend(f"| {_cell(key)} | {_cell(value)} |" for key, value in rows)
    return lines


def _render_summary(report: Mapping[str, Any]) -> list[str]:
    summary = report.get("summary", {})
    rows = [
        ("ERROR（严重）", summary.get("errors", 0)),
        ("WARNING（警告）", summary.get("warnings", 0)),
        ("INFO（建议）", summary.get("infos", 0)),
        ("规则发现总数", summary.get("total", 0)),
        ("规则门禁", "通过" if summary.get("gate_passed") else "未通过"),
        ("生成时间", report.get("generated_at", "—")),
    ]
    lines = ["## 体检汇总", "", "| 指标 | 数值 |", "| --- | --- |"]
    lines.extend(f"| {_cell(key)} | {_cell(value)} |" for key, value in rows)
    return lines


def _render_findings(report: Mapping[str, Any]) -> list[str]:
    findings = report.get("findings", [])
    lines = ["## 规则发现", ""]
    if not findings:
        lines.extend(["未发现任何规则问题。", ""])
        return lines
    groups = (
        ("ERROR", "严重"), ("WARNING", "警告"), ("INFO", "建议"),
    )
    for severity, label in groups:
        selected = [item for item in findings if item.get("severity") == severity]
        lines.append(f"### {severity} · {label}（{len(selected)}）")
        lines.append("")
        if not selected:
            lines.extend(["无。", ""])
            continue
        for index, item in enumerate(selected, start=1):
            targets = item.get("targets") or []
            if isinstance(targets, str):
                targets = [targets]
            lines.append(f"#### {index}. {_one_line(item.get('title', '未命名规则'))}")
            lines.append("")
            lines.append(f"- **规则**：{_code(item.get('rule_id', ''))}")
            lines.append(f"- **分类**：{_one_line(item.get('category', '—'))}")
            if targets:
                lines.append("- **对象**：" + "、".join(_code(value) for value in targets))
            lines.append(f"- **说明**：{_one_line(item.get('message', ''))}")
            lines.append(f"- **建议**：{_one_line(item.get('suggestion', ''))}")
            lines.append("")
    return lines


def _render_bom(report: Mapping[str, Any]) -> list[str]:
    audit = report.get("bom_audit", {})
    lines = ["## BOM 审计", "", "| 指标 | 数值 |", "| --- | --- |"]
    metrics = [
        ("元件总数", audit.get("total_components", 0)),
        ("BOM 行数", audit.get("bom_lines", 0)),
        ("已匹配元件", audit.get("matched_components", 0)),
        ("缺少记录", len(audit.get("missing_designators", []))),
        ("未知位号", len(audit.get("unknown_entries", []))),
        ("重复条目", len(audit.get("duplicate_bom_entries", []))),
        ("数量不符", len(audit.get("quantity_mismatches", []))),
    ]
    lines.extend(f"| {_cell(key)} | {_cell(value)} |" for key, value in metrics)
    notes: list[str] = []
    missing = audit.get("missing_designators", [])
    if missing:
        notes.append("缺失 BOM 记录：" + "、".join(_code(x) for x in missing))
    unknown = audit.get("unknown_entries", [])
    if unknown:
        notes.append("未知 BOM 位号：" + "、".join(f"第 {x.get('bom_index')} 行 {_code(x.get('designator', ''))}" for x in unknown))
    duplicates = audit.get("duplicate_bom_entries", [])
    if duplicates:
        notes.append("重复条目：" + "；".join(f"{_code(x.get('designator', ''))}（行 {x.get('bom_indexes', [])}）" for x in duplicates))
    mismatches = audit.get("quantity_mismatches", [])
    if mismatches:
        notes.append("数量不符：" + "；".join(f"BOM 第 {x.get('bom_index')} 行 {_qty(x.get('bom_quantity'))} ≠ {_qty(x.get('expected_quantity'))}" for x in mismatches))
    if notes:
        lines.extend(["", "### 差异摘要", ""])
        lines.extend("- " + note for note in notes)
    lines.extend(["", "### 元件明细", ""])
    rows = audit.get("component_rows", [])
    if not rows:
        lines.append("无元件明细。")
        return lines
    lines.extend(["| 位号 | 型号/参数 | 封装 | 立创编号 | 数量 | BOM 数量 | 状态 | 问题 |", "| --- | --- | --- | --- | --- | --- | --- | --- |"])
    labels = {"ok": "正常", "missing": "缺少记录", "mismatch": "数量不一致", "duplicate": "重复记录", "unassigned": "位号待定"}
    for row in rows:
        values = []
        for value in row.get("bom_quantities", []):
            text = _qty(value)
            if text not in values:
                values.append(text)
        cells = [
            row.get("designator") or "—", row.get("name") or "—", row.get("footprint") or "—",
            row.get("lcsc") or "—", _qty(row.get("quantity")), " / ".join(values) or "—",
            labels.get(row.get("status"), row.get("status") or "—"), row.get("issue") or "—",
        ]
        lines.append("| " + " | ".join(_cell(cell) for cell in cells) + " |")
    return lines


def _render_nets(report: Mapping[str, Any]) -> list[str]:
    nets = report.get("nets", [])
    lines = ["## 网络概览", ""]
    if not nets:
        lines.append("工程未提供网络表。")
        return lines
    lines.extend(["| 网络名 | 引脚数 | 连接引脚 |", "| --- | --- | --- |"])
    for net in nets:
        pins = net.get("pins", [])
        lines.append(f"| {_cell(net.get('name') or '—')} | {len(pins)} | {_cell('、'.join(str(p) for p in pins) or '—')} |")
    return lines


def _render_ai(report: Mapping[str, Any]) -> list[str]:
    advice = report.get("ai_advisor", {})
    status = advice.get("status", "disabled")
    lines = ["## AI 语义诊断", ""]
    if status == "completed":
        content = advice.get("content") or "（模型未返回内容）"
        lines.extend(str(content).splitlines())
    else:
        labels = {
            "disabled": "未启用", "skipped": "已降级", "not_requested": "未请求",
            "failed": "调用失败，已降级",
        }
        lines.append(f"- **状态**：{labels.get(status, status)}")
        message = advice.get("message") or "无补充说明。"
        lines.append(f"- **说明**：{_one_line(message)}")
        if advice.get("error"):
            lines.append(f"- **错误码**：{_code(advice.get('error'))}")
    lines.extend(["", "> AI 输出仅供补充复核，不覆盖本地规则的硬门禁结论。", ""])
    return lines


def _render_parser_warnings(report: Mapping[str, Any]) -> list[str]:
    warnings = report.get("parser_warnings", [])
    lines = ["## 解析提示", ""]
    if not warnings:
        lines.append("解析过程未产生额外提示。")
    else:
        lines.extend(f"- {_one_line(item)}" for item in warnings)
    return lines


def render_error_markdown(report: Mapping[str, Any]) -> str:
    error = report.get("error", {})
    source = report.get("input", {})
    lines = [
        "# JLC-PreFlight 打样前检报告", "",
        "> **体检结论：输入解析失败**", "",
        "## 失败详情", "", "| 字段 | 内容 |", "| --- | --- |",
        f"| 输入文件 | {_cell(source.get('path', '—'))} |",
        f"| 错误码 | {_cell(error.get('code', 'UNKNOWN'))} |",
        f"| 异常类型 | {_cell(error.get('type', 'Unknown'))} |",
        f"| 说明 | {_cell(error.get('message', ''))} |", "",
        "## 处理建议", "",
        "- 确认文件是有效的 `.eprj3` ZIP 归档或纯 JSON 工程导出。",
        "- 可运行 `python examples/generate_samples.py` 重新生成标准样例进行对照。",
        "- 若工程为 ZIP，确认包内存在包含 `components`、`bom` 或 `nets` 字段的 JSON。",
        "", "---", "由 JLC-PreFlight 自动生成。", "",
    ]
    return "\n".join(lines)


def render_markdown(report: Mapping[str, Any]) -> str:
    if report.get("kind") == "error_report":
        return render_error_markdown(report)
    summary = report.get("summary", {})
    errors = int(summary.get("errors", 0) or 0)
    warnings = int(summary.get("warnings", 0) or 0)
    strict = bool(report.get("strict"))
    if report.get("status") == "pass":
        conclusion = "通过（严格模式）" if strict else "通过"
    elif errors > 0:
        conclusion = "未通过（存在 ERROR 级严重问题）"
    elif strict and warnings > 0:
        conclusion = "未通过（严格模式下 WARNING 也会拦截）"
    else:
        conclusion = "未通过"
    lines = [
        "# JLC-PreFlight 打样前检报告", "",
        f"> **体检结论：{conclusion}**", "",
        "本地规则硬校验是唯一门禁依据；AI 语义诊断仅作为人工复核提示。", "",
    ]
    reporters = (
        _render_overview, _render_summary, _render_findings, _render_bom,
        _render_nets, _render_ai, _render_parser_warnings,
    )
    for renderer in reporters:
        lines.extend(renderer(report))
        lines.append("")
    lines.extend(["---", "由 JLC-PreFlight 自动生成。"])
    return "\n".join(lines).rstrip() + "\n"
