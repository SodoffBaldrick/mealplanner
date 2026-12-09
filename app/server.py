#!/usr/bin/env python3
"""Meal Planner - a small, dependency-free meal planning server.

Path layout (all overridable, container defaults shown):

    /config/config.toml   optional config, auto-created on first run
    /data/meals.db        the whole database, one SQLite file
    /data/images/         saved recipe photos
    /                     the UI and the JSON API

Run locally for testing:

    python app/server.py
"""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import sys
import threading
import time
import traceback
import tomllib
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

sys.path.insert(0, str(BASE_DIR))

import images  # noqa: E402
from db import Store  # noqa: E402
from tidy import clean_ingredient, clean_step, split_lines, tidy_text  # noqa: E402

VERSION = "1.1.0"
BUILD = (os.environ.get("MEALPLANNER_BUILD") or "dev").strip() or "dev"
MIN_DAYS = 7
MAX_DAYS = 21
MAX_MEALS = 2
SESSION_COOKIE = "mp_session"
SESSION_SECONDS = 30 * 24 * 3600
PBKDF2_ROUNDS = 200_000
MIN_PASSWORD = 4
LOGIN_ATTEMPTS = 5
LOGIN_WINDOW = 300

PUBLIC_PATHS = {
    "/login",
    "/api/health",
    "/api/auth/status",
    "/api/auth/login",
    "/api/auth/logout",
}
PUBLIC_PREFIXES = ("/static/", "/icon-", "/apple-touch-icon", "/favicon", "/manifest.webmanifest")

WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

CONFIG_HEADER = """\
# Meal Planner configuration. Restart the container after editing.
# Environment variables win over this file.

# Where the single SQLite file lives. Photos are saved next to it in images/.
# Mount this path as a volume.
"""

CONFIG_BODY = """
# Listen address. 0.0.0.0 makes the container reachable from the host.
host = "0.0.0.0"
port = 9019

# How far ahead you can plan, starting today (7-21).
# Also adjustable in Settings; the stored setting wins.
planning_days = 14

# Meal slots shown per day, in order. Dinner only by default.
slots = ["dinner"]

# Portions to assume when a recipe does not say.
default_servings = 2

# How many daily backups to keep in data/backups.
backup_keep = 7
"""


def _toml_string(value: str) -> str:
    # Literal strings need no escaping, which keeps Windows paths readable.
    if "'" not in value:
        return f"'{value}'"
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def default_config_text(database: str) -> str:
    return f"{CONFIG_HEADER}database = {_toml_string(database)}\n{CONFIG_BODY}"


def _defaults() -> dict:
    # In the container /data exists (the Dockerfile creates it); locally it does
    # not, so a plain `python app/server.py` writes beside the project instead.
    in_container = Path("/data").is_dir()
    return {
        "database": "/data/meals.db" if in_container else str(BASE_DIR.parent / "data" / "meals.db"),
        "host": "0.0.0.0",
        "port": 9019,
        "planning_days": 14,
        "slots": ["dinner"],
        "default_servings": 2,
        "backup_keep": 7,
    }


class Config:
    def __init__(self, values: dict) -> None:
        self.database = str(values["database"])
        self.host = str(values["host"])
        self.port = int(values["port"])
        self.planning_days = max(MIN_DAYS, min(MAX_DAYS, int(values["planning_days"])))
        self.slots = [str(s).strip().lower() for s in values["slots"] if str(s).strip()]
        self.default_servings = int(values["default_servings"])
        self.backup_keep = max(1, min(90, int(values.get("backup_keep", 7))))

    @property
    def data_dir(self) -> Path:
        return Path(self.database).resolve().parent

    @property
    def image_dir(self) -> Path:
        return self.data_dir / "images"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"


def load_config() -> Config:
    values = _defaults()
    candidates = [
        os.environ.get("MEALPLANNER_CONFIG"),
        "/config/config.toml",
        str(BASE_DIR.parent / "config" / "config.toml"),
    ]
    config_path = next((Path(c) for c in candidates if c and Path(c).is_file()), None)

    if config_path is None:
        explicit = os.environ.get("MEALPLANNER_CONFIG")
        target = Path(explicit) if explicit else Path(
            candidates[1] if not os.name == "nt" else candidates[2]
        )
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(default_config_text(values["database"]), encoding="utf-8")
            config_path = target
            print(f"[mealplanner] wrote default config to {target}")
        except OSError as exc:
            print(f"[mealplanner] could not write default config: {exc}", file=sys.stderr)

    if config_path is not None:
        try:
            with config_path.open("rb") as handle:
                loaded = tomllib.load(handle)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            print(f"[mealplanner] ignoring {config_path}: {exc}", file=sys.stderr)
        else:
            for key, value in loaded.items():
                if key in values:
                    values[key] = value

    for key, env_name in {
        "database": "MEALPLANNER_DB",
        "host": "MEALPLANNER_HOST",
        "port": "MEALPLANNER_PORT",
        "planning_days": "MEALPLANNER_PLANNING_DAYS",
    }.items():
        if env_name in os.environ:
            values[key] = os.environ[env_name]

    return Config(values)


def human_date(iso: str) -> str:
    day = date.fromisoformat(iso)
    return f"{WEEKDAY_NAMES[day.weekday()]} {day.day} {MONTHS[day.month - 1]} {day.year}"


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class Throttle:
    """Slow down password guessing: N failures per window, per client address."""

    def __init__(self, limit: int = LOGIN_ATTEMPTS, window: int = LOGIN_WINDOW) -> None:
        self.limit = limit
        self.window = window
        self.failures: dict[str, list[float]] = {}

    def _recent(self, key: str) -> list[float]:
        now = time.time()
        recent = [stamp for stamp in self.failures.get(key, []) if now - stamp < self.window]
        if recent:
            self.failures[key] = recent
        else:
            self.failures.pop(key, None)
        return recent

    def blocked_for(self, key: str) -> int:
        recent = self._recent(key)
        if len(recent) < self.limit:
            return 0
        return max(1, int(self.window - (time.time() - recent[0])))

    def record(self, key: str) -> None:
        self.failures.setdefault(key, []).append(time.time())
        self._recent(key)

    def clear(self, key: str) -> None:
        self.failures.pop(key, None)


def _as_int(value, field: str, minimum: int = 0) -> int | None:
    if value in (None, ""):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ApiError(400, f"{field} must be a number")
    if number < minimum:
        raise ApiError(400, f"{field} must be at least {minimum}")
    return number


def _as_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


class App:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.store = Store(config.database)
        self.store.init()
        self.throttle = Throttle()
        config.image_dir.mkdir(parents=True, exist_ok=True)

    # -- auth -------------------------------------------------------------

    def password_hash(self) -> str:
        return self.store.get_setting("password_hash")

    def auth_enabled(self) -> bool:
        return bool(self.password_hash())

    def _cookie_secret(self) -> str:
        secret = self.store.get_setting("cookie_secret")
        if not secret:
            secret = secrets.token_hex(32)
            self.store.set_setting("cookie_secret", secret)
        return secret

    def set_password(self, password: str) -> None:
        password = password or ""
        if len(password) < MIN_PASSWORD:
            raise ApiError(400, f"password must be at least {MIN_PASSWORD} characters")
        salt = secrets.token_hex(16)
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), PBKDF2_ROUNDS
        ).hex()
        self.store.set_setting("password_hash", f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt}${digest}")
        # A new password logs every existing session out.
        self.store.set_setting("cookie_secret", secrets.token_hex(32))

    def check_password(self, password: str) -> bool:
        stored = self.password_hash()
        if not stored:
            return False
        try:
            algorithm, rounds, salt, digest = stored.split("$")
        except ValueError:
            return False
        if algorithm != "pbkdf2_sha256":
            return False
        candidate = hashlib.pbkdf2_hmac(
            "sha256", (password or "").encode("utf-8"), salt.encode("utf-8"), int(rounds)
        ).hex()
        return hmac.compare_digest(candidate, digest)

    def clear_password(self) -> None:
        self.store.delete_setting("password_hash")
        self.store.set_setting("cookie_secret", secrets.token_hex(32))

    def make_session(self) -> str:
        expiry = int(time.time()) + SESSION_SECONDS
        signature = hmac.new(
            self._cookie_secret().encode("utf-8"), f"v1|{expiry}".encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return f"v1|{expiry}|{signature}"

    def session_valid(self, value: str) -> bool:
        try:
            version, expiry, signature = (value or "").split("|")
        except ValueError:
            return False
        if version != "v1" or not expiry.isdigit():
            return False
        if int(expiry) < time.time():
            return False
        expected = hmac.new(
            self._cookie_secret().encode("utf-8"), f"v1|{expiry}".encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(signature, expected)

    # -- helpers ----------------------------------------------------------

    # -- window -----------------------------------------------------------

    @property
    def planning_days(self) -> int:
        """A setting beats the config file, so the window can change without a restart."""
        stored = self.store.get_setting("planning_days")
        if stored.isdigit():
            return max(MIN_DAYS, min(MAX_DAYS, int(stored)))
        return self.config.planning_days

    def set_planning_days(self, days) -> int:
        value = _as_int(days, "planning_days", MIN_DAYS)
        if value is None or value > MAX_DAYS:
            raise ApiError(400, f"planning_days must be between {MIN_DAYS} and {MAX_DAYS}")
        self.store.set_setting("planning_days", str(value))
        return value

    def window(self) -> tuple[date, date]:
        today = date.today()
        return today, today + timedelta(days=self.planning_days - 1)

    def _check_date(self, raw) -> str:
        try:
            day = date.fromisoformat(str(raw))
        except (TypeError, ValueError):
            raise ApiError(400, "date must be an ISO date, e.g. 2026-12-24")
        start, end = self.window()
        if not (start <= day <= end):
            raise ApiError(
                400,
                f"{day.isoformat()} is outside the planning window "
                f"({start.isoformat()} to {end.isoformat()})",
            )
        return day.isoformat()

    def _check_slot(self, raw) -> str:
        slot = str(raw or "").strip().lower()
        if slot not in self.config.slots:
            raise ApiError(400, f"slot must be one of: {', '.join(self.config.slots)}")
        return slot

    def _check_weekday(self, raw) -> int:
        if isinstance(raw, str) and raw.strip().isdigit():
            day = int(raw)
        elif isinstance(raw, str) and raw.strip().capitalize() in WEEKDAY_NAMES:
            day = WEEKDAY_NAMES.index(raw.strip().capitalize())
        else:
            day = int(raw) if isinstance(raw, int) else -1
        if not 0 <= day <= 6:
            raise ApiError(400, "weekday must be 0-6 (0 = Monday) or a day name")
        return day

    def _clean_list(self, value, kind: str) -> list[str]:
        cleaner = clean_ingredient if kind == "ingredients" else clean_step
        return [cleaned for cleaned in (cleaner(line) for line in split_lines(value)) if cleaned]

    def _recipe_payload(self, body: dict, base: dict | None = None, partial: bool = False) -> dict:
        payload: dict = dict(base or {})

        text = body.get("text")
        if isinstance(text, str) and text.strip():
            tidied = tidy_text(text)
            payload.setdefault("name", tidied["name"])
            payload.setdefault("servings", tidied["servings"])
            payload.setdefault("ingredients", tidied["ingredients"])
            payload.setdefault("steps", tidied["steps"])

        if "name" in body or not partial:
            payload["name"] = str(body.get("name") or payload.get("name") or "").strip()
        if "notes" in body:
            payload["notes"] = str(body.get("notes") or "")

        for field, minimum in (("servings", 1), ("minutes", 0), ("calories", 0)):
            if field in body:
                payload[field] = _as_int(body[field], field, minimum)

        if "calories_source" in body or "caloriesEstimated" in body:
            source = body.get("calories_source")
            if source is None:
                source = "estimated" if _as_bool(body.get("caloriesEstimated")) else "manual"
            source = str(source).strip().lower()
            if source not in ("", "manual", "estimated"):
                raise ApiError(400, "calories_source must be 'manual' or 'estimated'")
            payload["calories_source"] = source

        if "favorite" in body:
            payload["favorite"] = _as_bool(body["favorite"])

        if "ingredients" in body:
            payload["ingredients"] = self._clean_list(body["ingredients"], "ingredients")
        if "steps" in body:
            payload["steps"] = self._clean_list(body["steps"], "steps")

        payload.setdefault("notes", "")
        payload.setdefault("favorite", False)
        payload.setdefault("minutes", None)
        payload.setdefault("calories", None)
        payload.setdefault("calories_source", "")
        payload.setdefault("servings", self.config.default_servings)

        # Keep the two in step: no number means no provenance, a number without
        # provenance is something a human typed.
        if not payload.get("calories"):
            payload["calories"] = None
            payload["calories_source"] = ""
        elif not payload.get("calories_source"):
            payload["calories_source"] = "manual"

        if not payload.get("name"):
            raise ApiError(400, "name is required (or include a title line in text)")
        if not payload.get("ingredients") and not payload.get("steps"):
            raise ApiError(400, "give ingredients, steps, or text to tidy")
        return payload

    def _resolve_recipe(self, body: dict) -> dict:
        raw_id = body.get("recipe_id", body.get("recipeId", body.get("id")))
        if raw_id not in (None, ""):
            try:
                recipe = self.store.get_recipe(int(raw_id))
            except (TypeError, ValueError):
                raise ApiError(400, "recipe_id must be a number")
            if recipe is None:
                raise ApiError(404, f"no recipe with id {raw_id}")
            return recipe

        name = body.get("recipe", body.get("recipe_name", body.get("recipeName")))
        if not name:
            raise ApiError(400, "give recipe_id or recipe (name)")
        matches = self.store.find_by_name(str(name))
        if not matches:
            raise ApiError(404, f"no recipe matching '{name}'")
        if len(matches) > 1:
            names = ", ".join(f"{m['name']} (#{m['id']})" for m in matches[:5])
            raise ApiError(409, f"'{name}' matches several recipes: {names}")
        return matches[0]

    @staticmethod
    def _kind(raw) -> str:
        value = str(raw or "recipe").strip().lower()
        if value in ("off", "none", "no-meal", "nomeal", "away", "out"):
            return "off"
        if value in ("recipe", "meal"):
            return "recipe"
        raise ApiError(400, "kind must be 'recipe' or 'off'")

    @staticmethod
    def _off_label(raw) -> str:
        label = str(raw or "").strip()
        return label or "No meal"

    # -- meta -------------------------------------------------------------

    def get_meta(self, request) -> dict:
        start, end = self.window()
        return {
            "version": VERSION,
            "build": BUILD,
            "today": date.today().isoformat(),
            "window_start": start.isoformat(),
            "window_end": end.isoformat(),
            "planning_days": self.planning_days,
            "min_days": MIN_DAYS,
            "max_days": MAX_DAYS,
            "max_meals": MAX_MEALS,
            "slots": self.config.slots,
            "weekdays": list(WEEKDAY_NAMES),
            "default_servings": self.config.default_servings,
            "image_source": "Wikimedia Commons / Wikipedia",
            "auth": {"enabled": self.auth_enabled()},
        }

    # -- recipes ----------------------------------------------------------

    def get_recipes(self, request) -> dict:
        query = request.query.get("q", [""])[0]
        max_minutes = _as_int(request.query.get("max_minutes", [""])[0], "max_minutes", 1)
        favorites_only = _as_bool(request.query.get("favorite", [""])[0])
        missing_calories = _as_bool(request.query.get("missing_calories", [""])[0])
        recipes = self.store.list_recipes(query, max_minutes, favorites_only, missing_calories)
        return {"query": query, "count": len(recipes), "recipes": recipes}

    def post_recipes(self, request) -> tuple[int, dict]:
        recipe = self.store.create_recipe(self._recipe_payload(request.body))
        return 201, {"recipe": recipe}

    def get_recipe(self, request, recipe_id: str) -> dict:
        recipe = self.store.get_recipe(int(recipe_id))
        if recipe is None:
            raise ApiError(404, "recipe not found")
        return {"recipe": recipe}

    def put_recipe(self, request, recipe_id: str) -> dict:
        current = self.store.get_recipe(int(recipe_id))
        if current is None:
            raise ApiError(404, "recipe not found")
        payload = self._recipe_payload(request.body, base=current, partial=True)
        return {"recipe": self.store.update_recipe(int(recipe_id), payload)}

    def delete_recipe(self, request, recipe_id: str) -> dict:
        recipe = self.store.delete_recipe(int(recipe_id))
        if recipe is None:
            raise ApiError(404, "recipe not found")
        self._remove_image_file(int(recipe_id))
        return {"deleted": int(recipe_id)}

    def post_tidy(self, request) -> dict:
        text = request.body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "text is required")
        return {"tidy": tidy_text(text, request.body.get("name"))}

    # -- images -----------------------------------------------------------

    def _remove_image_file(self, recipe_id: int) -> None:
        for candidate in self.config.image_dir.glob(f"{recipe_id}.*"):
            try:
                candidate.unlink()
            except OSError:
                pass

    def post_image(self, request, recipe_id: str) -> dict:
        recipe = self.store.get_recipe(int(recipe_id))
        if recipe is None:
            raise ApiError(404, "recipe not found")

        manual_url = str(request.body.get("url") or "").strip()
        query = str(request.body.get("query") or recipe.get("name") or "").strip()
        if manual_url and not manual_url.lower().startswith(("http://", "https://")):
            raise ApiError(400, "url must start with http:// or https://")

        try:
            if manual_url:
                data, extension = images.download(manual_url, allow_any=True)
                found = {"source": manual_url, "credit": "", "license": ""}
            else:
                found = images.find(query)
                data, extension = images.download(found["url"])
        except images.ImageError as exc:
            raise ApiError(502, str(exc))

        self._remove_image_file(int(recipe_id))
        filename = f"{recipe_id}.{extension}"
        target = self.config.image_dir / filename
        try:
            target.write_bytes(data)
        except OSError as exc:
            raise ApiError(500, f"could not save image: {exc}")

        self.store.set_image(
            int(recipe_id),
            {
                "file": filename,
                "source": found.get("source", ""),
                "credit": found.get("credit", ""),
                "license": found.get("license", ""),
                "query": "" if manual_url else query,
            },
        )
        return {"recipe": self.store.get_recipe(int(recipe_id))}

    def delete_image(self, request, recipe_id: str) -> dict:
        recipe = self.store.get_recipe(int(recipe_id))
        if recipe is None:
            raise ApiError(404, "recipe not found")
        self._remove_image_file(int(recipe_id))
        self.store.set_image(
            int(recipe_id),
            {"file": "", "source": "", "credit": "", "license": "", "query": ""},
        )
        return {"recipe": self.store.get_recipe(int(recipe_id))}

    def image_response(self, request, recipe_id: str):
        filename = self.store.image_file(int(recipe_id))
        if not filename:
            raise ApiError(404, "no image for this recipe")
        path = self.config.image_dir / filename
        try:
            data = path.read_bytes()
        except OSError:
            raise ApiError(404, "image file missing")
        content_type = mimetypes.guess_type(filename)[0] or "image/jpeg"
        return ("bytes", data, content_type, {"Cache-Control": "no-cache"})

    # -- plan -------------------------------------------------------------

    def get_plan(self, request) -> dict:
        start, end = self.window()
        first = start
        raw_start = request.query.get("start", [""])[0]
        if raw_start:
            try:
                first = date.fromisoformat(raw_start)
            except ValueError:
                raise ApiError(400, "start must be an ISO date")

        raw_days = request.query.get("days", [""])[0]
        span = int(raw_days) if str(raw_days).isdigit() else self.planning_days
        last = min(first + timedelta(days=max(1, span) - 1), end)
        first = max(first, start)

        return {
            "start": first.isoformat(),
            "end": last.isoformat(),
            "slots": self.config.slots,
            "max_meals": MAX_MEALS,
            "today": date.today().isoformat(),
            "entries": self.store.resolved_plan(
                first.isoformat(), last.isoformat(), self.config.slots
            ),
        }

    def _check_position(self, raw) -> int:
        position = _as_int(raw, "position", 0) if raw not in (None, "") else 0
        if position is None or position >= MAX_MEALS:
            raise ApiError(400, f"position must be 0..{MAX_MEALS - 1}")
        return position

    def post_plan(self, request) -> dict:
        day = self._check_date(request.body.get("date"))
        slot = self._check_slot(request.body.get("slot") or self.config.slots[0])
        kind = self._kind(request.body.get("kind"))
        position = self._check_position(request.body.get("position"))

        if kind == "off":
            entry = self.store.assign(
                day, slot, "off", None, self._off_label(request.body.get("label")), None, position
            )
            return {"entry": entry}

        recipe = self._resolve_recipe(request.body)
        servings = _as_int(request.body.get("servings"), "servings", 1)
        entry = self.store.assign(
            day, slot, "recipe", int(recipe["id"]), "", servings, position
        )
        entry["recipe_name"] = recipe["name"]
        return {"entry": entry}

    def delete_plan_slot(self, request, day: str, slot: str):
        day = self._check_date(day)
        slot = self._check_slot(slot)
        if not self.store.clear(day, slot):
            raise ApiError(404, "nothing planned there")
        return {"cleared": {"date": day, "slot": slot}}

    def delete_plan_position(self, request, day: str, slot: str, position: str):
        day = self._check_date(day)
        slot = self._check_slot(slot)
        index = self._check_position(position)
        if not self.store.clear_position(day, slot, index):
            raise ApiError(404, "nothing planned there")
        return {"cleared": {"date": day, "slot": slot, "position": index}}

    def delete_plan_day(self, request, day: str):
        day = self._check_date(day)
        with self.store.session() as conn:
            cursor = conn.execute("DELETE FROM plan_entries WHERE date = ?", (day,))
        return {"cleared": {"date": day, "count": cursor.rowcount}}

    # -- weekly defaults --------------------------------------------------

    def get_recurring(self, request) -> dict:
        rules = self.store.list_recurring()
        for rule in rules:
            rule["weekday_name"] = WEEKDAY_NAMES[rule["weekday"]]
        return {"count": len(rules), "rules": rules}

    def put_recurring(self, request, weekday: str, slot: str) -> dict:
        index = self._check_weekday(weekday)
        slot = self._check_slot(slot)
        kind = self._kind(request.body.get("kind"))

        if kind == "off":
            rule = self.store.set_recurring(
                index, slot, "off", None, self._off_label(request.body.get("label")), None
            )
        else:
            recipe = self._resolve_recipe(request.body)
            servings = _as_int(request.body.get("servings"), "servings", 1)
            rule = self.store.set_recurring(index, slot, "recipe", int(recipe["id"]), "", servings)
            rule["recipe_name"] = recipe["name"]

        rule["weekday_name"] = WEEKDAY_NAMES[index]
        return {"rule": rule}

    def delete_recurring(self, request, weekday: str, slot: str) -> dict:
        index = self._check_weekday(weekday)
        slot = self._check_slot(slot)
        if not self.store.delete_recurring(index, slot):
            raise ApiError(404, "no weekly default there")
        return {"cleared": {"weekday": index, "slot": slot}}

    # -- export -----------------------------------------------------------

    def export_payload(self) -> dict:
        return {
            "app": "mealplanner",
            "version": VERSION,
            "exported_at": datetime.now().replace(microsecond=0).isoformat(),
            "recipes": self.store.list_recipes(),
            "plan": self.store.export_plan(),
            "weekly_defaults": self.store.list_recurring(),
        }

    # -- backups ----------------------------------------------------------

    def write_backup(self, force: bool = False) -> dict:
        directory = self.config.backup_dir
        directory.mkdir(parents=True, exist_ok=True)
        name = f"mealplanner-{date.today().isoformat()}.json"
        target = directory / name
        if target.exists() and not force:
            return {"name": name, "written": False}

        body = json.dumps(self.export_payload(), ensure_ascii=False, indent=2)
        temporary = target.with_suffix(".tmp")
        temporary.write_text(body, encoding="utf-8")
        os.replace(temporary, target)
        self.prune_backups()
        return {"name": name, "written": True, "size": target.stat().st_size}

    def prune_backups(self) -> None:
        files = sorted(self.config.backup_dir.glob("mealplanner-*.json"), reverse=True)
        for stale in files[self.config.backup_keep :]:
            try:
                stale.unlink()
            except OSError:
                pass

    def list_backups(self) -> list[dict]:
        directory = self.config.backup_dir
        if not directory.is_dir():
            return []
        items = []
        for path in sorted(directory.glob("mealplanner-*.json"), reverse=True):
            try:
                stat = path.stat()
            except OSError:
                continue
            items.append({
                "name": path.name,
                "size": stat.st_size,
                "modified": datetime.fromtimestamp(stat.st_mtime).replace(microsecond=0).isoformat(),
            })
        return items

    def start_backups(self) -> None:
        """One snapshot a day, kept in the data volume."""
        try:
            self.write_backup()
        except OSError as exc:
            print(f"[mealplanner] backup failed: {exc}", file=sys.stderr)

        def loop() -> None:
            while True:
                time.sleep(3600)
                try:
                    self.write_backup()
                except Exception:  # noqa: BLE001 - keep the thread alive
                    traceback.print_exc()

        threading.Thread(target=loop, name="backups", daemon=True).start()

    # -- import -----------------------------------------------------------

    @staticmethod
    def _safe_int(value) -> int | None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def post_import(self, request) -> dict:
        data = request.body.get("data", request.body)
        if not isinstance(data, dict):
            raise ApiError(400, "expected an export object")
        recipes = data.get("recipes")
        if not isinstance(recipes, list):
            raise ApiError(400, "that file has no 'recipes' list")

        mode = str(request.body.get("mode") or "merge").strip().lower()
        if mode not in ("merge", "replace"):
            raise ApiError(400, "mode must be 'merge' or 'replace'")

        if mode == "replace":
            self.store.wipe_content()
            for stale in self.config.image_dir.glob("*"):
                try:
                    stale.unlink()
                except OSError:
                    pass

        added = skipped = 0
        id_map: dict[int, int] = {}
        for item in recipes:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue

            existing = next(
                (r for r in self.store.find_by_name(name) if r["name"].lower() == name.lower()),
                None,
            )
            if mode == "merge" and existing:
                skipped += 1
                old_id = self._safe_int(item.get("id"))
                if old_id:
                    id_map[old_id] = existing["id"]
                continue

            created = self.store.create_recipe({
                "name": name,
                "servings": self._safe_int(item.get("servings")),
                "minutes": self._safe_int(item.get("minutes")),
                "calories": self._safe_int(item.get("calories")),
                "calories_source": str(item.get("calories_source") or ""),
                "favorite": item.get("favorite"),
                "ingredients": self._clean_list(item.get("ingredients") or [], "ingredients"),
                "steps": self._clean_list(item.get("steps") or [], "steps"),
                "notes": str(item.get("notes") or ""),
            })
            added += 1
            old_id = self._safe_int(item.get("id"))
            if old_id:
                id_map[old_id] = created["id"]

        plan_count = 0
        for entry in data.get("plan") or []:
            if not isinstance(entry, dict):
                continue
            day = str(entry.get("date") or "")
            try:
                date.fromisoformat(day)
            except ValueError:
                continue
            slot = str(entry.get("slot") or self.config.slots[0])
            if slot not in self.config.slots:
                continue
            position = self._safe_int(entry.get("position")) or 0
            if not 0 <= position < MAX_MEALS:
                continue

            if str(entry.get("kind") or "recipe") == "off":
                self.store.assign(
                    day, slot, "off", None, str(entry.get("label") or "No meal"), None, position
                )
                plan_count += 1
                continue

            recipe_id = id_map.get(self._safe_int(entry.get("recipe_id")) or 0)
            if not recipe_id and entry.get("recipe"):
                matches = self.store.find_by_name(str(entry["recipe"]))
                exact = [m for m in matches if m["name"].lower() == str(entry["recipe"]).lower()]
                picked = (exact or matches or [None])[0]
                recipe_id = picked["id"] if picked else None
            if not recipe_id:
                continue
            self.store.assign(
                day, slot, "recipe", recipe_id, "", self._safe_int(entry.get("servings")), position
            )
            plan_count += 1

        rule_count = 0
        for rule in data.get("weekly_defaults") or []:
            if not isinstance(rule, dict):
                continue
            weekday = self._safe_int(rule.get("weekday"))
            slot = str(rule.get("slot") or "")
            if weekday is None or not 0 <= weekday <= 6 or slot not in self.config.slots:
                continue

            if str(rule.get("kind") or "recipe") == "off":
                self.store.set_recurring(weekday, slot, "off", None,
                                         str(rule.get("label") or "No meal"), None)
                rule_count += 1
                continue

            recipe_id = id_map.get(self._safe_int(rule.get("recipe_id")) or 0)
            if not recipe_id and rule.get("recipe_name"):
                matches = self.store.find_by_name(str(rule["recipe_name"]))
                picked = matches[0] if matches else None
                recipe_id = picked["id"] if picked else None
            if not recipe_id:
                continue
            self.store.set_recurring(weekday, slot, "recipe", recipe_id, "",
                                     self._safe_int(rule.get("servings")))
            rule_count += 1

        return {
            "mode": mode,
            "recipes_added": added,
            "recipes_skipped": skipped,
            "plan_entries": plan_count,
            "weekly_defaults": rule_count,
        }

    # -- export (downloads) -----------------------------------------------

    def export_json(self, request) -> bytes:
        return json.dumps(self.export_payload(), ensure_ascii=False, indent=2).encode("utf-8")

    def export_markdown(self, request) -> bytes:
        lines = [
            "# Meal planner export",
            "",
            f"_{datetime.now().strftime('%Y-%m-%d %H:%M')}_",
            "",
            "## Recipes",
            "",
        ]
        recipes = self.store.list_recipes()
        if not recipes:
            lines += ["_No recipes yet._", ""]
        for recipe in recipes:
            lines.append(f"### {recipe['name']}")
            meta = []
            if recipe.get("servings"):
                meta.append(f"{recipe['servings']} portions")
            if recipe.get("minutes"):
                meta.append(f"{recipe['minutes']} min")
            if recipe.get("calories"):
                estimate = " (estimated)" if recipe.get("calories_source") == "estimated" else ""
                meta.append(f"~{recipe['calories']} kcal/portion{estimate}")
            if recipe.get("favorite"):
                meta.append("favourite")
            if meta:
                lines.append(f"*{' · '.join(meta)}*")
            lines.append("")
            if recipe.get("ingredients"):
                lines.append("**Ingredients**")
                lines += [f"- {item}" for item in recipe["ingredients"]]
                lines.append("")
            if recipe.get("steps"):
                lines.append("**Steps**")
                lines += [f"{i}. {step}" for i, step in enumerate(recipe["steps"], 1)]
                lines.append("")
            if recipe.get("notes"):
                lines += [f"> {recipe['notes']}", ""]

        plan = self.store.all_planned(*self._window_iso(), self.config.slots)
        lines += ["## Plan", ""]
        if not plan:
            lines += ["_Nothing planned yet._", ""]
        current = None
        for entry in plan:
            if entry["date"] != current:
                current = entry["date"]
                lines += ["", f"### {human_date(current)}", ""]
            what = entry["recipe"] if entry["kind"] == "recipe" else entry["label"]
            suffix = " (second)" if entry.get("position") else ""
            lines.append(f"- **{entry['slot'].capitalize()}**{suffix} — {what}")

        rules = self.store.list_recurring()
        if rules:
            lines += ["", "## Weekly defaults", ""]
            for rule in rules:
                what = rule["recipe_name"] if rule["kind"] == "recipe" else rule["label"]
                lines.append(
                    f"- **{WEEKDAY_NAMES[rule['weekday']]} {rule['slot']}** — {what}"
                )
        lines.append("")
        return "\n".join(lines).encode("utf-8")

    def _window_iso(self) -> tuple[str, str]:
        start, end = self.window()
        return start.isoformat(), end.isoformat()


class Request:
    def __init__(self, body: dict, query: dict[str, list[str]]) -> None:
        self.body = body
        self.query = query


ROUTES: list[tuple[str, re.Pattern, str]] = [
    ("GET", re.compile(r"^/$"), "index"),
    ("GET", re.compile(r"^/login$"), "login_page"),
    ("GET", re.compile(r"^/admin$"), "admin_page"),
    ("GET", re.compile(r"^/manifest\.webmanifest$"), "manifest"),
    ("GET", re.compile(r"^/icon-(?P<size>\d+)\.png$"), "icon"),
    ("GET", re.compile(r"^/apple-touch-icon\.png$"), "apple_icon"),
    ("GET", re.compile(r"^/favicon\.ico$"), "favicon"),
    ("GET", re.compile(r"^/favicon\.svg$"), "favicon_svg"),
    ("GET", re.compile(r"^/static/(?P<name>[A-Za-z0-9_.-]+)$"), "static"),
    ("GET", re.compile(r"^/api/health$"), "health"),
    ("GET", re.compile(r"^/api/meta$"), "meta"),
    ("PUT", re.compile(r"^/api/settings$"), "settings_save"),
    ("GET", re.compile(r"^/api/auth/status$"), "auth_status"),
    ("POST", re.compile(r"^/api/auth/login$"), "auth_login"),
    ("POST", re.compile(r"^/api/auth/logout$"), "auth_logout"),
    ("POST", re.compile(r"^/api/auth/password/clear$"), "auth_clear"),
    ("POST", re.compile(r"^/api/auth/password$"), "auth_password"),
    ("GET", re.compile(r"^/api/recipes$"), "recipes_list"),
    ("POST", re.compile(r"^/api/recipes$"), "recipes_create"),
    ("POST", re.compile(r"^/api/recipes/tidy$"), "recipes_tidy"),
    ("GET", re.compile(r"^/api/recipes/(?P<id>\d+)$"), "recipe_get"),
    ("PUT", re.compile(r"^/api/recipes/(?P<id>\d+)$"), "recipe_update"),
    ("DELETE", re.compile(r"^/api/recipes/(?P<id>\d+)$"), "recipe_delete"),
    ("GET", re.compile(r"^/api/recipes/(?P<id>\d+)/image$"), "recipe_image"),
    ("POST", re.compile(r"^/api/recipes/(?P<id>\d+)/image$"), "recipe_image_set"),
    ("DELETE", re.compile(r"^/api/recipes/(?P<id>\d+)/image$"), "recipe_image_delete"),
    ("GET", re.compile(r"^/api/plan$"), "plan_get"),
    ("POST", re.compile(r"^/api/plan$"), "plan_assign"),
    ("DELETE", re.compile(r"^/api/plan/(?P<date>\d{4}-\d{2}-\d{2})$"), "plan_clear_day"),
    ("DELETE", re.compile(r"^/api/plan/(?P<date>\d{4}-\d{2}-\d{2})/(?P<slot>[a-z]+)$"), "plan_clear_slot"),
    ("DELETE", re.compile(r"^/api/plan/(?P<date>\d{4}-\d{2}-\d{2})/(?P<slot>[a-z]+)/(?P<position>\d)$"), "plan_clear_position"),
    ("GET", re.compile(r"^/api/recurring$"), "recurring_list"),
    ("PUT", re.compile(r"^/api/recurring/(?P<weekday>[0-9])/(?P<slot>[a-z]+)$"), "recurring_set"),
    ("DELETE", re.compile(r"^/api/recurring/(?P<weekday>[0-9])/(?P<slot>[a-z]+)$"), "recurring_delete"),
    ("GET", re.compile(r"^/api/export\.json$"), "export_json"),
    ("GET", re.compile(r"^/api/export\.md$"), "export_markdown"),
    ("GET", re.compile(r"^/api/backups$"), "backups_list"),
    ("POST", re.compile(r"^/api/backup$"), "backup_now"),
    ("GET", re.compile(r"^/api/backups/(?P<name>mealplanner-\d{4}-\d{2}-\d{2}\.json)$"), "backup_file"),
    ("POST", re.compile(r"^/api/import$"), "import_data"),
]


class Handler(BaseHTTPRequestHandler):
    app: App
    server_version = f"MealPlanner/{VERSION}"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write(f"[{self.log_date_time_string()}] {fmt % args}\n")

    # -- output -----------------------------------------------------------

    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self'; "
            "script-src 'self'; connect-src 'self'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'none'",
        )
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.close_connection = True

    def _json(self, status: int, payload, headers: dict | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        extra = {"Cache-Control": "no-store"}
        extra.update(headers or {})
        self._send(status, body, "application/json; charset=utf-8", extra)

    def _file(self, path: Path, content_type: str | None = None, headers: dict | None = None) -> None:
        try:
            stat = path.stat()
            data = path.read_bytes()
        except OSError:
            raise ApiError(404, "not found")

        # Static files are sent with no-cache, but a validator keeps the header
        # photo and the CSS from being re-downloaded on every page load.
        etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            return

        guessed = content_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if guessed.startswith("text/") or guessed.endswith("javascript"):
            guessed += "; charset=utf-8"
        self._send(200, data, guessed, {"ETag": etag, **(headers or {})})

    def _redirect(self, location: str, headers: dict | None = None) -> None:
        self._send(303, b"", "text/plain; charset=utf-8", {"Location": location, **(headers or {})})

    # -- auth helpers -----------------------------------------------------

    def _cookies(self) -> dict[str, str]:
        jar: dict[str, str] = {}
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name:
                jar[name] = value
        return jar

    def _is_authenticated(self) -> bool:
        if not self.app.auth_enabled():
            return True
        return self.app.session_valid(self._cookies().get(SESSION_COOKIE, ""))

    @staticmethod
    def _is_public(path: str) -> bool:
        return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)

    @staticmethod
    def _session_cookie(value: str, max_age: int = SESSION_SECONDS) -> str:
        bits = [
            f"{SESSION_COOKIE}={value}",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            f"Max-Age={max_age}",
        ]
        return "; ".join(bits)

    # -- dispatch ---------------------------------------------------------

    def _handle(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = parsed.path or "/"
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/")

        try:
            # Read the body first so a rejected request cannot leave unread
            # bytes on a keep-alive connection and desync the next one.
            body = self._read_body() if method in ("POST", "PUT") else {}

            if self.app.auth_enabled() and not self._is_public(path) and not self._is_authenticated():
                if path.startswith("/api/"):
                    raise ApiError(401, "sign in required")
                self._redirect("/login")
                return

            request = Request(body, parse_qs(parsed.query))

            for route_method, pattern, name in ROUTES:
                if route_method != method:
                    continue
                match = pattern.match(path)
                if not match:
                    continue
                result = getattr(self, f"handle_{name}")(request, **match.groupdict())
                self._respond(result)
                return

            raise ApiError(404, f"no route for {method} {path}")

        except ApiError as exc:
            self._json(exc.status, {"error": exc.message})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception:  # noqa: BLE001 - stay alive, surface the error
            traceback.print_exc()
            self._json(500, {"error": "internal server error"})

    def _respond(self, result) -> None:
        """Handlers either return JSON or write the response themselves (None)."""
        if result is None:
            return

        if isinstance(result, tuple):
            kind = result[0]
            if kind == "bytes":
                _, data, content_type, headers = result
                self._send(200, data, content_type, headers)
                return
            if kind == "redirect":
                headers = result[2] if len(result) > 2 else None
                self._redirect(result[1], headers)
                return
            if len(result) == 3:
                status, payload, headers = result
                self._json(status, payload, headers)
                return
            status, payload = result
            self._json(status, payload)
            return

        self._json(200, result)

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > 8_000_000:
            raise ApiError(413, "request body too large")
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(400, "body must be JSON")
        if not isinstance(body, dict):
            raise ApiError(400, "body must be a JSON object")
        return body

    # -- handlers ---------------------------------------------------------

    def handle_index(self, request):
        self._file(STATIC_DIR / "index.html", "text/html; charset=utf-8", {"Cache-Control": "no-cache"})
        return None

    def handle_login_page(self, request):
        if not self.app.auth_enabled():
            return ("redirect", "/?settings=1")
        if self._is_authenticated():
            return ("redirect", "/")
        self._file(STATIC_DIR / "login.html", "text/html; charset=utf-8", {"Cache-Control": "no-cache"})
        return None

    def handle_admin_page(self, request):
        if not self._is_authenticated():
            return ("redirect", "/login")
        return ("redirect", "/?settings=1")

    def handle_auth_status(self, request):
        return {"enabled": self.app.auth_enabled(), "authenticated": self._is_authenticated()}

    def handle_auth_login(self, request):
        if not self.app.auth_enabled():
            return {"enabled": False, "authenticated": True}
        address = self.client_address[0]
        wait = self.app.throttle.blocked_for(address)
        if wait:
            raise ApiError(429, f"too many attempts, try again in {wait} seconds")
        if not self.app.check_password(str(request.body.get("password") or "")):
            self.app.throttle.record(address)
            raise ApiError(401, "wrong password")
        self.app.throttle.clear(address)
        cookie = self._session_cookie(self.app.make_session())
        return 200, {"enabled": True, "authenticated": True}, {"Set-Cookie": cookie}

    def handle_auth_logout(self, request):
        return 200, {"ok": True}, {"Set-Cookie": self._session_cookie("", 0)}

    def handle_auth_password(self, request):
        if self.app.auth_enabled() and not self.app.check_password(
            str(request.body.get("current_password") or "")
        ):
            raise ApiError(401, "current password is wrong")
        self.app.set_password(str(request.body.get("new_password") or ""))
        cookie = self._session_cookie(self.app.make_session())
        return 200, {"enabled": True}, {"Set-Cookie": cookie}

    def handle_auth_clear(self, request):
        if not self.app.auth_enabled():
            raise ApiError(400, "no password is set")
        if not self.app.check_password(str(request.body.get("current_password") or "")):
            raise ApiError(401, "current password is wrong")
        self.app.clear_password()
        return 200, {"enabled": False}, {"Set-Cookie": self._session_cookie("", 0)}

    def handle_manifest(self, request):
        self._send(
            200,
            json.dumps(MANIFEST, ensure_ascii=False).encode("utf-8"),
            "application/manifest+json; charset=utf-8",
            {"Cache-Control": "no-cache"},
        )
        return None

    def handle_icon(self, request, size):
        if size not in ("192", "512"):
            raise ApiError(404, "not found")
        self._file(STATIC_DIR / f"icon-{size}.png", "image/png", {"Cache-Control": "max-age=86400"})
        return None

    def handle_apple_icon(self, request):
        self._file(STATIC_DIR / "apple-touch-icon.png", "image/png", {"Cache-Control": "max-age=86400"})
        return None

    def handle_favicon(self, request):
        self._file(STATIC_DIR / "favicon.png", "image/png", {"Cache-Control": "max-age=86400"})
        return None

    def handle_favicon_svg(self, request):
        self._file(STATIC_DIR / "favicon.svg", "image/svg+xml", {"Cache-Control": "max-age=86400"})
        return None

    def handle_static(self, request, name):
        path = (STATIC_DIR / name).resolve()
        if STATIC_DIR.resolve() not in path.parents:
            raise ApiError(404, "not found")
        self._file(path, None, {"Cache-Control": "no-cache"})
        return None

    def handle_health(self, request):
        return {"status": "ok", "version": VERSION, "build": BUILD,
                "database": self.app.config.database}

    def handle_meta(self, request):
        return self.app.get_meta(request)

    def handle_settings_save(self, request):
        days = self.app.set_planning_days(request.body.get("planning_days"))
        return {"planning_days": days}
    def handle_recipes_list(self, request):
        return self.app.get_recipes(request)

    def handle_recipes_create(self, request):
        return self.app.post_recipes(request)

    def handle_recipes_tidy(self, request):
        return self.app.post_tidy(request)

    def handle_recipe_get(self, request, id):
        return self.app.get_recipe(request, id)

    def handle_recipe_update(self, request, id):
        return self.app.put_recipe(request, id)

    def handle_recipe_delete(self, request, id):
        return self.app.delete_recipe(request, id)

    def handle_recipe_image(self, request, id):
        return self.app.image_response(request, id)

    def handle_recipe_image_set(self, request, id):
        return self.app.post_image(request, id)

    def handle_recipe_image_delete(self, request, id):
        return self.app.delete_image(request, id)

    def handle_plan_get(self, request):
        return self.app.get_plan(request)

    def handle_plan_assign(self, request):
        return self.app.post_plan(request)

    def handle_plan_clear_day(self, request, date):
        return self.app.delete_plan_day(request, date)

    def handle_plan_clear_slot(self, request, date, slot):
        return self.app.delete_plan_slot(request, date, slot)

    def handle_plan_clear_position(self, request, date, slot, position):
        return self.app.delete_plan_position(request, date, slot, position)

    def handle_recurring_list(self, request):
        return self.app.get_recurring(request)

    def handle_recurring_set(self, request, weekday, slot):
        return self.app.put_recurring(request, weekday, slot)

    def handle_recurring_delete(self, request, weekday, slot):
        return self.app.delete_recurring(request, weekday, slot)

    def handle_export_json(self, request):
        data = self.app.export_json(request)
        self._send(
            200,
            data,
            "application/json; charset=utf-8",
            {"Content-Disposition": f'attachment; filename="mealplanner-{date.today().isoformat()}.json"'},
        )
        return None

    def handle_export_markdown(self, request):
        data = self.app.export_markdown(request)
        self._send(
            200,
            data,
            "text/markdown; charset=utf-8",
            {"Content-Disposition": f'attachment; filename="mealplanner-{date.today().isoformat()}.md"'},
        )
        return None

    def handle_backups_list(self, request):
        return {"backups": self.app.list_backups(), "keep": self.app.config.backup_keep}

    def handle_backup_now(self, request):
        return self.app.write_backup(force=True)

    def handle_backup_file(self, request, name):
        path = self.app.config.backup_dir / name
        try:
            data = path.read_bytes()
        except OSError:
            raise ApiError(404, "no such backup")
        return (
            "bytes",
            data,
            "application/json; charset=utf-8",
            {"Content-Disposition": f'attachment; filename="{name}"'},
        )

    def handle_import_data(self, request):
        return self.app.post_import(request)

    def do_GET(self):
        self._handle("GET")

    def do_HEAD(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")


MANIFEST = {
    "name": "Meal Planner",
    "short_name": "Meals",
    "description": "Two-week meal plan and recipe box.",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "orientation": "portrait",
    "background_color": "#f6f6f3",
    "theme_color": "#3d6b4a",
    "icons": [
        {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second process bind the same port, which
    # silently splits requests between two servers. Fail loudly instead.
    allow_reuse_address = os.name != "nt"

    def handle_error(self, request, client_address) -> None:
        # Browsers hang up on keep-alive connections all the time; not an error.
        if isinstance(sys.exc_info()[1], (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def main() -> int:
    config = load_config()
    try:
        app = App(config)
    except OSError as exc:
        print(f"[mealplanner] cannot use data directory {config.data_dir}: {exc}", file=sys.stderr)
        print(
            "[mealplanner] outside Docker, point it somewhere writable, e.g.\n"
            "  MEALPLANNER_DB=./data/meals.db python app/server.py",
            file=sys.stderr,
        )
        return 1
    Handler.app = app

    print(f"[mealplanner] {VERSION}")
    print(f"[mealplanner] database: {config.database}")
    print(f"[mealplanner] images:   {config.image_dir}")
    print(f"[mealplanner] backups:  {config.backup_dir} (keep {config.backup_keep})")
    print(f"[mealplanner] plan:     {app.planning_days} days, slots: {', '.join(config.slots)}")
    try:
        server = Server((config.host, config.port), Handler)
    except OSError as exc:
        print(f"[mealplanner] cannot listen on {config.host}:{config.port}: {exc}", file=sys.stderr)
        print("[mealplanner] is another copy already running on that port?", file=sys.stderr)
        return 1

    server.daemon_threads = True
    app.start_backups()
    print(f"[mealplanner] listening on http://{config.host}:{config.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[mealplanner] bye")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

