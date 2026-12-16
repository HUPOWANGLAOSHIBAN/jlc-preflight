# JLC-PreFlight 打样前检报告

> **体检结论：输入解析失败**

## 失败详情

| 字段 | 内容 |
| --- | --- |
| 输入文件 | D:\项目\日常对话\project-103-jlc-preflight\jlc-preflight\examples\case4_corrupted.eprj3 |
| 错误码 | INVALID_ZIP |
| 异常类型 | ProjectParseError |
| 说明 | 文件不是合法的 ZIP 工程包 |

## 处理建议

- 确认文件是有效的 `.eprj3` ZIP 归档或纯 JSON 工程导出。
- 可运行 `python examples/generate_samples.py` 重新生成标准样例进行对照。
- 若工程为 ZIP，确认包内存在包含 `components`、`bom` 或 `nets` 字段的 JSON。

---
由 JLC-PreFlight 自动生成。
