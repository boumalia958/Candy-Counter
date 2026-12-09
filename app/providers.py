"""Choix du fournisseur LLM : `LLM_PROVIDER=azure|anthropic` (défaut : azure si configuré)."""

from __future__ import annotations

from app import settings
from app.llm import AnthropicLLM, LLMClient


def provider_name() -> str:
    if settings.LLM_PROVIDER in {"azure", "anthropic"}:
        return settings.LLM_PROVIDER
    return "azure" if settings.AZURE_API_KEY else "anthropic"


def model_name() -> str:
    return settings.AZURE_MODEL if provider_name() == "azure" else settings.MODEL


def build_llm() -> LLMClient:
    if provider_name() == "azure":
        from app.llm_azure import AzureLLM

        return AzureLLM()
    return AnthropicLLM()
