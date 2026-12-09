"""Traces : une ligne JSONL par événement, dans traces/<session_id>.jsonl.

Les deux modes produisent les MÊMES types d'événements, donc des traces comparables :

    input_guard    verdict du garde-fou d'entrée
    llm_call       un appel LLM (label, latence, tokens)         -> « décisions du modèle »
    tool_call      un outil exécuté par le code (args, résultat compact, latence)
    action_guard   un refus du garde-fou ACTION (tool_result d'erreur renvoyé au modèle)
    output_guard   verdict du garde-fou de sortie (ok / régénération / repli)
    final_response la réponse livrée au shopper
    error          erreur LLM ou interne

Champs communs : ts, session_id, mode, turn, iteration, type. Selon l'événement : args,
result, latency_ms, tokens {input, output, cache_read, cache_creation}.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path

_SAFE = re.compile(r"[^A-Za-z0-9_-]")
_write_lock = threading.Lock()


def safe_id(session_id: str) -> str:
    return _SAFE.sub("_", session_id)[:80] or "anonymous"


class Tracer:
    def __init__(self, traces_dir: Path | None, session_id: str, mode: str, turn: int) -> None:
        self.traces_dir = traces_dir
        self.session_id = session_id
        self.mode = mode
        self.turn = turn
        self.events: list[dict] = []

    def event(self, type_: str, *, iteration: int = 0, args=None, result=None,
              latency_ms: int | None = None, tokens: dict | None = None, **extra) -> dict:
        ev: dict = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "session_id": self.session_id,
            "mode": self.mode,
            "turn": self.turn,
            "iteration": iteration,
            "type": type_,
        }
        if args is not None:
            ev["args"] = args
        if result is not None:
            ev["result"] = result
        if latency_ms is not None:
            ev["latency_ms"] = latency_ms
        if tokens is not None:
            ev["tokens"] = tokens
        ev.update(extra)
        self.events.append(ev)
        self._write(ev)
        return ev

    def _write(self, ev: dict) -> None:
        if not self.traces_dir:
            return
        self.traces_dir.mkdir(parents=True, exist_ok=True)
        path = self.traces_dir / f"{safe_id(self.session_id)}.jsonl"
        with _write_lock, path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")


def read_trace(traces_dir: Path, session_id: str, turn: int | None = None) -> list[dict]:
    """Événements d'un tour (par défaut le dernier) d'une session."""
    path = traces_dir / f"{safe_id(session_id)}.jsonl"
    if not path.exists():
        return []
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    if not events:
        return []
    wanted = turn if turn is not None else max(e["turn"] for e in events)
    return [e for e in events if e["turn"] == wanted]
