"""Faux client LLM scripté : aucun réseau. Respecte le protocole `app.llm.LLMClient`."""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel

from app.llm import LLMResult, ParseResult, ToolCall, Usage


def say(text: str) -> LLMResult:
    """Réponse finale du modèle (pas d'outil)."""
    return LLMResult(text=text, content=[{"type": "text", "text": text}], stop_reason="end_turn",
                     usage=Usage(100, 20), latency_ms=5)


def call(name: str, args: dict, *calls: tuple[str, dict], text: str = "") -> LLMResult:
    """Le modèle demande un ou plusieurs outils."""
    pairs = [(name, args), *calls]
    tool_calls = [ToolCall(f"toolu_{i}_{n}", n, a) for i, (n, a) in enumerate(pairs)]
    content: list[dict] = [{"type": "text", "text": text}] if text else []
    content += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.input}
                for c in tool_calls]
    return LLMResult(text=text, tool_calls=tool_calls, content=content, stop_reason="tool_use",
                     usage=Usage(100, 20), latency_ms=5)


Scripted = LLMResult | BaseModel | None | Callable


class ScriptedLLM:
    def __init__(self, parse: list[Scripted] | None = None, complete: list[Scripted] | None = None):
        self.parse_queue = list(parse or [])
        self.complete_queue = list(complete or [])
        self.parse_calls: list[dict] = []
        self.complete_calls: list[dict] = []

    def parse(self, *, system, messages, schema, max_tokens=1024) -> ParseResult:
        self.parse_calls.append({"system": system, "messages": messages, "schema": schema})
        assert self.parse_queue, f"parse() inattendu pour {schema.__name__}"
        item = self.parse_queue.pop(0)
        item = item(system=system, messages=messages) if callable(item) else item
        if item is not None:
            assert isinstance(item, schema), f"attendu {schema.__name__}, scripté {type(item)}"
        return ParseResult(item, Usage(50, 10), 3, None if item is not None else "scripted-none")

    def complete(self, *, system, messages, tools=None, tool_choice=None, effort="low",
                 max_tokens=2048) -> LLMResult:
        # copie : l'historique est muté après l'appel, on veut ce que le modèle a VU
        self.complete_calls.append({"system": system, "messages": [dict(m) for m in messages],
                                    "tools": tools, "tool_choice": tool_choice, "effort": effort})
        assert self.complete_queue, "complete() inattendu : le script est épuisé"
        item = self.complete_queue.pop(0)
        return item(system=system, messages=messages, tools=tools) if callable(item) else item

    def assert_exhausted(self) -> None:
        assert not self.parse_queue, f"parse non consommés : {self.parse_queue}"
        assert not self.complete_queue, f"complete non consommés : {self.complete_queue}"
