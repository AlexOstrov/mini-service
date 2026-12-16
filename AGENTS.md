# AGENTS.md

## What this is

- Windows-first local demo: one Python stdlib backend plus static HTML/CSS/JS.
- `backend/server.py` is the whole backend: HTTP routing, SQLite, authentication, LLM calls, static file serving, background processing.
- No package manager, build step, linter, or generated code. Do not add dependencies without need; the backend is intentionally stdlib-only. Tests use Python `unittest` and Node's built-in `node:test` + CDP, with no npm packages.
- UI text, API error messages, and persisted statuses are in Russian. Keep them consistent.

## Run and verify

- From repo root: `python backend\server.py --open`, or double-click `start.bat`.
- Default URL: `http://localhost:8000/`. Use `--port N` if 8000 is busy; `WISH_HOST`/`WISH_PORT` also work.
- `.env` is read once at startup. Restart the server after changing it; use `Ctrl+F5` in the browser after frontend changes.
- Health endpoint is `/api/health`, not `/health`.
- DB is auto-created at `backend/wishes.db`; schema setup uses `CREATE TABLE IF NOT EXISTS` in `init_db()`. The only migration is an idempotent `ALTER TABLE wishes ADD COLUMN user_id` for old DBs; there are no other migrations.
- Backend tests: `python -m unittest tests.test_backend -v` (33 tests).
- UI tests: `node --test tests\ui.test.mjs` (10 tests, headless Chrome/Edge via CDP; Node 24+ required).
- UI screenshots/log are written to `tests/ui-artifacts/`. The tests run against a temp copy and never touch the live DB.
- Latest checklist and execution results are in `test_result.md`; update it when behavior or tests change.
- Manual layout checks use Chrome headless at 1920×1080, 1536×864, 1366×768.

## Auth and roles

- Registration fields: login 5–32 chars (letters, digits, `_`, `.`, `-`; case-insensitive uniqueness via `login_norm`), password 8–128 chars with at least one uppercase letter and one special character, plus a 7-character mixed letter/digit captcha.
- The first registered user becomes `admin` atomically inside `BEGIN IMMEDIATE` in `create_user`; later users get `user`. The UI tells the first user about this.
- Passwords: PBKDF2-HMAC-SHA256, 260,000 iterations, random 16-byte salt, format `pbkdf2_sha256$iterations$salt_hex$digest_hex`; verify with `hmac.compare_digest`. Do not lower the production iteration count.
- Sessions: random 32-byte token in HttpOnly SameSite=Lax cookie `wish_session`, 7-day expiry; only the SHA-256 token hash is stored. Blocking a user deletes all their sessions.
- Captchas: one-time, 10-minute TTL, only a SHA-256 hash stored, case-insensitive comparison, consumed even on a wrong answer. SVG is generated server-side.
- Regular users can list/read/retry only their own wishes. Foreign wishes return `404` to avoid leaking existence. Admins see all wishes and can retry any wish.
- Admin-only API: `GET /api/admin/users`, `POST /api/admin/users/{id}/block|unblock|make-admin`. Admin cannot block self (`400`).
- Legacy wishes with `user_id NULL` are visible only to admins; do not backfill them without permission.

## Secrets and config

- Root `.env` contains a real ProxyAPI key. Never print, cat, log, or commit it. `.env.example` is the safe template.
- The custom `load_dotenv()` in `server.py` lets OS environment variables override `.env`.
- The live model is `LLM_MODEL` in `.env`; trust `.env` for the active value. README and `.env.example` document `openai/gpt-5-mini` only as the template default.
- Keep the key server-side only. It must not appear in frontend files, API responses, or logs.
- `.gitignore` covers `.env`, `wishes.db`, WAL files, `__pycache__`, and generated test artifacts.

## Data safety

- `backend/wishes.db` contains real user wishes, accounts, sessions, and the daily LLM counter (`llm_usage`). Never delete, reset, or migrate it without explicit permission.
- For destructive or limit tests, do not use the live DB. `tests/test_backend.py` copies `backend/server.py` and `frontend/` to a temp directory and points `DB_PATH` at temp DBs; `tests/ui.test.mjs` starts an isolated server from a temp copy with `LLM_DEMO_MODE=ok` and a free port.
- Backend tests patch PBKDF2 iterations low for speed and patch `_demo_llm_content` to avoid delays; one test still asserts production iterations are at least 200,000.
- WAL mode means `wishes.db-wal` / `wishes.db-shm` may exist; do not treat them as source files.

## LLM behavior to preserve

- Flow: `POST /api/wishes` saves a row as `зарегистрировано`, then a background thread sets `прогнозирование`, makes one ProxyAPI call, and on a valid answer stores `solution` with status `решение`.
- Daily limit is 5 calls/day (`DAILY_LLM_LIMIT`), shared by all users and counted in SQLite including failures. After the limit, requests are still saved in `прогнозирование` but the model is not called.
- There are no automatic retries. Manual retry is `POST /api/wishes/{id}/retry` or the ↻ button; it must update the same row, not create a new wish.
- `прогнозирование` doubles as “pending”, “model failed”, and “limit exhausted”. The UI shows ↻ only when the wish is not currently processing.
- The model must return JSON `{"solution": "..."}`; `solution` must be a string of at least 30 characters. The server rejects empty/invalid/truncated answers and keeps the wish in `прогнозирование`.
- `finish_reason=length` is accepted only when the JSON is already complete; a truncated JSON is an error.
- `LLM_MAX_TOKENS` defaults to 4000. Reasoning tokens count toward this; if `finish_reason=length` appears, raise the limit or lower reasoning effort.
- `reasoning_effort` is sent only for models matched by `is_reasoning_model()` (`openai/gpt-5*`, `o1`/`o3`/`o4`, or names containing `reasoning`). Update that helper if adding another reasoning model.
- Demo modes are `off`, `ok`, `empty`, `invalid`, `error` via `LLM_DEMO_MODE`. Use them for no-cost tests; demo calls still consume the daily limit.

## API map

- `GET /api/health` — public health check.
- `GET /api/auth/me` — public; returns `{user: null|user}`.
- `GET /api/captcha` — public; returns captcha SVG and `first_user`.
- `POST /api/auth/register` — registration; sets session cookie.
- `POST /api/auth/login` / `POST /api/auth/logout` — session start/end.
- `GET /api/wishes` — auth; newest-first own wishes (all for admin) plus `quota`, `viewer`, `processing`.
- `GET /api/wishes/{id}` — auth; own wish or admin; foreign returns `404`.
- `POST /api/wishes` — auth; create; requires `name` 3–20 and `wish` 20–2000 characters.
- `POST /api/wishes/{id}/retry` — auth; reprocess the same wish (owner or admin).
- `GET /api/quota` — auth; daily limit state.
- `GET /api/admin/users` — admin; user list with `wish_count`.
- `POST /api/admin/users/{id}/block|unblock|make-admin` — admin; user management.

## Frontend notes

- `frontend/` is served directly by the backend; there is no bundler or CDN.
- `app.js` starts at `GET /api/auth/me`, shows the auth screen or portal, and polls `/api/wishes` every 1800 ms only when logged in. It uses the `processing` flag to avoid duplicate retries.
- Admin UI adds the owner column and the right-side **«Пользователи»** drawer with block/unblock/make-admin actions. The drawer and detail panel share `body.drawer-open`.
- Status badge labels/classes are defined in `app.js` and `styles.css`; adding a status requires both plus DB compatibility.
- First-user-admin hint is rendered from `GET /api/captcha` (`first_user`, `users_count`).
- The landing title is **«Исполнение Новогодних желаний»** in `index.html` (`h1` and `<title>`).
- Themes: default is `НГ_2027` (`<html data-theme="ng-2027">`); classic purple/gold theme is `Желания` (`data-theme="wishes"`). The header switcher (`#themeSwitch`, `.theme-option`) updates `data-theme`, `aria-pressed`, theme glyphs, and persists the choice in `localStorage` under `wish-theme`. An inline `<head>` script applies the saved theme before CSS to avoid a flash. Base CSS is the `Желания` theme; `[data-theme="ng-2027"]` overrides live at the end of `styles.css`. Keep new UI surfaces themed in both.
- Target is 24"+ desktop; mobile is not a priority.
- Do not remove `.field { flex-shrink: 0 }` or the short-height media queries in `styles.css`: they prevent the left form fields from overlapping at 1536×864 / 1366×768. The header note is hidden below 1700px so the longer landing title and theme switcher fit without overlapping.
