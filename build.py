#!/usr/bin/env python3
"""
build.py - compile the .txt recipes made by recipe_app.py into one self-contained
index.html, using template.html.

Keep this file next to template.html and the "txt_Recipes" folder, then run:
    python3 build.py                       # reads ./txt_Recipes, writes ./index.html
    python3 build.py my_recipes out.html   # custom folder / output
    python3 build.py txt_Recipes index_big.html template_big.html   # use another template

Recipe file format (what recipe_app.py writes):

    title: Lemon Garlic Chicken
    Meal: Dinner, Lunch            (several tags are comma-separated)
    Tool: Oven                     (shown as "Prep" in the page)
    type: Weeknight, One Pot
    time: 45                       (total minutes)
    servings: 4
    Diet: Gluten-free
    Meat: Chicken                  (shown as "Protein"; a "Protein:" line works too)
    Cuisine: Italian
    source: Example Kitchen        (source, author and web address show under the notes;
    author: Jane Doe                the web address becomes a link)
    web address: https://example.com/lemon-chicken
    image: tiny_Images/lemon-garlic-chicken.jpg   (added by recipe_app.py; a web link also works)

    ingredients:
    - 4 chicken thighs

    instructions:
    1. Preheat oven to 425F.

    notes:
    Anything else you want to remember.
"""
import ast
import glob
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# header in the .txt (lowercase) -> list in the page
LIST_FIELDS = {
    "meal": "meal", "tool": "prep", "diet": "diet",
    "type": "type", "meat": "protein", "protein": "protein", "cuisine": "cuisine",
}

# Every tag the page offers as a filter, even before a recipe uses it. They are read from
# TAGS in recipe_app.py (your own lists win); anything missing there is filled in from here.
DEFAULT_TAGS = {
    "meal": ["Breakfast", "Lunch", "Dinner", "Dessert", "Party Favor", "Side"],
    "prep": ["Slow Cooker", "Oven", "Stovetop", "Sheetpan", "Grill"],
    "type": ["Weeknight", "Datenight", "One Pot", "Make-ahead", "Freezer-friendly"],
    "diet": ["Dairy-free", "Gluten-free", "Nut-free", "Vegan", "Vegetarian"],
    "protein": ["Beef", "Pork", "Lamb", "Chicken", "Turkey", "Sausage", "Seafood", "Tofu", "Eggs"],
    "cuisine": ["Indian", "Mediterranean", "Asian", "Italian", "Latin"],
}
# These two groups always start in exactly this order and spelling, ahead of anything in recipe_app.py.
FIRST_TAGS = {
    "meal": ["Breakfast", "Lunch", "Dinner", "Dessert", "Party Favor"],
    "type": ["Weeknight", "Datenight", "One Pot", "Make-ahead", "Freezer-friendly"],
}
GROUP_FIELDS = {"meal": "meal", "tool": "prep", "type": "type", "diet": "diet",
                "meat": "protein", "protein": "protein", "cuisine": "cuisine"}


def load_tag_lists():
    """Tag lists for the filters: recipe_app.py's TAGS first, then any defaults it lacks."""
    tags = {field: list(FIRST_TAGS.get(field, [])) for field in DEFAULT_TAGS}

    def add(field, names):
        have = {n.lower() for n in tags[field]}
        for name in names:
            if name.lower() not in have:
                tags[field].append(name)
                have.add(name.lower())
    try:
        tree = ast.parse((HERE / "recipe_app.py").read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "TAGS" for t in node.targets):
                for group, names in ast.literal_eval(node.value).items():
                    if group.lower() in GROUP_FIELDS:
                        add(GROUP_FIELDS[group.lower()], [tidy(n) for n in names])
    except (OSError, SyntaxError, ValueError):
        pass  # no readable recipe_app.py: the built-in lists are used
    for field, names in DEFAULT_TAGS.items():
        add(field, names)
    return tags
CREDIT_FIELDS = {"source": "source", "author": "author", "web address": "url"}
SECTIONS = {"ingredients": "ingredients", "instructions": "steps", "notes": "notes"}


def tidy(tag):
    """Capitalise each word: "slow cooker" -> "Slow Cooker" (hyphens and other capitals are kept)."""
    return " ".join(w[:1].upper() + w[1:] for w in tag.split())


def split_list(value):
    return [tidy(v) for v in value.split(",") if v.strip()]


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "recipe"


def parse_recipe(path):
    text = path.read_text(encoding="utf-8-sig")
    recipe = {
        "title": "", "meal": [], "type": [], "prep": [], "diet": [], "protein": [], "cuisine": [],
        "time": None, "servings": None,
        "ingredients": [], "steps": [], "notes": "",
        "source": "", "author": "", "url": "", "image": "",
    }
    warnings = []
    section, notes_lines = None, []

    for raw in text.splitlines():
        stripped = raw.strip()

        # section switch, e.g. "ingredients:" alone on a line
        if stripped.lower() == "steps:":
            warnings.append("'steps:' is not recognised; rename it to 'instructions:'")
            continue
        m = re.fullmatch(r"([A-Za-z]+):", stripped)
        if m and m.group(1).lower() in SECTIONS:
            section = SECTIONS[m.group(1).lower()]
            continue

        if section is None:
            if not stripped or stripped.startswith("#"):
                continue
            m = re.match(r"([A-Za-z_ ]+?)\s*:\s*(.*)", stripped)
            if not m:
                warnings.append(f"unrecognised header line: {stripped!r}")
                continue
            key, value = m.group(1).lower().replace("_", " "), m.group(2).strip()
            if key in LIST_FIELDS:
                recipe[LIST_FIELDS[key]] += split_list(value)
            elif key == "title":
                recipe["title"] = value
            elif key == "time":
                digits = re.search(r"\d+", value)
                recipe["time"] = int(digits.group()) if digits else None
            elif key == "servings":
                recipe["servings"] = int(value) if value.isdigit() else (value or None)
            elif key == "image":
                if re.match(r"^[a-z][a-z0-9+.-]*:", value, re.I) and not value.lower().startswith(("http://", "https://")):
                    warnings.append("image must be a web link or a file path; ignored")
                else:
                    recipe["image"] = value
            elif key in CREDIT_FIELDS:
                recipe[CREDIT_FIELDS[key]] = value
            else:
                warnings.append(f"unknown header '{key}'")
            continue

        if section == "notes":
            notes_lines.append(raw.rstrip())
        elif stripped:
            recipe[section].append(re.sub(r"^(?:[-*•]|\d+[.)])\s*", "", stripped))

    recipe["notes"] = "\n".join(notes_lines).strip()
    for field in LIST_FIELDS.values():
        recipe[field] = list({t.lower(): t for t in recipe[field]}.values())  # no repeats, order kept
    if recipe["url"] and not recipe["url"].lower().startswith(("http://", "https://")):
        warnings.append("web address does not start with http:// or https://, so it will not be a link")
        recipe["url"] = ""

    if not recipe["title"]:
        recipe["title"] = path.stem.replace("_", " ").replace("-", " ").title()
        warnings.append("no title: using file name")
    for field in ("meal", "prep"):
        if not recipe[field]:
            warnings.append(f"no '{field}' tag (recipe won't match {field} filters)")
    if recipe["time"] is None:
        warnings.append("no 'time' set")
    if not recipe["steps"]:
        warnings.append("no instructions")
    recipe["id"] = slugify(path.stem)
    return recipe, warnings


def glob_escape(text):
    return glob.escape(text)


def main():
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "txt_Recipes"
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE / "index.html"

    if not src.is_dir():
        sys.exit(f"Recipe folder not found: {src}")
    # template.html next to this script wins; the folder you ran it from is the fallback.
    tname = Path(sys.argv[3]).name if len(sys.argv) > 3 else "template.html"
    found = [p for p in dict.fromkeys([Path(sys.argv[3]) if len(sys.argv) > 3 and Path(sys.argv[3]).is_file() else HERE / tname, Path.cwd() / tname]) if p.is_file()]
    if not found:
        sys.exit(f"Missing template: put {tname} in {HERE}")
    template_path = found[0]
    template = template_path.read_text(encoding="utf-8")
    print(f"Template: {template_path}")
    if len(found) > 1 and found[1].read_text(encoding="utf-8") != template:
        print(f"  note: a different template.html in {found[1].parent} was ignored")
    if "__RECIPES_JSON__" not in template:
        sys.exit("template.html has no __RECIPES_JSON__ placeholder.")

    recipes, seen = [], set()
    for path in sorted(src.glob("*.txt")):
        recipe, warnings = parse_recipe(path)
        for w in warnings:
            print(f"  warning [{path.name}]: {w}")
        base, n = recipe["id"], 2
        while recipe["id"] in seen:
            recipe["id"] = f"{base}-{n}"
            n += 1
        seen.add(recipe["id"])
        recipes.append(recipe)

    # Full-size originals (big_Images/<same name>.<any extension>) are used when they exist.
    for r in recipes:
        r["big"] = ""
        stem = Path(r["image"]).stem if r["image"].startswith("tiny_Images/") else ""
        match = sorted((out.resolve().parent / "big_Images").glob(glob_escape(stem) + ".*")) if stem else []
        if match:
            r["big"] = "big_Images/" + match[0].name

    tags = load_tag_lists()
    for field, names in tags.items():
        known = {n.lower(): n for n in names}  # spelling from your lists; tags only recipes use come last
        for r in recipes:
            r[field] = list(dict.fromkeys(known.setdefault(t.lower(), t) for t in r[field]))
        tags[field] = list(known.values())

    recipes.sort(key=lambda r: r["title"].lower())
    # "</" would end the <script> block early, so escape it
    payload = json.dumps(recipes, ensure_ascii=False).replace("</", "<\\/")
    tag_payload = json.dumps(tags, ensure_ascii=False).replace("</", "<\\/")
    html = template.replace("__RECIPES_JSON__", payload).replace("__TAGS_JSON__", tag_payload)
    out.write_text(html, encoding="utf-8")
    local = sorted({r["image"] for r in recipes if r["image"] and not r["image"].lower().startswith(("http://", "https://"))})
    for name in local:
        if not (out.resolve().parent / name).is_file():
            print(f"  warning: picture file not found next to the page: {name}")
    if any(r["big"] for r in recipes):
        print("Full-size pictures are in use: upload big_Images next to index.html as well.")
    if local:
        print(f"Pictures: {len(local)} recipes use pictures from the tiny_Images folder. When you publish, upload that folder\n"
              f"next to {out.name}, or the pictures will not appear (this is the usual reason they are missing on a phone).")
    print(f"Built {out.resolve()} with {len(recipes)} recipes.\nOpen that file (not an older recipes.html or My Recipes.html).")


if __name__ == "__main__":
    main()
