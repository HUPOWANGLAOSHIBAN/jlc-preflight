# JLC-PreFlight — 嘉立创 EDA 智能打样前检与 BOM 审计

> **参赛话题**：<!-- TODO: 推送 GitHub 前请核对并替换为官网“统一参赛话题”原文字段 --> `#嘉立创EDA #AI驱动硬件开发 #工具生态热身赛 #AI Agent赛道`

**JLC-PreFlight** 是一款面向嘉立创 EDA 工程（`.eprj3` 压缩包及 JSON 导出）的**本地规则硬校验 + BOM 审计 + 可选 AI 语义诊断**工具与 Agent Skill，帮助硬件开发者在打样下单前快速拦截位号、封装、BOM 一致性、立创编号（LCSC）及电源网络命名等高频失误。

- **唯一门禁依据**：所有放行/拦截结论均由本地确定性规则引擎给出，不依赖云端或大模型幻觉。
- **优雅降级**：未安装嘉立创 EDA CLI 时自动回退至内置 `.eprj3` 解析器；未配置大模型 API Key 或网络异常时自动跳过/降级 AI 语义诊断，不影响主流程。
- **Agent 原生集成**：内置标准 [SKILL.md](skills/jlc-preflight/SKILL.md) 与结构化 JSON/Markdown 报告输出，可直接接入各类 AI Coding Agent 或 CI 门禁流水线。

---

## 目标验收表

| 编号 | 立项目标 | 验收标准 | 当前状态 | 对应模块 / 证据 |
| --- | --- | --- | --- | --- |
| G1 | `.eprj3` 工程解析与 EDA CLI 适配 | 支持 ZIP 归档、纯 JSON 导出与可选嘉立创 EDA CLI 适配，损坏包返回结构化错误 | 已完成 | `src/jlc_preflight/parser.py`、`eda_cli_adapter.py` |
| G2 | 打样前本地规则引擎与严格模式 | 覆盖位号、封装、数量、BOM 匹配、LCSC 编号、MPN、电源网络命名与单引脚网络，支持 `--strict` | 已完成 | `src/jlc_preflight/rules.py` |
| G3 | BOM 审计与双格式报告输出 | 输出元件级 BOM 对账明细，支持中文 Markdown 与机读 JSON 报告 | 已完成 | `src/jlc_preflight/reporter.py` |
| G4 | 可选 AI 语义诊断与离线降级 | 支持 OpenAI / Gemini 接口与环境变量配置；无 Key、超时或异常时自动降级且不覆盖门禁 | 已完成 | `src/jlc_preflight/llm_advisor.py` |
| G5 | CLI 入口与 Agent Skill 封装 | 提供 `check`、`batch`、`demo`、`doctor` 子命令及标准退出码（0/1/2/3），配套 `SKILL.md` | 已完成 | `src/jlc_preflight/cli.py`、`skills/jlc-preflight/SKILL.md` |
| G6 | 可复现测试样例与自动化测试 | 提供 ≥3 个标准测试样例与异常样例，全量 `pytest` 单元测试通过 | 已完成 | `examples/generate_samples.py`、`tests/test_preflight.py`（48 passed） |

---

## 环境要求与安装步骤

- Python `>= 3.10`（已在 Python 3.14 Windows 环境验证通过）
- 依赖库：`requests>=2.28`（开发测试额外需要 `pytest>=8.0`）

```bash
# 1. 克隆仓库并进入项目目录
cd jlc-preflight

# 2. 以可编辑模式安装（含测试依赖）
pip install -e ".[dev]"

# 3. 确认 CLI 可用
jlc-preflight --version
```

> 若未将 Python Scripts 目录加入 `PATH`，可全程使用 `python -m jlc_preflight ...` 代替 `jlc-preflight ...`。

### 可选环境变量配置

- **嘉立创 EDA CLI**（可选）：设置 `JLCEDA_CLI_PATH` 指向本地 CLI 可执行文件；未配置时自动使用内置解析器。
- **AI 语义诊断**（可选，需配合 `--use-llm` 使用）：
  - `JLC_PREFLIGHT_LLM_PROVIDER`：`openai`（默认）或 `gemini`
  - `JLC_PREFLIGHT_LLM_API_KEY`（或复用 `OPENAI_API_KEY` / `GEMINI_API_KEY`）
  - `JLC_PREFLIGHT_LLM_MODEL`、`JLC_PREFLIGHT_LLM_BASE_URL`、`JLC_PREFLIGHT_LLM_TIMEOUT`

---

## 运行命令

```bash
# 环境自检（JSON 格式）
jlc-preflight doctor --format json

# 一键运行全部内置样例并输出 Markdown 报告
jlc-preflight demo

# 检查单个工程（标准模式）
jlc-preflight check examples/case1_stm32_minimal.eprj3

# 检查单个工程（严格门禁：WARNING 也视为失败，返回退出码 1）
jlc-preflight check examples/case2_buck_power.eprj3 --strict --format markdown --output reports/case2.md

# 批量检查目录下所有工程并输出 JSON 报告
jlc-preflight batch examples --format json --output reports/batch

# 运行自动化测试（48 个用例）
python -m pytest -v
```

### 退出码约定

| 退出码 | 含义 |
| --- | --- |
| `0` | 体检通过，或 `doctor` / `demo` 执行完成 |
| `1` | 规则门禁未通过（存在 `ERROR`，或 `--strict` 模式下存在 `WARNING`） |
| `2` | 命令行参数错误 |
| `3` | 输入解析失败（如损坏的 `.eprj3`）、文件不存在或运行错误 |

---

## 内置测试案例与预期结果

仓库 `examples/` 目录已内置 4 个确定性测试样例，也可通过 `python examples/generate_samples.py` 重新生成。

### 案例 1：`case1_stm32_minimal.eprj3`（规范 STM32F103C8T6 最小系统板）

- **场景**：物料、封装、LCSC 编号、BOM 数量与网络定义均完整的规范工程。
- **运行命令**：
  ```bash
  jlc-preflight check examples/case1_stm32_minimal.eprj3 --strict
  ```
- **预期结果**：
  - 退出码：`0`
  - 体检结论：**通过**（`ERROR: 0`、`WARNING: 0`、`INFO: 0`）
  - BOM 审计：元件总数 11，BOM 行数 11，已匹配 11，无差异。

### 案例 2：`case2_buck_power.eprj3`（TPS5430 降压电源模块 · 严格模式对照）

- **场景**：基础连接完整，但故意留空 `C3`、`R3` 的立创编号，且 3.3V 电源域同时出现 `3V3`、`VCC_3V3`、`+3.3V` 三种命名。
- **运行命令**：
  ```bash
  # 标准模式
  jlc-preflight check examples/case2_buck_power.eprj3
  # 严格模式
  jlc-preflight check examples/case2_buck_power.eprj3 --strict
  ```
- **预期结果**：
  - 标准模式：退出码 `0`（通过，提示 `WARNING: 3`：`MISSING_LCSC` x2、`POWER_NET_NAMING` x1）
  - 严格模式：退出码 `1`（门禁未通过，阻断含警告的工程进入打样）

### 案例 3：`case3_defective_iot.eprj3`（缺陷 IoT 节点板 · 多维度拦截）

- **场景**：纯 JSON 导出格式，故意注入重复位号 `U1`、未标注位号 `U?`、缺失封装 `R1`、数量为 0 `C2`、缺失 LCSC `C1`、缺失 MPN `L1`、BOM 缺行/未知位号 `X9`/数量不符、电源重名及单引脚/空引脚网络。
- **运行命令**：
  ```bash
  jlc-preflight check examples/case3_defective_iot.eprj3 --format json
  ```
- **预期结果**：
  - 退出码：`1`
  - 体检结论：**未通过**，精准检出所有 `ERROR`、`WARNING` 与 `INFO` 并输出结构化 BOM 差异摘要。

### 案例 4：`case4_corrupted.eprj3`（损坏压缩包 · 异常边界处理）

- **场景**：含非法 ZIP 载荷的损坏文件，验证异常边界下的结构化报错与可恢复提示。
- **运行命令**：
  ```bash
  jlc-preflight check examples/case4_corrupted.eprj3
  ```
- **预期结果**：
  - 退出码：`3`
  - 输出结构化解析失败报告（错误码 `INVALID_ZIP`，异常类型 `ProjectParseError`），不抛出未捕获堆栈崩溃。

---

## 目录结构

```text
jlc-preflight/
├── examples/                  # 样例生成器与 4 个确定性 .eprj3 样例
├── skills/jlc-preflight/      # Agent Skill 定义 (SKILL.md)
├── src/jlc_preflight/         # 核心源码（cli/parser/rules/bom/llm/reporter）
├── tests/                     # pytest 自动化测试套件
├── pyproject.toml             # 打包与 pytest 配置
└── README.md                  # 中文项目说明与验收表
```

## 现有限制

- 当前规则聚焦原理图/工程元数据与 BOM 级可制造性前检，不替代嘉立创 EDA 原理图 ERC、PCB DRC、SPICE 仿真或量产级 DFM 评审。
- 真实 `.eprj3` 专有二进制/内部扩展字段未在公开文档中覆盖时，建议配合嘉立创 EDA CLI 导出标准 JSON 或先通过 `doctor` 检查本地环境。
