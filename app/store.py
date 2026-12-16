"""Markdown file storage for the meal planner.

Everything a person edits lives as plain files in the config folder:

    plan.md          the dated plan and weekly defaults
    recipes/*.md     one recipe per markdown file (filename stem is the id)
    images/          recipe photos referenced from recipe metadata
    settings.json    tiny internal state (planning window)

No database, no ORM. Files are rewritten atomically on every change and read
fresh on every request, so dropping a recipe markdown file into recipes/ makes
it appear in the app immediately.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from tidy import tidy_text

WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_WEEKDAY_LOOKUP: dict[str, int] = {}
for _index, _name in enumerate(WEEKDAY_NAMES):
    _WEEKDAY_LOOKUP[_name.lower()] = _index
    _WEEKDAY_LOOKUP[_name[:3].lower()] = _index

_META_KEYS = {
    "servings": "servings",
    "serving": "servings",
    "portions": "servings",
    "portion": "servings",
    "minutes": "minutes",
    "minute": "minutes",
    "time": "minutes",
    "cooking time": "minutes",
    "cook time": "minutes",
    "calories": "calories",
    "calorie": "calories",
    "kcal": "calories",
    "kcal per portion": "calories",
    "calories per portion": "calories",
    "calories source": "calories_source",
    "calorie source": "calories_source",
    "favorite": "favorite",
    "favourite": "favorite",
    "photo": "image_file",
    "image": "image_file",
    "photo file": "image_file",
    "image file": "image_file",
    "photo source": "image_source",
    "image source": "image_source",
    "photo credit": "image_credit",
    "image credit": "image_credit",
    "photo license": "image_license",
    "image license": "image_license",
    "photo query": "image_query",
    "image query": "image_query",
}

_ING_HEADINGS = ("ingredients", "ingredient", "you will need", "you'll need", "shopping list")
_STEP_HEADINGS = ("method", "methods", "steps", "step", "directions", "instructions", "preparation")
_NOTE_HEADINGS = ("notes", "note", "tips", "tip")

_ITEM_MARKER = re.compile(r"^\s*(?:[-*+•]|\d{1,2}\s*[.)])\s+")
_STEP_MARKER = re.compile(r"^\s*(?:(?:\d{1,2}\s*[.)])|[-*+•]|step\s*\d+\s*[:.)-])\s*", re.IGNORECASE)
_RECIPE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_NON_METRIC_UNIT = re.compile(
    r"(?i)(?<![\w.])(fl\.?\s*oz|oz|ounces?|lbs?|pounds?|cups?|pints?|quarts?)(?![\w])"
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mtime_iso(path: Path) -> str:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except OSError:
        return _now_iso()


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def slugify(name: str) -> str:
    text = unicodedata.normalize("NFKD", str(name or ""))
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text or "recipe"


def _clean_value(value) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def _first_int(value) -> int | None:
    found = re.search(r"\d+", str(value or ""))
    return int(found.group(0)) if found else None


def _bool_value(value) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "y", "on", "favourite", "favorite")


class Store:
    def __init__(self, config_dir: str | Path) -> None:
        self.config_dir = Path(config_dir)
        self.recipes_dir = self.config_dir / "recipes"
        self.plan_path = self.config_dir / "plan.md"
        self.settings_path = self.config_dir / "settings.json"
        self._lock = threading.RLock()
        self._warned_settings = False

    # -- plumbing ---------------------------------------------------------

    def init(self) -> None:
        with self._lock:
            self.recipes_dir.mkdir(parents=True, exist_ok=True)
            if not self.plan_path.exists():
                _write_atomic(self.plan_path, "# Meal plan\n")

    # -- recipe files -----------------------------------------------------

    def _recipe_path(self, recipe_id: str) -> Path | None:
        rid = str(recipe_id or "").strip()
        if not _RECIPE_ID.fullmatch(rid) or rid in (".", ".."):
            return None
        path = self.recipes_dir / f"{rid}.md"
        try:
            path.resolve().relative_to(self.recipes_dir.resolve())
        except ValueError:
            return None
        return path

    def _find_recipe_path(self, recipe_id: str) -> Path | None:
        path = self._recipe_path(recipe_id)
        if path is not None and path.is_file():
            return path
        wanted = str(recipe_id or "").strip().casefold()
        if not wanted or not self.recipes_dir.is_dir():
            return None
        for candidate in self.recipes_dir.glob("*.md"):
            if not _RECIPE_ID.fullmatch(candidate.stem):
                continue
            if candidate.stem.casefold() == wanted:
                return candidate
        return None

    def _recipe_ids(self) -> list[str]:
        if not self.recipes_dir.is_dir():
            return []
        return sorted(
            path.stem for path in self.recipes_dir.glob("*.md")
            if _RECIPE_ID.fullmatch(path.stem)
        )

    @staticmethod
    def _parse_meta_line(line: str) -> tuple[str, str] | None:
        text = re.sub(r"^[-*+]\s+", "", line.strip())
        text = text.replace("**", "")
        if ":" not in text:
            return None
        key, value = text.split(":", 1)
        normalised = re.sub(r"[\s_-]+", " ", key.strip().lower()).strip()
        field = _META_KEYS.get(normalised)
        if not field:
            return None
        return field, value.strip()

    @staticmethod
    def _parse_recipe_text(text: str, fallback_name: str) -> dict:
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        name = ""
        title_seen = False
        metadata: dict[str, str] = {}
        sections: list[tuple[str, list[str]]] = []
        loose: list[str] = []
        current: list[str] | None = None

        for raw in lines:
            stripped = raw.strip()
            if not title_seen and re.match(r"^#\s+", stripped) and not stripped.startswith("##"):
                name = re.sub(r"^#\s+", "", stripped).strip()
                title_seen = True
                continue
            heading = re.match(r"^##\s+(.*)$", stripped)
            if heading:
                sections.append((heading.group(1).strip(), []))
                current = sections[-1][1]
                continue
            if current is None:
                if not stripped:
                    continue
                parsed = Store._parse_meta_line(stripped)
                if parsed:
                    metadata[parsed[0]] = parsed[1]
                else:
                    loose.append(raw)
            else:
                current.append(raw)

        ingredients: list[str] = []
        steps: list[str] = []
        notes_parts: list[str] = []

        for heading, content in sections:
            lower = re.sub(r"[\s:]+$", "", heading.strip().lower())
            if lower in _ING_HEADINGS or lower.startswith("ingredient"):
                for raw in content:
                    if not raw.strip():
                        continue
                    item = _ITEM_MARKER.sub("", raw).strip()
                    if item:
                        ingredients.append(_clean_value(item))
            elif lower in _STEP_HEADINGS or lower.startswith("method") or lower.startswith("direction"):
                for raw in content:
                    stripped = raw.strip()
                    if not stripped:
                        continue
                    if _STEP_MARKER.match(stripped):
                        step = _STEP_MARKER.sub("", stripped).strip()
                        if step:
                            steps.append(step)
                    elif steps:
                        steps[-1] = f"{steps[-1]} {stripped}".strip()
                    else:
                        steps.append(stripped)
            elif lower in _NOTE_HEADINGS or lower.startswith("note") or lower.startswith("tip"):
                notes_parts.append("\n".join(line.rstrip() for line in content).strip())

        raw_notes = metadata.pop("notes", "")
        notes = "\n\n".join(part for part in notes_parts if part).strip() or raw_notes

        if not ingredients and not steps:
            fallback_lines = list(loose)
            for _, content in sections:
                fallback_lines.extend(content)
            tidied = tidy_text("\n".join(fallback_lines), name or fallback_name)
            ingredients = tidied.get("ingredients") or []
            steps = tidied.get("steps") or []
            if not name and tidied.get("name"):
                name = tidied["name"]

        if not name:
            cleaned = re.sub(r"[-_]+", " ", fallback_name).strip()
            name = cleaned[:1].upper() + cleaned[1:] if cleaned else "Recipe"

        servings = _first_int(metadata.get("servings"))
        minutes = _first_int(metadata.get("minutes"))
        calories = _first_int(metadata.get("calories"))
        source = _clean_value(metadata.get("calories_source")).lower()
        if source not in ("manual", "estimated"):
            source = ""
        if calories is None:
            calories = None
            source = ""
        elif not source:
            source = "manual"

        return {
            "name": name,
            "servings": servings,
            "minutes": minutes,
            "calories": calories,
            "calories_source": source,
            "favorite": _bool_value(metadata.get("favorite")),
            "ingredients": ingredients,
            "steps": steps,
            "notes": notes,
            "image_file": _clean_value(metadata.get("image_file")),
            "image_source": metadata.get("image_source", "").strip(),
            "image_credit": metadata.get("image_credit", "").strip(),
            "image_license": metadata.get("image_license", "").strip(),
            "image_query": metadata.get("image_query", "").strip(),
        }

    def _read_raw(self, path: Path) -> dict:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            text = ""
        return self._parse_recipe_text(text, path.stem)

    @staticmethod
    def _public_recipe(raw: dict, recipe_id: str, path: Path) -> dict:
        stamp = _mtime_iso(path)
        image = None
        if raw.get("image_file"):
            image = {
                "url": f"/api/recipes/{quote(recipe_id, safe='')}/image",
                "source": raw.get("image_source", ""),
                "credit": raw.get("image_credit", ""),
                "license": raw.get("image_license", ""),
                "query": raw.get("image_query", ""),
            }
        return {
            "id": recipe_id,
            "name": raw.get("name", ""),
            "servings": raw.get("servings"),
            "minutes": raw.get("minutes"),
            "calories": raw.get("calories"),
            "calories_source": raw.get("calories_source") or "",
            "favorite": bool(raw.get("favorite")),
            "ingredients": raw.get("ingredients") or [],
            "steps": raw.get("steps") or [],
            "notes": raw.get("notes") or "",
            "image": image,
            "created_at": stamp,
            "updated_at": stamp,
        }

    @staticmethod
    def _render_recipe(raw: dict) -> str:
        lines = [f"# {raw['name']}", ""]
        meta: list[tuple[str, str]] = []
        if raw.get("servings") is not None:
            meta.append(("Servings", str(raw["servings"])))
        if raw.get("minutes") is not None:
            meta.append(("Minutes", str(raw["minutes"])))
        if raw.get("calories") is not None:
            meta.append(("Calories", str(raw["calories"])))
            if raw.get("calories_source"):
                meta.append(("Calories source", str(raw["calories_source"])))
        if raw.get("favorite"):
            meta.append(("Favourite", "yes"))
        if raw.get("image_file"):
            meta.append(("Photo", str(raw["image_file"])))
            if raw.get("image_source"):
                meta.append(("Photo source", str(raw["image_source"])))
            if raw.get("image_credit"):
                meta.append(("Photo credit", str(raw["image_credit"])))
            if raw.get("image_license"):
                meta.append(("Photo license", str(raw["image_license"])))
            if raw.get("image_query"):
                meta.append(("Photo query", str(raw["image_query"])))
        for key, value in meta:
            lines.append(f"- {key}: {_clean_value(value)}")
        if meta:
            lines.append("")

        ingredients = raw.get("ingredients") or []
        if ingredients:
            lines += ["## Ingredients", ""]
            lines += [f"- {item}" for item in ingredients]
            lines.append("")

        steps = raw.get("steps") or []
        if steps:
            lines += ["## Method", ""]
            lines += [f"{index}. {step}" for index, step in enumerate(steps, 1)]
            lines.append("")

        notes = raw.get("notes") or ""
        if notes.strip():
            lines += ["## Notes", "", notes.strip(), ""]

        return "\n".join(lines).rstrip() + "\n"

    # -- recipes API ------------------------------------------------------

    def list_recipes(
        self,
        query: str = "",
        max_minutes: int | None = None,
        favorites_only: bool = False,
        missing_calories: bool = False,
    ) -> list[dict]:
        with self._lock:
            recipes: list[dict] = []
            needle = (query or "").strip().casefold()
            for recipe_id in self._recipe_ids():
                path = self.recipes_dir / f"{recipe_id}.md"
                raw = self._read_raw(path)
                recipe = self._public_recipe(raw, recipe_id, path)
                if favorites_only and not recipe["favorite"]:
                    continue
                if max_minutes and not (recipe["minutes"] is not None and recipe["minutes"] <= int(max_minutes)):
                    continue
                if missing_calories and recipe["calories"] is not None:
                    continue
                if needle:
                    haystack = " ".join([recipe["name"], *recipe["ingredients"]]).casefold()
                    if needle not in haystack:
                        continue
                recipes.append(recipe)
        recipes.sort(key=lambda item: (item["name"].casefold(), item["id"]))
        return recipes

    def get_recipe(self, recipe_id: str) -> dict | None:
        with self._lock:
            path = self._find_recipe_path(recipe_id)
            if path is None or not path.is_file():
                return None
            raw = self._read_raw(path)
            return self._public_recipe(raw, path.stem, path)

    def find_by_name(self, name: str) -> list[dict]:
        wanted = str(name or "").strip().casefold()
        if not wanted:
            return []
        with self._lock:
            recipes = self.list_recipes()
            exact = [item for item in recipes if item["name"].casefold() == wanted]
            if exact:
                return exact
            return [item for item in recipes if wanted in item["name"].casefold()]

    def _new_recipe_id(self, name: str) -> str:
        base = slugify(name)
        recipe_id = base
        counter = 2
        while self._recipe_path(recipe_id).exists():
            recipe_id = f"{base}-{counter}"
            counter += 1
        return recipe_id

    def create_recipe(self, data: dict) -> dict:
        with self._lock:
            name = str(data.get("name") or "").strip()
            recipe_id = self._new_recipe_id(name)
            raw = {
                "name": name,
                "servings": data.get("servings"),
                "minutes": data.get("minutes"),
                "calories": data.get("calories"),
                "calories_source": data.get("calories_source") or "",
                "favorite": bool(data.get("favorite")),
                "ingredients": list(data.get("ingredients") or []),
                "steps": list(data.get("steps") or []),
                "notes": data.get("notes") or "",
                "image_file": "",
                "image_source": "",
                "image_credit": "",
                "image_license": "",
                "image_query": "",
            }
            path = self._recipe_path(recipe_id)
            assert path is not None
            _write_atomic(path, self._render_recipe(raw))
            return self._public_recipe(raw, recipe_id, path)

    def create_recipe_from_markdown(self, text: str, name: str = "") -> dict:
        """Save pasted recipe markdown verbatim (line endings normalised)."""
        with self._lock:
            normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip() + "\n"
            parsed = self._parse_recipe_text(normalized, name or "recipe")
            recipe_id = self._new_recipe_id(parsed["name"])
            path = self._recipe_path(recipe_id)
            assert path is not None
            _write_atomic(path, normalized)
            return self._public_recipe(parsed, recipe_id, path)

    def update_recipe(self, recipe_id: str, data: dict) -> dict | None:
        with self._lock:
            path = self._find_recipe_path(recipe_id)
            if path is None or not path.is_file():
                return None
            raw = self._read_raw(path)
            merged = {**raw, **data}
            # Image metadata is only changed through set_image.
            merged["image_file"] = raw.get("image_file", "")
            merged["image_source"] = raw.get("image_source", "")
            merged["image_credit"] = raw.get("image_credit", "")
            merged["image_license"] = raw.get("image_license", "")
            merged["image_query"] = raw.get("image_query", "")
            _write_atomic(path, self._render_recipe(merged))
            return self._public_recipe(merged, path.stem, path)

    def delete_recipe(self, recipe_id: str) -> dict | None:
        with self._lock:
            path = self._find_recipe_path(recipe_id)
            if path is None or not path.is_file():
                return None
            raw = self._read_raw(path)
            recipe = self._public_recipe(raw, path.stem, path)
            try:
                path.unlink()
            except OSError:
                pass
            self._remove_recipe_from_plan(path.stem)
            return recipe

    def set_image(self, recipe_id: str, image: dict) -> None:
        with self._lock:
            path = self._find_recipe_path(recipe_id)
            if path is None or not path.is_file():
                return
            raw = self._read_raw(path)
            raw["image_file"] = image.get("file", "")
            raw["image_source"] = image.get("source", "")
            raw["image_credit"] = image.get("credit", "")
            raw["image_license"] = image.get("license", "")
            raw["image_query"] = image.get("query", "")
            _write_atomic(path, self._render_recipe(raw))

    def image_file(self, recipe_id: str) -> str:
        with self._lock:
            path = self._find_recipe_path(recipe_id)
            if path is None or not path.is_file():
                return ""
            return self._read_raw(path).get("image_file", "")

    def _remove_recipe_from_plan(self, recipe_id: str) -> None:
        days, recurring = self._load_plan()
        changed = False
        wanted = str(recipe_id).casefold()
        for day in list(days):
            for key, entry in list(days[day].items()):
                if entry.get("kind") == "recipe" and str(entry.get("recipe_id") or "").casefold() == wanted:
                    del days[day][key]
                    changed = True
            if not days[day]:
                del days[day]
        for key, rule in list(recurring.items()):
            if rule.get("kind") == "recipe" and str(rule.get("recipe_id") or "").casefold() == wanted:
                del recurring[key]
                changed = True
        if changed:
            self._save_plan(days, recurring)

    # -- plan.md ----------------------------------------------------------

    @staticmethod
    def _parse_target(target: str) -> tuple[str, str, str | None]:
        value = target.strip().strip("`").strip()
        if value.lower().startswith("off:"):
            label = value.split(":", 1)[1].strip() or "No meal"
            return "off", label, None
        return "recipe", "", value

    @staticmethod
    def _parse_parens(text: str) -> tuple[int, int | None]:
        position = 0
        servings = None
        for tag in re.findall(r"\(([^)]*)\)", text or ""):
            cleaned = tag.strip().lower()
            if cleaned in ("second", "2", "position 1", "position: 1"):
                position = 1
            else:
                found = re.match(r"^(?:serves?|portions?)\s*:?\s*(\d+)$", cleaned)
                if found:
                    servings = int(found.group(1))
        return position, servings

    @classmethod
    def _parse_plan_entry(cls, day: str, item: str) -> dict | None:
        match = re.match(
            r"^([A-Za-z][A-Za-z0-9_-]*)((?:\s*\([^)]*\))*)\s*:\s*(.+?)\s*$", item
        )
        if not match:
            return None
        slot = match.group(1).lower()
        position, servings = cls._parse_parens(match.group(2))
        kind, label, recipe_id = cls._parse_target(match.group(3))
        return {
            "date": day,
            "slot": slot,
            "position": position,
            "kind": kind,
            "recipe_id": recipe_id,
            "label": label,
            "servings": servings,
        }

    @classmethod
    def _parse_weekly_entry(cls, item: str) -> tuple[int, str, dict] | None:
        match = re.match(
            r"^([A-Za-z0-9]+)\s+([A-Za-z][A-Za-z0-9_-]*)((?:\s*\([^)]*\))*)\s*:\s*(.+?)\s*$",
            item,
        )
        if not match:
            return None
        raw_day = match.group(1).lower()
        if raw_day.isdigit():
            weekday = int(raw_day)
        else:
            weekday = _WEEKDAY_LOOKUP.get(raw_day, -1)
        if not 0 <= weekday <= 6:
            return None
        slot = match.group(2).lower()
        _, servings = cls._parse_parens(match.group(3))
        kind, label, recipe_id = cls._parse_target(match.group(4))
        rule = {
            "weekday": weekday,
            "slot": slot,
            "kind": kind,
            "recipe_id": recipe_id,
            "label": label,
            "servings": servings,
        }
        return weekday, slot, rule

    def _load_plan(self) -> tuple[dict, dict]:
        days: dict[str, dict[tuple[str, int], dict]] = {}
        recurring: dict[tuple[int, str], dict] = {}
        if not self.plan_path.is_file():
            return days, recurring
        try:
            text = self.plan_path.read_text(encoding="utf-8")
        except OSError:
            return days, recurring

        section: tuple[str, str | None] | None = None
        for raw in text.splitlines():
            line = raw.strip()
            if not line:
                continue
            heading = re.match(r"^##\s+(.*)$", line)
            if heading:
                title = heading.group(1).strip()
                if title.lower() in ("weekly defaults", "weekly default", "weekly"):
                    section = ("weekly", None)
                    continue
                date_match = re.search(r"(\d{4}-\d{2}-\d{2})", title)
                if date_match:
                    section = ("date", date_match.group(1))
                    continue
                section = None
                continue
            bullet = re.match(r"^[-*]\s+(.*)$", line)
            if not bullet or section is None:
                continue
            item = bullet.group(1).strip()
            if section[0] == "weekly":
                parsed = self._parse_weekly_entry(item)
                if parsed:
                    weekday, slot, rule = parsed
                    recurring[(weekday, slot)] = rule
            elif section[1]:
                entry = self._parse_plan_entry(section[1], item)
                if entry:
                    days.setdefault(section[1], {})[(entry["slot"], entry["position"])] = entry
        return days, recurring

    @staticmethod
    def _render_plan(days: dict, recurring: dict) -> str:
        lines = ["# Meal plan", ""]
        for day in sorted(days):
            entries = days[day]
            if not entries:
                continue
            lines += [f"## {day}", ""]
            for entry in sorted(entries.values(), key=lambda e: (e.get("slot", ""), e.get("position", 0))):
                suffix = " (second)" if entry.get("position") else ""
                if entry.get("servings") is not None:
                    suffix += f" (serves {entry['servings']})"
                if entry.get("kind") == "off":
                    target = f"off: {entry.get('label') or 'No meal'}"
                else:
                    target = str(entry.get("recipe_id") or "")
                lines.append(f"- {entry['slot']}{suffix}: {target}")
            lines.append("")
        if recurring:
            lines += ["## Weekly defaults", ""]
            for (weekday, slot) in sorted(recurring):
                rule = recurring[(weekday, slot)]
                suffix = ""
                if rule.get("servings") is not None:
                    suffix = f" (serves {rule['servings']})"
                if rule.get("kind") == "off":
                    target = f"off: {rule.get('label') or 'No meal'}"
                else:
                    target = str(rule.get("recipe_id") or "")
                lines.append(f"- {WEEKDAY_NAMES[weekday]} {slot}{suffix}: {target}")
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    def _save_plan(self, days: dict, recurring: dict) -> None:
        _write_atomic(self.plan_path, self._render_plan(days, recurring))

    def _recipe_index(self) -> list[tuple[str, str]]:
        index: list[tuple[str, str]] = []
        for recipe_id in self._recipe_ids():
            path = self.recipes_dir / f"{recipe_id}.md"
            raw = self._read_raw(path)
            index.append((recipe_id, raw.get("name") or recipe_id))
        return index

    @staticmethod
    def _resolve_ref(ref: str | None, index: list[tuple[str, str]]) -> tuple[str, str] | None:
        if not ref:
            return None
        wanted = str(ref).strip().casefold()
        for recipe_id, name in index:
            if recipe_id.casefold() == wanted:
                return recipe_id, name
        for recipe_id, name in index:
            if name.casefold() == wanted:
                return recipe_id, name
        partial = [(recipe_id, name) for recipe_id, name in index if wanted in name.casefold()]
        if len(partial) == 1:
            return partial[0]
        return None

    def list_plan(self, start: str, end: str) -> list[dict]:
        with self._lock:
            days, _ = self._load_plan()
            index = self._recipe_index()
            rows: list[dict] = []
            for day in sorted(days):
                if not (start <= day <= end):
                    continue
                for entry in sorted(days[day].values(), key=lambda e: (e.get("slot", ""), e.get("position", 0))):
                    resolved = None
                    if entry.get("kind") != "off":
                        resolved = self._resolve_ref(entry.get("recipe_id"), index)
                    recipe_id = resolved[0] if resolved else entry.get("recipe_id")
                    rows.append({
                        "date": day,
                        "slot": entry["slot"],
                        "position": entry.get("position", 0),
                        "kind": entry.get("kind", "recipe"),
                        "recipe_id": recipe_id,
                        "recipe_name": resolved[1] if resolved else "",
                        "label": entry.get("label", ""),
                        "servings": entry.get("servings"),
                    })
            return rows

    def list_recurring(self) -> list[dict]:
        with self._lock:
            _, recurring = self._load_plan()
            index = self._recipe_index()
            rows: list[dict] = []
            for (weekday, slot) in sorted(recurring):
                rule = recurring[(weekday, slot)]
                resolved = None
                if rule.get("kind") != "off":
                    resolved = self._resolve_ref(rule.get("recipe_id"), index)
                recipe_id = resolved[0] if resolved else rule.get("recipe_id")
                rows.append({
                    "weekday": weekday,
                    "slot": slot,
                    "kind": rule.get("kind", "recipe"),
                    "recipe_id": recipe_id,
                    "recipe_name": resolved[1] if resolved else "",
                    "label": rule.get("label", ""),
                    "servings": rule.get("servings"),
                })
            return rows

    def export_plan(self) -> list[dict]:
        with self._lock:
            days, _ = self._load_plan()
            index = self._recipe_index()
            rows: list[dict] = []
            for day in sorted(days):
                for entry in sorted(days[day].values(), key=lambda e: (e.get("slot", ""), e.get("position", 0))):
                    resolved = None
                    if entry.get("kind") != "off":
                        resolved = self._resolve_ref(entry.get("recipe_id"), index)
                    rows.append({
                        "date": day,
                        "slot": entry["slot"],
                        "position": entry.get("position", 0),
                        "kind": entry.get("kind", "recipe"),
                        "recipe_id": resolved[0] if resolved else (None if entry.get("kind") == "off" else entry.get("recipe_id")),
                        "recipe": resolved[1] if resolved else "",
                        "label": entry.get("label", ""),
                        "servings": entry.get("servings"),
                    })
            return rows

    def set_recurring(
        self,
        weekday: int,
        slot: str,
        kind: str,
        recipe_id: str | None,
        label: str,
        servings: int | None,
    ) -> dict:
        with self._lock:
            days, recurring = self._load_plan()
            rule = {
                "weekday": weekday,
                "slot": slot,
                "kind": kind,
                "recipe_id": recipe_id,
                "label": label,
                "servings": servings,
            }
            recurring[(weekday, slot)] = rule
            self._save_plan(days, recurring)
            return dict(rule)

    def delete_recurring(self, weekday: int, slot: str) -> bool:
        with self._lock:
            days, recurring = self._load_plan()
            if (weekday, slot) not in recurring:
                return False
            del recurring[(weekday, slot)]
            self._save_plan(days, recurring)
            return True

    def resolved_plan(
        self, start: str, end: str, slots: list[str], positions: int = 2
    ) -> list[dict]:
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
                        if explicit_row.get("kind") == "recipe" and not explicit_row.get("recipe_name"):
                            continue
                        entry = dict(explicit_row, source="plan")
                    elif position == 0 and (cursor.weekday(), slot) in rules:
                        rule = rules[(cursor.weekday(), slot)]
                        if rule.get("kind") == "recipe" and not rule.get("recipe_name"):
                            continue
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
        recipe_id: str | None,
        label: str,
        servings: int | None,
        position: int = 0,
    ) -> dict:
        with self._lock:
            days, recurring = self._load_plan()
            entry = {
                "date": day,
                "slot": slot,
                "position": position,
                "kind": kind,
                "recipe_id": recipe_id,
                "label": label,
                "servings": servings,
            }
            days.setdefault(day, {})[(slot, position)] = entry
            self._save_plan(days, recurring)
            result = dict(entry)
            result["source"] = "plan"
            return result

    def clear(self, day: str, slot: str) -> bool:
        with self._lock:
            days, recurring = self._load_plan()
            if day not in days:
                return False
            entries = days[day]
            keys = [key for key in entries if key[0] == slot]
            if not keys:
                return False
            for key in keys:
                del entries[key]
            if not entries:
                del days[day]
            self._save_plan(days, recurring)
            return True

    def clear_position(self, day: str, slot: str, position: int) -> bool:
        with self._lock:
            days, recurring = self._load_plan()
            if day not in days or (slot, position) not in days[day]:
                return False
            del days[day][(slot, position)]
            if not days[day]:
                del days[day]
            self._save_plan(days, recurring)
            return True

    def clear_day(self, day: str) -> int:
        with self._lock:
            days, recurring = self._load_plan()
            if day not in days:
                return 0
            count = len(days.pop(day))
            self._save_plan(days, recurring)
            return count

    # -- settings.json (planning window) ----------------------------------

    def _read_settings(self) -> dict:
        if not self.settings_path.is_file():
            return {}
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            if not self._warned_settings:
                print(f"[mealplanner] ignoring unreadable settings file {self.settings_path}: {exc}",
                      file=sys.stderr)
                self._warned_settings = True
            return {}
        if not isinstance(data, dict):
            if not self._warned_settings:
                print(f"[mealplanner] ignoring settings file {self.settings_path}: expected a JSON object",
                      file=sys.stderr)
                self._warned_settings = True
            return {}
        self._warned_settings = False
        return data

    def _write_settings(self, data: dict) -> None:
        _write_atomic(self.settings_path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        self._warned_settings = False

    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            value = self._read_settings().get(key)
        if value is None:
            return default
        return str(value)

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            data = self._read_settings()
            data[key] = value
            self._write_settings(data)


_MARKDOWN_SECTION = re.compile(
    r"(?im)^\s*##\s+(?:ingredients?|method|methods|steps?|directions?|instructions?|preparation|notes?|tips?)\s*:?\s*$"
)
_MARKDOWN_META = re.compile(
    r"(?im)^\s*[-*]\s*(?:\*\*)?(?:servings?|portions?|minutes?|time|calories?|kcal|calories source|favourite|favorite)(?:\*\*)?\s*:\s*"
)


def is_recipe_markdown(text: str) -> bool:
    """True when pasted text looks like the app's markdown recipe format."""
    value = text or ""
    return bool(_MARKDOWN_SECTION.search(value) or _MARKDOWN_META.search(value))


def parse_recipe_markdown(text: str, fallback_name: str = "recipe") -> dict:
    """Parse recipe markdown (the format LLMs are prompted to return)."""
    return Store._parse_recipe_text(text or "", fallback_name or "recipe")


_META_BULLET = re.compile(r"^\s*[-*]\s+(.+)$")


def lint_recipe_markdown(text: str, parsed: dict | None = None) -> list[str]:
    """Non-fatal checks shown in the paste preview."""
    value = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    parsed = parsed or parse_recipe_markdown(value)
    warnings: list[str] = []
    if not parsed.get("ingredients"):
        warnings.append("Found no ingredients.")
    if not parsed.get("steps"):
        warnings.append("Found no steps.")
    if parsed.get("servings") is None:
        warnings.append("Found no servings number.")

    units: list[str] = []
    for item in parsed.get("ingredients") or []:
        for match in _NON_METRIC_UNIT.finditer(item):
            unit = match.group(1).strip().lower()
            if unit not in units:
                units.append(unit)
    if units:
        warnings.append(
            f"Non-metric unit(s) found: {', '.join(units)}. Convert to g/ml/tsp/tbsp."
        )

    for raw in value.splitlines():
        stripped = raw.strip()
        if stripped.startswith("##"):
            break
        if not stripped or stripped.startswith("#"):
            continue
        bullet = _META_BULLET.match(stripped)
        if not bullet or ":" not in bullet.group(1):
            continue
        key = bullet.group(1).split(":", 1)[0].replace("**", "").strip()
        normalised = re.sub(r"[\s_-]+", " ", key.lower()).strip()
        if normalised and normalised not in _META_KEYS:
            warnings.append(f"Unrecognised metadata line: {stripped}")
    return warnings
