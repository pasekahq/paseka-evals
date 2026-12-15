"""Stdlib client of the qb gateway (C4G, unix socket). Messages: list of {'role', 'content': [blocks]}."""
import http.client, json, os, socket, time
SOCKET = os.environ.get('QB_GATEWAY_SOCKET', f"/run/user/{os.getuid()}/qb-gateway/gateway.sock")
class _Unix(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__('localhost', timeout=timeout); self.path = path
    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.settimeout(self.timeout); s.connect(self.path); self.sock = s
def turn(route, system, messages, max_tokens, request_id, effort=None, timeout=600):
    body = {'route': route, 'system': system, 'max_tokens': max_tokens, 'request_id': request_id, 'messages': messages}
    if effort: body['effort'] = effort
    out = {'text': '', 'stop': None, 'usage': None, 'model': None, 'seconds': None, 'error': None}
    start = time.monotonic(); conn = _Unix(SOCKET, timeout)
    try:
        payload = json.dumps(body, ensure_ascii=False).encode()
        conn.request('POST', '/v1/model/turn', payload, {'Content-Type': 'application/json', 'Content-Length': str(len(payload))})
        resp = conn.getresponse()
        if resp.status != 200:
            out['error'] = f'http {resp.status}: {resp.read()[:300]!r}'; return out
        parts = []
        for line in resp:
            if not line.strip(): continue
            ev = json.loads(line); k = ev.get('type')
            if k == 'text_delta': parts.append(ev.get('text') or '')
            elif k == 'usage': out['usage'] = ev.get('usage')
            elif k == 'route': out['model'] = (ev.get('route') or {}).get('model')
            elif k == 'stop': out['stop'] = ev.get('reason') or 'end'; break
            elif k == 'error': out['error'] = json.dumps(ev.get('error'))[:300]; break
        else: out['error'] = 'stream cut'
        out['text'] = ''.join(parts)
    except (OSError, http.client.HTTPException, ValueError) as e:
        out['error'] = f'transport: {type(e).__name__}: {e}'
    finally:
        conn.close(); out['seconds'] = round(time.monotonic() - start, 1)
    return out
def text(t): return {'type': 'text', 'text': t}
def image_file(path):
    import base64
    b = open(path, 'rb').read()
    mt = 'image/png' if b.startswith(b'\x89PNG') else 'image/jpeg'
    return {'type': 'image', 'media_type': mt, 'base64': base64.b64encode(b).decode()}
