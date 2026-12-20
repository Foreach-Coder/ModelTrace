import { escapeDubiasHtml as escapeHtml, renderDubiasResult, runDubiasAutomatic } from './dubias-test-core.mjs';

const byId = id => document.getElementById(id);
const workspace = byId('workspace-dubias');
let challenges = [];
let busy = false;
let codexInitialized = false;
let dshInitialized = false;
let bankModels = [];

function renderBank() {
  const query = byId('dubias-bank-search').value.trim().toLowerCase();
  const family = byId('dubias-bank-family').value;
  const models = bankModels.filter(model => (!family || model.family_name === family)
    && [model.name, model.id, model.family_name].some(value => value.toLowerCase().includes(query)));
  byId('dubias-bank-count').textContent = `显示 ${models.length} / ${bankModels.length} 个模型`;
  byId('dubias-bank-rows').innerHTML = models.map(model =>
    `<tr><td>${escapeHtml(model.name)}</td><td>${escapeHtml(model.id)}</td><td>${escapeHtml(model.family_name)}</td></tr>`).join('');
  byId('dubias-bank-results').hidden = !models.length;
  byId('dubias-bank-empty').hidden = Boolean(models.length);
}

async function loadBank(update = false) {
  if (busy) return;
  setBusy(true);
  message(update ? '正在下载最新指纹库，请稍候……' : '正在加载 Dubias 指纹库，首次使用需要下载……');
  if (!update) {
    byId('dubias-bank-results').hidden = true;
    byId('dubias-bank-empty').hidden = true;
    byId('dubias-bank-version').hidden = true;
    byId('dubias-bank-count').textContent = '支持的模型';
  }
  try {
    const result = update ? await request('/api/dubias/bank/update', {}) : await request('/api/dubias/bank');
    bankModels = result.models;
    const family = byId('dubias-bank-family').value;
    const families = [...new Set(bankModels.map(model => model.family_name))].sort();
    byId('dubias-bank-family').innerHTML = '<option value="">全部家族</option>'
      + families.map(name => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`).join('');
    byId('dubias-bank-family').value = families.includes(family) ? family : '';
    byId('dubias-bank-version').textContent = `指纹库版本：${result.bank_built_at || '未知'}`;
    byId('dubias-bank-version').hidden = false;
    renderBank();
    message(update ? '指纹库已更新，当前列表已刷新。' : '', 'success');
  } catch (error) {
    if (!update) {
      bankModels = [];
      byId('dubias-bank-rows').innerHTML = '';
    }
    message(error.message, 'error');
  } finally { setBusy(false); }
}

workspace.querySelectorAll('[data-dubias-view]').forEach(button => button.addEventListener('click', () => {
  if (busy) return;
  const view = button.dataset.dubiasView;
  workspace.querySelectorAll('[data-dubias-view]').forEach(item => {
    item.classList.toggle('active', item === button);
    item.setAttribute('aria-selected', String(item === button));
  });
  byId('dubias-testing').hidden = view !== 'testing';
  byId('dubias-bank').hidden = view !== 'bank';
  message('');
  if (view === 'bank') loadBank();
}));
byId('dubias-bank-refresh').addEventListener('click', () => loadBank());
byId('dubias-bank-update').addEventListener('click', () => loadBank(true));
byId('dubias-bank-search').addEventListener('input', renderBank);
byId('dubias-bank-family').addEventListener('change', renderBank);

async function request(url, body) {
  const response = await fetch(url, body === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
  });
  let payload;
  try { payload = await response.json(); }
  catch { throw new Error(`服务返回了无法识别的响应（HTTP ${response.status}）`); }
  if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
  return payload;
}

function message(text, type = 'working') {
  const target = byId('dubias-message');
  target.textContent = text;
  target.className = `message ${type}`;
  target.hidden = !text;
}

function setBusy(value) {
  busy = value;
  workspace.querySelectorAll('button, input, textarea, select').forEach(node => { node.disabled = value; });
  byId('dubias-analyze').disabled = value || !challenges.length;
  workspace.setAttribute('aria-busy', String(value));
}

function showResult(payload) {
  byId('dubias-result').innerHTML = renderDubiasResult(payload);
  byId('dubias-result').hidden = false;
  message('');
}

async function regenerate() {
  if (busy) return;
  setBusy(true);
  message('正在生成 Dubias 挑战……');
  byId('dubias-result').hidden = true;
  try {
    const result = await request('/api/dubias/challenges');
    challenges = result.challenges;
    byId('dubias-challenges').innerHTML = challenges.map((challenge, index) => `
      <article class="challenge-item">
        <div class="challenge-header"><strong>挑战 ${index + 1}</strong><span>${challenge.expected_count} 个数字</span><button type="button" data-dubias-copy="${index}">复制提示词</button></div>
        <div class="challenge-columns">
          <div><label>发送给待测模型</label><pre>${escapeHtml(challenge.prompt)}</pre></div>
          <div><label for="dubias-output-${index}">粘贴完整输出</label><textarea id="dubias-output-${index}" maxlength="200000" spellcheck="false" placeholder="粘贴这次挑战的完整回答"></textarea></div>
        </div>
      </article>`).join('');
    workspace.querySelectorAll('[data-dubias-copy]').forEach(button => button.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(challenges[Number(button.dataset.dubiasCopy)].prompt);
        button.textContent = '已复制';
        setTimeout(() => { button.textContent = '复制提示词'; }, 1000);
      } catch { message('复制失败，请手动选择提示词复制', 'error'); }
    }));
    message('');
  } catch (error) { message(error.message, 'error'); }
  finally { setBusy(false); }
}

byId('dubias-regenerate').addEventListener('click', regenerate);
document.querySelector('[data-workspace="dubias"]').addEventListener('click', () => {
  if (!challenges.length) regenerate();
});
workspace.querySelectorAll('[data-dubias-mode]').forEach(button => button.addEventListener('click', () => {
  if (busy) return;
  const mode = button.dataset.dubiasMode;
  workspace.querySelectorAll('[data-dubias-mode]').forEach(item => {
    item.classList.toggle('active', item === button);
    item.setAttribute('aria-selected', String(item === button));
  });
  workspace.querySelectorAll('.mode-panel').forEach(panel => panel.classList.toggle('active', panel.id === `dubias-${mode}`));
  byId('dubias-result').hidden = true;
  byId('dubias-progress').hidden = true;
  message('');
  if (mode === 'codex' && !codexInitialized) initializeCodex();
  if (mode === 'dsh' && !dshInitialized) initializeDsh();
}));
byId('dubias-stream').addEventListener('change', () => {
  byId('dubias-timeout-label').textContent = byId('dubias-stream').value === 'true'
    ? '首字节超时（秒）' : '响应超时（秒）';
});

byId('dubias-analyze').addEventListener('click', async () => {
  if (busy) return;
  const outputs = challenges.map((challenge, index) => ({
    text: byId(`dubias-output-${index}`).value, expected_count: challenge.expected_count,
  })).filter(output => output.text.trim());
  if (!outputs.length) { message('请至少粘贴一份回答', 'error'); return; }
  setBusy(true);
  byId('dubias-result').hidden = true;
  message('正在加载 Dubias 指纹库并评分，首次使用需要下载指纹库……');
  try { showResult(await request('/api/dubias/analyze', {outputs})); }
  catch (error) { message(error.message, 'error'); }
  finally { setBusy(false); }
});

async function loadCodexModels() {
  const result = await request('/api/codex/models', {codex_path: byId('dubias-codex-path').value.trim()});
  byId('dubias-codex-models').innerHTML = result.models.map(model =>
    `<option value="${escapeHtml(model.id)}">${escapeHtml(model.label)}</option>`).join('');
  if (!byId('dubias-codex-model').value && result.models.length) byId('dubias-codex-model').value = result.models[0].id;
}

async function inspectCodex(path) {
  const status = byId('dubias-codex-status');
  status.hidden = false;
  status.className = 'message working codex-path-field';
  status.textContent = '正在检查 Codex……';
  try {
    const result = await request('/api/codex/status', {codex_path: path});
    if (result.available) byId('dubias-codex-path').value = result.path;
    if (!result.available || !result.authenticated) throw new Error(result.error || 'Codex 不可用或未登录');
    status.className = 'message success codex-path-field';
    status.textContent = `版本：${result.version} · 已登录`;
    codexInitialized = true;
  } catch (error) {
    status.className = 'message error codex-path-field';
    status.textContent = error.message;
    throw error;
  }
}

async function initializeCodex(autoDetect = false) {
  if (busy) return;
  setBusy(true);
  try {
    await inspectCodex(autoDetect ? '' : byId('dubias-codex-path').value.trim());
    await loadCodexModels();
    message('');
  } catch (error) { message(error.message, 'error'); }
  finally { setBusy(false); }
}

byId('dubias-codex-detect').addEventListener('click', () => initializeCodex(true));
byId('dubias-codex-refresh').addEventListener('click', () => initializeCodex());

async function inspectDsh(path) {
  const status = byId('dubias-dsh-status');
  status.hidden = false;
  status.className = 'message working codex-path-field';
  status.textContent = '正在检查 DeepSeek Harness……';
  try {
    const result = await request('/api/dsh/status', {dsh_path: path});
    if (!result.available) throw new Error(result.error || 'DeepSeek Harness 不可用');
    byId('dubias-dsh-path').value = result.path;
    const model = result.model || {};
    status.className = 'message success codex-path-field';
    status.textContent = `版本：${result.version || '未知'} · 桌面版模型：${model.model || '默认'} · 推理强度：${model.reasoning_effort || '默认'} · 凭据：${result.signed_in ? '已保存' : '未检测到'}`;
    dshInitialized = true;
  } catch (error) {
    status.className = 'message error codex-path-field';
    status.textContent = error.message;
    throw error;
  }
}

async function initializeDsh() {
  if (busy) return;
  setBusy(true);
  try { await inspectDsh(''); message(''); }
  catch (error) { message(error.message, 'error'); }
  finally { setBusy(false); }
}

byId('dubias-dsh-detect').addEventListener('click', initializeDsh);

async function runAutomatic(event, transport) {
  event.preventDefault();
  if (busy) return;
  const isCodex = transport === 'codex';
  const configuration = isCodex ? {
    codex_path: byId('dubias-codex-path').value.trim(), model: byId('dubias-codex-model').value.trim(),
    reasoning_effort: byId('dubias-codex-effort').value, timeout: Number(byId('dubias-codex-timeout').value),
    concurrency: Number(byId('dubias-codex-concurrency').value), retries: Number(byId('dubias-codex-retries').value),
  } : transport === 'dsh' ? {
    dsh_path: byId('dubias-dsh-path').value.trim(), timeout: Number(byId('dubias-dsh-timeout').value),
    concurrency: Number(byId('dubias-dsh-concurrency').value), retries: Number(byId('dubias-dsh-retries').value),
  } : {
    base_url: byId('dubias-base').value.trim(), api_key: byId('dubias-key').value,
    model: byId('dubias-model').value.trim(), api: byId('dubias-protocol').value,
    effort: byId('dubias-effort').value.trim(), stream: byId('dubias-stream').value === 'true',
    timeout: Number(byId('dubias-timeout').value), concurrency: Number(byId('dubias-concurrency').value),
  };
  setBusy(true);
  byId('dubias-result').hidden = true;
  byId('dubias-progress').hidden = true;
  message('正在加载 Dubias 指纹库，首次使用需要下载……');
  try {
    if (isCodex) {
      await inspectCodex(configuration.codex_path);
      configuration.codex_path = byId('dubias-codex-path').value.trim();
    } else if (transport === 'dsh') {
      await inspectDsh(configuration.dsh_path);
      configuration.dsh_path = byId('dubias-dsh-path').value.trim();
    }
    const result = await runDubiasAutomatic({configuration, request, transport, onProgress: snapshot => {
      message('');
      byId('dubias-progress').hidden = false;
      byId('dubias-progress-status').textContent = snapshot.states.includes('working')
        ? '正在采集回答……' : '正在评分……';
      const finished = snapshot.states.filter(state => ['done', 'error', 'invalid'].includes(state)).length;
      byId('dubias-progress-count').textContent = `已完成 ${finished}/3 · 有效 ${snapshot.outputs.length}/3`;
      byId('dubias-progress-fill').style.width = `${finished / 3 * 100}%`;
    }});
    byId('dubias-progress-status').textContent = '测试完成';
    showResult(result);
  } catch (error) {
    byId('dubias-progress-status').textContent = '测试未完成';
    message(error.message, 'error');
  } finally { setBusy(false); }
}

byId('dubias-api-form').addEventListener('submit', event => runAutomatic(event, 'api'));
byId('dubias-codex-form').addEventListener('submit', event => runAutomatic(event, 'codex'));
byId('dubias-dsh-form').addEventListener('submit', event => runAutomatic(event, 'dsh'));
