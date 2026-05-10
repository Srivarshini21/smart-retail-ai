from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.config import settings


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SentimentResult:
    sentiment_label: str
    positive_score: float
    neutral_score: float
    negative_score: float

    def to_dict(self) -> dict:
        return {
            "sentiment_label": self.sentiment_label,
            "positive_score": self.positive_score,
            "neutral_score": self.neutral_score,
            "negative_score": self.negative_score,
        }


class AzureLanguageSentimentService:
    """Reusable Azure AI Language Text Analytics sentiment client."""

    def analyze_review_text(self, review_text: str) -> SentimentResult:
        text = (review_text or "").strip()
        if not text:
            return SentimentResult("Neutral", 0.0, 1.0, 0.0)

        if not settings.azure_language_key or not settings.azure_language_endpoint:
            logger.warning("Azure Language credentials are not configured; using local sentiment fallback")
            return self._fallback_sentiment(text)

        url = (
            f"{settings.azure_language_endpoint.rstrip('/')}"
            f"/language/:analyze-text?api-version={settings.azure_language_api_version}"
        )
        payload = {
            "kind": "SentimentAnalysis",
            "parameters": {"opinionMining": False},
            "analysisInput": {
                "documents": [
                    {
                        "id": "review-1",
                        "language": "en",
                        "text": text,
                    }
                ]
            },
        }
        request = Request(
            url=url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Ocp-Apim-Subscription-Key": settings.azure_language_key,
            },
            method="POST",
        )

        try:
            with urlopen(request, timeout=settings.azure_language_timeout_seconds) as response:
                response_payload = json.loads(response.read().decode("utf-8"))
            return self._parse_azure_response(response_payload)
        except HTTPError as exc:
            logger.exception("Azure Language sentiment request failed with status %s", exc.code)
        except (URLError, TimeoutError, ValueError, KeyError, IndexError) as exc:
            logger.exception("Azure Language sentiment analysis failed: %s", exc)

        return self._fallback_sentiment(text)

    def _parse_azure_response(self, payload: dict) -> SentimentResult:
        results = payload.get("results") or {}
        errors = payload.get("errors") or results.get("errors") or []
        if errors:
            raise ValueError(f"Azure Language returned errors: {errors}")

        document = results.get("documents", [])[0]
        label = self._normalize_label(document.get("sentiment"))
        scores = document.get("confidenceScores") or {}

        return SentimentResult(
            sentiment_label=label,
            positive_score=self._score(scores.get("positive")),
            neutral_score=self._score(scores.get("neutral")),
            negative_score=self._score(scores.get("negative")),
        )

    def _normalize_label(self, label: str | None) -> str:
        normalized = (label or "neutral").strip().lower()
        if normalized not in {"positive", "neutral", "negative"}:
            normalized = "neutral"
        return normalized.title()

    def _score(self, value) -> float:
        try:
            return round(max(0.0, min(1.0, float(value))), 4)
        except (TypeError, ValueError):
            return 0.0

    def _fallback_sentiment(self, text: str) -> SentimentResult:
        positive_terms = {
            "amazing",
            "best",
            "comfortable",
            "excellent",
            "fast",
            "good",
            "great",
            "happy",
            "love",
            "perfect",
            "quality",
            "recommend",
            "satisfied",
        }
        negative_terms = {
            "bad",
            "broken",
            "cheap",
            "damaged",
            "delay",
            "disappointed",
            "hate",
            "late",
            "poor",
            "refund",
            "terrible",
            "unhappy",
            "worst",
        }
        tokens = {token.strip(".,!?;:()[]{}\"'").lower() for token in text.split()}
        signal = len(tokens & positive_terms) - len(tokens & negative_terms)

        if signal > 0:
            return SentimentResult("Positive", 0.72, 0.22, 0.06)
        if signal < 0:
            return SentimentResult("Negative", 0.07, 0.21, 0.72)
        return SentimentResult("Neutral", 0.18, 0.7, 0.12)


azure_language_sentiment_service = AzureLanguageSentimentService()
