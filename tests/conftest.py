"""Fixtures partagées : catalogue synthétique contrôlé, horloge figée, boutique en mémoire."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from app.clock import FixedClock
from app.session import Session
from app.shop import Shop

# Mercredi 9 décembre 2026. Vendredi = 2026-12-11, samedi = 2026-12-12.
TODAY = date(2026, 12, 9)

ALL_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _product(pid, name, category, price, stock, *, pickup=True, allergens=(), traces=(),
             cadence="daily", made_on=None, monthly_rule=None, brand="Maison", aisle="A1",
             allergen_flag=True, ingredients="sucre"):
    availability = {
        "cadence": cadence,
        "made_on": made_on if made_on is not None else (ALL_DAYS if cadence == "daily" else []),
        "batch_label": f"{cadence} batch",
        "pickup_window_days": 1,
    }
    if monthly_rule:
        availability["monthly_rule"] = monthly_rule
    return {
        "product_id": pid,
        "display_name": name,
        "brand": brand,
        "category": category,
        "price_cents": price,
        "stock_quantity": stock,
        "aisle": aisle,
        "pickup_available": pickup,
        "allergens": list(allergens),
        "traces": list(traces),
        "ingredients": ingredients,
        "data_quality": {"allergen_data_available": allergen_flag},
        "sustainability": {"nutriscore_grade": "c"},
        "availability": availability,
    }


CATALOG = {
    "generated_from": "test",
    "products": [
        # fruité, sans arachides, lot le samedi
        _product("1001", "Fruchtgummi Erdbeere", "gummies", 469, 9, allergens=["en:apple"],
                 cadence="weekly", made_on=["saturday"], ingredients="sucre, fraise, pomme"),
        # fruité, lot le jeudi -> retrait jeudi ou vendredi
        _product("1002", "Cordes Fruitées Bunte", "gummies", 479, 5, allergens=["en:gluten"],
                 cadence="weekly", made_on=["thursday"], ingredients="sucre, jus de fruit"),
        # quotidien, traces de fruits à coque
        _product("1003", "Caramel Beurre Salé", "caramel", 209, 11, allergens=["en:milk"],
                 traces=["en:nuts"]),
        # contient des fruits à coque
        _product("1004", "Praliné Noisette", "chocolate", 589, 28, allergens=["en:nuts"]),
        # contient des arachides
        _product("1005", "Barre Cacahuète", "candy", 349, 12, allergens=["en:peanuts"]),
        # rupture + pause + allergènes inconnus (listes vides)
        _product("1006", "Gummibären Mystère", "gummies", 629, 0, pickup=False,
                 cadence="paused", made_on=["wednesday"]),
        # allergènes inconnus mais disponible
        _product("1007", "Mango Fruity Mix", "gummies", 299, 20, cadence="weekly",
                 made_on=["sunday"], ingredients="mangue"),
        # lot mensuel : 3e mardi (15 décembre 2026)
        _product("1008", "Dragées du Mois", "candy", 339, 18, allergens=["en:milk"],
                 cadence="monthly", made_on=["tuesday"],
                 monthly_rule={"ordinal": "third", "weekday": "tuesday"}),
        # sour candy quotidien
        _product("1009", "Sour Crawlers", "sour candy", 519, 26, allergens=["en:gelatin"]),
        # stock faible
        _product("1010", "Edition Limitée Truffes", "chocolate", 899, 2, allergens=["en:milk"]),
    ],
}


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    (d / "curated_catalog.json").write_text(json.dumps(CATALOG), encoding="utf-8")
    (d / "bookings.json").write_text(
        json.dumps({"bookings": [{"order_id": "CS-91EC17744ABD", "pickup_date": "2026-12-01",
                                  "items": [{"product_id": "1003", "name": "x", "quantity": 1}],
                                  "status": "confirmed"}]}),
        encoding="utf-8",
    )
    return d


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(TODAY)


@pytest.fixture
def shop(data_dir: Path, clock: FixedClock) -> Shop:
    return Shop.load(data_dir, clock)


@pytest.fixture
def session() -> Session:
    return Session(id="s-test")


def read_bookings(data_dir: Path) -> list[dict]:
    return json.loads((data_dir / "bookings.json").read_text(encoding="utf-8"))["bookings"]


def read_stock(data_dir: Path, pid: str) -> int:
    path = data_dir / "curated_catalog.json"
    products = json.loads(path.read_text(encoding="utf-8"))["products"]
    return next(p["stock_quantity"] for p in products if p["product_id"] == pid)
