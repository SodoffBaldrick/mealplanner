#!/usr/bin/env python3
"""Meal Planner - a small, dependency-free meal planning server.

Path layout (all overridable, container defaults shown):

    /config/config.toml   optional config, auto-created on first run
    /config/plan.md       dated plan and weekly defaults
    /config/recipes/*.md  one markdown file per recipe
    /config/images/       saved recipe photos
    /                     the UI and the JSON API

Run locally for testing:

    python app/server.py
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import sys
import traceback
import tomllib
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

sys.path.insert(0, str(BASE_DIR))

import images  # noqa: E402
from store import (  # noqa: E402
    Store,
    is_recipe_markdown,
    lint_recipe_markdown,
    parse_recipe_markdown,
    slugify,
)
from tidy import clean_ingredient, clean_step, split_lines, tidy_text  # noqa: E402

VERSION = "1.2.0"
BUILD = (os.environ.get("MEALPLANNER_BUILD") or "dev").strip() or "dev"
MIN_DAYS = 7
MAX_DAYS = 21
MAX_MEALS = 2

WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

CONFIG_HEADER = """\
# Meal Planner configuration. Restart the container after editing.
# Environment variables win over this file.
#
# Everything you can edit lives beside this file in the config folder:
#   plan.md        dated plan and weekly defaults
#   recipes/*.md   one markdown file per recipe (filename stem is its id)
#   images/        saved recipe photos
#   settings.json  generated internal state (planning window)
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

# Optional: limit manual "From URL" photo downloads to these host suffixes.
# Empty allows any http(s) URL (fine on a trusted home network).
# image_hosts = ["example.com", "images.example.org"]
"""


def default_config_text() -> str:
    return f"{CONFIG_HEADER}{CONFIG_BODY}"


def _defaults() -> dict:
    return {
        "host": "0.0.0.0",
        "port": 9019,
        "planning_days": 14,
        "slots": ["dinner"],
        "default_servings": 2,
        "image_hosts": [],
    }


def _default_config_path() -> Path:
    # In the container /config exists (the Dockerfile creates it); locally it
    # does not, so a plain `python app/server.py` writes beside the project.
    if Path("/config").is_dir():
        return Path("/config/config.toml")
    return BASE_DIR.parent / "config" / "config.toml"


class ConfigError(ValueError):
    """A config file value or path that cannot be used."""


class Config:
    def __init__(self, values: dict, config_dir: Path) -> None:
        self.config_dir = Path(config_dir).resolve()
        self.host = str(values["host"])
        try:
            self.port = int(values["port"])
            self.planning_days = max(MIN_DAYS, min(MAX_DAYS, int(values["planning_days"])))
            self.default_servings = int(values["default_servings"])
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"port, planning_days and default_servings must be numbers: {exc}") from exc
        if not 1 <= self.port <= 65535:
            raise ConfigError("port must be between 1 and 65535")
        if self.default_servings < 1:
            raise ConfigError("default_servings must be at least 1")

        raw_slots = values.get("slots")
        if not isinstance(raw_slots, list):
            raise ConfigError("slots must be a list of slot names")
        slots: list[str] = []
        for raw in raw_slots:
            slot = str(raw).strip().lower()
            if not slot:
                continue
            if not re.fullmatch(r"[a-z][a-z0-9_-]*", slot):
                raise ConfigError(
                    f"invalid slot name '{slot}'; use lowercase letters, digits, '_' or '-'"
                )
            if slot not in slots:
                slots.append(slot)
        if not slots:
            raise ConfigError("slots must contain at least one slot name")
        self.slots = slots

        raw_hosts = values.get("image_hosts") or []
        if not isinstance(raw_hosts, list):
            raise ConfigError("image_hosts must be a list of host names")
        hosts: list[str] = []
        for raw in raw_hosts:
            host = str(raw).strip().lower().lstrip(".")
            if not host:
                continue
            if "://" in host or "/" in host or any(ch.isspace() for ch in host):
                raise ConfigError(f"invalid image host '{raw}'; use host names like 'example.com'")
            hosts.append(host)
        self.image_hosts = hosts

    @property
    def image_dir(self) -> Path:
        return self.config_dir / "images"

    @property
    def recipes_dir(self) -> Path:
        return self.config_dir / "recipes"


def load_config() -> Config:
    values = _defaults()
    fallback = _default_config_path()
    explicit = os.environ.get("MEALPLANNER_CONFIG")
    config_path: Path | None = None

    if explicit:
        config_path = Path(explicit)
    else:
        candidates = ["/config/config.toml", str(BASE_DIR.parent / "config" / "config.toml")]
        config_path = next((Path(c) for c in candidates if Path(c).is_file()), None)

    if config_path is not None and config_path.is_dir():
        raise ConfigError(
            f"config path is a directory, expected a TOML file: {config_path}"
        )

    if config_path is None:
        config_path = fallback
        try:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_text(default_config_text(), encoding="utf-8")
            print(f"[mealplanner] wrote default config to {config_path}")
        except OSError as exc:
            raise ConfigError(f"could not write default config {config_path}: {exc}") from exc
    elif not config_path.is_file():
        try:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_text(default_config_text(), encoding="utf-8")
            print(f"[mealplanner] wrote default config to {config_path}")
        except OSError as exc:
            raise ConfigError(f"could not write default config {config_path}: {exc}") from exc

    if config_path is not None and config_path.is_file():
        try:
            with config_path.open("rb") as handle:
                loaded = tomllib.load(handle)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError(f"invalid config {config_path}: {exc}") from exc
        for key, value in loaded.items():
            if key in values:
                values[key] = value

    for key, env_name in {
        "host": "MEALPLANNER_HOST",
        "port": "MEALPLANNER_PORT",
        "planning_days": "MEALPLANNER_PLANNING_DAYS",
    }.items():
        if env_name in os.environ:
            values[key] = os.environ[env_name]

    config_dir = config_path.parent if config_path is not None else fallback.parent
    return Config(values, config_dir)


def human_date(iso: str) -> str:
    day = date.fromisoformat(iso)
    return f"{WEEKDAY_NAMES[day.weekday()]} {day.day} {MONTHS[day.month - 1]} {day.year}"


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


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
        self.store = Store(config.config_dir)
        self.store.init()
        config.image_dir.mkdir(parents=True, exist_ok=True)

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
        markdown_text = isinstance(text, str) and bool(text.strip()) and is_recipe_markdown(text)
        preserve_markdown = markdown_text and _as_bool(body.get("preserve"))
        if isinstance(text, str) and text.strip():
            if markdown_text:
                parsed = parse_recipe_markdown(text)
                payload.setdefault("name", parsed["name"])
                if parsed.get("servings") is not None:
                    payload.setdefault("servings", parsed["servings"])
                payload.setdefault("ingredients", parsed["ingredients"])
                payload.setdefault("steps", parsed["steps"])
                payload.setdefault("notes", parsed.get("notes") or "")
                if parsed.get("minutes") is not None:
                    payload.setdefault("minutes", parsed["minutes"])
                if parsed.get("calories") is not None:
                    payload.setdefault("calories", parsed["calories"])
                    if parsed.get("calories_source"):
                        payload.setdefault("calories_source", parsed["calories_source"])
                if parsed.get("favorite"):
                    payload.setdefault("favorite", True)
            else:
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
            if preserve_markdown:
                cleaned = split_lines(body["ingredients"])
            else:
                cleaned = self._clean_list(body["ingredients"], "ingredients")
            # Empty form fields must not wipe values parsed from markdown text.
            if cleaned or not (markdown_text and payload.get("ingredients")):
                payload["ingredients"] = cleaned
        if "steps" in body:
            if preserve_markdown:
                cleaned = split_lines(body["steps"])
            else:
                cleaned = self._clean_list(body["steps"], "steps")
            if cleaned or not (markdown_text and payload.get("steps")):
                payload["steps"] = cleaned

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
            recipe = self.store.get_recipe(str(raw_id).strip())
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
        body = request.body
        text = body.get("text")
        if _as_bool(body.get("raw")) and isinstance(text, str) and text.strip() and is_recipe_markdown(text):
            if not re.search(r"(?m)^#\s+\S", text):
                raise ApiError(400, "name is required (or include a title line in text)")
            parsed = parse_recipe_markdown(text, str(body.get("name") or "recipe"))
            if not parsed.get("ingredients") and not parsed.get("steps"):
                raise ApiError(400, "give ingredients, steps, or text to tidy")
            recipe = self.store.create_recipe_from_markdown(text, str(body.get("name") or ""))
            return 201, {"recipe": recipe}
        recipe = self.store.create_recipe(self._recipe_payload(body))
        return 201, {"recipe": recipe}

    def get_recipe(self, request, recipe_id: str) -> dict:
        recipe = self.store.get_recipe(recipe_id)
        if recipe is None:
            raise ApiError(404, "recipe not found")
        return {"recipe": recipe}

    def put_recipe(self, request, recipe_id: str) -> dict:
        current = self.store.get_recipe(recipe_id)
        if current is None:
            raise ApiError(404, "recipe not found")
        payload = self._recipe_payload(request.body, base=current, partial=True)
        return {"recipe": self.store.update_recipe(recipe_id, payload)}

    def delete_recipe(self, request, recipe_id: str) -> dict:
        filename = self.store.image_file(recipe_id)
        recipe = self.store.delete_recipe(recipe_id)
        if recipe is None:
            raise ApiError(404, "recipe not found")
        if filename:
            self._remove_image_file(filename)
        return {"deleted": recipe["id"]}

    def post_tidy(self, request) -> dict:
        text = request.body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "text is required")
        if is_recipe_markdown(text):
            parsed = parse_recipe_markdown(text, request.body.get("name") or "recipe")
            warnings = lint_recipe_markdown(text, parsed)
            slug = slugify(parsed["name"])
            if slug and self.store.get_recipe(slug) is not None:
                warnings.append(
                    f"A recipe with id '{slug}' already exists; saving will create a new id."
                )
            return {"tidy": {
                "name": parsed["name"],
                "servings": parsed["servings"],
                "minutes": parsed["minutes"],
                "calories": parsed["calories"],
                "calories_source": parsed["calories_source"],
                "favorite": parsed["favorite"],
                "ingredients": parsed["ingredients"],
                "steps": parsed["steps"],
                "notes": parsed["notes"],
                "warnings": warnings,
                "markdown": True,
            }}
        return {"tidy": tidy_text(text, request.body.get("name"))}

    # -- images -----------------------------------------------------------

    def _remove_image_file(self, filename: str) -> None:
        if not filename or "/" in filename or "\\" in filename or filename in (".", ".."):
            return
        candidate = self.config.image_dir / filename
        try:
            candidate.resolve().relative_to(self.config.image_dir.resolve())
            candidate.unlink()
        except (ValueError, OSError):
            pass

    def post_image(self, request, recipe_id: str) -> dict:
        recipe = self.store.get_recipe(recipe_id)
        if recipe is None:
            raise ApiError(404, "recipe not found")

        manual_url = str(request.body.get("url") or "").strip()
        query = str(request.body.get("query") or recipe.get("name") or "").strip()
        if manual_url and not manual_url.lower().startswith(("http://", "https://")):
            raise ApiError(400, "url must start with http:// or https://")

        try:
            if manual_url:
                data, extension = images.download(
                    manual_url, allow_any=True, allowed_hosts=self.config.image_hosts
                )
                found = {"source": manual_url, "credit": "", "license": ""}
            else:
                found = images.find(query)
                data, extension = images.download(found["url"])
        except images.ImageError as exc:
            raise ApiError(502, str(exc))

        previous = self.store.image_file(recipe_id)
        if previous:
            self._remove_image_file(previous)
        filename = f"{recipe['id']}.{extension}"
        target = self.config.image_dir / filename
        try:
            target.write_bytes(data)
        except OSError as exc:
            raise ApiError(500, f"could not save image: {exc}")

        self.store.set_image(
            recipe["id"],
            {
                "file": filename,
                "source": found.get("source", ""),
                "credit": found.get("credit", ""),
                "license": found.get("license", ""),
                "query": "" if manual_url else query,
            },
        )
        return {"recipe": self.store.get_recipe(recipe["id"])}

    def delete_image(self, request, recipe_id: str) -> dict:
        recipe = self.store.get_recipe(recipe_id)
        if recipe is None:
            raise ApiError(404, "recipe not found")
        previous = self.store.image_file(recipe_id)
        if previous:
            self._remove_image_file(previous)
        self.store.set_image(
            recipe["id"],
            {"file": "", "source": "", "credit": "", "license": "", "query": ""},
        )
        return {"recipe": self.store.get_recipe(recipe["id"])}

    def image_response(self, request, recipe_id: str):
        filename = self.store.image_file(recipe_id)
        if not filename:
            raise ApiError(404, "no image for this recipe")
        if "/" in filename or "\\" in filename or filename in (".", ".."):
            raise ApiError(404, "no image for this recipe")
        path = self.config.image_dir / filename
        try:
            path.resolve().relative_to(self.config.image_dir.resolve())
            data = path.read_bytes()
        except (ValueError, OSError):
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
            day, slot, "recipe", recipe["id"], "", servings, position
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
        count = self.store.clear_day(day)
        return {"cleared": {"date": day, "count": count}}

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
            rule = self.store.set_recurring(index, slot, "recipe", recipe["id"], "", servings)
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
    ("GET", re.compile(r"^/manifest\.webmanifest$"), "manifest"),
    ("GET", re.compile(r"^/icon-(?P<size>\d+)\.png$"), "icon"),
    ("GET", re.compile(r"^/apple-touch-icon\.png$"), "apple_icon"),
    ("GET", re.compile(r"^/favicon\.ico$"), "favicon"),
    ("GET", re.compile(r"^/favicon\.svg$"), "favicon_svg"),
    ("GET", re.compile(r"^/static/(?P<name>[A-Za-z0-9_.-]+)$"), "static"),
    ("GET", re.compile(r"^/api/health$"), "health"),
    ("GET", re.compile(r"^/api/meta$"), "meta"),
    ("PUT", re.compile(r"^/api/settings$"), "settings_save"),
    ("GET", re.compile(r"^/api/recipe-prompt$"), "recipe_prompt"),
    ("GET", re.compile(r"^/api/recipes$"), "recipes_list"),
    ("POST", re.compile(r"^/api/recipes$"), "recipes_create"),
    ("POST", re.compile(r"^/api/recipes/tidy$"), "recipes_tidy"),
    ("GET", re.compile(r"^/api/recipes/(?P<id>[^/]+)$"), "recipe_get"),
    ("PUT", re.compile(r"^/api/recipes/(?P<id>[^/]+)$"), "recipe_update"),
    ("DELETE", re.compile(r"^/api/recipes/(?P<id>[^/]+)$"), "recipe_delete"),
    ("GET", re.compile(r"^/api/recipes/(?P<id>[^/]+)/image$"), "recipe_image"),
    ("POST", re.compile(r"^/api/recipes/(?P<id>[^/]+)/image$"), "recipe_image_set"),
    ("DELETE", re.compile(r"^/api/recipes/(?P<id>[^/]+)/image$"), "recipe_image_delete"),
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

    # -- dispatch ---------------------------------------------------------

    def _handle(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path or "/")
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/")

        try:
            # Read the body first so a rejected request cannot leave unread
            # bytes on a keep-alive connection and desync the next one.
            body = self._read_body() if method in ("POST", "PUT") else {}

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
                "storage": str(self.app.config.config_dir)}

    def handle_meta(self, request):
        return self.app.get_meta(request)

    def handle_settings_save(self, request):
        days = self.app.set_planning_days(request.body.get("planning_days"))
        return {"planning_days": days}

    def handle_recipe_prompt(self, request):
        try:
            prompt = (BASE_DIR / "recipe-prompt.txt").read_text(encoding="utf-8")
        except OSError as exc:
            raise ApiError(500, f"recipe prompt is missing: {exc}")
        return {"prompt": prompt}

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
    try:
        config = load_config()
    except ConfigError as exc:
        print(f"[mealplanner] config error: {exc}", file=sys.stderr)
        return 1
    try:
        app = App(config)
    except OSError as exc:
        print(f"[mealplanner] cannot use config directory {config.config_dir}: {exc}", file=sys.stderr)
        print(
            "[mealplanner] outside Docker, point it somewhere writable, e.g.\n"
            "  MEALPLANNER_CONFIG=./config/config.toml python app/server.py",
            file=sys.stderr,
        )
        return 1
    Handler.app = app

    print(f"[mealplanner] {VERSION}")
    print(f"[mealplanner] storage:  {config.config_dir}")
    print(f"[mealplanner] recipes:  {config.recipes_dir}")
    print(f"[mealplanner] images:   {config.image_dir}")
    print(f"[mealplanner] plan:     {app.planning_days} days, slots: {', '.join(config.slots)}")
    try:
        server = Server((config.host, config.port), Handler)
    except OSError as exc:
        print(f"[mealplanner] cannot listen on {config.host}:{config.port}: {exc}", file=sys.stderr)
        print("[mealplanner] is another copy already running on that port?", file=sys.stderr)
        return 1

    server.daemon_threads = True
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

