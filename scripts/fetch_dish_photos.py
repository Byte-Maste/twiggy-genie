# Fetch dish photos: one openly licensed food photo per dish type, from Wikimedia Commons.
# The dataset has no images, and there are only 46 distinct dish names, so one photo per name covers all 3,000 dishes.
# A one-off developer tool (not part of the server). It writes:
#   web/public/dishes/<slug>.jpg   480px wide thumbnails, served at /app/dishes/...
#   web/src/dishPhotos.json        name -> file, author, licence, source page (shown on the Image credits page)
#   IMAGE_CREDITS.md               the same credits as a table
# Only free licences are kept (CC0, public domain, CC BY, CC BY-SA). Photos are illustrative, not the real dish.
#
#   .venv\Scripts\python.exe scripts\fetch_dish_photos.py            # fetch the missing ones
#   .venv\Scripts\python.exe scripts\fetch_dish_photos.py --refresh  # fetch them all again

import argparse
import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PHOTO_DIR = REPO / "web" / "public" / "dishes"
CREDITS_JSON = REPO / "web" / "src" / "dishPhotos.json"
CREDITS_MD = REPO / "IMAGE_CREDITS.md"
API = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "TwiggyGenieDemo/1.0 (food ordering demo; images credited)"
WIDTH = 480
FREE_LICENSES = re.compile(r"^(cc0|public domain|pd|cc by(-sa)? [0-9.]+|cc by(-sa)?)", re.IGNORECASE)

# Dish name (as in data/dishes.json, without " (Large)") -> what to search for on Commons.
QUERIES = {
    "Aloo Paratha": "aloo paratha", "Bhel Puri": "bhel puri", "Butter Chicken": "butter chicken",
    "Chettinad Chicken": "chettinad chicken", "Chicken Kathi Roll": "kathi roll", "Chilli Paneer": "chilli paneer",
    "Chocolate Brownie": "chocolate brownie", "Chole Bhature": "chole bhature", "Crab Masala": "crab masala curry",
    "Dabeli": "dabeli", "Dal Makhani": "dal makhani", "Egg Biryani": "egg biryani", "Egg Fried Rice": "egg fried rice",
    "Fish Fry": "fried fish", "Fruit Custard": "fruit custard", "Grilled Chicken Bowl": "grilled chicken salad bowl",
    "Gulab Jamun": "gulab jamun", "Hyderabadi Chicken Biryani": "hyderabadi biryani", "Idli Sambar": "idli sambar",
    "Jeera Rice": "jeera rice", "Kadai Paneer": "kadai paneer", "Kung Pao Chicken": "kung pao chicken",
    "Lemon Rice": "lemon rice", "Masala Dosa": "masala dosa", "Medu Vada": "medu vada",
    "Millet Khichdi": "khichdi", "Mutton Biryani": "mutton biryani", "Mysore Masala Dosa": "mysore masala dosa",
    "Paneer Biryani": "paneer biryani", "Paneer Butter Masala": "paneer butter masala",
    "Paneer Tikka Salad": "paneer tikka", "Pani Puri": "pani puri", "Pav Bhaji": "pav bhaji",
    "Peanut Chikki": "chikki", "Prawn Curry": "prawn curry", "Quinoa Salad": "quinoa salad",
    "Rasmalai": "rasmalai", "Rava Upma": "upma", "Rogan Josh": "rogan josh", "Schezwan Fried Rice": "szechuan fried rice",
    "Sprouts Chaat": "sprouts salad", "Vada Pav": "vada pav", "Veg Dum Biryani": "vegetable biryani",
    "Veg Hakka Noodles": "hakka noodles", "Veg Manchurian": "gobi manchurian", "Veg Thali": "vegetarian thali",
}

# Hand-picked Commons files for names whose first search hit was wrong (found by reviewing a contact sheet).
OVERRIDES: dict[str, str] = {
    "Fruit Custard": "Fruit Custard a Navrati special dish - Gujarat - SHAILI 010.jpg",   # was a custard-apple fruit
    "Schezwan Fried Rice": "Vegetable Fried Rice.jpg",                                    # was beans on black rice
    "Quinoa Salad": "Healthy quinoa salad with dried fruit.jpg",
    "Fish Fry": "Kerala Fish Fry.jpg",                                                    # was raw-looking fish
    "Millet Khichdi": "MoongDal Khichdi.jpg",                                             # was noodle-like
}

# Dishes with no free photo of their own that share a close match's photo.
ALIASES = {"Mysore Masala Dosa": "Masala Dosa"}

# The photo shown for a restaurant of each cuisine.
CUISINE_PHOTOS = {
    "South Indian": "Masala Dosa", "North Indian": "Butter Chicken", "Biryani": "Hyderabadi Chicken Biryani",
    "Chinese": "Veg Hakka Noodles", "Street Food": "Pav Bhaji", "Desserts": "Gulab Jamun", "Seafood": "Prawn Curry",
    "Healthy": "Quinoa Salad",
}


# "Mysore Masala Dosa" -> "mysore-masala-dosa"
def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


# HTML from Commons metadata -> plain text ("<a href=..>Jane</a>" -> "Jane").
def plain(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text or "")).split())


# GET a URL (Commons blocks some HTTP client libraries, so plain urllib with a descriptive User-Agent).
def fetch(url: str, params: dict | None = None) -> bytes:
    if params:
        url += "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(4):  # retry network hiccups (a flaky DNS, a dropped connection)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.read()
        except OSError:
            if attempt == 3:
                raise
            time.sleep(3 * (attempt + 1))
    raise RuntimeError("unreachable")


# Commons API call, retried while its search says it's too busy.
def api(params: dict) -> dict:
    for attempt in range(5):
        body = json.loads(fetch(API, params))
        if body.get("error", {}).get("code") != "cirrussearch-too-busy-error":
            return body
        time.sleep(5 * (attempt + 1))
    return body


# Image pages for a search, or for one exact file name.
def image_pages(query: str | None = None, title: str | None = None) -> list[dict]:
    params = {"action": "query", "format": "json", "prop": "imageinfo", "iiprop": "url|extmetadata|mime",
              "iiurlwidth": WIDTH}
    if title:
        params["titles"] = title if title.startswith("File:") else f"File:{title}"
    else:
        params.update({"generator": "search", "gsrsearch": f"{query} filetype:bitmap", "gsrnamespace": 6,
                       "gsrlimit": 15})
    pages = api(params).get("query", {}).get("pages", {})
    return sorted(pages.values(), key=lambda p: p.get("index", 0))


# The first JPEG with a free licence, as {thumb, author, license, source}.
def first_free_photo(pages: list[dict]) -> dict | None:
    for page in pages:
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        license_name = plain(meta.get("LicenseShortName", {}).get("value", ""))
        if info.get("mime") != "image/jpeg" or not FREE_LICENSES.match(license_name) or not info.get("thumburl"):
            continue
        return {"thumb": info["thumburl"], "license": license_name,
                "author": plain(meta.get("Artist", {}).get("value", "")) or "Unknown",
                "source": info.get("descriptionurl", "")}
    return None


# Find, download and record one dish's photo.
def fetch_one(name: str) -> dict | None:
    pages = image_pages(title=OVERRIDES[name]) if name in OVERRIDES else image_pages(QUERIES[name])
    photo = first_free_photo(pages)
    if photo is None:
        return None
    file_name = f"{slug(name)}.jpg"
    (PHOTO_DIR / file_name).write_bytes(fetch(photo["thumb"]))
    return {"file": file_name, "author": photo["author"][:120], "license": photo["license"], "source": photo["source"]}


# The credits table for IMAGE_CREDITS.md.
def credits_markdown(photos: dict) -> str:
    lines = ["# Image credits", "",
             "Dish photos are illustrative (the dataset has no images). They come from Wikimedia Commons under free",
             "licences and are shown at 480px. Fetched by `scripts/fetch_dish_photos.py`.", "",
             "| Dish | Author | Licence | Source |", "|---|---|---|---|"]
    for name, p in sorted(photos.items()):
        lines.append(f"| {name} | {p['author'].replace('|', '/')} | {p['license']} | [Commons]({p['source']}) |")
    return "\n".join(lines) + "\n"


# Write the credits (JSON for the web app, Markdown for people).
def save(photos: dict) -> None:
    data = {"dishes": dict(sorted(photos.items())), "cuisines": CUISINE_PHOTOS}
    CREDITS_JSON.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    CREDITS_MD.write_text(credits_markdown(photos), encoding="utf-8", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch one free food photo per dish type from Wikimedia Commons.")
    parser.add_argument("--refresh", action="store_true", help="fetch every photo again")
    parser.add_argument("--only", nargs="*", help="only these dish names")
    args = parser.parse_args()

    PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    saved = json.loads(CREDITS_JSON.read_text(encoding="utf-8")) if CREDITS_JSON.exists() else {}
    photos = saved.get("dishes", {})
    names = args.only or sorted(QUERIES)
    for name in names:
        if name in photos and not args.refresh and not args.only and (PHOTO_DIR / photos[name]["file"]).exists():
            continue
        found = fetch_one(name)
        if found:
            photos[name] = found
            save(photos)  # keep progress if a later one fails
            print(f"ok    {name:28} {found['license']:14} {found['author'][:40]}")
        else:
            print(f"MISS  {name}", file=sys.stderr)
        time.sleep(1)  # be gentle with Commons

    for name, same_as in ALIASES.items():
        if name not in photos and same_as in photos:
            photos[name] = photos[same_as]
    save(photos)
    total = sum(f.stat().st_size for f in PHOTO_DIR.glob("*.jpg"))
    print(f"{len(photos)} of {len(QUERIES)} dishes have a photo; {total / 1024:.0f} KB in {PHOTO_DIR}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
