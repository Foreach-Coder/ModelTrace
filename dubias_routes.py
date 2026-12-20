"""Independent Dubias SDK endpoints; never read or rebuild ModelTrace banks."""

import importlib
import math
import os
import tempfile
from pathlib import Path
from threading import Lock

from flask import Blueprint, jsonify, request

from enrollment import _redacted_upstream_text
from codex_runner import (
    CodexAuthenticationError, CodexExecutionError, CodexUnavailableError,
    request_dubias_codex_completion,
)
from dsh_runner import DshExecutionError, DshUnavailableError, request_dubias_dsh_completion


dubias_blueprint = Blueprint('dubias', __name__, url_prefix='/api/dubias')
_load_lock = Lock()
_cache = Path(__file__).resolve().parent / '.cache' / 'dubias' / 'data.bin'


def sdk():
    try:
        return importlib.import_module('lmfpd')
    except ImportError as error:
        raise RuntimeError('Dubias 组件未安装，请重新运行启动脚本安装依赖') from error


def load_detector():
    library = sdk()
    options = {'cache': os.environ.get('MODELTRACE_DUBIAS_CACHE') or str(_cache)}
    source = os.environ.get('MODELTRACE_DUBIAS_SOURCE')
    if source:
        options['source'] = source
    try:
        # The SDK handles disk caching and background refresh. Reloading allows a
        # newly downloaded bank to be used without restarting the application.
        with _load_lock:
            return library.load(**options)
    except Exception as error:
        detail = _redacted_upstream_text(str(error), '')[:500]
        raise RuntimeError(f'Dubias 指纹库加载失败：{detail}') from error


def payload():
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        raise ValueError('请求内容必须是 JSON 对象')
    return value


def boolean(data, name, default=False):
    value = data.get(name, default)
    if type(value) is not bool:
        raise ValueError(f'{name} 必须是布尔值')
    return value


def output(value):
    if not isinstance(value, dict) or not isinstance(value.get('text'), str):
        raise ValueError('回答必须包含文本')
    count = value.get('expected_count')
    if type(count) is not int or not 1 <= count <= 10000:
        raise ValueError('要求的数字数量必须是 1–10000 的整数')
    if len(value['text']) > 200000:
        raise ValueError('单份回答不能超过 200000 个字符')
    return {'text': value['text'], 'expected_count': count}


@dubias_blueprint.errorhandler(ValueError)
def invalid_request(error):
    return jsonify(error=str(error)), 400


@dubias_blueprint.errorhandler(RuntimeError)
def unavailable(error):
    return jsonify(error=str(error)), 503


@dubias_blueprint.get('/challenges')
def challenges():
    return jsonify(challenges=sdk().generate_challenges(3))


@dubias_blueprint.post('/prepare')
def prepare():
    detector = load_detector()
    return jsonify(bank_built_at=detector.built_at)


@dubias_blueprint.get('/bank')
def bank():
    return jsonify(bank_catalog(load_detector()))


def bank_catalog(detector):
    # lmfpd 0.4.0 has no public catalog API. Keep this version-specific access
    # here so the catalog always describes the same loaded bank as scoring.
    rows = getattr(getattr(detector, '_scorer', None), 'models', None)
    if not isinstance(rows, (list, tuple)) or any(
        not isinstance(row, (list, tuple)) or len(row) != 4
        or not isinstance(row[0], str) or not row[0]
        or any(value is not None and not isinstance(value, str) for value in row)
        for row in rows
    ):
        raise RuntimeError('无法读取 Dubias 模型目录，请检查组件版本和指纹库')
    models = [dict(id=identifier, name=name or identifier,
                   family=family or '', family_name=family_name or family or '未分类')
              for identifier, name, family, family_name in rows]
    return dict(models=models, model_count=len(models), bank_built_at=detector.built_at)


@dubias_blueprint.post('/bank/update')
def update_bank():
    source = os.environ.get('MODELTRACE_DUBIAS_SOURCE')
    if source and not source.lower().startswith(('http://', 'https://')):
        raise ValueError('当前使用本地指纹库，请更新本地数据后点击“刷新列表”')
    library = sdk()
    cache = Path(os.environ.get('MODELTRACE_DUBIAS_CACHE') or _cache)
    options = {'source': source} if source else {}
    try:
        with _load_lock:
            cache.parent.mkdir(parents=True, exist_ok=True)
            # A missing cache forces a synchronous download through the public
            # SDK API. Validate and persist before replacing the active cache;
            # the SDK silently ignores cache-write errors, so check the file.
            with tempfile.TemporaryDirectory(prefix='.dubias-update-', dir=cache.parent) as directory:
                staged = Path(directory) / 'data.bin'
                detector = library.load(cache=str(staged), **options)
                catalog = bank_catalog(detector)
                if not staged.is_file() or staged.stat().st_size == 0:
                    raise OSError('下载完成，但无法保存指纹库')
                os.replace(staged, cache)
        return jsonify(**catalog)
    except Exception as error:
        detail = _redacted_upstream_text(str(error), '')[:500]
        raise RuntimeError(f'Dubias 指纹库更新失败，原有指纹库未替换：{detail}') from error


@dubias_blueprint.post('/analyze')
def analyze():
    data = payload()
    values = data.get('outputs')
    if not isinstance(values, list) or not 1 <= len(values) <= 3:
        raise ValueError('请提供一至三份回答')
    outputs = [output(value) for value in values]
    strict = boolean(data, 'strict')
    detector = load_detector()
    try:
        result = detector.analyze(outputs, strict=strict)
    except Exception as error:
        # Do not echo arbitrary SDK exception text containing submitted replies.
        raise RuntimeError('Dubias 评分失败，请检查回答和指纹库是否有效') from error
    return jsonify(analysis=result, bank_built_at=detector.built_at)


@dubias_blueprint.post('/probe')
def probe():
    data = payload()
    challenge = output({'text': data.get('prompt'), 'expected_count': data.get('expected_count')})
    if not challenge['text'].strip():
        raise ValueError('挑战提示词不能为空')
    config = {}
    for name in ('base_url', 'api_key', 'model'):
        value = data.get(name)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f'{name} 不能为空')
        config[name] = value.strip()
    config.update(api=data.get('api', 'responses'), effort=data.get('effort', ''),
                  stream=boolean(data, 'stream'), strict=False)
    if config['api'] not in ('responses', 'chat_completions', 'messages', 'gemini'):
        raise ValueError('不支持的 API 协议')
    if not isinstance(config['effort'], str):
        raise ValueError('推理强度必须是字符串')
    timeout = data.get('timeout', 120)
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 1 <= timeout <= 600:
        raise ValueError('超时必须为 1–600 秒')
    config['timeout'] = timeout
    library = sdk()
    challenge = {'id': 'dubias-probe', 'prompt': challenge['text'], 'expected_count': challenge['expected_count']}
    try:
        # Validate before issuing any network request.
        library.build_request(config, challenge['prompt'])
        sample = library.request_sample(config, challenge)
    except library.LmfpdError as error:
        return jsonify(error=_redacted_upstream_text(str(error), config['api_key'])[:800]), 400
    except Exception:
        return jsonify(error='Dubias 请求失败，请检查接口连接'), 502
    if sample.get('error'):
        return jsonify(error=_redacted_upstream_text(sample['error'], config['api_key'])[:1000]), 502
    accepted = sample['state'] in ('complete', 'truncated')
    return jsonify(accepted=accepted, text=sample['text'], parsed_numbers=sample['count'],
                   minimum_numbers=max(80, math.ceil(challenge['expected_count'] * .55)),
                   state=sample['state'])


@dubias_blueprint.post('/codex/probe')
def codex_probe():
    data = payload()
    challenge = output({'text': data.get('prompt'), 'expected_count': data.get('expected_count')})
    if not challenge['text'].strip():
        raise ValueError('挑战提示词不能为空')
    path = data.get('codex_path', '')
    if not isinstance(path, str):
        raise ValueError('Codex 路径必须是字符串')
    timeout = data.get('timeout', 120)
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 1 <= timeout <= 600:
        raise ValueError('超时必须为 1–600 秒')
    library = sdk()
    try:
        completion = request_dubias_codex_completion(
            path.strip(), data.get('model'), data.get('reasoning_effort', ''),
            challenge['text'], timeout=timeout,
        )
    except (CodexUnavailableError, CodexAuthenticationError) as error:
        return jsonify(error=str(error)), 503
    except CodexExecutionError as error:
        return jsonify(error=str(error)), 502
    return sampled_completion(library, completion, challenge['expected_count'])


def sampled_completion(library, completion, expected):
    numbers = library.parse_numbers(completion['text'])
    minimum = max(80, math.ceil(expected * .55))
    # Match Dubias CLI relaxed mode: wait for a completed turn, then cap only
    # the scoring text. Never accept an interrupted/tool-assisted partial reply.
    capped = len(numbers) >= expected
    count = expected if capped else len(numbers)
    text = ', '.join(map(str, numbers[:expected])) if capped else completion['text']
    state = 'failed' if count < minimum else ('truncated' if len(numbers) > expected else 'complete')
    return jsonify(accepted=count >= minimum, text=text, parsed_numbers=count,
                   minimum_numbers=minimum, state=state,
                   transport_session_id=completion.get('transport_session_id'))


@dubias_blueprint.post('/dsh/probe')
def dsh_probe():
    data = payload()
    challenge = output({'text': data.get('prompt'), 'expected_count': data.get('expected_count')})
    if not challenge['text'].strip():
        raise ValueError('挑战提示词不能为空')
    path = data.get('dsh_path', '')
    if not isinstance(path, str):
        raise ValueError('DeepSeek Harness 路径必须是字符串')
    timeout = data.get('timeout', 600)
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 1 <= timeout <= 600:
        raise ValueError('超时必须为 1–600 秒')
    library = sdk()
    try:
        completion = request_dubias_dsh_completion(path.strip(), challenge['text'], timeout=timeout)
    except DshUnavailableError as error:
        return jsonify(error=str(error)), 503
    except DshExecutionError as error:
        return jsonify(error=str(error)), 502
    return sampled_completion(library, completion, challenge['expected_count'])
