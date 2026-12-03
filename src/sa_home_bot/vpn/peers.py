from __future__ import annotations

import ipaddress
import uuid as uuidlib
from datetime import datetime, timedelta
from typing import Any

from sa_home_bot.proto.messages import (
    ERR_BAD_REQUEST,
    ProtoError,
)
from sa_home_bot.reality.client_config import (
    render_deep_link,
    render_singbox_config,
    render_vless_url,
)
from sa_home_bot.utils.clock import utc_now
from sa_home_bot.vpn import awg_conf, qr
from sa_home_bot.vpn.protocol import (
    EVENT_VPN_PEER_ISSUED,
    PROBE_CHAT_ID,
    PROBE_LABEL_PREFIX,
    PURPOSE_APP,
    TRANSPORT_AWG,
    TRANSPORT_REALITY,
    TRANSPORTS,
    country_flag,
)
from sa_home_bot.vpn.service_common import (
    MAX_DEVICE_LABEL_LEN,
    _allocate_address,
    _random_device_label,
    _reality_email,
    log,
)
from sa_home_bot.vpn.subweb import public_host as sub_public_host

STATUS_RETIRING = "retiring"
RETIRE_AFTER = timedelta(days=3)


class PeersMixin:
    def _ruleset_base(self) -> str:
        cfg = self._cfg
        if getattr(cfg, "sub_port", 0) <= 0:
            return ""
        return f"https://{sub_public_host(cfg)}:{cfg.sub_port}"

    async def _server_public_key(self) -> str:
        if self._server_pubkey is None:
            self._server_pubkey = await self._backend.server_public_key()
        return self._server_pubkey

    def _awg_alt_for(self, chat_id: int) -> bool:
        return self._cfg.awg_alt is not None and chat_id != PROBE_CHAT_ID

    def _is_legacy_awg(self, chat_id: int, transport: str, address: str) -> bool:
        if transport != TRANSPORT_AWG or not self._awg_alt_for(chat_id):
            return False
        subnet = ipaddress.ip_network(self._cfg.awg_alt.subnet, strict=False)
        return ipaddress.ip_interface(address).ip not in subnet

    async def _server_public_key_for_address(self, address: str) -> str:
        if self._cfg.awg_alt is not None and self._backend.is_second(address):
            if self._alt_server_pubkey is None:
                self._alt_server_pubkey = await self._backend.second_server_public_key()
            return self._alt_server_pubkey
        return await self._server_public_key()

    async def _active_addresses(self) -> set[str]:
        cur = await self._db.conn.execute(
            "SELECT address FROM vpn_peers "
            "WHERE status IN ('active', 'retiring') AND transport = ?",
            (TRANSPORT_AWG,),
        )
        return {row["address"] for row in await cur.fetchall()}

    async def _peers_for_chat(self, chat_id: int) -> list[dict[str, Any]]:
        cur = await self._db.conn.execute(
            "SELECT device_label, transport, status, created_at, "
            "last_handshake_at, server, address "
            "FROM vpn_peers WHERE chat_id = ? AND status = 'active' AND purpose = ? "
            "ORDER BY created_at",
            (chat_id, PURPOSE_APP),
        )
        return [
            {
                "device_label": row["device_label"],
                "transport": row["transport"] or TRANSPORT_AWG,
                "status": row["status"],
                "created_at": row["created_at"],
                "last_handshake_at": row["last_handshake_at"],
                "server": row["server"] or self._node,
                "awg_legacy": self._is_legacy_awg(
                    chat_id, row["transport"] or TRANSPORT_AWG, row["address"]
                ),
            }
            for row in await cur.fetchall()
        ]

    async def _mark_broken(
        self, chat_id: int, devices: list[dict[str, Any]], *, withheld: bool
    ) -> list[dict[str, Any]]:
        for device in devices:
            device["broken"] = False
        cur = await self._db.conn.execute(
            "SELECT device_label, transport, public_key, address, server_pubkey "
            "FROM vpn_peers WHERE chat_id = ? AND status = 'active' AND purpose = ?",
            (chat_id, PURPOSE_APP),
        )
        rows = {
            (row["device_label"], row["transport"] or TRANSPORT_AWG): row
            for row in await cur.fetchall()
        }
        live_keys: dict[str, str] = {}
        try:
            live_awg = (
                set((await self._backend.transfer()).keys()) if self._has(TRANSPORT_AWG) else None
            )
            live_r = await self._reality.list_clients() if self._reality_enabled else None
            if self._has(TRANSPORT_AWG):
                for row in rows.values():
                    if (row["transport"] or TRANSPORT_AWG) == TRANSPORT_AWG:
                        live_keys[row["address"]] = await self._server_public_key_for_address(
                            row["address"]
                        )
        except Exception:
            log.warning("vpn: сверка пиров с сервером не удалась", exc_info=True)
            return devices
        for device in devices:
            row = rows.get((device["device_label"], device.get("transport") or TRANSPORT_AWG))
            if row is None:
                continue
            if (row["transport"] or TRANSPORT_AWG) == TRANSPORT_AWG:
                if live_awg is None:
                    continue
                live_key = live_keys.get(row["address"])
                stale_key = bool(row["server_pubkey"] and live_key) and (
                    row["server_pubkey"] != live_key
                )
                missing = not withheld and row["public_key"] not in live_awg
                device["broken"] = bool(stale_key or missing)
            elif live_r is not None and not withheld:
                device["broken"] = row["address"] not in live_r
        return devices

    async def _active_labels(self, chat_id: int) -> set[str]:
        cur = await self._db.conn.execute(
            "SELECT device_label FROM vpn_peers "
            "WHERE chat_id = ? AND status = 'active' AND purpose = ?",
            (chat_id, PURPOSE_APP),
        )
        return {row["device_label"] for row in await cur.fetchall()}

    async def _active_row(self, chat_id: int, label: str, transport: str | None):
        sql = (
            "SELECT id, public_key, address, transport FROM vpn_peers "
            "WHERE chat_id = ? AND device_label = ? AND status = 'active' AND purpose = ?"
        )
        params: list[Any] = [chat_id, label, PURPOSE_APP]
        if transport:
            sql += " AND COALESCE(transport, 'awg') = ?"
            params.append(transport)
        cur = await self._db.conn.execute(sql + " ORDER BY created_at, id", params)
        return await cur.fetchone()

    @staticmethod
    def _optional_transport(args: dict[str, Any]) -> str | None:
        raw = str(args.get("transport") or "").strip().lower()
        if not raw:
            return None
        if raw not in TRANSPORTS:
            raise ProtoError(ERR_BAD_REQUEST, f"неизвестный транспорт {raw!r}")
        return raw

    @staticmethod
    def _device_label(args: dict[str, Any]) -> str:
        return str(args.get("device_label") or "").strip()

    @staticmethod
    def _required_device_label(args: dict[str, Any]) -> str:
        label = PeersMixin._device_label(args)
        if not label:
            raise ProtoError(ERR_BAD_REQUEST, "не указано устройство (device_label)")
        return label

    @property
    def _reality_enabled(self) -> bool:
        return self._reality is not None and self._reality_cfg is not None

    @staticmethod
    def _explicit_label(args: dict[str, Any]) -> str | None:
        label = PeersMixin._device_label(args)
        if not label:
            return None
        if len(label) > MAX_DEVICE_LABEL_LEN or any(ord(c) < 32 for c in label):
            raise ProtoError(
                ERR_BAD_REQUEST,
                f"имя устройства не длиннее {MAX_DEVICE_LABEL_LEN} символов и без управляющих",
            )
        return label

    def _resolve_transport(self, args: dict[str, Any]) -> str:
        raw = str(args.get("transport") or "").strip().lower()
        if raw:
            if raw not in self._transports:
                raise ProtoError(
                    ERR_BAD_REQUEST,
                    f"транспорт {raw!r} на сервере {self._node} недоступен "
                    f"(есть: {', '.join(self._transports) or '—'})",
                )
            return raw
        if len(self._transports) == 1:
            return self._transports[0]
        if not self._transports:
            raise ProtoError(
                ERR_BAD_REQUEST, f"на сервере {self._node} нет ни одного транспорта VPN"
            )
        raise ProtoError(
            ERR_BAD_REQUEST,
            f"сервер {self._node} несёт несколько транспортов "
            f"({', '.join(self._transports)}) — укажите transport",
        )

    async def _issue(
        self,
        args: dict[str, Any],
        *,
        forced_label: str | None = None,
        forced_transport: str | None = None,
    ) -> dict[str, Any]:
        chat_id = self._chat_id(args)
        transport = forced_transport or self._resolve_transport(args)
        await self._require_access(chat_id)
        existing_labels = await self._active_labels(chat_id)
        explicit = None if forced_label else self._explicit_label(args)
        device_label = forced_label or explicit or _random_device_label(existing_labels)
        now = utc_now().isoformat()

        self._sub_cache.clear()
        async with self._issue_lock:
            if explicit is not None and chat_id == PROBE_CHAT_ID:
                await self._supersede_probe_peers(explicit, transport)
            if explicit is not None and await self._active_row(chat_id, explicit, transport):
                raise ProtoError(
                    ERR_BAD_REQUEST,
                    f"устройство «{explicit}» ({transport}) уже выдано — "
                    "для нового ключа используйте перевыпуск",
                )
            artifacts = await self._issue_locked(
                chat_id, device_label, transport, now, probe_alt=bool(args.get("awg_alt"))
            )

        await self._emit(
            EVENT_VPN_PEER_ISSUED,
            {
                "chat_id": chat_id,
                "device_label": device_label,
                "transport": transport,
                **self._where(),
            },
        )
        return {
            **artifacts,
            "transport": transport,
            "device_label": device_label,
            "location": self._cfg.location,
            "prior_device_count": len(existing_labels),
        }

    async def _supersede_probe_peers(self, label: str, transport: str) -> None:
        cur = await self._db.conn.execute(
            "SELECT public_key, address, transport FROM vpn_peers "
            "WHERE chat_id = ? AND device_label = ? AND status = 'active' AND purpose = ? "
            "AND COALESCE(transport, 'awg') = ?",
            (PROBE_CHAT_ID, label, PURPOSE_APP, transport),
        )
        await self._revoke_probe_rows(await cur.fetchall())

    async def _revoke_probe_rows(self, rows: list[Any]) -> None:
        revoked_at = utc_now().isoformat()
        for row in rows:
            await self._db.conn.execute(
                "UPDATE vpn_peers SET status = 'revoked', revoked_at = ? "
                "WHERE chat_id = ? AND public_key = ?",
                (revoked_at, PROBE_CHAT_ID, row["public_key"]),
            )
        await self._db.conn.commit()
        for row in rows:
            await self._remove_from_backend(
                row["transport"] or TRANSPORT_AWG, row["public_key"], row["address"]
            )

    async def _prune_probe_peers(self, args: dict[str, Any]) -> dict[str, Any]:
        dry_run = args.get("dry_run", True) is not False
        cur = await self._db.conn.execute(
            "SELECT device_label, public_key, address, transport, created_at FROM vpn_peers "
            "WHERE chat_id = ? AND status = 'active' AND purpose = ? "
            "AND substr(device_label, 1, ?) != ? ORDER BY created_at, id",
            (PROBE_CHAT_ID, PURPOSE_APP, len(PROBE_LABEL_PREFIX), PROBE_LABEL_PREFIX),
        )
        rows = await cur.fetchall()
        if not dry_run:
            self._sub_cache.clear()
            async with self._issue_lock:
                await self._revoke_probe_rows(rows)
        return {
            "dry_run": dry_run,
            "count": len(rows),
            "peers": [
                {
                    "device_label": row["device_label"],
                    "transport": row["transport"] or TRANSPORT_AWG,
                    "created_at": row["created_at"],
                }
                for row in rows
            ],
        }

    def _reality_artifacts(
        self, client_uuid: str, device_label: str, chat_id: int
    ) -> dict[str, Any]:
        assert self._reality_cfg is not None
        alt = self._reality_alt_params()
        params = alt if alt is not None and chat_id != PROBE_CHAT_ID else self._reality_params()
        config_text = render_singbox_config(
            params, client_uuid, ruleset_base_url=self._ruleset_base()
        )
        flag = country_flag(self._cfg.location)
        profile_label = f"{flag} {device_label}" if flag else device_label
        share_url = render_vless_url(params, client_uuid, profile_label)
        result = {
            "config_text": config_text,
            "share_url": share_url,
            "deep_link": render_deep_link(share_url),
            "qr_png_b64": qr.png_b64(share_url),
        }
        if alt is not None:
            alt_share_url = render_vless_url(alt, client_uuid, profile_label)
            result["alt_share_url"] = alt_share_url
        xhttp = self._reality_xhttp_params()
        if xhttp is not None:
            result["xhttp_share_url"] = render_vless_url(
                xhttp, client_uuid, profile_label + " · XHTTP"
            )
        return result

    async def _issue_locked(
        self, chat_id: int, device_label: str, transport: str, now: str, probe_alt: bool = False
    ) -> dict[str, Any]:
        if transport == TRANSPORT_AWG:
            private_key, public_key = await self._backend.generate_keypair()
            use_alt = self._awg_alt_for(chat_id) or (
                probe_alt and chat_id == PROBE_CHAT_ID and self._cfg.awg_alt is not None
            )
            if use_alt:
                address = _allocate_address(
                    self._cfg.awg_alt.subnet, await self._active_addresses()
                )
                cfg = self._cfg.awg_alt_render_cfg()
            else:
                address = _allocate_address(self._cfg.subnet, await self._active_addresses())
                cfg = self._cfg
            server_pub = await self._server_public_key_for_address(address)
            await self._db.conn.execute(
                "INSERT INTO vpn_peers (chat_id, device_label, transport, public_key, address, "
                "status, created_at, server, server_pubkey) "
                "VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                (
                    chat_id,
                    device_label,
                    TRANSPORT_AWG,
                    public_key,
                    address,
                    now,
                    self._node,
                    server_pub,
                ),
            )
            await self._db.conn.commit()
            await self._backend.add_peer(public_key, address)
            conf = awg_conf.render(cfg, private_key, address, server_pub)
            artifacts: dict[str, Any] = {
                "config_text": conf,
                "qr_png_b64": qr.png_b64(conf),
                "address": address,
            }
        else:
            assert self._reality_enabled
            client_uuid = str(uuidlib.uuid4())
            email = _reality_email(chat_id, device_label)
            await self._db.conn.execute(
                "INSERT INTO vpn_peers (chat_id, device_label, transport, public_key, address, "
                "status, created_at, server, server_pubkey) "
                "VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                (
                    chat_id,
                    device_label,
                    TRANSPORT_REALITY,
                    client_uuid,
                    email,
                    now,
                    self._node,
                    self._reality_cfg.server_public_key or None,
                ),
            )
            await self._db.conn.commit()
            await self._reality.add_client(client_uuid, email, self._reality_cfg.flow)
            artifacts = self._reality_artifacts(client_uuid, device_label, chat_id)
        return artifacts

    async def _remove_from_backend(self, transport: str, public_key: str, address: str) -> None:
        if transport == TRANSPORT_REALITY:
            if self._reality is not None:
                await self._reality.remove_client(address)
        else:
            await self._backend.remove_peer(public_key)

    async def _reissue(self, args: dict[str, Any]) -> dict[str, Any]:
        chat_id = self._chat_id(args)
        device_label = self._required_device_label(args)
        self._sub_cache.clear()
        await self._require_access(chat_id)
        wanted = self._optional_transport(args)
        row = await self._active_row(chat_id, device_label, wanted)
        transport = row["transport"] or TRANSPORT_AWG if row is not None else None
        if row is not None:
            keep_old = bool(args.get("keep_old"))
            is_legacy = self._is_legacy_awg(chat_id, transport, row["address"])
            if keep_old and is_legacy:
                await self._db.conn.execute(
                    "UPDATE vpn_peers SET status = 'retiring' WHERE public_key = ?",
                    (row["public_key"],),
                )
                await self._db.conn.commit()
            else:
                await self._db.conn.execute(
                    "UPDATE vpn_peers SET status = 'expired', revoked_at = ? WHERE public_key = ?",
                    (utc_now().isoformat(), row["public_key"]),
                )
                await self._db.conn.commit()
                await self._remove_from_backend(transport, row["public_key"], row["address"])
        try:
            return await self._issue(args, forced_label=device_label, forced_transport=transport)
        finally:
            self._sub_cache.clear()

    async def _revoke(self, args: dict[str, Any]) -> dict[str, Any]:
        self._sub_cache.clear()
        chat_id = self._chat_id(args)
        device_label = self._device_label(args)
        row = await self._active_row(chat_id, device_label, self._optional_transport(args))
        if row is None:
            raise ProtoError(ERR_BAD_REQUEST, f"нет активного устройства «{device_label}»")
        await self._db.conn.execute(
            "UPDATE vpn_peers SET status = 'revoked', revoked_at = ? WHERE public_key = ?",
            (utc_now().isoformat(), row["public_key"]),
        )
        await self._db.conn.commit()
        await self._remove_from_backend(
            row["transport"] or TRANSPORT_AWG, row["public_key"], row["address"]
        )
        cur = await self._db.conn.execute(
            "SELECT public_key, address FROM vpn_peers "
            "WHERE chat_id = ? AND device_label = ? AND status = 'retiring'",
            (chat_id, device_label),
        )
        retiring = await cur.fetchall()
        for old in retiring:
            await self._db.conn.execute(
                "UPDATE vpn_peers SET status = 'expired', revoked_at = ? WHERE public_key = ?",
                (utc_now().isoformat(), old["public_key"]),
            )
        await self._db.conn.commit()
        for old in retiring:
            await self._remove_from_backend(TRANSPORT_AWG, old["public_key"], old["address"])
        await self._revoke_orphan_sub_peers(chat_id, device_label)
        return {
            "revoked": True,
            "device_label": device_label,
            "transport": row["transport"] or TRANSPORT_AWG,
        }

    async def _retire_upgraded(self, now: datetime) -> None:
        retire_at = (now + RETIRE_AFTER).isoformat()
        await self._db.conn.execute(
            "UPDATE vpn_peers SET revoked_at = ? "
            "WHERE status = 'retiring' AND revoked_at IS NULL "
            "AND EXISTS ("
            "    SELECT 1 FROM vpn_peers n "
            "    WHERE n.chat_id = vpn_peers.chat_id "
            "    AND n.device_label = vpn_peers.device_label "
            "    AND n.status = 'active' "
            "    AND n.purpose = 'app' "
            "    AND n.transport = 'awg' "
            "    AND n.last_handshake_at IS NOT NULL"
            ")",
            (retire_at,),
        )
        cur = await self._db.conn.execute(
            "SELECT public_key, address FROM vpn_peers "
            "WHERE status = 'retiring' AND revoked_at IS NOT NULL AND revoked_at <= ?",
            (now.isoformat(),),
        )
        rows = await cur.fetchall()
        for row in rows:
            await self._remove_from_backend(TRANSPORT_AWG, row["public_key"], row["address"])
            await self._db.conn.execute(
                "UPDATE vpn_peers SET status = 'expired' WHERE public_key = ?",
                (row["public_key"],),
            )
        await self._db.conn.commit()
        if rows:
            log.info("vpn: погашено %d устаревших пиров", len(rows))

    async def _peers(self, _args: dict[str, Any]) -> dict[str, Any]:
        cur = await self._db.conn.execute(
            "SELECT chat_id, device_label, transport, address, status, created_at, "
            "last_handshake_at, server, purpose FROM vpn_peers ORDER BY chat_id, created_at"
        )
        peers = [
            {
                "chat_id": row["chat_id"],
                "device_label": row["device_label"],
                "transport": row["transport"] or TRANSPORT_AWG,
                "address": row["address"],
                "status": row["status"],
                "created_at": row["created_at"],
                "last_handshake_at": row["last_handshake_at"],
                "server": row["server"] or self._node,
                "purpose": row["purpose"],
            }
            for row in await cur.fetchall()
        ]
        return {"peers": peers}
