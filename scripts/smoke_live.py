"""Parcours réel contre le fournisseur LLM configuré (.env), sur une copie TEMPORAIRE des données.

    uv run python scripts/smoke_live.py [workflow|agentic|both]

Rejoue « un truc fruité sans arachides » puis « je prends 2 <produit> pour vendredi » et clique sur
Confirmer. Coûte quelques appels LLM réels ; ne touche ni data/ ni traces/.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.api import create_app  # noqa: E402
from app.providers import model_name, provider_name  # noqa: E402


def summarize(trace: list[dict]) -> str:
    llm = [e for e in trace if e["type"] == "llm_call"]
    tools = [e["args"]["tool"] for e in trace if e["type"] == "tool_call"]
    refused = [f'{e["type"]}:{e["result"].get("code") or e["result"].get("violations")}'
               for e in trace if e["type"] == "action_guard"
               or (e["type"] == "output_guard" and not e["result"]["ok"])]
    ms = sum(e.get("latency_ms", 0) for e in llm)
    tok_in = sum(e["tokens"]["input"] for e in llm)
    tok_out = sum(e["tokens"]["output"] for e in llm)
    return (f"{len(llm)} appel(s) LLM ({ms} ms, {tok_in}→{tok_out} tokens) ; outils={tools} ; "
            f"garde-fous={refused or 'aucun'}")


def run(mode: str) -> bool:
    tmp = Path(tempfile.mkdtemp(prefix="candy-smoke-"))
    client = TestClient(create_app(data_dir=tmp / "data", traces_dir=tmp / "traces"))
    sid = f"smoke-{mode}"
    print(f"\n=== MODE {mode.upper()} — {provider_name()} / {model_name()} ===")

    def say(message: str) -> dict:
        r = client.post("/chat", json={"session_id": sid, "mode": mode, "message": message}).json()
        print(f"\n> {message}\n< {r['reply']}")
        print(f"  cartes : {[c['name'] for c in r['cards']]}")
        lines = [(line['quantity'], line['name']) for line in r['cart']['lines']]
        print(f"  panier : {r['cart']['total']} {lines}")
        print(f"  [{summarize(r['trace'])}]")
        if r.get("error"):
            print(f"  ERREUR : {r['error']}")
        return r

    r1 = say("Je cherche un truc fruité sans arachides")
    pick = r1["cards"][0]["name"] if r1["cards"] else "Hitschler Bunte Schnüre"
    r2 = say(f"Je prends 2 {pick} pour vendredi")
    if not r2["pending"]:
        r2 = say("Alors pour le prochain jour possible, je confirme le retrait")
    if not r2["pending"]:
        print("\n✗ aucun récapitulatif de retrait en attente")
        return False
    done = client.post("/confirm", json={"session_id": sid, "proposal_id": r2["pending"]["id"]}).json()
    print(f"\n[clic] {done['message']}")
    return bool(done["ok"] and done["order_id"])


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "both"
    modes = ["workflow", "agentic"] if which == "both" else [which]
    results = {m: run(m) for m in modes}
    print("\nRésultat :", {m: ("OK" if ok else "ÉCHEC") for m, ok in results.items()})
    sys.exit(0 if all(results.values()) else 1)
