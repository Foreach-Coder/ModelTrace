import test from 'node:test';
import assert from 'node:assert/strict';
import { renderDubiasResult, runDubiasAutomatic } from '../../static/dubias-test-core.mjs';

test('partial ranking keeps missing confidence distinct from zero and escapes model labels', () => {
  const html = renderDubiasResult({ analysis: {
    decision: 'partial', prediction_name: '<img src=x onerror=alert(1)>', probability: null,
    used_outputs: 1, results: [{ display_name: '<script>', family_name: 'test', score: 1, probability: null }],
  }, bank_built_at: 'fixture' });
  assert.ok(html.includes('部分回答'));
  assert.ok(html.includes('—'));
  assert.ok(!html.includes('0.0%'));
  assert.ok(!html.includes('<img'));
  assert.ok(!html.includes('<script>'));
  assert.ok(html.includes('&lt;script&gt;'));
});

test('non-model and unscorable answers never masquerade as model attribution', () => {
  for (const decision of ['not_model', 'unscorable']) {
    const html = renderDubiasResult({analysis: {decision, results: [], used_outputs: 0, probability: null}});
    assert.ok(!html.includes('<table>'));
    assert.ok(!html.includes('0.0%'));
  }
});

test('automatic detection uses only Dubias endpoints and scores partial successes', async () => {
  const calls = [];
  const challenges = [1, 2, 3].map(i => ({prompt: `challenge-${i}`, expected_count: 300 + i}));
  const result = await runDubiasAutomatic({
    configuration: {api_key: 'private', concurrency: 2}, onProgress() {},
    request: async (url, data) => {
      calls.push({url, data});
      if (url === '/api/dubias/prepare') return {};
      if (url === '/api/dubias/challenges') return {challenges};
      if (url === '/api/dubias/probe') {
        if (data.prompt !== 'challenge-1') throw new Error('HTTP 503');
        return {accepted: true, text: 'answer'};
      }
      if (url === '/api/dubias/analyze') {
        assert.deepEqual(data, {outputs: [{text: 'answer', expected_count: 301}]});
        return {analysis: {decision: 'partial'}};
      }
      throw new Error(`Unexpected endpoint ${url}`);
    },
  });
  assert.equal(calls[0].url, '/api/dubias/prepare');
  assert.equal(result.errors.length, 2);
  assert.equal(result.analysis.decision, 'partial');
  assert.ok(!JSON.stringify(result).includes('private'));
});

test('reference download failure prevents any paid model request', async () => {
  const urls = [];
  await assert.rejects(runDubiasAutomatic({configuration: {}, onProgress() {}, request: async url => {
    urls.push(url);
    throw new Error('bank unavailable');
  }}), /bank unavailable/);
  assert.deepEqual(urls, ['/api/dubias/prepare']);
});

test('all failed samples report errors without requesting scoring', async () => {
  await assert.rejects(runDubiasAutomatic({configuration: {}, onProgress() {}, request: async url => {
    if (url.endsWith('/prepare')) return {};
    if (url.endsWith('/challenges')) return {challenges: [{prompt: 'x', expected_count: 300}]};
    if (url.endsWith('/probe')) throw new Error('HTTP 403');
    assert.fail('Must not score failed samples');
  }}), /HTTP 403/);
});

for (const transport of ['codex', 'dsh']) test(`${transport} retries the same challenge and uses only the Dubias scorer`, async () => {
  const calls = [];
  const counts = new Map();
  const challenges = [1, 2, 3].map(i => ({prompt: `codex-${i}`, expected_count: 300 + i}));
  const result = await runDubiasAutomatic({
    transport, configuration: {model: 'fixture', concurrency: 2}, onProgress() {},
    request: async (url, data) => {
      calls.push(url);
      if (url.endsWith('/prepare')) return {};
      if (url.endsWith('/challenges')) return {challenges};
      if (url === `/api/dubias/${transport}/probe`) {
        const count = (counts.get(data.prompt) || 0) + 1;
        counts.set(data.prompt, count);
        if (data.prompt === 'codex-1' && count === 1) throw new Error('missing turn.completed');
        return {accepted: true, text: data.prompt, transport_session_id: `session-${data.prompt}`};
      }
      if (url === '/api/dubias/analyze') {
        assert.equal(data.outputs.length, 3);
        return {analysis: {decision: 'scored'}};
      }
      assert.fail(`Unexpected endpoint ${url}`);
    },
  });
  assert.deepEqual([...counts.values()].sort(), [1, 1, 2]);
  assert.equal(calls.filter(url => url.endsWith('/challenges')).length, 1);
  assert.equal(result.errors.length, 1);
  assert.equal(result.transport, transport === 'codex' ? 'Codex CLI' : 'DeepSeek Harness');
  assert.equal(result.sessions.length, 3);
});

test('Codex never retries valid samples and respects retries=0', async () => {
  let probes = 0;
  await assert.rejects(runDubiasAutomatic({
    transport: 'codex', configuration: {retries: 0}, onProgress() {},
    request: async url => {
      if (url.endsWith('/prepare')) return {};
      if (url.endsWith('/challenges')) return {challenges: [{prompt: 'x', expected_count: 300}]};
      if (url === '/api/dubias/codex/probe') { probes++; return {accepted: false, parsed_numbers: 5, minimum_numbers: 165}; }
      assert.fail('Must not score invalid samples');
    },
  }), /5\/165/);
  assert.equal(probes, 1);
});
