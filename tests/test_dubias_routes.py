import unittest
import os
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
import lmfpd
from flask import Flask

from dubias_routes import dubias_blueprint


class DubiasRouteTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.config['TESTING'] = True
        app.register_blueprint(dubias_blueprint)
        self.client = app.test_client()
        self.config = {
            'base_url': 'http://127.0.0.1:8080/v1', 'api_key': 'fixture-private-key',
            'model': 'fixture-model', 'api': 'chat_completions', 'stream': False,
            'prompt': 'Return 100 integers.', 'expected_count': 100,
        }

    def test_challenges_use_dubias_generator(self):
        response = self.client.get('/api/dubias/challenges')
        self.assertEqual(response.status_code, 200)
        challenges = response.get_json()['challenges']
        self.assertEqual(len(challenges), 3)
        self.assertEqual(len({c['expected_count'] for c in challenges}), 3)
        self.assertTrue(all(292 <= c['expected_count'] <= 332 and c['prompt'] for c in challenges))

    def test_manual_update_downloads_without_cache_and_replaces_only_on_success(self):
        detector = Mock(built_at='new-build')
        detector._scorer.models = [('new-model', 'New', 'family', 'Family')]
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / 'data.bin'
            cache.write_bytes(b'old-bank')
            def download(**options):
                self.assertEqual(options['source'], 'https://mirror.example/data/')
                staged = Path(options['cache'])
                self.assertFalse(staged.exists())
                self.assertEqual(cache.read_bytes(), b'old-bank')
                staged.write_bytes(b'new-bank')
                return detector
            with patch.dict(os.environ, {'MODELTRACE_DUBIAS_CACHE': str(cache),
                                         'MODELTRACE_DUBIAS_SOURCE': 'https://mirror.example/data/'}), \
                    patch('lmfpd.load', side_effect=download):
                response = self.client.post('/api/dubias/bank/update', json={})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()['bank_built_at'], 'new-build')
            self.assertEqual(response.get_json()['models'][0]['id'], 'new-model')
            self.assertEqual(cache.read_bytes(), b'new-bank')
            self.assertEqual(list(Path(directory).iterdir()), [cache])

    def test_manual_update_keeps_cache_on_download_validation_or_save_failure(self):
        detector = Mock(built_at='new-build')
        detector._scorer.models = [('new-model', 'New', 'family', 'Family')]
        for failure in ('download', 'metadata', 'missing-file', 'replace'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                cache = Path(directory) / 'data.bin'
                cache.write_bytes(b'old-bank')
                def download(**options):
                    if failure == 'download':
                        raise RuntimeError('HTTP 503')
                    if failure != 'missing-file':
                        Path(options['cache']).write_bytes(b'new-bank')
                    if failure == 'metadata':
                        return object()
                    return detector
                original_replace = os.replace
                def replace(source, destination):
                    if failure == 'replace':
                        raise OSError('文件不可写')
                    original_replace(source, destination)
                with patch.dict(os.environ, {'MODELTRACE_DUBIAS_CACHE': str(cache), 'MODELTRACE_DUBIAS_SOURCE': ''}), \
                        patch('lmfpd.load', side_effect=download), patch('dubias_routes.os.replace', side_effect=replace):
                    response = self.client.post('/api/dubias/bank/update', json={})
                self.assertEqual(response.status_code, 503)
                self.assertEqual(cache.read_bytes(), b'old-bank')
                self.assertEqual(list(Path(directory).iterdir()), [cache])

    def test_manual_update_does_not_override_local_data_source(self):
        with patch.dict(os.environ, {'MODELTRACE_DUBIAS_SOURCE': 'local-bank'}), patch('lmfpd.load') as load:
            response = self.client.post('/api/dubias/bank/update', json={})
        self.assertEqual(response.status_code, 400)
        self.assertIn('本地', response.get_json()['error'])
        load.assert_not_called()

    def test_bank_catalog_uses_loaded_scoring_metadata_without_sampling(self):
        detector = Mock(built_at='fixture-build')
        detector._scorer.models = [('id-a', 'Model A', 'family-a', 'Family A'),
                                   ('id-b', None, None, None)]
        with patch('dubias_routes.load_detector', return_value=detector):
            response = self.client.get('/api/dubias/bank')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {
            'bank_built_at': 'fixture-build', 'model_count': 2, 'models': [
                {'id': 'id-a', 'name': 'Model A', 'family': 'family-a', 'family_name': 'Family A'},
                {'id': 'id-b', 'name': 'id-b', 'family': '', 'family_name': '未分类'},
            ],
        })
        detector.analyze.assert_not_called()
        detector.detect.assert_not_called()

    def test_bank_catalog_reports_unavailable_or_incompatible_data(self):
        with patch('dubias_routes.load_detector', side_effect=RuntimeError('指纹库加载失败')):
            self.assertEqual(self.client.get('/api/dubias/bank').status_code, 503)
        for rows in (None, [('missing-fields',)], [(123, None, None, None)]):
            detector = Mock(built_at='fixture-build')
            detector._scorer.models = rows
            with self.subTest(rows=rows), patch('dubias_routes.load_detector', return_value=detector):
                response = self.client.get('/api/dubias/bank')
                self.assertEqual(response.status_code, 503)
                self.assertIn('无法读取', response.get_json()['error'])

    def test_analyze_preserves_closed_set_and_partial_result(self):
        analysis = {'decision': 'partial', 'prediction': 'dubias-only', 'probability': None,
                    'used_outputs': 1, 'results': [{'model': 'dubias-only', 'probability': None}]}
        detector = Mock(built_at='fixture-build')
        detector.analyze.return_value = analysis
        outputs = [{'text': '1,2,3', 'expected_count': 300}]
        with patch('dubias_routes.load_detector', return_value=detector):
            response = self.client.post('/api/dubias/analyze', json={'outputs': outputs})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['analysis'], analysis)
        self.assertEqual(response.get_json()['bank_built_at'], 'fixture-build')
        detector.analyze.assert_called_once_with(outputs, strict=False)

    def test_invalid_outputs_do_not_load_reference_data(self):
        for body in ([], {}, {'outputs': []}, {'outputs': [{'text': 'x', 'expected_count': True}]},
                     {'outputs': [{'text': 123, 'expected_count': 300}]}):
            with self.subTest(body=body), patch('dubias_routes.load_detector') as load:
                response = self.client.post('/api/dubias/analyze', json=body)
                self.assertEqual(response.status_code, 400)
                load.assert_not_called()

    def test_missing_reference_data_reports_recoverable_error(self):
        with patch('dubias_routes.load_detector', side_effect=RuntimeError('Dubias 指纹库加载失败')):
            response = self.client.post('/api/dubias/prepare', json={})
        self.assertEqual(response.status_code, 503)
        self.assertIn('指纹库加载失败', response.get_json()['error'])

    def test_sdk_probes_json_and_sse_without_loading_either_bank(self):
        text = ','.join(str(i) for i in range(1, 101))
        for stream in (False, True):
            def upstream(request):
                self.assertEqual(str(request.url), 'http://127.0.0.1:8080/v1/chat/completions')
                self.assertEqual(request.headers['authorization'], 'Bearer fixture-private-key')
                if stream:
                    import json
                    body = 'data: ' + json.dumps({'choices': [{'delta': {'content': text + '\n'}, 'finish_reason': None}]})
                    body += '\n\ndata: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
                    return httpx.Response(200, text=body, headers={'content-type': 'text/event-stream'})
                return httpx.Response(200, json={'choices': [{'message': {'content': text}, 'finish_reason': 'stop'}]})
            with self.subTest(stream=stream), patch('dubias_routes.load_detector') as load:
                with patch('lmfpd._sampling.client', side_effect=lambda: httpx.Client(transport=httpx.MockTransport(upstream))):
                    response = self.client.post('/api/dubias/probe', json={**self.config, 'stream': stream})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.get_json()['accepted'])
            self.assertEqual(response.get_json()['parsed_numbers'], 100)
            load.assert_not_called()

    def test_probe_failures_redact_credentials(self):
        def upstream(request):
            return httpx.Response(403, text='Denied fixture-private-key token=proxy-private-token')
        with patch('lmfpd._sampling.client', side_effect=lambda: httpx.Client(transport=httpx.MockTransport(upstream))):
            response = self.client.post('/api/dubias/probe', json=self.config)
        self.assertEqual(response.status_code, 502)
        message = response.get_json()['error']
        self.assertIn('403', message)
        self.assertNotIn('fixture-private-key', message)
        self.assertNotIn('proxy-private-token', message)

    def test_other_protocols_use_their_endpoints_and_parse_completed_answers(self):
        text = ','.join(str(i) for i in range(1, 101))
        cases = (
            ('responses', '/v1/responses', {'status': 'completed', 'output': [
                {'type': 'message', 'content': [{'type': 'output_text', 'text': text}]}]}),
            ('messages', '/v1/messages', {'stop_reason': 'end_turn', 'content': [
                {'type': 'text', 'text': text}]}),
            ('gemini', '/v1/models/fixture-model:generateContent', {'candidates': [
                {'finishReason': 'STOP', 'content': {'parts': [{'text': text}]}}]}),
        )
        for api, endpoint, body in cases:
            def upstream(request):
                self.assertEqual(request.url.path, endpoint)
                return httpx.Response(200, json=body)
            with self.subTest(api=api):
                with patch('lmfpd._sampling.client', side_effect=lambda: httpx.Client(transport=httpx.MockTransport(upstream))):
                    response = self.client.post('/api/dubias/probe', json={**self.config, 'api': api})
                self.assertEqual(response.status_code, 200, response.get_json())
                self.assertTrue(response.get_json()['accepted'])
                self.assertEqual(response.get_json()['parsed_numbers'], 100)

    def test_invalid_probe_config_never_sends_a_request(self):
        for change in ({'api': 'invalid'}, {'stream': 'false'}, {'timeout': 0},
                       {'timeout': True}, {'expected_count': -1}, {'api_key': ''}):
            with self.subTest(change=change), patch('lmfpd.request_sample') as sample:
                response = self.client.post('/api/dubias/probe', json={**self.config, **change})
                self.assertEqual(response.status_code, 400)
                sample.assert_not_called()

    def test_codex_probe_caps_completed_answer_with_dubias_parser(self):
        text = ','.join(str(i) for i in range(1, 111))
        with patch('dubias_routes.request_dubias_codex_completion', return_value={
            'text': text, 'transport_session_id': 'thread-fixture',
        }) as run:
            response = self.client.post('/api/dubias/codex/probe', json={
                'codex_path': 'C:/codex.exe', 'model': 'fixture', 'prompt': 'challenge',
                'expected_count': 100, 'reasoning_effort': '', 'timeout': 30,
            })
        self.assertEqual(response.status_code, 200)
        sample = response.get_json()
        self.assertTrue(sample['accepted'])
        self.assertEqual(sample['state'], 'truncated')
        self.assertEqual(len(lmfpd.parse_numbers(sample['text'])), 100)
        self.assertEqual(sample['transport_session_id'], 'thread-fixture')
        run.assert_called_once_with('C:/codex.exe', 'fixture', '', 'challenge', timeout=30)

    def test_codex_probe_rejects_short_answer(self):
        with patch('dubias_routes.request_dubias_codex_completion', return_value={'text': '1, 2, 3'}):
            response = self.client.post('/api/dubias/codex/probe', json={
                'model': 'fixture', 'prompt': 'challenge', 'expected_count': 300,
            })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()['accepted'])
        self.assertEqual(response.get_json()['state'], 'failed')
        self.assertEqual(response.get_json()['minimum_numbers'], 165)

    def test_codex_probe_rejects_bad_input_without_starting_codex(self):
        for change in ({'expected_count': True}, {'prompt': ''}, {'codex_path': []}, {'timeout': 0}):
            with patch('dubias_routes.request_dubias_codex_completion') as run:
                response = self.client.post('/api/dubias/codex/probe', json={
                    'model': 'fixture', 'prompt': 'challenge', 'expected_count': 300, **change,
                })
                self.assertEqual(response.status_code, 400)
                run.assert_not_called()

    def test_dsh_probe_uses_harness_and_dubias_number_validation(self):
        text = ','.join(str(i) for i in range(1, 111))
        with patch('dubias_routes.request_dubias_dsh_completion', return_value={
            'text': text, 'transport_session_id': 'dsh-session',
        }) as run:
            response = self.client.post('/api/dubias/dsh/probe', json={
                'dsh_path': ' C:/dsh.cmd ', 'prompt': 'challenge', 'expected_count': 100, 'timeout': 60,
            })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()['accepted'])
        self.assertEqual(response.get_json()['parsed_numbers'], 100)
        self.assertEqual(response.get_json()['transport_session_id'], 'dsh-session')
        run.assert_called_once_with('C:/dsh.cmd', 'challenge', timeout=60)

    def test_dsh_probe_validates_input_before_launch(self):
        for change in ({'dsh_path': []}, {'timeout': 0}, {'prompt': ''}, {'expected_count': True}):
            with self.subTest(change=change), patch('dubias_routes.request_dubias_dsh_completion') as run:
                response = self.client.post('/api/dubias/dsh/probe', json={
                    'prompt': 'challenge', 'expected_count': 300, **change,
                })
                self.assertEqual(response.status_code, 400)
                run.assert_not_called()

    def test_dsh_runtime_errors_are_not_scored(self):
        from dsh_runner import DshExecutionError, DshUnavailableError
        for error, status in ((DshExecutionError('模型需要升级'), 502), (DshUnavailableError('未安装'), 503)):
            with self.subTest(status=status), patch('dubias_routes.request_dubias_dsh_completion', side_effect=error):
                response = self.client.post('/api/dubias/dsh/probe', json={'prompt': 'challenge', 'expected_count': 300})
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.get_json()['error'], str(error))


if __name__ == '__main__':
    unittest.main()
