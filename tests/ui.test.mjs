import test from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import fsp from "node:fs/promises";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const ARTIFACTS = path.join(ROOT, "tests", "ui-artifacts");
const PYTHON = process.env.PYTHON || "python";
const CHROME_CANDIDATES = [
  process.env.CHROME_PATH,
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
  "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
].filter(Boolean);

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const port = server.address().port;
      server.close(() => resolve(port));
    });
  });
}

async function waitForHttp(url, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  let lastError = "";
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url);
      if (response.ok) return response;
      lastError = `HTTP ${response.status}`;
    } catch (error) {
      lastError = error.message;
    }
    await sleep(120);
  }
  throw new Error(`Сервер не запустился: ${lastError}`);
}

async function waitForJson(url, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  let lastError = "";
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url);
      if (response.ok) return await response.json();
      lastError = `HTTP ${response.status}`;
    } catch (error) {
      lastError = error.message;
    }
    await sleep(120);
  }
  throw new Error(`CDP не ответил: ${lastError}`);
}

class CDP {
  constructor(wsUrl) {
    this.wsUrl = wsUrl;
    this.id = 0;
    this.pending = new Map();
    this.listeners = new Map();
    this.ws = null;
  }

  async connect() {
    this.ws = new WebSocket(this.wsUrl);
    await new Promise((resolve, reject) => {
      this.ws.addEventListener("open", resolve, { once: true });
      this.ws.addEventListener("error", reject, { once: true });
    });
    this.ws.addEventListener("message", (event) => {
      let message;
      try {
        message = JSON.parse(event.data);
      } catch (error) {
        return;
      }
      if (message.id && this.pending.has(message.id)) {
        const { resolve, reject } = this.pending.get(message.id);
        this.pending.delete(message.id);
        if (message.error) reject(new Error(message.error.message));
        else resolve(message.result);
        return;
      }
      if (!message.method) return;
      const callbacks = this.listeners.get(message.method) || [];
      callbacks.forEach((callback) => callback(message.params));
    });
  }

  send(method, params = {}) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  onEvent(method, callback) {
    if (!this.listeners.has(method)) this.listeners.set(method, []);
    this.listeners.get(method).push(callback);
  }

  async evaluate(expression) {
    const result = await this.send("Runtime.evaluate", {
      expression,
      returnByValue: true,
      awaitPromise: true,
      userGesture: true,
    });
    if (result.exceptionDetails) {
      const description =
        result.exceptionDetails.exception?.description ||
        result.exceptionDetails.text ||
        "Ошибка выполнения JavaScript";
      throw new Error(description);
    }
    return result.result.value;
  }
}

async function main() {
  await fsp.mkdir(ARTIFACTS, { recursive: true });
  const tempDir = await fsp.mkdtemp(path.join(os.tmpdir(), "wishes-ui-"));
  const backendDir = path.join(tempDir, "backend");
  await fsp.mkdir(backendDir, { recursive: true });
  await fsp.copyFile(
    path.join(ROOT, "backend", "server.py"),
    path.join(backendDir, "server.py"),
  );
  await fsp.cp(path.join(ROOT, "frontend"), path.join(tempDir, "frontend"), {
    recursive: true,
  });

  const port = await freePort();
  const appUrl = `http://127.0.0.1:${port}/`;
  const serverLog = [];
  const serverProcess = spawn(
    PYTHON,
    [path.join(backendDir, "server.py"), "--port", String(port)],
    {
      cwd: tempDir,
      env: {
        ...process.env,
        LLM_DEMO_MODE: "ok",
        WISH_HOST: "127.0.0.1",
        WISH_PORT: String(port),
        PYTHONIOENCODING: "utf-8",
      },
      stdio: ["ignore", "pipe", "pipe"],
    },
  );
  serverProcess.stdout.on("data", (chunk) => serverLog.push(chunk.toString()));
  serverProcess.stderr.on("data", (chunk) => serverLog.push(chunk.toString()));

  const chromePath = CHROME_CANDIDATES.find((candidate) => fs.existsSync(candidate));
  assert.ok(
    chromePath,
    "Не найден Chrome/Edge. Укажите CHROME_PATH в переменной окружения.",
  );
  const debugPort = await freePort();
  const profileDir = path.join(tempDir, "chrome-profile");
  await fsp.mkdir(profileDir, { recursive: true });
  const chromeProcess = spawn(
    chromePath,
    [
      "--headless=new",
      "--disable-gpu",
      "--no-first-run",
      "--no-default-browser-check",
      "--disable-background-networking",
      "--disable-extensions",
      "--disable-sync",
      "--disable-translate",
      "--mute-audio",
      `--user-data-dir=${profileDir}`,
      `--remote-debugging-port=${debugPort}`,
      "--window-size=1920,1080",
      "about:blank",
    ],
    { stdio: ["ignore", "pipe", "pipe"] },
  );
  const chromeLog = [];
  chromeProcess.stdout.on("data", (chunk) => chromeLog.push(chunk.toString()));
  chromeProcess.stderr.on("data", (chunk) => chromeLog.push(chunk.toString()));

  let cdp = null;
  let backendExited = false;
  serverProcess.once("exit", () => {
    backendExited = true;
  });

  const cleanup = async () => {
    try {
      if (cdp?.ws) cdp.ws.close();
    } catch (error) {
      // ignore
    }
    if (!chromeProcess.killed) chromeProcess.kill();
    if (!serverProcess.killed) serverProcess.kill();
    await sleep(300);
    await fsp.rm(tempDir, { recursive: true, force: true }).catch(() => {});
  };

  try {
    await waitForHttp(`${appUrl}api/health`, 20000);
    assert.ok(!backendExited, `Backend завершился:\n${serverLog.join("")}`);

    const targets = await waitForJson(`http://127.0.0.1:${debugPort}/json/list`);
    const page = targets.find((target) => target.type === "page");
    assert.ok(page?.webSocketDebuggerUrl, "Chrome не создал страницу для тестов.");

    cdp = new CDP(page.webSocketDebuggerUrl);
    await cdp.connect();
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Log.enable");
    await cdp.send("Network.enable");

    const exceptions = [];
    const consoleErrors = [];
    cdp.onEvent("Runtime.exceptionThrown", (params) => {
      exceptions.push(
        params.exceptionDetails?.exception?.description ||
          params.exceptionDetails?.text ||
          "Неизвестное исключение",
      );
    });
    cdp.onEvent("Runtime.consoleAPICalled", (params) => {
      if (params.type === "error") {
        consoleErrors.push(
          params.args.map((arg) => arg.value || arg.description || "").join(" "),
        );
      }
    });
    cdp.onEvent("Log.entryAdded", (params) => {
      if (params.entry?.level === "error") consoleErrors.push(params.entry.text);
    });

    const evalValue = (expression) => cdp.evaluate(expression);
    const waitFor = async (fn, description, timeout = 12000, interval = 100) => {
      const deadline = Date.now() + timeout;
      let lastError = null;
      while (Date.now() < deadline) {
        try {
          const value = await fn();
          if (value) return value;
        } catch (error) {
          lastError = error;
        }
        await sleep(interval);
      }
      throw new Error(
        `Не дождались: ${description}${lastError ? ` (${lastError.message})` : ""}`,
      );
    };

    const isVisible = (selector) =>
      evalValue(`(() => {
        const el = document.querySelector(${JSON.stringify(selector)});
        if (!el || el.hidden) return false;
        const style = getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        return style.display !== "none" && style.visibility !== "hidden" &&
          rect.width > 0 && rect.height > 0;
      })()`);

    const text = (selector) =>
      evalValue(`document.querySelector(${JSON.stringify(selector)})?.textContent.trim() ?? null`);

    const attribute = (selector, name) =>
      evalValue(`document.querySelector(${JSON.stringify(selector)})?.getAttribute(${JSON.stringify(name)}) ?? null`);

    const setValue = (selector, value) =>
      evalValue(`(() => {
        const el = document.querySelector(${JSON.stringify(selector)});
        if (!el) throw new Error("Не найден элемент ${selector.replaceAll('"', '\\"')}");
        el.focus();
        el.value = ${JSON.stringify(value)};
        el.dispatchEvent(new Event("input", { bubbles: true }));
        el.dispatchEvent(new Event("change", { bubbles: true }));
        return true;
      })()`);

    const click = (selector) =>
      evalValue(`(() => {
        const el = document.querySelector(${JSON.stringify(selector)});
        if (!el) throw new Error("Не найден элемент для клика: ${selector.replaceAll('"', '\\"')}");
        el.click();
        return true;
      })()`);

    const count = (selector) =>
      evalValue(`document.querySelectorAll(${JSON.stringify(selector)}).length`);

    const hasClass = (selector, className) =>
      evalValue(
        `Boolean(document.querySelector(${JSON.stringify(selector)})?.classList.contains(${JSON.stringify(className)}))`,
      );

    const box = (selector) =>
      evalValue(`(() => {
        const el = document.querySelector(${JSON.stringify(selector)});
        if (!el) return null;
        const rect = el.getBoundingClientRect();
        return { x: rect.x, y: rect.y, width: rect.width, height: rect.height,
          top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right };
      })()`);

    const setViewport = async (width, height) => {
      await cdp.send("Emulation.setDeviceMetricsOverride", {
        width,
        height,
        deviceScaleFactor: 1,
        mobile: false,
      });
      await sleep(350);
    };

    const screenshot = async (name, width, height) => {
      await setViewport(width, height);
      // Убираем всплывающие уведомления, чтобы артефакты показывали чистую вёрстку.
      await evalValue(
        `document.querySelectorAll("#toastZone .toast").forEach((toast) => toast.remove())`,
      );
      const result = await cdp.send("Page.captureScreenshot", {
        format: "png",
        fromSurface: true,
      });
      const file = path.join(ARTIFACTS, `${name}-${width}x${height}.png`);
      await fsp.writeFile(file, Buffer.from(result.data, "base64"));
      return file;
    };

    const navigate = async (url) => {
      await cdp.send("Page.navigate", { url });
      await waitFor(
        () => evalValue(`document.readyState === "complete"`),
        "загрузка страницы",
      );
      await waitFor(
        () =>
          evalValue(`
            (() => {
              const auth = document.querySelector("#authScreen");
              const app = document.querySelector("#appLayout");
              return Boolean(auth && app && (!auth.hidden || !app.hidden));
            })()
          `),
        "инициализация интерфейса портала",
      );
    };

    const getCaptchaCode = async () => {
      await waitFor(
        () => evalValue(`Boolean(document.querySelector("#captchaImage svg"))`),
        "SVG-капча",
      );
      return waitFor(
        async () => {
          const code = await evalValue(
            `document.querySelector("#captchaImage svg")?.textContent.replace(/\\s+/g, "") || ""`,
          );
          return code.length === 7 ? code : "";
        },
        "код капчи",
      );
    };

    const openRegister = async () => {
      await click("#registerTab");
      await waitFor(() => isVisible("#registerPane"), "панель регистрации");
      return getCaptchaCode();
    };

    const openLogin = async () => {
      if (!(await isVisible("#loginPane"))) {
        await click("#loginTab");
      }
      await waitFor(() => isVisible("#loginPane"), "панель входа");
    };

    const register = async (login, password) => {
      const code = await openRegister();
      await setValue("#regLogin", login);
      await setValue("#regPassword", password);
      await setValue("#regCaptcha", code);
      await click("#registerBtn");
      await waitFor(() => isVisible("#appLayout"), "вход после регистрации", 15000);
    };

    const login = async (loginName, password) => {
      await openLogin();
      await setValue("#loginLogin", loginName);
      await setValue("#loginPassword", password);
      await click("#loginBtn");
    };

    const logout = async () => {
      await click("#logoutBtn");
      await waitFor(() => isVisible("#authScreen"), "выход из портала");
    };

    const submitWish = async (name, wish) => {
      await setValue("#name", name);
      await setValue("#wish", wish);
      await click("#submitBtn");
      await waitFor(
        () => evalValue(`document.querySelectorAll("#wishBody tr").length > 0`),
        "появление желания в таблице",
      );
    };

    const waitForSolution = async (minimumRows = 1) => {
      await waitFor(
        () =>
          evalValue(`
            (() => {
              const rows = [...document.querySelectorAll("#wishBody tr")];
              return rows.length >= ${minimumRows} &&
                rows.every((row) => Boolean(row.querySelector(".badge-solution")));
            })()
          `),
        `статус «решение» у ${minimumRows} желания(й)`,
        15000,
        200,
      );
    };

    await setViewport(1920, 1080);
    await navigate(appUrl);

    await test("UI: тема НГ_2027 по умолчанию, переключение и сохранение", async () => {
      assert.equal(await evalValue(`document.documentElement.dataset.theme`), "ng-2027");
      assert.equal(await isVisible("#themeSwitch"), true);
      assert.equal(await text(".brand-text h1"), "Исполнение Новогодних желаний");
      assert.match(await evalValue(`document.title`), /Исполнение Новогодних желаний/);
      assert.equal(await text('.theme-option[data-theme-value="ng-2027"] .theme-label'), "НГ_2027");
      assert.equal(await text('.theme-option[data-theme-value="wishes"] .theme-label'), "Желания");
      assert.equal(await attribute('.theme-option[data-theme-value="ng-2027"]', "aria-pressed"), "true");
      assert.equal(await attribute('.theme-option[data-theme-value="wishes"]', "aria-pressed"), "false");
      assert.equal(await evalValue(`localStorage.getItem("wish-theme")`), null);
      assert.equal(await evalValue(`document.querySelector('[data-theme-glyph]')?.textContent`), "❄");

      const ngBg = await evalValue(`getComputedStyle(document.body).backgroundImage`);
      await screenshot("theme-ng-2027-auth", 1536, 864);

      await click('.theme-option[data-theme-value="wishes"]');
      assert.equal(await evalValue(`document.documentElement.dataset.theme`), "wishes");
      assert.equal(await evalValue(`localStorage.getItem("wish-theme")`), "wishes");
      assert.equal(await attribute('.theme-option[data-theme-value="wishes"]', "aria-pressed"), "true");
      assert.equal(await attribute('.theme-option[data-theme-value="ng-2027"]', "aria-pressed"), "false");
      assert.equal(await evalValue(`document.querySelector('[data-theme-glyph]')?.textContent`), "✦");
      const wishesBg = await evalValue(`getComputedStyle(document.body).backgroundImage`);
      assert.notEqual(wishesBg, ngBg, "Фон темы «Желания» должен отличаться от «НГ_2027»");
      await screenshot("theme-wishes-auth", 1536, 864);

      await navigate(appUrl);
      assert.equal(await evalValue(`document.documentElement.dataset.theme`), "wishes");
      assert.equal(await attribute('.theme-option[data-theme-value="wishes"]', "aria-pressed"), "true");
      assert.equal(await evalValue(`document.querySelector('[data-theme-glyph]')?.textContent`), "✦");

      await click('.theme-option[data-theme-value="ng-2027"]');
      assert.equal(await evalValue(`document.documentElement.dataset.theme`), "ng-2027");
      assert.equal(await evalValue(`localStorage.getItem("wish-theme")`), "ng-2027");

      await navigate(appUrl);
      assert.equal(await evalValue(`document.documentElement.dataset.theme`), "ng-2027");
      assert.equal(await attribute('.theme-option[data-theme-value="ng-2027"]', "aria-pressed"), "true");
      await setViewport(1920, 1080);
    });

    await test("UI: экран входа и клиентская валидация регистрации", async () => {
      assert.equal(await isVisible("#authScreen"), true);
      assert.equal(await isVisible("#appLayout"), false);
      assert.equal(await isVisible("#userBar"), false);
      assert.equal(await text("#loginTab"), "Вход");
      assert.equal(await attribute("#loginTab", "aria-selected"), "true");

      await click("#loginBtn");
      assert.match(await text("#loginLoginError"), /Введите логин/);
      assert.match(await text("#loginPasswordError"), /Введите пароль/);

      await openRegister();
      assert.match(await text("#adminNote"), /первый пользователь/i);
      const captchaCode = await getCaptchaCode();
      assert.match(captchaCode, /^[A-Z2-9]{7}$/);
      assert.match(captchaCode, /[A-Z]/);
      assert.match(captchaCode, /[0-9]/);

      await setValue("#regLogin", "adm");
      await setValue("#regPassword", "short");
      await setValue("#regCaptcha", "AB12345");
      await click("#registerBtn");
      assert.match(await text("#regLoginError"), /от 5/);
      assert.match(await text("#regPasswordError"), /минимум 8/);

      await setValue("#regLogin", "admin01");
      await setValue("#regPassword", "password1!");
      await click("#registerBtn");
      assert.match(await text("#regPasswordError"), /заглавную/);

      await setValue("#regPassword", "Password12");
      await click("#registerBtn");
      assert.match(await text("#regPasswordError"), /специальный/);

      await setValue("#regPassword", "AdminPass1!");
      await setValue("#regCaptcha", "ABCDEFG");
      await click("#registerBtn");
      assert.match(await text("#regCaptchaError"), /цифр/i);
    });

    await test("UI: первый пользователь становится администратором", async () => {
      const code = await getCaptchaCode();
      await setValue("#regLogin", "admin01");
      await setValue("#regPassword", "AdminPass1!");
      await setValue("#regCaptcha", code);
      await click("#registerBtn");
      await waitFor(() => isVisible("#appLayout"), "вход после регистрации", 15000);

      assert.equal(await isVisible("#userBar"), true);
      assert.equal(await isVisible("#themeSwitch"), true);
      assert.equal(await isVisible("#authScreen"), false);
      assert.equal(await text("#userLogin"), "admin01");
      assert.equal(await text("#userRole"), "администратор");
      assert.equal(await isVisible("#usersBtn"), true);
      assert.equal(await text("#tableTitle"), "Все желания портала");
      assert.equal(await isVisible("#emptyState"), true);
      assert.equal(await evalValue(`document.cookie.includes("wish_session")`), false);
    });

    await test("UI: администратор создаёт желание и открывает решение", async () => {
      await submitWish(
        "Админ",
        "Хочу собрать большую домашнюю библиотеку и прочитать сто книг за год",
      );
      await waitForSolution(1);
      assert.equal(await text("#totalCount"), "1");
      assert.match(await text("#wishBody tr .badge-solution"), /решение/);

      await click("#wishBody tr");
      await waitFor(() => hasClass("#detailDrawer", "is-open"), "панель решения");
      assert.equal(await attribute("#detailDrawer", "aria-hidden"), "false");
      assert.ok((await text("#detailSolution")).length > 20);
      assert.equal(await text("#detailName"), "Админ");
      await click("#drawerClose");
      await waitFor(async () => !(await hasClass("#detailDrawer", "is-open")), "закрытие панели решения");
    });

    await test("UI: обычный пользователь видит только свои желания", async () => {
      await logout();
      await register("user01", "UserPass1!");
      await waitFor(() => text("#tableTitle").then((value) => value === "Ваши желания"));
      assert.equal(await text("#userRole"), "пользователь");
      assert.equal(await isVisible("#usersBtn"), false);
      assert.equal(await isVisible("#emptyState"), true);

      await submitWish(
        "Пользователь",
        "Хочу выучить итальянский язык и через год заказать ужин в Риме",
      );
      await waitForSolution(1);
      assert.equal(await count("#wishBody tr"), 1);
      assert.equal(await isVisible("#ownerHead"), false);
      assert.match(await text("#wishBody"), /Пользователь/);
      assert.doesNotMatch(await text("#wishBody"), /библиотеку/);

      const foreignStatus = await evalValue(
        `fetch("/api/wishes/1").then((response) => response.status)`,
      );
      assert.equal(foreignStatus, 404);
      const adminStatus = await evalValue(
        `fetch("/api/admin/users").then((response) => response.status)`,
      );
      assert.equal(adminStatus, 403);
    });

    await test("UI: администратор видит все желания и управляет пользователями", async () => {
      await logout();
      await login("admin01", "AdminPass1!");
      await waitFor(() => isVisible("#appLayout"), "вход администратора");
      await waitFor(
        () => evalValue(`document.querySelectorAll("#wishBody tr").length === 2`),
        "две заявки в общей таблице",
      );
      assert.equal(await text("#tableTitle"), "Все желания портала");
      assert.equal(await isVisible("#ownerHead"), true);
      assert.match(await text("#wishBody"), /admin01/);
      assert.match(await text("#wishBody"), /user01/);

      const users = await evalValue(
        `fetch("/api/admin/users").then((response) => response.json()).then((data) => data.users)`,
      );
      const adminId = users.find((user) => user.login === "admin01").id;
      const userId = users.find((user) => user.login === "user01").id;

      await click("#usersBtn");
      await waitFor(() => hasClass("#usersDrawer", "is-open"), "панель пользователей");
      await waitFor(() => count(".user-card").then((value) => value === 2), "две карточки пользователей");
      assert.equal(await text("#usersCount"), "2 участника");
      assert.match(await text("#usersDrawer"), /admin01/);
      assert.match(await text("#usersDrawer"), /user01/);
      assert.equal(
        await evalValue(
          `document.querySelector('.user-card[data-user-id="${adminId}"] button[data-action="block"]').disabled`,
        ),
        true,
      );
      await screenshot("users-drawer", 1536, 864);

      await click(`.user-card[data-user-id="${userId}"] button[data-action="block"]`);
      await waitFor(
        () =>
          evalValue(
            `Boolean(document.querySelector('.user-card[data-user-id="${userId}"] .user-status-badge.is-blocked'))`,
          ),
        "блокировка пользователя",
      );
      assert.match(
        await text(`.user-card[data-user-id="${userId}"]`),
        /Разблокировать/,
      );

      await click("#usersClose");
      await waitFor(async () => !(await hasClass("#usersDrawer", "is-open")), "закрытие панели пользователей");
      await logout();

      await login("user01", "UserPass1!");
      await waitFor(() => isVisible("#loginAlert"), "сообщение о блокировке");
      assert.match(await text("#loginAlert"), /заблокирован/);
      assert.equal(await isVisible("#appLayout"), false);

      await login("admin01", "AdminPass1!");
      await waitFor(() => isVisible("#appLayout"), "повторный вход администратора");
      await click("#usersBtn");
      await waitFor(() => hasClass("#usersDrawer", "is-open"), "панель пользователей");
      await waitFor(
        () =>
          evalValue(
            `Boolean(document.querySelector('.user-card[data-user-id="${userId}"] button[data-action="unblock"]'))`,
          ),
        "кнопка разблокировки",
      );
      await click(`.user-card[data-user-id="${userId}"] button[data-action="unblock"]`);
      await waitFor(
        () =>
          evalValue(
            `Boolean(document.querySelector('.user-card[data-user-id="${userId}"] button[data-action="block"]'))`,
          ),
        "разблокировка пользователя",
      );

      await click(`.user-card[data-user-id="${userId}"] button[data-action="make-admin"]`);
      await waitFor(
        () =>
          evalValue(
            `Boolean(document.querySelector('.user-card[data-user-id="${userId}"] .user-role-badge.is-admin'))`,
          ),
        "назначение администратором",
      );
      assert.equal(
        await count(`.user-card[data-user-id="${userId}"] button[data-action="make-admin"]`),
        0,
      );
      await click("#usersClose");
      await logout();
    });

    await test("UI: новый администратор видит меню «Пользователи» и общую книгу", async () => {
      await login("user01", "UserPass1!");
      await waitFor(() => isVisible("#appLayout"), "вход нового администратора");
      await waitFor(() => text("#tableTitle").then((value) => value === "Все желания портала"));
      assert.equal(await text("#userRole"), "администратор");
      assert.equal(await isVisible("#usersBtn"), true);
      assert.equal(await count("#wishBody tr"), 2);
      await click("#usersBtn");
      await waitFor(() => hasClass("#usersDrawer", "is-open"), "панель пользователей");
      await waitFor(() => count(".user-card").then((value) => value === 2), "список пользователей");
      await click("#usersClose");
      await waitFor(async () => !(await hasClass("#usersDrawer", "is-open")), "закрытие панели");
      await logout();
    });

    await test("UI: адаптивность и отсутствие наложений на 1920/1536/1366", async () => {
      const sizes = [
        [1920, 1080],
        [1536, 864],
        [1366, 768],
      ];

      for (const [width, height] of sizes) {
        await screenshot("auth", width, height);
        const metrics = await evalValue(`
          (() => {
            const card = document.querySelector(".auth-card").getBoundingClientRect();
            return {
              overflowX: document.documentElement.scrollWidth - window.innerWidth,
              cardWidth: card.width,
              cardBottom: card.bottom,
              viewportHeight: window.innerHeight,
              bodyScrollHeight: document.body.scrollHeight,
            };
          })()
        `);
        assert.ok(metrics.overflowX <= 1, `Горизонтальная прокрутка auth ${width}x${height}`);
        assert.ok(metrics.cardWidth <= width, `Карточка шире экрана ${width}x${height}`);

        await openRegister();
        await getCaptchaCode();
        await screenshot("auth-register", width, height);
        const registerMetrics = await evalValue(`
          (() => {
            const card = document.querySelector(".auth-card").getBoundingClientRect();
            return {
              overflowX: document.documentElement.scrollWidth - window.innerWidth,
              cardWidth: card.width,
              pageScrollHeight: document.documentElement.scrollHeight,
            };
          })()
        `);
        assert.ok(
          registerMetrics.overflowX <= 1,
          `Горизонтальная прокрутка регистрации ${width}x${height}`,
        );
        assert.ok(
          registerMetrics.cardWidth <= width,
          `Карточка регистрации шире экрана ${width}x${height}`,
        );
        await openLogin();
      }

      await login("admin01", "AdminPass1!");
      await waitFor(() => isVisible("#appLayout"), "вход для проверки вёрстки");
      for (const [width, height] of sizes) {
        await screenshot("app-admin", width, height);
        const metrics = await evalValue(`
          (() => {
            const form = document.querySelector(".form-panel").getBoundingClientRect();
            const table = document.querySelector(".table-panel").getBoundingClientRect();
            const nameControl = document.querySelector("#nameField .control").getBoundingClientRect();
            const wishControl = document.querySelector("#wishField .control").getBoundingClientRect();
            const brand = document.querySelector(".brand").getBoundingClientRect();
            const tools = document.querySelector(".header-tools").getBoundingClientRect();
            return {
              overflowX: document.documentElement.scrollWidth - window.innerWidth,
              formRight: form.right,
              tableLeft: table.left,
              nameBottom: nameControl.bottom,
              wishTop: wishControl.top,
              brandRight: brand.right,
              toolsLeft: tools.left,
            };
          })()
        `);
        assert.ok(metrics.overflowX <= 1, `Горизонтальная прокрутка app ${width}x${height}`);
        assert.ok(
          metrics.brandRight <= metrics.toolsLeft + 1,
          `Шапка накладывается на логотип ${width}x${height}`,
        );
        assert.ok(
          metrics.formRight <= metrics.tableLeft + 1,
          `Панели накладываются ${width}x${height}`,
        );
        assert.ok(
          metrics.nameBottom <= metrics.wishTop + 1,
          `Поля формы накладываются ${width}x${height}`,
        );
      }

      await click("#usersBtn");
      await waitFor(() => hasClass("#usersDrawer", "is-open"), "панель пользователей");
      await screenshot("users-drawer", 1366, 768);
      const drawer = await box("#usersDrawer");
      assert.ok(drawer.width <= 1366, "Панель пользователей шире экрана");
      await click("#usersClose");
      await logout();
      await screenshot("auth", 1920, 1080);
    });

    await test("UI: в браузере не было JavaScript-ошибок", async () => {
      assert.deepEqual(exceptions, [], `Исключения: ${exceptions.join("\n")}`);
      const relevantConsoleErrors = consoleErrors.filter(
        (entry) => !entry.includes("favicon") && !entry.includes("Failed to load resource"),
      );
      assert.deepEqual(relevantConsoleErrors, [], `Ошибки console: ${relevantConsoleErrors.join("\n")}`);
    });
  } finally {
    await fsp
      .writeFile(
        path.join(ARTIFACTS, "ui-server.log"),
        serverLog.join("") + "\n\n--- CHROME ---\n" + chromeLog.join(""),
      )
      .catch(() => {});
    await cleanup();
  }
}

test("UI-тесты портала «Исполнение желаний»", async () => {
  await main();
});
