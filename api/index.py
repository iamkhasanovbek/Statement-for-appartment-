"""Ядро сервера «Мои квартиры». На Vercel этот файл — функция /api (класс handler), на Render его запускает server.py.
Сервер: регистрация и вход по email и паролю, данные каждого пользователя в Turso.
Токен Turso читается из окружения/.env и в браузер не попадает. Только стандартная библиотека Python.

Переменные окружения:
  TURSO_DATABASE_URL, TURSO_AUTH_TOKEN — база Turso (обязательно)
  ALLOW_SIGNUP=false — закрыть регистрацию новых пользователей (по умолчанию открыта)
  PORT, HOST — задаёт хостинг
Первый зарегистрированный пользователь получает все данные, которые были в базе до регистрации (таблица docs).
"""
import hashlib, hmac, json, os, re, secrets, sys, threading, time, uuid, urllib.request, urllib.error
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # корень проекта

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
HOST = ENV.get('HOST') or ('0.0.0.0' if os.environ.get('PORT') else '127.0.0.1')
ALLOW_SIGNUP = (ENV.get('ALLOW_SIGNUP') or 'true').lower() != 'false'
SESSION_DAYS = 30
COLLECTIONS = {'settings', 'bookings', 'expenses', 'rates', 'transfers', 'feepay', 'owner', 'loans', 'loanpay'}
MAX_BODY = 256 * 1024

ENV_ERROR = '' if (URL and TOKEN) else 'На сервере не заданы TURSO_DATABASE_URL и TURSO_AUTH_TOKEN. Добавьте их в Environment Variables (Vercel: Settings → Environment Variables) и сделайте Redeploy.'

# ---------- Turso (HTTP API) ----------
def arg(v):
    if v is None: return {'type': 'null'}
    if isinstance(v, bool): v = int(v)
    if isinstance(v, int): return {'type': 'integer', 'value': str(v)}
    return {'type': 'text', 'value': str(v)}

def turso(stmts):
    """stmts: список (sql, [args]). Возвращает список результатов; строки — списки значений."""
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
        rs = x['response']['result']
        res.append([[c.get('value') for c in row] for row in rs.get('rows', [])])
    return res

def q(sql, *args):
    return turso([(sql, list(args))])[0]

_ready = False
def ensure_db():
    """Создаёт таблицы один раз на запуск. Ошибку не прячет — её увидит пользователь."""
    global _ready
    if _ready: return
    if ENV_ERROR: raise BadRequest(500, ENV_ERROR)
    try:
        turso([
            ('CREATE TABLE IF NOT EXISTS docs (col TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (col, id))', []),
            ('CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, pass TEXT NOT NULL, created INTEGER NOT NULL)', []),
            ('CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, user_id TEXT NOT NULL, expires INTEGER NOT NULL)', []),
            ('CREATE TABLE IF NOT EXISTS user_docs (user_id TEXT NOT NULL, col TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, updated INTEGER NOT NULL, PRIMARY KEY (user_id, col, id))', []),
        ])
    except Exception as e:
        raise BadRequest(500, 'Нет связи с базой Turso: %s. Проверьте TURSO_DATABASE_URL и TURSO_AUTH_TOKEN.' % str(e)[:200])
    _ready = True

# ---------- пароли, сессии, лимиты ----------
def hash_pass(pw):
    salt = secrets.token_bytes(16)
    k = hashlib.scrypt(pw.encode(), salt=salt, n=16384, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=64)
    return 's1$' + salt.hex() + '$' + k.hex()

def check_pass(pw, stored):
    try:
        v, salt, h = stored.split('$')
        if v != 's1': return False
        k = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=64)
        return hmac.compare_digest(k.hex(), h)
    except Exception:
        return False

sha = lambda s: hashlib.sha256(s.encode()).hexdigest()

def new_session(user_id):
    token = secrets.token_urlsafe(32)
    q('INSERT INTO sessions (token, user_id, expires) VALUES (?, ?, ?)', sha(token), user_id, int(time.time() * 1000) + SESSION_DAYS * 86400000)
    return token

_tries, _lock = {}, threading.Lock()
def limited(key):
    now = time.time()
    with _lock:
        t = [x for x in _tries.get(key, []) if now - x < 900]
        t.append(now); _tries[key] = t
        return len(t) > 10

EMAIL = re.compile(r'^[^\s@]+@[^\s@]+\.[^\s@]+$')
DOC_ID = re.compile(r'^[A-Za-z0-9_.:-]{1,80}$')
INDEX = os.path.join(ROOT, 'index.html')
STATIC = {}  # файлы для установки как приложение — пока отключены

class BadRequest(Exception):
    def __init__(self, code, msg): super().__init__(msg); self.code = code

# ---------- HTTP ----------
class H(BaseHTTPRequestHandler):
    server_version = 'Moi-kvartiry'
    def log_message(self, fmt, *a):
        if '/api/' in (self.path or '') and ' 200 ' not in (fmt % a): sys.stderr.write('%s\n' % (fmt % a))

    def send_json(self, obj, code=200, cookie=None):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(b)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if cookie is not None:
            token, age = cookie
            secure = self.headers.get('X-Forwarded-Proto') == 'https' or os.environ.get('RENDER')
            self.send_header('Set-Cookie', 'sid=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=%d%s' % (token, age, '; Secure' if secure else ''))
        self.end_headers()
        self.wfile.write(b)

    def body(self):
        n = int(self.headers.get('Content-Length') or 0)
        if n > MAX_BODY: raise BadRequest(413, 'Слишком большой запрос.')
        if not n: return {}
        try: return json.loads(self.rfile.read(n))
        except Exception: raise BadRequest(400, 'Неверные данные.')

    def ip(self):
        return (self.headers.get('X-Forwarded-For') or self.client_address[0]).split(',')[0].strip()

    def user(self):
        c = self.headers.get('Cookie') or ''
        m = re.search(r'(?:^|;\s*)sid=([^;]+)', c)
        if not m: return None
        rows = q('SELECT u.id, u.email, s.expires FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token = ?', sha(m.group(1)))
        if not rows or int(rows[0][2]) < time.time() * 1000: return None
        return {'id': rows[0][0], 'email': rows[0][1]}

    def do_GET(self): self.route('GET')
    def do_POST(self): self.route('POST')
    def do_PUT(self): self.route('PUT')
    def do_DELETE(self): self.route('DELETE')
    def do_HEAD(self): self.route('HEAD')

    def route(self, m):
        path, _, qs = self.path.partition('?')
        if path.rstrip('/') == '/api':  # один адрес /api?p=/login — так работает и на Vercel без перенаправлений
            from urllib.parse import parse_qs
            sub = (parse_qs(qs).get('p') or [''])[0]
            if sub.startswith('/'): path = '/api' + sub
        try:
            if path.startswith('/api/'):
                if m in ('POST', 'PUT') and 'application/json' not in (self.headers.get('Content-Type') or ''):
                    return self.send_json({'error': 'Нужен JSON.'}, 415)
                return self.api(m, path)
            if m not in ('GET', 'HEAD'): return self.send_json({'error': 'Метод не поддерживается.'}, 405)
            if path in STATIC:
                fname, ctype = STATIC[path]
                data = open(os.path.join(ROOT, fname), 'rb').read()
                self.send_response(200)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Cache-Control', 'no-cache' if fname == 'sw.js' else 'public, max-age=86400')
                self.end_headers()
                if m == 'GET': self.wfile.write(data)
                return
            if path != '/' and path != '/index.html':
                return self.send_json({'error': 'Не найдено.'}, 404)
            data = open(INDEX, 'rb').read()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('X-Frame-Options', 'DENY')
            self.end_headers()
            if m == 'GET': self.wfile.write(data)
        except BadRequest as e:
            self.send_json({'error': str(e)}, e.code)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as e:
            sys.stderr.write('Ошибка: %r\n' % e)
            self.send_json({'error': 'Ошибка сервера. Попробуйте ещё раз.'}, 500)

    def api(self, m, p):
        now = int(time.time() * 1000)
        if p == '/api/health':
            info = {'env': not ENV_ERROR, 'db': False}
            try: ensure_db(); info['db'] = True
            except BadRequest as e: info['error'] = str(e)
            return self.send_json(info, 200 if info['db'] else 500)
        ensure_db()
        if p == '/api/register' and m == 'POST':
            if not ALLOW_SIGNUP: return self.send_json({'error': 'Регистрация закрыта. Обратитесь к владельцу.'}, 403)
            if limited('r:' + self.ip()): return self.send_json({'error': 'Слишком много попыток. Подождите 15 минут.'}, 429)
            b = self.body(); email = str(b.get('email') or '').strip().lower(); pw = str(b.get('password') or '')
            if not EMAIL.match(email) or len(email) > 200: return self.send_json({'error': 'Введите корректный email.'}, 400)
            if not 8 <= len(pw) <= 200: return self.send_json({'error': 'Пароль — не короче 8 символов.'}, 400)
            if q('SELECT id FROM users WHERE email = ?', email): return self.send_json({'error': 'Такой email уже зарегистрирован. Войдите.'}, 409)
            first = not q('SELECT id FROM users LIMIT 1')
            uid = str(uuid.uuid4())
            q('INSERT INTO users (id, email, pass, created) VALUES (?, ?, ?, ?)', uid, email, hash_pass(pw), now)
            if first:  # данные, внесённые до появления регистрации, переходят первому пользователю
                q('INSERT OR IGNORE INTO user_docs (user_id, col, id, data, updated) SELECT ?, col, id, data, ? FROM docs', uid, now)
            return self.send_json({'email': email}, cookie=(new_session(uid), SESSION_DAYS * 86400))
        if p == '/api/login' and m == 'POST':
            b = self.body(); email = str(b.get('email') or '').strip().lower(); pw = str(b.get('password') or '')
            if limited('l:' + self.ip()) or limited('e:' + email): return self.send_json({'error': 'Слишком много попыток. Подождите 15 минут.'}, 429)
            rows = q('SELECT id, pass FROM users WHERE email = ?', email)
            if not rows or not check_pass(pw, rows[0][1]): return self.send_json({'error': 'Неверный email или пароль.'}, 401)
            return self.send_json({'email': email}, cookie=(new_session(rows[0][0]), SESSION_DAYS * 86400))
        if p == '/api/logout' and m == 'POST':
            mm = re.search(r'(?:^|;\s*)sid=([^;]+)', self.headers.get('Cookie') or '')
            if mm: q('DELETE FROM sessions WHERE token = ?', sha(mm.group(1)))
            return self.send_json({'ok': True}, cookie=('', 0))

        u = self.user()
        if not u: return self.send_json({'error': 'Нужно войти.'}, 401)

        if p == '/api/me' and m == 'GET': return self.send_json({'email': u['email'], 'signup': ALLOW_SIGNUP})
        if p == '/api/password' and m == 'POST':
            b = self.body(); rows = q('SELECT pass FROM users WHERE id = ?', u['id'])
            if not check_pass(str(b.get('old') or ''), rows[0][0]): return self.send_json({'error': 'Текущий пароль неверный.'}, 400)
            if len(str(b.get('password') or '')) < 8: return self.send_json({'error': 'Новый пароль — не короче 8 символов.'}, 400)
            q('UPDATE users SET pass = ? WHERE id = ?', hash_pass(str(b['password'])), u['id'])
            return self.send_json({'ok': True})
        if p == '/api/data' and m == 'GET':
            out = {c: [] for c in COLLECTIONS}
            for col, did, data in q('SELECT col, id, data FROM user_docs WHERE user_id = ?', u['id']):
                if col in out:
                    try: out[col].append({'id': did, 'data': json.loads(data)})
                    except Exception: pass
            return self.send_json(out)
        mm = re.match(r'^/api/doc/([a-z]+)/([^/]+)$', p)
        if mm:
            col, did = mm.group(1), urllib.request.unquote(mm.group(2))
            if col not in COLLECTIONS or not DOC_ID.match(did): return self.send_json({'error': 'Неверный путь.'}, 400)
            if m == 'PUT':
                b = self.body()
                if not isinstance(b.get('data'), dict): return self.send_json({'error': 'Нет данных.'}, 400)
                if int(q('SELECT COUNT(*) FROM user_docs WHERE user_id = ?', u['id'])[0][0]) > 50000:
                    return self.send_json({'error': 'Слишком много записей.'}, 413)
                q('INSERT INTO user_docs (user_id, col, id, data, updated) VALUES (?, ?, ?, ?, ?) '
                  'ON CONFLICT(user_id, col, id) DO UPDATE SET data = excluded.data, updated = excluded.updated',
                  u['id'], col, did, json.dumps(b['data'], ensure_ascii=False), now)
                return self.send_json({'ok': True})
            if m == 'DELETE':
                q('DELETE FROM user_docs WHERE user_id = ? AND col = ? AND id = ?', u['id'], col, did)
                return self.send_json({'ok': True})
        return self.send_json({'error': 'Не найдено.'}, 404)

handler = H  # имя, которое ищет Vercel

if __name__ == '__main__':
    print('Открой http://localhost:%d' % PORT, '(регистрация открыта)' if ALLOW_SIGNUP else '(регистрация закрыта)')
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
