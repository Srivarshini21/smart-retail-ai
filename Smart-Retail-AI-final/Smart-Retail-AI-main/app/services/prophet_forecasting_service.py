from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import Order, OrderItem, Product

logger = logging.getLogger(__name__)
logging.getLogger("cmdstanpy").setLevel(logging.WARNING)
logging.getLogger("prophet").setLevel(logging.WARNING)


class ProphetForecastingService:
    """Prophet-backed sales, revenue, and product demand forecasts."""

    excluded_statuses = {"Cancelled", "Returned"}
    minimum_points = 30

    def __init__(self) -> None:
        self._dashboard_cache: Optional[Dict[str, Any]] = None
        self._dashboard_cache_key: Optional[str] = None

    def get_dashboard_payload(self, db: Session, force_retrain: bool = False) -> Dict[str, Any]:
        history = self.load_daily_history(db, days=180)
        cache_key = self._cache_key(history, "dashboard-v2")
        if not force_retrain and self._dashboard_cache_key == cache_key and self._dashboard_cache:
            return self._dashboard_cache

        if not self._has_trainable_signal(history):
            return {
                "success": False,
                "error": "Not enough historical order signal to train Prophet.",
                "history": history,
                "warnings": ["Add at least 30 days with sales activity before running a production forecast."],
            }

        orders_forecast = self._forecast_series(history, "orders", periods=30)
        revenue_forecast = self._forecast_series(history, "revenue", periods=30)
        units_forecast = self._forecast_series(history, "units", periods=30)

        warnings = []
        for result in [orders_forecast, revenue_forecast, units_forecast]:
            if not result.get("success"):
                warnings.append(result.get("error", "Forecast training failed."))

        if warnings:
            payload = {
                "success": False,
                "error": warnings[0],
                "history": history,
                "warnings": warnings,
                "generated_at": datetime.utcnow().isoformat(),
            }
            self._dashboard_cache = payload
            self._dashboard_cache_key = cache_key
            return payload

        product_demand = self.get_product_demand_forecast(db, days=30, limit=8, force_retrain=force_retrain)
        summary = self._summary(history, orders_forecast["forecast"], revenue_forecast["forecast"], units_forecast["forecast"], product_demand)
        analytics = self._analytics(db, history)
        insights = self._business_insights(summary, analytics, product_demand)

        payload = {
            "success": True,
            "generated_at": datetime.utcnow().isoformat(),
            "model": {
                "name": "Prophet",
                "library": "prophet",
                "history_days": len(history),
                "training_rows": sum(1 for row in history if row["orders"] > 0 or row["units"] > 0 or row["revenue"] > 0),
                "last_history_date": history[-1]["date"] if history else None,
                "metrics": {
                    "orders": orders_forecast.get("metrics", {}),
                    "revenue": revenue_forecast.get("metrics", {}),
                    "units": units_forecast.get("metrics", {}),
                },
            },
            "history": history,
            "sales_forecast_7": self._format_metric_forecast(orders_forecast["forecast"][:7], "forecast_orders", integer=True),
            "sales_forecast_30": self._format_metric_forecast(orders_forecast["forecast"], "forecast_orders", integer=True),
            "unit_forecast_30": self._format_metric_forecast(units_forecast["forecast"], "forecast_units", integer=True),
            "revenue_forecast": self._format_metric_forecast(revenue_forecast["forecast"], "forecast_revenue", integer=False),
            "product_demand": product_demand,
            "summary": summary,
            "analytics": analytics,
            "insights": insights,
            "warnings": [],
        }
        self._dashboard_cache = payload
        self._dashboard_cache_key = cache_key
        return payload

    def get_sales_forecast(self, db: Session, days: int = 7) -> Dict[str, Any]:
        days = self._bounded_days(days)
        payload = self.get_dashboard_payload(db)
        if not payload.get("success"):
            return payload
        key = "sales_forecast_7" if days <= 7 else "sales_forecast_30"
        return {
            "success": True,
            "model": payload["model"],
            "days": days,
            "forecast": payload[key][:days],
            "summary": payload["summary"],
            "generated_at": payload["generated_at"],
        }

    def get_revenue_prediction(self, db: Session, days: int = 30) -> Dict[str, Any]:
        days = self._bounded_days(days)
        payload = self.get_dashboard_payload(db)
        if not payload.get("success"):
            return payload
        forecast = payload["revenue_forecast"][:days]
        return {
            "success": True,
            "model": payload["model"],
            "days": days,
            "forecast": forecast,
            "predicted_revenue": round(sum(item["forecast_revenue"] for item in forecast), 2),
            "generated_at": payload["generated_at"],
        }

    def retrain(self, db: Session) -> Dict[str, Any]:
        self._dashboard_cache = None
        self._dashboard_cache_key = None
        payload = self.get_dashboard_payload(db, force_retrain=True)
        payload["retrained"] = payload.get("success", False)
        payload["retrained_at"] = datetime.utcnow().isoformat()
        return payload

    def load_daily_history(self, db: Session, days: int = 180) -> List[Dict[str, Any]]:
        end_date = datetime.utcnow().date()
        start_date = end_date - timedelta(days=days - 1)

        order_rows = (
            db.query(
                func.date(Order.created_at).label("day"),
                func.count(Order.id).label("orders"),
                func.coalesce(func.sum(Order.total_amount), 0).label("revenue"),
            )
            .filter(Order.created_at >= datetime.combine(start_date, datetime.min.time()))
            .filter(Order.status.notin_(list(self.excluded_statuses)))
            .group_by(func.date(Order.created_at))
            .all()
        )
        unit_rows = (
            db.query(
                func.date(Order.created_at).label("day"),
                func.coalesce(func.sum(OrderItem.quantity), 0).label("units"),
            )
            .join(OrderItem, Order.id == OrderItem.order_id)
            .filter(Order.created_at >= datetime.combine(start_date, datetime.min.time()))
            .filter(Order.status.notin_(list(self.excluded_statuses)))
            .group_by(func.date(Order.created_at))
            .all()
        )

        buckets: Dict[str, Dict[str, Any]] = {}
        for row in order_rows:
            buckets[str(row.day)] = {
                "date": str(row.day),
                "orders": int(row.orders or 0),
                "units": 0,
                "revenue": round(float(row.revenue or 0), 2),
            }
        for row in unit_rows:
            key = str(row.day)
            buckets.setdefault(key, {"date": key, "orders": 0, "units": 0, "revenue": 0.0})
            buckets[key]["units"] = int(row.units or 0)

        history = []
        for offset in range(days):
            day = (start_date + timedelta(days=offset)).isoformat()
            history.append(buckets.get(day, {"date": day, "orders": 0, "units": 0, "revenue": 0.0}))
        return history

    def get_product_demand_forecast(
        self,
        db: Session,
        days: int = 30,
        limit: int = 8,
        force_retrain: bool = False,
    ) -> List[Dict[str, Any]]:
        days = self._bounded_days(days)
        start = datetime.utcnow() - timedelta(days=180)
        rows = (
            db.query(
                Product.id,
                Product.name,
                Product.category,
                Product.stock,
                func.coalesce(func.sum(OrderItem.quantity), 0).label("units_sold"),
            )
            .join(OrderItem, Product.id == OrderItem.product_id)
            .join(Order, Order.id == OrderItem.order_id)
            .filter(Order.created_at >= start)
            .filter(Order.status.notin_(list(self.excluded_statuses)))
            .group_by(Product.id)
            .order_by(func.coalesce(func.sum(OrderItem.quantity), 0).desc())
            .limit(limit)
            .all()
        )

        product_results = []
        for row in rows:
            history = self.load_product_history(db, product_id=row.id, days=180)
            forecast_result = self._forecast_series(history, "units", periods=days)
            forecast = forecast_result.get("forecast", []) if forecast_result.get("success") else []
            recent_units = sum(item["units"] for item in history[-30:])
            previous_units = sum(item["units"] for item in history[-60:-30])
            forecast_units = int(round(sum(item["yhat"] for item in forecast)))
            growth_percent = self._growth_percent(forecast_units, previous_units or recent_units)

            product_results.append(
                {
                    "product_id": row.id,
                    "name": row.name,
                    "category": row.category,
                    "stock": int(row.stock or 0),
                    "historical_units_180": int(row.units_sold or 0),
                    "recent_units_30": int(recent_units),
                    "forecast_units_30": forecast_units,
                    "growth_percent": growth_percent,
                    "confidence": forecast_result.get("metrics", {}).get("confidence", "medium"),
                    "daily_forecast": self._format_metric_forecast(forecast, "forecast_units", integer=True),
                    "warning": forecast_result.get("error") if not forecast_result.get("success") else None,
                }
            )
        return product_results

    def load_product_history(self, db: Session, product_id: int, days: int = 180) -> List[Dict[str, Any]]:
        end_date = datetime.utcnow().date()
        start_date = end_date - timedelta(days=days - 1)
        rows = (
            db.query(
                func.date(Order.created_at).label("day"),
                func.coalesce(func.sum(OrderItem.quantity), 0).label("units"),
            )
            .join(OrderItem, Order.id == OrderItem.order_id)
            .filter(Order.created_at >= datetime.combine(start_date, datetime.min.time()))
            .filter(Order.status.notin_(list(self.excluded_statuses)))
            .filter(OrderItem.product_id == product_id)
            .group_by(func.date(Order.created_at))
            .all()
        )
        buckets = {str(row.day): int(row.units or 0) for row in rows}
        return [
            {
                "date": (start_date + timedelta(days=offset)).isoformat(),
                "units": buckets.get((start_date + timedelta(days=offset)).isoformat(), 0),
            }
            for offset in range(days)
        ]

    def _forecast_series(self, history: List[Dict[str, Any]], value_key: str, periods: int) -> Dict[str, Any]:
        try:
            import pandas as pd
            from prophet import Prophet
        except ImportError:
            return {
                "success": False,
                "error": "Prophet is not installed in the active environment. Install the prophet package and retrain.",
                "forecast": [],
            }

        rows = [
            {"ds": item["date"], "y": float(item.get(value_key, 0) or 0)}
            for item in history
            if item.get("date")
        ]
        if len(rows) < self.minimum_points or sum(row["y"] for row in rows) <= 0:
            return {
                "success": False,
                "error": f"Need at least {self.minimum_points} historical points with non-zero {value_key}.",
                "forecast": [],
            }

        try:
            df = pd.DataFrame(rows)
            df["ds"] = pd.to_datetime(df["ds"])
            df["y"] = df["y"].clip(lower=0)
            holidays = self._holiday_frame(df["ds"].min().year, datetime.utcnow().year + 1)

            model = Prophet(
                weekly_seasonality=True,
                yearly_seasonality=False,
                daily_seasonality=False,
                holidays=holidays,
                seasonality_mode="additive",
                interval_width=0.85,
                changepoint_prior_scale=0.08,
            )
            model.add_seasonality(name="monthly", period=30.5, fourier_order=5)
            model.fit(df)

            future = model.make_future_dataframe(periods=periods, freq="D", include_history=False)
            forecast_df = model.predict(future)
            fitted_df = model.predict(df[["ds"]])
            metrics = self._metrics(df["y"].tolist(), fitted_df["yhat"].tolist())

            forecast = []
            for _, row in forecast_df.iterrows():
                forecast.append(
                    {
                        "date": row["ds"].strftime("%Y-%m-%d"),
                        "yhat": max(0.0, float(row["yhat"])),
                        "yhat_lower": max(0.0, float(row["yhat_lower"])),
                        "yhat_upper": max(0.0, float(row["yhat_upper"])),
                    }
                )
            return {"success": True, "forecast": forecast, "metrics": metrics}
        except Exception as exc:
            logger.exception("Prophet training failed for %s", value_key)
            return {"success": False, "error": str(exc), "forecast": []}

    @staticmethod
    def _holiday_frame(start_year: int, end_year: int):
        import pandas as pd

        rows = []
        for year in range(start_year, end_year + 1):
            events = [
                ("Republic Day Sale", f"{year}-01-26", -2, 1),
                ("Valentine Demand", f"{year}-02-14", -4, 1),
                ("Holi Demand", f"{year}-03-03", -3, 2),
                ("Summer Sale", f"{year}-04-12", -2, 3),
                ("Independence Sale", f"{year}-08-15", -4, 1),
                ("Festive Sale", f"{year}-10-20", -7, 5),
                ("Black Friday", f"{year}-11-27", -5, 3),
                ("Year End Sale", f"{year}-12-25", -5, 6),
            ]
            for holiday, ds, lower_window, upper_window in events:
                rows.append(
                    {
                        "holiday": holiday,
                        "ds": pd.to_datetime(ds),
                        "lower_window": lower_window,
                        "upper_window": upper_window,
                    }
                )
        return pd.DataFrame(rows)

    def _summary(
        self,
        history: List[Dict[str, Any]],
        order_forecast: List[Dict[str, Any]],
        revenue_forecast: List[Dict[str, Any]],
        unit_forecast: List[Dict[str, Any]],
        product_demand: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        historical_orders = sum(item["orders"] for item in history)
        historical_units = sum(item["units"] for item in history)
        historical_revenue = sum(float(item["revenue"]) for item in history)
        recent_7_revenue = sum(float(item["revenue"]) for item in history[-7:])
        previous_7_revenue = sum(float(item["revenue"]) for item in history[-14:-7])
        next_7_revenue = sum(item["yhat"] for item in revenue_forecast[:7])
        next_30_revenue = sum(item["yhat"] for item in revenue_forecast)
        next_7_orders = sum(item["yhat"] for item in order_forecast[:7])
        next_30_orders = sum(item["yhat"] for item in order_forecast)
        next_30_units = sum(item["yhat"] for item in unit_forecast)
        top_product = product_demand[0]["name"] if product_demand else "No product demand yet"

        return {
            "historical_orders": int(historical_orders),
            "historical_units": int(historical_units),
            "historical_revenue": round(historical_revenue, 2),
            "average_order_value": round(historical_revenue / historical_orders, 2) if historical_orders else 0,
            "next_7_orders": int(round(next_7_orders)),
            "next_30_orders": int(round(next_30_orders)),
            "next_30_units": int(round(next_30_units)),
            "next_7_revenue": round(next_7_revenue, 2),
            "next_30_revenue": round(next_30_revenue, 2),
            "recent_7_revenue": round(recent_7_revenue, 2),
            "previous_7_revenue": round(previous_7_revenue, 2),
            "growth_percent": self._growth_percent(next_7_revenue, previous_7_revenue or recent_7_revenue),
            "top_product": top_product,
            "stock_watch_count": sum(1 for item in product_demand if item["stock"] < max(8, item["forecast_units_30"] * 0.25)),
        }

    def _analytics(self, db: Session, history: List[Dict[str, Any]]) -> Dict[str, Any]:
        weekday = [
            {"day": "Mon", "orders": 0, "revenue": 0.0},
            {"day": "Tue", "orders": 0, "revenue": 0.0},
            {"day": "Wed", "orders": 0, "revenue": 0.0},
            {"day": "Thu", "orders": 0, "revenue": 0.0},
            {"day": "Fri", "orders": 0, "revenue": 0.0},
            {"day": "Sat", "orders": 0, "revenue": 0.0},
            {"day": "Sun", "orders": 0, "revenue": 0.0},
        ]
        for item in history:
            index = datetime.fromisoformat(item["date"]).weekday()
            weekday[index]["orders"] += int(item["orders"])
            weekday[index]["revenue"] += float(item["revenue"])

        weekday_days = [item for item in weekday[:5]]
        weekend_days = [item for item in weekday[5:]]
        weekday_avg = sum(item["revenue"] for item in weekday_days) / max(1, len(weekday_days))
        weekend_avg = sum(item["revenue"] for item in weekend_days) / max(1, len(weekend_days))

        category_rows = (
            db.query(Product.category, func.coalesce(func.sum(OrderItem.quantity), 0).label("units"))
            .join(OrderItem, Product.id == OrderItem.product_id)
            .join(Order, Order.id == OrderItem.order_id)
            .filter(Order.status.notin_(list(self.excluded_statuses)))
            .group_by(Product.category)
            .order_by(func.coalesce(func.sum(OrderItem.quantity), 0).desc())
            .limit(8)
            .all()
        )
        status_rows = db.query(Order.status, func.count(Order.id)).group_by(Order.status).all()

        return {
            "weekday_sales": [
                {
                    "day": item["day"],
                    "orders": int(item["orders"]),
                    "revenue": round(float(item["revenue"]), 2),
                }
                for item in weekday
            ],
            "weekend_lift_percent": self._growth_percent(weekend_avg, weekday_avg),
            "top_categories": [
                {"category": row.category or "Unknown", "units": int(row.units or 0)}
                for row in category_rows
            ],
            "status_mix": [
                {"status": row.status or "Unknown", "count": int(row[1] or 0)}
                for row in status_rows
            ],
        }

    def _business_insights(
        self,
        summary: Dict[str, Any],
        analytics: Dict[str, Any],
        product_demand: List[Dict[str, Any]],
    ) -> List[str]:
        insights = []
        growth = summary.get("growth_percent", 0)
        if growth > 8:
            insights.append(f"Demand is projected to grow {growth:.1f}% next week; keep fast-moving inventory visible in campaigns.")
        elif growth < -8:
            insights.append(f"Demand is projected to soften {abs(growth):.1f}% next week; consider targeted bundles or short promotions.")
        else:
            insights.append("Demand is expected to remain steady next week, with room to optimize margin instead of discounting broadly.")

        weekend_lift = analytics.get("weekend_lift_percent", 0)
        if weekend_lift > 12:
            insights.append(f"Weekend revenue is {weekend_lift:.1f}% stronger than weekdays; schedule launches and paid pushes around Friday evening.")
        elif weekend_lift < -8:
            insights.append("Weekday revenue is carrying more demand than weekends; replenish operational stock before Monday traffic.")

        if product_demand:
            top = product_demand[0]
            insights.append(f"{top['name']} leads the product demand forecast with {top['forecast_units_30']} units expected over 30 days.")

        if summary.get("stock_watch_count", 0) > 0:
            insights.append(f"{summary['stock_watch_count']} high-demand products may need replenishment before the forecast window closes.")

        if summary.get("average_order_value", 0) > 0:
            insights.append(f"Average order value is Rs {summary['average_order_value']:,.0f}; protect basket size with recommendations on forecast-leading categories.")

        return insights[:5]

    @staticmethod
    def _metrics(actual: List[float], predicted: List[float]) -> Dict[str, Any]:
        pairs = [(a, p) for a, p in zip(actual, predicted) if a is not None and p is not None]
        if not pairs:
            return {}
        abs_errors = [abs(a - p) for a, p in pairs]
        mae = sum(abs_errors) / len(abs_errors)
        non_zero = [(a, p) for a, p in pairs if a > 0]
        mape = (
            sum(abs((a - p) / a) for a, p in non_zero) / len(non_zero) * 100
            if non_zero
            else 0
        )
        confidence = "high" if mape < 18 else "medium" if mape < 35 else "directional"
        return {"mae": round(mae, 2), "mape": round(mape, 2), "confidence": confidence}

    @staticmethod
    def _format_metric_forecast(
        forecast: List[Dict[str, Any]],
        value_name: str,
        integer: bool,
    ) -> List[Dict[str, Any]]:
        rows = []
        for item in forecast:
            value = item.get("yhat", 0)
            lower = item.get("yhat_lower", 0)
            upper = item.get("yhat_upper", 0)
            rows.append(
                {
                    "date": item["date"],
                    value_name: int(round(value)) if integer else round(float(value), 2),
                    "lower": int(round(lower)) if integer else round(float(lower), 2),
                    "upper": int(round(upper)) if integer else round(float(upper), 2),
                }
            )
        return rows

    @staticmethod
    def _growth_percent(current: float, previous: float) -> float:
        if previous <= 0:
            return 100.0 if current > 0 else 0.0
        return round(((current - previous) / previous) * 100, 1)

    @staticmethod
    def _bounded_days(days: int) -> int:
        return max(1, min(int(days or 30), 30))

    @staticmethod
    def _has_trainable_signal(history: List[Dict[str, Any]]) -> bool:
        active_days = sum(1 for item in history if item.get("orders", 0) > 0 or item.get("units", 0) > 0)
        return active_days >= 30 and sum(float(item.get("revenue", 0) or 0) for item in history) > 0

    @staticmethod
    def _cache_key(history: List[Dict[str, Any]], salt: str) -> str:
        payload = json.dumps({"salt": salt, "history": history}, sort_keys=True)
        return hashlib.md5(payload.encode("utf-8")).hexdigest()


prophet_forecasting_service = ProphetForecastingService()
