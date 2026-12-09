"""Garde-fou SORTIE : vérifie la réponse rédigée, en code, avant qu'elle n'atteigne le shopper.

Contrôles :
1. tout produit cité appartient aux résultats d'outils de ce tour (ou au panier / à la
   proposition en attente, ou a été nommé par le shopper) ;
2. tout montant en euros vient des données (prix, multiples, totaux) ou du shopper ;
3. aucune action annoncée qui n'a pas été réellement exécutée (réservation, ajout/retrait
   du panier, numéro de commande).

Si incohérent : une régénération avec le problème signalé au modèle (orchestrateur), puis une
réponse de repli écrite en dur. Chaque déclenchement est tracé.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.i18n import MESSAGES
from app.tools.catalog import Catalog, format_eur, norm

FALLBACK_REPLY = MESSAGES["FALLBACK_REPLY"]["fr"]


@dataclass
class Violation:
    code: str
    detail: str


@dataclass
class OutputContext:
    catalog: Catalog
    user_message: str
    allowed_product_ids: set[str]
    added_ids: set[str] = field(default_factory=set)
    removed_ids: set[str] = field(default_factory=set)
    known_order_ids: set[str] = field(default_factory=set)
    extra_cents: set[int] = field(default_factory=set)  # totaux panier / proposition
    has_pending: bool = False  # un récapitulatif de retrait existe réellement
    booking_confirmed_this_turn: bool = False  # jamais vrai dans un tour de chat


def describe(violations: list[Violation]) -> str:
    return " ".join(f"- {v.detail}" for v in violations)


# --------------------------------------------------------------------------- produits


def _name_keys(name: str) -> list[str]:
    n = norm(name)
    tokens = n.split()
    keys = [n]
    if len(tokens) > 3:
        keys.append(" ".join(tokens[:3]))
    return [k for k in keys if len(k) >= 6]


def _mentions(text_norm: str, name: str) -> bool:
    padded = f" {text_norm} "
    return any(f" {k} " in padded for k in _name_keys(name))


def _check_products(reply: str, ctx: OutputContext) -> list[Violation]:
    reply_n, user_n = norm(reply), norm(ctx.user_message)
    out = []
    for p in ctx.catalog.all():
        if p.product_id in ctx.allowed_product_ids:
            continue
        if _mentions(reply_n, p.display_name) and not _mentions(user_n, p.display_name):
            out.append(Violation(
                "UNGROUNDED_PRODUCT",
                f"Tu cites « {p.display_name} » alors que ce produit ne figure pas dans les "
                "résultats d'outils de ce tour : ne cite que des produits réellement trouvés."))
    return out


# --------------------------------------------------------------------------- prix

_EUR = re.compile(r"(\d{1,5}(?:[.,]\d{1,2})?)\s?(?:€|euros?\b|eur\b)|€\s?(\d{1,5}(?:[.,]\d{1,2})?)",
                  re.IGNORECASE)


def _amounts(text: str) -> set[int]:
    cents = set()
    for m in _EUR.finditer(text):
        raw = (m.group(1) or m.group(2)).replace(",", ".")
        cents.add(round(float(raw) * 100))
    return cents


def _check_prices(reply: str, ctx: OutputContext) -> list[Violation]:
    found = _amounts(reply)
    if not found:
        return []
    allowed = set(ctx.extra_cents) | _amounts(ctx.user_message)
    for pid in ctx.allowed_product_ids:
        p = ctx.catalog.get(pid)
        if p:
            allowed |= {p.price_cents * k for k in range(1, 21)}
    return [Violation(
        "UNGROUNDED_PRICE",
        f"Le montant {format_eur(c)} ne vient d'aucune donnée de ce tour : n'indique que des "
        "prix et totaux issus des résultats d'outils.") for c in sorted(found - allowed)]


# --------------------------------------------------------------------------- actions annoncées

_NEGATION = (
    "not", "n't", "nothing", "never", "no ", "until", "before",
    "rien", "pas", "jamais", "aucun", "avant", "tant que", "tant qu", "sans", "n'", "ne ",
)

_BOOKING = re.compile(
    r"r[ée]servation\s+(?:est\s+|a\s+[ée]t[ée]\s+|bien\s+)?(?:confirm[ée]e|valid[ée]e|effectu[ée]e|enregistr[ée]e)"
    r"|\b(?:c'est|est|ai|avons|a\s+[ée]t[ée])\s+(?:bien\s+)?(?:r[ée]serv[ée]e?s?|confirm[ée]e?s?)\b"
    r"|commande\s+(?:est\s+)?(?:confirm[ée]e|valid[ée]e|pass[ée]e)"
    r"|retrait\s+(?:est\s+)?(?:confirm[ée]|r[ée]serv[ée])"
    r"|j'ai\s+(?:bien\s+)?r[ée]serv[ée]"
    r"|\b(?:booking|order|reservation|pickup)\s+(?:is\s+|has\s+been\s+|was\s+)?(?:confirmed|booked|placed)"
    r"|\bi(?:'ve|\s+have)?\s+(?:booked|reserved)\b",
    re.IGNORECASE,
)
_ADDED = re.compile(
    r"(?:j'ai|ai\s+bien|est\s+bien|a\s+bien\s+[ée]t[ée]|ont\s+[ée]t[ée]|je\s+viens\s+d')\s*"
    r"(?:ajout[ée]e?s?|mis(?:es?)?|plac[ée]e?s?)\b"
    r"|ajout[ée]e?s?\s+(?:bien\s+)?(?:à|au|dans)\s+(?:votre|ton|le|ta|la)\s+panier"
    r"|\bi(?:'ve|\s+have)?\s+added\b"
    r"|\badded\s+(?:\w+\s+){0,6}?to\s+(?:your|the)\s+(?:cart|basket)",
    re.IGNORECASE,
)
_REMOVED = re.compile(
    r"retir[ée]e?s?\s+(?:de|du)\s+(?:votre|ton|le)\s+panier"
    r"|removed\s+(?:\w+\s+){0,6}?from\s+(?:your|the)\s+(?:cart|basket)",
    re.IGNORECASE,
)
# « récapitulatif prêt » / « cliquez sur Confirmer » n'ont de sens que si un récapitulatif existe.
_RECAP = re.compile(
    r"r[ée]capitulatif\s+(?:de\s+retrait\s+)?(?:est\s+)?(?:pr[êe]t|disponible|cr[éée]{1,2})"
    r"|\b(?:cliquez|clique|cliquer)\s+sur\s+[«\"]?\s*confirmer"
    r"|\b(?:summary|recap)\s+is\s+(?:ready|available)"
    r"|\bclick\s+(?:on\s+)?[«\"“']?\s*(?:confirm|confirmer)",
    re.IGNORECASE,
)
_ORDER_ID = re.compile(r"\bCS-[0-9A-F]{12}\b")


def _real_claim(pattern: re.Pattern[str], text: str) -> bool:
    for m in pattern.finditer(text):
        before = text[max(0, m.start() - 30): m.start()].lower()
        if not any(neg in before for neg in _NEGATION):
            return True
    return False


def _check_actions(reply: str, ctx: OutputContext) -> list[Violation]:
    out = []
    if not ctx.booking_confirmed_this_turn and _real_claim(_BOOKING, reply):
        out.append(Violation(
            "UNEXECUTED_BOOKING",
            "Tu annonces une réservation confirmée alors qu'aucune réservation n'existe : tu ne "
            "peux pas réserver, seul le shopper le fait en cliquant sur « Confirmer la réservation »."))
    if not ctx.added_ids and _real_claim(_ADDED, reply):
        out.append(Violation(
            "UNEXECUTED_CART",
            "Tu annonces un ajout au panier qui n'a pas eu lieu ce tour : appelle l'outil "
            "add_to_cart avant de l'annoncer."))
    if not ctx.has_pending and _real_claim(_RECAP, reply):
        out.append(Violation(
            "UNEXECUTED_PROPOSAL",
            "Tu annonces un récapitulatif de retrait prêt (ou invites à cliquer sur « Confirmer ») "
            "alors qu'aucun récapitulatif n'existe : il faut que propose_pickup ait réussi. "
            "Explique plutôt ce qui manque (produit, quantité, date) ou la raison du refus."))
    if not ctx.removed_ids and _REMOVED.search(reply):
        out.append(Violation(
            "UNEXECUTED_CART",
            "Tu annonces un retrait du panier qui n'a pas eu lieu ce tour."))
    for order_id in _ORDER_ID.findall(reply):
        if order_id not in ctx.known_order_ids:
            out.append(Violation("UNKNOWN_ORDER_ID",
                                 f"Le numéro de commande {order_id} n'existe pas : n'en invente jamais."))
    return out


def check_output(reply: str, ctx: OutputContext) -> list[Violation]:
    return _check_products(reply, ctx) + _check_prices(reply, ctx) + _check_actions(reply, ctx)
