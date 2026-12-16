# Meal Planner

A two-week meal planner for a household. Recipes and the plan are plain
Markdown files in one `config/` folder; there is no database. Everything runs
in one small container.

- **Plan** today plus the next 13 days by default, adjustable from 7 to 21 in Settings.
- **Weekly defaults** so Friday is always pizza.
- **No meal / Out** as a real state, not an empty slot.
- **A second dish on any day** — a small **+** beside the day's dropdown when
  you want burgers *and* wedges, or a different main per person. Most days just
  show one.
- **Recipes** as Markdown files with ingredients, steps, portions, cook time,
  kcal per portion (typed, or estimated by an agent and marked `est.`), a
  favourite flag and an optional Wikimedia photo.
- **Settings → Recipe prompt** shows a ready-to-copy prompt for a remote LLM:
  paste it with a raw recipe, save the reply into `config/recipes/<slug>.md`,
  and the recipe appears immediately.
- **Paste a recipe** accepts raw text or generated recipe markdown and saves it
  as a recipe `.md` file. Raw text is tidied deterministically; pasted markdown
  is parsed, warned about non-metric units or unknown metadata, and saved
  verbatim unless you edit fields. No model calls.
- **Export** everything as JSON or Markdown.
- **WebMCP tools** so a browser agent can read the plan and add or plan recipes.

Python standard library only. No `pip install`, no build step, no JS framework.

## Run it (WSL2 + Docker)

```bash
docker compose up -d --build
```

Open <http://localhost:9019>. The first start creates:

```
./config/config.toml   settings (edit, then restart)
./config/plan.md       dated plan and weekly defaults
./config/recipes/      one markdown file per recipe
./config/images/       saved recipe photos
./config/settings.json generated internal state (planning window)
```

Back up or move the planner by copying `./config`. Nothing else is stateful.

`docker run` without compose:

```bash
docker run -d --name mealplanner -p 9019:9019 \
  -v "$PWD/config:/config" \
  -e TZ=Europe/Berlin mealplanner:local
```

`TZ` matters: the container's clock decides what "today" is. On a bind mount,
the container starts as root, fixes ownership of `./config` to `PUID:PGID`,
then drops to that user — so you do not need to chown anything by hand. Set
`PUID`/`PGID` to your host user (`id -u`, `id -g`).

## Deploy on another machine with Dockge

You do not need to clone or build anything on the target machine — Dockge only
runs `docker compose`, so point it at a published image.

1. Push this repo to GitHub. The workflow in `.github/workflows/publish.yml`
   runs the test suite, then builds `linux/amd64` and `linux/arm64` images and
   pushes them to `ghcr.io/sodoffbaldrick/mealplanner` on every push to `main`
   (and tags `v*`).
2. Make the package readable: profile → Packages → mealplanner → Package
   settings → change visibility to **public**. For a private package, log the
   Dockge host in instead: `docker login ghcr.io` with a PAT that has
   `read:packages`.
3. In Dockge, create a stack and paste `compose.dockge.yaml` as-is — it already
   points at `ghcr.io/sodoffbaldrick/mealplanner:latest`. Set `TZ`, `PUID` and
   `PGID` for that host.
4. Start it. `./config` is created next to the stack's compose file and
   survives updates.
5. Updating is Dockge's **Pull** / **Update** — a new image replaces the code,
   the `./config` volume is untouched.

The image itself is built in CI, so the Docker daemon on the Dockge host only
needs to pull.

## Run it locally (dev, no Docker)

```bash
python app/server.py
```

Then <http://127.0.0.1:9019>. Outside a container it uses `./config` inside
the project instead of `/config`.

Three test entry points, all dependency-free:

```bash
python scripts/test_store.py             # store/config unit tests, temp folders
python scripts/selfcheck.py              # hermetic API/UI smoke, temp workspace
python scripts/smoke.py http://127.0.0.1:9019   # against a running server
```

Set `MEALPLANNER_SKIP_NETWORK=1` to skip the Wikimedia photo checks (CI does
this).

## Configuration

`config/config.toml`, re-read on restart. Environment variables win over the
file. The `config.toml` folder is the storage folder; every other data file
lives beside it.

| key | default | meaning |
| --- | --- | --- |
| `host` | `0.0.0.0` | bind address |
| `port` | `9019` | HTTP port |
| `planning_days` | `14` | days to show, 7–21; a value set in Settings wins over this |
| `slots` | `["dinner"]` | meals per day, in display order; lowercase names (`a-z`, `0-9`, `_`, `-`); add `"lunch"` etc. if you want them |
| `default_servings` | `2` | portions assumed when a recipe does not say |
| `image_hosts` | `[]` | optional host suffixes allowed for manual "From URL" photo downloads; empty allows any http(s) URL |

Env overrides: `MEALPLANNER_CONFIG`, `MEALPLANNER_HOST`, `MEALPLANNER_PORT`,
`MEALPLANNER_PLANNING_DAYS`. `MEALPLANNER_CONFIG` points at the config file
path; its parent folder becomes the storage folder. If it points at a directory
or the TOML is invalid, the server exits with a config error instead of
guessing. Unknown/legacy keys such as `database` and `backup_keep` are ignored.
If you change `port`, serve the container on that port too (the healthcheck
reads `MEALPLANNER_PORT`).

One setting is live rather than file-based: **Settings → Plan → Days ahead**
(7–21). It is stored in `config/settings.json` and wins over the config file;
reducing it hides entries without deleting them. A second dish per day is added
per day with the **+** button, not a global setting.

## Files in `config/`

### `recipes/<slug>.md`

One recipe per file. The filename stem is the recipe id and must start with a
letter or digit and contain only letters, digits, `.`, `_` or `-` (lowercase
kebab-case like `tomato-soup.md` works best). A dropped-in file appears on the
next page load without restarting; files with other names are ignored.

```markdown
# Tomato soup

- Servings: 4
- Minutes: 25
- Calories: 180
- Calories source: estimated
- Favourite: yes

## Ingredients

- 1 kg tomatoes
- 1 onion, chopped

## Method

1. Soften the onion in oil.
2. Add the tomatoes and simmer for 20 minutes.

## Notes

Use ripe tomatoes.
```

`Settings → Recipe prompt` contains the same format instructions as a
copyable prompt; its source is `app/recipe-prompt.txt`. Pasting recipe markdown
into **Add a recipe → Paste a recipe** and clicking **Save recipe** writes the
file verbatim; **Tidy up** previews parsed fields and warns about non-metric
units (oz/cups/lb), missing sections or unrecognised metadata lines. Photos are optional and
managed by the app (`config/images/`); the app can also search Wikimedia or
download from a supplied URL.

### `plan.md`

Human-readable Markdown; optional date sections plus weekly defaults:

```markdown
# Meal plan

## 2026-12-16

- dinner: tomato-soup
- dinner (second): garlic-bread

## Weekly defaults

- Friday dinner: pizza
```

A line can add `(serves 4)` before the colon and `off: Out` for no meal.
Explicit day entries win over weekly defaults; clearing one shows the default
again (the plan is virtual and merged at read time).

### Export

- `GET /api/export.json` — recipes, explicit plan entries, weekly defaults.
- `GET /api/export.md` — the same as readable Markdown.

Both are linked at the bottom of the page. Because everything is plain text,
copying `config/` (or versioning it) is the backup; there is no in-app backup or
restore tool.

## WebMCP

The page registers 13 tools through `document.modelContext` (falling back to
`navigator.modelContext`) when the browser supports it:

| tool | what it does |
| --- | --- |
| `searchRecipes` | text search, optional `maxMinutes`, `favouriteOnly`, `needsCalories` |
| `getRecipe` | one recipe by id or name |
| `getMealPlan` | the plan between today and +13 days |
| `tidyRecipe` | preview the text tidier without saving |
| `addRecipe` | add from pasted text or explicit ingredients/steps |
| `setRecipeCalories` | record kcal per portion, marked estimated or manual |
| `assignRecipeToDay` | plan a recipe on a date and slot |
| `setNoMeal` | mark a slot as no meal / out |
| `clearDaySlot` | remove a hand-set meal |
| `getWeeklyDefaults` | list repeating weekday rules |
| `setWeeklyDefault` | e.g. Friday dinner = pizza |
| `removeWeeklyDefault` | delete a repeating rule |
| `setRecipeImage` | fetch and store a Wikimedia photo |

Dates are `YYYY-MM-DD`, slots are the configured slot names, weekdays are `0`
(Monday) to `6` or a day name. Recipe ids are filename slugs (strings). Anything
outside the planning window is rejected.

### Calories

There is no nutrition service behind this app; adding one would mean an API key
and per-ingredient matching, which is a lot of machinery for a home kitchen. So
calories are either typed by you (`calories_source: "manual"`) or computed by
the agent you are talking to (`"estimated"`), and the page shows the difference
as `~520 kcal est.`.

A workable loop for an agent:

1. `searchRecipes({ needsCalories: true })`
2. estimate kcal per portion from each recipe's ingredients and portions
3. `setRecipeCalories({ recipeName, kcalPerPortion, estimated: true })`

Estimates are kept as given; nothing is recomputed later. Clearing the number
empties both the value and the provenance.

Two things to know:

- WebMCP needs a **secure context**. `http://localhost:9019` counts as one;
  `http://192.168.x.x:9019` does not, so the tools only appear on the machine
  itself unless you put it behind HTTPS.
- The browser decides whether an agent may call a mutating tool. The page only
  declares which tools exist and marks read-only ones as such.

WebMCP is young and the API moved during 2026 (the getter moved from
`navigator` to `document`). The page feature-detects both and does nothing if
neither exists; the JSON API is unaffected.

## JSON API

| method | path | notes |
| --- | --- | --- |
| `GET` | `/api/meta` | today, window, slots, weekdays |
| `GET` | `/api/recipe-prompt` | `{prompt}` text for the Settings → Recipe prompt box |
| `GET` | `/api/recipes` | `?q=&max_minutes=&favorite=1&missing_calories=1`; `q` matches recipe name and ingredient lines only |
| `POST` | `/api/recipes` | `{name?, text?, ingredients?, steps?, servings?, minutes?, calories?, calories_source?, favorite?, raw?, preserve?}` |
| `GET`/`PUT`/`DELETE` | `/api/recipes/{id}` | `id` is the filename slug; `PUT` merges only the keys you send |
| `GET`/`POST`/`DELETE` | `/api/recipes/{id}/image` | `POST {query?}` fetches from Wikimedia, `POST {url}` downloads yours |
| `POST` | `/api/recipes/tidy` | `{text}` → tidied preview |
| `PUT` | `/api/settings` | `{planning_days}` (7–21) |
| `GET` | `/api/plan` | `?start=&days=` |
| `POST` | `/api/plan` | `{date, slot?, position?, recipe_id or recipe, kind?: "recipe"|"off", label?}` |
| `DELETE` | `/api/plan/{date}/{slot}` | clear every dish in the slot |
| `DELETE` | `/api/plan/{date}/{slot}/{position}` | clear one dish |
| `DELETE` | `/api/plan/{date}` | clear a whole day |
| `GET` | `/api/recurring` | weekly defaults |
| `PUT`/`DELETE` | `/api/recurring/{weekday}/{slot}` | `{recipe_id or recipe, kind?, label?}` |
| `GET` | `/api/export.json` | JSON download |
| `GET` | `/api/export.md` | Markdown download |
| `GET` | `/api/health` | liveness (used by the container healthcheck) |

Errors are `{"error": "message"}` with a 4xx status. `POST /api/recipes` with
markdown `text` and `raw: true` writes the pasted markdown verbatim to
`recipes/<slug>.md`; `preserve: true` keeps supplied ingredient/step lines
without tidy normalisation (used after previewing parsed markdown).

## Notes

- There is no built-in password or user account. Keep it on your own network
  or put it behind your own proxy/VPN if needed; it is not built to face the
  internet.
- Photos come from Wikipedia/Wikimedia and are stored locally with credit and
  licence shown under the image. You can also point a recipe at your own image
  URL (add form → untick "Fetch a photo", or "From URL" on an existing recipe);
  the file is downloaded and kept locally, so the source can go away. Set
  `image_hosts` in `config.toml` to restrict manual URLs to trusted host
  suffixes if the app is exposed beyond your LAN.
- The icon is `app/static/favicon.svg` (a bowl on the app's green);
  `python scripts/make_icons.py` regenerates the PNG set from the same geometry,
  with no browser or image library involved.

## License

MIT — see [LICENSE](LICENSE). Do what you like with it, keep the copyright
notice.

No third-party code is bundled: the app is Python standard library and plain
JavaScript. Recipe photos are fetched at runtime from Wikimedia (or a URL you
give it) and are credited next to the image.
