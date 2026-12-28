"""Stdlib client of the qb model gateway (C4G) over its unix socket: one POST /v1/model/turn,
read to `stop` or `error`, with the usage, the route's model and whether the model thought."""
import http.client
import json
import os
import socket
import time

SOCKET = os.environ.get('QB_GATEWAY_SOCKET', f"/run/user/{os.getuid()}/qb-gateway/gateway.sock")


class _Unix(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__('localhost', timeout=timeout)
        self.path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.path)
        self.sock = sock


def turn(route, system, messages, max_tokens, request_id, effort=None, session_key=None, timeout=600,
         sock=SOCKET):
    """One turn at the gateway `sock`. `messages` is a list of (role, text). Returns a dict with text, stop, usage,
    model, thinking_blocks, seconds, error (None or a short string)."""
    body = {'route': route, 'system': system, 'max_tokens': max_tokens, 'request_id': request_id,
            'messages': [{'role': r, 'content': [{'type': 'text', 'text': t}]} for r, t in messages]}
    if effort:
        body['effort'] = effort
    if session_key:
        body['session_key'] = session_key
    out = {'text': '', 'stop': None, 'usage': None, 'model': None, 'thinking_blocks': 0,
           'thinking_chars': 0, 'seconds': None, 'error': None}
    start = time.monotonic()
    conn = _Unix(sock, timeout)
    try:
        payload = json.dumps(body, ensure_ascii=False).encode()
        conn.request('POST', '/v1/model/turn', payload,
                     {'Content-Type': 'application/json', 'Content-Length': str(len(payload))})
        resp = conn.getresponse()
        if resp.status != 200:
            out['error'] = f'http {resp.status}: {resp.read()[:300]!r}'
            return out
        parts = []
        for line in resp:
            if not line.strip():
                continue
            ev = json.loads(line)
            kind = ev.get('type')
            if kind == 'text_delta':
                parts.append(ev.get('text') or '')
            elif kind == 'usage':
                out['usage'] = ev.get('usage')
            elif kind == 'route':
                out['model'] = (ev.get('route') or {}).get('model')
            elif kind == 'thinking':
                out['thinking_blocks'] += 1
                th = ev.get('thinking') or {}
                out['thinking_chars'] += len(th.get('opaque') or '')
            elif kind == 'stop':
                out['stop'] = ev.get('reason') or 'end'
                break
            elif kind == 'error':
                out['error'] = json.dumps(ev.get('error'))[:300]
                break
        else:
            out['error'] = 'stream cut'
        out['text'] = ''.join(parts)
    except (OSError, http.client.HTTPException, ValueError) as e:
        out['error'] = f'transport: {type(e).__name__}: {e}'
    finally:
        conn.close()
        out['seconds'] = round(time.monotonic() - start, 1)
    return out
