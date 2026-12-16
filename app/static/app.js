'use strict';

/* Meal Planner UI. Vanilla JS, no build step, no dependencies. */

const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
  'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

const state = {
  meta: null,
  recipes: [],
  plan: null,
  rules: [],
  filters: { q: '', favorite: false, minutes: null },
  expanded: new Set(),
  extra: new Set(),
};

/* ----------------------------------------------------------- utilities */

const el = (selector) => document.querySelector(selector);

function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2).toLowerCase(), value);
    else node.setAttribute(key, value === true ? '' : String(value));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

const option = (value, text) => h('option', { value }, text);
const recipeUrl = (id, suffix = '') => `/api/recipes/${encodeURIComponent(id)}${suffix}`;
const looksLikeRecipeMarkdown = (text) => /^##\s+(Ingredients|Method|Steps|Directions|Instructions|Preparation|Notes)\b/im.test(text)
  || /^[-*]\s*(Servings|Portions|Minutes|Calories|Calories source|Favourite|Favorite)\s*:/im.test(text);
const cap = (text) => text.charAt(0).toUpperCase() + text.slice(1);
const ymd = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;

function parseYmd(value) {
  const [year, month, day] = String(value).split('-').map(Number);
  return new Date(year, month - 1, day);
}

function shortDate(iso) {
  const d = parseYmd(iso);
  return `${WEEKDAYS[d.getDay()]} ${d.getDate()} ${MONTHS[d.getMonth()]}`;
}

function longDate(iso) {
  const d = parseYmd(iso);
  return `${WEEKDAYS[d.getDay()]} ${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
}

let toastTimer = null;
function toast(message) {
  const node = el('#toast');
  node.textContent = message;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, 2600);
}

async function api(method, path, body) {
  const options = { method, headers: {} };
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { /* non-JSON error page */ }
  if (!response.ok) {
    throw new Error((data && data.error) || `${response.status} ${response.statusText}`);
  }
  return data;
}

/* ------------------------------------------------------------- refresh */

async function refresh() {
  const [meta, recipes, plan, rules] = await Promise.all([
    api('GET', '/api/meta'),
    api('GET', '/api/recipes'),
    api('GET', '/api/plan'),
    api('GET', '/api/recurring'),
  ]);
  state.meta = meta;
  state.recipes = recipes.recipes;
  state.plan = plan;
  state.rules = rules.rules;

  applyMeta();
  el('#range').textContent = `${shortDate(plan.start)} – ${shortDate(plan.end)}`;
  renderToday();
  renderPlan();
  renderRecipes();
  renderRules();
  renderRuleRecipeOptions();
}

function applyMeta() {
  const meta = state.meta;
  el('#today-section').hidden = false;
  el('#today-date').textContent = longDate(meta.today);

  const weekdaySelect = el('#r-weekday');
  if (!weekdaySelect.options.length) {
    meta.weekdays.forEach((name, index) => weekdaySelect.append(option(String(index), name)));
  }
  const slotSelect = el('#r-slot');
  if (!slotSelect.options.length) {
    meta.slots.forEach((slot) => slotSelect.append(option(slot, cap(slot))));
  }

  const daysSelect = el('#planning-days');
  if (!daysSelect.options.length) {
    for (let count = meta.min_days; count <= meta.max_days; count += 1) {
      daysSelect.append(option(String(count), `${count} days`));
    }
  }
  daysSelect.value = String(meta.planning_days);
  el('#r-slot-field').hidden = meta.slots.length === 1;
  el('#rules-row').classList.toggle('three', meta.slots.length > 1);
  el('#rules-row').classList.toggle('two', meta.slots.length === 1);
}

/* ----------------------------------------------------------------- plan */

function maxMeals() {
  return (state.meta && state.meta.max_meals) || 2;
}

function entryMap() {
  const map = new Map();
  for (const entry of state.plan ? state.plan.entries : []) {
    map.set(`${entry.date}|${entry.slot}|${entry.position || 0}`, entry);
  }
  return map;
}

function recipeById(id) {
  return state.recipes.find((recipe) => recipe.id === id) || null;
}

function weeklyPill() {
  return h('span', { class: 'pill', title: 'From a weekly default' },
    h('span', { class: 'pill-mark' }, '↻'),
    h('span', { class: 'pill-text' }, 'weekly'),
  );
}

function slotControl(day, slot, position, entry, options = {}) {
  const { showLabel = true, canAdd = false, canRemove = false } = options;
  const key = `${day}|${slot}`;

  const wrap = h('div', { class: 'slot' });
  if (!showLabel) wrap.classList.add('single');
  if (canAdd || canRemove) wrap.classList.add('has-action');
  if (!entry) wrap.classList.add('is-empty');
  if (entry && entry.kind === 'off') wrap.classList.add('is-off');

  const name = h('span', { class: 'slot-name' }, cap(slot));
  if (showLabel && entry && entry.source === 'recurring') {
    name.append(weeklyPill());
  }

  const where = showLabel ? `${cap(slot)}${position ? ' (second)' : ''} on ` : '';
  const select = h('select', { 'aria-label': `${where}${day}` });
  select.dataset.date = day;
  select.dataset.slot = slot;
  select.dataset.position = String(position);

  const empty = position
    ? (entry ? '— not planned —' : '— second dish —')
    : (entry ? '— not planned —' : '— add —');
  select.append(option('', empty));
  select.append(option('off', 'No meal'));
  select.append(option('off:Out', 'Out'));
  for (const recipe of state.recipes) select.append(option(String(recipe.id), recipe.name));

  let value = '';
  if (entry) {
    if (entry.kind === 'off') {
      const label = entry.label || 'No meal';
      if (label !== 'No meal' && label !== 'Out') {
        select.append(option(`off:${label}`, label));
      }
      value = label === 'No meal' ? 'off' : `off:${label}`;
    } else if (entry.recipe_id) {
      value = String(entry.recipe_id);
    }
  }
  select.value = value;
  select.addEventListener('change', onSlotChange);

  if (showLabel) wrap.append(name);
  wrap.append(select);

  if (canAdd) {
    const add = h('button', {
      type: 'button',
      class: 'slot-action',
      title: 'Add a second dish for this day',
      'aria-label': 'Add a second dish for this day',
    }, '+');
    add.addEventListener('click', () => {
      state.extra.add(key);
      renderToday();
      renderPlan();
    });
    wrap.append(add);
  }

  if (canRemove) {
    const remove = h('button', {
      type: 'button',
      class: 'slot-action',
      title: 'Remove the second dish',
      'aria-label': 'Remove the second dish',
    }, '×');
    remove.addEventListener('click', () => removeSecondDish(day, slot));
    wrap.append(remove);
  }

  return wrap;
}

async function removeSecondDish(day, slot) {
  state.extra.delete(`${day}|${slot}`);
  try {
    await api('DELETE', `/api/plan/${day}/${slot}/1`);
  } catch (err) {
    if (!/nothing planned/i.test(err.message)) {
      toast(err.message);
      return;
    }
  }
  await refresh();
}

async function onSlotChange(event) {
  const select = event.currentTarget;
  const day = select.dataset.date;
  const slot = select.dataset.slot;
  const position = Number(select.dataset.position || 0);
  const value = select.value;
  select.disabled = true;

  try {
    if (value === '') {
      if (position === 1) state.extra.delete(`${day}|${slot}`);
      try { await api('DELETE', `/api/plan/${day}/${slot}/${position}`); }
      catch (err) { if (!/nothing planned/i.test(err.message)) throw err; }
    } else if (value === 'off') {
      await api('POST', '/api/plan', { date: day, slot, position, kind: 'off', label: 'No meal' });
    } else if (value.startsWith('off:')) {
      await api('POST', '/api/plan', { date: day, slot, position, kind: 'off', label: value.slice(4) });
    } else {
      await api('POST', '/api/plan', { date: day, slot, position, recipe_id: value });
    }
    await refresh();
  } catch (err) {
    toast(err.message);
    select.disabled = false;
  }
}

function appendSlots(container, day, slots, entries, showLabel) {
  for (const slot of slots) {
    const key = `${day}|${slot}`;
    const first = entries.get(`${key}|0`);
    const second = entries.get(`${key}|1`);
    const expanded = state.extra.has(key);

    container.append(slotControl(day, slot, 0, first, {
      showLabel,
      canAdd: !second && !expanded,
    }));

    if (second || expanded) {
      container.append(slotControl(day, slot, 1, second, {
        showLabel,
        canRemove: true,
      }));
    }
  }
}

function renderToday() {
  const container = el('#today-slots');
  container.replaceChildren();
  if (!state.meta || !state.plan) return;
  const entries = entryMap();
  const today = state.meta.today;
  const labelled = state.meta.slots.length > 1;
  container.style.setProperty('--slots', String(state.meta.slots.length));
  appendSlots(container, today, state.meta.slots, entries, labelled);

  const body = el('#today-body');
  for (const stale of body.querySelectorAll('.day-photo, .day-photos')) stale.remove();
  const photo = dayPhoto(today, entries);
  if (photo) body.prepend(photo);
}

function renderPlan() {
  const container = el('#plan');
  container.replaceChildren();
  if (!state.meta || !state.plan) return;

  const entries = entryMap();
  const today = state.meta.today;
  const single = state.meta.slots.length === 1;
  const last = parseYmd(state.plan.end);
  let cursor = parseYmd(state.plan.start);
  // Today has its own strip at the top; start the list at tomorrow.
  if (ymd(cursor) === today) {
    cursor = new Date(cursor.getFullYear(), cursor.getMonth(), cursor.getDate() + 1);
  }

  while (cursor <= last) {
    const date = ymd(cursor);
    const header = h('div', { class: 'day-head' },
      h('span', {}, WEEKDAYS[cursor.getDay()]),
      h('span', { class: 'num' }, `${cursor.getDate()} ${MONTHS[cursor.getMonth()]}`),
    );
    if (date === today) header.append(h('span', { class: 'pill' }, 'today'));

    let kcal = 0;
    let recurring = false;
    for (const slot of state.meta.slots) {
      for (let position = 0; position < maxMeals(); position += 1) {
        const entry = entries.get(`${date}|${slot}|${position}`);
        if (!entry) continue;
        if (entry.source === 'recurring') recurring = true;
        if (entry.kind === 'recipe' && entry.recipe_id) {
          const recipe = recipeById(entry.recipe_id);
          if (recipe && recipe.calories) kcal += recipe.calories;
        }
      }
    }
    // With one slot per day the marker belongs in the header, not next to a label.
    if (single && recurring) header.append(weeklyPill());
    if (kcal) header.append(h('span', { class: 'kcal' }, `~${kcal} kcal`));

    const slots = h('div', { class: 'slots' });
    slots.style.setProperty('--slots', String(state.meta.slots.length));
    appendSlots(slots, date, state.meta.slots, entries, !single);

    const article = h('article', { class: `day${date === today ? ' today' : ''}` }, header, slots);
    const photo = dayPhoto(date, entries);
    container.append(photo ? h('div', { class: 'day-row' }, photo, article) : article);
    cursor = new Date(cursor.getFullYear(), cursor.getMonth(), cursor.getDate() + 1);
  }
}

function dayPhoto(date, entries) {
  const photos = [];
  for (const slot of state.meta.slots) {
    for (let position = 0; position < maxMeals(); position += 1) {
      const entry = entries.get(`${date}|${slot}|${position}`);
      if (!entry || entry.kind !== 'recipe' || !entry.recipe_id) continue;
      const recipe = recipeById(entry.recipe_id);
      if (!recipe || !recipe.image) continue;
      photos.push(h('img', {
        class: 'day-photo',
        src: recipe.image.url,
        alt: '',
        loading: 'lazy',
        onerror: (event) => event.currentTarget.remove(),
      }));
    }
  }
  if (!photos.length) return null;
  return photos.length === 1 ? photos[0] : h('div', { class: 'day-photos' }, photos);
}

/* -------------------------------------------------------------- recipes */

function visibleRecipes() {
  const query = state.filters.q.trim().toLowerCase();
  const max = state.filters.minutes;
  return state.recipes.filter((recipe) => {
    if (state.filters.favorite && !recipe.favorite) return false;
    if (max && !(recipe.minutes && recipe.minutes <= max)) return false;
    if (!query) return true;
    const haystack = [recipe.name, ...(recipe.ingredients || [])].join(' ').toLowerCase();
    return haystack.includes(query);
  });
}

function metaLine(recipe) {
  const parts = [];
  if (recipe.servings) parts.push(`${recipe.servings} portions`);
  if (recipe.minutes) parts.push(`${recipe.minutes} min`);
  if (recipe.calories) {
    parts.push(`~${recipe.calories} kcal${recipe.calories_source === 'estimated' ? ' est.' : ''}`);
  }
  return parts.join(' · ') || 'no details';
}

function renderRecipes() {
  const list = el('#recipes-list');
  list.replaceChildren();
  const visible = visibleRecipes();
  for (const recipe of visible) list.append(recipeItem(recipe));
  el('#recipes-empty').hidden = visible.length > 0;
  el('#recipes-empty').textContent = state.recipes.length
    ? 'No recipes match.'
    : 'No recipes yet. Add one above.';
  el('#recipe-count').textContent = `${state.recipes.length} saved`;
  syncChips();
}

function recipeItem(recipe) {
  const thumb = recipe.image
    ? h('img', { class: 'thumb', src: recipe.image.url, alt: '', loading: 'lazy' })
    : h('div', { class: 'thumb', 'aria-hidden': 'true' }, recipe.name.slice(0, 1));

  const open = h('button', { type: 'button', class: 'recipe-open', 'aria-expanded': state.expanded.has(recipe.id) ? 'true' : 'false' },
    thumb,
    h('span', { class: 'recipe-text' },
      h('span', { class: 'recipe-name' }, recipe.name),
      h('span', { class: 'recipe-meta' }, metaLine(recipe)),
    ),
  );
  open.addEventListener('click', () => {
    if (state.expanded.has(recipe.id)) state.expanded.delete(recipe.id);
    else state.expanded.add(recipe.id);
    renderRecipes();
  });

  const star = h('button', {
    type: 'button',
    class: 'star',
    'aria-pressed': recipe.favorite ? 'true' : 'false',
    'aria-label': recipe.favorite ? `Remove ${recipe.name} from favourites` : `Make ${recipe.name} a favourite`,
  }, recipe.favorite ? '★' : '☆');
  star.addEventListener('click', () => toggleFavorite(recipe));

  const item = h('li', { class: 'recipe' }, h('div', { class: 'recipe-row' }, open, star));
  if (state.expanded.has(recipe.id)) item.append(recipeBody(recipe));
  return item;
}

function recipeBody(recipe) {
  const body = h('div', { class: 'recipe-body' });

  if (recipe.image) {
    body.append(h('img', { class: 'photo', src: recipe.image.url, alt: recipe.name, loading: 'lazy' }));
    const creditText = [recipe.image.credit, recipe.image.license].filter(Boolean).join(' · ');
    const credit = h('p', { class: 'credit' });
    if (creditText) credit.append(`${creditText} · `);
    credit.append(h('a', { href: recipe.image.source, target: '_blank', rel: 'noreferrer noopener' }, 'source'));
    body.append(credit);
  }

  if (recipe.ingredients && recipe.ingredients.length) {
    body.append(h('h4', {}, 'Ingredients'));
    body.append(h('ul', {}, recipe.ingredients.map((item) => h('li', {}, item))));
  }
  if (recipe.steps && recipe.steps.length) {
    body.append(h('h4', {}, 'Steps'));
    body.append(h('ol', {}, recipe.steps.map((step) => h('li', {}, step))));
  }
  if (recipe.notes) body.append(h('p', { class: 'hint' }, recipe.notes));

  const actions = h('div', { class: 'rule-actions' });

  const photoBtn = h('button', { type: 'button', class: 'btn small' }, recipe.image ? 'New photo' : 'Find photo');
  photoBtn.addEventListener('click', async () => {
    photoBtn.disabled = true;
    photoBtn.textContent = 'Finding…';
    try {
      const result = await api('POST', recipeUrl(recipe.id, '/image'), {});
      Object.assign(recipe, result.recipe);
      renderRecipes();
      toast(result.recipe.image ? 'Photo saved' : 'No photo found');
    } catch (err) {
      toast(err.message);
      photoBtn.disabled = false;
      photoBtn.textContent = recipe.image ? 'New photo' : 'Find photo';
    }
  });
  actions.append(photoBtn);

  const urlBtn = h('button', { type: 'button', class: 'btn small' }, 'From URL');
  urlBtn.addEventListener('click', async () => {
    const url = prompt('Image URL (http or https)');
    if (!url) return;
    try {
      const result = await api('POST', recipeUrl(recipe.id, '/image'), { url: url.trim() });
      Object.assign(recipe, result.recipe);
      renderRecipes();
      toast('Photo saved');
    } catch (err) {
      toast(err.message);
    }
  });
  actions.append(urlBtn);

  if (recipe.image) {
    const removePhoto = h('button', { type: 'button', class: 'btn small' }, 'Remove photo');
    removePhoto.addEventListener('click', async () => {
      try {
        const result = await api('DELETE', recipeUrl(recipe.id, '/image'));
        Object.assign(recipe, result.recipe);
        renderRecipes();
      } catch (err) { toast(err.message); }
    });
    actions.append(removePhoto);
  }

  const remove = h('button', { type: 'button', class: 'btn small' }, 'Delete recipe');
  remove.addEventListener('click', async () => {
    if (!confirm(`Delete "${recipe.name}"?`)) return;
    try {
      await api('DELETE', recipeUrl(recipe.id));
      state.expanded.delete(recipe.id);
      await refresh();
      toast('Recipe deleted');
    } catch (err) { toast(err.message); }
  });
  actions.append(remove);

  body.append(actions);
  body.append(editForm(recipe));
  return body;
}

function editForm(recipe) {
  const name = h('input', { type: 'text', value: recipe.name });
  const portions = h('input', { type: 'number', min: '1', inputmode: 'numeric', value: recipe.servings ?? '' });
  const minutes = h('input', { type: 'number', min: '0', inputmode: 'numeric', value: recipe.minutes ?? '' });
  const calories = h('input', { type: 'number', min: '0', inputmode: 'numeric', value: recipe.calories ?? '' });
  const ingredients = h('textarea', { rows: '6' });
  ingredients.value = (recipe.ingredients || []).join('\n');
  const steps = h('textarea', { rows: '6' });
  steps.value = (recipe.steps || []).join('\n');
  const hint = h('span', { class: 'hint' });

  const field = (label, control) => h('label', { class: 'field' }, h('span', {}, label), control);
  const toLines = (control) => control.value.split('\n').map((line) => line.trim()).filter(Boolean);
  const toNumber = (control) => (control.value.trim() === '' ? undefined : Number(control.value));

  const form = h('form', { class: 'form' },
    field('Name', name),
    h('div', { class: 'row three' },
      field('Portions', portions),
      field('Minutes', minutes),
      field('kcal / portion', calories),
    ),
    field('Ingredients', ingredients),
    field('Steps', steps),
    h('div', { class: 'row wrap' }, h('button', { class: 'btn primary', type: 'submit' }, 'Save changes'), hint),
  );

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    hint.textContent = 'Saving…';
    try {
      const result = await api('PUT', recipeUrl(recipe.id), {
        name: name.value.trim(),
        servings: toNumber(portions),
        minutes: toNumber(minutes),
        calories: toNumber(calories),
        ingredients: toLines(ingredients),
        steps: toLines(steps),
      });
      Object.assign(recipe, result.recipe);
      state.expanded.add(recipe.id);
      await refresh();
      toast('Recipe updated');
    } catch (err) {
      hint.textContent = err.message;
    }
  });

  return h('details', { class: 'edit' }, h('summary', {}, 'Edit details'), form);
}

async function toggleFavorite(recipe) {
  try {
    const result = await api('PUT', recipeUrl(recipe.id), { favorite: !recipe.favorite });
    Object.assign(recipe, result.recipe);
    renderRecipes();
    renderRuleRecipeOptions();
  } catch (err) { toast(err.message); }
}

function syncChips() {
  document.querySelectorAll('#chips .chip').forEach((chip) => {
    if (chip.dataset.favorite) chip.setAttribute('aria-pressed', state.filters.favorite ? 'true' : 'false');
    if (chip.dataset.minutes) {
      chip.setAttribute('aria-pressed', Number(chip.dataset.minutes) === state.filters.minutes ? 'true' : 'false');
    }
  });
}

/* ---------------------------------------------------------- weekly rules */

function renderRules() {
  const list = el('#rules-list');
  list.replaceChildren();
  for (const rule of state.rules) {
    const what = rule.kind === 'off' ? (rule.label || 'No meal') : rule.recipe_name;
    const remove = h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Remove default' }, '×');
    remove.addEventListener('click', async () => {
      try {
        await api('DELETE', `/api/recurring/${rule.weekday}/${rule.slot}`);
        await refresh();
      } catch (err) { toast(err.message); }
    });
    list.append(h('li', {},
      h('span', { class: 'rule-text' }, state.meta && state.meta.slots.length > 1
        ? `${rule.weekday_name} · ${cap(rule.slot)} · ${what}`
        : `${rule.weekday_name} · ${what}`),
      remove,
    ));
  }
  el('#rules-empty').hidden = state.rules.length > 0;
}

function renderRuleRecipeOptions() {
  const select = el('#r-recipe');
  const previous = select.value;
  select.replaceChildren(option('off', 'No meal'));
  for (const recipe of state.recipes) select.append(option(String(recipe.id), recipe.name));
  if (previous && [...select.options].some((o) => o.value === previous)) select.value = previous;
}

/* ------------------------------------------------------------ add recipe */

function linesFrom(selector) {
  return el(selector).value.split('\n').map((line) => line.trim()).filter(Boolean);
}

function numberFrom(selector) {
  const value = el(selector).value.trim();
  return value === '' ? undefined : Number(value);
}

async function tidyPaste() {
  const text = el('#paste').value.trim();
  const hint = el('#tidy-hint');
  const form = el('#add-form');
  delete form.dataset.markdownParsed;
  if (!text) { hint.textContent = 'Paste something first.'; return; }

  const button = el('#tidy');
  button.disabled = true;
  try {
    const result = await api('POST', '/api/recipes/tidy', { text });
    const tidy = result.tidy;
    if (tidy.markdown) form.dataset.markdownParsed = '1';
    if (tidy.name && !el('#f-name').value.trim()) el('#f-name').value = tidy.name;
    if (tidy.servings && !el('#f-portions').value.trim()) el('#f-portions').value = tidy.servings;
    if (tidy.minutes != null && !el('#f-minutes').value.trim()) el('#f-minutes').value = tidy.minutes;
    if (tidy.calories != null && !el('#f-calories').value.trim()) el('#f-calories').value = tidy.calories;
    if (tidy.favorite) el('#f-favorite').checked = true;
    if (tidy.ingredients.length) el('#f-ingredients').value = tidy.ingredients.join('\n');
    if (tidy.steps.length) el('#f-steps').value = tidy.steps.join('\n');
    const warnings = tidy.warnings || [];
    if (tidy.markdown) {
      const summary = `Recipe markdown parsed: ${tidy.ingredients.length} ingredients and ${tidy.steps.length} steps. Save recipe writes it as a .md file.`;
      hint.textContent = warnings.length ? `${summary} ${warnings.join(' ')}` : summary;
    } else {
      hint.textContent = warnings.length
        ? warnings.join(' ')
        : `Split ${tidy.ingredients.length} ingredients and ${tidy.steps.length} steps.`;
    }
  } catch (err) {
    hint.textContent = err.message;
  } finally {
    button.disabled = false;
  }
}

async function submitRecipe(event) {
  event.preventDefault();
  const form = event.target;
  const button = form.querySelector('button[type="submit"]');
  const hint = el('#save-hint');

  const paste = el('#paste').value.trim();
  const ingredients = linesFrom('#f-ingredients');
  const steps = linesFrom('#f-steps');
  const name = el('#f-name').value.trim();
  const servings = numberFrom('#f-portions');
  const minutes = numberFrom('#f-minutes');
  const calories = numberFrom('#f-calories');
  const favorite = el('#f-favorite').checked;
  const untouchedMarkdown = paste && looksLikeRecipeMarkdown(paste)
    && !ingredients.length && !steps.length && !name
    && servings === undefined && minutes === undefined && calories === undefined
    && !favorite && !el('#f-photo-url').value.trim();
  let body;
  if (untouchedMarkdown) {
    body = { text: paste, raw: true };
  } else {
    body = { favorite: favorite ? true : undefined };
    if (name) body.name = name;
    if (servings !== undefined) body.servings = servings;
    if (minutes !== undefined) body.minutes = minutes;
    if (calories !== undefined) body.calories = calories;
    if (paste) body.text = paste;
    if (form.dataset.markdownParsed === '1') body.preserve = true;
    if (ingredients.length) body.ingredients = ingredients;
    if (steps.length) body.steps = steps;
  }

  button.disabled = true;
  hint.textContent = 'Saving…';
  try {
    const created = (await api('POST', '/api/recipes', body)).recipe;
    let photoNote = '';
    const photoUrl = el('#f-photo-url').value.trim();
    if (!untouchedMarkdown && el('#f-photo').checked) {
      try {
        await api('POST', recipeUrl(created.id, '/image'), {});
      } catch {
        photoNote = ' (no photo found)';
      }
    } else if (photoUrl) {
      try {
        await api('POST', recipeUrl(created.id, '/image'), { url: photoUrl });
      } catch {
        photoNote = ' (photo URL failed)';
      }
    }

    event.target.reset();
    delete form.dataset.markdownParsed;
    el('#photo-url-field').hidden = true;
    el('#add-details').open = false;
    hint.textContent = '';
    await refresh();
    toast(`Saved ${created.name}${photoNote}`);
  } catch (err) {
    hint.textContent = err.message;
  } finally {
    button.disabled = false;
  }
}

async function submitRule(event) {
  event.preventDefault();
  const weekday = el('#r-weekday').value;
  const slot = el('#r-slot').value;
  const value = el('#r-recipe').value;
  const body = value === 'off' ? { kind: 'off', label: 'No meal' } : { recipe_id: value };
  try {
    await api('PUT', `/api/recurring/${weekday}/${slot}`, body);
    await refresh();
    toast('Weekly default saved');
  } catch (err) { toast(err.message); }
}

/* ---------------------------------------------------------------- wiring */

function bindEvents() {
  el('#jump-recipes').addEventListener('click', () => {
    el('#recipes').scrollIntoView({ behavior: 'smooth', block: 'start' });
  });

  el('#search').addEventListener('input', (event) => {
    state.filters.q = event.target.value;
    renderRecipes();
  });

  for (const chip of document.querySelectorAll('#chips .chip')) {
    chip.addEventListener('click', () => {
      if (chip.dataset.favorite) state.filters.favorite = !state.filters.favorite;
      if (chip.dataset.minutes) {
        const minutes = Number(chip.dataset.minutes);
        state.filters.minutes = state.filters.minutes === minutes ? null : minutes;
      }
      renderRecipes();
    });
  }

  el('#tidy').addEventListener('click', tidyPaste);
  el('#add-form').addEventListener('submit', submitRecipe);
  el('#rules-form').addEventListener('submit', submitRule);

  el('#planning-days').addEventListener('change', async () => {
    const message = el('#planning-msg');
    const days = Number(el('#planning-days').value);
    message.textContent = 'Saving…';
    try {
      const result = await api('PUT', '/api/settings', { planning_days: days });
      await refresh();
      message.textContent = `Showing ${result.planning_days} days.`;
      toast(`Plan window: ${result.planning_days} days`);
    } catch (err) {
      message.textContent = err.message;
      el('#planning-days').value = String(state.meta.planning_days);
    }
  });

  const photoToggle = el('#f-photo');
  const syncPhotoUrl = () => { el('#photo-url-field').hidden = photoToggle.checked; };
  photoToggle.addEventListener('change', syncPhotoUrl);
  syncPhotoUrl();

  el('#copy-prompt').addEventListener('click', async () => {
    const message = el('#copy-prompt-msg');
    const area = el('#recipe-prompt');
    const text = area.value;
    if (!text) { message.textContent = 'Prompt not loaded yet.'; return; }
    try {
      await navigator.clipboard.writeText(text);
      message.textContent = 'Copied.';
    } catch {
      area.focus();
      area.select();
      document.execCommand('copy');
      message.textContent = 'Copied.';
    }
    setTimeout(() => { message.textContent = ''; }, 2000);
  });
}

/* -------------------------------------------------------------- settings */

async function loadRecipePrompt() {
  try {
    const data = await api('GET', '/api/recipe-prompt');
    el('#recipe-prompt').value = data.prompt || '';
  } catch (err) {
    el('#recipe-prompt').value = '';
    el('#copy-prompt-msg').textContent = err.message;
  }
}

function openSettingsFromLink() {
  const wanted = location.hash === '#settings' || new URLSearchParams(location.search).has('settings');
  if (wanted) el('#settings').open = true;
}

/* ---------------------------------------------------------------- WebMCP */

function getMcp() {
  if (typeof document !== 'undefined' && document.modelContext) return document.modelContext;
  if (typeof navigator !== 'undefined' && navigator.modelContext) return navigator.modelContext;
  return null;
}

const okResult = (data) => ({
  content: [{ type: 'text', text: typeof data === 'string' ? data : JSON.stringify(data, null, 2) }],
});

const errResult = (message) => ({
  isError: true,
  content: [{ type: 'text', text: `Error: ${message}` }],
});

async function run(fn) {
  try {
    return okResult(await fn());
  } catch (err) {
    return errResult(err.message || String(err));
  }
}

function defaultSlot() {
  return (state.meta && state.meta.slots && state.meta.slots[0]) || 'dinner';
}

function weekdayIndex(value) {  if (typeof value === 'number' || /^\d$/.test(String(value))) return Number(value);
  const names = (state.meta && state.meta.weekdays) || [];
  const index = names.findIndex((name) => name.toLowerCase() === String(value).toLowerCase());
  if (index < 0) throw new Error('weekday must be 0-6 (0 = Monday) or a weekday name');
  return index;
}

async function resolveRecipeId({ recipeId, recipeName }) {
  if (recipeId) return String(recipeId);
  if (!recipeName) throw new Error('give recipeId or recipeName');
  const found = await api('GET', `/api/recipes?q=${encodeURIComponent(recipeName)}`);
  const exact = found.recipes.find((r) => r.name.toLowerCase() === String(recipeName).toLowerCase());
  if (exact) return exact.id;
  if (found.recipes.length === 1) return found.recipes[0].id;
  if (found.recipes.length > 1) throw new Error(`"${recipeName}" matches several recipes; use recipeId`);
  throw new Error(`no recipe named "${recipeName}"`);
}

function buildTools() {
  const meta = state.meta || {};
  const slots = (meta.slots || ['breakfast', 'lunch', 'dinner']).join(', ');
  const window = meta.window_start
    ? `Plan only between ${meta.window_start} and ${meta.window_end} (inclusive).`
    : '';

  return [
    {
      name: 'searchRecipes',
      title: 'Search recipes',
      description: `Search the recipe box by free text (name or ingredients). Returns full recipes including ingredients and steps, portions, and calories with calories_source ("manual" or "estimated"). Slots are: ${slots}. ${window}`,
      inputSchema: {
        type: 'object',
        properties: {
          query: { type: 'string', description: 'Text to match; leave empty for every recipe' },
          maxMinutes: { type: 'integer', description: 'Only recipes that take at most this many minutes' },
          favouriteOnly: { type: 'boolean', description: 'Only starred/favourite recipes' },
          needsCalories: { type: 'boolean', description: 'Only recipes that have no kcal value yet' },
        },
        additionalProperties: false,
      },
      readOnly: true,
      execute: ({ query = '', maxMinutes, favouriteOnly, needsCalories }) => run(async () => {
        const params = new URLSearchParams();
        if (query) params.set('q', query);
        if (maxMinutes) params.set('max_minutes', String(maxMinutes));
        if (favouriteOnly) params.set('favorite', '1');
        if (needsCalories) params.set('missing_calories', '1');
        return api('GET', `/api/recipes?${params.toString()}`);
      }),
    },
    {
      name: 'getRecipe',
      title: 'Get one recipe',
      description: 'Fetch a single recipe by id or by name, with ingredients, steps, portions, minutes and calories.',
      inputSchema: {
        type: 'object',
        properties: {
          id: { type: 'string', description: 'Recipe id (filename slug)' },
          name: { type: 'string', description: 'Recipe name (exact or partial)' },
        },
        additionalProperties: false,
      },
      readOnly: true,
      execute: ({ id, name }) => run(async () => {
        if (id) return (await api('GET', recipeUrl(id))).recipe;
        if (!name) throw new Error('give id or name');
        const found = await api('GET', `/api/recipes?q=${encodeURIComponent(name)}`);
        const exact = found.recipes.find((r) => r.name.toLowerCase() === name.toLowerCase());
        if (exact) return exact;
        if (found.recipes.length) return found.recipes[0];
        throw new Error(`no recipe matching "${name}"`);
      }),
    },
    {
      name: 'getMealPlan',
      title: 'Read the meal plan',
      description: `Read the plan for up to two weeks. Entries have kind "recipe" (with recipe_id, recipe_name) or "off" (no meal, e.g. eating out). source "recurring" means a weekly default, "plan" means set by hand. ${window}`,
      inputSchema: {
        type: 'object',
        properties: {
          startDate: { type: 'string', description: 'ISO date YYYY-MM-DD; defaults to today' },
          days: { type: 'integer', description: 'How many days to return, default 14' },
        },
        additionalProperties: false,
      },
      readOnly: true,
      execute: ({ startDate, days }) => run(async () => {
        const params = new URLSearchParams();
        if (startDate) params.set('start', startDate);
        if (days) params.set('days', String(days));
        const suffix = params.toString() ? `?${params.toString()}` : '';
        return api('GET', `/api/plan${suffix}`);
      }),
    },
    {
      name: 'tidyRecipe',
      title: 'Tidy pasted recipe text',
      description: 'Clean up raw recipe text without saving it: splits ingredients from steps, normalises units and fractions, fixes capitalisation. Use this to preview before addRecipe.',
      inputSchema: {
        type: 'object',
        properties: {
          text: { type: 'string', description: 'Raw recipe text as pasted' },
          name: { type: 'string', description: 'Optional name, if the text has no title' },
        },
        required: ['text'],
        additionalProperties: false,
      },
      readOnly: true,
      execute: ({ text, name }) => run(async () => (await api('POST', '/api/recipes/tidy', { text, name })).tidy),
    },
    {
      name: 'addRecipe',
      title: 'Add a recipe',
      description: `Add a recipe to the box. Pass raw "text" to have it tidied automatically, or give ingredients and steps as arrays. Optional portions, minutes, kcal per portion and a favourite flag. ${window}`,
      inputSchema: {
        type: 'object',
        properties: {
          text: { type: 'string', description: 'Raw recipe text; titling, ingredients and steps are split automatically' },
          name: { type: 'string', description: 'Recipe name' },
          ingredients: { type: 'array', items: { type: 'string' }, description: 'One ingredient per item' },
          steps: { type: 'array', items: { type: 'string' }, description: 'One step per item' },
          portions: { type: 'integer', description: 'How many portions the recipe makes' },
          minutes: { type: 'integer', description: 'Rough cooking time' },
          calories: { type: 'integer', description: 'Approximate kcal per portion' },
          caloriesEstimated: { type: 'boolean', description: 'true if you estimated the calories yourself' },
          favourite: { type: 'boolean' },
          fetchPhoto: { type: 'boolean', description: 'Also fetch a reference photo from Wikimedia' },
        },
        additionalProperties: false,
      },
      readOnly: false,
      execute: (input) => run(async () => {
        const body = {
          text: input.text,
          name: input.name,
          ingredients: input.ingredients,
          steps: input.steps,
          servings: input.portions,
          minutes: input.minutes,
          calories: input.calories,
          calories_source: input.calories
            ? (input.caloriesEstimated ? 'estimated' : 'manual')
            : undefined,
          favorite: input.favourite,
        };
        const created = (await api('POST', '/api/recipes', body)).recipe;
        let photo = null;
        if (input.fetchPhoto) {
          try {
            photo = (await api('POST', recipeUrl(created.id, '/image'), {})).recipe.image;
          } catch { photo = 'none found'; }
        }
        await refresh();
        const result = { recipe: created, photo };
        if (!created.calories) {
          result.next = 'No calories yet. Estimate kcal per portion from the ingredients and call setRecipeCalories with estimated: true.';
        }
        return result;
      }),
    },
    {
      name: 'setRecipeCalories',
      title: 'Record or estimate calories',
      description: 'Store kcal per portion for a recipe. You are the estimator: read it with getRecipe, estimate from the ingredients and portions, then call this with estimated: true. Use estimated: false only for numbers a human typed. Pass kcalPerPortion null to clear. There is no nutrition service behind this app, so the stored value is only as good as your estimate; caloric estimates cooked from raw-ingredient weights should allow for water loss.',
      inputSchema: {
        type: 'object',
        properties: {
          recipeId: { type: 'string' },
          recipeName: { type: 'string', description: 'Use instead of recipeId' },
          kcalPerPortion: { type: ['integer', 'null'], description: 'kcal per portion, or null to clear' },
          estimated: { type: 'boolean', description: 'true when you derived the number yourself (default)' },
        },
        additionalProperties: false,
      },
      readOnly: false,
      execute: ({ recipeId, recipeName, kcalPerPortion, estimated = true }) => run(async () => {
        const id = await resolveRecipeId({ recipeId, recipeName });
        const clears = kcalPerPortion === null || kcalPerPortion === undefined || kcalPerPortion === '';
        const body = clears
          ? { calories: null, calories_source: '' }
          : { calories: kcalPerPortion, calories_source: estimated ? 'estimated' : 'manual' };
        const result = await api('PUT', recipeUrl(id), body);
        await refresh();
        return result.recipe;
      }),
    },
    {
      name: 'assignRecipeToDay',
      title: 'Plan a recipe',
      description: `Put a recipe on a day and slot. Overrides any weekly default for that day. When the planner is set to two meals a day, pass position 1 to add a second dish (e.g. burgers plus wedges). Slots: ${slots}. ${window}`,
      inputSchema: {
        type: 'object',
        properties: {
          date: { type: 'string', description: 'ISO date YYYY-MM-DD' },
          slot: { type: 'string', description: `One of: ${slots}` },
          position: { type: 'integer', description: '0 for the first dish, 1 for the second (default 0)' },
          recipeId: { type: 'string' },
          recipeName: { type: 'string', description: 'Use instead of recipeId' },
          portions: { type: 'integer', description: 'Optional, defaults to the recipe portions' },
        },
        required: ['date'],
        additionalProperties: false,
      },
      readOnly: false,
      execute: ({ date, slot = defaultSlot(), position = 0, recipeId, recipeName, portions }) => run(async () => {
        const id = await resolveRecipeId({ recipeId, recipeName });
        const result = await api('POST', '/api/plan', {
          date, slot, position, recipe_id: id, servings: portions,
        });
        await refresh();
        return result.entry;
      }),
    },
    {
      name: 'setNoMeal',
      title: 'Mark a meal as not happening',
      description: `Mark a day and slot as having no meal, e.g. eating out. Keeps the slot visible instead of leaving it empty. ${window}`,
      inputSchema: {
        type: 'object',
        properties: {
          date: { type: 'string', description: 'ISO date YYYY-MM-DD' },
          slot: { type: 'string', description: `One of: ${slots}` },
          position: { type: 'integer', description: '0 for the first dish, 1 for the second (default 0)' },
          label: { type: 'string', description: 'Defaults to "No meal"; "Out" is a nice short one' },
        },
        required: ['date'],
        additionalProperties: false,
      },
      readOnly: false,
      execute: ({ date, slot = defaultSlot(), position = 0, label }) => run(async () => {
        const result = await api('POST', '/api/plan', {
          date, slot, position, kind: 'off', label,
        });
        await refresh();
        return result.entry;
      }),
    },
    {
      name: 'clearDaySlot',
      title: 'Clear a planned meal',
      description: 'Remove a hand-set meal from a day and slot. Pass position to clear only one dish; leave it out to clear the whole slot. If a weekly default exists for that weekday it will show again.',
      inputSchema: {
        type: 'object',
        properties: {
          date: { type: 'string', description: 'ISO date YYYY-MM-DD' },
          slot: { type: 'string', description: `One of: ${slots}` },
          position: { type: 'integer', description: 'Clear only this dish (0 or 1)' },
        },
        required: ['date'],
        additionalProperties: false,
      },
      readOnly: false,
      execute: ({ date, slot = defaultSlot(), position }) => run(async () => {
        const suffix = position === undefined || position === null ? '' : `/${position}`;
        const result = await api('DELETE', `/api/plan/${date}/${slot}${suffix}`);
        await refresh();
        return result;
      }),
    },
    {
      name: 'getWeeklyDefaults',
      title: 'Read weekly defaults',
      description: 'List repeating weekday rules, e.g. pizza every Friday dinner.',
      inputSchema: { type: 'object', properties: {}, additionalProperties: false },
      readOnly: true,
      execute: () => run(async () => api('GET', '/api/recurring')),
    },
    {
      name: 'setWeeklyDefault',
      title: 'Set a weekly default',
      description: 'Make a weekday always use a recipe, e.g. weekday "Friday", slot "dinner", recipeName "Pizza". A meal set by hand on a specific day still wins.',
      inputSchema: {
        type: 'object',
        properties: {
          weekday: { type: 'string', description: '0-6 with 0 = Monday, or a name like "Friday"' },
          slot: { type: 'string', description: `One of: ${slots}` },
          recipeId: { type: 'string' },
          recipeName: { type: 'string' },
          kind: { type: 'string', enum: ['recipe', 'off'], description: 'Use "off" for No meal' },
          label: { type: 'string' },
        },
        required: ['weekday', 'slot'],
        additionalProperties: false,
      },
      readOnly: false,
      execute: ({ weekday, slot, recipeId, recipeName, kind, label }) => run(async () => {
        const index = weekdayIndex(weekday);
        const body = kind === 'off'
          ? { kind: 'off', label }
          : { recipe_id: await resolveRecipeId({ recipeId, recipeName }) };
        const result = await api('PUT', `/api/recurring/${index}/${slot}`, body);
        await refresh();
        return result.rule;
      }),
    },
    {
      name: 'removeWeeklyDefault',
      title: 'Remove a weekly default',
      description: 'Delete the repeating rule for a weekday and slot.',
      inputSchema: {
        type: 'object',
        properties: {
          weekday: { type: 'string', description: '0-6 with 0 = Monday, or a name like "Friday"' },
          slot: { type: 'string', description: `One of: ${slots}` },
        },
        required: ['weekday', 'slot'],
        additionalProperties: false,
      },
      readOnly: false,
      execute: ({ weekday, slot }) => run(async () => {
        const result = await api('DELETE', `/api/recurring/${weekdayIndex(weekday)}/${slot}`);
        await refresh();
        return result;
      }),
    },
    {
      name: 'setRecipeImage',
      title: 'Attach a reference photo',
      description: 'Find a photo on Wikimedia for a recipe and store it locally, or pass an explicit image URL to download instead. Optionally pass a search query such as "tomato soup".',
      inputSchema: {
        type: 'object',
        properties: {
          recipeId: { type: 'string' },
          recipeName: { type: 'string' },
          query: { type: 'string', description: 'Search terms; defaults to the recipe name' },
          url: { type: 'string', description: 'Direct http(s) image URL to download instead of searching' },
        },
        additionalProperties: false,
      },
      readOnly: false,
      execute: async ({ recipeId, recipeName, query, url }) => {
        try {
          const id = await resolveRecipeId({ recipeId, recipeName });
          const result = await api('POST', recipeUrl(id, '/image'), url ? { url } : { query });
          await refresh();
          return okResult(result.recipe.image || 'no photo found');
        } catch (err) {
          return errResult(err.message || String(err));
        }
      },
    },
  ];
}

async function registerWebMcp() {
  const status = el('#agent-status');
  const mcp = getMcp();
  if (!mcp || typeof mcp.registerTool !== 'function') {
    status.textContent = 'WebMCP not available in this browser. The JSON API under /api/ still works.';
    return;
  }

  let registered = 0;
  const failed = [];
  for (const tool of buildTools()) {
    try {
      await mcp.registerTool(tool);
      registered += 1;
    } catch (err) {
      failed.push(tool.name);
      console.warn('[mealplanner] registerTool failed', tool.name, err);
    }
  }
  status.textContent = `${registered} agent tools ready (WebMCP)`
    + (failed.length ? ` · ${failed.length} failed` : '');
}

/* ----------------------------------------------------------------- start */

async function bootstrap() {
  bindEvents();
  try {
    await refresh();
  } catch (err) {
    el('#range').textContent = `Could not load: ${err.message}`;
    return;
  }
  openSettingsFromLink();
  window.addEventListener('hashchange', openSettingsFromLink);
  await loadRecipePrompt();
  await registerWebMcp();
}

bootstrap();

