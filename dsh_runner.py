"""Discover and run the bundled DeepSeek Harness CLI for one-shot evaluations."""

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from completion_errors import CompletionFailureDetails, StructuredCompletionError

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
    records_indent = None
    for line in text.splitlines():
        stripped = line.strip()
        if records_indent is None:
            if not stripped.startswith("records:"):
                continue
            inline = stripped[len("records:"):].split("#", 1)[0].strip()
            if inline in ("[]", "{}"):
                return False
            records_indent = len(line) - len(line.lstrip())
            continue
        if not stripped or stripped.startswith("#"):
            continue
        if len(line) - len(line.lstrip()) <= records_indent:
            return False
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


_AUTH_CODES = {"MISSING_CREDENTIAL", "ACCOUNT_SIGN_IN_REQUIRED", "ACCOUNT_TOKEN_INVALID"}
_AUTH_MESSAGE = "DSH 未登录或缺少可用凭据，请在 DeepSeek Harness 桌面版完成登录"
_UPGRADE_CODE = "CLIENT_UPGRADE_REQUIRED"
_UPGRADE_MESSAGE = "当前模型需要更高版本的 DeepSeek Harness，请升级桌面版后重试"
_INPUT_USAGE_KEYS = ("inputTokens", "cacheReadTokens", "cacheWriteTokens")


class DshExecutionError(StructuredCompletionError):
    """An isolated DeepSeek Harness request failed."""


_DISABLED_TOOL_IDS = (
    "tool-fs", "tool-fs-search", "tool-pwsh", "tool-bash", "tool-jobs",
    "tool-web", "tool-skill", "tool-subagent", "tool-subagent-fork",
    "tool-subagent-control", "tool-subagent-list-agents", "tool-workflow",
    "tool-working-directory", "tool-plugin-manager",
)


def _patch_text(model) -> str:
    """Build the fixed patch that restores credentials, keeps read-only access,
    and disables tools that could read files, run commands, or use the network.
    """
    lines = ["- id: credentials", "  disabled: false",
             "- id: authorization", "  disabled: false",
             "- id: deepseek-account", "  disabled: false"]
    if isinstance(model, dict):
        provider, name = model.get("provider", ""), model.get("model", "")
        if (isinstance(provider, str) and isinstance(name, str)
                and _MODEL_PATTERN.fullmatch(provider)
                and _MODEL_PATTERN.fullmatch(name)):
            lines += ["- id: agent-default-model", "  config:",
                      f"    provider: {provider}", f"    model: {name}"]
            effort = model.get("reasoning_effort")
            if effort in _EFFORTS:
                lines.append(f"    reasoningEffort: {effort}")
    lines += ["- id: permission", "  config:", "    presets:",
              "      modeltrace-benchmark:", "        sandbox: read-only",
              "        approval: never", "    defaultPreset: modeltrace-benchmark"]
    for tool_id in _DISABLED_TOOL_IDS:
        lines += [f"- id: {tool_id}", "  disabled: true"]
    return "\n".join(lines) + "\n"


def _dsh_args(runtime: DshRuntime, patch_path) -> list[str]:
    """Build the fixed headless command with the patch path as given."""
    return [runtime.path, "--profile", "headless", "--patch",
            str(patch_path), "--json"]


def _captured_text(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return ""


def _merge_captured_stdout(initial: object, recovered: object) -> str:
    """Combine timeout and reap output without duplicating a repeated buffer."""
    before = _captured_text(initial)
    after = _captured_text(recovered)
    if not before:
        return after
    if not after:
        return before
    if after.startswith(before):
        return after
    if before.startswith(after):
        return before
    separator = "" if before.endswith("\n") or after.startswith("\n") else "\n"
    return before + separator + after


def _events(stdout) -> list[dict]:
    """Parse JSON object events, ignoring diagnostics and malformed lines."""
    events = []
    for line in _captured_text(stdout).splitlines():
        try:
            event = json.loads(line)
        except (TypeError, ValueError):
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _reported_count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _usage_from_event(event: dict) -> dict[str, int | None] | None:
    """Map one reported usage mapping, treating cache reads as input."""
    reported = event.get("usage")
    if not isinstance(reported, dict):
        return None
    inputs = []
    untrusted = False
    for key in _INPUT_USAGE_KEYS:
        value = reported.get(key)
        if value is None:
            continue
        count = _reported_count(value)
        if count is None:
            untrusted = True
            break
        inputs.append(count)
    input_tokens = None if untrusted or not inputs else sum(inputs)
    output_tokens = _reported_count(reported.get("outputTokens"))
    if input_tokens is None and output_tokens is None:
        return None
    return {
        "input_tokens": input_tokens, "output_tokens": output_tokens,
        "reasoning_tokens": None,
    }


def _step_usage(stdout) -> dict | None:
    """Read usage from the last step that reported a usage mapping.

    A later step with unusable counts wins over an earlier usable one, so a
    malformed final step never reports another request's usage.
    """
    usage = None
    for event in _events(stdout):
        if event.get("type") != "status" or event.get("phase") != "step_end":
            continue
        if not isinstance(event.get("usage"), dict):
            continue
        usage = _usage_from_event(event)
    return usage


def _final_text(stdout) -> str:
    """Return the text of the last final event, allowing an empty answer."""
    answer = ""
    for event in _events(stdout):
        if event.get("type") == "final":
            text = event.get("text")
            answer = text if isinstance(text, str) else ""
    return answer


def _error_fields(container: object) -> tuple[str | None, str | None]:
    if not isinstance(container, dict):
        return None, None
    code = container.get("code")
    code = code.strip() if isinstance(code, str) and code.strip() else None
    message = container.get("message")
    message = message.strip() if isinstance(message, str) and message.strip() else None
    return code, message


def _turn_error_fields(reason: dict) -> tuple[str | None, str | None]:
    error = reason.get("error")
    if isinstance(error, dict):
        return _error_fields(error)
    if isinstance(error, str) and error.strip():
        return None, error.strip()
    return _error_fields(reason)


def _failure_state(stdout) -> tuple[bool, str | None, str | None]:
    """Report whether a failure event exists, with its last code and message."""
    saw_error_event = False
    error_code = error_message = None
    turn_failed = False
    turn_code = turn_message = None
    for event in _events(stdout):
        kind = event.get("type")
        if kind == "error":
            saw_error_event = True
            code, message = _error_fields(event)
            error_code = code or error_code
            error_message = message or error_message
        elif kind == "status" and event.get("phase") == "turn_end":
            reason = event.get("reason")
            reason = reason if isinstance(reason, dict) else {}
            turn_failed = reason.get("kind") != "completed"
            turn_code, turn_message = (
                _turn_error_fields(reason) if turn_failed else (None, None)
            )
    if saw_error_event:
        return True, error_code or turn_code, error_message or turn_message
    if turn_failed:
        return True, turn_code, turn_message
    return False, None, None


def _failure_from_events(stdout) -> tuple[str | None, str | None]:
    """Return the code and message of a failure reported by the event stream."""
    _, code, message = _failure_state(stdout)
    return code, message


def _sanitized_diagnostic(text: str) -> str:
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [已隐藏]", text)
    text = re.sub(
        r'''(?i)(["']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|authorization)["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;]+)''',
        r"\1[已隐藏]", text,
    )
    text = re.sub(r"\bsk-[A-Za-z0-9_-]+", "[已隐藏]", text)
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text)
    return " ".join(text.split())[-1000:]


def _failure_message(code: str | None, message: str | None) -> str:
    """Build user-facing text from structured fields only, never from stderr."""
    if code in _AUTH_CODES:
        return _AUTH_MESSAGE
    if code == _UPGRADE_CODE:
        return _UPGRADE_MESSAGE
    diagnostic = _sanitized_diagnostic(message or "") or _sanitized_diagnostic(code or "")
    return "DeepSeek Harness 执行失败" + (f"：{diagnostic}" if diagnostic else "")


def _failure_details(stdout: object) -> CompletionFailureDetails:
    """Best-effort partial data collection that never masks the original failure."""
    captured = _captured_text(stdout)
    try:
        answer = _final_text(captured) or None
        usage = _step_usage(captured)
    except (TypeError, ValueError):
        answer, usage = None, None
    return CompletionFailureDetails(text=answer, usage=usage)


def _terminate_process_tree(process) -> object:
    try:
        subprocess.run(
            ["taskkill", "/PID", str(int(process.pid)), "/T", "/F"],
            shell=False, capture_output=True, text=True, encoding="utf-8", timeout=5,
        )
    except (OSError, UnicodeError, subprocess.SubprocessError):
        pass
    try:
        process.kill()
    except OSError:
        pass
    try:
        recovered = process.communicate(timeout=5)
        if isinstance(recovered, tuple) and recovered:
            return recovered[0]
    except (OSError, UnicodeError, subprocess.SubprocessError):
        pass
    return None


def _execute_dsh_completion(
    dsh_path: str, prompt: str, timeout: int,
) -> tuple[str, str]:
    """Execute one isolated, read-only DeepSeek Harness challenge."""
    runtime = discover_dsh(dsh_path)
    model = _desktop_model_selection(_dsh_home())
    with tempfile.TemporaryDirectory(prefix="modeltrace-dsh-") as directory:
        root = Path(directory)
        patch_path = root / "profile.patch.yml"
        patch_path.write_text(_patch_text(model), encoding="utf-8")
        workspace = root / "workspace"
        workspace.mkdir()
        args = _dsh_args(runtime, patch_path)
        try:
            process = subprocess.Popen(
                args, shell=False, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                cwd=str(workspace),
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
            )
        except (OSError, ValueError) as error:
            raise DshExecutionError("DeepSeek Harness 启动失败") from error
        try:
            stdout, _ = process.communicate(input=prompt, timeout=timeout)
        except subprocess.TimeoutExpired as error:
            captured = _merge_captured_stdout(
                error.output, _terminate_process_tree(process))
            raise DshExecutionError(
                f"DeepSeek Harness 执行超过 {timeout} 秒，已终止",
                details=_failure_details(captured),
            ) from error
        except (OSError, UnicodeError, subprocess.SubprocessError) as error:
            captured = _merge_captured_stdout(None, _terminate_process_tree(process))
            raise DshExecutionError(
                "DeepSeek Harness 执行通信失败",
                details=_failure_details(captured),
            ) from error
        failed, code, message = _failure_state(stdout)
        answer = _final_text(stdout)
        details = CompletionFailureDetails(
            text=answer or None, usage=_step_usage(stdout))
        if process.returncode != 0 or failed:
            raise DshExecutionError(
                _failure_message(code, message),
                details=details,
            )
        if not answer.strip():
            raise DshExecutionError(
                "DeepSeek Harness 未返回有效回答", details=details)
        return answer, stdout


def request_dsh_completion_result(
    dsh_path: str, prompt: str, timeout: int = 600,
) -> dict[str, object]:
    """Return final text and nullable usage from one isolated DSH request."""
    answer, stdout = _execute_dsh_completion(dsh_path, prompt, timeout)
    return {"text": answer, "usage": _step_usage(stdout)}


def request_dubias_dsh_completion(
    dsh_path: str, prompt: str, timeout: float = 600,
) -> dict[str, object]:
    """Reuse the isolated Harness transport, accepting only completed, tool-free samples."""
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 1 <= timeout <= 600:
        raise ValueError('超时必须为 1–600 秒')
    answer, stdout = _execute_dsh_completion(dsh_path, prompt, timeout)
    events = _events(stdout)
    completed = False
    session_id = None
    for event in events:
        kind, phase = str(event.get('type', '')), str(event.get('phase', ''))
        if 'tool' in kind.lower() or (kind == 'status' and 'tool' in phase.lower()):
            raise DshExecutionError('DeepSeek Harness 样本包含工具调用，未采用')
        if kind == 'status' and phase == 'turn_end':
            reason = event.get('reason')
            completed = isinstance(reason, dict) and reason.get('kind') == 'completed'
        if kind == 'session' and isinstance(event.get('sessionId'), str):
            session_id = event['sessionId']
    if not completed:
        raise DshExecutionError('DeepSeek Harness 未返回完整结束事件，未采用')
    return {'text': answer, 'usage': _step_usage(stdout), 'transport_session_id': session_id}
