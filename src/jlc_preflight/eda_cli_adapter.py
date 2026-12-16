"""Optional adapter for a locally installed JLCEDA command-line tool."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Mapping

ENV_VAR = "JLCEDA_CLI_PATH"
FALLBACK_COMMANDS = ("jlc-eda", "easyeda-cli", "lc-eda")


@dataclass(frozen=True)
class EdaCliStatus:
    available: bool
    configured: bool
    source: str
    path: str | None
    version: str | None
    message: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class EdaCliExport:
    attempted: bool
    success: bool
    output_path: str | None
    message: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


class EdaCliAdapter:
    """Detect and optionally invoke a JLCEDA CLI with graceful fallback."""

    def __init__(
        self,
        cli_path: str | None = None,
        *,
        env: Mapping[str, str] | None = None,
        probe_timeout: float = 5.0,
        export_timeout: float = 30.0,
    ) -> None:
        self._cli_path = cli_path
        self._env = dict(os.environ if env is None else env)
        self._probe_timeout = probe_timeout
        self._export_timeout = export_timeout

    def _resolve_candidate(self) -> tuple[str | None, str, bool]:
        raw = (self._cli_path or "").strip()
        source = "argument" if raw else ""
        if not raw:
            raw = self._env.get(ENV_VAR, "").strip()
            source = "env" if raw else ""
        if not raw:
            for command in FALLBACK_COMMANDS:
                found = shutil.which(command, path=self._env.get("PATH"))
                if found:
                    return found, "path", True
            return None, "missing", False
        candidate = Path(raw).expanduser()
        if candidate.is_file():
            return str(candidate.resolve()), source, True
        found = shutil.which(raw, path=self._env.get("PATH"))
        if found:
            return found, source, True
        return raw, source, False

    def detect(self) -> EdaCliStatus:
        path, source, resolved = self._resolve_candidate()
        configured = source != "missing"
        if not path:
            return EdaCliStatus(False, False, "missing", None, None, "未检测到嘉立创 EDA CLI，将使用内置解析器。")
        if not resolved:
            return EdaCliStatus(False, True, source, path, None, "JLCEDA_CLI_PATH 指向的文件不存在或不可执行。")
        try:
            completed = subprocess.run(
                [path, "--version"], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=self._probe_timeout,
                check=False, shell=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return EdaCliStatus(False, True, source, path, None, f"CLI 探测失败：{type(exc).__name__}")
        output = (completed.stdout or completed.stderr or "").strip()
        version = output.splitlines()[0][:200] if output else None
        if completed.returncode == 0:
            message = "嘉立创 EDA CLI 可用。"
        else:
            message = f"CLI 存在，但 --version 返回退出码 {completed.returncode}。"
        return EdaCliStatus(True, True, source, path, version, message)

    def export_bom_json(
        self, project_path: str | Path, output_dir: str | Path
    ) -> EdaCliExport:
        """Invoke the optional CLI; return a failure result instead of raising."""
        try:
            project = Path(project_path).expanduser().resolve()
            destination = Path(output_dir).expanduser()
        except OSError as exc:
            return EdaCliExport(False, False, None, f"无法解析路径：{exc}")
        if not project.is_file():
            return EdaCliExport(False, False, None, "工程文件不存在，无法调用 EDA CLI。")
        status = self.detect()
        if not status.available or not status.path:
            return EdaCliExport(False, False, None, status.message + " 已降级到内置解析器。")
        try:
            destination.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return EdaCliExport(False, False, None, f"无法创建输出目录：{exc}")
        output_path = destination / f"{project.stem}.bom.json"
        command = [
            status.path, "bom", "export", str(project),
            "--format", "json", "--output", str(output_path),
        ]
        try:
            completed = subprocess.run(
                command, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=self._export_timeout, check=False, shell=False,
            )
        except subprocess.TimeoutExpired:
            return EdaCliExport(True, False, None, "EDA CLI 导出超时，已放弃。")
        except (OSError, subprocess.SubprocessError) as exc:
            return EdaCliExport(True, False, None, f"EDA CLI 调用失败：{type(exc).__name__}")
        if completed.returncode != 0:
            lines = (completed.stderr or completed.stdout or "").strip().splitlines()
            hint = lines[0][:200] if lines else ""
            return EdaCliExport(True, False, None, f"EDA CLI 导出失败（退出码 {completed.returncode}）：{hint}")
        if not output_path.is_file():
            return EdaCliExport(True, False, None, "EDA CLI 返回成功但未生成 BOM 文件。")
        return EdaCliExport(True, True, str(output_path.resolve()), "EDA CLI 已导出 BOM。")
