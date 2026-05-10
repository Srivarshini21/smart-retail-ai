from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Iterable, List
from uuid import uuid4

from sqlalchemy.orm import Session

from app.models import Order, OrderItem, Product, User


@dataclass(frozen=True)
class CityProfile:
    city: str
    state: str
    pincode: str


class ForecastSeedService:
    """Creates realistic, idempotent order history for demand forecasting."""

    generated_prefix = "DF-"

    city_profiles = [
        CityProfile("Bengaluru", "Karnataka", "560001"),
        CityProfile("Mumbai", "Maharashtra", "400001"),
        CityProfile("Delhi", "Delhi", "110001"),
        CityProfile("Hyderabad", "Telangana", "500001"),
        CityProfile("Chennai", "Tamil Nadu", "600001"),
        CityProfile("Pune", "Maharashtra", "411001"),
        CityProfile("Kochi", "Kerala", "682001"),
        CityProfile("Jaipur", "Rajasthan", "302001"),
        CityProfile("Ahmedabad", "Gujarat", "380001"),
        CityProfile("Kolkata", "West Bengal", "700001"),
    ]

    category_lift = {
        "Fashion": 1.35,
        "Footwear": 1.28,
        "Electronics": 1.18,
        "Skin Care": 1.14,
        "Grocery": 1.12,
        "Accessories": 1.08,
        "Home & Living": 1.02,
        "Sports": 0.96,
        "Kids Wear": 0.92,
    }

    def ensure_history(
        self,
        db: Session,
        target_orders: int = 760,
        minimum_orders: int = 500,
        lookback_days: int = 180,
    ) -> dict:
        """Generate historical orders only when the forecast sample is missing."""
        existing_generated = (
            db.query(Order)
            .filter(Order.order_number.like(f"{self.generated_prefix}%"))
            .count()
        )
        if existing_generated >= minimum_orders:
            return {
                "created": 0,
                "existing_generated": existing_generated,
                "target_orders": target_orders,
                "status": "ready",
            }

        products = db.query(Product).filter(Product.price > 0).all()
        users = db.query(User).filter(User.is_admin == False).all()
        if not products or not users:
            return {
                "created": 0,
                "existing_generated": existing_generated,
                "target_orders": target_orders,
                "status": "skipped",
                "reason": "Products and customer users are required before forecast history can be generated.",
            }

        rng = random.Random(20260507)
        orders_to_create = max(0, target_orders - existing_generated)
        created_at_values = self._weighted_order_datetimes(rng, orders_to_create, lookback_days)
        product_weights = self._product_weights(products)
        existing_numbers = {
            value[0]
            for value in db.query(Order.order_number)
            .filter(Order.order_number.like(f"{self.generated_prefix}%"))
            .all()
        }

        created = 0
        for index, created_at in enumerate(created_at_values):
            user = rng.choice(users)
            city = rng.choice(self.city_profiles)
            status = self._status_for_order_age(rng, created_at)
            payment_method = "Online" if rng.random() < 0.72 else "COD"
            payment_status = self._payment_status(rng, status, payment_method)
            order_items = self._build_order_items(rng, products, product_weights, created_at)
            total_amount = round(sum(item["quantity"] * item["unit_price"] for item in order_items), 2)

            order = Order(
                order_number=self._unique_order_number(created_at, existing_numbers),
                user_id=user.id,
                customer_name=user.name,
                phone=user.phone or f"9{rng.randint(100000000, 999999999)}",
                address=f"{rng.randint(12, 902)}, {rng.choice(['Market Road', 'MG Avenue', 'Lake View Street', 'Park Lane', 'Station Road'])}",
                city=city.city,
                state=city.state,
                pincode=city.pincode,
                status=status,
                tracking_id=f"TRK-{uuid4().hex[:10].upper()}",
                total_amount=total_amount,
                payment_method=payment_method,
                payment_status=payment_status,
                payment_reference=f"PAY-{uuid4().hex[:12].upper()}" if payment_method == "Online" else None,
                cancel_reason=self._cancel_reason(rng) if status == "Cancelled" else None,
                return_status="Approved" if status == "Returned" else "Not Requested",
                created_at=created_at,
            )
            db.add(order)
            db.flush()

            for item in order_items:
                db.add(
                    OrderItem(
                        order_id=order.id,
                        product_id=item["product"].id,
                        product_name=item["product"].name,
                        size=item["size"],
                        quantity=item["quantity"],
                        unit_price=item["unit_price"],
                    )
                )

            created += 1

            if index and index % 100 == 0:
                db.flush()

        db.commit()
        return {
            "created": created,
            "existing_generated": existing_generated + created,
            "target_orders": target_orders,
            "status": "created",
        }

    def _weighted_order_datetimes(
        self,
        rng: random.Random,
        count: int,
        lookback_days: int,
    ) -> List[datetime]:
        today = datetime.utcnow().date()
        days = [today - timedelta(days=offset) for offset in range(lookback_days - 1, -1, -1)]
        weights = [self._day_weight(day) for day in days]
        selected_days = rng.choices(days, weights=weights, k=count)
        datetimes = [datetime.combine(day, self._order_time(rng, day)) for day in selected_days]
        datetimes.sort()
        return datetimes

    def _day_weight(self, day) -> float:
        weight = 0.72
        if day.weekday() in {5, 6}:
            weight *= 1.85
        elif day.weekday() in {0, 1}:
            weight *= 0.74
        elif day.weekday() == 4:
            weight *= 1.12

        if day.day <= 5 or day.day >= 25:
            weight *= 1.16

        for start, end, lift in self._retail_event_windows(day.year):
            if start <= day <= end:
                weight *= lift
        return weight

    @staticmethod
    def _retail_event_windows(year: int):
        return [
            (datetime(year, 1, 24).date(), datetime(year, 1, 27).date(), 1.55),
            (datetime(year, 2, 10).date(), datetime(year, 2, 15).date(), 1.48),
            (datetime(year, 3, 1).date(), datetime(year, 3, 6).date(), 1.65),
            (datetime(year, 4, 10).date(), datetime(year, 4, 15).date(), 1.32),
            (datetime(year, 8, 10).date(), datetime(year, 8, 16).date(), 1.42),
            (datetime(year, 10, 15).date(), datetime(year, 10, 25).date(), 1.9),
            (datetime(year, 11, 22).date(), datetime(year, 11, 30).date(), 1.72),
            (datetime(year, 12, 20).date(), datetime(year, 12, 31).date(), 1.8),
        ]

    @staticmethod
    def _order_time(rng: random.Random, day) -> time:
        hour = rng.choices(
            [9, 10, 11, 12, 13, 14, 18, 19, 20, 21, 22],
            weights=[4, 5, 6, 9, 8, 5, 10, 13, 15, 12, 7],
            k=1,
        )[0]
        if day.weekday() in {5, 6} and rng.random() < 0.35:
            hour = rng.choice([19, 20, 21, 22])
        return time(hour=hour, minute=rng.randint(0, 59), second=rng.randint(0, 59))

    def _product_weights(self, products: Iterable[Product]) -> List[float]:
        weights = []
        for product in products:
            category = product.category or ""
            stable_noise = 0.55 + (((product.id or 1) * 37) % 100) / 100
            recency_lift = 1.2 if (product.id or 0) % 11 in {0, 1, 2} else 1.0
            price_lift = 1.12 if float(product.price or 0) < 1500 else 0.94 if float(product.price or 0) > 3000 else 1.0
            weights.append(stable_noise * recency_lift * price_lift * self.category_lift.get(category, 0.9))
        return weights

    def _build_order_items(
        self,
        rng: random.Random,
        products: List[Product],
        weights: List[float],
        created_at: datetime,
    ) -> List[dict]:
        item_count = rng.choices([1, 2, 3], weights=[78, 18, 4], k=1)[0]
        selected = []
        seen = set()
        while len(selected) < item_count:
            product = rng.choices(products, weights=weights, k=1)[0]
            if product.id in seen:
                continue
            seen.add(product.id)
            quantity = self._quantity_for_product(rng, product)
            unit_price = self._unit_price(rng, product, created_at)
            selected.append(
                {
                    "product": product,
                    "size": self._size_for_product(rng, product),
                    "quantity": quantity,
                    "unit_price": unit_price,
                }
            )
        return selected

    @staticmethod
    def _quantity_for_product(rng: random.Random, product: Product) -> int:
        if product.category in {"Grocery", "Skin Care", "Accessories"}:
            return rng.choices([1, 2, 3, 4], weights=[52, 29, 14, 5], k=1)[0]
        return rng.choices([1, 2, 3], weights=[76, 20, 4], k=1)[0]

    def _unit_price(self, rng: random.Random, product: Product, created_at: datetime) -> float:
        discount = 1.0
        if any(start <= created_at.date() <= end for start, end, _ in self._retail_event_windows(created_at.year)):
            discount -= rng.uniform(0.05, 0.18)
        elif created_at.weekday() in {5, 6} and rng.random() < 0.22:
            discount -= rng.uniform(0.03, 0.1)
        return round(max(1.0, float(product.price or 0) * discount), 2)

    @staticmethod
    def _size_for_product(rng: random.Random, product: Product) -> str:
        sizes = [size.strip() for size in (product.sizes or "Standard").split(",") if size.strip()]
        return rng.choice(sizes or ["Standard"])

    @staticmethod
    def _status_for_order_age(rng: random.Random, created_at: datetime) -> str:
        age_days = (datetime.utcnow() - created_at).days
        if age_days <= 2:
            return rng.choices(
                ["Confirmed", "Packed", "Shipped", "Out for Delivery", "Delivered", "Cancelled"],
                weights=[18, 21, 24, 15, 18, 4],
                k=1,
            )[0]
        if age_days <= 8:
            return rng.choices(
                ["Packed", "Shipped", "Out for Delivery", "Delivered", "Cancelled"],
                weights=[7, 17, 18, 54, 4],
                k=1,
            )[0]
        return rng.choices(
            ["Delivered", "Returned", "Cancelled"],
            weights=[92, 3, 5],
            k=1,
        )[0]

    @staticmethod
    def _payment_status(rng: random.Random, status: str, payment_method: str) -> str:
        if status == "Returned":
            return "Refunded" if payment_method == "Online" else "Paid"
        if status == "Cancelled":
            return rng.choice(["Refunded", "Failed", "Pending"]) if payment_method == "Online" else "Pending"
        if payment_method == "Online":
            return "Paid" if rng.random() < 0.985 else "Failed"
        return "Paid" if status == "Delivered" and rng.random() < 0.72 else "Pending"

    @staticmethod
    def _cancel_reason(rng: random.Random) -> str:
        return rng.choice(
            [
                "Customer changed preference",
                "Payment authorization failed",
                "Duplicate order",
                "Delivery address unavailable",
            ]
        )

    def _unique_order_number(self, created_at: datetime, existing_numbers: set[str]) -> str:
        while True:
            order_number = f"{self.generated_prefix}{created_at.strftime('%y%m%d')}-{uuid4().hex[:8].upper()}"
            if order_number not in existing_numbers:
                existing_numbers.add(order_number)
                return order_number


forecast_seed_service = ForecastSeedService()
