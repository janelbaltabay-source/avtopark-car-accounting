"""Internet demo for Avtopark; the original offline app.py stays unchanged."""
import csv
import io
import math
import os
import re
import secrets
import threading
import time
from collections import deque
from datetime import datetime

from flask import abort, request, session
from werkzeug.security import generate_password_hash
import app as local

app = local.app
# Fail closed rather than exposing the original local demo passwords.
admin_password = os.environ.get("AVTOPARK_ADMIN_PASSWORD", "")
operator_password = os.environ.get("AVTOPARK_OPERATOR_PASSWORD", "")
if (len(admin_password) < 16 or len(operator_password) < 16
        or admin_password == operator_password):
    raise RuntimeError("Configure distinct, random demo passwords (16+ characters).")
with local.connect() as db:
    for name, password in (("admin", admin_password), ("operator", operator_password)):
        db.execute("UPDATE users SET password_hash=? WHERE login=?",
                   (generate_password_hash(password), name))
    db.execute("UPDATE cars SET driver='Демо-сотрудник ' || id")

app.config.update(SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE="Lax", MAX_CONTENT_LENGTH=32768)

def token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(32)
    return session["_csrf"]

app.jinja_env.globals["csrf_token"] = token
app.add_url_rule("/logout", "logout_post", local.logout, methods=["POST"])
local.TEMPLATES["base.html"] = local.TEMPLATES["base.html"].replace(
    '<a href="/logout" title="Выйти">{{ icon(\'logout\', 18) }}</a>',
    '<form method="post" action="/logout"><button type="submit" title="Выйти">{{ icon(\'logout\', 18) }}</button></form>'
).replace("Автопарк» · 2026", "Автопарк» · демонстрационные данные · 2026")
local.TEMPLATES["login.html"] = local.TEMPLATES["login.html"].replace(
    "Введите логин и пароль, чтобы продолжить",
    "Учебная онлайн-демонстрация. Используйте полученные тестовые реквизиты. "
    "Не вводите реальные данные: записи могут сбрасываться при перезапуске."
)
for key, template in local.TEMPLATES.items():
    local.TEMPLATES[key] = re.sub(r'<form\b[^>]*\bmethod="post"[^>]*>',
        lambda m: m.group(0) + '<input type="hidden" name="_csrf" value="{{ csrf_token() }}">',
        template)

# A bounded, global login throttle for this small single-worker demo.
login_attempts = deque()
lock = threading.Lock()

@app.before_request
def protect_demo():
    if request.path == "/logout" and request.method != "POST":
        abort(405)
    if request.method == "POST":
        provided = request.form.get("_csrf", "")
        expected = session.get("_csrf", "")
        if not expected or not secrets.compare_digest(expected, provided):
            abort(400, "Invalid form token. Reload the page and try again.")
        if request.path == "/login":
            now = time.monotonic()
            with lock:
                while login_attempts and now - login_attempts[0] > 60:
                    login_attempts.popleft()
                if len(login_attempts) >= 30:
                    abort(429)
                login_attempts.append(now)
        if any(len(v) > 500 for k, v in request.form.items() if k != "_csrf"):
            abort(400, "Input is too long.")
        for field in ("insurance", "inspection"):
            value = request.form.get(field)
            if value:
                try:
                    datetime.strptime(value, "%Y-%m-%d")
                except ValueError:
                    abort(400, "Invalid date.")
        if request.form.get("cost"):
            try:
                value = float(request.form["cost"])
                if not math.isfinite(value) or value > 1e10:
                    raise ValueError
            except ValueError:
                abort(400, "Invalid cost.")

@app.get("/healthz")
def health():
    return "ok", 200

@app.after_request
def demo_headers(response):
    # Protect spreadsheet exports from formula injection.
    if response.mimetype == "text/csv":
        rows = csv.reader(io.StringIO(response.get_data(as_text=True).lstrip("\ufeff")),
                          delimiter=";")
        out = io.StringIO()
        writer = csv.writer(out, delimiter=";")
        for row in rows:
            writer.writerow(["'" + value if value.lstrip().startswith(("=", "+", "-", "@"))
                             or value.startswith(("\t", "\r", "\n")) else value
                             for value in row])
        response.set_data("\ufeff" + out.getvalue())
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response
