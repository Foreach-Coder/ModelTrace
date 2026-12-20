import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

import codex_runner


def event_stream(*extra):
    events = [
        {'type': 'thread.started', 'thread_id': 'fixture-thread'},
        {'type': 'item.completed', 'item': {'type': 'reasoning', 'text': 'ignored'}},
        {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'earlier'}},
        *extra,
        {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'final answer'}},
        {'type': 'turn.completed', 'usage': {'input_tokens': 10, 'output_tokens': 20}},
    ]
    return '\n'.join(json.dumps(e) for e in events)


class DubiasCodexTests(unittest.TestCase):
    def setUp(self):
        self.runtime = codex_runner.CodexRuntime('C:/fixture/codex.exe', 'manual', 'test')
        self.enterContext(patch('codex_runner.discover_codex', return_value=self.runtime))
        self.enterContext(patch('codex_runner._check_login'))
        self.process = Mock(returncode=0)
        self.process.communicate.return_value = (event_stream(), '')
        self.directories = []
        def start(args, **kwargs):
            directory = Path(kwargs['cwd'])
            self.assertTrue(directory.is_dir())
            self.assertEqual(list(directory.iterdir()), [])
            self.assertEqual(args[args.index('--cd') + 1], str(directory))
            self.directories.append(directory)
            return self.process
        self.popen = self.enterContext(patch('codex_runner.subprocess.Popen', side_effect=start))

    def request(self, effort=''):
        return codex_runner.request_dubias_codex_completion('', 'fixture-model', effort, 'challenge', timeout=17)

    def test_isolated_directories_arguments_final_event_and_session(self):
        for _ in range(2):
            result = self.request()
            self.assertEqual(result['text'], 'final answer')
            self.assertEqual(result['transport_session_id'], 'fixture-thread')
        self.assertNotEqual(self.directories[0], self.directories[1])
        self.assertTrue(all(not p.exists() for p in self.directories))
        args = self.popen.call_args.args[0]
        for flag in ('--strict-config', '--json', '--skip-git-repo-check'):
            self.assertIn(flag, args)
        self.assertIn('tools.web_search=false', args)
        self.assertEqual(args[args.index('--sandbox') + 1], 'read-only')
        self.assertNotIn('--ephemeral', args)
        self.assertNotIn('--ignore-user-config', args)
        self.assertNotIn('--output-last-message', args)
        self.assertFalse(any('model_reasoning_effort' in arg for arg in args))
        self.process.communicate.assert_called_with(input='challenge', timeout=17)

    def test_explicit_effort_is_forwarded(self):
        self.request(effort='high')
        self.assertIn('model_reasoning_effort="high"', self.popen.call_args.args[0])

    def test_tool_unknown_item_and_cli_errors_reject_even_with_final_answer(self):
        events = (
            {'type': 'item.completed', 'item': {'type': 'command_execution'}},
            {'type': 'item.completed', 'item': {'type': 'web_search'}},
            {'type': 'item.completed', 'item': {'type': 'future_item'}},
            {'type': 'item.completed', 'item': {'type': 'error', 'message': 'bad'}},
            {'type': 'turn.failed', 'error': {'message': 'bad'}},
            {'type': 'error', 'message': 'token=fixture-private-token'},
        )
        for event in events:
            with self.subTest(event=event):
                self.process.communicate.return_value = (event_stream(event), '')
                with self.assertRaises(codex_runner.CodexExecutionError) as error:
                    self.request()
                self.assertNotIn('fixture-private-token', str(error.exception))
                self.assertFalse(self.directories[-1].exists())

    def test_incomplete_empty_malformed_and_nonzero_runs_fail(self):
        for stdout, code in (
            ('{"type":"item.completed","item":{"type":"agent_message","text":"text"}}', 0),
            ('{"type":"turn.completed"}', 0),
            ('invalid JSON\n' + event_stream(), 0),
            (event_stream(), 1),
        ):
            with self.subTest(stdout=stdout, code=code):
                self.process.communicate.return_value = (stdout, '')
                self.process.returncode = code
                with self.assertRaises(codex_runner.CodexExecutionError):
                    self.request()

    def test_timeout_uses_existing_process_tree_cleanup_and_removes_directory(self):
        self.process.communicate.side_effect = subprocess.TimeoutExpired('codex', 17)
        with patch('codex_runner._terminate_process_tree', return_value='') as terminate:
            with self.assertRaisesRegex(codex_runner.CodexExecutionError, '17'):
                self.request()
            terminate.assert_called_once_with(self.process)
        self.assertFalse(self.directories[-1].exists())

    def test_invalid_timeout_or_model_fails_before_launch(self):
        for model, timeout in [('bad model', 17), ('valid', 0), ('valid', True)]:
            with self.subTest(model=model, timeout=timeout):
                with self.assertRaises(ValueError):
                    codex_runner.request_dubias_codex_completion('', model, '', 'challenge', timeout=timeout)
        self.popen.assert_not_called()
