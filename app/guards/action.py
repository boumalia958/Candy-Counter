"""Garde-fou ACTION : le point `V`, avant toute exécution d'outil.

Appelé par `registry.execute`, donc identique en mode workflow (étapes de validation/écriture)
et en mode agentic (couche outils). Trois contrôles, dans l'ordre :
1. l'outil est dans la liste blanche (`confirm_booking` n'y est JAMAIS) ;
2. les arguments sont conformes au schéma ;
3. les règles métier sont respectées (stock, retrait, date, panier...).

Un refus n'est pas une exception : il est renvoyé au modèle comme tool_result d'erreur,
il peut corriger sans casser la conversation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError

from app.session import Session
from app.tools import pickup
from app.tools.catalog import VALID_CATEGORIES, resolve_allergens, resolve_category
from app.tools.schemas import ARGS, MODEL_TOOL_NAMES

if TYPE_CHECKING:
    from app.shop import Shop


@dataclass
class Verdict:
    ok: bool
    args: BaseModel | None = None
    code: str | None = None
    message: str | None = None
    data: dict = field(default_factory=dict)  # infos utiles au modèle (ex. dates alternatives)
    resolved: dict = field(default_factory=dict)  # valeurs normalisées par le garde-fou


def _refuse(code: str, message: str, **data) -> Verdict:
    return Verdict(False, code=code, message=message, data=data)


def _describe_validation_error(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        where = ".".join(str(x) for x in err["loc"]) or "arguments"
        parts.append(f"{where} : {err['msg']}")
    return "Arguments invalides — " + " ; ".join(parts)


def check_action(shop: Shop, session: Session, name: str, raw_args: dict) -> Verdict:
    # 1. liste blanche
    if name not in MODEL_TOOL_NAMES:
        return _refuse("TOOL_NOT_ALLOWED", f"L'outil « {name} » n'est pas autorisé.")

    # 2. schéma
    try:
        args = ARGS[name].model_validate(raw_args or {})
    except ValidationError as exc:
        return _refuse("INVALID_ARGUMENTS", _describe_validation_error(exc))

    # 3. règles métier
    rule = _RULES.get(name)
    verdict = rule(shop, session, args) if rule else Verdict(True)
    verdict.args = args
    return verdict


# --------------------------------------------------------------------------- règles par outil


def _rule_search(shop: Shop, session: Session, args) -> Verdict:
    resolved: dict = {"category": None, "tags": []}
    if args.category:
        category = resolve_category(args.category)
        if category is None:
            return _refuse("INVALID_ARGUMENTS",
                           f"Catégorie « {args.category} » inconnue. Valeurs : "
                           f"{', '.join(VALID_CATEGORIES)}.")
        resolved["category"] = category
    if args.exclude_allergens:
        tags, unknown = resolve_allergens(args.exclude_allergens)
        if unknown:
            # un filtre de sécurité n'est jamais ignoré en silence
            return _refuse("INVALID_ARGUMENTS",
                           f"Allergène(s) non reconnu(s) : {', '.join(unknown)}. "
                           "Impossible de filtrer de façon fiable ; ne prétends pas l'avoir fait.")
        resolved["tags"] = tags
    return Verdict(True, resolved=resolved)


def _issue_verdict(issue: pickup.Issue) -> Verdict:
    return _refuse(issue.code, issue.message, next_dates=issue.next_dates,
                   product_id=issue.product_id)


def _rule_add_to_cart(shop: Shop, session: Session, args) -> Verdict:
    existing = 0 if args.replace else session.cart.get(args.product_id, 0)
    issue = pickup.check_line(shop.catalog, args.product_id, existing + args.quantity, None,
                              shop.clock.today())
    return _issue_verdict(issue) if issue else Verdict(True)


def _rule_remove_from_cart(shop: Shop, session: Session, args) -> Verdict:
    if args.product_id not in session.cart:
        return _refuse("NOT_IN_CART", "Ce produit n'est pas dans le panier.")
    return Verdict(True)


def _rule_propose_pickup(shop: Shop, session: Session, args) -> Verdict:
    if not session.cart:
        return _refuse("EMPTY_CART", "Le panier est vide : ajoute d'abord au moins un produit.")
    issues = pickup.validate_order(shop.catalog, dict(session.cart), args.date, shop.clock.today())
    if issues:
        first = issues[0]
        return _refuse(first.code, " ".join(i.message for i in issues),
                       next_dates=first.next_dates, product_id=first.product_id)
    return Verdict(True)


_RULES = {
    "search_catalog": _rule_search,
    "add_to_cart": _rule_add_to_cart,
    "remove_from_cart": _rule_remove_from_cart,
    "propose_pickup": _rule_propose_pickup,
}
