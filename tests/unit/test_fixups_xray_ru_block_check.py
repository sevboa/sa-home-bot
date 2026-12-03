from __future__ import annotations

from sa_home_bot.node.fixups import vpn_server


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


def test_full_private_block_config_passes_check():
    config = vpn_server.with_private_block(_server_config("reality-alt", "reality-xhttp"))
    assert vpn_server.xray_blocks_private(config)


def test_private_block_without_ru_rules_fails_check():
    config = vpn_server.with_private_block(_server_config("reality-alt", "reality-xhttp"))
    ru_rules = vpn_server.xray_ru_block_rules(config)
    config["routing"]["rules"] = [r for r in config["routing"]["rules"] if r not in ru_rules]
    assert not vpn_server.xray_blocks_private(config)


def test_config_without_blocks_fails_check():
    assert not vpn_server.xray_blocks_private(_server_config("reality-alt"))
