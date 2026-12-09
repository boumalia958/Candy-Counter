"""Parcours partagés, rejoués sur les DEUX modes avec un client LLM simulé (aucun réseau).

Chaque parcours décrit, pour un même message du shopper, ce que le « modèle » fait dans chaque
mode (workflow : routeur + extraction + rédaction ; agentic : appels d'outils + réponse) et UNE
vérification commune sur l'état final : cartes, panier, récapitulatif. C'est la preuve que
basculer de mode ne change ni les règles métier ni l'expérience shopper.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import pytest

from app.chat import ChatService
from app.orchestrators.workflow import PickupItem, PickupRequest, Route, SearchFilters
from app.session import SessionStore
from tests.conftest import read_bookings, read_stock
from tests.fake_llm import ScriptedLLM, call, say

MODES = ["workflow", "agentic"]
FRIDAY = "2026-12-11"


@dataclass
class Step:
    user: str
    check: Callable
    wf_parse: list = field(default_factory=list)
    wf_complete: list = field(default_factory=list)
    ag_complete: list = field(default_factory=list)


@pytest.fixture
def make_service(shop, tmp_path):
    def make(llm):
        return ChatService(shop, SessionStore(), llm, tmp_path / "traces")
    return make


def play(make_service, mode, steps):
    if mode == "workflow":
        llm = ScriptedLLM(parse=[p for s in steps for p in s.wf_parse],
                          complete=[c for s in steps for c in s.wf_complete])
    else:
        llm = ScriptedLLM(complete=[c for s in steps for c in s.ag_complete])
    service = make_service(llm)
    for step in steps:
        result = service.chat("journey", mode, step.user)
        step.check(result, service.sessions.get("journey"))
    llm.assert_exhausted()
    return service, llm


def ids(result):
    return [c["product_id"] for c in result.cards]


# --------------------------------------------------------------------------- les parcours

def check_simple_search(res, s):
    assert not res.refused and ids(res) == ["1003"]
    assert "Caramel Beurre Salé" in res.reply


SIMPLE_SEARCH = Step(
    "Vous avez des caramels ?", check_simple_search,
    wf_parse=[Route(intent="search"), SearchFilters(category="caramel")],
    wf_complete=[say("J'ai le Caramel Beurre Salé à 2,09 €, il en reste 11 !")],
    ag_complete=[call("search_catalog", {"category": "caramel"}),
                 say("J'ai le Caramel Beurre Salé à 2,09 €, il en reste 11 !")],
)


def check_allergen_search(res, s):
    assert set(ids(res)) == {"1001", "1002", "1009"}
    # jamais : contient/trace d'arachides (1005), ni allergènes inconnus (1006, 1007)
    assert not {"1005", "1006", "1007"} & set(ids(res))


ALLERGEN_SEARCH = Step(
    "Un truc fruité sans arachides", check_allergen_search,
    wf_parse=[Route(intent="search"),
              SearchFilters(text="fruité", exclude_allergens=["arachides"])],
    wf_complete=[say("Voici des douceurs fruitées garanties sans arachides, comme la "
                     "Fruchtgummi Erdbeere à 4,69 €.")],
    ag_complete=[call("search_catalog", {"text": "fruité", "exclude_allergens": ["arachides"]}),
                 say("Voici des douceurs fruitées garanties sans arachides, comme la "
                     "Fruchtgummi Erdbeere à 4,69 €.")],
)


def check_out_of_stock(res, s):
    assert s.cart == {} and s.pending is None
    assert "pas disponible" in res.reply


OUT_OF_STOCK = Step(
    "Je veux 1 Gummibären Mystère", check_out_of_stock,
    wf_parse=[Route(intent="pickup"),
              PickupRequest(items=[PickupItem(product_name="Gummibären Mystère", quantity=1)])],
    wf_complete=[say("Désolé, Gummibären Mystère n'est pas disponible au retrait pour le moment.")],
    ag_complete=[call("add_to_cart", {"product_id": "1006", "quantity": 1}),
                 say("Désolé, Gummibären Mystère n'est pas disponible au retrait pour le moment.")],
)


def check_invalid_date(res, s):
    assert s.cart == {"1002": 2}  # produit ajouté : seul le récapitulatif est refusé
    assert s.pending is None and res.pending is None


INVALID_DATE = Step(
    "2 Cordes Fruitées Bunte pour le 24 décembre", check_invalid_date,
    wf_parse=[Route(intent="pickup"),
              PickupRequest(items=[PickupItem(product_name="Cordes Fruitées Bunte", quantity=2)],
                            date="2026-12-24")],
    wf_complete=[say("Ce retrait est impossible : on ne peut pas programmer au-delà de 14 jours. "
                     "Vos 2 Cordes Fruitées Bunte restent au panier, quel autre jour vous convient ?")],
    ag_complete=[call("add_to_cart", {"product_id": "1002", "quantity": 2}),
                 call("propose_pickup", {"date": "2026-12-24"}),
                 say("Ce retrait est impossible : on ne peut pas programmer au-delà de 14 jours. "
                     "Vos 2 Cordes Fruitées Bunte restent au panier, quel autre jour vous convient ?")],
)


def check_offtopic(res, s):
    assert not res.refused and res.cards == [] and s.cart == {}
    assert "bonbons" in res.reply


OFF_TOPIC = Step(
    "Quelle est la capitale de l'Australie ?", check_offtopic,
    wf_parse=[Route(intent="offtopic")],  # polie, écrite en dur : aucun appel de rédaction
    ag_complete=[say("Là, je sèche : je suis spécialiste des bonbons, pas de géographie ! "
                     "Un petit caramel peut-être ?")],
)


def check_pending_two_cordes(res, s):
    assert s.cart == {"1002": 2}
    assert s.pending and s.pending.date == FRIDAY and s.pending.total_cents == 958


def check_changed_mind(res, s):
    assert s.cart == {"1003": 1}  # les Cordes ont été retirées
    assert s.pending and s.pending.date == FRIDAY
    assert [i["product_id"] for i in s.pending.items] == ["1003"]
    assert s.pending.total_cents == 209


CHANGE_OF_MIND = [
    Step(
        "Je prends 2 Cordes Fruitées Bunte pour vendredi", check_pending_two_cordes,
        wf_parse=[Route(intent="pickup"),
                  PickupRequest(items=[PickupItem(product_name="Cordes Fruitées Bunte",
                                                  quantity=2)], date=FRIDAY)],
        wf_complete=[say("2 Cordes Fruitées Bunte pour vendredi, soit 9,58 €. Cliquez sur "
                         "« Confirmer la réservation » pour valider.")],
        ag_complete=[call("add_to_cart", {"product_id": "1002", "quantity": 2}),
                     call("propose_pickup", {"date": FRIDAY}),
                     say("2 Cordes Fruitées Bunte pour vendredi, soit 9,58 €. Cliquez sur "
                         "« Confirmer la réservation » pour valider.")],
    ),
    Step(
        "Finalement, retire les cordes et mets 1 Caramel Beurre Salé, toujours pour vendredi",
        check_changed_mind,
        wf_parse=[Route(intent="pickup"),
                  PickupRequest(remove=["Cordes Fruitées Bunte"],
                                items=[PickupItem(product_name="Caramel Beurre Salé", quantity=1)],
                                date=FRIDAY)],
        wf_complete=[say("C'est noté : 1 Caramel Beurre Salé pour vendredi, soit 2,09 €. Cliquez "
                         "sur « Confirmer la réservation » pour valider.")],
        ag_complete=[
            # appels d'outils parallèles dans une même réponse
            call("remove_from_cart", {"product_id": "1002"},
                 ("add_to_cart", {"product_id": "1003", "quantity": 1})),
            call("propose_pickup", {"date": FRIDAY}),
            say("C'est noté : 1 Caramel Beurre Salé pour vendredi, soit 2,09 €. Cliquez "
                "sur « Confirmer la réservation » pour valider."),
        ],
    ),
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("step", [SIMPLE_SEARCH, ALLERGEN_SEARCH, OUT_OF_STOCK, INVALID_DATE,
                                  OFF_TOPIC],
                         ids=["recherche", "allergene", "rupture", "date-invalide", "hors-sujet"])
def test_parcours_simple(make_service, mode, step):
    play(make_service, mode, [step])


@pytest.mark.parametrize("mode", MODES)
def test_changement_d_avis_en_cours_de_conversation(make_service, mode):
    play(make_service, mode, CHANGE_OF_MIND)


# --------------------------------------------------------------------------- parcours cible

@pytest.mark.parametrize("mode", MODES)
def test_fruite_sans_arachides_retrait_vendredi_aboutit_a_une_reservation_reelle(
        make_service, mode, data_dir):
    """Le parcours de l'acceptation : recherche -> choix -> retrait vendredi -> CLIC -> order_id."""
    steps = [
        ALLERGEN_SEARCH,
        Step("Je prends 2 Cordes Fruitées Bunte pour vendredi", check_pending_two_cordes,
             wf_parse=CHANGE_OF_MIND[0].wf_parse, wf_complete=CHANGE_OF_MIND[0].wf_complete,
             ag_complete=CHANGE_OF_MIND[0].ag_complete),
    ]
    service, llm = play(make_service, mode, steps)
    session = service.sessions.get("journey")
    proposal_id = session.pending.id
    calls_before = len(llm.complete_calls) + len(llm.parse_calls)
    assert len(read_bookings(data_dir)) == 1  # rien n'est réservé avant le clic

    # le clic du shopper : aucun appel LLM
    done = service.confirm("journey", proposal_id)
    assert done.ok and done.order_id.startswith("CS-") and len(done.order_id) == 15
    assert len(llm.complete_calls) + len(llm.parse_calls) == calls_before

    booking = read_bookings(data_dir)[-1]
    assert booking["order_id"] == done.order_id
    assert booking["pickup_date"] == FRIDAY
    assert booking["items"][0]["product_id"] == "1002" and booking["items"][0]["quantity"] == 2
    assert read_stock(data_dir, "1002") == 3
    assert session.cart == {} and session.pending is None

    # double clic : même order_id, aucune seconde écriture, stock décrémenté une seule fois
    again = service.confirm("journey", proposal_id)
    assert again.ok and again.already_confirmed and again.order_id == done.order_id
    assert len(read_bookings(data_dir)) == 2
    assert read_stock(data_dir, "1002") == 3

    # proposition périmée ou inventée : refusée
    assert not service.confirm("journey", "PR-INVENTEE").ok
    assert len(read_bookings(data_dir)) == 2
