from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from statistics import mean
from typing import Any, Dict, List

from sqlalchemy.orm import Session

from app.models import Order


class OrderForecastDataService:
    """Database-backed order aggregation and lightweight forecasting helpers."""

    revenue_excluded_statuses = {"Cancelled", "Returned"}

    def get_forecast_data(self, db: Session) -> List[Dict[str, Any]]:
        """Aggregate real orders by day for the forecasting dashboard API."""
        buckets: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"totalOrders": 0, "revenue": 0.0})
        orders = db.query(Order).order_by(Order.created_at.asc()).all()

        for order in orders:
            if not order.created_at:
                continue
            day = order.created_at.date().isoformat()
            buckets[day]["totalOrders"] += 1
            if order.status not in self.revenue_excluded_statuses:
                buckets[day]["revenue"] += float(order.total_amount or 0)

        return [
            {
                "date": day,
                "totalOrders": int(values["totalOrders"]),
                "revenue": round(float(values["revenue"]), 2),
            }
            for day, values in sorted(buckets.items())
        ]

    def fill_missing_dates(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not records:
            return []

        normalized = {
            item["date"]: {
                "date": item["date"],
                "totalOrders": int(item.get("totalOrders") or item.get("orders") or 0),
                "revenue": float(item.get("revenue") or 0),
            }
            for item in records
            if item.get("date")
        }
        if not normalized:
            return []

        start = datetime.fromisoformat(min(normalized)).date()
        end = datetime.fromisoformat(max(normalized)).date()
        days = (end - start).days

        filled = []
        for offset in range(days + 1):
            day = (start + timedelta(days=offset)).isoformat()
            filled.append(normalized.get(day, {"date": day, "totalOrders": 0, "revenue": 0.0}))
        return filled

    def moving_average_forecast(self, records: List[Dict[str, Any]], horizon: int = 7) -> List[Dict[str, Any]]:
        history = self.fill_missing_dates(records)
        if not history:
            return []

        order_values = [float(item["totalOrders"]) for item in history]
        revenue_values = [float(item["revenue"]) for item in history]
        window = min(7, len(history))
        last_date = datetime.fromisoformat(history[-1]["date"]).date()

        order_trend = self._trend(order_values[-14:])
        revenue_trend = self._trend(revenue_values[-14:])
        forecast = []

        rolling_orders = order_values[:]
        rolling_revenue = revenue_values[:]
        for step in range(1, horizon + 1):
            next_orders = max(0, mean(rolling_orders[-window:]) + (order_trend * step))
            next_revenue = max(0, mean(rolling_revenue[-window:]) + (revenue_trend * step))
            forecast.append(
                {
                    "date": (last_date + timedelta(days=step)).isoformat(),
                    "forecastOrders": int(round(next_orders)),
                    "forecastRevenue": round(float(next_revenue), 2),
                }
            )
            rolling_orders.append(next_orders)
            rolling_revenue.append(next_revenue)

        return forecast

    def summarize(self, records: List[Dict[str, Any]]) -> Dict[str, Any]:
        history = self.fill_missing_dates(records)
        total_orders = sum(int(item["totalOrders"]) for item in history)
        total_revenue = sum(float(item["revenue"]) for item in history)
        days = len(history)
        forecast = self.moving_average_forecast(history, horizon=7)
        growth = self.sales_growth(history)

        return {
            "totalOrders": total_orders,
            "totalRevenue": round(total_revenue, 2),
            "averageDailySales": round(total_revenue / days, 2) if days else 0,
            "forecastedNext7Days": sum(item["forecastOrders"] for item in forecast),
            "recordCount": days,
            "salesGrowth": growth,
        }

    def weekly_revenue_comparison(self, records: List[Dict[str, Any]]) -> Dict[str, Any]:
        history = self.fill_missing_dates(records)
        current = history[-7:]
        previous = history[-14:-7]

        return {
            "labels": [item["date"][-5:] for item in current],
            "currentWeek": [round(float(item["revenue"]), 2) for item in current],
            "previousWeek": [round(float(item["revenue"]), 2) for item in previous] if previous else [],
        }

    def sales_growth(self, records: List[Dict[str, Any]]) -> Dict[str, Any]:
        history = self.fill_missing_dates(records)
        if len(history) < 2:
            return {"percent": 0, "direction": "flat", "currentRevenue": 0, "previousRevenue": 0}

        current = sum(float(item["revenue"]) for item in history[-7:])
        previous = sum(float(item["revenue"]) for item in history[-14:-7])
        if previous <= 0:
            percent = 100 if current > 0 else 0
        else:
            percent = ((current - previous) / previous) * 100

        return {
            "percent": round(percent, 1),
            "direction": "up" if percent > 2 else "down" if percent < -2 else "flat",
            "currentRevenue": round(current, 2),
            "previousRevenue": round(previous, 2),
        }

    @staticmethod
    def _trend(values: List[float]) -> float:
        if len(values) < 2:
            return 0.0
        midpoint = max(1, len(values) // 2)
        first = values[:midpoint]
        second = values[midpoint:]
        return (mean(second) - mean(first)) / max(1, len(second))


order_forecast_service = OrderForecastDataService()
