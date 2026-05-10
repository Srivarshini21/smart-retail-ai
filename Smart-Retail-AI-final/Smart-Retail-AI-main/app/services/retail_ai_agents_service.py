from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from statistics import mean
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session, selectinload

from app.models import (
    AdminChatMessage,
    CartItem,
    CustomerChatMessage,
    Order,
    OrderItem,
    Product,
    Review,
    User,
)
from app.services.anomaly_detection_service import anomaly_detection_service
from app.services.order_forecast_service import order_forecast_service


logger = logging.getLogger(__name__)

MAX_QUESTION_LENGTH = 1200
LOW_STOCK_THRESHOLD = 12
REVENUE_EXCLUDED_STATUSES = {"cancelled", "returned", "fraud"}


class AgentInputError(ValueError):
    """Raised when a chat request is not safe to process."""


def sanitize_question(question: str) -> str:
    cleaned = re.sub(r"\s+", " ", (question or "").strip())
    if not cleaned:
        raise AgentInputError("Question is required")
    if len(cleaned) > MAX_QUESTION_LENGTH:
        raise AgentInputError(f"Question must be {MAX_QUESTION_LENGTH} characters or fewer")
    return cleaned


def money(value: Any) -> str:
    try:
        return f"Rs {float(value or 0):,.0f}"
    except (TypeError, ValueError):
        return "Rs 0"


def iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def contains_any(text: str, terms: Sequence[str]) -> bool:
    return any(term in text for term in terms)


class RetailAgentDataMixin:
    stop_words = {
        "a",
        "an",
        "and",
        "are",
        "best",
        "for",
        "give",
        "have",
        "help",
        "me",
        "my",
        "of",
        "on",
        "please",
        "products",
        "product",
        "show",
        "suggest",
        "recommend",
        "the",
        "to",
        "under",
        "with",
    }

    category_aliases = {
        "accessory": "Accessories",
        "accessories": "Accessories",
        "bag": "Accessories",
        "belt": "Accessories",
        "dress": "Fashion",
        "dresses": "Fashion",
        "earbuds": "Electronics",
        "electronics": "Electronics",
        "fashion": "Fashion",
        "grocery": "Grocery",
        "groceries": "Grocery",
        "headphone": "Electronics",
        "home": "Home & Living",
        "hoodie": "Fashion",
        "iphone": "Electronics",
        "jeans": "Fashion",
        "kids": "Kids Wear",
        "kurta": "Fashion",
        "laptop": "Electronics",
        "mobile": "Electronics",
        "mouse": "Electronics",
        "phone": "Electronics",
        "shirt": "Fashion",
        "shirts": "Fashion",
        "shoe": "Footwear",
        "shoes": "Footwear",
        "skin": "Skin Care",
        "skincare": "Skin Care",
        "sneaker": "Footwear",
        "sneakers": "Footwear",
        "sports": "Sports",
        "tshirt": "Fashion",
        "watch": "Watches",
        "watches": "Watches",
    }

    def serialize_chat(self, chat: AdminChatMessage | CustomerChatMessage) -> Dict[str, Any]:
        return {
            "id": chat.id,
            "question": chat.question,
            "answer": chat.answer,
            "created_at": iso(chat.created_at),
        }

    def rating_lookup(self, db: Session, product_ids: Sequence[int]) -> Dict[int, Dict[str, Any]]:
        ids = [int(product_id) for product_id in product_ids if product_id]
        if not ids:
            return {}

        rows = (
            db.query(
                Review.product_id,
                func.avg(Review.rating).label("rating"),
                func.count(Review.id).label("review_count"),
            )
            .filter(Review.product_id.in_(ids))
            .group_by(Review.product_id)
            .all()
        )
        return {
            int(row.product_id): {
                "rating": round(float(row.rating or 0), 1),
                "review_count": int(row.review_count or 0),
                "rating_source": "reviews",
            }
            for row in rows
        }

    def fallback_rating(self, product: Product) -> float:
        return round(4.1 + ((product.id or 1) % 9) / 10, 1)

    def serialize_product(
        self,
        product: Product,
        rating_data: Optional[Dict[int, Dict[str, Any]]] = None,
        reason: Optional[str] = None,
        score: Optional[float] = None,
    ) -> Dict[str, Any]:
        rating_info = (rating_data or {}).get(product.id, {})
        rating = rating_info.get("rating")
        return {
            "id": product.id,
            "sku": product.sku,
            "name": product.name,
            "category": product.category,
            "description": product.description,
            "price": float(product.price or 0),
            "stock": int(product.stock or 0),
            "image": product.image_url or product.image,
            "rating": rating if rating is not None else self.fallback_rating(product),
            "review_count": int(rating_info.get("review_count") or 0),
            "rating_source": rating_info.get("rating_source") or "catalog_score",
            "reason": reason,
            "score": round(float(score), 2) if score is not None else None,
            "url": f"/product/{product.id}",
        }

    def serialize_products(self, db: Session, products: Sequence[Product], reason: Optional[str] = None) -> List[Dict[str, Any]]:
        rating_data = self.rating_lookup(db, [product.id for product in products])
        return [self.serialize_product(product, rating_data, reason=reason) for product in products]

    def daily_velocity(self, db: Session, product_id: int, days: int = 30) -> float:
        since = datetime.utcnow() - timedelta(days=days)
        units = (
            db.query(func.coalesce(func.sum(OrderItem.quantity), 0))
            .join(Order, Order.id == OrderItem.order_id)
            .filter(
                OrderItem.product_id == product_id,
                Order.created_at >= since,
                ~func.lower(Order.status).in_(list(REVENUE_EXCLUDED_STATUSES)),
            )
            .scalar()
            or 0
        )
        return float(units) / max(days, 1)

    def extract_price_limit(self, question: str) -> Optional[float]:
        cleaned = question.lower().replace(",", "").replace("rs", " ").replace("inr", " ")
        cleaned = cleaned.replace("₹", " ")
        patterns = [
            r"(?:under|below|less than|upto|up to|<=)\s*(\d+(?:\.\d+)?)",
            r"(\d+(?:\.\d+)?)\s*(?:or less|max|maximum)",
        ]
        for pattern in patterns:
            match = re.search(pattern, cleaned)
            if match:
                return float(match.group(1))
        return None

    def extract_category(self, db: Session, question: str) -> Optional[str]:
        q = question.lower()
        categories = [row[0] for row in db.query(Product.category).distinct().all() if row[0]]
        for category in sorted(categories, key=len, reverse=True):
            if category.lower() in q:
                return category
        for alias, category in self.category_aliases.items():
            if re.search(rf"\b{re.escape(alias)}\b", q):
                return category
        return None

    def tokenize(self, question: str) -> List[str]:
        normalized = question.lower().replace("₹", " ")
        tokens = re.findall(r"[a-z0-9]+", normalized)
        clean_tokens = []
        for token in tokens:
            if token in self.stop_words:
                continue
            if token.isdigit():
                continue
            clean_tokens.append(token)
            if len(token) > 3 and token.endswith("s"):
                clean_tokens.append(token[:-1])
        return clean_tokens

    def search_products(
        self,
        db: Session,
        question: str,
        limit: int = 6,
        category: Optional[str] = None,
        max_price: Optional[float] = None,
    ) -> Tuple[List[Product], Dict[str, Any]]:
        selected_category = category or self.extract_category(db, question)
        price_limit = max_price if max_price is not None else self.extract_price_limit(question)
        tokens = self.tokenize(question)
        products = db.query(Product).filter(Product.stock > 0).all()
        scored: List[Tuple[float, Product]] = []
        exact_token_match = False

        for product in products:
            if selected_category and product.category.lower() != selected_category.lower():
                continue
            if price_limit is not None and float(product.price or 0) > price_limit:
                continue

            haystack = f"{product.name} {product.category} {product.description} {product.sku}".lower()
            score = 0.0
            if not tokens:
                score = 1.0
            for token in tokens:
                if token in product.name.lower():
                    score += 7
                    exact_token_match = True
                if token in product.category.lower():
                    score += 4
                    exact_token_match = True
                if token in product.description.lower():
                    score += 3
                    exact_token_match = True
                if token in haystack:
                    score += 1

            if selected_category:
                score += 2
            if price_limit is not None:
                score += max(0.2, 1 - (float(product.price or 0) / max(price_limit, 1)))

            if score > 0:
                scored.append((score, product))

        if not scored and selected_category:
            fallback = (
                db.query(Product)
                .filter(Product.stock > 0, Product.category == selected_category)
                .order_by(Product.stock.desc(), Product.created_at.desc())
                .limit(limit)
                .all()
            )
            return fallback, {
                "category": selected_category,
                "price_limit": price_limit,
                "exact_match": False,
                "fallback_category": True,
            }

        rating_data = self.rating_lookup(db, [product.id for _, product in scored])
        scored.sort(
            key=lambda item: (
                -item[0],
                -float(rating_data.get(item[1].id, {}).get("rating") or self.fallback_rating(item[1])),
                float(item[1].price or 0),
                item[1].name,
            )
        )
        return [product for _, product in scored[:limit]], {
            "category": selected_category,
            "price_limit": price_limit,
            "exact_match": exact_token_match,
            "fallback_category": False,
        }

    def recent_chat_context(self, rows: Sequence[AdminChatMessage | CustomerChatMessage]) -> List[Dict[str, str]]:
        return [
            {"role": "user", "content": row.question}
            for row in reversed(rows)
        ] + [
            {"role": "assistant", "content": row.answer}
            for row in reversed(rows)
        ]


class AdminRetailAIAgent(RetailAgentDataMixin):
    suggestions = [
        "Which products are selling most?",
        "Show low stock products",
        "Which category generated highest revenue?",
        "Why did sales decrease this week?",
        "Show anomaly detected products",
        "Which products have negative reviews?",
        "What are the next 7-day forecast trends?",
        "Suggest inventory and pricing actions",
    ]

    def ask(
        self,
        db: Session,
        admin_id: int,
        question: str,
        history: Optional[List[Dict[str, str]]] = None,
        llm_service: Any = None,
    ) -> Dict[str, Any]:
        cleaned = sanitize_question(question)
        try:
            deterministic = self.answer_from_database(db, cleaned)
            response = deterministic["response"]
            ai_available = bool(llm_service and llm_service.is_available())
            model = None

            if ai_available:
                ai_response = self.try_llm(llm_service, cleaned, history or [], deterministic)
                if ai_response.get("success") and ai_response.get("response"):
                    response = ai_response["response"].strip()
                    model = ai_response.get("model")

            chat = AdminChatMessage(admin_id=admin_id, question=cleaned, answer=response)
            db.add(chat)
            db.commit()
            db.refresh(chat)

            return {
                "success": True,
                "agent_type": "admin",
                "agent_used": deterministic.get("agent_used", "admin_retail_agent"),
                "response": response,
                "question": cleaned,
                "chat": self.serialize_chat(chat),
                "chat_id": chat.id,
                "created_at": iso(chat.created_at),
                "ai_available": ai_available,
                "fallback": not bool(model),
                "model": model,
                "data_source": "SQLite",
                "insights": deterministic.get("insights", []),
                "metrics": deterministic.get("metrics", {}),
                "products": deterministic.get("products", []),
                "suggestions": self.suggestions,
            }
        except AgentInputError:
            raise
        except Exception:
            db.rollback()
            logger.exception("Admin AI agent failed")
            raise

    def answer_from_database(self, db: Session, question: str) -> Dict[str, Any]:
        q = question.lower()
        if contains_any(q, ["why", "decrease", "decline", "drop", "down"]) and contains_any(q, ["sale", "revenue", "order"]):
            return self.sales_decrease_analysis(db)
        if contains_any(q, ["forecast", "predict", "next 7", "next week", "trend"]):
            return self.forecast_answer(db)
        if contains_any(q, ["anomaly", "anomalies", "fraud", "unusual", "detected"]):
            return self.anomaly_answer(db)
        if contains_any(q, ["negative", "sentiment", "review", "rating"]):
            return self.sentiment_answer(db)
        if contains_any(q, ["category"]) and contains_any(q, ["revenue", "sales", "generated", "highest"]):
            return self.category_revenue_answer(db)
        if contains_any(q, ["stock", "inventory", "reorder", "shortage", "out of stock", "low"]):
            return self.low_stock_answer(db)
        if contains_any(q, ["recommend", "pricing", "action", "promote", "discount"]):
            return self.recommendation_answer(db)
        if contains_any(q, ["top", "selling", "seller", "sold", "most", "best product"]):
            return self.top_products_answer(db)
        if contains_any(q, ["sales", "revenue", "orders", "business", "summary"]):
            return self.sales_summary_answer(db)
        return self.executive_snapshot(db)

    def get_history(self, db: Session, admin_id: int, search: str = "", limit: int = 50) -> List[Dict[str, Any]]:
        limit = min(max(int(limit or 50), 1), 200)
        query = db.query(AdminChatMessage).filter(AdminChatMessage.admin_id == admin_id)
        if search:
            term = f"%{search.strip()}%"
            query = query.filter(or_(AdminChatMessage.question.ilike(term), AdminChatMessage.answer.ilike(term)))
        rows = query.order_by(AdminChatMessage.created_at.desc()).limit(limit).all()
        return [self.serialize_chat(row) for row in rows]

    def delete_history(self, db: Session, admin_id: int) -> int:
        deleted = db.query(AdminChatMessage).filter(AdminChatMessage.admin_id == admin_id).delete(synchronize_session=False)
        db.commit()
        return int(deleted or 0)

    def top_products_answer(self, db: Session) -> Dict[str, Any]:
        top = self.top_products(db, days=30, limit=8)
        if not top:
            return {
                "agent_used": "sales_agent",
                "response": "I do not see item-level order history yet, so I cannot rank top sellers from real sales data.",
                "insights": ["No order item rows were available for top product ranking."],
                "products": [],
            }

        lines = ["Top-selling products from the last 30 days:"]
        for index, item in enumerate(top[:6], start=1):
            lines.append(
                f"{index}. {item['name']} - {item['units']} units, {money(item['revenue'])} revenue, stock {item['stock']}."
            )
        leader = top[0]
        insights = [
            f"{leader['name']} leads recent sales with {leader['units']} units.",
            "Check stock on top sellers before running deeper promotions.",
        ]
        return {
            "agent_used": "sales_agent",
            "response": "\n".join(lines),
            "insights": insights,
            "metrics": {"top_products": top},
            "products": self.serialize_products(db, [item["product"] for item in top[:6]], reason="Top seller"),
        }

    def low_stock_answer(self, db: Session) -> Dict[str, Any]:
        products = (
            db.query(Product)
            .filter(Product.stock <= LOW_STOCK_THRESHOLD)
            .order_by(Product.stock.asc(), Product.created_at.desc())
            .limit(12)
            .all()
        )
        if not products:
            return {
                "agent_used": "inventory_agent",
                "response": f"No products are at or below the low-stock threshold of {LOW_STOCK_THRESHOLD} units.",
                "insights": ["Inventory is currently above the configured low-stock watch threshold."],
                "products": [],
            }

        lines = ["Low-stock products that need attention:"]
        reorder_count = 0
        for product in products[:8]:
            velocity = self.daily_velocity(db, product.id)
            reorder_units = max(10, int(round(velocity * 28)) - int(product.stock or 0))
            if reorder_units > 0:
                reorder_count += 1
            lines.append(
                f"- {product.name} ({product.sku}) has {product.stock} units left; velocity {velocity:.2f}/day; suggested reorder {max(10, reorder_units)} units."
            )
        return {
            "agent_used": "inventory_agent",
            "response": "\n".join(lines),
            "insights": [
                f"{len(products)} products are low on stock.",
                f"{reorder_count} products have enough recent demand to justify immediate replenishment.",
            ],
            "metrics": {"low_stock_count": len(products)},
            "products": self.serialize_products(db, products[:6], reason="Low stock"),
        }

    def category_revenue_answer(self, db: Session) -> Dict[str, Any]:
        rows = (
            db.query(
                Product.category.label("category"),
                func.coalesce(func.sum(OrderItem.quantity), 0).label("units"),
                func.coalesce(func.sum(OrderItem.quantity * OrderItem.unit_price), 0).label("revenue"),
                func.count(func.distinct(Order.id)).label("orders"),
            )
            .join(OrderItem, Product.id == OrderItem.product_id)
            .join(Order, Order.id == OrderItem.order_id)
            .filter(~func.lower(Order.status).in_(list(REVENUE_EXCLUDED_STATUSES)))
            .group_by(Product.category)
            .order_by(func.coalesce(func.sum(OrderItem.quantity * OrderItem.unit_price), 0).desc())
            .limit(8)
            .all()
        )
        if not rows:
            return {
                "agent_used": "sales_agent",
                "response": "No completed revenue data is available by category yet.",
                "insights": ["Category ranking needs order item revenue history."],
            }

        lines = ["Category revenue ranking from real order items:"]
        metrics = []
        for index, row in enumerate(rows, start=1):
            item = {
                "category": row.category,
                "units": int(row.units or 0),
                "revenue": round(float(row.revenue or 0), 2),
                "orders": int(row.orders or 0),
            }
            metrics.append(item)
            lines.append(f"{index}. {row.category}: {money(row.revenue)} revenue from {int(row.units or 0)} units.")
        return {
            "agent_used": "sales_agent",
            "response": "\n".join(lines),
            "insights": [f"{rows[0].category} is the highest-revenue category at {money(rows[0].revenue)}."],
            "metrics": {"categories": metrics},
        }

    def forecast_answer(self, db: Session) -> Dict[str, Any]:
        records = order_forecast_service.get_forecast_data(db)
        forecast = order_forecast_service.moving_average_forecast(records, horizon=7)
        summary = order_forecast_service.summarize(records)
        if not forecast:
            return {
                "agent_used": "forecast_agent",
                "response": "I need at least one order history point before generating a 7-day forecast.",
                "insights": ["Forecasting is waiting for order history."],
            }

        lines = [
            f"Next 7-day forecast: {summary['forecastedNext7Days']} orders expected with an average daily historical revenue of {money(summary['averageDailySales'])}.",
            f"Recent weekly revenue direction is {summary['salesGrowth']['direction']} at {summary['salesGrowth']['percent']}%.",
        ]
        for item in forecast[:7]:
            lines.append(f"- {item['date']}: {item['forecastOrders']} orders, {money(item['forecastRevenue'])}.")
        return {
            "agent_used": "forecast_agent",
            "response": "\n".join(lines),
            "insights": [
                f"Forecast is based on {summary['recordCount']} daily order-history points.",
                "Use the forecast to align staffing, replenishment, and promotion timing.",
            ],
            "metrics": {"summary": summary, "forecast": forecast},
        }

    def anomaly_answer(self, db: Session) -> Dict[str, Any]:
        try:
            summary = anomaly_detection_service.get_summary(db, period="30d")
            products = anomaly_detection_service.get_product_anomalies(db, period="30d").get("anomalies", [])
        except Exception as exc:
            logger.exception("Admin anomaly answer failed")
            return {
                "agent_used": "anomaly_agent",
                "response": f"Anomaly detection could not be completed right now: {exc}",
                "insights": ["Check anomaly service logs for the detailed error."],
            }

        cards = summary.get("summary", {})
        lines = [
            "Anomaly detection snapshot for the last 30 days:",
            f"- Total anomalies: {cards.get('total_anomalies', 0)}",
            f"- Revenue risk alerts: {cards.get('revenue_risk_alerts', 0)}",
            f"- Suspicious activity alerts: {cards.get('suspicious_activity_alerts', 0)}",
            f"- High-risk products: {cards.get('high_risk_products', 0)}",
        ]
        if products:
            lines.append("Product anomaly highlights:")
            for item in products[:5]:
                lines.append(f"- {item.get('product_name')}: {item.get('title')} ({item.get('severity')}).")
        else:
            lines.append("No product-level anomaly highlights are active in the selected window.")
        return {
            "agent_used": "anomaly_agent",
            "response": "\n".join(lines),
            "insights": summary.get("insights", [])[:4],
            "metrics": {"summary": cards, "product_anomalies": products[:8]},
        }

    def sentiment_answer(self, db: Session) -> Dict[str, Any]:
        rows = (
            db.query(
                Product.id,
                Product.name,
                Product.category,
                func.count(Review.id).label("review_count"),
                func.avg(Review.rating).label("avg_rating"),
                func.sum(case((func.lower(Review.sentiment_label) == "negative", 1), else_=0)).label("negative_reviews"),
            )
            .join(Review, Review.product_id == Product.id)
            .group_by(Product.id)
            .having(
                (func.sum(case((func.lower(Review.sentiment_label) == "negative", 1), else_=0)) > 0)
                | (func.avg(Review.rating) <= 2.5)
            )
            .order_by(func.avg(Review.rating).asc(), func.count(Review.id).desc())
            .limit(8)
            .all()
        )
        totals = (
            db.query(Review.sentiment_label, func.count(Review.id))
            .group_by(Review.sentiment_label)
            .all()
        )
        sentiment_counts = {str(label or "Neutral"): int(count or 0) for label, count in totals}

        if not rows:
            if sentiment_counts:
                response = "I do not see products with negative review concentration right now. Current review sentiment counts: "
                response += ", ".join(f"{label}: {count}" for label, count in sentiment_counts.items())
            else:
                response = "No customer reviews are available yet, so negative-review analysis has no data to evaluate."
            return {
                "agent_used": "sentiment_agent",
                "response": response,
                "insights": ["Review sentiment is read from the SQLite reviews table."],
                "metrics": {"sentiment_counts": sentiment_counts},
            }

        lines = ["Products with negative or low-rating review signals:"]
        for row in rows:
            lines.append(
                f"- {row.name} ({row.category}): avg rating {float(row.avg_rating or 0):.1f}, negative reviews {int(row.negative_reviews or 0)} of {int(row.review_count or 0)}."
            )
        return {
            "agent_used": "sentiment_agent",
            "response": "\n".join(lines),
            "insights": [
                "Prioritize follow-up on products with both low average rating and negative sentiment.",
                "Use review text to decide whether the issue is quality, delivery, sizing, or expectation mismatch.",
            ],
            "metrics": {"sentiment_counts": sentiment_counts},
        }

    def sales_summary_answer(self, db: Session) -> Dict[str, Any]:
        snapshot = self.sales_snapshot(db)
        top = self.top_products(db, days=30, limit=3)
        lines = [
            f"Store sales snapshot: {snapshot['total_orders']} total orders and {money(snapshot['total_revenue'])} active revenue.",
            f"Today: {snapshot['today_orders']} orders, {money(snapshot['today_revenue'])}.",
            f"Last 7 days: {snapshot['current_7_orders']} orders, {money(snapshot['current_7_revenue'])}; previous 7 days: {snapshot['previous_7_orders']} orders, {money(snapshot['previous_7_revenue'])}.",
            f"Revenue growth: {snapshot['growth_percent']}% ({snapshot['growth_direction']}).",
        ]
        if top:
            lines.append("Top sellers to watch: " + ", ".join(f"{item['name']} ({item['units']} units)" for item in top))
        return {
            "agent_used": "sales_agent",
            "response": "\n".join(lines),
            "insights": [
                "Revenue excludes cancelled, returned, and fraud-marked orders.",
                "Compare sales movement with inventory and anomaly signals before changing promotions.",
            ],
            "metrics": snapshot,
            "products": self.serialize_products(db, [item["product"] for item in top], reason="Sales contributor"),
        }

    def sales_decrease_analysis(self, db: Session) -> Dict[str, Any]:
        snapshot = self.sales_snapshot(db)
        low_stock = (
            db.query(Product)
            .filter(Product.stock <= LOW_STOCK_THRESHOLD)
            .order_by(Product.stock.asc())
            .limit(5)
            .all()
        )
        cancelled_current = snapshot["current_7_cancelled"]
        cancelled_previous = snapshot["previous_7_cancelled"]
        aov_current = snapshot["current_7_revenue"] / max(snapshot["current_7_orders"], 1)
        aov_previous = snapshot["previous_7_revenue"] / max(snapshot["previous_7_orders"], 1)

        lines = [
            f"Current 7-day revenue is {money(snapshot['current_7_revenue'])} versus {money(snapshot['previous_7_revenue'])} in the previous 7 days.",
            f"That is a {snapshot['growth_percent']}% movement, direction: {snapshot['growth_direction']}.",
        ]

        reasons = []
        if snapshot["current_7_orders"] < snapshot["previous_7_orders"]:
            reasons.append(
                f"Order volume fell from {snapshot['previous_7_orders']} to {snapshot['current_7_orders']} orders."
            )
        if aov_current < aov_previous:
            reasons.append(f"Average order value fell from {money(aov_previous)} to {money(aov_current)}.")
        if cancelled_current > cancelled_previous:
            reasons.append(f"Cancelled/returned orders increased from {cancelled_previous} to {cancelled_current}.")
        if low_stock:
            reasons.append(
                "Low-stock products may be limiting conversion: "
                + ", ".join(f"{product.name} ({product.stock} left)" for product in low_stock[:3])
                + "."
            )

        if not reasons:
            reasons.append("No single operational driver stands out; the latest movement appears broad rather than concentrated.")

        lines.append("Likely drivers from live data:")
        lines.extend(f"- {reason}" for reason in reasons)
        lines.append("Recommended action: protect stock on top movers, review cancellation reasons, and compare campaign traffic for the same period.")
        return {
            "agent_used": "sales_agent",
            "response": "\n".join(lines),
            "insights": reasons[:4],
            "metrics": snapshot,
            "products": self.serialize_products(db, low_stock[:4], reason="Possible stock constraint"),
        }

    def recommendation_answer(self, db: Session) -> Dict[str, Any]:
        low_stock = (
            db.query(Product)
            .filter(Product.stock <= LOW_STOCK_THRESHOLD)
            .order_by(Product.stock.asc())
            .limit(5)
            .all()
        )
        promo_candidates = []
        for product in db.query(Product).filter(Product.stock >= 35).order_by(Product.stock.desc()).limit(20).all():
            if self.daily_velocity(db, product.id) < 0.15:
                promo_candidates.append(product)
            if len(promo_candidates) >= 5:
                break
        top = self.top_products(db, days=30, limit=3)

        lines = ["Recommended retail actions from the shared ecommerce intelligence layer:"]
        if low_stock:
            lines.append("Inventory: reorder " + ", ".join(f"{product.name} ({product.stock} left)" for product in low_stock[:3]) + ".")
        if promo_candidates:
            lines.append("Promotions: use 8-12% limited campaigns for " + ", ".join(product.name for product in promo_candidates[:3]) + ".")
        if top:
            lines.append("Merchandising: feature " + ", ".join(item["name"] for item in top) + " in hero and recommendation blocks.")
        if not low_stock and not promo_candidates and not top:
            lines.append("No strong recommendation signal yet; wait for more order and inventory movement.")

        return {
            "agent_used": "recommendation_agent",
            "response": "\n".join(lines),
            "insights": [
                "Actions combine inventory position, recent sales velocity, and merchandising opportunity.",
                "Avoid discounting low-stock products until replenishment is confirmed.",
            ],
            "products": self.serialize_products(db, (low_stock + promo_candidates)[:6], reason="Recommended action"),
        }

    def executive_snapshot(self, db: Session) -> Dict[str, Any]:
        snapshot = self.sales_snapshot(db)
        low_stock_count = db.query(func.count(Product.id)).filter(Product.stock <= LOW_STOCK_THRESHOLD).scalar() or 0
        top = self.top_products(db, days=30, limit=1)
        records = order_forecast_service.get_forecast_data(db)
        forecast = order_forecast_service.moving_average_forecast(records, horizon=7)
        forecast_orders = sum(item["forecastOrders"] for item in forecast)

        lines = [
            f"Retail pulse: {snapshot['total_orders']} orders, {money(snapshot['total_revenue'])} active revenue, and {low_stock_count} low-stock products.",
            f"Last 7-day revenue trend is {snapshot['growth_direction']} at {snapshot['growth_percent']}%.",
            f"Next 7-day order forecast is {forecast_orders} orders.",
        ]
        if top:
            lines.append(f"Current top seller is {top[0]['name']} with {top[0]['units']} units sold in the recent window.")
        lines.append("Ask about sales, inventory, forecasting, anomalies, sentiment, recommendations, or category revenue for a deeper answer.")
        return {
            "agent_used": "admin_retail_agent",
            "response": "\n".join(lines),
            "insights": ["Snapshot combines sales, inventory, and forecast data from SQLite."],
            "metrics": {"sales": snapshot, "low_stock_count": int(low_stock_count), "forecast_orders_7d": forecast_orders},
        }

    def try_llm(
        self,
        llm_service: Any,
        question: str,
        history: List[Dict[str, str]],
        deterministic: Dict[str, Any],
    ) -> Dict[str, Any]:
        system_prompt = (
            "You are the Admin AI Agent for an ecommerce platform. "
            "Use only the provided SQLite-derived facts and deterministic answer. "
            "Keep the answer concise, operational, and specific. Do not invent metrics."
        )
        payload = {
            "question": question,
            "recent_history": history[-8:],
            "deterministic_answer": deterministic.get("response"),
            "insights": deterministic.get("insights", []),
            "metrics": deterministic.get("metrics", {}),
            "products": deterministic.get("products", [])[:5],
        }
        try:
            return llm_service.generate_response(json.dumps(payload, default=str), system_prompt=system_prompt, temperature=0.25)
        except Exception as exc:
            logger.warning("Admin LLM polish failed: %s", exc)
            return {"success": False, "error": str(exc)}

    def top_products(self, db: Session, days: int = 30, limit: int = 8) -> List[Dict[str, Any]]:
        since = datetime.utcnow() - timedelta(days=days)
        rows = (
            db.query(
                Product,
                func.coalesce(func.sum(OrderItem.quantity), 0).label("units"),
                func.coalesce(func.sum(OrderItem.quantity * OrderItem.unit_price), 0).label("revenue"),
            )
            .join(OrderItem, Product.id == OrderItem.product_id)
            .join(Order, Order.id == OrderItem.order_id)
            .filter(Order.created_at >= since, ~func.lower(Order.status).in_(list(REVENUE_EXCLUDED_STATUSES)))
            .group_by(Product.id)
            .order_by(func.coalesce(func.sum(OrderItem.quantity), 0).desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "product": row.Product,
                "product_id": row.Product.id,
                "name": row.Product.name,
                "category": row.Product.category,
                "stock": int(row.Product.stock or 0),
                "units": int(row.units or 0),
                "revenue": round(float(row.revenue or 0), 2),
            }
            for row in rows
        ]

    def sales_snapshot(self, db: Session) -> Dict[str, Any]:
        now = datetime.utcnow()
        today_start = datetime.combine(now.date(), datetime.min.time())
        current_start = now - timedelta(days=7)
        previous_start = now - timedelta(days=14)

        all_orders = db.query(Order).all()
        active_orders = [order for order in all_orders if (order.status or "").lower() not in REVENUE_EXCLUDED_STATUSES]
        today_orders = [order for order in active_orders if order.created_at and order.created_at >= today_start]
        current = [order for order in all_orders if order.created_at and order.created_at >= current_start]
        previous = [order for order in all_orders if order.created_at and previous_start <= order.created_at < current_start]
        current_active = [order for order in current if (order.status or "").lower() not in REVENUE_EXCLUDED_STATUSES]
        previous_active = [order for order in previous if (order.status or "").lower() not in REVENUE_EXCLUDED_STATUSES]

        current_revenue = sum(float(order.total_amount or 0) for order in current_active)
        previous_revenue = sum(float(order.total_amount or 0) for order in previous_active)
        if previous_revenue <= 0:
            growth = 100 if current_revenue > 0 else 0
        else:
            growth = (current_revenue - previous_revenue) / previous_revenue * 100

        return {
            "total_orders": len(all_orders),
            "active_orders": len(active_orders),
            "total_revenue": round(sum(float(order.total_amount or 0) for order in active_orders), 2),
            "today_orders": len(today_orders),
            "today_revenue": round(sum(float(order.total_amount or 0) for order in today_orders), 2),
            "current_7_orders": len(current_active),
            "current_7_revenue": round(current_revenue, 2),
            "current_7_cancelled": len(current) - len(current_active),
            "previous_7_orders": len(previous_active),
            "previous_7_revenue": round(previous_revenue, 2),
            "previous_7_cancelled": len(previous) - len(previous_active),
            "growth_percent": round(growth, 1),
            "growth_direction": "up" if growth > 2 else "down" if growth < -2 else "flat",
        }


class CustomerShoppingAIAgent(RetailAgentDataMixin):
    suggestions = [
        "Show best electronics under Rs 50000",
        "Recommend trending products",
        "Which products have best ratings?",
        "Show fashion products",
        "What are today's offers?",
        "Help me track my order",
        "Suggest products similar to iPhone",
    ]

    def ask(
        self,
        db: Session,
        user_id: Optional[int],
        question: str,
        history: Optional[List[Dict[str, str]]] = None,
        current_product_id: Optional[int] = None,
        llm_service: Any = None,
    ) -> Dict[str, Any]:
        cleaned = sanitize_question(question)
        try:
            deterministic = self.answer_from_database(db, user_id, cleaned, current_product_id=current_product_id)
            response = deterministic["response"]
            ai_available = bool(llm_service and llm_service.is_available())
            model = None

            if ai_available:
                ai_response = self.try_llm(llm_service, cleaned, history or [], deterministic)
                if ai_response.get("success") and ai_response.get("response"):
                    response = ai_response["response"].strip()
                    model = ai_response.get("model")

            chat = CustomerChatMessage(user_id=user_id, question=cleaned, answer=response)
            db.add(chat)
            db.commit()
            db.refresh(chat)

            return {
                "success": True,
                "agent_type": "customer",
                "agent_used": deterministic.get("agent_used", "customer_shopping_agent"),
                "response": response,
                "question": cleaned,
                "chat": self.serialize_chat(chat),
                "chat_id": chat.id,
                "created_at": iso(chat.created_at),
                "ai_available": ai_available,
                "fallback": not bool(model),
                "model": model,
                "data_source": "SQLite",
                "products": deterministic.get("products", []),
                "quick_actions": deterministic.get("quick_actions") or self.quick_actions(cleaned, bool(user_id)),
                "suggestions": self.suggestions,
                "insights": deterministic.get("insights", []),
            }
        except AgentInputError:
            raise
        except Exception:
            db.rollback()
            logger.exception("Customer AI agent failed")
            raise

    def answer_from_database(
        self,
        db: Session,
        user_id: Optional[int],
        question: str,
        current_product_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        q = question.lower()
        is_logged_in = bool(user_id)

        if contains_any(q, ["track", "order status", "where is my order", "delivery"]) or self.find_order_token(question):
            return self.order_tracking_answer(db, user_id, question)
        if contains_any(q, ["cart", "basket"]):
            return self.cart_answer(db, user_id)
        if contains_any(q, ["offer", "deal", "discount", "sale today", "today's"]):
            return self.offers_answer(db, is_logged_in)
        if contains_any(q, ["best rating", "best ratings", "top rated", "highest rated", "rating"]):
            return self.best_rated_answer(db, is_logged_in)
        if contains_any(q, ["trending", "popular", "hot", "best seller"]):
            return self.trending_answer(db, user_id)
        if contains_any(q, ["similar", "like", "alternative"]):
            return self.similar_products_answer(db, question, current_product_id, is_logged_in)
        if contains_any(q, ["recommend", "suggest", "find", "show", "search", "looking for", "need", "want", "under", "below"]):
            return self.product_search_answer(db, question, user_id)
        if contains_any(q, ["hello", "hi", "hey", "start"]):
            products = self.trending_products(db, limit=3)
            return {
                "agent_used": "customer_shopping_agent",
                "response": "Hi. I can help you discover products, compare options, track orders, check your cart, and find current value picks from the live catalog.",
                "products": self.serialize_products(db, products, reason="Popular right now"),
                "quick_actions": self.quick_actions(question, is_logged_in),
            }

        products, search_meta = self.search_products(db, question, limit=4)
        if products:
            return self.product_search_payload(db, question, products, search_meta, user_id)

        return {
            "agent_used": "customer_shopping_agent",
            "response": "I can help with product search, recommendations, ratings, current value picks, order tracking, and cart guidance. Try asking for a category, budget, product name, or order ID.",
            "products": self.serialize_products(db, self.trending_products(db, limit=4), reason="Recommended start"),
            "quick_actions": self.quick_actions(question, is_logged_in),
        }

    def get_history(self, db: Session, user_id: Optional[int], search: str = "", limit: int = 50) -> List[Dict[str, Any]]:
        limit = min(max(int(limit or 50), 1), 200)
        query = db.query(CustomerChatMessage)
        if user_id:
            query = query.filter(CustomerChatMessage.user_id == user_id)
        else:
            query = query.filter(CustomerChatMessage.user_id.is_(None))
        if search:
            term = f"%{search.strip()}%"
            query = query.filter(or_(CustomerChatMessage.question.ilike(term), CustomerChatMessage.answer.ilike(term)))
        rows = query.order_by(CustomerChatMessage.created_at.desc()).limit(limit).all()
        return [self.serialize_chat(row) for row in rows]

    def delete_history(self, db: Session, user_id: Optional[int]) -> int:
        query = db.query(CustomerChatMessage)
        if user_id:
            query = query.filter(CustomerChatMessage.user_id == user_id)
        else:
            query = query.filter(CustomerChatMessage.user_id.is_(None))
        deleted = query.delete(synchronize_session=False)
        db.commit()
        return int(deleted or 0)

    def product_search_answer(self, db: Session, question: str, user_id: Optional[int]) -> Dict[str, Any]:
        products, meta = self.search_products(db, question, limit=6)
        if not products:
            return {
                "agent_used": "product_discovery_agent",
                "response": "I could not find matching in-stock products in the live catalog. Try a broader category like fashion, electronics, footwear, watches, or home.",
                "products": [],
                "quick_actions": self.quick_actions(question, bool(user_id)),
            }
        return self.product_search_payload(db, question, products, meta, user_id)

    def product_search_payload(
        self,
        db: Session,
        question: str,
        products: Sequence[Product],
        meta: Dict[str, Any],
        user_id: Optional[int],
    ) -> Dict[str, Any]:
        pieces = ["Here are live catalog matches I found:"]
        if meta.get("category"):
            pieces.append(f"Category filter: {meta['category']}.")
        if meta.get("price_limit") is not None:
            pieces.append(f"Budget filter: up to {money(meta['price_limit'])}.")
        if meta.get("fallback_category") or (not meta.get("exact_match") and self.tokenize(question)):
            pieces.append("I did not find an exact keyword match, so I am showing the closest in-stock category alternatives.")

        rating_data = self.rating_lookup(db, [product.id for product in products])
        for product in products[:4]:
            rating_info = rating_data.get(product.id)
            rating_note = f", rating {rating_info['rating']}/5 from {rating_info['review_count']} reviews" if rating_info else ""
            pieces.append(f"- {product.name}: {money(product.price)}, stock {product.stock}{rating_note}.")

        return {
            "agent_used": "product_discovery_agent",
            "response": "\n".join(pieces),
            "products": self.serialize_products(db, products, reason="Matched your request"),
            "quick_actions": self.quick_actions(question, bool(user_id), products=products),
            "insights": ["Product matches are filtered from current SQLite inventory."],
        }

    def trending_answer(self, db: Session, user_id: Optional[int]) -> Dict[str, Any]:
        products = self.trending_products(db, limit=6, user_id=user_id)
        if not products:
            return {
                "agent_used": "recommendation_agent",
                "response": "I do not see enough order history for trending products yet.",
                "products": [],
                "quick_actions": self.quick_actions("trending", bool(user_id)),
            }
        lines = ["Trending products from recent orders and catalog availability:"]
        for product in products[:4]:
            lines.append(f"- {product.name}: {money(product.price)}, {product.category}, stock {product.stock}.")
        return {
            "agent_used": "recommendation_agent",
            "response": "\n".join(lines),
            "products": self.serialize_products(db, products, reason="Trending now"),
            "quick_actions": self.quick_actions("trending", bool(user_id), products=products),
        }

    def best_rated_answer(self, db: Session, is_logged_in: bool) -> Dict[str, Any]:
        rows = (
            db.query(Product)
            .join(Review, Review.product_id == Product.id)
            .filter(Product.stock > 0)
            .group_by(Product.id)
            .order_by(func.avg(Review.rating).desc(), func.count(Review.id).desc())
            .limit(6)
            .all()
        )
        if not rows:
            products = self.trending_products(db, limit=4)
            return {
                "agent_used": "review_agent",
                "response": "There are no review-backed product ratings yet. I am showing popular in-stock products instead.",
                "products": self.serialize_products(db, products, reason="Popular alternative"),
                "quick_actions": self.quick_actions("ratings", is_logged_in),
            }
        rating_data = self.rating_lookup(db, [product.id for product in rows])
        lines = ["Best-rated products based on customer reviews:"]
        for product in rows[:5]:
            item = rating_data.get(product.id, {})
            lines.append(f"- {product.name}: {item.get('rating', 0)}/5 from {item.get('review_count', 0)} reviews.")
        return {
            "agent_used": "review_agent",
            "response": "\n".join(lines),
            "products": [self.serialize_product(product, rating_data, reason="Best rated") for product in rows],
            "quick_actions": self.quick_actions("ratings", is_logged_in, products=rows),
        }

    def offers_answer(self, db: Session, is_logged_in: bool) -> Dict[str, Any]:
        all_prices = [float(row[0] or 0) for row in db.query(Product.price).filter(Product.stock > 0).all()]
        median_price = mean(all_prices) if all_prices else 0
        products = (
            db.query(Product)
            .filter(Product.stock > 0, Product.price <= median_price * 1.05 if median_price else Product.price >= 0)
            .order_by(Product.stock.desc(), Product.created_at.desc())
            .limit(6)
            .all()
        )
        if not products:
            products = self.trending_products(db, limit=6)
        lines = [
            "I do not see a dedicated offers table in the current database, so I am using live catalog value signals instead.",
            "These products are in stock and look promotion-ready or good value right now:",
        ]
        for product in products[:4]:
            lines.append(f"- {product.name}: {money(product.price)}, stock {product.stock}.")
        return {
            "agent_used": "shopping_guidance_agent",
            "response": "\n".join(lines),
            "products": self.serialize_products(db, products, reason="Value pick"),
            "quick_actions": self.quick_actions("offers", is_logged_in, products=products),
        }

    def similar_products_answer(
        self,
        db: Session,
        question: str,
        current_product_id: Optional[int],
        is_logged_in: bool,
    ) -> Dict[str, Any]:
        base_product = None
        if current_product_id:
            base_product = db.query(Product).filter(Product.id == int(current_product_id)).first()

        if not base_product:
            products, _meta = self.search_products(db, question, limit=1)
            base_product = products[0] if products and _meta.get("exact_match") else None

        if base_product:
            similar = (
                db.query(Product)
                .filter(Product.stock > 0, Product.category == base_product.category, Product.id != base_product.id)
                .order_by(Product.created_at.desc(), Product.stock.desc())
                .limit(6)
                .all()
            )
            response = f"Products similar to {base_product.name} from the {base_product.category} category:"
            return {
                "agent_used": "recommendation_agent",
                "response": response + ("\n" + "\n".join(f"- {product.name}: {money(product.price)}" for product in similar[:4]) if similar else "\nNo close alternatives are in stock right now."),
                "products": self.serialize_products(db, similar, reason=f"Similar to {base_product.name}"),
                "quick_actions": self.quick_actions(question, is_logged_in, products=similar),
            }

        category = self.extract_category(db, question) or "Electronics"
        similar = (
            db.query(Product)
            .filter(Product.stock > 0, Product.category == category)
            .order_by(Product.created_at.desc(), Product.stock.desc())
            .limit(6)
            .all()
        )
        return {
            "agent_used": "recommendation_agent",
            "response": f"I could not find the exact product in the catalog, so I am showing in-stock {category} alternatives.",
            "products": self.serialize_products(db, similar, reason=f"{category} alternative"),
            "quick_actions": self.quick_actions(question, is_logged_in, products=similar),
        }

    def order_tracking_answer(self, db: Session, user_id: Optional[int], question: str) -> Dict[str, Any]:
        token = self.find_order_token(question)
        if token:
            order = (
                db.query(Order)
                .options(selectinload(Order.items))
                .filter((Order.order_number == token) | (Order.tracking_id == token))
                .first()
            )
            if not order:
                return {
                    "agent_used": "order_support_agent",
                    "response": "I could not find an order for that Order ID or Tracking ID. Please check the code and try again.",
                    "quick_actions": self.quick_actions("order", bool(user_id)),
                }
            if user_id and order.user_id != user_id:
                return {
                    "agent_used": "order_support_agent",
                    "response": "For privacy, I can only show orders that belong to your logged-in account.",
                    "quick_actions": self.quick_actions("order", True),
                }
            return {
                "agent_used": "order_support_agent",
                "response": self.format_order(order),
                "quick_actions": self.quick_actions("order", bool(user_id)),
            }

        if not user_id:
            return {
                "agent_used": "order_support_agent",
                "response": "Please log in or share your Order ID or Tracking ID, and I will check the latest status.",
                "quick_actions": self.quick_actions("order", False),
            }

        orders = (
            db.query(Order)
            .filter(Order.user_id == user_id)
            .order_by(Order.created_at.desc())
            .limit(3)
            .all()
        )
        if not orders:
            return {
                "agent_used": "order_support_agent",
                "response": "I do not see any orders under your account yet.",
                "quick_actions": self.quick_actions("order", True),
            }

        lines = ["Here are your latest orders:"]
        for order in orders:
            placed = order.created_at.strftime("%d %b %Y") if order.created_at else "recent"
            lines.append(f"- {order.order_number}: {order.status}, tracking {order.tracking_id}, {money(order.total_amount)}, placed {placed}.")
        return {
            "agent_used": "order_support_agent",
            "response": "\n".join(lines),
            "quick_actions": self.quick_actions("order", True),
        }

    def cart_answer(self, db: Session, user_id: Optional[int]) -> Dict[str, Any]:
        if not user_id:
            return {
                "agent_used": "shopping_guidance_agent",
                "response": "Please log in and I will show your cart items from the database.",
                "quick_actions": self.quick_actions("cart", False),
            }
        rows = (
            db.query(CartItem, Product)
            .join(Product, Product.id == CartItem.product_id)
            .filter(CartItem.user_id == user_id)
            .order_by(CartItem.created_at.desc())
            .all()
        )
        if not rows:
            return {
                "agent_used": "shopping_guidance_agent",
                "response": "Your cart is currently empty.",
                "quick_actions": self.quick_actions("cart", True),
            }
        total = sum(float(product.price or 0) * int(item.quantity or 0) for item, product in rows)
        lines = [f"Your cart has {sum(int(item.quantity or 0) for item, _ in rows)} items. Subtotal: {money(total)}."]
        for item, product in rows[:5]:
            lines.append(f"- {product.name} x{item.quantity}: {money(float(product.price or 0) * int(item.quantity or 0))}.")
        return {
            "agent_used": "shopping_guidance_agent",
            "response": "\n".join(lines),
            "products": self.serialize_products(db, [product for _, product in rows[:4]], reason="In your cart"),
            "quick_actions": self.quick_actions("cart", True),
        }

    def trending_products(self, db: Session, limit: int = 6, user_id: Optional[int] = None) -> List[Product]:
        since = datetime.utcnow() - timedelta(days=30)
        if user_id:
            user_categories = (
                db.query(Product.category, func.count(Product.id).label("count"))
                .join(OrderItem, Product.id == OrderItem.product_id)
                .join(Order, Order.id == OrderItem.order_id)
                .filter(Order.user_id == user_id)
                .group_by(Product.category)
                .order_by(func.count(Product.id).desc())
                .all()
            )
            if user_categories:
                category = user_categories[0].category
                personalized = (
                    db.query(Product)
                    .filter(Product.stock > 0, Product.category == category)
                    .order_by(Product.created_at.desc(), Product.stock.desc())
                    .limit(limit)
                    .all()
                )
                if personalized:
                    return personalized

        rows = (
            db.query(Product)
            .join(OrderItem, Product.id == OrderItem.product_id)
            .join(Order, Order.id == OrderItem.order_id)
            .filter(
                Product.stock > 0,
                Order.created_at >= since,
                ~func.lower(Order.status).in_(list(REVENUE_EXCLUDED_STATUSES)),
            )
            .group_by(Product.id)
            .order_by(func.sum(OrderItem.quantity).desc(), Product.stock.desc())
            .limit(limit)
            .all()
        )
        if rows:
            return rows
        return db.query(Product).filter(Product.stock > 0).order_by(Product.stock.desc(), Product.created_at.desc()).limit(limit).all()

    def find_order_token(self, question: str) -> Optional[str]:
        match = re.search(r"\b(ORD[A-Z0-9-]+|TRK[A-Z0-9-]+)\b", question.upper())
        return match.group(1) if match else None

    def format_order(self, order: Order) -> str:
        lines = [
            f"Order {order.order_number} is currently {order.status}.",
            f"Tracking ID: {order.tracking_id}.",
            f"Payment: {order.payment_method} / {order.payment_status}.",
            f"Total: {money(order.total_amount)}.",
        ]
        if order.items:
            lines.append("Items: " + ", ".join(f"{item.product_name} x{item.quantity}" for item in order.items[:5]) + ".")
        return "\n".join(lines)

    def quick_actions(self, question: str, is_logged_in: bool, products: Sequence[Product] | None = None) -> List[Dict[str, str]]:
        q = question.lower()
        actions: List[Dict[str, str]] = []

        def add(label: str, chat: str) -> None:
            payload = {"label": label, "chat": chat}
            if payload not in actions:
                actions.append(payload)

        if products:
            category = products[0].category
            add(f"More {category}", f"Show {category} products")
            add("Similar picks", f"Suggest products similar to {products[0].name}")
        if contains_any(q, ["order", "track", "delivery"]):
            add("Track orders", "Track my orders")
            add("Trending products", "Recommend trending products")
        elif contains_any(q, ["offer", "deal", "discount"]):
            add("Best ratings", "Which products have best ratings?")
            add("Fashion picks", "Show fashion products")
        elif contains_any(q, ["rating", "review"]):
            add("Trending", "Recommend trending products")
            add("Offers", "What are today's offers?")
        else:
            add("Trending", "Recommend trending products")
            add("Best ratings", "Which products have best ratings?")
            add("Offers", "What are today's offers?")
        if is_logged_in:
            add("My orders", "Track my orders")
            add("My cart", "Show my cart")
        else:
            add("Track order", "Help me track my order")
        return actions[:5]

    def try_llm(
        self,
        llm_service: Any,
        question: str,
        history: List[Dict[str, str]],
        deterministic: Dict[str, Any],
    ) -> Dict[str, Any]:
        system_prompt = (
            "You are the Customer AI Agent for an ecommerce store. "
            "Use only the provided SQLite-derived product and order facts. "
            "Do not invent products, offers, delivery dates, or discounts."
        )
        payload = {
            "question": question,
            "recent_history": history[-8:],
            "deterministic_answer": deterministic.get("response"),
            "products": deterministic.get("products", [])[:5],
        }
        try:
            return llm_service.generate_response(json.dumps(payload, default=str), system_prompt=system_prompt, temperature=0.35)
        except Exception as exc:
            logger.warning("Customer LLM polish failed: %s", exc)
            return {"success": False, "error": str(exc)}


admin_retail_ai_agent = AdminRetailAIAgent()
customer_shopping_ai_agent = CustomerShoppingAIAgent()
