"""Adaptateur Azure OpenAI (API Responses, endpoint v1) derrière le protocole `LLMClient`.

Même contrat que `AnthropicLLM` : les orchestrateurs, garde-fous et tests n'y voient aucune
différence. Points propres à ce fournisseur (calqués sur le module 2.1) :

- `gpt-6-luna` est un modèle de raisonnement servi par l'API Responses ; on coupe le raisonnement
  (`effort: none`) : la réponse est dans le contexte, pas dans un puzzle, et il n'y a donc aucun
  item de raisonnement à rejouer entre deux étapes d'outils ;
- `store=False` : Azure garderait sinon chaque requête ;
- l'historique de session reste au format « blocs » (text / tool_use / tool_result) et est converti
  ici vers les items `message` / `function_call` / `function_call_output` de l'API Responses ;
- le `cache_control` des blocs système est ignoré (Azure met en cache les préfixes automatiquement).
"""

from __future__ import annotations

import json
import time
from typing import TypeVar

import openai
from pydantic import BaseModel, ValidationError

from app import settings
from app.llm import LLMError, LLMResult, ParseResult, ToolCall, Usage

T = TypeVar("T", bound=BaseModel)


def _instructions(system: list[dict]) -> str:
    return "\n\n".join(b["text"] for b in system if b.get("type") == "text" and b.get("text"))


def to_responses_input(messages: list[dict]) -> list[dict]:
    """Historique (blocs Anthropic-like) -> items d'entrée de l'API Responses."""
    items: list[dict] = []
    for m in messages:
        role, content = m["role"], m["content"]
        if isinstance(content, str):
            items.append({"role": role, "content": content})
            continue
        texts: list[str] = []
        for block in content:
            kind = block.get("type")
            if kind == "text" and block.get("text"):
                texts.append(block["text"])
            elif kind == "tool_use":
                if texts:
                    items.append({"role": role, "content": "\n".join(texts)})
                    texts = []
                items.append({"type": "function_call", "call_id": block["id"],
                              "name": block["name"], "arguments": json.dumps(block["input"])})
            elif kind == "tool_result":
                items.append({"type": "function_call_output", "call_id": block["tool_use_id"],
                              "output": str(block.get("content", ""))})
            # `thinking` et autres blocs propres à un autre fournisseur : ignorés
        if texts:
            items.append({"role": role, "content": "\n".join(texts)})
    return items


def to_responses_tools(tools: list[dict]) -> list[dict]:
    return [{"type": "function", "name": t["name"], "description": t["description"],
             "parameters": t["input_schema"], "strict": False} for t in tools]


def _usage(resp) -> Usage:
    u = getattr(resp, "usage", None)
    if u is None:
        return Usage()
    cached = getattr(getattr(u, "input_tokens_details", None), "cached_tokens", 0) or 0
    return Usage(input_tokens=u.input_tokens or 0, output_tokens=u.output_tokens or 0,
                 cache_read_tokens=cached)


class AzureLLM:
    def __init__(self, model: str | None = None, client: openai.OpenAI | None = None) -> None:
        self.model = model or settings.AZURE_MODEL
        self._client = client

    @property
    def client(self) -> openai.OpenAI:
        if self._client is None:
            if not (settings.AZURE_ENDPOINT and settings.AZURE_API_KEY):
                raise LLMError("Azure OpenAI n'est pas configuré (AZURE_OPENAI_ENDPOINT / "
                               "AZURE_OPENAI_API_KEY dans le fichier .env).")
            self._client = openai.OpenAI(base_url=settings.AZURE_ENDPOINT,
                                         api_key=settings.AZURE_API_KEY,
                                         max_retries=2, timeout=60.0)
        return self._client

    def _call(self, fn, **kwargs):
        try:
            return fn(**kwargs)
        except openai.AuthenticationError as exc:
            raise LLMError("La clé API Azure est absente ou invalide (voir le fichier .env).") from exc
        except openai.RateLimitError as exc:
            raise LLMError("Le service est très sollicité, réessayez dans un instant.") from exc
        except (openai.APIConnectionError, openai.APITimeoutError) as exc:
            raise LLMError("Impossible de joindre le service de conversation.") from exc
        except openai.NotFoundError as exc:
            raise LLMError(
                f"Le déploiement « {self.model} » est introuvable sur la ressource Azure.") from exc
        except openai.APIStatusError as exc:
            raise LLMError("Le service de conversation a rencontré une erreur.") from exc

    def complete(
        self,
        *,
        system: list[dict],
        messages: list[dict],
        tools: list[dict] | None = None,
        tool_choice: dict | None = None,
        effort: str = "low",  # sans effet ici : raisonnement coupé (cf. docstring du module)
        max_tokens: int = 2048,
    ) -> LLMResult:
        kwargs: dict = {
            "model": self.model,
            "instructions": _instructions(system),
            "input": to_responses_input(messages),
            "max_output_tokens": max_tokens,
            "store": False,
            "reasoning": {"effort": "none"},
        }
        if tools:
            kwargs["tools"] = to_responses_tools(tools)
            if tool_choice and tool_choice.get("type") == "none":
                kwargs["tool_choice"] = "none"
        t0 = time.perf_counter()
        resp = self._call(self.client.responses.create, **kwargs)
        latency = int((time.perf_counter() - t0) * 1000)

        texts: list[str] = []
        calls: list[ToolCall] = []
        refused = False
        for item in resp.output:
            if item.type == "message":
                for part in item.content:
                    if part.type == "output_text":
                        texts.append(part.text)
                    elif part.type == "refusal":
                        refused = True
            elif item.type == "function_call":
                try:
                    args = json.loads(item.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}  # arguments illisibles : le garde-fou ACTION renverra l'erreur au modèle
                calls.append(ToolCall(item.call_id, item.name, args if isinstance(args, dict) else {}))

        text = "".join(texts).strip()
        content: list[dict] = ([{"type": "text", "text": text}] if text else []) + [
            {"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in calls]
        incomplete = getattr(resp.incomplete_details, "reason", None) if resp.incomplete_details else None
        stop = ("tool_use" if calls else "refusal" if refused
                else "max_tokens" if incomplete == "max_output_tokens" else "end_turn")
        return LLMResult(text=text, tool_calls=calls, content=content, stop_reason=stop,
                         usage=_usage(resp), latency_ms=latency, refused=refused)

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
                self.client.responses.parse,
                model=self.model,
                instructions=_instructions(system),
                input=to_responses_input(messages),
                text_format=schema,
                max_output_tokens=max_tokens,
                store=False,
                reasoning={"effort": "none"},
            )
        except (ValidationError, ValueError) as exc:
            return ParseResult(None, latency_ms=int((time.perf_counter() - t0) * 1000),
                               error=f"parse: {exc.__class__.__name__}")
        latency = int((time.perf_counter() - t0) * 1000)
        parsed = getattr(resp, "output_parsed", None)
        return ParseResult(parsed, _usage(resp), latency,
                           None if parsed is not None else "parse: sortie vide ou refusée")
