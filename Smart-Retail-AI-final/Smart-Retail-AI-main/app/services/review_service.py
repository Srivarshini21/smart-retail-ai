from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import case, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models import Order, Product, Review
from app.services.azure_sentiment_service import azure_language_sentiment_service


logger = logging.getLogger(__name__)

MIN_REVIEW_LENGTH = 3
MAX_REVIEW_LENGTH = 2000
REVIEW_THROTTLE_SECONDS = 10
SENTIMENT_LABELS = ("Positive", "Neutral", "Negative")
SENTIMENT_COLORS = {
    "Positive": "#059669",
    "Neutral": "#d97706",
    "Negative": "#e11d48",
}


class ReviewServiceError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class ReviewService:
    def sanitize_review_text(self, value: str | None) -> str:
        text = html.unescape(value or "")
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
        text = re.sub(r"<[^>]*>", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        return text

    def submit_review(
        self,
        db: Session,
        user,
        order_id: int,
        product_id: int,
        rating,
        review_text: str,
    ) -> Review:
        if not user:
            raise ReviewServiceError("Authentication is required to submit a review.", status_code=401)

        rating_value = self._validate_rating(rating)
        sanitized_text = self.sanitize_review_text(review_text)
        self._validate_review_text(sanitized_text)

        order = (
            db.query(Order)
            .options(selectinload(Order.items))
            .filter(Order.id == order_id, Order.user_id == user.id)
            .first()
        )
        if not order:
            raise ReviewServiceError("Order not found for this account.", status_code=404)

        if order.status != "Delivered":
            raise ReviewServiceError("Reviews are allowed only after the order is delivered.", status_code=400)

        product = db.query(Product).filter(Product.id == product_id).first()
        if not product:
            raise ReviewServiceError("Product not found.", status_code=404)

        order_item = next((item for item in order.items if item.product_id == product_id), None)
        if not order_item:
            raise ReviewServiceError("This product is not part of the selected order.", status_code=400)

        existing_review = self.get_existing_review(db, user.id, order.id, product_id)
        if existing_review:
            raise ReviewServiceError("Review already submitted for this order item.", status_code=409)

        recent_cutoff = datetime.utcnow() - timedelta(seconds=REVIEW_THROTTLE_SECONDS)
        recent_review = (
            db.query(Review)
            .filter(Review.user_id == user.id, Review.created_timestamp >= recent_cutoff)
            .first()
        )
        if recent_review:
            raise ReviewServiceError("Please wait a few seconds before submitting another review.", status_code=429)

        sentiment = azure_language_sentiment_service.analyze_review_text(sanitized_text)

        review = Review(
            user_id=user.id,
            order_id=order.id,
            product_id=product_id,
            rating=rating_value,
            review_text=sanitized_text,
            sentiment_label=sentiment.sentiment_label,
            positive_score=sentiment.positive_score,
            neutral_score=sentiment.neutral_score,
            negative_score=sentiment.negative_score,
        )

        try:
            db.add(review)
            db.commit()
            db.refresh(review)
        except IntegrityError as exc:
            db.rollback()
            logger.warning("Duplicate review prevented for user=%s order=%s product=%s", user.id, order.id, product_id)
            raise ReviewServiceError("Review already submitted for this order item.", status_code=409) from exc
        except Exception:
            db.rollback()
            logger.exception("Review submission failed for user=%s order=%s product=%s", user.id, order.id, product_id)
            raise

        return review

    def get_existing_review(self, db: Session, user_id: int, order_id: int, product_id: int) -> Review | None:
        return (
            db.query(Review)
            .filter(Review.user_id == user_id, Review.order_id == order_id, Review.product_id == product_id)
            .first()
        )

    def get_user_review_lookup(self, db: Session, user_id: int) -> dict[str, Review]:
        reviews = db.query(Review).filter(Review.user_id == user_id).all()
        return {f"{review.order_id}:{review.product_id}": review for review in reviews}

    def get_user_reviews(self, db: Session, user_id: int) -> list[dict[str, Any]]:
        reviews = (
            db.query(Review)
            .options(selectinload(Review.order), selectinload(Review.product))
            .filter(Review.user_id == user_id)
            .order_by(Review.created_timestamp.desc())
            .all()
        )
        return [self.serialize_review(review) for review in reviews]

    def get_product_reviews(self, db: Session, product_id: int, limit: int = 50) -> list[dict[str, Any]]:
        reviews = (
            db.query(Review)
            .options(selectinload(Review.user), selectinload(Review.order), selectinload(Review.product))
            .filter(Review.product_id == product_id)
            .order_by(Review.created_timestamp.desc())
            .limit(max(1, min(limit, 100)))
            .all()
        )
        return [self.serialize_review(review, include_user=True) for review in reviews]

    def get_sentiment_analytics(self, db: Session, days: int = 30, product_limit: int = 8) -> dict[str, Any]:
        days = max(7, min(days, 90))
        product_limit = max(3, min(product_limit, 20))
        total_reviews = db.query(func.count(Review.id)).scalar() or 0
        average_rating = db.query(func.avg(Review.rating)).scalar() or 0
        distribution = self._sentiment_distribution(db, total_reviews)
        trends = self._sentiment_trends(db, days)
        growth = self._review_growth(db, days)
        product_comparison = self._product_sentiment_comparison(db, product_limit)
        recent_reviews = self._recent_reviews(db, limit=12)
        insights = self._generate_insights(db, product_comparison)

        positive_pct = self._percentage(distribution["counts"]["Positive"], total_reviews)
        neutral_pct = self._percentage(distribution["counts"]["Neutral"], total_reviews)
        negative_pct = self._percentage(distribution["counts"]["Negative"], total_reviews)

        return {
            "cards": {
                "total_reviews": total_reviews,
                "positive_percentage": positive_pct,
                "neutral_percentage": neutral_pct,
                "negative_percentage": negative_pct,
                "average_rating": round(float(average_rating or 0), 2),
            },
            "sentiment_distribution": distribution["items"],
            "sentiment_counts": distribution["counts"],
            "sentiment_trends": trends,
            "review_growth": growth,
            "product_sentiment_comparison": product_comparison,
            "recent_reviews": recent_reviews,
            "insights": insights,
            "generated_at": datetime.utcnow().isoformat(),
        }

    def get_admin_sentiment_summary(self, db: Session) -> dict[str, Any]:
        analytics = self.get_sentiment_analytics(db, days=30, product_limit=5)
        return {
            "cards": analytics["cards"],
            "sentiment_counts": analytics["sentiment_counts"],
            "insights": analytics["insights"][:4],
            "generated_at": analytics["generated_at"],
        }

    def serialize_review(self, review: Review, include_user: bool = False) -> dict[str, Any]:
        payload = {
            "review_id": review.review_id,
            "user_id": review.user_id,
            "order_id": review.order_id,
            "order_number": review.order.order_number if review.order else None,
            "product_id": review.product_id,
            "product_name": review.product.name if review.product else None,
            "rating": review.rating,
            "review_text": review.review_text,
            "sentiment_label": review.sentiment_label,
            "positive_score": round(review.positive_score or 0, 4),
            "neutral_score": round(review.neutral_score or 0, 4),
            "negative_score": round(review.negative_score or 0, 4),
            "created_timestamp": review.created_timestamp.isoformat() if review.created_timestamp else None,
        }
        if include_user:
            payload["user_name"] = review.user.name if review.user else "Customer"
        return payload

    def _validate_rating(self, rating) -> int:
        try:
            rating_value = int(rating)
        except (TypeError, ValueError) as exc:
            raise ReviewServiceError("Rating must be a number between 1 and 5.", status_code=400) from exc

        if rating_value < 1 or rating_value > 5:
            raise ReviewServiceError("Rating must be between 1 and 5.", status_code=400)
        return rating_value

    def _validate_review_text(self, text: str) -> None:
        if len(text) < MIN_REVIEW_LENGTH:
            raise ReviewServiceError("Review text is too short.", status_code=400)
        if len(text) > MAX_REVIEW_LENGTH:
            raise ReviewServiceError("Review text is too long.", status_code=400)

    def _sentiment_distribution(self, db: Session, total_reviews: int) -> dict[str, Any]:
        counts = {}
        items = []
        for label in SENTIMENT_LABELS:
            count = (
                db.query(func.count(Review.id))
                .filter(func.lower(Review.sentiment_label) == label.lower())
                .scalar()
                or 0
            )
            counts[label] = count
            items.append(
                {
                    "label": label,
                    "count": count,
                    "percentage": self._percentage(count, total_reviews),
                    "color": SENTIMENT_COLORS[label],
                }
            )
        return {"counts": counts, "items": items}

    def _sentiment_trends(self, db: Session, days: int) -> list[dict[str, Any]]:
        start_date = datetime.utcnow().date() - timedelta(days=days - 1)
        trends = []
        for offset in range(days):
            current_date = start_date + timedelta(days=offset)
            row = {"date": current_date.strftime("%Y-%m-%d")}
            for label in SENTIMENT_LABELS:
                row[label.lower()] = (
                    db.query(func.count(Review.id))
                    .filter(
                        func.date(Review.created_timestamp) == current_date,
                        func.lower(Review.sentiment_label) == label.lower(),
                    )
                    .scalar()
                    or 0
                )
            trends.append(row)
        return trends

    def _review_growth(self, db: Session, days: int) -> list[dict[str, Any]]:
        start_date = datetime.utcnow().date() - timedelta(days=days - 1)
        cumulative = 0
        growth = []
        for offset in range(days):
            current_date = start_date + timedelta(days=offset)
            daily_count = (
                db.query(func.count(Review.id))
                .filter(func.date(Review.created_timestamp) == current_date)
                .scalar()
                or 0
            )
            cumulative += daily_count
            growth.append(
                {
                    "date": current_date.strftime("%Y-%m-%d"),
                    "reviews": daily_count,
                    "cumulative": cumulative,
                }
            )
        return growth

    def _product_sentiment_comparison(self, db: Session, limit: int) -> list[dict[str, Any]]:
        positive_sum = func.sum(case((func.lower(Review.sentiment_label) == "positive", 1), else_=0))
        neutral_sum = func.sum(case((func.lower(Review.sentiment_label) == "neutral", 1), else_=0))
        negative_sum = func.sum(case((func.lower(Review.sentiment_label) == "negative", 1), else_=0))
        rows = (
            db.query(
                Product.id,
                Product.name,
                Product.category,
                func.count(Review.id).label("review_count"),
                func.avg(Review.rating).label("average_rating"),
                positive_sum.label("positive"),
                neutral_sum.label("neutral"),
                negative_sum.label("negative"),
            )
            .join(Review, Review.product_id == Product.id)
            .group_by(Product.id)
            .order_by(func.count(Review.id).desc(), Product.name.asc())
            .limit(limit)
            .all()
        )

        comparison = []
        for row in rows:
            review_count = int(row.review_count or 0)
            comparison.append(
                {
                    "product_id": row.id,
                    "product_name": row.name,
                    "category": row.category,
                    "review_count": review_count,
                    "average_rating": round(float(row.average_rating or 0), 2),
                    "positive": int(row.positive or 0),
                    "neutral": int(row.neutral or 0),
                    "negative": int(row.negative or 0),
                    "positive_percentage": self._percentage(row.positive or 0, review_count),
                }
            )
        return comparison

    def _recent_reviews(self, db: Session, limit: int) -> list[dict[str, Any]]:
        reviews = (
            db.query(Review)
            .options(selectinload(Review.user), selectinload(Review.product), selectinload(Review.order))
            .order_by(Review.created_timestamp.desc())
            .limit(limit)
            .all()
        )
        return [self.serialize_review(review, include_user=True) for review in reviews]

    def _generate_insights(self, db: Session, product_comparison: list[dict[str, Any]]) -> list[str]:
        insights = []
        if not product_comparison:
            return ["No customer review signals are available yet."]

        best_product = max(product_comparison, key=lambda item: (item["positive_percentage"], item["review_count"]))
        if best_product["positive_percentage"] >= 60:
            insights.append(
                f"Customers are highly satisfied with {best_product['product_name']} "
                f"({best_product['positive_percentage']}% positive sentiment)."
            )

        today = datetime.utcnow()
        current_week_negative = self._sentiment_count_between(
            db, "Negative", today - timedelta(days=7), today
        )
        previous_week_negative = self._sentiment_count_between(
            db, "Negative", today - timedelta(days=14), today - timedelta(days=7)
        )
        if current_week_negative > previous_week_negative:
            insights.append(
                f"Negative sentiment increased this week from {previous_week_negative} to {current_week_negative} reviews."
            )

        poor_product = self._poor_recent_product(db)
        if poor_product:
            insights.append(
                f"{poor_product['product_name']} received poor ratings recently "
                f"(average {poor_product['average_rating']} stars)."
            )

        category_growth = self._positive_category_growth(db)
        if category_growth:
            insights.append(
                f"Positive reviews are increasing for {category_growth['category']} "
                f"category ({category_growth['previous']} to {category_growth['current']} positives)."
            )

        if not insights:
            insights.append("Customer sentiment is stable with no urgent review risks detected.")
        return insights

    def _sentiment_count_between(self, db: Session, label: str, start: datetime, end: datetime) -> int:
        return (
            db.query(func.count(Review.id))
            .filter(
                Review.created_timestamp >= start,
                Review.created_timestamp < end,
                func.lower(Review.sentiment_label) == label.lower(),
            )
            .scalar()
            or 0
        )

    def _poor_recent_product(self, db: Session) -> dict[str, Any] | None:
        cutoff = datetime.utcnow() - timedelta(days=14)
        row = (
            db.query(
                Product.name.label("product_name"),
                func.avg(Review.rating).label("average_rating"),
                func.count(Review.id).label("review_count"),
            )
            .join(Review, Review.product_id == Product.id)
            .filter(Review.created_timestamp >= cutoff)
            .group_by(Product.id)
            .having(func.avg(Review.rating) <= 2.5)
            .order_by(func.avg(Review.rating).asc(), func.count(Review.id).desc())
            .first()
        )
        if not row:
            return None
        return {
            "product_name": row.product_name,
            "average_rating": round(float(row.average_rating or 0), 2),
            "review_count": int(row.review_count or 0),
        }

    def _positive_category_growth(self, db: Session) -> dict[str, Any] | None:
        now = datetime.utcnow()
        current_start = now - timedelta(days=14)
        previous_start = now - timedelta(days=28)
        categories = [row[0] for row in db.query(Product.category).distinct().all()]
        best_growth = None

        for category in categories:
            current = (
                db.query(func.count(Review.id))
                .join(Product, Product.id == Review.product_id)
                .filter(
                    Product.category == category,
                    Review.created_timestamp >= current_start,
                    Review.created_timestamp < now,
                    func.lower(Review.sentiment_label) == "positive",
                )
                .scalar()
                or 0
            )
            previous = (
                db.query(func.count(Review.id))
                .join(Product, Product.id == Review.product_id)
                .filter(
                    Product.category == category,
                    Review.created_timestamp >= previous_start,
                    Review.created_timestamp < current_start,
                    func.lower(Review.sentiment_label) == "positive",
                )
                .scalar()
                or 0
            )
            if current > previous and (best_growth is None or current - previous > best_growth["growth"]):
                best_growth = {
                    "category": category,
                    "current": current,
                    "previous": previous,
                    "growth": current - previous,
                }

        return best_growth

    def _percentage(self, part: float, total: float) -> float:
        if not total:
            return 0.0
        return round((float(part or 0) / float(total)) * 100, 1)


review_service = ReviewService()
