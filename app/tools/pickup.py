"""Règles de retrait : UNE seule implémentation, appelée par les deux modes et par /confirm.

Règles métier (le modèle ne décide jamais de rien de tout ça) :
- produit existant, `pickup_available`, quantité >= 1 et <= stock ;
- date ISO valide, non passée, au plus 14 jours dans le futur ;
- la date doit tomber un jour de lot du produit (`made_on` ; Nième jour du mois pour les lots
  mensuels) ou dans les `pickup_window_days` jours qui suivent ; un produit en pause n'a aucun
  jour de lot.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from app import settings
from app.session import Proposal, Session
from app.tools.catalog import Catalog, Product, format_eur

if TYPE_CHECKING:
    from app.shop import Shop

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1}
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass
class Issue:
    code: str
    message: str  # en français : montrable tel quel au shopper
    product_id: str | None = None
    next_dates: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- dates


def parse_iso_date(value: str) -> date | None:
    value = (value or "").strip()
    if not _ISO.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def is_batch_day(p: Product, d: date) -> bool:
    a = p.availability
    if not a or a.cadence == "paused":
        return False
    weekday = WEEKDAYS[d.weekday()]
    if weekday not in a.made_on:
        return False
    if a.cadence == "monthly":
        rule = a.monthly_rule or {}
        ordinal = ORDINALS.get(str(rule.get("ordinal", "")).lower())
        if ordinal is None or rule.get("weekday", "").lower() != weekday:
            return False
        if ordinal == -1:
            return (d + timedelta(days=7)).month != d.month
        return (d.day - 1) // 7 + 1 == ordinal
    return True


def is_pickup_day(p: Product, d: date) -> bool:
    """Jour de lot, ou jour dans la fenêtre de retrait qui suit un jour de lot."""
    window = p.availability.pickup_window_days if p.availability else 0
    return any(is_batch_day(p, d - timedelta(days=k)) for k in range(window + 1))


def next_pickup_dates(p: Product, start: date, end: date, n: int = 3) -> list[str]:
    out: list[str] = []
    d = start
    while d <= end and len(out) < n:
        if is_pickup_day(p, d):
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


# --------------------------------------------------------------------------- validation


def check_line(
    catalog: Catalog,
    product_id: str,
    quantity: int,
    on: str | None,
    today: date,
) -> Issue | None:
    """Valide une ligne (produit, quantité, date de retrait facultative). None = valide."""
    p = catalog.get(product_id)
    if p is None:
        return Issue("UNKNOWN_PRODUCT", f"Le produit « {product_id} » n'existe pas au catalogue.",
                     product_id)
    if not isinstance(quantity, int) or quantity < 1:
        return Issue("INVALID_QUANTITY", "La quantité doit être un entier supérieur ou égal à 1.",
                     product_id)
    if not p.pickup_available:
        return Issue("PICKUP_UNAVAILABLE",
                     f"« {p.display_name} » n'est pas disponible au retrait pour le moment.",
                     product_id)
    if quantity > p.stock_quantity:
        reste = (f"il n'en reste que {p.stock_quantity}" if p.stock_quantity
                 else "il est en rupture de stock")
        return Issue("INSUFFICIENT_STOCK",
                     f"Stock insuffisant pour « {p.display_name} » : {reste}.", product_id)
    if on is None:
        return None

    d = parse_iso_date(on)
    if d is None:
        return Issue("INVALID_DATE",
                     f"La date « {on} » n'est pas valide : format attendu AAAA-MM-JJ.", product_id)
    if d < today:
        return Issue("DATE_IN_PAST", f"Le {d.isoformat()} est déjà passé.", product_id)
    limit = today + timedelta(days=settings.MAX_DAYS_AHEAD)
    if d > limit:
        return Issue("DATE_TOO_FAR",
                     f"Un retrait ne peut pas être programmé au-delà du {limit.isoformat()} "
                     f"({settings.MAX_DAYS_AHEAD} jours).", product_id)
    if not is_pickup_day(p, d):
        nxt = next_pickup_dates(p, today, limit)
        suite = f" Prochains retraits possibles : {', '.join(nxt)}." if nxt else \
            " Aucun retrait possible dans les 14 prochains jours."
        return Issue("NOT_A_BATCH_DAY",
                     f"« {p.display_name} » n'est pas disponible au retrait le {d.isoformat()}.{suite}",
                     product_id, nxt)
    return None


def validate_order(catalog: Catalog, lines: dict[str, int], on: str, today: date) -> list[Issue]:
    issues: list[Issue] = []
    for product_id, quantity in lines.items():
        issue = check_line(catalog, product_id, quantity, on, today)
        if issue:
            issues.append(issue)
    return issues


def earliest_valid_date(catalog: Catalog, lines: dict[str, int], today: date) -> str | None:
    """Premier jour (dans la limite des 14 jours) où TOUT le panier est retirable, sinon None.

    Calculé par le code : « le prochain jour possible » ne doit jamais être deviné par le modèle.
    """
    for offset in range(settings.MAX_DAYS_AHEAD + 1):
        candidate = (today + timedelta(days=offset)).isoformat()
        if not validate_order(catalog, lines, candidate, today):
            return candidate
    return None


# --------------------------------------------------------------------------- réservations


class BookingStore:
    """bookings.json : liste des réservations confirmées."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._raw = json.loads(path.read_text(encoding="utf-8"))
        self._raw.setdefault("bookings", [])

    @property
    def bookings(self) -> list[dict]:
        return self._raw["bookings"]

    def order_ids(self) -> set[str]:
        return {b["order_id"] for b in self.bookings}

    def append(self, booking: dict) -> None:
        self.bookings.append(booking)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._raw, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self._path)


def new_order_id(existing: set[str]) -> str:
    """`CS-` + 12 caractères hexadécimaux majuscules, unique."""
    while True:
        order_id = "CS-" + secrets.token_hex(6).upper()
        if order_id not in existing:
            return order_id


def build_proposal(shop: Shop, session: Session, on: str) -> Proposal:
    items = []
    total = 0
    for product_id, qty in session.cart.items():
        p = shop.catalog.get(product_id)
        assert p is not None
        items.append({"product_id": product_id, "name": p.display_name, "quantity": qty,
                      "unit_price_cents": p.price_cents})
        total += p.price_cents * qty
    return Proposal(id="PR-" + uuid.uuid4().hex[:8].upper(), date=on, items=items,
                    total_cents=total)


def proposal_view(proposal: Proposal) -> dict:
    return {
        "id": proposal.id,
        "date": proposal.date,
        "items": [
            {**i, "unit_price": format_eur(i["unit_price_cents"]),
             "line_total": format_eur(i["unit_price_cents"] * i["quantity"])}
            for i in proposal.items
        ],
        "total_cents": proposal.total_cents,
        "total": format_eur(proposal.total_cents),
    }


@dataclass
class ConfirmResult:
    ok: bool
    order_id: str | None = None
    already_confirmed: bool = False
    code: str | None = None
    message: str | None = None
    booking: dict | None = None


def confirm_booking(shop: Shop, session: Session, proposal_id: str) -> ConfirmResult:
    """Écrit la réservation. JAMAIS exposé au modèle : appelé uniquement par POST /confirm.

    Revalide stock et date au moment de l'écriture (même si check_availability avait dit oui
    plus tôt) et reste idempotent : un second appel renvoie le même order_id sans rien écrire.
    """
    with shop.lock:
        if proposal_id in session.confirmed:
            return ConfirmResult(True, session.confirmed[proposal_id], already_confirmed=True)

        proposal = session.pending
        if proposal is None or proposal.id != proposal_id:
            return ConfirmResult(False, code="UNKNOWN_PROPOSAL",
                                 message="Cette proposition de retrait n'existe plus.")

        lines = {i["product_id"]: i["quantity"] for i in proposal.items}
        issues = validate_order(shop.catalog, lines, proposal.date, shop.clock.today())
        if issues:
            return ConfirmResult(False, code=issues[0].code,
                                 message=" ".join(i.message for i in issues))

        order_id = new_order_id(shop.bookings.order_ids())
        booking = {
            "order_id": order_id,
            "pickup_date": proposal.date,
            "items": [{"product_id": i["product_id"], "name": i["name"], "quantity": i["quantity"]}
                      for i in proposal.items],
            "status": "confirmed",
        }
        shop.bookings.append(booking)
        for product_id, qty in lines.items():
            shop.catalog.adjust_stock(product_id, -qty)
        shop.catalog.save()

        session.confirmed[proposal_id] = order_id
        session.cart.clear()
        session.pending = None
        return ConfirmResult(True, order_id, booking=booking)
