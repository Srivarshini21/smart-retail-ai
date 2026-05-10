#!/usr/bin/env python3
"""Direct Azure OpenAI connection test using the project's env variables."""

from openai import AzureOpenAI

from app.services.llm_service import LLMConfig


def main() -> int:
    config = LLMConfig()

    print("Azure OpenAI configuration")
    print("=" * 30)
    print(f"Endpoint: {config.azure_endpoint or 'not set'}")
    print(f"API key: {'set' if config.azure_api_key else 'not set'}")
    print(f"Deployment: {config.azure_deployment or 'not set'}")
    print(f"API version: {config.azure_api_version or 'not set'}")

    if not config.azure_configured:
        print("\nMissing Azure OpenAI configuration. Set these in .env:")
        print("AZURE_OPENAI_API_KEY=...")
        print("AZURE_OPENAI_ENDPOINT=https://your-resource.openai.azure.com")
        print("AZURE_OPENAI_DEPLOYMENT_NAME=your-deployment-name")
        print("AZURE_OPENAI_API_VERSION=2024-02-15-preview")
        return 1

    client = AzureOpenAI(
        api_key=config.azure_api_key,
        azure_endpoint=config.azure_endpoint,
        api_version=config.azure_api_version,
        timeout=20.0,
        max_retries=1,
    )
    response = client.chat.completions.create(
        model=config.azure_deployment,
        messages=[{"role": "user", "content": "Reply with only: ok"}],
        max_tokens=8,
        temperature=0,
    )
    print("\nConnection succeeded.")
    print(f"Response: {response.choices[0].message.content}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
