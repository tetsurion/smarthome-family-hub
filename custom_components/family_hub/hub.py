"""База Family Hub: записи, права доступа и очередь напоминаний.

Все методы синхронные и вызываются из потока-исполнителя. Время передаётся
снаружи, поэтому поведение легко проверять тестами.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import secrets
import sqlite3
from threading import RLock
from typing import Any
import uuid

from . import model
from .model import Forbidden, HubError, NotFound


# Шаги обновления базы. Уже выпущенные шаги менять нельзя, только добавлять новые
MIGRATIONS = (
    """
CREATE TABLE events (
  id TEXT PRIMARY KEY, author TEXT NOT NULL, visibility TEXT NOT NULL,
  title TEXT NOT NULL, notes TEXT NOT NULL, date TEXT NOT NULL, time TEXT,
  notify_user TEXT, reminders TEXT, repeat TEXT NOT NULL,
  repeat_interval INTEGER NOT NULL, repeat_until TEXT, anchor TEXT NOT NULL,
  generated TEXT, created INTEGER NOT NULL, updated INTEGER NOT NULL
);
CREATE TABLE reminders (
  id INTEGER PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events ON DELETE CASCADE,
  day TEXT NOT NULL, due INTEGER NOT NULL, UNIQUE (event_id, day, due)
);
CREATE INDEX reminders_due ON reminders (due);
CREATE TABLE deliveries (
  id INTEGER PRIMARY KEY, token TEXT NOT NULL UNIQUE, event_id TEXT NOT NULL,
  user TEXT NOT NULL, title TEXT NOT NULL, day TEXT NOT NULL, time TEXT,
  due INTEGER NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  sent INTEGER
);
CREATE TABLE recipes (
  id TEXT PRIMARY KEY, author TEXT NOT NULL, visibility TEXT NOT NULL,
  title TEXT NOT NULL, category TEXT NOT NULL, notes TEXT NOT NULL,
  ingredients TEXT NOT NULL, shopping TEXT NOT NULL, steps TEXT NOT NULL,
  created INTEGER NOT NULL, updated INTEGER NOT NULL
);
CREATE TABLE media (
  id TEXT PRIMARY KEY, recipe_id TEXT NOT NULL REFERENCES recipes ON DELETE CASCADE,
  author TEXT NOT NULL, mime TEXT NOT NULL, filename TEXT NOT NULL,
  size INTEGER NOT NULL, created INTEGER NOT NULL
);
CREATE TABLE ideas (
  id TEXT PRIMARY KEY, author TEXT NOT NULL, text TEXT NOT NULL,
  created INTEGER NOT NULL, updated INTEGER NOT NULL
);
CREATE TABLE subscriptions (
  id TEXT PRIMARY KEY, author TEXT NOT NULL, name TEXT NOT NULL,
  cents INTEGER NOT NULL, currency TEXT NOT NULL, period TEXT NOT NULL,
  anchor TEXT NOT NULL, notes TEXT NOT NULL,
  created INTEGER NOT NULL, updated INTEGER NOT NULL
);
""",
    """
CREATE TABLE purchases (
  id TEXT PRIMARY KEY, author TEXT NOT NULL, visibility TEXT NOT NULL,
  list TEXT NOT NULL, title TEXT NOT NULL, notes TEXT NOT NULL,
  done INTEGER, created INTEGER NOT NULL, updated INTEGER NOT NULL
);
""",
    """
CREATE TABLE stations (
  id TEXT PRIMARY KEY, author TEXT NOT NULL, visibility TEXT NOT NULL,
  stop_id TEXT NOT NULL, name TEXT NOT NULL, products TEXT NOT NULL,
  created INTEGER NOT NULL, updated INTEGER NOT NULL
);
CREATE TABLE settings (
  user TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
  PRIMARY KEY (user, key)
);
""",
    """
CREATE TABLE films (
  id TEXT PRIMARY KEY, author TEXT NOT NULL, category TEXT NOT NULL,
  title TEXT NOT NULL, notes TEXT NOT NULL,
  done INTEGER, created INTEGER NOT NULL, updated INTEGER NOT NULL
);
""",
    "ALTER TABLE media ADD COLUMN step INTEGER;",
)

MAX_ATTEMPTS = 60
SNOOZE_SECONDS = 3600
KEEP_SENT_SECONDS = 2 * 86400
# Сколько полных дней купленное остаётся в списке: вдруг отметили случайно
KEEP_BOUGHT_DAYS = {"grocery": 0, "later": 7}
HORIZON = timedelta(days=2)


@dataclass(frozen=True)
class Actor:
    """От чьего имени выполняется действие."""

    user_id: str
    is_admin: bool = False


@dataclass(frozen=True)
class Delivery:
    """Одно уведомление одному человеку."""

    id: int
    token: str
    user_id: str
    title: str
    day: date
    time: time | None
    due: int


class Hub:
    """Все операции с данными."""

    def __init__(self, directory: Path, media_dir: Path, db_name: str) -> None:
        """Открыть базу и создать таблицы при первом запуске."""
        media_dir.mkdir(parents=True, exist_ok=True)
        self.media_dir = media_dir
        self.users: dict[str, str] = {}
        self.currency = "EUR"
        self._lock = RLock()
        self._db = sqlite3.connect(
            directory / db_name, check_same_thread=False, isolation_level=None
        )
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA secure_delete = ON")
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            self._db.close()
            raise HubError("База создана более новой версией Family Hub")
        for number, script in enumerate(MIGRATIONS[version:], version + 1):
            self._db.executescript(
                f"BEGIN; {script} PRAGMA user_version = {number}; COMMIT;"
            )

    def close(self) -> None:
        """Закрыть базу."""
        with self._lock:
            self._db.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """Одна транзакция: либо всё, либо ничего."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def _rows(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    # --- права ---------------------------------------------------------------

    def _owns(self, row: sqlite3.Row, actor: Actor) -> bool:
        if row["author"] == actor.user_id:
            return True
        # Общую запись удалённого из HA человека может убрать администратор
        return (
            actor.is_admin
            and bool(self.users)
            and row["author"] not in self.users
            and row["visibility"] == "all"
        )

    def _visible(self, table: str, record_id: Any, actor: Actor) -> sqlite3.Row:
        """Найти запись, которую можно видеть. Чужая личная = «не найдено»."""
        if not isinstance(record_id, str):
            raise NotFound("Запись не найдена")
        rows = self._rows(f"SELECT * FROM {table} WHERE id = ?", record_id)
        if rows and (
            rows[0]["author"] == actor.user_id or rows[0]["visibility"] == "all"
        ):
            return rows[0]
        raise NotFound("Запись не найдена")

    @staticmethod
    def _admin(actor: Actor) -> None:
        if not actor.is_admin:
            raise Forbidden("Подписки доступны только администратору")

    def _new_visibility(
        self, row: sqlite3.Row, data: dict[str, Any], actor: Actor
    ) -> str:
        if "visibility" not in data:
            return row["visibility"]
        value = model.choice(data["visibility"], "Кто видит", model.VISIBILITIES)
        if value != row["visibility"] and not self._owns(row, actor):
            raise Forbidden("Сделать запись личной может только её автор")
        return value

    def _author(self, row: sqlite3.Row, actor: Actor) -> dict[str, Any]:
        return {
            "author": self.users.get(row["author"], ""),
            "mine": row["author"] == actor.user_id,
            "can_delete": self._owns(row, actor),
        }

    # --- события -------------------------------------------------------------

    def _event(self, row: sqlite3.Row, actor: Actor, now: datetime) -> dict[str, Any]:
        notify = "all"
        if row["visibility"] == "private" or row["notify_user"] == actor.user_id:
            notify = "me"
        elif row["notify_user"]:
            notify = "other"
        due = [
            datetime.fromtimestamp(item["due"], now.tzinfo).strftime("%Y-%m-%d %H:%M")
            for item in self._rows(
                "SELECT due FROM reminders WHERE event_id = ? "
                "UNION SELECT due FROM deliveries "
                "WHERE event_id = ? AND user = ? AND state = 'pending' ORDER BY due",
                row["id"],
                row["id"],
                actor.user_id,
            )
        ]
        return {
            "id": row["id"],
            "title": row["title"],
            "date": row["date"],
            "time": row["time"],
            "notes": row["notes"],
            "visibility": row["visibility"],
            "notify": notify,
            "notify_name": self.users.get(row["notify_user"] or "", ""),
            "repeat": row["repeat"],
            "repeat_interval": row["repeat_interval"],
            "repeat_until": row["repeat_until"],
            "reminders": json.loads(row["reminders"]) if row["reminders"] else None,
            "next_reminders": due[:10],
            **self._author(row, actor),
        }

    def events(self, actor: Actor, now: datetime) -> list[dict[str, Any]]:
        """Все видимые события по порядку."""
        rows = self._rows(
            "SELECT * FROM events WHERE author = ? OR visibility = 'all' "
            "ORDER BY date, time IS NOT NULL, time, title",
            actor.user_id,
        )
        return [
            self._event(row, actor, now)
            for row in rows
            if row["repeat"] != "none" or self._end(row, now) > now
        ]

    @staticmethod
    def _days(row: sqlite3.Row, start: date) -> Iterator[date]:
        return model.occurrences(
            date.fromisoformat(row["anchor"]),
            row["repeat"],
            row["repeat_interval"],
            start,
            date.fromisoformat(row["repeat_until"]) if row["repeat_until"] else None,
        )

    def event_days(self, event_id: str, end: date) -> list[str]:
        """Дни события до end включительно, для календаря."""
        rows = self._rows("SELECT * FROM events WHERE id = ?", event_id)
        result: list[str] = []
        if rows:
            for day in self._days(rows[0], date.fromisoformat(rows[0]["date"])):
                if day > end:
                    break
                result.append(day.isoformat())
        return result

    @staticmethod
    def _end(row: sqlite3.Row, now: datetime) -> datetime:
        assert now.tzinfo is not None
        return model.event_end(
            date.fromisoformat(row["date"]), model.parse_time(row["time"]), now.tzinfo
        )

    def create_event(
        self, actor: Actor, data: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        """Создать событие и его напоминания."""
        event_id = uuid.uuid4().hex
        visibility = model.choice(
            data.get("visibility", "private"), "Кто видит", model.VISIBILITIES
        )
        base = {
            "id": event_id,
            "author": actor.user_id,
            "visibility": visibility,
            "notify_user": None,
            "created": int(now.timestamp()),
        }
        values = self._event_values(base, data, actor, now)
        with self._write() as db:
            self._insert(db, "events", {**base, **values})
            self._generate(db, event_id, now, fresh=True, explicit="reminders" in data)
        return self.get_event(actor, event_id, now)

    def get_event(self, actor: Actor, event_id: Any, now: datetime) -> dict[str, Any]:
        """Одно событие."""
        return self._event(self._visible("events", event_id, actor), actor, now)

    def _event_values(
        self,
        current: Any,
        data: dict[str, Any],
        actor: Actor,
        now: datetime,
        *,
        timing: bool = True,
    ) -> dict[str, Any]:
        """Собрать поля события: новые из data, остальные из текущей записи."""
        keys = current.keys()

        def pick(key: str, default: Any = None) -> Any:
            if key in data:
                return data[key]
            return current[key] if key in keys else default

        visibility = current["visibility"]
        notify_user = current["notify_user"]
        if data.get("notify") is not None:
            notify = model.choice(
                data["notify"], "Кому напомнить", ("all", "me", "other")
            )
            if notify != "other":
                notify_user = actor.user_id if notify == "me" else None
        if visibility == "private":
            notify_user = None

        values: dict[str, Any] = {
            "title": model.text(pick("title"), "Название", 200, required=True),
            "notes": model.text(pick("notes"), "Заметка", 4000),
            "notify_user": notify_user,
            "updated": int(now.timestamp()),
        }
        if not timing:
            return values

        tz = now.tzinfo
        assert tz is not None
        day = model.parse_date(pick("date"))
        moment = model.parse_time(pick("time"))
        repeat = model.choice(pick("repeat", "none") or "none", "Повтор", model.REPEATS)
        interval = pick("repeat_interval", 1) or 1
        if isinstance(interval, bool) or not isinstance(interval, int):
            raise HubError("Поле «Интервал повтора»: нужно целое число")
        if not 1 <= interval <= 99:
            raise HubError("Поле «Интервал повтора»: от 1 до 99")
        until_raw = pick("repeat_until") or None
        until = model.parse_date(until_raw, "Повторять до") if until_raw else None
        if repeat == "none":
            until, interval = None, 1
        if day > now.date() + timedelta(days=366 * 50):
            raise HubError("Дата слишком далеко в будущем")

        # Начало отсчёта сохраняем, если дата и повтор не менялись: иначе
        # «каждое 31-е» после февраля превратилось бы в «каждое 28-е»
        anchor = day
        if (
            "anchor" in keys
            and day.isoformat() == current["date"]
            and repeat == current["repeat"]
            and interval == current["repeat_interval"]
        ):
            anchor = date.fromisoformat(current["anchor"])
        if repeat != "none":
            for candidate in model.occurrences(
                anchor, repeat, interval, max(day, now.date()), until
            ):
                if model.event_end(candidate, moment, tz) > now:
                    day = candidate
                    break
            else:
                raise HubError("«Повторять до» раньше ближайшего повторения")
        elif model.event_end(day, moment, tz) <= now:
            raise HubError("Эти дата и время уже прошли")

        reminders = data.get("reminders", None)
        if "reminders" not in data and "reminders" in keys and current["reminders"]:
            reminders = json.loads(current["reminders"])
            if moment is None:
                reminders = [r for r in reminders if "minutes_before" not in r]
        parsed = model.parse_reminders(reminders, day, moment)

        values.update(
            date=day.isoformat(),
            time=moment.strftime("%H:%M") if moment else None,
            repeat=repeat,
            repeat_interval=interval,
            repeat_until=until.isoformat() if until else None,
            anchor=anchor.isoformat(),
            reminders=json.dumps(parsed) if parsed else None,
            generated=None,
        )
        return values

    TIMING = (
        "date",
        "time",
        "repeat",
        "repeat_interval",
        "repeat_until",
        "reminders",
    )

    def update_event(
        self, actor: Actor, event_id: Any, data: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        """Изменить событие. Напоминания пересчитываются, если менялось время."""
        with self._write() as db:
            row = self._visible("events", event_id, actor)
            current = dict(row)
            current["visibility"] = self._new_visibility(row, data, actor)
            timing = False
            if any(key in data for key in self.TIMING):
                values = self._event_values(current, data, actor, now)
                timing = any(values[key] != row[key] for key in self.TIMING)
            if not timing:
                values = self._event_values(current, data, actor, now, timing=False)
            values["visibility"] = current["visibility"]
            self._update(db, "events", row["id"], values)
            if timing:
                db.execute("DELETE FROM reminders WHERE event_id = ?", (row["id"],))
                db.execute(
                    "DELETE FROM deliveries WHERE event_id = ? AND state = 'pending'",
                    (row["id"],),
                )
                self._generate(
                    db, row["id"], now, fresh=True, explicit="reminders" in data
                )
        return self.get_event(actor, event_id, now)

    def delete_event(self, actor: Actor, event_id: Any) -> None:
        """Удалить событие целиком вместе с напоминаниями."""
        with self._write() as db:
            row = self._visible("events", event_id, actor)
            if not self._owns(row, actor):
                raise Forbidden("Удалить запись может только её автор")
            db.execute("DELETE FROM deliveries WHERE event_id = ?", (row["id"],))
            db.execute("DELETE FROM events WHERE id = ?", (row["id"],))

    def skip_event(
        self, actor: Actor, event_id: Any, now: datetime
    ) -> dict[str, Any] | None:
        """Пропустить только ближайший день повторяющегося события."""
        with self._write() as db:
            row = self._visible("events", event_id, actor)
            if not self._owns(row, actor):
                raise Forbidden("Пропустить повтор может только автор события")
            if row["repeat"] == "none":
                raise HubError("Это событие не повторяется")
            following = date.fromisoformat(row["date"]) + timedelta(days=1)
            day = next(self._days(row, following), None)
            for table in ("reminders", "deliveries"):
                db.execute(
                    f"DELETE FROM {table} WHERE event_id = ? AND day <= ?",
                    (row["id"], row["date"]),
                )
            if day is None:
                db.execute("DELETE FROM deliveries WHERE event_id = ?", (row["id"],))
                db.execute("DELETE FROM events WHERE id = ?", (row["id"],))
                return None
            generated = max(row["generated"] or row["date"], row["date"])
            self._update(
                db,
                "events",
                row["id"],
                {"date": day.isoformat(), "generated": generated},
            )
            if generated < day.isoformat():
                self._generate(db, row["id"], now, fresh=True)
        return self.get_event(actor, event_id, now)

    # --- напоминания -----------------------------------------------------------

    def _generate(
        self,
        db: sqlite3.Connection,
        event_id: str,
        now: datetime,
        *,
        fresh: bool = False,
        explicit: bool = False,
    ) -> None:
        """Записать напоминания для ближайших дней события.

        fresh: событие только что создано или изменено, прошедшие моменты не
        нужны. Иначе это плановое продление, и пропущенное ещё надо отправить.
        """
        tz = now.tzinfo
        assert tz is not None
        row = db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        moment = model.parse_time(row["time"])
        custom = json.loads(row["reminders"]) if row["reminders"] else None
        start = date.fromisoformat(row["date"])
        if row["generated"]:
            start = max(start, date.fromisoformat(row["generated"]) + timedelta(days=1))
        if not fresh:
            # После долгого простоя старые дни уже неинтересны
            start = max(start, now.date() - timedelta(days=3))
        done = None
        for day in self._days(row, start):
            if custom:
                due = [model.due_time(item, day, moment, tz) for item in custom]
                if fresh:
                    floor = now.replace(second=0, microsecond=0)
                    future = [item for item in due if item >= floor]
                    if explicit and row["repeat"] == "none" and future != due:
                        raise HubError("Время напоминания уже прошло")
                    if not future and row["repeat"] == "none":
                        future = model.default_reminders(day, moment, "none", now)
                    due = future
            else:
                basis = now
                if not fresh:
                    basis = datetime.combine(day - timedelta(days=3), time(0), tz)
                due = model.default_reminders(day, moment, row["repeat"], basis)
            if done and due and min(due) > now + HORIZON:
                break
            db.executemany(
                "INSERT OR IGNORE INTO reminders (event_id, day, due) VALUES (?, ?, ?)",
                [(event_id, day.isoformat(), int(item.timestamp())) for item in due],
            )
            done = day
        if done:
            db.execute(
                "UPDATE events SET generated = ? WHERE id = ?",
                (done.isoformat(), event_id),
            )

    def collect(self, now: datetime) -> list[Delivery]:
        """Подготовить уведомления, которым пора уйти."""
        stamp = int(now.timestamp())
        limit = (now.date() + HORIZON + timedelta(days=1)).isoformat()
        with self._write() as db:
            for row in db.execute(
                "SELECT * FROM events WHERE repeat != 'none'"
            ).fetchall():
                if self._needs_more(row, now, limit):
                    self._generate(db, row["id"], now)

            due: dict[str, sqlite3.Row] = {}
            for item in db.execute(
                "SELECT r.id AS rid, r.day AS rday, r.due AS rdue, e.* "
                "FROM reminders r JOIN events e ON e.id = r.event_id "
                "WHERE r.due <= ? ORDER BY r.due",
                (stamp,),
            ).fetchall():
                # После простоя одно событие напоминает о себе один раз
                due[item["id"]] = item
                db.execute("DELETE FROM reminders WHERE id = ?", (item["rid"],))
            for item in due.values():
                for user in self._recipients(item):
                    self._insert(
                        db,
                        "deliveries",
                        {
                            "token": secrets.token_urlsafe(16),
                            "event_id": item["id"],
                            "user": user,
                            "title": item["title"],
                            "day": item["rday"],
                            "time": item["time"],
                            "due": item["rdue"],
                            "state": "pending",
                        },
                    )

            result = []
            for item in db.execute(
                "SELECT d.*, e.id AS alive, e.title AS new_title, e.author, "
                "e.visibility FROM deliveries d LEFT JOIN events e "
                "ON e.id = d.event_id WHERE d.state = 'pending' AND d.due <= ? "
                "ORDER BY d.due",
                (stamp,),
            ).fetchall():
                if (
                    item["alive"]
                    and item["visibility"] == "private"
                    and item["author"] != item["user"]
                ):
                    db.execute("DELETE FROM deliveries WHERE id = ?", (item["id"],))
                    continue
                result.append(
                    Delivery(
                        item["id"],
                        item["token"],
                        item["user"],
                        item["new_title"] or item["title"],
                        date.fromisoformat(item["day"]),
                        model.parse_time(item["time"]),
                        item["due"],
                    )
                )
        return result

    def _needs_more(self, row: sqlite3.Row, now: datetime, limit: str) -> bool:
        if not row["generated"]:
            return True
        lead = 1
        for item in json.loads(row["reminders"]) if row["reminders"] else ():
            lead = max(
                lead, item.get("days_before", item.get("minutes_before", 0) // 1440 + 1)
            )
        following = next(
            self._days(row, date.fromisoformat(row["generated"]) + timedelta(days=1)),
            None,
        )
        return (
            following is not None
            and (following - timedelta(days=lead)).isoformat() <= limit
        )

    def _recipients(self, row: sqlite3.Row) -> Iterable[str]:
        if row["visibility"] == "private":
            return [row["author"]]
        if row["notify_user"]:
            return [row["notify_user"]]
        return list(self.users)

    def mark_sent(self, delivery_id: int, now: datetime) -> bool:
        """Отметить до отправки, чтобы уведомление не ушло дважды."""
        with self._write() as db:
            cursor = db.execute(
                "UPDATE deliveries SET state = 'sent', sent = ? "
                "WHERE id = ? AND state = 'pending'",
                (int(now.timestamp()), delivery_id),
            )
            return cursor.rowcount == 1

    def mark_failed(self, delivery_id: int) -> None:
        """Отправить не вышло: попробовать снова через минуту, но не вечно."""
        with self._write() as db:
            db.execute(
                "UPDATE deliveries SET attempts = attempts + 1, state = CASE "
                "WHEN attempts + 1 >= ? THEN 'failed' ELSE 'pending' END WHERE id = ?",
                (MAX_ATTEMPTS, delivery_id),
            )

    def drop_delivery(self, delivery_id: int) -> None:
        """Убрать уведомление: отправлять его некуда."""
        with self._write() as db:
            db.execute("DELETE FROM deliveries WHERE id = ?", (delivery_id,))

    def snooze(self, token: str, now: datetime) -> bool:
        """«Отложить на час»."""
        with self._write() as db:
            cursor = db.execute(
                "UPDATE deliveries SET state = 'pending', attempts = 0, due = ? "
                "WHERE token = ? AND state = 'sent'",
                (int(now.timestamp()) + SNOOZE_SECONDS, token),
            )
            return cursor.rowcount == 1

    def done(self, token: str) -> bool:
        """«Готово»: это уведомление больше не нужно."""
        with self._write() as db:
            cursor = db.execute("DELETE FROM deliveries WHERE token = ?", (token,))
            return cursor.rowcount == 1

    def cleanup(self, now: datetime) -> bool:
        """Убрать прошедшее. Вернуть True, если что-то изменилось."""
        changed = False
        with self._write() as db:
            db.execute(
                "DELETE FROM deliveries WHERE state != 'pending' "
                "AND COALESCE(sent, due) < ?",
                (int(now.timestamp()) - KEEP_SENT_SECONDS,),
            )
            midnight = datetime.combine(now.date(), time(0), now.tzinfo)
            for name, days in KEEP_BOUGHT_DAYS.items():
                cursor = db.execute(
                    "DELETE FROM purchases WHERE list = ? AND done < ?",
                    (name, int((midnight - timedelta(days=days)).timestamp())),
                )
                changed = changed or cursor.rowcount > 0
            for row in db.execute(
                "SELECT * FROM events WHERE date <= ?", (now.date().isoformat(),)
            ).fetchall():
                if self._end(row, now) > now:
                    continue
                if row["repeat"] != "none":
                    following = self._following(row, now)
                    if following:
                        self._update(
                            db, "events", row["id"], {"date": following.isoformat()}
                        )
                        changed = True
                        continue
                waiting = db.execute(
                    "SELECT 1 FROM reminders WHERE event_id = ? UNION ALL SELECT 1 "
                    "FROM deliveries WHERE event_id = ? AND state = 'pending' LIMIT 1",
                    (row["id"], row["id"]),
                ).fetchone()
                if waiting is None:
                    db.execute("DELETE FROM events WHERE id = ?", (row["id"],))
                    changed = True
        return changed

    def _following(self, row: sqlite3.Row, now: datetime) -> date | None:
        assert now.tzinfo is not None
        moment = model.parse_time(row["time"])
        for day in self._days(row, max(now.date(), date.fromisoformat(row["date"]))):
            if model.event_end(day, moment, now.tzinfo) > now:
                return day
        return None

    # --- рецепты ---------------------------------------------------------------

    def _recipe(self, row: sqlite3.Row, actor: Actor) -> dict[str, Any]:
        media = self._rows(
            "SELECT * FROM media WHERE recipe_id = ? ORDER BY created, rowid", row["id"]
        )
        return {
            "id": row["id"],
            "title": row["title"],
            "category": row["category"],
            "ingredients": json.loads(row["ingredients"]),
            "shopping": json.loads(row["shopping"]),
            "steps": json.loads(row["steps"]),
            "notes": row["notes"],
            "visibility": row["visibility"],
            "media": [
                {
                    "id": item["id"],
                    "kind": item["mime"].split("/")[0],
                    "step": item["step"],
                }
                for item in media
            ],
            **self._author(row, actor),
        }

    def recipes(self, actor: Actor) -> list[dict[str, Any]]:
        """Все видимые рецепты по алфавиту."""
        rows = self._rows(
            "SELECT * FROM recipes WHERE author = ? OR visibility = 'all'",
            actor.user_id,
        )
        rows.sort(key=lambda row: row["title"].casefold())
        return [self._recipe(row, actor) for row in rows]

    def get_recipe(self, actor: Actor, recipe_id: Any) -> dict[str, Any]:
        """Один рецепт."""
        return self._recipe(self._visible("recipes", recipe_id, actor), actor)

    @staticmethod
    def _recipe_values(data: dict[str, Any], now: datetime) -> dict[str, Any]:
        values: dict[str, Any] = {"updated": int(now.timestamp())}
        if "title" in data:
            values["title"] = model.text(data["title"], "Название", 200, required=True)
        if "category" in data:
            values["category"] = model.choice(
                data["category"], "Категория", model.CATEGORIES
            )
        if "notes" in data:
            values["notes"] = model.text(data["notes"], "Заметка", 4000)
        if "ingredients" in data:
            values["ingredients"] = _dump(model.ingredients(data["ingredients"]))
        if "shopping" in data:
            values["shopping"] = _dump(
                model.string_list(data["shopping"], "Что купить")
            )
        if "steps" in data:
            values["steps"] = _dump(model.string_list(data["steps"], "Шаги"))
        return values

    def create_recipe(
        self, actor: Actor, data: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        """Создать рецепт. По умолчанию его видят все."""
        record = {
            "id": uuid.uuid4().hex,
            "author": actor.user_id,
            "visibility": model.choice(
                data.get("visibility", "all"), "Кто видит", model.VISIBILITIES
            ),
            "created": int(now.timestamp()),
            **self._recipe_values(
                {
                    "title": None,
                    "category": "other",
                    "notes": "",
                    "ingredients": [],
                    "shopping": [],
                    "steps": [],
                    **data,
                },
                now,
            ),
        }
        with self._write() as db:
            self._insert(db, "recipes", record)
        return self.get_recipe(actor, record["id"])

    def update_recipe(
        self, actor: Actor, recipe_id: Any, data: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        """Изменить рецепт."""
        with self._write() as db:
            row = self._visible("recipes", recipe_id, actor)
            values = self._recipe_values(data, now)
            values["visibility"] = self._new_visibility(row, data, actor)
            if "steps" in values:
                self._move_media(
                    db, row["id"], json.loads(row["steps"]), json.loads(values["steps"])
                )
            self._update(db, "recipes", row["id"], values)
        return self.get_recipe(actor, recipe_id)

    @staticmethod
    def _move_media(
        db: sqlite3.Connection, recipe_id: str, old: list[str], new: list[str]
    ) -> None:
        """Картинки идут за своим шагом. Если шаг удалён, остаются в рецепте."""
        moved = model.moved_steps(old, new)
        for item in db.execute(
            "SELECT id, step FROM media WHERE recipe_id = ? AND step IS NOT NULL",
            (recipe_id,),
        ).fetchall():
            db.execute(
                "UPDATE media SET step = ? WHERE id = ?",
                (moved.get(item["step"]), item["id"]),
            )

    def check_step(self, actor: Actor, recipe_id: Any, step: Any) -> int | None:
        """Проверить доступ к рецепту и номер шага до приёма файла."""
        return model.step_number(step, len(self.get_recipe(actor, recipe_id)["steps"]))

    def update_media(
        self, actor: Actor, media_id: Any, data: dict[str, Any]
    ) -> dict[str, Any]:
        """Отнести файл к другому шагу или ко всему рецепту."""
        with self._write() as db:
            _, recipe = self._media(actor, media_id)
            if "step" not in data:
                raise HubError("Не указано, что изменить")
            step = model.step_number(data["step"], len(json.loads(recipe["steps"])))
            db.execute("UPDATE media SET step = ? WHERE id = ?", (step, media_id))
        return self.get_recipe(actor, recipe["id"])

    def delete_recipe(self, actor: Actor, recipe_id: Any) -> None:
        """Удалить рецепт вместе с файлами."""
        with self._write() as db:
            row = self._visible("recipes", recipe_id, actor)
            if not self._owns(row, actor):
                raise Forbidden("Удалить запись может только её автор")
            files = [
                item["filename"]
                for item in db.execute(
                    "SELECT filename FROM media WHERE recipe_id = ?", (row["id"],)
                )
            ]
            db.execute("DELETE FROM recipes WHERE id = ?", (row["id"],))
        for name in files:
            (self.media_dir / name).unlink(missing_ok=True)

    def add_media(
        self,
        actor: Actor,
        recipe_id: Any,
        mime: str,
        extension: str,
        source: Path,
        now: datetime,
        step: int | None = None,
    ) -> str:
        """Добавить к рецепту уже загруженный файл."""
        media_id = uuid.uuid4().hex
        filename = f"{media_id}.{extension}"
        target = self.media_dir / filename
        try:
            with self._write() as db:
                row = self._visible("recipes", recipe_id, actor)
                count = db.execute(
                    "SELECT COUNT(*) FROM media WHERE recipe_id = ?", (row["id"],)
                ).fetchone()[0]
                if count >= 30:
                    raise HubError("В одном рецепте не больше 30 файлов")
                size = source.stat().st_size
                source.replace(target)
                self._insert(
                    db,
                    "media",
                    {
                        "id": media_id,
                        "recipe_id": row["id"],
                        "author": actor.user_id,
                        "mime": mime,
                        "filename": filename,
                        "size": size,
                        "created": int(now.timestamp()),
                        "step": step,
                    },
                )
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return media_id

    def _media(self, actor: Actor, media_id: Any) -> tuple[sqlite3.Row, sqlite3.Row]:
        rows = self._rows("SELECT * FROM media WHERE id = ?", media_id)
        if not rows:
            raise NotFound("Файл не найден")
        return rows[0], self._visible("recipes", rows[0]["recipe_id"], actor)

    def media_file(self, actor: Actor, media_id: Any) -> tuple[Path, str]:
        """Путь и тип файла, если рецепт доступен пользователю."""
        media, _ = self._media(actor, media_id)
        return self.media_dir / media["filename"], media["mime"]

    def delete_media(self, actor: Actor, media_id: Any) -> None:
        """Удалить файл: автор файла или автор рецепта."""
        with self._write() as db:
            media, recipe = self._media(actor, media_id)
            if media["author"] != actor.user_id and not self._owns(recipe, actor):
                raise Forbidden("Удалить файл может только тот, кто его добавил")
            db.execute("DELETE FROM media WHERE id = ?", (media_id,))
        (self.media_dir / media["filename"]).unlink(missing_ok=True)

    # --- идеи --------------------------------------------------------------------

    @staticmethod
    def _idea(row: sqlite3.Row) -> dict[str, Any]:
        return {"id": row["id"], "text": row["text"], "created": row["created"]}

    def _own_idea(self, actor: Actor, idea_id: Any) -> sqlite3.Row:
        rows = self._rows(
            "SELECT * FROM ideas WHERE id = ? AND author = ?", idea_id, actor.user_id
        )
        if not rows:
            raise NotFound("Запись не найдена")
        return rows[0]

    def ideas(self, actor: Actor) -> list[dict[str, Any]]:
        """Идеи автора, новые сверху."""
        return [
            self._idea(row)
            for row in self._rows(
                "SELECT * FROM ideas WHERE author = ? ORDER BY created DESC, rowid DESC",
                actor.user_id,
            )
        ]

    def create_idea(
        self, actor: Actor, data: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        """Записать идею."""
        stamp = int(now.timestamp())
        record = {
            "id": uuid.uuid4().hex,
            "author": actor.user_id,
            "text": model.text(data.get("text"), "Идея", 10000, required=True),
            "created": stamp,
            "updated": stamp,
        }
        with self._write() as db:
            self._insert(db, "ideas", record)
        return self._idea(self._own_idea(actor, record["id"]))

    def update_idea(
        self, actor: Actor, idea_id: Any, data: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        """Изменить идею."""
        with self._write() as db:
            row = self._own_idea(actor, idea_id)
            value = model.text(
                data.get("text", row["text"]), "Идея", 10000, required=True
            )
            self._update(
                db,
                "ideas",
                row["id"],
                {"text": value, "updated": int(now.timestamp())},
            )
        return self._idea(self._own_idea(actor, idea_id))

    def delete_idea(self, actor: Actor, idea_id: Any) -> None:
        """Удалить идею."""
        with self._write() as db:
            row = self._own_idea(actor, idea_id)
            db.execute("DELETE FROM ideas WHERE id = ?", (row["id"],))

    # --- кино ----------------------------------------------------------------------

    @staticmethod
    def _film(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "category": row["category"],
            "notes": row["notes"],
            "done": row["done"] is not None,
        }

    def _own_film(self, actor: Actor, record_id: Any) -> sqlite3.Row:
        rows = self._rows(
            "SELECT * FROM films WHERE id = ? AND author = ?", record_id, actor.user_id
        )
        if not rows:
            raise NotFound("Запись не найдена")
        return rows[0]

    def films(self, actor: Actor) -> list[dict[str, Any]]:
        """Личный список: сначала что посмотреть, затем просмотренное."""
        return [
            self._film(row)
            for row in self._rows(
                "SELECT * FROM films WHERE author = ? "
                "ORDER BY done IS NOT NULL, done DESC, created, rowid",
                actor.user_id,
            )
        ]

    @staticmethod
    def _film_values(data: dict[str, Any], now: datetime) -> dict[str, Any]:
        stamp = int(now.timestamp())
        values: dict[str, Any] = {"updated": stamp}
        if "title" in data:
            values["title"] = model.text(data["title"], "Название", 200, required=True)
        if "category" in data:
            values["category"] = model.choice(
                data["category"], "Категория", model.FILM_KINDS
            )
        if "notes" in data:
            values["notes"] = model.text(data["notes"], "Заметка", 4000)
        if "done" in data:
            if not isinstance(data["done"], bool):
                raise HubError("Поле «Просмотрено»: нужно true или false")
            values["done"] = stamp if data["done"] else None
        return values

    def create_film(
        self, actor: Actor, data: dict[str, Any], now: datetime
    ) -> list[dict[str, Any]]:
        """Добавить одно или несколько названий. Повторы не добавляются."""
        titles = model.string_list(data.get("items"), "Что посмотреть")
        if not titles:
            raise HubError("Не указано, что посмотреть")
        ids = []
        with self._write() as db:
            known = {
                (row["category"], row["title"].casefold()): row["id"]
                for row in db.execute(
                    "SELECT * FROM films WHERE author = ? AND done IS NULL",
                    (actor.user_id,),
                )
            }
            for title in titles:
                values = self._film_values(
                    {
                        "title": title,
                        "category": data.get("category"),
                        "notes": data.get("notes"),
                    },
                    now,
                )
                key = (values["category"], values["title"].casefold())
                if key not in known:
                    known[key] = uuid.uuid4().hex
                    self._insert(
                        db,
                        "films",
                        {
                            "id": known[key],
                            "author": actor.user_id,
                            "created": values["updated"],
                            **values,
                        },
                    )
                if known[key] not in ids:
                    ids.append(known[key])
        return [self._film(self._own_film(actor, item)) for item in ids]

    def update_film(
        self, actor: Actor, record_id: Any, data: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        """Изменить запись или отметить просмотренной."""
        with self._write() as db:
            row = self._own_film(actor, record_id)
            values = self._film_values(data, now)
            if values.get("done") and row["done"]:
                values.pop("done")
            self._update(db, "films", row["id"], values)
        return self._film(self._own_film(actor, record_id))

    def delete_film(self, actor: Actor, record_id: Any) -> None:
        """Удалить запись."""
        with self._write() as db:
            row = self._own_film(actor, record_id)
            db.execute("DELETE FROM films WHERE id = ?", (row["id"],))

    # --- покупки -----------------------------------------------------------------

    def _purchase(self, row: sqlite3.Row, actor: Actor) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "list": row["list"],
            "notes": row["notes"],
            "done": row["done"] is not None,
            "visibility": row["visibility"],
            **self._author(row, actor),
        }

    def purchases(self, actor: Actor) -> list[dict[str, Any]]:
        """Сначала нужное в порядке добавления, затем купленное."""
        return [
            self._purchase(row, actor)
            for row in self._rows(
                "SELECT * FROM purchases WHERE author = ? OR visibility = 'all' "
                "ORDER BY done IS NOT NULL, done DESC, created, rowid",
                actor.user_id,
            )
        ]

    @staticmethod
    def _purchase_values(data: dict[str, Any], now: datetime) -> dict[str, Any]:
        stamp = int(now.timestamp())
        values: dict[str, Any] = {"updated": stamp}
        if "title" in data:
            values["title"] = model.text(
                data["title"], "Что купить", 200, required=True
            )
        if "list" in data:
            values["list"] = model.choice(data["list"], "Список", model.LISTS)
        if "notes" in data:
            values["notes"] = model.text(data["notes"], "Заметка", 4000)
        if "done" in data:
            if not isinstance(data["done"], bool):
                raise HubError("Поле «Куплено»: нужно true или false")
            values["done"] = stamp if data["done"] else None
        return values

    def create_purchase(
        self, actor: Actor, data: dict[str, Any], now: datetime
    ) -> list[dict[str, Any]]:
        """Добавить один или несколько товаров. Повторы не добавляются."""
        titles = model.string_list(data.get("items"), "Что купить")
        if not titles:
            raise HubError("Не указано, что купить")
        visibility = model.choice(
            data.get("visibility", "all"), "Кто видит", model.VISIBILITIES
        )
        ids = []
        with self._write() as db:
            for title in titles:
                values = self._purchase_values(
                    {
                        "title": title,
                        "list": data.get("list", "grocery"),
                        "notes": data.get("notes"),
                    },
                    now,
                )
                same = next(
                    (
                        row["id"]
                        for row in db.execute(
                            "SELECT * FROM purchases WHERE list = ? AND done IS NULL "
                            "AND visibility = ? AND (author = ? OR visibility = 'all')",
                            (values["list"], visibility, actor.user_id),
                        )
                        if row["title"].casefold() == values["title"].casefold()
                    ),
                    None,
                )
                record_id = same or uuid.uuid4().hex
                if same is None:
                    self._insert(
                        db,
                        "purchases",
                        {
                            "id": record_id,
                            "author": actor.user_id,
                            "visibility": visibility,
                            "created": values["updated"],
                            **values,
                        },
                    )
                if record_id not in ids:
                    ids.append(record_id)
        return [
            self._purchase(self._visible("purchases", item, actor), actor)
            for item in ids
        ]

    def update_purchase(
        self, actor: Actor, record_id: Any, data: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        """Изменить товар или отметить купленным."""
        with self._write() as db:
            row = self._visible("purchases", record_id, actor)
            values = self._purchase_values(data, now)
            if values.get("done") and row["done"]:
                values.pop("done")
            values["visibility"] = self._new_visibility(row, data, actor)
            self._update(db, "purchases", row["id"], values)
        return self._purchase(self._visible("purchases", record_id, actor), actor)

    def delete_purchase(self, actor: Actor, record_id: Any) -> None:
        """Убрать товар. Из общего списка может убрать любой, кто его видит."""
        with self._write() as db:
            row = self._visible("purchases", record_id, actor)
            db.execute("DELETE FROM purchases WHERE id = ?", (row["id"],))

    # --- станции -------------------------------------------------------------------

    def _station(self, row: sqlite3.Row, actor: Actor) -> dict[str, Any]:
        return {
            "id": row["id"],
            "stop_id": row["stop_id"],
            "name": row["name"],
            "products": json.loads(row["products"]),
            "visibility": row["visibility"],
            **self._author(row, actor),
        }

    def stations(self, actor: Actor) -> list[dict[str, Any]]:
        """Видимые станции в порядке добавления."""
        return [
            self._station(row, actor)
            for row in self._rows(
                "SELECT * FROM stations WHERE author = ? OR visibility = 'all' "
                "ORDER BY created, rowid",
                actor.user_id,
            )
        ]

    @staticmethod
    def _station_values(data: dict[str, Any], now: datetime) -> dict[str, Any]:
        values: dict[str, Any] = {"updated": int(now.timestamp())}
        if "stop_id" in data:
            stop_id = data["stop_id"]
            if isinstance(stop_id, int) and not isinstance(stop_id, bool):
                stop_id = str(stop_id)
            if (
                not isinstance(stop_id, str)
                or not stop_id.isascii()
                or not stop_id.isdigit()
                or not 5 <= len(stop_id) <= 15
            ):
                raise HubError("Станция не выбрана")
            values["stop_id"] = stop_id
        if "name" in data:
            values["name"] = model.text(data["name"], "Название", 200, required=True)
        if "products" in data:
            values["products"] = _dump(model.products(data["products"]))
        return values

    def create_station(
        self, actor: Actor, data: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        """Добавить станцию. По умолчанию её видят все."""
        if len(self.stations(actor)) >= 20:
            raise HubError("Не больше 20 станций")
        record = {
            "id": uuid.uuid4().hex,
            "author": actor.user_id,
            "visibility": model.choice(
                data.get("visibility", "all"), "Кто видит", model.VISIBILITIES
            ),
            "created": int(now.timestamp()),
            **self._station_values(
                {
                    "stop_id": None,
                    "name": None,
                    "products": list(model.PRODUCTS),
                    **data,
                },
                now,
            ),
        }
        with self._write() as db:
            self._insert(db, "stations", record)
        return self._station(self._visible("stations", record["id"], actor), actor)

    def update_station(
        self, actor: Actor, record_id: Any, data: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        """Изменить название, виды транспорта или видимость."""
        with self._write() as db:
            row = self._visible("stations", record_id, actor)
            values = self._station_values(data, now)
            values["visibility"] = self._new_visibility(row, data, actor)
            self._update(db, "stations", row["id"], values)
        return self._station(self._visible("stations", record_id, actor), actor)

    def delete_station(self, actor: Actor, record_id: Any) -> None:
        """Удалить станцию."""
        with self._write() as db:
            row = self._visible("stations", record_id, actor)
            if not self._owns(row, actor):
                raise Forbidden("Удалить запись может только её автор")
            db.execute("DELETE FROM stations WHERE id = ?", (row["id"],))

    # --- личные настройки ------------------------------------------------------------

    def settings(self, actor: Actor) -> dict[str, Any]:
        """Меню и любимая станция. None в меню значит «как задумано»."""
        saved = {
            row["key"]: json.loads(row["value"])
            for row in self._rows(
                "SELECT key, value FROM settings WHERE user = ?", actor.user_id
            )
        }
        return {
            "menu": model.menu(saved["menu"]) if saved.get("menu") else None,
            "home_station": saved.get("home_station"),
        }

    def update_settings(self, actor: Actor, data: dict[str, Any]) -> dict[str, Any]:
        """Сохранить личные настройки, другие люди их не видят."""
        values: dict[str, Any] = {}
        if "menu" in data:
            values["menu"] = model.menu(data["menu"]) if data["menu"] else None
        if "home_station" in data:
            station = data["home_station"]
            if station is not None:
                self._visible("stations", station, actor)
            values["home_station"] = station
        with self._write() as db:
            for key, value in values.items():
                db.execute(
                    "INSERT OR REPLACE INTO settings (user, key, value) "
                    "VALUES (?, ?, ?)",
                    (actor.user_id, key, _dump(value)),
                )
        return self.settings(actor)

    # --- подписки ------------------------------------------------------------------

    @staticmethod
    def _subscription(row: sqlite3.Row, now: datetime) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "amount": row["cents"] / 100,
            "currency": row["currency"],
            "period": row["period"],
            "next_payment": model.next_payment(
                date.fromisoformat(row["anchor"]), row["period"], now.date()
            ).isoformat(),
            "notes": row["notes"],
        }

    def subscriptions(self, actor: Actor, now: datetime) -> dict[str, Any]:
        """Подписки от ближайшей оплаты к самой дальней и общая сумма."""
        self._admin(actor)
        rows = self._rows("SELECT * FROM subscriptions")
        items = [self._subscription(row, now) for row in rows]
        items.sort(key=lambda item: (item["next_payment"], item["name"].casefold()))
        yearly: dict[str, int] = {}
        for row in rows:
            yearly[row["currency"]] = yearly.get(
                row["currency"], 0
            ) + model.yearly_cents(row["cents"], row["period"])
        return {
            "items": items,
            "totals": [
                {
                    "currency": currency,
                    "month": round(total / 1200, 2),
                    "year": total / 100,
                }
                for currency, total in sorted(yearly.items())
            ],
        }

    def _subscription_row(self, record_id: Any) -> sqlite3.Row:
        rows = self._rows("SELECT * FROM subscriptions WHERE id = ?", record_id)
        if not rows:
            raise NotFound("Запись не найдена")
        return rows[0]

    def _subscription_values(
        self, data: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        values: dict[str, Any] = {"updated": int(now.timestamp())}
        if "name" in data:
            values["name"] = model.text(data["name"], "Название", 200, required=True)
        if "amount" in data:
            values["cents"] = model.cents(data["amount"])
        if "currency" in data:
            currency = model.text(
                data["currency"] or self.currency, "Валюта", 3
            ).upper()
            if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
                raise HubError("Поле «Валюта»: нужен код из трёх букв, например EUR")
            values["currency"] = currency
        if "period" in data:
            values["period"] = model.choice(data["period"], "Период", model.PERIODS)
        if "next_payment" in data:
            values["anchor"] = model.parse_date(
                data["next_payment"], "Дата оплаты"
            ).isoformat()
        if "notes" in data:
            values["notes"] = model.text(data["notes"], "Заметка", 4000)
        return values

    def create_subscription(
        self, actor: Actor, data: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        """Добавить подписку."""
        self._admin(actor)
        record = {
            "id": uuid.uuid4().hex,
            "author": actor.user_id,
            "created": int(now.timestamp()),
            **self._subscription_values(
                {
                    "name": None,
                    "amount": None,
                    "currency": None,
                    "period": "monthly",
                    "next_payment": None,
                    "notes": "",
                    **data,
                },
                now,
            ),
        }
        with self._write() as db:
            self._insert(db, "subscriptions", record)
        return self._subscription(self._subscription_row(record["id"]), now)

    def update_subscription(
        self, actor: Actor, record_id: Any, data: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        """Изменить подписку."""
        self._admin(actor)
        with self._write() as db:
            row = self._subscription_row(record_id)
            values = self._subscription_values(data, now)
            # Дата не менялась: сохраняем исходное число месяца
            if values.get("anchor") == self._subscription(row, now)["next_payment"]:
                values.pop("anchor")
            self._update(db, "subscriptions", row["id"], values)
        return self._subscription(self._subscription_row(record_id), now)

    def delete_subscription(self, actor: Actor, record_id: Any) -> None:
        """Удалить подписку."""
        self._admin(actor)
        with self._write() as db:
            row = self._subscription_row(record_id)
            db.execute("DELETE FROM subscriptions WHERE id = ?", (row["id"],))

    # --- общее -----------------------------------------------------------------------

    @staticmethod
    def _insert(db: sqlite3.Connection, table: str, values: dict[str, Any]) -> None:
        db.execute(
            f"INSERT INTO {table} ({', '.join(values)}) "
            f"VALUES ({', '.join('?' * len(values))})",
            tuple(values.values()),
        )

    @staticmethod
    def _update(
        db: sqlite3.Connection, table: str, record_id: str, values: dict[str, Any]
    ) -> None:
        fields = ", ".join(f"{key} = ?" for key in values)
        db.execute(
            f"UPDATE {table} SET {fields} WHERE id = ?", (*values.values(), record_id)
        )


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)
