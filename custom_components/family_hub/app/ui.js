// Маленькие помощники: элементы, окна, даты.

export function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props ?? {})) {
    if (value == null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node && key !== "list" && key !== "form") node[key] = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat(Infinity).filter((child) => child != null && child !== false));
  return node;
}

const PATHS = {
  today: "M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6 7 7M17 17l1.4 1.4M5.6 18.4 7 17M17 7l1.4-1.4M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z",
  calendar: "M5 5h14a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1zM4 10h16M8 3v4M16 3v4",
  recipes: "M7 3v7a2.5 2.5 0 0 0 5 0V3M9.5 3v18M17 21v-7M17 14c-2 0-3-2-3-5s1.2-6 3-6z",
  purchases: "M5 8h14l-1 12H6zM9 8V7a3 3 0 0 1 6 0v1",
  check: "M5 12.5 10 17.5 19 7",
  link: "M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1",
  transport: "M7 4h10a2 2 0 0 1 2 2v9a3 3 0 0 1-3 3H8a3 3 0 0 1-3-3V6a2 2 0 0 1 2-2zM5 11h14M9 18l-2 3M15 18l2 3M9 14.5h.01M15 14.5h.01",
  more: "M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z",
  tune: "M4 7h10M18 7h2M4 17h2M10 17h10M16 5v4M8 15v4",
  grip: "M5 8h14M5 12h14M5 16h14",
  star: "M12 4l2.4 5 5.6.8-4 3.9.9 5.5-4.9-2.6-4.9 2.6.9-5.5-4-3.9 5.6-.8z",
  films: "M4 5h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1zM8 21h8M10.5 8.5v5l4-2.5z",
  ideas: "M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.5.9 1.2.9 2.1h5.2c0-.9.3-1.6.9-2.1A6 6 0 0 0 12 3z",
  subscriptions: "M4 6h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1zM3 10h18M7 15h3",
  plus: "M12 5v14M5 12h14",
  back: "M15 5l-7 7 7 7",
  next: "M9 5l7 7-7 7",
  close: "M6 6l12 12M18 6 6 18",
  people: "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM2.5 20c0-3.5 3-6 6.5-6s6.5 2.5 6.5 6M16 4.3a3.5 3.5 0 0 1 0 6.4M18 14.5c2.2.8 3.5 2.9 3.5 5.5",
  lock: "M6 11h12v9H6zM8.5 11V8a3.5 3.5 0 0 1 7 0v3",
  repeat: "M4 11a7 7 0 0 1 12-4l3 3M19 5v5h-5M20 13a7 7 0 0 1-12 4l-3-3M5 19v-5h5",
  bell: "M6 17V11a6 6 0 0 1 12 0v6l1.5 1.5h-15zM10 21h4",
  search: "M11 5a6 6 0 1 0 0 12 6 6 0 0 0 0-12zM15.5 15.5 20 20",
  photo: "M4 7h4l1.5-2h5L16 7h4v12H4zM12 10a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
  play: "M8 5v14l11-7z",
  person: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21c0-4 3.5-6.5 8-6.5s8 2.5 8 6.5",
};

export function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.classList.add("icon");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", PATHS[name]);
  svg.append(path);
  return svg;
}

export const iconButton = (name, label, onclick, extra = "") =>
  h("button", { type: "button", class: `icon-button ${extra}`, "aria-label": label, title: label, onclick }, icon(name));

// --- окна. Кнопка «Назад» на телефоне закрывает верхнее окно

const stack = [];
let leaving = false;

// Что делать по «Назад», когда окон нет
let rootBack = null;
export const onRootBack = (action) => { rootBack = action; };

export function goBack() {
  // Двойное нажатие не должно закрыть два окна
  if (leaving) return;
  leaving = true;
  history.back();
}

export function openLayer(build, { full = false, guard = null, onclose = null } = {}) {
  const layer = { guard, onclose, previous: document.activeElement };
  layer.close = () => {
    layer.force = true;
    // Закрыть можно только верхнее окно, остальные дождутся своей очереди
    if (stack.at(-1) === layer) goBack();
  };
  const panel = h("div", { class: full ? "page" : "sheet", role: "dialog", "aria-modal": "true", tabIndex: -1 });
  layer.node = h("div", { class: full ? "layer layer-full" : "layer", onclick: (event) => { if (event.target === layer.node) goBack(); } }, panel);
  layer.render = () => {
    const top = panel.scrollTop;
    const next = build(layer);
    if (!next) { layer.close(); return; }
    panel.replaceChildren(...[next].flat());
    panel.scrollTop = top;
  };
  stack.push(layer);
  document.querySelector(".toast")?.remove();
  history.pushState({ depth: stack.length }, "");
  layer.render();
  document.body.append(layer.node);
  document.body.classList.add("locked");
  panel.focus({ preventScroll: true });
  return layer;
}

function dropTop() {
  const layer = stack.pop();
  layer.node.remove();
  layer.onclose?.();
  layer.previous?.focus?.({ preventScroll: true });
  document.body.classList.toggle("locked", stack.length > 0);
}

addEventListener("popstate", () => {
  leaving = false;
  const top = stack.at(-1);
  if (!top) { rootBack?.(); return; }
  if (!top.force && top.guard?.()) {
    history.pushState({ depth: stack.length }, "");
    ask("Закрыть без сохранения?", [{ label: "Закрыть", value: true, danger: true }]).then((yes) => yes && top.close());
    return;
  }
  dropTop();
  if (stack.at(-1)?.force) goBack();
});

addEventListener("keydown", (event) => { if (event.key === "Escape" && stack.length) goBack(); });

export const refreshLayers = () => stack.filter((layer) => layer.live).forEach((layer) => layer.render());

export function ask(title, options, text = "") {
  return new Promise((resolve) => {
    let answer = null;
    openLayer((layer) => h("div", { class: "ask" },
      h("h2", {}, title),
      text && h("p", {}, text),
      options.map((option) => h("button", { type: "button", class: option.danger ? "button danger" : "button", onclick: () => { answer = option.value; layer.close(); } }, option.label)),
      h("button", { type: "button", class: "button quiet", onclick: () => layer.close() }, "Отмена"),
    ), { onclose: () => setTimeout(() => resolve(answer)) });
  });
}

let toastTimer;
export function toast(text, action = null) {
  document.querySelector(".toast")?.remove();
  clearTimeout(toastTimer);
  const node = h("div", { class: "toast", role: "status" }, text, action && h("button", { type: "button", onclick: () => { node.remove(); action.run(); } }, action.label));
  document.body.append(node);
  toastTimer = setTimeout(() => node.remove(), action ? 6000 : Math.max(2200, text.length * 70));
}

// --- поля форм

export const field = (label, control, hint) =>
  h("label", { class: "field" }, h("span", { class: "label" }, label), control, hint && h("span", { class: "hint" }, hint));

export function segment(label, options, value, onchange) {
  const group = h("div", { class: "segment", role: "radiogroup", "aria-label": label });
  const draw = (selected) => group.replaceChildren(...options.map(([key, text]) =>
    h("button", { type: "button", role: "radio", "aria-checked": String(key === selected), onclick: () => { draw(key); onchange(key); } }, text)));
  draw(value);
  return h("div", { class: "field" }, h("span", { class: "label" }, label), group);
}

export function grow(area) {
  const fit = () => { area.style.height = "auto"; area.style.height = `${area.scrollHeight + 2}px`; };
  area.addEventListener("input", fit);
  requestAnimationFrame(fit);
  return area;
}

// --- даты. Строка ГГГГ-ММ-ДД всегда читается как местный день

export const pad = (number) => String(number).padStart(2, "0");
export const toDate = (iso) => new Date(`${iso}T12:00:00`);
export const toIso = (date) => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
export const today = () => toIso(new Date());
export const addDays = (iso, days) => { const date = toDate(iso); date.setDate(date.getDate() + days); return toIso(date); };
export const daysBetween = (from, to) => Math.round((toDate(to) - toDate(from)) / 86_400_000);

const format = (options) => { const f = new Intl.DateTimeFormat("ru-RU", options); return (iso) => f.format(toDate(iso)); };
export const dayMonth = format({ day: "numeric", month: "long" });
export const dayMonthYear = (iso) => format({ day: "numeric", month: "long", year: "numeric" })(iso).replace(" г.", "");
export const weekday = format({ weekday: "long" });
export const weekdayShort = format({ weekday: "short" });
export const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

export function relativeDay(iso) {
  const days = daysBetween(today(), iso);
  if (days === 0) return "Сегодня";
  if (days === 1) return "Завтра";
  return `${capital(weekday(iso))}, ${dayMonth(iso)}`;
}

export function plural(number, one, few, many) {
  const tens = number % 100, units = number % 10;
  if (tens > 10 && tens < 20) return many;
  return units === 1 ? one : units > 1 && units < 5 ? few : many;
}
