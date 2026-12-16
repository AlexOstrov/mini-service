"use strict";

/* ==========================================================================
   Исполнение желаний — клиентская логика портала
   Аутентификация, личные желания, администрирование пользователей.
   ========================================================================== */

const STATUS_REGISTERED = "зарегистрировано";
const STATUS_FORECASTING = "прогнозирование";
const STATUS_SOLUTION = "решение";

const STATUS_META = {
  [STATUS_REGISTERED]: { className: "badge-registered" },
  [STATUS_FORECASTING]: { className: "badge-forecasting" },
  [STATUS_SOLUTION]: { className: "badge-solution" },
};

const POLL_INTERVAL_MS = 1800;
const PREVIEW_LENGTH = 50;
const ROLE_ADMIN = "admin";
const ROLE_USER = "user";

const els = {
  // Каркас
  themeSwitch: document.getElementById("themeSwitch"),
  themeOptions: Array.from(document.querySelectorAll(".theme-option")),
  themeGlyphs: Array.from(document.querySelectorAll("[data-theme-glyph]")),
  authScreen: document.getElementById("authScreen"),
  appLayout: document.getElementById("appLayout"),
  userBar: document.getElementById("userBar"),
  usersBtn: document.getElementById("usersBtn"),
  userChip: document.getElementById("userChip"),
  userAvatar: document.getElementById("userAvatar"),
  userLogin: document.getElementById("userLogin"),
  userRole: document.getElementById("userRole"),
  logoutBtn: document.getElementById("logoutBtn"),

  // Вход
  loginTab: document.getElementById("loginTab"),
  registerTab: document.getElementById("registerTab"),
  loginPane: document.getElementById("loginPane"),
  registerPane: document.getElementById("registerPane"),
  loginForm: document.getElementById("loginForm"),
  loginLogin: document.getElementById("loginLogin"),
  loginPassword: document.getElementById("loginPassword"),
  loginLoginField: document.getElementById("loginLoginField"),
  loginPasswordField: document.getElementById("loginPasswordField"),
  loginLoginError: document.getElementById("loginLoginError"),
  loginPasswordError: document.getElementById("loginPasswordError"),
  loginAlert: document.getElementById("loginAlert"),
  loginBtn: document.getElementById("loginBtn"),
  toRegister: document.getElementById("toRegister"),
  toLogin: document.getElementById("toLogin"),

  // Регистрация
  registerForm: document.getElementById("registerForm"),
  regLogin: document.getElementById("regLogin"),
  regPassword: document.getElementById("regPassword"),
  regCaptcha: document.getElementById("regCaptcha"),
  regLoginField: document.getElementById("regLoginField"),
  regPasswordField: document.getElementById("regPasswordField"),
  regCaptchaField: document.getElementById("regCaptchaField"),
  regLoginError: document.getElementById("regLoginError"),
  regPasswordError: document.getElementById("regPasswordError"),
  regCaptchaError: document.getElementById("regCaptchaError"),
  registerAlert: document.getElementById("registerAlert"),
  registerBtn: document.getElementById("registerBtn"),
  captchaImage: document.getElementById("captchaImage"),
  captchaRefresh: document.getElementById("captchaRefresh"),
  adminNote: document.getElementById("adminNote"),

  // Форма желания
  form: document.getElementById("wishForm"),
  name: document.getElementById("name"),
  wish: document.getElementById("wish"),
  nameField: document.getElementById("nameField"),
  wishField: document.getElementById("wishField"),
  nameCounter: document.getElementById("nameCounter"),
  wishCounter: document.getElementById("wishCounter"),
  nameError: document.getElementById("nameError"),
  wishError: document.getElementById("wishError"),
  submitBtn: document.getElementById("submitBtn"),
  submitLabel: document.querySelector("#submitBtn .btn-label"),

  // Таблица
  tableTitle: document.getElementById("tableTitle"),
  tableSubtitle: document.getElementById("tableSubtitle"),
  tbody: document.getElementById("wishBody"),
  table: document.getElementById("wishTable"),
  tableScroll: document.getElementById("tableScroll"),
  emptyState: document.getElementById("emptyState"),
  emptyTitle: document.getElementById("emptyTitle"),
  emptyText: document.getElementById("emptyText"),
  ownerHead: document.getElementById("ownerHead"),
  totalCount: document.getElementById("totalCount"),
  solvedCount: document.getElementById("solvedCount"),
  quotaNote: document.getElementById("quotaNote"),
  connDot: document.getElementById("connDot"),
  connText: document.getElementById("connText"),

  // Декор
  starLayer: document.getElementById("stars"),
  sparkleLayer: document.getElementById("sparkles"),
  confetti: document.getElementById("confetti"),
  toastZone: document.getElementById("toastZone"),

  // Панель решения
  drawer: document.getElementById("detailDrawer"),
  scrim: document.getElementById("drawerScrim"),
  closeBtn: document.getElementById("drawerClose"),
  detailNumber: document.getElementById("detailNumber"),
  detailName: document.getElementById("detailName"),
  detailDate: document.getElementById("detailDate"),
  detailWish: document.getElementById("detailWish"),
  detailSolution: document.getElementById("detailSolution"),

  // Панель пользователей
  usersDrawer: document.getElementById("usersDrawer"),
  usersScrim: document.getElementById("usersScrim"),
  usersClose: document.getElementById("usersClose"),
  usersList: document.getElementById("usersList"),
  usersCount: document.getElementById("usersCount"),
};

const state = {
  user: null,
  wishes: [],
  quota: null,
  selectedId: null,
  knownIds: new Set(),
  lastSignature: "",
  polling: false,
  dataVersion: 0,
  submitting: false,
  lastFocused: null,
  authMode: "login",
  captchaId: null,
  captchaLoading: false,
  loginBusy: false,
  registerBusy: false,
  users: [],
  usersLoading: false,
  usersError: "",
  usersBusyIds: new Set(),
  lastLogin: "",
};

/* --------------------------------------------------------------------------
   Утилиты
   -------------------------------------------------------------------------- */

function truncate(text, limit = PREVIEW_LENGTH) {
  const chars = Array.from(String(text ?? ""));
  if (chars.length <= limit) return chars.join("");
  return chars.slice(0, limit).join("") + "…";
}

function formatDate(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "long",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function plural(number, forms) {
  const value = Math.abs(number) % 100;
  const last = value % 10;
  if (value > 10 && value < 20) return forms[2];
  if (last > 1 && last < 5) return forms[1];
  if (last === 1) return forms[0];
  return forms[2];
}

function setConnection(isOnline) {
  els.connDot.classList.toggle("online", isOnline);
  els.connDot.classList.toggle("offline", !isOnline);
  els.connText.textContent = isOnline
    ? "Данные хранятся на этом компьютере"
    : "Нет связи с сервером";
}

function toast(message, type = "info") {
  const node = document.createElement("div");
  node.className = `toast toast-${type}`;

  const icon = document.createElement("span");
  icon.className = "toast-icon";
  icon.setAttribute("aria-hidden", "true");
  icon.textContent = type === "error" ? "⚠" : type === "success" ? "✦" : "✧";

  const text = document.createElement("span");
  text.className = "toast-text";
  text.textContent = message;

  node.append(icon, text);
  els.toastZone.append(node);

  const lifetime = type === "error" ? 6500 : 4500;
  window.setTimeout(() => {
    node.classList.add("hide");
    window.setTimeout(() => node.remove(), 320);
  }, lifetime);
}

function setAlert(element, message) {
  if (!element) return;
  element.textContent = message || "";
  element.hidden = !message;
}

function setButtonBusy(button, busy, busyText, idleText) {
  if (!button) return;
  button.disabled = busy;
  button.classList.toggle("is-loading", busy);
  const label = button.querySelector(".btn-label");
  if (label) label.textContent = busy ? busyText : idleText;
}

async function readJson(response) {
  try {
    return await response.json();
  } catch (error) {
    return {};
  }
}

async function apiRequest(path, options = {}) {
  const response = await fetch(path, { cache: "no-store", ...options });
  const payload = await readJson(response);
  if (!response.ok) {
    const error = new Error(payload.error || `Ошибка сервера (HTTP ${response.status})`);
    error.status = response.status;
    throw error;
  }
  return payload;
}

function postJson(path, payload) {
  return apiRequest(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

/* --------------------------------------------------------------------------
   Профиль и режим отображения
   -------------------------------------------------------------------------- */

function updateUserBar() {
  const user = state.user;
  if (!user) {
    els.userBar.hidden = true;
    return;
  }
  els.userBar.hidden = false;
  els.userLogin.textContent = user.login;
  els.userAvatar.textContent = Array.from(user.login)[0]?.toUpperCase() || "?";
  els.userRole.textContent = user.role === ROLE_ADMIN ? "администратор" : "пользователь";
  els.userRole.classList.toggle("is-admin", user.role === ROLE_ADMIN);
  els.usersBtn.hidden = user.role !== ROLE_ADMIN;
  els.userChip.title = `${user.login} · ${
    user.role === ROLE_ADMIN ? "администратор портала" : "обычный пользователь"
  }`;
}

function updateTableMode() {
  const isAdmin = state.user?.role === ROLE_ADMIN;
  els.tableTitle.textContent = isAdmin ? "Все желания портала" : "Ваши желания";
  els.tableSubtitle.textContent = isAdmin
    ? "Видно все желания пользователей и ответы по их исполнению"
    : "Личная коллекция желаний и решений";
  els.ownerHead.hidden = !isAdmin;
  els.table.classList.toggle("is-admin-view", isAdmin);
  els.emptyTitle.textContent = isAdmin
    ? "На портале пока нет желаний"
    : "Книга пока пуста";
  els.emptyText.textContent = isAdmin
    ? "Как только пользователи загадают желания, они появятся здесь."
    : "Загадайте первое желание — и оно появится здесь, под светом звёзд.";
}

function applyUser(user) {
  if (!user) return;
  const changedRole = state.user?.role !== user.role;
  state.user = user;
  updateUserBar();
  updateTableMode();
  if (changedRole) {
    state.lastSignature = "";
    state.knownIds = new Set();
  }
}

/* --------------------------------------------------------------------------
   Аутентификация: вход, регистрация, капча
   -------------------------------------------------------------------------- */

function switchAuthMode(mode) {
  const isRegister = mode === "register";
  state.authMode = isRegister ? "register" : "login";

  els.loginTab.classList.toggle("is-active", !isRegister);
  els.registerTab.classList.toggle("is-active", isRegister);
  els.loginTab.setAttribute("aria-selected", String(!isRegister));
  els.registerTab.setAttribute("aria-selected", String(isRegister));
  els.loginPane.hidden = isRegister;
  els.registerPane.hidden = !isRegister;

  setAlert(els.loginAlert, "");
  setAlert(els.registerAlert, "");

  if (isRegister && !state.captchaLoading) {
    loadCaptcha();
  }

  window.requestAnimationFrame(() => {
    if (isRegister) {
      els.regLogin.focus({ preventScroll: true });
    } else {
      els.loginLogin.focus({ preventScroll: true });
    }
  });
}

async function loadCaptcha() {
  if (state.captchaLoading) return;
  state.captchaLoading = true;
  state.captchaId = null;
  els.captchaRefresh.disabled = true;
  els.captchaImage.classList.add("is-loading");
  els.captchaImage.textContent = "Готовим код…";

  try {
    const data = await apiRequest("/api/captcha");
    const captcha = data.captcha || {};
    if (!captcha.id || !captcha.image) throw new Error("Сервер не вернул капчу.");

    state.captchaId = captcha.id;
    els.captchaImage.innerHTML = captcha.image;
    els.captchaImage.classList.remove("is-loading");
    setFieldError(els.regCaptchaField, els.regCaptchaError, els.regCaptcha, "");

    const isFirst = Boolean(data.first_user);
    els.adminNote.classList.toggle("is-first", isFirst);
    if (isFirst) {
      els.adminNote.textContent =
        "Вы первый пользователь: этот аккаунт станет администратором портала.";
    } else {
      const count = Number(data.users_count) || 0;
      els.adminNote.textContent =
        `На портале уже ${count} ${plural(count, ["участник", "участника", "участников"])}. ` +
        "Новый аккаунт получит статус обычного пользователя.";
    }
  } catch (error) {
    state.captchaId = null;
    els.captchaImage.classList.remove("is-loading");
    els.captchaImage.textContent = "Не удалось загрузить код защиты.";
    setAlert(els.registerAlert, error.message || "Не удалось загрузить капчу.");
  } finally {
    state.captchaLoading = false;
    els.captchaRefresh.disabled = false;
  }
}

function clearAuthFields() {
  [
    [els.loginLoginField, els.loginLoginError, els.loginLogin],
    [els.loginPasswordField, els.loginPasswordError, els.loginPassword],
    [els.regLoginField, els.regLoginError, els.regLogin],
    [els.regPasswordField, els.regPasswordError, els.regPassword],
    [els.regCaptchaField, els.regCaptchaError, els.regCaptcha],
  ].forEach(([field, errorEl, input]) => {
    setFieldError(field, errorEl, input, "");
  });
  setAlert(els.loginAlert, "");
  setAlert(els.registerAlert, "");
}

function showAuth(mode = "login") {
  state.user = null;
  state.wishes = [];
  state.quota = null;
  state.selectedId = null;
  state.knownIds = new Set();
  state.lastSignature = "";

  closeDetailDrawer(true);
  closeUsersDrawer(true);

  document.body.classList.add("auth-mode");
  document.body.classList.remove("is-authenticated");
  els.authScreen.hidden = false;
  els.appLayout.hidden = true;
  els.userBar.hidden = true;

  clearAuthFields();
  switchAuthMode(mode);

  if (state.lastLogin) {
    els.loginLogin.value = state.lastLogin;
    els.loginPassword.value = "";
  }
}

function showApp() {
  if (!state.user) return;
  document.body.classList.remove("auth-mode");
  document.body.classList.add("is-authenticated");
  els.authScreen.hidden = true;
  els.appLayout.hidden = false;
  els.userBar.hidden = false;

  updateUserBar();
  updateTableMode();
  refresh({ quiet: false });
}

function handleSessionLost() {
  if (!state.user) return;
  state.lastLogin = state.user.login;
  showAuth("login");
  toast("Сессия завершена. Войдите в портал снова.", "info");
}

function validateLoginForm() {
  let valid = true;
  const login = els.loginLogin.value.trim();
  const password = els.loginPassword.value;

  if (!login) {
    setFieldError(els.loginLoginField, els.loginLoginError, els.loginLogin, "Введите логин.");
    valid = false;
  } else {
    setFieldError(els.loginLoginField, els.loginLoginError, els.loginLogin, "");
  }

  if (!password) {
    setFieldError(
      els.loginPasswordField, els.loginPasswordError, els.loginPassword,
      "Введите пароль."
    );
    valid = false;
  } else {
    setFieldError(els.loginPasswordField, els.loginPasswordError, els.loginPassword, "");
  }

  if (!valid) {
    const invalid = els.loginForm.querySelector(".field.invalid input");
    if (invalid) invalid.focus();
  }
  return valid;
}

function validateRegisterForm() {
  let valid = true;
  const login = els.regLogin.value.trim();
  const password = els.regPassword.value;
  const captcha = els.regCaptcha.value.trim();

  if (login.length < 5 || login.length > 32) {
    setFieldError(
      els.regLoginField, els.regLoginError, els.regLogin,
      "Логин должен содержать от 5 до 32 символов."
    );
    valid = false;
  } else if (!/^[A-Za-zА-Яа-яЁё0-9_.-]+$/u.test(login)) {
    setFieldError(
      els.regLoginField, els.regLoginError, els.regLogin,
      "Логин может содержать буквы, цифры, точку, дефис и подчёркивание."
    );
    valid = false;
  } else {
    setFieldError(els.regLoginField, els.regLoginError, els.regLogin, "");
  }

  if (password.length < 8) {
    setFieldError(
      els.regPasswordField, els.regPasswordError, els.regPassword,
      "Пароль должен содержать минимум 8 символов."
    );
    valid = false;
  } else if (!/[\p{Lu}]/u.test(password)) {
    setFieldError(
      els.regPasswordField, els.regPasswordError, els.regPassword,
      "Добавьте хотя бы одну заглавную букву."
    );
    valid = false;
  } else if (!/[^\p{L}\p{N}\s]/u.test(password)) {
    setFieldError(
      els.regPasswordField, els.regPasswordError, els.regPassword,
      "Добавьте хотя бы один специальный знак."
    );
    valid = false;
  } else {
    setFieldError(els.regPasswordField, els.regPasswordError, els.regPassword, "");
  }

  if (captcha.length < 7) {
    setFieldError(
      els.regCaptchaField, els.regCaptchaError, els.regCaptcha,
      "Код должен содержать не менее 7 символов."
    );
    valid = false;
  } else if (!/[0-9]/.test(captcha) || !/[A-Za-zА-Яа-яЁё]/.test(captcha)) {
    setFieldError(
      els.regCaptchaField, els.regCaptchaError, els.regCaptcha,
      "Код должен быть смесью букв и цифр."
    );
    valid = false;
  } else {
    setFieldError(els.regCaptchaField, els.regCaptchaError, els.regCaptcha, "");
  }

  if (!valid) {
    const invalid = els.registerForm.querySelector(".field.invalid input");
    if (invalid) invalid.focus();
  }
  return valid;
}

async function submitLogin(event) {
  event.preventDefault();
  if (state.loginBusy) return;
  setAlert(els.loginAlert, "");
  if (!validateLoginForm()) return;

  const login = els.loginLogin.value.trim();
  const password = els.loginPassword.value;

  state.loginBusy = true;
  setButtonBusy(els.loginBtn, true, "Входим…", "Войти в портал");
  try {
    const data = await postJson("/api/auth/login", { login, password });
    state.lastLogin = data.user?.login || login;
    applyUser(data.user);
    els.loginForm.reset();
    showApp();
    setConnection(true);
    toast(`С возвращением, ${data.user.login}! ✦`, "success");
  } catch (error) {
    setConnection(!(error instanceof TypeError));
    setAlert(els.loginAlert, error.message || "Не удалось войти.");
    els.loginPassword.select();
  } finally {
    state.loginBusy = false;
    setButtonBusy(els.loginBtn, false, "Входим…", "Войти в портал");
  }
}

async function submitRegister(event) {
  event.preventDefault();
  if (state.registerBusy) return;
  setAlert(els.registerAlert, "");
  if (!validateRegisterForm()) return;

  if (!state.captchaId) {
    setAlert(els.registerAlert, "Код защиты не загружен. Нажмите «Обновить».");
    loadCaptcha();
    return;
  }

  const login = els.regLogin.value.trim();
  const password = els.regPassword.value;
  const captcha = els.regCaptcha.value.trim();

  state.registerBusy = true;
  setButtonBusy(els.registerBtn, true, "Создаём аккаунт…", "Создать аккаунт");
  try {
    const data = await postJson("/api/auth/register", {
      login,
      password,
      captcha,
      captcha_id: state.captchaId,
    });
    state.lastLogin = data.user?.login || login;
    state.captchaId = null;
    els.registerForm.reset();
    applyUser(data.user);
    showApp();
    setConnection(true);
    const roleText = data.user.role === ROLE_ADMIN
      ? "Вы стали администратором портала."
      : "Аккаунт обычного пользователя создан.";
    toast(`Добро пожаловать, ${data.user.login}! ${roleText}`, "success");
  } catch (error) {
    setConnection(error instanceof TypeError ? false : true);
    setAlert(els.registerAlert, error.message || "Не удалось создать аккаунт.");
    els.regCaptcha.value = "";
    await loadCaptcha();
  } finally {
    state.registerBusy = false;
    setButtonBusy(els.registerBtn, false, "Создаём аккаунт…", "Создать аккаунт");
  }
}

async function logout() {
  const login = state.user?.login || "";
  els.logoutBtn.disabled = true;
  try {
    await apiRequest("/api/auth/logout", { method: "POST" });
  } catch (error) {
    // Даже если сервер недоступен, локально завершаем сессию.
  } finally {
    els.logoutBtn.disabled = false;
    state.lastLogin = login;
    showAuth("login");
    toast("Вы вышли из портала. До новой встречи ✦", "info");
  }
}

/* --------------------------------------------------------------------------
   Декор: звёзды, искры, конфетти
   -------------------------------------------------------------------------- */

function buildStars() {
  const fragment = document.createDocumentFragment();
  const amount = 150;

  for (let i = 0; i < amount; i += 1) {
    const star = document.createElement("span");
    star.className = "star";
    const size = (Math.random() * 2.2 + 1).toFixed(1);
    star.style.left = `${(Math.random() * 100).toFixed(2)}%`;
    star.style.top = `${(Math.random() * 100).toFixed(2)}%`;
    star.style.width = `${size}px`;
    star.style.height = `${size}px`;
    star.style.setProperty("--twinkle", `${(2.6 + Math.random() * 4.5).toFixed(2)}s`);
    star.style.animationDelay = `${(-Math.random() * 7).toFixed(2)}s`;
    fragment.append(star);
  }

  els.starLayer.append(fragment);
}

function buildSparkles() {
  const glyphs = ["✦", "✧", "·", "✦"];
  const colors = ["#f8d98c", "#ff9ecb", "#b69cff", "#fff3c9"];
  const fragment = document.createDocumentFragment();

  for (let i = 0; i < 28; i += 1) {
    const spark = document.createElement("span");
    spark.className = "spark";
    spark.textContent = glyphs[i % glyphs.length];
    spark.style.left = `${(Math.random() * 100).toFixed(2)}%`;
    spark.style.color = colors[i % colors.length];
    spark.style.fontSize = `${(9 + Math.random() * 13).toFixed(1)}px`;
    spark.style.animationDuration = `${(16 + Math.random() * 16).toFixed(1)}s`;
    spark.style.animationDelay = `${(-Math.random() * 24).toFixed(1)}s`;
    spark.style.setProperty("--drift-x", `${(Math.random() * 160 - 80).toFixed(0)}px`);
    fragment.append(spark);
  }

  els.sparkleLayer.append(fragment);
}

function buildConfetti() {
  const colors = ["#ffd978", "#ff9ecb", "#b69cff", "#7ef0c8", "#fff3c9"];
  const fragment = document.createDocumentFragment();

  for (let i = 0; i < 30; i += 1) {
    const piece = document.createElement("span");
    piece.className = "confetti-piece";
    piece.style.left = `${(Math.random() * 100).toFixed(2)}%`;
    piece.style.background = colors[i % colors.length];
    piece.style.width = `${(5 + Math.random() * 7).toFixed(1)}px`;
    piece.style.height = `${(7 + Math.random() * 10).toFixed(1)}px`;
    piece.style.opacity = (0.22 + Math.random() * 0.5).toFixed(2);
    piece.style.animationDuration = `${(7 + Math.random() * 9).toFixed(1)}s`;
    piece.style.animationDelay = `${(-Math.random() * 14).toFixed(1)}s`;
    piece.style.setProperty("--drift", `${(Math.random() * 160 - 80).toFixed(0)}px`);
    fragment.append(piece);
  }

  els.confetti.append(fragment);
}

/* --------------------------------------------------------------------------
   Валидация формы желания
   -------------------------------------------------------------------------- */

function updateCounter(input, counter) {
  const length = input.value.length;
  const min = Number(input.minLength) || 0;
  counter.textContent = `${length} / ${input.maxLength}`;
  counter.classList.toggle("is-warn", length > 0 && length < min);
}

function updateCounters() {
  updateCounter(els.name, els.nameCounter);
  updateCounter(els.wish, els.wishCounter);
}

function setFieldError(field, errorEl, input, message) {
  field.classList.toggle("invalid", Boolean(message));
  errorEl.textContent = message || "";
  input.setAttribute("aria-invalid", message ? "true" : "false");
}

function validateWishForm() {
  let valid = true;
  const name = els.name.value.trim();
  const wish = els.wish.value.trim();

  if (name.length < 3 || name.length > 20) {
    setFieldError(els.nameField, els.nameError, els.name, "Имя должно содержать от 3 до 20 символов.");
    valid = false;
  } else {
    setFieldError(els.nameField, els.nameError, els.name, "");
  }

  if (wish.length < 20 || wish.length > 2000) {
    setFieldError(els.wishField, els.wishError, els.wish, "Желание должно содержать от 20 до 2000 символов.");
    valid = false;
  } else {
    setFieldError(els.wishField, els.wishError, els.wish, "");
  }

  if (!valid) {
    const firstInvalid = els.form.querySelector(".field.invalid input, .field.invalid textarea");
    if (firstInvalid) firstInvalid.focus();
  }

  return valid;
}

function setSubmitting(isSubmitting) {
  state.submitting = isSubmitting;
  els.submitBtn.disabled = isSubmitting;
  els.submitBtn.classList.toggle("is-loading", isSubmitting);
  els.submitLabel.textContent = isSubmitting ? "Отправляем к звёздам…" : "Исполнить желание";
}

/* --------------------------------------------------------------------------
   Работа с API желаний
   -------------------------------------------------------------------------- */

async function refresh({ quiet = true } = {}) {
  if (!state.user || state.polling) return;
  state.polling = true;
  const version = state.dataVersion;

  try {
    const response = await fetch("/api/wishes", { cache: "no-store" });
    if (response.status === 401) {
      handleSessionLost();
      return;
    }
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (version !== state.dataVersion) return;

    if (data.viewer) applyUser(data.viewer);
    state.wishes = Array.isArray(data.wishes) ? data.wishes : [];
    state.quota = data.quota || state.quota;
    setConnection(true);
    updateQuota();
    render();
    updateOpenDrawer();
  } catch (error) {
    setConnection(false);
    if (!quiet) {
      toast("Не удалось загрузить список желаний. Проверьте, запущен ли сервер.", "error");
    }
  } finally {
    state.polling = false;
  }
}

async function submitWish(event) {
  event.preventDefault();
  if (state.submitting || !state.user) return;
  if (!validateWishForm()) return;

  const name = els.name.value.trim();
  const wish = els.wish.value.trim();

  setSubmitting(true);
  try {
    const response = await fetch("/api/wishes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, wish }),
    });

    if (response.status === 401) {
      handleSessionLost();
      return;
    }

    let payload = {};
    payload = await readJson(response);

    if (!response.ok || !payload.wish) {
      throw new Error(payload.error || "Не удалось сохранить желание.");
    }

    state.dataVersion += 1;
    if (payload.quota) {
      state.quota = payload.quota;
      updateQuota();
    }
    state.wishes = [payload.wish, ...state.wishes.filter((item) => item.id !== payload.wish.id)];
    render();

    els.form.reset();
    updateCounters();
    setConnection(true);
    toast(`Желание №${payload.wish.id} сохранено. Звёзды уже читают его ✦`, "success");
    els.name.focus();

    refresh({ quiet: true });
  } catch (error) {
    const message = error instanceof TypeError
      ? "Не удалось соединиться с сервером. Проверьте, запущен ли он."
      : (error.message || "Не удалось сохранить желание. Попробуйте ещё раз.");
    setConnection(!(error instanceof TypeError));
    toast(message, "error");
  } finally {
    setSubmitting(false);
  }
}

async function retryWish(wishId) {
  try {
    const response = await fetch(`/api/wishes/${wishId}/retry`, {
      method: "POST",
      cache: "no-store",
    });

    if (response.status === 401) {
      handleSessionLost();
      return;
    }

    let payload = {};
    payload = await readJson(response);

    if (!response.ok) {
      toast(payload.error || "Не удалось повторить обработку.", "error");
      return;
    }

    if (payload.quota) {
      state.quota = payload.quota;
      updateQuota();
    }
    if (payload.wish) {
      state.wishes = state.wishes.map((item) => (
        item.id === wishId ? payload.wish : item
      ));
      state.dataVersion += 1;
      render();
    }

    toast(`Желание №${wishId}: повторная обработка запущена. Это та же заявка ✦`, "success");
    refresh({ quiet: true });
  } catch (error) {
    setConnection(false);
    toast("Не удалось соединиться с сервером. Проверьте, запущен ли он.", "error");
  }
}

/* --------------------------------------------------------------------------
   Квота и таблица
   -------------------------------------------------------------------------- */

function updateQuota() {
  if (!els.quotaNote) return;
  const quota = state.quota;

  els.quotaNote.classList.remove("is-exhausted", "is-offline");

  if (!quota) {
    els.quotaNote.textContent = "";
    els.quotaNote.title = "Дневной лимит обращений к LLM";
    return;
  }

  if (!quota.configured) {
    els.quotaNote.textContent = "LLM не настроена";
    els.quotaNote.title = "Добавьте PROXYAPI_API_KEY в .env и перезапустите сервис";
    els.quotaNote.classList.add("is-offline");
    return;
  }

  const mode = quota.demo_mode ? "демо · " : "";
  if (quota.remaining <= 0) {
    els.quotaNote.textContent = `Лимит LLM исчерпан · ${quota.used} / ${quota.limit}`;
    els.quotaNote.title = "Новые заявки сохраняются без обращения к модели";
    els.quotaNote.classList.add("is-exhausted");
    return;
  }

  els.quotaNote.textContent = `LLM: ${mode}осталось ${quota.remaining} из ${quota.limit}`;
  els.quotaNote.title = `Сегодня израсходовано ${quota.used} из ${quota.limit} попыток`;
}

function createBadge(status) {
  const badge = document.createElement("span");
  badge.className = `badge ${STATUS_META[status]?.className || "badge-registered"}`;
  const dot = document.createElement("span");
  dot.className = "badge-dot";
  badge.append(dot, document.createTextNode(status));
  return badge;
}

function handleRowClick(wish) {
  if (wish.status === STATUS_SOLUTION && wish.solution) {
    openDetailDrawer(wish.id);
    return;
  }
  if (wish.status === STATUS_FORECASTING) {
    if (wish.processing) {
      toast("Звёзды уже готовят решение — загляните чуть позже ✧", "info");
    } else {
      toast("Ответа пока нет. Нажмите ↻ в строке, чтобы повторить обработку.", "info");
    }
    return;
  }
  toast("Желание зарегистрировано. Решение совсем скоро ✦", "info");
}

function render() {
  const wishes = state.wishes;
  const isAdmin = state.user?.role === ROLE_ADMIN;

  els.totalCount.textContent = String(wishes.length);
  els.solvedCount.textContent = String(wishes.filter((wish) => wish.status === STATUS_SOLUTION).length);

  const signature = JSON.stringify([
    state.user?.role || "",
    wishes.map((wish) => [
      wish.id,
      wish.status,
      Boolean(wish.solution),
      Boolean(wish.processing),
      wish.name,
      wish.wish,
      wish.user_login || "",
    ]),
  ]);
  if (signature === state.lastSignature) return;
  state.lastSignature = signature;

  const isEmpty = wishes.length === 0;
  els.tableScroll.classList.toggle("is-empty", isEmpty);
  els.table.hidden = isEmpty;
  els.emptyState.hidden = !isEmpty;

  const fragment = document.createDocumentFragment();
  const nextIds = new Set();

  wishes.forEach((wish, index) => {
    const row = document.createElement("tr");
    row.className = "wish-row";
    row.dataset.id = String(wish.id);

    const isSolved = wish.status === STATUS_SOLUTION && Boolean(wish.solution);
    if (isSolved) {
      row.classList.add("is-clickable");
      row.tabIndex = 0;
      row.setAttribute("aria-label", `Желание №${wish.id}. Открыть решение.`);
    }
    if (wish.id === state.selectedId) row.classList.add("is-selected");
    if (!state.knownIds.has(wish.id)) {
      row.classList.add("is-new");
      row.style.setProperty("--row-delay", `${Math.min(index * 45, 360)}ms`);
    }

    const numberCell = document.createElement("td");
    numberCell.className = "cell-num";
    numberCell.textContent = String(wish.id).padStart(3, "0");

    const nameCell = document.createElement("td");
    nameCell.className = "cell-name";
    nameCell.textContent = wish.name;
    nameCell.title = wish.name;

    const statusCell = document.createElement("td");
    statusCell.className = "cell-status";
    statusCell.append(createBadge(wish.status));

    if (wish.status === STATUS_FORECASTING && !wish.processing) {
      const retryBtn = document.createElement("button");
      retryBtn.type = "button";
      retryBtn.className = "retry-btn";
      retryBtn.textContent = "↻";
      retryBtn.title = "Повторить обработку этого желания";
      retryBtn.setAttribute("aria-label", `Повторить обработку желания №${wish.id}`);
      retryBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        retryBtn.disabled = true;
        retryWish(wish.id).finally(() => {
          retryBtn.disabled = false;
        });
      });
      statusCell.append(retryBtn);
    }

    const wishCell = document.createElement("td");
    wishCell.className = "cell-wish";
    wishCell.textContent = truncate(wish.wish, PREVIEW_LENGTH);
    wishCell.title = wish.wish;

    const cells = [numberCell, nameCell];
    if (isAdmin) {
      const ownerCell = document.createElement("td");
      ownerCell.className = "cell-owner";
      ownerCell.textContent = wish.user_login || "старая запись";
      ownerCell.title = wish.user_login || "Желание из версии без пользователей";
      cells.push(ownerCell);
    }
    cells.push(statusCell, wishCell);
    row.append(...cells);

    row.addEventListener("click", () => handleRowClick(wish));
    row.addEventListener("keydown", (event) => {
      if (!isSolved) return;
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        handleRowClick(wish);
      }
    });

    fragment.append(row);
    nextIds.add(wish.id);
  });

  els.tbody.replaceChildren(fragment);
  state.knownIds = nextIds;
}

/* --------------------------------------------------------------------------
   Панель решения
   -------------------------------------------------------------------------- */

function fillDrawer(wish) {
  els.detailNumber.textContent = `Желание № ${wish.id}`;
  els.detailName.textContent = wish.name;
  els.detailDate.textContent = formatDate(wish.created_at);
  els.detailWish.textContent = wish.wish;

  els.detailSolution.replaceChildren();
  const blocks = String(wish.solution || "").split(/\n{2,}/).filter((block) => block.trim());
  blocks.forEach((block) => {
    const paragraph = document.createElement("p");
    paragraph.textContent = block.trim();
    els.detailSolution.append(paragraph);
  });
}

function openDetailDrawer(wishId) {
  const wish = state.wishes.find((item) => item.id === wishId);
  if (!wish || wish.status !== STATUS_SOLUTION || !wish.solution) return;

  closeUsersDrawer();
  state.lastFocused = document.activeElement;
  state.selectedId = wishId;
  fillDrawer(wish);

  document.querySelectorAll(".wish-row.is-selected").forEach((row) => row.classList.remove("is-selected"));
  const selectedRow = els.tbody.querySelector(`tr[data-id="${wishId}"]`);
  if (selectedRow) selectedRow.classList.add("is-selected");

  els.drawer.classList.add("is-open");
  els.drawer.removeAttribute("inert");
  els.drawer.setAttribute("aria-hidden", "false");
  els.scrim.classList.add("is-open");
  document.body.classList.add("drawer-open");
  els.closeBtn.focus({ preventScroll: true });
}

function closeDetailDrawer(force = false) {
  if (!force && !els.drawer.classList.contains("is-open")) return;

  els.drawer.classList.remove("is-open");
  els.drawer.setAttribute("aria-hidden", "true");
  els.drawer.setAttribute("inert", "");
  els.scrim.classList.remove("is-open");
  state.selectedId = null;
  document.querySelectorAll(".wish-row.is-selected").forEach((row) => row.classList.remove("is-selected"));

  if (!els.usersDrawer.classList.contains("is-open")) {
    document.body.classList.remove("drawer-open");
  }

  if (!force && state.lastFocused && state.lastFocused.isConnected) {
    state.lastFocused.focus({ preventScroll: true });
  }
}

function updateOpenDrawer() {
  if (!state.selectedId || !els.drawer.classList.contains("is-open")) return;
  const wish = state.wishes.find((item) => item.id === state.selectedId);
  if (wish && wish.status === STATUS_SOLUTION && wish.solution) {
    fillDrawer(wish);
  } else {
    closeDetailDrawer();
  }
}

/* --------------------------------------------------------------------------
   Панель администратора: пользователи
   -------------------------------------------------------------------------- */

function openUsersDrawer() {
  if (state.user?.role !== ROLE_ADMIN) return;
  closeDetailDrawer();

  state.lastFocused = document.activeElement;
  state.usersError = "";
  els.usersDrawer.classList.add("is-open");
  els.usersDrawer.removeAttribute("inert");
  els.usersDrawer.setAttribute("aria-hidden", "false");
  els.usersScrim.classList.add("is-open");
  document.body.classList.add("drawer-open");
  els.usersClose.focus({ preventScroll: true });
  loadUsers();
}

function closeUsersDrawer(force = false) {
  if (!force && !els.usersDrawer.classList.contains("is-open")) return;

  els.usersDrawer.classList.remove("is-open");
  els.usersDrawer.setAttribute("aria-hidden", "true");
  els.usersDrawer.setAttribute("inert", "");
  els.usersScrim.classList.remove("is-open");

  if (!els.drawer.classList.contains("is-open")) {
    document.body.classList.remove("drawer-open");
  }

  if (!force && state.lastFocused && state.lastFocused.isConnected) {
    state.lastFocused.focus({ preventScroll: true });
  }
}

async function loadUsers() {
  if (state.user?.role !== ROLE_ADMIN || state.usersLoading) return;
  state.usersLoading = true;
  state.usersError = "";
  renderUsers();

  try {
    const response = await fetch("/api/admin/users", { cache: "no-store" });
    if (response.status === 401) {
      handleSessionLost();
      return;
    }
    const payload = await readJson(response);
    if (!response.ok) {
      throw new Error(payload.error || "Не удалось загрузить пользователей.");
    }
    if (payload.viewer) applyUser(payload.viewer);
    state.users = Array.isArray(payload.users) ? payload.users : [];
    setConnection(true);
  } catch (error) {
    if (error instanceof TypeError) setConnection(false);
    state.usersError = error.message || "Не удалось загрузить пользователей.";
    toast(state.usersError, "error");
  } finally {
    state.usersLoading = false;
    renderUsers();
  }
}

function createRoleBadge(role) {
  const badge = document.createElement("span");
  const isAdmin = role === ROLE_ADMIN;
  badge.className = `user-role-badge ${isAdmin ? "is-admin" : "is-user"}`;
  badge.textContent = isAdmin ? "администратор" : "пользователь";
  return badge;
}

function renderUsers() {
  const users = state.users;
  els.usersCount.textContent = `${users.length} ${plural(users.length, [
    "участник", "участника", "участников",
  ])}`;

  if (state.usersLoading) {
    els.usersList.replaceChildren();
    const loading = document.createElement("p");
    loading.className = "users-loading";
    loading.textContent = "Загружаем список участников…";
    els.usersList.append(loading);
    return;
  }

  if (state.usersError) {
    els.usersList.replaceChildren();
    const error = document.createElement("div");
    error.className = "users-error";
    const text = document.createElement("p");
    text.textContent = state.usersError;
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "captcha-refresh";
    retry.textContent = "Попробовать снова";
    retry.addEventListener("click", () => loadUsers());
    error.append(text, retry);
    els.usersList.append(error);
    return;
  }

  if (!users.length) {
    els.usersList.replaceChildren();
    const empty = document.createElement("p");
    empty.className = "users-loading";
    empty.textContent = "Пользователей пока нет.";
    els.usersList.append(empty);
    return;
  }

  const fragment = document.createDocumentFragment();
  const me = state.user;

  users.forEach((user) => {
    const isSelf = me && user.id === me.id;
    const card = document.createElement("article");
    card.className = "user-card";
    card.dataset.userId = String(user.id);
    if (user.blocked) card.classList.add("is-blocked");

    const head = document.createElement("div");
    head.className = "user-card-head";

    const avatar = document.createElement("span");
    avatar.className = "user-card-avatar";
    avatar.setAttribute("aria-hidden", "true");
    avatar.textContent = Array.from(user.login)[0]?.toUpperCase() || "?";

    const identity = document.createElement("div");
    identity.className = "user-card-identity";
    const nameLine = document.createElement("div");
    nameLine.className = "user-card-name";
    const name = document.createElement("strong");
    name.textContent = user.login;
    nameLine.append(name);
    if (isSelf) {
      const you = document.createElement("span");
      you.className = "you-mark";
      you.textContent = "вы";
      nameLine.append(you);
    }
    const badges = document.createElement("div");
    badges.className = "user-card-badges";
    badges.append(createRoleBadge(user.role));
    if (user.blocked) {
      const blocked = document.createElement("span");
      blocked.className = "user-status-badge is-blocked";
      blocked.textContent = "заблокирован";
      badges.append(blocked);
    }
    identity.append(nameLine, badges);
    head.append(avatar, identity);

    const meta = document.createElement("p");
    meta.className = "user-card-meta";
    const wishCount = Number(user.wish_count) || 0;
    meta.textContent =
      `ID ${user.id} · ${formatDate(user.created_at)} · ` +
      `${wishCount} ${plural(wishCount, ["желание", "желания", "желаний"])}`;

    const actions = document.createElement("div");
    actions.className = "user-card-actions";

    const blockAction = user.blocked ? "unblock" : "block";
    const blockBtn = document.createElement("button");
    blockBtn.type = "button";
    blockBtn.className = `user-action ${user.blocked ? "is-positive" : "is-danger"}`;
    blockBtn.dataset.action = blockAction;
    blockBtn.dataset.id = String(user.id);
    blockBtn.textContent = user.blocked ? "Разблокировать" : "Заблокировать";
    if (isSelf && !user.blocked) {
      blockBtn.disabled = true;
      blockBtn.title = "Нельзя заблокировать самого себя";
    }
    actions.append(blockBtn);

    if (user.role !== ROLE_ADMIN) {
      const promoteBtn = document.createElement("button");
      promoteBtn.type = "button";
      promoteBtn.className = "user-action is-gold";
      promoteBtn.dataset.action = "make-admin";
      promoteBtn.dataset.id = String(user.id);
      promoteBtn.textContent = "Сделать админом";
      actions.append(promoteBtn);
    }

    card.append(head, meta, actions);
    fragment.append(card);
  });

  els.usersList.replaceChildren(fragment);
}

async function changeUser(userId, action) {
  if (state.usersBusyIds.has(userId)) return;
  state.usersBusyIds.add(userId);
  renderUsersBusyState();

  try {
    const payload = await apiRequest(`/api/admin/users/${userId}/${action}`, {
      method: "POST",
      cache: "no-store",
    });
    const index = state.users.findIndex((user) => user.id === userId);
    if (index >= 0 && payload.user) {
      state.users[index] = { ...state.users[index], ...payload.user };
    }
    if (payload.viewer) applyUser(payload.viewer);

    const login = payload.user?.login || `#${userId}`;
    const messages = {
      block: `Пользователь ${login} заблокирован. Все его сессии завершены.`,
      unblock: `Пользователь ${login} разблокирован.`,
      "make-admin": `Пользователь ${login} теперь администратор портала.`,
    };
    toast(messages[action] || "Готово.", "success");
  } catch (error) {
    if (error.status === 401) {
      handleSessionLost();
      return;
    }
    toast(error.message || "Не удалось выполнить действие.", "error");
  } finally {
    state.usersBusyIds.delete(userId);
    renderUsers();
  }
}

function renderUsersBusyState() {
  const busy = state.usersBusyIds;
  els.usersList.querySelectorAll("button[data-id]").forEach((button) => {
    if (busy.has(Number(button.dataset.id))) {
      button.disabled = true;
    }
  });
}

/* --------------------------------------------------------------------------
   События и запуск
   -------------------------------------------------------------------------- */

/* --------------------------------------------------------------------------
   Темы оформления
   -------------------------------------------------------------------------- */

const THEME_STORAGE_KEY = "wish-theme";
const DEFAULT_THEME = "ng-2027";
const THEME_COLORS = {
  "ng-2027": "#081a33",
  wishes: "#120826",
};
const THEME_GLYPHS = {
  "ng-2027": "❄",
  wishes: "✦",
};

function normalizeTheme(value) {
  return value === "wishes" ? "wishes" : DEFAULT_THEME;
}

function applyTheme(value, { persist = false } = {}) {
  const theme = normalizeTheme(value);
  document.documentElement.dataset.theme = theme;
  document.documentElement.style.colorScheme = "dark";

  els.themeOptions.forEach((button) => {
    const active = button.dataset.themeValue === theme;
    button.setAttribute("aria-pressed", active ? "true" : "false");
    button.classList.toggle("is-active", active);
  });

  const glyph = THEME_GLYPHS[theme] || THEME_GLYPHS[DEFAULT_THEME];
  els.themeGlyphs.forEach((node) => {
    node.textContent = glyph;
  });

  const meta = document.getElementById("themeColor");
  if (meta) {
    meta.setAttribute("content", THEME_COLORS[theme] || THEME_COLORS[DEFAULT_THEME]);
  }

  if (persist) {
    try {
      localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch (error) {
      // В приватном режиме localStorage может быть недоступен — тема останется на текущий сеанс.
    }
  }

  return theme;
}

function initTheme() {
  let saved = null;
  try {
    saved = localStorage.getItem(THEME_STORAGE_KEY);
  } catch (error) {
    saved = null;
  }
  applyTheme(saved || DEFAULT_THEME);
}

function bindEvents() {
  // Тема оформления
  if (els.themeSwitch) {
    els.themeSwitch.addEventListener("click", (event) => {
      const button = event.target.closest(".theme-option");
      if (!button) return;
      applyTheme(button.dataset.themeValue, { persist: true });
    });
  }

  // Аутентификация
  els.loginTab.addEventListener("click", () => switchAuthMode("login"));
  els.registerTab.addEventListener("click", () => switchAuthMode("register"));
  els.toRegister.addEventListener("click", () => switchAuthMode("register"));
  els.toLogin.addEventListener("click", () => switchAuthMode("login"));
  els.loginForm.addEventListener("submit", submitLogin);
  els.registerForm.addEventListener("submit", submitRegister);
  els.captchaRefresh.addEventListener("click", loadCaptcha);
  els.logoutBtn.addEventListener("click", logout);

  [els.loginLogin, els.loginPassword].forEach((input) => {
    input.addEventListener("input", () => {
      setAlert(els.loginAlert, "");
      const field = input === els.loginLogin ? els.loginLoginField : els.loginPasswordField;
      const errorEl = input === els.loginLogin ? els.loginLoginError : els.loginPasswordError;
      if (field.classList.contains("invalid")) setFieldError(field, errorEl, input, "");
    });
  });

  [
    [els.regLogin, els.regLoginField, els.regLoginError],
    [els.regPassword, els.regPasswordField, els.regPasswordError],
    [els.regCaptcha, els.regCaptchaField, els.regCaptchaError],
  ].forEach(([input, field, errorEl]) => {
    input.addEventListener("input", () => {
      setAlert(els.registerAlert, "");
      if (field.classList.contains("invalid")) {
        setFieldError(field, errorEl, input, "");
      }
    });
  });

  // Желания
  els.form.addEventListener("submit", submitWish);

  [els.name, els.wish].forEach((input) => {
    input.addEventListener("input", () => {
      updateCounters();
      const field = input === els.name ? els.nameField : els.wishField;
      const errorEl = input === els.name ? els.nameError : els.wishError;
      if (field.classList.contains("invalid")) {
        setFieldError(field, errorEl, input, "");
      }
    });
  });

  // Панели
  els.closeBtn.addEventListener("click", closeDetailDrawer);
  els.scrim.addEventListener("click", closeDetailDrawer);
  els.usersBtn.addEventListener("click", openUsersDrawer);
  els.usersClose.addEventListener("click", closeUsersDrawer);
  els.usersScrim.addEventListener("click", closeUsersDrawer);
  els.usersList.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-action]");
    if (!button) return;
    const userId = Number(button.dataset.id);
    const action = button.dataset.action;
    if (!userId || !action) return;
    changeUser(userId, action);
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (els.usersDrawer.classList.contains("is-open")) {
      closeUsersDrawer();
    } else {
      closeDetailDrawer();
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && state.user) {
      refresh({ quiet: true });
    }
  });
}

async function bootstrap() {
  try {
    const data = await apiRequest("/api/auth/me");
    setConnection(true);
    if (data.user) {
      applyUser(data.user);
      showApp();
    } else {
      showAuth("login");
    }
  } catch (error) {
    setConnection(false);
    showAuth("login");
    toast("Сервер недоступен. Проверьте, запущен ли backend.", "error");
  }

  window.setInterval(() => {
    if (state.user && document.visibilityState === "visible") {
      refresh({ quiet: true });
    }
  }, POLL_INTERVAL_MS);
}

function init() {
  initTheme();
  buildStars();
  buildSparkles();
  buildConfetti();
  bindEvents();
  updateCounters();
  updateQuota();
  bootstrap();
}

init();
