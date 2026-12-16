"""One recorded DeepSeek request to the project's configured provider."""
import atexit
import time
from contextlib import nullcontext
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values

from .agent_tools import parse_json_reply
from .artifacts import write_json

MODEL = 'ds/deepseek-flash'
XMCP_FLASH = 'huawei/deepseek-v4.1-flash-1017'
# An online experiment may gate the actual POST, after preparing the prompt.
request_window = ContextVar('request_window', default=None)

_HTTP_CLIENT = httpx.Client(
    limits=httpx.Limits(max_connections=64, max_keepalive_connections=16),
    timeout=httpx.Timeout(300.0, connect=15.0),
)
atexit.register(_HTTP_CLIENT.close)


@lru_cache(maxsize=8)
def _load_env_config(root_str: str) -> dict[str, str | None]:
    return dict(dotenv_values(Path(root_str) / '.env'))


def _resolve_endpoint_and_key(root, effective_model: str) -> tuple[str, str]:
    config = _load_env_config(str(Path(root).resolve()))
    xmcp = config.get('xmcp_base_url') and config.get('xmcp_api_key')
    if effective_model == XMCP_FLASH and not xmcp:
        raise ValueError('XMCP requires xmcp_base_url and xmcp_api_key')
    if '/' in effective_model and xmcp:
        base = config['xmcp_base_url'].rstrip('/')
        api_key = config['xmcp_api_key']
    else:
        base = (config.get('deepseek_base_url') or config.get('xmcp_base_url') or config['base_url']).rstrip('/')
        api_key = config.get('deepseek_api_key') or config.get('xmcp_api_key') or config['api_key']
    if not urlsplit(base).path:
        base += '/v1'
    return base + '/chat/completions', api_key


def _post_chat_completion(request: dict, out: Path, *, root, prefix: str = '', timeout=300) -> dict:
    """Send one recorded chat-completions request, saving request/body/http/response artifacts."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    endpoint, api_key = _resolve_endpoint_and_key(root, request['model'])
    def record():
        write_json(out / f'{prefix}request.json', request)

    window = request_window.get()
    if window is None:
        record()
        admission = nullcontext()
    else:
        timeout = httpx.Timeout(600.0, connect=15.0)
        admission = window(record)
    with admission:
        started = time.monotonic()
        response = _HTTP_CLIENT.post(
            endpoint,
            headers={'Authorization': 'Bearer ' + api_key},
            json=request,
            timeout=timeout,
        )
        (out / f'{prefix}response.body').write_bytes(response.content)
        write_json(out / f'{prefix}http.json', {'status': response.status_code, 'seconds': round(time.monotonic() - started, 3)})
        response.raise_for_status()
    raw = response.json()
    write_json(out / f'{prefix}response.json', raw)
    return raw


def chat_turn(messages, tools, out, *, root, model=None, turn_tag: str | None = 'turn',
              json_object: bool = False, reasoning_effort=None):
    """Execute one recorded multi-turn chat-completions request (with optional `tools` or JSON-object mode)."""
    request: dict = {
        'model': model or MODEL,
        'temperature': 0,
        'stream': False,
        'messages': messages,
    }
    if tools:
        request['tools'] = tools
    if json_object:
        request['response_format'] = {'type': 'json_object'}
    if reasoning_effort is not None:
        request['reasoning_effort'] = reasoning_effort
    return _post_chat_completion(request, Path(out), root=root, prefix=f'{turn_tag}_' if turn_tag else '')


def complete(system, prompt, out, *, root, reasoning_effort=None, thinking=None, model=None, timeout=300):
    out = Path(out)
    effective_model = model or MODEL
    request: dict = {
        'model': effective_model,
        'temperature': 0,
        'response_format': {'type': 'json_object'},
        'stream': False,
        'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': prompt}],
    }
    if thinking is not None:
        request['thinking'] = {'type': 'enabled' if thinking else 'disabled'}
    if reasoning_effort is not None:
        request['reasoning_effort'] = reasoning_effort
    raw = _post_chat_completion(request, out, root=root, prefix='', timeout=timeout)
    choice = raw['choices'][0]
    content = choice['message'].get('content')
    if content is None:
        content = ''
    (out / 'completion.txt').write_text(content)
    write_json(out / 'usage.json', {'requested_model': effective_model, 'response_model': raw.get('model', effective_model),
                                   'finish_reason': choice.get('finish_reason'), 'usage': raw.get('usage')})
    if choice.get('finish_reason') not in (None, 'stop'):
        raise ValueError(f"incomplete reply: finish_reason={choice['finish_reason']}")
    result = parse_json_reply(content)
    write_json(out / 'parsed.json', result)
    return result
