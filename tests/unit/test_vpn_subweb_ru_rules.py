from __future__ import annotations

from importlib import resources

import pytest
from aiohttp.test_utils import TestClient, TestServer

from sa_home_bot.config import VpnConfig
from sa_home_bot.vpn.subweb import SubscriptionWeb


def _cfg(**over) -> VpnConfig:
    return VpnConfig(sub_port=18444, sub_bind="127.0.0.1", endpoint_host="198.51.100.1", **over)


@pytest.fixture
def fetched(monkeypatch):
    from sa_home_bot.vpn import ru_rules

    state = {"served": {}, "calls": [], "fail": False}

    async def fake_fetch(tag: str) -> bytes:
        state["calls"].append(tag)
        if state["fail"]:
            raise ConnectionError("источник недоступен")
        return state["served"][tag]

    monkeypatch.setattr(ru_rules, "fetch_rule_set", fake_fetch, raising=False)
    return state


@pytest.fixture
async def client(tmp_path, fetched):
    web = SubscriptionWeb(
        _cfg(), lambda _t: None, rules_dir=str(tmp_path / "rules")
    )  # fmt: skip
    cl = TestClient(TestServer(web._app()))
    await cl.start_server()
    yield cl, web
    await cl.close()


async def test_rule_set_routes_serve_fetched_bytes(client, fetched):
    cl, _web = client
    fetched["served"].update({"ru-blocked": b"RB-SRS", "ru-inside": b"RI-SRS"})
    for tag, payload in (("ru-blocked", b"RB-SRS"), ("ru-inside", b"RI-SRS")):
        resp = await cl.get(f"/rules/{tag}.srs")
        assert resp.status == 200
        assert await resp.read() == payload
        assert resp.headers["content-type"].startswith("application/octet-stream")
    assert fetched["calls"] == ["ru-blocked", "ru-inside"]


async def test_ru_cidr_json_contains_exactly_data_file_cidrs(client, fetched):
    cl, _web = client
    resp = await cl.get("/rules/ru-cidr.json")
    assert resp.status == 200
    assert resp.headers["content-type"].startswith("application/json")
    rules = (await resp.json())["rules"]
    flat = [c for r in rules for c in r["ip_cidr"]]
    with resources.files("sa_home_bot.reality").joinpath("ru_cidrs.txt").open() as data:
        lines = [line.strip() for line in data if line.strip()]
    assert flat == lines


async def test_down_source_serves_last_saved_copy(client, fetched):
    cl, _web = client
    fetched["served"]["ru-blocked"] = b"OLD"
    assert (await cl.get("/rules/ru-blocked.srs")).status == 200
    fetched["fail"] = True
    resp = await cl.get("/rules/ru-blocked.srs")
    assert resp.status == 200
    assert await resp.read() == b"OLD"


async def test_saved_copy_survives_web_restart(tmp_path, fetched):
    fetched["served"]["ru-inside"] = b"KEEP"
    web = SubscriptionWeb(_cfg(), lambda _t: None, rules_dir=str(tmp_path / "rules"))
    cl = TestClient(TestServer(web._app()))
    await cl.start_server()
    assert (await cl.get("/rules/ru-inside.srs")).status == 200
    await cl.close()
    fetched["fail"] = True
    web2 = SubscriptionWeb(_cfg(), lambda _t: None, rules_dir=str(tmp_path / "rules"))
    cl2 = TestClient(TestServer(web2._app()))
    await cl2.start_server()
    resp = await cl2.get("/rules/ru-inside.srs")
    assert resp.status == 200
    assert await resp.read() == b"KEEP"
    await cl2.close()


async def test_unknown_tag_is_404(client):
    cl, _web = client
    for path in ("/rules/ru-cidr.srs", "/rules/ru-blocked.json", "/rules/unknown", "/rules"):
        resp = await cl.get(path)
        assert resp.status == 404
        assert await resp.text() == "Not found\n"
