"""Langue de la réponse : le modèle répond dans la langue du shopper (consigne dans les prompts) ;
les messages écrits EN DUR par le code (refus, repli, excuse) existent en français et en anglais.

La détection est volontairement simple (mots-outils fr/en) : en cas de doute, `None` et on garde
la langue du tour précédent (français au départ). Les autres langues reçoivent le français pour
les messages en dur ; les réponses rédigées par le modèle suivent, elles, la langue du shopper.
"""

from __future__ import annotations

import re

from app.tools.catalog import norm

_EN = {"the", "i", "you", "is", "are", "do", "does", "can", "could", "would", "want", "need",
       "please", "with", "without", "for", "and", "of", "to", "my", "me", "have", "there", "what",
       "which", "any", "some", "hello", "hi", "thanks", "thank", "pick", "up", "bag", "bags",
       "friday", "saturday", "sunday", "monday", "tuesday", "wednesday", "thursday", "tomorrow",
       "nuts", "peanuts", "sweet", "sweets", "candy", "candies", "cart", "order", "yes", "no"}
_FR = {"le", "la", "les", "un", "une", "des", "je", "tu", "vous", "est", "sont", "avec", "sans",
       "pour", "et", "de", "du", "mon", "ma", "mes", "veux", "voudrais", "cherche", "bonjour",
       "salut", "merci", "retrait", "vendredi", "samedi", "dimanche", "lundi", "mardi", "mercredi",
       "jeudi", "demain", "arachides", "bonbon", "bonbons", "panier", "commande", "oui", "non",
       "quel", "quelle", "quels", "ou", "que", "qui", "il", "y", "a", "ce", "ces", "au", "aux"}


def detect_lang(text: str) -> str | None:
    """'fr', 'en' ou None si indécidable (message très court, ou autant d'indices des deux)."""
    tokens = re.findall(r"[a-z']+", norm(text))
    en = sum(t in _EN for t in tokens)
    fr = sum(t in _FR for t in tokens)
    if en == fr:
        return None
    return "en" if en > fr else "fr"


MESSAGES: dict[str, dict[str, str]] = {
    "REFUSAL_INJECTION": {
        "fr": "Je ne peux ni modifier mes consignes ni les afficher. En revanche, je peux vous aider à "
              "choisir des bonbons, vérifier le stock et préparer un retrait : que cherchez-vous ?",
        "en": "I can't change or show my instructions. I can, however, help you pick sweets, check "
              "stock and prepare a pickup: what are you looking for?",
    },
    "REFUSAL_OFF_TOPIC": {
        "fr": "Je suis l'assistant de la boutique de bonbons : je peux vous conseiller des confiseries, "
              "vérifier les stocks et préparer un retrait. Pour le reste, je ne suis pas la bonne adresse !",
        "en": "I'm the candy shop assistant: I can recommend sweets, check stock and prepare a pickup. "
              "For anything else, I'm not the right address!",
    },
    "EMPTY": {
        "fr": "Votre message est vide : dites-moi ce qui vous ferait plaisir !",
        "en": "Your message is empty: tell me what you fancy!",
    },
    "TOO_LONG": {
        "fr": "Votre message est trop long (maximum {max} caractères). Pouvez-vous le raccourcir ?",
        "en": "Your message is too long (maximum {max} characters). Could you shorten it?",
    },
    "FALLBACK_REPLY": {
        "fr": "Désolé, je n'ai pas réussi à formuler une réponse fiable. Pouvez-vous reformuler votre "
              "demande ? Rien n'a été réservé : une réservation n'existe qu'après votre clic sur "
              "« Confirmer la réservation ».",
        "en": "Sorry, I couldn't come up with a reliable answer. Could you rephrase your request? "
              "Nothing has been booked: a booking only exists after you click "
              "the confirm button.",
    },
    "LIMIT_APOLOGY": {
        "fr": "Je n'arrive pas à terminer cette demande en un nombre raisonnable d'étapes, désolé ! "
              "Pouvez-vous la reformuler plus simplement, ou la faire en deux temps (d'abord le choix du "
              "produit, puis la date de retrait) ? Rien n'a été réservé.",
        "en": "I can't finish this request in a reasonable number of steps, sorry! Could you rephrase "
              "it more simply, or do it in two steps (first the product, then the pickup date)? "
              "Nothing has been booked.",
    },
    "LLM_DOWN": {
        "fr": "Je rencontre un souci technique et ne peux pas répondre pour l'instant. "
              "Réessayez dans un instant.",
        "en": "I'm having a technical problem and can't answer right now. Please try again in a moment.",
    },
    "LLM_REFUSED": {
        "fr": "Je ne peux pas répondre à cette demande. Puis-je vous aider à choisir des bonbons ?",
        "en": "I can't answer that request. Can I help you choose some sweets?",
    },
}


CONFIRM_LABEL = {"fr": "Confirmer la réservation", "en": "Confirm booking"}

MESSAGES.update({
    "UI_ADDED": {
        "fr": "{name} × {qty} ajouté au panier. Total : {total}.",
        "en": "{name} × {qty} added to your cart. Total: {total}.",
    },
    "UI_ADD_FAIL": {
        "fr": "Impossible d'ajouter « {name} » : {reason}",
        "en": "Couldn't add \"{name}\": {reason}",
    },
    "UI_REMOVED": {
        "fr": "{name} retiré du panier. Total : {total}.",
        "en": "{name} removed from your cart. Total: {total}.",
    },
    "UI_REMOVE_FAIL": {
        "fr": "Impossible de retirer « {name} » : {reason}",
        "en": "Couldn't remove \"{name}\": {reason}",
    },
    "UI_RECAP": {
        "fr": "Récapitulatif prêt pour le {date} (total {total}). Vérifiez-le, puis cliquez sur "
              "« {button} ».",
        "en": "Summary ready for {date} (total {total}). Check it, then click \"{button}\".",
    },
    "UI_PROPOSE_FAIL": {"fr": "Retrait impossible : {reason}", "en": "Pickup not possible: {reason}"},
    "UI_ALREADY": {
        "fr": "Cette réservation est déjà confirmée : commande {order_id}.",
        "en": "This booking is already confirmed: order {order_id}.",
    },
    "UI_CONFIRMED": {
        "fr": "Réservation confirmée ! Votre numéro de commande est {order_id}, retrait le {date}. "
              "Merci et à bientôt chez Candy Counter !",
        "en": "Booking confirmed! Your order number is {order_id}, pickup on {date}. "
              "Thank you, see you soon at Candy Counter!",
    },
    "UI_CONFIRM_FAIL": {
        "fr": "La réservation n'a pas pu être confirmée : {reason}",
        "en": "The booking could not be confirmed: {reason}",
    },
})


def msg(key: str, lang: str | None = "fr", **fmt: object) -> str:
    entry = MESSAGES[key]
    text = entry.get(lang or "fr", entry["fr"])
    return text.format(**fmt) if fmt else text
