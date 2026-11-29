from __future__ import annotations

import hashlib
import html
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo

from sa_home_bot.bot import vpn_format
from sa_home_bot.domain import vpn_check
from sa_home_bot.vpn import protocol as vpn_protocol

REALITY = vpn_protocol.TRANSPORT_REALITY
AWG = vpn_protocol.TRANSPORT_AWG
TRANSPORT_ORDER = (AWG, REALITY)
TRANSPORT_NAME = {REALITY: "VLESS · Hiddify", AWG: "AmneziaVPN"}
TECHNICAL_TRANSPORT_NAME = {AWG: "AmneziaVPN", REALITY: "VLESS (Reality)"}
AWG_LEGACY_TRANSPORT_NAME = "AmneziaVPN (версия 1)"
AWG_TECH_NAME = "AmneziaWG"
PAGE_REISSUE_BUTTON = "🔄 Перевыпустить"
PAGE_CARD_BUTTON = "📶 Настройки на странице"
REISSUE_BUTTON = "🔄 Перевыпустить ключи"


@dataclass(frozen=True)
class Country:
    node: str
    label: str

    @property
    def flag(self) -> str:
        return vpn_protocol.country_flag(self.label)

    @property
    def name(self) -> str:
        flag = self.flag
        text = self.label.replace(flag, "", 1).strip() if flag else self.label.strip()
        return text or self.node

    @property
    def short(self) -> str:
        return self.flag or self.name


@dataclass(frozen=True)
class Connection:
    node: str
    transport: str
    status: str
    last_handshake_at: str | None
    created_at: str | None
    broken: bool
    used_bytes: int
    issued: bool = True
    awg_legacy: bool = False

    @property
    def never_connected(self) -> bool:
        return self.issued and not self.last_handshake_at


@dataclass
class Device:
    label: str
    connections: list[Connection] = field(default_factory=list)
    traffic_by_node: dict[str, int] = field(default_factory=dict)
    first_created_at: str = ""

    @property
    def key(self) -> str:
        return device_key(self.label)

    @property
    def used_bytes(self) -> int:
        return sum(self.traffic_by_node.values())

    @property
    def issued(self) -> list[Connection]:
        return [c for c in self.connections if c.issued]

    @property
    def last_handshake_at(self) -> str | None:
        stamps = [c.last_handshake_at for c in self.issued if c.last_handshake_at]
        return max(stamps) if stamps else None

    @property
    def never_connected(self) -> bool:
        return not self.last_handshake_at

    def broken_nodes(self) -> list[str]:
        seen: list[str] = []
        for conn in self.issued:
            if conn.broken and conn.node not in seen:
                seen.append(conn.node)
        return seen

    def legacy_awg_nodes(self) -> list[str]:
        seen: list[str] = []
        for conn in self.issued:
            if conn.awg_legacy and conn.transport == AWG and conn.node not in seen:
                seen.append(conn.node)
        return seen

    def broken_in(self, node: str) -> list[Connection]:
        return [c for c in self.issued if c.broken and c.node == node]

    def connection(self, node: str, transport: str) -> Connection | None:
        for conn in self.issued:
            if conn.node == node and conn.transport == transport:
                return conn
        return None


def device_key(label: str) -> str:
    return hashlib.sha1(label.encode("utf-8")).hexdigest()[:8]


def find_device(devices: list[Device], key: str) -> Device | None:
    return next((d for d in devices if d.key == key), None)


def countries_of(servers: list[dict]) -> dict[str, Country]:
    return {
        s["node"]: Country(node=s["node"], label=s.get("label") or s["node"])
        for s in servers
        if s.get("node")
    }


def sorted_transports(transports: list[str]) -> list[str]:
    known = [t for t in TRANSPORT_ORDER if t in transports]
    return known + [t for t in transports if t not in TRANSPORT_ORDER]


def _entries(server: dict) -> list[dict]:
    usage = server.get("device_usage")
    if usage is not None:
        return usage
    by_label: dict[str, dict] = {}
    for dev in server.get("devices") or []:
        entry = by_label.setdefault(
            dev["device_label"], {"device_label": dev["device_label"], "connections": []}
        )
        entry["connections"].append(
            {
                "transport": dev.get("transport") or AWG,
                "status": dev.get("status") or "active",
                "last_handshake_at": dev.get("last_handshake_at"),
                "created_at": dev.get("created_at"),
                "broken": bool(dev.get("broken")),
                "awg_legacy": bool(dev.get("awg_legacy")),
                "used_bytes": 0,
            }
        )
    return list(by_label.values())


def build_devices(servers: list[dict]) -> list[Device]:
    by_label: dict[str, Device] = {}
    for server in servers:
        node = server.get("node")
        if not node:
            continue
        for entry in _entries(server):
            label = entry["device_label"]
            dev = by_label.setdefault(label, Device(label=label))
            dev.traffic_by_node[node] = int(entry.get("used_bytes") or 0)
            for conn in entry.get("connections") or []:
                created = conn.get("created_at")
                dev.connections.append(
                    Connection(
                        node=node,
                        transport=conn.get("transport") or AWG,
                        status=conn.get("status") or "active",
                        last_handshake_at=conn.get("last_handshake_at"),
                        created_at=created,
                        broken=bool(conn.get("broken")),
                        used_bytes=int(conn.get("used_bytes") or 0),
                        awg_legacy=bool(conn.get("awg_legacy")),
                    )
                )
                if created and (not dev.first_created_at or created < dev.first_created_at):
                    dev.first_created_at = created
    order = {s["node"]: i for i, s in enumerate(servers) if s.get("node")}
    for dev in by_label.values():
        dev.connections.sort(
            key=lambda c: (
                order.get(c.node, 99),
                sorted_transports([AWG, REALITY, c.transport]).index(c.transport),
            )
        )
    return sorted(by_label.values(), key=lambda d: (d.first_created_at or "~", d.label))


def card_rows(device: Device, servers: list[dict]) -> list[Connection]:
    rows: list[Connection] = []
    for server in servers:
        node = server.get("node")
        if not node:
            continue
        transports = sorted_transports(list(server.get("transports") or []))
        have = {c.transport for c in device.issued if c.node == node}
        for transport in sorted_transports(list({*transports, *have})):
            conn = device.connection(node, transport)
            if conn is None:
                conn = Connection(
                    node=node,
                    transport=transport,
                    status="none",
                    last_handshake_at=None,
                    created_at=None,
                    broken=False,
                    used_bytes=0,
                    issued=False,
                )
            rows.append(conn)
    return rows


def server_health(server: dict) -> str | None:
    rows = [r for r in (server.get("check") or []) if r.get("status")]
    if not rows:
        return None
    reality = [r["status"] for r in rows if r.get("transport") == REALITY]
    statuses = reality or [r["status"] for r in rows]
    return vpn_check.rollup_status(statuses)


_STATUS_OK = "✅ работает"
_STATUS_BAD = "⚠️ может не работать"
_FALLBACK_LINE = "Если одна страна не работает — выберите другую."


def transport_health(server: dict, transport: str) -> str | None:
    statuses = [
        r["status"]
        for r in (server.get("check") or [])
        if r.get("status") and r.get("transport") == transport
    ]
    return vpn_check.rollup_status(statuses) if statuses else None


def home_summary(servers: list[dict], *, now: datetime | None = None) -> list[str]:
    now = now or datetime.now(UTC)
    reset = vpn_format.next_reset_phrase(now)
    multi = len(servers) > 1
    lines: list[str] = []
    statuses: list[str | None] = []
    for server in servers:
        country = Country(server.get("node") or "?", server.get("label") or "")
        health = server_health(server)
        statuses.append(health)
        titled = health is not None
        prefix = f"{html.escape(country.label)}: " if multi and country.label and not titled else ""
        if titled:
            mark = _STATUS_OK if health == vpn_check.OK else _STATUS_BAD
            lines.append(f"{html.escape(country.label or country.name)} — {mark}")
        if server.get("blocked"):
            lines.append(f"⛔️ {prefix}лимит исчерпан — связь приостановлена до {reset}.")
            continue
        remaining = int(server.get("remaining_bytes") or 0)
        limit = int(server.get("limit_bytes") or 0)
        verb = "осталось" if prefix or (titled and multi) else "Осталось"
        lines.append(
            f"{prefix}{verb} {vpn_format.format_gb_short(remaining)} ГБ "
            f"из {vpn_format.bytes_to_gb(limit):.0f} до {reset}."
        )
    known = [h for h in statuses if h is not None]
    if any(h != vpn_check.OK for h in known) and any(h == vpn_check.OK for h in known):
        lines += ["", _FALLBACK_LINE]
    return lines


def home_text(
    servers: list[dict], *, unavailable: list[dict] | None = None, now: datetime | None = None
) -> str:
    lines = ["📶 <b>VPN</b>", ""]
    lines.extend(home_summary(servers, now=now))
    for server in unavailable or []:
        name = html.escape(server.get("label") or server.get("node") or "?")
        lines.append(f"🔌 {name}: сервер недоступен")
    return "\n".join(lines)


def conn_status(conn: Connection, *, tz: tzinfo | None = None) -> str:
    if not conn.issued:
        return "не выдано"
    if conn.broken:
        return "🔧 сервер его не помнит"
    if conn.never_connected:
        return "ещё не подключалось"
    return f"на связи {vpn_format.format_stamp(conn.last_handshake_at, tz=tz)}"


def list_text(devices: list[Device], *, tz: tzinfo | None = None) -> str:
    lines = ["⚙️ <b>Мои устройства</b>", ""]
    if not devices:
        lines.append("Устройств пока нет.")
    for dev in devices:
        name = html.escape(dev.label)
        if dev.never_connected:
            tail = "ещё не подключалось"
        else:
            traffic = vpn_format.format_gb(dev.used_bytes)
            tail = f"{traffic}, на связи {vpn_format.format_stamp(dev.last_handshake_at, tz=tz)}"
        flag = " 🔧" if dev.broken_nodes() else ""
        lines.append(f"{name} — {tail}{flag}")
    return "\n".join(lines)


def legacy_awg_country_names(device: Device, countries: dict[str, Country]) -> str:
    names = []
    for node in device.legacy_awg_nodes():
        country = countries.get(node)
        names.append(country.label if country else node)
    return ", ".join(html.escape(name) for name in names)


def legacy_awg_hint(device: Device, countries: dict[str, Country], has_page: bool) -> list[str]:
    awg = TRANSPORT_NAME[AWG]
    if has_page:
        step = (
            f"2. Нажмите «{PAGE_CARD_BUTTON}», перейдите по ссылке и перевыпустите "
            f"все ключи {awg} («{PAGE_REISSUE_BUTTON}»), добавьте новые ключи в приложение."
        )
    else:
        step = (
            f"2. Нажмите «{REISSUE_BUTTON}» ниже и выберите все ключи {awg}, "
            "добавьте новые ключи в приложение."
        )
    return [
        f"⚠️ {awg} ({legacy_awg_country_names(device, countries)}) "
        f"работает на старой версии {AWG_TECH_NAME} — её легче заблокировать.",
        "Чтобы перейти на версию 2:",
        f"1. Обновите приложение {awg}.",
        step,
        f"3. Когда убедитесь, что новое подключение работает, удалите старое в приложении {awg}.",
        "Если перевыпуск выдаёт ошибку — включите Hiddify и попробуйте ещё раз.",
    ]


def card_text(
    device: Device,
    servers: list[dict],
    *,
    now: datetime | None = None,
    tz: tzinfo | None = None,
    has_page: bool = False,
    link: str | None = None,
) -> str:
    now = now or datetime.now(UTC)
    countries = countries_of(servers)
    lines = [f"<b>{html.escape(device.label)}</b> · {vpn_format.month_name(now)}", "", "Трафик:"]
    for node, country in countries.items():
        if node in device.traffic_by_node or any(c.node == node for c in device.issued):
            lines.append(
                f"{html.escape(country.label)} — "
                f"{vpn_format.format_gb(device.traffic_by_node.get(node, 0))}"
            )
    lines += ["", "Подключения:"]
    by_node = {s.get("node"): s for s in servers}
    for conn in card_rows(device, servers):
        country = countries.get(conn.node)
        where = country.short if country else conn.node
        name = TRANSPORT_NAME.get(conn.transport, conn.transport)
        if conn.transport == AWG and conn.awg_legacy:
            name = AWG_LEGACY_TRANSPORT_NAME
        tail = ""
        server = by_node.get(conn.node)
        if server is not None and transport_health(server, conn.transport) not in (
            None,
            vpn_check.OK,
        ):
            tail = " · ⚠️ сервер сейчас может не работать"
        lines.append(f"{where} {name} — {conn_status(conn, tz=tz)}{tail}")
    if link:
        lines += ["", f"🔗 {html.escape(link)}"]
    if device.legacy_awg_nodes():
        lines.append("")
        lines.extend(legacy_awg_hint(device, countries, has_page))
    return "\n".join(lines)


def delete_text(device: Device) -> str:
    return (
        f"🗑 Удалить <b>{html.escape(device.label)}</b>?\n"
        "Его ключи во всех странах перестанут работать."
    )
