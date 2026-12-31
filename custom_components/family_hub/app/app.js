import { finishLogin, loadState, loggedIn, LoggedOut, login, logout, Offline, request, savedState, store, upload } from "./api.js";
import { addDays, ask, capital, dayMonth, dayMonthYear, daysBetween, field, goBack, grow, h, icon, iconButton, onRootBack, openLayer, pad, plural, refreshLayers, relativeDay, segment, toast, today, toDate, toIso, weekday, weekdayShort } from "./ui.js";

const root = document.getElementById("app");
const CATEGORIES = [["dessert", "Десерты"], ["asian", "Азиатское"], ["other", "Прочее"]];
const PERIODS = [["weekly", "неделя"], ["monthly", "месяц"], ["quarterly", "квартал"], ["yearly", "год"]];
const REPEATS = [["none", "Не повторять"], ["daily", "Каждый день"], ["weekly", "Каждую неделю"], ["monthly", "Каждый месяц"], ["yearly", "Каждый год"]];
const MAX_VIDEO = 50 * 1024 * 1024;

const FILMS = [["movie", "Фильмы"], ["series", "Сериалы"], ["anime", "Аниме"]];
const LISTS = [["grocery", "Продуктовые"], ["later", "Долгосрочные"]];

const view = { tab: "today", list: "grocery", film: "movie", month: today().slice(0, 7), day: today(), search: "", category: "" };
let data = null;
let online = true;
let savedAt = null;
let drawnDay = today();
// Растёт при каждой быстрой правке, чтобы опоздавший ответ сервера её не отменил
let edits = 0;
let sending = 0;
// Табло живёт отдельно от записей: оно устаревает за минуту
let board = null;
let boardAt = 0;
let boardBusy = false;

// --- обмен данными

const fingerprint = (state) => JSON.stringify(state, (key, value) => (key === "url" || key === "now" ? undefined : value));

async function refresh() {
  if (!loggedIn()) return;
  const before = edits;
  try {
    const next = await loadState();
    if (before !== edits || sending) return;
    // Старые подписанные ссылки живут сутки: не перерисовываем фото зря
    const urls = new Map(data?.recipes.flatMap((r) => r.media).map((m) => [m.id, m]) ?? []);
    for (const item of next.recipes.flatMap((r) => r.media)) {
      const old = urls.get(item.id);
      item.at = Date.now();
      if (old?.at && Date.now() - old.at < 12 * 3600_000) Object.assign(item, { url: old.url, at: old.at });
    }
    const changed = !data || !online || fingerprint(next) !== fingerprint(data) || drawnDay !== today();
    data = next;
    online = true;
    savedAt = null;
    if (changed) redraw();
  } catch (error) {
    if (error instanceof LoggedOut) { data = null; showLogin("Нужно войти снова."); return; }
    if (online || !data) {
      online = false;
      data ??= savedState();
      if (data && !data.films) data = null;
      savedAt = data?.now ?? null;
      if (data) redraw(); else showProblem(error);
    }
    if (!(error instanceof Offline)) toast(error.message);
  }
}

function redraw() { drawnDay = today(); render(); refreshLayers(); }

async function save(button, action, done) {
  if (!canWrite()) return;
  if (button) button.disabled = true;
  try {
    const result = await action();
    await refresh();
    done?.(result);
  } catch (error) {
    if (error instanceof LoggedOut) { location.reload(); return; }
    toast(error instanceof Offline ? "Нет связи с домом. Не сохранено." : error.message);
  } finally {
    if (button) button.disabled = false;
  }
}

function canWrite() {
  if (online) return true;
  toast("Нет связи с домом. Сейчас можно только смотреть.");
  return false;
}

// --- вход и ошибки

function showLogin(text = "Семейный календарь, рецепты и идеи.") {
  root.replaceChildren(h("main", { class: "welcome" },
    h("img", { src: "/family/icon.svg", alt: "", width: 88, height: 88 }),
    h("h1", {}, "Family Hub"), h("p", {}, text),
    h("button", { class: "button", onclick: login }, "Войти через Home Assistant")));
}

function showProblem(error) {
  root.replaceChildren(h("main", { class: "welcome" },
    h("img", { src: "/family/icon.svg", alt: "", width: 88, height: 88 }),
    h("h1", {}, "Нет связи с домом"),
    h("p", {}, error instanceof Offline ? "Проверьте интернет. Если он работает, возможно, Home Assistant перезапускается." : error.message),
    h("button", { class: "button", onclick: () => location.reload() }, "Попробовать снова"),
    h("button", { class: "button quiet", onclick: async () => { await logout(); showLogin(); } }, "Выйти")));
}

// --- каркас

const SECTIONS = { today: "Сегодня", calendar: "Календарь", purchases: "Покупки", recipes: "Рецепты", transport: "Транспорт", films: "Кино", subscriptions: "Подписки", ideas: "Идеи" };
const DEFAULT_MENU = { bottom: ["today", "calendar", "purchases", "recipes"], more: ["transport", "films", "subscriptions", "ideas"], hidden: [] };

// Меню человека без разделов, которые ему недоступны
function menu() {
  const allowed = (key) => key in SECTIONS && (key !== "subscriptions" || data.me.admin);
  const saved = data.settings?.menu ?? DEFAULT_MENU;
  return { bottom: saved.bottom.filter(allowed), more: saved.more.filter(allowed), hidden: saved.hidden.filter(allowed) };
}

function openTab(key) {
  const inside = !menu().bottom.includes(key) && key !== "more";
  // Из раздела в «Ещё» кнопка «Назад» возвращает к плиткам
  if (inside && view.tab === "more") history.pushState({ section: key }, "");
  view.tab = key;
  render();
  scrollTo(0, 0);
  refreshBoard();
}
onRootBack(() => { if (data && view.tab !== "more" && !menu().bottom.includes(view.tab)) openTab("more"); });

function render() {
  const { bottom, more } = menu();
  if (![...bottom, ...more, "more"].includes(view.tab)) view.tab = bottom[0] ?? "more";
  const inside = more.includes(view.tab);
  const screens = { today: todayScreen, calendar: calendarScreen, purchases: purchasesScreen, recipes: recipesScreen, ideas: ideasScreen, subscriptions: subscriptionsScreen, transport: transportScreen, more: moreScreen, films: filmsScreen };
  // Обновление экрана не должно сбить набор текста
  const focused = document.activeElement;
  const typing = KEEP.includes(focused?.id) ? { id: focused.id, at: focused.selectionStart } : null;
  const drafts = KEEP.map((id) => [id, document.getElementById(id)?.value]).filter(([, text]) => text);
  root.replaceChildren(
    !online && h("div", { class: "offline", role: "status" }, savedAt
      ? `Нет связи. Данные от ${dayMonth(savedAt.slice(0, 10))}, ${savedAt.slice(11, 16)}. Только просмотр.` : "Нет связи. Только просмотр."),
    h("main", { class: `screen screen-${view.tab}` }, inside && h("button", { type: "button", class: "up", onclick: () => openTab("more") }, icon("back"), "Ещё"), screens[view.tab]()),
    h("nav", { class: "tabs", "aria-label": "Разделы" }, [...bottom, "more"].map((key) =>
      h("button", { type: "button", "aria-current": key === view.tab || (key === "more" && inside) ? "page" : null, onclick: () => openTab(key) }, icon(key), h("span", {}, SECTIONS[key] ?? "Ещё")))));
  if (root.firstChild?.nodeType === Node.TEXT_NODE) root.firstChild.remove();
  for (const [id, text] of drafts) { const control = document.getElementById(id); if (control) control.value = text; }
  if (typing) { const control = document.getElementById(typing.id); control?.focus({ preventScroll: true }); control?.setSelectionRange(typing.at, typing.at); }
}
const KEEP = ["search", "new-idea", "new-purchase", "new-film"];

const title = (text, ...actions) => h("header", { class: "title" }, h("h1", {}, text), actions);
const fab = (label, onclick) => h("button", { type: "button", class: "fab", "aria-label": label, disabled: !online, onclick }, icon("plus"));
const empty = (text, hint) => h("div", { class: "empty" }, h("p", {}, text), hint && h("p", { class: "muted" }, hint));

// --- события

function reminderText(item, date) {
  if ("minutes_before" in item) {
    const m = item.minutes_before;
    if (m === 0) return "в момент события";
    if (m % 1440 === 0) return `за ${m / 1440} ${plural(m / 1440, "день", "дня", "дней")}`;
    if (m % 60 === 0) return `за ${m / 60} ч`;
    return `за ${m} мин`;
  }
  if (date) return `${dayMonth(addDays(date, -item.days_before))}, ${item.time}`;
  if (item.days_before === 0) return `в тот же день в ${item.time}`;
  return `за ${item.days_before} ${plural(item.days_before, "день", "дня", "дней")} в ${item.time}`;
}

function repeatText(event) {
  const n = event.repeat_interval;
  if (event.repeat === "none") return "";
  if (n === 1) return Object.fromEntries(REPEATS)[event.repeat];
  const units = { daily: ["день", "дня", "дней"], weekly: ["неделю", "недели", "недель"], monthly: ["месяц", "месяца", "месяцев"], yearly: ["год", "года", "лет"] };
  return `Раз в ${n} ${plural(n, ...units[event.repeat])}`;
}

function eventRow(event) {
  const shared = event.visibility === "all";
  return h("button", { type: "button", class: "row event", onclick: () => eventDetail(event.id) },
    h("span", { class: "when" }, event.time ?? "Весь день"),
    h("span", { class: "what" }, h("strong", {}, event.title),
      event.notes && h("span", { class: "muted clip" }, event.notes.split("\n")[0])),
    h("span", { class: "marks" }, event.repeat !== "none" && icon("repeat"), shared && icon("people")));
}

const eventsOn = (iso) => data.events.filter((event) => event.days.includes(iso)).sort((a, b) => (a.time ?? "").localeCompare(b.time ?? ""));

function dayGroup(iso, always, note, daily = true) {
  const events = eventsOn(iso).filter((event) => daily || event.repeat !== "daily");
  if (!events.length && !always) return null;
  return h("section", { class: "group" }, h("h2", {}, relativeDay(iso)),
    events.length ? h("div", { class: "list" }, events.map(eventRow)) : h("p", { class: "muted" }, note));
}

function todayScreen() {
  const now = today();
  const later = Array.from({ length: 13 }, (_, i) => dayGroup(addDays(now, i + 2), false, "", false)).filter(Boolean).slice(0, 7);
  return [
    h("header", { class: "title" }, h("div", {}, h("p", { class: "eyebrow" }, capital(weekday(now))), h("h1", {}, dayMonth(now))),
      iconButton("person", "Профиль", profile)),
    !data.me.phone && h("p", { class: "notice" }, "Напоминания пока некуда отправлять. Выберите телефон в Home Assistant: Настройки, Устройства и службы, Family Hub."),
    homeStation(),
    dayGroup(now, true, "На сегодня ничего нет."),
    dayGroup(addDays(now, 1), true, "На завтра ничего нет."),
    later,
    fab("Новое событие", () => eventForm(null, now)),
  ];
}

function calendarScreen() {
  const [year, month] = view.month.split("-").map(Number);
  const first = new Date(year, month - 1, 1, 12);
  const start = addDays(toIso(first), -((first.getDay() + 6) % 7));
  const weeks = Math.ceil((((first.getDay() + 6) % 7) + new Date(year, month, 0).getDate()) / 7);
  const move = (step) => {
    const date = new Date(year, month - 1 + step, 1, 12);
    view.month = toIso(date).slice(0, 7);
    view.day = view.month === today().slice(0, 7) ? today() : `${view.month}-01`;
    render();
  };
  const counts = new Map();
  // Ежедневное не отмечаем: точки стояли бы под каждым числом
  for (const event of data.events) if (event.repeat !== "daily") for (const day of event.days) counts.set(day, (counts.get(day) ?? 0) + 1);
  return [
    title(capital(new Intl.DateTimeFormat("ru-RU", { month: "long" }).format(first)) + (year === new Date().getFullYear() ? "" : ` ${year}`),
      h("div", { class: "actions" }, view.month !== today().slice(0, 7) && h("button", { type: "button", class: "chip", onclick: () => { view.month = today().slice(0, 7); view.day = today(); render(); } }, "Сегодня"),
        iconButton("back", "Предыдущий месяц", () => move(-1)), iconButton("next", "Следующий месяц", () => move(1)))),
    h("div", { class: "calendar" },
      Array.from({ length: 7 }, (_, i) => h("span", { class: "weekday", "aria-hidden": "true" }, weekdayShort(addDays(start, i)))),
      Array.from({ length: weeks * 7 }, (_, i) => {
        const iso = addDays(start, i);
        const count = counts.get(iso) ?? 0;
        const classes = ["day", !iso.startsWith(view.month) && "other", iso === today() && "now", iso < today() && "past"].filter(Boolean).join(" ");
        return h("button", { type: "button", class: classes, "aria-pressed": String(iso === view.day), "aria-label": `${dayMonth(iso)}${count ? `, событий: ${count}` : ""}`, onclick: () => { view.day = iso; view.month = iso.slice(0, 7); render(); } },
          h("span", {}, String(Number(iso.slice(8)))), h("span", { class: "dots" }, Array.from({ length: Math.min(count, 3) }, () => h("i"))));
      })),
    dayGroup(view.day, true, view.day < today() ? "Прошедшие события удаляются." : "Ничего не запланировано."),
    fab("Новое событие", () => eventForm(null, view.day < today() ? today() : view.day)),
  ];
}

function defaultRule({ date, time, repeat }) {
  const hour = new Date().getHours();
  if (repeat === "daily" && time) return `Каждый день в ${time}.`;
  if (date === today()) return time ? "За час до события." : hour < 20 ? "Сегодня в 20:00." : "Сразу: 20:00 уже прошло.";
  if (date === addDays(today(), 1) && hour >= 22) return time && time < "08:00" ? "За час до события." : "Завтра в 8:00.";
  if (time && time < "08:00") return "Накануне в 22:00.";
  return "Накануне в 22:00 и в тот же день в 8:00.";
}

const byId = (kind, id) => (kind === "subscriptions" ? data.subscriptions?.items : data[kind])?.find((item) => item.id === id);
const pageHeader = (layer, ...actions) => h("header", { class: "page-header" }, iconButton("back", "Назад", () => layer.close()), h("div", { class: "actions" }, actions));

function visibilityLine(item) {
  const who = item.mine ? "" : item.author ? ` Автор: ${item.author}.` : "";
  return h("p", { class: "fact" }, icon(item.visibility === "all" ? "people" : "lock"), (item.visibility === "all" ? "Видят все." : "Видите только вы.") + who);
}

function eventDetail(id) {
  const layer = openLayer((self) => {
    const event = byId("events", id);
    if (!event) return null;
    const whom = event.visibility === "private" ? "" : { all: "Всем: ", me: "Только вам: ", other: `Только ${event.notify_name || "автору"}: ` }[event.notify];
    const rule = event.reminders ? event.reminders.map((item) => reminderText(item, event.repeat === "none" && event.date)).join("; ") : null;
    const upcoming = event.next_reminders.map((due) => `${dayMonth(due.slice(0, 10))}, ${due.slice(11)}`).join("; ");
    const text = event.repeat !== "none" ? (rule ?? defaultRule({ ...event, date: "" })) : upcoming || "все напоминания уже пришли";
    return h("article", { class: "detail" },
      h("header", { class: "page-header" }, h("p", { class: "eyebrow" }, `${relativeDay(event.date)}${event.time ? `, ${event.time}` : ""}`), iconButton("close", "Закрыть", () => self.close())),
      h("h1", {}, event.title),
      event.notes && h("p", { class: "text" }, event.notes),
      event.repeat !== "none" && h("p", { class: "fact" }, icon("repeat"), repeatText(event) + (event.repeat_until ? ` до ${dayMonthYear(event.repeat_until)}` : "")),
      h("p", { class: "fact" }, icon("bell"), whom + text),
      visibilityLine(event),
      h("div", { class: "buttons" },
        h("button", { type: "button", class: "button", disabled: !online, onclick: () => eventForm(event) }, "Изменить"),
        event.can_delete && h("button", { type: "button", class: "button danger", disabled: !online, onclick: () => removeEvent(event) }, "Удалить")));
  });
  layer.live = true;
}

async function removeEvent(event) {
  const repeats = event.repeat !== "none";
  const answer = await ask(repeats ? "Что удалить?" : "Удалить событие?", repeats
    ? [{ label: `Только ${dayMonth(event.date)}`, value: "skip" }, { label: "Все повторы", value: "all", danger: true }]
    : [{ label: "Удалить", value: "all", danger: true }], event.title);
  if (answer === "skip") save(null, () => request("POST", `/events/${event.id}/skip`), () => toast("Этот день пропущен"));
  if (answer === "all") save(null, () => request("DELETE", `/events/${event.id}`), () => toast("Удалено"));
}

const same = (a, b) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
const changes = (before, after) => Object.fromEntries(Object.entries(after).filter(([key, value]) => !before || !same(before[key], value)));

function form(heading, value, initial, build, submit, after) {
  let dirty = false;
  let saved = null;
  const layer = openLayer(() => {
    const node = h("form", { class: "form", novalidate: true, oninput: () => { dirty = true; }, onsubmit: (event) => {
      event.preventDefault();
      const missing = [...node.querySelectorAll("[required]")].find((input) => !input.value.trim());
      if (missing) { missing.focus(); toast(`Заполните поле «${missing.dataset.name}»`); return; }
      const body = changes(initial, value);
      if (initial && !Object.keys(body).length) { dirty = false; layer.close(); return; }
      save(node.querySelector("[type=submit]"), () => submit(body), (result) => { dirty = false; saved = result; layer.close(); });
    } });
    const parts = h("div", { class: "fields" });
    const draw = () => parts.replaceChildren(...build(value, () => { dirty = true; draw(); }).flat().filter(Boolean));
    draw();
    node.append(h("header", { class: "page-header" }, iconButton("close", "Закрыть", () => goBack()), h("h2", {}, heading), h("button", { class: "button small", type: "submit" }, "Сохранить")), parts);
    // Запись удалена: закрыть форму, не спрашивая о несохранённом
    node.addEventListener("removed", () => { dirty = false; layer.close(); });
    return node;
  }, { full: true, guard: () => dirty, onclose: () => saved && after?.(saved) });
  if (!initial) layer.node.querySelector("input, textarea")?.focus();
}

const input = (value, key, props = {}, after) => h("input", { value: value[key] ?? "", ...props, oninput: (event) => { value[key] = event.target.value; }, onchange: after });
const area = (value, key, props = {}) => grow(h("textarea", { rows: 2, ...props, value: value[key] ?? "", oninput: (event) => { value[key] = event.target.value; } }));

function eventForm(event, date = today()) {
  if (!canWrite()) return;
  const fields = ["title", "date", "time", "notes", "visibility", "notify", "reminders", "repeat", "repeat_interval", "repeat_until"];
  const initial = event && Object.fromEntries(fields.map((key) => [key, event[key]]));
  const value = structuredClone(initial) ?? { title: "", date, time: null, notes: "", visibility: "private", notify: "all", reminders: null, repeat: "none", repeat_interval: 1, repeat_until: null };
  if (value.visibility === "private") { value.notify = "all"; if (initial) initial.notify = "all"; }
  let custom = Boolean(value.reminders);
  let moment = "";

  form(event ? "Событие" : "Новое событие", value, initial, (v, again) => {
    const add = (item) => {
      v.reminders = [...(v.reminders ?? []).filter((old) => !same(old, item)), item];
      again();
    };
    const addMoment = () => {
      const [day, time] = moment.split("T");
      if (!day || !time) { toast("Выберите дату и время"); return; }
      const before = daysBetween(day, v.date);
      if (before < 0) { toast("Напоминание не может быть позже дня события"); return; }
      if (`${day}T${time}` < `${today()}T${pad(new Date().getHours())}:${pad(new Date().getMinutes())}`) { toast("Это время уже прошло"); return; }
      moment = "";
      add({ days_before: before, time: time.slice(0, 5) });
    };
    if (!v.time) {
      const kept = v.reminders?.filter((item) => !("minutes_before" in item));
      if (v.reminders && kept.length !== v.reminders.length) v.reminders = kept.length ? kept : null;
    }
    const quick = v.time ? [["В момент", 0], ["За 1 час", 60], ["За 2 часа", 120], ["За 1 день", 1440]] : [];
    return [
      field("Название", input(v, "title", { required: true, "data-name": "Название", maxLength: 200, autocomplete: "off", enterKeyHint: "done" })),
      h("div", { class: "pair" },
        field("Дата", input(v, "date", { type: "date", required: true, "data-name": "Дата", min: event ? null : today() }, again)),
        field("Время", h("span", { class: "with-clear" }, input(v, "time", { type: "time" }, () => { v.time = v.time || null; again(); }),
          v.time && iconButton("close", "Без времени", () => { v.time = null; again(); })), !v.time && "Можно не указывать")),
      field("Повтор", h("select", { onchange: (e) => { v.repeat = e.target.value; if (v.repeat === "none") { v.repeat_interval = 1; v.repeat_until = null; } again(); } },
        REPEATS.map(([key, label]) => h("option", { value: key, selected: key === v.repeat }, v.repeat_interval > 1 && key === v.repeat && key !== "none" ? repeatText(v) : label)))),
      v.repeat !== "none" && h("div", { class: "pair" },
        field("Интервал", h("input", { type: "number", min: 1, max: 99, inputMode: "numeric", value: v.repeat_interval, oninput: (e) => { v.repeat_interval = Math.max(1, Math.min(99, Math.trunc(Number(e.target.value)) || 1)); }, onchange: again }), "2 значит «через раз»"),
        field("До какого дня", input(v, "repeat_until", { type: "date", min: v.date }, () => { v.repeat_until = v.repeat_until || null; }), "Пусто: без конца")),
      (!event || event.can_delete) && segment("Кто видит", [["private", "Только я"], ["all", "Все"]], v.visibility, (key) => { v.visibility = key; again(); }),
      v.visibility === "all" && segment("Кому напомнить", [["all", "Всем"], ["me", "Только мне"], ...(initial?.notify === "other" ? [["other", `Только ${event.notify_name || "автору"}`]] : [])], v.notify, (key) => { v.notify = key; again(); }),
      segment("Когда напомнить", [["default", "Стандартно"], ["custom", "Выбрать самому"]], custom ? "custom" : "default", (key) => { custom = key === "custom"; if (!custom) v.reminders = null; again(); }),
      !custom ? h("p", { class: "hint" }, defaultRule(v)) : h("div", { class: "reminders" },
        h("div", { class: "chips" }, (v.reminders ?? []).map((item) => h("button", { type: "button", class: "chip selected", "aria-label": `Убрать: ${reminderText(item, v.repeat === "none" && v.date)}`, onclick: () => { v.reminders = v.reminders.filter((old) => old !== item); if (!v.reminders.length) v.reminders = null; again(); } }, reminderText(item, v.repeat === "none" && v.date), icon("close")))),
        !v.reminders && h("p", { class: "hint" }, "Добавьте хотя бы одно, иначе напомню стандартно."),
        quick.length > 0 && h("div", { class: "chips" }, quick.filter(([, m]) => !v.reminders?.some((item) => item.minutes_before === m)).map(([label, m]) => h("button", { type: "button", class: "chip", onclick: () => add({ minutes_before: m }) }, label))),
        h("div", { class: "inline" }, h("input", { type: "datetime-local", "aria-label": "Дата и время напоминания", max: `${v.date}T23:59`, value: moment, oninput: (e) => { moment = e.target.value; } }), h("button", { type: "button", class: "button small secondary", onclick: addMoment }, "Добавить"))),
      field("Заметка", area(v, "notes", { maxLength: 4000 })),
    ];
  }, (body) => {
    if ("time" in body) body.time ??= "";
    if (value.visibility === "private") delete body.notify;
    return event ? request("PATCH", `/events/${event.id}`, body) : request("POST", "/events", body);
  });
}

// --- рецепты

const normal = (text) => text.toLowerCase().replaceAll("ё", "е");

function recipesScreen() {
  const list = h("div", { class: "recipes" });
  const draw = () => {
    const words = normal(view.search).split(/\s+/).filter(Boolean);
    const found = data.recipes.filter((r) => (!view.category || r.category === view.category)
      && words.every((word) => normal([r.title, r.notes, ...r.ingredients.map((i) => i.name)].join(" ")).includes(word)));
    list.replaceChildren(...(found.length ? found.map(recipeCard) : [data.recipes.length
      ? empty("Ничего не нашлось.") : empty("Рецептов пока нет.", "Добавьте свой или попросите Claude сохранить рецепт сюда.")]));
  };
  draw();
  return [
    title("Рецепты"),
    h("label", { class: "search" }, icon("search"), h("input", { id: "search", type: "search", placeholder: "Название или ингредиент", "aria-label": "Поиск рецептов", value: view.search, oninput: (e) => { view.search = e.target.value; draw(); } })),
    h("div", { class: "chips" }, [["", "Все"], ...CATEGORIES].map(([key, label]) => h("button", { type: "button", class: "chip", "aria-pressed": String(key === view.category), onclick: () => { view.category = key; render(); } }, label))),
    list,
    fab("Новый рецепт", () => recipeForm(null)),
  ];
}

// Обложка: первое фото без шага, иначе последнее из шагов, там обычно готовое блюдо
const coverOf = (recipe) => recipe.media.find((item) => item.kind === "image" && !item.step)
  ?? recipe.media.filter((item) => item.kind === "image").sort((a, b) => a.step - b.step).at(-1);

function recipeCard(recipe) {
  const photo = coverOf(recipe);
  return h("button", { type: "button", class: "recipe", onclick: () => recipeDetail(recipe.id) },
    photo ? h("img", { src: photo.url, alt: "", loading: "lazy" }) : h("span", { class: "no-photo", "aria-hidden": "true" }, icon("recipes")),
    h("span", { class: "what" }, h("strong", {}, recipe.title), h("span", { class: "muted" }, Object.fromEntries(CATEGORIES)[recipe.category], recipe.visibility === "private" && ", только вы")));
}

function recipeDetail(id) {
  const boughtKey = `family_hub_bought_${id}`;
  let progress = null;
  const layer = openLayer((self) => {
    const recipe = byId("recipes", id);
    if (!recipe) return null;
    const bought = new Set(store.get(boughtKey) ?? []);
    const toggle = (item, on) => { if (on) bought.add(item); else bought.delete(item); if (bought.size) store.set(boughtKey, [...bought]); else store.remove(boughtKey); };
    const cover = coverOf(recipe);
    let target = null;
    const picker = h("input", { type: "file", accept: "image/*,video/*", multiple: true, hidden: true, onchange: (e) => sendFiles(recipe, [...e.target.files], target, (text) => { progress = text; self.render(); }) });
    return [
      pageHeader(self, h("button", { type: "button", class: "button small secondary", disabled: !online, onclick: () => recipeForm(recipe) }, "Изменить")),
      h("article", { class: "detail" },
        cover && h("button", { type: "button", class: "cover", "aria-label": "Открыть фото", onclick: () => showMedia(recipe, cover) }, h("img", { src: cover.url, alt: "" })),
        h("p", { class: "eyebrow" }, Object.fromEntries(CATEGORIES)[recipe.category]),
        h("h1", {}, recipe.title),
        recipe.notes && h("p", { class: "text" }, recipe.notes),
        recipe.steps.length > 0 && h("button", { type: "button", class: "button wide", onclick: () => cook(recipe) }, "Начать готовить"),
        recipe.ingredients.length > 0 && h("section", {}, h("h2", {}, "Ингредиенты"),
          h("dl", { class: "ingredients" }, recipe.ingredients.map((item) => h("div", {}, h("dt", {}, item.name), h("dd", {}, item.amount))))),
        recipe.shopping.length > 0 && h("section", {}, h("h2", {}, "Что купить"),
          h("div", { class: "shopping" }, recipe.shopping.map((item) => h("label", {}, h("input", { type: "checkbox", checked: bought.has(item), onchange: (e) => toggle(item, e.target.checked) }), h("span", {}, item))))),
        recipe.steps.length > 0 && h("section", {}, h("h2", {}, "Как готовить"), h("ol", { class: "steps" }, recipe.steps.map((step, index) => h("li", {}, h("div", { class: "step-body" }, h("span", {}, step), stepMedia(recipe, index + 1)),
          online && h("button", { type: "button", class: "icon-button step-photo", disabled: Boolean(progress), "aria-label": `Добавить фото к шагу ${index + 1}`, title: "Добавить фото к шагу", onclick: () => { target = index + 1; picker.click(); } }, icon("photo")))))),
        h("section", {}, h("h2", {}, "Фото и видео"),
          h("div", { class: "gallery" }, recipe.media.filter((item) => !item.step).map((item) => h("button", { type: "button", "aria-label": item.kind === "image" ? "Открыть фото" : "Открыть видео", onclick: () => showMedia(recipe, item) },
            item.kind === "image" ? h("img", { src: item.url, alt: "", loading: "lazy" }) : h("span", { class: "video" }, icon("play")))),
          h("button", { type: "button", class: "add", disabled: !online || Boolean(progress), onclick: () => { target = null; picker.click(); } }, icon("photo"), h("span", {}, progress ?? "Добавить"))), picker),
        visibilityLine(recipe),
        recipe.can_delete && h("button", { type: "button", class: "button danger wide", disabled: !online, onclick: async () => {
          if (await ask("Удалить рецепт?", [{ label: "Удалить", value: true, danger: true }], "Вместе с фото и видео. Вернуть будет нельзя.")) save(null, () => request("DELETE", `/recipes/${id}`), () => { store.remove(boughtKey); toast("Рецепт удалён"); });
        } }, "Удалить рецепт")),
    ];
  }, { full: true });
  layer.live = true;
}

function stepMedia(recipe, number) {
  const items = recipe.media.filter((item) => item.step === number);
  return items.length > 0 && h("div", { class: "step-media" }, items.map((item) => h("button", { type: "button", "aria-label": `Открыть: шаг ${number}`, onclick: () => showMedia(recipe, item) },
    item.kind === "image" ? h("img", { src: item.url, alt: "", loading: "lazy" }) : h("span", { class: "video" }, icon("play")))));
}

async function shrink(file) {
  // Уменьшаем на телефоне. Заодно из фото пропадают координаты съёмки
  const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
  const scale = Math.min(1, 1600 / Math.max(bitmap.width, bitmap.height));
  const canvas = h("canvas", { width: Math.round(bitmap.width * scale), height: Math.round(bitmap.height * scale) });
  const context = canvas.getContext("2d");
  context.fillStyle = "#fff";
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
  if (!blob) throw new Error("Не удалось обработать фото");
  return blob;
}

async function sendFiles(recipe, files, step, report) {
  if (!files.length || !canWrite()) return;
  let sent = 0;
  try {
    for (const [index, file] of files.entries()) {
      const label = files.length > 1 ? `${index + 1} из ${files.length}` : "Загрузка";
      report(label);
      let blob = file;
      if (!file.type.startsWith("video/")) {
        try { blob = await shrink(file); } catch { throw new Error(`Не получилось открыть «${file.name}». Подходят обычные фото и видео.`); }
      } else if (file.size > MAX_VIDEO) throw new Error(`Видео «${file.name}» больше 50 МБ. Снимите короче или в меньшем качестве.`);
      let shown = 0;
      await upload(recipe.id, blob, step, (part) => { const percent = Math.round(part * 100); if (percent >= shown + 5) { shown = percent; report(`${label}: ${percent} %`); } });
      sent++;
    }
  } catch (error) {
    toast(error instanceof Offline ? "Связь пропала. Файл не загружен." : error.message);
  }
  report(null);
  if (sent) await refresh();
}

async function moveMedia(recipe, item, close) {
  const options = [...recipe.steps.keys()].map((index) => index + 1).filter((number) => number !== item.step).map((number) => ({ label: `Шаг ${number}`, value: number }));
  if (item.step) options.unshift({ label: "Ко всему рецепту", value: "" });
  const step = await ask("К какому шагу?", options);
  if (step != null) save(null, () => request("PATCH", `/media/${item.id}`, { step }), () => { close(); toast(step ? `Теперь у шага ${step}` : "Теперь ко всему рецепту"); });
}

function showMedia(recipe, item) {
  openLayer((self) => h("div", { class: "viewer" },
    pageHeader(self, online && recipe.steps.length > 0 && h("button", { type: "button", class: "button small secondary", onclick: () => moveMedia(recipe, item, () => self.close()) }, item.step ? `Шаг ${item.step}` : "К шагу"), online && h("button", { type: "button", class: "button small danger", onclick: async () => {
      if (await ask("Удалить этот файл?", [{ label: "Удалить", value: true, danger: true }])) save(null, () => request("DELETE", `/media/${item.id}`), () => self.close());
    } }, "Удалить")),
    item.kind === "image" ? h("img", { src: item.url, alt: `Фото: ${recipe.title}` }) : h("video", { src: item.url, controls: true, playsInline: true, preload: "metadata" })), { full: true });
}

function cookMedia(recipe, number) {
  const items = recipe.media.filter((item) => item.step === number);
  return items.length > 0 && h("div", { class: "cook-media" }, items.map((item) => item.kind === "image"
    ? h("img", { src: item.url, alt: `Шаг ${number}` }) : h("video", { src: item.url, controls: true, playsInline: true, muted: true, preload: "metadata" })));
}

function cook(recipe) {
  let step = 0;
  let lock = null;
  // Экран не гаснет, пока открыт режим готовки
  const awake = async () => { try { if (document.visibilityState === "visible") lock = await navigator.wakeLock?.request("screen"); } catch { /* запрещено системой */ } };
  awake();
  document.addEventListener("visibilitychange", awake);
  openLayer((self) => {
    const last = step === recipe.steps.length - 1;
    const go = (delta) => { step += delta; self.render(); self.node.firstChild.scrollTop = 0; };
    return h("div", { class: "cook" },
      h("header", { class: "page-header" }, iconButton("close", "Закончить", () => self.close()), h("p", {}, `Шаг ${step + 1} из ${recipe.steps.length}`)),
      h("progress", { max: recipe.steps.length, value: step + 1, "aria-label": "Ход готовки" }),
      cookMedia(recipe, step + 1),
      h("p", { class: "cook-step", "aria-live": "polite" }, recipe.steps[step]),
      recipe.ingredients.length > 0 && h("details", {}, h("summary", {}, "Ингредиенты"), h("dl", { class: "ingredients" }, recipe.ingredients.map((item) => h("div", {}, h("dt", {}, item.name), h("dd", {}, item.amount))))),
      h("footer", {}, h("button", { type: "button", class: "button secondary", disabled: step === 0, onclick: () => go(-1) }, "Назад"),
        h("button", { type: "button", class: "button", onclick: () => (last ? self.close() : go(1)) }, last ? "Готово" : "Дальше")));
  }, { full: true, onclose: () => { document.removeEventListener("visibilitychange", awake); lock?.release?.(); } });
}

function rows(label, list, blank, build, addLabel, again) {
  return h("div", { class: "field" }, h("span", { class: "label" }, label),
    list.map((item, index) => h("div", { class: "edit-row" }, build(item, index), iconButton("close", "Убрать строку", () => { list.splice(index, 1); again(); }))),
    h("button", { type: "button", class: "button small secondary", onclick: () => {
      list.push(structuredClone(blank)); again();
      document.querySelector(`[data-row="${label}-${list.length - 1}"]`)?.focus();
    } }, addLabel));
}

function recipeForm(recipe) {
  if (!canWrite()) return;
  const fields = ["title", "category", "ingredients", "shopping", "steps", "notes", "visibility"];
  const initial = recipe && Object.fromEntries(fields.map((key) => [key, recipe[key]]));
  const value = structuredClone(initial) ?? { title: "", category: view.category || "other", ingredients: [{ name: "", amount: "" }], shopping: [""], steps: [""], notes: "", visibility: "all" };
  const line = (label, list, props) => (_, index) => grow(h("textarea", { rows: 1, "data-row": `${label}-${index}`, "aria-label": `${label}, строка ${index + 1}`, value: list[index], oninput: (e) => { list[index] = e.target.value; }, ...props }));
  form(recipe ? "Рецепт" : "Новый рецепт", value, initial, (v, again) => [
    field("Название", input(v, "title", { required: true, "data-name": "Название", maxLength: 200, autocomplete: "off" })),
    segment("Категория", CATEGORIES, v.category, (key) => { v.category = key; again(); }),
    rows("Ингредиенты", v.ingredients, { name: "", amount: "" }, (item, index) => [
      h("input", { "data-row": `Ингредиенты-${index}`, placeholder: "Что", "aria-label": `Ингредиент ${index + 1}`, value: item.name, maxLength: 300, oninput: (e) => { item.name = e.target.value; } }),
      h("input", { class: "amount", placeholder: "Сколько", "aria-label": `Количество ${index + 1}`, value: item.amount, maxLength: 100, oninput: (e) => { item.amount = e.target.value; } })], "Ещё ингредиент", again),
    rows("Что купить", v.shopping, "", line("Что купить", v.shopping, { placeholder: "Товар и упаковка" }), "Ещё товар", again),
    rows("Шаги", v.steps, "", line("Шаги", v.steps, { placeholder: "Что сделать" }), "Ещё шаг", again),
    field("Заметка", area(v, "notes", { maxLength: 4000, placeholder: "Порции, время, температура" })),
    (!recipe || recipe.can_delete) && segment("Кто видит", [["private", "Только я"], ["all", "Все"]], v.visibility, (key) => { v.visibility = key; again(); }),
    !recipe && h("p", { class: "hint" }, "Фото и видео можно добавить после сохранения."),
  ], (body) => (recipe ? request("PATCH", `/recipes/${recipe.id}`, body) : request("POST", "/recipes", body)),
  (saved) => { if (!recipe) recipeDetail(saved.id); });
}

// --- идеи

function ideasScreen() {
  const box = grow(h("textarea", { id: "new-idea", rows: 2, placeholder: "Что пришло в голову?", "aria-label": "Новая идея", maxLength: 10000, disabled: !online }));
  const button = h("button", { type: "submit", class: "button", disabled: !online }, "Записать");
  return [
    title("Идеи"),
    h("form", { class: "idea-form", onsubmit: (event) => {
      event.preventDefault();
      const text = box.value.trim();
      if (!text) { box.focus(); return; }
      save(button, async () => { await request("POST", "/ideas", { text }); box.value = ""; const live = document.getElementById("new-idea"); if (live) live.value = ""; });
    } }, box, button),
    data.ideas.length ? h("div", { class: "ideas" }, data.ideas.map((idea) => h("button", { type: "button", class: "idea", onclick: () => ideaForm(idea) },
      h("span", { class: "text" }, idea.text), h("span", { class: "muted" }, dayMonth(toIso(new Date(idea.created * 1000)))))))
      : empty("Идей пока нет.", "Их видите только вы."),
  ];
}

function removable(kind, item, question) {
  return h("button", { type: "button", class: "button danger wide", onclick: async (event) => {
    const node = event.currentTarget.closest("form");
    if (await ask(question, [{ label: "Удалить", value: true, danger: true }])) {
      save(null, () => request("DELETE", `/${kind}/${item.id}`), () => { node.dispatchEvent(new CustomEvent("removed")); toast("Удалено"); });
    }
  } }, "Удалить");
}

function ideaForm(idea) {
  if (!canWrite()) return;
  form("Идея", { text: idea.text }, { text: idea.text }, (v) => [
    field("Текст", area(v, "text", { required: true, "data-name": "Текст", maxLength: 10000 })), removable("ideas", idea, "Удалить идею?"),
  ], (body) => request("PATCH", `/ideas/${idea.id}`, body));
}

// --- покупки

// Меняем экран сразу, а сервер догоняет: в магазине ждать некогда
async function quick(change, action) {
  if (!canWrite()) return;
  edits++;
  sending++;
  change();
  render();
  try { await action(); } catch (error) {
    toast(error instanceof Offline ? "Нет связи с домом. Не сохранено." : error.message);
  } finally { sending--; }
  if (!sending) refresh();
}

// Строка с галочкой и крестиком: покупки и кино
function checkRow(kind, item, doneLabel, edit, restore) {
  const link = item.notes.match(/https?:\/\/\S+/)?.[0];
  const note = item.notes.replace(link ?? "", "").trim().split("\n")[0];
  return h("div", { class: `purchase${item.done ? " bought" : ""}` },
    h("button", { type: "button", class: "tick", role: "checkbox", "aria-checked": String(item.done), "aria-label": `${item.title}: ${doneLabel}`, onclick: () => quick(() => {
      item.done = !item.done;
      data[kind] = [...data[kind].filter((p) => !p.done), ...data[kind].filter((p) => p.done)];
    }, () => request("PATCH", `/${kind}/${item.id}`, { done: item.done })) }, h("span", { class: "box" }, item.done && icon("check"))),
    h("button", { type: "button", class: "what", onclick: () => edit(item) }, h("span", {}, item.title), note && h("span", { class: "muted clip" }, note)),
    link && h("a", { class: "icon-button", href: link, target: "_blank", rel: "noopener noreferrer", "aria-label": `Открыть ссылку: ${item.title}` }, icon("link")),
    item.visibility === "private" && h("span", { class: "marks", title: "Видите только вы" }, icon("lock")),
    online && iconButton("close", `Убрать: ${item.title}`, () => dropRow(kind, item, restore)));
}

async function dropRow(kind, item, restore) {
  await quick(() => { data[kind] = data[kind].filter((other) => other.id !== item.id); }, async () => {
    await request("DELETE", `/${kind}/${item.id}`);
    toast(`Убрано: ${item.title}`, { label: "Вернуть", run: () => save(null, async () => {
      const [saved] = await request("POST", `/${kind}`, { items: [item.title], notes: item.notes, ...restore });
      if (item.done) await request("PATCH", `/${kind}/${saved.id}`, { done: true });
    }) });
  });
}

const purchaseRow = (item) => checkRow("purchases", item, "куплено", purchaseForm, { list: item.list, visibility: item.visibility });

function purchasesScreen() {
  const items = data.purchases.filter((item) => item.list === view.list);
  const needed = items.filter((item) => !item.done);
  const bought = items.filter((item) => item.done);
  const grocery = view.list === "grocery";
  const count = (key) => data.purchases.filter((item) => item.list === key && !item.done).length;
  const box = h("input", { id: "new-purchase", type: "text", placeholder: grocery ? "Молоко, 2 л" : "Что заказать", "aria-label": "Добавить в список", maxLength: 200, autocomplete: "off", enterKeyHint: "done", disabled: !online });
  const add = h("button", { type: "submit", class: "button", disabled: !online }, "Добавить");
  return [
    title("Покупки"),
    h("div", { class: "segment lists", role: "radiogroup", "aria-label": "Список" }, LISTS.map(([key, label]) =>
      h("button", { type: "button", role: "radio", "aria-checked": String(key === view.list), onclick: () => { view.list = key; document.getElementById("new-purchase").value = ""; render(); } }, label, count(key) > 0 && h("span", { class: "count" }, String(count(key)))))),
    h("form", { class: "add-form", onsubmit: (event) => {
      event.preventDefault();
      const text = box.value.trim();
      if (!text) { box.focus(); return; }
      save(add, async () => {
        const list = view.list;
        await request("POST", "/purchases", { items: [text], list });
        const live = document.getElementById("new-purchase");
        if (live?.value.trim() === text) live.value = "";
      }, () => document.getElementById("new-purchase")?.focus({ preventScroll: true }));
    } }, box, add),
    needed.length ? h("div", { class: "list" }, needed.map(purchaseRow))
      : empty(bought.length ? "Всё куплено." : "Список пуст.", bought.length ? null : grocery ? "Сюда то, что нужно взять в магазине." : "Сюда то, что когда-нибудь нужно заказать."),
    bought.length > 0 && h("section", { class: "group done-group" },
      h("div", { class: "group-title" }, h("h2", {}, "Куплено"), h("button", { type: "button", class: "button small quiet", disabled: !online, onclick: () => quick(() => {
        data.purchases = data.purchases.filter((item) => !bought.includes(item));
      }, () => Promise.all(bought.map((item) => request("DELETE", `/purchases/${item.id}`)))) }, "Убрать всё")),
      h("div", { class: "list" }, bought.map(purchaseRow))),
  ];
}

function purchaseForm(item) {
  if (!canWrite()) return;
  const initial = { title: item.title, list: item.list, notes: item.notes, visibility: item.visibility };
  form("Покупка", { ...initial }, initial, (v, again) => [
    field("Что купить", input(v, "title", { required: true, "data-name": "Что купить", maxLength: 200, autocomplete: "off" })),
    segment("Список", LISTS, v.list, (key) => { v.list = key; again(); }),
    field("Заметка или ссылка", area(v, "notes", { maxLength: 4000 })),
    item.can_delete && segment("Кто видит", [["private", "Только я"], ["all", "Все"]], v.visibility, (key) => { v.visibility = key; again(); }),
    !item.mine && item.author && h("p", { class: "hint" }, `Добавил(а): ${item.author}.`),
    removable("purchases", item, "Убрать из списка?"),
  ], (body) => request("PATCH", `/purchases/${item.id}`, body));
}

// --- кино

function filmsScreen() {
  const items = data.films.filter((item) => item.category === view.film);
  const wanted = items.filter((item) => !item.done);
  const seen = items.filter((item) => item.done);
  const count = (key) => data.films.filter((item) => item.category === key && !item.done).length;
  const row = (item) => checkRow("films", item, "просмотрено", filmForm, { category: item.category });
  const box = h("input", { id: "new-film", type: "text", placeholder: { movie: "Какой фильм", series: "Какой сериал", anime: "Какое аниме" }[view.film], "aria-label": "Добавить в список", maxLength: 200, autocomplete: "off", enterKeyHint: "done", disabled: !online });
  const add = h("button", { type: "submit", class: "button", disabled: !online }, "Добавить");
  return [
    title("Кино"),
    h("div", { class: "segment lists", role: "radiogroup", "aria-label": "Категория" }, FILMS.map(([key, label]) =>
      h("button", { type: "button", role: "radio", "aria-checked": String(key === view.film), onclick: () => { view.film = key; document.getElementById("new-film").value = ""; render(); } }, label, count(key) > 0 && h("span", { class: "count" }, String(count(key)))))),
    h("form", { class: "add-form", onsubmit: (event) => {
      event.preventDefault();
      const text = box.value.trim();
      if (!text) { box.focus(); return; }
      save(add, async () => {
        await request("POST", "/films", { items: [text], category: view.film });
        const live = document.getElementById("new-film");
        if (live?.value.trim() === text) live.value = "";
      }, () => document.getElementById("new-film")?.focus({ preventScroll: true }));
    } }, box, add),
    wanted.length ? h("div", { class: "list" }, wanted.map(row)) : empty(seen.length ? "Всё просмотрено." : "Список пуст.", seen.length ? null : "Его видите только вы."),
    seen.length > 0 && h("section", { class: "group done-group" }, h("div", { class: "group-title" }, h("h2", {}, "Просмотрено")), h("div", { class: "list spaced-top" }, seen.map(row))),
  ];
}

function filmForm(item) {
  if (!canWrite()) return;
  const initial = { title: item.title, category: item.category, notes: item.notes };
  form("Кино", { ...initial }, initial, (v, again) => [
    field("Название", input(v, "title", { required: true, "data-name": "Название", maxLength: 200, autocomplete: "off" })),
    segment("Категория", FILMS, v.category, (key) => { v.category = key; again(); }),
    field("Заметка или ссылка", area(v, "notes", { maxLength: 4000, placeholder: "Где смотреть, на какой серии остановились" })),
    removable("films", item, "Убрать из списка?"),
  ], (body) => request("PATCH", `/films/${item.id}`, body));
}

// --- подписки

const money = (amount, currency) => {
  try { return new Intl.NumberFormat("ru-RU", { style: "currency", currency }).format(amount); } catch { return `${amount.toFixed(2)} ${currency}`; }
};

function paymentDay(iso) {
  const days = daysBetween(today(), iso);
  if (days === 0) return "сегодня";
  if (days === 1) return "завтра";
  if (days < 31) return `через ${days} ${plural(days, "день", "дня", "дней")}`;
  return "";
}

function subscriptionsScreen() {
  const { items, totals } = data.subscriptions;
  return [
    title("Подписки"),
    totals.map((total) => h("div", { class: "totals" },
      h("p", {}, h("span", { class: "muted" }, "В месяц"), h("strong", {}, money(total.month, total.currency))),
      h("p", {}, h("span", { class: "muted" }, "В год"), h("strong", {}, money(total.year, total.currency))))),
    items.length ? h("div", { class: "list" }, items.map((item) => h("button", { type: "button", class: "row", onclick: () => subscriptionForm(item) },
      h("span", { class: "what" }, h("strong", {}, item.name), h("span", { class: "muted" }, [dayMonthYear(item.next_payment), paymentDay(item.next_payment)].filter(Boolean).join(", "))),
      h("span", { class: "price" }, h("strong", {}, money(item.amount, item.currency)), h("span", { class: "muted" }, `в ${Object.fromEntries(PERIODS)[item.period].replace("неделя", "неделю")}`)))))
      : empty("Подписок пока нет.", "Добавьте первую: сумма, период и дата ближайшей оплаты."),
    fab("Новая подписка", () => subscriptionForm(null)),
  ];
}

function subscriptionForm(item) {
  if (!canWrite()) return;
  const initial = item && { name: item.name, amount: String(item.amount).replace(".", ","), currency: item.currency, period: item.period, next_payment: item.next_payment, notes: item.notes };
  const value = structuredClone(initial) ?? { name: "", amount: "", currency: data.currency, period: "monthly", next_payment: "", notes: "" };
  form(item ? "Подписка" : "Новая подписка", value, initial, (v, again) => [
    field("Название", input(v, "name", { required: true, "data-name": "Название", maxLength: 200, autocomplete: "off" })),
    h("div", { class: "pair" },
      field("Сумма", input(v, "amount", { required: true, "data-name": "Сумма", inputMode: "decimal", autocomplete: "off", placeholder: "9,99" })),
      field("Валюта", input(v, "currency", { required: true, "data-name": "Валюта", maxLength: 3, autocapitalize: "characters", autocomplete: "off" }))),
    segment("Списывается раз в", [["weekly", "неделю"], ["monthly", "месяц"], ["quarterly", "квартал"], ["yearly", "год"]], v.period, (key) => { v.period = key; again(); }),
    field("Ближайшая оплата", input(v, "next_payment", { type: "date", required: true, "data-name": "Ближайшая оплата" }), "Дальше дата сдвигается сама."),
    field("Заметка", area(v, "notes", { maxLength: 4000, placeholder: "Например, как отменить" })),
    item && removable("subscriptions", item, "Удалить подписку?"),
  ], (body) => (item ? request("PATCH", `/subscriptions/${item.id}`, body) : request("POST", "/subscriptions", body)));
}

// --- транспорт

const PRODUCTS = [["suburban", "S-Bahn"], ["subway", "U-Bahn"], ["tram", "Трамвай"], ["bus", "Автобус"], ["ferry", "Паром"], ["regional", "Regio"], ["express", "Дальние"]];

const needsBoard = () => data.stations?.length > 0 && (view.tab === "transport" || view.tab === "more" || (view.tab === "today" && data.settings?.home_station));

async function refreshBoard(force = false) {
  if (!loggedIn() || !online || !data || boardBusy || !needsBoard()) return;
  if (!force && Date.now() - boardAt < 25_000) return;
  boardBusy = true;
  try {
    const answer = await request("GET", "/transport");
    board = new Map(answer.board.map((item) => [item.id, item]));
    boardAt = Date.now();
    render();
  } catch { /* табло покажет, что данные устарели */ } finally { boardBusy = false; }
}

const minutesTo = (iso) => Math.floor((new Date(iso) - Date.now()) / 60_000);

// null: данных ещё нет или они слишком старые, чтобы им верить
function departures(station) {
  if (!board?.has(station.id) || Date.now() - boardAt > 5 * 60_000) return null;
  const live = board.get(station.id);
  return live.error ? null : live.departures.filter((item) => minutesTo(item.when) >= 0);
}

const inMinutes = (iso) => { const m = minutesTo(iso); return m <= 0 ? "сейчас" : m < 60 ? `${m} мин` : iso.slice(11, 16); };

function departureRow(item) {
  const late = item.delay > 0 ? `+${item.delay}` : item.delay < 0 ? String(item.delay) : "";
  return h("div", { class: `departure${item.cancelled ? " cancelled" : ""}` },
    h("span", { class: `line line-${item.product}` }, item.line),
    h("span", { class: "what" }, h("span", { class: "clip" }, item.direction),
      h("span", { class: "muted" }, item.when.slice(11, 16), late && h("span", { class: item.delay > 0 ? "late" : "early" }, ` ${late}`), item.platform && `, путь ${item.platform}`)),
    h("strong", { class: "in" }, item.cancelled ? "отменён" : inMinutes(item.when)));
}

function boardRows(station, limit) {
  const found = departures(station);
  if (!found) {
    const error = board?.get(station.id)?.error;
    return h("p", { class: "muted quiet-row" }, !online ? "Без связи табло не работает." : error ? "Сервис расписания сейчас не отвечает." : "Загружаю…");
  }
  return found.length ? found.slice(0, limit).map(departureRow) : h("p", { class: "muted quiet-row" }, "В ближайшие полтора часа ничего не идёт.");
}

const stationKinds = (station) => station.products.length === PRODUCTS.length ? "" : station.products.map((key) => Object.fromEntries(PRODUCTS)[key]).join(", ");

function homeStation() {
  const station = data.stations?.find((item) => item.id === data.settings?.home_station);
  if (!station) return null;
  return h("section", { class: "group" }, h("div", { class: "group-title" }, h("h2", {}, station.name),
    h("button", { type: "button", class: "button small quiet", onclick: () => openTab("transport") }, "Все станции")),
    h("div", { class: "list" }, boardRows(station, 3)));
}

function transportScreen() {
  const favourite = data.settings.home_station;
  return [
    title("Транспорт"),
    data.stations.map((station) => {
      const chosen = station.id === favourite;
      return h("section", { class: "group" }, h("div", { class: "group-title station" },
        h("button", { type: "button", class: "station-name", "aria-label": `Изменить станцию ${station.name}`, onclick: () => stationForm(station) }, h("h2", {}, station.name), stationKinds(station) && h("span", { class: "muted" }, stationKinds(station))),
        h("button", { type: "button", class: "icon-button star", "aria-pressed": String(chosen), "aria-label": `${station.name}: показывать на «Сегодня»`, onclick: () => {
          const next = chosen ? null : station.id;
          quick(() => { data.settings.home_station = next; }, () => request("PATCH", "/settings", { home_station: next }));
          if (canShow()) toast(chosen ? "Убрано с экрана «Сегодня»" : "Станция будет на экране «Сегодня»");
        } }, icon("star"))),
        h("div", { class: "list" }, boardRows(station, 6)));
    }),
    !data.stations.length && empty("Станций пока нет.", "Добавьте первую: ближайшие отправления появятся здесь."),
    fab("Новая станция", () => stationForm(null)),
  ];
}
const canShow = () => online;

function stationForm(station) {
  if (!canWrite()) return;
  const initial = station && { name: station.name, products: station.products, visibility: station.visibility };
  const value = structuredClone(initial) ?? { stop_id: "", name: "", products: [], visibility: "all" };
  let offered = station ? PRODUCTS.map(([key]) => key) : [];
  let timer;
  let asked = 0;
  form(station ? "Станция" : "Новая станция", value, initial, (v, again) => {
    const results = h("div", { class: "results", "aria-live": "polite" });
    const search = (text) => {
      clearTimeout(timer);
      const mine = ++asked;
      if (text.trim().length < 3) { results.replaceChildren(); return; }
      timer = setTimeout(async () => {
        let found = [];
        let note = "Ничего не нашлось.";
        try { found = (await request("GET", `/transport/search?query=${encodeURIComponent(text.trim())}`)).stations; } catch (error) { note = error instanceof Offline ? "Нет связи с домом." : error.message; }
        if (mine !== asked) return;
        results.replaceChildren(...(found.length ? [h("div", { class: "list" }, found.map((item) => h("button", { type: "button", class: "row", onclick: () => {
          Object.assign(v, { stop_id: item.stop_id, name: item.name, products: [...item.products] });
          offered = item.products;
          again();
        } }, h("span", { class: "what" }, item.name))))] : [h("p", { class: "hint" }, note)]));
      }, 400);
    };
    if (!station && !v.stop_id) return [field("Какая станция", h("input", { type: "text", placeholder: "Например, Alexanderplatz", autocomplete: "off", required: true, "data-name": "Станция", oninput: (e) => search(e.target.value) }), "Берлин и Бранденбург. Выберите из найденных."), results];
    return [
      field("Название", input(v, "name", { required: true, "data-name": "Название", maxLength: 200, autocomplete: "off" })),
      !station && h("button", { type: "button", class: "button small secondary", onclick: () => { v.stop_id = ""; again(); } }, "Выбрать другую"),
      h("div", { class: "field" }, h("span", { class: "label" }, "Что показывать"), h("div", { class: "chips" }, PRODUCTS.filter(([key]) => offered.includes(key)).map(([key, label]) =>
        h("button", { type: "button", class: "chip", "aria-pressed": String(v.products.includes(key)), onclick: () => { v.products = PRODUCTS.map(([k]) => k).filter((k) => (k === key) !== v.products.includes(k)); again(); } }, label)))),
      (!station || station.can_delete) && segment("Кто видит", [["private", "Только я"], ["all", "Все"]], v.visibility, (key) => { v.visibility = key; again(); }),
      station?.can_delete && removable("stations", station, "Удалить станцию?"),
    ];
  }, async (body) => {
    if (!station && !value.stop_id) throw new Error("Выберите станцию из найденных");
    const saved = await (station ? request("PATCH", `/stations/${station.id}`, body) : request("POST", "/stations", body));
    boardAt = 0;
    return saved;
  }, () => refreshBoard(true));
}

// --- «Ещё» и настройка меню

function tileInfo(key) {
  const count = (list, one, few, many) => list.length ? `${list.length} ${plural(list.length, one, few, many)}` : "Пока пусто";
  if (key === "today") return count(eventsOn(today()), "событие", "события", "событий");
  if (key === "calendar") return count(data.events, "событие", "события", "событий");
  if (key === "purchases") return count(data.purchases.filter((item) => !item.done), "товар", "товара", "товаров");
  if (key === "recipes") return count(data.recipes, "рецепт", "рецепта", "рецептов");
  if (key === "ideas") return count(data.ideas, "запись", "записи", "записей");
  if (key === "films") return count(data.films.filter((item) => !item.done), "в списке", "в списке", "в списке");
  if (key === "subscriptions") {
    const next = data.subscriptions.items[0];
    return next ? `${capital(paymentDay(next.next_payment) || dayMonth(next.next_payment))} ${money(next.amount, next.currency)}` : "Пока пусто";
  }
  const station = data.stations.find((item) => item.id === data.settings.home_station) ?? data.stations[0];
  if (!station) return "Добавьте станцию";
  const next = departures(station)?.find((item) => !item.cancelled);
  return next ? `${next.line}: ${inMinutes(next.when)}` : station.name;
}

function moreScreen() {
  const { more } = menu();
  return [
    title("Ещё"),
    more.length ? h("div", { class: "tiles" }, more.map((key) => h("button", { type: "button", class: "tile", onclick: () => openTab(key) }, icon(key), h("strong", {}, SECTIONS[key]), h("span", { class: "muted" }, tileInfo(key)))))
      : h("p", { class: "muted spaced" }, "Все нужные разделы уже внизу."),
    h("div", { class: "list" },
      h("button", { type: "button", class: "row", onclick: menuEditor }, icon("tune"), h("span", { class: "what" }, "Настроить меню")),
      h("button", { type: "button", class: "row", onclick: profile }, icon("person"), h("span", { class: "what" }, "Профиль"))),
  ];
}

const PLACES = [["bottom", "Внизу", "Не больше четырёх"], ["more", "В «Ещё»", "Плитки на экране «Ещё»"], ["hidden", "Скрыто", "Записи остаются, напоминания приходят"]];
const MAX_BOTTOM = 4;

function menuEditor() {
  if (!canWrite()) return;
  const layer = openLayer((self) => {
    const current = menu();
    const store = (next) => {
      if (!next.bottom.length) { toast("Внизу должен остаться хотя бы один раздел"); self.render(); return; }
      if (next.bottom.length > MAX_BOTTOM) {
        const extra = next.bottom.splice(MAX_BOTTOM);
        next.more.unshift(...extra);
        toast(`Внизу только четыре места. «${SECTIONS[extra[0]]}» теперь в «Ещё»`);
      }
      quick(() => { data.settings.menu = next; }, () => request("PATCH", "/settings", { menu: next }));
      self.render();
    };
    const move = async (key) => {
      const place = PLACES.find(([name]) => current[name].includes(key))[0];
      const index = current[place].indexOf(key);
      const options = PLACES.filter(([name]) => name !== place).map(([name, label]) => ({ label: name === "hidden" ? "Скрыть" : label, value: name }));
      if (index > 0) options.push({ label: "Выше", value: -1 });
      if (index < current[place].length - 1) options.push({ label: "Ниже", value: 1 });
      const answer = await ask(SECTIONS[key], options);
      if (answer == null) return;
      const next = structuredClone(current);
      next[place].splice(index, 1);
      if (typeof answer === "number") next[place].splice(index + answer, 0, key);
      // Если внизу занято, уступает место последний раздел
      else if (answer === "bottom" && next.bottom.length >= MAX_BOTTOM) next.bottom.splice(MAX_BOTTOM - 1, 0, key);
      else next[answer].push(key);
      store(next);
    };
    const row = (key) => {
      const node = h("div", { class: "menu-row", "data-key": key },
        h("button", { type: "button", class: "menu-name", onclick: () => move(key) }, icon(key), h("span", {}, SECTIONS[key])),
        h("span", { class: "grip", "aria-hidden": "true", onpointerdown: (event) => drag(event, node, store, self) }, icon("grip")));
      return node;
    };
    return [
      h("header", { class: "page-header" }, iconButton("back", "Назад", () => self.close()), h("h2", {}, "Меню"), h("span", { class: "icon-button" })),
      h("div", { class: "menu-editor" },
        h("p", { class: "muted" }, "Перетащите за полоски справа или нажмите на раздел. Меню только ваше, у других оно не изменится."),
        PLACES.map(([place, label, hint]) => h("section", { class: "group" }, h("h2", {}, label), h("p", { class: "muted" }, hint),
          h("div", { class: "list menu-list", "data-place": place }, current[place].map(row)))),
        data.settings.menu && h("button", { type: "button", class: "button quiet wide", onclick: () => { quick(() => { data.settings.menu = null; }, () => request("PATCH", "/settings", { menu: null })); self.render(); } }, "Вернуть как было")),
    ];
  }, { full: true });
  return layer;
}

function drag(event, node, store, layer) {
  if (event.button) return;
  event.preventDefault();
  const grip = event.currentTarget;
  const page = node.closest(".page");
  const lists = [...page.querySelectorAll(".menu-list")];
  // Саму строку до конца не переставляем: иначе браузер теряет палец
  const marker = h("div", { class: "menu-marker" });
  const startY = event.clientY;
  const startScroll = page.scrollTop;
  let y = startY;
  let moved = false;
  let frame;
  const place = () => {
    if (!moved && Math.abs(y - startY) < 6) return;
    moved = true;
    node.classList.add("dragging");
    node.style.transform = `translateY(${y - startY + page.scrollTop - startScroll}px)`;
    const distance = (list) => { const box = list.getBoundingClientRect(); return y < box.top ? box.top - y : y > box.bottom ? y - box.bottom : 0; };
    const list = lists.reduce((best, item) => (distance(item) < distance(best) ? item : best));
    const after = [...list.querySelectorAll(".menu-row")].filter((row) => row !== node).find((row) => { const box = row.getBoundingClientRect(); return y < box.top + box.height / 2; });
    list.insertBefore(marker, after ?? null);
  };
  const scroll = () => {
    const box = page.getBoundingClientRect();
    const step = y < box.top + 90 ? -8 : y > box.bottom - 70 ? 8 : 0;
    if (moved && step) { page.scrollTop += step; place(); }
    frame = requestAnimationFrame(scroll);
  };
  const onmove = (next) => { y = next.clientY; place(); };
  const finish = (ended) => {
    cancelAnimationFrame(frame);
    grip.removeEventListener("pointermove", onmove);
    grip.removeEventListener("pointerup", finish);
    grip.removeEventListener("pointercancel", finish);
    if (ended.type === "pointercancel" || !marker.isConnected) { layer.render(); return; }
    marker.replaceWith(node);
    const next = Object.fromEntries(lists.map((list) => [list.dataset.place, [...list.querySelectorAll(".menu-row")].map((row) => row.dataset.key)]));
    if (same(next, menu())) layer.render(); else store(next);
  };
  grip.setPointerCapture(event.pointerId);
  grip.addEventListener("pointermove", onmove);
  grip.addEventListener("pointerup", finish);
  grip.addEventListener("pointercancel", finish);
  frame = requestAnimationFrame(scroll);
}

// --- профиль

function profile() {
  openLayer((self) => h("div", { class: "ask" }, h("h2", {}, data.me.name || "Профиль"),
    h("p", { class: "muted" }, `Family Hub ${data.version}. ${data.me.phone ? "Напоминания приходят на ваш телефон." : "Телефон для напоминаний не выбран."}`),
    h("button", { type: "button", class: "button danger", onclick: async () => { await logout(); location.reload(); } }, "Выйти на этом устройстве"),
    h("button", { type: "button", class: "button quiet", onclick: () => self.close() }, "Закрыть")));
}

// --- запуск

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/family/sw.js", { scope: "/family/" }).catch(() => {});
const wake = async () => { if (document.visibilityState === "visible") { await refresh(); refreshBoard(); } };
document.addEventListener("visibilitychange", wake);
addEventListener("online", wake);
setInterval(wake, 30_000);

try { await finishLogin(); } catch { /* код устарел, предложим войти снова */ }
if (!loggedIn()) showLogin();
else {
  data = savedState();
  if (data?.films) { view.tab = menu().bottom[0]; render(); }
  const first = !data?.films;
  await refresh();
  if (first && data) { view.tab = menu().bottom[0]; render(); }
  refreshBoard();
}
