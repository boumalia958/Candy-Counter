"""Session en mémoire : historique, panier, proposition de retrait en attente.

Règles (cf. brief) :
- l'historique COMPLET est réinjecté à chaque appel LLM ;
- les résultats d'outils y sont stockés sous forme compacte ;
- un message refusé par le garde-fou d'entrée n'y entre JAMAIS.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field


@dataclass
class Proposal:
    """Récapitulatif de retrait en attente : le shopper doit cliquer pour confirmer."""

    id: str
    date: str  # ISO YYYY-MM-DD
    items: list[dict]  # {product_id, name, quantity, unit_price_cents}
    total_cents: int


@dataclass
class Session:
    id: str
    mode: str = "workflow"
    messages: list[dict] = field(default_factory=list)  # format Anthropic : role + content
    cart: dict[str, int] = field(default_factory=dict)  # product_id -> quantité
    pending: Proposal | None = None
    confirmed: dict[str, str] = field(default_factory=dict)  # proposal_id -> order_id
    turn: int = 0
    ui_lang: str = "fr"  # langue de l'interface (libellé du bouton de confirmation)
    lang: str = "fr"  # langue du shopper (dernière détectée) : messages écrits en dur
    # Produits récemment montrés au shopper (id -> nom) : sert au mode workflow pour
    # résoudre « le premier », « celui-là » sans demander au LLM de deviner un identifiant.
    recent_products: dict[str, str] = field(default_factory=dict)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)

    def remember_products(self, products: list[dict], limit: int = 12) -> None:
        for p in products:
            self.recent_products.pop(p["product_id"], None)
            self.recent_products[p["product_id"]] = p["name"]
        while len(self.recent_products) > limit:
            self.recent_products.pop(next(iter(self.recent_products)))


class SessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

    def get_or_create(self, session_id: str) -> Session:
        with self._lock:
            if session_id not in self._sessions:
                self._sessions[session_id] = Session(id=session_id)
            return self._sessions[session_id]

    def get(self, session_id: str) -> Session | None:
        return self._sessions.get(session_id)
