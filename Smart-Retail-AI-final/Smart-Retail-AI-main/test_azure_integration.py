#!/usr/bin/env python3
"""Project-level Azure OpenAI smoke test for the retail AI agents."""

import sys

from app.services.llm_service import LLMService


def test_azure_openai_integration() -> bool:
    service = LLMService()
    status = service.get_status()

    print("Azure OpenAI integration")
    print("=" * 30)
    print(f"Provider: {status.get('provider')}")
    print(f"Azure configured: {status.get('azure_configured')}")
    print(f"Available: {status.get('available')}")
    print(f"Deployment: {status.get('deployment') or 'not active'}")

    if status.get("provider") != "azure" or not status.get("available"):
        print("\nAzure OpenAI is not active. Set these in .env:")
        print("AZURE_OPENAI_API_KEY=...")
        print("AZURE_OPENAI_ENDPOINT=https://your-resource.openai.azure.com")
        print("AZURE_OPENAI_DEPLOYMENT_NAME=your-deployment-name")
        print("AZURE_OPENAI_API_VERSION=2024-02-15-preview")
        return False

    connection = service.test_connection()
    if not connection.get("success"):
        print("\nConnection test failed.")
        print(f"Error type: {connection.get('error_type') or 'unknown'}")
        return False

    analysis = service.analyze_data_with_llm(
        {
            "sales": [100, 120, 150, 130, 160],
            "customers": [50, 55, 60, 58, 65],
            "period": "last 5 months",
        },
        "sales analytics",
        "Summarize the trend in one sentence.",
    )
    if not analysis.get("success"):
        print("\nData analysis test failed.")
        print(f"Error type: {analysis.get('error_type') or 'unknown'}")
        return False

    print("\nAll Azure OpenAI smoke tests passed.")
    return True


if __name__ == "__main__":
    sys.exit(0 if test_azure_openai_integration() else 1)
