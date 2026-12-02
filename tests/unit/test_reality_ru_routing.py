from __future__ import annotations

import json

import pytest

from sa_home_bot.reality.client_config import (
    RealityParams,
    render_singbox_config,
    render_singbox_multi,
)
from sa_home_bot.reality.routing import DIRECT_SUFFIXES

PARAMS = RealityParams(
    endpoint_host="203.0.113.7",
    port=8443,
    server_public_key="PUBKEYbase64url",
    short_id="0123456789abcdef",
    sni="www.google.com",
)
UUID = "11111111-2222-3333-4444-555555555555"
BASE = "https://sub.example.com:9443"

TLD_TAG = "ru-tld"
TLD_SUFFIXES = ["ru", "xn--p1ai", "su"]
REMOTE_TAGS = ("ru-blocked", "ru-inside", "ru-cidr")


def _config(**kw) -> dict:
    return json.loads(render_singbox_config(PARAMS, UUID, **kw))


def _rule_set_tags(rule: dict) -> list[str]:
    return list(rule.get("rule_set") or [])


def _tag_order(rules: list[dict]) -> dict[str, int]:
    order: dict[str, int] = {}
    for i, rule in enumerate(rules):
        for tag in _rule_set_tags(rule):
            order.setdefault(tag, i)
    return order


def _rule_sets(cfg: dict) -> dict[str, dict]:
    return {rs["tag"]: rs for rs in cfg["route"]["rule_set"]}


def test_route_rules_order_direct_manual_then_tld_then_cidr_before_blocked() -> None:
    order = _tag_order(_config(ruleset_base_url=BASE)["route"]["rules"])
    assert (
        order["ru-direct-manual"]
        < order[TLD_TAG]
        < order["ru-cidr"]
        < order["ru-blocked"]
        < order["ru-inside"]
    )


@pytest.mark.parametrize(
    ("tag", "outbound"),
    [
        ("ru-direct-manual", "direct"),
        (TLD_TAG, "direct"),
        ("ru-cidr", "direct"),
        ("ru-blocked", "proxy"),
        ("ru-inside", "direct"),
    ],
)
def test_route_rule_outbound_matches_intent(tag: str, outbound: str) -> None:
    cfg = _config(ruleset_base_url=BASE)
    by_tag = {tag: rule for rule in cfg["route"]["rules"] for tag in _rule_set_tags(rule)}
    assert by_tag[tag]["outbound"] == outbound
    assert cfg["route"]["final"] == "proxy"


def test_dns_tld_direct_before_blocked_and_no_cidr() -> None:
    dns = _config(ruleset_base_url=BASE)["dns"]
    order = _tag_order(dns["rules"])
    assert order[TLD_TAG] < order["ru-blocked"]
    tld_rule = next(r for r in dns["rules"] if TLD_TAG in _rule_set_tags(r))
    assert tld_rule["server"] == "direct-dns"
    tags = [tag for rule in dns["rules"] for tag in _rule_set_tags(rule)]
    assert "ru-cidr" not in tags
    assert dns["final"] == "direct-dns"


def test_remote_rule_set_urls_start_with_ruleset_base_url() -> None:
    from sa_home_bot.reality.routing import RULESET_PATHS

    assert RULESET_PATHS == {
        "ru-blocked": "/rules/ru-blocked.srs",
        "ru-inside": "/rules/ru-inside.srs",
        "ru-cidr": "/rules/ru-cidr.json",
    }
    text = render_singbox_config(PARAMS, UUID, ruleset_base_url=BASE)
    assert "github.com" not in text
    rule_sets = _rule_sets(json.loads(text))
    for tag in REMOTE_TAGS:
        rs = rule_sets[tag]
        assert rs["type"] == "remote"
        assert rs["url"] == BASE + RULESET_PATHS[tag]
        assert rs["download_detour"] == "direct"
    assert rule_sets["ru-cidr"]["format"] == "json"


def test_inline_tld_ruleset_direct_suffixes() -> None:
    rule_sets = _rule_sets(_config(ruleset_base_url=BASE))
    tld = rule_sets[TLD_TAG]
    assert tld["type"] == "inline"
    assert tld["rules"][0]["domain_suffix"] == TLD_SUFFIXES
    manual = rule_sets["ru-direct-manual"]
    assert manual["rules"][0]["domain_suffix"] == list(DIRECT_SUFFIXES)


def test_all_proxy_config_keeps_only_manual_ruleset() -> None:
    cfg = _config(all_proxy=True)
    tags = {tag for rule in cfg["route"]["rules"] for tag in _rule_set_tags(rule)}
    for tag in (*REMOTE_TAGS, TLD_TAG):
        assert tag not in tags
    assert "ru-direct-manual" in tags
    assert {rs["tag"] for rs in cfg["route"]["rule_set"]} == {"ru-direct-manual"}
    assert cfg["dns"]["final"] == "proxy-dns"


def test_multi_carries_same_route_rules_and_rule_sets() -> None:
    params2 = RealityParams(
        endpoint_host="198.51.100.9",
        port=8443,
        server_public_key="PUB2",
        short_id="fedcba6543210987",
        sni="www.microsoft.com",
    )
    servers = [("Первый", PARAMS, UUID), ("Второй", params2, "aabb-ccdd")]
    multi = json.loads(render_singbox_multi(servers, ruleset_base_url=BASE))
    single = _config(ruleset_base_url=BASE)
    assert multi["route"]["rules"] == single["route"]["rules"]
    assert multi["route"]["rule_set"] == single["route"]["rule_set"]
