import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import dsh_runner
from completion_errors import CompletionFailureDetails, StructuredCompletionError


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


def version_result(version):
    return subprocess.CompletedProcess(
        args=[], returncode=0, stdout=f"{version}\n", stderr=""
    )


class DshRuntimeFixtures(unittest.TestCase):
    """Provide isolated runtime candidates and environment for discovery."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.enterContext(patch.dict(os.environ, {
            "MODELTRACE_DSH_PATH": "",
            "LOCALAPPDATA": "",
            "DSH_HOME": "",
        }))
        self.enterContext(patch("dsh_runner._is_windows", return_value=True))
        self.which = self.enterContext(
            patch("dsh_runner.shutil.which", return_value=None)
        )
        self.ok = version_result("0.2.1-rc.2")
        self.failure = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="failed"
        )
        self.garbage = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="development build\n", stderr=""
        )
        self.run = self.enterContext(
            patch("dsh_runner.subprocess.run", return_value=self.ok)
        )
        self.manual = self.executable("manual/dsh.cmd")
        self.env_path = self.executable("environment/dsh.cmd")
        self.path_shim = self.executable("path/dsh.cmd")
        self.exe = self.executable("candidate/dsh.cmd")
        self.wrong_name = self.executable("wrong/dsh.exe")
        self.missing = self.root / "missing" / "dsh.cmd"
        self.local_appdata = self.root / "local-appdata"
        self.executable(
            "local-appdata/Programs/DeepSeek Harness/resources/runtime"
            "/cli/bin/dsh.cmd"
        )

    def executable(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("@echo off\n", encoding="utf-8")
        return path


class DshDiscoveryTests(DshRuntimeFixtures):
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


class DshStatusTests(unittest.TestCase):
    """Read status from a fake harness home without touching the real one."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        self.enterContext(patch.dict(os.environ, {"DSH_HOME": str(self.home)}))
        self.runtime = dsh_runner.DshRuntime(
            "C:/dsh/dsh.cmd", "desktop", "0.2.1-rc.2"
        )

    def write_patch(self, text):
        path = self.home / "profiles" / "desktop" / "cordis.patch.yml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def write_credentials(self, text):
        """Write a complete credentials document verbatim."""
        (self.home / ".credentials.yaml").write_text(text, encoding="utf-8")

    def test_status_reports_version_model_and_login(self):
        self.write_patch(DESKTOP_PATCH)
        self.write_credentials(
            "version: 1\n"
            "records:\n"
            "  - kind: api-key\n"
            "    payload:\n"
            "      secret: value\n"
        )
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


class DshSignedInTests(unittest.TestCase):
    """Detect credential records in a fake home without reading the real one."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)

    def write_credentials(self, text):
        (self.home / ".credentials.yaml").write_text(text, encoding="utf-8")

    def test_mapping_records_are_detected(self):
        self.write_credentials(
            "version: 1\n"
            "records:\n"
            "  # populated when signing in\n"
            "  client-connection/browser-session:\n"
            "    kind: browser-session\n"
            "    payload:\n"
            "      version: 1\n"
            "      secret: browser-secret\n"
            "  deepseek-account-platform/default:\n"
            "    kind: api-key\n"
            "    payload:\n"
            "      token: account-token\n"
        )
        self.assertTrue(dsh_runner._signed_in(self.home))

    def test_list_records_are_detected(self):
        self.write_credentials(
            "version: 1\n"
            "records:\n"
            "  - kind: api-key\n"
            "    payload:\n"
            "      secret: x\n"
        )
        self.assertTrue(dsh_runner._signed_in(self.home))

    def test_inline_empty_records_are_not_a_record(self):
        for inline in ("[]", "{}"):
            with self.subTest(inline=inline):
                self.write_credentials(f"version: 1\nrecords: {inline}\n")
                self.assertFalse(dsh_runner._signed_in(self.home))

    def test_records_block_ends_at_sibling_key(self):
        self.write_credentials(
            "version: 1\n"
            "records:\n"
            "updated: 2026-10-18\n"
        )
        self.assertFalse(dsh_runner._signed_in(self.home))

    def test_missing_credentials_file_is_not_signed_in(self):
        self.assertFalse(dsh_runner._signed_in(self.home))

    def test_comment_lines_are_not_records(self):
        self.write_credentials(
            "version: 1\n"
            "records:\n"
            "  # client-connection/browser-session:\n"
            "  #   kind: grant\n"
            "updated: 2026-10-18\n"
        )
        self.assertFalse(dsh_runner._signed_in(self.home))


SUCCESS_STDOUT = "\n".join([
    '{"type":"session","sessionId":"019abcde-1234-7000-8000-123456789abc"}',
    '{"type":"status","phase":"step_start"}',
    '{"type":"status","phase":"step_end","usage":{"inputTokens":20,"outputTokens":7,'
    '"cacheReadTokens":613,"cacheWriteTokens":0}}',
    '{"type":"status","phase":"turn_end","turn":1,"reason":{"kind":"completed"}}',
    '{"type":"final","text":"21"}',
])
SUCCESS_USAGE = {"input_tokens": 633, "output_tokens": 7, "reasoning_tokens": None}
CREDENTIAL_FAILURE_STDOUT = (
    '{"type":"status","phase":"turn_end","turn":1,"reason":{"kind":"error",'
    '"error":{"code":"MISSING_CREDENTIAL","message":"no API key"}}}'
)


class DshPatchAndParsingTests(unittest.TestCase):
    """Build the temporary patch and parse the headless event stream."""

    def test_patch_enables_stored_credentials_and_read_only_sandbox(self):
        text = dsh_runner._patch_text({"provider": "deepseek-account", "model": "deepseek-flash",
                                       "reasoning_effort": "max"})
        for line in ("- id: credentials", "  disabled: false", "- id: authorization",
                     "- id: deepseek-account", "- id: agent-default-model",
                     "    provider: deepseek-account", "    model: deepseek-flash",
                     "    reasoningEffort: max", "        sandbox: read-only",
                     "        approval: never", "    defaultPreset: modeltrace-benchmark"):
            self.assertIn(line, text.splitlines())

    def test_patch_disables_tools_that_can_read_files_run_commands_or_use_network(self):
        expected = (
            "tool-fs", "tool-fs-search", "tool-pwsh", "tool-bash", "tool-jobs",
            "tool-web", "tool-skill", "tool-subagent", "tool-subagent-fork",
            "tool-subagent-control", "tool-subagent-list-agents", "tool-workflow",
            "tool-working-directory", "tool-plugin-manager",
        )
        for model in (None, {"provider": "deepseek-account",
                             "model": "deepseek-flash",
                             "reasoning_effort": "max"}):
            with self.subTest(model=model):
                lines = dsh_runner._patch_text(model).splitlines()
                for tool_id in expected:
                    self.assertIn(f"- id: {tool_id}", lines)
                    index = lines.index(f"- id: {tool_id}")
                    self.assertEqual(lines[index + 1], "  disabled: true")

    def test_patch_omits_untrusted_model_fields(self):
        text = dsh_runner._patch_text({"provider": "bad model\n- id: hacked", "model": "x",
                                       "reasoning_effort": "turbo"})
        self.assertNotIn("agent-default-model", text)
        self.assertEqual(dsh_runner._patch_text(None).count("agent-default-model"), 0)

    def test_patch_skips_unknown_effort_but_keeps_validated_model(self):
        text = dsh_runner._patch_text({"provider": "deepseek-account",
                                       "model": "deepseek-flash", "reasoning_effort": "turbo"})
        lines = text.splitlines()
        self.assertIn("- id: agent-default-model", lines)
        self.assertIn("    provider: deepseek-account", lines)
        self.assertIn("    model: deepseek-flash", lines)
        self.assertFalse(any("reasoningEffort" in line for line in lines))
        self.assertIn("        sandbox: read-only", lines)

    def test_arguments_are_fixed(self):
        with tempfile.TemporaryDirectory() as directory:
            patch_path = Path(directory) / "profile.patch.yml"
            patch_path.write_text("- id: credentials\n", encoding="utf-8")
            args = dsh_runner._dsh_args(
                dsh_runner.DshRuntime("C:/dsh.cmd", "manual", "1.0.0"), patch_path)
            self.assertEqual(args, ["C:/dsh.cmd", "--profile", "headless",
                                    "--patch", str(patch_path), "--json"])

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

    def test_usage_invalidates_untrusted_input_counts(self):
        stdout = ('{"type":"status","phase":"step_end","usage":{"inputTokens":true,'
                  '"outputTokens":7,"cacheReadTokens":-2}}')
        self.assertEqual(dsh_runner._step_usage(stdout),
                         {"input_tokens": None, "output_tokens": 7,
                          "reasoning_tokens": None})

    def test_usage_treats_null_input_fields_as_absent(self):
        stdout = ('{"type":"status","phase":"step_end","usage":{"inputTokens":100,'
                  '"outputTokens":7,"cacheReadTokens":null}}')
        self.assertEqual(dsh_runner._step_usage(stdout),
                         {"input_tokens": 100, "output_tokens": 7,
                          "reasoning_tokens": None})

    def test_usage_does_not_fall_back_from_an_unusable_last_step(self):
        valid = ('{"type":"status","phase":"step_end","usage":{"inputTokens":20,'
                 '"outputTokens":7}}')
        invalid = ('{"type":"status","phase":"step_end","usage":{"inputTokens":-1,'
                   '"outputTokens":false}}')
        self.assertIsNone(dsh_runner._step_usage(f"{valid}\n{invalid}"))
        self.assertEqual(dsh_runner._step_usage(f"{invalid}\n{valid}"),
                         {"input_tokens": 20, "output_tokens": 7,
                          "reasoning_tokens": None})

    def test_final_text_reads_last_final_event(self):
        stdout = '{"type":"final","text":"a"}\n{"type":"final","text":"b"}\n'
        self.assertEqual(dsh_runner._final_text(stdout), "b")

    def test_turn_failure_reports_code_and_message(self):
        stdout = ('{"type":"status","phase":"turn_end","turn":1,"reason":{"kind":"error",'
                  '"error":{"code":"MISSING_CREDENTIAL","message":"no API key"}}}')
        self.assertEqual(dsh_runner._failure_from_events(stdout), ("MISSING_CREDENTIAL", "no API key"))

    def test_error_event_reports_code_and_message(self):
        stdout = '{"type":"error","code":"MODEL_UNSUPPORTED","message":"model unsupported"}'
        self.assertEqual(dsh_runner._failure_from_events(stdout),
                         ("MODEL_UNSUPPORTED", "model unsupported"))

    def test_completed_turn_is_not_a_failure(self):
        stdout = '{"type":"status","phase":"turn_end","turn":1,"reason":{"kind":"completed"}}'
        self.assertEqual(dsh_runner._failure_from_events(stdout), (None, None))

    def test_last_turn_end_decides_the_failure(self):
        completed = ('{"type":"status","phase":"turn_end","turn":1,'
                     '"reason":{"kind":"completed"}}')
        failed = ('{"type":"status","phase":"turn_end","turn":2,"reason":{"kind":"error",'
                  '"error":{"code":"MODEL_UNSUPPORTED","message":"模型不可用"}}}')
        self.assertEqual(dsh_runner._failure_from_events(f"{completed}\n{failed}"),
                         ("MODEL_UNSUPPORTED", "模型不可用"))
        self.assertEqual(dsh_runner._failure_from_events(f"{failed}\n{completed}"),
                         (None, None))

    def test_error_event_forces_failure_after_a_completed_turn(self):
        stdout = ('{"type":"error","code":"UPSTREAM","message":"上游失败"}\n'
                  '{"type":"status","phase":"turn_end","turn":1,'
                  '"reason":{"kind":"completed"}}')
        self.assertEqual(dsh_runner._failure_from_events(stdout),
                         ("UPSTREAM", "上游失败"))

    def test_events_ignore_non_json_and_non_objects(self):
        stdout = 'not json\n[1, 2]\n{"type":"final","text":"x"}\n'
        self.assertEqual(dsh_runner._events(stdout), [{"type": "final", "text": "x"}])

    def test_failure_message_sanitizes_credentials_and_ansi(self):
        message = ("\x1b[31mrequest failed\x1b[0m token=secret "
                   "api_key=secret access_token=secret")
        text = dsh_runner._failure_message("UPSTREAM", message)
        self.assertIn("DeepSeek Harness 执行失败", text)
        self.assertNotIn("secret", text)
        self.assertNotIn("\x1b", text)


class DshExecutionErrorTests(unittest.TestCase):
    def test_error_is_structured_and_carries_partial_details(self):
        details = CompletionFailureDetails(
            text="部分回答", usage={"input_tokens": 1, "output_tokens": 2,
                                    "reasoning_tokens": None})
        error = dsh_runner.DshExecutionError("DeepSeek Harness 执行失败", details=details)
        self.assertIsInstance(error, StructuredCompletionError)
        self.assertIs(error.details, details)
        self.assertEqual(str(error), "DeepSeek Harness 执行失败")


class DshExecutionTests(unittest.TestCase):
    """Drive one isolated run through a fake process boundary and a real temp dir."""

    def setUp(self):
        self.runtime = dsh_runner.DshRuntime("C:/dsh/dsh.cmd", "manual", "1.0.0")
        self.discover = self.enterContext(
            patch("dsh_runner.discover_dsh", return_value=self.runtime)
        )
        self.model = None
        self.selection = self.enterContext(patch(
            "dsh_runner._desktop_model_selection", side_effect=lambda home: self.model
        ))
        # create=True keeps this double available while the implementation is missing.
        self.terminate = self.enterContext(
            patch("dsh_runner._terminate_process_tree", return_value=None, create=True)
        )
        self.prompt = "题目"
        self.stdout = SUCCESS_STDOUT
        self.stderr = ""
        self.returncode = 0
        self.communicate_failure = None
        self.start_failure = None
        self.args = []
        self.popen_kwargs = {}
        self.process = None
        self.popen = self.enterContext(
            patch("dsh_runner.subprocess.Popen", side_effect=self.start_process)
        )

    def start_process(self, args, **kwargs):
        self.args = list(args)
        self.popen_kwargs = kwargs
        self.cwd = Path(kwargs["cwd"])
        self.cwd_existed = self.cwd.is_dir()
        self.patch_path = Path(args[args.index("--patch") + 1])
        self.patch_text = (
            self.patch_path.read_text(encoding="utf-8")
            if self.patch_path.exists() else ""
        )
        if self.start_failure is not None:
            raise self.start_failure
        self.process = Mock()
        self.process.pid = 4321
        self.process.returncode = self.returncode
        if self.communicate_failure is not None:
            self.process.communicate.side_effect = self.communicate_failure
        else:
            self.process.communicate.return_value = (self.stdout, self.stderr)
        return self.process

    def request(self, dsh_path="", timeout=600):
        return dsh_runner.request_dsh_completion_result(dsh_path, self.prompt, timeout)

    def assert_workspace_removed(self):
        self.assertTrue(self.cwd_existed, "temporary workspace was never created")
        self.assertFalse(self.cwd.exists(), str(self.cwd))

    def test_success_returns_final_text_and_usage(self):
        self.assertEqual(self.request(timeout=600),
                         {"text": "21", "usage": SUCCESS_USAGE})
        self.discover.assert_called_once_with("")
        self.assert_workspace_removed()

    def test_arguments_standard_input_and_environment_are_fixed(self):
        self.request(timeout=600)
        self.assertEqual(self.args, [
            "C:/dsh/dsh.cmd", "--profile", "headless",
            "--patch", self.args[4], "--json",
        ])
        self.assertIs(self.popen_kwargs["shell"], False)
        self.assertIs(self.popen_kwargs["stdin"], subprocess.PIPE)
        self.assertIs(self.popen_kwargs["stdout"], subprocess.PIPE)
        self.assertIs(self.popen_kwargs["stderr"], subprocess.PIPE)
        self.assertIs(self.popen_kwargs["text"], True)
        self.assertEqual(self.popen_kwargs["encoding"], "utf-8")
        self.assertEqual(self.popen_kwargs["errors"], "replace")
        self.assertEqual(self.popen_kwargs["creationflags"],
                         subprocess.CREATE_NEW_PROCESS_GROUP)
        self.process.communicate.assert_called_once_with(input="题目", timeout=600)
        self.assert_workspace_removed()

    def test_default_timeout_is_ten_minutes(self):
        dsh_runner.request_dsh_completion_result("", self.prompt)
        self.process.communicate.assert_called_once_with(input="题目", timeout=600)
        self.assert_workspace_removed()

    def test_temporary_patch_uses_stored_credentials_and_desktop_model(self):
        self.model = {"provider": "deepseek-account", "model": "deepseek-flash",
                      "reasoning_effort": "max"}
        self.request()
        self.selection.assert_called_once()
        self.assertTrue(self.cwd_existed)
        lines = self.patch_text.splitlines()
        for line in ("- id: credentials", "    provider: deepseek-account",
                     "    model: deepseek-flash", "    reasoningEffort: max",
                     "        sandbox: read-only", "        approval: never"):
            self.assertIn(line, lines)
        self.assert_workspace_removed()

    def test_temporary_directory_is_removed_after_success(self):
        self.request()
        self.assert_workspace_removed()

    def test_nonzero_exit_keeps_partial_answer_and_usage(self):
        self.returncode = 1
        self.stdout = "\n".join([
            '{"type":"status","phase":"step_end","usage":{"inputTokens":20,'
            '"outputTokens":7,"cacheReadTokens":613,"cacheWriteTokens":0}}',
            '{"type":"final","text":"部分回答"}',
            '{"type":"status","phase":"turn_end","turn":1,"reason":{"kind":"error",'
            '"error":{"code":"MODEL_UNSUPPORTED","message":"模型不可用"}}}',
        ])
        with self.assertRaises(dsh_runner.DshExecutionError) as raised:
            self.request()
        self.assertIn("DeepSeek Harness 执行失败", str(raised.exception))
        self.assertIn("模型不可用", str(raised.exception))
        self.assertEqual(raised.exception.details.text, "部分回答")
        self.assertEqual(raised.exception.details.usage, SUCCESS_USAGE)
        self.assert_workspace_removed()

    def test_missing_credential_maps_to_actionable_message(self):
        self.stdout = CREDENTIAL_FAILURE_STDOUT
        with self.assertRaises(dsh_runner.DshExecutionError) as raised:
            self.request()
        self.assertIn("DSH 未登录或缺少可用凭据", str(raised.exception))
        self.assertIn("桌面版完成登录", str(raised.exception))
        self.assert_workspace_removed()

    def test_account_auth_codes_map_to_actionable_message(self):
        for code in ("ACCOUNT_SIGN_IN_REQUIRED", "ACCOUNT_TOKEN_INVALID"):
            with self.subTest(code=code):
                self.stdout = (
                    '{"type":"status","phase":"turn_end","turn":1,'
                    '"reason":{"kind":"error","error":{"code":"' + code + '"}}}'
                )
                with self.assertRaises(dsh_runner.DshExecutionError) as raised:
                    self.request()
                self.assertEqual(
                    str(raised.exception),
                    "DSH 未登录或缺少可用凭据，请在 DeepSeek Harness 桌面版完成登录",
                )
                self.assert_workspace_removed()

    def test_client_upgrade_required_maps_to_actionable_message(self):
        self.stdout = (
            '{"type":"status","phase":"turn_end","turn":1,"reason":{"kind":"error",'
            '"error":{"code":"CLIENT_UPGRADE_REQUIRED"}}}'
        )
        with self.assertRaises(dsh_runner.DshExecutionError) as raised:
            self.request()
        message = str(raised.exception)
        self.assertIn("当前模型需要更高版本的 DeepSeek Harness", message)
        self.assertIn("请升级桌面版后重试", message)
        self.assertNotIn("CLIENT_UPGRADE_REQUIRED", message)
        self.assert_workspace_removed()

    def test_empty_final_event_is_an_invalid_answer(self):
        self.stdout = "\n".join([
            '{"type":"status","phase":"step_end","usage":{"inputTokens":5,"outputTokens":2}}',
            '{"type":"final","text":""}',
        ])
        with self.assertRaises(dsh_runner.DshExecutionError) as raised:
            self.request()
        self.assertEqual(str(raised.exception), "DeepSeek Harness 未返回有效回答")
        self.assertIsNone(raised.exception.details.text)
        self.assertEqual(raised.exception.details.usage, {
            "input_tokens": 5, "output_tokens": 2, "reasoning_tokens": None,
        })
        self.assert_workspace_removed()

    def test_timeout_terminates_process_tree_and_cleans_up(self):
        self.communicate_failure = subprocess.TimeoutExpired(cmd=["dsh.cmd"], timeout=600)
        with self.assertRaises(dsh_runner.DshExecutionError) as raised:
            self.request(timeout=600)
        self.assertIn("超过 600 秒", str(raised.exception))
        self.terminate.assert_called_once_with(self.process)
        self.assert_workspace_removed()

    def test_timeout_keeps_partial_answer_and_usage(self):
        self.communicate_failure = subprocess.TimeoutExpired(
            cmd=["dsh.cmd"], timeout=600,
            output='{"type":"status","phase":"step_end","usage":{"inputTokens":5,'
                   '"outputTokens":2}}\n{"type":"final","text":"超时前的部分回答"}\n',
        )
        with self.assertRaises(dsh_runner.DshExecutionError) as raised:
            self.request(timeout=600)
        self.assertEqual(raised.exception.details.text, "超时前的部分回答")
        self.assertEqual(raised.exception.details.usage, {
            "input_tokens": 5, "output_tokens": 2, "reasoning_tokens": None,
        })
        self.assert_workspace_removed()

    def test_start_failure_is_reported_and_cleaned_up(self):
        self.start_failure = OSError("cannot start")
        with self.assertRaises(dsh_runner.DshExecutionError) as raised:
            self.request()
        self.assertEqual(str(raised.exception), "DeepSeek Harness 启动失败")
        self.assert_workspace_removed()

    def test_error_text_is_sanitized(self):
        self.returncode = 1
        self.stdout = ('{"type":"error","code":"UPSTREAM",'
                       '"message":"failed Bearer secret sk-abc"}\n')
        with self.assertRaises(dsh_runner.DshExecutionError) as raised:
            self.request()
        text = str(raised.exception)
        self.assertNotIn("secret", text)
        self.assertNotIn("sk-abc", text)
        self.assertIn("[已隐藏]", text)
        self.assert_workspace_removed()

    def test_stderr_diagnostics_never_reach_the_failure_message(self):
        self.returncode = 1
        self.stdout = ""
        self.stderr = (
            "crashpad: exception on worker thread\n"
            "Traceback (most recent call last):\n"
            '  File "cli.js", line 42, in main\n'
            "[llm-deepseek-account] request failed\n"
            "Error: internal failure\n"
        )
        with self.assertRaises(dsh_runner.DshExecutionError) as raised:
            self.request()
        message = str(raised.exception)
        self.assertEqual(message, "DeepSeek Harness 执行失败")
        for marker in ("crashpad", "Traceback", "cli.js",
                       "[llm-deepseek-account]", "internal failure", "Error:"):
            self.assertNotIn(marker, message)
        self.assertRegex(message, r"[\u4e00-\u9fff]")
        self.assert_workspace_removed()

    def test_unavailable_runtime_propagates_without_starting_a_process(self):
        self.discover.side_effect = dsh_runner.DshUnavailableError("未找到 dsh.cmd")
        with self.assertRaises(dsh_runner.DshUnavailableError):
            self.request()
        self.popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
