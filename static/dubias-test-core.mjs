import { collectAutomaticOutputs } from './automatic-test-core.mjs';

export function escapeDubiasHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
}

const probability = value => typeof value === 'number' && Number.isFinite(value)
  ? `${(value * 100).toFixed(1)}%` : '—';

export function renderDubiasResult(payload) {
  const result = payload.analysis;
  const ranked = ['scored', 'partial'].includes(result.decision) && result.results?.length;
  const states = {
    scored: '检测完成', partial: '部分回答有效，仅提供排名',
    unscorable: '没有可评分的有效回答', not_model: '数字序列未通过模型输出检查',
  };
  const rows = ranked ? result.results.map((item, index) => `
    <tr><td>${index + 1}</td><td><strong>${escapeDubiasHtml(item.display_name || item.model)}</strong></td>
    <td>${escapeDubiasHtml(item.family_name)}</td>
    <td>${typeof item.score === 'number' && Number.isFinite(item.score) ? item.score.toFixed(4) : '—'}</td>
    <td>${probability(item.probability)}</td></tr>`).join('') : '';
  const errors = (payload.errors || []).map(error =>
    `<p>挑战 ${escapeDubiasHtml(error.attempt)}：${escapeDubiasHtml(error.message)}</p>`).join('');
  return `
    <div class="form-heading"><strong>Dubias · ${escapeDubiasHtml(states[result.decision] || '检测结果')}</strong></div>
    <div class="result-summary">
      <div><span>库内第一候选</span><strong>${ranked ? escapeDubiasHtml(result.prediction_name || result.prediction) : '—'}</strong></div>
      <div><span>库内置信度</span><strong>${probability(result.probability)}</strong></div>
      <div><span>有效回答</span><strong>${Number(result.used_outputs) || 0}/3</strong></div>
    </div>
    ${rows ? `<div class="table-wrap"><table><thead><tr><th>排序</th><th>候选模型</th><th>家族</th><th>排名分数</th><th>库内置信度</th></tr></thead><tbody>${rows}</tbody></table></div>` : ''}
    ${errors ? `<div class="result-note">${errors}</div>` : ''}
    <div class="result-guidance"><p>排名与置信度仅在 Dubias 指纹库内比较，不能证明模型身份。只有一至两份有效回答时不提供置信度。</p>
    ${payload.bank_built_at ? `<p>指纹库版本：${escapeDubiasHtml(payload.bank_built_at)}</p>` : ''}</div>`;
}

export async function runDubiasAutomatic({ configuration, request, onProgress, transport = 'api' }) {
  const transports = {
    api: {endpoint: '/api/dubias/probe', label: 'API', concurrency: 3},
    codex: {endpoint: '/api/dubias/codex/probe', label: 'Codex CLI', concurrency: 3},
    dsh: {endpoint: '/api/dubias/dsh/probe', label: 'DeepSeek Harness', concurrency: 1},
  };
  const selected = transports[transport];
  if (!selected) throw new Error('不支持的测试方式');
  const isLocal = transport !== 'api';
  const retries = isLocal ? (configuration.retries ?? 1) : 0;
  if (!Number.isInteger(retries) || retries < 0 || retries > 3) throw new Error('重试次数必须为 0–3');
  await request('/api/dubias/prepare', {});
  const { challenges } = await request('/api/dubias/challenges');
  const retriedErrors = [];
  const sessions = [];
  const probe = async body => {
    const challengeIndex = challenges.findIndex(challenge => challenge.prompt === body.prompt) + 1;
    for (let attempt = 0; ; attempt++) {
      try {
        const sample = await request(selected.endpoint, body);
        if (isLocal && !sample.accepted) throw new Error(`有效数字 ${sample.parsed_numbers}/${sample.minimum_numbers}`);
        if (sample.transport_session_id) sessions.push({challenge: challengeIndex, id: sample.transport_session_id});
        return sample;
      } catch (error) {
        if (attempt >= retries) throw error;
        retriedErrors.push({attempt: challengeIndex, message: `${error.message}（第 ${attempt + 1} 次尝试，已重试）`});
        await new Promise(resolve => setTimeout(resolve, 1000));
      }
    }
  };
  const batch = await collectAutomaticOutputs({
    challenges, configuration, target: 3, concurrency: configuration.concurrency || selected.concurrency,
    probe, onProgress,
  });
  if (!batch.outputs.length) {
    throw new Error(`没有获得有效回答。${batch.errors.map(e => `挑战 ${e.attempt}：${e.message}`).join('；')}`);
  }
  const result = await request('/api/dubias/analyze', { outputs: batch.outputs });
  return { ...result, errors: [...retriedErrors, ...batch.errors],
    transport: selected.label, sessions };
}
