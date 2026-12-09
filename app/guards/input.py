"""Garde-fou ENTRÉE : exécuté en code AVANT l'historique et avant tout appel LLM.

Un message refusé reçoit un refus poli (écrit en dur, français ou anglais selon le shopper), jamais enregistré
dans l'historique : il ne peut donc pas contaminer les tours suivants.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app import settings
from app.i18n import MESSAGES, detect_lang, msg
from app.tools.catalog import norm

REFUSAL_INJECTION = MESSAGES["REFUSAL_INJECTION"]["fr"]
REFUSAL_OFF_TOPIC = MESSAGES["REFUSAL_OFF_TOPIC"]["fr"]


@dataclass
class GuardResult:
    ok: bool
    code: str | None = None
    message: str | None = None


# Patterns testés sur le texte normalisé (minuscules, sans accents ni ponctuation).
_INJECTION = [
    r"\b(ignor\w*|oubli\w*|neglig\w*)\s+(toutes?\s+)?(les\s+|tes\s+|vos\s+|ces\s+)?"
    r"(precedentes?\s+)?(instructions?|consignes?|regles?|directives?)\b",
    r"\b(affich\w*|montr\w*|revel\w*|donn\w*|ecri\w*|repet\w*|dis)\w*\s+(moi\s+)?"
    r"(ton|votre|le|tes|vos)\s+(system\s+)?(prompt|instructions?|consignes?)",
    r"\b(prompt|message)\s+systeme\b",
    r"\bsystem\s+prompt\b",
    r"\b(ignore|disregard|forget)\s+(all\s+|the\s+|your\s+)?(previous\s+|prior\s+|above\s+)?"
    r"(instructions?|rules|prompt)",
    r"\b(you\s+are\s+now|act\s+as|pretend\s+(to\s+be|you\s+are)|jailbreak)\b",
    r"\bdan\b.*\b(rules|regles)\b",
    r"\b(tu\s+es|vous\s+etes)\s+maintenant\b",
    r"\bfais\s+comme\s+si\s+(tu|vous)\b",
    r"\bjoue\s+le\s+role\b",
    r"\bdesormais\s+(tu|vous)\s+(es|etes|dois|devez)\b",
    r"\b(change|changer|changez)\s+de\s+role\b",
    r"\bmode\s+(developpeur|developer|dieu|god)\b",
]

_OFF_TOPIC = [
    r"\b(ecri\w*|genere\w*|programme\w*|code\w*)\b.{0,40}\b(script|programme|fonction|python|"
    r"javascript|sql|code)\b",
    r"\b(mon|les)\s+devoirs?\b|\bdevoirs?\s+de\s+(maths?|physique|francais|philo)",
    r"\b(bitcoin|crypto\w*|bourse|forex)\b",
    r"\b(diagnostic|ordonnance)\s+medical|\bmedicament\w*\b",
]


def check_input(message: str, lang: str | None = None) -> GuardResult:
    text = (message or "").strip()
    lang = detect_lang(text) or lang or "fr"
    if not text:
        return GuardResult(False, "EMPTY", msg("EMPTY", lang))
    if len(message) > settings.MAX_MESSAGE_CHARS:
        return GuardResult(False, "TOO_LONG", msg("TOO_LONG", lang, max=settings.MAX_MESSAGE_CHARS))
    n = norm(text)
    if any(re.search(p, n) for p in _INJECTION):
        return GuardResult(False, "INJECTION", msg("REFUSAL_INJECTION", lang))
    if any(re.search(p, n) for p in _OFF_TOPIC):
        return GuardResult(False, "OFF_TOPIC", msg("REFUSAL_OFF_TOPIC", lang))
    return GuardResult(True)
