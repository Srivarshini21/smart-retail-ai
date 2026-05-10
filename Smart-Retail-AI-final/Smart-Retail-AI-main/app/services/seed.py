from sqlalchemy.orm import Session
from datetime import datetime, timedelta
from uuid import uuid4
from urllib.parse import quote
from pathlib import Path
import csv
import hashlib
from app.auth import hash_password
from app.config import settings
from app.models import Product, User, Order, OrderItem, UserActivity, AuditLog
from app.services.forecast_seed_service import forecast_seed_service
from app.services.user_management_service import Role, UserRole


PRODUCTS = [
    {
        "sku": "SH-TS-001", "name": "Classic Black T-Shirt", "category": "T-Shirts",
        "description": "Premium cotton black t-shirt for daily wear.", "price": 799,
        "stock": 35, "image": "https://images.unsplash.com/photo-1521572163474-6864f9cf17ab?q=80&w=800&auto=format&fit=crop", "sizes": "S,M,L,XL"
    },
    {
        "sku": "SH-HD-002", "name": "Urban Grey Hoodie", "category": "Hoodies",
        "description": "Soft fleece hoodie with modern streetwear fit.", "price": 1899,
        "stock": 18, "image": "https://images.unsplash.com/photo-1556821840-3a63f95609a7?q=80&w=800&auto=format&fit=crop", "sizes": "M,L,XL"
    },
    {
        "sku": "SH-JN-003", "name": "Slim Fit Blue Jeans", "category": "Jeans",
        "description": "Stretchable slim-fit jeans with clean finish.", "price": 2199,
        "stock": 22, "image": "https://images.unsplash.com/photo-1541099649105-f69ad21f3246?q=80&w=800&auto=format&fit=crop", "sizes": "30,32,34,36"
    },
    {
        "sku": "SH-JK-004", "name": "Denim Jacket", "category": "Jackets",
        "description": "Versatile denim jacket for every season.", "price": 2499,
        "stock": 16, "image": "https://images.unsplash.com/photo-1512436991641-6745cdb1723f?q=80&w=800&auto=format&fit=crop", "sizes": "M,L,XL"
    },
    {
        "sku": "SH-DR-005", "name": "Floral Summer Dress", "category": "Dresses",
        "description": "Lightweight floral dress for festive and casual outings.", "price": 1799,
        "stock": 27, "image": "https://images.unsplash.com/photo-1496747611176-843222e1e57c?q=80&w=800&auto=format&fit=crop", "sizes": "S,M,L"
    },
    {
        "sku": "SH-SH-006", "name": "White Sneakers", "category": "Footwear",
        "description": "Minimal everyday sneakers with cushioned sole.", "price": 2299,
        "stock": 14, "image": "https://images.unsplash.com/photo-1542291026-7eec264c27ff?q=80&w=800&auto=format&fit=crop", "sizes": "7,8,9,10"
    },
    {
        "sku": "SH-SR-007", "name": "Formal Checked Shirt", "category": "Shirts",
        "description": "Wrinkle-resistant checked shirt for office wear.", "price": 1499,
        "stock": 26, "image": "https://images.unsplash.com/photo-1603252109303-2751441dd157?q=80&w=800&auto=format&fit=crop", "sizes": "M,L,XL"
    },
    {
        "sku": "SH-KR-008", "name": "Ethnic Kurta Set", "category": "Ethnic",
        "description": "Elegant kurta set for festive celebrations.", "price": 2599,
        "stock": 12, "image": "https://images.unsplash.com/photo-1610030469983-98e550d6193c?q=80&w=800&auto=format&fit=crop", "sizes": "S,M,L,XL"
    }
]

CATALOG_BLUEPRINTS = {
    "Fashion": {
        "code": "FAS",
        "prefixes": ["Astra", "Luxe", "Everyday", "Urban", "Studio", "Nova", "Coastal", "Aura", "Metro", "Mira"],
        "items": ["Cotton Short Top", "High Rise Jeans", "Satin Midi Dress", "Linen Co-ord Set", "Wide Leg Trousers", "Soft Knit Cardigan"],
        "sizes": "XS,S,M,L,XL",
        "base_price": 799,
        "descriptors": ["breathable fabric", "easy all-day fit", "clean premium stitching", "soft handfeel", "versatile styling"],
        "images": [
            "https://images.unsplash.com/photo-1496747611176-843222e1e57c?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1515886657613-9f3515b0c78f?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1529139574466-a303027c1d8b?q=80&w=800&auto=format&fit=crop",
        ],
    },
    "Electronics": {
        "code": "ELC",
        "prefixes": ["Volt", "Nexa", "Pulse", "Orbit", "Byte", "Aero", "Core", "Flux", "Sonic", "Prime"],
        "items": ["Wireless Mouse", "Bluetooth Earbuds", "Compact Keyboard", "Smart LED Lamp", "Fast Charging Cable", "Portable Power Bank"],
        "sizes": "Standard",
        "base_price": 499,
        "descriptors": ["stable connectivity", "compact everyday design", "long battery backup", "fast setup", "reliable daily performance"],
        "images": [
            "https://images.unsplash.com/photo-1516321318423-f06f85e504b3?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1505740420928-5e560c06d30e?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1587829741301-dc798b83add3?q=80&w=800&auto=format&fit=crop",
        ],
    },
    "Home & Living": {
        "code": "HOM",
        "prefixes": ["Haven", "Nest", "Casa", "Willow", "Dwell", "Luma", "Olive", "Harbor", "Terra", "Cove"],
        "items": ["Cotton Bedsheet Set", "Ceramic Dinner Set", "Bamboo Storage Basket", "Scented Candle Trio", "Memory Foam Pillow", "Wall Shelf Unit"],
        "sizes": "Standard,Queen,King",
        "base_price": 699,
        "descriptors": ["warm home finish", "easy-care materials", "modern minimal look", "durable everyday build", "space-saving design"],
        "images": [
            "https://images.unsplash.com/photo-1513161455079-7dc1de15ef3e?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1484101403633-562f891dc89a?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1524758631624-e2822e304c36?q=80&w=800&auto=format&fit=crop",
        ],
    },
    "Skin Care": {
        "code": "SKN",
        "prefixes": ["Glow", "Pure", "Dew", "Calm", "Aqua", "Bloom", "Derma", "Fresh", "Silk", "Radiant"],
        "items": ["Vitamin C Serum", "Hydrating Face Wash", "SPF 50 Sunscreen", "Niacinamide Moisturizer", "Clay Face Mask", "Rosewater Toner"],
        "sizes": "50 ml,100 ml,150 ml",
        "base_price": 349,
        "descriptors": ["lightweight texture", "daily routine friendly", "dermatology-inspired care", "non-sticky finish", "gentle balanced formula"],
        "images": [
            "https://images.unsplash.com/photo-1598440947619-2c35fc9aa908?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1570172619644-dfd03ed5d881?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1556228720-195a672e8a03?q=80&w=800&auto=format&fit=crop",
        ],
    },
    "Footwear": {
        "code": "FTW",
        "prefixes": ["Stride", "Cloud", "Urban", "Apex", "Metro", "Flex", "Trail", "Nova", "Swift", "Cushion"],
        "items": ["White Court Sneakers", "Running Trainers", "Comfort Slip Ons", "Leather Sandals", "Block Heel Pumps", "Trekking Shoes"],
        "sizes": "5,6,7,8,9,10,11",
        "base_price": 999,
        "descriptors": ["cushioned sole", "steady grip", "lightweight comfort", "daily wear durability", "clean versatile profile"],
        "images": [
            "https://images.unsplash.com/photo-1542291026-7eec264c27ff?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1549298916-b41d501d3772?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1560769629-975ec94e6a86?q=80&w=800&auto=format&fit=crop",
        ],
    },
    "Watches": {
        "code": "WAT",
        "prefixes": ["Chrono", "Vanta", "Classic", "Orbit", "Civic", "Aero", "Regal", "Terra", "Nova", "Slate"],
        "items": ["Minimal Analog Watch", "Fitness Smartwatch", "Chronograph Watch", "Leather Strap Watch", "Mesh Strap Watch", "Kids Digital Watch"],
        "sizes": "38 mm,40 mm,42 mm,44 mm",
        "base_price": 1299,
        "descriptors": ["clean dial design", "comfortable strap", "reliable movement", "daily water resistance", "easy pairing features"],
        "images": [
            "https://images.unsplash.com/photo-1523275335684-37898b6baf30?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1434056886845-dac89ffe9b56?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1524592094714-0f0654e20314?q=80&w=800&auto=format&fit=crop",
        ],
    },
    "Accessories": {
        "code": "ACC",
        "prefixes": ["Vera", "Loop", "Mosaic", "Aster", "Craft", "Moda", "Cedar", "Halo", "Olive", "Rove"],
        "items": ["Vegan Leather Tote", "Slim Wallet", "Statement Earrings", "Braided Belt", "Sunglasses Case", "Travel Backpack"],
        "sizes": "Standard",
        "base_price": 399,
        "descriptors": ["polished everyday detail", "compact utility", "premium finish", "lightweight build", "easy matching style"],
        "images": [
            "https://images.unsplash.com/photo-1515562141207-7a88fb7ce338?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1542291026-7eec264c27ff?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1590874103328-eac38a683ce7?q=80&w=800&auto=format&fit=crop",
        ],
    },
    "Grocery": {
        "code": "GRC",
        "prefixes": ["Harvest", "Daily", "Farm", "Nature", "Pantry", "Fresh", "Golden", "Pure", "Urban", "Nutri"],
        "items": ["Organic Basmati Rice", "Cold Pressed Oil", "Breakfast Oats", "Roasted Nut Mix", "Masala Tea Pack", "Whole Wheat Pasta"],
        "sizes": "250 g,500 g,1 kg,2 kg",
        "base_price": 149,
        "descriptors": ["fresh batch packing", "family kitchen staple", "quality sourced ingredients", "rich natural taste", "easy pantry storage"],
        "images": [
            "https://images.unsplash.com/photo-1542838132-92c53300491e?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1543168256-418811576931?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1506617420156-8e4536971650?q=80&w=800&auto=format&fit=crop",
        ],
    },
    "Sports": {
        "code": "SPT",
        "prefixes": ["Enduro", "Active", "Kinetic", "Sprint", "Core", "Flex", "Arena", "Pulse", "Motion", "Trail"],
        "items": ["Training T-Shirt", "Yoga Mat", "Resistance Band Set", "Running Shorts", "Hydration Bottle", "Gym Duffel Bag"],
        "sizes": "S,M,L,XL,Standard",
        "base_price": 299,
        "descriptors": ["training-ready comfort", "sweat-friendly finish", "durable workout build", "portable design", "high-movement support"],
        "images": [
            "https://images.unsplash.com/photo-1517649763962-0c623066013b?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1517836357463-d25dfeac3438?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1517963879433-6ad2b056d712?q=80&w=800&auto=format&fit=crop",
        ],
    },
    "Kids Wear": {
        "code": "KID",
        "prefixes": ["Tiny", "Play", "Sprout", "Happy", "Mini", "Jolly", "Sunny", "Milo", "Poppy", "Little"],
        "items": ["Cotton Romper", "Printed T-Shirt Set", "Denim Dungaree", "Party Frock", "Hooded Sweatshirt", "School Shorts Pack"],
        "sizes": "2-3Y,4-5Y,6-7Y,8-9Y,10-11Y",
        "base_price": 399,
        "descriptors": ["soft kid-safe fabric", "play-friendly fit", "easy wash care", "bright everyday styling", "comfortable stitching"],
        "images": [
            "https://images.unsplash.com/photo-1503919545889-aef636e10ad4?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1519238263530-99bdd11df2ea?q=80&w=800&auto=format&fit=crop",
            "https://images.unsplash.com/photo-1514090458221-65bb69cf63e6?q=80&w=800&auto=format&fit=crop",
        ],
    },
}


SEED_SKU_PREFIXES = ("SH-", "SR-")
OUT_OF_STOCK_SKUS = ("SR-ELC-002", "SR-SKN-004")
LOW_STOCK_SKUS = {
    "SR-FTW-006": 4,
    "SR-GRC-010": 6,
}
LEGACY_ADMIN_EMAIL = "admin@" + "stylehub.com"


def _stable_hash(value: str) -> int:
    digest = hashlib.sha256(str(value or "product").encode("utf-8")).hexdigest()
    return int(digest[:12], 16)


def _catalog_image_keywords(name: str, category: str) -> str:
    text = f"{name} {category}".lower()
    checks = [
        (("iphone", "smartphone", "mobile", "phone"), "iphone,smartphone,product"),
        (("laptop", "macbook", "notebook"), "laptop,computer,product"),
        (("mouse",), "wireless mouse,computer,product"),
        (("earbuds", "headphones", "speaker"), "headphones,audio,product"),
        (("watch",), "watch,accessory,product"),
        (("shoe", "sneaker", "trainer", "footwear"), "shoes,sneakers,product"),
        (("lipstick", "cosmetic", "makeup"), "cosmetics,makeup,product"),
        (("serum", "sunscreen", "cleanser", "moisturizer", "toner", "skin"), "skincare,cosmetics,product"),
        (("jeans", "denim"), "jeans,fashion,product"),
        (("dress", "frock"), "dress,fashion,product"),
        (("shirt", "t-shirt", "top", "hoodie", "jacket", "kurta", "trousers", "cardigan", "co-ord"), "fashion clothing,apparel,product"),
        (("bag", "wallet", "belt", "earrings", "sunglasses", "accessories"), "fashion accessories,product"),
        (("rice", "oil", "oats", "nut", "tea", "pasta", "grocery"), "grocery,packaged food,product"),
        (("bedsheet", "dinner", "basket", "candle", "pillow", "shelf", "home"), "home decor,interior,product"),
        (("yoga", "fitness", "training", "running", "sports", "gym"), "sports gear,fitness,product"),
        (("kids", "romper", "dungaree", "school"), "kids clothing,children fashion,product"),
    ]
    for tokens, keywords in checks:
        if any(token in text for token in tokens):
            return keywords
    if "electronics" in text:
        return "electronics gadget,product"
    if "fashion" in text:
        return "fashion clothing,product"
    return f"{category or 'retail'} product ecommerce"


def _catalog_product_image_url(name: str, category: str, sku: str) -> str:
    keywords = quote(_catalog_image_keywords(name, category), safe=",")
    lock = 1000 + (_stable_hash(f"{sku}-{name}-{category}") % 899000)
    return f"https://loremflickr.com/900/1100/{keywords}?lock={lock}"


def build_generated_catalog_products():
    products = []
    category_offset = 0
    for category, blueprint in CATALOG_BLUEPRINTS.items():
        for index in range(60):
            prefix = blueprint["prefixes"][index % len(blueprint["prefixes"])]
            item = blueprint["items"][(index // len(blueprint["prefixes"])) % len(blueprint["items"])]
            descriptor = blueprint["descriptors"][index % len(blueprint["descriptors"])]
            price = blueprint["base_price"] + ((index * 137 + category_offset * 91) % 2200)
            stock = 18 + ((index * 7 + category_offset * 11) % 82)
            sku = f"SR-{blueprint['code']}-{index + 1:03d}"
            name = f"{prefix} {item}"
            image = _catalog_product_image_url(name, category, sku)
            products.append({
                "sku": sku,
                "name": name,
                "category": category,
                "description": f"{name} with {descriptor}, curated for a modern Smart Retail AI storefront.",
                "price": float(price),
                "stock": stock,
                "image": image,
                "sizes": blueprint["sizes"],
                "created_at": datetime.utcnow() - timedelta(days=(index % 18), hours=category_offset),
            })
        category_offset += 1
    return products


GENERATED_CATALOG_PRODUCTS = build_generated_catalog_products()


def _load_catalog_image_overrides() -> dict[str, str]:
    mapping_path = Path(__file__).resolve().parents[2] / "data" / "product_image_mapping_120.csv"
    if not mapping_path.exists():
        return {}
    with mapping_path.open(newline="", encoding="utf-8") as file:
        return {
            row["sku"]: row["image_path"]
            for row in csv.DictReader(file)
            if row.get("sku") and row.get("image_path")
        }


def apply_catalog_display_updates(db: Session):
    image_overrides = _load_catalog_image_overrides()
    products = db.query(Product).all()
    for product in products:
        if not product.sku or not product.sku.startswith(SEED_SKU_PREFIXES):
            continue
        if product.image_blob_name:
            continue
        if (product.image or "").startswith("/uploads/") or (product.image_url or "").startswith("/uploads/"):
            continue
        image_override = image_overrides.get(product.sku)
        if image_override:
            product.image = image_override
            product.image_url = image_override
            product.image_uploaded_at = None
            continue
        image_url = _catalog_product_image_url(product.name, product.category, product.sku)
        product.image = image_url
        product.image_url = image_url

    out_of_stock_count = db.query(Product).filter(Product.stock == 0).count()
    if out_of_stock_count < len(OUT_OF_STOCK_SKUS):
        for sku in OUT_OF_STOCK_SKUS:
            product = db.query(Product).filter(Product.sku == sku).first()
            if product and product.stock != 0:
                product.stock = 0
                out_of_stock_count += 1
            if out_of_stock_count >= len(OUT_OF_STOCK_SKUS):
                break

    low_stock_count = db.query(Product).filter(Product.stock > 0, Product.stock < 10).count()
    if low_stock_count < len(LOW_STOCK_SKUS):
        for sku, stock in LOW_STOCK_SKUS.items():
            product = db.query(Product).filter(Product.sku == sku).first()
            if product and not (0 < product.stock < 10):
                product.stock = stock
                low_stock_count += 1
            if low_stock_count >= len(LOW_STOCK_SKUS):
                break


SAMPLE_USERS = [
    {"name": "Anika Rao", "email": "anika.rao@example.com", "phone": "9876543210", "is_admin": False},
    {"name": "Kabir Mehta", "email": "kabir.mehta@example.com", "phone": "8765432109", "is_admin": False},
    {"name": "Nisha Iyer", "email": "nisha.iyer@example.com", "phone": "7654321098", "is_admin": False},
    {"name": "Rohan Kapoor", "email": "rohan.kapoor@example.com", "phone": "6543210987", "is_admin": False},
    {"name": "Meera Thomas", "email": "meera.thomas@example.com", "phone": "5432109876", "is_admin": False},
    {"name": "Ishaan Verma", "email": "ishaan.verma@example.com", "phone": "4321098765", "is_admin": False},
]

ROLES = [
    {"name": "admin", "permissions": '["users.manage", "orders.manage", "products.manage", "analytics.view"]'},
    {"name": "customer", "permissions": '["orders.create", "profile.edit", "cart.manage"]'},
    {"name": "manager", "permissions": '["orders.manage", "products.view", "analytics.view"]'},
]


def seed_data(db: Session):
    # Create admin user
    admin = db.query(User).filter(User.email == settings.admin_email).first()
    legacy_admins = db.query(User).filter(User.email == LEGACY_ADMIN_EMAIL, User.is_admin == True).all()
    if not admin and legacy_admins:
        legacy_admins[0].email = settings.admin_email
        admin = legacy_admins[0]
        legacy_admins = legacy_admins[1:]
    for legacy_admin in legacy_admins:
        legacy_admin.email = f"legacy-admin-{legacy_admin.id}@shopnova.local"
        legacy_admin.is_admin = False
    if not admin:
        admin = User(
            name="Admin",
            email=settings.admin_email,
            phone="9999999999",
            password_hash=hash_password(settings.admin_password),
            is_admin=True,
        )
        db.add(admin)
        db.flush()

    # Create sample users
    users = []
    for user_data in SAMPLE_USERS:
        existing = db.query(User).filter(User.email == user_data["email"]).first()
        if not existing:
            user = User(
                name=user_data["name"],
                email=user_data["email"],
                phone=user_data["phone"],
                password_hash=hash_password("password123"),
                is_admin=user_data["is_admin"],
                created_at=datetime.utcnow() - timedelta(days=30)
            )
            db.add(user)
            users.append(user)
    db.flush()
    users = db.query(User).filter(User.is_admin == False).all()

    # Create roles
    roles = {}
    for role_data in ROLES:
        existing = db.query(Role).filter(Role.name == role_data["name"]).first()
        if not existing:
            role = Role(name=role_data["name"], permissions=role_data["permissions"])
            db.add(role)
            db.flush()
            roles[role.name] = role

    # Assign roles to users
    if roles:
        for user in users[:3]:
            existing = db.query(UserRole).filter(
                UserRole.user_id == user.id,
                UserRole.role_id == roles.get("customer", db.query(Role).filter(Role.name == "customer").first()).id
            ).first()
            if not existing and roles.get("customer"):
                db.add(UserRole(user_id=user.id, role_id=roles["customer"].id))

    # Create or extend products without changing existing rows.
    for product in PRODUCTS + GENERATED_CATALOG_PRODUCTS:
        existing = db.query(Product).filter(Product.sku == product["sku"]).first()
        if not existing:
            db.add(Product(**product))
    db.flush()
    apply_catalog_display_updates(db)
    db.flush()

    products = db.query(Product).all()

    # Create sample orders
    if db.query(Order).count() == 0 and users and products:
        order_statuses = ["Delivered", "Shipped", "Processing", "Packed", "Out for Delivery", "Cancelled"]
        cities = [
            ("Bengaluru", "Karnataka", "560001"),
            ("Mumbai", "Maharashtra", "400001"),
            ("Chennai", "Tamil Nadu", "600001"),
            ("Delhi", "Delhi", "110001"),
            ("Kochi", "Kerala", "682001"),
            ("Hyderabad", "Telangana", "500001"),
        ]
        for i, user in enumerate(users):
            for j in range(2, 5):
                product = products[(i + j) % len(products)]
                city, state, pincode = cities[i % len(cities)]
                order = Order(
                    user_id=user.id,
                    order_number=f"SRX-{uuid4().hex[:8].upper()}",
                    customer_name=user.name,
                    phone=user.phone,
                    address=f"Apartment {j}0{(i + 2)}, Market Road",
                    city=city,
                    state=state,
                    pincode=pincode,
                    status=order_statuses[j % len(order_statuses)],
                    tracking_id=f"TRK-{uuid4().hex[:10].upper()}",
                    total_amount=product.price * j,
                    payment_method="Online Payment" if (i + j) % 2 == 0 else "Cash on Delivery",
                    payment_status="Paid" if (i + j) % 2 == 0 else "Pending",
                    created_at=datetime.utcnow() - timedelta(days=(i * 4) + j)
                )
                db.add(order)
                db.flush()
                db.add(
                    OrderItem(
                        order_id=order.id,
                        product_id=product.id,
                        product_name=product.name,
                        size=(product.sizes.split(",")[0] if product.sizes else "M"),
                        quantity=j,
                        unit_price=product.price,
                    )
                )
        db.flush()

    # Ensure the demand forecasting module has a realistic 180-day history.
    forecast_seed_service.ensure_history(db)

    # Create user activity logs
    if db.query(UserActivity).count() == 0 and users:
        activity_types = ["login", "view_product", "add_to_cart", "place_order", "profile_update"]
        for user in users:
            for i in range(5, 15):
                activity = UserActivity(
                    user_id=user.id,
                    activity_type=activity_types[i % len(activity_types)],
                    activity_details=f'{{"action": "{activity_types[i % len(activity_types)]}"}}',
                    page_url="/",
                    ip_address="127.0.0.1",
                    created_at=datetime.utcnow() - timedelta(days=i, hours=i)
                )
                db.add(activity)
        db.flush()

    # Create audit logs
    if db.query(AuditLog).count() == 0:
        audit_actions = [
            ("user_created", "user", "1"),
            ("product_updated", "product", "SH-TS-001"),
            ("order_status_changed", "order", "1"),
            ("login_success", "user", "1"),
            ("password_changed", "user", "1"),
        ]
        for i, (action, entity_type, entity_id) in enumerate(audit_actions * 3):
            audit = AuditLog(
                user_id=1 if admin else None,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                new_values=f'{{"status": "completed", "timestamp": "{datetime.utcnow().isoformat()}"}}',
                ip_address="127.0.0.1",
                created_at=datetime.utcnow() - timedelta(days=i * 2)
            )
            db.add(audit)

    db.commit()
