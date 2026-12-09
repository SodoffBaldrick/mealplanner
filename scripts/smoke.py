"""Smoke test against a running server. Standard library only.

    python scripts/smoke.py [base_url]

Exits non-zero on the first failing check block, prints a summary.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:9019").rstrip("/")
passed: list[str] = []
failed: list[str] = []
JAR: dict[str, str] = {}


def _harvest(headers) -> None:
    for header in headers.get_all("Set-Cookie") or []:
        name, _, rest = header.partition("=")
        JAR[name.strip()] = rest.split(";", 1)[0]


def call(method: str, path: str, body=None, expect=200, jar=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json"} if data else {}
    source = JAR if jar is None else jar
    if source:
        headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in source.items())

    request = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status = response.status
            content_type = response.headers.get("Content-Type", "")
            _harvest(response.headers)
            payload = response.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        content_type = exc.headers.get("Content-Type", "")
        _harvest(exc.headers)
        payload = exc.read()

    if status != expect:
        raise AssertionError(f"{method} {path} -> {status}, wanted {expect}: {payload[:300]!r}")
    if "json" in content_type:
        return json.loads(payload.decode("utf-8"))
    return payload


def check(label: str, fn) -> None:
    try:
        fn()
        passed.append(label)
        print(f"  ok   {label}")
    except Exception as exc:  # noqa: BLE001
        failed.append(label)
        print(f"  FAIL {label}: {exc}")


def expect(condition, message: str) -> None:
    if not condition:
        raise AssertionError(message)


READY_TEXT = """Chicken curry

Serves 4

Ingredients:
- 500g chicken thigh
- 2 Tablespoons curry paste
½ can coconut milk
- 1 Onion

Method:
1. Brown the chicken in a pan.
2. Add the curry paste and cook for a minute
3. Pour in the coconut milk and simmer 20 minutes.
"""

raw = """Tomato soup

Ingredients
1kg tomatoes
- 1 onion, chopped
2 tbsp olive oil

Method
1. Soften the onion in the oil.
2. Add the tomatoes and simmer 20 minutes.
3. Blend until smooth.
"""


def main() -> int:
    stamp = int(time.time())
    print(f"smoke testing {BASE}")

    meta_box: dict = {}

    def meta():
        meta_box.update(call("GET", "/api/meta"))
        expect(meta_box["slots"] == ["dinner"], f"unexpected slots: {meta_box['slots']}")
        expect(meta_box["today"] == date.today().isoformat(), "today mismatch")
        expect(meta_box["planning_days"] == 14, "planning_days mismatch")

    check("meta", meta)

    def tidy():
        result = call("POST", "/api/recipes/tidy", {"text": READY_TEXT})["tidy"]
        expect(result["name"] == "Chicken curry", f"name was {result['name']!r}")
        expect(result["servings"] == 4, f"servings was {result['servings']}")
        expect(result["ingredients"][0] == "500 g chicken thigh", result["ingredients"][:2])
        expect("2 tbsp curry paste" in result["ingredients"], result["ingredients"])
        expect("1/2 can coconut milk" in result["ingredients"], result["ingredients"])
        expect(len(result["steps"]) == 3, result["steps"])
        expect(result["steps"][0].endswith("."), result["steps"][0])

    check("tidy splits and normalises", tidy)

    def tidy_no_headings():
        result = call("POST", "/api/recipes/tidy", {"text": "Tomato soup\n\n1 kg tomatoes\n1 onion\n\nSoften the onion. Simmer with tomatoes."})["tidy"]
        expect(result["ingredients"], f"no ingredients: {result}")
        expect(result["steps"], f"no steps: {result}")

    check("tidy guesses without headings", tidy_no_headings)

    created: dict = {}

    def create_recipe():
        body = {"text": raw, "minutes": 25, "calories": 180, "favorite": True}
        response = call("POST", "/api/recipes", body, expect=201)
        created.update(response["recipe"])
        expect(created["name"] == "Tomato soup", created["name"])
        expect(created["minutes"] == 25 and created["calories"] == 180, created)
        expect(created["favorite"] is True, "favorite not set")
        expect(len(created["ingredients"]) == 3, created["ingredients"])
        expect(len(created["steps"]) == 3, created["steps"])
        expect(created["image"] is None, "unexpected image")

    check("create recipe from pasted text", create_recipe)

    def create_minimal():
        response = call(
            "POST",
            "/api/recipes",
            {"name": f"Toast {stamp}", "ingredients": ["2 slices bread"], "steps": ["Toast the bread"]},
            expect=201,
        )
        expect(response["recipe"]["servings"] == 2, "default servings not applied")
        created["toast"] = response["recipe"]["name"]
        created["toast_id"] = response["recipe"]["id"]

    check("create minimal recipe + defaults", create_minimal)

    def validation():
        call("POST", "/api/recipes", {"name": "Nothing"}, expect=400)
        call("POST", "/api/recipes", {}, expect=400)

    check("recipe validation", validation)

    def update_recipe():
        updated = call("PUT", f"/api/recipes/{created['id']}", {"favorite": False, "minutes": 40})["recipe"]
        expect(updated["favorite"] is False, "favorite not cleared")
        expect(updated["minutes"] == 40, "minutes not updated")
        expect(updated["name"] == created["name"], "name changed unexpectedly")
        again = call("PUT", f"/api/recipes/{created['id']}", {"favorite": True})["recipe"]
        expect(again["favorite"] is True, "favorite not restored")
        expect(again["minutes"] == 40, "partial update dropped minutes")

    check("partial update", update_recipe)

    def search_filters():
        found = call("GET", "/api/recipes?q=tomato&max_minutes=60&favorite=1")
        expect(found["count"] >= 1, found)
        too_slow = call("GET", "/api/recipes?q=tomato&max_minutes=10")
        expect(too_slow["count"] == 0, f"minutes filter ignored: {too_slow['count']}")

    check("search and filters", search_filters)

    def calories_provenance():
        recipe = call("POST", "/api/recipes", {
            "name": f"Kcal test {stamp}",
            "ingredients": ["100 g rice"],
            "steps": ["Cook the rice"],
            "calories": 350,
            "calories_source": "estimated",
        }, expect=201)["recipe"]
        expect(recipe["calories"] == 350, recipe)
        expect(recipe["calories_source"] == "estimated", recipe)

        missing = call("GET", "/api/recipes?missing_calories=1")
        expect(all(r["calories"] is None for r in missing["recipes"]), missing)
        expect(not any(r["id"] == recipe["id"] for r in missing["recipes"]),
               "estimated recipe was listed as missing calories")

        markdown = call("GET", "/api/export.md").decode("utf-8")
        expect("~350 kcal/portion (estimated)" in markdown, "markdown lost the estimate marker")

        cleared = call("PUT", f"/api/recipes/{recipe['id']}", {"calories": None})["recipe"]
        expect(cleared["calories"] is None, cleared)
        expect(cleared["calories_source"] == "", cleared)

        manual = call("PUT", f"/api/recipes/{recipe['id']}", {"calories": 400})["recipe"]
        expect(manual["calories_source"] == "manual", manual)

        rejected = call("PUT", f"/api/recipes/{recipe['id']}", {"calories_source": "magic"}, expect=400)

    check("calorie provenance", calories_provenance)

    plan_state: dict = {}

    def assign():
        today = meta_box["today"]
        entry = call("POST", "/api/plan", {"date": today, "slot": "dinner", "recipe_id": created["id"]})["entry"]
        expect(entry["kind"] == "recipe" and entry["source"] == "plan", entry)
        plan = call("GET", "/api/plan")
        match = [e for e in plan["entries"] if e["date"] == today and e["slot"] == "dinner"]
        expect(match and match[0]["recipe_name"] == "Tomato soup", match)
        plan_state["today"] = today

    check("assign to a day", assign)

    def assign_by_name():
        today = meta_box["today"]
        entry = call("POST", "/api/plan", {"date": today, "slot": "dinner", "recipe": created["toast"]})["entry"]
        expect(entry["recipe_id"], entry)
        plan = call("GET", "/api/plan")
        match = [e for e in plan["entries"] if e["date"] == today and e["slot"] == "dinner"]
        expect(match[0]["recipe_name"] == created["toast"], f"not replaced: {match}")

    check("assign by recipe name replaces the slot", assign_by_name)

    def off_slot():
        today = meta_box["today"]
        entry = call("POST", "/api/plan", {"date": today, "slot": "dinner", "kind": "off", "label": "Out"})["entry"]
        expect(entry["kind"] == "off" and entry["label"] == "Out", entry)
        plan = call("GET", "/api/plan")
        match = [e for e in plan["entries"] if e["date"] == today and e["slot"] == "dinner"]
        expect(match[0]["kind"] == "off", match)

    check("no-meal slot", off_slot)

    def window_guard():
        far = (date.today() + timedelta(days=30)).isoformat()
        call("POST", "/api/plan", {"date": far, "slot": "dinner", "recipe_id": created["id"]}, expect=400)
        call("POST", "/api/plan", {"date": meta_box["today"], "slot": "brunch", "recipe_id": created["id"]}, expect=400)
        call("POST", "/api/plan", {"date": "not-a-date", "slot": "dinner", "recipe_id": created["id"]}, expect=400)

    check("plan validation", window_guard)

    def window_setting():
        start = date.today()
        far = (start + timedelta(days=20)).isoformat()

        call("PUT", "/api/settings", {"planning_days": 21})
        meta = call("GET", "/api/meta")
        expect(meta["planning_days"] == 21, meta)
        plan = call("GET", "/api/plan")
        expect(plan["end"] == far, f"end was {plan['end']}")
        call("POST", "/api/plan", {"date": far, "recipe_id": created["id"]})

        call("PUT", "/api/settings", {"planning_days": 6}, expect=400)
        call("PUT", "/api/settings", {"planning_days": 22}, expect=400)
        call("PUT", "/api/settings", {"planning_days": "soon"}, expect=400)

        call("PUT", "/api/settings", {"planning_days": 14})
        meta = call("GET", "/api/meta")
        expect(meta["planning_days"] == 14, meta)
        plan = call("GET", "/api/plan")
        expect(plan["end"] == (start + timedelta(days=13)).isoformat(), plan["end"])
        call("POST", "/api/plan", {"date": far, "recipe_id": created["id"]}, expect=400)

    check("planning window is settable 7-21", window_setting)

    def export_keeps_out_of_window():
        start = date.today()
        far = (start + timedelta(days=10)).isoformat()

        call("POST", "/api/plan", {"date": far, "recipe_id": created["id"]})
        call("PUT", "/api/settings", {"planning_days": 7})

        data = call("GET", "/api/export.json")
        expect(any(entry["date"] == far for entry in data["plan"]),
               "export dropped a day outside the visible window")
        expect(all("source" not in entry for entry in data["plan"]),
               "export should hold explicit entries, not the resolved view")

        call("PUT", "/api/settings", {"planning_days": 14})
        call("DELETE", f"/api/plan/{far}")

    check("export keeps days outside the window", export_keeps_out_of_window)

    rule_state: dict = {}

    def weekly_default():
        start = date.fromisoformat(meta_box["window_start"])
        days = meta_box["planning_days"]
        friday = next(
            start + timedelta(days=offset) for offset in range(days)
            if (start + timedelta(days=offset)).weekday() == 4
        )
        rule_state["friday"] = friday.isoformat()
        rule = call("PUT", "/api/recurring/4/dinner", {"recipe_id": created["id"]})["rule"]
        expect(rule["weekday_name"] == "Friday" and rule["recipe_name"] == "Tomato soup", rule)
        call("PUT", "/api/recurring/Friday/lunch", {"kind": "off"}, expect=404)

        plan = call("GET", "/api/plan")
        match = [e for e in plan["entries"] if e["date"] == rule_state["friday"] and e["slot"] == "dinner"]
        expect(match and match[0]["source"] == "recurring", match)
        expect(match[0]["has_rule"] is True, match)

    check("weekly default fills the plan", weekly_default)

    def explicit_wins():
        friday = rule_state["friday"]
        call("POST", "/api/plan", {"date": friday, "slot": "dinner", "kind": "off", "label": "Out"})
        plan = call("GET", "/api/plan")
        match = [e for e in plan["entries"] if e["date"] == friday and e["slot"] == "dinner"]
        expect(match[0]["source"] == "plan" and match[0]["kind"] == "off", match)
        call("DELETE", f"/api/plan/{friday}/dinner")
        plan = call("GET", "/api/plan")
        match = [e for e in plan["entries"] if e["date"] == friday and e["slot"] == "dinner"]
        expect(match[0]["source"] == "recurring", f"rule should resurface: {match}")

    check("explicit day overrides weekly default", explicit_wins)

    def rules_listing():
        rules = call("GET", "/api/recurring")
        expect(rules["count"] == 1, rules)
        expect(rules["rules"][0]["weekday_name"] == "Friday", rules)
        removed = call("DELETE", "/api/recurring/4/dinner")
        expect(removed["cleared"]["weekday"] == 4, removed)
        expect(call("GET", "/api/recurring")["count"] == 0, "rule survived delete")

    check("weekly default listing and removal", rules_listing)

    def clear_day():
        today = meta_box["today"]
        result = call("DELETE", f"/api/plan/{today}")
        expect(result["cleared"]["count"] >= 1, result)
        plan = call("GET", "/api/plan")
        expect(not [e for e in plan["entries"] if e["date"] == today], "day not cleared")

    check("clear a whole day", clear_day)

    def two_dishes():
        today = meta_box["today"]
        expect(meta_box["max_meals"] == 2, "max_meals missing from meta")

        call("POST", "/api/plan", {"date": today, "recipe_id": created["id"]})
        call("POST", "/api/plan", {"date": today, "position": 1, "recipe_id": created["toast_id"]})
        entries = [e for e in call("GET", "/api/plan")["entries"] if e["date"] == today]
        expect(len(entries) == 2, entries)
        expect({e["position"] for e in entries} == {0, 1}, entries)
        expect(entries[0]["recipe_name"] == "Tomato soup", entries)

        call("POST", "/api/plan", {"date": today, "position": 2, "recipe_id": created["id"]}, expect=400)

        # dishes clear independently
        call("DELETE", f"/api/plan/{today}/dinner/1")
        entries = [e for e in call("GET", "/api/plan")["entries"] if e["date"] == today]
        expect(len(entries) == 1 and entries[0]["position"] == 0, entries)

        call("POST", "/api/plan", {"date": today, "position": 1, "recipe_id": created["toast_id"]})
        call("DELETE", f"/api/plan/{today}/dinner/0")
        entries = [e for e in call("GET", "/api/plan")["entries"] if e["date"] == today]
        expect(len(entries) == 1 and entries[0]["position"] == 1, entries)

        # and the whole slot still clears at once
        call("DELETE", f"/api/plan/{today}/dinner")
        expect(not [e for e in call("GET", "/api/plan")["entries"] if e["date"] == today], "slot not cleared")

    check("a second dish on one day", two_dishes)

    def image_from_url():
        url = BASE + "/static/header.webp"
        image = call("POST", f"/api/recipes/{created['id']}/image", {"url": url})["recipe"]["image"]
        expect(image and image["source"] == url, image)
        with urllib.request.urlopen(BASE + image["url"]) as response:
            expect(response.read(4) == b"RIFF", "stored file is not the webp we asked for")

        call("POST", f"/api/recipes/{created['id']}/image", {"url": "ftp://example.com/x.png"}, expect=400)
        call("POST", f"/api/recipes/{created['id']}/image", {"url": BASE + "/api/health"}, expect=502)
        call("DELETE", f"/api/recipes/{created['id']}/image")

    check("photo from a manual URL", image_from_url)

    def image():
        result = call("POST", f"/api/recipes/{created['id']}/image", {"query": "tomato soup"})
        recipe = result["recipe"]
        expect(recipe["image"], "no image metadata")
        expect(recipe["image"]["license"], "no license recorded")
        expect(recipe["image"]["url"].startswith("/api/recipes/"), recipe["image"])
        request = urllib.request.Request(BASE + recipe["image"]["url"])
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read()
            expect(response.status == 200, response.status)
            expect(response.headers["Content-Type"].startswith("image/"), response.headers["Content-Type"])
        expect(len(payload) > 5000, f"image too small: {len(payload)}")
        for name in ("icon-192.png", "icon-512.png"):
            expect((pathlib.Path(__file__).parent.parent / "app" / "static" / name).exists(), name)

    def remove_image():
        recipe = call("DELETE", f"/api/recipes/{created['id']}/image")["recipe"]
        expect(recipe["image"] is None, recipe["image"])
        call("GET", f"/api/recipes/{created['id']}/image", expect=404)

    # Fetching a photo needs the internet; CI sets MEALPLANNER_SKIP_NETWORK=1.
    if os.environ.get("MEALPLANNER_SKIP_NETWORK"):
        print("  skip fetch and serve recipe photo (no network)")
        print("  skip remove photo (depends on the photo)")
    else:
        check("fetch and serve recipe photo", image)
        check("remove photo", remove_image)

    def exports():
        data = call("GET", "/api/export.json")
        expect(data["app"] == "mealplanner", data.keys())
        expect(any(r["name"] == "Tomato soup" for r in data["recipes"]), "recipe missing from export")
        expect("plan" in data and "weekly_defaults" in data, data.keys())
        markdown = call("GET", "/api/export.md").decode("utf-8")
        expect("# Meal planner export" in markdown, markdown[:120])
        expect("### Tomato soup" in markdown, markdown[:400])
        expect("- 1 kg tomatoes" in markdown, "ingredients missing from markdown")

    check("export json and markdown", exports)

    def backups():
        call("POST", "/api/backup")
        listing = call("GET", "/api/backups")
        expect(listing["keep"] >= 1, listing)
        names = [b["name"] for b in listing["backups"]]
        expect(names and names[0].startswith("mealplanner-"), names)

        data = call("GET", f"/api/backups/{names[0]}")
        expect(data["app"] == "mealplanner", list(data.keys()))
        expect(any(r["name"] == "Tomato soup" for r in data["recipes"]), "backup has no recipes")

        call("GET", "/api/backups/nope.json", expect=404)
        call("GET", "/api/backups/mealplanner-2020-01-01.json", expect=404)

    check("daily backups: write, list, download", backups)

    def import_merge():
        snapshot = call("GET", "/api/export.json")
        result = call("POST", "/api/import", {"mode": "merge", "data": snapshot})
        expect(result["recipes_added"] == 0, result)
        expect(result["recipes_skipped"] >= 3, result)

        fresh = {
            "recipes": [{
                "name": "Imported soup",
                "ingredients": ["1 leek", "1 potato"],
                "steps": ["Simmer it"],
                "servings": 2,
                "calories": 120,
                "calories_source": "estimated",
            }],
            "plan": [],
            "weekly_defaults": [],
        }
        result = call("POST", "/api/import", {"mode": "merge", "data": fresh})
        expect(result["recipes_added"] == 1, result)
        found = call("GET", "/api/recipes?q=Imported")
        expect(found["count"] == 1, found)
        expect(found["recipes"][0]["calories_source"] == "estimated", found)
        expect(found["recipes"][0]["steps"] == ["Simmer it."], found)

        call("POST", "/api/import", {"mode": "merge", "data": {"nope": 1}}, expect=400)
        call("POST", "/api/import", {"mode": "sideways", "data": fresh}, expect=400)

    check("import: merge adds, skips duplicates, validates", import_merge)

    def import_replace():
        # Arrange a known plan, then capture it.
        call("POST", "/api/plan", {"date": meta_box["today"], "recipe_id": created["id"]})
        call("PUT", "/api/recurring/4/dinner", {"recipe_id": created["id"]})
        snapshot = call("GET", "/api/export.json")
        expect(snapshot["plan"], "snapshot has no plan")

        empty = {"recipes": [], "plan": [], "weekly_defaults": []}
        call("POST", "/api/import", {"mode": "replace", "data": empty})
        expect(call("GET", "/api/recipes")["count"] == 0, "replace kept recipes")
        expect(call("GET", "/api/plan")["entries"] == [], "replace kept the plan")
        expect(call("GET", "/api/recurring")["count"] == 0, "replace kept weekly defaults")

        result = call("POST", "/api/import", {"mode": "replace", "data": snapshot})
        expect(result["recipes_added"] >= 4, result)
        expect(result["plan_entries"] >= 1, result)
        expect(result["weekly_defaults"] >= 1, result)
        expect(call("GET", "/api/recipes")["count"] >= 4, "restore lost recipes")
        expect(call("GET", "/api/plan")["entries"], "restore lost the plan")
        expect(call("GET", "/api/recurring")["count"] >= 1, "restore lost weekly defaults")

    check("import: replace wipes and restores", import_replace)

    def shell():
        page = call("GET", "/").decode("utf-8")
        expect("Meal Planner" in page and "/static/app.js" in page, page[:200])
        manifest = call("GET", "/manifest.webmanifest")
        if isinstance(manifest, bytes):
            manifest = json.loads(manifest.decode("utf-8"))
        expect(manifest["display"] == "standalone", manifest)
        expect(len(manifest["icons"]) >= 2, manifest["icons"])
        css = call("GET", "/static/app.css").decode("utf-8")
        expect("--accent" in css, "css not served")
        icon = call("GET", "/icon-192.png")
        expect(icon[:4] == b"\x89PNG", "icon is not a png")
        favicon = call("GET", "/favicon.svg")
        expect(favicon.startswith(b"<svg"), "favicon.svg not served")
        small = call("GET", "/static/favicon-32.png")
        expect(small[:4] == b"\x89PNG", "favicon-32.png not served")
        call("GET", "/api/recipes/999999", expect=404)
        call("GET", "/nope", expect=404)

    check("page, manifest, static assets, 404s", shell)

    def auth_flow():
        status = call("GET", "/api/auth/status")
        expect(status["enabled"] is False, status)
        expect(status["authenticated"] is True, status)

        call("POST", "/api/auth/password", {"new_password": "abc"}, expect=400)
        call("POST", "/api/auth/password", {"new_password": "hunter22"})
        JAR.clear()

        status = call("GET", "/api/auth/status")
        expect(status["enabled"] is True, status)
        expect(status["authenticated"] is False, status)

        call("GET", "/api/recipes", expect=401)
        call("GET", "/api/meta", expect=401)
        call("GET", "/api/health")
        expect(call("GET", "/api/health")["status"] == "ok", "health should stay public")

        page = call("GET", "/").decode("utf-8")
        expect('id="login-form"' in page, page[:200])

        call("POST", "/api/auth/login", {"password": "wrong"}, expect=401)
        call("POST", "/api/auth/login", {"password": "hunter22"})
        expect(JAR.get("mp_session"), "login did not set a session cookie")
        expect(call("GET", "/api/recipes")["count"] >= 1, "authenticated read failed")

        before_change = dict(JAR)
        call("POST", "/api/auth/password", {"current_password": "nope", "new_password": "hunter33"}, expect=401)
        call("POST", "/api/auth/password", {"current_password": "hunter22", "new_password": "hunter33"})
        call("GET", "/api/recipes", expect=200)
        call("GET", "/api/recipes", expect=401, jar=before_change)

        call("POST", "/api/auth/logout")
        expect(JAR.get("mp_session") == "", f"logout should clear the cookie: {JAR}")
        call("GET", "/api/recipes", expect=401)

        call("POST", "/api/auth/login", {"password": "hunter33"})
        call("POST", "/api/auth/password/clear", {"current_password": "wrong"}, expect=401)
        call("POST", "/api/auth/password/clear", {"current_password": "hunter33"})
        JAR.clear()

        status = call("GET", "/api/auth/status")
        expect(status["enabled"] is False, status)
        expect(status["authenticated"] is True, status)
        call("GET", "/api/recipes")
        expect('id="password-form"' in call("GET", "/admin").decode("utf-8"), "admin page broken")

    check("password gate: set, lock, log in, change, clear", auth_flow)

    print()
    print(f"{len(passed)} passed, {len(failed)} failed")
    if failed:
        print("failed: " + ", ".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
