# -*- coding: utf-8 -*-
"""
Информационная система учета автомобилей организации «Автопарк».
Версия 2.0.
 
Технологии: Python 3.9+, Flask, SQLite.
Запуск:  python3 app.py   →   открыть в браузере http://127.0.0.1:5002
 
Демонстрационные учетные записи:
    admin / admin123        : администратор (полный доступ, удаление записей)
    operator / operator123  : оператор (просмотр, добавление и изменение)
"""
 
import csv
import io
import os
import secrets
import sqlite3
from datetime import date, datetime
from functools import wraps
from pathlib import Path
 
from flask import (Flask, Response, abort, flash, redirect, render_template,
                   request, session, url_for)
from jinja2 import DictLoader
from werkzeug.security import check_password_hash, generate_password_hash
 
app = Flask(__name__)
app.secret_key = os.environ.get("AVTOPARK_SECRET_KEY") or secrets.token_hex(32)
 
DB = Path(__file__).resolve().parent / "cars.db"
PORT = 5002                      # порт 5000 на macOS часто занят AirPlay
WARN_DAYS = 30                   # за сколько дней предупреждать об окончании срока
 
STATUSES = ["В эксплуатации", "На ремонте", "Не используется"]
SERVICE_TYPES = ["Техническое обслуживание", "Ремонт", "Замена шин",
                 "Диагностика", "Прочее"]
 
 
# ---------------------------------------------------------------------------
# Работа с базой данных
# ---------------------------------------------------------------------------
 
def connect():
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db
 
 
def init_db():
    """Создает таблицы (если их нет) и демонстрационные данные."""
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS cars (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                brand TEXT NOT NULL,
                model TEXT NOT NULL,
                number TEXT NOT NULL UNIQUE,
                year INTEGER NOT NULL,
                mileage INTEGER NOT NULL,
                status TEXT NOT NULL,
                driver TEXT,
                insurance TEXT,
                inspection TEXT
            )""")
        db.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY
            )""")
        db.execute("""
            CREATE TABLE IF NOT EXISTS service_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                car_id INTEGER NOT NULL
                    REFERENCES cars(id) ON DELETE CASCADE,
                service_date TEXT NOT NULL,
                service_type TEXT NOT NULL,
                description TEXT,
                mileage INTEGER,
                cost REAL NOT NULL DEFAULT 0
            )""")
        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                login TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                full_name TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('admin', 'operator'))
            )""")
 
        if not db.execute(
                "SELECT key FROM settings WHERE key='initialized'").fetchone():
            db.executemany("""
                INSERT INTO cars (brand, model, number, year, mileage, status,
                                  driver, insurance, inspection)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", [
                ("Toyota", "Camry", "123ABC02", 2022, 45000, "В эксплуатации",
                 "Иванов И.И.", "2027-05-15", "2027-03-10"),
                ("Hyundai", "Elantra", "456DEF02", 2021, 62000,
                 "В эксплуатации", "Петров П.П.", "2027-06-20", "2027-04-12"),
                ("Kia", "Seltos", "789ABC02", 2023, 28000, "На ремонте",
                 "Сидоров А.А.", "2027-08-10", "2027-07-15"),
            ])
            db.execute("INSERT INTO settings VALUES ('initialized')")
 
        if not db.execute("SELECT 1 FROM users").fetchone():
            db.executemany("""
                INSERT INTO users (login, password_hash, full_name, role)
                VALUES (?, ?, ?, ?)""", [
                ("admin", generate_password_hash("admin123"),
                 "Администратор системы", "admin"),
                ("operator", generate_password_hash("operator123"),
                 "Оператор автопарка", "operator"),
            ])
 
        if not db.execute(
                "SELECT key FROM settings WHERE key='services_demo'"
        ).fetchone():
            first = db.execute("SELECT id FROM cars ORDER BY id LIMIT 1").fetchone()
            if first:
                db.executemany("""
                    INSERT INTO service_records (car_id, service_date,
                        service_type, description, mileage, cost)
                    VALUES (?, ?, ?, ?, ?, ?)""", [
                    (first["id"], "2026-09-14", "Техническое обслуживание",
                     "Плановое ТО: замена масла и фильтров", 40000, 48000),
                    (first["id"], "2026-11-02", "Замена шин",
                     "Установка зимней резины", 44000, 15000),
                ])
            db.execute("INSERT INTO settings VALUES ('services_demo')")
 
 
def days_left(value):
    """Количество дней до даты (отрицательное значение: срок истек)."""
    if not value:
        return None
    try:
        return (datetime.strptime(value, "%Y-%m-%d").date() - date.today()).days
    except ValueError:
        return None
 
 
def deadline_class(value):
    d = days_left(value)
    if d is None:
        return ""
    if d < 0:
        return "expired"
    if d <= WARN_DAYS:
        return "soon"
    return ""
 
 
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
          "августа", "сентября", "октября", "ноября", "декабря"]
WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница",
            "суббота", "воскресенье"]
AVATAR_COLORS = ["#2563eb", "#0d9488", "#d97706", "#7c3aed", "#db2777",
                 "#059669", "#dc2626", "#0891b2"]
SERVICE_BADGES = {"Техническое обслуживание": "b-blue", "Ремонт": "b-red",
                  "Замена шин": "b-teal", "Диагностика": "b-violet",
                  "Прочее": "b-gray"}
 
 
def ru_date(value):
    """Дата ГГГГ-ММ-ДД в привычном виде ДД.ММ.ГГГГ."""
    if not value:
        return "-"
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        return value
 
 
def doc_progress(value):
    """Доля оставшегося срока документа (из 365 дней) в процентах."""
    d = days_left(value)
    if d is None:
        return 0
    return max(0, min(100, round(d / 365 * 100)))
 
 
def avatar(brand):
    """Цветной значок с первыми буквами марки автомобиля."""
    color = AVATAR_COLORS[sum(map(ord, brand or "?")) % len(AVATAR_COLORS)]
    return {"letters": (brand or "?")[:2].upper(), "color": color}
 
 
def today_text():
    t = date.today()
    return f"{t.day} {MONTHS[t.month - 1]} {t.year}, {WEEKDAYS[t.weekday()]}"
 
 
def greeting():
    h = datetime.now().hour
    if h < 5:
        return "Доброй ночи"
    if h < 12:
        return "Доброе утро"
    if h < 18:
        return "Добрый день"
    return "Добрый вечер"
 
 
app.jinja_env.filters["ru_date"] = ru_date
app.jinja_env.globals.update(deadline_class=deadline_class, days_left=days_left,
                             doc_progress=doc_progress, avatar=avatar,
                             today_text=today_text, greeting=greeting,
                             SERVICE_BADGES=SERVICE_BADGES)
 
 
# ---------------------------------------------------------------------------
# Авторизация
# ---------------------------------------------------------------------------
 
def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapper
 
 
def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if session.get("role") != "admin":
            abort(403)
        return view(*args, **kwargs)
    return login_required(wrapper)
 
 
@app.route("/login", methods=["GET", "POST"])
def login():
    error = ""
    if request.method == "POST":
        with connect() as db:
            user = db.execute("SELECT * FROM users WHERE login = ?",
                              (request.form.get("login", "").strip(),)).fetchone()
        if user and check_password_hash(user["password_hash"],
                                        request.form.get("password", "")):
            session.clear()
            session.update(user_id=user["id"], full_name=user["full_name"],
                           role=user["role"])
            nxt = request.args.get("next", "")
            safe = nxt.startswith("/") and not nxt.startswith("//") and "\\" not in nxt
            return redirect(nxt if safe else url_for("home"))
        error = "Неверный логин или пароль."
    return render_template("login.html", error=error)
 
 
@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))
 
 
# ---------------------------------------------------------------------------
# Автомобили
# ---------------------------------------------------------------------------
 
@app.route("/")
@login_required
def home():
    q = request.args.get("q", "").strip()
    selected = request.args.get("status", "")
    with connect() as db:
        all_cars = db.execute("SELECT * FROM cars ORDER BY id").fetchall()
    cars = [c for c in all_cars
            if q.casefold() in f"{c['brand']} {c['model']} {c['number']} "
                               f"{c['driver'] or ''}".casefold()
            and (not selected or c["status"] == selected)]
    alerts = []
    for c in all_cars:
        for field, title in (("insurance", "страховка"),
                             ("inspection", "техосмотр")):
            d = days_left(c[field])
            if d is not None and d <= WARN_DAYS:
                alerts.append({"car": c, "title": title, "days": d})
    alerts.sort(key=lambda a: a["days"])
    return render_template(
        "home.html", cars=cars, alerts=alerts, q=q, selected=selected,
        statuses=STATUSES, total=len(all_cars),
        active=sum(c["status"] == "В эксплуатации" for c in all_cars),
        repair=sum(c["status"] == "На ремонте" for c in all_cars),
        inactive=sum(c["status"] == "Не используется" for c in all_cars))
 
 
def read_car_form():
    f = request.form
    try:
        data = (f["brand"].strip(), f["model"].strip(),
                f["number"].strip().upper().replace(" ", ""),
                int(f["year"]), int(f["mileage"]), f["status"],
                f.get("driver", "").strip(), f.get("insurance", ""),
                f.get("inspection", ""))
    except (KeyError, ValueError):
        raise ValueError("Заполните обязательные поля корректно.")
    if not all(data[:3]):
        raise ValueError("Заполните обязательные поля: марка, модель, госномер.")
    if not 1900 <= data[3] <= date.today().year + 1:
        raise ValueError("Некорректный год выпуска.")
    if data[4] < 0:
        raise ValueError("Пробег не может быть отрицательным.")
    if data[5] not in STATUSES:
        raise ValueError("Некорректный статус автомобиля.")
    return data
 
 
EMPTY_CAR = {"brand": "", "model": "", "number": "", "year": "", "mileage": "",
             "driver": "", "status": STATUSES[0], "insurance": "",
             "inspection": ""}
 
 
@app.route("/add", methods=["GET", "POST"])
@login_required
def add():
    error, car = "", dict(EMPTY_CAR)
    if request.method == "POST":
        car = request.form.to_dict()
        try:
            with connect() as db:
                db.execute("""
                    INSERT INTO cars (brand, model, number, year, mileage,
                        status, driver, insurance, inspection)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", read_car_form())
            flash("Автомобиль добавлен.")
            return redirect(url_for("home"))
        except sqlite3.IntegrityError:
            error = "Автомобиль с таким госномером уже существует."
        except ValueError as e:
            error = str(e)
    return render_template("car_form.html", title="Добавление автомобиля",
                           car=car, error=error, statuses=STATUSES)
 
 
@app.route("/edit/<int:car_id>", methods=["GET", "POST"])
@login_required
def edit(car_id):
    error = ""
    with connect() as db:
        car = db.execute("SELECT * FROM cars WHERE id = ?", (car_id,)).fetchone()
    if car is None:
        abort(404)
    if request.method == "POST":
        car = request.form.to_dict()
        try:
            with connect() as db:
                db.execute("""
                    UPDATE cars SET brand=?, model=?, number=?, year=?,
                        mileage=?, status=?, driver=?, insurance=?, inspection=?
                    WHERE id=?""", read_car_form() + (car_id,))
            flash("Изменения сохранены.")
            return redirect(url_for("car_card", car_id=car_id))
        except sqlite3.IntegrityError:
            error = "Такой госномер уже используется."
        except ValueError as e:
            error = str(e)
    return render_template("car_form.html", title="Редактирование автомобиля",
                           car=car, error=error, statuses=STATUSES)
 
 
@app.route("/delete/<int:car_id>", methods=["POST"])
@admin_required
def delete(car_id):
    with connect() as db:
        db.execute("DELETE FROM cars WHERE id = ?", (car_id,))
    flash("Автомобиль удален.")
    return redirect(url_for("home"))
 
 
# ---------------------------------------------------------------------------
# Карточка автомобиля и журнал обслуживания
# ---------------------------------------------------------------------------
 
@app.route("/car/<int:car_id>", methods=["GET", "POST"])
@login_required
def car_card(car_id):
    error = ""
    with connect() as db:
        car = db.execute("SELECT * FROM cars WHERE id = ?", (car_id,)).fetchone()
        if car is None:
            abort(404)
        if request.method == "POST":
            f = request.form
            try:
                service_date = f["service_date"]
                datetime.strptime(service_date, "%Y-%m-%d")
                service_type = f["service_type"]
                if service_type not in SERVICE_TYPES:
                    raise ValueError
                mileage = int(f["mileage"]) if f.get("mileage") else None
                cost = float(f.get("cost") or 0)
                if cost < 0 or (mileage is not None and mileage < 0):
                    raise ValueError
                db.execute("""
                    INSERT INTO service_records (car_id, service_date,
                        service_type, description, mileage, cost)
                    VALUES (?, ?, ?, ?, ?, ?)""",
                           (car_id, service_date, service_type,
                            f.get("description", "").strip(), mileage, cost))
                if mileage and mileage > car["mileage"]:
                    db.execute("UPDATE cars SET mileage=? WHERE id=?",
                               (mileage, car_id))
                flash("Запись об обслуживании добавлена.")
                return redirect(url_for("car_card", car_id=car_id))
            except (KeyError, ValueError):
                error = "Проверьте дату, вид работ, пробег и стоимость."
        records = db.execute("""
            SELECT * FROM service_records WHERE car_id = ?
            ORDER BY service_date DESC, id DESC""", (car_id,)).fetchall()
    total_cost = sum(r["cost"] for r in records)
    return render_template("car_card.html", car=car, records=records,
                           total_cost=total_cost, error=error,
                           service_types=SERVICE_TYPES,
                           today=date.today().isoformat())
 
 
@app.route("/service/delete/<int:record_id>", methods=["POST"])
@admin_required
def delete_service(record_id):
    with connect() as db:
        rec = db.execute("SELECT car_id FROM service_records WHERE id = ?",
                         (record_id,)).fetchone()
        if rec is None:
            abort(404)
        db.execute("DELETE FROM service_records WHERE id = ?", (record_id,))
    flash("Запись удалена.")
    return redirect(url_for("car_card", car_id=rec["car_id"]))
 
 
# ---------------------------------------------------------------------------
# Отчеты
# ---------------------------------------------------------------------------
 
def report_rows(db):
    return db.execute("""
        SELECT c.id, c.brand, c.model, c.number, c.year, c.mileage, c.status,
               c.driver, c.insurance, c.inspection,
               COUNT(s.id) AS services, COALESCE(SUM(s.cost), 0) AS cost
        FROM cars c LEFT JOIN service_records s ON s.car_id = c.id
        GROUP BY c.id ORDER BY cost DESC, c.id""").fetchall()
 
 
@app.route("/reports")
@login_required
def reports():
    with connect() as db:
        rows = report_rows(db)
        by_type = db.execute("""
            SELECT service_type, COUNT(*) AS n, SUM(cost) AS cost
            FROM service_records GROUP BY service_type
            ORDER BY cost DESC""").fetchall()
    return render_template(
        "reports.html", rows=rows, by_type=by_type,
        max_cost=max([r["cost"] for r in rows] + [1]),
        max_type=max([t["cost"] for t in by_type] + [1]),
        total_cost=sum(r["cost"] for r in rows),
        avg_mileage=round(sum(r["mileage"] for r in rows) / len(rows)) if rows else 0,
        avg_age=round(sum(date.today().year - r["year"] for r in rows) / len(rows), 1)
        if rows else 0)
 
 
@app.route("/reports/export.csv")
@login_required
def export_csv():
    with connect() as db:
        rows = report_rows(db)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["№", "Марка", "Модель", "Госномер", "Год", "Пробег, км",
                "Статус", "Ответственный", "Страховка до", "Техосмотр до",
                "Кол-во обслуживаний", "Затраты, тг"])
    for r in rows:
        w.writerow([r["id"], r["brand"], r["model"], r["number"], r["year"],
                    r["mileage"], r["status"], r["driver"] or "",
                    r["insurance"] or "", r["inspection"] or "",
                    r["services"], f"{r['cost']:.0f}"])
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition":
                             "attachment; filename=avtopark_report.csv"})
 
 
@app.errorhandler(403)
def forbidden(_):
    return render_template("message.html", title="Доступ запрещен",
                           text="Это действие доступно только администратору."), 403
 
 
@app.errorhandler(404)
def not_found(_):
    return render_template("message.html", title="Не найдено",
                           text="Запрошенная запись не существует."), 404
 
 
# ---------------------------------------------------------------------------
# Шаблоны интерфейса
# ---------------------------------------------------------------------------
 
TEMPLATES = {}
 
TEMPLATES["icons.html"] = """
{% macro icon(name, size=20) -%}
<svg width="{{ size }}" height="{{ size }}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
{%- if name == 'grid' %}<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>
{%- elif name == 'plus' %}<circle cx="12" cy="12" r="9"/><path d="M12 8v8M8 12h8"/>
{%- elif name == 'chart' %}<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>
{%- elif name == 'logout' %}<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>
{%- elif name == 'car' %}<path d="M5 17h14M3 17v-5l2.5-5.5h13L21 12v5"/><circle cx="7.5" cy="17.5" r="1.8"/><circle cx="16.5" cy="17.5" r="1.8"/><path d="M3 12h18"/>
{%- elif name == 'check' %}<circle cx="12" cy="12" r="9"/><path d="M8 12.5l2.5 2.5L16 9.5"/>
{%- elif name == 'wrench' %}<path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.6 2.6-2.4-.6-.6-2.4z"/>
{%- elif name == 'pause' %}<circle cx="12" cy="12" r="9"/><path d="M10 9v6M14 9v6"/>
{%- elif name == 'bell' %}<path d="M6 8a6 6 0 0 1 12 0c0 7 3 8 3 8H3s3-1 3-8"/><path d="M10.3 21a1.9 1.9 0 0 0 3.4 0"/>
{%- elif name == 'shield' %}<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>
{%- elif name == 'clipboard' %}<rect x="6" y="4" width="12" height="17" rx="2"/><path d="M9 4V3h6v1M9 10h6M9 14h6M9 18h3"/>
{%- elif name == 'search' %}<circle cx="11" cy="11" r="7"/><path d="M21 21l-4.3-4.3"/>
{%- elif name == 'download' %}<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"/>
{%- elif name == 'user' %}<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>
{%- elif name == 'coins' %}<ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v6c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/>
{%- elif name == 'gauge' %}<path d="M12 14l4-4"/><path d="M3.3 18a10 10 0 1 1 17.4 0"/>
{%- elif name == 'calendar' %}<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 10h18"/>
{%- endif %}
</svg>
{%- endmacro %}
"""
 
TEMPLATES["base.html"] = """{% from "icons.html" import icon %}<!DOCTYPE html>
<html lang="ru"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{% block title %}Автопарк{% endblock %}</title>
<style>
*{box-sizing:border-box}
:root{--navy:#0f2a4a;--navy2:#173a63;--orange:#f59e0b;--bg:#f2f5fa;--line:#e3e9f1;--text:#1e293b;--muted:#64748b}
body{margin:0;background:var(--bg);font-family:-apple-system,"Segoe UI",Arial,sans-serif;color:var(--text);font-size:14px}
a{color:#1d4ed8;text-decoration:none}
.layout{display:flex;min-height:100vh}
aside{width:236px;flex-shrink:0;background:var(--navy);color:#cfdbea;display:flex;flex-direction:column;padding:22px 16px}
.logo{display:flex;align-items:center;gap:11px;padding:0 6px 24px;border-bottom:1px solid #22466f;margin-bottom:18px}
.logo .mark{width:42px;height:42px;border-radius:11px;background:var(--orange);color:var(--navy);display:flex;align-items:center;justify-content:center;transform:rotate(-6deg)}
.logo b{display:block;color:#fff;font-size:18px;letter-spacing:1px}
.logo small{color:#8fa6c2;font-size:11px}
.menu a{display:flex;align-items:center;gap:12px;color:#cfdbea;padding:11px 12px;border-radius:9px;margin-bottom:4px;font-size:14px}
.menu a:hover{background:var(--navy2);color:#fff}
.menu a.on{background:var(--orange);color:var(--navy);font-weight:700}
.menu .cap{font-size:11px;text-transform:uppercase;letter-spacing:1px;color:#6f89a8;margin:14px 12px 8px}
.me{margin-top:auto;display:flex;align-items:center;gap:10px;padding:14px 8px 0;border-top:1px solid #22466f}
.me .av{width:36px;height:36px;border-radius:50%;background:#fff;color:var(--navy);display:flex;align-items:center;justify-content:center;font-weight:700}
.me div{font-size:13px;color:#fff}.me small{display:block;color:#8fa6c2;font-size:11px}
.me a{margin-left:auto;color:#8fa6c2}.me a:hover{color:#fff}
main{flex:1;min-width:0}
.topbar{background:#fff;border-bottom:1px solid var(--line);padding:16px 32px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
.topbar h1{margin:0;font-size:22px;color:var(--navy)}
.topbar .sub{color:var(--muted);font-size:13px;margin-top:3px}
.date{display:flex;align-items:center;gap:8px;color:var(--muted);background:var(--bg);padding:8px 12px;border-radius:8px;font-size:13px}
.content{padding:26px 32px}
h2{font-size:17px;margin:0 0 14px;color:var(--navy)}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:16px;margin-bottom:20px}
.card{background:#fff;border:1px solid var(--line);border-radius:14px;padding:18px;display:flex;align-items:center;gap:14px;position:relative;overflow:hidden}
.card:after{content:"";position:absolute;right:-24px;top:-24px;width:90px;height:90px;border-radius:50%;opacity:.12;background:currentColor}
.card .ic{width:48px;height:48px;border-radius:12px;display:flex;align-items:center;justify-content:center;color:#fff;flex-shrink:0}
.card .lbl{color:var(--muted);font-size:13px}.card .num{font-size:28px;font-weight:800;color:var(--text);margin-top:2px}
.k-blue{color:#2563eb}.k-blue .ic{background:#2563eb}
.k-green{color:#16a34a}.k-green .ic{background:#16a34a}
.k-amber{color:#d97706}.k-amber .ic{background:#f59e0b}
.k-gray{color:#64748b}.k-gray .ic{background:#64748b}
.k-teal{color:#0d9488}.k-teal .ic{background:#0d9488}
.k-violet{color:#7c3aed}.k-violet .ic{background:#7c3aed}
.grid2{display:grid;grid-template-columns:330px 1fr;gap:20px;margin-bottom:20px}
.panel{background:#fff;border:1px solid var(--line);border-radius:14px;padding:22px;margin-bottom:20px}
.grid2 .panel{margin-bottom:0}
.donut{width:150px;height:150px;border-radius:50%;margin:6px auto 16px;position:relative}
.donut:after{content:"";position:absolute;inset:26px;background:#fff;border-radius:50%}
.donut span{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;z-index:1;font-size:26px;font-weight:800;color:var(--navy)}
.donut span small{font-size:11px;font-weight:400;color:var(--muted)}
.legend div{display:flex;align-items:center;gap:8px;margin:7px 0;font-size:13px}
.legend i{width:11px;height:11px;border-radius:3px;display:inline-block}.legend b{margin-left:auto}
.alerts{list-style:none;margin:0;padding:0}
.alerts li{display:flex;align-items:center;gap:12px;padding:11px 12px;border-radius:10px;margin-bottom:8px;background:#fff8eb;border:1px solid #fde4b0}
.alerts li.bad{background:#fff1f1;border-color:#fecaca}
.alerts .dot{width:34px;height:34px;border-radius:9px;background:var(--orange);color:#fff;display:flex;align-items:center;justify-content:center;flex-shrink:0}
.alerts li.bad .dot{background:#dc2626}
.alerts .chip{margin-left:auto;font-size:12px;font-weight:700;padding:4px 10px;border-radius:20px;background:#fde4b0;color:#92400e;white-space:nowrap}
.alerts li.bad .chip{background:#fecaca;color:#991b1b}
.ok{display:flex;align-items:center;gap:10px;color:#166534;background:#ecfdf3;border-radius:10px;padding:14px}
.toolbar{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:16px;align-items:center}
.toolbar form{display:flex;gap:8px;flex-wrap:wrap}
.searchbox{position:relative}.searchbox svg{position:absolute;left:10px;top:10px;color:var(--muted)}
.searchbox input{padding-left:34px;width:270px}
input,select,textarea{padding:9px 11px;border:1px solid #cfd8e3;border-radius:9px;font-size:14px;font-family:inherit;background:#fff;color:var(--text)}
input:focus,select:focus{outline:3px solid #bfdbfe;border-color:#2563eb}
button,.btn{display:inline-flex;align-items:center;gap:6px;padding:9px 15px;border:none;border-radius:9px;background:#2563eb;color:#fff;cursor:pointer;font-size:14px;font-family:inherit;font-weight:600}
.btn:hover,button:hover{filter:brightness(.93)}
.secondary{background:#e8edf4;color:#334155}.danger{background:#fee2e2;color:#b91c1c}.success{background:#16a34a}.warn{background:#fef3c7;color:#92400e}
.small{padding:5px 10px;font-size:12px;border-radius:7px}
.orange{background:var(--orange);color:var(--navy)}
table{width:100%;border-collapse:separate;border-spacing:0;font-size:13px}
th{color:var(--muted);font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.4px;text-align:left;padding:10px;border-bottom:2px solid var(--line);background:#f8fafc}
td{padding:11px 10px;border-bottom:1px solid var(--line);vertical-align:middle}
tbody tr:hover td{background:#f7faff}
.carcell{display:flex;align-items:center;gap:10px}
.carcell .av{width:36px;height:36px;border-radius:10px;color:#fff;font-weight:800;font-size:13px;display:flex;align-items:center;justify-content:center}
.carcell b{color:var(--text)}.carcell small{display:block;color:var(--muted);font-size:12px}
.plate{display:inline-flex;align-items:stretch;border:2px solid #1e293b;border-radius:5px;font-family:"SF Mono",Menlo,Consolas,monospace;font-weight:700;font-size:13px;background:#fff;overflow:hidden;letter-spacing:.5px}
.plate .kz{background:#0ea5e9;color:#fff;font-size:8px;padding:0 3px;display:flex;align-items:center;font-family:Arial}
.plate span:last-child{padding:3px 7px}
.doc{min-width:120px}.doc .d{font-size:13px}
.bar{height:5px;background:#e8edf4;border-radius:5px;margin-top:5px;overflow:hidden}
.bar i{display:block;height:100%;border-radius:5px;background:#16a34a}
.doc.soon .d{color:#c2410c;font-weight:700}.doc.soon .bar i{background:var(--orange)}
.doc.expired .d{color:#dc2626;font-weight:700}.doc.expired .bar i{background:#dc2626}
.status{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:20px;font-size:12px;font-weight:600;background:#eef1f5;color:#475569;white-space:nowrap}
.status:before{content:"";width:7px;height:7px;border-radius:50%;background:currentColor}
.active{background:#e7f7ee;color:#15803d}.repair{background:#fef3c7;color:#b45309}
.badge{display:inline-block;padding:4px 10px;border-radius:20px;font-size:12px;font-weight:600}
.b-blue{background:#dbeafe;color:#1d4ed8}.b-red{background:#fee2e2;color:#b91c1c}.b-teal{background:#ccfbf1;color:#0f766e}.b-violet{background:#ede9fe;color:#6d28d9}.b-gray{background:#eef1f5;color:#475569}
.form-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:16px}
.field label{display:block;margin-bottom:6px;font-weight:600;color:#334155;font-size:13px}
.field input,.field select,.field textarea{width:100%}
.actions{margin-top:20px;display:flex;gap:8px}
.error{background:#fff1f1;color:#991b1b;padding:12px 16px;border-radius:10px;margin-bottom:16px;border:1px solid #fecaca}
.flash{background:#ecfdf3;color:#166534;padding:12px 16px;border-radius:10px;margin-bottom:16px;border:1px solid #bbf7d0;display:flex;align-items:center;gap:8px}
.hero{display:flex;align-items:center;gap:18px;margin-bottom:20px}
.hero .big{width:64px;height:64px;border-radius:16px;color:#fff;font-size:22px;font-weight:800;display:flex;align-items:center;justify-content:center}
.hero h1{margin:0 0 6px;font-size:24px;color:var(--navy)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}
.tile{background:#f7f9fc;border:1px solid var(--line);border-radius:12px;padding:14px;display:flex;gap:10px;align-items:flex-start}
.tile svg{color:#2563eb;flex-shrink:0;margin-top:2px}.tile span{display:block;color:var(--muted);font-size:12px;margin-bottom:3px}
.total{display:inline-flex;align-items:center;gap:8px;margin-top:14px;background:var(--navy);color:#fff;padding:10px 16px;border-radius:10px;font-weight:600}
.hbar{display:flex;align-items:center;gap:12px;margin:10px 0}
.hbar .name{width:190px;font-size:13px;flex-shrink:0}
.hbar .track{flex:1;height:22px;background:#eef2f7;border-radius:6px;overflow:hidden}
.hbar .fill{height:100%;border-radius:6px;background:linear-gradient(90deg,#2563eb,#60a5fa)}
.hbar .val{width:110px;text-align:right;font-weight:700;font-size:13px}
.fill.t2{background:linear-gradient(90deg,#f59e0b,#fcd34d)}
footer{color:#94a3b8;padding:6px 32px 22px;font-size:12px}
@media(max-width:900px){.layout{flex-direction:column}aside{width:auto}.grid2{grid-template-columns:1fr}}
</style></head><body>
{% block body %}
<div class="layout">
<aside>
  <div class="logo"><div class="mark">{{ icon('car', 24) }}</div><div><b>АВТОПАРК</b><small>учет автомобилей</small></div></div>
  <nav class="menu">
    <div class="cap">Учет</div>
    <a href="/" class="{{ 'on' if request.path == '/' or request.path.startswith('/car') or request.path.startswith('/edit') }}">{{ icon('grid') }} Панель и реестр</a>
    <a href="/add" class="{{ 'on' if request.path == '/add' }}">{{ icon('plus') }} Добавить автомобиль</a>
    <div class="cap">Аналитика</div>
    <a href="/reports" class="{{ 'on' if request.path.startswith('/reports') }}">{{ icon('chart') }} Отчеты</a>
  </nav>
  <div class="me"><div class="av">{{ (session.full_name or '?')[:1] }}</div><div>{{ session.full_name }}<small>{{ 'администратор' if session.role == 'admin' else 'оператор' }}</small></div>
  <a href="/logout" title="Выйти">{{ icon('logout', 18) }}</a></div>
</aside>
<main>
  <div class="topbar"><div><h1>{% block heading %}{% endblock %}</h1><div class="sub">{% block sub %}{% endblock %}</div></div>
  <div class="date">{{ icon('calendar', 16) }} {{ today_text() }}</div></div>
  <div class="content">
  {% for m in get_flashed_messages() %}<div class="flash">{{ icon('check', 18) }} {{ m }}</div>{% endfor %}
  {% block content %}{% endblock %}
  </div>
  <footer>Информационная система учета автомобилей «Автопарк» · 2026</footer>
</main>
</div>
{% endblock %}
</body></html>"""
 
TEMPLATES["login.html"] = """{% extends "base.html" %}{% from "icons.html" import icon %}
{% block title %}Вход в систему{% endblock %}
{% block body %}
<div style="display:flex;min-height:100vh">
  <div style="flex:1;background:#0f2a4a;color:#fff;padding:60px;display:flex;flex-direction:column;justify-content:center;position:relative;overflow:hidden">
    <div style="position:absolute;width:420px;height:420px;border-radius:50%;background:#173a63;right:-120px;top:-120px"></div>
    <div style="position:absolute;width:260px;height:260px;border-radius:50%;border:40px solid #f59e0b;opacity:.9;left:-90px;bottom:-90px"></div>
    <div style="position:relative">
      <div class="logo" style="border:none;padding:0;margin-bottom:34px"><div class="mark">{{ icon('car', 26) }}</div><div><b style="font-size:22px">АВТОПАРК</b><small>учет автомобилей</small></div></div>
      <h1 style="font-size:36px;line-height:1.2;margin:0 0 14px;max-width:460px">Все автомобили, сроки и ремонты в одном месте</h1>
      <p style="color:#b6c6dc;max-width:420px;line-height:1.6;margin:0 0 26px">Система сама подскажет, у какой машины скоро закончится страховка или техосмотр.</p>
      <div style="display:flex;gap:10px;flex-wrap:wrap">
        <span class="badge" style="background:#173a63;color:#fff">{{ icon('shield', 14) }} Страховки</span>
        <span class="badge" style="background:#173a63;color:#fff">{{ icon('calendar', 14) }} Техосмотр</span>
        <span class="badge" style="background:#173a63;color:#fff">{{ icon('wrench', 14) }} Обслуживание</span>
      </div>
    </div>
  </div>
  <div style="width:480px;display:flex;align-items:center;justify-content:center;padding:40px;background:#fff">
    <div style="width:100%;max-width:340px">
      <h1 style="color:#0f2a4a;margin:0 0 6px">Вход в систему</h1>
      <p style="color:#64748b;margin:0 0 24px">Введите логин и пароль, чтобы продолжить</p>
      {% if error %}<div class="error">{{ error }}</div>{% endif %}
      <form method="post">
        <div class="field"><label>Логин</label><input name="login" required autofocus></div><br>
        <div class="field"><label>Пароль</label><input type="password" name="password" required></div>
        <div class="actions"><button type="submit" class="orange" style="width:100%;justify-content:center;padding:12px">Войти</button></div>
      </form>
    </div>
  </div>
</div>
{% endblock %}"""
 
TEMPLATES["home.html"] = """{% extends "base.html" %}{% from "icons.html" import icon %}
{% block title %}Автопарк: панель управления{% endblock %}
{% block heading %}{{ greeting() }}, {{ session.full_name }}!{% endblock %}
{% block sub %}Вот что сейчас происходит с автопарком{% endblock %}
{% block content %}
<div class="cards">
  <div class="card k-blue"><div class="ic">{{ icon('car', 24) }}</div><div><div class="lbl">Всего автомобилей</div><div class="num">{{ total }}</div></div></div>
  <div class="card k-green"><div class="ic">{{ icon('check', 24) }}</div><div><div class="lbl">В эксплуатации</div><div class="num">{{ active }}</div></div></div>
  <div class="card k-amber"><div class="ic">{{ icon('wrench', 24) }}</div><div><div class="lbl">На ремонте</div><div class="num">{{ repair }}</div></div></div>
  <div class="card k-gray"><div class="ic">{{ icon('pause', 24) }}</div><div><div class="lbl">Не используется</div><div class="num">{{ inactive }}</div></div></div>
</div>
{% set t = total if total else 1 %}
{% set p1 = (active * 100 / t)|round(1) %}{% set p2 = ((active + repair) * 100 / t)|round(1) %}
<div class="grid2">
  <div class="panel"><h2>Состояние парка</h2>
    <div class="donut" style="background:conic-gradient(#16a34a 0 {{ p1 }}%, #f59e0b {{ p1 }}% {{ p2 }}%, #94a3b8 {{ p2 }}% 100%)"><span>{{ total }}<small>автомобилей</small></span></div>
    <div class="legend">
      <div><i style="background:#16a34a"></i>В эксплуатации<b>{{ active }}</b></div>
      <div><i style="background:#f59e0b"></i>На ремонте<b>{{ repair }}</b></div>
      <div><i style="background:#94a3b8"></i>Не используется<b>{{ inactive }}</b></div>
    </div>
  </div>
  <div class="panel"><h2>Требуют внимания {% if alerts %}({{ alerts|length }}){% endif %}</h2>
    {% if alerts %}<ul class="alerts">{% for a in alerts %}
      <li class="{{ 'bad' if a.days < 0 }}"><div class="dot">{{ icon('shield' if a.title == 'страховка' else 'calendar', 18) }}</div>
      <div><b>{{ a.car.brand }} {{ a.car.model }}</b> · {{ a.car.number }}<br><span style="color:#64748b">{{ a.title|capitalize }} до {{ (a.car.insurance if a.title == 'страховка' else a.car.inspection)|ru_date }}</span></div>
      <span class="chip">{% if a.days < 0 %}просрочено {{ -a.days }} дн.{% else %}через {{ a.days }} дн.{% endif %}</span></li>
    {% endfor %}</ul>
    {% else %}<div class="ok">{{ icon('check') }} Все страховки и техосмотры в порядке. Можно выдохнуть!</div>{% endif %}
  </div>
</div>
<div class="panel">
  <div class="toolbar"><h2 style="margin:0">Реестр автомобилей</h2>
    <a href="/add" class="btn orange">{{ icon('plus', 18) }} Добавить автомобиль</a></div>
  <div class="toolbar"><form method="get">
      <div class="searchbox">{{ icon('search', 16) }}<input name="q" value="{{ q }}" placeholder="Марка, модель, госномер, водитель"></div>
      <select name="status"><option value="">Все статусы</option>
        {% for s in statuses %}<option value="{{ s }}" {% if selected == s %}selected{% endif %}>{{ s }}</option>{% endfor %}
      </select>
      <button type="submit">Найти</button>
      <a href="/" class="btn secondary">Сбросить</a>
  </form><span style="color:#64748b">Найдено записей: <b>{{ cars|length }}</b></span></div>
  <div style="overflow-x:auto"><table>
    <thead><tr><th>Автомобиль</th><th>Госномер</th><th>Пробег, км</th><th>Ответственный</th><th>Страховка</th><th>Техосмотр</th><th>Статус</th><th>Действия</th></tr></thead>
    <tbody>
    {% for car in cars %}{% set av = avatar(car.brand) %}
    <tr>
      <td><a href="/car/{{ car.id }}" class="carcell"><div class="av" style="background:{{ av.color }}">{{ av.letters }}</div><div><b>{{ car.brand }} {{ car.model }}</b><small>{{ car.year }} г.</small></div></a></td>
      <td><span class="plate"><span class="kz">KZ</span><span>{{ car.number }}</span></span></td>
      <td>{{ "{:,}".format(car.mileage).replace(",", " ") }}</td>
      <td>{{ car.driver or '-' }}</td>
      <td><div class="doc {{ deadline_class(car.insurance) }}"><div class="d">{{ car.insurance|ru_date }}</div><div class="bar"><i style="width:{{ doc_progress(car.insurance) }}%"></i></div></div></td>
      <td><div class="doc {{ deadline_class(car.inspection) }}"><div class="d">{{ car.inspection|ru_date }}</div><div class="bar"><i style="width:{{ doc_progress(car.inspection) }}%"></i></div></div></td>
      <td><span class="status {% if car.status == 'В эксплуатации' %}active{% elif car.status == 'На ремонте' %}repair{% endif %}">{{ car.status }}</span></td>
      <td style="white-space:nowrap">
        <a href="/car/{{ car.id }}" class="btn small success">Карточка</a>
        <a href="/edit/{{ car.id }}" class="btn small warn">Изменить</a>
        {% if session.role == 'admin' %}
        <form method="post" action="/delete/{{ car.id }}" style="display:inline-block" onsubmit="return confirm('Удалить автомобиль?')">
          <button class="danger small">Удалить</button></form>
        {% endif %}
      </td>
    </tr>
    {% else %}
    <tr><td colspan="8" style="text-align:center;padding:30px;color:#64748b">{{ icon('search', 28) }}<br>Автомобили не найдены. Попробуйте изменить условия поиска.</td></tr>
    {% endfor %}
    </tbody></table></div>
</div>
{% endblock %}"""
 
TEMPLATES["car_form.html"] = """{% extends "base.html" %}{% from "icons.html" import icon %}
{% block title %}{{ title }}{% endblock %}
{% block heading %}{{ title }}{% endblock %}
{% block sub %}Поля со звездочкой обязательны для заполнения{% endblock %}
{% block content %}
<div class="panel">
  {% if error %}<div class="error">{{ error }}</div>{% endif %}
  <form method="post">
  <h2>{{ icon('car', 18) }} Основные сведения</h2>
  <div class="form-grid">
    <div class="field"><label>Марка *</label><input name="brand" required value="{{ car.brand }}"></div>
    <div class="field"><label>Модель *</label><input name="model" required value="{{ car.model }}"></div>
    <div class="field"><label>Государственный номер *</label><input name="number" required value="{{ car.number }}"></div>
    <div class="field"><label>Год выпуска *</label><input type="number" name="year" min="1900" max="2030" required value="{{ car.year }}"></div>
    <div class="field"><label>Пробег, км *</label><input type="number" name="mileage" min="0" required value="{{ car.mileage }}"></div>
    <div class="field"><label>Техническое состояние</label><select name="status">
      {% for s in statuses %}<option value="{{ s }}" {% if car.status == s %}selected{% endif %}>{{ s }}</option>{% endfor %}
    </select></div>
  </div>
  <h2 style="margin-top:24px">{{ icon('shield', 18) }} Ответственный и документы</h2>
  <div class="form-grid">
    <div class="field"><label>Ответственное лицо</label><input name="driver" value="{{ car.driver or '' }}"></div>
    <div class="field"><label>Страховка действительна до</label><input type="date" name="insurance" value="{{ car.insurance or '' }}"></div>
    <div class="field"><label>Техосмотр действителен до</label><input type="date" name="inspection" value="{{ car.inspection or '' }}"></div>
  </div>
  <div class="actions"><button type="submit">Сохранить</button>
  <a href="/" class="btn secondary">Отмена</a></div></form>
</div>
{% endblock %}"""
 
TEMPLATES["car_card.html"] = """{% extends "base.html" %}{% from "icons.html" import icon %}
{% block title %}{{ car.brand }} {{ car.model }}{% endblock %}
{% block heading %}Карточка автомобиля{% endblock %}
{% block sub %}Сведения, документы и история обслуживания{% endblock %}
{% block content %}{% set av = avatar(car.brand) %}
<div class="panel">
  <div class="toolbar" style="margin-bottom:20px">
    <div class="hero" style="margin:0"><div class="big" style="background:{{ av.color }}">{{ av.letters }}</div>
      <div><h1>{{ car.brand }} {{ car.model }}</h1><span class="plate"><span class="kz">KZ</span><span>{{ car.number }}</span></span>
      &nbsp;<span class="status {% if car.status == 'В эксплуатации' %}active{% elif car.status == 'На ремонте' %}repair{% endif %}">{{ car.status }}</span></div></div>
    <div style="display:flex;gap:8px"><a href="/edit/{{ car.id }}" class="btn warn">Изменить</a><a href="/" class="btn secondary">К реестру</a></div>
  </div>
  <div class="tiles">
    <div class="tile">{{ icon('calendar') }}<div><span>Год выпуска</span>{{ car.year }}</div></div>
    <div class="tile">{{ icon('gauge') }}<div><span>Пробег</span>{{ "{:,}".format(car.mileage).replace(",", " ") }} км</div></div>
    <div class="tile">{{ icon('user') }}<div><span>Ответственное лицо</span>{{ car.driver or '-' }}</div></div>
    <div class="tile">{{ icon('shield') }}<div style="flex:1"><span>Страховка до</span><div class="doc {{ deadline_class(car.insurance) }}"><div class="d">{{ car.insurance|ru_date }}</div><div class="bar"><i style="width:{{ doc_progress(car.insurance) }}%"></i></div></div></div></div>
    <div class="tile">{{ icon('clipboard') }}<div style="flex:1"><span>Техосмотр до</span><div class="doc {{ deadline_class(car.inspection) }}"><div class="d">{{ car.inspection|ru_date }}</div><div class="bar"><i style="width:{{ doc_progress(car.inspection) }}%"></i></div></div></div></div>
  </div>
</div>
<div class="panel">
  <h2>{{ icon('wrench', 18) }} Журнал обслуживания и ремонтов</h2>
  {% if error %}<div class="error">{{ error }}</div>{% endif %}
  <form method="post" style="background:#f7f9fc;border:1px dashed #cfd8e3;border-radius:12px;padding:16px;margin-bottom:18px"><div class="form-grid">
    <div class="field"><label>Дата *</label><input type="date" name="service_date" required value="{{ today }}"></div>
    <div class="field"><label>Вид работ *</label><select name="service_type">
      {% for t in service_types %}<option>{{ t }}</option>{% endfor %}</select></div>
    <div class="field"><label>Пробег, км</label><input type="number" name="mileage" min="0" placeholder="{{ car.mileage }}"></div>
    <div class="field"><label>Стоимость, тг</label><input type="number" name="cost" min="0" step="1" value="0"></div>
    <div class="field" style="grid-column:1/-1"><label>Описание работ</label><input name="description" placeholder="Например: замена тормозных колодок"></div>
  </div><div class="actions"><button type="submit">{{ icon('plus', 16) }} Добавить запись</button></div></form>
  <table><thead><tr><th>Дата</th><th>Вид работ</th><th>Описание</th><th>Пробег, км</th><th>Стоимость, тг</th><th></th></tr></thead>
  <tbody>
  {% for r in records %}
  <tr><td>{{ r.service_date|ru_date }}</td><td><span class="badge {{ SERVICE_BADGES.get(r.service_type, 'b-gray') }}">{{ r.service_type }}</span></td><td>{{ r.description or '-' }}</td>
  <td>{{ "{:,}".format(r.mileage).replace(",", " ") if r.mileage else '-' }}</td><td><b>{{ "{:,.0f}".format(r.cost).replace(",", " ") }}</b></td>
  <td>{% if session.role == 'admin' %}<form method="post" action="/service/delete/{{ r.id }}" onsubmit="return confirm('Удалить запись?')">
  <button class="danger small">Удалить</button></form>{% endif %}</td></tr>
  {% else %}<tr><td colspan="6" style="text-align:center;padding:24px;color:#64748b">Записей об обслуживании пока нет.</td></tr>{% endfor %}
  </tbody></table>
  <div class="total">{{ icon('coins', 18) }} Итого затрат на обслуживание: {{ "{:,.0f}".format(total_cost).replace(",", " ") }} тг</div>
</div>
{% endblock %}"""
 
TEMPLATES["reports.html"] = """{% extends "base.html" %}{% from "icons.html" import icon %}
{% block title %}Отчеты{% endblock %}
{% block heading %}Отчеты по автопарку{% endblock %}
{% block sub %}Затраты на обслуживание и основные показатели{% endblock %}
{% block content %}
<div class="toolbar"><span></span><a href="/reports/export.csv" class="btn success">{{ icon('download', 18) }} Выгрузить в Excel (CSV)</a></div>
<div class="cards">
  <div class="card k-blue"><div class="ic">{{ icon('car', 24) }}</div><div><div class="lbl">Автомобилей в парке</div><div class="num">{{ rows|length }}</div></div></div>
  <div class="card k-teal"><div class="ic">{{ icon('gauge', 24) }}</div><div><div class="lbl">Средний пробег, км</div><div class="num">{{ "{:,}".format(avg_mileage).replace(",", " ") }}</div></div></div>
  <div class="card k-violet"><div class="ic">{{ icon('calendar', 24) }}</div><div><div class="lbl">Средний возраст, лет</div><div class="num">{{ avg_age|string|replace('.', ',') }}</div></div></div>
  <div class="card k-amber"><div class="ic">{{ icon('coins', 24) }}</div><div><div class="lbl">Затраты на обслуживание, тг</div><div class="num">{{ "{:,.0f}".format(total_cost).replace(",", " ") }}</div></div></div>
</div>
<div class="grid2" style="grid-template-columns:1fr 1fr">
  <div class="panel"><h2>Затраты по автомобилям, тг</h2>
    {% for r in rows %}<div class="hbar"><div class="name">{{ r.brand }} {{ r.model }}</div><div class="track"><div class="fill" style="width:{{ (r.cost * 100 / max_cost)|round(1) }}%"></div></div><div class="val">{{ "{:,.0f}".format(r.cost).replace(",", " ") }}</div></div>{% endfor %}
  </div>
  <div class="panel"><h2>Затраты по видам работ, тг</h2>
    {% for t in by_type %}<div class="hbar"><div class="name"><span class="badge {{ SERVICE_BADGES.get(t.service_type, 'b-gray') }}">{{ t.service_type }}</span></div><div class="track"><div class="fill t2" style="width:{{ (t.cost * 100 / max_type)|round(1) }}%"></div></div><div class="val">{{ "{:,.0f}".format(t.cost).replace(",", " ") }}</div></div>
    {% else %}<p style="color:#64748b">Нет данных.</p>{% endfor %}
  </div>
</div>
<div class="panel"><h2>Сводная таблица</h2>
<table><thead><tr><th>Автомобиль</th><th>Госномер</th><th>Статус</th><th>Пробег, км</th><th>Обслуживаний</th><th>Затраты, тг</th></tr></thead><tbody>
{% for r in rows %}{% set av = avatar(r.brand) %}<tr><td><a href="/car/{{ r.id }}" class="carcell"><div class="av" style="background:{{ av.color }}">{{ av.letters }}</div><b>{{ r.brand }} {{ r.model }}</b></a></td><td><span class="plate"><span class="kz">KZ</span><span>{{ r.number }}</span></span></td>
<td><span class="status {% if r.status == 'В эксплуатации' %}active{% elif r.status == 'На ремонте' %}repair{% endif %}">{{ r.status }}</span></td>
<td>{{ "{:,}".format(r.mileage).replace(",", " ") }}</td><td>{{ r.services }}</td><td><b>{{ "{:,.0f}".format(r.cost).replace(",", " ") }}</b></td></tr>{% endfor %}
</tbody></table></div>
{% endblock %}"""
 
TEMPLATES["message.html"] = """{% extends "base.html" %}{% from "icons.html" import icon %}
{% block heading %}{{ title }}{% endblock %}
{% block content %}<div class="panel" style="text-align:center;padding:50px">
<div style="width:70px;height:70px;border-radius:50%;background:#fee2e2;color:#dc2626;display:inline-flex;align-items:center;justify-content:center;margin-bottom:14px">{{ icon('shield', 34) }}</div>
<h2>{{ title }}</h2><p style="color:#64748b">{{ text }}</p>
<a href="/" class="btn">На главную</a></div>{% endblock %}"""
 
 
app.jinja_loader = DictLoader(TEMPLATES)
 
# База данных создается при любом способе запуска (python3 app.py, flask run)
init_db()
 
if __name__ == "__main__":
    print(f"Откройте в браузере: http://127.0.0.1:{PORT}")
    app.run(host="127.0.0.1", debug=False, port=PORT)
