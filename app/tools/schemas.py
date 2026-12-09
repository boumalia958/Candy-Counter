"""Schémas d'arguments des outils. Source unique : validation (garde-fou) ET définitions
envoyées au modèle (tool use natif) sont générées depuis les mêmes classes."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")  # aucun argument non déclaré

    @field_validator("product_id", "proposal_id", check_fields=False, mode="before")
    @classmethod
    def _ids_as_str(cls, v):
        return str(v) if isinstance(v, int) and not isinstance(v, bool) else v


class SearchCatalogArgs(Args):
    category: str | None = Field(
        None, description="Catégorie : chocolate, candy, gummies, caramel, sour candy, gum "
                          "(les équivalents français sont acceptés)."
    )
    max_price_eur: float | None = Field(None, gt=0, description="Prix maximum en euros.")
    exclude_allergens: list[str] = Field(
        default_factory=list,
        description="Allergènes à exclure (ex. arachides, fruits à coque, gluten, lait, œufs, soja).",
    )
    text: str | None = Field(
        None, description="Mots-clés libres : saveur, type, nom (ex. « fruité », « caramel salé »)."
    )


class GetProductArgs(Args):
    product_id: str = Field(description="Identifiant produit issu d'un résultat de recherche.")


class CheckAvailabilityArgs(Args):
    product_id: str
    quantity: int = Field(ge=1, le=99, description="Quantité souhaitée (>= 1).")
    date: str = Field(description="Date de retrait au format AAAA-MM-JJ.")


class AddToCartArgs(Args):
    product_id: str
    quantity: int = Field(ge=1, le=99, description="Quantité à ajouter (>= 1).")
    replace: bool = Field(
        False, description="Si vrai, remplace la quantité déjà au panier au lieu de l'ajouter "
                           "(changement d'avis sur une quantité)."
    )


class RemoveFromCartArgs(Args):
    product_id: str


class ProposePickupArgs(Args):
    date: str = Field(description="Date de retrait au format AAAA-MM-JJ.")


class ConfirmBookingArgs(Args):
    """Interne : jamais proposé au modèle."""

    proposal_id: str


# Outils que le modèle peut demander (liste blanche). `confirm_booking` n'y figure pas.
MODEL_TOOL_NAMES: tuple[str, ...] = (
    "search_catalog",
    "get_product",
    "check_availability",
    "add_to_cart",
    "remove_from_cart",
    "propose_pickup",
)

ARGS: dict[str, type[Args]] = {
    "search_catalog": SearchCatalogArgs,
    "get_product": GetProductArgs,
    "check_availability": CheckAvailabilityArgs,
    "add_to_cart": AddToCartArgs,
    "remove_from_cart": RemoveFromCartArgs,
    "propose_pickup": ProposePickupArgs,
}

DESCRIPTIONS: dict[str, str] = {
    "search_catalog": (
        "Cherche des produits RÉELS au catalogue de la boutique (lecture seule). "
        "Le filtrage par allergène est fait par le code : utilise exclude_allergens plutôt que "
        "de juger toi-même. Les produits dont les allergènes ne sont pas renseignés sont écartés "
        "dès qu'une exclusion est demandée."
    ),
    "get_product": "Renvoie la fiche d'un produit du catalogue à partir de son product_id (lecture seule).",
    "check_availability": (
        "Vérifie si une quantité d'un produit peut être retirée à une date donnée. "
        "Renvoie ok ou la raison précise du refus, avec des dates alternatives (lecture seule)."
    ),
    "add_to_cart": (
        "Ajoute un produit au panier du shopper. Le code refuse si le stock ou le retrait ne le "
        "permet pas : lis le message d'erreur et corrige."
    ),
    "remove_from_cart": "Retire un produit du panier du shopper.",
    "propose_pickup": (
        "Prépare un récapitulatif de retrait pour le panier actuel à la date donnée. "
        "Ne réserve RIEN : le shopper doit lui-même cliquer sur « Confirmer la réservation »."
    ),
}


def _strip_titles(node):
    if isinstance(node, dict):
        return {k: _strip_titles(v) for k, v in node.items() if k != "title"}
    if isinstance(node, list):
        return [_strip_titles(v) for v in node]
    return node


def tool_definitions() -> list[dict]:
    """Définitions tool use natives, dans un ordre fixe (préfixe stable pour le prompt caching)."""
    return [
        {
            "name": name,
            "description": DESCRIPTIONS[name],
            "input_schema": _strip_titles(ARGS[name].model_json_schema()),
        }
        for name in MODEL_TOOL_NAMES
    ]
