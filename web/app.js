"use strict";

const form = document.querySelector("#connection-form");
const fields = document.querySelector("#connection-fields");
const room = document.querySelector("#room");
const seat = document.querySelector("#seat");
const password = document.querySelector("#password");
const defaultLogin = document.querySelector("#default-login");
const dependencyAction = document.querySelector("#dependency-action");
const installButton = document.querySelector("#install-dependencies");
const stopButton = document.querySelector("#stop-client");
const status = document.querySelector("#status");

const shareRows = [...document.querySelectorAll(".open-button")].map((button) => {
  const label = button.dataset.share;
  const row = document.querySelector(`#share-${label}`);
  return {label, button, path: row.querySelector(".share-path"), status: row.querySelector(".share-status")};
});

const shareMessages = {
  idle: "Ожидает подключения",
  working: "Подключение…",
  connected: "Подключён",
  error: "Ошибка подключения",
};

let state = null;
let busy = false;
let closed = false;
let passwordInitialized = false;
let passwordEdited = false;
let autoConnectPending = true;
let refreshTimer;
let refreshVersion = 0;

function showStatus(message, failed = false) {
  status.textContent = message;
  status.classList.toggle("error-message", failed);
}

function render() {
  if (!state) return;

  if (!passwordInitialized) {
    if (!passwordEdited) password.value = state.default_password || "";
    passwordInitialized = true;
  }

  fields.disabled = closed || busy || !state.ready || state.running || state.installing;
  defaultLogin.hidden = !state.default_user;
  if (state.default_user) defaultLogin.textContent = `Использовать ${state.default_user}`;
  dependencyAction.hidden = state.ready && !state.installing;
  installButton.disabled = closed || busy || state.installing;
  installButton.textContent = state.installing ? "Установка зависимостей…" : "Установить зависимости";
  stopButton.disabled = closed || busy || state.running || state.installing;

  for (const row of shareRows) {
    const share = state.shares?.[row.label];
    if (!share) continue;
    row.path.textContent = share.host && share.resource ? `//${share.host}/${share.resource}` : "";
    row.status.dataset.state = share.state;
    row.status.textContent = share.message || shareMessages[share.state] || "";
    row.button.disabled = closed || busy || !share.open;
  }
}

async function request(path, data) {
  const options = {cache: "no-store"};
  if (data !== undefined) {
    options.method = "POST";
    options.headers = {"Content-Type": "application/json"};
    options.body = JSON.stringify(data);
  }
  const response = await fetch(`./api/${path}`, options);
  const result = await response.json().catch(() => {
    throw new Error("Локальный клиент не ответил.");
  });
  if (!response.ok || result.ok === false) {
    throw new Error(result.message || "Не удалось выполнить запрос.");
  }
  return result;
}

async function refresh(keepMessage = false) {
  if (closed) return;
  clearTimeout(refreshTimer);
  const version = ++refreshVersion;
  try {
    const next = await request("state");
    if (version !== refreshVersion) return;
    state = next;
    render();
    if (!keepMessage && !busy) showStatus(state.message || "");
    if (autoConnectPending && state.ready && !state.installing) {
      autoConnectPending = false;
      const idle = Object.values(state.shares).every((share) => share.state === "idle");
      if (idle && !state.running && !passwordEdited && state.default_user && password.value) {
        connect(true);
        return;
      }
    }
    if (state.running || state.installing || !state.ready) {
      refreshTimer = setTimeout(refresh, 1200);
    }
  } catch (error) {
    if (version !== refreshVersion) return;
    if (!keepMessage && !busy) showStatus(error.message || "Клиент недоступен.", true);
    refreshTimer = setTimeout(refresh, 2500);
  }
}

async function act(action, data) {
  if (closed || busy) return;
  busy = true;
  clearTimeout(refreshTimer);
  refreshVersion += 1;
  render();
  try {
    const reply = await request(action, data);
    closed = action === "stop";
    showStatus(reply.message || (closed ? "Клиент завершён. Можно закрыть вкладку." : ""));
  } catch (error) {
    showStatus(error.message || "Не удалось выполнить действие.", true);
  } finally {
    busy = false;
    render();
    if (!closed) await refresh(true);
  }
}

function connect(useDefault) {
  if (!password.reportValidity()) return;
  act("connect", {room: room.value, seat: seat.value, password: password.value, use_default: useDefault});
}

password.addEventListener("input", () => { passwordEdited = true; });
form.addEventListener("submit", (event) => {
  event.preventDefault();
  connect(false);
});
defaultLogin.addEventListener("click", () => connect(true));
installButton.addEventListener("click", () => act("install", {}));
stopButton.addEventListener("click", () => act("stop", {}));
for (const row of shareRows) row.button.addEventListener("click", () => act("open", {label: row.label}));
refresh();
