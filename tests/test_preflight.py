from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from jlc_preflight import __version__
from jlc_preflight.cli import main
from jlc_preflight.eda_cli_adapter import EdaCliAdapter
from jlc_preflight.llm_advisor import LLMAdvisor, LLMAdvice, LLMConfig, config_from_env
from jlc_preflight.parser import ProjectIOError, ProjectParseError, parse_project
from jlc_preflight.reporter import build_error_report, build_report, render_json, render_markdown
from jlc_preflight.rules import RuleEngine, classify_power_net

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = REPO_ROOT / "examples"
GENERATOR_PATH = EXAMPLES / "generate_samples.py"


def _load_generator():
    spec = importlib.util.spec_from_file_location("jlc_preflight_sample_generator", GENERATOR_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GENERATOR = _load_generator()


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "JLC_PREFLIGHT_LLM_PROVIDER", "JLC_PREFLIGHT_LLM_API_KEY", "JLC_PREFLIGHT_LLM_MODEL",
        "JLC_PREFLIGHT_LLM_BASE_URL", "JLC_PREFLIGHT_LLM_TIMEOUT", "JLC_PREFLIGHT_LLM_ENDPOINT",
        "OPENAI_API_KEY", "OPENAI_BASE_URL", "GEMINI_API_KEY", "GEMINI_BASE_URL",
        "JLCEDA_CLI_PATH",
    ):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture(scope="session")
def generator():
    return GENERATOR


def _write_doc(path: Path, document: object) -> Path:
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return path


def test_parse_case1_zip_project() -> None:
    project = parse_project(EXAMPLES / "case1_stm32_minimal.eprj3")
    assert project.source_format == "zip"
    assert project.source_members == ("project/project.json",)
    assert project.project_name == "STM32F103C8T6 Minimal Board"
    assert len(project.components) == 11
    assert len(project.bom_items) == 11
    assert len(project.nets) == 8
    assert project.warnings == ()
    assert project.components[0].designator == "U1"
    assert project.components[0].lcsc == "C8734"
    assert project.components[0].quantity == 1


def test_parse_case2_zip_and_case3_plain_json() -> None:
    case2 = parse_project(EXAMPLES / "case2_buck_power.eprj3")
    assert case2.source_format == "zip"
    assert len(case2.components) == 14
    assert len(case2.bom_items) == 14
    assert len(case2.nets) == 9

    case3 = parse_project(EXAMPLES / "case3_defective_iot.eprj3")
    assert case3.source_format == "json"
    assert case3.source_members == ("inline-json",)
    assert len(case3.components) == 8
    assert len(case3.bom_items) == 5
    assert [net.name for net in case3.nets] == ["3V3", "VCC_3V3", "GND", "I2C_SDA", "BOOT"]


def test_corrupted_example_raises_controlled_error() -> None:
    with pytest.raises(ProjectParseError) as caught:
        parse_project(EXAMPLES / "case4_corrupted.eprj3")
    assert caught.value.code == "INVALID_ZIP"
    assert "ZIP" in caught.value.message


def test_parser_normalizes_aliases_wrapper_and_numeric_lcsc(tmp_path: Path) -> None:
    document = {
        "project": "Alias Board",
        "parts": [{
            "ref": "U1", "value": "MCU", "package": "QFN-32",
            "lcscPartNumber": "8734", "qty": "2", "mpn": "PART-1",
        }],
        "bomItems": {"items": [{"references": ["U1"], "qty": 2}]},
        "nets": {"VCC": ["U1.1", "C1.1"]},
    }
    parsed = parse_project(_write_doc(tmp_path / "alias.eprj3", document))
    assert parsed.project_name == "Alias Board"
    assert parsed.components[0].name == "MCU"
    assert parsed.components[0].footprint == "QFN-32"
    assert parsed.components[0].lcsc == "C8734"
    assert parsed.components[0].quantity == 2
    assert parsed.bom_items[0].designators == ("U1",)
    assert parsed.bom_items[0].quantity == 2
    assert parsed.nets[0].pins == ("U1.1", "C1.1")


def test_parser_accepts_root_component_list(tmp_path: Path) -> None:
    document = [{"designator": "R1", "name": "1k", "footprint": "R0603", "lcsc": "C1", "quantity": 1, "mpn": "X"}]
    parsed = parse_project(_write_doc(tmp_path / "list.eprj3", document))
    assert parsed.source_format == "json"
    assert len(parsed.components) == 1
    assert parsed.components[0].designator == "R1"
    assert parsed.bom_items == ()


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        (b"", "EMPTY_FILE"),
        (b"\x80\x81", "INVALID_ENCODING"),
        (b"{bad", "INVALID_JSON"),
        (b'{"foo":"bar"}', "UNRECOGNIZED_PROJECT"),
        (b'{"components":{}}', "INVALID_SCHEMA"),
    ],
)
def test_parser_rejects_bad_payloads(tmp_path: Path, payload: bytes, code: str) -> None:
    path = tmp_path / f"{code}.eprj3"
    path.write_bytes(payload)
    with pytest.raises(ProjectParseError) as caught:
        parse_project(path)
    assert caught.value.code == code


def test_archive_without_recognized_json_is_rejected(tmp_path: Path) -> None:
    text_only = tmp_path / "text.zip"
    with zipfile.ZipFile(text_only, "w") as archive:
        archive.writestr("notes.txt", "hello")
    manifest_only = tmp_path / "manifest.zip"
    with zipfile.ZipFile(manifest_only, "w") as archive:
        archive.writestr("manifest.json", "{}")
    for path in (text_only, manifest_only):
        with pytest.raises(ProjectParseError) as caught:
            parse_project(path)
        assert caught.value.code == "ARCHIVE_NO_PROJECT_JSON"


def test_archive_skips_broken_members_and_selects_valid_project(tmp_path: Path) -> None:
    archive_path = tmp_path / "mixed.eprj3"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", "{}")
        archive.writestr("broken.json", "{not json")
        archive.writestr("project/project.json", json.dumps({
            "project": {"name": "Selected"},
            "components": [{"designator": "R1", "footprint": "R0603", "lcsc": "C1", "quantity": 1}],
            "bom": [{"designator": "R1", "quantity": 1}],
        }))
    parsed = parse_project(archive_path)
    assert parsed.source_members == ("project/project.json",)
    assert parsed.project_name == "Selected"


def test_parser_io_errors_and_graceful_entry_warnings(tmp_path: Path) -> None:
    with pytest.raises(ProjectIOError) as caught:
        parse_project(tmp_path / "missing.eprj3")
    assert caught.value.code == "FILE_NOT_FOUND"
    with pytest.raises(ProjectIOError) as caught:
        parse_project(tmp_path)
    assert caught.value.code == "NOT_A_FILE"

    document = {
        "components": [
            {"designator": "R1", "footprint": "R0603", "lcsc": "C1", "quantity": 1},
            42,
            {"designator": "R2", "footprint": "R0603", "lcsc": "C2", "quantity": 1},
        ],
        "bom": [{"placement": "top"}, "not-an-object"],
        "nets": [{"pins": ["R1.1"]}],
    }
    parsed = parse_project(_write_doc(tmp_path / "warnings.eprj3", document))
    assert [item.designator for item in parsed.components] == ["R1", "R2"]
    assert len(parsed.warnings) == 3


def _evaluate_example(name: str, strict: bool = False):
    return RuleEngine(strict=strict).evaluate(parse_project(EXAMPLES / name))


def test_case1_rules_and_bom_audit_are_clean() -> None:
    result = _evaluate_example("case1_stm32_minimal.eprj3")
    assert result.counts == {"ERROR": 0, "WARNING": 0, "INFO": 0}
    assert result.preflight_passed
    assert result.gate_passed
    assert result.findings == []
    audit = result.bom_audit
    assert audit["total_components"] == 11
    assert audit["matched_components"] == 11
    assert audit["missing_designators"] == []
    assert audit["unknown_entries"] == []
    assert all(row["status"] == "ok" for row in audit["component_rows"])


def test_case2_warnings_and_strict_mode_gate() -> None:
    standard = _evaluate_example("case2_buck_power.eprj3", strict=False)
    assert standard.counts == {"ERROR": 0, "WARNING": 3, "INFO": 0}
    assert standard.preflight_passed
    assert standard.gate_passed
    rule_ids = sorted(finding.rule_id for finding in standard.findings)
    assert rule_ids == ["MISSING_LCSC", "MISSING_LCSC", "POWER_NET_NAMING"]
    lcsc_targets = {
        target for finding in standard.findings if finding.rule_id == "MISSING_LCSC"
        for target in finding.targets
    }
    assert lcsc_targets == {"C3", "R3"}

    strict = _evaluate_example("case2_buck_power.eprj3", strict=True)
    assert strict.preflight_passed
    assert not strict.gate_passed
    assert strict.counts == standard.counts


def test_case3_triggers_expected_errors_warnings_and_audit_states() -> None:
    result = _evaluate_example("case3_defective_iot.eprj3", strict=True)
    assert result.counts == {"ERROR": 8, "WARNING": 3, "INFO": 3}
    assert not result.preflight_passed
    assert not result.gate_passed
    rule_ids = {finding.rule_id for finding in result.findings}
    expected = {
        "DUPLICATE_DESIGNATOR", "UNASSIGNED_DESIGNATOR", "MISSING_FOOTPRINT",
        "INVALID_QUANTITY", "BOM_INVALID_ENTRY", "BOM_MISSING_ENTRY",
        "BOM_QTY_MISMATCH", "MISSING_LCSC", "POWER_NET_NAMING",
        "BOM_UNKNOWN_DESIGNATOR", "MISSING_MPN", "NET_SINGLE_PIN", "NET_WITHOUT_PINS",
    }
    assert rule_ids == expected
    assert sum(finding.rule_id == "BOM_QTY_MISMATCH" for finding in result.findings) == 2

    audit = result.bom_audit
    assert audit["missing_designators"] == ["C2", "L1", "D1"]
    assert audit["unknown_entries"] == [{"bom_index": 4, "designator": "X9", "key": "X9"}]
    assert audit["invalid_bom_lines"] == [5]
    assert audit["duplicate_bom_entries"] == []
    assert [item["expected_quantity"] for item in audit["quantity_mismatches"]] == [2.0, 1.0]
    assert [row["status"] for row in audit["component_rows"]] == [
        "mismatch", "mismatch", "unassigned", "mismatch", "ok", "missing", "missing", "missing",
    ]


def _component(designator: str = "R1", **extra):
    item = {"designator": designator, "name": "1k", "footprint": "R0603", "lcsc": "C1", "quantity": 1, "mpn": "M1"}
    item.update(extra)
    return item


def test_empty_project_and_missing_bom_rules(tmp_path: Path) -> None:
    empty_path = _write_doc(tmp_path / "empty-project.eprj3", {"components": []})
    empty = RuleEngine().evaluate(parse_project(empty_path))
    assert [finding.rule_id for finding in empty.findings] == ["PROJECT_EMPTY", "NO_NETS"]

    no_bom_path = _write_doc(tmp_path / "no-bom.eprj3", {"components": [_component()]})
    no_bom = RuleEngine().evaluate(parse_project(no_bom_path))
    assert [finding.rule_id for finding in no_bom.findings] == ["BOM_MISSING", "NO_NETS"]
    assert no_bom.findings[0].evidence == {"bom_declared": False}

    declared_empty = _write_doc(tmp_path / "declared-empty.eprj3", {"components": [_component()], "bom": []})
    declared = RuleEngine().evaluate(parse_project(declared_empty))
    assert [finding.rule_id for finding in declared.findings] == ["BOM_MISSING", "NO_NETS"]
    assert declared.findings[0].evidence == {"bom_declared": True}


def test_bom_duplicate_lines_and_unknown_designator(tmp_path: Path) -> None:
    document = {
        "components": [_component("U1"), _component("C1", name="100nF", footprint="C0603")],
        "bom": [
            {"designator": "U1", "quantity": 1}, {"designator": "U1", "quantity": 1},
            {"designator": "C1", "quantity": 1}, {"designator": "X9", "quantity": 1},
        ],
        "nets": [{"name": "GND", "pins": ["U1.1", "C1.1"]}],
    }
    result = RuleEngine().evaluate(parse_project(_write_doc(tmp_path / "dups.eprj3", document)))
    assert result.counts == {"ERROR": 0, "WARNING": 2, "INFO": 0}
    assert sorted(finding.rule_id for finding in result.findings) == ["BOM_DUPLICATE_ENTRY", "BOM_UNKNOWN_DESIGNATOR"]
    assert result.bom_audit["duplicate_bom_entries"] == [{"designator": "U1", "bom_indexes": [1, 2]}]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("3V3", ("positive", "3.3V")),
        ("+3.3V", ("positive", "3.3V")),
        ("VCC_3V3", ("positive", "3.3V")),
        ("VCC5V", ("positive", "5V")),
        ("12V", ("positive", "12V")),
        ("GND", ("ground", "GROUND")),
        ("AGND", ("ground", "GROUND")),
        ("SIGNAL_A", None),
    ],
)
def test_classify_power_net(name: str, expected) -> None:
    assert classify_power_net(name) == expected


def test_reporter_builds_structured_json_and_markdown() -> None:
    result = _evaluate_example("case3_defective_iot.eprj3", strict=True)
    advice = LLMAdvice(
        status="completed", enabled=True, provider="openai", model="demo-model",
        content="## 复核建议\n- 优先核对位号重复与 BOM 缺失。",
    )
    report = build_report(result, advice, generated_at="2026-12-17T00:00:00Z")
    data = json.loads(render_json(report))
    assert data["kind"] == "preflight_report"
    assert data["schema_version"] == "1.0"
    assert data["status"] == "fail"
    assert data["summary"]["errors"] == 8
    assert data["summary"]["gate_passed"] is False
    assert data["ai_advisor"]["status"] == "completed"
    assert len(data["findings"]) == 14

    markdown = render_markdown(report)
    for heading in (
        "## 工程概览", "## 体检汇总", "## 规则发现", "## BOM 审计",
        "## 网络概览", "## AI 语义诊断", "## 解析提示",
    ):
        assert heading in markdown
    assert "体检结论：未通过" in markdown
    assert "`DUPLICATE_DESIGNATOR`" in markdown
    assert "优先核对位号重复" in markdown
    assert "| U1 |" in markdown
    assert "BOM 数量" in markdown


def test_reporter_error_document_for_parse_failure() -> None:
    try:
        parse_project(EXAMPLES / "case4_corrupted.eprj3")
    except ProjectParseError as error:
        report = build_error_report(EXAMPLES / "case4_corrupted.eprj3", error, generated_at="2026-12-17T00:00:00Z")
    else:
        pytest.fail("corrupted sample should not parse")
    data = json.loads(render_json(report))
    assert data["kind"] == "error_report"
    assert data["status"] == "error"
    assert data["error"]["code"] == "INVALID_ZIP"
    markdown = render_markdown(report)
    assert "输入解析失败" in markdown
    assert "INVALID_ZIP" in markdown
    assert "Traceback" not in markdown


class FakeResponse:
    def __init__(self, status_code: int = 200, payload=None, invalid_json: bool = False, content: bytes = b"{}"):
        self.status_code = status_code
        self._payload = {} if payload is None else payload
        self._invalid_json = invalid_json
        self.content = content

    def json(self):
        if self._invalid_json:
            raise ValueError("not json")
        return self._payload


def _llm_config(provider: str = "openai", key: str = "secret-key") -> LLMConfig:
    return LLMConfig(provider=provider, model="test-model", base_url="https://llm.invalid/v1", timeout=1.0, api_key=key)


@pytest.fixture
def llm_result():
    return RuleEngine().evaluate(parse_project(EXAMPLES / "case2_buck_power.eprj3"))


def test_llm_config_env_selection_and_safe_public_dict() -> None:
    default = config_from_env({})
    assert default.provider == "openai"
    assert default.model == "gpt-4o-mini"
    assert default.timeout == 30.0
    assert default.api_key == ""
    assert default.public_dict()["api_key_configured"] is False
    assert "api_key" not in default.public_dict()

    gemini = config_from_env({"GEMINI_API_KEY": "gem-secret"})
    assert gemini.provider == "gemini"
    assert gemini.model == "gemini-2.5-flash"
    assert gemini.api_key_source == "GEMINI_API_KEY"
    assert "gem-secret" not in json.dumps(gemini.public_dict())

    common = config_from_env({
        "JLC_PREFLIGHT_LLM_PROVIDER": "gemini", "JLC_PREFLIGHT_LLM_API_KEY": "common-secret",
        "GEMINI_API_KEY": "gem-secret", "JLC_PREFLIGHT_LLM_TIMEOUT": "not-a-number",
    })
    assert common.provider == "gemini"
    assert common.api_key == "common-secret"
    assert common.api_key_source == "JLC_PREFLIGHT_LLM_API_KEY"
    assert common.timeout == 30.0


def test_llm_disabled_and_missing_key_degrade(llm_result) -> None:
    advisor = LLMAdvisor(_llm_config(key=""))
    disabled = advisor.review(llm_result, enabled=False)
    assert disabled.status == "disabled"
    assert disabled.enabled is False
    skipped = advisor.review(llm_result, enabled=True)
    assert skipped.status == "skipped"
    assert skipped.error == "NO_API_KEY"
    assert skipped.content == ""


def test_llm_openai_success_sends_bounded_prompt(monkeypatch, llm_result) -> None:
    captured: dict = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured.update(url=url, headers=headers, json=json, timeout=timeout)
        return FakeResponse(200, {"choices": [{"message": {"content": "## 复核建议\n检查去耦电容。"}}]})

    monkeypatch.setattr(requests, "post", fake_post)
    advice = LLMAdvisor(_llm_config()).review(llm_result, enabled=True)
    assert advice.status == "completed"
    assert advice.error == ""
    assert "检查去耦电容" in advice.content
    assert captured["url"] == "https://llm.invalid/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer secret-key"
    assert captured["json"]["model"] == "test-model"
    assert captured["json"]["messages"][0]["role"] == "system"
    assert "untrusted" in captured["json"]["messages"][0]["content"]
    assert "secret-key" not in json.dumps(advice.to_dict(), ensure_ascii=False)


def test_llm_gemini_success_uses_native_endenegenerate_content(monkeypatch, llm_result) -> None:
    captured: dict = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured.update(url=url, headers=headers, json=json, timeout=timeout)
        return FakeResponse(200, {"candidates": [{"content": {"parts": [{"text": "## 复核建议\n检查反馈网络。"}]}}]})

    monkeypatch.setattr(requests, "post", fake_post)
    config = _llm_config(provider="gemini", key="gem-secret")
    advice = LLMAdvisor(config).review(llm_result, enabled=True)
    assert advice.status == "completed"
    assert "检查反馈网络" in advice.content
    assert captured["url"] == "https://llm.invalid/v1/models/test-model:generateContent"
    assert captured["headers"]["x-goog-api-key"] == "gem-secret"
    assert "gem-secret" not in json.dumps(advice.to_dict(), ensure_ascii=False)


@pytest.mark.parametrize(
    ("mode", "expected_error"),
    [
        ("timeout", "TIMEOUT"), ("http", "HTTP_503"),
        ("invalid_json", "INVALID_RESPONSE"), ("empty", "INVALID_RESPONSE"),
    ],
)
def test_llm_failures_degrade_without_leaking_key(monkeypatch, llm_result, mode: str, expected_error: str) -> None:
    def fake_post(url, headers=None, json=None, timeout=None):
        if mode == "timeout":
            raise requests.Timeout("secret-key timeout")
        if mode == "http":
            return FakeResponse(503, {})
        if mode == "invalid_json":
            return FakeResponse(200, invalid_json=True)
        return FakeResponse(200, {"choices": []})

    monkeypatch.setattr(requests, "post", fake_post)
    advice = LLMAdvisor(_llm_config(key="secret-key")).review(llm_result, enabled=True)
    assert advice.status == "failed"
    assert advice.error == expected_error
    assert advice.message
    assert "secret-key" not in json.dumps(advice.to_dict(), ensure_ascii=False)


def test_llm_unknown_provider_fails_without_network(monkeypatch, llm_result) -> None:
    monkeypatch.setattr(requests, "post", lambda *args, **kwargs: pytest.fail("network must not be called"))
    advice = LLMAdvisor(_llm_config(provider="anthropic", key="secret-key")).review(llm_result, enabled=True)
    assert advice.status == "failed"
    assert advice.error == "UNSUPPORTED_PROVIDER"
    assert "secret-key" not in json.dumps(advice.to_dict(), ensure_ascii=False)


def test_eda_cli_adapter_degrades_without_cli(tmp_path: Path) -> None:
    adapter = EdaCliAdapter(env={"PATH": ""})
    status = adapter.detect()
    assert status.available is False
    assert status.configured is False
    assert status.source == "missing"
    exported = adapter.export_bom_json(EXAMPLES / "case1_stm32_minimal.eprj3", tmp_path)
    assert exported.attempted is False
    assert exported.success is False
    assert exported.output_path is None
    assert "降级" in exported.message


def test_eda_cli_adapter_reports_invalid_configured_path(tmp_path: Path) -> None:
    missing = tmp_path / "missing-cli.exe"
    adapter = EdaCliAdapter(env={"PATH": "", "JLCEDA_CLI_PATH": str(missing)})
    status = adapter.detect()
    assert status.available is False
    assert status.configured is True
    assert status.source == "env"
    assert "不存在" in status.message


def test_eda_cli_adapter_probe_and_export_with_fake_executable(monkeypatch, tmp_path: Path) -> None:
    captured: list[list[str]] = []

    def fake_run(command, **kwargs):
        captured.append(list(command))
        if "--version" in command:
            return SimpleNamespace(returncode=0, stdout="jlc-eda 1.2.3\n", stderr="")
        output = Path(command[command.index("--output") + 1])
        output.write_text("[]", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("jlc_preflight.eda_cli_adapter.subprocess.run", fake_run)
    adapter = EdaCliAdapter(cli_path=sys.executable, env={"PATH": ""})
    status = adapter.detect()
    assert status.available is True
    assert status.source == "argument"
    assert status.version == "jlc-eda 1.2.3"

    exported = adapter.export_bom_json(EXAMPLES / "case1_stm32_minimal.eprj3", tmp_path)
    assert exported.attempted is True
    assert exported.success is True
    assert exported.output_path == str((tmp_path / "case1_stm32_minimal.bom.json").resolve())
    assert captured[-1][1:4] == ["bom", "export", str((EXAMPLES / "case1_stm32_minimal.eprj3").resolve())]


def test_sample_generator_is_deterministic(generator, tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    paths_first = generator.generate_samples(first)
    paths_second = generator.generate_samples(second)
    names = [
        "case1_stm32_minimal.eprj3", "case2_buck_power.eprj3",
        "case3_defective_iot.eprj3", "case4_corrupted.eprj3",
    ]
    assert [path.name for path in paths_first] == names
    assert [path.name for path in paths_second] == names
    for name in names:
        assert (first / name).is_file()
        assert (first / name).read_bytes() == (second / name).read_bytes()
    parsed = parse_project(first / names[0])
    assert parsed.project_name == "STM32F103C8T6 Minimal Board"
    with pytest.raises(ProjectParseError):
        parse_project(first / names[3])


def test_cli_version_help_and_usage_errors(capsys) -> None:
    assert main(["--version"]) == 0
    version_output = capsys.readouterr().out
    assert __version__ in version_output
    assert main(["--help"]) == 0
    help_output = capsys.readouterr().out
    for command in ("check", "batch", "demo", "doctor"):
        assert command in help_output

    assert main(["check"]) == 2
    assert main(["unknown-command"]) == 2
    assert "usage:" in capsys.readouterr().err.lower()


def test_cli_check_case1_json_pass(capsys) -> None:
    code = main(["check", str(EXAMPLES / "case1_stm32_minimal.eprj3"), "--format", "json"])
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["kind"] == "preflight_report"
    assert data["status"] == "pass"
    assert data["summary"]["errors"] == 0
    assert data["ai_advisor"]["status"] == "disabled"


def test_cli_check_case2_standard_passes_but_strict_fails(capsys) -> None:
    standard = main(["check", str(EXAMPLES / "case2_buck_power.eprj3"), "--format", "json"])
    standard_data = json.loads(capsys.readouterr().out)
    assert standard == 0
    assert standard_data["status"] == "pass"
    assert standard_data["summary"]["warnings"] == 3

    strict = main(["check", str(EXAMPLES / "case2_buck_power.eprj3"), "--strict"])
    strict_output = capsys.readouterr().out
    assert strict == 1
    assert "体检结论：未通过" in strict_output
    assert "严格模式下 WARNING 也会拦截" in strict_output
    assert "`POWER_NET_NAMING`" in strict_output


def test_cli_use_llm_without_key_degrades(capsys) -> None:
    code = main(["check", str(EXAMPLES / "case1_stm32_minimal.eprj3"), "--use-llm", "--format", "json"])
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ai_advisor"]["status"] == "skipped"
    assert data["ai_advisor"]["error"] == "NO_API_KEY"
    assert data["status"] != "error"


def test_cli_check_writes_output_file(capsys, tmp_path: Path) -> None:
    destination = tmp_path / "reports" / "case3.md"
    code = main([
        "check", str(EXAMPLES / "case3_defective_iot.eprj3"),
        "--strict", "--format", "markdown", "--output", str(destination),
    ])
    assert code == 1
    assert "报告已写入" in capsys.readouterr().out
    text = destination.read_text(encoding="utf-8")
    assert "# JLC-PreFlight 打样前检报告" in text
    assert "体检结论：未通过" in text
    assert "BOM 审计" in text


def test_cli_corrupted_input_returns_structured_error(capsys, tmp_path: Path) -> None:
    code = main(["check", str(EXAMPLES / "case4_corrupted.eprj3"), "--format", "json"])
    assert code == 3
    data = json.loads(capsys.readouterr().out)
    assert data["kind"] == "error_report"
    assert data["status"] == "error"
    assert data["error"]["code"] == "INVALID_ZIP"

    destination = tmp_path / "errors" / "corrupted.json"
    code = main([
        "check", str(EXAMPLES / "case4_corrupted.eprj3"), "--format", "json", "--output", str(destination),
    ])
    assert code == 3
    assert "错误报告已写入" in capsys.readouterr().out
    written = json.loads(destination.read_text(encoding="utf-8"))
    assert written["error"]["code"] == "INVALID_ZIP"


def test_cli_output_directory_for_check_is_controlled_error(capsys, tmp_path: Path) -> None:
    code = main([
        "check", str(EXAMPLES / "case1_stm32_minimal.eprj3"), "--output", str(tmp_path),
    ])
    assert code == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "OUTPUT_IS_DIRECTORY" in captured.err


def test_cli_batch_json_envelope_and_output_directory(capsys, tmp_path: Path) -> None:
    inputs = [
        str(EXAMPLES / "case1_stm32_minimal.eprj3"),
        str(EXAMPLES / "case2_buck_power.eprj3"),
        str(EXAMPLES / "case4_corrupted.eprj3"),
    ]
    code = main(["batch", *inputs, "--format", "json"])
    assert code == 3
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["kind"] == "batch_report"
    assert envelope["summary"] == {"total": 3, "passed": 2, "failed": 0, "errors": 1}
    assert [entry["status"] for entry in envelope["results"]] == ["pass", "pass", "error"]

    output_dir = tmp_path / "batch-out"
    code = main(["batch", *inputs, "--format", "json", "--output", str(output_dir)])
    assert code == 3
    assert "批量体检完成" in capsys.readouterr().out
    assert sorted(path.name for path in output_dir.iterdir()) == [
        "case1_stm32_minimal.json", "case2_buck_power.json", "case4_corrupted.json",
    ]
    assert json.loads((output_dir / "case1_stm32_minimal.json").read_text(encoding="utf-8"))["status"] == "pass"
    error_report = json.loads((output_dir / "case4_corrupted.json").read_text(encoding="utf-8"))
    assert error_report["kind"] == "error_report"
    assert error_report["error"]["code"] == "INVALID_ZIP"


def test_cli_batch_scans_directory_and_handles_empty_directory(generator, capsys, tmp_path: Path) -> None:
    bank = tmp_path / "bank"
    generator.generate_samples(bank)
    code = main(["batch", str(bank), "--format", "json"])
    data = json.loads(capsys.readouterr().out)
    assert code == 3
    assert data["summary"] == {"total": 4, "passed": 2, "failed": 1, "errors": 1}
    assert [entry["status"] for entry in data["results"]] == ["pass", "pass", "fail", "error"]

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    code = main(["batch", str(empty_dir), "--format", "json"])
    error = json.loads(capsys.readouterr().out)
    assert code == 3
    assert error["kind"] == "error_report"
    assert error["error"]["code"] == "NO_BATCH_FILES"


@pytest.mark.parametrize("command", ["batch", "demo"])
def test_cli_directory_output_must_be_a_directory(capsys, tmp_path: Path, command: str) -> None:
    occupied = tmp_path / "occupied.txt"
    occupied.write_text("keep", encoding="utf-8")
    if command == "batch":
        argv = ["batch", str(EXAMPLES / "case1_stm32_minimal.eprj3"), "--format", "json", "--output", str(occupied)]
    else:
        argv = ["demo", "--format", "json", "--output", str(occupied)]
    code = main(argv)
    assert code == 3
    error = json.loads(capsys.readouterr().out)
    assert error["error"]["code"] == "OUTPUT_NOT_DIRECTORY"
    assert occupied.read_text(encoding="utf-8") == "keep"


def test_cli_demo_json_standard_strict_and_output(capsys, tmp_path: Path) -> None:
    code = main(["demo", "--format", "json"])
    assert code == 0
    standard = json.loads(capsys.readouterr().out)
    assert standard["kind"] == "demo_report"
    assert standard["summary"] == {"total": 4, "passed": 2, "failed": 1, "errors": 1}
    assert [entry["status"] for entry in standard["results"]] == ["pass", "pass", "fail", "error"]
    assert standard["results"][3]["error_report"]["error"]["code"] == "INVALID_ZIP"

    code = main(["demo", "--format", "json", "--strict"])
    assert code == 0
    strict = json.loads(capsys.readouterr().out)
    assert strict["summary"] == {"total": 4, "passed": 1, "failed": 2, "errors": 1}

    output_dir = tmp_path / "demo-out"
    code = main(["demo", "--format", "json", "--output", str(output_dir)])
    assert code == 0
    assert "演示完成" in capsys.readouterr().out
    assert len(list(output_dir.glob("*.json"))) == 4
    assert json.loads((output_dir / "case4_corrupted.json").read_text(encoding="utf-8"))["kind"] == "error_report"


def test_cli_doctor_json_markdown_and_output(capsys, tmp_path: Path) -> None:
    code = main(["doctor", "--format", "json"])
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["kind"] == "doctor_report"
    assert data["tool"]["version"] == __version__
    assert isinstance(data["eda_cli"]["available"], bool)
    assert data["llm"]["api_key_configured"] is False
    assert "api_key" not in data["llm"]
    assert data["examples"]["present"] is True
    assert set(data["examples"]["cases"]) == {
        "case1_stm32_minimal.eprj3", "case2_buck_power.eprj3",
        "case3_defective_iot.eprj3", "case4_corrupted.eprj3",
    }

    code = main(["doctor"])
    assert code == 0
    markdown = capsys.readouterr().out
    assert "# JLC-PreFlight 环境诊断" in markdown
    assert "未配置" in markdown
    assert "EDA CLI" in markdown

    destination = tmp_path / "nested" / "doctor.json"
    code = main(["doctor", "--format", "json", "--output", str(destination)])
    assert code == 0
    assert "诊断结果已写入" in capsys.readouterr().out
    assert json.loads(destination.read_text(encoding="utf-8"))["kind"] == "doctor_report"


def test_cli_missing_file_returns_structured_error(capsys, tmp_path: Path) -> None:
    code = main(["check", str(tmp_path / "missing.eprj3"), "--format", "json"])
    assert code == 3
    error = json.loads(capsys.readouterr().out)
    assert error["error"]["code"] == "FILE_NOT_FOUND"
    assert error["status"] == "error"


def test_cli_batch_deduplicates_output_filenames(capsys, tmp_path: Path) -> None:
    source = (EXAMPLES / "case1_stm32_minimal.eprj3").read_bytes()
    first = tmp_path / "a" / "project.eprj3"
    second = tmp_path / "b" / "project.eprj3"
    for path in (first, second):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(source)
    output_dir = tmp_path / "out"
    code = main(["batch", str(first), str(second), "--format", "json", "--output", str(output_dir)])
    assert code == 0
    assert sorted(path.name for path in output_dir.iterdir()) == ["project-2.json", "project.json"]


def test_module_entrypoint_from_other_working_directory(tmp_path: Path) -> None:
    environment = os.environ.copy()
    source_path = str(REPO_ROOT / "src")
    existing = environment.get("PYTHONPATH", "")
    environment["PYTHONPATH"] = source_path + (os.pathsep + existing if existing else "")
    environment["PYTHONIOENCODING"] = "utf-8"
    completed = subprocess.run(
        [sys.executable, "-m", "jlc_preflight", "--version"],
        cwd=tmp_path, env=environment, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=20, check=False,
    )
    assert completed.returncode == 0
    assert __version__ in completed.stdout
    assert completed.stderr == ""
