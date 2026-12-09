# Meal Planner

A two-week meal planner for a household. Recipes live in a single SQLite file,
the photos next to it, and the whole thing runs in one small container.

- **Plan** today plus the next 13 days by default, adjustable from 7 to 21 in Settings.
- **Weekly defaults** so Friday is always pizza.
- **No meal / Out** as a real state, not an empty slot.
- **A second dish on any day** — a small **+** beside the day's dropdown when
  you want burgers *and* wedges, or a different main per person. Most days just
  show one.
- **Recipes** with ingredients, steps, portions, cook time, kcal per portion
  (typed, or estimated by an agent and marked `est.`), a favourite flag and an
  optional Wikimedia photo.
- **Paste a recipe** and the tidier splits ingredients from steps, fixes units,
  fractions and capitals. It is a deterministic text normaliser, no model calls.
- **Export** everything as JSON or Markdown.
- **WebMCP tools** so a browser agent can read the plan and add or plan recipes.
- **Daily backups** to `data/backups`, and import from JSON.
- **One password** set from Settings; open until you set it.

Python standard library only. No `pip install`, no build step, no JS framework.

## Run it (WSL2 + Docker)

```bash
docker compose up -d --build
```

Open <http://localhost:9019>. The first start creates:

```
./config/config.toml   settings (edit, then restart)
./data/meals.db        the database
./data/images/         saved recipe photos
```

Back up by copying `./data`. Restore by putting it back. Nothing else is stateful.

`docker run` without compose:

```bash
docker run -d --name mealplanner -p 9019:9019 \
  -v "$PWD/data:/data" -v "$PWD/config:/config" \
  -e TZ=Europe/Berlin mealplanner:local
```

`TZ` matters: the container's clock decides what "today" is. On a bind mount,
the container starts as root, fixes ownership of `./data` and `./config` to
`PUID:PGID`, then drops to that user — so you do not need to chown anything by
hand. Set `PUID`/`PGID` to your host user (`id -u`, `id -g`).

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
4. Start it. `./data` and `./config` are created next to the stack's compose
   file and persist across updates.
5. Updating is Dockge's **Pull** / **Update** — a new image replaces the code,
   the data volume is untouched.

The image itself is built in CI, so the Docker daemon on the Dockge host only
needs to pull.

## Run it locally (dev, no Docker)

```bash
python app/server.py
```

Then <http://127.0.0.1:9019>. Outside a container it writes its config and
database inside the project (`./config`, `./data`) instead of `/config` and
`/data`.

Two test entry points, both dependency-free:

```bash
python scripts/selfcheck.py              # hermetic: temp db, ephemeral port
python scripts/smoke.py http://127.0.0.1:9019   # against a running server
```

## Configuration

`config/config.toml`, re-read on restart. Environment variables win over the file.

| key | default | meaning |
| --- | --- | --- |
| `database` | `/data/meals.db` in the container, `./data/meals.db` locally | SQLite file; photos are stored in `images/` beside it |
| `host` | `0.0.0.0` | bind address |
| `port` | `9019` | HTTP port |
| `planning_days` | `14` | days to show, 7–21; a value set in Settings wins over this |
| `slots` | `["dinner"]` | meals per day, in display order; add `"lunch"` etc. if you ever want them |
| `default_servings` | `2` | portions assumed when a recipe does not say |
| `backup_keep` | `7` | how many daily JSON backups to keep in `data/backups` |

Env overrides: `MEALPLANNER_DB`, `MEALPLANNER_HOST`, `MEALPLANNER_PORT`,
`MEALPLANNER_PLANNING_DAYS`, `MEALPLANNER_CONFIG`. If you change `port`, serve
the container on that port too (the healthcheck reads `MEALPLANNER_PORT`).

One setting is live rather than file-based: **Settings → Plan → Days ahead**
(7–21). It is stored in the database and wins over the config file; reducing it
hides entries without deleting them. A second dish per day is added per day with
the **+** button, not a global setting.

## Export, backup, import

- `GET /api/export.json` — recipes, explicit plan entries, weekly defaults.
- `GET /api/export.md` — the same as readable Markdown.

Both are linked at the bottom of the page.

A JSON snapshot is written to `data/backups/mealplanner-YYYY-MM-DD.json` when the
server starts and again every hour (the first write of each day wins), keeping the
last `backup_keep` files. **Settings → Backups** lists them for download and has a
"Back up now" button.

**Settings → Import** restores one of those files, or any export:

- *Merge* (default) adds recipes you do not already have, matched by name, and
  restores plan entries and weekly defaults. Re-importing the same file changes
  nothing.
- *Replace everything* clears recipes, plan and weekly defaults first, then
  imports. The password and settings survive both modes.

Photos are not part of the JSON, so a restore leaves recipes without images; use
"Find photo" again if you want them back.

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
(Monday) to `6` or a day name. Anything outside the planning window is rejected.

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
| `GET` | `/api/recipes` | `?q=&max_minutes=&favorite=1&missing_calories=1` |
| `POST` | `/api/recipes` | `{name?, text?, ingredients?, steps?, servings?, minutes?, calories?, calories_source?, favorite?}` |
| `GET`/`PUT`/`DELETE` | `/api/recipes/{id}` | `PUT` merges only the keys you send |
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
| `GET` | `/api/auth/status` | `{enabled, authenticated}` (public) |
| `POST` | `/api/auth/login` | `{password}` → session cookie |
| `POST` | `/api/auth/logout` | clears the cookie |
| `POST` | `/api/auth/password` | `{current_password?, new_password}` |
| `POST` | `/api/auth/password/clear` | `{current_password}` |
| `GET` | `/api/backups` | list saved snapshots |
| `POST` | `/api/backup` | write one now |
| `GET` | `/api/backups/{name}` | download a snapshot |
| `POST` | `/api/import` | `{mode: "merge"|"replace", data: <export>}` |
| `GET` | `/api/health` | liveness (public, used by the container healthcheck) |

Errors are `{"error": "message"}` with a 4xx status.

## Password

The planner is open until you set a password. Open **Settings** at the bottom of
the page and pick one; from then on every page and every API call needs a session.

- One shared password, no user accounts. Stored as a PBKDF2-SHA256 hash in the
  database, never in the config file or a cookie.
- Sessions are signed, `HttpOnly`, `SameSite=Lax` cookies that last 30 days.
  Changing the password signs out every other device.
- Signing out clears the cookie on that device. Because sessions are stateless,
  a copy of a cookie would keep working until it expires; change the password if
  you think that has happened.
- Wrong passwords are throttled: 5 failures per address in 5 minutes, then a wait.
- "Remove password" on the same page reopens the planner.
- Forgot it? Stop the app and clear the row with any SQLite tool:
  `delete from settings where key = 'password_hash';` (the database file is
  `data/meals.db`). The planner reopens and you can set a new one.
- WebMCP tools run in the page, so they work while you are signed in and return
  `401` once the session ends.

## Notes

- Keep it on your own network. One password is a door, not a security model; it
  is not built to face the internet.
- Photos come from Wikipedia/Wikimedia and are stored locally with credit and
  licence shown under the image. You can also point a recipe at your own image
  URL (add form → untick "Fetch a photo", or "From URL" on an existing recipe);
  the file is downloaded and kept locally, so the source can go away.
- The icon is `app/static/favicon.svg` (a bowl on the app's green);
  `python scripts/make_icons.py` regenerates the PNG set from the same geometry,
  with no browser or image library involved.
- The plan is virtual: weekly defaults are merged in at read time, so changing a
  default changes every future matching weekday at once. A meal set by hand on a
  specific day always wins; `DELETE` that day and the default shows again.

## License

MIT — see [LICENSE](LICENSE). Do what you like with it, keep the copyright
notice.

No third-party code is bundled: the app is Python standard library and plain
JavaScript. Recipe photos are fetched at runtime from Wikimedia (or a URL you
give it) and are credited next to the image.
