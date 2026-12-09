"""Couche LLM contre le VRAI SDK Anthropic, avec un transport HTTP simulé (aucun réseau).

Vérifie la forme exacte de la requête envoyée (modèle, effort, caching, outils, pas de
temperature) et la conversion de la réponse (blocs rejoués tels quels, usage, refus).
"""

from __future__ import annotations

import json

import anthropic
import httpx2
import pytest

from app.llm import AnthropicLLM, LLMError
from app.orchestrators.workflow import Route
from app.tools.registry import tool_definitions


def message(content, stop_reason="end_turn", **usage):
    return {
        "id": "msg_test", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
        "content": content, "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": 120, "output_tokens": 30, "cache_read_input_tokens": 100,
                  "cache_creation_input_tokens": 0, **usage},
    }


def make_llm(responder, sent):
    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        status, body = responder(request)
        return httpx2.Response(status, json=body)

    client = anthropic.Anthropic(api_key="test-key", max_retries=0,
                                 http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    return AnthropicLLM(model="claude-sonnet-5-5", client=client)


SYSTEM = [{"type": "text", "text": "persona", "cache_control": {"type": "ephemeral"}},
          {"type": "text", "text": "contexte"}]


def test_requete_complete_et_reponse_avec_outils():
    sent: list[dict] = []
    content = [
        {"type": "thinking", "thinking": "", "signature": "sig-abc"},
        {"type": "text", "text": "Je cherche."},
        {"type": "tool_use", "id": "toolu_1", "name": "search_catalog", "input": {"text": "fruité"}},
    ]
    llm = make_llm(lambda r: (200, message(content, "tool_use")), sent)
    res = llm.complete(system=SYSTEM, messages=[{"role": "user", "content": "Bonjour"}],
                       tools=tool_definitions(), effort="medium")

    body = sent[0]
    assert body["model"] == "claude-sonnet-5-5"
    assert body["output_config"] == {"effort": "medium"}
    assert "temperature" not in body and "top_p" not in body  # rejetés sur Sonnet 5.5
    assert "tool_choice" not in body                           # jamais forcé
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}  # persona mise en cache
    assert [t["name"] for t in body["tools"]] == [
        "search_catalog", "get_product", "check_availability", "add_to_cart",
        "remove_from_cart", "propose_pickup"]
    assert all(t["input_schema"]["type"] == "object" for t in body["tools"])

    assert res.text == "Je cherche." and res.stop_reason == "tool_use"
    assert [(c.id, c.name, c.input) for c in res.tool_calls] == [
        ("toolu_1", "search_catalog", {"text": "fruité"})]
    # blocs bruts rejoués tels quels (thinking + signature compris)
    assert res.content[0] == {"type": "thinking", "thinking": "", "signature": "sig-abc"}
    assert res.content[2]["type"] == "tool_use" and res.content[2]["input"] == {"text": "fruité"}
    assert res.usage.input_tokens == 120 and res.usage.cache_read_tokens == 100
    assert not res.refused


def test_un_refus_n_est_pas_lu_comme_du_contenu():
    llm = make_llm(lambda r: (200, message([], "refusal")), [])
    res = llm.complete(system=SYSTEM, messages=[{"role": "user", "content": "x"}])
    assert res.refused and res.text == "" and res.tool_calls == []


def test_tool_choice_none_est_transmis():
    sent: list[dict] = []
    llm = make_llm(lambda r: (200, message([{"type": "text", "text": "ok"}])), sent)
    llm.complete(system=SYSTEM, messages=[{"role": "user", "content": "x"}],
                 tools=tool_definitions(), tool_choice={"type": "none"})
    assert sent[0]["tool_choice"] == {"type": "none"}


def test_sortie_structuree_pydantic():
    sent: list[dict] = []
    llm = make_llm(lambda r: (200, message([{"type": "text", "text": '{"intent":"search"}'}])), sent)
    res = llm.parse(system=SYSTEM, messages=[{"role": "user", "content": "des caramels"}],
                    schema=Route)
    fmt = sent[0]["output_config"]["format"]
    assert fmt["type"] == "json_schema" and "intent" in fmt["schema"]["properties"]
    assert sent[0]["output_config"]["effort"] == "low"
    assert isinstance(res.parsed, Route) and res.parsed.intent == "search"


def test_sortie_structuree_invalide_donne_none_pas_une_exception():
    llm = make_llm(lambda r: (200, message([{"type": "text", "text": "pas du json"}])), [])
    res = llm.parse(system=SYSTEM, messages=[{"role": "user", "content": "x"}], schema=Route)
    assert res.parsed is None and res.error


@pytest.mark.parametrize("status, expected", [
    (401, "clé API"),
    (429, "sollicité"),
    (500, "erreur"),
])
def test_erreurs_api_converties_en_message_lisible(status, expected):
    err = {"type": "error", "error": {"type": "api_error", "message": "boom"}}
    llm = make_llm(lambda r: (status, err), [])
    with pytest.raises(LLMError) as exc:
        llm.complete(system=SYSTEM, messages=[{"role": "user", "content": "x"}])
    assert expected in str(exc.value)
