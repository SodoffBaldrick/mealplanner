# Meal Planner — agent notes

Single-process Python stdlib server + vanilla JS frontend. No dependencies, no
build step, no package manager. Target runtime Python 3.12 (`tomllib`).

## Layout

- `app/server.py` — entrypoint, HTTP routing/API, config loading, exports.
- `app/store.py` — file-backed storage (`Store`): recipes, plan, settings.
  This is the source of truth for the on-disk formats.
- `app/tidy.py` — deterministic pasted-recipe normaliser (no model calls).
- `app/images.py` — Wikimedia search/download only (or explicit user URL).
- `app/recipe-prompt.txt` — prompt shown in Settings → Recipe prompt and served
  by `/api/recipe-prompt`.
- `app/static/` — `index.html`, `app.js`, `app.css`, icons/header assets.
- `config/` — runtime state beside `config.toml`: `plan.md`, `recipes/*.md`,
  `images/`, generated `settings.json`. Treat as user data; never commit or
  modify it from tests.
- `scripts/selfcheck.py` — hermetic API/UI test; `scripts/smoke.py` runs checks
  against a server; `scripts/test_store.py` covers store/config units.
- `scripts/make_icons.py` regenerates PNG icons.

## Commands

```bash
python scripts/test_store.py                  # store/config unit tests
python scripts/selfcheck.py                    # CI entrypoint; temp workspace + port
MEALPLANNER_SKIP_NETWORK=1 python scripts/selfcheck.py   # skip Wikimedia checks
python scripts/smoke.py http://127.0.0.1:9019  # against a running server
python app/server.py                           # local dev on :9019
```

`selfcheck.py` sets `MEALPLANNER_CONFIG` to a temp path; `load_config()` must
honor an explicit path even when that file does not exist (it writes defaults
there). Never point tests at repo `config/`.

## Storage / data rules

- Recipe ids are filename slugs (strings), not integers. Keep frontend and
  WebMCP schemas/route regexes string-based; do not reintroduce `int(id)`.
  Valid ids match `^[A-Za-z0-9][A-Za-z0-9._-]*$`; URL-encode ids in new UI
  fetches (`recipeUrl()` in `app.js`, `quote()` in `store.py`).
- `POST /api/recipes` with markdown `text` + `raw: true` saves the pasted file
  verbatim via `Store.create_recipe_from_markdown()`; `preserve: true` keeps
  body ingredient/step lines verbatim (used after markdown Tidy preview).
  Markdown lint warnings (`lint_recipe_markdown`) cover non-metric units,
  missing sections and unknown metadata; keep warnings non-fatal.
- A dropped-in `config/recipes/<slug>.md` appears immediately. Format: `# Name`,
  metadata bullets (`- Servings: 4`, `- Minutes: 25`, `- Calories: 180`,
  `- Calories source: estimated`, `- Favourite: yes`, optional `- Photo: ...`
  fields), then `## Ingredients`, `## Method`, `## Notes`. Parser/writer live in
  `app/store.py`.
- `plan.md` is readable Markdown: `## YYYY-MM-DD` sections with
  `- <slot>: <recipe-id>` (and `(second)`, `(serves N)`, `off: <label>`), plus
  `## Weekly defaults` (`- Friday dinner: pizza`). Plan is virtual: explicit
  day entries override weekly defaults at read time; second dish is position 1.
- `settings.json` holds only `planning_days` (Settings value wins over
  `config.toml`). Images are in `config/images/`. There is no in-app backup,
  restore, or password/auth layer; users manage those outside the app.
- Writes are atomic temp-file + `os.replace`; `Store` uses an `RLock`. Keep
  file writes through `Store` rather than editing files directly from handlers.

## Config / deployment

- Config search: `MEALPLANNER_CONFIG` if set, else `/config/config.toml` when
  present, else repo `./config/config.toml`. Storage dir is the config file's
  parent. Env overrides: `MEALPLANNER_HOST`, `MEALPLANNER_PORT`,
  `MEALPLANNER_PLANNING_DAYS`. Invalid paths/values raise `ConfigError` (server
  exits with a config error). `slots` must be a non-empty list of lowercase
  `[a-z][a-z0-9_-]*` names; `image_hosts` is optional allowed host suffixes for
  manual photo URLs. Legacy `database`/`backup_keep`/`MEALPLANNER_DB` ignored.
- Docker: `Dockerfile` and `docker-compose.yml`/`compose.dockge.yaml`; container
  config dir `/config`; only `./config` is mounted. CI builds/pushes GHCR.

## API / behavior pitfalls

- All app/API routes are open; there is no session cookie or auth gate. Keep it
  on a trusted network / behind external access control.
- Frontend recipes/plan use string `recipe_id` in fetches; update both
  `app/static/app.js` and `app/server.py` when changing id/plan shape.
- `GET /api/recipes?q=` intentionally searches name and ingredient lines only,
  not steps/notes (covered by `scripts/test_store.py`).
- `scripts/smoke.py` asserts API response shapes (including exports, prompt,
  markdown paste/raw/preserve, lint warnings, removed-endpoint 404s); keep it
  passing alongside `selfcheck.py` and `test_store.py`.
- Images: only Wikimedia hosts by default; manual URL requires http(s) and
  magic-byte validation. Do not loosen `_allowed` without intent.
