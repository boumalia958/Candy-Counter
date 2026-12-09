"""Catalogue en mémoire : chargement, persistance du stock, recherche, formatage compact.

Le catalogue est volontairement minuscule (28 produits) : pas de base de données. Toutes les
valeurs affichées au shopper (prix, stock, allée, allergènes) viennent d'ici, jamais du LLM.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

UNKNOWN_ALLERGENS = "information non disponible"


def norm(text: str | None) -> str:
    """Minuscules, sans accents ni ponctuation : sert à toutes les comparaisons de texte."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def format_eur(cents: int) -> str:
    return f"{cents // 100},{cents % 100:02d} €"


# --------------------------------------------------------------------------- modèle produit


class Availability(BaseModel):
    model_config = ConfigDict(extra="ignore")

    cadence: str = "paused"  # daily | weekly | monthly | paused
    made_on: list[str] = Field(default_factory=list)
    monthly_rule: dict | None = None
    batch_label: str | None = None
    pickup_window_days: int = 1


class Product(BaseModel):
    model_config = ConfigDict(extra="ignore")

    product_id: str
    display_name: str
    brand: str | None = None
    category: str = ""
    price_cents: int
    stock_quantity: int = 0
    aisle: str | None = None
    pickup_available: bool = False
    allergens: list[str] = Field(default_factory=list)
    traces: list[str] = Field(default_factory=list)
    ingredients: str | None = None
    data_quality: dict = Field(default_factory=dict)
    sustainability: dict = Field(default_factory=dict)
    availability: Availability | None = None

    @property
    def tag_set(self) -> set[str]:
        return set(self.allergens) | set(self.traces)

    @property
    def allergens_known(self) -> bool:
        """Vrai seulement si l'information allergènes est exploitable.

        Le drapeau `allergen_data_available` du catalogue ne suffit pas : trois produits ont
        des listes `allergens` ET `traces` vides, ce qui n'est pas « sans allergène » mais
        « inconnu » (cf. note de sélection du catalogue). On ne l'affirme jamais.
        """
        flag = self.data_quality.get("allergen_data_available", True)
        return bool(flag) and bool(self.allergens or self.traces)

    @property
    def available(self) -> bool:
        return self.stock_quantity > 0 and self.pickup_available


ALLERGEN_LABELS = {
    "en:milk": "lait",
    "en:nuts": "fruits à coque",
    "en:peanuts": "arachides",
    "en:gluten": "gluten",
    "en:eggs": "œufs",
    "en:soybeans": "soja",
    "en:sesame-seeds": "sésame",
    "en:gelatin": "gélatine",
    "en:sulphur-dioxide-and-sulphites": "sulfites",
    "en:apple": "pomme",
    "de:cranberries": "cranberries",
    "de:pekannusskerne": "noix de pécan",
}


def allergen_label(tag: str) -> str:
    return ALLERGEN_LABELS.get(tag, tag.split(":", 1)[-1].replace("-", " "))


def compact(p: Product) -> dict:
    """Représentation compacte : ce qui est montré au modèle, stocké dans l'historique, affiché."""
    out: dict = {
        "product_id": p.product_id,
        "name": p.display_name,
        "brand": p.brand,
        "category": p.category,
        "price_cents": p.price_cents,
        "price": format_eur(p.price_cents),
        "stock": p.stock_quantity,
        "aisle": p.aisle,
        "pickup_available": p.pickup_available,
    }
    if p.allergens_known:
        out["allergens"] = [allergen_label(t) for t in p.allergens]
        out["traces"] = [allergen_label(t) for t in p.traces]
    else:
        out["allergens"] = UNKNOWN_ALLERGENS
    return out


def fiche(p: Product) -> dict:
    """Fiche détaillée (get_product) : compact + quelques champs utiles, sans le JSON brut."""
    out = compact(p)
    out["nutriscore"] = (p.sustainability or {}).get("nutriscore_grade")
    if p.ingredients:
        out["ingredients"] = p.ingredients[:300]
    if p.availability:
        out["batch"] = p.availability.batch_label
    return out


# --------------------------------------------------------------------------- allergènes & catégories

_NUTS = ("en:nuts", "en:peanuts")  # par prudence, « fruits à coque » exclut aussi les arachides
ALLERGEN_ALIASES: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(
        ["arachide", "arachides", "cacahuete", "cacahuetes", "peanut", "peanuts"], ("en:peanuts",)
    ),
    **dict.fromkeys(
        ["fruits a coque", "fruit a coque", "noix", "noisette", "noisettes", "amande", "amandes",
         "nuts", "nut", "tree nuts", "pistache", "pistaches", "noix de cajou"], _NUTS
    ),
    **dict.fromkeys(["gluten", "ble"], ("en:gluten",)),
    **dict.fromkeys(["lait", "lactose", "milk", "produits laitiers"], ("en:milk",)),
    **dict.fromkeys(["oeuf", "oeufs", "egg", "eggs"], ("en:eggs",)),
    **dict.fromkeys(["soja", "soy", "soya"], ("en:soybeans",)),
    **dict.fromkeys(["sesame"], ("en:sesame-seeds",)),
    **dict.fromkeys(["gelatine", "gelatin"], ("en:gelatin",)),
    **dict.fromkeys(["sulfite", "sulfites", "sulphites", "dioxyde de soufre"],
                    ("en:sulphur-dioxide-and-sulphites",)),
}


def resolve_allergens(terms: list[str]) -> tuple[list[str], list[str]]:
    """(tags à exclure, termes non reconnus). Un terme inconnu n'est JAMAIS ignoré en silence."""
    tags: list[str] = []
    unknown: list[str] = []
    for term in terms:
        key = norm(term)
        if re.fullmatch(r"[a-z]{2}:[a-z0-9-]+", term.strip().lower()):
            tags.append(term.strip().lower())
        elif key in ALLERGEN_ALIASES:
            tags.extend(ALLERGEN_ALIASES[key])
        else:
            unknown.append(term)
    return list(dict.fromkeys(tags)), unknown


CATEGORY_ALIASES = {
    **dict.fromkeys(["chocolat", "chocolate", "chocolats"], "chocolate"),
    **dict.fromkeys(["bonbon", "bonbons", "candy", "candies", "confiserie"], "candy"),
    **dict.fromkeys(["gommes", "gommes", "gummies", "gummy", "gelifies", "gelifie"], "gummies"),
    **dict.fromkeys(["caramel", "caramels"], "caramel"),
    **dict.fromkeys(["acide", "acides", "sour", "sour candy", "bonbons acides"], "sour candy"),
    **dict.fromkeys(["chewing gum", "chewing-gum", "gum", "chewing gums"], "gum"),
}
VALID_CATEGORIES = sorted(set(CATEGORY_ALIASES.values()))


def resolve_category(value: str) -> str | None:
    return CATEGORY_ALIASES.get(norm(value))


# --------------------------------------------------------------------------- recherche texte

STOPWORDS = set(
    "un une des de du le la les et ou a au aux avec sans pour truc chose quelque quelques "
    "bonbon bonbons sachet sachets something some the and of with without me moi je veux "
    "voudrais cherche produit produits svp stp plutot dans en".split()
)
FRUITY_WORDS = {"fruite", "fruitee", "fruites", "fruitees", "fruity", "fruit", "fruits"}
FRUITY_CATEGORIES = {"gummies", "sour candy"}
# Fruits précis seulement : le mot générique « fruit » apparaît partout (« sirop de fruits »,
# « fruits à coque ») et ferait remonter des caramels ou des chocolats.
FRUIT_INGREDIENTS = (
    "fraise erdbeere strawberry mangue mango citron lemon zitrone "
    "orange pomme apple apfel cerise cherry framboise raspberry himbeere myrtille cranberry "
    "ananas pineapple peche peach cassis banane banana"
).split()
SYNONYMS = {
    "chocolat": {"chocolate", "chocolat", "schoko", "chocolada", "cacao"},
    "chocolate": {"chocolate", "chocolat", "schoko", "chocolada", "cacao"},
    "acide": {"sour", "acid", "acide", "citrus", "citron"},
    "acides": {"sour", "acid", "acide", "citrus", "citron"},
    "gomme": {"gummies", "gummy", "gummi", "gum", "gums"},
    "gommes": {"gummies", "gummy", "gummi", "gum", "gums"},
    "sale": {"sale", "salted", "salt", "sel", "salzig"},
    "creme": {"creme", "cream", "milk", "lait"},
}


def query_tokens(text: str | None) -> list[str]:
    return [t for t in norm(text).split() if len(t) >= 2 and t not in STOPWORDS]


def _word_match(alt: str, words: list[str]) -> bool:
    if alt in words:
        return True
    if len(alt) < 4:
        return False
    return any(len(w) >= 4 and (w.startswith(alt) or alt.startswith(w)) for w in words)


def score_product(p: Product, tokens: list[str]) -> int:
    """Nombre de mots de la requête retrouvés dans le produit (nom, marque, catégorie, ingrédients)."""
    hay = norm(" ".join([p.display_name, p.brand or "", p.category, p.ingredients or ""]))
    words = hay.split()
    score = 0
    for token in tokens:
        if token in FRUITY_WORDS:
            if p.category in FRUITY_CATEGORIES:
                score += 2  # catégorie fruitée : meilleur signal qu'un simple ingrédient
            elif any(_word_match(f, words) for f in FRUIT_INGREDIENTS):
                score += 1
            continue
        alts = SYNONYMS.get(token, set()) | {token}
        if any(_word_match(a, words) for a in alts):
            score += 1
    return score


# --------------------------------------------------------------------------- catalogue


@dataclass
class SearchOutcome:
    products: list[Product]
    excluded_unknown_allergens: int = 0
    notes: list[str] = field(default_factory=list)


class Catalog:
    def __init__(self, raw: dict, path: Path | None = None) -> None:
        self._raw = raw
        self._path = path
        self._products: dict[str, Product] = {}
        for item in raw["products"]:
            p = Product.model_validate({**item, "product_id": str(item["product_id"])})
            self._products[p.product_id] = p

    @classmethod
    def load(cls, path: Path) -> Catalog:
        return cls(json.loads(path.read_text(encoding="utf-8")), path)

    def all(self) -> list[Product]:
        return list(self._products.values())

    def get(self, product_id: str) -> Product | None:
        return self._products.get(str(product_id))

    def adjust_stock(self, product_id: str, delta: int) -> None:
        """Modifie le stock en mémoire ; `save()` persiste. Appelé uniquement par la réservation."""
        p = self._products[product_id]
        p.stock_quantity += delta
        for item in self._raw["products"]:
            if str(item["product_id"]) == product_id:
                item["stock_quantity"] = p.stock_quantity

    def save(self) -> None:
        if not self._path:
            return
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._raw, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self._path)

    # -- recherche ---------------------------------------------------------------------------

    def search(
        self,
        *,
        category: str | None = None,
        max_price_cents: int | None = None,
        exclude_tags: list[str] | None = None,
        text: str | None = None,
        limit: int = 6,
    ) -> SearchOutcome:
        tokens = query_tokens(text)
        scored: list[tuple[Product, int]] = []
        for p in self._products.values():
            if category and p.category != category:
                continue
            if max_price_cents is not None and p.price_cents > max_price_cents:
                continue
            s = score_product(p, tokens) if tokens else 1
            if s > 0:
                scored.append((p, s))

        notes: list[str] = []
        excluded_unknown = 0
        if exclude_tags:
            kept = []
            for p, s in scored:
                if not p.allergens_known:
                    excluded_unknown += 1  # on ne peut pas affirmer l'absence de l'allergène
                elif not (set(exclude_tags) & p.tag_set):
                    kept.append((p, s))
            scored = kept
            if excluded_unknown:
                notes.append(
                    f"{excluded_unknown} produit(s) écarté(s) car leurs allergènes sont non "
                    "renseignés : impossible d'affirmer qu'ils sont sans l'allergène demandé."
                )

        scored.sort(key=lambda ps: (not ps[0].available, -ps[1], ps[0].price_cents))
        return SearchOutcome([p for p, _ in scored[:limit]], excluded_unknown, notes)

    def find_by_name(self, query: str) -> list[Product]:
        """Produits dont le nom correspond à `query`, meilleur d'abord (identifiant exact en tête)."""
        q = norm(query)
        if not q:
            return []
        if q.replace(" ", "") in self._products:
            return [self._products[q.replace(" ", "")]]
        qwords = set(q.split())
        ranked: list[tuple[float, Product]] = []
        for p in self._products.values():
            name = norm(p.display_name)
            nwords = set(name.split())
            if q == name or q in name:
                ranked.append((2.0 + len(q) / max(len(name), 1), p))
            elif qwords and qwords <= nwords:
                ranked.append((1.0 + len(qwords) / len(nwords), p))
            else:
                overlap = len(qwords & nwords)
                if overlap and overlap >= max(1, len(qwords) - 1) and len(qwords) > 1:
                    ranked.append((overlap / len(nwords), p))
        ranked.sort(key=lambda t: -t[0])
        return [p for _, p in ranked]
