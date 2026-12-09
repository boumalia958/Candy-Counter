"""Pipeline commun aux deux modes :

    API -> garde-fou ENTRÉE -> historique -> orchestrateur -> garde-fou SORTIE -> historique -> UI

Seul l'orchestrateur change (`workflow` ou `agentic`). Les actions des boutons de l'UI
(ajouter, retirer, proposer un retrait, confirmer) passent par les mêmes outils et le même
garde-fou ACTION ; `confirm_booking` n'est atteignable que par ici (clic), jamais par un LLM.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import Path

from app.guards.input import check_input
from app.guards.output import check_output, describe
from app.i18n import CONFIRM_LABEL, detect_lang, msg
from app.llm import LLMClient, LLMError
from app.orchestrators.agentic import AgenticOrchestrator
from app.orchestrators.base import Orchestrator, TurnContext
from app.orchestrators.workflow import WorkflowOrchestrator
from app.session import SessionStore
from app.shop import Shop
from app.tools import cart as cart_tools
from app.tools import pickup, registry
from app.tracing import Tracer, read_trace


@dataclass
class TurnResult:
    session_id: str
    mode: str
    turn: int
    reply: str
    refused: bool = False
    cards: list[dict] = field(default_factory=list)
    cart: dict = field(default_factory=dict)
    pending: dict | None = None
    trace: list[dict] = field(default_factory=list)
    error: str | None = None


@dataclass
class ActionResult:
    ok: bool
    message: str
    cart: dict
    pending: dict | None
    order_id: str | None = None
    already_confirmed: bool = False
    trace: list[dict] = field(default_factory=list)


class ChatService:
    def __init__(
        self,
        shop: Shop,
        sessions: SessionStore,
        llm: LLMClient,
        traces_dir: Path | None,
        orchestrators: dict[str, Orchestrator] | None = None,
    ) -> None:
        self.shop = shop
        self.sessions = sessions
        self.llm = llm
        self.traces_dir = traces_dir
        self.orchestrators = orchestrators or {
            "workflow": WorkflowOrchestrator(),
            "agentic": AgenticOrchestrator(),
        }

    # ------------------------------------------------------------------ état

    def _views(self, session) -> tuple[dict, dict | None]:
        pending = pickup.proposal_view(session.pending) if session.pending else None
        return cart_tools.cart_view(self.shop, session), pending

    def state(self, session_id: str) -> dict:
        session = self.sessions.get_or_create(session_id)
        cart, pending = self._views(session)
        return {"session_id": session_id, "mode": session.mode, "cart": cart, "pending": pending}

    def trace(self, session_id: str, turn: int | None = None) -> dict:
        events = read_trace(self.traces_dir, session_id, turn) if self.traces_dir else []
        return {"turn": events[0]["turn"] if events else 0, "events": events}

    # ------------------------------------------------------------------ chat

    def chat(self, session_id: str | None, mode: str, message: str,
             lang: str | None = None) -> TurnResult:
        session_id = session_id or uuid.uuid4().hex[:16]
        session = self.sessions.get_or_create(session_id)
        orchestrator = self.orchestrators[mode]

        with session.lock:
            session.turn += 1
            session.mode = mode
            if lang:
                session.ui_lang = lang
            tracer = Tracer(self.traces_dir, session_id, mode, session.turn)

            # --- garde-fou ENTRÉE (code, avant l'historique) --------------------------------
            session.lang = detect_lang(message or "") or lang or session.lang
            verdict = check_input(message, session.lang)
            tracer.event("input_guard", args={"chars": len(message or "")},
                         result={"ok": verdict.ok, "code": verdict.code})
            if not verdict.ok:
                tracer.event("final_response", result={"refused": True, "code": verdict.code})
                cart, pending = self._views(session)
                return TurnResult(session_id, mode, session.turn, verdict.message or "", True,
                                  cart=cart, pending=pending, trace=tracer.events)

            # --- historique : le message n'entre qu'une fois accepté -----------------------
            session.messages.append({"role": "user", "content": message})
            ctx = TurnContext(self.shop, session, self.llm, tracer, mode, message, lang=session.lang)

            error: str | None = None
            try:
                draft = orchestrator.run(ctx)
                reply = self._guard_output(orchestrator, ctx, draft)
            except LLMError as exc:
                error = str(exc)
                down = msg("LLM_DOWN", session.lang)
                reply = down if "clé" not in error.lower() else f"{down} ({error})"
                tracer.event("error", result={"kind": "llm", "message": error})

            # --- historique : réponse validée (jamais le brouillon refusé) -------------------
            session.messages.append({"role": "assistant", "content": reply})
            tracer.event("final_response", result={"chars": len(reply), "cards": len(ctx.cards())})
            cart, pending = self._views(session)
            return TurnResult(session_id, mode, session.turn, reply, False, ctx.cards(), cart,
                              pending, tracer.events, error)

    def _guard_output(self, orchestrator: Orchestrator, ctx: TurnContext, draft: str) -> str:
        """Contrôle la réponse rédigée ; une régénération ; sinon repli écrit en dur."""
        violations = check_output(draft, ctx.output_context())
        ctx.tracer.event("output_guard", result={
            "ok": not violations, "violations": [v.code for v in violations], "attempt": 1})
        if not violations:
            return draft

        problems = describe(violations)
        retry = orchestrator.rewrite(ctx, draft, problems)
        again = check_output(retry, ctx.output_context())
        ctx.tracer.event("output_guard", result={
            "ok": not again, "violations": [v.code for v in again], "attempt": 2,
            "action": "regenerated" if not again else "fallback"})
        return retry if not again else msg("FALLBACK_REPLY", ctx.lang)

    # ------------------------------------------------------------------ actions des boutons

    def _ui_action(self, session_id: str, label: str, user_text: str, fn,
                   lang: str | None = None) -> ActionResult:
        session = self.sessions.get_or_create(session_id)
        with session.lock:
            if lang:
                session.ui_lang = session.lang = lang
            session.turn += 1
            tracer = Tracer(self.traces_dir, session_id, "ui", session.turn)
            tracer.event("ui_action", args={"action": label})
            ok, message, extra = fn(session, tracer)
            session.messages.append({"role": "user", "content": user_text})
            session.messages.append({"role": "assistant", "content": message})
            tracer.event("final_response", result={"ok": ok, "action": label})
            cart, pending = self._views(session)
            return ActionResult(ok, message, cart, pending, trace=tracer.events, **extra)

    def _run(self, session, tracer, name: str, args: dict):
        ctx = TurnContext(self.shop, session, self.llm, tracer, "ui", "")
        return ctx.run_tool(name, args)

    def add_to_cart(self, session_id: str, product_id: str, quantity: int = 1,
                    lang: str | None = None) -> ActionResult:
        product = self.shop.catalog.get(product_id)
        name = product.display_name if product else product_id

        def fn(session, tracer):
            r = self._run(session, tracer, "add_to_cart",
                          {"product_id": product_id, "quantity": quantity})
            if r.ok:
                return True, msg("UI_ADDED", session.lang, name=name, qty=quantity,
                                 total=r.data["cart"]["total"]), {}
            return False, msg("UI_ADD_FAIL", session.lang, name=name, reason=r.error), {}

        return self._ui_action(session_id, "add_to_cart",
                               f"[Action boutique] J'ajoute {quantity} × {name} au panier.", fn, lang)

    def remove_from_cart(self, session_id: str, product_id: str,
                         lang: str | None = None) -> ActionResult:
        product = self.shop.catalog.get(product_id)
        name = product.display_name if product else product_id

        def fn(session, tracer):
            r = self._run(session, tracer, "remove_from_cart", {"product_id": product_id})
            if r.ok:
                return True, msg("UI_REMOVED", session.lang, name=name,
                                 total=r.data["cart"]["total"]), {}
            return False, msg("UI_REMOVE_FAIL", session.lang, name=name, reason=r.error), {}

        return self._ui_action(session_id, "remove_from_cart",
                               f"[Action boutique] Je retire {name} du panier.", fn, lang)

    def propose_pickup(self, session_id: str, date: str, lang: str | None = None) -> ActionResult:
        def fn(session, tracer):
            r = self._run(session, tracer, "propose_pickup", {"date": date})
            if r.ok:
                p = r.data["proposal"]
                return True, msg("UI_RECAP", session.lang, date=p["date"], total=p["total"],
                                 button=CONFIRM_LABEL[session.ui_lang]), {}
            return False, msg("UI_PROPOSE_FAIL", session.lang, reason=r.error), {}

        return self._ui_action(session_id, "propose_pickup",
                               f"[Action boutique] Je demande un retrait le {date}.", fn, lang)

    def confirm(self, session_id: str, proposal_id: str, lang: str | None = None) -> ActionResult:
        """Seul chemin vers `confirm_booking` : le clic du shopper."""

        def fn(session, tracer):
            date = session.pending.date if session.pending else ""
            result = pickup.confirm_booking(self.shop, session, proposal_id)
            tracer.event("tool_call", args={"tool": "confirm_booking", "proposal_id": proposal_id,
                                            "source": "ui"},
                         result={"ok": result.ok, "order_id": result.order_id,
                                 "code": result.code, "already_confirmed": result.already_confirmed})
            if result.ok and result.already_confirmed:
                text = msg("UI_ALREADY", session.lang, order_id=result.order_id)
            elif result.ok:
                text = msg("UI_CONFIRMED", session.lang, order_id=result.order_id, date=date)
            else:
                text = msg("UI_CONFIRM_FAIL", session.lang, reason=result.message)
            return result.ok, text, {"order_id": result.order_id,
                                    "already_confirmed": result.already_confirmed}

        return self._ui_action(session_id, "confirm_booking",
                               "[Action boutique] Je confirme la réservation.", fn, lang)


__all__ = ["ActionResult", "ChatService", "TurnResult", "registry"]
