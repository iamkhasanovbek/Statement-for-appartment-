"""Точка входа для Vercel. Vercel находит переменную app (Flask) и отдаёт ей все запросы.
Сама логика — в api/index.py; здесь она подключается как обычное WSGI-приложение."""
import importlib.util, io, os
from email.message import Message
from http import HTTPStatus
from flask import Flask

_spec = importlib.util.spec_from_file_location('core', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'api', 'index.py'))
core = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(core)


class _Handler(core.H):
    """Тот же обработчик, что на Render, но без сокета: запрос берётся из WSGI-окружения."""
    def __init__(self, environ):
        self.command = environ.get('REQUEST_METHOD', 'GET').upper()
        qs = environ.get('QUERY_STRING', '')
        self.path = (environ.get('PATH_INFO') or '/') + ('?' + qs if qs else '')
        h = Message()
        for k, v in environ.items():
            if k.startswith('HTTP_'): h[k[5:].replace('_', '-').title()] = v
        if environ.get('CONTENT_TYPE'): h['Content-Type'] = environ['CONTENT_TYPE']
        if environ.get('CONTENT_LENGTH'): h['Content-Length'] = environ['CONTENT_LENGTH']
        self.headers = h
        self.rfile = environ['wsgi.input']
        self.wfile = io.BytesIO()
        self.client_address = (environ.get('REMOTE_ADDR', ''), 0)
        self.close_connection = True
        self._status, self._out = 500, []

    def send_response(self, code, message=None): self._status = code
    def send_header(self, k, v): self._out.append((k, str(v)))
    def end_headers(self): pass


def core_wsgi(environ, start_response):
    h = _Handler(environ)
    h.route(h.command)
    try: phrase = HTTPStatus(h._status).phrase
    except ValueError: phrase = ''
    start_response('%d %s' % (h._status, phrase), h._out)
    return [h.wfile.getvalue()]


app = Flask(__name__)
app.wsgi_app = core_wsgi
