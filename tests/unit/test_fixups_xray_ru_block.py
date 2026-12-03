from __future__ import annotations

from pathlib import Path

import sa_home_bot.reality
from sa_home_bot.config import RealityTransportConfig
from sa_home_bot.node.fixups import vpn_server
from sa_home_bot.reality.routing import DIRECT_SUFFIXES, TLD_SUFFIXES
from tests.unit.fixups_world import make_settings


def _server_config(*extra_tags: str) -> dict:
    inbounds = [{"tag": "reality-in", "port": 8443}, {"tag": "api-in", "port": 10085}]
    inbounds += [{"tag": tag, "port": 2000 + i} for i, tag in enumerate(extra_tags)]
    return {
        "inbounds": inbounds,
        "outbounds": [
            {"tag": "direct", "protocol": "freedom"},
            {"tag": "block", "protocol": "blackhole"},
        ],
        "routing": {
            "rules": [{"type": "field", "inboundTag": ["api-in"], "outboundTag": "api"}]
        },
    }


def _settings():
    s = make_settings(["vpn"])
    s.vpn.reality = RealityTransportConfig(
        endpoint_host="1.2.3.4",
        port=8443,
        server_public_key="pub",
        short_id="sid",
        sni="www.google.com",
        api_addr="127.0.0.1:10085",
    )
    return s


CLIENT_TAGS = ["reality-alt", "reality-in", "reality-xhttp"]
CIDR_PATH = Path(sa_home_bot.reality.__file__).parent / "ru_cidrs.txt"
RU_CIDRS = CIDR_PATH.read_text().splitlines()
RU_DOMAINS = {f"domain:{s}" for s in TLD_SUFFIXES} | {f"domain:{s}" for s in DIRECT_SUFFIXES}


def _ru_rule(rules: list[dict], needle: str) -> dict:
    found = [r for r in rules if needle in r.get("domain", []) or needle in r.get("ip", [])]
    assert len(found) == 1
    return found[0]


def test_xray_ru_block_rules_domains():
    rules = vpn_server.xray_ru_block_rules(_server_config("reality-alt", "reality-xhttp"))
    domain_rule = _ru_rule(rules, "domain:ru")
    assert set(domain_rule["domain"]) == RU_DOMAINS


def test_xray_ru_block_rules_ips():
    rules = vpn_server.xray_ru_block_rules(_server_config("reality-alt", "reality-xhttp"))
    ip_rule = _ru_rule(rules, "2.56.24.0/22")
    assert set(ip_rule["ip"]) == set(RU_CIDRS)


def test_xray_ru_block_rules_target_only_client_inbounds():
    rules = vpn_server.xray_ru_block_rules(_server_config("reality-alt", "reality-xhttp"))
    for rule in rules:
        assert sorted(rule["inboundTag"]) == CLIENT_TAGS
        assert rule["outboundTag"] == "block"


def test_xray_ru_block_rules_skip_warp_probe():
    rules = vpn_server.xray_ru_block_rules(_server_config("warp-probe"))
    for rule in rules:
        assert sorted(rule["inboundTag"]) == ["reality-in"]


def test_with_private_block_includes_ru_rules():
    config = vpn_server.with_private_block(_server_config("reality-alt", "reality-xhttp"))
    routing = config["routing"]["rules"]
    for rule in vpn_server.xray_ru_block_rules(config):
        assert rule in routing


def test_with_private_block_ru_domains_content():
    config = vpn_server.with_private_block(_server_config("reality-alt", "reality-xhttp"))
    domain_rule = _ru_rule(config["routing"]["rules"], "domain:ru")
    assert set(domain_rule["domain"]) == RU_DOMAINS


def test_with_private_block_ru_ips_content():
    config = vpn_server.with_private_block(_server_config("reality-alt", "reality-xhttp"))
    ip_rule = _ru_rule(config["routing"]["rules"], "2.56.24.0/22")
    assert set(ip_rule["ip"]) == set(RU_CIDRS)


def test_xray_blocks_private_ignores_ru_rules():
    assert not vpn_server.xray_blocks_private(_server_config("reality-alt"))


