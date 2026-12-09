"""Socle commun des deux orchestrateurs : contexte de tour, appels LLM tracés, exécution d'outils.

C'est ici que « tout le reste est partagé » : prompt système, état injecté, tracing, passage
obligatoire des outils par le garde-fou ACTION. Seule la façon d'ENCHAÎNER diffère
(`workflow.py` : le code ; `agentic.py` : le modèle).
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Protocol, TypeVar

from pydantic import BaseModel

from app import settings
from app.guards.output import OutputContext
from app.i18n import CONFIRM_LABEL
from app.llm import LLMClient, LLMResult, ParseResult
from app.session import Session
from app.shop import Shop
from app.tools import cart as cart_tools
from app.tools import registry
from app.tools.catalog import format_eur
from app.tracing import Tracer

T = TypeVar("T", bound=BaseModel)

PERSONA = (settings.PROMPTS_DIR / "system.md").read_text(encoding="utf-8")

WEEKDAYS_FR = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MONTHS_FR = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
             "septembre", "octobre", "novembre", "décembre"]
CARD_TOOLS = ("search_catalog", "get_product")


def date_fr(d: date) -> str:
    return f"{WEEKDAYS_FR[d.weekday()]} {d.day} {MONTHS_FR[d.month - 1]} {d.year}"


@dataclass
class ToolEvent:
    name: str
    args: dict
    result: registry.ToolResult


class Orchestrator(Protocol):
    name: str

    def run(self, ctx: TurnContext) -> str:
        """Produit le brouillon de réponse. Ne l'enregistre PAS dans l'historique."""

    def rewrite(self, ctx: TurnContext, draft: str, problems: str) -> str:
        """Une régénération, avec le problème signalé au modèle."""


@dataclass
class TurnContext:
    shop: Shop
    session: Session
    llm: LLMClient
    tracer: Tracer
    mode: str
    user_message: str
    tool_events: list[ToolEvent] = field(default_factory=list)
    iteration: int = 0
    facts: dict = field(default_factory=dict)  # mode workflow : faits du tour pour la rédaction
    lang: str = "fr"  # langue du shopper : messages écrits en dur

    # ------------------------------------------------------------------ prompt & état

    def state_block(self) -> str:
        """État généré par le code, réinjecté à chaque appel (fait foi sur l'historique)."""
        today = self.shop.clock.today()
        limit = today + timedelta(days=settings.MAX_DAYS_AHEAD)
        view = cart_tools.cart_view(self.shop, self.session)
        if view["empty"]:
            cart = "vide"
        else:
            lines = "; ".join(
                f"{line['quantity']} × {line['name']} (id {line['product_id']}, {line['unit_price']} l'unité)"
                for line in view["lines"]
            )
            cart = f"{lines} — total {view['total']}"
        pending = self.session.pending
        pend = "aucun" if pending is None else (
            f"retrait le {pending.date} pour {format_eur(pending.total_cents)} ; le shopper doit "
            f"cliquer sur le bouton « {CONFIRM_LABEL[self.session.ui_lang]} » (rien n'est réservé "
            "tant qu'il ne l'a pas fait)"
        )
        return (
            "CONTEXTE (généré par le code, fait foi) :\n"
            f"- Aujourd'hui : {date_fr(today)} ({today.isoformat()}). "
            f"Retrait possible jusqu'au {limit.isoformat()} inclus.\n"
            f"- Panier : {cart}\n"
            f"- Récapitulatif de retrait en attente : {pend}\n"
            f"- Libellé exact du bouton de confirmation dans l'interface : "
            f"« {CONFIRM_LABEL[self.session.ui_lang]} »"
        )

    def system_blocks(self, addendum: str) -> list[dict]:
        """Persona stable (mise en cache) puis consignes du mode + état (volatiles)."""
        return [
            {"type": "text", "text": PERSONA, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": f"{addendum}\n\n{self.state_block()}"},
        ]

    # ------------------------------------------------------------------ appels LLM tracés

    def complete(self, label: str, **kwargs) -> LLMResult:
        self.iteration += 1
        res = self.llm.complete(**kwargs)
        self.tracer.event(
            "llm_call", iteration=self.iteration, latency_ms=res.latency_ms,
            tokens=res.usage.as_dict(),
            args={"label": label, "tools": bool(kwargs.get("tools"))},
            result={"stop_reason": res.stop_reason,
                    "tool_calls": [c.name for c in res.tool_calls],
                    "chars": len(res.text)},
        )
        return res

    def parse(self, label: str, schema: type[T], **kwargs) -> ParseResult:
        self.iteration += 1
        res = self.llm.parse(schema=schema, **kwargs)
        self.tracer.event(
            "llm_call", iteration=self.iteration, latency_ms=res.latency_ms,
            tokens=res.usage.as_dict(), args={"label": label, "structured": schema.__name__},
            result=(res.parsed.model_dump() if res.parsed is not None else {"error": res.error}),
        )
        return res

    # ------------------------------------------------------------------ outils

    def run_tool(self, name: str, args: dict) -> registry.ToolResult:
        """Exécution via le registre = garde-fou ACTION (point V) puis handler."""
        t0 = time.perf_counter()
        result = registry.execute(self.shop, self.session, name, args)
        latency = int((time.perf_counter() - t0) * 1000)
        self.tool_events.append(ToolEvent(name, args, result))
        self.tracer.event(
            "tool_call" if result.ok else "action_guard",
            iteration=self.iteration, args={"tool": name, **args},
            result=result.summary(), latency_ms=latency,
        )
        return result

    # ------------------------------------------------------------------ sorties du tour

    def cards(self) -> list[dict]:
        seen: dict[str, dict] = {}
        for ev in self.tool_events:
            if ev.name in CARD_TOOLS and ev.result.ok:
                for p in ev.result.products:
                    seen.setdefault(p["product_id"], p)
        return list(seen.values())[: settings.MAX_CARDS]

    def output_context(self) -> OutputContext:
        allowed: set[str] = set(self.session.cart)
        added: set[str] = set()
        removed: set[str] = set()
        for ev in self.tool_events:
            if not ev.result.ok:
                continue
            allowed.update(p["product_id"] for p in ev.result.products)
            if ev.name == "add_to_cart":
                added.add(ev.args.get("product_id", ""))
            elif ev.name == "remove_from_cart":
                removed.add(ev.args.get("product_id", ""))
        extra: set[int] = set()
        view = cart_tools.cart_view(self.shop, self.session)
        extra.add(view["total_cents"])
        extra.update(line["line_total_cents"] for line in view["lines"])
        if self.session.pending:
            allowed.update(i["product_id"] for i in self.session.pending.items)
            extra.add(self.session.pending.total_cents)
            extra.update(i["unit_price_cents"] * i["quantity"] for i in self.session.pending.items)
        return OutputContext(
            catalog=self.shop.catalog,
            user_message=self.user_message,
            allowed_product_ids=allowed,
            added_ids=added,
            removed_ids=removed,
            known_order_ids=set(self.session.confirmed.values()) | self.shop.bookings.order_ids(),
            extra_cents=extra,
            has_pending=self.session.pending is not None,
        )


# --------------------------------------------------------------------------- historique


def flatten_history(messages: list[dict], tool_result_chars: int = 500) -> list[dict]:
    """Historique en texte simple (sans blocs d'outils) pour les appels sans outils.

    Les résultats d'outils d'un tour agentic précédent sont conservés sous forme de courtes
    notes : l'historique reste complet quel que soit le mode utilisé aux tours précédents.
    """
    flat: list[dict] = []
    for m in messages:
        content = m["content"]
        if isinstance(content, str):
            text = content
        else:
            parts = []
            for b in content:
                kind = b.get("type")
                if kind == "text" and b.get("text"):
                    parts.append(b["text"])
                elif kind == "tool_use":
                    parts.append(f"[outil {b['name']} {json.dumps(b['input'], ensure_ascii=False)}]")
                elif kind == "tool_result":
                    parts.append(f"[résultat {str(b.get('content'))[:tool_result_chars]}]")
            text = "\n".join(parts)
        if not text.strip():
            continue
        if flat and flat[-1]["role"] == m["role"]:
            flat[-1]["content"] += "\n" + text
        else:
            flat.append({"role": m["role"], "content": text})
    return flat
