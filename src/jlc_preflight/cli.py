from __future__ import annotations

import argparse
import json
import platform
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .eda_cli_adapter import EdaCliAdapter
from .llm_advisor import LLMAdvisor
from .parser import PreflightError, parse_project
from .reporter import build_error_report, build_report, render_json, render_markdown
from .rules import PreflightResult, RuleEngine

FORMATS = ("markdown", "md", "json")
SCHEMA_VERSION = "1.0"
DEMO_CASES = (
    "case1_stm32_minimal.eprj3",
    "case2_buck_power.eprj3",
    "case3_defective_iot.eprj3",
    "case4_corrupted.eprj3",
)


class CliError(PreflightError):
    code = "CLI_ERROR"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _normalize_format(value: str) -> str:
    return "json" if value == "json" else "markdown"


def _render(report: Any, fmt: str) -> str:
    return render_json(report) if fmt == "json" else render_markdown(report)


def _add_pipeline_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--strict", action="store_true", help="严格模式：存在 WARNING 也视为门禁失败。")
    parser.add_argument("--use-llm", action="store_true", help="启用可选的 AI 语义诊断；无 Key 或失败时自动降级。")
    parser.add_argument("--format", dest="fmt", choices=FORMATS, default="markdown", help="报告格式：markdown（默认）或 json。")
    parser.add_argument("--output", "-o", metavar="PATH", help="写入文件或目录；不指定时输出到标准输出。")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jlc-preflight",
        description="JLC-PreFlight：嘉立创 EDA .eprj3 打样前硬校验与可选 AI 语义诊断。",
        epilog="退出码：0 通过/演示完成；1 规则门禁未通过；2 参数错误；3 输入解析或运行错误。",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    check = commands.add_parser("check", help="体检单个工程文件。")
    check.add_argument("target", help=".eprj3 压缩包、JSON 导出或测试样例路径。")
    _add_pipeline_options(check)

    batch = commands.add_parser("batch", help="批量体检多个工程或目录。")
    batch.add_argument("targets", nargs="+", help="工程文件或目录（目录仅扫描当前层的 .eprj3/.json）。")
    _add_pipeline_options(batch)

    demo = commands.add_parser("demo", help="运行内置四个样例并演示降级能力。")
    demo.add_argument("--examples-dir", type=Path, default=None, help="样例目录；默认使用仓库 examples/。")
    _add_pipeline_options(demo)

    doctor = commands.add_parser("doctor", help="诊断 Python、EDA CLI、LLM 配置等环境。")
    doctor.add_argument("--format", dest="fmt", choices=FORMATS, default="markdown", help="诊断输出格式。")
    doctor.add_argument("--output", "-o", metavar="PATH", help="写入诊断结果文件。")
    return parser


def _emit_stdout(text: str) -> None:
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except UnicodeEncodeError:
        data = text.encode(sys.stdout.encoding or "utf-8", errors="replace")
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


def _write_file(path: str | Path, text: str) -> Path:
    destination = Path(path).expanduser()
    if destination.exists() and destination.is_dir():
        raise CliError(f"输出路径是目录，不能写入单个报告：{destination}", code="OUTPUT_IS_DIRECTORY")
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except OSError as exc:
        raise CliError(f"无法写入输出文件 {destination}：{exc}", code="OUTPUT_WRITE_FAILED") from exc
    return destination


def _error_target(args: argparse.Namespace) -> str:
    target = getattr(args, "target", None)
    if target:
        return str(target)
    if getattr(args, "targets", None):
        return "batch"
    examples = getattr(args, "examples_dir", None)
    if examples:
        return str(examples)
    return str(getattr(args, "command", "command"))


def _emit_error(args: argparse.Namespace, error: BaseException) -> int:
    fmt = _normalize_format(getattr(args, "fmt", "markdown") or "markdown")
    report = build_error_report(_error_target(args), error, strict=bool(getattr(args, "strict", False)))
    text = _render(report, fmt)
    output = getattr(args, "output", None)
    command = getattr(args, "command", None)
    if output and command in {"check", "doctor"}:
        try:
            destination = _write_file(output, text)
        except CliError as write_error:
            sys.stderr.write(f"错误 [{write_error.code}]：{write_error.message}\n")
            return 3
        _emit_stdout(f"错误报告已写入：{destination}\n")
    else:
        _emit_stdout(text)
    return 3


def _evaluate(
    path: str | Path,
    *,
    strict: bool,
    use_llm: bool,
    advisor: LLMAdvisor,
) -> tuple[PreflightResult, dict[str, Any]]:
    result = RuleEngine(strict=strict).evaluate(parse_project(path))
    advice = advisor.review(result, enabled=use_llm)
    return result, build_report(result, advice)


def _run_check(args: argparse.Namespace) -> int:
    fmt = _normalize_format(args.fmt)
    result, report = _evaluate(
        args.target, strict=args.strict, use_llm=args.use_llm, advisor=LLMAdvisor()
    )
    text = _render(report, fmt)
    if args.output:
        destination = _write_file(args.output, text)
        _emit_stdout(f"报告已写入：{destination}\n")
    else:
        _emit_stdout(text)
    return 0 if result.gate_passed else 1


def _collect_batch_targets(inputs: Sequence[str]) -> list[Path]:
    collected: list[Path] = []
    seen: set[str] = set()
    for raw in inputs:
        path_input = Path(raw).expanduser()
        if path_input.is_dir():
            try:
                children = sorted(path_input.iterdir(), key=lambda item: item.name.lower())
            except OSError as exc:
                raise CliError(f"无法读取目录 {path_input}：{exc}", code="INPUT_READ_FAILED") from exc
            candidates = [item for item in children if item.is_file() and item.suffix.lower() in {".eprj3", ".json"}]
        else:
            candidates = [path_input]
        for candidate in candidates:
            key = str(candidate.resolve(strict=False)).lower()
            if key not in seen:
                seen.add(key)
                collected.append(candidate)
    if not collected:
        raise CliError("批处理没有找到任何工程文件（目录仅扫描当前层的 .eprj3/.json）。", code="NO_BATCH_FILES")
    return collected


def _batch_filename(target: Path, fmt: str, used: set[str]) -> str:
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", target.stem or "project").strip(" .") or "project"
    extension = ".json" if fmt == "json" else ".md"
    name = f"{stem}{extension}"
    counter = 2
    while name.lower() in used:
        name = f"{stem}-{counter}{extension}"
        counter += 1
    used.add(name.lower())
    return name


def _run_batch(args: argparse.Namespace) -> int:
    fmt = _normalize_format(args.fmt)
    targets = _collect_batch_targets(args.targets)
    output_dir: Path | None = None
    used_names: set[str] = set()
    if args.output:
        output_dir = Path(args.output).expanduser()
        if output_dir.exists() and not output_dir.is_dir():
            raise CliError(f"batch 的 --output 必须是目录：{output_dir}", code="OUTPUT_NOT_DIRECTORY")
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CliError(f"无法创建输出目录 {output_dir}：{exc}", code="OUTPUT_WRITE_FAILED") from exc

    advisor = LLMAdvisor()
    entries: list[dict[str, Any]] = []
    passed = failed = errors = 0
    for target in targets:
        try:
            _, report = _evaluate(target, strict=args.strict, use_llm=args.use_llm, advisor=advisor)
            status = report["status"]
            entry: dict[str, Any] = {"input": str(target), "status": status, "report": report}
            if status == "pass":
                passed += 1
            else:
                failed += 1
        except PreflightError as exc:
            entry = {"input": str(target), "status": "error", "error_report": build_error_report(target, exc, strict=args.strict)}
            errors += 1
        except Exception as exc:
            wrapped = CliError(f"未预期错误（{type(exc).__name__}）。", code="UNEXPECTED_ERROR")
            entry = {"input": str(target), "status": "error", "error_report": build_error_report(target, wrapped, strict=args.strict)}
            errors += 1
        entries.append(entry)
        if output_dir is not None:
            payload = entry["report"] if "report" in entry else entry["error_report"]
            _write_file(output_dir / _batch_filename(target, fmt, used_names), _render(payload, fmt))

    total = len(entries)
    summary_text = f"批量体检完成：共 {total} 个文件，通过 {passed}，未通过 {failed}，解析失败 {errors}。"
    if output_dir is not None:
        _emit_stdout(summary_text + f"\n输出目录：{output_dir}\n")
    elif fmt == "json":
        envelope = {
            "schema_version": SCHEMA_VERSION,
            "kind": "batch_report",
            "tool": {"name": "jlc-preflight", "version": __version__},
            "generated_at": _utc_now(),
            "summary": {"total": total, "passed": passed, "failed": failed, "errors": errors},
            "results": entries,
        }
        _emit_stdout(render_json(envelope))
    else:
        chunks = [render_markdown(entry["report"] if "report" in entry else entry["error_report"]) for entry in entries]
        _emit_stdout("\n\n---\n\n".join(chunks) + "\n\n" + summary_text + "\n")

    if errors:
        return 3
    if failed:
        return 1
    return 0


def _examples_dir(args: argparse.Namespace) -> Path:
    if args.examples_dir is not None:
        return Path(args.examples_dir).expanduser()
    return Path(__file__).resolve().parents[2] / "examples"


def _run_demo(args: argparse.Namespace) -> int:
    fmt = _normalize_format(args.fmt)
    directory = _examples_dir(args)
    if not directory.is_dir():
        raise CliError(f"样例目录不存在：{directory}", code="EXAMPLES_NOT_FOUND")
    missing = [name for name in DEMO_CASES if not (directory / name).is_file()]
    if missing:
        raise CliError("样例目录缺少文件：" + "、".join(missing), code="DEMO_FILES_MISSING")

    output_dir: Path | None = None
    used_names: set[str] = set()
    if args.output:
        output_dir = Path(args.output).expanduser()
        if output_dir.exists() and not output_dir.is_dir():
            raise CliError(f"demo 的 --output 必须是目录：{output_dir}", code="OUTPUT_NOT_DIRECTORY")
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CliError(f"无法创建输出目录 {output_dir}：{exc}", code="OUTPUT_WRITE_FAILED") from exc

    advisor = LLMAdvisor()
    entries: list[dict[str, Any]] = []
    passed = failed = errors = 0
    for name in DEMO_CASES:
        path = directory / name
        try:
            _, report = _evaluate(path, strict=args.strict, use_llm=args.use_llm, advisor=advisor)
            status = report["status"]
            entry: dict[str, Any] = {"input": str(path), "status": status, "report": report}
            if status == "pass":
                passed += 1
            else:
                failed += 1
        except PreflightError as exc:
            entry = {"input": str(path), "status": "error", "error_report": build_error_report(path, exc, strict=args.strict)}
            errors += 1
        except Exception as exc:
            wrapped = CliError(f"未预期错误（{type(exc).__name__}）。", code="UNEXPECTED_ERROR")
            entry = {"input": str(path), "status": "error", "error_report": build_error_report(path, wrapped, strict=args.strict)}
            errors += 1
        entries.append(entry)
        if output_dir is not None:
            payload = entry["report"] if "report" in entry else entry["error_report"]
            _write_file(output_dir / _batch_filename(path, fmt, used_names), _render(payload, fmt))

    summary_text = f"演示完成：共 {len(entries)} 个样例，通过 {passed}，门禁未通过 {failed}，解析异常 {errors}。"
    if output_dir is not None:
        _emit_stdout(summary_text + f"\n输出目录：{output_dir}\n")
    elif fmt == "json":
        envelope = {
            "schema_version": SCHEMA_VERSION,
            "kind": "demo_report",
            "tool": {"name": "jlc-preflight", "version": __version__},
            "generated_at": _utc_now(),
            "summary": {"total": len(entries), "passed": passed, "failed": failed, "errors": errors},
            "results": entries,
        }
        _emit_stdout(render_json(envelope))
    else:
        chunks = [render_markdown(entry["report"] if "report" in entry else entry["error_report"]) for entry in entries]
        _emit_stdout("\n\n---\n\n".join(chunks) + "\n\n" + summary_text + "\n")
    return 0


def _doctor_info() -> dict[str, Any]:
    examples = Path(__file__).resolve().parents[2] / "examples"
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "doctor_report",
        "tool": {"name": "jlc-preflight", "version": __version__},
        "generated_at": _utc_now(),
        "python": {"version": platform.python_version(), "executable": sys.executable},
        "eda_cli": EdaCliAdapter().detect().to_dict(),
        "llm": LLMAdvisor().config_summary(),
        "examples": {
            "directory": str(examples),
            "present": examples.is_dir(),
            "cases": {name: (examples / name).is_file() for name in DEMO_CASES},
        },
    }


def _render_doctor_markdown(info: dict[str, Any]) -> str:
    eda = info["eda_cli"]
    llm = info["llm"]
    examples = info["examples"]
    key_text = f"已配置（{llm.get('api_key_source')}）" if llm.get("api_key_configured") else "未配置"
    rows = [
        ("工具版本", info["tool"]["version"]),
        ("Python", info["python"]["version"]),
        ("EDA CLI", "可用" if eda.get("available") else "未安装，使用内置解析器降级"),
        ("EDA CLI 路径", eda.get("path") or "—"),
        ("EDA CLI 版本", eda.get("version") or "—"),
        ("LLM Provider", llm.get("provider") or "—"),
        ("LLM Model", llm.get("model") or "—"),
        ("LLM Key", key_text),
        ("LLM Endpoint", llm.get("endpoint") or llm.get("base_url") or "—"),
        ("样例目录", "可用" if examples.get("present") else "缺失"),
    ]
    lines = ["# JLC-PreFlight 环境诊断", "", "| 项目 | 结果 |", "| --- | --- |"]
    for key, value in rows:
        clean = str(value).replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {key} | {clean} |")
    return "\n".join(lines) + "\n"


def _run_doctor(args: argparse.Namespace) -> int:
    info = _doctor_info()
    fmt = _normalize_format(args.fmt)
    text = render_json(info) if fmt == "json" else _render_doctor_markdown(info)
    if args.output:
        destination = _write_file(args.output, text)
        _emit_stdout(f"诊断结果已写入：{destination}\n")
    else:
        _emit_stdout(text)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    handlers = {
        "check": _run_check,
        "batch": _run_batch,
        "demo": _run_demo,
        "doctor": _run_doctor,
    }
    try:
        return handlers[args.command](args)
    except KeyboardInterrupt:
        sys.stderr.write("已中断。\n")
        return 130
    except PreflightError as exc:
        return _emit_error(args, exc)
    except Exception as exc:
        wrapped = CliError(f"未预期运行时错误（{type(exc).__name__}）。", code="UNEXPECTED_ERROR")
        return _emit_error(args, wrapped)
