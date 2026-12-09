"""SQLite storage for the meal planner: one file, no ORM, no migrations server."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import date, timedelta
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS recipes (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT    NOT NULL,
    servings      INTEGER,
    minutes       INTEGER,
    calories      INTEGER,
    calories_source TEXT  NOT NULL DEFAULT '',
    favorite      INTEGER NOT NULL DEFAULT 0,
    ingredients   TEXT    NOT NULL DEFAULT '[]',
    steps         TEXT    NOT NULL DEFAULT '[]',
    notes         TEXT    NOT NULL DEFAULT '',
    image_file    TEXT    NOT NULL DEFAULT '',
    image_source  TEXT    NOT NULL DEFAULT '',
    image_credit  TEXT    NOT NULL DEFAULT '',
    image_license TEXT    NOT NULL DEFAULT '',
    image_query   TEXT    NOT NULL DEFAULT '',
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS plan_entries (
    date       TEXT    NOT NULL,
    slot       TEXT    NOT NULL,
    position   INTEGER NOT NULL DEFAULT 0,
    kind       TEXT    NOT NULL DEFAULT 'recipe',
    recipe_id  INTEGER REFERENCES recipes(id) ON DELETE CASCADE,
    label      TEXT    NOT NULL DEFAULT '',
    servings   INTEGER,
    updated_at TEXT    NOT NULL,
    PRIMARY KEY (date, slot, position)
);

CREATE TABLE IF NOT EXISTS recurring (
    weekday    INTEGER NOT NULL,
    slot       TEXT    NOT NULL,
    kind       TEXT    NOT NULL DEFAULT 'recipe',
    recipe_id  INTEGER REFERENCES recipes(id) ON DELETE CASCADE,
    label      TEXT    NOT NULL DEFAULT '',
    servings   INTEGER,
    updated_at TEXT    NOT NULL,
    PRIMARY KEY (weekday, slot)
);

CREATE TABLE IF NOT EXISTS settings (
    key        TEXT NOT NULL PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_recipes_name ON recipes (name COLLATE NOCASE);
"""

RECIPE_COLUMNS = {
    "minutes": "INTEGER",
    "calories": "INTEGER",
    "calories_source": "TEXT NOT NULL DEFAULT ''",
    "favorite": "INTEGER NOT NULL DEFAULT 0",
    "image_file": "TEXT NOT NULL DEFAULT ''",
    "image_source": "TEXT NOT NULL DEFAULT ''",
    "image_credit": "TEXT NOT NULL DEFAULT ''",
    "image_license": "TEXT NOT NULL DEFAULT ''",
    "image_query": "TEXT NOT NULL DEFAULT ''",
}


def utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _loads(value: str, fallback: Any) -> Any:
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


class Store:
    def __init__(self, path: str) -> None:
        self.path = path

    # -- plumbing ---------------------------------------------------------

    def connect(self) -> sqlite3.Connection:
        directory = os.path.dirname(os.path.abspath(self.path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=8000")
        return conn

    @contextmanager
    def session(self) -> Iterator[sqlite3.Connection]:
        with closing(self.connect()) as conn:
            with conn:
                yield conn

    def init(self) -> None:
        with self.session() as conn:
            conn.executescript(SCHEMA)
            self._migrate(conn)

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """Bring an older database file up to date without losing rows."""
        existing = _columns(conn, "recipes")
        for column, ddl in RECIPE_COLUMNS.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE recipes ADD COLUMN {column} {ddl}")

        plan_columns = _columns(conn, "plan_entries")
        if plan_columns and "kind" not in plan_columns:
            conn.executescript(
                """
                ALTER TABLE plan_entries RENAME TO plan_entries_old;
                CREATE TABLE plan_entries (
                    date       TEXT    NOT NULL,
                    slot       TEXT    NOT NULL,
                    position   INTEGER NOT NULL DEFAULT 0,
                    kind       TEXT    NOT NULL DEFAULT 'recipe',
                    recipe_id  INTEGER REFERENCES recipes(id) ON DELETE CASCADE,
                    label      TEXT    NOT NULL DEFAULT '',
                    servings   INTEGER,
                    updated_at TEXT    NOT NULL,
                    PRIMARY KEY (date, slot, position)
                );
                INSERT INTO plan_entries (date, slot, position, kind, recipe_id, servings, updated_at)
                    SELECT date, slot, 0, 'recipe', recipe_id, servings, updated_at
                    FROM plan_entries_old;
                DROP TABLE plan_entries_old;
                """
            )

        plan_columns = _columns(conn, "plan_entries")
        if plan_columns and "position" not in plan_columns:
            conn.executescript(
                """
                ALTER TABLE plan_entries RENAME TO plan_entries_old;
                CREATE TABLE plan_entries (
                    date       TEXT    NOT NULL,
                    slot       TEXT    NOT NULL,
                    position   INTEGER NOT NULL DEFAULT 0,
                    kind       TEXT    NOT NULL DEFAULT 'recipe',
                    recipe_id  INTEGER REFERENCES recipes(id) ON DELETE CASCADE,
                    label      TEXT    NOT NULL DEFAULT '',
                    servings   INTEGER,
                    updated_at TEXT    NOT NULL,
                    PRIMARY KEY (date, slot, position)
                );
                INSERT INTO plan_entries
                    (date, slot, position, kind, recipe_id, label, servings, updated_at)
                    SELECT date, slot, 0, kind, recipe_id, label, servings, updated_at
                    FROM plan_entries_old;
                DROP TABLE plan_entries_old;
                """
            )

    # -- recipes ----------------------------------------------------------

    @staticmethod
    def _image(row: sqlite3.Row) -> dict | None:
        if not row["image_file"]:
            return None
        return {
            "url": f"/api/recipes/{row['id']}/image",
            "source": row["image_source"],
            "credit": row["image_credit"],
            "license": row["image_license"],
            "query": row["image_query"],
        }

    @classmethod
    def _recipe(cls, row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "name": row["name"],
            "servings": row["servings"],
            "minutes": row["minutes"],
            "calories": row["calories"],
            "calories_source": row["calories_source"],
            "favorite": bool(row["favorite"]),
            "ingredients": _loads(row["ingredients"], []),
            "steps": _loads(row["steps"], []),
            "notes": row["notes"] or "",
            "image": cls._image(row),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_recipes(
        self,
        query: str = "",
        max_minutes: int | None = None,
        favorites_only: bool = False,
        missing_calories: bool = False,
    ) -> list[dict]:
        sql = "SELECT * FROM recipes"
        clauses: list[str] = []
        params: list[Any] = []

        if query:
            like = f"%{query.strip()}%"
            clauses.append(
                "(name LIKE ? COLLATE NOCASE OR ingredients LIKE ? COLLATE NOCASE)"
            )
            params.extend([like, like])
        if favorites_only:
            clauses.append("favorite = 1")
        if max_minutes:
            clauses.append("minutes IS NOT NULL AND minutes <= ?")
            params.append(int(max_minutes))
        if missing_calories:
            clauses.append("calories IS NULL")

        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY name COLLATE NOCASE"

        with self.session() as conn:
            return [self._recipe(row) for row in conn.execute(sql, params)]

    def get_recipe(self, recipe_id: int) -> dict | None:
        with self.session() as conn:
            row = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
        return self._recipe(row) if row else None

    def find_by_name(self, name: str) -> list[dict]:
        with self.session() as conn:
            rows = conn.execute(
                "SELECT * FROM recipes WHERE name = ? COLLATE NOCASE ORDER BY name",
                (name.strip(),),
            ).fetchall()
            if not rows:
                rows = conn.execute(
                    "SELECT * FROM recipes WHERE name LIKE ? COLLATE NOCASE ORDER BY name",
                    (f"%{name.strip()}%",),
                ).fetchall()
        return [self._recipe(row) for row in rows]

    def create_recipe(self, data: dict) -> dict:
        now = utc_now()
        with self.session() as conn:
            cursor = conn.execute(
                "INSERT INTO recipes (name, servings, minutes, calories, calories_source,"
                " favorite, ingredients, steps, notes, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    data["name"],
                    data.get("servings"),
                    data.get("minutes"),
                    data.get("calories"),
                    data.get("calories_source") or "",
                    1 if data.get("favorite") else 0,
                    json.dumps(data.get("ingredients") or [], ensure_ascii=False),
                    json.dumps(data.get("steps") or [], ensure_ascii=False),
                    data.get("notes") or "",
                    now,
                    now,
                ),
            )
            recipe_id = int(cursor.lastrowid)
        created = self.get_recipe(recipe_id)
        assert created is not None
        return created

    def update_recipe(self, recipe_id: int, data: dict) -> dict | None:
        current = self.get_recipe(recipe_id)
        if current is None:
            return None
        # The caller passes a complete payload, so None is a real value here:
        # it clears the field. Do not filter it out.
        merged = {**current, **data}
        with self.session() as conn:
            conn.execute(
                "UPDATE recipes SET name = ?, servings = ?, minutes = ?, calories = ?,"
                " calories_source = ?, favorite = ?, ingredients = ?, steps = ?,"
                " notes = ?, updated_at = ? WHERE id = ?",
                (
                    merged["name"],
                    merged.get("servings"),
                    merged.get("minutes"),
                    merged.get("calories"),
                    merged.get("calories_source") or "",
                    1 if merged.get("favorite") else 0,
                    json.dumps(merged.get("ingredients") or [], ensure_ascii=False),
                    json.dumps(merged.get("steps") or [], ensure_ascii=False),
                    merged.get("notes") or "",
                    utc_now(),
                    recipe_id,
                ),
            )
        return self.get_recipe(recipe_id)

    def delete_recipe(self, recipe_id: int) -> dict | None:
        recipe = self.get_recipe(recipe_id)
        if recipe is None:
            return None
        with self.session() as conn:
            conn.execute("DELETE FROM recipes WHERE id = ?", (recipe_id,))
        return recipe

    def set_image(self, recipe_id: int, image: dict) -> None:
        with self.session() as conn:
            conn.execute(
                "UPDATE recipes SET image_file = ?, image_source = ?, image_credit = ?,"
                " image_license = ?, image_query = ?, updated_at = ? WHERE id = ?",
                (
                    image.get("file", ""),
                    image.get("source", ""),
                    image.get("credit", ""),
                    image.get("license", ""),
                    image.get("query", ""),
                    utc_now(),
                    recipe_id,
                ),
            )

    def image_file(self, recipe_id: int) -> str:
        with self.session() as conn:
            row = conn.execute(
                "SELECT image_file FROM recipes WHERE id = ?", (recipe_id,)
            ).fetchone()
        return row["image_file"] if row else ""

    # -- plan -------------------------------------------------------------

    def list_plan(self, start: str, end: str) -> list[dict]:
        with self.session() as conn:
            rows = conn.execute(
                "SELECT p.date, p.slot, p.position, p.kind, p.recipe_id, p.label, p.servings,"
                "       r.name AS recipe_name"
                " FROM plan_entries p LEFT JOIN recipes r ON r.id = p.recipe_id"
                " WHERE p.date BETWEEN ? AND ?"
                " ORDER BY p.date, p.slot, p.position",
                (start, end),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_recurring(self) -> list[dict]:
        with self.session() as conn:
            rows = conn.execute(
                "SELECT w.weekday, w.slot, w.kind, w.recipe_id, w.label, w.servings,"
                "       r.name AS recipe_name"
                " FROM recurring w LEFT JOIN recipes r ON r.id = w.recipe_id"
                " ORDER BY w.weekday, w.slot"
            ).fetchall()
        return [dict(row) for row in rows]

    def export_plan(self) -> list[dict]:
        """Every explicit plan row, for backups: no date window, no rules."""
        with self.session() as conn:
            rows = conn.execute(
                "SELECT p.date, p.slot, p.position, p.kind, p.recipe_id, p.label,"
                "       p.servings, r.name AS recipe_name"
                " FROM plan_entries p LEFT JOIN recipes r ON r.id = p.recipe_id"
                " ORDER BY p.date, p.slot, p.position"
            ).fetchall()
        return [
            {
                "date": row["date"],
                "slot": row["slot"],
                "position": row["position"],
                "kind": row["kind"],
                "recipe_id": row["recipe_id"],
                "recipe": row["recipe_name"] or "",
                "label": row["label"],
                "servings": row["servings"],
            }
            for row in rows
        ]

    def set_recurring(
        self,
        weekday: int,
        slot: str,
        kind: str,
        recipe_id: int | None,
        label: str,
        servings: int | None,
    ) -> dict:
        with self.session() as conn:
            conn.execute(
                "INSERT INTO recurring (weekday, slot, kind, recipe_id, label, servings, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (weekday, slot) DO UPDATE SET"
                " kind = excluded.kind, recipe_id = excluded.recipe_id,"
                " label = excluded.label, servings = excluded.servings,"
                " updated_at = excluded.updated_at",
                (weekday, slot, kind, recipe_id, label, servings, utc_now()),
            )
        return {"weekday": weekday, "slot": slot, "kind": kind,
                "recipe_id": recipe_id, "label": label, "servings": servings}

    def delete_recurring(self, weekday: int, slot: str) -> bool:
        with self.session() as conn:
            cursor = conn.execute(
                "DELETE FROM recurring WHERE weekday = ? AND slot = ?", (weekday, slot)
            )
        return cursor.rowcount > 0

    def resolved_plan(
        self, start: str, end: str, slots: list[str], positions: int = 2
    ) -> list[dict]:
        """Explicit day entries, with weekly defaults filling the first dish."""
        explicit = {
            (row["date"], row["slot"], row["position"]): row
            for row in self.list_plan(start, end)
        }
        recurring_rows = self.list_recurring()
        rules = {(row["weekday"], row["slot"]): row for row in recurring_rows}
        has_rule = {(row["weekday"], row["slot"]) for row in recurring_rows}

        first = date.fromisoformat(start)
        last = date.fromisoformat(end)
        entries: list[dict] = []
        cursor = first
        while cursor <= last:
            iso = cursor.isoformat()
            for slot in slots:
                for position in range(max(1, positions)):
                    explicit_row = explicit.get((iso, slot, position))
                    if explicit_row:
                        entry = dict(explicit_row, source="plan")
                    elif position == 0 and (cursor.weekday(), slot) in rules:
                        rule = rules[(cursor.weekday(), slot)]
                        entry = {
                            "date": iso,
                            "slot": slot,
                            "position": 0,
                            "kind": rule["kind"],
                            "recipe_id": rule["recipe_id"],
                            "recipe_name": rule["recipe_name"],
                            "label": rule["label"],
                            "servings": rule["servings"],
                            "source": "recurring",
                        }
                    else:
                        continue
                    entry["has_rule"] = (cursor.weekday(), slot) in has_rule
                    entries.append(entry)
            cursor += timedelta(days=1)
        return entries

    def all_planned(
        self, start: str, end: str, slots: list[str], positions: int = 2
    ) -> list[dict]:
        return [
            {
                "date": entry["date"],
                "slot": entry["slot"],
                "position": entry["position"],
                "kind": entry["kind"],
                "recipe": entry.get("recipe_name") or "",
                "label": entry["label"],
                "servings": entry["servings"],
                "source": entry["source"],
            }
            for entry in self.resolved_plan(start, end, slots, positions)
        ]

    def assign(
        self,
        day: str,
        slot: str,
        kind: str,
        recipe_id: int | None,
        label: str,
        servings: int | None,
        position: int = 0,
    ) -> dict:
        with self.session() as conn:
            conn.execute(
                "INSERT INTO plan_entries"
                " (date, slot, position, kind, recipe_id, label, servings, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (date, slot, position) DO UPDATE SET"
                " kind = excluded.kind, recipe_id = excluded.recipe_id,"
                " label = excluded.label, servings = excluded.servings,"
                " updated_at = excluded.updated_at",
                (day, slot, position, kind, recipe_id, label, servings, utc_now()),
            )
        return {"date": day, "slot": slot, "position": position, "kind": kind,
                "recipe_id": recipe_id, "label": label, "servings": servings, "source": "plan"}

    def clear(self, day: str, slot: str) -> bool:
        with self.session() as conn:
            cursor = conn.execute(
                "DELETE FROM plan_entries WHERE date = ? AND slot = ?", (day, slot)
            )
        return cursor.rowcount > 0

    def clear_position(self, day: str, slot: str, position: int) -> bool:
        with self.session() as conn:
            cursor = conn.execute(
                "DELETE FROM plan_entries WHERE date = ? AND slot = ? AND position = ?",
                (day, slot, position),
            )
        return cursor.rowcount > 0

    # -- settings (password, cookie secret) -------------------------------

    def get_setting(self, key: str, default: str = "") -> str:
        with self.session() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.session() as conn:
            conn.execute(
                "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT (key) DO UPDATE SET"
                " value = excluded.value, updated_at = excluded.updated_at",
                (key, value, utc_now()),
            )

    def delete_setting(self, key: str) -> None:
        with self.session() as conn:
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))

    def wipe_content(self) -> None:
        """Remove recipes and plans, keeping settings and the password."""
        with self.session() as conn:
            conn.execute("DELETE FROM plan_entries")
            conn.execute("DELETE FROM recurring")
            conn.execute("DELETE FROM recipes")
