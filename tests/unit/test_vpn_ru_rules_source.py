from __future__ import annotations

from importlib import resources

import pytest
from aiohttp.test_utils import TestClient, TestServer

from sa_home_bot.config import VpnConfig
from sa_home_bot.vpn import ru_rules
from sa_home_bot.vpn.subweb import SubscriptionWeb


def _cfg(**over) -> VpnConfig:
    return VpnConfig(sub_port=18444, sub_bind="127.0.0.1", endpoint_host="198.51.100.1", **over)


@pytest.fixture
def seen_sync(monkeypatch):
    seen = []

    def record(url):
        seen.append(url)
        return b"SRS"

    monkeypatch.setattr(ru_rules, "fetch_rule_set_sync", record)
    return seen


@pytest.fixture
def fetched(monkeypatch):
    state = {"calls": [], "fail": False}

    async def fake_fetch(tag):
        state["calls"].append(tag)
        if state["fail"]:
            raise ConnectionError("источник недоступен")
        return b"FRESH"

    monkeypatch.setattr(ru_rules, "fetch_rule_set", fake_fetch, raising=False)
    return state


@pytest.fixture
async def client(tmp_path, fetched):
    web = SubscriptionWeb(_cfg(), lambda _t: None, rules_dir=str(tmp_path / "rules"))  # fmt: skip
    cl = TestClient(TestServer(web._app()))
    await cl.start_server()
    yield cl, web
    await cl.close()


@pytest.mark.parametrize(
    "tag, filename", [("ru-blocked", "russia_inside.srs"), ("ru-inside", "russia_outside.srs")]
)
def test_ruleset_sources_map_github_releases(tag, filename):
    assert ru_rules.RULESET_SOURCES[tag] == (
        "https://github.com/itdoginfo/allow-domains/releases/latest/download/" + filename
    )


@pytest.mark.parametrize("tag", ru_rules.SRS_TAGS)
async def test_fetch_uses_ruleset_source(tag, seen_sync):
    await ru_rules.fetch_rule_set(tag)
    assert seen_sync == [ru_rules.RULESET_SOURCES[tag]]


async def test_serve_saved_copy_without_source(tmp_path, fetched):
    ru_rules.save_rule_set(tmp_path, "ru-blocked", b"SAVED")
    assert await ru_rules.serve_rule_set(tmp_path, "ru-blocked") == b"SAVED"
    assert fetched["calls"] == []


async def test_serve_without_copy_fetches_once_and_saves(tmp_path, fetched):
    assert await ru_rules.serve_rule_set(tmp_path, "ru-inside") == b"FRESH"
    assert fetched["calls"] == ["ru-inside"]
    assert ru_rules.saved_rule_set(tmp_path, "ru-inside") == b"FRESH"


def test_cidr_rules_version_int_and_single_rule():
    rules = ru_rules.cidr_rules()
    version = rules["version"]
    assert isinstance(version, int) and not isinstance(version, bool)
    assert version == 1
    assert len(rules["rules"]) == 1
    with resources.files("sa_home_bot.reality").joinpath("ru_cidrs.txt").open() as data:
        lines = [line.strip() for line in data if line.strip()]
    assert rules["rules"][0]["ip_cidr"] == lines


async def test_route_cidr_json_version_int_and_single_rule(client):
    cl, _web = client
    resp = await cl.get("/rules/ru-cidr.json")
    assert resp.status == 200
    body = await resp.json()
    assert body["version"] == 1
    assert len(body["rules"]) == 1


async def test_route_serves_saved_copy_without_source(client, fetched):
    cl, web = client
    ru_rules.save_rule_set(web._rules_dir, "ru-blocked", b"KEEP")
    fetched["fail"] = True
    resp = await cl.get("/rules/ru-blocked.srs")
    assert resp.status == 200
    assert await resp.read() == b"KEEP"
    assert fetched["calls"] == []


def test_default_rules_dir_is_absolute():
    web = SubscriptionWeb(_cfg(), lambda _t: None)
    assert web._rules_dir.is_absolute()
