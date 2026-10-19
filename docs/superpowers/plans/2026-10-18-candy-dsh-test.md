# 糖果测试 DeepSeek Harness 自动测试 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在糖果测试页新增第三个标签页，通过本机 DeepSeek Harness 自带 CLI 执行固定轮次的一次性任务，并复用既有判分、用量、耗时与统计展示。

**Architecture:** 新建 `dsh_runner.py` 封装运行时发现、状态检查、临时 patch 生成、子进程执行与事件解析；`dsh_routes.py` 只暴露状态接口，糖果单轮接口沿用 `candy_routes._timed_probe` 的统一计时与错误映射。前端沿用 Codex 标签页的路径检测与批次编排，模型只读展示。

**Tech Stack:** Python 3、Flask、`unittest`、原生 JavaScript ES modules、HTML/CSS。

**Spec:** `docs/superpowers/specs/2026-10-18-candy-dsh-test-design.md`

## Global Constraints

- 禁止使用 Git worktree；未经用户明确授权，禁止提交代码。本计划执行期间不创建提交。
- 仅支持 Windows；非 Windows 直接报“DeepSeek Harness 自动测试仅支持 Windows”。
- 每轮默认超时 600 秒，界面允许 30～1800 秒整数；默认 5 轮，允许 1～50 轮。
- 模型与推理强度只读跟随 DSH 桌面版配置，页面不提供模型选择器。
- 每次调用生成临时 patch，固定启用凭据与账号消费方、写入桌面版模型选择、固定只读沙盒 `sandbox: read-only` 与 `approval: never`。
- 题目只走标准输入；不拼接命令行、不经过 shell、不接受任意 CLI 参数。
- 页面与响应不得出现凭据、`thinking` 内容、内部日志或堆栈。
- 界面只保留与操作和结果理解直接相关的信息，不用小字展示开发要求、实现细节或内部约束。
- 指纹提取、归因算法、指纹库和 `unified_bank.json` 不得改动。
- 现有 170 个 Python 测试必须保持通过；基线命令：`.\.venv\Scripts\python.exe -m unittest discover -s tests -t .`（约 51 秒，OK）。

---

### Task 1: DSH 运行时发现

**Files:**
- Create: `dsh_runner.py`
- Create: `tests/test_dsh_runner.py`

**Interfaces:**
- Produces: `DshRuntime(path: str, source: str, version: str)`（frozen dataclass）
- Produces: `DshUnavailableError(RuntimeError)`
- Produces: `discover_dsh(explicit_path: str = "") -> DshRuntime`
- Produces: `_is_windows() -> bool`、`_inspect_candidate(path, source) -> DshRuntime | None`
- Constants: `DSH_VERSION_TIMEOUT = 15`

- [ ] **Step 1: 写发现优先级的失败测试**

在 `tests/test_dsh_runner.py` 建 `DshDiscoveryTests`，用 `tempfile.TemporaryDirectory` 建真实 `dsh.cmd` 文件，`patch("dsh_runner.subprocess.run")` 返回 `CompletedProcess(args=[], returncode=0, stdout="0.2.1-rc.2\n", stderr="")`，并 `patch("dsh_runner._is_windows", return_value=True)`。覆盖：

```python
def test_manual_path_wins(self):
    runtime = dsh_runner.discover_dsh(str(self.manual))
    self.assertEqual((runtime.path, runtime.source, runtime.version),
                     (str(self.manual.resolve()), "manual", "0.2.1-rc.2"))

def test_environment_variable_used_without_manual(self):
    with patch.dict(os.environ, {"MODELTRACE_DSH_PATH": str(self.env_path)}):
        self.assertEqual(dsh_runner.discover_dsh().source, "environment")

def test_desktop_install_discovered(self):
    with patch.dict(os.environ, {"LOCALAPPDATA": str(self.local_appdata),
                                 "MODELTRACE_DSH_PATH": ""}), \
         patch("dsh_runner.shutil.which", return_value=None):
        self.assertEqual(dsh_runner.discover_dsh().source, "desktop")

def test_path_lookup_used_last(self):
    with patch.dict(os.environ, {"LOCALAPPDATA": "", "MODELTRACE_DSH_PATH": ""}), \
         patch("dsh_runner.shutil.which", return_value=str(self.path_shim)):
        self.assertEqual(dsh_runner.discover_dsh().source, "path")

def test_invalid_candidates_are_rejected(self):
    # 文件名不是 dsh.cmd、文件不存在、--version 退出码非零、版本输出不合法
    for path, result in ((self.wrong_name, self.ok), (self.missing, self.ok),
                         (self.exe, self.failure), (self.exe, self.garbage)):
        with self.subTest(path=path, result=result), patch("dsh_runner.subprocess.run", return_value=result):
            with self.assertRaises(dsh_runner.DshUnavailableError):
                dsh_runner.discover_dsh(str(path))

def test_manual_path_never_falls_back(self):
    with patch("dsh_runner.shutil.which", return_value=str(self.path_shim)):
        with self.assertRaisesRegex(dsh_runner.DshUnavailableError, "路径无效"):
            dsh_runner.discover_dsh(str(self.missing))

def test_non_windows_rejected(self):
    with patch("dsh_runner._is_windows", return_value=False):
        with self.assertRaisesRegex(dsh_runner.DshUnavailableError, "Windows"):
            dsh_runner.discover_dsh()

def test_missing_everywhere_reports_desktop_install(self):
    with patch.dict(os.environ, {"LOCALAPPDATA": "", "MODELTRACE_DSH_PATH": ""}), \
         patch("dsh_runner.shutil.which", return_value=None):
        with self.assertRaisesRegex(dsh_runner.DshUnavailableError, "未找到 dsh.cmd"):
            dsh_runner.discover_dsh()
```

- [ ] **Step 2: 运行 RED**

Run: `.\.venv\Scripts\python.exe -m unittest tests.test_dsh_runner -v`

Expected: `ModuleNotFoundError: No module named 'dsh_runner'`。

- [ ] **Step 3: 实现发现逻辑**

```python
"""Discover and run the bundled DeepSeek Harness CLI for one-shot evaluations."""

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

DSH_VERSION_TIMEOUT = 15
_VERSION_PATTERN = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?")


@dataclass(frozen=True)
class DshRuntime:
    path: str
    source: str
    version: str


class DshUnavailableError(RuntimeError):
    """No usable Windows DeepSeek Harness CLI could be resolved."""


def _is_windows() -> bool:
    return sys.platform == "win32"


def _inspect_candidate(path, source):
    try:
        executable = Path(path).resolve()
        if executable.name.lower() != "dsh.cmd" or not executable.is_file():
            return None
        result = subprocess.run(
            [str(executable), "--version"], shell=False, capture_output=True,
            text=True, encoding="utf-8", timeout=DSH_VERSION_TIMEOUT,
        )
        version = result.stdout.strip()
        if result.returncode != 0 or _VERSION_PATTERN.fullmatch(version) is None:
            return None
        return DshRuntime(str(executable), source, version)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def discover_dsh(explicit_path: str = "") -> DshRuntime:
    if not _is_windows():
        raise DshUnavailableError("DeepSeek Harness 自动测试仅支持 Windows")
    if explicit_path:
        runtime = _inspect_candidate(explicit_path, "manual")
        if runtime is None:
            raise DshUnavailableError(f"DSH 路径无效或版本检查失败：{explicit_path}")
        return runtime

    environment_path = os.environ.get("MODELTRACE_DSH_PATH", "")
    if environment_path:
        runtime = _inspect_candidate(environment_path, "environment")
        if runtime is not None:
            return runtime

    local_appdata = os.environ.get("LOCALAPPDATA", "")
    if local_appdata:
        runtime = _inspect_candidate(
            Path(local_appdata) / "Programs" / "DeepSeek Harness" / "resources"
            / "runtime" / "cli" / "bin" / "dsh.cmd",
            "desktop",
        )
        if runtime is not None:
            return runtime

    path_candidate = shutil.which("dsh.cmd")
    if path_candidate:
        runtime = _inspect_candidate(path_candidate, "path")
        if runtime is not None:
            return runtime
    raise DshUnavailableError("未找到 dsh.cmd，请确认已安装 DeepSeek Harness 桌面版")
```

- [ ] **Step 4: 运行 GREEN**

Run: `.\.venv\Scripts\python.exe -m unittest tests.test_dsh_runner -v`

Expected: 全部通过。

### Task 2: 状态检查与桌面版模型读取

**Files:**
- Modify: `dsh_runner.py`
- Modify: `tests/test_dsh_runner.py`

**Interfaces:**
- Produces: `get_dsh_status(explicit_path: str = "") -> dict[str, object]`
- Produces: `_dsh_home() -> Path`、`_desktop_model_selection(home) -> dict | None`、`_signed_in(home) -> bool`
- Status shape: `{available, signed_in, path, source, version, model, error?}`
- Model shape: `{"provider": str, "model": str, "reasoning_effort": str | None}`

- [ ] **Step 1: 写状态与解析的失败测试**

用临时目录伪造 `<home>/profiles/desktop/cordis.patch.yml` 与 `<home>/.credentials.yaml`，`patch.dict(os.environ, {"DSH_HOME": str(home)})`。覆盖：

```python
DESKTOP_PATCH = '''# comment
- id: desktop-shell
  name: dsh-plugin-desktop
- id: agent-default-model
  name: "@deepseek-ai/dsh-agent-default-model"
  config:
    provider: deepseek-account
    model: deepseek-flash
    reasoningEffort: max
- id: ui-chat
  config:
    transcriptView: verbose
'''

def test_status_reports_version_model_and_login(self):
    self.write_patch(DESKTOP_PATCH)
    self.write_credentials("- kind: api-key\n  payload:\n    secret: value\n")
    with patch("dsh_runner.discover_dsh", return_value=self.runtime):
        status = dsh_runner.get_dsh_status()
    self.assertEqual(status, {
        "available": True, "signed_in": True, "path": "C:/dsh/dsh.cmd",
        "source": "desktop", "version": "0.2.1-rc.2",
        "model": {"provider": "deepseek-account", "model": "deepseek-flash",
                  "reasoning_effort": "max"},
    })

def test_model_is_null_without_desktop_entry(self):
    self.write_patch("- id: ui-chat\n  config:\n    enabled: true\n")
    with patch("dsh_runner.discover_dsh", return_value=self.runtime):
        self.assertIsNone(dsh_runner.get_dsh_status()["model"])

def test_model_is_null_when_provider_or_model_missing(self):
    self.write_patch("- id: agent-default-model\n  config:\n    provider: deepseek-account\n")
    with patch("dsh_runner.discover_dsh", return_value=self.runtime):
        self.assertIsNone(dsh_runner.get_dsh_status()["model"])

def test_entry_scan_stops_at_next_entry(self):
    self.write_patch(
        "- id: agent-default-model\n  config:\n    provider: deepseek-account\n"
        "- id: ui-chat\n  config:\n    model: not-a-model\n"
    )
    with patch("dsh_runner.discover_dsh", return_value=self.runtime):
        self.assertIsNone(dsh_runner.get_dsh_status()["model"])

def test_unknown_effort_is_dropped(self):
    self.write_patch(
        "- id: agent-default-model\n  config:\n    provider: deepseek-account\n"
        "    model: deepseek-flash\n    reasoningEffort: turbo\n"
    )
    with patch("dsh_runner.discover_dsh", return_value=self.runtime):
        self.assertEqual(dsh_runner.get_dsh_status()["model"], {
            "provider": "deepseek-account", "model": "deepseek-flash",
            "reasoning_effort": None,
        })

def test_signed_in_requires_records(self):
    self.write_credentials("version: 1\nrecords: []\n")
    with patch("dsh_runner.discover_dsh", return_value=self.runtime):
        self.assertFalse(dsh_runner.get_dsh_status()["signed_in"])

def test_unavailable_status_keeps_shape_and_error(self):
    with patch("dsh_runner.discover_dsh", side_effect=dsh_runner.DshUnavailableError("未找到 dsh.cmd")):
        status = dsh_runner.get_dsh_status()
    self.assertEqual(status["available"], False)
    self.assertEqual(status["error"], "未找到 dsh.cmd")
    self.assertIsNone(status["model"])
```

- [ ] **Step 2: 运行 RED**

Run: `.\.venv\Scripts\python.exe -m unittest tests.test_dsh_runner -v`

Expected: `AttributeError: module 'dsh_runner' has no attribute 'get_dsh_status'`。

- [ ] **Step 3: 实现状态读取**

```python
_EFFORTS = ("off", "minimal", "low", "medium", "high", "max", "xhigh")
_MODEL_PATTERN = re.compile(r"[A-Za-z0-9._/-]{1,128}")


def _dsh_home() -> Path:
    configured = os.environ.get("DSH_HOME", "").strip()
    if configured:
        return Path(configured)
    return Path(os.environ.get("USERPROFILE", Path.home())) / ".dsh"


def _desktop_model_selection(home: Path):
    try:
        lines = (home / "profiles" / "desktop" / "cordis.patch.yml").read_text(
            encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    inside = False
    values = {}
    for line in lines:
        stripped = line.strip()
        if re.fullmatch(r"-\s*id:\s*agent-default-model", stripped):
            inside = True
            continue
        if inside and re.fullmatch(r"-\s*id:.*", stripped):
            break
        if not inside:
            continue
        match = re.fullmatch(r"(provider|model|reasoningEffort):\s*(.+)", stripped)
        if match:
            values[match.group(1)] = match.group(2).strip().strip("'\"")
    provider, model = values.get("provider", ""), values.get("model", "")
    if _MODEL_PATTERN.fullmatch(provider) is None or _MODEL_PATTERN.fullmatch(model) is None:
        return None
    effort = values.get("reasoningEffort", "")
    return {
        "provider": provider, "model": model,
        "reasoning_effort": effort if effort in _EFFORTS else None,
    }


def _signed_in(home: Path) -> bool:
    try:
        text = (home / ".credentials.yaml").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    in_records = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("records:"):
            in_records = True
            continue
        if in_records and stripped.startswith("-"):
            return True
    return False


def get_dsh_status(explicit_path: str = "") -> dict[str, object]:
    status = {
        "available": False, "signed_in": False, "path": "", "source": "",
        "version": "", "model": None,
    }
    try:
        runtime = discover_dsh(explicit_path)
    except DshUnavailableError as error:
        status["error"] = str(error)
        return status
    home = _dsh_home()
    status.update(
        available=True, signed_in=_signed_in(home), path=runtime.path,
        source=runtime.source, version=runtime.version,
        model=_desktop_model_selection(home),
    )
    return status
```

- [ ] **Step 4: 运行 GREEN**

Run: `.\.venv\Scripts\python.exe -m unittest tests.test_dsh_runner -v`

Expected: 全部通过。

### Task 3: 单轮执行、临时 patch 与事件解析

**Files:**
- Modify: `dsh_runner.py`
- Modify: `tests/test_dsh_runner.py`

**Interfaces:**
- Produces: `DshExecutionError(StructuredCompletionError)`
- Produces: `request_dsh_completion_result(dsh_path: str, prompt: str, timeout: int = 600) -> dict[str, object]`
- Result shape: `{"text": str, "usage": {"input_tokens", "output_tokens", "reasoning_tokens"} | None}`
- Produces: `_patch_text(model) -> str`、`_dsh_args(runtime, patch_path) -> list[str]`、`_events(stdout) -> list[dict]`、`_step_usage(stdout) -> dict | None`、`_final_text(stdout) -> str`、`_failure_from_events(stdout) -> tuple[str | None, str | None]`、`_terminate_process_tree(process)`

- [ ] **Step 1: 写 patch、参数与解析的失败测试**

```python
def test_patch_enables_stored_credentials_and_read_only_sandbox(self):
    text = dsh_runner._patch_text({"provider": "deepseek-account", "model": "deepseek-flash",
                                   "reasoning_effort": "max"})
    for line in ("- id: credentials", "  disabled: false", "- id: authorization",
                 "- id: deepseek-account", "- id: agent-default-model",
                 "    provider: deepseek-account", "    model: deepseek-flash",
                 "    reasoningEffort: max", "        sandbox: read-only",
                 "        approval: never", "    defaultPreset: modeltrace-benchmark"):
        self.assertIn(line, text.splitlines())

def test_patch_omits_untrusted_model_fields(self):
    text = dsh_runner._patch_text({"provider": "bad model\n- id: hacked", "model": "x",
                                   "reasoning_effort": "turbo"})
    self.assertNotIn("agent-default-model", text)
    self.assertEqual(dsh_runner._patch_text(None).count("agent-default-model"), 0)

def test_arguments_are_fixed(self):
    args = dsh_runner._dsh_args(dsh_runner.DshRuntime("C:/dsh.cmd", "manual", "1.0.0"),
                                Path("C:/tmp/p.yml"))
    self.assertEqual(args, ["C:/dsh.cmd", "--profile", "headless",
                            "--patch", "C:/tmp/p.yml", "--json"])

def test_usage_includes_cache_input_and_reads_last_step(self):
    stdout = "\n".join([
        '{"type":"status","phase":"step_end","usage":{"inputTokens":100,"outputTokens":5,"cacheReadTokens":900}}',
        "not json at all",
        '{"type":"status","phase":"step_end","usage":{"inputTokens":20,"outputTokens":7,"cacheReadTokens":613,"cacheWriteTokens":0}}',
    ])
    self.assertEqual(dsh_runner._step_usage(stdout),
                     {"input_tokens": 633, "output_tokens": 7, "reasoning_tokens": None})

def test_usage_is_null_when_absent_or_invalid(self):
    self.assertIsNone(dsh_runner._step_usage('{"type":"final","text":"x"}'))
    self.assertIsNone(dsh_runner._step_usage(
        '{"type":"status","phase":"step_end","usage":{"outputTokens":-1}}'))

def test_final_text_reads_last_final_event(self):
    stdout = '{"type":"final","text":"a"}\n{"type":"final","text":"b"}\n'
    self.assertEqual(dsh_runner._final_text(stdout), "b")

def test_turn_failure_reports_code_and_message(self):
    stdout = ('{"type":"status","phase":"turn_end","turn":1,"reason":{"kind":"error",'
              '"error":{"code":"MISSING_CREDENTIAL","message":"no API key"}}}')
    self.assertEqual(dsh_runner._failure_from_events(stdout), ("MISSING_CREDENTIAL", "no API key"))
```

执行类测试用假的 `Popen`：`self.communicate = Mock(return_value=(stdout, ""))`，`returncode = 0`，`pid = 4321`，`patch("dsh_runner.subprocess.Popen", return_value=process)`，并 `patch("dsh_runner._terminate_process_tree")`。覆盖：

- 成功：`request_dsh_completion_result("", "题目", 600)` 返回
  `{"text": "21", "usage": {"input_tokens": 633, "output_tokens": 7, "reasoning_tokens": None}}`。
- 标准输入：`process.communicate.assert_called_once_with(input="题目", timeout=600)`；`Popen` 的 `popen_kwargs` 中 `shell is False`、`stdin is subprocess.PIPE`、`cwd` 指向存在的临时目录、`encoding == "utf-8"`。
- 临时文件：调用结束后 `cwd` 目录不存在，且运行期间该目录下的 patch 文件内容包含 `- id: credentials`。
- 非零退出 + `turn_end` error：抛 `DshExecutionError`，`details.text` 与 `details.usage` 保留。
- `MISSING_CREDENTIAL`：消息包含“未登录或缺少可用凭据”。
- 空 `final`：抛 `DshExecutionError("DeepSeek Harness 未返回有效回答")`。
- `subprocess.TimeoutExpired`：抛错包含“超过 600 秒”，且 `_terminate_process_tree` 被调用一次。
- `OSError`：抛“DeepSeek Harness 启动失败”。
- 错误文本中的 `Bearer secret`、`sk-abc` 被替换为 `[已隐藏]`。

- [ ] **Step 2: 运行 RED**

Run: `.\.venv\Scripts\python.exe -m unittest tests.test_dsh_runner -v`

Expected: `AttributeError: ... 'request_dsh_completion_result'`。

- [ ] **Step 3: 实现执行与解析**

要点（按此顺序实现，全部函数放在 `dsh_runner.py`）：

```python
from completion_errors import CompletionFailureDetails, StructuredCompletionError
import json, tempfile

_AUTH_CODES = {"MISSING_CREDENTIAL", "ACCOUNT_SIGN_IN_REQUIRED", "ACCOUNT_TOKEN_INVALID"}


class DshExecutionError(StructuredCompletionError):
    """An isolated DeepSeek Harness request failed."""


def _patch_text(model) -> str:
    lines = ["- id: credentials", "  disabled: false",
             "- id: authorization", "  disabled: false",
             "- id: deepseek-account", "  disabled: false"]
    if isinstance(model, dict):
        provider, name = model.get("provider", ""), model.get("model", "")
        if _MODEL_PATTERN.fullmatch(provider) and _MODEL_PATTERN.fullmatch(name):
            lines += ["- id: agent-default-model", "  config:",
                      f"    provider: {provider}", f"    model: {name}"]
            effort = model.get("reasoning_effort")
            if effort in _EFFORTS:
                lines.append(f"    reasoningEffort: {effort}")
    lines += ["- id: permission", "  config:", "    presets:",
              "      modeltrace-benchmark:", "        sandbox: read-only",
              "        approval: never", "    defaultPreset: modeltrace-benchmark"]
    return "\n".join(lines) + "\n"
```

- 事件解析：逐行 `json.loads`，`TypeError`/`ValueError` 跳过；只接受 `dict`。
- 用量：取最后一个含合法 `usage` 的 `step_end`；`input_tokens = inputTokens + cacheReadTokens + cacheWriteTokens`（缺项按 0，三项全缺为 `None`），`output_tokens` 单独校验，`reasoning_tokens` 恒为 `None`。
- 失败判定：存在 `error` 事件，或最后一个 `turn_end.reason.kind != "completed"`。
- 执行：`discover_dsh(dsh_path)` → `_desktop_model_selection(_dsh_home())` → `TemporaryDirectory(prefix="modeltrace-dsh-")` 内写 `profile.patch.yml`、建空的 `workspace/` → `subprocess.Popen(args, shell=False, stdin=PIPE, stdout=PIPE, stderr=PIPE, text=True, encoding="utf-8", errors="replace", cwd=str(workspace), creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)`。
- 超时：`except subprocess.TimeoutExpired` → 终止进程树 → 用 `error.output` 尽力解析 `details` → 抛 `DshExecutionError(f"DeepSeek Harness 执行超过 {timeout} 秒，已终止", details=...)`。
- 返回码非零或有失败事件：`DshExecutionError("DeepSeek Harness 执行失败" + 诊断, details=...)`；凭据类 code 映射为“DSH 未登录或缺少可用凭据，请在 DeepSeek Harness 桌面版完成登录”。
- 空回答：`DshExecutionError("DeepSeek Harness 未返回有效回答", details=...)`。
- `_terminate_process_tree` 与 `_sanitized_diagnostic` 按 `codex_runner.py` 的同名实现复制（`taskkill /PID <pid> /T /F` 后兜底 `kill()` 并 `communicate()` 回收）。

- [ ] **Step 4: 运行 GREEN**

Run: `.\.venv\Scripts\python.exe -m unittest tests.test_dsh_runner -v`

Expected: 全部通过。

### Task 4: HTTP 接口与蓝图注册

**Files:**
- Create: `dsh_routes.py`
- Modify: `candy_routes.py`
- Modify: `app.py`
- Create: `tests/test_dsh_routes.py`

**Interfaces:**
- Produces: `dsh_blueprint`，`POST /api/dsh/status`
- Produces: `POST /api/candy/dsh/probe`
- Consumes: `dsh_runner.get_dsh_status`、`dsh_runner.request_dsh_completion_result`

- [ ] **Step 1: 写接口的失败测试**

`tests/test_dsh_routes.py` 用独立 `Flask(__name__)` 注册 `dsh_blueprint` 与 `candy_blueprint`。文件顶部直接复制 `tests/test_candy_routes.py` 的 `PROMPT`、`QUESTION`、`USAGE`、`CORRECT` 四个常量（题目文本必须完全一致），并补充：

```python
import unittest
from unittest.mock import patch

from flask import Flask

from candy_routes import candy_blueprint
from completion_errors import CompletionFailureDetails
from dsh_runner import DshExecutionError
from dsh_routes import dsh_blueprint

STATUS = {
    "available": True, "signed_in": True, "path": "C:/dsh.cmd", "source": "desktop",
    "version": "0.2.1-rc.2",
    "model": {"provider": "deepseek-account", "model": "deepseek-flash",
              "reasoning_effort": "max"},
}


class DshRouteTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.config["TESTING"] = True
        app.register_blueprint(dsh_blueprint)
        app.register_blueprint(candy_blueprint)
        self.client = app.test_client()

    def test_status_returns_runner_payload(self):
        with patch("dsh_routes.get_dsh_status", return_value=STATUS) as status:
            response = self.client.post("/api/dsh/status", json={"dsh_path": " C:/dsh.cmd "})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), STATUS)
        status.assert_called_once_with("C:/dsh.cmd")

    def test_status_rejects_non_string_path(self):
        for payload in ({"dsh_path": 1}, [1], "text"):
            with self.subTest(payload=payload):
                self.assertEqual(
                    self.client.post("/api/dsh/status", json=payload).status_code, 400)

    def test_candy_probe_success_matches_other_modes(self):
        with patch("candy_routes.request_dsh_completion_result",
                   return_value={"text": CORRECT, "usage": USAGE}) as completion, \
             patch("candy_routes.time.perf_counter", side_effect=[1.0, 3.5]):
            response = self.client.post("/api/candy/dsh/probe",
                                        json={"question_id": "candy-v1",
                                              "dsh_path": " C:/dsh.cmd "})
        self.assertEqual(response.get_json(), {
            "question_id": "candy-v1", "status": "correct", "answer": CORRECT,
            "final_answer": 21, "grading_reason": "答案正确", "usage": USAGE,
            "elapsed_seconds": 2.5, "tps": 8.0, "error": None,
        })
        completion.assert_called_once_with(dsh_path="C:/dsh.cmd", prompt=PROMPT, timeout=600)

    def test_candy_probe_failure_is_structured_error_with_http_200(self):
        failure = DshExecutionError(
            "DSH 未登录或缺少可用凭据",
            details=CompletionFailureDetails(text="部分回答", usage=USAGE),
        )
        with patch("candy_routes.request_dsh_completion_result", side_effect=failure), \
             patch("candy_routes.time.perf_counter", side_effect=[4.0, 6.5]):
            response = self.client.post("/api/candy/dsh/probe",
                                        json={"question_id": "candy-v1"})
        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertEqual(result["status"], "error")
        self.assertIsNone(result["final_answer"])
        self.assertEqual(result["usage"], USAGE)
        self.assertEqual(result["elapsed_seconds"], 2.5)
        self.assertEqual(result["answer"], "部分回答")
        self.assertIn("DSH 未登录", result["error"])

    def test_candy_probe_rejects_bad_input_and_question_version(self):
        for payload in (
            {"question_id": "candy-v1", "timeout_seconds": 29},
            {"question_id": "candy-v1", "timeout_seconds": 1801},
            {"question_id": "candy-v1", "dsh_path": 1},
        ):
            with self.subTest(payload=payload), \
                 patch("candy_routes.request_dsh_completion_result") as completion:
                response = self.client.post("/api/candy/dsh/probe", json=payload)
                self.assertEqual(response.status_code, 400)
                completion.assert_not_called()
        with patch("candy_routes.request_dsh_completion_result") as completion:
            response = self.client.post("/api/candy/dsh/probe",
                                        json={"question_id": "candy-v0"})
        self.assertEqual(response.status_code, 409)
        completion.assert_not_called()
```

- [ ] **Step 2: 运行 RED**

Run: `.\.venv\Scripts\python.exe -m unittest tests.test_dsh_routes -v`

Expected: `ModuleNotFoundError: No module named 'dsh_routes'`。

- [ ] **Step 3: 实现路由**

```python
"""HTTP boundary for DeepSeek Harness runtime status."""

from flask import Blueprint, jsonify, request

from dsh_runner import get_dsh_status


dsh_blueprint = Blueprint("dsh", __name__)


@dsh_blueprint.post("/api/dsh/status")
def dsh_status():
    payload = request.get_json(silent=True)
    if payload is None:
        payload = {}
    try:
        if not isinstance(payload, dict):
            raise ValueError("请求内容必须是 JSON 对象")
        dsh_path = payload.get("dsh_path", "")
        if not isinstance(dsh_path, str):
            raise ValueError("dsh_path 必须是字符串")
        return jsonify(get_dsh_status(dsh_path.strip()))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
```

`candy_routes.py` 增加导入 `from dsh_runner import request_dsh_completion_result`，并在文件末尾增加：

```python
@candy_blueprint.post("/api/candy/dsh/probe")
def candy_dsh_probe():
    try:
        payload, question_id, timeout = _probe_payload()
        dsh_path = payload.get("dsh_path", "")
        if not isinstance(dsh_path, str):
            raise ValueError("dsh_path 必须是字符串")
    except ValueError as error:
        return jsonify({"error": str(error)}), 400

    question = question_payload()
    if question_id != question["question_id"]:
        return jsonify({"error": "题目版本已变更，请重新获取题目后开始测试"}), 409
    return _timed_probe(lambda: request_dsh_completion_result(
        dsh_path=dsh_path.strip(), prompt=question["prompt"], timeout=timeout,
    ))
```

`app.py`：`from dsh_routes import dsh_blueprint`，并在 `app.register_blueprint(candy_blueprint)` 后加 `app.register_blueprint(dsh_blueprint)`。

- [ ] **Step 4: 运行 GREEN 与既有接口回归**

Run: `.\.venv\Scripts\python.exe -m unittest tests.test_dsh_routes tests.test_candy_routes tests.test_codex_routes -v`

Expected: 全部通过，既有断言不变。

### Task 5: 页面标签页与前端接线

**Files:**
- Modify: `templates/index.html`
- Modify: `static/app.js`
- Modify: `tests/test_test_page.py`
- Modify: `README.md`（项目结构两行）

**Interfaces:**
- Consumes: `POST /api/dsh/status`、`POST /api/candy/dsh/probe`
- DOM：`data-candy-mode="dsh"`、`#candy-dsh`、`#candy-dsh-form`、`#candy-dsh-path`、`#candy-dsh-detect`、`#candy-dsh-runtime-status`、`#candy-dsh-rounds`、`#candy-dsh-timeout`

- [ ] **Step 1: 写页面断言的失败测试**

在 `tests/test_test_page.py` 增加：

```python
def test_candy_page_offers_deepseek_harness_testing(self):
    html = app.test_client().get("/").get_data(as_text=True)

    self.assertIn('data-candy-mode="dsh"', html)
    self.assertIn('id="candy-dsh"', html)
    self.assertIn('id="candy-dsh-path"', html)
    self.assertIn('id="candy-dsh-detect"', html)
    self.assertIn('id="candy-dsh-runtime-status"', html)
    self.assertIn('id="candy-dsh-rounds" type="number" min="1" max="50" value="5"', html)
    self.assertIn('id="candy-dsh-timeout" type="number" min="30" max="1800" value="600"', html)
    self.assertIn('id="candy-dsh-form"', html)
    self.assertIn("DeepSeek Harness 自动测试", html)
    self.assertNotIn('id="candy-dsh-model-select"', html)
```

- [ ] **Step 2: 运行 RED**

Run: `.\.venv\Scripts\python.exe -m unittest tests.test_test_page.TestPageTests.test_candy_page_offers_deepseek_harness_testing -v`

Expected: `AttributeError` 或断言失败。

- [ ] **Step 3: 修改模板**

在 `#workspace-candy` 的 `.mode-tabs` 中追加：

```html
<button class="mode-tab" data-candy-mode="dsh" type="button">DeepSeek Harness 自动测试</button>
```

在 `#candy-codex` 之后追加：

```html
<section id="candy-dsh" class="mode-panel">
  <form id="candy-dsh-form" class="form-panel">
    <div class="form-grid two">
      <label class="codex-path-field"><span>DSH 可执行文件路径（可选）</span><div class="codex-path-row"><input id="candy-dsh-path" type="text" placeholder="自动检测桌面版 dsh.cmd，也可输入完整路径" autocomplete="off"><button id="candy-dsh-detect" class="button secondary" type="button">自动检测</button></div></label>
      <div id="candy-dsh-runtime-status" class="message" hidden role="status" aria-live="polite"></div>
      <label><span>测试轮数</span><input id="candy-dsh-rounds" type="number" min="1" max="50" value="5" required></label>
      <label><span>请求超时（秒）</span><input id="candy-dsh-timeout" type="number" min="30" max="1800" value="600" required></label>
    </div>
    <div class="form-footer"><button id="candy-dsh-start" class="button primary" type="submit">开始测试</button></div>
  </form>
</section>
```

- [ ] **Step 4: 接入前端逻辑**

`static/app.js` 增加：

```js
const dshUis = {
  candy: {
    initialized: false, manualPath: false, statusBusy: false, path: "candy-dsh-path",
    detect: "candy-dsh-detect", runtimeStatus: "candy-dsh-runtime-status",
    form: "candy-dsh-form",
  },
};
let dshModelLabel = "DSH 默认模型";
```

`detectDsh()` 参照 `detectCodex()`：置 `statusBusy`、`updateAutomaticControls()`、`setMessage(..., "正在检查 DSH 路径、版本与模型……", "working")`，请求体固定为：

```js
{ dsh_path: dshUis.candy.manualPath ? byId("candy-dsh-path").value.trim() : "" }
```

成功后回填 `status.path`（但保持 `manualPath` 不变，自动发现的路径下次仍按自动发现处理），按下列格式写状态行并返回 `true`；失败写 `status.error` 并返回 `false`：

```js
const sources = { desktop: "桌面版", environment: "环境变量", path: "PATH", manual: "手动路径" };
const model = status.model
  ? `${status.model.provider} / ${status.model.model}${status.model.reasoning_effort ? ` · 推理强度 ${status.model.reasoning_effort}` : ""}`
  : "DSH 默认模型";
dshModelLabel = model;
const details = `来源：${sources[status.source] || status.source} · 版本：${status.version} · 模型：${model} · 登录：${status.signed_in ? "已保存" : "未检测到"}`;
```

`initializeDsh()` 设置 `initialized = true` 后调用 `detectDsh()`；`activateCandyMode("dsh")` 时若未初始化则调用它。

`candyConfiguration(kind)` 增加：

```js
if (kind === "dsh") {
  return {
    rounds, timeoutSeconds,
    summary: `DeepSeek Harness · ${dshModelLabel}`,
    endpoint: "/api/candy/dsh/probe",
    payload: { dsh_path: dshUis.candy.manualPath ? byId("candy-dsh-path").value.trim() : "" },
  };
}
```

`startCandyBatch` 增加预检查（放在 `kind === "codex"` 分支之后）：

```js
if (kind === "dsh") {
  if (dshUis.candy.statusBusy || !await detectDsh()) return;
  configuration.payload.dsh_path = dshUis.candy.manualPath ? byId("candy-dsh-path").value.trim() : "";
  configuration.summary = `DeepSeek Harness · ${dshModelLabel}`;
}
```

批次标题改为：

```js
const titles = { api: "API", codex: "Codex", dsh: "DeepSeek Harness" };
byId("candy-batch-title").textContent = `${titles[kind]} 糖果测试`;
```

`updateAutomaticControls()` 的糖果选择器加入 `#candy-dsh-form input, #candy-dsh-form select, #candy-dsh-form button`，并在状态检查期间禁用该表单：

```js
|| (dshUis.candy.statusBusy && element.closest("#candy-dsh-form"))
```

事件绑定：

```js
byId("candy-dsh-form").addEventListener("submit", (event) => startCandyBatch(event, "dsh"));
byId("candy-dsh-detect").addEventListener("click", () => {
  byId("candy-dsh-path").value = "";
  dshUis.candy.manualPath = false;
  return detectDsh();
});
byId("candy-dsh-path").addEventListener("input", () => {
  dshUis.candy.manualPath = Boolean(byId("candy-dsh-path").value.trim());
});
byId("candy-dsh-path").addEventListener("blur", (event) => {
  if (event.relatedTarget?.closest("#candy-dsh-form button")) return;
  if (!automaticTesting && !candyTesting) detectDsh();
});
```

- [ ] **Step 5: 更新 README 项目结构**

在 `codex_routes.py` 两行之后追加：

```text
dsh_runner.py       DeepSeek Harness CLI 发现、状态检查与一次性执行
dsh_routes.py       DeepSeek Harness 状态接口
```

- [ ] **Step 6: 运行 GREEN**

Run: `.\.venv\Scripts\python.exe -m unittest tests.test_test_page -v`

Expected: 全部通过。

### Task 6: 全量回归与手工验证

**Files:**
- 无代码改动

- [ ] **Step 1: 运行完整 Python 测试**

Run: `.\.venv\Scripts\python.exe -m unittest discover -s tests -t . -v`

Expected: 原有 170 个测试加新增测试全部通过。

- [ ] **Step 2: 运行前端模块测试**

Run: `node --test "tests/js/*.test.mjs"`

Expected: 12 个测试全部通过（本计划不修改前端纯函数模块，用于确认无回归）。

- [ ] **Step 3: 手工联调**

启动 `.\.venv\Scripts\python.exe start.py`，打开 `http://127.0.0.1:7860/`，进入糖果测试 → DeepSeek Harness 自动测试：

1. 确认自动发现路径、版本 `0.2.1-rc.2`、模型 `deepseek-account / deepseek-flash · 推理强度 max`、登录“已保存”。
2. 以默认 5 轮执行，确认每轮判分、输入/输出 tokens、耗时与 TPS 合理，推理 tokens 显示“未提供”。
3. 把路径改成 `C:\missing\dsh.cmd` 并开始，确认提示“DSH 路径无效或版本检查失败”。
4. 点击“自动检测”，确认路径被清空并重新回填。

- [ ] **Step 4: 确认改动范围**

Run: `git status --short`

Expected: 只出现 `dsh_runner.py`、`dsh_routes.py`、`candy_routes.py`、`app.py`、`templates/index.html`、`static/app.js`、`README.md`、`tests/test_dsh_runner.py`、`tests/test_dsh_routes.py`、`tests/test_test_page.py`、`docs/superpowers/specs/2026-10-18-candy-dsh-test-design.md`、`docs/superpowers/plans/2026-10-18-candy-dsh-test.md`；不包含指纹数据、算法文件或用户已有的 `data/` 改动。
