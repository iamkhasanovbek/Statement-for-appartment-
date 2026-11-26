"""Локальный сервер: отдаёт index.html и хранит данные в Turso (libSQL) через HTTP API.
Токен Turso читается из .env и в браузер не попадает. Только стандартная библиотека Python."""
import json, os, re, sys, uuid, urllib.request, urllib.error
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler

ROOT = os.path.dirname(os.path.abspath(__file__))

def load_env():
    env = dict(os.environ)
    p = os.path.join(ROOT, '.env')
    if os.path.exists(p):
        for line in open(p, encoding='utf-8-sig'):
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                k, v = line.split('=', 1)
                env.setdefault(k.strip(), v.strip().strip('"\''))
    return env

ENV = load_env()
URL = (ENV.get('TURSO_DATABASE_URL') or '').replace('libsql://', 'https://').rstrip('/')
TOKEN = ENV.get('TURSO_AUTH_TOKEN') or ''
PORT = int(ENV.get('PORT') or 8765)

if not URL or not TOKEN:
    sys.exit('Заполните TURSO_DATABASE_URL и TURSO_AUTH_TOKEN в файле .env (см. .env.example)')

def arg(v):
    return {'type': 'text', 'value': str(v)}

def turso(stmts):
    """stmts: список (sql, [args]). Возвращает список результатов execute."""
    reqs = [{'type': 'execute', 'stmt': {'sql': s, 'args': [arg(a) for a in a_]}} for s, a_ in stmts]
    reqs.append({'type': 'close'})
    r = urllib.request.Request(URL + '/v2/pipeline', data=json.dumps({'requests': reqs}).encode(),
                               headers={'Authorization': 'Bearer ' + TOKEN, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            out = json.load(resp)
    except urllib.error.HTTPError as e:
        raise RuntimeError('Turso HTTP %s: %s' % (e.code, e.read().decode('utf-8', 'replace')[:300]))
    res = []
    for x in out['results'][:-1]:
        if x['type'] == 'error':
            raise RuntimeError(x['error']['message'])
        res.append(x['response']['result'])
    return res

turso([('CREATE TABLE IF NOT EXISTS docs (col TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (col, id))', [])])

NAME = re.compile(r'^[A-Za-z0-9_\-.]{1,80}$')

class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=ROOT, **k)

    def send_json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(b)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(b)

    def api(self, method):
        parts = self.path.split('?')[0].split('/')[2:]  # после /api/
        try:
            if not all(NAME.match(p) for p in parts) or not parts:
                return self.send_json({'error': 'bad path'}, 400)
            body = {}
            n = int(self.headers.get('Content-Length') or 0)
            if n:
                body = json.loads(self.rfile.read(n))
            if method == 'GET' and len(parts) == 1:
                rows = turso([('SELECT id, data FROM docs WHERE col = ?', [parts[0]])])[0]['rows']
                return self.send_json([{'id': r[0]['value'], 'data': json.loads(r[1]['value'])} for r in rows])
            if method == 'POST' and len(parts) == 1:
                i = uuid.uuid4().hex[:20]
                turso([('INSERT INTO docs (col, id, data) VALUES (?, ?, ?)', [parts[0], i, json.dumps(body, ensure_ascii=False)])])
                return self.send_json({'id': i})
            if method == 'PUT' and len(parts) == 2:
                turso([('INSERT INTO docs (col, id, data) VALUES (?, ?, ?) ON CONFLICT(col, id) DO UPDATE SET data = excluded.data',
                        [parts[0], parts[1], json.dumps(body, ensure_ascii=False)])])
                return self.send_json({'ok': True})
            if method == 'DELETE' and len(parts) == 2:
                turso([('DELETE FROM docs WHERE col = ? AND id = ?', [parts[0], parts[1]])])
                return self.send_json({'ok': True})
            return self.send_json({'error': 'not found'}, 404)
        except Exception as e:
            return self.send_json({'error': str(e)}, 500)

    def do_GET(self):
        if self.path.startswith('/api/'): return self.api('GET')
        if self.path.split('?')[0] in ('/server.py', '/.env', '/.env.example'):
            return self.send_error(404)
        return super().do_GET()
    def do_POST(self): return self.api('POST')
    def do_PUT(self): return self.api('PUT')
    def do_DELETE(self): return self.api('DELETE')

if __name__ == '__main__':
    print('Открой http://localhost:%d' % PORT)
    ThreadingHTTPServer(('127.0.0.1', PORT), H).serve_forever()
