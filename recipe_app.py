#!/usr/bin/env python3
"""Tag recipes in your browser: import saved pages, toggle tags, save .txt and pictures.

One-time setup (macOS, Python 3.11 or newer):
    python3 -m venv ~/recipe-env
    ~/recipe-env/bin/pip install recipe-scrapers

Then run:
    ~/recipe-env/bin/python recipe_app.py
Every saved page in this folder opens in turn (use -i FOLDER to read another).
It stops by itself when there is nothing new to add, or after you save the last recipe
(use --keep-open to keep it running).
Folders next to this script:
    html_Recipes  saved pages to read (change with -i FOLDER)
    txt_Recipes   the .txt recipes it writes (change with -o FOLDER)
    tiny_Images   small pictures the web page uses
    big_Images    full-size originals, kept but not used by the page
"""

import argparse
import io
import json
import plistlib
import re
import secrets
import ssl
import subprocess
import sys
import tempfile
import threading
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

try:
    from bs4 import BeautifulSoup, UnicodeDammit
    from recipe_scrapers import scrape_html
except ImportError:
    sys.exit("recipe-scrapers is not installed. See the setup steps at the top of this script.")

HERE = Path(__file__).resolve().parent
TINY = HERE / "tiny_Images"
BIG = HERE / "big_Images"
# The tags offered as buttons, in this order. Edit these lists to add or rename tags.
TAGS = {
    "Meal": ["Breakfast", "Lunch", "Dinner", "Dessert", "Party Favor", "Side"],
    "Tool": ["Slow Cooker", "Oven", "Stovetop", "Sheetpan", "Grill"],
    "type": ["Weeknight", "Datenight", "One Pot", "Make-ahead", "Freezer-friendly"],
    "Diet": ["Dairy-free", "Gluten-free", "Nut-free", "Vegan", "Vegetarian"],
    "Meat": ["Beef", "Pork", "Lamb", "Chicken", "Turkey", "Sausage", "Seafood", "Tofu", "Eggs"],
    "Cuisine": ["Indian", "Mediterranean", "Asian", "Italian", "Latin", "Holiday"],
}
TOKEN = secrets.token_urlsafe(16)  # stops other web pages from talking to this app
FIELDS = ["title", "time", "servings", "source", "author", "web address", "image"]
SECTIONS = ["ingredients", "instructions", "notes"]

# ---- reading a saved recipe page --------------------------------------------------
PAGE_TYPES = {".html", ".htm", ".webarchive"}
UNKNOWN_URL = "https://unknown.invalid/"  # placeholder; never written to the output


def read_page(path):
    """Return (html, url_stored_in_the_file_or_None)."""
    if path.suffix.lower() == ".webarchive":  # Safari's default "Save As" format
        with path.open("rb") as handle:
            main = plistlib.load(handle)["WebMainResource"]
        data, url = main["WebResourceData"], main.get("WebResourceURL")
    else:
        data, url = path.read_bytes(), None
    try:
        return data.decode("utf-8-sig"), url
    except UnicodeDecodeError:
        return UnicodeDammit(data, is_html=True).unicode_markup, url


def download_url(path):
    """The address macOS records on a downloaded file ("Where from" in Get Info)."""
    if sys.platform != "darwin":
        return None
    result = subprocess.run(
        ["xattr", "-px", "com.apple.metadata:kMDItemWhereFroms", str(path)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        return None
    try:
        values = plistlib.loads(bytes.fromhex("".join(result.stdout.split())))
        return values[0]
    except (ValueError, IndexError, plistlib.InvalidFileException):
        return None


def find_url(path, html, soup, stored_url):
    """Work out the page's web address, most reliable source first."""
    saved_from = re.search(r"<!--\s*saved from url=\(\d+\)(\S+?)\s*-->", html[:2000])
    canonical = soup.find("link", rel="canonical", href=True)
    og_url = soup.find("meta", property="og:url", content=True)
    candidates = [
        canonical["href"] if canonical else None,
        og_url["content"] if og_url else None,
        stored_url,
        saved_from.group(1) if saved_from else None,
        download_url(path),
    ]
    return next((u for u in candidates if u and u.startswith(("http://", "https://"))), None)


def safe(method):
    """Call a scraper method; a field the page doesn't have becomes None."""
    try:
        return method()
    except Exception:  # scrapers raise many different errors for missing data
        return None


def clean(text):
    return " ".join(str(text).split())


def find_notes(scraper, soup):
    """Use the library's notes, else look for a "Notes" or "Tips" heading."""
    notes = safe(scraper.notes)
    if notes:
        return [clean(n) for n in notes]

    wanted = re.compile(r"^\s*((recipe|cook'?s|chef'?s)\s+)?(notes?|tips)\s*:?\s*$", re.I)
    for heading in soup.find_all(["h2", "h3", "h4", "h5"]):
        if not wanted.match(heading.get_text(" ")):
            continue
        found = []
        for sibling in heading.find_next_siblings():
            if re.fullmatch(r"h[1-6]", sibling.name):
                break
            items = sibling.find_all(["li", "p"]) or [sibling]
            found += [clean(i.get_text(" ")) for i in items if i.name not in ("script", "style")]
        if any(found):
            return [n for n in found if n]
    return []


def total_minutes(scraper):
    total = safe(scraper.total_time) or 0
    parts = (safe(scraper.prep_time) or 0) + (safe(scraper.cook_time) or 0)
    # Total time normally includes resting etc.; never report less than prep + cook.
    return max(total, parts) or None


def format_recipe(path, url_override=None):
    html, stored_url = read_page(path)
    soup = BeautifulSoup(html, "html.parser")
    url = url_override or find_url(path, html, soup, stored_url)
    scraper = scrape_html(html, org_url=url or UNKNOWN_URL, supported_only=False)

    title = clean(safe(scraper.title) or "")
    ingredients = [clean(i) for i in safe(scraper.ingredients) or [] if clean(i)]
    steps = [clean(s) for s in safe(scraper.instructions_list) or [] if clean(s)]
    if not ingredients and not steps:
        raise ValueError("no recipe found on this page")

    notes = find_notes(scraper, soup)
    minutes = total_minutes(scraper)
    time = str(minutes) if minutes else ""
    if re.search(r"\bovernight\b", " ".join(steps + notes), re.I):
        time = f"{time}, overnight" if time else "overnight"
    servings = re.sub(r"\s*servings?$", "", safe(scraper.yields) or "")
    host = urlparse(url).netloc.removeprefix("www.") if url else ""
    source = clean(safe(scraper.site_name) or host)

    lines = [
        f"title: {title}",
        "Meal: ",
        "Tool: ",
        "type: ",
        f"time: {time}",
        f"servings: {servings}",
        "Diet: ",
        "Meat: ",
        "Cuisine: ",
        f"source: {source}",
        f"author: {clean(safe(scraper.author) or '')}",
        f"web address: {url or ''}",
        "",
        "ingredients:",
        *[f"- {i}" for i in ingredients],
        "",
        "instructions:",
        *[f"{n}. {s}" for n, s in enumerate(steps, 1)],
        "",
        "notes:",
        *notes,
    ]

    missing = [name for name, value in [
        ("title", title), ("time", minutes), ("servings", servings),
        ("ingredients", ingredients), ("instructions", steps),
        ("author", safe(scraper.author)), ("web address", url),
    ] if not value]
    return title, lines, url, missing



def already_converted(folder, title, url):
    target = output_path(folder, title, "", unique=False)
    return bool(url) and target.is_file() and \
        f"web address: {url}" in target.read_text(encoding="utf-8").splitlines()


def output_path(folder, title, fallback, unique=True):
    """Name the file after the recipe without overwriting earlier (hand-edited) files."""
    name = re.sub(r'[/\\:*?"<>|]', "-", title).strip(" .")[:100] or fallback
    target, n = folder / f"{name}.txt", 2
    while unique and target.exists():
        target, n = folder / f"{name} ({n}).txt", n + 1
    return target




# Keyword rules for the starting selection: (tag, pattern, where to look).
RULES = {
    "Meal": [
        ("Breakfast", r"breakfast|brunch|pancakes?|waffles?|omelett?es?|oatmeal|granola", "about"),
        ("Dinner", r"dinner|supper|main (course|dish)|entr[eé]e", "about"),
        ("Lunch", r"lunch|sandwich(es)?|wraps?", "about"),
        ("Side", r"side( dish)?s?", "category"),
        ("Dessert", r"desserts?|cakes?(?<!pancakes)|cookies?|brownies?|cupcakes?|ice cream|pudding", "about"),
        ("Party Favor", r"appetizers?|party|finger food", "about"),
    ],
    "Tool": [
        ("Slow Cooker", r"slow[- ]?cooker|crock[- ]?pot", "method"),
        ("Oven", r"oven|bake[ds]?|baking|roast(ed|ing)?|broil(ed|ing)?|preheat", "method"),
        ("Stovetop", r"stove(top)?|skillet|sauce ?pan|frying pan|griddle|simmer|saut[eé]|boil|medium(-high)? heat", "method"),
        ("Sheetpan", r"sheet[- ]?pan|baking sheet", "method"),
        ("Grill", r"grills?", "method"),
    ],
    "type": [
        ("Weeknight", r"weeknight", "all"),
        ("Datenight", r"date[- ]?night", "all"),
        ("One Pot", r"one[- ](pot|pan|skillet)", "all"),
        ("Make-ahead", r"make[- ]ahead|overnight|ahead of time|in advance", "all"),
        ("Freezer-friendly", r"freezer[- ]friendly|freezes? (well|for up to)|can be frozen", "all"),
    ],
    # Diet is only selected when the page itself makes the claim: a missing
    # keyword is no proof that a recipe is safe for an allergy.
#    "Diet": [
#        ("Dairy-free", r"dairy[- ]?free|vegan", "claims"),
#        ("Gluten-free", r"gluten[- ]?free", "claims"),
#        ("Nut-free", r"nut[- ]?free", "claims"),
#        ("Vegan", r"vegan", "claims"),
#        ("Vegetarian", r"vegetarian|vegan", "claims"),
#    ],
    "Meat": [
        ("Beef", r"beef|steaks?(?<!tuna steak)|brisket|short ribs?", "meat"),
        ("Pork", r"pork|bacon|ham|prosciutto|pancetta", "meat"),
        ("Lamb", r"lamb", "meat"),
        ("Chicken", r"chicken", "meat"),
        ("Turkey", r"turkey", "meat"),
        ("Tofu", r"tofu", "meat"),
        ("Eggs", r"eggs?", "meat"),
        ("Sausage", r"sausages?|chorizo|wurst", "meat"),
        ("Seafood", r"seafood|shrimp|prawns?|salmon|tuna|cod|halibut|tilapia|fish(?! sauce)|crab|lobster|scallops?|mussels|clams", "meat"),
    ],
#    "Cuisine": [
#        ("Indian", r"indian|masala|tikka|paneer|naan|biryani|dal", "cuisine"),
#        ("Mediterranean", r"mediterranean|greek|lebanese|hummus|tzatziki|falafel|shawarma", "cuisine"),
#        ("Asian", r"asian|chinese|japanese|korean|thai|vietnamese|teriyaki|kimchi|miso|ramen|pad thai", "cuisine"),
#        ("Italian", r"italian|pasta|risotto|lasagn[ae]|gnocchi|bolognese|parmigiana", "cuisine"),
#        ("Latin", r"latin|mexican|cuban|peruvian|brazilian|tacos?|enchiladas?|burritos?|quesadillas?", "cuisine"),
#    ],
}


def suggest(recipe, hints):
    """Pick starting tags by keyword."""
    title = recipe["title"]
    about = " | ".join([title, hints["category"], hints["keywords"]])
    ingredients = "\n".join(recipe["ingredients"])
    method = "\n".join(recipe["instructions"])
    where = {
        "about": about,
        "category": hints["category"],
        "claims": " | ".join([about, hints["diet"]]),
        "cuisine": " | ".join([about, hints["cuisine"]]),
        "method": title + "\n" + method,
        # broth, stock and bouillon don't make a dish a meat dish
        "meat": re.sub(r"(chicken|beef|turkey|pork|fish) (bone )?(broth|stock|bouillon)", "",
                       title + "\n" + ingredients, flags=re.I),
        "all": "\n".join([about, method, *recipe["notes"]]),
    }
    return {
        group: [tag for tag, pattern, place in rules
                if tag in TAGS[group] and re.search(rf"\b({pattern})\b", where[place], re.I)]
        for group, rules in RULES.items()
    }


def parse_txt(text):
    """Read a recipe .txt back into its parts."""
    recipe = {**{f: "" for f in FIELDS}, **{s: [] for s in SECTIONS},
              "tags": {g: [] for g in TAGS}}
    groups = {g.lower(): g for g in TAGS}
    section = None
    for line in text.splitlines():
        line = line.strip()
        marker = line.lower().rstrip(":")
        if line.endswith(":") and marker in SECTIONS + ["steps"]:
            section = "instructions" if marker == "steps" else marker
        elif section:
            if line:
                prefix = {"ingredients": r"^-\s*", "instructions": r"^\d+[.)]\s*"}.get(section)
                recipe[section].append(re.sub(prefix, "", line) if prefix else line)
        elif ":" in line:
            key, value = (part.strip() for part in line.split(":", 1))
            if key.lower() in groups:
                recipe["tags"][groups[key.lower()]] = [t.strip() for t in value.split(",") if t.strip()]
            elif key.lower() in FIELDS:
                recipe[key.lower()] = value
    return recipe


def to_txt(recipe):
    tag = lambda group: f"{group}: {', '.join(recipe['tags'].get(group, []))}"
    clean = lambda key: " ".join(str(recipe.get(key, "")).split())
    rows = lambda key: [r.strip() for r in recipe.get(key, []) if r.strip()]
    lines = [
        f"title: {clean('title')}",
        tag("Meal"), tag("Tool"), tag("type"),
        f"time: {clean('time')}",
        f"servings: {clean('servings')}",
        tag("Diet"), tag("Meat"), tag("Cuisine"),
        f"source: {clean('source')}",
        f"author: {clean('author')}",
        f"web address: {clean('web address')}",
        f"image: {clean('image')}",
        "", "ingredients:", *[f"- {i}" for i in rows("ingredients")],
        "", "instructions:", *[f"{n}. {s}" for n, s in enumerate(rows("instructions"), 1)],
        "", "notes:", *rows("notes"),
    ]
    return "\n".join(lines).rstrip() + "\n"


SKIP_NAMES = {"template.html", "my recipes.html", "index.html"}


def waiting_pages(source):
    """Saved pages in the folder, in name order (not the template or the compiled page)."""
    return sorted(p for p in source.iterdir()
                  if p.is_file() and p.suffix.lower() in PAGE_TYPES
                  and p.name.lower() not in SKIP_NAMES and not p.name.startswith("."))


def import_page(name, data, folder):
    suffix = Path(name).suffix.lower()
    if suffix not in PAGE_TYPES:
        raise ValueError("not an .html or .webarchive file")
    with tempfile.TemporaryDirectory() as temp:
        page = Path(temp) / f"page{suffix}"
        page.write_bytes(data)
        title, lines, url, _ = format_recipe(page)
        html, _ = read_page(page)
    recipe = parse_txt("\n".join(lines))

    existing = output_path(folder, title, Path(name).stem, unique=False)
    if already_converted(folder, title, url):
        # Reopen the saved version so earlier tags and hand edits are kept.
        saved = {**parse_txt(existing.read_text(encoding="utf-8")), "file": existing.name}
        have = saved["image"]
        if not (have and not have.startswith(("http://", "https://")) and (HERE / have).is_file()):
            # No picture yet, only a web link, or the file is missing: try to save it now.
            scraper = scrape_html(html, org_url=url or UNKNOWN_URL, supported_only=False)
            link = have if have.startswith(("http://", "https://")) else safe(scraper.image)
            if link:
                saved["image"] = urljoin(url or "", link)
                localize_image(saved, data if suffix == ".webarchive" else None)
                if saved["image"] != have:
                    write_image_line(existing, saved["image"])
            else:
                print(f"  no picture found on the page for: {title}")
        return saved

    scraper = scrape_html(html, org_url=url or UNKNOWN_URL, supported_only=False)
    hints = {
        key: str(safe(method) or "") for key, method in [
            ("category", scraper.category), ("keywords", scraper.keywords),
            ("cuisine", scraper.cuisine), ("diet", scraper.dietary_restrictions)]
    }
    recipe["tags"] = suggest(recipe, hints)
    recipe["file"] = ""
    recipe["page"] = Path(name).name  # lets saving read the picture out of a .webarchive
    link = safe(scraper.image)
    recipe["image"] = urljoin(url or "", link) if link else ""
    return recipe


# ---- pictures: originals go to big_Images, small copies to tiny_Images --------------
MAX_IMAGE_BYTES = 15 * 1024 * 1024
AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
         "(KHTML, like Gecko) Version/17.0 Safari/605.1.15")
MAGIC = [(b"\xff\xd8\xff", ".jpg"), (b"\x89PNG", ".png"), (b"GIF8", ".gif")]


def image_kind(data):
    """File extension for the image bytes, or None if this is not a picture."""
    for prefix, ext in MAGIC:
        if data.startswith(prefix):
            return ext
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[4:12] in (b"ftypavif", b"ftypavis"):
        return ".avif"
    return None


def shrink(data, ext):
    """Scale big photos down to 900 px and re-save as JPEG (needs Pillow; optional)."""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return data, ext
    try:
        picture = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
        picture.thumbnail((900, 900))
        out = io.BytesIO()
        picture.convert("RGB").save(out, "JPEG", quality=82, optimize=True)
        return out.getvalue(), ".jpg"
    except Exception:
        return data, ext  # a format Pillow can't read: keep the original


def archive_picture(raw, url):
    """The picture's bytes if a Safari .webarchive already contains it, else None."""
    try:
        archive = plistlib.loads(raw)
    except Exception:
        return None
    for item in archive.get("WebSubresources", []):
        if item.get("WebResourceURL") == url:
            return item.get("WebResourceData")
    return None


def download(url, referer):
    try:
        import certifi
        context = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        context = None
    request = urllib.request.Request(url, headers={
        "User-Agent": AGENT, "Referer": referer or url,
        "Accept": "image/avif,image/webp,image/*,*/*;q=0.8"})
    with urllib.request.urlopen(request, timeout=20, context=context) as response:
        data = response.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("picture is larger than 15 MB")
    return data


def localize_image(recipe, raw=None):
    """Save the recipe picture: original into big_Images, 900 px copy into tiny_Images; on failure keep its web link.
    raw is the saved page's bytes when it is a .webarchive (it may hold the picture)."""
    link = recipe.get("image", "").strip()
    if not link.startswith(("http://", "https://")):
        return
    try:
        data = (archive_picture(raw, link) if raw else None) or download(link, recipe.get("web address"))
        ext = image_kind(data)
        if not ext:
            raise ValueError("not a picture")
        name = re.sub(r"[^a-z0-9]+", "-", recipe.get("title", "").lower()).strip("-") or "recipe"
        BIG.mkdir(exist_ok=True)
        TINY.mkdir(exist_ok=True)
        (BIG / f"{name}{ext}").write_bytes(data)  # the original, kept for later
        small, small_ext = shrink(data, ext)
        (TINY / f"{name}{small_ext}").write_bytes(small)
        recipe["image"] = f"tiny_Images/{name}{small_ext}"
    except Exception as error:  # the recipe still saves, with the picture's web link
        print(f"  could not save the picture for {recipe.get('title', '?')}: {error}")


def move_old_images(folder):
    """One-time tidy-up of the earlier single "images" folder: each original goes to
    big_Images, a 900 px copy goes to tiny_Images, and the recipes are pointed at it."""
    old = HERE / "images"
    if not old.is_dir():
        return
    try:
        from PIL import Image
    except ImportError:
        Image = None
    renamed = {}
    for path in sorted(old.iterdir()):
        if not path.is_file() or path.name.startswith("."):
            continue
        data, ext = path.read_bytes(), path.suffix.lower()
        small, small_ext = data, ext
        if ext != ".gif" and Image:
            try:
                with Image.open(io.BytesIO(data)) as picture:
                    biggest = max(picture.size)
            except Exception:
                biggest = 0
            if ext not in (".jpg", ".jpeg") or biggest > 900:
                small, small_ext = shrink(data, ext)
        big_target, tiny_target = BIG / path.name, TINY / f"{path.stem}{small_ext}"
        if big_target.exists() or tiny_target.exists():
            continue
        BIG.mkdir(exist_ok=True)
        TINY.mkdir(exist_ok=True)
        tiny_target.write_bytes(small)
        path.replace(big_target)
        renamed[path.name] = tiny_target.name
        print(f"  {path.name}: original -> big_Images, {len(small) // 1024} KB copy -> tiny_Images")
    if renamed and folder.is_dir():
        prefix = "image: images/"
        for txt in folder.glob("*.txt"):
            lines = txt.read_text(encoding="utf-8-sig").splitlines()
            fixed = [f"image: tiny_Images/{renamed[l.strip()[len(prefix):]]}"
                     if l.strip().startswith(prefix) and l.strip()[len(prefix):] in renamed else l
                     for l in lines]
            if fixed != lines:
                txt.write_text("\n".join(fixed) + "\n", encoding="utf-8")
    try:
        old.rmdir()  # only succeeds when it is empty
    except OSError:
        pass


def write_image_line(path, value):
    """Add or replace the "image:" line in an existing recipe .txt."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    header = next((i for i, l in enumerate(lines) if not l.strip()), len(lines))  # header ends at a blank line
    entry = f"image: {value}"
    found = next((i for i in range(header) if lines[i].lower().startswith("image:")), None)
    if found is not None:
        lines[found] = entry
    else:
        at = next((i + 1 for i in range(header) if lines[i].lower().startswith("web address:")), 1)
        lines.insert(at, entry)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def save(recipe, folder, source):
    folder.mkdir(parents=True, exist_ok=True)
    page = source / Path(recipe.get("page") or "x").name
    localize_image(recipe, page.read_bytes() if page.suffix.lower() == ".webarchive" and page.is_file() else None)
    name = Path(recipe.get("file") or "").name
    target = folder / name if name.endswith(".txt") else \
        output_path(folder, recipe.get("title", ""), "recipe")
    target.write_text(to_txt(recipe), encoding="utf-8")
    return target.name, recipe.get("image", "")


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Recipe tagger</title>
<style>
:root{--bg:#faf7f2;--surface:#fff;--ink:#2b2622;--muted:#7a7068;--line:#e8e1d7;--accent:#c2512f;--on:#fff;--chip:#f1ebe2}
@media(prefers-color-scheme:dark){:root{--bg:#1a1714;--surface:#242019;--ink:#f1ebe2;--muted:#a39a8f;--line:#3a342c;--accent:#e07a58;--on:#1a1714;--chip:#2f2a22}}
*{box-sizing:border-box}
body{margin:0 auto;max-width:900px;padding:24px 16px 80px;background:var(--bg);color:var(--ink);font:16px/1.5 -apple-system,system-ui,sans-serif}
h1{font:700 30px/1.1 "New York",Georgia,serif;margin:0 0 14px}
button,input,textarea{font:inherit;color:inherit}
button{cursor:pointer;border:1px solid var(--line);background:var(--chip);border-radius:999px;padding:6px 12px;font-size:14px}
button[aria-pressed=true],.primary{background:var(--accent);border-color:var(--accent);color:var(--on)}
.drop{display:block;border:2px dashed var(--line);border-radius:14px;padding:20px;text-align:center;cursor:pointer;color:var(--muted)}
.drop.over{border-color:var(--accent)}
.row{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:10px 0}
.label{min-width:70px;font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--muted)}
.card{background:var(--surface);border:1px solid var(--line);border-radius:16px;padding:18px;margin-top:14px}
input,textarea{width:100%;background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:8px}
textarea{min-height:150px;resize:vertical}
.fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px}
.fields label,.text{display:block;font-size:13px;color:var(--muted);margin-top:8px}
#status{color:var(--muted);min-height:24px}
</style></head><body>
<h1>Recipe tagger</h1>
<label class="drop" id="drop">Pages in this folder open automatically. You can also drop more here
<input id="files" type="file" multiple accept=".html,.htm,.webarchive" hidden></label>
<div class="row" id="queue"></div>
<div class="row"><span id="status" role="status"></span></div>
<div id="editor"></div>
<script>
const TOKEN="__TOKEN__", TAGS=__TAGS__;
const LABELS={type:"Type"};
let recipes=[], current=-1;
const $=id=>document.getElementById(id);
const el=(tag,props={},kids=[])=>{const n=Object.assign(document.createElement(tag),props);n.append(...kids);return n};
const say=t=>$("status").textContent=t;
async function api(path,body,headers={}){
  const res=await fetch(path,{method:"POST",body,headers:{"X-Token":TOKEN,...headers}});
  const data=await res.json();
  if(!res.ok) throw new Error(data.error);
  return data;
}
async function loadFolder(){
  say("Reading the pages in this folder…");
  try{
    const res=await fetch("/queue",{headers:{"X-Token":TOKEN}}), d=await res.json();
    if(!res.ok) throw new Error(d.error);
    recipes.push(...d.recipes.map(r=>({...r,saved:false})));
    if(recipes.length) show(0);
    say((recipes.length?recipes.length+" recipes waiting":"Nothing new in this folder")
      +(d.done?"; "+d.done+" already saved":"")
      +(d.failed.length?". Could not read: "+d.failed.join(", "):"")+"."
      +(d.stopping?" Nothing new to add, so the tagger has stopped. You can close this tab.":""));
  }catch(e){say("Could not read the folder: "+e.message)}
}
async function load(files){
  const failed=[];
  for(const file of [...files]){
    say("Reading "+file.name+"…");
    try{
      const r=await api("/import",file,{"X-Name":encodeURIComponent(file.name)});
      r.saved=!!r.file; recipes.push(r);
      if(current<0) show(recipes.length-1); else queue();
    }catch(e){failed.push(file.name+" ("+e.message+")")}
  }
  say(failed.length?"Could not read: "+failed.join(", "):"");
}
function queue(){
  $("queue").replaceChildren(...recipes.map((r,i)=>{
    const b=el("button",{type:"button",textContent:(r.saved?"✓ ":"")+(r.title||"(no title)"),onclick:()=>show(i)});
    b.setAttribute("aria-pressed",i===current); return b}));
}
function show(i){
  current=i; const r=recipes[i]; queue();
  const changed=()=>{if(r.saved){r.saved=false;queue()}};
  const card=el("div",{className:"card"});
  for(const [group,options] of Object.entries(TAGS)){
    const row=el("div",{className:"row"},[el("span",{className:"label",textContent:LABELS[group]||group})]);
    const chosen=r.tags[group]||(r.tags[group]=[]);
    for(const tag of [...options,...chosen.filter(t=>!options.includes(t))]){
      const b=el("button",{type:"button",textContent:tag});
      b.setAttribute("aria-pressed",chosen.includes(tag));
      b.onclick=()=>{const at=chosen.indexOf(tag);at<0?chosen.push(tag):chosen.splice(at,1);
        b.setAttribute("aria-pressed",at<0);changed()};
      row.append(b);
    }
    card.append(row);
  }
  const fields=el("div",{className:"fields"});
  for(const key of ["title","time","servings","source","author","web address","image"]){
    const input=el("input",{value:r[key],oninput:()=>{r[key]=input.value;changed()}});
    fields.append(el("label",{},[key,input]));
  }
  card.append(fields);
  for(const key of ["ingredients","instructions","notes"]){
    const box=el("textarea",{value:r[key].join("\n"),oninput:()=>{r[key]=box.value.split("\n");changed()}});
    card.append(el("label",{className:"text"},[key+" (one per line)",box]));
  }
  card.append(el("div",{className:"row"},[el("button",{type:"button",className:"primary",textContent:"Save .txt and next (⌘ Return)",onclick:save})]));
  $("editor").replaceChildren(card);
}
async function save(){
  const r=recipes[current]; if(!r) return;
  try{
    const res=await api("/save",JSON.stringify(r)); r.file=res.file; r.image=res.image; r.saved=true;
    const next=recipes.findIndex(x=>!x.saved);
    if(next>=0){show(next);scrollTo(0,0)} else queue();
    say("Saved "+r.file);
    if(next<0){
      const done=await api("/finish","");
      if(done.stopping) say("Saved "+r.file+". All recipes are done, so the tagger has stopped. You can close this tab.");
    }
  }catch(e){say("Not saved: "+e.message)}
}
loadFolder();
$("files").onchange=e=>{load(e.target.files);e.target.value=""};
for(const type of ["dragover","dragleave","drop"]) addEventListener(type,e=>{
  e.preventDefault(); $("drop").classList.toggle("over",type==="dragover");
  if(type==="drop") load(e.dataTransfer.files);
});
addEventListener("keydown",e=>{if((e.metaKey||e.ctrlKey)&&e.key==="Enter"){e.preventDefault();save()}});
addEventListener("beforeunload",e=>{if(recipes.some(r=>!r.saved)) e.preventDefault()});
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    folder = HERE / "txt_Recipes"
    source = HERE / "html_Recipes"
    keep_open = False

    def stop_soon(self, message):
        """Shut the server down a moment from now, after the page has its answer."""
        print(message)
        threading.Timer(1.5, self.server.shutdown).start()

    def reply(self, status, body, kind="application/json"):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/queue":
            if self.headers.get("X-Token") != TOKEN:
                return self.reply(403, {"error": "reload the page"})
            recipes, done, failed = [], 0, []
            for page in waiting_pages(self.source):
                try:
                    r = import_page(page.name, page.read_bytes(), self.folder)
                except Exception as error:
                    failed.append(f"{page.name} ({error})")
                    continue
                if r["file"]:
                    done += 1  # already saved as a .txt earlier
                else:
                    recipes.append(r)
            stopping = not recipes and not self.keep_open
            self.reply(200, {"recipes": recipes, "done": done, "failed": failed, "stopping": stopping})
            if stopping:
                self.stop_soon("Nothing new to add" + (f" ({done} already saved)." if done else "."))
            return
        if self.path != "/":
            return self.reply(404, {"error": "not found"})
        page = PAGE.replace("__TOKEN__", TOKEN).replace("__TAGS__", json.dumps(TAGS))
        self.reply(200, page, "text/html")

    def do_POST(self):
        if self.headers.get("X-Token") != TOKEN:
            return self.reply(403, {"error": "reload the page"})
        try:
            data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.path == "/import":
                result = import_page(unquote(self.headers.get("X-Name", "")), data, self.folder)
            elif self.path == "/finish":
                result = {"stopping": not self.keep_open}
                if result["stopping"]:
                    self.stop_soon("All recipes saved.")
            elif self.path == "/save":
                name, image = save(json.loads(data), self.folder, self.source)
                result = {"file": name, "image": image}
            else:
                return self.reply(404, {"error": "not found"})
            self.reply(200, result)
        except Exception as error:
            self.reply(400, {"error": str(error)})

    def log_message(self, *args):
        pass  # keep the Terminal quiet


def main():
    parser = argparse.ArgumentParser(description="Tag recipes in your browser.")
    parser.add_argument("-o", "--output", type=Path, help="folder for the .txt files")
    parser.add_argument("-i", "--input", type=Path, help="folder of saved pages (default: html_Recipes)")
    parser.add_argument("--keep-open", action="store_true", help="do not stop when there is nothing left to do")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    Handler.keep_open = args.keep_open
    if args.input:
        Handler.source = args.input.expanduser().resolve()
    if args.output:
        Handler.folder = args.output.expanduser().resolve()
    if not args.output and not (HERE / "txt_Recipes").exists() and (HERE / "recipes").is_dir():
        (HERE / "recipes").rename(HERE / "txt_Recipes")
        print("Renamed the recipes folder to txt_Recipes.")
    try:
        import PIL  # noqa: F401
    except ImportError:
        print("Pillow is not installed for this Python, so the tiny pictures will not be shrunk.\n"
              "Install it with:  ~/recipe-env/bin/pip install pillow")
    move_old_images(Handler.folder)
    if not Handler.source.is_dir():
        Handler.source.mkdir(parents=True)
        print(f"Made the {Handler.source.name} folder. Put your saved recipe pages in it.")
    loose = waiting_pages(HERE) if Handler.source != HERE else []
    if loose:
        print(f"Note: {len(loose)} saved page(s) next to this script are ignored. Move them into {Handler.source.name}.")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    address = f"http://127.0.0.1:{server.server_port}/"
    print(f"Recipe tagger is running at {address}\nReading pages from {Handler.source}\nSaving to {Handler.folder}\nPress Control-C to stop.")
    if not args.no_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    else:
        print("Stopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()