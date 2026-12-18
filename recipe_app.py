#!/usr/bin/env python3
"""Tag recipes in your browser: import saved pages, toggle tags, save .txt.

Keep this file in the same folder as scrap.py, then run:
    ~/recipe-env/bin/python recipe_app.py
Every saved page in this folder opens in turn (use -i FOLDER to read another).
.txt files go in a "recipes" folder next to this script (change with -o FOLDER).
"""

import argparse
import json
import re
import secrets
import tempfile
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

import scrap  # the converter; also checks that recipe-scrapers is installed

HERE = Path(__file__).resolve().parent
TAGS = scrap.TAGS  # edit the lists in scrap.py
TOKEN = secrets.token_urlsafe(16)  # stops other web pages from talking to this app
FIELDS = ["title", "time", "servings", "source", "author", "web address"]
SECTIONS = ["ingredients", "instructions", "notes"]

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
        ("Make-Ahead", r"make[- ]ahead|overnight|ahead of time|in advance", "all"),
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
        "", "ingredients:", *[f"- {i}" for i in rows("ingredients")],
        "", "instructions:", *[f"{n}. {s}" for n, s in enumerate(rows("instructions"), 1)],
        "", "notes:", *rows("notes"),
    ]
    return "\n".join(lines).rstrip() + "\n"


SKIP_NAMES = {"template.html", "my recipes.html", "index.html"}


def waiting_pages(source):
    """Saved pages in the folder, in name order (not the template or the compiled page)."""
    return sorted(p for p in source.iterdir()
                  if p.is_file() and p.suffix.lower() in scrap.PAGE_TYPES
                  and p.name.lower() not in SKIP_NAMES and not p.name.startswith("."))


def import_page(name, data, folder):
    suffix = Path(name).suffix.lower()
    if suffix not in scrap.PAGE_TYPES:
        raise ValueError("not an .html or .webarchive file")
    with tempfile.TemporaryDirectory() as temp:
        page = Path(temp) / f"page{suffix}"
        page.write_bytes(data)
        title, lines, url, _ = scrap.format_recipe(page)
        html, _ = scrap.read_page(page)
    recipe = parse_txt("\n".join(lines))

    existing = scrap.output_path(folder, title, Path(name).stem, unique=False)
    if scrap.already_converted(folder, title, url):
        # Reopen the saved version so earlier tags and hand edits are kept.
        return {**parse_txt(existing.read_text(encoding="utf-8")), "file": existing.name}

    scraper = scrap.scrape_html(html, org_url=url or scrap.UNKNOWN_URL, supported_only=False)
    hints = {
        key: str(scrap.safe(method) or "") for key, method in [
            ("category", scraper.category), ("keywords", scraper.keywords),
            ("cuisine", scraper.cuisine), ("diet", scraper.dietary_restrictions)]
    }
    recipe["tags"] = suggest(recipe, hints)
    recipe["file"] = ""
    return recipe


def save(recipe, folder):
    folder.mkdir(parents=True, exist_ok=True)
    name = Path(recipe.get("file") or "").name
    target = folder / name if name.endswith(".txt") else \
        scrap.output_path(folder, recipe.get("title", ""), "recipe")
    target.write_text(to_txt(recipe), encoding="utf-8")
    return target.name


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
      +(d.failed.length?". Could not read: "+d.failed.join(", "):"")+".");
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
  for(const key of ["title","time","servings","source","author","web address"]){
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
    r.file=(await api("/save",JSON.stringify(r))).file; r.saved=true;
    const next=recipes.findIndex(x=>!x.saved);
    if(next>=0){show(next);scrollTo(0,0)} else queue();
    say("Saved "+r.file);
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
    folder = HERE / "recipes"
    source = HERE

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
            return self.reply(200, {"recipes": recipes, "done": done, "failed": failed})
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
            elif self.path == "/save":
                result = {"file": save(json.loads(data), self.folder)}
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
    parser.add_argument("-i", "--input", type=Path, help="folder of saved pages (default: next to this script)")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    if args.input:
        Handler.source = args.input.expanduser().resolve()
    if args.output:
        Handler.folder = args.output.expanduser().resolve()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    address = f"http://127.0.0.1:{server.server_port}/"
    print(f"Recipe tagger is running at {address}\nReading pages from {Handler.source}\nSaving to {Handler.folder}\nPress Control-C to stop.")
    if not args.no_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()