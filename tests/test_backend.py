# -*- coding: utf-8 -*-
"""Unit/API-тесты backend портала «Исполнение желаний».

Тесты запускаются на изолированной копии backend/server.py и frontend/ во
временном каталоге. Живая база backend/wishes.db не используется.
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import logging
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMP_ROOT = Path(tempfile.mkdtemp(prefix="wishes-backend-tests-"))
(TEMP_ROOT / "backend").mkdir(parents=True, exist_ok=True)
shutil.copy2(ROOT / "backend" / "server.py", TEMP_ROOT / "backend" / "server.py")
shutil.copytree(ROOT / "frontend", TEMP_ROOT / "frontend")

_spec = importlib.util.spec_from_file_location(
    "wishes_server_under_test", TEMP_ROOT / "backend" / "server.py"
)
assert _spec and _spec.loader
app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(app)

PRODUCTION_PBKDF2_ITERATIONS = app.PBKDF2_ITERATIONS
app.PBKDF2_ITERATIONS = 2_000  # ускоряем тесты, формат хеша тот же
app.LLM_DEMO_MODE = "ok"
app.log.setLevel(logging.CRITICAL)

VALID_PASSWORD = "WishStar!2026"
HTTP_HOST = "127.0.0.1"
HTTP_PORT = 0
HTTP_SERVER: ThreadingHTTPServer | None = None
HTTP_THREAD: threading.Thread | None = None


def fast_demo_llm(name: str, wish: str, prompt: str) -> str:
    del name, wish, prompt
    return json.dumps(
        {"solution": "Тестовый план исполнения желания. " + "Шаг к мечте. " * 12},
        ensure_ascii=False,
    )


app._demo_llm_content = fast_demo_llm


def setUpModule() -> None:
    global HTTP_SERVER, HTTP_THREAD, HTTP_PORT
    HTTP_SERVER = ThreadingHTTPServer((HTTP_HOST, 0), app.WishHandler)
    HTTP_SERVER.daemon_threads = True
    HTTP_PORT = HTTP_SERVER.server_address[1]
    HTTP_THREAD = threading.Thread(target=HTTP_SERVER.serve_forever, daemon=True)
    HTTP_THREAD.start()


def tearDownModule() -> None:
    if HTTP_SERVER is not None:
        HTTP_SERVER.shutdown()
        HTTP_SERVER.server_close()
    shutil.rmtree(TEMP_ROOT, ignore_errors=True)


class Response:
    def __init__(self, status: int, body: bytes, headers):
        self.status = status
        self.body = body
        self.headers = headers
        try:
            self.json = json.loads(body.decode("utf-8")) if body else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.json = {}


class Client:
    def __init__(self) -> None:
        self.cookie: str | None = None

    def _store_cookie(self, header: str) -> None:
        parsed = SimpleCookie()
        try:
            parsed.load(header)
        except Exception:
            return
        morsel = parsed.get(app.SESSION_COOKIE)
        if morsel is None:
            return
        if morsel.value:
            self.cookie = f"{app.SESSION_COOKIE}={morsel.value}"
        else:
            self.cookie = None

    def request(self, method: str, path: str, payload: dict | None = None) -> Response:
        body = None
        headers: dict[str, str] = {}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(body))
        if self.cookie:
            headers["Cookie"] = self.cookie

        conn = http.client.HTTPConnection(HTTP_HOST, HTTP_PORT, timeout=15)
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read()
            set_cookies = response.msg.get_all("Set-Cookie") or []
            for header in set_cookies:
                self._store_cookie(header)
            return Response(response.status, raw, response.msg)
        finally:
            conn.close()

    def get(self, path: str) -> Response:
        return self.request("GET", path)

    def post(self, path: str, payload: dict | None = None) -> Response:
        return self.request("POST", path, payload)


def extract_captcha_code(image: str) -> str:
    chars = re.findall(r"<text[^>]*>([^<]+)</text>", image)
    code = "".join(chars)
    if not code:
        raise AssertionError("В SVG-капче не найден код")
    return code


def get_captcha(client: Client) -> tuple[str, str]:
    response = client.get("/api/captcha")
    if response.status != 200:
        raise AssertionError(f"GET /api/captcha: {response.status} {response.body!r}")
    captcha = response.json["captcha"]
    return captcha["id"], extract_captcha_code(captcha["image"])


def register(
    client: Client, login: str, password: str = VALID_PASSWORD
) -> Response:
    captcha_id, code = get_captcha(client)
    return client.post(
        "/api/auth/register",
        {
            "login": login,
            "password": password,
            "captcha_id": captcha_id,
            "captcha": code,
        },
    )


def login(client: Client, login_name: str, password: str = VALID_PASSWORD) -> Response:
    return client.post(
        "/api/auth/login", {"login": login_name, "password": password}
    )


class BaseDBTest(unittest.TestCase):
    def setUp(self) -> None:
        self.db_path = TEMP_ROOT / "backend" / f"{self._testMethodName}-{time.time_ns()}.db"
        app.DB_PATH = self.db_path
        app.init_db()
        app.reset_llm_limit()
        with app._processing_lock:
            app._processing_ids.clear()
        self.client = Client()

    def tearDown(self) -> None:
        with app._processing_lock:
            app._processing_ids.clear()

    def wait_wish(
        self,
        client: Client,
        wish_id: int,
        status: str | None = None,
        timeout: float = 5.0,
    ) -> dict:
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            response = client.get(f"/api/wishes/{wish_id}")
            if response.status == 200:
                wish = response.json["wish"]
                last = wish
                if not wish.get("processing"):
                    if status is None or wish["status"] == status:
                        return wish
                    if status == app.STATUS_FORECASTING and wish["status"] == app.STATUS_FORECASTING:
                        return wish
            time.sleep(0.02)
        raise AssertionError(f"Желание №{wish_id} не достигло статуса {status}: {last}")

    def wait_all_processed(self, client: Client, timeout: float = 5.0) -> list[dict]:
        deadline = time.time() + timeout
        last: list[dict] = []
        while time.time() < deadline:
            response = client.get("/api/wishes")
            self.assertEqual(response.status, 200, response.body)
            last = response.json["wishes"]
            if (
                last
                and all(not item.get("processing") for item in last)
                and all(
                    item["status"] in (app.STATUS_FORECASTING, app.STATUS_SOLUTION)
                    for item in last
                )
            ):
                return last
            time.sleep(0.02)
        raise AssertionError(f"Не все желания обработаны: {last}")


class PureFunctionTests(BaseDBTest):
    def test_production_password_hash_is_strong(self) -> None:
        self.assertGreaterEqual(PRODUCTION_PBKDF2_ITERATIONS, 200_000)

    def test_password_hash_uses_random_salt_and_verifies(self) -> None:
        first = app.hash_password(VALID_PASSWORD)
        second = app.hash_password(VALID_PASSWORD)
        self.assertNotEqual(first, second)
        self.assertTrue(first.startswith("pbkdf2_sha256$"))
        self.assertNotIn(VALID_PASSWORD, first)
        self.assertTrue(app.verify_password(VALID_PASSWORD, first))
        self.assertTrue(app.verify_password(VALID_PASSWORD, second))
        self.assertFalse(app.verify_password("WrongPass!1", first))
        self.assertFalse(app.verify_password(VALID_PASSWORD, "broken"))
        self.assertFalse(app.verify_password(VALID_PASSWORD, "pbkdf2_sha256$10$zz$zz"))

    def test_login_policy(self) -> None:
        invalid = ["", "abcd", "a" * 33, "with space", "bad/login", "логин!"]
        valid = ["admin", "user_01", "Иван-01", "abc.de", "A" * 5, "B" * 32]
        for value in invalid:
            self.assertIsNotNone(app.validate_login(value), value)
        for value in valid:
            self.assertIsNone(app.validate_login(value), value)

    def test_password_policy(self) -> None:
        invalid = [
            "",
            "Short1!",
            "password1!",
            "PASSWORD123",
            "Password12",
            "A1!" + "x" * 130,
        ]
        for value in invalid:
            self.assertIsNotNone(app.validate_password(value), value)
        for value in ["Password1!", "Пароль!7A", "aB3$5678"]:
            self.assertIsNone(app.validate_password(value), value)

    def test_captcha_is_mixed_and_long_enough(self) -> None:
        for _ in range(40):
            code = app.generate_captcha_code()
            self.assertEqual(len(code), 7)
            self.assertTrue(any(char.isdigit() for char in code))
            self.assertTrue(any(char.isalpha() for char in code))

    def test_captcha_svg_contains_visible_code(self) -> None:
        code = app.generate_captcha_code()
        svg = app.captcha_svg(code)
        self.assertIn("<svg", svg)
        self.assertEqual(extract_captcha_code(svg), code)

    def test_legacy_database_migration_preserves_wishes(self) -> None:
        legacy_path = TEMP_ROOT / "backend" / f"legacy-{time.time_ns()}.db"
        with closing(sqlite3.connect(legacy_path)) as conn:
            conn.execute(
                """
                CREATE TABLE wishes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    wish TEXT NOT NULL,
                    solution TEXT,
                    status TEXT NOT NULL DEFAULT 'зарегистрировано',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "INSERT INTO wishes (name, wish, status, created_at, updated_at) "
                "VALUES ('Старый', 'Старое желание без владельца', 'решение', '2025-01-01T00:00:00+00:00', '2025-01-01T00:00:00+00:00')"
            )
            conn.commit()

        app.DB_PATH = legacy_path
        app.init_db()
        with closing(sqlite3.connect(legacy_path)) as conn:
            info = list(conn.execute("PRAGMA table_info(wishes)"))
            columns = {row[1]: index for index, row in enumerate(info)}
            row = conn.execute("SELECT * FROM wishes").fetchone()
            tables = {
                table_row[0]
                for table_row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        self.assertIn("user_id", columns)
        self.assertIsNotNone(row)
        self.assertIsNone(row[columns["user_id"]])
        self.assertIn("users", tables)

        # Повторный запуск на уже мигрированной базе не должен ничего ломать.
        app.init_db()
        app.init_db()
        with closing(sqlite3.connect(legacy_path)) as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM wishes").fetchone()[0], 1
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 0
            )
        self.assertIn("sessions", tables)
        self.assertIn("captchas", tables)


class AuthApiTests(BaseDBTest):
    def test_health_and_unauthorized_access(self) -> None:
        health = self.client.get("/api/health")
        self.assertEqual(health.status, 200)
        self.assertTrue(health.json["ok"])

        me = self.client.get("/api/auth/me")
        self.assertEqual(me.status, 200)
        self.assertIsNone(me.json["user"])

        for path in ("/api/wishes", "/api/quota", "/api/admin/users"):
            response = self.client.get(path)
            self.assertEqual(response.status, 401, path)

    def test_registration_validation(self) -> None:
        cases = [
            ({"login": "abcd", "password": VALID_PASSWORD}, "от 5"),
            ({"login": " valid login", "password": VALID_PASSWORD}, "без пробелов"),
            ({"login": "validlogin", "password": "Short1!"}, "минимум 8"),
            ({"login": "validlogin", "password": "password1!"}, "заглавную"),
            ({"login": "validlogin", "password": "Password12"}, "специальный"),
        ]
        for payload, expected in cases:
            payload = {**payload, "captcha_id": "missing", "captcha": "AAAAAA1"}
            response = self.client.post("/api/auth/register", payload)
            self.assertEqual(response.status, 400, payload)
            self.assertIn(expected, response.json["error"])

        captcha_id, code = get_captcha(self.client)
        too_short = self.client.post(
            "/api/auth/register",
            {
                "login": "validlogin",
                "password": VALID_PASSWORD,
                "captcha_id": captcha_id,
                "captcha": "A1",
            },
        )
        self.assertEqual(too_short.status, 400)
        self.assertIn("не менее", too_short.json["error"])

    def test_captcha_rejects_wrong_and_is_single_use(self) -> None:
        captcha_id, code = get_captcha(self.client)
        wrong = self.client.post(
            "/api/auth/register",
            {
                "login": "captcha_user",
                "password": VALID_PASSWORD,
                "captcha_id": captcha_id,
                "captcha": "AAAAAA1",
            },
        )
        self.assertEqual(wrong.status, 400)
        self.assertIn("Неверный", wrong.json["error"])

        reused = self.client.post(
            "/api/auth/register",
            {
                "login": "captcha_user",
                "password": VALID_PASSWORD,
                "captcha_id": captcha_id,
                "captcha": code,
            },
        )
        self.assertEqual(reused.status, 400)

    def test_expired_captcha_is_rejected(self) -> None:
        captcha_id, code = get_captcha(self.client)
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")
        with closing(app.db_connect()) as conn:
            conn.execute(
                "UPDATE captchas SET expires_at = ? WHERE id = ?", (past, captcha_id)
            )
            conn.commit()
        response = self.client.post(
            "/api/auth/register",
            {
                "login": "expired_user",
                "password": VALID_PASSWORD,
                "captcha_id": captcha_id,
                "captcha": code,
            },
        )
        self.assertEqual(response.status, 400)

    def test_first_user_admin_then_regular_users(self) -> None:
        first = register(self.client, "AdminUser")
        self.assertEqual(first.status, 201, first.body)
        self.assertEqual(first.json["user"]["role"], app.ROLE_ADMIN)
        self.assertTrue(first.json["first_user_admin"])
        self.assertEqual(self.client.get("/api/auth/me").json["user"]["login"], "AdminUser")

        self.client.post("/api/auth/logout")
        second_client = Client()
        second = register(second_client, "SimpleUser")
        self.assertEqual(second.status, 201, second.body)
        self.assertEqual(second.json["user"]["role"], app.ROLE_USER)
        self.assertFalse(second.json["first_user_admin"])

    def test_duplicate_login_is_case_insensitive(self) -> None:
        self.assertEqual(register(self.client, "CaseAdmin").status, 201)
        self.client.post("/api/auth/logout")

        duplicate = register(self.client, "caseadmin")
        self.assertEqual(duplicate.status, 409)
        self.assertIn("занят", duplicate.json["error"])

    def test_login_is_case_insensitive_and_cookie_is_http_only(self) -> None:
        self.assertEqual(register(self.client, "MixedCase").status, 201)
        self.client.post("/api/auth/logout")
        response = login(self.client, "mixedcase")
        self.assertEqual(response.status, 200, response.body)
        set_cookie = response.headers.get("Set-Cookie", "")
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Lax", set_cookie)
        self.assertIn("Path=/", set_cookie)
        self.assertIn("Max-Age=", set_cookie)
        user = self.client.get("/api/auth/me").json["user"]
        self.assertEqual(user["login"], "MixedCase")

    def test_wrong_password_unknown_login_and_logout(self) -> None:
        self.assertEqual(register(self.client, "AuthUser").status, 201)
        self.client.post("/api/auth/logout")

        wrong = login(self.client, "AuthUser", "WrongPass!1")
        self.assertEqual(wrong.status, 401)
        self.assertEqual(wrong.json["error"], "Неверный логин или пароль.")

        unknown = login(self.client, "nobody")
        self.assertEqual(unknown.status, 401)
        self.assertEqual(unknown.json["error"], "Неверный логин или пароль.")

        self.assertEqual(login(self.client, "AuthUser").status, 200)
        self.assertIsNotNone(self.client.get("/api/auth/me").json["user"])

        logout = self.client.post("/api/auth/logout")
        self.assertEqual(logout.status, 200)
        self.assertIn("Max-Age=0", logout.headers.get("Set-Cookie", ""))
        self.assertIsNone(self.client.get("/api/auth/me").json["user"])
        self.assertEqual(self.client.get("/api/wishes").status, 401)

    def test_expired_session_is_rejected(self) -> None:
        self.assertEqual(register(self.client, "SessionUser").status, 201)
        past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="seconds")
        with closing(app.db_connect()) as conn:
            conn.execute("UPDATE sessions SET expires_at = ?", (past,))
            conn.commit()
        self.assertIsNone(self.client.get("/api/auth/me").json["user"])
        self.assertEqual(self.client.get("/api/wishes").status, 401)

    def test_login_requires_both_fields(self) -> None:
        response = self.client.post("/api/auth/login", {"login": "abc"})
        self.assertEqual(response.status, 400)
        self.assertIn("логин и пароль", response.json["error"])


class WishesApiTests(BaseDBTest):
    def setUp(self) -> None:
        super().setUp()
        self.admin = Client()
        self.user_one = Client()
        self.user_two = Client()
        self.assertEqual(register(self.admin, "AdminWish").status, 201)
        self.assertEqual(register(self.user_one, "UserOne").status, 201)
        self.assertEqual(register(self.user_two, "UserTwo").status, 201)

    def make_wish(self, client: Client, name: str = "Иван", wish: str = "Хочу научиться рисовать акварелью и устроить выставку") -> dict:
        response = client.post("/api/wishes", {"name": name, "wish": wish})
        self.assertEqual(response.status, 201, response.body)
        return response.json["wish"]

    def test_wish_requires_auth_and_valid_fields(self) -> None:
        self.assertEqual(
            Client().post("/api/wishes", {"name": "Иван", "wish": "Длинное желание на двадцать символов"}).status,
            401,
        )
        short_name = self.user_one.post(
            "/api/wishes", {"name": "Ив", "wish": "Достаточно длинное желание для проверки"}
        )
        self.assertEqual(short_name.status, 400)
        short_wish = self.user_one.post(
            "/api/wishes", {"name": "Иван", "wish": "мало"}
        )
        self.assertEqual(short_wish.status, 400)

    def test_user_sees_only_own_wishes_and_admin_sees_all(self) -> None:
        admin_wish = self.make_wish(self.admin, "Админ", "Админ хочет собрать большую библиотеку книг")
        user_wish = self.make_wish(self.user_one, "Пользователь", "Пользователь хочет выучить итальянский язык")

        self.wait_wish(self.admin, admin_wish["id"], app.STATUS_SOLUTION)
        self.wait_wish(self.user_one, user_wish["id"], app.STATUS_SOLUTION)

        own = self.user_one.get("/api/wishes")
        self.assertEqual(own.status, 200)
        self.assertEqual({item["id"] for item in own.json["wishes"]}, {user_wish["id"]})
        self.assertEqual(own.json["viewer"]["role"], app.ROLE_USER)

        admin_list = self.admin.get("/api/wishes")
        self.assertEqual(admin_list.status, 200)
        self.assertEqual(
            {item["id"] for item in admin_list.json["wishes"]},
            {admin_wish["id"], user_wish["id"]},
        )
        by_id = {item["id"]: item for item in admin_list.json["wishes"]}
        self.assertEqual(by_id[user_wish["id"]]["user_login"], "UserOne")

        foreign = self.user_one.get(f"/api/wishes/{admin_wish['id']}")
        self.assertEqual(foreign.status, 404)
        self.assertEqual(self.user_two.get(f"/api/wishes/{user_wish['id']}").status, 404)
        self.assertEqual(self.user_one.post(f"/api/wishes/{admin_wish['id']}/retry").status, 404)

    def test_admin_wish_processing_and_solution(self) -> None:
        wish = self.make_wish(self.admin)
        self.assertNotEqual(wish["status"], app.STATUS_SOLUTION)
        solved = self.wait_wish(self.admin, wish["id"], app.STATUS_SOLUTION)
        self.assertGreaterEqual(len(solved["solution"]), 30)
        self.assertEqual(solved["user_id"], self.admin.get("/api/auth/me").json["user"]["id"])
        quota = self.admin.get("/api/quota").json["quota"]
        self.assertEqual(quota["used"], 1)
        self.assertEqual(quota["limit"], app.DAILY_LLM_LIMIT)

    def test_legacy_wish_without_owner_is_visible_to_admin_only(self) -> None:
        now = app.utc_now()
        with closing(app.db_connect()) as conn:
            cur = conn.execute(
                "INSERT INTO wishes (user_id, name, wish, solution, status, created_at, updated_at) "
                "VALUES (NULL, 'Наследие', 'Желание из старой версии портала без владельца', 'Старое решение', "
                "'решение', ?, ?)",
                (now, now),
            )
            conn.commit()
            legacy_id = cur.lastrowid

        self.assertEqual(self.user_one.get(f"/api/wishes/{legacy_id}").status, 404)
        user_ids = {item["id"] for item in self.user_one.get("/api/wishes").json["wishes"]}
        self.assertNotIn(legacy_id, user_ids)

        admin_response = self.admin.get(f"/api/wishes/{legacy_id}")
        self.assertEqual(admin_response.status, 200)
        self.assertIsNone(admin_response.json["wish"]["user_id"])
        admin_ids = {item["id"] for item in self.admin.get("/api/wishes").json["wishes"]}
        self.assertIn(legacy_id, admin_ids)

    def test_retry_updates_same_wish(self) -> None:
        original_call = app.call_llm
        app.call_llm = lambda name, wish: '{"unexpected": "no solution"}'
        try:
            wish = self.make_wish(self.user_one)
            failed = self.wait_wish(self.user_one, wish["id"], app.STATUS_FORECASTING)
            self.assertIsNone(failed["solution"])
            before_count = len(self.user_one.get("/api/wishes").json["wishes"])

            app.call_llm = original_call
            retry = self.user_one.post(f"/api/wishes/{wish['id']}/retry")
            self.assertEqual(retry.status, 202, retry.body)
            solved = self.wait_wish(self.user_one, wish["id"], app.STATUS_SOLUTION)
            self.assertEqual(solved["id"], wish["id"])
            after_count = len(self.user_one.get("/api/wishes").json["wishes"])
            self.assertEqual(before_count, after_count)

            again = self.user_one.post(f"/api/wishes/{wish['id']}/retry")
            self.assertEqual(again.status, 409)
        finally:
            app.call_llm = original_call

    def test_daily_limit(self) -> None:
        old_limit = app.DAILY_LLM_LIMIT
        app.DAILY_LLM_LIMIT = 2
        app.reset_llm_limit()
        try:
            ids = [self.make_wish(self.user_one, wish=f"Желание для проверки лимита номер {index}")["id"] for index in range(3)]
            processed = self.wait_all_processed(self.user_one)
            statuses = {item["id"]: item["status"] for item in processed}
            self.assertEqual(sum(1 for status in statuses.values() if status == app.STATUS_SOLUTION), 2)
            self.assertEqual(statuses[ids[2]], app.STATUS_FORECASTING)

            quota = self.user_one.get("/api/quota").json["quota"]
            self.assertEqual(quota["used"], 2)
            self.assertEqual(quota["remaining"], 0)

            retry = self.user_one.post(f"/api/wishes/{ids[2]}/retry")
            self.assertEqual(retry.status, 429)

            fourth = self.make_wish(self.user_one, wish="Четвёртое желание после исчерпания дневного лимита")
            self.assertEqual(fourth["status"], app.STATUS_REGISTERED)
            failed = self.wait_wish(self.user_one, fourth["id"], app.STATUS_FORECASTING)
            self.assertIsNone(failed["solution"])
        finally:
            app.DAILY_LLM_LIMIT = old_limit

    def test_wish_validation_boundaries(self) -> None:
        ok_name = "А" * 3
        ok_wish = "Ж" * 20
        response = self.user_one.post("/api/wishes", {"name": ok_name, "wish": ok_wish})
        self.assertEqual(response.status, 201)
        self.wait_wish(self.user_one, response.json["wish"]["id"], app.STATUS_SOLUTION)

        too_long_name = self.user_one.post(
            "/api/wishes", {"name": "Б" * 21, "wish": "Достаточно длинное желание для проверки"}
        )
        self.assertEqual(too_long_name.status, 400)

        too_long_wish = self.user_one.post(
            "/api/wishes", {"name": "Иван", "wish": "Ж" * 2001}
        )
        self.assertEqual(too_long_wish.status, 400)


class AdminApiTests(BaseDBTest):
    def setUp(self) -> None:
        super().setUp()
        self.admin = Client()
        self.user = Client()
        self.other = Client()
        self.assertEqual(register(self.admin, "PortalAdmin").status, 201)
        self.assertEqual(register(self.user, "PortalUser").status, 201)
        self.assertEqual(register(self.other, "OtherUser").status, 201)

    def test_users_list_has_no_secret_fields(self) -> None:
        response = self.admin.get("/api/admin/users")
        self.assertEqual(response.status, 200)
        users = response.json["users"]
        self.assertEqual(len(users), 3)
        for user in users:
            self.assertEqual(
                set(user),
                {"id", "login", "role", "blocked", "created_at", "wish_count"},
            )
            self.assertNotIn("password", json.dumps(user).lower())
            self.assertNotIn("hash", json.dumps(user).lower())
        self.assertEqual(users[0]["login"], "PortalAdmin")
        self.assertEqual(users[0]["role"], app.ROLE_ADMIN)

    def test_regular_user_cannot_use_admin_api(self) -> None:
        self.assertEqual(self.user.get("/api/admin/users").status, 403)
        user_id = self.user.get("/api/auth/me").json["user"]["id"]
        self.assertEqual(self.user.post(f"/api/admin/users/{user_id}/block").status, 403)
        self.assertEqual(self.user.post(f"/api/admin/users/{user_id}/make-admin").status, 403)

    def test_block_and_unblock_user_invalidates_sessions(self) -> None:
        user_id = self.user.get("/api/auth/me").json["user"]["id"]
        response = self.admin.post(f"/api/admin/users/{user_id}/block")
        self.assertEqual(response.status, 200, response.body)
        self.assertTrue(response.json["user"]["blocked"])

        self.assertIsNone(self.user.get("/api/auth/me").json["user"])
        self.assertEqual(self.user.get("/api/wishes").status, 401)
        self.assertEqual(login(self.user, "PortalUser").status, 403)

        unblocked = self.admin.post(f"/api/admin/users/{user_id}/unblock")
        self.assertEqual(unblocked.status, 200)
        self.assertFalse(unblocked.json["user"]["blocked"])
        self.assertEqual(login(self.user, "PortalUser").status, 200)

    def test_self_block_is_forbidden(self) -> None:
        admin_id = self.admin.get("/api/auth/me").json["user"]["id"]
        response = self.admin.post(f"/api/admin/users/{admin_id}/block")
        self.assertEqual(response.status, 400)
        self.assertIn("самого себя", response.json["error"])
        self.assertIn("PortalAdmin", [u["login"] for u in self.admin.get("/api/admin/users").json["users"]])

    def test_promote_to_admin_takes_effect_immediately(self) -> None:
        user_id = self.user.get("/api/auth/me").json["user"]["id"]
        promoted = self.admin.post(f"/api/admin/users/{user_id}/make-admin")
        self.assertEqual(promoted.status, 200)
        self.assertEqual(promoted.json["user"]["role"], app.ROLE_ADMIN)

        me = self.user.get("/api/auth/me")
        self.assertEqual(me.json["user"]["role"], app.ROLE_ADMIN)
        users = self.user.get("/api/admin/users")
        self.assertEqual(users.status, 200)
        self.assertEqual(len(users.json["users"]), 3)

        again = self.admin.post(f"/api/admin/users/{user_id}/make-admin")
        self.assertEqual(again.status, 200)
        self.assertEqual(again.json["user"]["role"], app.ROLE_ADMIN)

    def test_unknown_user_returns_404(self) -> None:
        for action in ("block", "unblock", "make-admin"):
            response = self.admin.post(f"/api/admin/users/99999/{action}")
            self.assertEqual(response.status, 404, action)

    def test_blocked_admin_cannot_login(self) -> None:
        other_admin_id = self.other.get("/api/auth/me").json["user"]["id"]
        self.admin.post(f"/api/admin/users/{other_admin_id}/make-admin")
        self.assertEqual(self.other.get("/api/admin/users").status, 200)
        self.admin.post(f"/api/admin/users/{other_admin_id}/block")
        self.other.post("/api/auth/logout")
        response = login(self.other, "OtherUser")
        self.assertEqual(response.status, 403)


class StaticFrontendTests(BaseDBTest):
    def test_portal_page_and_assets_are_served(self) -> None:
        page = self.client.get("/")
        self.assertEqual(page.status, 200)
        self.assertIn("authScreen".encode("utf-8"), page.body)
        self.assertIn("Пользователи".encode("utf-8"), page.body)

        css = self.client.get("/static/styles.css")
        self.assertEqual(css.status, 200)
        self.assertIn(b".auth-screen", css.body)

        js = self.client.get("/static/app.js")
        self.assertEqual(js.status, 200)
        self.assertIn(b"/api/auth/login", js.body)

    def test_path_traversal_is_rejected(self) -> None:
        response = self.client.get("/static/../backend/server.py")
        self.assertIn(response.status, (403, 404))


if __name__ == "__main__":
    unittest.main(verbosity=2)
