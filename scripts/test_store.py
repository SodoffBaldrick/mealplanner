"""Small stdlib unit tests for the markdown store and config validation.

    python scripts/test_store.py
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import images  # noqa: E402
import server  # noqa: E402
import store as store_module  # noqa: E402
from store import Store, lint_recipe_markdown  # noqa: E402


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="mealplanner-store-")
        self.dir = pathlib.Path(self.tmp.name)
        self.store = Store(self.dir)
        self.store.init()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_recipe_file(self, filename: str, text: str) -> pathlib.Path:
        path = self.store.recipes_dir / filename
        path.write_text(text, encoding="utf-8")
        return path

    def test_recipe_roundtrip(self) -> None:
        created = self.store.create_recipe({
            "name": "Tomato Soup",
            "servings": 4,
            "minutes": 25,
            "calories": 180,
            "calories_source": "estimated",
            "favorite": True,
            "ingredients": ["1 kg tomatoes", "1 onion"],
            "steps": ["Soften the onion.", "Simmer the tomatoes."],
            "notes": "Blend until smooth.",
        })
        self.assertEqual(created["id"], "tomato-soup")
        path = self.store.recipes_dir / "tomato-soup.md"
        self.assertTrue(path.is_file())
        text = path.read_text(encoding="utf-8")
        self.assertIn("# Tomato Soup", text)
        self.assertIn("- Servings: 4", text)
        self.assertIn("- Favourite: yes", text)
        self.assertIn("## Ingredients", text)

        found = self.store.get_recipe("tomato-soup")
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(found["servings"], 4)
        self.assertEqual(found["minutes"], 25)
        self.assertEqual(found["calories"], 180)
        self.assertEqual(found["calories_source"], "estimated")
        self.assertTrue(found["favorite"])
        self.assertEqual(found["ingredients"], ["1 kg tomatoes", "1 onion"])
        self.assertEqual(found["steps"], ["Soften the onion.", "Simmer the tomatoes."])
        self.assertEqual(found["notes"], "Blend until smooth.")

    def test_duplicate_names_get_new_slug(self) -> None:
        first = self.store.create_recipe({"name": "Dinner", "ingredients": ["x"], "steps": ["y"]})
        second = self.store.create_recipe({"name": "Dinner", "ingredients": ["x"], "steps": ["y"]})
        self.assertEqual(first["id"], "dinner")
        self.assertEqual(second["id"], "dinner-2")

    def test_dropped_markdown_file_appears(self) -> None:
        self._write_recipe_file("dropped-dish.md", """# Dropped dish

- Servings: 2

## Ingredients

- 1 egg

## Method

1. Cook it.
""")
        recipes = self.store.list_recipes()
        self.assertEqual([r["id"] for r in recipes], ["dropped-dish"])
        recipe = self.store.get_recipe("dropped-dish")
        self.assertIsNotNone(recipe)
        assert recipe is not None
        self.assertEqual(recipe["name"], "Dropped dish")
        self.assertEqual(recipe["ingredients"], ["1 egg"])

    def test_invalid_recipe_ids_are_ignored_and_rejected(self) -> None:
        self._write_recipe_file("bad name.md", "# Bad\n\n## Ingredients\n\n- x\n\n## Method\n\n1. y\n")
        self.assertEqual(self.store.list_recipes(), [])
        self.assertIsNone(self.store.get_recipe("bad name"))
        self.assertIsNone(self.store.get_recipe("../escape"))
        self.assertIsNone(self.store.get_recipe(".hidden"))

    def test_raw_markdown_save_verbatim(self) -> None:
        raw = """# Raw Dish

- Servings: 3

## Ingredients

- 80ml Oil
- 2 Eggs

## Method

1. Heat oil
2. Fry eggs

## Notes

Serve hot.
"""
        recipe = self.store.create_recipe_from_markdown(raw)
        self.assertEqual(recipe["id"], "raw-dish")
        path = self.store.recipes_dir / "raw-dish.md"
        self.assertEqual(path.read_text(encoding="utf-8"), raw)
        self.assertEqual(recipe["ingredients"], ["80ml Oil", "2 Eggs"])
        self.assertEqual(recipe["steps"], ["Heat oil", "Fry eggs"])
        self.assertEqual(recipe["notes"], "Serve hot.")

    def test_search_matches_name_and_ingredients_only(self) -> None:
        self.store.create_recipe({
            "name": "Search Dish",
            "ingredients": ["50 g Sugar"],
            "steps": ["Simmer secretword."],
            "notes": "noteworthy",
        })
        self.assertEqual([r["id"] for r in self.store.list_recipes(query="SEARCH")], ["search-dish"])
        self.assertEqual([r["id"] for r in self.store.list_recipes(query="sugar")], ["search-dish"])
        self.assertEqual(self.store.list_recipes(query="secretword"), [])
        self.assertEqual(self.store.list_recipes(query="noteworthy"), [])

    def test_plan_roundtrip_and_weekly_defaults(self) -> None:
        recipe = self.store.create_recipe({
            "name": "Pizza", "ingredients": ["dough"], "steps": ["bake"],
        })
        self.store.assign("2026-12-16", "dinner", "recipe", recipe["id"], "", None, 0)
        self.store.set_recurring(4, "dinner", "recipe", recipe["id"], "", None)
        text = (self.dir / "plan.md").read_text(encoding="utf-8")
        self.assertIn("## 2026-12-16", text)
        self.assertIn("- dinner: pizza", text)
        self.assertIn("- Friday dinner: pizza", text)

        entries = self.store.resolved_plan("2026-12-14", "2026-12-20", ["dinner"])
        by_key = {(e["date"], e["slot"], e["position"]): e for e in entries}
        self.assertEqual(by_key[("2026-12-16", "dinner", 0)]["source"], "plan")
        self.assertEqual(by_key[("2026-12-18", "dinner", 0)]["source"], "recurring")

        self.store.clear("2026-12-16", "dinner")
        entries = self.store.resolved_plan("2026-12-16", "2026-12-16", ["dinner"])
        self.assertEqual(entries, [])

    def test_corrupt_settings_fall_back_without_crashing(self) -> None:
        self.store.settings_path.parent.mkdir(parents=True, exist_ok=True)
        self.store.settings_path.write_text("{not json", encoding="utf-8")
        self.assertEqual(self.store.get_setting("planning_days", "fallback"), "fallback")
        self.store.set_setting("planning_days", "21")
        self.assertEqual(self.store.get_setting("planning_days"), "21")

    def test_lint_warnings(self) -> None:
        text = """# Lint test

- Servings: 2
- Mystery: value

## Ingredients

- 8 oz cheese
- 1 cup milk

## Method

1. Melt it.
"""
        warnings = lint_recipe_markdown(text)
        self.assertTrue(any("Non-metric" in w for w in warnings), warnings)
        self.assertTrue(any("Unrecognised metadata" in w for w in warnings), warnings)
        parsed = store_module.parse_recipe_markdown(text)
        self.assertEqual(parsed["name"], "Lint test")

    def test_image_hosts_restriction_blocks_before_network(self) -> None:
        with self.assertRaises(images.ImageError):
            images.download(
                "https://not-allowed.example/photo.jpg",
                allow_any=True,
                allowed_hosts=["example.com"],
            )


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="mealplanner-config-")
        self.dir = pathlib.Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _values(self, **overrides):
        values = server._defaults()
        values.update(overrides)
        return values

    def test_valid_config_and_defaults(self) -> None:
        config = server.Config(self._values(slots=["Dinner", "lunch", "dinner"]), self.dir)
        self.assertEqual(config.slots, ["dinner", "lunch"])
        self.assertEqual(config.image_hosts, [])

    def test_invalid_slots(self) -> None:
        with self.assertRaises(server.ConfigError):
            server.Config(self._values(slots=[]), self.dir)
        with self.assertRaises(server.ConfigError):
            server.Config(self._values(slots=["bad slot!"]), self.dir)
        with self.assertRaises(server.ConfigError):
            server.Config(self._values(slots="dinner"), self.dir)

    def test_invalid_image_hosts(self) -> None:
        with self.assertRaises(server.ConfigError):
            server.Config(self._values(image_hosts=["https://example.com/x"]), self.dir)
        config = server.Config(self._values(image_hosts=["Example.com"]), self.dir)
        self.assertEqual(config.image_hosts, ["example.com"])

    def test_explicit_config_directory_is_rejected(self) -> None:
        old = os.environ.get("MEALPLANNER_CONFIG")
        os.environ["MEALPLANNER_CONFIG"] = str(self.dir)
        try:
            with self.assertRaises(server.ConfigError):
                server.load_config()
        finally:
            if old is None:
                os.environ.pop("MEALPLANNER_CONFIG", None)
            else:
                os.environ["MEALPLANNER_CONFIG"] = old


if __name__ == "__main__":
    unittest.main(verbosity=2)
