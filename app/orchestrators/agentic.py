"""Mode 2 — AGENTIC : le MODÈLE enchaîne, borné par le code.

Boucle d'au plus MAX_ITERATIONS appels LLM :
    appel LLM (persona + historique complet + outils natifs)
      -> outil demandé -> garde-fou ACTION (code) -> exécution -> tool_result compact -> retour
      -> plus d'outil : réponse finale
      -> limite atteinte : arrêt net, excuse honnête

Mêmes outils, même garde-fou, même persona, même état que le mode workflow. `confirm_booking`
n'est pas dans la liste des outils : le modèle ne peut ni l'appeler ni en connaître l'existence.
"""

from __future__ import annotations

from app import settings
from app.i18n import MESSAGES, msg
from app.orchestrators.base import TurnContext
from app.tools.registry import tool_definitions

AGENT_PROMPT = """\
Tu disposes d'outils pour interroger le catalogue RÉEL et gérer le panier. Tu décides toi-même
lesquels appeler, dans quel ordre et combien de fois. Principes :
- cherche avant de recommander ; ne décris un produit qu'après l'avoir obtenu d'un outil ce tour-ci ;
- pour un retrait : add_to_cart puis propose_pickup (tu peux d'abord vérifier avec
  check_availability). Si un outil renvoie une erreur, lis-la, corrige (autre date, quantité) ou
  explique-la au shopper ;
- tu ne peux PAS confirmer une réservation : après propose_pickup, invite le shopper à vérifier le
  récapitulatif et à cliquer sur le bouton de confirmation (libellé exact dans le CONTEXTE) ;
- convertis les dates relatives (« vendredi », « demain ») en AAAA-MM-JJ à partir de la date du
  jour du CONTEXTE ;
- quand tu as assez d'informations, réponds au shopper brièvement, DANS LA LANGUE de son dernier
  message (français par défaut)."""

LIMIT_APOLOGY = MESSAGES["LIMIT_APOLOGY"]["fr"]


class AgenticOrchestrator:
    name = "agentic"

    def __init__(self) -> None:
        self._tools = tool_definitions()  # ordre fixe : préfixe stable pour le prompt caching

    def run(self, ctx: TurnContext) -> str:
        for _ in range(settings.MAX_ITERATIONS):
            res = ctx.complete(
                "agent_step",
                system=ctx.system_blocks(AGENT_PROMPT),
                messages=ctx.session.messages,  # historique COMPLET, blocs rejoués tels quels
                tools=self._tools,
                effort="medium",
            )
            if res.refused:
                return msg("LLM_REFUSED", ctx.lang)
            if not res.tool_calls:
                return res.text or msg("FALLBACK_REPLY", ctx.lang)

            # Le tour assistant (texte + tool_use, thinking compris) est rejoué tel quel.
            ctx.session.messages.append({"role": "assistant", "content": res.content})
            results = []
            for call in res.tool_calls:
                outcome = ctx.run_tool(call.name, call.input)  # garde-fou ACTION inclus
                block = {"type": "tool_result", "tool_use_id": call.id,
                         "content": outcome.to_content()}
                if not outcome.ok:
                    block["is_error"] = True  # le modèle peut corriger : la conversation continue
                results.append(block)
            ctx.session.messages.append({"role": "user", "content": results})

        # Limite atteinte : l'historique se termine par des tool_result, la réponse d'excuse
        # (ajoutée par le pipeline) le referme proprement.
        ctx.tracer.event("limit_reached", iteration=ctx.iteration,
                         result={"max_iterations": settings.MAX_ITERATIONS})
        return msg("LIMIT_APOLOGY", ctx.lang)

    def rewrite(self, ctx: TurnContext, draft: str, problems: str) -> str:
        critique = (
            "[Contrôle qualité automatique] Ta réponse a été refusée :\n"
            f"{problems}\nRéécris ta réponse finale en corrigeant ces points, sans appeler d'outil."
        )
        messages = [*ctx.session.messages,
                    {"role": "assistant", "content": draft},
                    {"role": "user", "content": critique}]
        res = ctx.complete(
            "rewrite",
            system=ctx.system_blocks(AGENT_PROMPT),
            messages=messages,
            tools=self._tools,
            tool_choice={"type": "none"},  # `none` reste permis ; seuls any/tool sont rejetés
            effort="low",
        )
        if res.refused:
            return msg("LLM_REFUSED", ctx.lang)
        return res.text or msg("FALLBACK_REPLY", ctx.lang)
