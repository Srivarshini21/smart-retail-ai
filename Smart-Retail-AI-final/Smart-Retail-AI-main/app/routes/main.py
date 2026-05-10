from __future__ import annotations

import logging
import json
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode, urlparse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from fastapi import APIRouter, Body, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from sqlalchemy import func
from sqlalchemy.orm import Session, selectinload

from app.auth import (
    create_access_token,
    create_password_reset_token,
    create_refresh_token,
    create_user_session,
    get_current_user,
    get_user_analytics,
    get_user_sessions,
    hash_password,
    log_user_activity,
    mark_password_reset_token_used,
    revoke_all_sessions,
    revoke_refresh_token,
    revoke_session,
    verify_password,
    verify_password_reset_token,
    verify_refresh_token,
)
from app.config import settings
from app.database import get_db
from app.models import CartItem, Order, OrderItem, Product, User, WishlistItem, Session as UserSession
from app.services.agent_flow import agent_graph
from app.services.mongo_service import mongo_service
from app.services.rag_service import KB_DIR, rag_service
from app.services.product_search_service import product_search_service
from app.services.customer_support_agent import customer_support_agent
from app.services.document_search_service import user_document_search_service
from app.services.order_insights_service import order_insights_service
from app.services.customer_segmentation_service import customer_segmentation_service
from app.services.behavior_analysis_service import behavior_analysis_service
from app.services.personalization_service import personalization_service
from app.services.user_alerts_service import user_alerts_service
from app.services.admin_analytics_service import admin_analytics_service
from app.services.demand_forecasting_service import demand_forecasting_service
from app.services.order_forecast_service import order_forecast_service
from app.services.forecast_seed_service import forecast_seed_service
from app.services.prophet_forecasting_service import prophet_forecasting_service
from app.services.admin_dashboard_service import admin_dashboard_service
from app.services.anomaly_detection_service import anomaly_detection_service
from app.services.ai_multi_agent_service import ai_multi_agent_center
from app.services.llm_service import llm_service
from app.services.retail_ai_agents_service import (
    AgentInputError,
    admin_retail_ai_agent,
    customer_shopping_ai_agent,
)
from app.services.user_management_service import user_management_service
from app.services.review_service import ReviewServiceError, review_service
from app.services.azure_blob_storage_service import ALLOWED_EXTENSIONS, AzureBlobStorageError
from app.services.product_image_service import DEFAULT_PRODUCT_IMAGE, product_image_service
from app.routes.export import router as export_router
from app.email_service import send_password_reset_email
from app.utils import create_payment_reference, create_session_token, generate_order_number, generate_tracking_id

# Initialize logger
logger = logging.getLogger(__name__)

router = APIRouter()

# Create custom Jinja2 environment without caching to avoid "unhashable type: dict" error
env = Environment(
    loader=FileSystemLoader("app/templates"),
    autoescape=select_autoescape(['html', 'xml']),
    auto_reload=False,
    cache_size=0  # Disable caching
)

class CustomJinja2Templates:
    def __init__(self, env):
        self.env = env
    
    def TemplateResponse(self, name, context):
        from fastapi.responses import HTMLResponse
        template = self.env.get_template(name)
        return HTMLResponse(template.render(context))

templates = CustomJinja2Templates(env)

BASE_DIR = Path(__file__).resolve().parents[2]
UPLOAD_DIR = BASE_DIR / "app" / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

ORDER_TIMELINE = ["Confirmed", "Packed", "Shipped", "Out for Delivery", "Delivered", "Returned"]
PRODUCTS_PER_PAGE = 6

STORE_CATEGORIES = [
    {
        "name": "Fashion",
        "slug": "fashion",
        "image": "https://images.unsplash.com/photo-1496747611176-843222e1e57c?q=80&w=900&auto=format&fit=crop",
        "hint": "Tops, jeans, dresses and co-ords",
    },
    {
        "name": "Electronics",
        "slug": "electronics",
        "image": "https://images.unsplash.com/photo-1516321318423-f06f85e504b3?q=80&w=900&auto=format&fit=crop",
        "hint": "Audio, accessories and smart devices",
    },
    {
        "name": "Home & Living",
        "slug": "home-living",
        "image": "https://images.unsplash.com/photo-1513161455079-7dc1de15ef3e?q=80&w=900&auto=format&fit=crop",
        "hint": "Decor, bedding and kitchen essentials",
    },
    {
        "name": "Skin Care",
        "slug": "skin-care",
        "image": "https://images.unsplash.com/photo-1598440947619-2c35fc9aa908?q=80&w=900&auto=format&fit=crop",
        "hint": "Serums, sunscreen and daily care",
    },
    {
        "name": "Footwear",
        "slug": "footwear",
        "image": "https://images.unsplash.com/photo-1542291026-7eec264c27ff?q=80&w=900&auto=format&fit=crop",
        "hint": "Sneakers, flats and training shoes",
    },
    {
        "name": "Watches",
        "slug": "watches",
        "image": "https://images.unsplash.com/photo-1523275335684-37898b6baf30?q=80&w=900&auto=format&fit=crop",
        "hint": "Analog, smart and everyday watches",
    },
    {
        "name": "Accessories",
        "slug": "accessories",
        "image": "https://images.unsplash.com/photo-1515562141207-7a88fb7ce338?q=80&w=900&auto=format&fit=crop",
        "hint": "Bags, wallets, belts and jewellery",
    },
    {
        "name": "Grocery",
        "slug": "grocery",
        "image": "https://images.unsplash.com/photo-1542838132-92c53300491e?q=80&w=900&auto=format&fit=crop",
        "hint": "Pantry, snacks and kitchen staples",
    },
    {
        "name": "Sports",
        "slug": "sports",
        "image": "https://images.unsplash.com/photo-1517649763962-0c623066013b?q=80&w=900&auto=format&fit=crop",
        "hint": "Training gear and active essentials",
    },
    {
        "name": "Kids Wear",
        "slug": "kids-wear",
        "image": "https://images.unsplash.com/photo-1503919545889-aef636e10ad4?q=80&w=900&auto=format&fit=crop",
        "hint": "Playwear, partywear and basics",
    },
]

HOMEPAGE_TRENDING_PRODUCT_NAMES = [
    "Dew Clay Face Mask",
    "Aura Linen Co-ord Set",
    "Harbor Scented Candle Trio",
    "Silk Hydrating Face Wash",
]

CATEGORY_NAME_BY_SLUG = {category["slug"]: category["name"] for category in STORE_CATEGORIES}
CATEGORY_SLUG_BY_NAME = {category["name"].lower(): category["slug"] for category in STORE_CATEGORIES}
env.globals["store_categories"] = STORE_CATEGORIES


def _normalize_category(value: str | None) -> str:
    if not value:
        return ""
    cleaned = value.strip()
    return CATEGORY_NAME_BY_SLUG.get(cleaned.lower(), cleaned)


def _category_slug(category_name: str) -> str:
    return CATEGORY_SLUG_BY_NAME.get((category_name or "").lower(), (category_name or "").lower().replace(" ", "-").replace("&", "").replace("--", "-"))


def _product_rating(product: Product) -> float:
    return round(4.2 + ((product.id or 1) % 8) / 10, 1)


def _review_count(product: Product) -> int:
    return 38 + ((product.id or 1) * 17) % 520


def _delivery_info(product: Product) -> str:
    days = 1 + ((product.id or 1) % 4)
    if days == 1:
        return "Fast delivery by tomorrow"
    return f"Fast delivery in {days} days"


def _product_image_url(product: Product) -> str:
    if product.image and product.image.startswith("/uploads/"):
        return product.image
    if product.image_url and product.image_url.startswith("/uploads/"):
        return product.image_url
    return product.image_url or product.image or DEFAULT_PRODUCT_IMAGE


def _normalize_external_product_image_url(image_url: str | None) -> str | None:
    normalized_url = (image_url or "").strip()
    if not normalized_url:
        return None
    if any(char.isspace() for char in normalized_url):
        raise HTTPException(status_code=400, detail="Image URL cannot contain spaces.")

    parsed_url = urlparse(normalized_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise HTTPException(status_code=400, detail="Enter a valid HTTP or HTTPS image URL.")

    extension = parsed_url.path.rsplit(".", 1)[-1].lower() if "." in parsed_url.path else ""
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Image URL must end with .jpg, .jpeg, .png, or .webp.")

    return normalized_url


def _product_payload(product: Product) -> dict:
    sizes = product.sizes or "Standard"
    return {
        "id": product.id,
        "sku": product.sku,
        "name": product.name,
        "category": product.category,
        "category_slug": _category_slug(product.category),
        "description": product.description,
        "price": product.price,
        "stock": product.stock,
        "image": _product_image_url(product),
        "image_url": product.image_url,
        "image_blob_name": product.image_blob_name,
        "image_uploaded_at": product.image_uploaded_at.isoformat() if product.image_uploaded_at else None,
        "sizes": sizes,
        "size_options": [size.strip() for size in sizes.split(",") if size.strip()],
        "created_at": product.created_at.isoformat() if product.created_at else None,
        "rating": _product_rating(product),
        "review_count": _review_count(product),
        "delivery_info": _delivery_info(product),
        "fast_delivery": (product.id or 1) % 3 != 0,
    }


def _product_payloads(products) -> list[dict]:
    return [_product_payload(product) for product in products]


def _pagination_window(current_page: int, total_pages: int, radius: int = 2) -> list[int]:
    start = max(1, current_page - radius)
    end = min(total_pages, current_page + radius)
    return list(range(start, end + 1))


def _admin_product_payload(product: Product) -> dict:
    return {
        "id": product.id,
        "sku": product.sku,
        "name": product.name,
        "category": product.category,
        "description": product.description,
        "price": product.price,
        "stock": product.stock,
        "image": _product_image_url(product),
        "image_url": product.image_url,
        "image_blob_name": product.image_blob_name,
        "image_uploaded_at": product.image_uploaded_at.isoformat() if product.image_uploaded_at else None,
        "sizes": product.sizes,
        "created_at": product.created_at.isoformat() if product.created_at else None,
    }


def _searchable_text(product: Product) -> str:
    return f"{product.name} {product.category} {product.description} {product.sizes}".lower()


def _query_products(db: Session, search_query: str = "", category: str = "", limit: int | None = None) -> list[Product]:
    normalized_category = _normalize_category(category).lower()
    tokens = [token for token in (search_query or "").lower().replace("-", " ").split() if token]
    products = db.query(Product).filter(Product.stock > 0).all()
    scored = []

    for product in products:
        if normalized_category and product.category.lower() != normalized_category:
            continue

        haystack = _searchable_text(product)
        if not tokens:
            score = (product.created_at.timestamp() if product.created_at else 0) / 1000000000
        else:
            score = 0
            for token in tokens:
                if token in product.name.lower():
                    score += 5
                if token in product.category.lower():
                    score += 3
                if token in product.description.lower():
                    score += 2
                if token in haystack:
                    score += 1
            if score == 0:
                continue

        scored.append((score, product))

    scored.sort(key=lambda item: (-item[0], -_product_rating(item[1]), item[1].price, item[1].name))
    results = [product for _, product in scored]
    return results[:limit] if limit else results


def search_visual_matches(db: Session, query: str):
    q = query.lower().replace("-", " ").replace("_", " ")
    tokens = [token for token in q.split() if token]
    products = db.query(Product).all()
    scored = []

    for product in products:
        hay = f"{product.name} {product.category} {product.description}".lower()
        score = sum(2 for t in tokens if t in hay)
        if score:
            scored.append((score, product))

    scored.sort(key=lambda x: (-x[0], x[1].price))
    return [product for _, product in scored[:6]]


def get_recommended_products(db: Session, limit: int = 4):
    return db.query(Product).order_by(Product.stock.desc(), Product.created_at.desc()).limit(limit).all()


def _timeline_payload(status: str):
    normalized = status if status in ORDER_TIMELINE else "Confirmed"
    active_index = ORDER_TIMELINE.index(normalized)
    return [
        {
            "label": step,
            "done": idx <= active_index,
            "active": idx == active_index,
        }
        for idx, step in enumerate(ORDER_TIMELINE)
    ]


def _cart_items(db: Session, user_id: int):
    return (
        db.query(CartItem, Product)
        .join(Product, CartItem.product_id == Product.id)
        .filter(CartItem.user_id == user_id)
        .all()
    )


def _create_order_from_cart(
    db: Session,
    user: User,
    items: list[tuple[CartItem, Product]],
    customer_name: str,
    phone: str,
    address: str,
    city: str,
    state: str,
    pincode: str,
    payment_method: str,
):
    if not items:
        raise HTTPException(status_code=400, detail="Your cart is empty")

    for cart_item, product in items:
        if product.stock < cart_item.quantity:
            raise HTTPException(status_code=400, detail=f"Insufficient stock for {product.name}")

    payment_method = payment_method if payment_method in {"COD", "Online"} else "COD"
    payment_status = "Paid" if payment_method == "Online" else "Pending"
    payment_reference = create_payment_reference() if payment_method == "Online" else None
    total_amount = sum(cart_item.quantity * product.price for cart_item, product in items)

    order = Order(
        order_number=generate_order_number(),
        user_id=user.id,
        customer_name=customer_name,
        phone=phone,
        address=address,
        city=city,
        state=state,
        pincode=pincode,
        status="Confirmed",
        tracking_id=generate_tracking_id(),
        total_amount=total_amount,
        payment_method=payment_method,
        payment_status=payment_status,
        payment_reference=payment_reference,
    )
    db.add(order)
    db.flush()

    for cart_item, product in items:
        db.add(
            OrderItem(
                order_id=order.id,
                product_id=product.id,
                product_name=product.name,
                size="Standard",
                quantity=cart_item.quantity,
                unit_price=product.price,
            )
        )
        product.stock -= cart_item.quantity
        db.delete(cart_item)

    db.commit()
    db.refresh(order)
    return order


@router.get("/", response_class=HTMLResponse)
def home(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    products = db.query(Product).filter(Product.stock > 0).order_by(Product.created_at.desc()).all()
    product_cards = _product_payloads(products)
    trending_lookup = {
        product.name: product
        for product in db.query(Product)
        .filter(Product.name.in_(HOMEPAGE_TRENDING_PRODUCT_NAMES), Product.stock > 0)
        .all()
    }
    trending_products = _product_payloads(
        [
            trending_lookup[name]
            for name in HOMEPAGE_TRENDING_PRODUCT_NAMES
            if name in trending_lookup
        ]
    )
    new_arrivals = product_cards[:12]
    best_sellers = sorted(product_cards, key=lambda product: (product["stock"], product["review_count"]), reverse=True)[:12]
    recommended = _product_payloads(get_recommended_products(db, 8))

    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "products": product_cards[:48],
            "featured_categories": STORE_CATEGORIES,
            "trending_products": trending_products,
            "new_arrivals": new_arrivals,
            "best_sellers": best_sellers,
            "search_query": request.query_params.get("q", ""),
            "recommended": recommended,
            "user": user,
            "current_product_id": None,
        },
    )


@router.get("/products", response_class=HTMLResponse)
def product_listing(request: Request, q: str = "", category: str = "", page: int = 1, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    normalized_category = _normalize_category(category)
    products = _query_products(db, search_query=q, category=normalized_category)
    result_count = len(products)
    total_pages = max(1, (result_count + PRODUCTS_PER_PAGE - 1) // PRODUCTS_PER_PAGE)
    current_page = min(max(page, 1), total_pages)
    start_index = (current_page - 1) * PRODUCTS_PER_PAGE
    end_index = start_index + PRODUCTS_PER_PAGE
    paginated_products = products[start_index:end_index]
    query_params = {}
    selected_category_slug = _category_slug(normalized_category) if normalized_category else ""
    if selected_category_slug:
        query_params["category"] = selected_category_slug
    if q:
        query_params["q"] = q
    query_string = urlencode(query_params)
    pagination_base_url = "/products?" + (query_string + "&" if query_string else "")

    return templates.TemplateResponse(
        "products.html",
        {
            "request": request,
            "user": user,
            "products": _product_payloads(paginated_products),
            "featured_categories": STORE_CATEGORIES,
            "search_query": q,
            "selected_category": normalized_category,
            "selected_category_slug": selected_category_slug,
            "result_count": result_count,
            "page_start": start_index + 1 if result_count else 0,
            "page_end": min(end_index, result_count),
            "pagination": {
                "current_page": current_page,
                "total_pages": total_pages,
                "has_previous": current_page > 1,
                "has_next": current_page < total_pages,
                "previous_page": current_page - 1,
                "next_page": current_page + 1,
                "page_numbers": _pagination_window(current_page, total_pages),
                "base_url": pagination_base_url,
                "per_page": PRODUCTS_PER_PAGE,
            },
            "current_product_id": None,
        },
    )


@router.post("/visual-search/upload", response_class=HTMLResponse)
async def visual_search_upload(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db)):
    user = get_current_user(request, db)

    raw_name = (file.filename or "upload").lower()
    safe_name = raw_name.replace(" ", "_")
    save_path = UPLOAD_DIR / safe_name

    content = await file.read()
    save_path.write_bytes(content)

    visual_query = Path(raw_name).stem.replace("_", " ").replace("-", " ")
    products = db.query(Product).order_by(Product.created_at.desc()).all()
    visual_results = search_visual_matches(db, visual_query)
    recommended = get_recommended_products(db, 4)

    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "products": products,
            "visual_query": visual_query,
            "visual_results": visual_results,
            "recommended": recommended,
            "user": user,
            "uploaded_image": f"/app/uploads/{safe_name}",
            "current_product_id": None,
        },
    )


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return templates.TemplateResponse(
        "login.html",
        {
            "request": request,
            "error": None,
            "user": None,
            "current_product_id": None,
        },
    )


@router.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == email).first()

    if not user or not verify_password(password, user.password_hash):
        return templates.TemplateResponse(
            "login.html",
            {
                "request": request,
                "error": "Invalid email or password",
                "user": None,
                "current_product_id": None,
            },
        )

    session_id = create_user_session(user.id, request, db)
    refresh_token = create_refresh_token(user.id, db)
    
    token = create_session_token({"user_id": user.id, "is_admin": user.is_admin, "session_id": session_id})
    redirect_url = "/admin" if user.is_admin else "/"
    response = RedirectResponse(url=redirect_url, status_code=302)
    response.set_cookie("session_token", token, httponly=True)
    response.set_cookie("refresh_token", refresh_token, httponly=True, max_age=604800)
    
    log_user_activity(user.id, "login", db, request=request)
    
    return response


@router.get("/register", response_class=HTMLResponse)
def register_page(request: Request):
    return templates.TemplateResponse(
        "register.html",
        {
            "request": request,
            "error": None,
            "user": None,
            "current_product_id": None,
        },
    )


@router.post("/register")
def register(
    request: Request,
    name: str = Form(...),
    email: str = Form(...),
    phone: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    if db.query(User).filter(User.email == email).first():
        return templates.TemplateResponse(
            "register.html",
            {
                "request": request,
                "error": "Email already exists",
                "user": None,
                "current_product_id": None,
            },
        )

    user = User(
        name=name,
        email=email,
        phone=phone,
        password_hash=hash_password(password),
        is_admin=False,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    session_id = create_user_session(user.id, request, db)
    refresh_token = create_refresh_token(user.id, db)
    
    token = create_session_token({"user_id": user.id, "is_admin": False, "session_id": session_id})
    response = RedirectResponse(url="/", status_code=302)
    response.set_cookie("session_token", token, httponly=True)
    response.set_cookie("refresh_token", refresh_token, httponly=True, max_age=604800)
    
    log_user_activity(user.id, "register", db, request=request)
    
    return response


@router.get("/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user:
        token = request.cookies.get("session_token")
        if token:
            from app.utils import read_session_token
            payload = read_session_token(token)
            if payload:
                session_id = payload.get("session_id")
                if session_id:
                    revoke_session(session_id, db)
        
        refresh_token = request.cookies.get("refresh_token")
        if refresh_token:
            revoke_refresh_token(refresh_token, db)
        
        log_user_activity(user.id, "logout", db, request=request)
    
    response = RedirectResponse(url="/", status_code=302)
    response.delete_cookie("session_token")
    response.delete_cookie("refresh_token")
    return response


@router.post("/api/refresh-token")
def refresh_token(request: Request, db: Session = Depends(get_db)):
    refresh_token = request.cookies.get("refresh_token")
    if not refresh_token:
        raise HTTPException(status_code=401, detail="Refresh token missing")
    
    user_id = verify_refresh_token(refresh_token, db)
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")
    
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    
    session_id = create_user_session(user.id, request, db)
    new_refresh_token = create_refresh_token(user.id, db)
    revoke_refresh_token(refresh_token, db)
    
    new_access_token = create_session_token({"user_id": user.id, "is_admin": user.is_admin, "session_id": session_id})
    
    response = JSONResponse({"access_token": new_access_token, "token_type": "bearer"})
    response.set_cookie("session_token", new_access_token, httponly=True)
    response.set_cookie("refresh_token", new_refresh_token, httponly=True, max_age=604800)
    
    log_user_activity(user.id, "token_refresh", db, request=request)
    
    return response


@router.get("/forgot-password", response_class=HTMLResponse)
def forgot_password_page(request: Request):
    return templates.TemplateResponse(
        "forgot_password.html",
        {
            "request": request,
            "error": None,
            "success": None,
            "user": None,
            "current_product_id": None,
        },
    )


@router.post("/forgot-password")
def forgot_password(request: Request, email: str = Form(...), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == email).first()
    
    if user:
        reset_token = create_password_reset_token(user.id, db)
        email_sent = send_password_reset_email(user.email, reset_token, user.name)
        
        if email_sent:
            return templates.TemplateResponse(
                "forgot_password.html",
                {
                    "request": request,
                    "error": None,
                    "success": "Password reset link has been sent to your email",
                    "user": None,
                    "current_product_id": None,
                },
            )
        else:
            return templates.TemplateResponse(
                "forgot_password.html",
                {
                    "request": request,
                    "error": "Failed to send email. Please try again later.",
                    "success": None,
                    "user": None,
                    "current_product_id": None,
                },
            )
    
    return templates.TemplateResponse(
        "forgot_password.html",
        {
            "request": request,
            "error": "If an account with this email exists, a reset link has been sent.",
            "success": None,
            "user": None,
            "current_product_id": None,
        },
    )


@router.get("/reset-password", response_class=HTMLResponse)
def reset_password_page(request: Request, token: str, db: Session = Depends(get_db)):
    user_id = verify_password_reset_token(token, db)
    
    if not user_id:
        return templates.TemplateResponse(
            "reset_password.html",
            {
                "request": request,
                "error": "Invalid or expired reset token",
                "success": None,
                "token": None,
                "user": None,
                "current_product_id": None,
            },
        )
    
    return templates.TemplateResponse(
        "reset_password.html",
        {
            "request": request,
            "error": None,
            "success": None,
            "token": token,
            "user": None,
            "current_product_id": None,
        },
    )


@router.post("/reset-password")
def reset_password(
    request: Request,
    token: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    db: Session = Depends(get_db),
):
    if new_password != confirm_password:
        return templates.TemplateResponse(
            "reset_password.html",
            {
                "request": request,
                "error": "Passwords do not match",
                "success": None,
                "token": token,
                "user": None,
                "current_product_id": None,
            },
        )
    
    user_id = verify_password_reset_token(token, db)
    if not user_id:
        return templates.TemplateResponse(
            "reset_password.html",
            {
                "request": request,
                "error": "Invalid or expired reset token",
                "success": None,
                "token": None,
                "user": None,
                "current_product_id": None,
            },
        )
    
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        return templates.TemplateResponse(
            "reset_password.html",
            {
                "request": request,
                "error": "User not found",
                "success": None,
                "token": None,
                "user": None,
                "current_product_id": None,
            },
        )
    
    user.password_hash = hash_password(new_password)
    mark_password_reset_token_used(token, db)
    
    revoke_all_sessions(user_id, db)
    
    log_user_activity(user_id, "password_reset", db, request=request)
    
    return templates.TemplateResponse(
        "login.html",
        {
            "request": request,
            "error": None,
            "success": "Password has been reset successfully. Please login with your new password.",
            "user": None,
            "current_product_id": None,
        },
    )


@router.get("/profile", response_class=HTMLResponse)
def profile_page(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    
    sessions = get_user_sessions(user.id, db)
    analytics = get_user_analytics(user.id, db)
    
    return templates.TemplateResponse(
        "profile.html",
        {
            "request": request,
            "user": user,
            "sessions": sessions,
            "analytics": analytics,
            "current_product_id": None,
        },
    )


@router.post("/profile/update")
def profile_update(
    request: Request,
    name: str = Form(...),
    phone: str = Form(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    
    user.name = name
    user.phone = phone
    db.commit()
    
    log_user_activity(user.id, "profile_update", db, activity_details="Updated profile information", request=request)
    
    return RedirectResponse(url="/profile", status_code=302)


@router.post("/profile/change-password")
def change_password(
    request: Request,
    current_password: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    
    if not verify_password(current_password, user.password_hash):
        sessions = get_user_sessions(user.id, db)
        analytics = get_user_analytics(user.id, db)
        return templates.TemplateResponse(
            "profile.html",
            {
                "request": request,
                "user": user,
                "sessions": sessions,
                "analytics": analytics,
                "error": "Current password is incorrect",
                "current_product_id": None,
            },
        )
    
    if new_password != confirm_password:
        sessions = get_user_sessions(user.id, db)
        analytics = get_user_analytics(user.id, db)
        return templates.TemplateResponse(
            "profile.html",
            {
                "request": request,
                "user": user,
                "sessions": sessions,
                "analytics": analytics,
                "error": "New passwords do not match",
                "current_product_id": None,
            },
        )
    
    user.password_hash = hash_password(new_password)
    db.commit()
    
    revoke_all_sessions(user.id, db)
    
    log_user_activity(user.id, "password_change", db, activity_details="Changed password", request=request)
    
    return RedirectResponse(url="/login", status_code=302)


@router.post("/profile/sessions/revoke/{session_id}")
def revoke_user_session(request: Request, session_id: str, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    
    session = db.query(UserSession).filter(
        UserSession.session_id == session_id,
        UserSession.user_id == user.id
    ).first()
    
    if session:
        revoke_session(session_id, db)
        log_user_activity(user.id, "session_revoke", db, activity_details=f"Revoked session {session_id}", request=request)
    
    return RedirectResponse(url="/profile", status_code=302)


@router.post("/profile/sessions/revoke-all")
def revoke_all_user_sessions(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    
    token = request.cookies.get("session_token")
    current_session_id = None
    if token:
        from app.utils import read_session_token
        payload = read_session_token(token)
        if payload:
            current_session_id = payload.get("session_id")
    
    revoked_count = revoke_all_sessions(user.id, db, except_session_id=current_session_id)
    
    log_user_activity(user.id, "sessions_revoke_all", db, activity_details=f"Revoked {revoked_count} sessions", request=request)
    
    return RedirectResponse(url="/profile", status_code=302)


@router.get("/product/{product_id}", response_class=HTMLResponse)
def product_detail(request: Request, product_id: int, db: Session = Depends(get_db)):
    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    user = get_current_user(request, db)
    
    # AI-powered similar products
    similar_products = product_search_service.get_similar_products(product_id, n_results=4, db=db)
    if not similar_products:
        similar_products = db.query(Product).filter(Product.category == product.category, Product.id != product.id).limit(4).all()
    
    # AI-powered frequently bought together
    frequently_bought = product_search_service.get_frequently_bought_together(product_id, db, limit=4)
    
    recommendations = similar_products or db.query(Product).filter(Product.id != product_id).limit(4).all()

    return templates.TemplateResponse(
        "product.html",
        {
            "request": request,
            "product": _product_payload(product),
            "recommendations": _product_payloads(recommendations),
            "similar_products": _product_payloads(similar_products),
            "frequently_bought": _product_payloads(frequently_bought),
            "user": user,
            "current_product_id": product.id,
        },
    )


@router.post("/checkout")
def checkout(
    request: Request,
    product_id: int = Form(...),
    quantity: int = Form(...),
    size: str = Form(...),
    customer_name: str = Form(...),
    phone: str = Form(...),
    address: str = Form(...),
    city: str = Form(...),
    state: str = Form(...),
    pincode: str = Form(...),
    payment_method: str = Form("COD"),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    product = db.query(Product).filter(Product.id == product_id).first()
    if not product or product.stock < quantity:
        raise HTTPException(status_code=400, detail="Product unavailable or insufficient stock")

    payment_method = payment_method if payment_method in {"COD", "Online"} else "COD"
    payment_status = "Paid" if payment_method == "Online" else "Pending"
    payment_reference = create_payment_reference() if payment_method == "Online" else None

    order = Order(
        order_number=generate_order_number(),
        user_id=user.id,
        customer_name=customer_name,
        phone=phone,
        address=address,
        city=city,
        state=state,
        pincode=pincode,
        status="Confirmed",
        tracking_id=generate_tracking_id(),
        total_amount=product.price * quantity,
        payment_method=payment_method,
        payment_status=payment_status,
        payment_reference=payment_reference,
    )
    db.add(order)
    db.flush()

    db.add(
        OrderItem(
            order_id=order.id,
            product_id=product.id,
            product_name=product.name,
            size=size,
            quantity=quantity,
            unit_price=product.price,
        )
    )

    product.stock -= quantity

    existing_cart = db.query(CartItem).filter_by(user_id=user.id, product_id=product.id).first()
    if existing_cart:
        db.delete(existing_cart)

    db.commit()
    return RedirectResponse(url=f"/orders/{order.order_number}", status_code=302)


@router.get("/cart", response_class=HTMLResponse)
def cart_page(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    items = _cart_items(db, user.id)
    total = sum(ci.quantity * p.price for ci, p in items)

    return templates.TemplateResponse(
        "cart.html",
        {
            "request": request,
            "user": user,
            "items": items,
            "total": total,
            "current_product_id": None,
        },
    )


@router.post("/cart/add/{product_id}")
def cart_add(request: Request, product_id: int, quantity: int = Form(1), db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    quantity = max(1, min(quantity, max(product.stock, 1)))
    item = db.query(CartItem).filter_by(user_id=user.id, product_id=product_id).first()
    if item:
        item.quantity += quantity
    else:
        db.add(CartItem(user_id=user.id, product_id=product_id, quantity=quantity))

    db.commit()
    return RedirectResponse(url="/cart", status_code=302)


@router.post("/cart/remove/{product_id}")
def cart_remove(request: Request, product_id: int, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    item = db.query(CartItem).filter_by(user_id=user.id, product_id=product_id).first()
    if item:
        db.delete(item)
        db.commit()

    return RedirectResponse(url="/cart", status_code=302)


@router.post("/cart/checkout")
def cart_checkout(
    request: Request,
    customer_name: str = Form(...),
    phone: str = Form(...),
    address: str = Form(...),
    city: str = Form(...),
    state: str = Form(...),
    pincode: str = Form(...),
    payment_method: str = Form("COD"),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    items = _cart_items(db, user.id)
    order = _create_order_from_cart(
        db=db,
        user=user,
        items=items,
        customer_name=customer_name,
        phone=phone,
        address=address,
        city=city,
        state=state,
        pincode=pincode,
        payment_method=payment_method,
    )
    return RedirectResponse(url=f"/orders/{order.order_number}", status_code=302)


@router.get("/wishlist", response_class=HTMLResponse)
def wishlist_page(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    items = (
        db.query(WishlistItem, Product)
        .join(Product, WishlistItem.product_id == Product.id)
        .filter(WishlistItem.user_id == user.id)
        .all()
    )

    return templates.TemplateResponse(
        "wishlist.html",
        {
            "request": request,
            "user": user,
            "items": items,
            "current_product_id": None,
        },
    )


@router.post("/wishlist/add/{product_id}")
def wishlist_add(request: Request, product_id: int, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    item = db.query(WishlistItem).filter_by(user_id=user.id, product_id=product_id).first()
    if not item:
        db.add(WishlistItem(user_id=user.id, product_id=product_id))
        db.commit()

    return RedirectResponse(url="/wishlist", status_code=302)


@router.post("/wishlist/remove/{product_id}")
def wishlist_remove(request: Request, product_id: int, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    item = db.query(WishlistItem).filter_by(user_id=user.id, product_id=product_id).first()
    if item:
        db.delete(item)
        db.commit()

    return RedirectResponse(url="/wishlist", status_code=302)


@router.post("/orders/{order_number}/cancel")
def cancel_order(
    request: Request,
    order_number: str,
    cancel_reason: str = Form("Cancelled by customer"),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    order = db.query(Order).filter(Order.order_number == order_number, Order.user_id == user.id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    if order.status in {"Delivered", "Cancelled"}:
        return RedirectResponse(url=f"/orders/{order.order_number}", status_code=302)

    order.status = "Cancelled"
    order.cancel_reason = cancel_reason

    if order.payment_method == "Online" and order.payment_status == "Paid":
        order.payment_status = "Refund Initiated"

    for item in order.items:
        product = db.query(Product).filter(Product.id == item.product_id).first()
        if product:
            product.stock += item.quantity

    db.commit()
    return RedirectResponse(url=f"/orders/{order.order_number}", status_code=302)

@router.post("/orders/{order_number}/return")
def return_order(request: Request, order_number: str, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    order = db.query(Order).filter(
        Order.order_number == order_number,
        Order.user_id == user.id
    ).first()

    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    if order.status != "Delivered":
        return RedirectResponse(url=f"/orders/{order.order_number}", status_code=302)

    if order.return_status != "Not Requested":
        return RedirectResponse(url=f"/orders/{order.order_number}", status_code=302)

    order.return_status = "Return Requested"

    if order.payment_method == "Online" and order.payment_status == "Paid":
        order.payment_status = "Refund Initiated"

    db.commit()
    return RedirectResponse(url=f"/orders/{order.order_number}", status_code=302)

@router.get("/orders", response_class=HTMLResponse)
def orders(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    orders = (
        db.query(Order)
        .options(selectinload(Order.items))
        .filter(Order.user_id == user.id)
        .order_by(Order.created_at.desc())
        .all()
    )
    review_lookup = review_service.get_user_review_lookup(db, user.id)

    return templates.TemplateResponse(
        "orders.html",
        {
            "request": request,
            "orders": orders,
            "review_lookup": review_lookup,
            "user": user,
            "current_product_id": None,
        },
    )


@router.post("/api/reviews")
def submit_review_api(request: Request, payload: dict = Body(...), db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"success": False, "error": "Authentication is required."}, status_code=401)

    try:
        review = review_service.submit_review(
            db=db,
            user=user,
            order_id=payload.get("order_id"),
            product_id=payload.get("product_id"),
            rating=payload.get("rating"),
            review_text=payload.get("review_text", ""),
        )
        log_user_activity(
            user.id,
            "review_submitted",
            db,
            activity_details=json.dumps(
                {
                    "review_id": review.review_id,
                    "order_id": review.order_id,
                    "product_id": review.product_id,
                    "sentiment": review.sentiment_label,
                }
            ),
            page_url="/orders",
            request=request,
        )
        return JSONResponse({"success": True, "review": review_service.serialize_review(review)})
    except ReviewServiceError as exc:
        return JSONResponse({"success": False, "error": exc.message}, status_code=exc.status_code)
    except Exception:
        logger.exception("Review API submission failed")
        return JSONResponse({"success": False, "error": "Unable to submit review right now."}, status_code=500)


@router.get("/api/reviews/user")
def get_user_reviews_api(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")

    return JSONResponse({"success": True, "reviews": review_service.get_user_reviews(db, user.id)})


@router.get("/api/products/{product_id}/reviews")
def get_product_reviews_api(product_id: int, request: Request, limit: int = 50, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")

    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    reviews = review_service.get_product_reviews(db, product_id, limit=limit)
    return JSONResponse({"success": True, "product_id": product_id, "reviews": reviews})


@router.get("/orders/{order_number}", response_class=HTMLResponse)
def order_detail(request: Request, order_number: str, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    order = db.query(Order).filter(Order.order_number == order_number, Order.user_id == user.id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    return templates.TemplateResponse(
        "order_detail.html",
        {
            "request": request,
            "order": order,
            "user": user,
            "timeline": _timeline_payload("Returned" if getattr(order, "return_status", "") == "Returned" else order.status),
            "current_product_id": None,
        },
    )


@router.get("/orders/{order_number}/invoice.txt")
def invoice_download(request: Request, order_number: str, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    order = db.query(Order).filter(Order.order_number == order_number, Order.user_id == user.id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    lines = [
        "STYLEHUB AI STORE INVOICE",
        f"Order Number: {order.order_number}",
        f"Tracking ID: {order.tracking_id}",
        f"Customer: {order.customer_name}",
        f"Phone: {order.phone}",
        f"Address: {order.address}, {order.city}, {order.state} - {order.pincode}",
        f"Status: {order.status}",
        f"Payment Method: {order.payment_method}",
        f"Payment Status: {order.payment_status}",
        "",
        "Items:",
    ]

    for item in order.items:
        lines.append(
            f"- {item.product_name} | Size: {item.size} | Qty: {item.quantity} | Amount: â‚¹{item.unit_price * item.quantity:.0f}"
        )

    lines.extend(["", f"Total Amount: â‚¹{order.total_amount:.0f}"])

    return PlainTextResponse(
        "\n".join(lines),
        headers={"Content-Disposition": f'attachment; filename="invoice_{order.order_number}.txt"'},
    )


@router.post("/api/chat")
def chat_api(request: Request, payload: dict, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    query = payload.get("message", "")
    history = payload.get("history") or []
    current_product_id = payload.get("current_product_id")

    if agent_graph:
        try:
            agent_graph.invoke({"query": query, "intent": ""})
        except Exception:
            pass

    try:
        result = customer_shopping_ai_agent.ask(
            db=db,
            user_id=user.id if user else None,
            question=query,
            history=history,
            current_product_id=current_product_id,
            llm_service=llm_service,
        )
        return JSONResponse(result)
    except AgentInputError as exc:
        return JSONResponse({"success": False, "response": str(exc), "quick_actions": []}, status_code=400)
    except Exception:
        logger.exception("Customer AI agent chat failed")
        return JSONResponse(
            {
                "success": False,
                "response": "The shopping assistant could not process that request right now.",
                "quick_actions": [],
            },
            status_code=500,
        )


@router.post("/api/customer/ai-agent/ask")
def customer_ai_agent_ask(request: Request, payload: dict = Body(...), db: Session = Depends(get_db)):
    """Ask the Customer AI Agent a database-backed ecommerce question."""
    user = get_current_user(request, db)
    try:
        result = customer_shopping_ai_agent.ask(
            db=db,
            user_id=user.id if user else None,
            question=payload.get("question") or payload.get("message") or "",
            history=payload.get("history") or [],
            current_product_id=payload.get("current_product_id"),
            llm_service=llm_service,
        )
        return JSONResponse(result)
    except AgentInputError as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=400)
    except Exception:
        logger.exception("Customer AI agent API failed")
        return JSONResponse({"success": False, "error": "Customer AI agent failed"}, status_code=500)


@router.get("/api/customer/ai-agent/history")
def customer_ai_agent_history(request: Request, search: str = "", limit: int = 50, db: Session = Depends(get_db)):
    """Return Customer AI Agent chat history for the current user or guest session bucket."""
    user = get_current_user(request, db)
    history = customer_shopping_ai_agent.get_history(db, user.id if user else None, search=search, limit=limit)
    return JSONResponse({"success": True, "history": history})


@router.delete("/api/customer/ai-agent/history")
def customer_ai_agent_delete_history(request: Request, db: Session = Depends(get_db)):
    """Delete Customer AI Agent chat history for the current user or guest session bucket."""
    user = get_current_user(request, db)
    deleted = customer_shopping_ai_agent.delete_history(db, user.id if user else None)
    return JSONResponse({"success": True, "deleted": deleted})


@router.post("/api/raise-ticket")
def raise_ticket_api(request: Request, payload: dict, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    email = user.email if user else payload.get("email") or "guest@stylehub.local"
    message = payload.get("message", "Need support")

    result = customer_support_agent.answer(
        f"raise ticket {message}",
        db,
        email,
        payload.get("history") or [],
        payload.get("current_product_id"),
    )
    return JSONResponse(result)


@router.post("/api/search")
def semantic_search_api(request: Request, payload: dict, db: Session = Depends(get_db)):
    """Fast text product search API for storefront suggestions."""
    payload = payload or {}
    query = (payload.get("query") or "").strip()
    category = payload.get("category") or ""
    n_results = int(payload.get("n_results", 10))
    
    if not query:
        return JSONResponse({"products": [], "suggestions": []})

    products = _query_products(db, search_query=query, category=category, limit=n_results)
    payloads = _product_payloads(products)
    suggestions = [
        {
            "id": product["id"],
            "label": product["name"],
            "category": product["category"],
            "price": product["price"],
            "image": product["image"],
            "url": f"/product/{product['id']}",
        }
        for product in payloads[:6]
    ]

    return JSONResponse({"products": payloads, "suggestions": suggestions})


@router.get("/api/recommendations")
def personalized_recommendations_api(request: Request, db: Session = Depends(get_db)):
    """Get personalized recommendations based on user history"""
    user = get_current_user(request, db)
    
    if not user:
        return JSONResponse({"products": [], "error": "User not authenticated"})
    
    recommendations = product_search_service.get_personalized_recommendations(user.id, db, limit=8)
    
    results = []
    for product in recommendations:
        results.append({
            "id": product.id,
            "name": product.name,
            "category": product.category,
            "description": product.description,
            "price": product.price,
            "stock": product.stock,
            "image": _product_image_url(product)
        })
    
    return JSONResponse({"products": results})


@router.get("/api/similar-products/{product_id}")
def similar_products_api(product_id: int, request: Request, db: Session = Depends(get_db)):
    """Get similar products using AI-powered vector similarity"""
    similar_products = product_search_service.get_similar_products(product_id, n_results=6, db=db)
    
    results = []
    for product in similar_products:
        results.append({
            "id": product.id,
            "name": product.name,
            "category": product.category,
            "description": product.description,
            "price": product.price,
            "stock": product.stock,
            "image": _product_image_url(product)
        })
    
    return JSONResponse({"products": results})


@router.get("/api/frequently-bought-together/{product_id}")
def frequently_bought_together_api(product_id: int, db: Session = Depends(get_db)):
    """Get products frequently bought together with the given product"""
    products = product_search_service.get_frequently_bought_together(product_id, db, limit=4)
    
    results = []
    for product in products:
        results.append({
            "id": product.id,
            "name": product.name,
            "category": product.category,
            "description": product.description,
            "price": product.price,
            "stock": product.stock,
            "image": _product_image_url(product)
        })
    
    return JSONResponse({"products": results})


@router.post("/api/smart-filter")
def smart_filter_api(request: Request, payload: dict, db: Session = Depends(get_db)):
    """Smart filtering combining semantic search with metadata filters"""
    payload = payload or {}
    query = payload.get("query", "")
    filters = payload.get("filters", {})
    n_results = int(payload.get("n_results", 20))
    products = _query_products(db, query, filters.get("category", ""))

    min_price = filters.get("min_price")
    max_price = filters.get("max_price")
    if min_price is not None:
        products = [product for product in products if product.price >= float(min_price)]
    if max_price is not None:
        products = [product for product in products if product.price <= float(max_price)]
    if filters.get("in_stock_only"):
        products = [product for product in products if product.stock > 0]

    return JSONResponse({"products": _product_payloads(products[:n_results])})


@router.post("/api/documents/upload")
async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(...),
    doc_type: str = Form(...),
    db: Session = Depends(get_db)
):
    """Upload and index a PDF document"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    if not file.filename.endswith('.pdf'):
        raise HTTPException(status_code=400, detail="Only PDF files are supported")
    
    # Save file
    from app.services.document_search_service import USER_DOCS_DIR
    file_path = USER_DOCS_DIR / file.filename
    content = await file.read()
    file_path.write_bytes(content)
    
    # Index the document
    success = user_document_search_service.upload_and_index_pdf(
        file_path,
        title,
        doc_type,
        {"uploaded_by": user.email, "uploaded_at": datetime.utcnow().isoformat()}
    )
    
    if success:
        return JSONResponse({"success": True, "message": "Document indexed successfully"})
    else:
        return JSONResponse({"success": False, "message": "Failed to index document"})


@router.get("/api/documents/search")
def search_documents(request: Request, query: str, doc_type: str = "all", n_results: int = 5):
    """Search indexed documents"""
    if not query:
        return JSONResponse({"results": [], "error": "Query is required"})
    
    if doc_type == "manual":
        results = user_document_search_service.search_manuals(query, n_results=n_results)
    elif doc_type == "policy":
        results = user_document_search_service.search_policies(query, n_results=n_results)
    else:
        results = user_document_search_service.search_all_documents(query, n_results=n_results)
    
    return JSONResponse({"results": results})


@router.get("/api/documents/list")
def list_documents(request: Request, doc_type: str = "all"):
    """List indexed documents"""
    if doc_type == "manual":
        docs = user_document_search_service.get_indexed_documents("manual")
    elif doc_type == "policy":
        docs = user_document_search_service.get_indexed_documents("policy")
    else:
        docs = (
            user_document_search_service.get_indexed_documents("manual") +
            user_document_search_service.get_indexed_documents("policy")
        )
    
    return JSONResponse({"documents": docs})


@router.get("/api/orders/{order_number}/insights")
def get_order_insights(order_number: str, request: Request, db: Session = Depends(get_db)):
    """Get AI-powered insights for an order"""
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    
    order = db.query(Order).filter(
        Order.order_number == order_number,
        Order.user_id == user.id
    ).first()
    
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    
    insights = order_insights_service.get_order_insights(order, db)
    return JSONResponse(insights)


@router.get("/api/orders/{order_number}/delivery-prediction")
def get_delivery_prediction(order_number: str, request: Request, db: Session = Depends(get_db)):
    """Get delivery prediction for an order"""
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    
    order = db.query(Order).filter(
        Order.order_number == order_number,
        Order.user_id == user.id
    ).first()
    
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    
    estimated_delivery = order_insights_service.predict_delivery_date(order)
    delay_info = order_insights_service.estimate_delay(order)
    
    return JSONResponse({
        "order_number": order.order_number,
        "estimated_delivery": estimated_delivery.isoformat() if estimated_delivery else None,
        "delay_info": delay_info
    })


@router.get("/api/user/analytics")
def api_get_user_analytics(request: Request, db: Session = Depends(get_db)):
    """Get comprehensive user order analytics"""
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    
    analytics = order_insights_service.get_user_order_analytics(user.id, db)
    return JSONResponse(analytics)


@router.get("/api/user/notifications")
def get_user_notifications(request: Request, db: Session = Depends(get_db)):
    """Get smart notifications for user's orders"""
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    
    notifications = order_insights_service.get_all_user_notifications(user.id, db)
    return JSONResponse({"notifications": notifications})


@router.get("/documents", response_class=HTMLResponse)
def documents_page(request: Request, db: Session = Depends(get_db)):
    """Document search page"""
    user = get_current_user(request, db)
    return templates.TemplateResponse(
        "documents.html",
        {
            "request": request,
            "user": user,
            "current_product_id": None,
        },
    )


@router.get("/order-analytics", response_class=HTMLResponse)
def order_analytics_page(request: Request, db: Session = Depends(get_db)):
    """Order analytics page"""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    
    analytics = order_insights_service.get_user_order_analytics(user.id, db)
    notifications = order_insights_service.get_all_user_notifications(user.id, db)
    
    return templates.TemplateResponse(
        "order_analytics.html",
        {
            "request": request,
            "user": user,
            "analytics": analytics,
            "notifications": notifications,
            "current_product_id": None,
        },
    )


@router.get("/api/personalization")
def get_personalization(request: Request, db: Session = Depends(get_db)):
    """Get personalization data for the user"""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Authentication required"})
    
    personalization = personalization_service.get_personalization_data(user.id, db)
    return JSONResponse(personalization)


@router.get("/api/segment")
def get_user_segment(request: Request, db: Session = Depends(get_db)):
    """Get user's customer segment"""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"segment": "guest"})
    
    segment = customer_segmentation_service.segment_customer(user.id, db)
    recommendations = customer_segmentation_service.get_segment_recommendations(segment)
    
    return JSONResponse({
        "segment": segment,
        "recommendations": recommendations
    })


@router.get("/api/behavior")
def get_behavior_analysis(request: Request, db: Session = Depends(get_db)):
    """Get user's shopping behavior analysis"""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Authentication required"})
    
    behavior = behavior_analysis_service.get_personalization_insights(user.id, db)
    return JSONResponse(behavior)


@router.get("/api/alerts")
def get_user_alerts(request: Request, unread_only: bool = False, limit: int = 20, db: Session = Depends(get_db)):
    """Get user's alerts"""
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    
    alerts = user_alerts_service.get_user_alerts(user.id, db, unread_only=unread_only, limit=limit)
    return JSONResponse({"alerts": alerts})


@router.post("/api/alerts/{alert_id}/read")
def mark_alert_read(alert_id: int, request: Request, db: Session = Depends(get_db)):
    """Mark an alert as read"""
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    
    alert = db.query(UserAlert).filter(UserAlert.id == alert_id, UserAlert.user_id == user.id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    
    success = user_alerts_service.mark_as_read(alert_id, db)
    return JSONResponse({"success": success})


@router.post("/api/alerts/read-all")
def mark_all_alerts_read(request: Request, db: Session = Depends(get_db)):
    """Mark all alerts as read"""
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    
    count = user_alerts_service.mark_all_as_read(user.id, db)
    return JSONResponse({"marked_read": count})


@router.delete("/api/alerts/{alert_id}")
def delete_alert(alert_id: int, request: Request, db: Session = Depends(get_db)):
    """Delete an alert"""
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    
    alert = db.query(UserAlert).filter(UserAlert.id == alert_id, UserAlert.user_id == user.id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    
    success = user_alerts_service.delete_alert(alert_id, db)
    return JSONResponse({"success": success})


@router.get("/alerts", response_class=HTMLResponse)
def alerts_page(request: Request, db: Session = Depends(get_db)):
    """Alerts page"""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    
    alerts = user_alerts_service.get_user_alerts(user.id, db, limit=50)
    
    return templates.TemplateResponse(
        "alerts.html",
        {
            "request": request,
            "user": user,
            "alerts": alerts,
            "current_product_id": None,
        },
    )


@router.get("/api/admin/analytics")
def get_admin_analytics(request: Request, db: Session = Depends(get_db)):
    """Get comprehensive admin analytics"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    analytics = admin_analytics_service.get_comprehensive_dashboard(db)
    return JSONResponse(analytics)


@router.get("/api/admin/reviews/sentiment-analytics")
@router.get("/api/admin/sentiment-analytics")
def get_admin_sentiment_analytics(request: Request, days: int = 30, db: Session = Depends(get_db)):
    """Get customer review sentiment analytics for admins."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    analytics = review_service.get_sentiment_analytics(db, days=days)
    return JSONResponse(analytics)


@router.get("/api/admin/reviews/sentiment-summary")
@router.get("/api/admin/sentiment-summary")
def get_admin_sentiment_summary(request: Request, db: Session = Depends(get_db)):
    """Get compact customer review sentiment summary for admins."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    return JSONResponse(review_service.get_admin_sentiment_summary(db))


@router.get("/api/admin/metrics")
def get_admin_metrics(request: Request, db: Session = Depends(get_db)):
    """Get admin dashboard metrics"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    metrics = admin_analytics_service.get_dashboard_metrics(db)
    return JSONResponse(metrics)


@router.get("/api/admin/anomaly-alerts")
def get_anomaly_alerts(request: Request, db: Session = Depends(get_db)):
    """Get anomaly alerts"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    alerts = admin_analytics_service.get_anomaly_alerts(db)
    return JSONResponse({"alerts": alerts})


@router.get("/api/orders/forecast-data")
def get_orders_forecast_data(request: Request, db: Session = Depends(get_db)):
    """Return real order history aggregated by date for demand forecasting."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        return JSONResponse(order_forecast_service.get_forecast_data(db))
    except Exception as exc:
        logger.error("Forecast data aggregation failed: %s", exc)
        return JSONResponse({"error": "Unable to load order forecast data"}, status_code=500)


@router.get("/admin/analytics", response_class=HTMLResponse)
def admin_analytics_page(request: Request, db: Session = Depends(get_db)):
    """Admin analytics dashboard page"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)
    
    analytics = admin_analytics_service.get_comprehensive_dashboard(db)
    
    return templates.TemplateResponse(
        "admin_analytics.html",
        {
            "request": request,
            "user": user,
            "analytics": analytics,
            "current_product_id": None,
        },
    )


@router.get("/admin/sentiment", response_class=HTMLResponse)
def admin_sentiment_analytics_page(request: Request, db: Session = Depends(get_db)):
    """Customer sentiment analytics dashboard page."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)

    analytics = review_service.get_sentiment_analytics(db, days=30)

    return templates.TemplateResponse(
        "admin_sentiment_analytics.html",
        {
            "request": request,
            "user": user,
            "analytics": analytics,
            "current_product_id": None,
        },
    )


@router.get("/api/admin/forecast/train")
def train_forecast_models(request: Request, model_type: str = "all", periods: int = 30, db: Session = Depends(get_db)):
    """Train forecasting models and generate forecasts"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    try:
        forecasts = demand_forecasting_service.train_and_forecast(db, model_type=model_type, periods=periods)
        return JSONResponse(forecasts)
    except Exception as e:
        import traceback
        print(f"Forecast error: {str(e)}")
        print(traceback.format_exc())
        return JSONResponse({"error": str(e)}, status_code=500)


@router.get("/api/admin/forecast/seasonal")
def get_seasonal_forecast(request: Request, db: Session = Depends(get_db)):
    """Get seasonal forecasting insights"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    seasonal = demand_forecasting_service.get_seasonal_forecast(db)
    return JSONResponse(seasonal)


@router.get("/api/admin/forecast/dashboard")
def get_prophet_forecast_dashboard(request: Request, db: Session = Depends(get_db)):
    """Combined Prophet demand forecasting payload for the admin dashboard."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        return JSONResponse(prophet_forecasting_service.get_dashboard_payload(db))
    except Exception as exc:
        logger.exception("Prophet forecast dashboard failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.get("/api/admin/forecast/next-7")
def get_next_7_day_forecast(request: Request, db: Session = Depends(get_db)):
    """Prophet sales forecast for the next seven days."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        return JSONResponse(prophet_forecasting_service.get_sales_forecast(db, days=7))
    except Exception as exc:
        logger.exception("Next 7 day Prophet forecast failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.get("/api/admin/forecast/next-30")
def get_next_30_day_forecast(request: Request, db: Session = Depends(get_db)):
    """Prophet sales forecast for the next thirty days."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        return JSONResponse(prophet_forecasting_service.get_sales_forecast(db, days=30))
    except Exception as exc:
        logger.exception("Next 30 day Prophet forecast failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.get("/api/admin/forecast/revenue")
def get_revenue_prediction(request: Request, days: int = 30, db: Session = Depends(get_db)):
    """Prophet revenue prediction for the requested horizon."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        return JSONResponse(prophet_forecasting_service.get_revenue_prediction(db, days=days))
    except Exception as exc:
        logger.exception("Revenue Prophet forecast failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.get("/api/admin/forecast/products")
def get_product_demand_forecast(request: Request, days: int = 30, limit: int = 8, db: Session = Depends(get_db)):
    """Product-wise demand forecast based on SQLite order items."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        return JSONResponse(
            {
                "success": True,
                "days": max(1, min(days, 30)),
                "products": prophet_forecasting_service.get_product_demand_forecast(db, days=days, limit=limit),
                "generated_at": datetime.utcnow().isoformat(),
            }
        )
    except Exception as exc:
        logger.exception("Product demand Prophet forecast failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.get("/api/admin/forecast/summary")
def get_forecast_analytics_summary(request: Request, db: Session = Depends(get_db)):
    """Forecasting analytics summary and AI business insights."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        payload = prophet_forecasting_service.get_dashboard_payload(db)
        return JSONResponse(
            {
                "success": payload.get("success", False),
                "summary": payload.get("summary", {}),
                "analytics": payload.get("analytics", {}),
                "insights": payload.get("insights", []),
                "warnings": payload.get("warnings", []),
                "generated_at": payload.get("generated_at", datetime.utcnow().isoformat()),
            }
        )
    except Exception as exc:
        logger.exception("Forecast analytics summary failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.post("/api/admin/forecast/retrain")
def retrain_prophet_forecast(request: Request, db: Session = Depends(get_db)):
    """Retrain Prophet forecasts with the latest SQLite order data."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        forecast_seed_service.ensure_history(db)
        return JSONResponse(prophet_forecasting_service.retrain(db))
    except Exception as exc:
        logger.exception("Prophet retraining failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.post("/api/admin/forecast/seed-history")
def seed_forecast_history(request: Request, db: Session = Depends(get_db)):
    """Create idempotent historical ecommerce orders for model training."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        result = forecast_seed_service.ensure_history(db)
        return JSONResponse({"success": True, **result})
    except Exception as exc:
        logger.exception("Forecast history generation failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.get("/admin/forecast", response_class=HTMLResponse)
def forecast_dashboard(request: Request, db: Session = Depends(get_db)):
    """Forecast dashboard page"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)
    
    return templates.TemplateResponse(
        "forecast_dashboard.html",
        {
            "request": request,
            "user": user,
            "current_product_id": None,
        },
    )


@router.get("/admin/forecast/reports", response_class=HTMLResponse)
def forecast_reports(request: Request, db: Session = Depends(get_db)):
    """Forecast reports page"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)
    
    return templates.TemplateResponse(
        "forecast_reports.html",
        {
            "request": request,
            "user": user,
            "current_product_id": None,
        },
    )


@router.get("/admin/forecast/metrics", response_class=HTMLResponse)
def forecast_metrics(request: Request, db: Session = Depends(get_db)):
    """Forecast model metrics page"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)
    
    return templates.TemplateResponse(
        "forecast_metrics.html",
        {
            "request": request,
            "user": user,
            "current_product_id": None,
        },
    )


@router.post("/api/admin/forecast/upload-dataset")
async def upload_forecast_dataset(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db)
):
    """Upload CSV dataset for forecasting with flexible column mapping"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    if not file.filename.endswith('.csv'):
        raise HTTPException(status_code=400, detail="Only CSV files are supported")
    
    try:
        import io
        import csv
        
        content = await file.read()
        
        # Try different encodings
        decoded_content = None
        for encoding in ['utf-8', 'utf-8-sig', 'latin-1', 'cp1252']:
            try:
                decoded_content = content.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        
        if not decoded_content:
            raise HTTPException(status_code=400, detail="Unable to decode CSV file. Please ensure it's saved in UTF-8 format.")
        
        csv_reader = csv.DictReader(io.StringIO(decoded_content))
        
        if not csv_reader.fieldnames:
            raise HTTPException(status_code=400, detail="CSV file has no headers")
        
        # Normalize column names to lowercase
        columns = [col.lower().strip() for col in csv_reader.fieldnames]
        
        # Flexible column mapping
        date_col = None
        revenue_col = None
        orders_col = None
        
        # Try to find date column
        for col in columns:
            if col in ['date', 'datetime', 'time', 'timestamp', 'day']:
                date_col = col
                break
        
        # Try to find revenue column
        for col in columns:
            if col in ['revenue', 'sales', 'amount', 'value', 'price', 'total', 'income']:
                revenue_col = col
                break
        
        # Try to find orders column
        for col in columns:
            if col in ['orders', 'order_count', 'quantity', 'count', 'num_orders']:
                orders_col = col
                break
        
        if not date_col or not revenue_col:
            raise HTTPException(
                status_code=400,
                detail=f"CSV must contain date and revenue columns. Found columns: {', '.join(columns)}. "
                      f"Expected columns like: date, revenue (or: datetime, sales, amount, etc.)"
            )
        
        # Parse CSV data with flexible column mapping
        data = []
        parse_errors = []
        
        for row_num, row in enumerate(csv_reader, start=2):  # Start at 2 (header is row 1)
            try:
                # Normalize row keys to lowercase
                normalized_row = {k.lower().strip(): v for k, v in row.items()}
                
                # Parse date with multiple formats
                date_str = normalized_row.get(date_col, '').strip()
                if not date_str:
                    parse_errors.append(f"Row {row_num}: Missing date value")
                    continue
                
                parsed_date = None
                for date_format in ['%Y-%m-%d', '%Y/%m/%d', '%d-%m-%Y', '%d/%m/%Y', '%m/%d/%Y', '%Y%m%d']:
                    try:
                        parsed_date = datetime.strptime(date_str, date_format)
                        break
                    except ValueError:
                        continue
                
                if not parsed_date:
                    parse_errors.append(f"Row {row_num}: Invalid date format '{date_str}'")
                    continue
                
                # Parse revenue
                revenue_str = normalized_row.get(revenue_col, '').strip()
                if not revenue_str:
                    parse_errors.append(f"Row {row_num}: Missing revenue value")
                    continue
                
                # Remove currency symbols and commas
                revenue_str = revenue_str.replace('$', '').replace('â‚¬', '').replace('Â£', '').replace(',', '').strip()
                
                try:
                    revenue = float(revenue_str)
                except ValueError:
                    parse_errors.append(f"Row {row_num}: Invalid revenue value '{revenue_str}'")
                    continue
                
                if revenue < 0:
                    parse_errors.append(f"Row {row_num}: Revenue cannot be negative")
                    continue
                
                # Parse orders (optional)
                orders = 1
                if orders_col:
                    orders_str = normalized_row.get(orders_col, '1').strip()
                    try:
                        orders = int(orders_str)
                    except ValueError:
                        orders = 1
                
                data.append({
                    'date': parsed_date,
                    'revenue': revenue,
                    'orders': orders
                })
            except Exception as e:
                parse_errors.append(f"Row {row_num}: {str(e)}")
                continue
        
        if not data:
            error_msg = "No valid data found in CSV"
            if parse_errors:
                error_msg += f". First few errors: {parse_errors[:5]}"
            raise HTTPException(status_code=400, detail=error_msg)
        
        # Sort by date
        data.sort(key=lambda x: x['date'])
        
        # Check for duplicate dates and aggregate
        date_dict = {}
        for item in data:
            date_str = item['date'].strftime('%Y-%m-%d')
            if date_str in date_dict:
                date_dict[date_str]['revenue'] += item['revenue']
                date_dict[date_str]['orders'] += item['orders']
            else:
                date_dict[date_str] = {
                    'date': date_str,
                    'revenue': item['revenue'],
                    'orders': item['orders']
                }
        
        # Convert back to list
        data = list(date_dict.values())
        data.sort(key=lambda x: x['date'])
        
        # Return response with warnings if there were parse errors
        response_data = {
            "success": True,
            "message": f"Successfully loaded {len(data)} records",
            "data": data,
            "record_count": len(data),
            "columns_found": {
                "date": date_col,
                "revenue": revenue_col,
                "orders": orders_col
            }
        }
        
        if parse_errors:
            response_data["warnings"] = f"Some rows had errors and were skipped: {len(parse_errors)} errors"
            response_data["sample_errors"] = parse_errors[:3]
        
        return JSONResponse(response_data)
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        error_detail = f"Error processing CSV: {str(e)}"
        logger.error(f"CSV upload error: {str(e)}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail=error_detail)


@router.post("/api/admin/forecast/with-custom-data")
def forecast_with_custom_data(
    request: Request,
    body: Dict = Body(...),
    db: Session = Depends(get_db)
):
    """Generate forecast using custom uploaded data"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    try:
        # Parse date strings to datetime objects
        raw_data = body.get('data', [])
        model_type = body.get('model_type', 'all')
        periods = body.get('periods', 30)
        
        parsed_data = []
        for item in raw_data:
            try:
                parsed_data.append({
                    'date': datetime.strptime(item['date'], '%Y-%m-%d'),
                    'revenue': float(item['revenue']),
                    'orders': int(item.get('orders', 1))
                })
            except (ValueError, KeyError) as e:
                print(f"Error parsing row: {item}, error: {e}")
                continue
        
        if not parsed_data:
            raise HTTPException(status_code=400, detail="No valid data after parsing")
        
        result = demand_forecasting_service.train_and_forecast(
            db=db,
            model_type=model_type,
            periods=periods,
            custom_data=parsed_data
        )
        return JSONResponse(result)
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        print(f"Forecast error: {str(e)}")
        print(traceback.format_exc())
        raise HTTPException(status_code=500, detail=f"Forecast error: {str(e)}")

@router.get("/api/admin/anomaly/detect")
def detect_anomalies(
    request: Request,
    period: str = "30d",
    start_date: str | None = None,
    end_date: str | None = None,
    db: Session = Depends(get_db),
):
    """Detect anomalies using statistical and ML-backed analytics."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    try:
        report = anomaly_detection_service.get_comprehensive_anomaly_report(
            db,
            period=period,
            start_date=start_date,
            end_date=end_date,
        )
        return JSONResponse(report)
    except Exception as exc:
        logger.exception("Anomaly detection failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.get("/api/admin/anomaly/summary")
def get_anomaly_summary(
    request: Request,
    period: str = "30d",
    start_date: str | None = None,
    end_date: str | None = None,
    db: Session = Depends(get_db),
):
    """Summary cards, severity counts, and AI insights for anomaly detection."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        return JSONResponse(anomaly_detection_service.get_summary(db, period, start_date, end_date))
    except Exception as exc:
        logger.exception("Anomaly summary failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.get("/api/admin/anomaly/sales")
def get_sales_anomaly_analysis(
    request: Request,
    period: str = "30d",
    start_date: str | None = None,
    end_date: str | None = None,
    db: Session = Depends(get_db),
):
    """Sales spikes, order surges, and unit movement anomalies."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        return JSONResponse(anomaly_detection_service.get_sales_anomalies(db, period, start_date, end_date))
    except Exception as exc:
        logger.exception("Sales anomaly analysis failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.get("/api/admin/anomaly/revenue")
def get_revenue_anomaly_analysis(
    request: Request,
    period: str = "30d",
    start_date: str | None = None,
    end_date: str | None = None,
    db: Session = Depends(get_db),
):
    """Revenue spikes, revenue drops, and forecast-vs-actual deviations."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        return JSONResponse(anomaly_detection_service.get_revenue_anomalies(db, period, start_date, end_date))
    except Exception as exc:
        logger.exception("Revenue anomaly analysis failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.get("/api/admin/anomaly/products")
def get_product_anomaly_analysis(
    request: Request,
    period: str = "30d",
    start_date: str | None = None,
    end_date: str | None = None,
    db: Session = Depends(get_db),
):
    """Product demand growth, low performers, and return/cancellation patterns."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        return JSONResponse(anomaly_detection_service.get_product_anomalies(db, period, start_date, end_date))
    except Exception as exc:
        logger.exception("Product anomaly analysis failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.get("/api/admin/anomaly/suspicious")
def get_suspicious_activity_analysis(
    request: Request,
    period: str = "30d",
    start_date: str | None = None,
    end_date: str | None = None,
    db: Session = Depends(get_db),
):
    """Suspicious payment, customer, session, and activity anomalies."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        return JSONResponse(anomaly_detection_service.get_suspicious_activity(db, period, start_date, end_date))
    except Exception as exc:
        logger.exception("Suspicious activity analysis failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.get("/api/admin/anomaly/trends")
def get_daily_anomaly_trends(
    request: Request,
    period: str = "30d",
    start_date: str | None = None,
    end_date: str | None = None,
    db: Session = Depends(get_db),
):
    """Daily, weekly, monthly, and forecast-vs-actual anomaly trends."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        return JSONResponse(anomaly_detection_service.get_daily_anomaly_trends(db, period, start_date, end_date))
    except Exception as exc:
        logger.exception("Daily anomaly trends failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.post("/api/admin/anomaly/recalculate")
def recalculate_anomalies(
    request: Request,
    payload: dict = Body(default={}),
    db: Session = Depends(get_db),
):
    """Force anomaly analysis to recalculate from the latest SQLite data."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        period = payload.get("period", "30d")
        start_date = payload.get("start_date")
        end_date = payload.get("end_date")
        return JSONResponse(anomaly_detection_service.recalculate(db, period, start_date, end_date))
    except Exception as exc:
        logger.exception("Anomaly recalculation failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.get("/api/admin/anomaly/export")
def export_anomaly_report(
    request: Request,
    format: str = "json",
    period: str = "30d",
    start_date: str | None = None,
    end_date: str | None = None,
    db: Session = Depends(get_db),
):
    """Export anomaly report as JSON or CSV."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        content, media_type, filename = anomaly_detection_service.export_report(
            db,
            export_format=format,
            period=period,
            start_date=start_date,
            end_date=end_date,
        )
        return PlainTextResponse(
            content,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception as exc:
        logger.exception("Anomaly export failed")
        return JSONResponse({"success": False, "error": str(exc)}, status_code=500)


@router.get("/api/admin/anomaly/heatmap")
def get_anomaly_heatmap(request: Request, db: Session = Depends(get_db)):
    """Get anomaly heatmap data"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    heatmap = anomaly_detection_service.get_anomaly_heatmap_data(db)
    return JSONResponse({"heatmap": heatmap})


@router.get("/api/admin/anomaly/metrics")
def get_fraud_metrics(
    request: Request,
    period: str = "30d",
    start_date: str | None = None,
    end_date: str | None = None,
    db: Session = Depends(get_db),
):
    """Get fraud and risk detection metrics."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    metrics = anomaly_detection_service.get_summary(db, period, start_date, end_date).get("summary", {})
    legacy_metrics = anomaly_detection_service.get_fraud_metrics(db)
    return JSONResponse({**legacy_metrics, **metrics})


@router.post("/api/admin/anomaly/{order_id}/mark-fraud")
def mark_order_fraud(order_id: int, request: Request, db: Session = Depends(get_db)):
    """Mark an order as fraudulent"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    success = anomaly_detection_service.mark_as_fraud(order_id, db)
    return JSONResponse({"success": success})


@router.get("/admin/anomaly", response_class=HTMLResponse)
def anomaly_dashboard(request: Request, db: Session = Depends(get_db)):
    """Anomaly detection dashboard page"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)
    
    return templates.TemplateResponse(
        "anomaly_dashboard.html",
        {
            "request": request,
            "user": user,
            "current_product_id": None,
        },
    )


@router.get("/api/admin/inventory/predict-shortages")
def predict_inventory_shortages(request: Request, days_ahead: int = 14, db: Session = Depends(get_db)):
    """Predict inventory shortages using Inventory Agent"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    result = ai_multi_agent_center.execute_task("inventory", "predict_shortages", {"days_ahead": days_ahead}, db)
    return JSONResponse(result)


@router.get("/api/admin/inventory/recommend-reorder")
def recommend_reorder_quantities(request: Request, product_id: int = None, db: Session = Depends(get_db)):
    """Get reorder recommendations from Inventory Agent"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    result = ai_multi_agent_center.execute_task("inventory", "recommend_reorder", {"product_id": product_id}, db)
    return JSONResponse(result)


@router.get("/api/admin/inventory/anomalies")
def detect_inventory_anomalies(request: Request, db: Session = Depends(get_db)):
    """Detect inventory anomalies using Inventory Agent"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    result = ai_multi_agent_center.execute_task("inventory", "detect_anomalies", {}, db)
    return JSONResponse(result)


@router.get("/api/admin/inventory/warehouse-analytics")
def get_warehouse_analytics(request: Request, db: Session = Depends(get_db)):
    """Get warehouse analytics from Inventory Agent"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    result = ai_multi_agent_center.execute_task("inventory", "warehouse_analytics", {}, db)
    return JSONResponse(result)


@router.get("/admin/inventory/ai", response_class=HTMLResponse)
def inventory_ai_dashboard(request: Request, db: Session = Depends(get_db)):
    """AI Inventory Management Dashboard"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)
    
    return templates.TemplateResponse(
        "inventory_ai_dashboard.html",
        {
            "request": request,
            "user": user,
            "current_product_id": None,
        },
    )


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# STORE MANAGEMENT ROUTES
# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@router.get("/admin/products", response_class=HTMLResponse)
def admin_products(request: Request, db: Session = Depends(get_db)):
    """Products Management Page"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)
    
    # Get all products
    products = db.query(Product).order_by(Product.created_at.desc()).all()
    
    # Get product statistics
    total_products = len(products)
    low_stock_count = len([p for p in products if 0 < p.stock < 10])
    out_of_stock_count = len([p for p in products if p.stock == 0])
    total_value = sum(p.price * p.stock for p in products)
    
    # Get categories
    categories = db.query(Product.category).distinct().all()
    categories = [c[0] for c in categories]
    
    return templates.TemplateResponse(
        "admin_products.html",
        {
            "request": request,
            "user": user,
            "products": products,
            "total_products": total_products,
            "low_stock_count": low_stock_count,
            "out_of_stock_count": out_of_stock_count,
            "total_value": total_value,
            "categories": categories,
            "current_product_id": None,
        },
    )


@router.post("/api/v1/upload/product-image")
async def upload_product_image_api(
    request: Request,
    file: UploadFile = File(...),
    product_id: int | None = Form(None),
    db: Session = Depends(get_db),
):
    """Upload a product image and optionally attach it to a product."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    product = None
    old_blob_name = None
    if product_id is not None:
        product = db.query(Product).filter(Product.id == product_id).first()
        if not product:
            raise HTTPException(status_code=404, detail="Product not found")
        old_blob_name = product.image_blob_name

    try:
        file_bytes = await file.read()
        uploaded = product_image_service.upload_product_image(
            file_bytes=file_bytes,
            filename=file.filename or "product-image",
            content_type=file.content_type,
        )

        if product:
            try:
                product_image_service.attach_uploaded_image(product, uploaded)
                db.commit()
            except Exception:
                db.rollback()
                if not uploaded.duplicate:
                    product_image_service.delete_unused_blob(db, uploaded.blob_name, exclude_product_id=product.id)
                raise

            if old_blob_name and old_blob_name != uploaded.blob_name:
                product_image_service.delete_unused_blob(db, old_blob_name, exclude_product_id=product.id)

        return JSONResponse(
            {
                "success": True,
                "product_id": product.id if product else None,
                "image_url": uploaded.url,
                "image_blob_name": uploaded.blob_name,
                "duplicate": uploaded.duplicate,
                "size": uploaded.size,
                "content_type": uploaded.content_type,
            }
        )
    except AzureBlobStorageError as exc:
        return JSONResponse({"success": False, "error": exc.message}, status_code=exc.status_code)
    except Exception:
        logger.exception("Product image upload failed")
        return JSONResponse({"success": False, "error": "Unable to upload product image."}, status_code=500)


@router.delete("/api/v1/upload/product-image/{image_id}")
def delete_product_image_api(image_id: str, request: Request, db: Session = Depends(get_db)):
    """Delete a product image and clear product metadata."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        return JSONResponse(product_image_service.delete_blob_reference(db, image_id))
    except AzureBlobStorageError as exc:
        return JSONResponse({"success": False, "error": exc.message}, status_code=exc.status_code)
    except Exception:
        logger.exception("Product image delete failed for %s", image_id)
        return JSONResponse({"success": False, "error": "Unable to delete product image."}, status_code=500)


@router.get("/api/admin/products")
def api_get_products(
    request: Request,
    category: str = None,
    search: str = None,
    stock_status: str = None,
    db: Session = Depends(get_db)
):
    """API to get products with filters"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    query = db.query(Product)
    
    if category:
        query = query.filter(Product.category == category)
    
    if search:
        search = f"%{search}%"
        query = query.filter(
            (Product.name.ilike(search)) | (Product.sku.ilike(search))
        )
    
    if stock_status:
        if stock_status == "low":
            query = query.filter(Product.stock > 0, Product.stock < 10)
        elif stock_status == "out":
            query = query.filter(Product.stock == 0)
        elif stock_status == "in":
            query = query.filter(Product.stock > 0)
    
    products = query.order_by(Product.created_at.desc()).all()
    
    return JSONResponse([_admin_product_payload(product) for product in products])


@router.get("/api/admin/products/{product_id}")
def api_get_product(product_id: int, request: Request, db: Session = Depends(get_db)):
    """API to get a single product by ID"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    
    return JSONResponse(_admin_product_payload(product))


@router.post("/api/admin/products")
async def api_create_product(
    request: Request,
    sku: str = Form(...),
    name: str = Form(...),
    category: str = Form(...),
    description: str = Form(...),
    price: float = Form(...),
    stock: int = Form(...),
    sizes: str = Form("S,M,L,XL"),
    image_url: str | None = Form(None),
    image_file: UploadFile | None = File(None),
    db: Session = Depends(get_db)
):
    """API to create a new product"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    # Check if SKU exists
    existing = db.query(Product).filter(Product.sku == sku).first()
    if existing:
        raise HTTPException(status_code=400, detail="SKU already exists")
    
    uploaded = None
    has_image_file = bool(image_file and image_file.filename)
    pasted_image_url = "" if has_image_file else (image_url or "").strip()
    try:
        product = Product(
            sku=sku,
            name=name,
            category=category,
            description=description,
            price=price,
            stock=stock,
            sizes=sizes,
            image=DEFAULT_PRODUCT_IMAGE,
            image_url=None,
        )
        db.add(product)
        db.flush()

        if has_image_file:
            uploaded = product_image_service.upload_product_image(
                file_bytes=await image_file.read(),
                filename=image_file.filename,
                content_type=image_file.content_type,
            )
            product_image_service.attach_uploaded_image(product, uploaded)
        elif pasted_image_url:
            uploaded = product_image_service.upload_product_image_from_url(pasted_image_url, name)
            product_image_service.attach_uploaded_image(product, uploaded)

        db.commit()
        db.refresh(product)
    except AzureBlobStorageError as exc:
        db.rollback()
        return JSONResponse({"success": False, "detail": exc.message}, status_code=exc.status_code)
    except Exception:
        db.rollback()
        if uploaded and not uploaded.duplicate:
            product_image_service.delete_unused_blob(db, uploaded.blob_name, exclude_product_id=None)
        logger.exception("Admin product creation failed")
        return JSONResponse({"success": False, "detail": "Unable to create product."}, status_code=500)
    
    return JSONResponse({
        "success": True,
        "message": "Product created successfully",
        "product_id": product.id,
        "product": _admin_product_payload(product)
    })


@router.put("/api/admin/products/{product_id}")
async def api_update_product(
    product_id: int,
    request: Request,
    name: str = Form(None),
    category: str = Form(None),
    description: str = Form(None),
    price: float = Form(None),
    stock: int = Form(None),
    sizes: str = Form(None),
    image_url: str | None = Form(None),
    image_file: UploadFile | None = File(None),
    db: Session = Depends(get_db)
):
    """API to update a product"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    
    has_image_file = bool(image_file and image_file.filename)
    uploaded = None
    old_blob_name = product.image_blob_name
    pasted_image_url = "" if has_image_file else (image_url or "").strip()
    try:
        if has_image_file:
            uploaded = product_image_service.upload_product_image(
                file_bytes=await image_file.read(),
                filename=image_file.filename,
                content_type=image_file.content_type,
            )
        elif pasted_image_url:
            uploaded = product_image_service.upload_product_image_from_url(
                pasted_image_url,
                name or product.name,
            )
    except AzureBlobStorageError as exc:
        db.rollback()
        return JSONResponse({"success": False, "detail": exc.message}, status_code=exc.status_code)

    if name:
        product.name = name
    if category:
        product.category = category
    if description:
        product.description = description
    if price is not None:
        product.price = price
    if stock is not None:
        product.stock = stock
    if sizes:
        product.sizes = sizes
    if uploaded:
        product_image_service.attach_uploaded_image(product, uploaded)
    
    try:
        db.commit()
        db.refresh(product)
    except Exception:
        db.rollback()
        if uploaded and not uploaded.duplicate:
            product_image_service.delete_unused_blob(db, uploaded.blob_name, exclude_product_id=product.id)
        logger.exception("Admin product update failed for product %s", product_id)
        return JSONResponse({"success": False, "detail": "Unable to update product."}, status_code=500)

    if uploaded and old_blob_name and old_blob_name != uploaded.blob_name:
        product_image_service.delete_unused_blob(db, old_blob_name, exclude_product_id=product.id)
    
    return JSONResponse({
        "success": True,
        "message": "Product updated successfully",
        "product": _admin_product_payload(product)
    })


@router.delete("/api/admin/products/{product_id}")
def api_delete_product(product_id: int, request: Request, db: Session = Depends(get_db)):
    """API to delete a product"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    
    old_blob_name = product.image_blob_name
    db.delete(product)
    db.commit()
    if old_blob_name:
        product_image_service.delete_unused_blob(db, old_blob_name, exclude_product_id=product_id)
    
    return JSONResponse({
        "success": True,
        "message": "Product deleted successfully"
    })


@router.get("/admin/inventory", response_class=HTMLResponse)
def admin_inventory(request: Request, db: Session = Depends(get_db)):
    """Inventory Management Page"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)
    
    # Get inventory data
    products = db.query(Product).order_by(Product.stock.asc()).all()
    
    # Calculate metrics
    total_products = len(products)
    low_stock = len([p for p in products if 0 < p.stock < 10])
    out_of_stock = len([p for p in products if p.stock == 0])
    healthy_stock = len([p for p in products if p.stock >= 10])
    
    # Calculate inventory value by category
    category_values = {}
    for p in products:
        if p.category not in category_values:
            category_values[p.category] = 0
        category_values[p.category] += p.price * p.stock
    
    return templates.TemplateResponse(
        "admin_inventory.html",
        {
            "request": request,
            "user": user,
            "products": products,
            "total_products": total_products,
            "low_stock": low_stock,
            "out_of_stock": out_of_stock,
            "healthy_stock": healthy_stock,
            "category_values": category_values,
            "current_product_id": None,
        },
    )


@router.post("/api/admin/inventory/update/{product_id}")
def api_update_inventory(
    product_id: int,
    request: Request,
    stock_change: int = Form(...),
    reason: str = Form(""),
    db: Session = Depends(get_db)
):
    """API to update product inventory"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    
    new_stock = product.stock + stock_change
    if new_stock < 0:
        raise HTTPException(status_code=400, detail="Stock cannot be negative")
    
    product.stock = new_stock
    db.commit()
    
    return JSONResponse({
        "success": True,
        "message": "Inventory updated",
        "new_stock": new_stock,
        "product_name": product.name
    })


@router.get("/admin/orders", response_class=HTMLResponse)
def admin_orders(
    request: Request,
    status: str = None,
    date_from: str = None,
    date_to: str = None,
    db: Session = Depends(get_db)
):
    """Orders Management Page"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)
    
    # Build query and eager load order items
    query = db.query(Order).options(selectinload(Order.items))
    
    if status:
        query = query.filter(Order.status == status)
    
    if date_from:
        try:
            from datetime import datetime
            from_date = datetime.strptime(date_from, "%Y-%m-%d")
            query = query.filter(Order.created_at >= from_date)
        except:
            pass
    
    if date_to:
        try:
            from datetime import datetime
            to_date = datetime.strptime(date_to, "%Y-%m-%d")
            query = query.filter(Order.created_at <= to_date)
        except:
            pass
    
    orders = query.order_by(Order.created_at.desc()).all()
    
    # Calculate statistics
    total_orders = len(orders)
    total_revenue = sum(o.total_amount for o in orders)
    pending_orders = len([o for o in orders if o.status == "Processing"])
    shipped_orders = len([o for o in orders if o.status == "Shipped"])
    delivered_orders = len([o for o in orders if o.status == "Delivered"])
    cancelled_orders = len([o for o in orders if o.status == "Cancelled"])
    
    return templates.TemplateResponse(
        "admin_orders.html",
        {
            "request": request,
            "user": user,
            "orders": orders,
            "total_orders": total_orders,
            "total_revenue": total_revenue,
            "pending_orders": pending_orders,
            "shipped_orders": shipped_orders,
            "delivered_orders": delivered_orders,
            "cancelled_orders": cancelled_orders,
            "current_filter": status,
            "current_product_id": None,
        },
    )


@router.get("/api/admin/orders/{order_id}")
def api_get_order_details(order_id: int, request: Request, db: Session = Depends(get_db)):
    """API to get order details"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    
    return JSONResponse({
        "id": order.id,
        "order_number": order.order_number,
        "customer_name": order.customer_name,
        "phone": order.phone,
        "address": order.address,
        "city": order.city,
        "state": order.state,
        "pincode": order.pincode,
        "status": order.status,
        "tracking_id": order.tracking_id,
        "total_amount": order.total_amount,
        "payment_method": order.payment_method,
        "payment_status": order.payment_status,
        "return_status": order.return_status,
        "created_at": order.created_at.isoformat() if order.created_at else None,
        "items": [{
            "product_name": item.product_name,
            "size": item.size,
            "quantity": item.quantity,
            "unit_price": item.unit_price
        } for item in order.items]
    })


@router.post("/api/admin/orders/{order_id}/status")
def api_update_order_status(
    order_id: int,
    request: Request,
    status: str = Form(...),
    tracking_id: str = Form(None),
    db: Session = Depends(get_db)
):
    """API to update order status"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    
    valid_statuses = ["Processing", "Packed", "Shipped", "Out for Delivery", "Delivered", "Cancelled", "Returned"]
    if status not in valid_statuses:
        raise HTTPException(status_code=400, detail="Invalid status")
    
    order.status = status
    if tracking_id:
        order.tracking_id = tracking_id
    
    db.commit()
    
    return JSONResponse({
        "success": True,
        "message": f"Order status updated to {status}"
    })


@router.get("/admin/payments", response_class=HTMLResponse)
def admin_payments(request: Request, db: Session = Depends(get_db)):
    """Payments Page"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)
    
    orders = db.query(Order).order_by(Order.created_at.desc()).all()
    
    # Calculate payment statistics
    paid_statuses = {"Paid", "Completed"}
    cod_methods = {"COD", "Cash on Delivery"}
    total_revenue = sum(o.total_amount for o in orders if o.payment_status in paid_statuses)
    pending_amount = sum(o.total_amount for o in orders if o.payment_status == "Pending")
    cod_orders = len([o for o in orders if o.payment_method in cod_methods])
    online_orders = len([o for o in orders if o.payment_method not in cod_methods])
    
    # Payment method breakdown
    method_totals = {}
    for o in orders:
        method = o.payment_method
        if method not in method_totals:
            method_totals[method] = {"count": 0, "amount": 0}
        method_totals[method]["count"] += 1
        if o.payment_status in paid_statuses:
            method_totals[method]["amount"] += o.total_amount
    
    return templates.TemplateResponse(
        "admin_payments.html",
        {
            "request": request,
            "user": user,
            "orders": orders,
            "total_revenue": total_revenue,
            "pending_amount": pending_amount,
            "cod_orders": cod_orders,
            "online_orders": online_orders,
            "method_totals": method_totals,
            "current_product_id": None,
        },
    )


@router.post("/api/admin/payments/{order_id}/verify")
def api_verify_payment(
    order_id: int,
    request: Request,
    payment_reference: str = Form(...),
    db: Session = Depends(get_db)
):
    """API to verify payment"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    
    order.payment_status = "Completed"
    order.payment_reference = payment_reference
    db.commit()
    
    return JSONResponse({
        "success": True,
        "message": "Payment verified successfully"
    })


@router.get("/admin/shipping", response_class=HTMLResponse)
def admin_shipping(request: Request, db: Session = Depends(get_db)):
    """Shipping Management Page"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)
    
    # Get orders that need shipping
    orders = db.query(Order).filter(
        Order.status.in_(["Processing", "Shipped", "Delivered"])
    ).order_by(Order.created_at.desc()).all()
    
    # Calculate statistics
    to_ship = len([o for o in orders if o.status == "Processing"])
    in_transit = len([o for o in orders if o.status == "Shipped"])
    delivered = len([o for o in orders if o.status == "Delivered"])
    
    return templates.TemplateResponse(
        "admin_shipping.html",
        {
            "request": request,
            "user": user,
            "orders": orders,
            "to_ship": to_ship,
            "in_transit": in_transit,
            "delivered": delivered,
            "current_product_id": None,
        },
    )


@router.post("/api/admin/shipping/{order_id}/ship")
def api_ship_order(
    order_id: int,
    request: Request,
    tracking_id: str = Form(...),
    carrier: str = Form("Standard"),
    db: Session = Depends(get_db)
):
    """API to mark order as shipped"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    
    order.status = "Shipped"
    order.tracking_id = tracking_id
    db.commit()
    
    return JSONResponse({
        "success": True,
        "message": "Order marked as shipped",
        "tracking_id": tracking_id
    })


@router.get("/admin", response_class=HTMLResponse)
def admin_panel(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)

    overview = admin_dashboard_service.get_overview(db)
    products = overview["products"]
    orders = overview["orders"]

    metrics = mongo_service.get_dashboard_metrics()

    revenue = (
        db.query(func.coalesce(func.sum(Order.total_amount), 0.0))
        .filter(Order.payment_status.in_(["Paid", "Pending"]))
        .scalar()
        or 0.0
    )
    total_orders = db.query(func.count(Order.id)).scalar() or 0

    return templates.TemplateResponse(
        "admin/dashboard.html",
        {
            "request": request,
            "user": user,
            "products": products,
            "orders": orders,
            "metrics": metrics,
            "revenue": revenue,
            "total_orders": total_orders,
            "dashboard_cards": overview["cards"],
            "dashboard_orders": overview["recent_orders"],
            "dashboard_activities": overview["recent_activities"],
            "dashboard_charts_json": json.dumps(overview["charts"], default=str),
            "low_stock": overview["low_stock"],
            "admin_email": settings.admin_email,
            "admin_password": settings.admin_password,
            "current_product_id": None,
        },
    )


@router.post("/admin/product/add")
def add_product(
    request: Request,
    sku: str = Form(...),
    name: str = Form(...),
    category: str = Form(...),
    description: str = Form(...),
    price: float = Form(...),
    stock: int = Form(...),
    image: str = Form(...),
    sizes: str = Form(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)

    db.add(
        Product(
            sku=sku,
            name=name,
            category=category,
            description=description,
            price=price,
            stock=stock,
            image=image,
            image_url=image,
            sizes=sizes,
        )
    )
    db.commit()
    return RedirectResponse(url="/admin", status_code=302)


@router.post("/admin/product/{product_id}/edit")
def edit_product(
    request: Request,
    product_id: int,
    price: float = Form(...),
    stock: int = Form(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)

    product = db.query(Product).filter(Product.id == product_id).first()
    if product:
        product.price = price
        product.stock = stock
        db.commit()

    return RedirectResponse(url="/admin", status_code=302)


@router.post("/admin/order/{order_id}/status")
def update_order_status(request: Request, order_id: int, status: str = Form(...), db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)

    order = db.query(Order).filter(Order.id == order_id).first()
    if order:
        order.status = status
        if status == "Delivered" and order.payment_method == "COD":
            order.payment_status = "Paid"
        db.commit()

    return RedirectResponse(url="/admin", status_code=302)

@router.post("/admin/order/{order_id}/approve-return")
def approve_return(request: Request, order_id: int, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)

    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    if order.return_status == "Return Requested":
        order.return_status = "Return Approved"
        db.commit()

    return RedirectResponse(url="/admin", status_code=302)

@router.post("/admin/order/{order_id}/complete-return")
def complete_return(request: Request, order_id: int, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)

    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    if order.return_status == "Return Approved":
        order.return_status = "Returned"
        order.status = "Returned"
        if order.payment_method == "Online" and order.payment_status == "Paid":
            order.payment_status = "Refunded"
        db.commit()

    return RedirectResponse(url="/admin", status_code=302)

@router.post("/admin/upload-kb")
def upload_knowledge_file(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)

    content = file.file.read().decode("utf-8", errors="ignore")
    file_path = KB_DIR / file.filename.replace(" ", "_")
    file_path.write_text(content, encoding="utf-8")
    rag_service.ingest_knowledge_files()

    return RedirectResponse(url="/admin", status_code=302)


# ==================== USER MANAGEMENT API ====================

@router.get("/api/admin/users")
def get_all_users(request: Request, db: Session = Depends(get_db)):
    """Get all users with roles and activity"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    users = user_management_service.get_all_users_with_roles(db)
    return JSONResponse({"users": users})


@router.get("/api/admin/users/{user_id}/activity")
def get_user_activity_admin(user_id: int, request: Request, days: int = 30, db: Session = Depends(get_db)):
    """Get detailed user activity for admin"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    activity = user_management_service.get_user_activity(db, user_id, days)
    return JSONResponse(activity)


@router.get("/api/admin/users/suspicious")
def get_suspicious_users(request: Request, db: Session = Depends(get_db)):
    """Detect suspicious user behavior"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    suspicious = user_management_service.detect_suspicious_users(db)
    return JSONResponse({"suspicious_users": suspicious})


@router.get("/api/admin/audit-logs")
def get_audit_logs(request: Request, user_id: int = None, entity_type: str = None, 
                   limit: int = 100, db: Session = Depends(get_db)):
    """Get audit logs"""
    admin = get_current_user(request, db)
    if not admin or not admin.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    
    logs = user_management_service.get_audit_logs(db, user_id, entity_type, limit)
    return JSONResponse({"logs": logs})


# ==================== ADMIN PAGES ====================

@router.get("/admin/users", response_class=HTMLResponse)
def admin_user_management(request: Request, db: Session = Depends(get_db)):
    """User Management page"""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)
    
    return templates.TemplateResponse(
        "admin_user_management.html",
        {
            "request": request,
            "user": user,
            "current_product_id": None,
        },
    )


# ADMIN AI AGENT ROUTES
# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@router.get("/admin/ai-agent", response_class=HTMLResponse)
def admin_ai_agent_page(request: Request, db: Session = Depends(get_db)):
    """Admin AI Agent chatbot page."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        return RedirectResponse(url="/login", status_code=302)
    
    return templates.TemplateResponse(
        "admin_ai_agent.html",
        {
            "request": request,
            "user": user,
            "current_product_id": None,
        },
    )


@router.post("/api/admin/ai-agent/ask")
def api_admin_ai_agent_ask(request: Request, payload: dict = Body(...), db: Session = Depends(get_db)):
    """Ask the Admin AI Agent a database-backed operational question."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        result = admin_retail_ai_agent.ask(
            db=db,
            admin_id=user.id,
            question=payload.get("question") or payload.get("message") or "",
            history=payload.get("history") or [],
            llm_service=llm_service,
        )
        return JSONResponse(result)
    except AgentInputError as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=400)
    except Exception:
        logger.exception("Admin AI agent ask failed")
        return JSONResponse({"success": False, "error": "Admin AI agent failed"}, status_code=500)


@router.get("/api/admin/ai-agent/history")
def api_admin_ai_agent_history(request: Request, search: str = "", limit: int = 50, db: Session = Depends(get_db)):
    """Return persisted Admin AI Agent chat history."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    history = admin_retail_ai_agent.get_history(db, user.id, search=search, limit=limit)
    return JSONResponse({"success": True, "history": history})


@router.delete("/api/admin/ai-agent/history")
def api_admin_ai_agent_delete_history(request: Request, db: Session = Depends(get_db)):
    """Delete persisted Admin AI Agent chat history."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    deleted = admin_retail_ai_agent.delete_history(db, user.id)
    return JSONResponse({"success": True, "deleted": deleted})


@router.get("/api/admin/ai-health")
def api_ai_health_check(
    request: Request,
    test_connection: bool = False,
    db: Session = Depends(get_db),
):
    """Health check for the Admin and Customer AI chatbot services."""
    user = get_current_user(request, db)
    if not user or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")

    health_status = {
        "timestamp": datetime.utcnow().isoformat(),
        "services": {}
    }

    llm_status = llm_service.get_status()
    health_status["services"]["llm_service"] = {
        "initialized": True,
        "available": llm_status.get("available", False),
        "provider": llm_status.get("provider"),
        "azure_configured": llm_status.get("azure_configured", False),
        "deployment": llm_status.get("deployment"),
        "model": llm_status.get("model"),
    }
    if test_connection:
        connection_result = llm_service.test_connection()
        health_status["services"]["llm_service"]["connection_test"] = {
            "success": bool(connection_result.get("success")),
            "provider": connection_result.get("provider"),
            "model": connection_result.get("model"),
            "error_type": connection_result.get("error_type"),
        }

    health_status["services"]["admin_ai_agent"] = {
        "initialized": True,
        "chat_history": "database",
        "data_source": "sqlite",
    }
    health_status["services"]["customer_ai_agent"] = {
        "initialized": True,
        "chat_history": "database",
        "data_source": "sqlite",
    }

    return JSONResponse(health_status)


def mount_routes(app: FastAPI):
    app.include_router(export_router)
    app.include_router(router)
