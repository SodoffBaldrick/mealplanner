"""Turn pasted recipe text into a tidy {name, servings, ingredients, steps}.

Deterministic, offline, no model calls: it splits sections, strips list
markers, unifies unit spelling, fixes fractions and capitalisation, and
reports what it had to guess.
"""

from __future__ import annotations

import re

# ---------------------------------------------------------------- fractions

FRACTIONS = {
    "½": "1/2",
    "⅓": "1/3",
    "⅔": "2/3",
    "¼": "1/4",
    "¾": "3/4",
    "⅕": "1/5",
    "⅖": "2/5",
    "⅗": "3/5",
    "⅘": "4/5",
    "⅙": "1/6",
    "⅚": "5/6",
    "⅛": "1/8",
    "⅜": "3/8",
    "⅝": "5/8",
    "⅞": "7/8",
}

# ---------------------------------------------------------------- units

UNIT_GROUPS = {
    "tbsp": ["tbsp", "tbsps", "tbs", "tbl", "tblsp", "tblspn", "tablespoon", "tablespoons"],
    "tsp": ["tsp", "tsps", "teaspoon", "teaspoons"],
    "g": ["g", "gr", "gram", "grams", "gramme", "grammes"],
    "kg": ["kg", "kgs", "kilogram", "kilograms"],
    "ml": ["ml", "mls", "milliliter", "milliliters", "millilitre", "millilitres"],
    "l": ["l", "liter", "liters", "litre", "litres"],
    "cup": ["cup", "cups"],
    "oz": ["oz", "ounce", "ounces"],
    "lb": ["lb", "lbs", "pound", "pounds"],
    "clove": ["clove", "cloves"],
    "can": ["can", "cans"],
    "tin": ["tin", "tins"],
    "pinch": ["pinch", "pinches"],
    "handful": ["handful", "handfuls"],
    "slice": ["slice", "slices"],
    "sprig": ["sprig", "sprigs"],
    "bunch": ["bunch", "bunches"],
}

_UNIT_LOOKUP: dict[str, str] = {}
for _canon, _aliases in UNIT_GROUPS.items():
    for _alias in _aliases:
        _UNIT_LOOKUP[_alias] = _canon

# Units that read better in the plural: "2 slices", not "2 slice".
_PLURALS = {
    "cup": "cups",
    "clove": "cloves",
    "slice": "slices",
    "can": "cans",
    "tin": "tins",
    "pinch": "pinches",
    "sprig": "sprigs",
    "bunch": "bunches",
    "handful": "handfuls",
}

# A unit only counts when it follows a number, so "l" and "g" stay safe.
_UNIT_RE = re.compile(
    r"(?<![\w/])(\d+(?:[./]\d+)?)\s*("
    + "|".join(sorted((re.escape(a) for a in _UNIT_LOOKUP), key=len, reverse=True))
    + r")(?![\w])",
    re.IGNORECASE,
)

# ---------------------------------------------------------------- headings

_HEADING = re.compile(r"^([A-Za-z][A-Za-z /&'()-]{1,30}?)\s*:?$")
_ING_HEADING = re.compile(
    r"^(ingredients?|you will need|you'll need|shopping list|what you need)$", re.IGNORECASE
)
_STEP_HEADING = re.compile(
    r"^(steps?|method|directions?|instructions?|preparation|how to (make|do) it|to make)$",
    re.IGNORECASE,
)
_OTHER_HEADINGS = re.compile(r"^(notes?|tips?|serves?|servings?|makes|yield)\b", re.IGNORECASE)

_SERVINGS = re.compile(r"(?:serves?|servings?|makes|yield)\s*[:=]?\s*(\d{1,2})\b", re.IGNORECASE)

# ---------------------------------------------------------------- markers

_MARKER = re.compile(
    r"""^\s*(?:
        [-\u2013\u2014*\u2022\u00b7>]+          # bullet
      | \d{1,2}\s*[.)]                          # 1. / 1)
      | \(\d{1,2}\)                             # (1)
      | step\s*\d{1,2}\s*[:.)-]                 # Step 1:
      | [a-z]\s*[.)]                            # a)
    )\s*""",
    re.IGNORECASE | re.VERBOSE,
)

_STEP_VERBS = {
    "add", "bake", "beat", "blend", "boil", "brown", "brush", "chill", "chop",
    "combine", "cook", "cool", "cover", "cut", "dice", "divide", "drain",
    "drizzle", "fill", "fold", "fry", "garnish", "grate", "grill", "heat",
    "knead", "ladle", "layer", "mash", "microwave", "mix", "peel", "place",
    "pour", "preheat", "put", "reduce", "remove", "rest", "rinse", "roast",
    "sauté", "saute", "season", "serve", "simmer", "slice", "spoon", "spread",
    "sprinkle", "stir", "taste", "toast", "top", "toss", "transfer", "turn",
    "warm", "wash", "whisk", "wrap",
}

_MAX_INGREDIENT_LEN = 90


def _heading(line: str) -> str:
    """A heading line without its trailing colon: 'Ingredients:' -> 'Ingredients'."""
    return re.sub(r"\s*:+$", "", line.strip())


def _clean_space(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _fractions(text: str) -> str:
    for glyph, ascii_frac in FRACTIONS.items():
        text = text.replace(glyph, " " + ascii_frac)
    # "1 1/2" stays readable; "1 / 2" does not.
    return re.sub(r"(\d)\s+(\d/\d)", r"\1 \2", text)


def _units(text: str) -> str:
    def repl(match: re.Match[str]) -> str:
        quantity, unit = match.group(1), _UNIT_LOOKUP[match.group(2).lower()]
        if "/" not in quantity and quantity.isdigit() and int(quantity) != 1:
            unit = _PLURALS.get(unit, unit)
        return f"{quantity} {unit}"

    return _UNIT_RE.sub(repl, text)


def _strip_marker(line: str) -> str:
    return _MARKER.sub("", line).strip()


def _capitalise(text: str) -> str:
    """Capitalise the first letter, but never inside a leading quantity."""
    if not text or not text[0].isalpha():
        return text
    return text[0].upper() + text[1:]


def clean_ingredient(line: str) -> str:
    text = _strip_marker(line)
    if not text:
        return ""
    text = _fractions(text)
    text = _units(text)
    text = _clean_space(text)
    text = text.strip(" ,;:-")
    return _capitalise(text)


def clean_step(line: str) -> str:
    text = _strip_marker(line)
    if not text:
        return ""
    text = _clean_space(text)
    text = text.strip(" ,;:-")
    text = _capitalise(text)
    if text and text[-1] not in ".!?":
        text += "."
    return text


def looks_like_ingredient(line: str) -> bool:
    text = _strip_marker(line)
    if not text or len(text) > _MAX_INGREDIENT_LEN:
        return False
    first_word = re.match(r"[A-Za-z\u00c0-\u024f']+", text)
    if first_word and first_word.group(0).lower() in _STEP_VERBS:
        return False
    if text.endswith(".") and len(text) > 40:
        return False
    has_marker = bool(_MARKER.match(line))
    has_quantity = bool(re.match(r"^[\d\u00bd\u00bc\u00be\u2150-\u215e]", text))
    return has_marker or has_quantity


def _looks_like_name(line: str) -> bool:
    text = line.strip()
    if not text or len(text) > 80:
        return False
    plain = _heading(text)
    if _ING_HEADING.match(plain) or _STEP_HEADING.match(plain) or _OTHER_HEADINGS.match(plain):
        return False
    return not _MARKER.match(text)


def split_lines(value) -> list[str]:
    """Accept a list, or a newline/comma separated string."""
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in re.split(r"\r?\n", value) if part.strip()]
    return [str(part).strip() for part in value if str(part).strip()]


def tidy_text(text: str, name: str | None = None) -> dict:
    """Split and tidy a pasted recipe. Never raises on odd input."""
    warnings: list[str] = []
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in raw.split("\n")]

    guessed_name = ""
    if not name:
        for line in lines:
            if _looks_like_name(line):
                guessed_name = _clean_space(line)
                break

    servings = None
    found = _SERVINGS.search(raw)
    if found:
        servings = int(found.group(1))

    ingredient_lines: list[str] = []
    step_lines: list[str] = []

    has_ing_heading = any(_ING_HEADING.match(_heading(line)) for line in lines)
    has_step_heading = any(_STEP_HEADING.match(_heading(line)) for line in lines)

    if has_ing_heading or has_step_heading:
        section = None
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            plain = _heading(stripped)
            if _ING_HEADING.match(plain):
                section = "ingredients"
                continue
            if _STEP_HEADING.match(plain):
                section = "steps"
                continue
            if _OTHER_HEADINGS.match(plain) and len(stripped) < 40:
                section = None
                continue
            if section is None:
                continue
            (ingredient_lines if section == "ingredients" else step_lines).append(line)
        if not has_ing_heading:
            warnings.append("No ingredients heading found - assumed the first block was steps.")
    else:
        blocks = [block for block in re.split(r"\n\s*\n", raw) if block.strip()]
        if len(blocks) >= 2:
            first = [line for line in blocks[0].split("\n") if line.strip()]
            rest = "\n".join(blocks[1:]).split("\n")
            first_is_ingredients = sum(looks_like_ingredient(l) for l in first) >= max(
                1, len(first) // 2
            )
            if first_is_ingredients:
                ingredient_lines = first
                step_lines = rest
            else:
                ingredient_lines = rest
                step_lines = first
            warnings.append(
                "No section headings - guessed the split from blank lines. Check it below."
            )
        else:
            body = [line for line in lines if line.strip()]
            if guessed_name:
                body = [line for line in body if line.strip() != guessed_name]
            for line in body:
                if looks_like_ingredient(line):
                    ingredient_lines.append(line)
                else:
                    step_lines.append(line)
            warnings.append(
                "No headings or blank lines - guessed which lines were ingredients. Check it below."
            )

    ingredients = [clean_ingredient(line) for line in ingredient_lines]
    ingredients = [item for item in ingredients if item]

    steps: list[str] = []
    for line in step_lines:
        text_line = line.strip()
        if not text_line:
            continue
        numbered = bool(re.match(r"^\s*(?:\d{1,2}\s*[.)]|step\s*\d)", text_line, re.IGNORECASE))
        if steps and not numbered and not _MARKER.match(text_line) and len(text_line) < 90:
            # A wrapped line belongs to the step above it.
            steps[-1] = _clean_space(steps[-1].rstrip(".") + " " + text_line)
            steps[-1] = clean_step(steps[-1])
        else:
            cleaned = clean_step(text_line)
            if cleaned:
                steps.append(cleaned)

    if not ingredients:
        warnings.append("Found no ingredients.")
    if not steps:
        warnings.append("Found no steps.")
    if servings is None:
        warnings.append("Found no servings number.")

    return {
        "name": _clean_space(name) if name else guessed_name,
        "servings": servings,
        "ingredients": ingredients,
        "steps": steps,
        "warnings": warnings,
    }
