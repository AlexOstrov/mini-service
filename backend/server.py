#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Мини-сервис «Исполнение желаний».

Backend: Python standard library only (http.server + sqlite3).
Frontend: статические файлы из каталога ../frontend.
База данных: wishes.db рядом с этим файлом (backend/).
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import random
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse
from xml.sax.saxutils import escape as xml_escape

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR.parent / "frontend"
DB_PATH = BASE_DIR / "wishes.db"
ENV_PATH = BASE_DIR.parent / ".env"

STATUS_REGISTERED = "зарегистрировано"
STATUS_FORECASTING = "прогнозирование"
STATUS_SOLUTION = "решение"

NAME_MIN, NAME_MAX = 3, 20
WISH_MIN, WISH_MAX = 20, 2000
MAX_BODY_BYTES = 1_000_000

# --- Пользователи, сессии и защита от ботов ---------------------------------

ROLE_USER = "user"
ROLE_ADMIN = "admin"
ROLES = (ROLE_USER, ROLE_ADMIN)

LOGIN_MIN, LOGIN_MAX = 5, 32
PASSWORD_MIN, PASSWORD_MAX = 8, 128
LOGIN_RE = re.compile(r"^[A-Za-zА-Яа-яЁё0-9_.-]+$")

SESSION_COOKIE = "wish_session"
SESSION_TTL_DAYS = 7
SESSION_TTL_SECONDS = SESSION_TTL_DAYS * 24 * 60 * 60

# PBKDF2-HMAC-SHA256 со случайной солью — стандартная библиотека Python.
# Соль хранится рядом с хешем, поэтому одинаковые пароли дают разные хеши.
PASSWORD_ALGO = "pbkdf2_sha256"
PBKDF2_ITERATIONS = 260_000

CAPTCHA_LENGTH = 7
CAPTCHA_TTL_SECONDS = 10 * 60
CAPTCHA_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"
CAPTCHA_DIGITS = "23456789"

# --- LLM / ProxyAPI ---------------------------------------------------------

DAILY_LLM_LIMIT = 5
DEFAULT_PROXYAPI_URL = "https://api.proxyapi.ru/v1/chat/completions"
DEFAULT_LLM_MODEL = "openai/gpt-5-mini"
MIN_SOLUTION_CHARS = 30
MAX_SOLUTION_CHARS = 6000
MAX_LLM_RESPONSE_BYTES = 256_000
DEMO_MODES = ("ok", "empty", "invalid", "error")


def load_dotenv(path: Path) -> None:
    """Простой загрузчик .env без внешних зависимостей.

    Переменные окружения ОС имеют приоритет над значениями из файла.
    Ключ читается только сервером и нигде не выводится.
    """
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


load_dotenv(ENV_PATH)

PROXYAPI_URL = os.environ.get("PROXYAPI_URL", DEFAULT_PROXYAPI_URL).strip() or DEFAULT_PROXYAPI_URL
PROXYAPI_API_KEY = os.environ.get("PROXYAPI_API_KEY", "").strip()
LLM_MODEL = os.environ.get("LLM_MODEL", DEFAULT_LLM_MODEL).strip() or DEFAULT_LLM_MODEL
LLM_MAX_TOKENS = env_int("LLM_MAX_TOKENS", 4000, 64, 8000)
LLM_TIMEOUT = env_int("LLM_TIMEOUT", 60, 5, 300)
LLM_REASONING_EFFORT = os.environ.get("LLM_REASONING_EFFORT", "low").strip().lower()
if LLM_REASONING_EFFORT not in ("", "minimal", "low", "medium", "high"):
    LLM_REASONING_EFFORT = "low"
LLM_DEMO_MODE = os.environ.get("LLM_DEMO_MODE", "off").strip().lower()
if LLM_DEMO_MODE not in DEMO_MODES:
    LLM_DEMO_MODE = "off"


mimetypes.add_type("text/css", ".css")
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("application/json", ".json")
mimetypes.add_type("image/svg+xml", ".svg")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("wishes")


# ---------------------------------------------------------------------------
# База данных
# ---------------------------------------------------------------------------

def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def init_db() -> None:
    with closing(db_connect()) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                login         TEXT    NOT NULL,
                login_norm    TEXT    NOT NULL UNIQUE,
                password_hash TEXT    NOT NULL,
                role          TEXT    NOT NULL DEFAULT 'user'
                                      CHECK (role IN ('user', 'admin')),
                blocked       INTEGER NOT NULL DEFAULT 0
                                      CHECK (blocked IN (0, 1)),
                created_at    TEXT    NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT    PRIMARY KEY,
                user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at TEXT    NOT NULL,
                expires_at TEXT    NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS captchas (
                id         TEXT    PRIMARY KEY,
                code_hash  TEXT    NOT NULL,
                created_at TEXT    NOT NULL,
                expires_at TEXT    NOT NULL,
                used       INTEGER NOT NULL DEFAULT 0
                                   CHECK (used IN (0, 1))
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS wishes (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    INTEGER REFERENCES users(id) ON DELETE SET NULL,
                name       TEXT    NOT NULL,
                wish       TEXT    NOT NULL,
                solution   TEXT,
                status     TEXT    NOT NULL DEFAULT 'зарегистрировано',
                created_at TEXT    NOT NULL,
                updated_at TEXT    NOT NULL
            )
            """
        )
        # Совместимость со старой базой: добавляем владельца, не трогая желания.
        wish_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(wishes)").fetchall()
        }
        if "user_id" not in wish_columns:
            conn.execute("ALTER TABLE wishes ADD COLUMN user_id INTEGER")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS llm_usage (
                day        TEXT    PRIMARY KEY,
                attempts   INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT    NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_wishes_user ON wishes(user_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_captchas_expires ON captchas(expires_at)"
        )
        conn.commit()
    log.info("База данных готова: %s", DB_PATH)


def row_to_dict(row: sqlite3.Row) -> dict:
    return dict(row)


# ---------------------------------------------------------------------------
# Пользователи, пароли и сессии
# ---------------------------------------------------------------------------

class LoginTakenError(Exception):
    """Логин уже зарегистрирован (без учёта регистра)."""


def normalize_login(login: str) -> str:
    return login.strip().casefold()


def validate_login(login: str) -> str | None:
    if not (LOGIN_MIN <= len(login) <= LOGIN_MAX):
        return f"Логин должен содержать от {LOGIN_MIN} до {LOGIN_MAX} символов."
    if not LOGIN_RE.fullmatch(login):
        return (
            "Логин может содержать буквы, цифры, точку, дефис и подчёркивание "
            "(без пробелов)."
        )
    return None


def validate_password(password: str) -> str | None:
    if len(password) < PASSWORD_MIN:
        return f"Пароль должен содержать минимум {PASSWORD_MIN} символов."
    if len(password) > PASSWORD_MAX:
        return f"Пароль должен содержать не более {PASSWORD_MAX} символов."
    if not any(char.isupper() for char in password):
        return "Пароль должен содержать хотя бы одну заглавную букву."
    if not any(
        (not char.isalnum()) and (not char.isspace()) for char in password
    ):
        return "Пароль должен содержать хотя бы один специальный знак."
    return None


def hash_password(password: str, *, iterations: int | None = None) -> str:
    """PBKDF2-HMAC-SHA256 + случайная соль; формат хранит всё необходимое."""
    rounds = iterations or PBKDF2_ITERATIONS
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, rounds
    )
    return f"{PASSWORD_ALGO}${rounds}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, rounds_raw, salt_hex, digest_hex = str(encoded).split("$", 3)
        rounds = int(rounds_raw)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (TypeError, ValueError):
        return False
    if algo != PASSWORD_ALGO or rounds < 1000 or not salt or not expected:
        return False
    actual = hashlib.pbkdf2_hmac(
        "sha256", str(password).encode("utf-8"), salt, rounds
    )
    return hmac.compare_digest(actual, expected)


def user_public(user: dict | sqlite3.Row) -> dict:
    data = dict(user)
    return {
        "id": data["id"],
        "login": data["login"],
        "role": data["role"],
        "blocked": bool(data["blocked"]),
        "created_at": data["created_at"],
    }


def get_user(user_id: int) -> dict | None:
    with closing(db_connect()) as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return row_to_dict(row) if row else None


def get_user_by_login(login: str) -> dict | None:
    with closing(db_connect()) as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE login_norm = ?", (normalize_login(login),)
        ).fetchone()
    return row_to_dict(row) if row else None


def create_user(login: str, password: str) -> tuple[dict, bool]:
    """Создаёт пользователя. Первый зарегистрированный становится админом."""
    login = login.strip()
    normalized = normalize_login(login)
    now = utc_now()
    password_hash = hash_password(password)

    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT 1 FROM users WHERE login_norm = ?", (normalized,)
        ).fetchone()
        if existing:
            conn.rollback()
            raise LoginTakenError
        total = int(conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"])
        role = ROLE_ADMIN if total == 0 else ROLE_USER
        cur = conn.execute(
            "INSERT INTO users (login, login_norm, password_hash, role, blocked, created_at) "
            "VALUES (?, ?, ?, ?, 0, ?)",
            (login, normalized, password_hash, role, now),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return user_public(row), role == ROLE_ADMIN


def list_users() -> list[dict]:
    with closing(db_connect()) as conn:
        rows = conn.execute(
            """
            SELECT u.*, COUNT(w.id) AS wish_count
            FROM users u
            LEFT JOIN wishes w ON w.user_id = u.id
            GROUP BY u.id
            ORDER BY u.id ASC
            """
        ).fetchall()
    result = []
    for row in rows:
        data = user_public(row)
        data["wish_count"] = int(row["wish_count"])
        result.append(data)
    return result


def set_user_blocked(user_id: int, blocked: bool) -> dict | None:
    with closing(db_connect()) as conn:
        conn.execute(
            "UPDATE users SET blocked = ? WHERE id = ?",
            (1 if blocked else 0, user_id),
        )
        if blocked:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.commit()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return user_public(row) if row else None


def make_user_admin(user_id: int) -> dict | None:
    with closing(db_connect()) as conn:
        conn.execute(
            "UPDATE users SET role = ? WHERE id = ?", (ROLE_ADMIN, user_id)
        )
        conn.commit()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return user_public(row) if row else None


def authenticate_user(login: str, password: str) -> tuple[dict | None, str | None]:
    user = get_user_by_login(login)
    if user is None or not verify_password(password, user["password_hash"]):
        return None, "invalid"
    if user["blocked"]:
        return None, "blocked"
    return user_public(user), None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(seconds=SESSION_TTL_SECONDS)
    with closing(db_connect()) as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (utc_now(),))
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, expires_at) "
            "VALUES (?, ?, ?, ?)",
            (
                _token_hash(token),
                user_id,
                now.isoformat(timespec="seconds"),
                expires.isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
    return token


def get_session_user(token: str | None) -> dict | None:
    if not token:
        return None
    now = utc_now()
    with closing(db_connect()) as conn:
        row = conn.execute(
            "SELECT user_id, expires_at FROM sessions WHERE token_hash = ?",
            (_token_hash(token),),
        ).fetchone()
        if row is None:
            return None
        if row["expires_at"] <= now:
            conn.execute(
                "DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),)
            )
            conn.commit()
            return None
        user = conn.execute(
            "SELECT * FROM users WHERE id = ?", (row["user_id"],)
        ).fetchone()
        if user is None:
            conn.execute(
                "DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),)
            )
            conn.commit()
            return None
        if user["blocked"]:
            conn.execute(
                "DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),)
            )
            conn.commit()
            return None
    return user_public(user)


def delete_session(token: str | None) -> None:
    if not token:
        return
    with closing(db_connect()) as conn:
        conn.execute(
            "DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),)
        )
        conn.commit()


def delete_user_sessions(user_id: int) -> None:
    with closing(db_connect()) as conn:
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.commit()


# ---------------------------------------------------------------------------
# Защита от ботов: SVG-капча со смесью букв и цифр
# ---------------------------------------------------------------------------

def generate_captcha_code(length: int = CAPTCHA_LENGTH) -> str:
    length = max(7, int(length))
    letters_count = max(1, length // 2 + 1)
    digits_count = max(1, length - letters_count)
    code = [secrets.choice(CAPTCHA_LETTERS) for _ in range(letters_count)]
    code += [secrets.choice(CAPTCHA_DIGITS) for _ in range(digits_count)]
    random.SystemRandom().shuffle(code)
    return "".join(code)


def _captcha_hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode("utf-8")).hexdigest()


def create_captcha() -> tuple[str, str, int]:
    code = generate_captcha_code()
    captcha_id = secrets.token_urlsafe(18)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(seconds=CAPTCHA_TTL_SECONDS)
    with closing(db_connect()) as conn:
        conn.execute(
            "DELETE FROM captchas WHERE expires_at <= ? OR (used = 1 AND created_at < ?)",
            (
                utc_now(),
                (now - timedelta(hours=1)).isoformat(timespec="seconds"),
            ),
        )
        conn.execute(
            "INSERT INTO captchas (id, code_hash, created_at, expires_at, used) "
            "VALUES (?, ?, ?, ?, 0)",
            (
                captcha_id,
                _captcha_hash(code),
                now.isoformat(timespec="seconds"),
                expires.isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
    return captcha_id, code, CAPTCHA_TTL_SECONDS


def captcha_svg(code: str) -> str:
    width, height = 236, 80
    colors = ["#f8d98c", "#ff9ecb", "#b69cff", "#f6f0ff", "#87f2cc"]
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" '
        'aria-label="Код защиты от ботов">',
        f'<rect width="{width}" height="{height}" rx="14" fill="#160b2c"/>',
    ]
    for _ in range(7):
        x1 = random.randint(0, width)
        y1 = random.randint(0, height)
        x2 = random.randint(0, width)
        y2 = random.randint(0, height)
        color = random.choice(colors)
        parts.append(
            f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" '
            f'stroke="{color}" stroke-opacity="0.22" stroke-width="1.4"/>'
        )
    for _ in range(18):
        cx = random.randint(6, width - 6)
        cy = random.randint(6, height - 6)
        radius = random.randint(1, 3)
        color = random.choice(colors)
        parts.append(
            f'<circle cx="{cx}" cy="{cy}" r="{radius}" fill="{color}" '
            'fill-opacity="0.3"/>'
        )
    letters = list(code)
    step = (width - 42) / len(letters)
    for index, char in enumerate(letters):
        x = 24 + index * step + random.randint(-4, 4)
        y = 54 + random.randint(-7, 7)
        rotate = random.randint(-20, 20)
        color = random.choice(colors)
        parts.append(
            f'<text x="{x:.1f}" y="{y}" fill="{color}" stroke="#0b0418" '
            f'stroke-width="1.2" font-family="Georgia, serif" font-size="36" '
            f'font-weight="700" transform="rotate({rotate} {x:.1f} {y})">'
            f"{xml_escape(char)}</text>"
        )
    parts.append("</svg>")
    return "".join(parts)


def verify_captcha(captcha_id: str, answer: str) -> bool:
    """Проверяет капчу один раз и гасит её при любой попытке."""
    if not captcha_id or not answer:
        return False
    now = utc_now()
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM captchas WHERE id = ?", (captcha_id,)
        ).fetchone()
        if row is None:
            conn.rollback()
            return False
        conn.execute("UPDATE captchas SET used = 1 WHERE id = ?", (captcha_id,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    if row["used"] or row["expires_at"] <= now:
        return False
    return hmac.compare_digest(row["code_hash"], _captcha_hash(answer))


# ---------------------------------------------------------------------------
# Желания пользователей
# ---------------------------------------------------------------------------

def create_wish(name: str, wish: str, user_id: int) -> dict:
    now = utc_now()
    with closing(db_connect()) as conn:
        cur = conn.execute(
            "INSERT INTO wishes (user_id, name, wish, solution, status, created_at, updated_at) "
            "VALUES (?, ?, ?, NULL, ?, ?, ?)",
            (user_id, name, wish, STATUS_REGISTERED, now, now),
        )
        conn.commit()
        row = conn.execute(
            """
            SELECT w.*, u.login AS user_login
            FROM wishes w LEFT JOIN users u ON u.id = w.user_id
            WHERE w.id = ?
            """,
            (cur.lastrowid,),
        ).fetchone()
    return row_to_dict(row)


def get_wish(wish_id: int) -> dict | None:
    with closing(db_connect()) as conn:
        row = conn.execute(
            """
            SELECT w.*, u.login AS user_login
            FROM wishes w LEFT JOIN users u ON u.id = w.user_id
            WHERE w.id = ?
            """,
            (wish_id,),
        ).fetchone()
    return row_to_dict(row) if row else None


def get_wish_for_user(wish_id: int, user: dict) -> dict | None:
    wish = get_wish(wish_id)
    if wish is None:
        return None
    if user["role"] != ROLE_ADMIN and wish["user_id"] != user["id"]:
        return None
    return wish


def list_wishes(user: dict) -> list[dict]:
    with closing(db_connect()) as conn:
        if user["role"] == ROLE_ADMIN:
            rows = conn.execute(
                """
                SELECT w.*, u.login AS user_login
                FROM wishes w LEFT JOIN users u ON u.id = w.user_id
                ORDER BY w.id DESC
                """
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT w.*, u.login AS user_login
                FROM wishes w LEFT JOIN users u ON u.id = w.user_id
                WHERE w.user_id = ?
                ORDER BY w.id DESC
                """,
                (user["id"],),
            ).fetchall()
    return [row_to_dict(row) for row in rows]


def update_wish_status(wish_id: int, status: str, solution: str | None = None) -> None:
    now = utc_now()
    with closing(db_connect()) as conn:
        if solution is None:
            conn.execute(
                "UPDATE wishes SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, wish_id),
            )
        else:
            conn.execute(
                "UPDATE wishes SET status = ?, solution = ?, updated_at = ? WHERE id = ?",
                (status, solution, now, wish_id),
            )
        conn.commit()


# ---------------------------------------------------------------------------
# Дневной лимит обращений к LLM (хранится в SQLite)
# ---------------------------------------------------------------------------

_processing_lock = threading.Lock()
_processing_ids: set[int] = set()


def is_processing(wish_id: int) -> bool:
    with _processing_lock:
        return wish_id in _processing_ids


def mark_processing(wish_id: int) -> bool:
    with _processing_lock:
        if wish_id in _processing_ids:
            return False
        _processing_ids.add(wish_id)
        return True


def unmark_processing(wish_id: int) -> None:
    with _processing_lock:
        _processing_ids.discard(wish_id)


def wish_public(wish: dict) -> dict:
    result = dict(wish)
    result["processing"] = is_processing(wish["id"])
    return result


def today_local() -> str:
    """День лимита считается по локальному времени компьютера."""
    return datetime.now().astimezone().date().isoformat()


def get_llm_used(day: str | None = None) -> int:
    day = day or today_local()
    with closing(db_connect()) as conn:
        row = conn.execute("SELECT attempts FROM llm_usage WHERE day = ?", (day,)).fetchone()
    return int(row["attempts"]) if row else 0


def reserve_llm_attempt() -> tuple[bool, int]:
    """Атомарно резервирует попытку. Неуспешные вызовы тоже расходуют лимит."""
    day = today_local()
    now = utc_now()
    conn = db_connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT attempts FROM llm_usage WHERE day = ?", (day,)).fetchone()
        used = int(row["attempts"]) if row else 0
        if used >= DAILY_LLM_LIMIT:
            conn.rollback()
            return False, used
        if row:
            conn.execute(
                "UPDATE llm_usage SET attempts = attempts + 1, updated_at = ? WHERE day = ?",
                (now, day),
            )
        else:
            conn.execute(
                "INSERT INTO llm_usage (day, attempts, updated_at) VALUES (?, 1, ?)",
                (day, now),
            )
        conn.commit()
        return True, used + 1
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def reset_llm_limit(day: str | None = None) -> None:
    day = day or today_local()
    with closing(db_connect()) as conn:
        conn.execute("DELETE FROM llm_usage WHERE day = ?", (day,))
        conn.commit()


def llm_configured() -> bool:
    return LLM_DEMO_MODE != "off" or bool(PROXYAPI_API_KEY)


def quota_info() -> dict:
    used = get_llm_used()
    return {
        "limit": DAILY_LLM_LIMIT,
        "used": used,
        "remaining": max(0, DAILY_LLM_LIMIT - used),
        "date": today_local(),
        "demo_mode": LLM_DEMO_MODE if LLM_DEMO_MODE != "off" else None,
        "configured": llm_configured(),
    }


# ---------------------------------------------------------------------------
# LLM: ProxyAPI / демо-режим / проверка ответа
# ---------------------------------------------------------------------------

class LLMError(Exception):
    """Безопасная ошибка LLM: текст можно писать в лог, ключ сюда не попадает."""


LLM_INTROS = (
    "{name}, звёзды услышали ваше желание и уже вплели его в небесную карту. "
    "Вот маршрут, который поможет превратить мечту в реальность.",
    "{name}, ваше желание попало в Книгу исполнений. Держите план, сотканный "
    "из лунного света и вполне земных шагов.",
    "{name}, для вашего желания открылось окно возможностей. Сделаем из него "
    "дверь — шаг за шагом.",
    "{name}, небесная мастерская приняла ваш запрос. Волшебство любит точность, "
    "поэтому вот подробный план действий.",
)

LLM_STEPS = (
    "Сформулируйте первый маленький шаг к мечте «{short}» и назначьте точную дату — "
    "например, ближайшую субботу.",
    "Найдите одного союзника: расскажите о желании человеку, который умеет "
    "поддерживать, и попросите его спрашивать о вашем прогрессе раз в неделю.",
    "Заведите «звёздный дневник»: каждые семь дней записывайте три действия, "
    "которые приблизили вас к цели.",
    "Найдите главное препятствие и уменьшите его: выпишите, что мешает сильнее "
    "всего, и придумайте один способ ослабить это влияние уже на этой неделе.",
    "Разбейте большое желание на три этапа и отметьте для каждого понятный "
    "результат, который можно проверить.",
    "Проверьте ресурсы: время, знания, деньги и энергию. Решите, что вы готовы "
    "вложить в первые тридцать дней, а о чём попросите помощи.",
    "Устройте «день чуда»: выделите два часа без отвлечений и посвятите их "
    "только этому желанию.",
    "Найдите пример: человека, который уже получил похожий результат, и выпишите "
    "три вещи, которые можно повторить.",
    "Придумайте маленький ритуал удачи — например, каждое утро одну минуту "
    "представлять результат и делать одно конкретное действие.",
    "Создайте напоминание в календаре на каждую неделю: пусть звёзды и календарь "
    "работают вместе.",
)

LLM_TIPS = (
    "Подсказка звёзд: не ждите идеального момента — начните с шага, который "
    "займёт не больше пятнадцати минут. ✦",
    "Подсказка звёзд: произносите желание вслух хотя бы раз в день — так оно "
    "становится яснее и ближе. ✧",
    "Подсказка звёзд: благодарите себя за каждый маленький шаг. Волшебство растёт "
    "там, где его замечают. ✨",
    "Подсказка звёзд: если план кажется огромным, уменьшите его до одного действия "
    "на сегодня. Этого достаточно, чтобы начать. ✦",
)

LLM_SYSTEM_PROMPT = (
    "Ты — мудрый наставник сервиса «Исполнение желаний». Отвечай по-русски. "
    "Верни ТОЛЬКО валидный JSON-объект без markdown и без текста вокруг него. "
    'Формат: {"solution": "подробный план исполнения желания"}. '
    "В поле solution должен быть содержательный текст: короткое вступление и "
    "4–6 пронумерованных практичных шагов, абзацы можно разделять \\n\\n. "
    "Длина solution — от 300 до 3500 символов. Не добавляй другие поля."
)


def build_llm_prompt(name: str, wish: str) -> str:
    """Основной пользовательский промпт (по требованию задания)."""
    return f"Для {name} расскажи как исполнить желание: {wish}"


def generate_llm_stub(prompt: str, name: str, wish: str) -> str:
    """Локальный текст для демо-режима ok (без обращения к платному API)."""
    del prompt
    short = wish if len(wish) <= 160 else wish[:157].rstrip() + "…"
    intro = random.choice(LLM_INTROS).format(name=name)
    steps = random.sample(LLM_STEPS, k=4)
    numbered = "\n".join(
        f"{number}. {step.format(short=short, name=name)}"
        for number, step in enumerate(steps, start=1)
    )
    tip = random.choice(LLM_TIPS)
    return f"{intro}\n\nМаршрут исполнения:\n{numbered}\n\n{tip}"


def _demo_llm_content(name: str, wish: str, prompt: str) -> str:
    """Демонстрационные ответы. Платные запросы не выполняются."""
    time.sleep(random.uniform(0.7, 1.3))
    if LLM_DEMO_MODE == "ok":
        solution = generate_llm_stub(prompt, name, wish)
        return json.dumps({"solution": solution}, ensure_ascii=False)
    if LLM_DEMO_MODE == "empty":
        return ""
    if LLM_DEMO_MODE == "invalid":
        # Валидный JSON, но без обязательного поля solution.
        return '{"unexpected": "поле", "answer": "это не тот формат"}'
    if LLM_DEMO_MODE == "error":
        raise LLMError("демо-режим: имитация ошибки ProxyAPI")
    raise LLMError("неизвестный демо-режим")


def is_reasoning_model(model: str) -> bool:
    """Определяет модели, которым полезно ограничить бюджет рассуждений."""
    name = (model or "").lower()
    return (
        name.startswith(("openai/gpt-5", "openai/o1", "openai/o3", "openai/o4", "o1", "o3", "o4"))
        or "reasoning" in name
    )


def _call_proxyapi(name: str, wish: str) -> str:
    """Один запрос к ProxyAPI. Без автоматических повторов."""
    if not PROXYAPI_API_KEY:
        raise LLMError("ключ ProxyAPI не настроен")

    prompt = build_llm_prompt(name, wish)
    payload = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": LLM_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": prompt + '\n\nВерни строго JSON: {"solution": "..."}',
            },
        ],
        "temperature": 0.6,
        "max_tokens": LLM_MAX_TOKENS,
        "response_format": {"type": "json_object"},
    }

    # У рассуждающих моделей скрытые reasoning-токены входят в общий лимит
    # вывода. Для простого текстового плана достаточно низкого уровня.
    if LLM_REASONING_EFFORT and is_reasoning_model(LLM_MODEL):
        payload["reasoning_effort"] = LLM_REASONING_EFFORT

    request = urllib.request.Request(
        PROXYAPI_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {PROXYAPI_API_KEY}",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=LLM_TIMEOUT) as response:
            raw = response.read(MAX_LLM_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        safe_code = exc.code
        try:
            exc.read(8192)
        except Exception:
            pass
        finally:
            exc.close()
        raise LLMError(f"ProxyAPI вернул HTTP {safe_code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise LLMError("сетевая ошибка или таймаут ProxyAPI") from None

    if len(raw) > MAX_LLM_RESPONSE_BYTES:
        raise LLMError("слишком большой ответ ProxyAPI")

    try:
        envelope = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise LLMError("ProxyAPI вернул некорректный JSON-конверт") from None

    if not isinstance(envelope, dict):
        raise LLMError("неожиданная структура ответа ProxyAPI")
    if envelope.get("error"):
        raise LLMError("ProxyAPI сообщил об ошибке")

    try:
        choice = envelope["choices"][0]
        content = choice["message"]["content"]
        finish_reason = choice.get("finish_reason")
    except (KeyError, IndexError, TypeError):
        raise LLMError("в ответе ProxyAPI нет choices[0].message.content") from None

    usage = envelope.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    prompt_tokens = usage.get("prompt_tokens")
    completion_tokens = usage.get("completion_tokens")
    details = usage.get("completion_tokens_details")
    reasoning_tokens = details.get("reasoning_tokens") if isinstance(details, dict) else None

    if not isinstance(content, str):
        raise LLMError("модель вернула не текстовый content")

    if finish_reason == "content_filter":
        log.warning(
            "ProxyAPI: ответ заблокирован фильтром (completion=%s, reasoning=%s)",
            completion_tokens, reasoning_tokens,
        )
        raise LLMError("ответ модели заблокирован фильтром: content_filter")

    if finish_reason == "length":
        log.warning(
            "ProxyAPI: ответ оборван по лимиту (max_tokens=%s, prompt=%s, "
            "completion=%s, reasoning=%s)",
            LLM_MAX_TOKENS, prompt_tokens, completion_tokens, reasoning_tokens,
        )
        # Если модель успела закончить корректный JSON прямо на границе лимита,
        # ответ можно принять. Иначе — это действительно обрыв.
        if extract_solution(content) is None:
            raise LLMError(
                "ответ модели не завершён: length "
                f"(completion_tokens={completion_tokens}, "
                f"reasoning_tokens={reasoning_tokens})"
            )

    log.info(
        "ProxyAPI: токены — prompt=%s, completion=%s, reasoning=%s",
        prompt_tokens, completion_tokens, reasoning_tokens,
    )
    return content


def call_llm(name: str, wish: str) -> str:
    if LLM_DEMO_MODE != "off":
        return _demo_llm_content(name, wish, build_llm_prompt(name, wish))
    return _call_proxyapi(name, wish)


def extract_solution(content: str) -> str | None:
    """Серверная проверка JSON-ответа модели.

    Возвращает текст решения или None, если ответ пустой/невалидный.
    """
    if not isinstance(content, str):
        return None
    text = content.strip()
    if not text:
        return None

    # На случай, если модель всё же обернула JSON в markdown-блок.
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None

    if not isinstance(data, dict):
        return None
    solution = data.get("solution")
    if not isinstance(solution, str):
        return None
    solution = solution.strip()
    if len(solution) < MIN_SOLUTION_CHARS:
        return None
    if len(solution) > MAX_SOLUTION_CHARS:
        solution = solution[:MAX_SOLUTION_CHARS].rstrip() + "…"
    return solution


def process_wish(wish_id: int) -> None:
    """Обработка желания. Повторный запуск обновляет ту же запись в БД."""
    if not mark_processing(wish_id):
        return
    try:
        wish = get_wish(wish_id)
        if not wish:
            return
        if wish["status"] == STATUS_SOLUTION and wish["solution"]:
            return

        # Статус «прогнозирование» означает: заявка принята, ответа модели ещё нет.
        # Он же остаётся, если модели не настроена, исчерпан лимит или ответ пуст.
        update_wish_status(wish_id, STATUS_FORECASTING)

        if not llm_configured():
            log.warning(
                "Желание №%s: LLM не настроена (нет ключа и демо-режим выключен).",
                wish_id,
            )
            return

        allowed, attempt_number = reserve_llm_attempt()
        if not allowed:
            log.warning(
                "Желание №%s: дневной лимит LLM исчерпан (%s/%s), вызов не выполняется.",
                wish_id, DAILY_LLM_LIMIT, DAILY_LLM_LIMIT,
            )
            return

        mode = LLM_DEMO_MODE if LLM_DEMO_MODE != "off" else "proxyapi"
        log.info(
            "LLM-запрос: желание №%s, попытка %s/%s, модель=%s, режим=%s",
            wish_id, attempt_number, DAILY_LLM_LIMIT, LLM_MODEL, mode,
        )

        started = time.monotonic()
        try:
            content = call_llm(wish["name"], wish["wish"])
        except LLMError as exc:
            log.warning("Желание №%s: модель не ответила — %s", wish_id, exc)
            update_wish_status(wish_id, STATUS_FORECASTING)
            return

        solution = extract_solution(content)
        if solution is None:
            log.warning(
                "Желание №%s: пустой или некорректный JSON-ответ модели "
                "(content=%s символов), статус остаётся «прогнозирование».",
                wish_id, len(content or ""),
            )
            update_wish_status(wish_id, STATUS_FORECASTING)
            return

        update_wish_status(wish_id, STATUS_SOLUTION, solution)
        log.info(
            "Желание №%s: решение получено и сохранено (%s символов, %.1f с).",
            wish_id, len(solution), time.monotonic() - started,
        )
    except Exception:  # noqa: BLE001 - фоновый поток не должен падать молча
        log.exception("Не удалось обработать желание №%s", wish_id)
        try:
            update_wish_status(wish_id, STATUS_FORECASTING)
        except Exception:
            log.exception("Не удалось обновить статус желания №%s", wish_id)
    finally:
        unmark_processing(wish_id)


# ---------------------------------------------------------------------------
# HTTP-сервер
# ---------------------------------------------------------------------------

class WishHandler(BaseHTTPRequestHandler):
    server_version = "WishService/2.0"
    sys_version = ""

    # -- ответы и общие помощники ------------------------------------------
    def send_json(
        self, payload: dict, status: int = 200, cookies: tuple[str, ...] = ()
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for cookie in cookies:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def send_api_error(self, status: int, message: str) -> None:
        self.send_json({"error": message}, status)

    def serve_file(self, relative_path: str) -> None:
        relative_path = unquote(relative_path)
        try:
            target = (FRONTEND_DIR / relative_path).resolve()
            target.relative_to(FRONTEND_DIR.resolve())
        except (ValueError, OSError):
            self.send_api_error(404, "Файл не найден.")
            return

        if not target.is_file():
            self.send_api_error(404, "Файл не найден.")
            return

        mime, _ = mimetypes.guess_type(str(target))
        mime = mime or "application/octet-stream"
        if mime.startswith("text/") or mime in ("application/javascript", "application/json"):
            charset = "; charset=utf-8"
        else:
            charset = ""

        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime + charset)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def get_session_token(self) -> str | None:
        header = self.headers.get("Cookie", "")
        if not header:
            return None
        cookie = SimpleCookie()
        try:
            cookie.load(header)
        except CookieError:
            return None
        morsel = cookie.get(SESSION_COOKIE)
        return morsel.value if morsel else None

    def current_user(self) -> dict | None:
        return get_session_user(self.get_session_token())

    def require_user(self) -> dict | None:
        user = self.current_user()
        if user is None:
            self.send_api_error(401, "Требуется авторизация.")
        return user

    def require_admin(self) -> dict | None:
        user = self.require_user()
        if user is None:
            return None
        if user["role"] != ROLE_ADMIN:
            self.send_api_error(403, "Недостаточно прав: нужен статус администратора.")
            return None
        return user

    def read_json_body(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.send_api_error(400, "Некорректная длина запроса.")
            return None
        if length <= 0 or length > MAX_BODY_BYTES:
            self.send_api_error(400, "Пустой или слишком большой запрос.")
            return None
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.send_api_error(400, "Некорректные данные запроса.")
            return None
        if not isinstance(payload, dict):
            self.send_api_error(400, "Некорректные данные запроса.")
            return None
        return payload

    @staticmethod
    def text_field(payload: dict, name: str) -> str:
        value = payload.get(name, "")
        return value if isinstance(value, str) else ""

    @staticmethod
    def session_cookie(token: str) -> str:
        return (
            f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; "
            f"Max-Age={SESSION_TTL_SECONDS}"
        )

    @staticmethod
    def cleared_session_cookie() -> str:
        return (
            f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
        )

    # -- аутентификация ----------------------------------------------------
    def handle_register(self) -> None:
        payload = self.read_json_body()
        if payload is None:
            return

        login = self.text_field(payload, "login").strip()
        password = self.text_field(payload, "password")
        captcha_id = self.text_field(payload, "captcha_id").strip()
        captcha_answer = self.text_field(payload, "captcha").strip()

        error = validate_login(login)
        if error:
            self.send_api_error(400, error)
            return
        error = validate_password(password)
        if error:
            self.send_api_error(400, error)
            return
        if len(captcha_answer) < CAPTCHA_LENGTH:
            self.send_api_error(
                400,
                f"Код защиты от ботов должен содержать не менее "
                f"{CAPTCHA_LENGTH} символов.",
            )
            return
        if not verify_captcha(captcha_id, captcha_answer):
            self.send_api_error(
                400,
                "Неверный или устаревший код защиты от ботов. Обновите картинку.",
            )
            return

        try:
            user, is_first = create_user(login, password)
        except LoginTakenError:
            self.send_api_error(409, "Логин уже занят. Выберите другой.")
            return
        except Exception:  # noqa: BLE001
            log.exception("Ошибка создания пользователя")
            self.send_api_error(500, "Не удалось создать пользователя.")
            return

        token = create_session(user["id"])
        log.info(
            "Пользователь %s зарегистрирован (id=%s, роль=%s, первый=%s)",
            user["login"], user["id"], user["role"], is_first,
        )
        self.send_json(
            {
                "user": user,
                "first_user_admin": is_first,
                "message": "Аккаунт создан.",
            },
            status=201,
            cookies=(self.session_cookie(token),),
        )

    def handle_login(self) -> None:
        payload = self.read_json_body()
        if payload is None:
            return
        login = self.text_field(payload, "login").strip()
        password = self.text_field(payload, "password")
        if not login or not password:
            self.send_api_error(400, "Введите логин и пароль.")
            return

        user, reason = authenticate_user(login, password)
        if user is None:
            if reason == "blocked":
                self.send_api_error(
                    403, "Пользователь заблокирован администратором портала."
                )
            else:
                self.send_api_error(401, "Неверный логин или пароль.")
            return

        token = create_session(user["id"])
        log.info("Пользователь %s вошёл в портал (id=%s)", user["login"], user["id"])
        self.send_json(
            {"user": user},
            cookies=(self.session_cookie(token),),
        )

    def handle_logout(self) -> None:
        token = self.get_session_token()
        user = get_session_user(token)
        delete_session(token)
        if user:
            log.info("Пользователь %s вышел из портала", user["login"])
        self.send_json({"ok": True}, cookies=(self.cleared_session_cookie(),))

    # -- GET ---------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path

        if path in ("/", "/index.html"):
            self.serve_file("index.html")
            return

        if path == "/api/health":
            self.send_json({"ok": True, "service": "Исполнение желаний"})
            return

        if path == "/api/auth/me":
            self.send_json({"user": self.current_user()})
            return

        if path == "/api/captcha":
            captcha_id, code, ttl = create_captcha()
            with closing(db_connect()) as conn:
                users_count = int(
                    conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
                )
            self.send_json(
                {
                    "captcha": {
                        "id": captcha_id,
                        "image": captcha_svg(code),
                        "length": CAPTCHA_LENGTH,
                        "ttl": ttl,
                    },
                    "first_user": users_count == 0,
                    "users_count": users_count,
                }
            )
            return

        if path == "/api/wishes":
            user = self.require_user()
            if user is None:
                return
            self.send_json({
                "wishes": [wish_public(wish) for wish in list_wishes(user)],
                "quota": quota_info(),
                "viewer": user,
            })
            return

        if path == "/api/quota":
            user = self.require_user()
            if user is None:
                return
            self.send_json({"quota": quota_info(), "viewer": user})
            return

        if path == "/api/admin/users":
            admin = self.require_admin()
            if admin is None:
                return
            self.send_json({"users": list_users(), "viewer": admin})
            return

        if path.startswith("/api/wishes/"):
            user = self.require_user()
            if user is None:
                return
            raw_id = path[len("/api/wishes/"):].strip("/")
            try:
                wish_id = int(raw_id)
            except ValueError:
                self.send_api_error(404, "Желание не найдено.")
                return
            wish = get_wish_for_user(wish_id, user)
            if wish is None:
                self.send_api_error(404, "Желание не найдено.")
            else:
                self.send_json({"wish": wish_public(wish)})
            return

        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        if path.startswith("/static/"):
            self.serve_file(path[len("/static/"):])
            return

        # Небольшой запас: прямые ссылки вида /styles.css и /app.js.
        if path in ("/styles.css", "/app.js"):
            self.serve_file(path.lstrip("/"))
            return

        self.send_api_error(404, "Страница не найдена.")

    # -- POST --------------------------------------------------------------
    def handle_retry(self, path: str) -> None:
        prefix = "/api/wishes/"
        if not path.startswith(prefix) or not path.endswith("/retry"):
            self.send_api_error(404, "Метод не найден.")
            return

        user = self.require_user()
        if user is None:
            return

        raw_id = path[len(prefix):-len("/retry")].strip("/")
        try:
            wish_id = int(raw_id)
        except ValueError:
            self.send_api_error(404, "Желание не найдено.")
            return

        wish = get_wish_for_user(wish_id, user)
        if wish is None:
            self.send_api_error(404, "Желание не найдено.")
            return
        if wish["status"] == STATUS_SOLUTION and wish["solution"]:
            self.send_api_error(409, "Решение по этому желанию уже получено.")
            return
        if is_processing(wish_id):
            self.send_api_error(409, "Желание уже обрабатывается.")
            return
        if not llm_configured():
            self.send_api_error(
                503,
                "LLM не настроена: добавьте ключ ProxyAPI в .env и перезапустите сервис.",
            )
            return
        if get_llm_used() >= DAILY_LLM_LIMIT:
            self.send_api_error(
                429,
                f"Дневной лимит обращений к LLM исчерпан ({DAILY_LLM_LIMIT} попыток). "
                "Заявка сохранена, повтор можно выполнить завтра.",
            )
            return

        log.info("Желание №%s: запрошен ручной повтор обработки", wish_id)
        threading.Thread(target=process_wish, args=(wish_id,), daemon=True).start()

        fresh = get_wish(wish_id) or wish
        self.send_json(
            {"wish": wish_public(fresh), "quota": quota_info()},
            status=202,
        )

    def handle_admin_user_action(self, path: str) -> None:
        admin = self.require_admin()
        if admin is None:
            return
        match = re.fullmatch(
            r"/api/admin/users/(\d+)/(block|unblock|make-admin)", path
        )
        if match is None:
            self.send_api_error(404, "Метод не найден.")
            return
        user_id = int(match.group(1))
        action = match.group(2)
        target = get_user(user_id)
        if target is None:
            self.send_api_error(404, "Пользователь не найден.")
            return
        if action in ("block", "unblock") and user_id == admin["id"]:
            self.send_api_error(400, "Нельзя заблокировать самого себя.")
            return

        if action == "block":
            updated = set_user_blocked(user_id, True)
            log.info(
                "Администратор %s заблокировал пользователя %s",
                admin["login"], target["login"],
            )
        elif action == "unblock":
            updated = set_user_blocked(user_id, False)
            log.info(
                "Администратор %s разблокировал пользователя %s",
                admin["login"], target["login"],
            )
        else:
            updated = make_user_admin(user_id)
            log.info(
                "Администратор %s назначил пользователя %s администратором",
                admin["login"], target["login"],
            )

        if updated is None:
            self.send_api_error(404, "Пользователь не найден.")
            return
        self.send_json({"user": updated, "viewer": admin})

    def handle_create_wish(self) -> None:
        user = self.require_user()
        if user is None:
            return

        payload = self.read_json_body()
        if payload is None:
            return

        name = self.text_field(payload, "name").strip()
        wish = self.text_field(payload, "wish").strip()

        if not (NAME_MIN <= len(name) <= NAME_MAX):
            self.send_api_error(400, f"Имя должно содержать от {NAME_MIN} до {NAME_MAX} символов.")
            return
        if not (WISH_MIN <= len(wish) <= WISH_MAX):
            self.send_api_error(
                400, f"Желание должно содержать от {WISH_MIN} до {WISH_MAX} символов."
            )
            return

        try:
            wish_row = create_wish(name, wish, user["id"])
        except Exception:  # noqa: BLE001
            log.exception("Ошибка сохранения желания в БД")
            self.send_api_error(500, "Не удалось сохранить желание в базе данных.")
            return

        log.info(
            "Желание №%s сохранено (пользователь: %s, имя: %s)",
            wish_row["id"], user["login"], name,
        )
        self.send_json(
            {"wish": wish_public(wish_row), "quota": quota_info()},
            status=201,
        )

        threading.Thread(target=process_wish, args=(wish_row["id"],), daemon=True).start()

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path

        if path == "/api/auth/register":
            self.handle_register()
            return
        if path == "/api/auth/login":
            self.handle_login()
            return
        if path == "/api/auth/logout":
            self.handle_logout()
            return
        if path == "/api/wishes":
            self.handle_create_wish()
            return
        if path.startswith("/api/admin/users/"):
            self.handle_admin_user_action(path)
            return
        if path.startswith("/api/wishes/"):
            self.handle_retry(path)
            return

        self.send_api_error(404, "Метод не найден.")

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        log.info("%s %s", self.client_address[0], fmt % args)


# ---------------------------------------------------------------------------
# Запуск
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Мини-сервис «Исполнение желаний»")
    parser.add_argument(
        "--host", default=os.environ.get("WISH_HOST", "127.0.0.1"),
        help="Хост (по умолчанию 127.0.0.1)",
    )
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("WISH_PORT", "8000")),
        help="Порт (по умолчанию 8000)",
    )
    parser.add_argument("--open", action="store_true", help="Открыть браузер после запуска")
    return parser.parse_args()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    args = parse_args()

    if not (FRONTEND_DIR / "index.html").is_file():
        print(f"Ошибка: не найден фронтенд {FRONTEND_DIR / 'index.html'}")
        raise SystemExit(1)

    init_db()

    try:
        server = ThreadingHTTPServer((args.host, args.port), WishHandler)
    except OSError as exc:
        print(f"Не удалось запустить сервер на {args.host}:{args.port}: {exc}")
        print("Возможно, порт занят. Укажите другой: python backend\\server.py --port 8001")
        raise SystemExit(1) from exc

    display_host = "localhost" if args.host in ("127.0.0.1", "0.0.0.0") else args.host
    url = f"http://{display_host}:{args.port}/"
    print()
    print("  ✦  Исполнение желаний  ✦")
    print(f"  Сервер:      {url}")
    print(f"  База данных: {DB_PATH}")
    print("  Остановка:   Ctrl+C")
    print()

    if args.open:
        threading.Timer(0.7, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nСервис остановлен.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
