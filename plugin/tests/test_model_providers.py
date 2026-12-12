"""SPK-508: every model the app is offered says which provider serves it and whether that provider
bills per request, so a picker can group models by provider and never let the user pick the wrong
account by accident. The same model from two providers stays two entries. Invented catalog only."""
from __future__ import annotations

import pytest

from fakes import http
from speakeasy import home_chat as HC
from speakeasy import models as MD


def _payload() -> dict:
    return {
        "provider": "anthropic", "model": "claude-opus-5-5", "base_url": "",
        "providers": [
            {"slug": "anthropic", "name": "Anthropic", "is_current": True, "is_user_defined": False,
             "authenticated": True, "models": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"],
             "capabilities": {}},
            {"slug": "openai-codex", "name": "OpenAI Codex", "is_user_defined": False, "authenticated": True,
             "models": ["gpt-6.1-terra", "gpt-6.1-sol"], "capabilities": {}},
            {"slug": "openrouter", "name": "OpenRouter", "is_user_defined": False, "authenticated": True,
             "models": ["anthropic/claude-sonnet-5-5", "acme/big-model-3"], "capabilities": {}},
            {"slug": "nous", "name": "Nous Portal", "is_user_defined": False, "authenticated": True,
             "models": ["hermes-5-405b"], "capabilities": {}},
            {"slug": "venice", "name": "Venice AI", "is_user_defined": True, "source": "user-config",
             "api_url": "https://api.venice.ai/api/v1", "authenticated": True,
             "models": ["deepseek-v4-1-flash-1017", "deepseek-v4-1-flash"], "capabilities": {}},
            {"slug": "studio-qwen", "name": "Studio Qwen", "is_user_defined": True, "source": "user-config",
             "api_url": "http://127.0.0.1:8080/v1", "authenticated": True,
             "models": ["qwen3.8-coder"], "capabilities": {}},
            # Legacy ``custom_providers:`` entries: Hermes gives them the slug ``custom:<name>``.
            {"slug": "custom:venice", "name": "Venice legacy", "is_user_defined": True, "source": "user-config",
             "api_url": "https://api.venice.ai/api/v1", "authenticated": True,
             "models": ["llama-4-70b-fast"], "capabilities": {}},
            {"slug": "custom:studio", "name": "Studio", "is_user_defined": True, "source": "user-config",
             "api_url": "http://localhost:1234/v1", "authenticated": True,
             "models": ["gemma-4-fast"], "capabilities": {}},
        ]}


def _catalog() -> MD.Catalog:
    return MD.Catalog(_payload, lambda: None)


FIELDS = ("provider", "provider_name", "provider_label", "metered", "provider_kind")


def test_provider_info_names_what_each_provider_is():
    assert MD.provider_info("openai-codex", "OpenAI Codex") == {
        "provider_label": "ChatGPT sign-in", "metered": False, "provider_kind": "subscription"}
    assert MD.provider_info("anthropic", "Anthropic")["provider_label"] == "Claude subscription"
    assert MD.provider_info("openrouter", "OpenRouter") == {
        "provider_label": "OpenRouter — pay per use", "metered": True, "provider_kind": "metered"}
    assert MD.provider_info("nous", "Nous Portal")["provider_label"] == "Nous Portal — pay per use"
    assert MD.provider_info("acme", "Acme") == {"provider_label": "Acme", "metered": False,
                                                "provider_kind": "other"}
    assert MD.provider_info("studio-qwen", "Studio Qwen", user_defined=True)["provider_kind"] == "local"


@pytest.mark.parametrize("api_url", [
    "http://127.0.0.1:8787/v1", "http://localhost:11434/v1", "http://[::1]:8080/v1", "http://10.0.0.5:1234/v1",
    "http://192.168.1.20/v1", "http://172.16.4.2:8000/v1", "http://172.31.255.1/v1", "http://studio.local:8080/v1",
    "http://100.101.102.103:8080/v1", "http://studio:8080/v1", "",
    "http://studio.tail1a2b.ts.net:8080/v1", "http://nas.lan/v1", "http://box.home.arpa:1234/v1",
    "http://host.docker.internal:11434/v1", "http://gpu.localdomain/v1"])
def test_a_users_own_endpoint_on_this_machine_or_network_is_local(api_url):
    assert MD.provider_info("studio-qwen", "Studio Qwen", user_defined=True, api_url=api_url) == {
        "provider_label": "Studio Qwen", "metered": False, "provider_kind": "local"}


@pytest.mark.parametrize("api_url", ["https://api.venice.ai/api/v1", "https://172.32.0.1/v1", "api.venice.ai/api/v1"])
def test_a_users_own_endpoint_on_the_internet_is_pay_per_use(api_url):
    assert MD.provider_info("venice", "Venice AI", user_defined=True, api_url=api_url) == {
        "provider_label": "Venice AI — pay per use", "metered": True, "provider_kind": "metered"}
    assert MD.provider_kind("venice", user_defined=True, api_url=api_url) == "metered"


def test_every_catalog_entry_carries_provider_id_name_and_metered_flag():
    entries = _catalog().entries()
    for mid, e in entries.items():
        assert all(k in e for k in FIELDS), (mid, e)
        assert isinstance(e["metered"], bool)
        assert e["provider"] == mid.split("/", 1)[0]
    assert entries["openrouter/anthropic/claude-sonnet-5-5"]["metered"] is True
    assert entries["openrouter/anthropic/claude-sonnet-5-5"]["provider_label"] == "OpenRouter — pay per use"
    assert entries["anthropic/claude-sonnet-5-5"]["metered"] is False
    assert entries["nous/hermes-5-405b"]["metered"] is True
    assert entries["studio-qwen/qwen3.8-coder"]["provider_kind"] == "local"
    assert {k: entries["venice/deepseek-v4-1-flash"][k] for k in FIELDS} == {
        "provider": "venice", "provider_name": "Venice AI", "provider_label": "Venice AI — pay per use",
        "metered": True, "provider_kind": "metered"}
    assert {e["provider_kind"] for e in entries.values()} == {"subscription", "metered", "local"}


def test_voice_models_rows_and_models_say_their_provider_and_same_model_stays_per_provider():
    body = MD.public(_catalog(), {})
    by_id = {p["id"]: p for p in body["providers"]}
    assert by_id["openrouter"]["metered"] is True and by_id["openrouter"]["label"] == "OpenRouter — pay per use"
    assert by_id["openai-codex"]["label"] == "ChatGPT sign-in" and by_id["openai-codex"]["metered"] is False
    assert by_id["anthropic"]["kind"] == "subscription" and by_id["studio-qwen"]["kind"] == "local"
    assert (by_id["studio-qwen"]["local"], by_id["studio-qwen"]["metered"]) == (True, False)
    assert {k: by_id["venice"][k] for k in ("label", "metered", "kind", "local")} == {
        "label": "Venice AI — pay per use", "metered": True, "kind": "metered", "local": False}
    for p in body["providers"]:
        for m in p["models"]:
            assert all(k in m for k in FIELDS), m
            assert m["provider"] == p["id"] and m["metered"] == p["metered"]
    # Claude Sonnet 5.5 is offered by Anthropic and by OpenRouter: one entry under each, never merged.
    sonnets = [(p["id"], m["id"]) for p in body["providers"] for m in p["models"] if m["name"] == "Claude Sonnet 5.5"]
    assert sonnets == [("anthropic", "anthropic/claude-sonnet-5-5"),
                       ("openrouter", "openrouter/anthropic/claude-sonnet-5-5")]


def test_describe_badge_carries_the_provider_label_and_metered_flag():
    entries = _catalog().entries()
    badge = MD.describe({"model": "openrouter/anthropic/claude-sonnet-5-5"}, entries)
    assert badge["provider_label"] == "OpenRouter — pay per use" and badge["metered"] is True
    unknown = MD.describe({"model": "nous/hermes-9"}, {})   # not in the list any more: still labelled
    assert unknown["metered"] is True and unknown["provider_label"].endswith("pay per use")


@pytest.fixture
def real_catalog(service, monkeypatch):
    cat = _catalog()
    cat.raw()
    monkeypatch.setattr(service, "catalog", cat)
    monkeypatch.setattr(service.home_chat, "_config",
                        lambda: {"model": {"default": "claude-opus-5-5", "provider": "anthropic"}})
    service.store.set_meta(HC.WORK_META, "")
    service.store.set_meta(HC.CHOICE_META, "")
    return cat


def test_home_model_rows_carry_provider_and_metered(server, service, real_catalog):
    status, body = http(server.base_url, "GET", "/voice/home/model", None, server.token)
    assert status == 200, body
    rows = [body["coordinator"]["auto"], *body["coordinator"]["options"], body["work"]["model"],
            *body["work"]["options"], *body["work"]["more"]]
    for r in rows:
        assert all(k in r for k in ("provider", "provider_name", "provider_label", "metered")), r
    # Auto never picks a metered provider and says whose subscription it uses.
    assert body["coordinator"]["auto"]["provider_label"] == "Claude subscription"
    # The work picker's full list keeps Sonnet from both providers.
    every = [body["work"]["model"], *body["work"]["options"], *body["work"]["more"]]
    sonnet_providers = {r["provider"] for r in every if r["name"] == "Claude Sonnet 5.5"}
    assert sonnet_providers == {"anthropic", "openrouter"}
    metered = {r["id"]: r["metered"] for r in every}
    assert metered["openrouter/anthropic/claude-sonnet-5-5"] is True and metered["anthropic/claude-sonnet-5-5"] is False


def test_fast_replies_offer_the_users_pay_per_use_keys_after_the_families_and_auto_never_takes_one(
        server, service, real_catalog):
    status, body = http(server.base_url, "GET", "/voice/home/model", None, server.token)
    c = body["coordinator"]
    assert status == 200 and c["source"] == "auto" and c["auto"]["id"] == "anthropic/claude-sonnet-5-5"
    assert c["model"]["id"] == "anthropic/claude-sonnet-5-5"
    # The user's own keyed endpoint after the families; never an aggregator, never the local server.
    assert [o["id"] for o in c["options"]] == [
        "openai-codex/gpt-6.1-terra", "anthropic/claude-sonnet-5-5", "anthropic/claude-haiku-5-5",
        "venice/deepseek-v4-1-flash-1017", "custom:venice/llama-4-70b-fast"]
    assert c["options"][3] == {
        "id": "venice/deepseek-v4-1-flash-1017", "name": "DeepSeek V4.1 Flash", "provider": "venice",
        "provider_name": "Venice AI", "provider_label": "Venice AI — pay per use", "metered": True}
    assert [o["metered"] for o in c["options"]] == [False, False, False, True, True]


def test_a_legacy_custom_provider_is_offered_and_labelled_on_a_public_host_and_neither_on_this_machine(
        server, service, real_catalog):
    entries = real_catalog.entries()
    assert {k: entries["custom:venice/llama-4-70b-fast"][k] for k in ("provider_label", "metered", "provider_kind")} == {
        "provider_label": "Venice legacy \u2014 pay per use", "metered": True, "provider_kind": "metered"}
    assert {k: entries["custom:studio/gemma-4-fast"][k] for k in ("provider_label", "metered", "provider_kind")} == {
        "provider_label": "Studio", "metered": False, "provider_kind": "local"}
    assert MD.own_key_models(entries) == ["venice/deepseek-v4-1-flash-1017", "venice/deepseek-v4-1-flash",
                                          "custom:venice/llama-4-70b-fast"]
    options = http(server.base_url, "GET", "/voice/home/model", None, server.token)[1]["coordinator"]["options"]
    offered = {o["id"]: (o["provider_label"], o["metered"]) for o in options}
    assert offered["custom:venice/llama-4-70b-fast"] == ("Venice legacy \u2014 pay per use", True)
    assert not [mid for mid in offered if mid.startswith(("custom:studio/", "studio-qwen/"))]


def test_picking_the_venice_model_for_fast_replies_routes_home_to_it_and_auto_comes_back(
        server, service, real_catalog):
    status, body = http(server.base_url, "POST", "/voice/home/model", {"model": "venice/deepseek-v4-1-flash"},
                        server.token)
    assert status == 200, body
    assert service.home_chat.route() == {"provider": "venice", "model": "deepseek-v4-1-flash", "source": "chosen"}
    c = body["coordinator"]
    assert c["source"] == "chosen" and c["model"]["id"] == "venice/deepseek-v4-1-flash"
    assert c["model"]["provider_label"] == "Venice AI — pay per use" and c["model"]["metered"] is True
    assert c["auto"]["id"] == "anthropic/claude-sonnet-5-5"
    assert [o["id"] for o in c["options"]].count("venice/deepseek-v4-1-flash") == 1
    status, body = http(server.base_url, "POST", "/voice/home/model", {"model": None}, server.token)
    assert status == 200 and body["coordinator"]["source"] == "auto"
    assert service.home_chat.route() == {"provider": "anthropic", "model": "claude-sonnet-5-5", "source": "auto"}


def test_auto_never_takes_a_pay_per_use_endpoint_that_carries_a_subscriptions_slug():
    # A user-defined provider named exactly ``anthropic`` on a public gateway, and no built-in row.
    payload = {"provider": "anthropic", "model": "claude-sonnet-5-5", "base_url": "", "providers": [
        {"slug": "anthropic", "name": "Claude gateway", "is_current": True, "is_user_defined": True,
         "api_url": "https://llm.example.com/v1", "authenticated": True,
         "models": ["claude-sonnet-5-5", "claude-haiku-5-5"], "capabilities": {}}]}
    entries = MD.Catalog(lambda: payload, lambda: None).entries()
    assert {(e["provider_label"], e["metered"]) for e in entries.values()} == {("Claude gateway \u2014 pay per use", True)}
    assert HC.approved(entries) == [] and HC.pick_auto(entries) is None
    assert HC.pick_auto(entries, prefer="anthropic") is None
    assert MD.own_key_models(entries) == ["anthropic/claude-haiku-5-5", "anthropic/claude-sonnet-5-5"]


def test_choosing_the_openrouter_copy_reads_back_as_openrouter(server, service, real_catalog):
    status, body = http(server.base_url, "POST", "/voice/home/model",
                        {"work_model": "openrouter/anthropic/claude-sonnet-5-5"}, server.token)
    assert status == 200, body
    w = body["work"]["model"]
    assert w["id"] == "openrouter/anthropic/claude-sonnet-5-5"
    assert w["provider_label"] == "OpenRouter — pay per use" and w["metered"] is True
