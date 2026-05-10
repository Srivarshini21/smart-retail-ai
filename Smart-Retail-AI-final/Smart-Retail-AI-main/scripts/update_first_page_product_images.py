from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import shutil
import sqlite3
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "store.db"
STATIC_IMAGE_ROOT = ROOT / "app" / "static" / "images"
MAPPING_CSV = ROOT / "data" / "product_image_mapping_120.csv"
SOURCE_CSV = ROOT / "data" / "product_image_sources_120.csv"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "ShopNovaProductImageUpdater/1.0 (local catalog maintenance)"
TARGET_CATEGORIES = [
    "Fashion",
    "Electronics",
    "Home & Living",
    "Skin Care",
    "Footwear",
    "Watches",
    "Accessories",
    "Grocery",
    "Sports",
    "Kids Wear",
]
PRODUCTS_PER_CATEGORY = 12
OUTPUT_SIZE = (900, 1100)


TYPE_HINTS: dict[str, list[str]] = {
    "Soft Knit Cardigan": ["knit cardigan", "cardigan sweater", "wool cardigan clothing"],
    "High Rise Jeans": ["blue jeans", "women jeans", "denim jeans clothing"],
    "Linen Co-ord Set": ["linen clothing outfit", "women two piece outfit", "linen suit clothing"],
    "Cotton Short Top": ["women cotton top", "women blouse", "women shirt fashion"],
    "Satin Midi Dress": ["satin dress", "midi dress", "women dress fashion"],
    "Wireless Mouse": ["wireless computer mouse", "computer mouse", "optical mouse"],
    "Bluetooth Earbuds": ["wireless earbuds", "bluetooth headphones", "earbuds"],
    "Portable Power Bank": ["power bank charger", "portable battery charger", "usb power bank"],
    "Smart LED Lamp": ["LED desk lamp", "smart lamp", "table lamp product"],
    "Compact Keyboard": ["computer keyboard", "compact keyboard", "wireless keyboard"],
    "Wall Shelf Unit": ["wall shelf", "wooden shelf", "home wall shelf"],
    "Scented Candle Trio": ["scented candle", "candles product", "decorative candle"],
    "Ceramic Dinner Set": ["ceramic dinner set", "dinnerware set", "ceramic plates"],
    "Cotton Bedsheet Set": ["bed sheet", "bedding set", "cotton bedding"],
    "Bamboo Storage Basket": ["storage basket", "woven basket", "bamboo basket"],
    "Hydrating Face Wash": ["face wash product", "facial cleanser bottle", "skin cleanser bottle"],
    "Vitamin C Serum": ["cosmetic serum bottle", "skin serum bottle", "vitamin serum bottle"],
    "Rosewater Toner": ["toner bottle skincare", "cosmetic bottle", "rose water bottle"],
    "Niacinamide Moisturizer": ["moisturizer jar", "face cream jar", "cosmetic cream jar"],
    "SPF 50 Sunscreen": ["sunscreen bottle", "sun cream product", "skincare sunscreen"],
    "Trekking Shoes": ["hiking shoes", "trekking shoes", "outdoor shoes"],
    "Leather Sandals": ["leather sandals", "sandals footwear", "summer sandals"],
    "Running Trainers": ["running shoes", "trainer shoes", "athletic shoes"],
    "White Court Sneakers": ["white sneakers", "tennis shoes", "court sneakers"],
    "White Sneakers": ["white sneakers", "white shoes", "sneakers product"],
    "Comfort Slip Ons": ["slip on shoes", "loafer shoes", "casual slip on footwear"],
    "Fitness Smartwatch": ["smartwatch fitness", "fitness watch", "smart watch product"],
    "Minimal Analog Watch": ["analog wristwatch", "minimal watch", "wrist watch product"],
    "Kids Digital Watch": ["digital wristwatch", "kids watch", "digital watch product"],
    "Leather Strap Watch": ["leather strap watch", "wristwatch leather strap", "analog watch leather"],
    "Chronograph Watch": ["chronograph watch", "wristwatch chronograph", "analog chronograph"],
    "Travel Backpack": ["travel backpack", "backpack product", "rucksack bag"],
    "Braided Belt": ["leather belt", "braided belt", "belt accessory"],
    "Slim Wallet": ["wallet product", "leather wallet", "slim wallet"],
    "Vegan Leather Tote": ["tote bag", "leather tote bag", "shopping tote bag"],
    "Statement Earrings": ["earrings jewelry", "statement earrings", "fashion earrings"],
    "Cold Pressed Oil": ["cooking oil bottle", "olive oil bottle", "vegetable oil bottle"],
    "Organic Basmati Rice": ["rice bag", "basmati rice", "rice package"],
    "Whole Wheat Pasta": ["pasta package", "whole wheat pasta", "dry pasta"],
    "Roasted Nut Mix": ["mixed nuts", "nuts bowl", "roasted nuts"],
    "Breakfast Oats": ["oats package", "oatmeal", "rolled oats"],
    "Gym Duffel Bag": ["gym bag", "duffel bag", "sports bag"],
    "Running Shorts": ["running shorts", "sports shorts", "athletic shorts"],
    "Yoga Mat": ["yoga mat", "exercise mat", "fitness mat"],
    "Training T-Shirt": ["sports t-shirt", "training shirt", "athletic t-shirt"],
    "Resistance Band Set": ["resistance bands", "exercise bands", "fitness bands"],
    "Printed T-Shirt Set": ["kids t-shirt", "children t-shirt", "printed t-shirt"],
    "Cotton Romper": ["baby romper", "infant romper", "baby clothes"],
    "School Shorts Pack": ["children shorts", "school shorts", "kids shorts"],
    "Party Frock": ["children dress", "girls dress", "party dress child"],
    "Denim Dungaree": ["denim dungarees", "child overalls", "denim overalls"],
}

TYPE_PATTERNS = sorted(TYPE_HINTS, key=len, reverse=True)

EXCLUDE_TITLE_TERMS = {
    "logo",
    "icon",
    "diagram",
    "map",
    "flag",
    "signature",
    "seal",
    "coat of arms",
    "svg",
    "train station",
    "locomotive",
    "railway",
}


@dataclass
class Product:
    id: int
    sku: str
    name: str
    category: str
    price: float
    stock: int
    created_at: str | None


@dataclass
class ImageCandidate:
    title: str
    url: str
    thumb_url: str
    description_url: str
    width: int
    height: int
    mime: str


def slugify(value: str) -> str:
    value = value.lower().replace("&", "and")
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return value.strip("-")


def product_rating(product_id: int) -> float:
    return round(4.2 + ((product_id or 1) % 8) / 10, 1)


def created_score(created_at: str | None) -> float:
    if not created_at:
        return 0
    return datetime.fromisoformat(created_at).timestamp() / 1_000_000_000


def load_target_products(db_path: Path) -> list[Product]:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        """
        select id, sku, name, category, price, stock, created_at
        from products
        where stock > 0
        """
    ).fetchall()
    con.close()

    products = [Product(**dict(row)) for row in rows]
    selected: list[Product] = []
    for category in TARGET_CATEGORIES:
        category_products = [p for p in products if p.category.lower() == category.lower()]
        category_products.sort(
            key=lambda p: (
                -created_score(p.created_at),
                -product_rating(p.id),
                p.price,
                p.name,
            )
        )
        selected.extend(category_products[:PRODUCTS_PER_CATEGORY])
    return selected


def product_type(name: str) -> str:
    for pattern in TYPE_PATTERNS:
        if pattern.lower() in name.lower():
            return pattern
    parts = name.split(maxsplit=1)
    return parts[1] if len(parts) > 1 else name


def commons_query(query: str, limit: int = 24) -> list[ImageCandidate]:
    params = {
        "action": "query",
        "generator": "search",
        "gsrsearch": f"{query} filetype:bitmap",
        "gsrnamespace": "6",
        "gsrlimit": str(limit),
        "prop": "imageinfo",
        "iiprop": "url|mime|size",
        "iiurlwidth": "900",
        "format": "json",
        "origin": "*",
    }
    url = f"{COMMONS_API}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=45) as response:
        payload = json.load(response)

    pages = payload.get("query", {}).get("pages", {})
    candidates: list[ImageCandidate] = []
    for page in sorted(pages.values(), key=lambda item: item.get("index", 9999)):
        info = (page.get("imageinfo") or [{}])[0]
        title = page.get("title", "")
        title_lc = title.lower()
        if any(term in title_lc for term in EXCLUDE_TITLE_TERMS):
            continue
        if info.get("mime") not in {"image/jpeg", "image/png", "image/webp"}:
            continue
        width = int(info.get("width") or 0)
        height = int(info.get("height") or 0)
        if width < 600 or height < 600:
            continue
        candidates.append(
            ImageCandidate(
                title=title,
                url=info.get("url", ""),
                thumb_url=info.get("thumburl", "") or info.get("url", ""),
                description_url=info.get("descriptionurl", ""),
                width=width,
                height=height,
                mime=info.get("mime", ""),
            )
        )
    return candidates


def download_bytes(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < 2:
                time.sleep(8 + attempt * 8)
                continue
            raise
    raise RuntimeError("Image download failed")


def resize_to_catalog_jpeg(image_bytes: bytes, out_path: Path) -> str:
    source_hash = hashlib.sha256(image_bytes).hexdigest()
    with Image.open(__import__("io").BytesIO(image_bytes)) as image:
        image = ImageOps.exif_transpose(image)
        if image.mode in {"RGBA", "LA"}:
            background = Image.new("RGBA", image.size, (255, 255, 255, 255))
            background.alpha_composite(image.convert("RGBA"))
            image = background.convert("RGB")
        else:
            image = image.convert("RGB")

        max_size = (OUTPUT_SIZE[0] - 72, OUTPUT_SIZE[1] - 72)
        image.thumbnail(max_size, Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", OUTPUT_SIZE, "#f8faf9")
        x = (OUTPUT_SIZE[0] - image.width) // 2
        y = (OUTPUT_SIZE[1] - image.height) // 2
        canvas.paste(image, (x, y))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(out_path, "JPEG", quality=88, optimize=True, progressive=True)
    return source_hash


def color_pair(seed: str) -> tuple[str, str, str]:
    digest = hashlib.sha256(seed.encode()).hexdigest()
    accent = f"#{digest[0:6]}"
    secondary = f"#{digest[6:12]}"
    pale = f"#{digest[12:18]}"
    return accent, secondary, pale


def draw_shirt(draw: ImageDraw.ImageDraw, accent: str, secondary: str) -> None:
    draw.polygon([(330, 300), (260, 390), (330, 460), (365, 420), (365, 690), (535, 690), (535, 420), (570, 460), (640, 390), (570, 300)], fill=accent, outline="#26322f")
    draw.polygon([(388, 300), (450, 350), (512, 300)], fill="#ffffff")
    draw.line((365, 510, 535, 510), fill=secondary, width=10)


def draw_jeans(draw: ImageDraw.ImageDraw, accent: str, secondary: str) -> None:
    draw.rounded_rectangle((340, 260, 560, 355), radius=18, fill=accent, outline="#26322f", width=4)
    draw.polygon([(350, 350), (445, 350), (425, 710), (315, 710)], fill=accent, outline="#26322f")
    draw.polygon([(455, 350), (550, 350), (585, 710), (475, 710)], fill=secondary, outline="#26322f")
    draw.line((450, 350, 450, 700), fill="#f8faf9", width=5)
    draw.arc((372, 282, 440, 350), 0, 90, fill="#f8faf9", width=4)
    draw.arc((462, 282, 530, 350), 90, 180, fill="#f8faf9", width=4)


def draw_dress(draw: ImageDraw.ImageDraw, accent: str, secondary: str) -> None:
    draw.polygon([(430, 260), (470, 260), (620, 710), (280, 710)], fill=accent, outline="#26322f")
    draw.polygon([(390, 300), (260, 410), (330, 475), (420, 360)], fill=secondary, outline="#26322f")
    draw.polygon([(510, 300), (640, 410), (570, 475), (480, 360)], fill=secondary, outline="#26322f")
    draw.arc((385, 230, 515, 365), 0, 180, fill="#ffffff", width=8)


def draw_cardigan(draw: ImageDraw.ImageDraw, accent: str, secondary: str) -> None:
    draw.rounded_rectangle((310, 280, 590, 700), radius=42, fill=accent, outline="#26322f", width=4)
    draw.polygon([(450, 300), (535, 700), (365, 700)], fill="#ffffff")
    draw.line((450, 330, 450, 685), fill=secondary, width=8)
    for y in range(390, 640, 70):
        draw.ellipse((430, y, 470, y + 40), fill=secondary)


def draw_mouse(draw: ImageDraw.ImageDraw, accent: str, secondary: str) -> None:
    draw.rounded_rectangle((310, 260, 590, 720), radius=138, fill=accent, outline="#26322f", width=5)
    draw.line((450, 270, 450, 430), fill="#f8faf9", width=5)
    draw.rounded_rectangle((425, 315, 475, 415), radius=22, fill=secondary)
    draw.arc((270, 260, 630, 760), 200, 340, fill="#d9e2df", width=12)


def draw_earbuds(draw: ImageDraw.ImageDraw, accent: str, secondary: str) -> None:
    draw.rounded_rectangle((325, 560, 575, 700), radius=42, fill="#ffffff", outline=accent, width=8)
    draw.ellipse((300, 320, 430, 450), fill=accent, outline="#26322f", width=4)
    draw.ellipse((470, 320, 600, 450), fill=secondary, outline="#26322f", width=4)
    draw.rounded_rectangle((365, 430, 410, 610), radius=18, fill=accent)
    draw.rounded_rectangle((490, 430, 535, 610), radius=18, fill=secondary)


def draw_keyboard(draw: ImageDraw.ImageDraw, accent: str, secondary: str) -> None:
    draw.rounded_rectangle((210, 360, 690, 620), radius=28, fill=accent, outline="#26322f", width=5)
    for row in range(4):
        for col in range(9):
            x = 245 + col * 48
            y = 395 + row * 45
            draw.rounded_rectangle((x, y, x + 34, y + 26), radius=6, fill="#ffffff")
    draw.rounded_rectangle((350, 585, 550, 608), radius=8, fill=secondary)


def draw_bottle(draw: ImageDraw.ImageDraw, accent: str, secondary: str) -> None:
    draw.rounded_rectangle((365, 245, 535, 705), radius=42, fill="#ffffff", outline=accent, width=8)
    draw.rectangle((402, 190, 498, 255), fill=secondary, outline="#26322f")
    draw.rounded_rectangle((385, 430, 515, 565), radius=18, fill=accent)
    draw.line((400, 610, 500, 610), fill=secondary, width=10)


def draw_shoe(draw: ImageDraw.ImageDraw, accent: str, secondary: str) -> None:
    draw.polygon([(240, 570), (360, 420), (555, 490), (680, 600), (650, 690), (260, 690)], fill=accent, outline="#26322f")
    draw.rounded_rectangle((235, 650, 700, 725), radius=36, fill="#ffffff", outline="#26322f", width=4)
    for x in range(405, 540, 35):
        draw.line((x, 495, x + 45, 555), fill="#ffffff", width=6)
    draw.arc((310, 400, 500, 610), 205, 320, fill=secondary, width=8)


def draw_watch(draw: ImageDraw.ImageDraw, accent: str, secondary: str) -> None:
    draw.rounded_rectangle((390, 190, 510, 350), radius=28, fill=secondary, outline="#26322f", width=4)
    draw.rounded_rectangle((390, 590, 510, 750), radius=28, fill=secondary, outline="#26322f", width=4)
    draw.ellipse((315, 315, 585, 585), fill="#ffffff", outline=accent, width=14)
    draw.line((450, 450, 450, 360), fill="#26322f", width=7)
    draw.line((450, 450, 525, 480), fill="#26322f", width=7)


def draw_bag(draw: ImageDraw.ImageDraw, accent: str, secondary: str) -> None:
    draw.rounded_rectangle((285, 360, 615, 710), radius=36, fill=accent, outline="#26322f", width=5)
    draw.arc((350, 230, 550, 470), 180, 360, fill=secondary, width=18)
    draw.rounded_rectangle((345, 445, 555, 610), radius=22, fill="#ffffff", outline=secondary, width=5)


def draw_box_pack(draw: ImageDraw.ImageDraw, accent: str, secondary: str) -> None:
    draw.rounded_rectangle((310, 250, 590, 715), radius=34, fill="#ffffff", outline=accent, width=8)
    draw.rounded_rectangle((345, 330, 555, 500), radius=22, fill=accent)
    draw.rectangle((345, 545, 555, 590), fill=secondary)
    draw.ellipse((385, 615, 515, 685), fill="#f3dcc0", outline="#d6a561", width=5)


def draw_home_item(draw: ImageDraw.ImageDraw, accent: str, secondary: str) -> None:
    draw.rounded_rectangle((245, 310, 655, 420), radius=18, fill=accent, outline="#26322f", width=5)
    draw.rounded_rectangle((285, 450, 615, 560), radius=18, fill="#ffffff", outline=secondary, width=8)
    draw.rounded_rectangle((320, 590, 580, 700), radius=18, fill=secondary, outline="#26322f", width=5)


def draw_sports_item(draw: ImageDraw.ImageDraw, accent: str, secondary: str) -> None:
    draw.rounded_rectangle((275, 500, 625, 620), radius=60, fill=accent, outline="#26322f", width=5)
    draw.ellipse((250, 455, 395, 665), fill=secondary, outline="#26322f", width=5)
    draw.ellipse((505, 455, 650, 665), fill=secondary, outline="#26322f", width=5)
    draw.arc((330, 310, 570, 740), 80, 280, fill="#ffffff", width=10)


def draw_kids_item(draw: ImageDraw.ImageDraw, accent: str, secondary: str) -> None:
    draw.polygon([(335, 290), (270, 420), (335, 500), (370, 455), (370, 690), (530, 690), (530, 455), (565, 500), (630, 420), (565, 290)], fill=accent, outline="#26322f")
    draw.rounded_rectangle((390, 490, 510, 620), radius=20, fill=secondary)
    draw.ellipse((405, 315, 495, 405), fill="#ffffff")


def draw_product_shape(draw: ImageDraw.ImageDraw, ptype: str, category: str, accent: str, secondary: str) -> None:
    text = f"{ptype} {category}".lower()
    if "jeans" in text or "dungaree" in text:
        draw_jeans(draw, accent, secondary)
    elif "dress" in text or "frock" in text:
        draw_dress(draw, accent, secondary)
    elif "cardigan" in text:
        draw_cardigan(draw, accent, secondary)
    elif "mouse" in text:
        draw_mouse(draw, accent, secondary)
    elif "earbuds" in text or "headphones" in text:
        draw_earbuds(draw, accent, secondary)
    elif "keyboard" in text:
        draw_keyboard(draw, accent, secondary)
    elif any(token in text for token in ["serum", "wash", "toner", "moisturizer", "sunscreen", "oil"]):
        draw_bottle(draw, accent, secondary)
    elif any(token in text for token in ["shoe", "sneaker", "trainer", "sandal", "slip"]):
        draw_shoe(draw, accent, secondary)
    elif "watch" in text:
        draw_watch(draw, accent, secondary)
    elif any(token in text for token in ["bag", "wallet", "tote", "backpack"]):
        draw_bag(draw, accent, secondary)
    elif any(token in text for token in ["rice", "pasta", "oats", "nut"]):
        draw_box_pack(draw, accent, secondary)
    elif any(token in text for token in ["bedsheet", "dinner", "basket", "candle", "shelf"]):
        draw_home_item(draw, accent, secondary)
    elif any(token in text for token in ["yoga", "resistance", "gym", "sports"]):
        draw_sports_item(draw, accent, secondary)
    elif category.lower() == "kids wear":
        draw_kids_item(draw, accent, secondary)
    else:
        draw_shirt(draw, accent, secondary)


def draw_fallback_asset(product: Product, out_path: Path) -> str:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas = Image.new("RGB", OUTPUT_SIZE, "#f8faf9")
    draw = ImageDraw.Draw(canvas)
    ptype = product_type(product.name)
    accent, secondary, _ = color_pair(product.sku)

    draw.rounded_rectangle((92, 86, 808, 804), radius=36, fill="#ffffff", outline="#d9e2df", width=4)
    draw_product_shape(draw, ptype, product.category, accent, secondary)

    try:
        font_large = ImageFont.truetype("arial.ttf", 40)
        font_small = ImageFont.truetype("arial.ttf", 28)
    except OSError:
        font_large = ImageFont.load_default()
        font_small = ImageFont.load_default()

    lines = wrap_text(product.name, 28)
    y = 840
    for line in lines[:3]:
        bbox = draw.textbbox((0, 0), line, font=font_large)
        draw.text(((OUTPUT_SIZE[0] - (bbox[2] - bbox[0])) // 2, y), line, fill="#17211f", font=font_large)
        y += 52
    bbox = draw.textbbox((0, 0), product.category, font=font_small)
    draw.text(((OUTPUT_SIZE[0] - (bbox[2] - bbox[0])) // 2, y + 12), product.category, fill="#51625d", font=font_small)

    canvas.save(out_path, "JPEG", quality=90, optimize=True, progressive=True)
    return hashlib.sha256(out_path.read_bytes()).hexdigest()


def wrap_text(text: str, width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current: list[str] = []
    for word in words:
        proposed = " ".join(current + [word])
        if len(proposed) > width and current:
            lines.append(" ".join(current))
            current = [word]
        else:
            current.append(word)
    if current:
        lines.append(" ".join(current))
    return lines


def build_candidate_cache(products: list[Product], wait_seconds: float) -> dict[str, list[ImageCandidate]]:
    cache: dict[str, list[ImageCandidate]] = {}
    for ptype in sorted({product_type(product.name) for product in products}):
        candidates: list[ImageCandidate] = []
        seen_urls: set[str] = set()
        queries = TYPE_HINTS.get(ptype, [ptype])
        for query in queries:
            for attempt in range(3):
                try:
                    for candidate in commons_query(query):
                        clean_url = candidate.url.split("?", 1)[0]
                        if clean_url not in seen_urls:
                            seen_urls.add(clean_url)
                            candidates.append(candidate)
                    break
                except urllib.error.HTTPError as exc:
                    if exc.code == 429:
                        time.sleep(8 + attempt * 8)
                        continue
                    raise
            time.sleep(wait_seconds)
        cache[ptype] = candidates
        print(f"{ptype}: {len(candidates)} reusable candidates")
    return cache


def update_database(db_path: Path, mappings: list[dict[str, str]]) -> None:
    con = sqlite3.connect(db_path)
    try:
        for row in mappings:
            con.execute(
                """
                update products
                set image = ?, image_url = ?, image_blob_name = null, image_uploaded_at = null
                where id = ?
                """,
                (row["image_path"], row["image_path"], row["id"]),
            )
        con.commit()
    finally:
        con.close()


def update_products_csv(mappings: list[dict[str, str]]) -> None:
    csv_path = ROOT / "products.csv"
    if not csv_path.exists():
        return
    by_sku = {row["sku"]: row["image_path"] for row in mappings}
    with csv_path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
        fieldnames = f.readline()
    if not rows:
        return
    columns = list(rows[0].keys())
    for row in rows:
        image_path = by_sku.get(row.get("sku", ""))
        if image_path:
            row["image"] = image_path
            row["image_url"] = image_path
            row["image_blob_name"] = ""
            row["image_uploaded_at"] = ""
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def write_reports(mappings: list[dict[str, str]], sources: list[dict[str, str]]) -> None:
    MAPPING_CSV.parent.mkdir(parents=True, exist_ok=True)
    with MAPPING_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["id", "sku", "name", "category", "product_type", "image_path"],
        )
        writer.writeheader()
        writer.writerows(mappings)
    with SOURCE_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["id", "sku", "name", "category", "product_type", "source_title", "source_url", "source_page"],
        )
        writer.writeheader()
        writer.writerows(sources)


def run(apply: bool, allow_fallback: bool, wait_seconds: float, local_only: bool) -> None:
    products = load_target_products(DB_PATH)
    if len(products) != len(TARGET_CATEGORIES) * PRODUCTS_PER_CATEGORY:
        raise RuntimeError(f"Expected 120 products, found {len(products)}")

    STATIC_IMAGE_ROOT.mkdir(parents=True, exist_ok=True)
    candidate_cache = {} if local_only else build_candidate_cache(products, wait_seconds)
    used_source_urls: set[str] = set()
    used_hashes: set[str] = set()
    mappings: list[dict[str, str]] = []
    sources: list[dict[str, str]] = []

    for product in products:
        ptype = product_type(product.name)
        category_slug = slugify(product.category)
        filename = f"{product.id}-{slugify(product.name)}.jpg"
        out_path = STATIC_IMAGE_ROOT / category_slug / filename
        image_path = f"/static/images/{category_slug}/{filename}"

        chosen: ImageCandidate | None = None
        source_hash = ""
        failed_candidates = 0
        for candidate in candidate_cache.get(ptype, []):
            clean_url = candidate.url.split("?", 1)[0]
            if clean_url in used_source_urls:
                continue
            try:
                image_bytes = download_bytes(candidate.thumb_url)
                source_hash = resize_to_catalog_jpeg(image_bytes, out_path)
                time.sleep(0.25)
            except Exception as exc:
                safe_title = candidate.title.encode("ascii", "ignore").decode("ascii")
                print(f"skip source for {product.sku}: {safe_title} ({exc})")
                failed_candidates += 1
                if failed_candidates >= 8:
                    break
                continue
            if source_hash in used_hashes:
                out_path.unlink(missing_ok=True)
                continue
            chosen = candidate
            used_source_urls.add(clean_url)
            used_hashes.add(source_hash)
            break

        if not chosen:
            if not allow_fallback and not local_only:
                raise RuntimeError(f"No unique reusable image found for {product.sku} {product.name}")
            source_hash = draw_fallback_asset(product, out_path)
            used_hashes.add(source_hash)
            source_title = "Generated local product asset"
            source_url = ""
            source_page = ""
        else:
            source_title = chosen.title
            source_url = chosen.url.split("?", 1)[0]
            source_page = chosen.description_url

        mappings.append(
            {
                "id": str(product.id),
                "sku": product.sku,
                "name": product.name,
                "category": product.category,
                "product_type": ptype,
                "image_path": image_path,
            }
        )
        sources.append(
            {
                "id": str(product.id),
                "sku": product.sku,
                "name": product.name,
                "category": product.category,
                "product_type": ptype,
                "source_title": source_title,
                "source_url": source_url,
                "source_page": source_page,
            }
        )
        print(f"mapped {product.sku}: {image_path}")

    write_reports(mappings, sources)
    if apply:
        backup_path = DB_PATH.with_suffix(f".product-image-backup-{datetime.now().strftime('%Y%m%d%H%M%S')}.db")
        shutil.copy2(DB_PATH, backup_path)
        update_database(DB_PATH, mappings)
        update_products_csv(mappings)
        print(f"Updated database. Backup: {backup_path}")
    else:
        print("Dry run complete. Re-run with --apply to update products.image and products.image_url.")
    print(f"Mapping report: {MAPPING_CSV}")
    print(f"Source report: {SOURCE_CSV}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Update first-page ShopNova product images only.")
    parser.add_argument("--apply", action="store_true", help="Update data/store.db and products.csv after assets are saved.")
    parser.add_argument(
        "--allow-fallback",
        action="store_true",
        help="Create a local generated product-style asset only when reusable image search is insufficient.",
    )
    parser.add_argument("--wait", type=float, default=1.2, help="Seconds to wait between Wikimedia Commons API calls.")
    parser.add_argument("--local-only", action="store_true", help="Generate local product assets without network search.")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    run(apply=args.apply, allow_fallback=args.allow_fallback, wait_seconds=args.wait, local_only=args.local_only)
