"""LLM service for Admin and Customer AI Agents.

Azure OpenAI is selected automatically when the Azure credentials are present.
SQLite intelligence remains the silent fallback when the provider is missing or
an API request fails.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[2]
load_dotenv(BASE_DIR / ".env", override=False)
load_dotenv(override=False)

logger = logging.getLogger(__name__)

try:
    from openai import AzureOpenAI, OpenAI

    OPENAI_AVAILABLE = True
except ImportError:  # pragma: no cover - local fallback must still work
    AzureOpenAI = None
    OpenAI = None
    OPENAI_AVAILABLE = False
    logger.warning("openai package is not installed; LLM responses will use local database intelligence.")


def _first_value(*values: Optional[str]) -> str:
    for value in values:
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _normalize_azure_endpoint(endpoint: str) -> str:
    """Accept either an Azure resource URL or a copied chat-completions URL."""
    endpoint = (endpoint or "").strip()
    if not endpoint:
        return ""

    parsed = urlparse(endpoint)
    if not parsed.scheme or not parsed.netloc:
        logger.warning("AZURE_OPENAI_ENDPOINT is not a valid URL: %s", endpoint)
        return endpoint.rstrip("/")

    return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")


def _deployment_from_endpoint(endpoint: str) -> str:
    parsed = urlparse(endpoint or "")
    marker = "/openai/deployments/"
    if marker not in parsed.path:
        return ""
    return parsed.path.split(marker, 1)[1].split("/", 1)[0].strip()


class LLMConfig:
    """Environment-backed configuration for OpenAI and Azure OpenAI."""

    def __init__(self) -> None:
        try:
            from app.config import settings
        except Exception:
            settings = None

        raw_azure_endpoint = _first_value(
            os.getenv("AZURE_OPENAI_ENDPOINT"),
            getattr(settings, "azure_openai_endpoint", "") if settings else "",
        )
        endpoint_deployment = _deployment_from_endpoint(raw_azure_endpoint)

        self.azure_endpoint = _normalize_azure_endpoint(raw_azure_endpoint)
        self.azure_api_key = _first_value(
            os.getenv("AZURE_OPENAI_API_KEY"),
            os.getenv("AZURE_OPENAI_KEY"),
            getattr(settings, "azure_openai_api_key", "") if settings else "",
            getattr(settings, "azure_openai_key", "") if settings else "",
        )
        self.azure_deployment = _first_value(
            os.getenv("AZURE_OPENAI_DEPLOYMENT_NAME"),
            os.getenv("AZURE_OPENAI_DEPLOYMENT"),
            endpoint_deployment,
            getattr(settings, "azure_openai_deployment_name", "") if settings else "",
            getattr(settings, "azure_openai_deployment", "") if settings else "",
        )
        self.azure_api_version = _first_value(
            os.getenv("AZURE_OPENAI_API_VERSION"),
            getattr(settings, "azure_openai_api_version", "") if settings else "",
            "2024-02-15-preview",
        )

        self.openai_api_key = _first_value(
            os.getenv("OPENAI_API_KEY"),
            getattr(settings, "openai_api_key", "") if settings else "",
        )
        self.model = _first_value(os.getenv("LLM_MODEL"), "gpt-4o-mini")
        self.temperature = float(_first_value(os.getenv("LLM_TEMPERATURE"), "0.35"))
        self.max_tokens = int(_first_value(os.getenv("LLM_MAX_TOKENS"), "1200"))
        requested_provider = _first_value(
            os.getenv("LLM_PROVIDER"),
            getattr(settings, "llm_provider", "") if settings else "",
            "offline",
        ).lower()

        self.azure_configured = bool(self.azure_endpoint and self.azure_api_key and self.azure_deployment)
        self.openai_configured = bool(self.openai_api_key)

        if self.azure_configured:
            self.provider = "azure"
        elif requested_provider == "openai" and self.openai_configured:
            self.provider = "openai"
        elif self.openai_configured and requested_provider not in {"offline", "none", "disabled"}:
            self.provider = "openai"
        else:
            self.provider = "offline"

        if self.azure_configured:
            logger.info(
                "Azure OpenAI configuration detected: endpoint=%s deployment=%s api_version=%s",
                self.azure_endpoint,
                self.azure_deployment,
                self.azure_api_version,
            )
        elif raw_azure_endpoint or self.azure_api_key or self.azure_deployment:
            logger.warning(
                "Azure OpenAI configuration incomplete. endpoint=%s key_present=%s deployment=%s",
                bool(self.azure_endpoint),
                bool(self.azure_api_key),
                bool(self.azure_deployment),
            )
        elif self.provider == "offline":
            logger.info("No LLM provider configured; agents will use local SQLite intelligence.")

    @property
    def model_name(self) -> str:
        return self.azure_deployment if self.provider == "azure" else self.model


class EmptyVectorStore:
    """Small no-op vector store kept for compatibility with existing health code."""

    vectorstore = None

    def similarity_search(self, query: str, k: int = 5) -> List[Dict[str, Any]]:
        return []

    def get_relevant_context(self, query: str, k: int = 3) -> str:
        return ""


class LLMService:
    """OpenAI/Azure OpenAI chat-completions wrapper."""

    def __init__(self) -> None:
        self.config = LLMConfig()
        self.client: Any = None
        self.vectorstore = EmptyVectorStore()
        self.last_error: Optional[str] = None
        self._initialize_client()

    def _initialize_client(self) -> None:
        if not OPENAI_AVAILABLE:
            self.last_error = "openai package is not installed"
            return

        try:
            if self.config.provider == "azure":
                self.client = AzureOpenAI(
                    api_key=self.config.azure_api_key,
                    azure_endpoint=self.config.azure_endpoint,
                    api_version=self.config.azure_api_version,
                    timeout=20.0,
                    max_retries=1,
                )
                logger.info("Azure OpenAI client initialized for deployment '%s'.", self.config.azure_deployment)
            elif self.config.provider == "openai":
                self.client = OpenAI(api_key=self.config.openai_api_key, timeout=20.0, max_retries=1)
                logger.info("OpenAI client initialized for model '%s'.", self.config.model)
            else:
                logger.info("LLM client not initialized because provider is offline.")
        except Exception as exc:
            self.client = None
            self.last_error = str(exc)
            logger.exception("Failed to initialize LLM client")

    def is_available(self) -> bool:
        return self.client is not None

    def get_status(self) -> Dict[str, Any]:
        return {
            "available": self.is_available(),
            "provider": self.config.provider,
            "azure_configured": self.config.azure_configured,
            "deployment": self.config.azure_deployment if self.config.provider == "azure" else None,
            "model": self.config.model_name if self.is_available() else None,
            "last_error": self.last_error,
        }

    def test_connection(self) -> Dict[str, Any]:
        """Perform a tiny live request for backend diagnostics."""
        if not self.is_available():
            return {"success": False, "error": self.last_error or "LLM client is not initialized"}

        result = self.generate_response(
            "Reply with only: ok",
            system_prompt="You are a health-check responder.",
            temperature=0,
            max_tokens=8,
        )
        if result.get("success"):
            logger.info("LLM connection test succeeded for provider=%s model=%s", result.get("provider"), result.get("model"))
        else:
            logger.warning("LLM connection test failed: %s", result.get("error"))
        return result

    def generate_response(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        context: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> Dict[str, Any]:
        if not self.is_available():
            return {
                "success": False,
                "error": self.last_error or "LLM client is not initialized",
                "response": None,
            }

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        user_content = prompt
        if context:
            user_content = f"Use this context to answer.\n\nContext:\n{context}\n\nQuestion:\n{prompt}"
        messages.append({"role": "user", "content": user_content})

        try:
            response = self.client.chat.completions.create(
                model=self.config.model_name,
                messages=messages,
                temperature=self.config.temperature if temperature is None else temperature,
                max_tokens=max_tokens or self.config.max_tokens,
            )
            content = response.choices[0].message.content or ""
            self.last_error = None
            return {
                "success": True,
                "response": content,
                "model": self.config.model_name,
                "provider": self.config.provider,
                "tokens_used": response.usage.total_tokens if response.usage else None,
                "timestamp": datetime.utcnow().isoformat(),
            }
        except Exception as exc:
            self.last_error = str(exc)
            logger.exception(
                "LLM generation failed provider=%s model=%s",
                self.config.provider,
                self.config.model_name,
            )
            return {
                "success": False,
                "error": "LLM request failed",
                "error_type": self._classify_error(str(exc)),
                "response": None,
            }

    def generate_with_rag(
        self,
        query: str,
        system_prompt: Optional[str] = None,
        collection_name: Optional[str] = None,
        k: int = 3,
    ) -> Dict[str, Any]:
        context = self.vectorstore.get_relevant_context(query, k=k)
        result = self.generate_response(query, system_prompt=system_prompt, context=context)
        result["rag_used"] = bool(context)
        result["context_retrieved"] = context[:500] + "..." if len(context) > 500 else context
        return result

    def analyze_data_with_llm(
        self,
        data: Dict[str, Any],
        analysis_type: str,
        question: Optional[str] = None,
    ) -> Dict[str, Any]:
        system_prompt = (
            f"You are an expert ecommerce data analyst specializing in {analysis_type}. "
            "Use only the provided data. Be concise, quantitative, and action oriented."
        )
        prompt = {
            "analysis_type": analysis_type,
            "question": question or "Provide key insights, trends, risks, and recommendations.",
            "data": data,
        }
        return self.generate_response(json.dumps(prompt, default=str), system_prompt=system_prompt)

    def create_structured_output(
        self,
        prompt: str,
        output_schema: Dict[str, Any],
        system_prompt: Optional[str] = None,
    ) -> Dict[str, Any]:
        structured_system = (
            system_prompt
            or "You are a helpful assistant that always responds with valid JSON only."
        )
        structured_system += "\nRespond only with a JSON object matching this schema:\n"
        structured_system += json.dumps(output_schema, indent=2)
        result = self.generate_response(prompt, system_prompt=structured_system)

        if result.get("success"):
            try:
                response_text = result.get("response") or ""
                if "```json" in response_text:
                    response_text = response_text.split("```json", 1)[1].split("```", 1)[0].strip()
                elif "```" in response_text:
                    response_text = response_text.split("```", 1)[1].split("```", 1)[0].strip()
                result["structured_output"] = json.loads(response_text)
            except Exception:
                logger.exception("Failed to parse structured LLM output")
                result["structured_output"] = None
        return result

    @staticmethod
    def _classify_error(error_text: str) -> str:
        lowered = (error_text or "").lower()
        if "401" in lowered or "authentication" in lowered or "unauthorized" in lowered:
            return "authentication"
        if "404" in lowered or "deployment" in lowered:
            return "deployment"
        if "429" in lowered or "quota" in lowered or "rate" in lowered:
            return "rate_limit"
        if "timeout" in lowered or "connection" in lowered:
            return "connection"
        return "request_failed"


llm_service = LLMService()
vectorstore = llm_service.vectorstore
