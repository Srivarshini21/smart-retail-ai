from __future__ import annotations

import copy
import csv
import io
import json
import logging
import math
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from sqlalchemy import case, func
from sqlalchemy.orm import Session, selectinload

from app.models import CartItem, Order, OrderItem, Product, User, UserActivity, Session as UserSession

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AnomalyDateWindow:
    """Resolved date range used by the anomaly APIs."""

    period: str
    start: datetime
    end: datetime

    @property
    def days(self) -> int:
        return max(1, (self.end.date() - self.start.date()).days + 1)

    def as_dict(self) -> Dict[str, str]:
        return {
            "period": self.period,
            "start_date": self.start.date().isoformat(),
            "end_date": self.end.date().isoformat(),
            "days": self.days,
        }


@dataclass(frozen=True)
class AnomalyConfig:
    """Centralized thresholds so detection rules are easy to tune."""

    rolling_window: int = 7
    min_baseline_days: int = 5
    zscore_threshold: float = 2.35
    high_zscore_threshold: float = 3.35
    severe_delta_percent: float = 75.0
    min_revenue_baseline: float = 500.0
    min_order_baseline: float = 2.0
    product_min_units: int = 3
    product_growth_percent: float = 120.0
    product_decline_percent: float = -55.0
    product_risk_rate_percent: float = 25.0
    suspicious_user_order_count: int = 5
    suspicious_user_payment_rate: float = 45.0
    cache_ttl_seconds: int = 120
    max_feed_items: int = 200


class AnomalyDetectionService:
    """AI analytics service for sales, revenue, product, payment, and activity anomalies.

    The service reads from the existing SQLite schema only. It combines time-series
    rolling statistics, z-score analysis, optional Isolation Forest detection when
    scikit-learn is installed, and robust statistical fallbacks for environments
    where ML extras are unavailable.
    """

    cancelled_statuses = {"cancelled", "fraud"}
    returned_statuses = {"returned"}
    risky_return_states = {"requested", "approved", "completed", "returned"}
    failed_payment_statuses = {"failed"}
    payment_risk_statuses = {"failed", "refunded"}

    def __init__(self, config: Optional[AnomalyConfig] = None) -> None:
        self.config = config or AnomalyConfig()
        self._cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

    # ---------------------------------------------------------------------
    # Public API
    # ---------------------------------------------------------------------
    def clear_cache(self) -> None:
        self._cache.clear()

    def get_comprehensive_anomaly_report(
        self,
        db: Session,
        period: str = "30d",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        force_recalculate: bool = False,
    ) -> Dict[str, Any]:
        """Return the full anomaly dashboard payload."""

        window = self._resolve_window(db, period, start_date, end_date)
        cache_key = self._cache_key(db, window)
        now = time.time()

        if not force_recalculate and cache_key in self._cache:
            cached_at, cached_payload = self._cache[cache_key]
            if now - cached_at <= self.config.cache_ttl_seconds:
                payload = copy.deepcopy(cached_payload)
                payload["cache"] = {"hit": True, "cached_at": payload.get("generated_at")}
                return payload

        try:
            payload = self._build_report(db, window)
            self._cache[cache_key] = (now, copy.deepcopy(payload))
            payload["cache"] = {"hit": False, "cached_at": payload.get("generated_at")}
            return payload
        except Exception as exc:
            logger.exception("Anomaly report generation failed")
            return {
                "success": False,
                "error": str(exc),
                "generated_at": datetime.utcnow().isoformat(),
                "filters": window.as_dict(),
                "summary": self._empty_summary(),
                "anomalies": [],
                "insights": ["Anomaly analysis could not be completed. Check server logs for details."],
            }

    def get_summary(
        self,
        db: Session,
        period: str = "30d",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload = self.get_comprehensive_anomaly_report(db, period, start_date, end_date)
        return {
            "success": payload.get("success", False),
            "generated_at": payload.get("generated_at"),
            "filters": payload.get("filters", {}),
            "summary": payload.get("summary", {}),
            "cards": payload.get("cards", []),
            "severity_counts": payload.get("severity_counts", {}),
            "type_counts": payload.get("type_counts", {}),
            "insights": payload.get("insights", []),
            "model_status": payload.get("model_status", {}),
        }

    def get_sales_anomalies(
        self,
        db: Session,
        period: str = "30d",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload = self.get_comprehensive_anomaly_report(db, period, start_date, end_date)
        return {
            "success": payload.get("success", False),
            "generated_at": payload.get("generated_at"),
            "filters": payload.get("filters", {}),
            "anomalies": payload.get("sales_anomalies", []),
            "series": payload.get("charts", {}).get("sales_anomaly_series", []),
            "insights": [item for item in payload.get("insights", []) if "Sales" in item or "orders" in item.lower()],
        }

    def get_revenue_anomalies(
        self,
        db: Session,
        period: str = "30d",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload = self.get_comprehensive_anomaly_report(db, period, start_date, end_date)
        return {
            "success": payload.get("success", False),
            "generated_at": payload.get("generated_at"),
            "filters": payload.get("filters", {}),
            "anomalies": payload.get("revenue_anomalies", []),
            "series": payload.get("charts", {}).get("revenue_anomaly_series", []),
            "forecast_vs_actual": payload.get("charts", {}).get("forecast_vs_actual", []),
        }

    def get_product_anomalies(
        self,
        db: Session,
        period: str = "30d",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload = self.get_comprehensive_anomaly_report(db, period, start_date, end_date)
        return {
            "success": payload.get("success", False),
            "generated_at": payload.get("generated_at"),
            "filters": payload.get("filters", {}),
            "anomalies": payload.get("product_anomalies", []),
            "heatmap": payload.get("charts", {}).get("product_heatmap", []),
        }

    def get_suspicious_activity(
        self,
        db: Session,
        period: str = "30d",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload = self.get_comprehensive_anomaly_report(db, period, start_date, end_date)
        return {
            "success": payload.get("success", False),
            "generated_at": payload.get("generated_at"),
            "filters": payload.get("filters", {}),
            "anomalies": payload.get("suspicious_activity", []),
            "chart": payload.get("charts", {}).get("suspicious_activity_series", []),
            "user_anomalies": payload.get("user_anomalies", []),
            "payment_anomalies": payload.get("payment_anomalies", []),
        }

    def get_daily_anomaly_trends(
        self,
        db: Session,
        period: str = "30d",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload = self.get_comprehensive_anomaly_report(db, period, start_date, end_date)
        return {
            "success": payload.get("success", False),
            "generated_at": payload.get("generated_at"),
            "filters": payload.get("filters", {}),
            "daily_trends": payload.get("charts", {}).get("daily_anomaly_trends", []),
            "weekly_comparison": payload.get("charts", {}).get("weekly_comparison", []),
            "monthly_comparison": payload.get("charts", {}).get("monthly_comparison", []),
            "forecast_vs_actual": payload.get("charts", {}).get("forecast_vs_actual", []),
        }

    def recalculate(
        self,
        db: Session,
        period: str = "30d",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.clear_cache()
        payload = self.get_comprehensive_anomaly_report(
            db,
            period=period,
            start_date=start_date,
            end_date=end_date,
            force_recalculate=True,
        )
        payload["recalculated"] = payload.get("success", False)
        payload["recalculated_at"] = datetime.utcnow().isoformat()
        return payload

    def export_report(
        self,
        db: Session,
        export_format: str = "json",
        period: str = "30d",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Tuple[str, str, str]:
        """Return export content, media type, and filename."""

        payload = self.get_comprehensive_anomaly_report(db, period, start_date, end_date)
        stamp = datetime.utcnow().strftime("%Y%m%d-%H%M%S")
        export_format = (export_format or "json").lower()

        if export_format == "csv":
            buffer = io.StringIO()
            writer = csv.DictWriter(
                buffer,
                fieldnames=[
                    "id",
                    "date",
                    "type",
                    "severity",
                    "title",
                    "message",
                    "metric",
                    "value",
                    "expected",
                    "delta_percent",
                    "method",
                ],
            )
            writer.writeheader()
            for anomaly in payload.get("anomalies", []):
                writer.writerow(
                    {
                        "id": anomaly.get("id", ""),
                        "date": anomaly.get("date", ""),
                        "type": anomaly.get("type", ""),
                        "severity": anomaly.get("severity", ""),
                        "title": anomaly.get("title", ""),
                        "message": anomaly.get("message", ""),
                        "metric": anomaly.get("metric", ""),
                        "value": anomaly.get("value", ""),
                        "expected": anomaly.get("expected", ""),
                        "delta_percent": anomaly.get("delta_percent", ""),
                        "method": anomaly.get("method", ""),
                    }
                )
            return buffer.getvalue(), "text/csv", f"anomaly-report-{stamp}.csv"

        return json.dumps(payload, indent=2, default=str), "application/json", f"anomaly-report-{stamp}.json"

    # Compatibility wrappers for existing analytics dashboard previews.
    def detect_anomalies_isolation_forest(self, db: Session) -> List[Dict[str, Any]]:
        payload = self.get_comprehensive_anomaly_report(db)
        return [
            anomaly
            for anomaly in payload.get("anomalies", [])
            if anomaly.get("method") in {"isolation_forest", "robust_multivariate"}
        ]

    def detect_anomalies_zscore(self, db: Session) -> List[Dict[str, Any]]:
        payload = self.get_comprehensive_anomaly_report(db)
        return [
            anomaly
            for anomaly in payload.get("anomalies", [])
            if "zscore" in anomaly.get("method", "") or "moving_average" in anomaly.get("method", "")
        ]

    def detect_anomalies_simple(self, db: Session) -> List[Dict[str, Any]]:
        payload = self.get_comprehensive_anomaly_report(db)
        return payload.get("suspicious_activity", [])[: self.config.max_feed_items]

    def detect_user_anomalies(self, db: Session) -> List[Dict[str, Any]]:
        payload = self.get_comprehensive_anomaly_report(db)
        return payload.get("user_anomalies", [])

    def get_live_anomaly_feed(self, db: Session, limit: int = 20) -> List[Dict[str, Any]]:
        payload = self.get_comprehensive_anomaly_report(db)
        return payload.get("anomalies", [])[:limit]

    def get_anomaly_heatmap_data(self, db: Session) -> Dict[str, Any]:
        """Return day/hour order counts for legacy chart consumers."""

        end_date = datetime.utcnow()
        start_date = end_date - timedelta(days=30)
        orders = (
            db.query(Order.created_at)
            .filter(Order.created_at >= start_date, Order.created_at <= end_date)
            .all()
        )
        heatmap: Dict[int, Dict[int, int]] = {day: {hour: 0 for hour in range(24)} for day in range(7)}
        for (created_at,) in orders:
            if not created_at:
                continue
            heatmap[created_at.weekday()][created_at.hour] += 1
        return heatmap

    def get_fraud_metrics(self, db: Session) -> Dict[str, Any]:
        payload = self.get_comprehensive_anomaly_report(db)
        total_orders = db.query(Order).count()
        cancelled_orders = db.query(Order).filter(func.lower(Order.status).in_(list(self.cancelled_statuses))).count()
        summary = payload.get("summary", {})
        period_orders = max(1, int(summary.get("orders_scanned", 0) or total_orders or 1))
        detected = int(summary.get("total_anomalies", 0) or len(payload.get("anomalies", [])))
        return {
            "total_orders": total_orders,
            "orders_scanned": summary.get("orders_scanned", 0),
            "cancelled_orders": cancelled_orders,
            "cancellation_rate": self._round(summary.get("cancellation_rate", 0)),
            "detected_anomalies": detected,
            "fraud_rate": self._round(detected / period_orders * 100),
            "risk_score": summary.get("risk_score", 0),
            "revenue_risk_alerts": summary.get("revenue_risk_alerts", 0),
            "suspicious_activity_alerts": summary.get("suspicious_activity_alerts", 0),
        }

    def mark_as_fraud(self, order_id: int, db: Session) -> bool:
        order = db.query(Order).filter(Order.id == order_id).first()
        if not order:
            return False
        order.status = "Fraud"
        db.commit()
        self.clear_cache()
        return True

    # ------------------------------------------------------------------
    # Report construction
    # ------------------------------------------------------------------
    def _build_report(self, db: Session, window: AnomalyDateWindow) -> Dict[str, Any]:
        load_start = window.start - timedelta(days=max(45, self.config.rolling_window * 5))
        order_rows = self._load_order_rows(db, load_start, window.end)
        daily_frame = self._build_daily_frame(db, order_rows, load_start, window.end)
        daily_frame = self._with_expectations(daily_frame)

        sales_anomalies = self._detect_sales_anomalies(daily_frame, window)
        revenue_anomalies = self._detect_revenue_anomalies(daily_frame, window)
        multivariate_anomalies, method_status = self._detect_multivariate_anomalies(daily_frame, window)
        product_anomalies, product_heatmap = self._detect_product_anomalies(db, window)
        payment_anomalies = self._detect_payment_anomalies(order_rows, daily_frame, window)
        user_anomalies = self._detect_customer_anomalies(db, order_rows, window)
        activity_anomalies = self._detect_activity_anomalies(db, daily_frame, window)
        suspicious_activity = self._dedupe_anomalies(payment_anomalies + user_anomalies + activity_anomalies)

        all_anomalies = self._dedupe_anomalies(
            sales_anomalies
            + revenue_anomalies
            + multivariate_anomalies
            + product_anomalies
            + suspicious_activity
        )
        all_anomalies = self._sort_anomalies(all_anomalies)[: self.config.max_feed_items]

        charts = self._build_charts(daily_frame, all_anomalies, product_heatmap, window)
        summary = self._build_summary(daily_frame, all_anomalies, product_anomalies, suspicious_activity, window)
        insights = self._build_insights(summary, all_anomalies, product_anomalies, charts, window)
        severity_counts = Counter(anomaly.get("severity", "low") for anomaly in all_anomalies)
        type_counts = Counter(anomaly.get("type", "unknown") for anomaly in all_anomalies)

        return {
            "success": True,
            "generated_at": datetime.utcnow().isoformat(),
            "filters": window.as_dict(),
            "model_status": {
                **method_status,
                "zscore": "ready",
                "moving_average": "ready",
                "time_series": "ready",
                "data_source": "SQLite orders/products/users/order_items/user_activities/sessions/cart_items",
                "schema_mutated": False,
            },
            "summary": summary,
            "cards": self._summary_cards(summary),
            "severity_counts": dict(severity_counts),
            "type_counts": dict(type_counts),
            "anomalies": all_anomalies,
            "sales_anomalies": sales_anomalies,
            "revenue_anomalies": revenue_anomalies,
            "product_anomalies": product_anomalies,
            "payment_anomalies": payment_anomalies,
            "user_anomalies": user_anomalies,
            "activity_anomalies": activity_anomalies,
            "suspicious_activity": suspicious_activity,
            "charts": charts,
            "heatmap_data": self.get_anomaly_heatmap_data(db),
            "fraud_metrics": {
                "orders_scanned": summary.get("orders_scanned", 0),
                "detected_anomalies": summary.get("total_anomalies", 0),
                "fraud_rate": summary.get("fraud_rate", 0),
                "cancellation_rate": summary.get("cancellation_rate", 0),
                "risk_score": summary.get("risk_score", 0),
            },
            "insights": insights,
        }

    def _load_order_rows(self, db: Session, start: datetime, end: datetime) -> List[Dict[str, Any]]:
        orders = (
            db.query(Order)
            .options(selectinload(Order.items), selectinload(Order.user))
            .filter(Order.created_at >= start, Order.created_at <= end)
            .order_by(Order.created_at.asc())
            .all()
        )
        rows = []
        for order in orders:
            created_at = order.created_at or datetime.utcnow()
            status = (order.status or "").lower()
            payment_status = (order.payment_status or "").lower()
            return_status = (order.return_status or "").lower()
            cancelled = status in self.cancelled_statuses
            returned = status in self.returned_statuses or return_status in self.risky_return_states
            failed_payment = payment_status in self.failed_payment_statuses
            payment_risk = payment_status in self.payment_risk_statuses
            total_amount = float(order.total_amount or 0)
            units = sum(int(item.quantity or 0) for item in order.items)
            realized_revenue = 0.0 if cancelled or returned or failed_payment else total_amount

            rows.append(
                {
                    "order_id_db": order.id,
                    "order_id": order.order_number,
                    "date": created_at.date().isoformat(),
                    "created_at": created_at,
                    "timestamp": created_at.isoformat(),
                    "user_id": order.user_id,
                    "user_email": order.user.email if order.user else None,
                    "status": order.status or "Unknown",
                    "payment_method": order.payment_method or "Unknown",
                    "payment_status": order.payment_status or "Unknown",
                    "payment_reference": order.payment_reference,
                    "total_amount": total_amount,
                    "realized_revenue": realized_revenue,
                    "units": units,
                    "item_count": len(order.items),
                    "cancelled": 1 if cancelled else 0,
                    "returned": 1 if returned else 0,
                    "failed_payment": 1 if failed_payment else 0,
                    "payment_risk": 1 if payment_risk else 0,
                    "online_order": 1 if (order.payment_method or "").lower() == "online" else 0,
                    "cod_order": 1 if (order.payment_method or "").lower() == "cod" else 0,
                    "pending_payment": 1 if payment_status == "pending" else 0,
                    "missing_online_reference": 1
                    if (order.payment_method or "").lower() == "online" and not order.payment_reference
                    else 0,
                    "city": order.city,
                    "state": order.state,
                    "pincode": order.pincode,
                }
            )
        return rows

    def _build_daily_frame(
        self,
        db: Session,
        order_rows: List[Dict[str, Any]],
        load_start: datetime,
        end: datetime,
    ) -> pd.DataFrame:
        dates = pd.date_range(load_start.date(), end.date(), freq="D")
        daily = pd.DataFrame({"date": dates})
        daily["date_key"] = daily["date"].dt.strftime("%Y-%m-%d")

        if order_rows:
            orders_df = pd.DataFrame(order_rows)
            grouped = (
                orders_df.groupby("date")
                .agg(
                    orders=("order_id_db", "count"),
                    revenue=("realized_revenue", "sum"),
                    gross_revenue=("total_amount", "sum"),
                    units=("units", "sum"),
                    cancelled_orders=("cancelled", "sum"),
                    returned_orders=("returned", "sum"),
                    failed_payments=("failed_payment", "sum"),
                    payment_risks=("payment_risk", "sum"),
                    online_orders=("online_order", "sum"),
                    cod_orders=("cod_order", "sum"),
                    pending_payments=("pending_payment", "sum"),
                    missing_online_references=("missing_online_reference", "sum"),
                    unique_customers=("user_id", pd.Series.nunique),
                )
                .reset_index()
                .rename(columns={"date": "date_key"})
            )
            daily = daily.merge(grouped, on="date_key", how="left")

        daily = self._merge_activity_frame(db, daily, load_start, end)
        daily = self._merge_session_frame(db, daily, load_start, end)
        daily = self._merge_cart_frame(db, daily, load_start, end)

        numeric_columns = [
            "orders",
            "revenue",
            "gross_revenue",
            "units",
            "cancelled_orders",
            "returned_orders",
            "failed_payments",
            "payment_risks",
            "online_orders",
            "cod_orders",
            "pending_payments",
            "missing_online_references",
            "unique_customers",
            "activity_events",
            "activity_users",
            "activity_ips",
            "cart_events",
            "sessions",
            "active_sessions",
            "session_ips",
        ]
        for column in numeric_columns:
            if column not in daily.columns:
                daily[column] = 0
            daily[column] = daily[column].fillna(0).astype(float)

        daily["date"] = daily["date"].dt.strftime("%Y-%m-%d")
        daily["date_dt"] = pd.to_datetime(daily["date"])
        daily["order_risk_events"] = daily["cancelled_orders"] + daily["returned_orders"] + daily["failed_payments"]
        daily["traffic_events"] = daily["activity_events"] + daily["sessions"] + daily["cart_events"]
        return daily

    def _merge_activity_frame(self, db: Session, daily: pd.DataFrame, start: datetime, end: datetime) -> pd.DataFrame:
        activities = (
            db.query(UserActivity)
            .filter(UserActivity.created_at >= start, UserActivity.created_at <= end)
            .all()
        )
        if not activities:
            return daily

        rows = []
        for activity in activities:
            created_at = activity.created_at or datetime.utcnow()
            activity_type = (activity.activity_type or "").lower()
            rows.append(
                {
                    "date_key": created_at.date().isoformat(),
                    "user_id": activity.user_id,
                    "ip_address": activity.ip_address,
                    "cart_signal": 1 if "cart" in activity_type or "checkout" in activity_type else 0,
                }
            )
        frame = pd.DataFrame(rows)
        grouped = (
            frame.groupby("date_key")
            .agg(
                activity_events=("date_key", "count"),
                activity_users=("user_id", pd.Series.nunique),
                activity_ips=("ip_address", pd.Series.nunique),
                cart_events=("cart_signal", "sum"),
            )
            .reset_index()
        )
        return daily.merge(grouped, on="date_key", how="left")

    def _merge_session_frame(self, db: Session, daily: pd.DataFrame, start: datetime, end: datetime) -> pd.DataFrame:
        sessions = (
            db.query(UserSession)
            .filter(UserSession.created_at >= start, UserSession.created_at <= end)
            .all()
        )
        if not sessions:
            return daily
        rows = []
        for session in sessions:
            created_at = session.created_at or datetime.utcnow()
            rows.append(
                {
                    "date_key": created_at.date().isoformat(),
                    "user_id": session.user_id,
                    "ip_address": session.ip_address,
                    "active": 1 if session.is_active else 0,
                }
            )
        frame = pd.DataFrame(rows)
        grouped = (
            frame.groupby("date_key")
            .agg(
                sessions=("date_key", "count"),
                active_sessions=("active", "sum"),
                session_ips=("ip_address", pd.Series.nunique),
            )
            .reset_index()
        )
        return daily.merge(grouped, on="date_key", how="left")

    def _merge_cart_frame(self, db: Session, daily: pd.DataFrame, start: datetime, end: datetime) -> pd.DataFrame:
        cart_items = db.query(CartItem).filter(CartItem.created_at >= start, CartItem.created_at <= end).all()
        if not cart_items:
            return daily
        rows = [{"date_key": (item.created_at or datetime.utcnow()).date().isoformat()} for item in cart_items]
        grouped = pd.DataFrame(rows).groupby("date_key").size().reset_index(name="active_cart_items")
        merged = daily.merge(grouped, on="date_key", how="left")
        if "cart_events" not in merged.columns:
            merged["cart_events"] = 0
        if "active_cart_items" not in merged.columns:
            merged["active_cart_items"] = 0
        merged["cart_events"] = merged["cart_events"].fillna(0) + merged["active_cart_items"].fillna(0)
        return merged.drop(columns=["active_cart_items"], errors="ignore")

    def _with_expectations(self, daily: pd.DataFrame) -> pd.DataFrame:
        frame = daily.copy()
        metrics = ["orders", "units", "revenue", "gross_revenue", "traffic_events", "order_risk_events"]
        for metric in metrics:
            rolling_mean = (
                frame[metric]
                .shift(1)
                .rolling(window=self.config.rolling_window, min_periods=self.config.min_baseline_days)
                .mean()
            )
            rolling_std = (
                frame[metric]
                .shift(1)
                .rolling(window=self.config.rolling_window, min_periods=self.config.min_baseline_days)
                .std()
            )
            fallback_mean = frame[metric].expanding(min_periods=1).mean().shift(1)
            fallback_std = frame[metric].expanding(min_periods=2).std().shift(1)
            frame[f"expected_{metric}"] = rolling_mean.fillna(fallback_mean).fillna(0)
            frame[f"std_{metric}"] = rolling_std.fillna(fallback_std).fillna(0)
        return frame

    # ------------------------------------------------------------------
    # Detection methods
    # ------------------------------------------------------------------
    def _detect_sales_anomalies(self, daily: pd.DataFrame, window: AnomalyDateWindow) -> List[Dict[str, Any]]:
        anomalies = []
        anomalies.extend(
            self._series_anomalies(
                daily,
                window,
                metric="orders",
                label="Orders",
                anomaly_type="sales",
                min_baseline=self.config.min_order_baseline,
                unit_label="orders",
            )
        )
        anomalies.extend(
            self._series_anomalies(
                daily,
                window,
                metric="units",
                label="Units Sold",
                anomaly_type="sales",
                min_baseline=self.config.min_order_baseline,
                unit_label="units",
            )
        )
        return self._dedupe_anomalies(anomalies)

    def _detect_revenue_anomalies(self, daily: pd.DataFrame, window: AnomalyDateWindow) -> List[Dict[str, Any]]:
        return self._series_anomalies(
            daily,
            window,
            metric="revenue",
            label="Revenue",
            anomaly_type="revenue",
            min_baseline=self.config.min_revenue_baseline,
            unit_label="revenue",
            money=True,
        )

    def _series_anomalies(
        self,
        daily: pd.DataFrame,
        window: AnomalyDateWindow,
        metric: str,
        label: str,
        anomaly_type: str,
        min_baseline: float,
        unit_label: str,
        money: bool = False,
    ) -> List[Dict[str, Any]]:
        anomalies: List[Dict[str, Any]] = []
        selected = self._selected_daily(daily, window)
        std_floor = max(1.0, self._std_floor(daily[metric].tolist()))

        for _, row in selected.iterrows():
            value = float(row.get(metric, 0) or 0)
            expected = float(row.get(f"expected_{metric}", 0) or 0)
            std = max(float(row.get(f"std_{metric}", 0) or 0), std_floor)
            if expected < min_baseline and value < min_baseline:
                continue

            delta = value - expected
            z_score = delta / std if std else 0
            delta_percent = self._growth_percent(value, expected)
            direction = "spike" if delta > 0 else "drop"

            is_high = z_score >= self.config.zscore_threshold and delta_percent >= 35
            is_low = (
                z_score <= -self.config.zscore_threshold
                and delta_percent <= -35
                and expected >= min_baseline
            )
            if not is_high and not is_low:
                continue

            severity = self._severity(abs(z_score), abs(delta_percent))
            value_label = self._money(value) if money else f"{value:.0f} {unit_label}"
            expected_label = self._money(expected) if money else f"{expected:.0f} expected"
            title = f"{label} {direction}"
            if anomaly_type == "revenue" and direction == "drop":
                title = "Revenue risk drop"
            elif anomaly_type == "sales" and direction == "spike":
                title = "Sales spike detected"

            anomalies.append(
                {
                    "id": f"{anomaly_type}:{metric}:{row['date']}:{direction}",
                    "date": row["date"],
                    "timestamp": f"{row['date']}T00:00:00",
                    "type": anomaly_type,
                    "category": "time_series",
                    "severity": severity,
                    "title": title,
                    "message": f"{label} {direction} on {row['date']}: {value_label} vs {expected_label}.",
                    "metric": metric,
                    "direction": direction,
                    "value": self._round(value),
                    "expected": self._round(expected),
                    "delta_percent": self._round(delta_percent),
                    "z_score": self._round(z_score),
                    "method": "moving_average_zscore",
                    "confidence": "high" if abs(z_score) >= self.config.high_zscore_threshold else "medium",
                }
            )
        return anomalies

    def _detect_multivariate_anomalies(
        self,
        daily: pd.DataFrame,
        window: AnomalyDateWindow,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
        features = [
            "orders",
            "revenue",
            "units",
            "cancelled_orders",
            "failed_payments",
            "unique_customers",
            "traffic_events",
        ]
        selected = self._selected_daily(daily, window)
        if len(daily) < 14 or selected.empty:
            return [], {"isolation_forest": "insufficient_data", "multivariate_fallback": "skipped"}

        try:
            from sklearn.ensemble import IsolationForest
            from sklearn.preprocessing import StandardScaler

            model_frame = daily[features].fillna(0)
            scaled = StandardScaler().fit_transform(model_frame)
            contamination = min(0.15, max(0.03, 4 / max(len(model_frame), 1)))
            model = IsolationForest(contamination=contamination, random_state=42)
            predictions = model.fit_predict(scaled)
            scores = model.decision_function(scaled)
            score_by_date = {
                str(daily.iloc[index]["date"]): float(scores[index])
                for index, prediction in enumerate(predictions)
                if prediction == -1
            }
            anomalies = []
            for _, row in selected.iterrows():
                date_key = row["date"]
                if date_key not in score_by_date:
                    continue
                anomalies.append(
                    {
                        "id": f"ml:daily:{date_key}",
                        "date": date_key,
                        "timestamp": f"{date_key}T00:00:00",
                        "type": "order_activity",
                        "category": "ml",
                        "severity": "high",
                        "title": "Multivariate anomaly",
                        "message": "Isolation Forest flagged a combined sales, revenue, payment, and traffic pattern.",
                        "metric": "daily_behavior",
                        "value": self._round(row["orders"]),
                        "expected": self._round(row["expected_orders"]),
                        "delta_percent": self._round(self._growth_percent(row["orders"], row["expected_orders"])),
                        "method": "isolation_forest",
                        "confidence": "medium",
                    }
                )
            return anomalies, {"isolation_forest": "ready", "multivariate_fallback": "not_needed"}
        except ImportError:
            logger.info("scikit-learn is not installed; using robust multivariate anomaly fallback.")
        except Exception:
            logger.exception("Isolation Forest failed; using robust multivariate anomaly fallback.")

        return self._robust_multivariate_fallback(daily, window), {
            "isolation_forest": "unavailable",
            "multivariate_fallback": "ready",
        }

    def _robust_multivariate_fallback(self, daily: pd.DataFrame, window: AnomalyDateWindow) -> List[Dict[str, Any]]:
        features = ["orders", "revenue", "units", "order_risk_events", "traffic_events"]
        selected = self._selected_daily(daily, window)
        medians = {feature: float(daily[feature].median() or 0) for feature in features}
        deviations = {}
        for feature in features:
            abs_dev = (daily[feature] - medians[feature]).abs()
            mad = float(abs_dev.median() or 0)
            deviations[feature] = mad * 1.4826 if mad > 0 else max(1.0, self._std_floor(daily[feature].tolist()))

        anomalies = []
        for _, row in selected.iterrows():
            scores = []
            for feature in features:
                scale = max(deviations[feature], 1.0)
                scores.append(abs((float(row[feature] or 0) - medians[feature]) / scale))
            composite = math.sqrt(sum(score * score for score in scores))
            if composite < 5.5:
                continue
            severity = "high" if composite >= 8 else "medium"
            anomalies.append(
                {
                    "id": f"robust:daily:{row['date']}",
                    "date": row["date"],
                    "timestamp": f"{row['date']}T00:00:00",
                    "type": "order_activity",
                    "category": "ml_fallback",
                    "severity": severity,
                    "title": "Combined activity anomaly",
                    "message": "Robust multivariate scoring found an unusual mix of sales, revenue, risk, and traffic signals.",
                    "metric": "daily_behavior",
                    "value": self._round(composite),
                    "expected": 0,
                    "delta_percent": 0,
                    "method": "robust_multivariate",
                    "confidence": "medium",
                }
            )
        return anomalies

    def _detect_product_anomalies(
        self,
        db: Session,
        window: AnomalyDateWindow,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        current = self._product_performance(db, window.start, window.end)
        previous_start = window.start - timedelta(days=window.days)
        previous_end = window.start - timedelta(seconds=1)
        previous = self._product_performance(db, previous_start, previous_end)
        product_ids = set(current.keys()) | set(previous.keys())
        products = {
            product.id: product
            for product in db.query(Product).filter(Product.id.in_(product_ids)).all()
        } if product_ids else {}

        anomalies = []
        heatmap = []
        for product_id in product_ids:
            product = products.get(product_id)
            if not product:
                continue
            cur = current.get(product_id, self._empty_product_stats(product))
            prev = previous.get(product_id, self._empty_product_stats(product))
            units = int(cur["units"])
            previous_units = int(prev["units"])
            order_count = int(cur["orders"])
            risk_count = int(cur["cancelled_orders"] + cur["returned_orders"])
            risk_rate = risk_count / max(1, order_count) * 100
            growth = self._growth_percent(units, previous_units)
            score = 0

            if previous_units >= self.config.product_min_units and growth <= self.config.product_decline_percent:
                severity = "high" if growth <= -75 else "medium"
                score += 36 if severity == "high" else 24
                anomalies.append(
                    self._product_anomaly(
                        product,
                        window,
                        "low_performing_product",
                        severity,
                        "Low-performing product",
                        f"{product.name} demand fell {abs(growth):.1f}% versus the prior comparable period.",
                        units,
                        previous_units,
                        growth,
                        "product_period_comparison",
                    )
                )

            if units >= self.config.product_min_units and growth >= self.config.product_growth_percent:
                severity = "high" if growth >= 250 else "medium"
                score += 34 if severity == "high" else 22
                anomalies.append(
                    self._product_anomaly(
                        product,
                        window,
                        "product_demand_growth",
                        severity,
                        "Abnormal product demand growth",
                        f"{product.name} is growing {growth:.1f}% above the prior comparable period.",
                        units,
                        previous_units,
                        growth,
                        "product_period_comparison",
                    )
                )

            if order_count >= 2 and risk_rate >= self.config.product_risk_rate_percent:
                severity = "high" if risk_rate >= 45 else "medium"
                score += 42 if severity == "high" else 26
                anomalies.append(
                    self._product_anomaly(
                        product,
                        window,
                        "return_cancellation_pattern",
                        severity,
                        "High return or cancellation pattern",
                        f"{product.name} has a {risk_rate:.1f}% return/cancellation rate in this window.",
                        risk_count,
                        order_count,
                        risk_rate,
                        "return_cancellation_rate",
                    )
                )

            if units >= 8 and int(product.stock or 0) <= max(2, round(units * 0.18)):
                score += 18

            heatmap.append(
                {
                    "product_id": product.id,
                    "name": product.name,
                    "category": product.category,
                    "units": units,
                    "previous_units": previous_units,
                    "revenue": self._round(cur["revenue"]),
                    "stock": int(product.stock or 0),
                    "risk_rate": self._round(risk_rate),
                    "growth_percent": self._round(growth),
                    "risk_score": min(100, int(score + min(35, risk_rate))),
                    "severity": "high" if score >= 42 or risk_rate >= 45 else "medium" if score >= 24 else "low",
                }
            )

        heatmap.sort(key=lambda item: (item["risk_score"], item["units"]), reverse=True)
        return self._dedupe_anomalies(anomalies), heatmap[:30]

    def _detect_payment_anomalies(
        self,
        order_rows: List[Dict[str, Any]],
        daily: pd.DataFrame,
        window: AnomalyDateWindow,
    ) -> List[Dict[str, Any]]:
        selected = [row for row in order_rows if window.start.date().isoformat() <= row["date"] <= window.end.date().isoformat()]
        anomalies: List[Dict[str, Any]] = []

        references = defaultdict(list)
        for row in selected:
            reference = row.get("payment_reference")
            if reference:
                references[reference].append(row)
            if row["missing_online_reference"]:
                anomalies.append(
                    self._order_anomaly(
                        row,
                        "payment",
                        "medium",
                        "Online payment missing reference",
                        f"Order {row['order_id']} is marked Online without a payment reference.",
                        "payment_integrity",
                        row["total_amount"],
                        0,
                    )
                )
            if row["failed_payment"] and row["total_amount"] >= 2500:
                anomalies.append(
                    self._order_anomaly(
                        row,
                        "payment",
                        "high",
                        "High-value failed payment",
                        f"Order {row['order_id']} has a failed payment on {self._money(row['total_amount'])}.",
                        "failed_payment",
                        row["total_amount"],
                        0,
                    )
                )
            if (
                row["cod_order"]
                and row["pending_payment"]
                and row["status"].lower() in {"delivered", "out for delivery"}
                and row["total_amount"] >= 3000
            ):
                anomalies.append(
                    self._order_anomaly(
                        row,
                        "payment",
                        "medium",
                        "COD payment collection risk",
                        f"Order {row['order_id']} is {row['status']} with pending COD payment.",
                        "cod_pending",
                        row["total_amount"],
                        0,
                    )
                )

        for reference, rows in references.items():
            if len(rows) <= 1:
                continue
            total = sum(row["total_amount"] for row in rows)
            severity = "high" if len(rows) >= 3 or total >= 5000 else "medium"
            first = rows[0]
            anomalies.append(
                {
                    "id": f"payment:duplicate:{reference}",
                    "date": first["date"],
                    "timestamp": first["timestamp"],
                    "type": "payment",
                    "category": "payment_integrity",
                    "severity": severity,
                    "title": "Duplicate payment reference",
                    "message": f"Payment reference {reference} appears on {len(rows)} orders.",
                    "metric": "duplicate_payment_reference",
                    "value": len(rows),
                    "expected": 1,
                    "delta_percent": self._growth_percent(len(rows), 1),
                    "method": "payment_rule",
                    "confidence": "high",
                }
            )

        anomalies.extend(
            self._series_anomalies(
                daily,
                window,
                metric="order_risk_events",
                label="Payment and order risk events",
                anomaly_type="payment",
                min_baseline=1,
                unit_label="events",
            )
        )
        return self._dedupe_anomalies(anomalies)

    def _detect_customer_anomalies(
        self,
        db: Session,
        order_rows: List[Dict[str, Any]],
        window: AnomalyDateWindow,
    ) -> List[Dict[str, Any]]:
        selected = [
            row
            for row in order_rows
            if row.get("user_id") and window.start.date().isoformat() <= row["date"] <= window.end.date().isoformat()
        ]
        if not selected:
            return []

        frame = pd.DataFrame(selected)
        grouped = (
            frame.groupby("user_id")
            .agg(
                order_count=("order_id_db", "count"),
                total_spent=("total_amount", "sum"),
                failed_payments=("failed_payment", "sum"),
                cancelled_orders=("cancelled", "sum"),
                returned_orders=("returned", "sum"),
                unique_days=("date", pd.Series.nunique),
                latest_timestamp=("created_at", "max"),
            )
            .reset_index()
        )
        emails = {
            user.id: user.email
            for user in db.query(User).filter(User.id.in_([int(item) for item in grouped["user_id"].tolist()])).all()
        }
        order_std = max(1.0, self._std_floor(grouped["order_count"].tolist()))
        order_mean = float(grouped["order_count"].mean() or 0)
        spend_std = max(1.0, self._std_floor(grouped["total_spent"].tolist()))
        spend_mean = float(grouped["total_spent"].mean() or 0)

        anomalies = []
        for _, row in grouped.iterrows():
            user_id = int(row["user_id"])
            order_count = int(row["order_count"])
            total_spent = float(row["total_spent"])
            risk_count = int(row["failed_payments"] + row["cancelled_orders"] + row["returned_orders"])
            risk_rate = risk_count / max(1, order_count) * 100
            order_z = (order_count - order_mean) / order_std
            spend_z = (total_spent - spend_mean) / spend_std
            latest = row["latest_timestamp"]
            latest_iso = latest.isoformat() if hasattr(latest, "isoformat") else datetime.utcnow().isoformat()
            latest_date = latest.date().isoformat() if hasattr(latest, "date") else window.end.date().isoformat()

            if order_count >= self.config.suspicious_user_order_count or order_z >= self.config.zscore_threshold:
                anomalies.append(
                    {
                        "id": f"customer:order_velocity:{user_id}",
                        "date": latest_date,
                        "timestamp": latest_iso,
                        "type": "customer",
                        "category": "customer_behavior",
                        "severity": "high" if order_count >= self.config.suspicious_user_order_count + 3 else "medium",
                        "title": "Abnormal customer order velocity",
                        "message": f"{emails.get(user_id, 'Customer')} placed {order_count} orders in the selected period.",
                        "metric": "customer_order_count",
                        "value": order_count,
                        "expected": self._round(order_mean),
                        "delta_percent": self._growth_percent(order_count, order_mean),
                        "z_score": self._round(order_z),
                        "method": "customer_zscore",
                        "confidence": "medium",
                        "user_id": user_id,
                        "user_email": emails.get(user_id),
                        "order_count": order_count,
                        "total_spent": self._round(total_spent),
                    }
                )

            if spend_z >= self.config.high_zscore_threshold and order_count >= 2:
                anomalies.append(
                    {
                        "id": f"customer:spend:{user_id}",
                        "date": latest_date,
                        "timestamp": latest_iso,
                        "type": "customer",
                        "category": "customer_behavior",
                        "severity": "high",
                        "title": "Abnormal customer spend",
                        "message": f"{emails.get(user_id, 'Customer')} spent {self._money(total_spent)} versus a cohort average of {self._money(spend_mean)}.",
                        "metric": "customer_spend",
                        "value": self._round(total_spent),
                        "expected": self._round(spend_mean),
                        "delta_percent": self._growth_percent(total_spent, spend_mean),
                        "z_score": self._round(spend_z),
                        "method": "customer_zscore",
                        "confidence": "medium",
                        "user_id": user_id,
                        "user_email": emails.get(user_id),
                        "order_count": order_count,
                        "total_spent": self._round(total_spent),
                    }
                )

            if risk_rate >= self.config.suspicious_user_payment_rate and order_count >= 2:
                anomalies.append(
                    {
                        "id": f"customer:risk_rate:{user_id}",
                        "date": latest_date,
                        "timestamp": latest_iso,
                        "type": "customer",
                        "category": "customer_behavior",
                        "severity": "high" if risk_rate >= 65 else "medium",
                        "title": "Customer risk pattern",
                        "message": f"{emails.get(user_id, 'Customer')} has {risk_rate:.1f}% failed, returned, or cancelled orders.",
                        "metric": "customer_risk_rate",
                        "value": self._round(risk_rate),
                        "expected": self.config.suspicious_user_payment_rate,
                        "delta_percent": self._growth_percent(risk_rate, self.config.suspicious_user_payment_rate),
                        "method": "customer_risk_rule",
                        "confidence": "high",
                        "user_id": user_id,
                        "user_email": emails.get(user_id),
                        "order_count": order_count,
                        "total_spent": self._round(total_spent),
                    }
                )

        burst_anomalies = self._detect_customer_bursts(frame, emails)
        return self._dedupe_anomalies(anomalies + burst_anomalies)

    def _detect_customer_bursts(self, frame: pd.DataFrame, emails: Dict[int, str]) -> List[Dict[str, Any]]:
        anomalies = []
        for user_id, group in frame.sort_values("created_at").groupby("user_id"):
            timestamps = [item for item in group["created_at"].tolist() if hasattr(item, "timestamp")]
            max_burst = 0
            burst_end = None
            for index, timestamp in enumerate(timestamps):
                count = sum(1 for other in timestamps[index:] if 0 <= (other - timestamp).total_seconds() <= 3600)
                if count > max_burst:
                    max_burst = count
                    burst_end = timestamp
            if max_burst < 4 or not burst_end:
                continue
            anomalies.append(
                {
                    "id": f"customer:burst:{int(user_id)}:{burst_end.date().isoformat()}",
                    "date": burst_end.date().isoformat(),
                    "timestamp": burst_end.isoformat(),
                    "type": "customer",
                    "category": "customer_behavior",
                    "severity": "high",
                    "title": "Rapid purchasing burst",
                    "message": f"{emails.get(int(user_id), 'Customer')} placed {max_burst} orders within one hour.",
                    "metric": "orders_per_hour",
                    "value": max_burst,
                    "expected": 1,
                    "delta_percent": self._growth_percent(max_burst, 1),
                    "method": "velocity_rule",
                    "confidence": "high",
                    "user_id": int(user_id),
                    "user_email": emails.get(int(user_id)),
                    "order_count": max_burst,
                    "total_spent": self._round(float(group["total_amount"].sum())),
                }
            )
        return anomalies

    def _detect_activity_anomalies(
        self,
        db: Session,
        daily: pd.DataFrame,
        window: AnomalyDateWindow,
    ) -> List[Dict[str, Any]]:
        anomalies = self._series_anomalies(
            daily,
            window,
            metric="traffic_events",
            label="Traffic and activity events",
            anomaly_type="traffic",
            min_baseline=2,
            unit_label="events",
        )

        recent_sessions = (
            db.query(
                UserSession.user_id,
                func.count(UserSession.id).label("session_count"),
                func.count(func.distinct(UserSession.ip_address)).label("ip_count"),
                func.max(UserSession.created_at).label("latest"),
            )
            .filter(UserSession.created_at >= window.start, UserSession.created_at <= window.end)
            .group_by(UserSession.user_id)
            .having(func.count(UserSession.id) >= 4)
            .all()
        )
        users = {
            user.id: user.email
            for user in db.query(User).filter(User.id.in_([row.user_id for row in recent_sessions])).all()
        } if recent_sessions else {}
        for row in recent_sessions:
            latest = row.latest or window.end
            severity = "high" if int(row.ip_count or 0) >= 4 else "medium"
            anomalies.append(
                {
                    "id": f"session:multi:{row.user_id}",
                    "date": latest.date().isoformat(),
                    "timestamp": latest.isoformat(),
                    "type": "traffic",
                    "category": "user_activity",
                    "severity": severity,
                    "title": "Unusual session activity",
                    "message": f"{users.get(row.user_id, 'Customer')} opened {int(row.session_count or 0)} sessions across {int(row.ip_count or 0)} IP addresses.",
                    "metric": "session_count",
                    "value": int(row.session_count or 0),
                    "expected": 1,
                    "delta_percent": self._growth_percent(int(row.session_count or 0), 1),
                    "method": "session_rule",
                    "confidence": "medium",
                    "user_id": row.user_id,
                    "user_email": users.get(row.user_id),
                }
            )
        return self._dedupe_anomalies(anomalies)

    # ------------------------------------------------------------------
    # Chart and summary builders
    # ------------------------------------------------------------------
    def _build_charts(
        self,
        daily: pd.DataFrame,
        anomalies: List[Dict[str, Any]],
        product_heatmap: List[Dict[str, Any]],
        window: AnomalyDateWindow,
    ) -> Dict[str, Any]:
        selected = self._selected_daily(daily, window).copy()
        anomaly_counts = self._anomaly_count_by_date(anomalies)

        sales_series = []
        revenue_series = []
        suspicious_series = []
        forecast_vs_actual = []
        daily_trends = []

        for _, row in selected.iterrows():
            date_key = row["date"]
            low = anomaly_counts[date_key].get("low", 0)
            medium = anomaly_counts[date_key].get("medium", 0)
            high = anomaly_counts[date_key].get("high", 0)

            sales_series.append(
                {
                    "date": date_key,
                    "orders": int(row["orders"]),
                    "expected_orders": self._round(row["expected_orders"]),
                    "units": int(row["units"]),
                    "expected_units": self._round(row["expected_units"]),
                    "anomaly_count": low + medium + high,
                }
            )
            revenue_series.append(
                {
                    "date": date_key,
                    "revenue": self._round(row["revenue"]),
                    "expected_revenue": self._round(row["expected_revenue"]),
                    "gross_revenue": self._round(row["gross_revenue"]),
                    "lower": self._round(max(0, row["expected_revenue"] - 2 * max(row["std_revenue"], 1))),
                    "upper": self._round(row["expected_revenue"] + 2 * max(row["std_revenue"], 1)),
                    "anomaly_count": low + medium + high,
                }
            )
            suspicious_series.append(
                {
                    "date": date_key,
                    "failed_payments": int(row["failed_payments"]),
                    "cancelled_orders": int(row["cancelled_orders"]),
                    "returned_orders": int(row["returned_orders"]),
                    "traffic_events": int(row["traffic_events"]),
                    "risk_events": int(row["order_risk_events"]),
                }
            )
            forecast_vs_actual.append(
                {
                    "date": date_key,
                    "actual_revenue": self._round(row["revenue"]),
                    "expected_revenue": self._round(row["expected_revenue"]),
                    "actual_orders": int(row["orders"]),
                    "expected_orders": self._round(row["expected_orders"]),
                    "revenue_delta_percent": self._round(self._growth_percent(row["revenue"], row["expected_revenue"])),
                }
            )
            daily_trends.append(
                {
                    "date": date_key,
                    "low": low,
                    "medium": medium,
                    "high": high,
                    "total": low + medium + high,
                }
            )

        return {
            "sales_anomaly_series": sales_series,
            "revenue_anomaly_series": revenue_series,
            "daily_anomaly_trends": daily_trends,
            "product_heatmap": product_heatmap,
            "suspicious_activity_series": suspicious_series,
            "forecast_vs_actual": forecast_vs_actual,
            "weekly_comparison": self._period_comparison(selected, anomalies, "W"),
            "monthly_comparison": self._period_comparison(selected, anomalies, "M"),
        }

    def _build_summary(
        self,
        daily: pd.DataFrame,
        anomalies: List[Dict[str, Any]],
        product_anomalies: List[Dict[str, Any]],
        suspicious_activity: List[Dict[str, Any]],
        window: AnomalyDateWindow,
    ) -> Dict[str, Any]:
        selected = self._selected_daily(daily, window)
        orders_scanned = int(selected["orders"].sum()) if not selected.empty else 0
        cancelled = int(selected["cancelled_orders"].sum()) if not selected.empty else 0
        returned = int(selected["returned_orders"].sum()) if not selected.empty else 0
        sales_anomalies = [item for item in anomalies if item.get("type") == "sales"]
        revenue_anomalies = [item for item in anomalies if item.get("type") == "revenue"]
        suspicious = [item for item in suspicious_activity if item.get("type") in {"payment", "customer", "traffic"}]
        high_severity = sum(1 for item in anomalies if item.get("severity") == "high")
        medium_severity = sum(1 for item in anomalies if item.get("severity") == "medium")
        risk_score = min(100, high_severity * 12 + medium_severity * 6 + len(anomalies) * 2)
        max_sales_fluctuation = 0.0
        for item in sales_anomalies:
            max_sales_fluctuation = max(max_sales_fluctuation, abs(float(item.get("delta_percent", 0) or 0)))

        return {
            **self._empty_summary(),
            "total_anomalies": len(anomalies),
            "revenue_risk_alerts": len(revenue_anomalies),
            "unusual_order_count": len(sales_anomalies),
            "suspicious_activity_alerts": len(suspicious),
            "high_risk_products": sum(1 for item in product_anomalies if item.get("severity") in {"high", "medium"}),
            "sales_fluctuation_percent": self._round(max_sales_fluctuation),
            "orders_scanned": orders_scanned,
            "revenue_scanned": self._round(selected["revenue"].sum()) if not selected.empty else 0,
            "risk_score": risk_score,
            "fraud_rate": self._round(len(suspicious) / max(1, orders_scanned) * 100),
            "cancellation_rate": self._round(cancelled / max(1, orders_scanned) * 100),
            "return_rate": self._round(returned / max(1, orders_scanned) * 100),
            "high_severity": high_severity,
            "medium_severity": medium_severity,
            "low_severity": sum(1 for item in anomalies if item.get("severity") == "low"),
        }

    def _summary_cards(self, summary: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [
            {
                "key": "total_anomalies",
                "label": "Total anomalies detected",
                "value": summary.get("total_anomalies", 0),
                "hint": "All active signals",
                "tone": "critical" if summary.get("high_severity", 0) else "blue",
            },
            {
                "key": "revenue_risk_alerts",
                "label": "Revenue risk alerts",
                "value": summary.get("revenue_risk_alerts", 0),
                "hint": self._money(summary.get("revenue_scanned", 0)),
                "tone": "amber",
            },
            {
                "key": "unusual_order_count",
                "label": "Unusual order count",
                "value": summary.get("unusual_order_count", 0),
                "hint": f"{summary.get('orders_scanned', 0)} orders scanned",
                "tone": "blue",
            },
            {
                "key": "suspicious_activity_alerts",
                "label": "Suspicious activity alerts",
                "value": summary.get("suspicious_activity_alerts", 0),
                "hint": f"{summary.get('fraud_rate', 0)}% signal rate",
                "tone": "critical",
            },
            {
                "key": "high_risk_products",
                "label": "High-risk products",
                "value": summary.get("high_risk_products", 0),
                "hint": "Product demand and return signals",
                "tone": "green",
            },
            {
                "key": "sales_fluctuation_percent",
                "label": "Sales fluctuation",
                "value": f"{summary.get('sales_fluctuation_percent', 0)}%",
                "hint": "Largest sales deviation",
                "tone": "purple",
            },
        ]

    def _build_insights(
        self,
        summary: Dict[str, Any],
        anomalies: List[Dict[str, Any]],
        product_anomalies: List[Dict[str, Any]],
        charts: Dict[str, Any],
        window: AnomalyDateWindow,
    ) -> List[str]:
        insights: List[str] = []
        weekend_sales = [
            item
            for item in anomalies
            if item.get("type") == "sales"
            and item.get("direction") == "spike"
            and self._date_from_string(item.get("date", "")).weekday() in {5, 6}
        ]
        if weekend_sales:
            insights.append("Sales spike detected during weekends; review campaign timing and fulfillment capacity.")

        revenue_drops = [
            item
            for item in anomalies
            if item.get("type") == "revenue" and item.get("direction") == "drop"
        ]
        if revenue_drops:
            biggest = max(revenue_drops, key=lambda item: abs(float(item.get("delta_percent", 0) or 0)))
            insights.append(
                f"Revenue dropped unusually on {biggest.get('date')} by {abs(float(biggest.get('delta_percent', 0))):.1f}% versus expected trend."
            )

        growth_products = [item for item in product_anomalies if item.get("type") == "product_demand_growth"]
        if growth_products:
            top = max(growth_products, key=lambda item: float(item.get("delta_percent", 0) or 0))
            insights.append(f"{top.get('product_name', 'A product')} is showing abnormal demand growth; protect stock before the next demand window.")

        payment_or_customer = [
            item
            for item in anomalies
            if item.get("type") in {"payment", "customer"} and item.get("severity") == "high"
        ]
        if payment_or_customer:
            insights.append("Possible fraudulent ordering activity detected from payment failures, rapid orders, or customer risk concentration.")

        trend = charts.get("daily_anomaly_trends", [])
        if trend:
            peak = max(trend, key=lambda item: item.get("total", 0))
            if peak.get("total", 0) > 0:
                insights.append(f"Anomaly concentration peaked on {peak['date']} with {peak['total']} active signals.")

        if summary.get("high_risk_products", 0) > 0:
            insights.append(f"{summary['high_risk_products']} products need review for demand, return, or cancellation behavior.")

        if not insights:
            insights.append(f"No severe anomaly cluster was detected for the selected {window.days}-day window.")
            insights.append("Keep monitoring revenue, order velocity, and payment integrity as fresh SQLite orders arrive.")
        return insights[:6]

    # ------------------------------------------------------------------
    # Query helpers
    # ------------------------------------------------------------------
    def _product_performance(self, db: Session, start: datetime, end: datetime) -> Dict[int, Dict[str, Any]]:
        rows = (
            db.query(
                Product.id.label("product_id"),
                Product.name,
                Product.category,
                Product.stock,
                func.coalesce(func.sum(OrderItem.quantity), 0).label("units"),
                func.coalesce(func.sum(OrderItem.quantity * OrderItem.unit_price), 0).label("revenue"),
                func.count(func.distinct(Order.id)).label("orders"),
                func.coalesce(func.sum(case((func.lower(Order.status) == "cancelled", 1), else_=0)), 0).label("cancelled_orders"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                (func.lower(Order.status) == "returned")
                                | (func.lower(Order.return_status).in_(list(self.risky_return_states))),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label("returned_orders"),
            )
            .join(OrderItem, Product.id == OrderItem.product_id)
            .join(Order, Order.id == OrderItem.order_id)
            .filter(Order.created_at >= start, Order.created_at <= end)
            .group_by(Product.id)
            .all()
        )
        return {
            row.product_id: {
                "product_id": row.product_id,
                "name": row.name,
                "category": row.category,
                "stock": int(row.stock or 0),
                "units": int(row.units or 0),
                "revenue": float(row.revenue or 0),
                "orders": int(row.orders or 0),
                "cancelled_orders": int(row.cancelled_orders or 0),
                "returned_orders": int(row.returned_orders or 0),
            }
            for row in rows
        }

    @staticmethod
    def _empty_product_stats(product: Product) -> Dict[str, Any]:
        return {
            "product_id": product.id,
            "name": product.name,
            "category": product.category,
            "stock": int(product.stock or 0),
            "units": 0,
            "revenue": 0.0,
            "orders": 0,
            "cancelled_orders": 0,
            "returned_orders": 0,
        }

    def _resolve_window(
        self,
        db: Session,
        period: str = "30d",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> AnomalyDateWindow:
        period = (period or "30d").lower()
        now = datetime.utcnow()
        end = self._parse_date(end_date, end_of_day=True) if end_date else now

        if period == "custom" and start_date:
            start = self._parse_date(start_date)
        elif period in {"7d", "last_7_days", "7"}:
            start = end - timedelta(days=6)
        elif period in {"6m", "last_6_months", "180d", "183d"}:
            start = end - timedelta(days=182)
            period = "6m"
        elif period in {"all", "all_time"}:
            min_created = db.query(func.min(Order.created_at)).scalar()
            max_created = db.query(func.max(Order.created_at)).scalar()
            start = min_created or (end - timedelta(days=29))
            end = max_created or end
            period = "all"
        else:
            start = end - timedelta(days=29)
            period = "30d"

        if start > end:
            start, end = end - timedelta(days=29), end
            period = "30d"

        return AnomalyDateWindow(
            period=period,
            start=datetime.combine(start.date(), datetime.min.time()),
            end=datetime.combine(end.date(), datetime.max.time()),
        )

    def _cache_key(self, db: Session, window: AnomalyDateWindow) -> str:
        order_count = db.query(func.count(Order.id)).scalar() or 0
        max_order_id = db.query(func.max(Order.id)).scalar() or 0
        max_order_created = db.query(func.max(Order.created_at)).scalar()
        activity_count = db.query(func.count(UserActivity.id)).scalar() or 0
        max_activity_created = db.query(func.max(UserActivity.created_at)).scalar()
        signature = {
            "window": window.as_dict(),
            "order_count": order_count,
            "max_order_id": max_order_id,
            "max_order_created": max_order_created.isoformat() if max_order_created else None,
            "activity_count": activity_count,
            "max_activity_created": max_activity_created.isoformat() if max_activity_created else None,
        }
        return json.dumps(signature, sort_keys=True)

    # ------------------------------------------------------------------
    # Formatting helpers
    # ------------------------------------------------------------------
    def _selected_daily(self, daily: pd.DataFrame, window: AnomalyDateWindow) -> pd.DataFrame:
        start = pd.Timestamp(window.start.date())
        end = pd.Timestamp(window.end.date())
        return daily[(daily["date_dt"] >= start) & (daily["date_dt"] <= end)].copy()

    def _product_anomaly(
        self,
        product: Product,
        window: AnomalyDateWindow,
        anomaly_type: str,
        severity: str,
        title: str,
        message: str,
        value: float,
        expected: float,
        delta_percent: float,
        method: str,
    ) -> Dict[str, Any]:
        return {
            "id": f"product:{anomaly_type}:{product.id}",
            "date": window.end.date().isoformat(),
            "timestamp": window.end.isoformat(),
            "type": anomaly_type,
            "category": "product",
            "severity": severity,
            "title": title,
            "message": message,
            "metric": anomaly_type,
            "value": self._round(value),
            "expected": self._round(expected),
            "delta_percent": self._round(delta_percent),
            "method": method,
            "confidence": "medium",
            "product_id": product.id,
            "product_name": product.name,
            "category_name": product.category,
            "stock": int(product.stock or 0),
        }

    def _order_anomaly(
        self,
        row: Dict[str, Any],
        anomaly_type: str,
        severity: str,
        title: str,
        message: str,
        metric: str,
        value: float,
        expected: float,
    ) -> Dict[str, Any]:
        return {
            "id": f"{anomaly_type}:order:{row['order_id_db']}:{metric}",
            "date": row["date"],
            "timestamp": row["timestamp"],
            "type": anomaly_type,
            "category": "order_payment",
            "severity": severity,
            "title": title,
            "message": message,
            "metric": metric,
            "value": self._round(value),
            "expected": self._round(expected),
            "delta_percent": self._growth_percent(value, expected),
            "method": "rule_based",
            "confidence": "high",
            "order_id": row["order_id"],
            "order_id_db": row["order_id_db"],
            "amount": self._round(row["total_amount"]),
            "status": row["status"],
            "payment_status": row["payment_status"],
        }

    def _anomaly_count_by_date(self, anomalies: List[Dict[str, Any]]) -> Dict[str, Counter]:
        counts: Dict[str, Counter] = defaultdict(Counter)
        for anomaly in anomalies:
            date_key = anomaly.get("date")
            if date_key:
                counts[date_key][anomaly.get("severity", "low")] += 1
        return counts

    def _period_comparison(
        self,
        selected: pd.DataFrame,
        anomalies: List[Dict[str, Any]],
        freq: str,
    ) -> List[Dict[str, Any]]:
        if selected.empty:
            return []
        frame = selected.copy()
        frame["period"] = frame["date_dt"].dt.to_period(freq).dt.start_time.dt.strftime("%Y-%m-%d")
        anomaly_counts = Counter()
        for anomaly in anomalies:
            date_key = anomaly.get("date")
            if not date_key:
                continue
            period_key = pd.Timestamp(date_key).to_period(freq).start_time.strftime("%Y-%m-%d")
            anomaly_counts[period_key] += 1
        grouped = (
            frame.groupby("period")
            .agg(orders=("orders", "sum"), revenue=("revenue", "sum"), risk_events=("order_risk_events", "sum"))
            .reset_index()
        )
        return [
            {
                "period": row["period"],
                "orders": int(row["orders"]),
                "revenue": self._round(row["revenue"]),
                "risk_events": int(row["risk_events"]),
                "anomalies": int(anomaly_counts[row["period"]]),
            }
            for _, row in grouped.iterrows()
        ]

    def _dedupe_anomalies(self, anomalies: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        seen = set()
        deduped = []
        for anomaly in anomalies:
            key = anomaly.get("id") or json.dumps(anomaly, sort_keys=True, default=str)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(anomaly)
        return deduped

    @staticmethod
    def _sort_anomalies(anomalies: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        severity_rank = {"high": 0, "medium": 1, "low": 2}
        return sorted(
            anomalies,
            key=lambda item: (
                severity_rank.get(item.get("severity", "low"), 3),
                item.get("timestamp", ""),
            ),
            reverse=False,
        )

    def _severity(self, abs_z: float, abs_delta_percent: float) -> str:
        if abs_z >= self.config.high_zscore_threshold or abs_delta_percent >= self.config.severe_delta_percent:
            return "high"
        if abs_z >= self.config.zscore_threshold:
            return "medium"
        return "low"

    @staticmethod
    def _std_floor(values: List[float]) -> float:
        clean = [float(value or 0) for value in values]
        if len(clean) < 2:
            return 1.0
        mean = sum(clean) / len(clean)
        variance = sum((value - mean) ** 2 for value in clean) / len(clean)
        return math.sqrt(variance) or 1.0

    @staticmethod
    def _growth_percent(current: float, previous: float) -> float:
        current = float(current or 0)
        previous = float(previous or 0)
        if previous == 0:
            return 100.0 if current > 0 else 0.0
        return (current - previous) / abs(previous) * 100

    @staticmethod
    def _round(value: Any, digits: int = 2) -> float:
        try:
            return round(float(value or 0), digits)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _money(value: Any) -> str:
        try:
            return f"Rs {float(value or 0):,.0f}"
        except (TypeError, ValueError):
            return "Rs 0"

    @staticmethod
    def _parse_date(value: str, end_of_day: bool = False) -> datetime:
        parsed = datetime.strptime(value, "%Y-%m-%d")
        return datetime.combine(parsed.date(), datetime.max.time() if end_of_day else datetime.min.time())

    @staticmethod
    def _date_from_string(value: str) -> datetime:
        try:
            return datetime.strptime(value, "%Y-%m-%d")
        except (TypeError, ValueError):
            return datetime.utcnow()

    @staticmethod
    def _empty_summary() -> Dict[str, Any]:
        return {
            "total_anomalies": 0,
            "revenue_risk_alerts": 0,
            "unusual_order_count": 0,
            "suspicious_activity_alerts": 0,
            "high_risk_products": 0,
            "sales_fluctuation_percent": 0,
            "orders_scanned": 0,
            "revenue_scanned": 0,
            "risk_score": 0,
            "fraud_rate": 0,
            "cancellation_rate": 0,
            "return_rate": 0,
            "high_severity": 0,
            "medium_severity": 0,
            "low_severity": 0,
        }


anomaly_detection_service = AnomalyDetectionService()
