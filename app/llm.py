"""Client Anthropic : appels texte/outils, sorties structurées, prompt caching.

Notes d'API pour `claude-sonnet-5-5` (cf. skill claude-api) :
- pas de `temperature`/`top_p` (rejetés), pas de `tool_choice` forcé (`any`/`tool` -> 400) ;
- la profondeur de réflexion se règle via `output_config.effort` (`low` pour converser/router,
  `medium` pour la boucle d'outils), thinking adaptatif par défaut ;
- les blocs de contenu de l'assistant (thinking compris) sont rejoués TELS QUELS dans la boucle ;
- prompt caching : `cache_control` sur le bloc système stable (persona), préfixe outils + persona ;
- `stop_reason == "refusal"` est géré (réponse de repli), jamais lu comme du contenu.

Le reste de l'application ne dépend que du protocole `LLMClient` : les tests injectent un faux.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Protocol, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

from app import settings

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """Erreur d'appel LLM (réseau, clé, quota...) : message déjà lisible côté shopper."""


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0

    def as_dict(self) -> dict:
        return {
            "input": self.input_tokens,
            "output": self.output_tokens,
            "cache_read": self.cache_read_tokens,
            "cache_creation": self.cache_creation_tokens,
        }


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass
class LLMResult:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    content: list[dict] = field(default_factory=list)  # blocs bruts, à rejouer tels quels
    stop_reason: str = "end_turn"
    usage: Usage = field(default_factory=Usage)
    latency_ms: int = 0
    refused: bool = False


@dataclass
class ParseResult:
    parsed: BaseModel | None
    usage: Usage = field(default_factory=Usage)
    latency_ms: int = 0
    error: str | None = None


class LLMClient(Protocol):
    def complete(
        self,
        *,
        system: list[dict],
        messages: list[dict],
        tools: list[dict] | None = None,
        tool_choice: dict | None = None,
        effort: str = "low",
        max_tokens: int = 2048,
    ) -> LLMResult: ...

    def parse(
        self,
        *,
        system: list[dict],
        messages: list[dict],
        schema: type[T],
        max_tokens: int = 1024,
    ) -> ParseResult: ...


def _usage(resp) -> Usage:
    u = resp.usage
    return Usage(
        input_tokens=u.input_tokens or 0,
        output_tokens=u.output_tokens or 0,
        cache_read_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
        cache_creation_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
    )


class AnthropicLLM:
    def __init__(self, model: str = settings.MODEL, client: anthropic.Anthropic | None = None):
        self.model = model
        self._client = client

    @property
    def client(self) -> anthropic.Anthropic:
        if self._client is None:
            try:
                self._client = anthropic.Anthropic(max_retries=2, timeout=60.0)
            except Exception as exc:  # pragma: no cover - dépend de l'environnement
                raise LLMError("Le service de conversation n'est pas configuré (clé API).") from exc
        return self._client

    def _call(self, fn, **kwargs):
        try:
            return fn(**kwargs)
        except anthropic.AuthenticationError as exc:
            raise LLMError("La clé API Anthropic est absente ou invalide (voir le fichier .env).") from exc
        except anthropic.RateLimitError as exc:
            raise LLMError("Le service est très sollicité, réessayez dans un instant.") from exc
        except (anthropic.APIConnectionError, anthropic.APITimeoutError) as exc:
            raise LLMError("Impossible de joindre le service de conversation.") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError("Le service de conversation a rencontré une erreur.") from exc
        except TypeError as exc:  # le SDK lève TypeError si aucune authentification n'est résolue
            raise LLMError("La clé API Anthropic est absente (voir le fichier .env).") from exc

    def complete(
        self,
        *,
        system: list[dict],
        messages: list[dict],
        tools: list[dict] | None = None,
        tool_choice: dict | None = None,
        effort: str = "low",
        max_tokens: int = 2048,
    ) -> LLMResult:
        kwargs: dict = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": messages,
            "output_config": {"effort": effort},
        }
        if tools:
            kwargs["tools"] = tools
        if tool_choice:
            kwargs["tool_choice"] = tool_choice
        t0 = time.perf_counter()
        resp = self._call(self.client.messages.create, **kwargs)
        latency = int((time.perf_counter() - t0) * 1000)

        return LLMResult(
            text="".join(b.text for b in resp.content if b.type == "text").strip(),
            tool_calls=[ToolCall(b.id, b.name, dict(b.input))
                        for b in resp.content if b.type == "tool_use"],
            content=[b.model_dump(mode="json", exclude_none=True) for b in resp.content],
            stop_reason=resp.stop_reason or "end_turn",
            usage=_usage(resp),
            latency_ms=latency,
            refused=resp.stop_reason == "refusal",
        )

    def parse(
        self,
        *,
        system: list[dict],
        messages: list[dict],
        schema: type[T],
        max_tokens: int = 1024,
    ) -> ParseResult:
        t0 = time.perf_counter()
        try:
            resp = self._call(
                self.client.messages.parse,
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=messages,
                output_format=schema,
                output_config={"effort": "low"},
            )
        except (ValidationError, ValueError) as exc:
            # sortie structurée invalide : l'appelant a un repli prévu (ex. intention = offtopic)
            return ParseResult(None, latency_ms=int((time.perf_counter() - t0) * 1000),
                               error=f"parse: {exc.__class__.__name__}")
        latency = int((time.perf_counter() - t0) * 1000)
        parsed = getattr(resp, "parsed_output", None)
        if resp.stop_reason == "refusal":
            parsed = None
        return ParseResult(parsed, _usage(resp), latency,
                           None if parsed is not None else f"parse: stop_reason={resp.stop_reason}")
