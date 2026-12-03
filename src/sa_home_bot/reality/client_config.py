from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from sa_home_bot.reality.routing import (
    DIRECT_SUFFIXES,
    RULESET_PATHS,
    RULESET_UPDATE_INTERVAL,
    TLD_SUFFIXES,
)
from sa_home_bot.vpn.protocol import (
    PROBE_TRANSPORT_AWG_ALT,
    PROBE_TRANSPORT_REALITY_XHTTP,
    TRANSPORT_AWG,
)

_TAG_DIRECT_MANUAL = "ru-direct-manual"
_TAG_BLOCKED = "ru-blocked"
_TAG_INSIDE = "ru-inside"
_TAG_TLD = "ru-tld"
_TAG_CIDR = "ru-cidr"

DEFAULT_FLOW = "xtls-rprx-vision"
CLIENT_FINGERPRINT = "chrome"
XHTTP_SINGBOX_MODE = "packet-up"
XHTTP_SINGBOX_PADDING = "100-1000"


@dataclass(frozen=True)
class RealityParams:
    endpoint_host: str
    port: int
    server_public_key: str
    short_id: str
    sni: str
    flow: str = DEFAULT_FLOW
    fingerprint: str = CLIENT_FINGERPRINT
    network: str = "tcp"
    xhttp_path: str = ""
    xhttp_mode: str = ""

    @classmethod
    def from_config(cls, cfg: Any) -> RealityParams:
        return cls(
            endpoint_host=cfg.endpoint_host,
            port=cfg.port,
            server_public_key=cfg.server_public_key,
            short_id=cfg.short_id,
            sni=cfg.sni,
            flow=cfg.flow,
            fingerprint=getattr(cfg, "fingerprint", CLIENT_FINGERPRINT),
        )

    @classmethod
    def alt_from_config(cls, cfg: Any) -> RealityParams | None:
        alt = getattr(cfg, "alt", None)
        if alt is None:
            return None
        return cls(
            endpoint_host=cfg.endpoint_host,
            port=alt.port,
            server_public_key=cfg.server_public_key,
            short_id=cfg.short_id,
            sni=alt.sni,
            flow=cfg.flow,
            fingerprint=getattr(cfg, "fingerprint", CLIENT_FINGERPRINT),
        )

    @classmethod
    def xhttp_from_config(cls, cfg: Any) -> RealityParams | None:
        xhttp = getattr(cfg, "xhttp", None)
        if xhttp is None:
            return None
        return cls(
            endpoint_host=cfg.endpoint_host,
            port=xhttp.port,
            server_public_key=cfg.server_public_key,
            short_id=cfg.short_id,
            sni=xhttp.sni,
            flow="",
            network="xhttp",
            xhttp_path=xhttp.path,
            xhttp_mode=xhttp.mode,
        )


def short_domain(sni: str) -> str:
    host = sni.strip().lower().removeprefix("www.")
    labels = host.split(".")
    return ".".join(labels[:-1]) if len(labels) > 1 else host


AWG_ENTRY_NAMES = {TRANSPORT_AWG: "AWG 1.0", PROBE_TRANSPORT_AWG_ALT: "AWG 2.0"}


def probe_entry_name(transport: str, sni: str | None = None) -> str:
    if transport in AWG_ENTRY_NAMES:
        return AWG_ENTRY_NAMES[transport]
    kind = "XHTTP" if transport == PROBE_TRANSPORT_REALITY_XHTTP else "Reality"
    domain = short_domain(sni) if sni else ""
    return f"{kind} {domain}" if domain else kind


def _remote_ruleset(tag: str, base: str) -> dict:
    path = RULESET_PATHS[tag]
    return {
        "type": "remote",
        "tag": tag,
        "format": "json" if path.endswith(".json") else "binary",
        "url": base + path,
        "download_detour": "direct",
        "update_interval": RULESET_UPDATE_INTERVAL,
    }


def _inline_direct_ruleset() -> dict:
    return {
        "type": "inline",
        "tag": _TAG_DIRECT_MANUAL,
        "rules": [{"domain_suffix": list(DIRECT_SUFFIXES)}],
    }


def _inline_tld_ruleset() -> dict:
    return {
        "type": "inline",
        "tag": _TAG_TLD,
        "rules": [{"domain_suffix": list(TLD_SUFFIXES)}],
    }


def _singbox_config(
    params: RealityParams,
    client_uuid: str,
    *,
    all_proxy: bool,
    ruleset_base_url: str = "",
) -> dict:
    proxy_out = {
        "type": "vless",
        "tag": "proxy",
        "server": params.endpoint_host,
        "server_port": int(params.port),
        "uuid": client_uuid,
        "tls": {
            "enabled": True,
            "server_name": params.sni,
            "utls": {"enabled": True, "fingerprint": params.fingerprint},
            "reality": {
                "enabled": True,
                "public_key": params.server_public_key,
                "short_id": params.short_id,
            },
        },
    }

    if params.network == "xhttp":
        proxy_out["transport"] = {
            "type": "xhttp",
            "path": params.xhttp_path,
            "mode": XHTTP_SINGBOX_MODE,
            "x_padding_bytes": XHTTP_SINGBOX_PADDING,
        }
    else:
        proxy_out["flow"] = params.flow

    rule_sets: list[dict] = [_inline_direct_ruleset()]
    if not all_proxy:
        rule_sets.append(_inline_tld_ruleset())
        if ruleset_base_url:
            rule_sets.append(_remote_ruleset(_TAG_CIDR, ruleset_base_url))
            rule_sets.append(_remote_ruleset(_TAG_BLOCKED, ruleset_base_url))
            rule_sets.append(_remote_ruleset(_TAG_INSIDE, ruleset_base_url))

    dns_rules: list[dict] = [{"rule_set": [_TAG_DIRECT_MANUAL], "server": "direct-dns"}]
    if not all_proxy:
        dns_rules.append({"rule_set": [_TAG_TLD], "server": "direct-dns"})
        if ruleset_base_url:
            dns_rules.append({"rule_set": [_TAG_BLOCKED], "server": "proxy-dns"})
            dns_rules.append({"rule_set": [_TAG_INSIDE], "server": "direct-dns"})
    dns_final = "proxy-dns" if all_proxy else "direct-dns"

    route_rules: list[dict] = [
        {"action": "sniff"},
        {"protocol": "dns", "action": "hijack-dns"},
        {"ip_is_private": True, "outbound": "direct"},
        {"rule_set": [_TAG_DIRECT_MANUAL], "outbound": "direct"},
    ]
    if not all_proxy:
        route_rules.append({"rule_set": [_TAG_TLD], "outbound": "direct"})
        if ruleset_base_url:
            route_rules.append({"rule_set": [_TAG_CIDR], "outbound": "direct"})
            route_rules.append({"rule_set": [_TAG_BLOCKED], "outbound": "proxy"})
            route_rules.append({"rule_set": [_TAG_INSIDE], "outbound": "direct"})

    config = {
        "log": {"level": "warn", "timestamp": True},
        "dns": {
            "servers": [
                {
                    "tag": "proxy-dns",
                    "address": "https://1.1.1.1/dns-query",
                    "detour": "proxy",
                },
                {
                    "tag": "direct-dns",
                    "address": "https://common.dot.dns.yandex.net/dns-query",
                    "address_resolver": "bootstrap-dns",
                    "detour": "direct",
                },
                {"tag": "bootstrap-dns", "address": "77.88.8.8", "detour": "direct"},
            ],
            "rules": dns_rules,
            "final": dns_final,
            "strategy": "prefer_ipv4",
        },
        "inbounds": [
            {
                "type": "tun",
                "tag": "tun-in",
                "address": ["172.19.0.1/28"],
                "auto_route": True,
                "strict_route": True,
                "stack": "mixed",
                "mtu": 1400,
            }
        ],
        "outbounds": [
            proxy_out,
            {"type": "direct", "tag": "direct"},
        ],
        "route": {
            "rules": route_rules,
            "rule_set": rule_sets,
            "final": "proxy",
            "auto_detect_interface": True,
        },
    }
    return config


def _dump_singbox(config: dict) -> str:
    return json.dumps(config, indent=2, ensure_ascii=False) + "\n"


def render_singbox_config(
    params: RealityParams,
    client_uuid: str,
    *,
    all_proxy: bool = False,
    ruleset_base_url: str = "",
) -> str:
    return _dump_singbox(
        _singbox_config(
            params, client_uuid, all_proxy=all_proxy, ruleset_base_url=ruleset_base_url
        )
    )


def render_vless_url(params: RealityParams, client_uuid: str, label: str) -> str:
    entries: list[tuple[str, str]] = [
        ("encryption", "none"),
        ("flow", params.flow),
        ("security", "reality"),
        ("sni", params.sni),
        ("fp", params.fingerprint),
        ("pbk", params.server_public_key),
        ("sid", params.short_id),
        ("type", params.network),
    ]
    if params.network == "xhttp":
        entries.append(("path", quote(params.xhttp_path, safe="")))
        entries.append(("mode", params.xhttp_mode))
    query = "&".join(f"{k}={v}" for k, v in entries if v)
    return (
        f"vless://{client_uuid}@{params.endpoint_host}:{int(params.port)}"
        f"?{query}#{quote(label, safe='')}"
    )


def parse_vless_url(url: str) -> tuple[RealityParams, str]:
    parsed = urlsplit(url)
    if parsed.scheme != "vless":
        raise ValueError(f"не vless:// ссылка: {url!r}")
    client_uuid = parsed.username
    if not client_uuid:
        raise ValueError("vless:// без uuid перед @")
    host = parsed.hostname
    port = parsed.port
    if host is None or port is None:
        raise ValueError("vless:// без host:port")
    query = parse_qs(parsed.query)

    def _param(name: str, *, default: str | None = None) -> str:
        values = query.get(name)
        if values:
            return values[0]
        if default is not None:
            return default
        raise ValueError(f"vless:// без обязательного параметра {name}")

    network = _param("type", default="tcp")
    params = RealityParams(
        endpoint_host=host,
        port=port,
        server_public_key=_param("pbk"),
        short_id=_param("sid"),
        sni=_param("sni"),
        flow=_param("flow", default="" if network == "xhttp" else DEFAULT_FLOW),
        fingerprint=_param("fp", default=CLIENT_FINGERPRINT),
        network=network,
        xhttp_path=unquote(_param("path", default="")),
        xhttp_mode=_param("mode", default=""),
    )
    return params, client_uuid


def render_deep_link(vless_url: str) -> str:
    return f"hiddify://import/{vless_url}"


def render_singbox_multi(
    servers: list[tuple[str, RealityParams, str]],
    *,
    all_proxy: bool = False,
    endpoints: list[dict] | None = None,
    default_outbound: str | None = None,
    ruleset_base_url: str = "",
) -> str:
    if not servers:
        raise ValueError("нужна хотя бы одна страна")
    _first_name, first_params, first_uuid = servers[0]
    config = _singbox_config(
        first_params, first_uuid, all_proxy=all_proxy, ruleset_base_url=ruleset_base_url
    )
    outbounds: list[dict] = []
    for name, params, client_uuid in servers:
        single = _singbox_config(params, client_uuid, all_proxy=all_proxy)
        outbounds.append({**single["outbounds"][0], "tag": name})
    names = [o["tag"] for o in outbounds] + [e["tag"] for e in endpoints or []]
    outbounds.append(
        {
            "type": "urltest",
            "tag": "auto",
            "outbounds": names,
            "url": "https://www.gstatic.com/generate_204",
            "interval": "3m",
            "tolerance": 100,
        }
    )
    selector = {
        "type": "selector",
        "tag": "proxy",
        "outbounds": ["auto", *names],
        "default": "auto",
    }
    if default_outbound is not None:
        selector["default"] = default_outbound
        selector["outbounds"] = ["auto", default_outbound] + [
            name for name in names if name != default_outbound
        ]
    outbounds.append(selector)
    outbounds.append({"type": "direct", "tag": "direct"})
    config["outbounds"] = outbounds
    if endpoints:
        config["endpoints"] = endpoints
    return _dump_singbox(config)
