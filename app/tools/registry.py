"""Registre d'outils : l'UNIQUE chemin d'exécution, pour les deux modes et pour l'UI.

    execute(...)  =  garde-fou ACTION (point V)  ->  handler

`confirm_booking` n'est volontairement pas ici : voir `pickup.confirm_booking`, appelé
uniquement par POST /confirm (clic du shopper).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from app import settings
from app.guards.action import check_action
from app.session import Session
from app.shop import Shop
from app.tools import cart, pickup
from app.tools.catalog import compact, fiche
from app.tools.schemas import MODEL_TOOL_NAMES, tool_definitions

__all__ = ["MODEL_TOOL_NAMES", "ToolResult", "execute", "tool_definitions"]


@dataclass
class ToolResult:
    ok: bool
    data: dict = field(default_factory=dict)
    error: str | None = None
    code: str | None = None
    products: list[dict] = field(default_factory=list)  # produits compacts « montrés » (cartes)

    def to_content(self) -> str:
        """Contenu compact renvoyé au modèle (et stocké dans l'historique)."""
        payload = self.data if self.ok else {"error": self.error, "code": self.code, **self.data}
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    def summary(self) -> dict:
        """Résumé pour les traces."""
        if not self.ok:
            return {"ok": False, "code": self.code, "error": self.error}
        out: dict = {"ok": True}
        if "results" in self.data:
            out["count"] = len(self.data["results"])
            out["product_ids"] = [p["product_id"] for p in self.data["results"]]
        elif self.products:
            out["product_ids"] = [p["product_id"] for p in self.products]
        for key in ("ok", "code", "next_dates"):
            if key in self.data and key != "ok":
                out[key] = self.data[key]
        if "proposal" in self.data:
            out["proposal"] = {"id": self.data["proposal"]["id"], "date": self.data["proposal"]["date"]}
        if "cart" in self.data:
            out["cart_total_cents"] = self.data["cart"]["total_cents"]
        return out


def _fail(code: str, message: str, **data) -> ToolResult:
    return ToolResult(False, data=data, error=message, code=code)


# --------------------------------------------------------------------------- handlers
# Les règles métier ont déjà été vérifiées par check_action : ici on exécute.


def _search(shop: Shop, session: Session, args, resolved: dict) -> ToolResult:
    outcome = shop.catalog.search(
        category=resolved.get("category"),
        max_price_cents=round(args.max_price_eur * 100) if args.max_price_eur else None,
        exclude_tags=resolved.get("tags") or None,
        text=args.text,
    )
    results = [compact(p) for p in outcome.products]
    notes = list(outcome.notes)
    if not results:
        notes.append("Aucun produit ne correspond à ces critères.")
    return ToolResult(True, {"results": results, "count": len(results), "notes": notes},
                      products=results)


def _get_product(shop: Shop, session: Session, args, resolved: dict) -> ToolResult:
    p = shop.catalog.get(args.product_id)
    if p is None:
        return _fail("UNKNOWN_PRODUCT", f"Le produit « {args.product_id} » n'existe pas au catalogue.")
    return ToolResult(True, {"product": fiche(p)}, products=[compact(p)])


def _check_availability(shop: Shop, session: Session, args, resolved: dict) -> ToolResult:
    issue = pickup.check_line(shop.catalog, args.product_id, args.quantity, args.date,
                              shop.clock.today())
    if issue is None:
        return ToolResult(True, {"ok": True, "product_id": args.product_id,
                                 "quantity": args.quantity, "date": args.date})
    return ToolResult(True, {"ok": False, "code": issue.code, "reason": issue.message,
                             "next_dates": issue.next_dates, "product_id": args.product_id})


def _add_to_cart(shop: Shop, session: Session, args, resolved: dict) -> ToolResult:
    view = cart.add(shop, session, args.product_id, args.quantity, args.replace)
    p = shop.catalog.get(args.product_id)
    return ToolResult(True, {"cart": view}, products=[compact(p)] if p else [])


def _remove_from_cart(shop: Shop, session: Session, args, resolved: dict) -> ToolResult:
    return ToolResult(True, {"cart": cart.remove(shop, session, args.product_id)})


def _propose_pickup(shop: Shop, session: Session, args, resolved: dict) -> ToolResult:
    proposal = pickup.build_proposal(shop, session, args.date)
    session.pending = proposal
    return ToolResult(True, {
        "proposal": pickup.proposal_view(proposal),
        "cart": cart.cart_view(shop, session),
        "next_step": "Le shopper doit cliquer sur « Confirmer la réservation » : rien n'est réservé.",
    })


_HANDLERS = {
    "search_catalog": _search,
    "get_product": _get_product,
    "check_availability": _check_availability,
    "add_to_cart": _add_to_cart,
    "remove_from_cart": _remove_from_cart,
    "propose_pickup": _propose_pickup,
}


def execute(shop: Shop, session: Session, name: str, raw_args: dict) -> ToolResult:
    with session.lock:
        verdict = check_action(shop, session, name, raw_args)
        if not verdict.ok:
            return _fail(verdict.code or "REFUSED", verdict.message or "Action refusée.",
                         **verdict.data)
        result = _HANDLERS[name](shop, session, verdict.args, verdict.resolved)
        if result.ok and result.products:
            session.remember_products(result.products)
        return result


def max_cards() -> int:
    return settings.MAX_CARDS
