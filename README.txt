Мои квартиры — учёт для гостиниц и посуточной аренды

Файлы:
  index.html      — приложение (экран входа и все вкладки)
  api/index.py    — сервер: регистрация, вход, данные в Turso (на Vercel это функция /api)
  server.py       — запуск того же сервера на Render или на своём компьютере
  vercel.json, .vercelignore — настройки для Vercel

База данных: Turso. Нужны переменные окружения:
  TURSO_DATABASE_URL, TURSO_AUTH_TOKEN
  ALLOW_SIGNUP=false — закрыть регистрацию новых пользователей (по умолчанию открыта)

=== Vercel ===
1. vercel.com → Add New → Project → Import репозитория из GitHub.
2. Framework Preset: Other. Build Command и Output Directory оставить пустыми.
3. Environment Variables: TURSO_DATABASE_URL, TURSO_AUTH_TOKEN (те же, что на Render).
4. Deploy. Сайт откроется на адресе вида имя.vercel.app.
5. Свой домен: Project → Settings → Domains → Add → ввести домен →
   добавить у регистратора DNS-записи, которые покажет Vercel.

=== Render (если ещё используется) ===
Start Command: python server.py

=== Локально ===
Файл .env рядом с server.py с TURSO_DATABASE_URL и TURSO_AUTH_TOKEN,
затем python server.py и открыть http://localhost:8765
