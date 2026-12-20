import json
import unittest
from unittest.mock import patch

import dsh_runner


class DubiasDshTests(unittest.TestCase):
    def events(self, *extra):
        return '\n'.join(json.dumps(event) for event in (
            {'type': 'session', 'sessionId': 'fixture-session'}, *extra,
            {'type': 'status', 'phase': 'turn_end', 'reason': {'kind': 'completed'}},
            {'type': 'final', 'text': 'answer'},
        ))

    def test_reuses_isolated_runner_and_keeps_session(self):
        with patch('dsh_runner._execute_dsh_completion', return_value=('answer', self.events())) as run:
            result = dsh_runner.request_dubias_dsh_completion('dsh.cmd', 'challenge', timeout=90)
        run.assert_called_once_with('dsh.cmd', 'challenge', 90)
        self.assertEqual(result['text'], 'answer')
        self.assertEqual(result['transport_session_id'], 'fixture-session')

    def test_missing_completion_and_tool_events_are_rejected(self):
        for stdout in ('{"type":"final","text":"answer"}',
                       self.events({'type': 'tool_call', 'name': 'python'}),
                       self.events({'type': 'status', 'phase': 'tool_start'})):
            with self.subTest(stdout=stdout):
                with patch('dsh_runner._execute_dsh_completion', return_value=('answer', stdout)):
                    with self.assertRaises(dsh_runner.DshExecutionError):
                        dsh_runner.request_dubias_dsh_completion('', 'challenge')

    def test_invalid_timeout_never_runs_harness(self):
        with patch('dsh_runner._execute_dsh_completion') as run:
            for timeout in (0, True, 601, float('nan')):
                with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                    dsh_runner.request_dubias_dsh_completion('', 'challenge', timeout)
            run.assert_not_called()
