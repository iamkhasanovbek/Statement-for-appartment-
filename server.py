"""Запуск на Render или на своём компьютере: python server.py
Весь код сервера — в api/index.py (тот же файл работает функцией на Vercel)."""
import importlib.util, os
from http.server import ThreadingHTTPServer

spec = importlib.util.spec_from_file_location('core', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'api', 'index.py'))
core = importlib.util.module_from_spec(spec); spec.loader.exec_module(core)

if __name__ == '__main__':
    print('Открой http://localhost:%d' % core.PORT, '(регистрация открыта)' if core.ALLOW_SIGNUP else '(регистрация закрыта)')
    ThreadingHTTPServer((core.HOST, core.PORT), core.H).serve_forever()
