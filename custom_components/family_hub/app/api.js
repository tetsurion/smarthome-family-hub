// Вход через Home Assistant и обмен данными с интеграцией.
const TOKENS = "family_hub_tokens";
const SAVED = "family_hub_state";
const LOGIN = "family_hub_login";
const HOME = "/family/";
const API = "/api/family_hub";
const clientId = `${location.origin}/`;

export class Offline extends Error {}
export class LoggedOut extends Error {}

export const store = {
  get(key) {
    try { return JSON.parse(localStorage.getItem(key)); } catch { return null; }
  },
  set(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* нет места */ }
  },
  remove(key) {
    try { localStorage.removeItem(key); } catch { /* недоступно */ }
  },
};

let tokens = store.get(TOKENS);
let refreshing = null;

export const loggedIn = () => Boolean(tokens);
export const savedState = () => store.get(SAVED);

export function login() {
  const state = crypto.randomUUID?.() ?? Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16)).join("");
  store.set(LOGIN, state);
  const query = new URLSearchParams({ response_type: "code", client_id: clientId, redirect_uri: location.origin + HOME, state });
  location.assign(`/auth/authorize?${query}`);
}

async function tokenRequest(fields) {
  let response;
  try {
    response = await fetch("/auth/token", { method: "POST", body: new URLSearchParams({ client_id: clientId, ...fields }) });
  } catch { throw new Offline(); }
  if (response.status === 400 || response.status === 401 || response.status === 403) throw new LoggedOut();
  if (!response.ok) throw new Offline();
  return response.json();
}

function keep(data) {
  tokens = { refresh: data.refresh_token ?? tokens?.refresh, access: data.access_token, expires: Date.now() + data.expires_in * 1000 };
  store.set(TOKENS, tokens);
}

// Возврат со страницы входа: обменять одноразовый код на ключ
export async function finishLogin() {
  const query = new URLSearchParams(location.search);
  const code = query.get("code");
  if (!code) return;
  const expected = store.get(LOGIN);
  store.remove(LOGIN);
  history.replaceState(null, "", HOME);
  if (!expected || query.get("state") !== expected) return;
  keep(await tokenRequest({ grant_type: "authorization_code", code }));
}

function forget() {
  tokens = null;
  for (const key of [TOKENS, SAVED]) store.remove(key);
  try {
    for (const key of Object.keys(localStorage)) if (key.startsWith("family_hub_")) localStorage.removeItem(key);
  } catch { /* недоступно */ }
  globalThis.caches?.delete("family-hub-photos-v1");
}

export async function logout() {
  const token = tokens?.refresh;
  forget();
  if (token) await fetch("/auth/revoke", { method: "POST", body: new URLSearchParams({ token }) }).catch(() => {});
}

async function access(force = false) {
  if (!tokens) throw new LoggedOut();
  if (!force && tokens.expires - Date.now() > 60_000) return tokens.access;
  refreshing ??= tokenRequest({ grant_type: "refresh_token", refresh_token: tokens.refresh })
    .then(keep, (error) => { if (error instanceof LoggedOut) forget(); throw error; })
    .finally(() => { refreshing = null; });
  await refreshing;
  return tokens.access;
}

async function readError(response) {
  try { return (await response.json()).message; } catch { return null; }
}

export async function request(method, path, body) {
  for (let attempt = 0; ; attempt++) {
    const token = await access(attempt > 0);
    let response;
    try {
      response = await fetch(API + path, {
        method,
        cache: "no-store",
        headers: { Authorization: `Bearer ${token}`, ...(body ? { "Content-Type": "application/json" } : {}) },
        body: body ? JSON.stringify(body) : undefined,
      });
    } catch { throw new Offline(); }
    if (response.status === 401 && attempt === 0) continue;
    if (response.status >= 502) throw response.status === 503 ? new Error((await readError(response)) ?? "Сервер недоступен") : new Offline();
    if (!response.ok) throw new Error((await readError(response)) ?? `Ошибка сервера (${response.status})`);
    return response.json();
  }
}

export async function loadState() {
  const data = await request("GET", "/state");
  store.set(SAVED, data);
  return data;
}

// XMLHttpRequest, потому что fetch не показывает ход отправки
export async function upload(recipeId, blob, step, onProgress) {
  const token = await access();
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API}/recipes/${recipeId}/media${step ? `?step=${step}` : ""}`);
    xhr.setRequestHeader("Authorization", `Bearer ${token}`);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.upload.onprogress = (event) => event.lengthComputable && onProgress(event.loaded / event.total);
    xhr.onerror = () => reject(new Offline());
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch { /* не JSON */ }
      if (xhr.status === 200) resolve(data);
      else reject(new Error(data.message ?? `Файл не загрузился (${xhr.status})`));
    };
    xhr.send(blob);
  });
}
