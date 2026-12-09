"""Mode 1 — WORKFLOW : le CODE enchaîne, le modèle extrait et rédige.

    routeur LLM -> branche (chat | search | pickup | offtopic) -> rédaction finale LLM

Le LLM ne cherche jamais, ne valide jamais, n'écrit jamais : il classe, il extrait des
paramètres (filtres, produit/quantité/date) et il rédige. Les outils sont appelés par le code,
dans un ordre fixe, via `ctx.run_tool` (donc par le garde-fou ACTION).
"""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, Field

from app.i18n import msg
from app.orchestrators.base import TurnContext, flatten_history
from app.tools import cart as cart_tools
from app.tools import pickup
from app.tools.catalog import norm

ROUTER_PROMPT = """\
TÂCHE : routeur d'intention. Classe le DERNIER message du shopper (en t'aidant de la conversation) :
- chat : salutation, remerciement, question sur la boutique, discussion générale ;
- search : le shopper cherche, compare ou questionne des produits, des prix, des allergènes ;
- pickup : le shopper veut ajouter, retirer ou modifier le panier, choisit un produit avec une
  quantité, ou parle de retrait, de date ou de réservation ;
- offtopic : sans rapport avec la boutique de bonbons.
En cas d'hésitation entre search et pickup : pickup si un produit précis est désigné avec une
quantité ou une date, sinon search. Réponds uniquement par l'intention."""

FILTERS_PROMPT = """\
TÂCHE : transformer la demande du shopper en filtres de recherche (tu ne cherches pas, tu ne
réponds pas). Remplis uniquement ce qui est explicitement demandé :
- text : mots-clés de saveur/type/nom (« fruité », « caramel salé »...) ;
- exclude_allergens : tout ce que le shopper veut éviter (« sans arachides » -> ["arachides"]) ;
- category : seulement si une catégorie claire est demandée (chocolate, candy, gummies, caramel,
  sour candy, gum) ;
- max_price_eur : si un budget est donné."""

PICKUP_PROMPT = """\
TÂCHE : extraire la demande de panier/retrait du dernier message (extraction seulement : tu ne
décides de rien, le code valide).
- items : produits à AJOUTER avec leur quantité. Si le shopper désigne un produit récemment montré
  (« le premier », « celui-là », son nom), renseigne product_id avec l'identifiant de la liste
  « Produits récemment montrés » ; sinon renseigne product_name tel que le shopper l'a dit.
  replace=true si le shopper CHANGE une quantité déjà au panier (« finalement 3 »).
- remove : produits à RETIRER du panier (changement d'avis), par id ou par nom.
- date : date de retrait au format AAAA-MM-JJ, en résolvant les dates relatives (« vendredi »,
  « demain ») à partir d'aujourd'hui (voir CONTEXTE) ; null si aucune date n'est donnée. Si le
  shopper accepte une date proposée plus tôt dans la conversation (« le 12 », « samedi plutôt »),
  reprends cette date.
- earliest_possible : true si le shopper demande « le prochain jour possible », « dès que
  possible », « le plus tôt » sans donner de date (le code calculera lui-même la date)."""

WRITER_PROMPT = """\
TÂCHE : rédiger la réponse finale au shopper (2 à 4 phrases, DANS LA LANGUE de son dernier message ;
français par défaut) en t'appuyant UNIQUEMENT sur
les FAITS ci-dessous, générés par le code : aucun prix, stock, allergène, date ou produit ne doit
venir d'ailleurs. Si un fait est un refus (erreur), explique-le simplement et propose une issue
(autre date, quantité réduite...). Si un récapitulatif de retrait est en attente, invite le shopper
à le vérifier et à cliquer sur le bouton de confirmation, avec son libellé exact du CONTEXTE (tu ne
réserves rien). Si des produits
sont trouvés, commente-en un ou deux (les cartes complètes s'affichent à côté). Si des produits ont
été écartés faute d'allergènes renseignés, dis-le. Si un produit indique « information non
disponible » pour ses allergènes, dis-le tel quel."""


class Route(BaseModel):
    intent: Literal["chat", "search", "pickup", "offtopic"]


class SearchFilters(BaseModel):
    category: str | None = None
    max_price_eur: float | None = None
    exclude_allergens: list[str] = Field(default_factory=list)
    text: str | None = None


class PickupItem(BaseModel):
    product_id: str | None = None
    product_name: str | None = None
    quantity: int = 1
    replace: bool = False


class PickupRequest(BaseModel):
    items: list[PickupItem] = Field(default_factory=list)
    remove: list[str] = Field(default_factory=list)
    date: str | None = None
    earliest_possible: bool = False


class WorkflowOrchestrator:
    name = "workflow"

    # ------------------------------------------------------------------ point d'entrée

    def run(self, ctx: TurnContext) -> str:
        history = flatten_history(ctx.session.messages)

        # 1. Routeur LLM (sortie structurée). Parsing impossible -> offtopic.
        routed = ctx.parse("router", Route, system=ctx.system_blocks(ROUTER_PROMPT), messages=history)
        intent = routed.parsed.intent if isinstance(routed.parsed, Route) else "offtopic"

        # 8. Hors périmètre : refus poli écrit en dur, aucun autre appel.
        if intent == "offtopic":
            ctx.facts = {"branche": "offtopic"}
            return msg("REFUSAL_OFF_TOPIC", ctx.lang)

        if intent == "search":
            ctx.facts = self._search(ctx, history)
        elif intent == "pickup":
            ctx.facts = self._pickup(ctx, history)
        else:  # chat
            ctx.facts = {"branche": "chat"}

        # 9. Rédaction finale : historique complet + résultats réels uniquement.
        return self._write(ctx, history)

    def rewrite(self, ctx: TurnContext, draft: str, problems: str) -> str:
        note = (f"Ta réponse précédente a été refusée par le contrôle qualité :\n{problems}\n"
                f"Brouillon refusé : « {draft} »\nRéécris-la en corrigeant ces points.")
        return self._write(ctx, flatten_history(ctx.session.messages), note)

    # ------------------------------------------------------------------ branche search

    def _search(self, ctx: TurnContext, history: list[dict]) -> dict:
        # 3. LLM -> filtres JSON validés par Pydantic.
        parsed = ctx.parse("search_filters", SearchFilters,
                           system=ctx.system_blocks(FILTERS_PROMPT), messages=history)
        if not isinstance(parsed.parsed, SearchFilters):
            return {"branche": "search", "erreur": "Je n'ai pas réussi à comprendre la recherche."}
        filters = parsed.parsed.model_dump(exclude_none=True)
        if not filters.get("exclude_allergens"):
            filters.pop("exclude_allergens", None)

        # 4. Le CODE cherche (jamais le LLM).
        result = ctx.run_tool("search_catalog", filters)
        if not result.ok:
            return {"branche": "search", "filtres": filters, "erreur": result.error}
        return {"branche": "search", "filtres": filters, "resultats": result.data["results"],
                "notes": result.data["notes"]}

    # ------------------------------------------------------------------ branche pickup

    def _pickup(self, ctx: TurnContext, history: list[dict]) -> dict:
        # 5. LLM -> extraction (produit, quantité, date). Aucune décision.
        recent = "; ".join(f"{pid} = {name}" for pid, name in ctx.session.recent_products.items())
        addendum = f"{PICKUP_PROMPT}\n\nProduits récemment montrés : {recent or 'aucun'}"
        parsed = ctx.parse("pickup_extraction", PickupRequest,
                           system=ctx.system_blocks(addendum), messages=history)
        if not isinstance(parsed.parsed, PickupRequest):
            return {"branche": "pickup",
                    "erreur": "Je n'ai pas bien compris le produit, la quantité ou la date."}
        req = parsed.parsed

        actions: list[dict] = []

        def record(tool: str, args: dict, result) -> None:
            actions.append({"outil": tool, "args": args, "ok": result.ok,
                            "resultat": result.summary() if result.ok else
                            {"erreur": result.error, **result.data}})

        # Changement d'avis : retraits d'abord.
        for ref in req.remove:
            product_id = self._resolve_in_cart(ctx, ref)
            if product_id is None:
                actions.append({"outil": "remove_from_cart", "args": {"ref": ref}, "ok": False,
                                "resultat": {"erreur": f"« {ref} » n'est pas dans le panier."}})
                continue
            args = {"product_id": product_id}
            record("remove_from_cart", args, ctx.run_tool("remove_from_cart", args))

        # 6. Le CODE valide puis agit : ajout au panier via le garde-fou ACTION.
        for item in req.items:
            product_id, problem = self._resolve_product(ctx, item)
            if product_id is None:
                actions.append({"outil": "add_to_cart", "args": item.model_dump(exclude_none=True),
                                "ok": False, "resultat": {"erreur": problem}})
                continue
            args = {"product_id": product_id, "quantity": item.quantity, "replace": item.replace}
            record("add_to_cart", args, ctx.run_tool("add_to_cart", args))

        # « Le prochain jour possible » : la date est calculée par le CODE, pas devinée.
        date = req.date
        if not date and req.earliest_possible and ctx.session.cart:
            date = pickup.earliest_valid_date(ctx.shop.catalog, dict(ctx.session.cart),
                                              ctx.shop.clock.today())
            actions.append({"outil": "earliest_valid_date", "ok": date is not None,
                            "resultat": {"date": date} if date else
                            {"erreur": "Aucun jour de retrait ne convient à tout le panier dans "
                                       "les 14 prochains jours."}})

        # Proposition de retrait (récapitulatif seulement) si une date est connue.
        if date and ctx.session.cart:
            args = {"date": date}
            record("propose_pickup", args, ctx.run_tool("propose_pickup", args))

        # 7. L'écriture (confirm_booking) n'a JAMAIS lieu ici : elle attend le clic du shopper.
        view = cart_tools.cart_view(ctx.shop, ctx.session)
        pending = ctx.session.pending
        return {
            "branche": "pickup",
            "actions": actions,
            "panier": view,
            "recapitulatif_en_attente": pickup.proposal_view(pending) if pending else None,
            "date_manquante": bool(ctx.session.cart) and not date and pending is None,
        }

    def _resolve_product(self, ctx: TurnContext, item: PickupItem) -> tuple[str | None, str | None]:
        catalog = ctx.shop.catalog
        if item.product_id and catalog.get(item.product_id):
            return item.product_id, None
        name = item.product_name or item.product_id
        if not name:
            return None, "Quel produit souhaitez-vous ? Je n'ai pas pu l'identifier."
        candidates = catalog.find_by_name(name)
        if not candidates:
            return None, f"Aucun produit du catalogue ne correspond à « {name} »."
        exact = [p for p in candidates if norm(p.display_name) == norm(name)]
        if len(exact) == 1:
            return exact[0].product_id, None
        if len(candidates) == 1:
            return candidates[0].product_id, None
        recent = [p for p in candidates if p.product_id in ctx.session.recent_products]
        if len(recent) == 1:
            return recent[0].product_id, None
        names = ", ".join(p.display_name for p in candidates[:4])
        return None, f"Plusieurs produits correspondent à « {name} » : {names}. Lequel ?"

    def _resolve_in_cart(self, ctx: TurnContext, ref: str) -> str | None:
        if ref in ctx.session.cart:
            return ref
        q = norm(ref)
        for product_id in ctx.session.cart:
            p = ctx.shop.catalog.get(product_id)
            if p and q and (q in norm(p.display_name) or norm(p.display_name) in q):
                return product_id
        return None

    # ------------------------------------------------------------------ rédaction

    def _write(self, ctx: TurnContext, history: list[dict], note: str | None = None) -> str:
        facts = json.dumps(ctx.facts, ensure_ascii=False)
        addendum = f"{WRITER_PROMPT}\n\nFAITS DU TOUR (code) :\n{facts}"
        if note:
            addendum += f"\n\n{note}"
        res = ctx.complete("final_writer", system=ctx.system_blocks(addendum), messages=history,
                           effort="low", max_tokens=1024)
        if res.refused or not res.text:
            return msg("LLM_REFUSED" if res.refused else "FALLBACK_REPLY", ctx.lang)
        return res.text
