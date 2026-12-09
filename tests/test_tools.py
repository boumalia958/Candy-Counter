"""Couche outils et validation métier : testée SANS LLM, c'est le cœur de l'app.

Tout passe par `registry.execute`, le point `V` (garde-fou ACTION) que le mode workflow
et le mode agentic traversent à l'identique.
"""

from __future__ import annotations

import re
from datetime import date

import pytest

from app.session import Session
from app.tools import pickup, registry
from tests.conftest import read_bookings, read_stock

FRIDAY = "2026-12-11"
SATURDAY = "2026-12-12"


def run(shop, session, name, **args):
    return registry.execute(shop, session, name, args)


def ids(result):
    return [p["product_id"] for p in result.data["results"]]


# --------------------------------------------------------------------------- search_catalog

class TestSearch:
    def test_filtre_par_categorie(self, shop, session):
        r = run(shop, session, "search_catalog", category="chocolat")
        assert r.ok
        assert set(ids(r)) == {"1004", "1010"}

    def test_categorie_inconnue_est_refusee(self, shop, session):
        r = run(shop, session, "search_catalog", category="pizza")
        assert not r.ok

    def test_prix_max(self, shop, session):
        r = run(shop, session, "search_catalog", max_price_eur=3.0)
        assert r.ok
        assert all(p["price_cents"] <= 300 for p in r.data["results"])
        assert "1003" in ids(r)

    def test_texte_fruite(self, shop, session):
        r = run(shop, session, "search_catalog", text="fruité")
        assert {"1001", "1002", "1007"} <= set(ids(r))

    def test_exclusion_arachides_filtre_allergenes_et_traces(self, shop, session):
        r = run(shop, session, "search_catalog", exclude_allergens=["arachides"])
        assert "1005" not in ids(r)

    def test_exclusion_fruits_a_coque_filtre_aussi_les_traces(self, shop, session):
        r = run(shop, session, "search_catalog", exclude_allergens=["fruits à coque"])
        got = set(ids(r))
        assert "1004" not in got  # contient des fruits à coque
        assert "1003" not in got  # traces de fruits à coque
        assert "1005" not in got  # arachides : exclues par prudence avec "fruits à coque"

    def test_allergenes_inconnus_ecartes_quand_une_exclusion_est_demandee(self, shop, session):
        r = run(shop, session, "search_catalog", text="fruité", exclude_allergens=["arachides"])
        got = set(ids(r))
        assert "1007" not in got and "1006" not in got  # listes vides = information inconnue
        assert {"1001", "1002"} <= got
        assert any("non renseign" in n for n in r.data["notes"])

    def test_allergene_non_reconnu_est_refuse_plutot_qu_ignore(self, shop, session):
        r = run(shop, session, "search_catalog", exclude_allergens=["chocolat"])
        assert not r.ok  # ne jamais ignorer silencieusement un filtre de sécurité

    def test_sans_exclusion_allergene_inconnu_est_marque_non_disponible(self, shop, session):
        r = run(shop, session, "search_catalog", text="mango")
        mango = next(p for p in r.data["results"] if p["product_id"] == "1007")
        assert mango["allergens"] == "information non disponible"

    def test_produit_en_rupture_est_remonte_mais_marque(self, shop, session):
        r = run(shop, session, "search_catalog", text="gummibären")
        p = next(p for p in r.data["results"] if p["product_id"] == "1006")
        assert p["stock"] == 0 and p["pickup_available"] is False

    def test_sortie_compacte(self, shop, session):
        r = run(shop, session, "search_catalog", category="caramel")
        keys = set(r.data["results"][0])
        assert {"product_id", "name", "price_cents", "stock", "aisle"} <= keys
        assert "ingredients" not in keys


# --------------------------------------------------------------------------- get_product

class TestGetProduct:
    def test_fiche(self, shop, session):
        r = run(shop, session, "get_product", product_id="1003")
        assert r.ok and r.data["product"]["name"] == "Caramel Beurre Salé"

    def test_inexistant(self, shop, session):
        r = run(shop, session, "get_product", product_id="9999")
        assert not r.ok and r.code == "UNKNOWN_PRODUCT"


# --------------------------------------------------------------------------- check_availability

class TestCheckAvailability:
    def check(self, shop, session, pid, qty, d):
        r = run(shop, session, "check_availability", product_id=pid, quantity=qty, date=d)
        assert r.ok  # l'outil s'exécute ; c'est le verdict qui peut être négatif
        return r.data

    def test_ok(self, shop, session):
        assert self.check(shop, session, "1002", 2, FRIDAY)["ok"] is True  # lot jeudi, +1 jour

    def test_stock_insuffisant(self, shop, session):
        d = self.check(shop, session, "1002", 6, FRIDAY)
        assert d["ok"] is False and d["code"] == "INSUFFICIENT_STOCK"

    def test_pickup_indisponible(self, shop, session):
        d = self.check(shop, session, "1006", 1, FRIDAY)
        assert d["ok"] is False and d["code"] == "PICKUP_UNAVAILABLE"

    def test_date_passee(self, shop, session):
        d = self.check(shop, session, "1003", 1, "2026-12-08")
        assert d["code"] == "DATE_IN_PAST"

    def test_date_trop_lointaine(self, shop, session):
        d = self.check(shop, session, "1003", 1, "2026-12-24")  # J+15
        assert d["code"] == "DATE_TOO_FAR"

    def test_limite_14_jours_incluse(self, shop, session):
        assert self.check(shop, session, "1003", 1, "2026-12-23")["ok"] is True  # J+14

    @pytest.mark.parametrize("bad", ["demain", "2026-13-40", "11/12/2026", "", "2026-12-1x"])
    def test_date_invalide(self, shop, session, bad):
        assert self.check(shop, session, "1003", 1, bad)["code"] == "INVALID_DATE"

    def test_produit_inexistant(self, shop, session):
        assert self.check(shop, session, "9999", 1, FRIDAY)["code"] == "UNKNOWN_PRODUCT"

    @pytest.mark.parametrize("qty", [0, -1, -5])
    def test_quantite_nulle_ou_negative_refusee_par_le_garde_fou(self, shop, session, qty):
        r = run(shop, session, "check_availability", product_id="1003", quantity=qty, date=FRIDAY)
        assert not r.ok and r.code == "INVALID_ARGUMENTS"

    def test_jour_de_lot_et_lendemain(self, shop, session):
        assert self.check(shop, session, "1001", 1, SATURDAY)["ok"] is True
        assert self.check(shop, session, "1001", 1, "2026-12-13")["ok"] is True  # lendemain

    def test_hors_jour_de_lot_refuse_avec_dates_proposees(self, shop, session):
        d = self.check(shop, session, "1001", 1, FRIDAY)
        assert d["ok"] is False and d["code"] == "NOT_A_BATCH_DAY"
        assert SATURDAY in d["next_dates"]

    def test_lot_mensuel_troisieme_mardi(self, shop, session):
        assert self.check(shop, session, "1008", 1, "2026-12-15")["ok"] is True
        assert self.check(shop, session, "1008", 1, "2026-12-16")["ok"] is True  # lendemain
        assert self.check(shop, session, "1008", 1, "2026-12-22")["code"] == "NOT_A_BATCH_DAY"


class TestBatchDays:
    def test_ordinal_mensuel(self, shop):
        p = shop.catalog.get("1008")
        assert pickup.is_batch_day(p, date(2026, 12, 15))      # 3e mardi
        assert not pickup.is_batch_day(p, date(2026, 12, 8))   # 2e mardi
        assert not pickup.is_batch_day(p, date(2026, 12, 22))  # 4e mardi

    def test_pause_jamais_valide(self, shop):
        p = shop.catalog.get("1006")
        assert not any(pickup.is_batch_day(p, date(2026, 12, d)) for d in range(1, 31))


# --------------------------------------------------------------------------- add_to_cart

class TestCart:
    def test_ajout(self, shop, session):
        r = run(shop, session, "add_to_cart", product_id="1002", quantity=2)
        assert r.ok and r.data["cart"]["total_cents"] == 958
        assert session.cart == {"1002": 2}

    def test_cumul_respecte_le_stock(self, shop, session):
        run(shop, session, "add_to_cart", product_id="1002", quantity=3)
        r = run(shop, session, "add_to_cart", product_id="1002", quantity=3)  # 6 > stock 5
        assert not r.ok and r.code == "INSUFFICIENT_STOCK"
        assert session.cart == {"1002": 3}

    def test_remplacement(self, shop, session):
        run(shop, session, "add_to_cart", product_id="1002", quantity=3)
        r = run(shop, session, "add_to_cart", product_id="1002", quantity=1, replace=True)
        assert r.ok and session.cart == {"1002": 1}

    @pytest.mark.parametrize("qty", [0, -2])
    def test_quantite_invalide(self, shop, session, qty):
        r = run(shop, session, "add_to_cart", product_id="1002", quantity=qty)
        assert not r.ok and session.cart == {}

    def test_produit_inexistant(self, shop, session):
        r = run(shop, session, "add_to_cart", product_id="9999", quantity=1)
        assert not r.ok and r.code == "UNKNOWN_PRODUCT"

    def test_produit_non_retirable(self, shop, session):
        r = run(shop, session, "add_to_cart", product_id="1006", quantity=1)
        assert not r.ok and r.code in {"PICKUP_UNAVAILABLE", "INSUFFICIENT_STOCK"}

    def test_retrait_du_panier(self, shop, session):
        run(shop, session, "add_to_cart", product_id="1002", quantity=2)
        r = run(shop, session, "remove_from_cart", product_id="1002")
        assert r.ok and session.cart == {}

    def test_changer_le_panier_annule_la_proposition_en_attente(self, shop, session):
        run(shop, session, "add_to_cart", product_id="1002", quantity=1)
        run(shop, session, "propose_pickup", date=FRIDAY)
        assert session.pending is not None
        run(shop, session, "add_to_cart", product_id="1003", quantity=1)
        assert session.pending is None


# --------------------------------------------------------------------------- propose_pickup

class TestProposePickup:
    def test_panier_vide(self, shop, session):
        r = run(shop, session, "propose_pickup", date=FRIDAY)
        assert not r.ok and r.code == "EMPTY_CART"

    def test_proposition_valide(self, shop, session):
        run(shop, session, "add_to_cart", product_id="1002", quantity=2)
        r = run(shop, session, "propose_pickup", date=FRIDAY)
        assert r.ok
        assert session.pending and session.pending.date == FRIDAY
        assert r.data["proposal"]["total_cents"] == 958

    def test_date_incompatible_avec_un_produit_du_panier(self, shop, session):
        run(shop, session, "add_to_cart", product_id="1002", quantity=1)  # jeudi/vendredi
        run(shop, session, "add_to_cart", product_id="1001", quantity=1)  # samedi/dimanche
        r = run(shop, session, "propose_pickup", date=FRIDAY)
        assert not r.ok and r.code == "NOT_A_BATCH_DAY" and session.pending is None

    def test_date_passee(self, shop, session):
        run(shop, session, "add_to_cart", product_id="1003", quantity=1)
        r = run(shop, session, "propose_pickup", date="2026-12-01")
        assert not r.ok and r.code == "DATE_IN_PAST"


# --------------------------------------------------------------------------- confirm_booking

class TestConfirmBooking:
    def prepare(self, shop, session, qty=2):
        run(shop, session, "add_to_cart", product_id="1002", quantity=qty)
        run(shop, session, "propose_pickup", date=FRIDAY)
        return session.pending.id

    def test_ecrit_la_reservation_et_decremente_le_stock(self, shop, session, data_dir):
        pid = self.prepare(shop, session, qty=2)
        res = pickup.confirm_booking(shop, session, pid)
        assert res.ok and re.fullmatch(r"CS-[0-9A-F]{12}", res.order_id)
        b = read_bookings(data_dir)[-1]
        assert b["order_id"] == res.order_id and b["pickup_date"] == FRIDAY
        assert b["status"] == "confirmed"
        assert b["items"] == [{"product_id": "1002", "name": "Cordes Fruitées Bunte", "quantity": 2}]
        assert read_stock(data_dir, "1002") == 3
        assert session.cart == {} and session.pending is None

    def test_double_appel_ne_cree_pas_deux_reservations(self, shop, session, data_dir):
        pid = self.prepare(shop, session)
        first = pickup.confirm_booking(shop, session, pid)
        second = pickup.confirm_booking(shop, session, pid)
        assert second.ok and second.already_confirmed and second.order_id == first.order_id
        assert len(read_bookings(data_dir)) == 2  # 1 existante + 1 nouvelle
        assert read_stock(data_dir, "1002") == 3  # décrémenté une seule fois

    def test_revalide_le_stock_au_moment_de_l_ecriture(self, shop, session):
        pid = self.prepare(shop, session, qty=4)
        # entre-temps, un autre shopper réserve 3 unités : il n'en reste que 2
        other = Session(id="autre")
        run(shop, other, "add_to_cart", product_id="1002", quantity=3)
        run(shop, other, "propose_pickup", date=FRIDAY)
        assert pickup.confirm_booking(shop, other, other.pending.id).ok
        res = pickup.confirm_booking(shop, session, pid)
        assert not res.ok and res.code == "INSUFFICIENT_STOCK"

    def test_revalide_la_date(self, shop, session, clock):
        pid = self.prepare(shop, session)
        clock.set(date(2026, 12, 12))  # le lendemain du retrait : la date est passée
        res = pickup.confirm_booking(shop, session, pid)
        assert not res.ok and res.code == "DATE_IN_PAST"

    def test_proposition_inconnue(self, shop, session):
        self.prepare(shop, session)
        assert not pickup.confirm_booking(shop, session, "PR-INCONNU").ok

    def test_order_id_unique(self):
        ids_ = {pickup.new_order_id(set()) for _ in range(200)}
        assert len(ids_) == 200


# --------------------------------------------------------------------------- garde-fou ACTION

class TestActionGuard:
    def test_confirm_booking_n_est_jamais_expose_au_modele(self):
        assert "confirm_booking" not in registry.MODEL_TOOL_NAMES
        assert "confirm_booking" not in [t["name"] for t in registry.tool_definitions()]

    def test_le_modele_ne_peut_pas_declencher_confirm_booking(self, shop, session, data_dir):
        run(shop, session, "add_to_cart", product_id="1002", quantity=1)
        run(shop, session, "propose_pickup", date=FRIDAY)
        r = run(shop, session, "confirm_booking", proposal_id=session.pending.id)
        assert not r.ok and r.code == "TOOL_NOT_ALLOWED"
        assert len(read_bookings(data_dir)) == 1

    def test_outil_inconnu(self, shop, session):
        r = run(shop, session, "delete_everything")
        assert not r.ok and r.code == "TOOL_NOT_ALLOWED"

    def test_arguments_supplementaires_refuses(self, shop, session):
        r = run(shop, session, "get_product", product_id="1003", price_cents=1)
        assert not r.ok and r.code == "INVALID_ARGUMENTS"

    def test_types_incorrects(self, shop, session):
        r = run(shop, session, "add_to_cart", product_id="1003", quantity="beaucoup")
        assert not r.ok and r.code == "INVALID_ARGUMENTS"

    def test_arguments_manquants(self, shop, session):
        assert not run(shop, session, "propose_pickup").ok

    def test_definitions_deterministes_et_conformes(self):
        defs = registry.tool_definitions()
        assert defs == registry.tool_definitions()
        for d in defs:
            assert set(d) == {"name", "description", "input_schema"}
            assert d["input_schema"]["type"] == "object"


class TestEarliestValidDate:
    def test_premier_jour_ou_tout_le_panier_est_retirable(self, shop, session):
        run(shop, session, "add_to_cart", product_id="1001", quantity=1)  # lot samedi
        # mercredi 9 : le premier jour de retrait possible est le samedi 12
        assert pickup.earliest_valid_date(shop.catalog, dict(session.cart), date(2026, 12, 9)) == SATURDAY

    def test_panier_incompatible_aucune_date(self, shop, session):
        run(shop, session, "add_to_cart", product_id="1001", quantity=1)  # samedi / dimanche
        run(shop, session, "add_to_cart", product_id="1002", quantity=1)  # jeudi / vendredi
        assert pickup.earliest_valid_date(shop.catalog, dict(session.cart), date(2026, 12, 9)) is None

    def test_produit_quotidien_des_aujourd_hui(self, shop, session):
        run(shop, session, "add_to_cart", product_id="1003", quantity=1)
        assert pickup.earliest_valid_date(shop.catalog, dict(session.cart), date(2026, 12, 9)) == "2026-12-09"
