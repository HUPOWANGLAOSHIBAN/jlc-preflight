---
name: jlc-preflight
description: 对嘉立创 EDA 的 .eprj3 压缩工程或 JSON 导出执行本地规则硬校验、BOM 审计与可选 AI 语义诊断。当用户提出“打样前检查”“preflight”“BOM 审计”“检查 .eprj3 工程”或需要判断嘉立创 EDA 项目是否可进入打样流程时使用。
---

# JLC-PreFlight Agent Skill

本 Skill 通过 `jlc-preflight` CLI 完成“本地规则硬校验 + AI 语义软诊断”。本地规则是唯一门禁依据；AI 输出只作人工复核提示。

## 何时使用

- 用户要求检查单个 `.eprj3`、JSON 工程导出或打样前 BOM。
- 用户要求批量筛查一个目录中的嘉立创 EDA 工程。
- 用户需要结构化 JSON 报告、中文 Markdown 评审报告，或严格打样门禁结论。
- 用户明确要求对规则告警做 AI 语义补充分析（通过 `--use-llm` 开启）。

## 工作顺序

1. **确认命令入口**
   - 优先运行 `jlc-preflight --version`。
   - 若尚未加入 PATH，在仓库根目录运行 `python -m jlc_preflight --version`。
2. **先做环境诊断**
   - 运行 `jlc-preflight doctor --format json`。
   - 确认 `eda_cli.available` 与 `llm.api_key_configured`。二者缺失都属于正常降级，不影响本地规则执行。
3. **执行只读体检**
   - 单文件默认用 Markdown；机读消费用 `--format json`。
   - 需要 CI/评审门禁时加 `--strict`；需要 AI 补充时加 `--use-llm`。
4. **解释结果**
   - `status == "pass"`：门禁通过；仍应阅读 `WARNING` / `INFO` 建议。
   - `status == "fail"`：先修 `ERROR`；严格模式下 `WARNING` 也会导致失败。
   - `ai_advisor.status` 为 `disabled` / `skipped` / `failed` 时属于降级，不改变本地规则结论。
5. **只读边界**
   - 不自动改写用户的 `.eprj3`、原理图、BOM 或 PCB 文件。
   - 只输出报告；修复动作必须由用户审阅后执行。

## 退出码

| 退出码 | 含义 | Agent 后续动作 |
| --- | --- | --- |
| `0` | 门禁通过，或 `doctor` / `demo` 执行完成 | 汇总发现与 AI 建议 |
| `1` | 规则门禁未通过（`ERROR`，或严格模式下的 `WARNING`） | 按规则 ID 与对象逐项修复后重跑 |
| `2` | 命令行参数错误 | 修正命令后重试 |
| `3` | 输入解析失败、输出写入失败或运行错误 | 读取结构化错误报告，确认输入文件后重试 |

## 配置与隐私

- 仓库根目录运行：`python -m pip install -e .`；安装后入口为 `jlc-preflight`。
- LLM 全部通过环境变量配置：`JLC_PREFLIGHT_LLM_PROVIDER`（`openai` 或 `gemini`）、`JLC_PREFLIGHT_LLM_API_KEY`、`JLC_PREFLIGHT_LLM_MODEL`、`JLC_PREFLIGHT_LLM_BASE_URL`、`JLC_PREFLIGHT_LLM_TIMEOUT`、`JLC_PREFLIGHT_LLM_ENDPOINT`。
- 也兼容 `OPENAI_API_KEY` 与 `GEMINI_API_KEY`；不要把密钥写进命令行历史、报告或版本库。
- 嘉立创 EDA CLI 通过 `JLCEDA_CLI_PATH` 可选配置；未安装时使用内置 `.eprj3` 解析器。

## 三个可直接复制的命令

1. 单文件 JSON 报告（适合下游 Agent 或 CI 消费）：
   `jlc-preflight check examples/case3_defective_iot.eprj3 --format json --output reports/case3.json`
2. 严格门禁 Markdown 报告（有 WARNING 也不通过）：
   `jlc-preflight check "PROJECT.eprj3" --strict --format markdown --output reports/preflight.md`
3. 批量目录输出（每个输入生成一份报告）：
   `jlc-preflight batch "PROJECTS_DIR" --format json --output "reports/batch"`

## 报告解读要点

- 优先处理 `ERROR`，再评估 `WARNING`；`INFO` 仅作为改进建议。
- `BOM 审计` 的元件明细会标出 `missing` / `mismatch` / `duplicate` / `unassigned` 状态。
- `ERROR` 级规则通常包括：`UNASSIGNED_DESIGNATOR`、`DUPLICATE_DESIGNATOR`、`MISSING_FOOTPRINT`、`INVALID_QUANTITY`、`PROJECT_EMPTY`、`BOM_MISSING`、`BOM_MISSING_ENTRY`、`BOM_QTY_MISMATCH`。
- `WARNING`、`INFO` 的具体修复建议见每条 finding 的 `suggestion`；可结合 `--use-llm` 的补充诊断组织修复顺序。
- 本工具不替代原理图 ERC、PCB DRC、电气 SPICE 仿真、器件数据手册确认或量产 DFM 评审。
