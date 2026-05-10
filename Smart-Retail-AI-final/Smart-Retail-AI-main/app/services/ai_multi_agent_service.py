from __future__ import annotations

import logging
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import mean
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import Order, OrderItem, Product, SupportTicket, User
from app.services.order_forecast_service import order_forecast_service

try:
    from app.services.llm_service import llm_service
except Exception:  # pragma: no cover - service must still work without AI deps
    llm_service = None


logger = logging.getLogger(__name__)


@dataclass
class AgentMessage:
    from_agent: str
    to_agent: str
    message_type: str
    content: Dict[str, Any]
    timestamp: datetime = field(default_factory=datetime.utcnow)
    message_id: str = field(default_factory=lambda: str(uuid.uuid4()))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "from": self.from_agent,
            "to": self.to_agent,
            "type": self.message_type,
            "content": self.content,
            "timestamp": self.timestamp.isoformat(),
            "message_id": self.message_id,
        }


@dataclass
class AgentTask:
    agent_name: str
    task_type: str
    params: Dict[str, Any]
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    status: str = "queued"
    result: Any = None
    error: Optional[str] = None
    created_at: datetime = field(default_factory=datetime.utcnow)
    completed_at: Optional[datetime] = None
    timeline: List[Dict[str, Any]] = field(default_factory=list)

    def add_event(self, status: str, detail: str) -> None:
        self.status = status
        self.timeline.append(
            {
                "status": status,
                "detail": detail,
                "timestamp": datetime.utcnow().isoformat(),
            }
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "agent_name": self.agent_name,
            "task_type": self.task_type,
            "params": self.params,
            "status": self.status,
            "result": self.result,
            "error": self.error,
            "created_at": self.created_at.isoformat(),
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "timeline": self.timeline,
            "retryable": self.status == "failed",
        }


class RetailAgent:
    name = "Retail Agent"
    description = "Base retail agent"
    accent = "#2563eb"
    capabilities: List[str] = []

    def __init__(self) -> None:
        self.status = "active"
        self.last_activity = datetime.utcnow()
        self.tasks_completed = 0
        self.tasks_failed = 0
        self.health_score = 100

    def get_status(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "status": self.status,
            "last_activity": self.last_activity.isoformat(),
            "tasks_completed": self.tasks_completed,
            "tasks_failed": self.tasks_failed,
            "health_score": self.health_score,
            "capabilities": self.capabilities,
            "accent": self.accent,
            "ai_available": bool(llm_service and llm_service.is_available()),
        }

    def execute(self, task_type: str, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        handler = getattr(self, task_type, None)
        if not handler:
            return {"error": f"Unknown task type: {task_type}", "available_tasks": self.capabilities}
        return handler(params, db)


class InventoryAgent(RetailAgent):
    name = "Inventory Agent"
    description = "Monitors stock, shortage risk, and replenishment actions."
    accent = "#14b8a6"
    capabilities = ["predict_shortages", "recommend_reorder", "detect_anomalies", "warehouse_analytics", "inventory_health"]

    def predict_shortages(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        days_ahead = int(params.get("days_ahead") or params.get("days") or 14)
        products = db.query(Product).order_by(Product.stock.asc()).all()
        shortages = []
        for product in products:
            velocity = self._daily_velocity(product.id, db)
            projected = int(product.stock or 0) - round(velocity * days_ahead)
            if projected <= 8:
                shortages.append(
                    {
                        "product_id": product.id,
                        "sku": product.sku,
                        "name": product.name,
                        "category": product.category,
                        "current_stock": product.stock,
                        "daily_velocity": round(velocity, 2),
                        "projected_stock": projected,
                        "risk": "critical" if projected <= 0 else "watch",
                    }
                )
        return {
            "summary": f"{len(shortages)} products may need replenishment within {days_ahead} days.",
            "shortages": shortages[:12],
            "days_ahead": days_ahead,
            "generated_at": datetime.utcnow().isoformat(),
        }

    def recommend_reorder(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        product_id = params.get("product_id")
        query = db.query(Product)
        if product_id:
            query = query.filter(Product.id == int(product_id))
        products = query.order_by(Product.stock.asc()).all()
        recommendations = []
        for product in products:
            velocity = self._daily_velocity(product.id, db)
            reorder_point = max(8, round(velocity * 10))
            target_stock = max(20, round(velocity * 28))
            if int(product.stock or 0) <= reorder_point:
                recommendations.append(
                    {
                        "product_id": product.id,
                        "sku": product.sku,
                        "name": product.name,
                        "current_stock": product.stock,
                        "reorder_point": reorder_point,
                        "recommended_quantity": max(10, target_stock - int(product.stock or 0)),
                        "priority": "High" if int(product.stock or 0) <= 5 else "Medium",
                    }
                )
        return {
            "summary": f"{len(recommendations)} reorder recommendations generated.",
            "recommendations": recommendations[:15],
            "ai_strategy": "Prioritize high-velocity products and pause deep discounts until stock recovers.",
        }

    def detect_anomalies(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        products = db.query(Product).all()
        anomalies = []
        for product in products:
            if int(product.stock or 0) == 0:
                anomalies.append({"product": product.name, "type": "out_of_stock", "severity": "high"})
            elif int(product.stock or 0) > 100:
                anomalies.append({"product": product.name, "type": "overstock", "severity": "medium"})
        return {"summary": f"{len(anomalies)} inventory anomalies detected.", "anomalies": anomalies}

    def warehouse_analytics(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        products = db.query(Product).all()
        total_units = sum(int(product.stock or 0) for product in products)
        inventory_value = sum(float(product.price or 0) * int(product.stock or 0) for product in products)
        categories = Counter(product.category for product in products)
        return {
            "summary": "Warehouse analytics refreshed from product inventory.",
            "total_units": total_units,
            "inventory_value": round(inventory_value, 2),
            "category_count": dict(categories),
            "low_stock_count": sum(1 for product in products if int(product.stock or 0) <= 8),
        }

    def inventory_health(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        analytics = self.warehouse_analytics(params, db)
        score = max(45, 100 - analytics["low_stock_count"] * 8)
        analytics["health_score"] = score
        analytics["summary"] = f"Inventory health score is {score}/100."
        return analytics

    @staticmethod
    def _daily_velocity(product_id: int, db: Session) -> float:
        since = datetime.utcnow() - timedelta(days=30)
        units = (
            db.query(func.coalesce(func.sum(OrderItem.quantity), 0))
            .join(Order, Order.id == OrderItem.order_id)
            .filter(OrderItem.product_id == product_id, Order.created_at >= since, Order.status != "Cancelled")
            .scalar()
            or 0
        )
        return float(units) / 30


class PricingAgent(RetailAgent):
    name = "Pricing Agent"
    description = "Reviews margin, promotion, and price optimization opportunities."
    accent = "#f97316"
    capabilities = ["optimize_prices", "margin_review", "promotion_candidates", "sales_trend_analysis", "product_performance", "ai_retail_insights"]

    def optimize_prices(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        products = db.query(Product).all()
        actions = []
        for product in products:
            velocity = InventoryAgent._daily_velocity(product.id, db)
            stock = int(product.stock or 0)
            if velocity > 0.25 and stock < 12:
                suggested = float(product.price or 0) * 1.06
                action = "Protect margin"
            elif stock > 35 and velocity < 0.1:
                suggested = float(product.price or 0) * 0.92
                action = "Create promotion"
            else:
                continue
            actions.append(
                {
                    "product": product.name,
                    "current_price": round(float(product.price or 0), 2),
                    "suggested_price": round(suggested, 2),
                    "action": action,
                    "reason": f"Velocity {velocity:.2f}/day, stock {stock}",
                }
            )
        return {"summary": f"{len(actions)} pricing actions found.", "actions": actions[:10]}

    def margin_review(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        revenue = db.query(func.coalesce(func.sum(Order.total_amount), 0)).filter(Order.status != "Cancelled").scalar() or 0
        estimated_profit = float(revenue) * 0.24
        return {
            "summary": "Margin review completed using a 24% operating margin assumption.",
            "revenue": round(float(revenue), 2),
            "estimated_profit": round(estimated_profit, 2),
            "recommendation": "Bundle slow stock with high-velocity accessories before discounting core products.",
        }

    def promotion_candidates(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        products = db.query(Product).filter(Product.stock >= 20).order_by(Product.stock.desc()).limit(8).all()
        return {
            "summary": f"{len(products)} products are promotion-ready.",
            "candidates": [
                {"name": product.name, "category": product.category, "stock": product.stock, "suggested_offer": "8-12% limited campaign"}
                for product in products
            ],
        }

    def sales_trend_analysis(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        records = order_forecast_service.get_forecast_data(db)
        growth = order_forecast_service.sales_growth(records)
        summary = order_forecast_service.summarize(records)
        return {
            "summary": f"Weekly revenue growth is {growth['percent']}% with {summary['totalOrders']} total orders in history.",
            "growth": growth,
            "summary_metrics": summary,
        }

    def product_performance(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        rows = (
            db.query(OrderItem.product_name, func.coalesce(func.sum(OrderItem.quantity), 0), func.coalesce(func.sum(OrderItem.quantity * OrderItem.unit_price), 0))
            .group_by(OrderItem.product_name)
            .order_by(func.coalesce(func.sum(OrderItem.quantity), 0).desc())
            .limit(10)
            .all()
        )
        return {
            "summary": "Top product performance calculated from order items.",
            "products": [
                {"name": row[0], "units": int(row[1] or 0), "revenue": round(float(row[2] or 0), 2)}
                for row in rows
            ],
        }

    def ai_retail_insights(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        trends = self.sales_trend_analysis(params, db)
        pricing = self.optimize_prices(params, db)
        return {
            "summary": "Retail insights combined sales trends with pricing signals.",
            "trend": trends,
            "pricing_actions": pricing.get("actions", []),
        }


class RecommendationAgent(RetailAgent):
    name = "Recommendation Agent"
    description = "Generates product, bundle, and customer targeting recommendations."
    accent = "#8b5cf6"
    capabilities = ["generate_recommendations", "cross_sell", "customer_segments", "next_best_actions"]

    def generate_recommendations(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        top = PricingAgent().product_performance(params, db).get("products", [])
        recommendations = [
            {"title": item["name"], "action": "Feature in hero carousel", "reason": f"{item['units']} units sold"}
            for item in top[:5]
        ]
        return {"summary": f"{len(recommendations)} merchandising recommendations generated.", "recommendations": recommendations}

    def cross_sell(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        categories = db.query(Product.category, func.count(Product.id)).group_by(Product.category).all()
        bundles = [
            {"bundle": f"{category} + Accessories", "expected_lift": "6-9%", "product_count": int(count or 0)}
            for category, count in categories[:6]
        ]
        return {"summary": "Cross-sell bundles generated by category breadth.", "bundles": bundles}

    def customer_segments(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        users = db.query(User).filter(User.is_admin == False).all()
        segments = {"new": 0, "repeat": 0, "vip": 0}
        for user in users:
            order_count = db.query(Order).filter(Order.user_id == user.id).count()
            if order_count >= 4:
                segments["vip"] += 1
            elif order_count >= 2:
                segments["repeat"] += 1
            else:
                segments["new"] += 1
        return {"summary": "Customer segments generated from order frequency.", "segments": segments}

    def next_best_actions(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        return {
            "summary": "Next best actions generated for the admin team.",
            "actions": [
                "Promote top-selling footwear to repeat customers.",
                "Send replenishment alerts for low-stock high-velocity products.",
                "Bundle slow-moving outerwear with seasonal best sellers.",
            ],
        }


class CustomerSupportAgent(RetailAgent):
    name = "Customer Support Agent"
    description = "Triage tickets, sentiment, and response suggestions."
    accent = "#06b6d4"
    capabilities = ["ticket_triage", "response_suggestions", "sentiment_watch", "support_summary"]

    def ticket_triage(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        tickets = db.query(SupportTicket).order_by(SupportTicket.created_at.desc()).limit(30).all()
        triage = []
        for ticket in tickets:
            urgency = "high" if ticket.priority == "High" or ticket.sentiment == "negative" else "normal"
            triage.append(
                {
                    "ticket": ticket.ticket_number,
                    "subject": ticket.subject,
                    "status": ticket.status,
                    "priority": ticket.priority,
                    "urgency": urgency,
                }
            )
        return {"summary": f"{len(triage)} tickets triaged.", "triage": triage}

    def response_suggestions(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        return {
            "summary": "Support response suggestions prepared.",
            "suggestions": [
                "Acknowledge the issue, confirm the order number, and provide a concrete next update time.",
                "For delayed shipments, include tracking status and offer a proactive follow-up.",
                "For payment issues, ask for payment reference and verify before requesting another transaction.",
            ],
        }

    def sentiment_watch(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        rows = db.query(SupportTicket.sentiment, func.count(SupportTicket.id)).group_by(SupportTicket.sentiment).all()
        sentiment = {row[0] or "neutral": int(row[1] or 0) for row in rows}
        return {"summary": "Ticket sentiment watch refreshed.", "sentiment": sentiment}

    def support_summary(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        total = db.query(SupportTicket).count()
        open_count = db.query(SupportTicket).filter(SupportTicket.status == "Open").count()
        high = db.query(SupportTicket).filter(SupportTicket.priority == "High").count()
        return {"summary": f"{open_count} open tickets out of {total}.", "open": open_count, "high_priority": high, "total": total}


class ForecastAgent(RetailAgent):
    name = "Forecast Agent"
    description = "Forecasts orders and revenue from real database order history."
    accent = "#22c55e"
    capabilities = ["demand_forecast", "revenue_prediction", "weekly_forecast", "retrain_model", "ai_ml_analysis"]

    def demand_forecast(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        horizon = int(params.get("days") or params.get("periods") or 7)
        records = order_forecast_service.get_forecast_data(db)
        forecast = order_forecast_service.moving_average_forecast(records, horizon=horizon)
        summary = order_forecast_service.summarize(records)
        warning = "Not enough order history for accurate forecasting." if summary["recordCount"] < 30 else None
        return {"summary": f"Forecast generated for the next {horizon} days.", "history_points": summary["recordCount"], "forecast": forecast, "warning": warning}

    def revenue_prediction(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        forecast = self.demand_forecast(params, db)
        revenue = sum(item["forecastRevenue"] for item in forecast.get("forecast", []))
        forecast["predicted_revenue"] = round(revenue, 2)
        forecast["summary"] = f"Predicted revenue is Rs {revenue:,.0f} for the forecast window."
        return forecast

    def weekly_forecast(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        records = order_forecast_service.get_forecast_data(db)
        comparison = order_forecast_service.weekly_revenue_comparison(records)
        growth = order_forecast_service.sales_growth(records)
        return {"summary": f"Weekly growth indicator is {growth['percent']}%.", "comparison": comparison, "growth": growth}

    def retrain_model(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        result = self.demand_forecast({"days": 7}, db)
        result["model"] = "moving_average_with_trend"
        result["summary"] = "Forecast model retrained using latest database order history."
        return result

    def ai_ml_analysis(self, params: Dict[str, Any], db: Session) -> Dict[str, Any]:
        return self.weekly_forecast(params, db)


class AIMultiAgentControlCenter:
    """Event-based retail agent orchestration for the admin control center."""

    def __init__(self) -> None:
        self.agents: Dict[str, RetailAgent] = {
            "inventory": InventoryAgent(),
            "pricing": PricingAgent(),
            "recommendation": RecommendationAgent(),
            "customer_support": CustomerSupportAgent(),
            "forecast": ForecastAgent(),
        }
        self.aliases = {
            "retail_analyst": "pricing",
            "ml_insights": "forecast",
            "support": "customer_support",
        }
        self.task_history: List[AgentTask] = []
        self.orchestration_logs: List[Dict[str, Any]] = []
        self.agent_communications: List[AgentMessage] = []
        self.llm_service = llm_service
        logger.debug("Retail AI Multi-Agent Control Center initialized with %s agents", len(self.agents))

    def get_agent_status(self) -> Dict[str, Any]:
        statuses = {name: agent.get_status() for name, agent in self.agents.items()}
        recent = self.get_task_history(100)
        counts = Counter(task["status"] for task in recent)
        completed = counts.get("completed", 0)
        failed = counts.get("failed", 0)
        total_finished = completed + failed
        success_rate = round((completed / total_finished) * 100, 1) if total_finished else 100
        return {
            "agents": statuses,
            "total_agents": len(statuses),
            "active_agents": sum(1 for agent in self.agents.values() if agent.status == "active"),
            "busy_agents": sum(1 for agent in self.agents.values() if agent.status == "processing"),
            "queue_length": counts.get("queued", 0) + counts.get("processing", 0),
            "ai_available": bool(self.llm_service and self.llm_service.is_available()),
            "rag_available": bool(self.llm_service and getattr(self.llm_service, "vectorstore", None)),
            "analytics": {
                "completed_tasks": completed,
                "failed_tasks": failed,
                "success_rate": success_rate,
                "communications": len(self.agent_communications),
            },
        }

    def execute_task(self, agent_name: str, task_type: str, params: Optional[Dict[str, Any]], db: Session) -> Dict[str, Any]:
        canonical_name = self._resolve_agent(agent_name)
        if canonical_name not in self.agents:
            return {"error": f"Agent {agent_name} not found", "status": "failed"}

        agent = self.agents[canonical_name]
        task = AgentTask(agent_name=canonical_name, task_type=task_type or "", params=params or {})
        task.add_event("queued", "Task accepted by orchestration queue.")
        self.task_history.append(task)
        self._log(task, "queued")
        self._send("coordinator", canonical_name, "task_queued", {"task_id": task.id, "task_type": task.task_type})

        try:
            agent.status = "processing"
            agent.last_activity = datetime.utcnow()
            task.add_event("processing", f"{agent.name} started execution.")
            self._log(task, "processing")
            self._send(canonical_name, "coordinator", "task_processing", {"task_id": task.id})

            result = agent.execute(task.task_type, task.params, db)
            if result.get("error"):
                raise RuntimeError(result["error"])

            task.result = result
            task.completed_at = datetime.utcnow()
            task.add_event("completed", "Task completed successfully.")
            agent.tasks_completed += 1
            agent.health_score = min(100, agent.health_score + 1)
            self._broadcast(canonical_name, task)
        except Exception as exc:
            task.error = str(exc)
            task.completed_at = datetime.utcnow()
            task.add_event("failed", str(exc))
            agent.tasks_failed += 1
            agent.health_score = max(20, agent.health_score - 8)
            logger.warning("Agent task failed: %s", exc)
        finally:
            agent.status = "active"
            agent.last_activity = datetime.utcnow()
            self._log(task, task.status)

        return {
            "task_id": task.id,
            "status": task.status,
            "result": task.result or {"error": task.error},
            "error": task.error,
            "agent": canonical_name,
            "task_type": task.task_type,
            "timeline": task.timeline,
            "execution_time": (task.completed_at - task.created_at).total_seconds() if task.completed_at else None,
        }

    def retry_task(self, task_id: str, db: Session) -> Dict[str, Any]:
        original = next((task for task in self.task_history if task.id == task_id), None)
        if not original:
            return {"error": "Task not found", "status": "failed"}
        return self.execute_task(original.agent_name, original.task_type, original.params, db)

    def orchestrate_multi_agent_task(self, task_plan: List[Dict[str, Any]], db: Session) -> Dict[str, Any]:
        orchestration_id = str(uuid.uuid4())
        results = []
        for step in task_plan:
            result = self.execute_task(step.get("agent", ""), step.get("task", ""), step.get("params", {}), db)
            results.append(result)
            if result.get("status") == "failed":
                break
        return {
            "orchestration_id": orchestration_id,
            "steps_executed": len(results),
            "success": all(result.get("status") == "completed" for result in results),
            "results": results,
        }

    def get_task_history(self, limit: int = 50) -> List[Dict[str, Any]]:
        return [task.to_dict() for task in sorted(self.task_history, key=lambda item: item.created_at, reverse=True)[:limit]]

    def get_orchestration_logs(self, limit: int = 100) -> List[Dict[str, Any]]:
        return sorted(self.orchestration_logs, key=lambda item: item["timestamp"], reverse=True)[:limit]

    def get_agent_communications(self, limit: int = 50) -> List[Dict[str, Any]]:
        return [message.to_dict() for message in sorted(self.agent_communications, key=lambda item: item.timestamp, reverse=True)[:limit]]

    def get_agent_activity(self, limit: int = 60) -> List[Dict[str, Any]]:
        activity = []
        for log in self.get_orchestration_logs(limit):
            activity.append({"kind": "task", **log})
        for message in self.get_agent_communications(limit):
            activity.append({"kind": "message", **message})
        return sorted(activity, key=lambda item: item.get("timestamp", ""), reverse=True)[:limit]

    def reset_agent(self, agent_name: str) -> bool:
        canonical_name = self._resolve_agent(agent_name)
        agent = self.agents.get(canonical_name)
        if not agent:
            return False
        agent.status = "active"
        agent.health_score = 100
        agent.last_activity = datetime.utcnow()
        return True

    def add_to_knowledge_base(self, agent_name: str, content: str) -> bool:
        return bool(content and self._resolve_agent(agent_name) in self.agents)

    def _resolve_agent(self, agent_name: str) -> str:
        return self.aliases.get(agent_name, agent_name)

    def _log(self, task: AgentTask, status: str) -> None:
        self.orchestration_logs.append(
            {
                "timestamp": datetime.utcnow().isoformat(),
                "agent": task.agent_name,
                "task": task.task_type,
                "status": status,
                "task_id": task.id,
            }
        )
        self.orchestration_logs = self.orchestration_logs[-250:]

    def _send(self, from_agent: str, to_agent: str, message_type: str, content: Dict[str, Any]) -> None:
        self.agent_communications.append(AgentMessage(from_agent, to_agent, message_type, content))
        self.agent_communications = self.agent_communications[-250:]

    def _broadcast(self, from_agent: str, task: AgentTask) -> None:
        summary = ""
        if isinstance(task.result, dict):
            summary = str(task.result.get("summary", ""))[:220]
        for agent_name in self.agents:
            if agent_name != from_agent:
                self._send(
                    from_agent,
                    agent_name,
                    "task_completed",
                    {"task_id": task.id, "task_type": task.task_type, "summary": summary},
                )


ai_multi_agent_center = AIMultiAgentControlCenter()
