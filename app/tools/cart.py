"""Panier de session. Les règles (stock, retrait) sont vérifiées en amont par le garde-fou ACTION."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.session import Session
from app.tools.catalog import compact, format_eur

if TYPE_CHECKING:
    from app.shop import Shop


def cart_view(shop: Shop, session: Session) -> dict:
    lines = []
    total = 0
    for product_id, qty in session.cart.items():
        p = shop.catalog.get(product_id)
        if p is None:
            continue
        line_total = p.price_cents * qty
        total += line_total
        lines.append({
            "product_id": product_id, "name": p.display_name, "quantity": qty,
            "unit_price_cents": p.price_cents, "unit_price": format_eur(p.price_cents),
            "line_total_cents": line_total, "line_total": format_eur(line_total),
            "stock": p.stock_quantity,
        })
    return {"lines": lines, "total_cents": total, "total": format_eur(total), "empty": not lines}


def add(shop: Shop, session: Session, product_id: str, quantity: int, replace: bool) -> dict:
    session.cart[product_id] = quantity if replace else session.cart.get(product_id, 0) + quantity
    session.pending = None  # le panier a changé : l'ancien récapitulatif n'est plus valable
    p = shop.catalog.get(product_id)
    if p:
        session.remember_products([compact(p)])
    return cart_view(shop, session)


def remove(shop: Shop, session: Session, product_id: str) -> dict:
    session.cart.pop(product_id, None)
    session.pending = None
    return cart_view(shop, session)
