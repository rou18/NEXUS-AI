"""Local-only JSON chat for blog research, writing and verification.

Reuses the dedicated cloud-disabled Ollama transport in nexus.local and refuses
any model that is not a downloaded GGUF with completion capability.
"""
import json
import time

from .local import CODER, MODEL, allowed_models, endpoint_for, request
from .state import Blocked

ALLOWED = (MODEL, CODER)
MAX_INPUT_BYTES = 32_000


def local_models():
    """Installed local GGUF models; the static pair stays valid offline."""
    return set(ALLOWED) | set(allowed_models())


def _location(model):
    info = endpoint_for(model)
    if not info:
        return {'endpoint': 'unknown', 'node': None}
    return {'endpoint': info['endpoint'], 'node': info.get('node')}


def chat_json(store, *, task_id, model, system, user, schema, max_tokens=1600,
              temperature=0.0, role='blog', num_ctx=16384, cache=False, capture=None):
    """One bounded local completion that must return schema-shaped JSON."""
    store.check_stop()
    if type(cache) is not bool:
        raise Blocked('캐시 사용 여부는 bool이어야 합니다')
    if model not in local_models():
        raise Blocked(f'허용되지 않은 로컬 모델입니다: {model}')
    if type(max_tokens) is not int or not 128 <= max_tokens <= 4096:
        raise Blocked('로컬 출력 상한은 128~4096 토큰')
    if not isinstance(system, str) or not isinstance(user, str) or not user.strip():
        raise Blocked('로컬 요청 내용이 비어 있습니다')
    message = user.encode('utf-8')
    if len(message) > MAX_INPUT_BYTES:
        raise Blocked(f'로컬 {role} 입력 한도 {MAX_INPUT_BYTES}바이트 초과: 자료를 줄이세요')
    cache_store, key = None, None
    if cache:
        from .local_cache import Cache, cache_key
        cache_store = Cache(store.root)
        key = cache_key(model=model, system=system, user=user, schema=schema,
                        max_tokens=max_tokens, temperature=temperature,
                        num_ctx=num_ctx)
        hit = cache_store.get(key)
        if hit is not None:
            store.event(task_id, 'local_cache_hit', {
                'role': role, 'model': model, 'key': key[:16]})
            return hit
    meta = request('/api/show', {'model': model}, store)
    if (meta.get('remote_model') or meta.get('remote_host')
            or not isinstance(meta.get('details'), dict)
            or meta['details'].get('format') != 'gguf'
            or 'completion' not in (meta.get('capabilities') or [])):
        raise Blocked('다운로드된 로컬 GGUF 모델이 아님: 클라우드 전송 차단')
    payload = {
        'model': model,
        'messages': [{'role': 'system', 'content': system},
                     {'role': 'user', 'content': user}],
        'format': schema, 'stream': False, 'think': False, 'keep_alive': '5m',
        'options': {'temperature': temperature, 'top_p': 0.9, 'top_k': 40, 'min_p': 0,
                    'seed': 42, 'num_ctx': num_ctx, 'num_predict': max_tokens,
                    # Local 8B JSON generations can loop on long Korean prompts;
                    # a modest repetition penalty keeps them bounded.
                    'repeat_penalty': 1.12, 'repeat_last_n': 256},
    }
    if model == CODER:
        payload.pop('think')
    store.event(task_id, 'local_start', {
        'role': role, 'model': model, **_location(model),
        'max_output_tokens': max_tokens, 'input_bytes': len(message),
        'context_tokens': num_ctx})
    start = time.monotonic()
    if capture is not None and role == 'engineer':
        capture['payload'] = payload
    body = request('/api/chat', payload, store)
    if capture is not None and role == 'engineer':
        capture['response'] = (body.get('message') or {}).get('content')
    store.event(task_id, 'local_result', {
        'role': role, 'model': model,
        'elapsed_ms': round((time.monotonic() - start) * 1000),
        'prompt_tokens': body.get('prompt_eval_count'),
        'output_tokens': body.get('eval_count'),
        'done_reason': body.get('done_reason')})
    if body.get('done_reason') == 'length':
        raise Blocked(f'로컬 {role} 응답이 {max_tokens} 토큰에서 잘렸습니다')
    try:
        if body.get('done') is not True or body.get('done_reason') != 'stop':
            raise ValueError('truncated')
        result = json.loads(body['message']['content'])
    except (KeyError, TypeError, ValueError) as exc:
        raise Blocked(f'로컬 {role} JSON 응답 검증 실패') from exc
    if not isinstance(result, dict):
        raise Blocked(f'로컬 {role} 응답이 JSON 객체가 아닙니다')
    if cache_store is not None and result:
        try:
            cache_store.put(key, result, model=model)
            store.event(task_id, 'local_cache_store', {
                'role': role, 'model': model, 'key': key[:16]})
        except Blocked:
            pass
    return result


def chat_text(store, *, task_id, model, system, user, max_tokens=3200,
              temperature=0.0, role='engineer', num_ctx=16384, seed=42, capture=None):
    """One bounded local completion returned as plain text (source code).

    Structured JSON output is used for analysis and review; long source files
    are requested as plain text because a JSON string field can be cut short
    by the local model's structured-output path.
    """
    store.check_stop()
    if model not in local_models():
        raise Blocked(f'허용되지 않은 로컬 모델입니다: {model}')
    if type(max_tokens) is not int or not 128 <= max_tokens <= 4096:
        raise Blocked('로컬 출력 상한은 128~4096 토큰')
    if not isinstance(system, str) or not isinstance(user, str) or not user.strip():
        raise Blocked('로컬 요청 내용이 비어 있습니다')
    message = user.encode('utf-8')
    if len(message) > MAX_INPUT_BYTES:
        raise Blocked(f'로컬 {role} 입력 한도 {MAX_INPUT_BYTES}바이트 초과: 자료를 줄이세요')
    meta = request('/api/show', {'model': model}, store)
    if (meta.get('remote_model') or meta.get('remote_host')
            or not isinstance(meta.get('details'), dict)
            or meta['details'].get('format') != 'gguf'
            or 'completion' not in (meta.get('capabilities') or [])):
        raise Blocked('다운로드된 로컬 GGUF 모델이 아님: 클라우드 전송 차단')
    payload = {
        'model': model,
        'messages': [{'role': 'system', 'content': system},
                     {'role': 'user', 'content': user}],
        'stream': False, 'think': False, 'keep_alive': '5m',
        'options': {'temperature': temperature, 'top_p': 0.9, 'top_k': 40,
                    'min_p': 0, 'seed': seed, 'num_ctx': num_ctx,
                    'num_predict': max_tokens, 'repeat_penalty': 1.12,
                    'repeat_last_n': 256},
    }
    if model == CODER:
        payload.pop('think')
    store.event(task_id, 'local_start', {
        'role': role, 'model': model, **_location(model),
        'max_output_tokens': max_tokens, 'input_bytes': len(message),
        'context_tokens': num_ctx, 'mode': 'text'})
    start = time.monotonic()
    if capture is not None and role == 'engineer':
        capture['payload'] = payload
    body = request('/api/chat', payload, store)
    if capture is not None and role == 'engineer':
        capture['response'] = (body.get('message') or {}).get('content')
    store.event(task_id, 'local_result', {
        'role': role, 'model': model,
        'elapsed_ms': round((time.monotonic() - start) * 1000),
        'prompt_tokens': body.get('prompt_eval_count'),
        'output_tokens': body.get('eval_count'),
        'done_reason': body.get('done_reason')})
    if body.get('done_reason') == 'length':
        raise Blocked(f'로컬 {role} 응답이 {max_tokens} 토큰에서 잘렸습니다')
    content = body.get('message', {}).get('content')
    if not isinstance(content, str) or not content.strip():
        raise Blocked(f'로컬 {role} 텍스트 응답이 비어 있습니다')
    return content
