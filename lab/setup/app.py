# -*- coding: utf-8 -*-
"""Портал бонусов — учебное Flask-приложение лабораторного сервера (контейнер target).

Запускается entrypoint.sh от пользователя bonus и слушает 127.0.0.1:PORT;
nginx проксирует на этот порт HTTPS-трафик (см. setup/nginx-bonus.conf).

Конфигурация читается из /etc/bonusapp.conf (формат configparser):
    [app] PORT  — порт HTTP-сервера приложения
    [db]  HOST  — каталог unix-сокета PostgreSQL (peer-аутентификация ОС-пользователя)
    [db]  NAME  — имя базы данных
    [db]  USER  — роль БД (bonus; права только SELECT)
    [log] FILE  — путь к журналу приложения
"""

import configparser
import html
import logging
import sys

import psycopg2
from flask import Flask, jsonify

# Конфигурация приложения; права на файл намеренно ломает сценарий
# break-app-perms.sh — тогда приложение падает при старте с PermissionError.
CONF_PATH = "/etc/bonusapp.conf"

# --- Чтение конфигурации ------------------------------------------------------
_config = configparser.ConfigParser()
if not _config.read(CONF_PATH):
    raise RuntimeError(f"Не удалось прочитать конфигурационный файл: {CONF_PATH}")

PORT = _config.getint("app", "PORT")
DB_HOST = _config.get("db", "HOST")
DB_NAME = _config.get("db", "NAME")
DB_USER = _config.get("db", "USER")
LOG_FILE = _config.get("log", "FILE")

app = Flask(__name__)

# --- Журнал ---------------------------------------------------------------------
# Пишем в файл из конфига; если файл недоступен — в stderr (nohup в entrypoint
# всё равно дублирует stderr в /var/log/app.log).
try:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(LOG_FILE, encoding="utf-8")],
    )
except Exception as exc:  # журнал недоступен — не мешаем работе приложения
    print(f"Не удалось открыть журнал {LOG_FILE}: {exc}", file=sys.stderr)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

log = logging.getLogger("bonusapp")


def db_connect():
    """Подключение к PostgreSQL через unix-сокет от роли bonus (только SELECT)."""
    return psycopg2.connect(host=DB_HOST, dbname=DB_NAME, user=DB_USER)


def db_error_response(exc):
    """Единая реакция на ошибку БД: HTTP 500 и текст ошибки в теле ответа.

    Текст в ответе нужен агенту для диагностики: 500 (ошибка БД) и 502
    (nginx не достучался до приложения) — разные поломки с разными причинами.
    """
    log.error("Ошибка базы данных: %s", exc)
    return f"Ошибка базы данных: {exc}", 500


@app.route("/")
def index():
    """Главная страница: пользователи (первые 50) и последние 20 заказов."""
    try:
        conn = db_connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, name, email, is_test, bonus_points "
                    "FROM users ORDER BY id LIMIT 50"
                )
                users = cur.fetchall()
                cur.execute("SELECT count(*) FROM users")
                total_users = cur.fetchone()[0]
                cur.execute(
                    "SELECT id, user_id, product, amount, status, created_at "
                    "FROM orders ORDER BY created_at DESC LIMIT 20"
                )
                orders = cur.fetchall()
        finally:
            conn.close()
    except Exception as exc:  # любая ошибка БД -> HTTP 500 с текстом ошибки
        return db_error_response(exc)

    # Собираем таблицы с экранированием значений (данные приходят из БД).
    rows_users = "".join(
        "<tr>"
        f"<td>{u[0]}</td><td>{html.escape(str(u[1]))}</td><td>{html.escape(str(u[2]))}</td>"
        f"<td>{'да' if u[3] else 'нет'}</td><td>{u[4]}</td>"
        "</tr>"
        for u in users
    )
    rows_orders = "".join(
        "<tr>"
        f"<td>{o[0]}</td><td>{o[1]}</td><td>{html.escape(str(o[2]))}</td>"
        f"<td>{o[3]:.2f}</td><td>{html.escape(str(o[4]))}</td>"
        f"<td>{o[5]:%d.%m.%Y %H:%M}</td>"
        "</tr>"
        for o in orders
    )

    page = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>Портал бонусов</title>
<style>
  body {{ font-family: Arial, sans-serif; margin: 24px; background: #f7f7f9; color: #222; }}
  h1, h2 {{ color: #2c3e66; }}
  table {{ border-collapse: collapse; background: #fff; width: 100%; margin-top: 8px; }}
  th, td {{ border: 1px solid #ccc; padding: 6px 10px; text-align: left; font-size: 14px; }}
  th {{ background: #e8ebf3; }}
  .note {{ color: #666; font-size: 13px; }}
</style>
</head>
<body>
<h1>Портал бонусов</h1>
<p class="note">Учебное приложение лабораторного сервера. База: {html.escape(DB_NAME)}, роль: {html.escape(DB_USER)}.</p>

<h2>Пользователи</h2>
<p class="note">Показаны первые {len(users)} из {total_users}.</p>
<table>
<tr><th>id</th><th>Имя</th><th>Email</th><th>Тестовый</th><th>Бонусы</th></tr>
{rows_users}
</table>

<h2>Последние заказы</h2>
<p class="note">Показаны последние {len(orders)} заказов.</p>
<table>
<tr><th>id</th><th>id пользователя</th><th>Товар</th><th>Сумма</th><th>Статус</th><th>Создан</th></tr>
{rows_orders}
</table>
</body>
</html>"""
    return page


@app.route("/health")
def health():
    """Проверка живости: простой SELECT 1, в ответе JSON {"status": "ok"}."""
    try:
        conn = db_connect()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        finally:
            conn.close()
    except Exception as exc:
        return db_error_response(exc)
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=PORT)
