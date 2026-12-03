from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import secrets
import ssl
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from sa_home_bot.config import VpnConfig
from sa_home_bot.vpn import amnezia_key, awg_conf, qr, ru_rules
from sa_home_bot.vpn import protocol as vpn_protocol
from sa_home_bot.vpn import subscription as sub

log = logging.getLogger(__name__)

RELOAD_EVERY_S = 600.0
DEFAULT_TLS_DIR = Path("~/.config/sa-home-bot/sub-tls")
DEFAULT_RULES_DIR = Path("~/.config/sa-home-bot/vpn-rules")
AWG2_KEY_SUFFIX = "AmneziaWG (версия 2)"

Resolver = Callable[[str], Awaitable[sub.Subscription | None]]
AwgIssuer = Callable[..., Awaitable[dict]]

NONCE_TTL_S = 21600.0
NONCE_MAX = 20000
AWG_PER_COUNTRY_S = 5.0
AWG_PER_TOKEN = (20, 3600.0)
AWG_GLOBAL = (120, 3600.0)

_COMMON_HEADERS = {
    "cache-control": "no-store",
    "x-robots-tag": "noindex, nofollow",
    "referrer-policy": "same-origin",
    "x-content-type-options": "nosniff",
    "content-security-policy": (
        "default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
        "script-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; "
        "frame-ancestors 'none'"
    ),
}


class _Response(web.Response):
    async def _write_headers(self) -> None:
        self._headers.pop("Server", None)
        await super()._write_headers()


def tls_paths(cfg: VpnConfig) -> tuple[Path, Path]:
    cert = Path(cfg.sub_tls_cert).expanduser() if cfg.sub_tls_cert else None
    key = Path(cfg.sub_tls_key).expanduser() if cfg.sub_tls_key else None
    base = DEFAULT_TLS_DIR.expanduser()
    return cert or base / "fullchain.pem", key or base / "privkey.pem"


def public_host(cfg: VpnConfig) -> str:
    if cfg.sub_public_host:
        return cfg.sub_public_host
    if cfg.reality is not None and cfg.reality.endpoint_host:
        return cfg.reality.endpoint_host
    return cfg.endpoint_host


def _not_found() -> web.Response:
    return _Response(status=404, text="Not found\n")


@web.middleware
async def _hardening(request: web.Request, handler) -> web.StreamResponse:
    try:
        resp = await handler(request)
    except web.HTTPException:
        resp = _not_found()
    except Exception:
        log.exception("vpn: страница подписки упала")
        resp = _not_found()
    for key, value in _COMMON_HEADERS.items():
        resp.headers.setdefault(key, value)
    return resp


class SubscriptionWeb:
    def __init__(
        self,
        cfg: VpnConfig,
        resolve: Resolver,
        issue_awg: AwgIssuer | None = None,
        rules_dir: str | None = None,
    ) -> None:
        self._cfg = cfg
        self._resolve = resolve
        self._issue_awg = issue_awg
        if rules_dir:
            self._rules_dir = Path(rules_dir).expanduser()
        else:
            self._rules_dir = DEFAULT_RULES_DIR.expanduser()
        self._nonces: dict[str, tuple[float, str, str]] = {}
        self._awg_last: dict[tuple[str, str], float] = {}
        self._awg_by_token: dict[str, list[float]] = {}
        self._awg_all: list[float] = []
        self._runner: web.AppRunner | None = None
        self._ctx: ssl.SSLContext | None = None
        self._mtimes: tuple[float, float] | None = None
        self._reload_task: asyncio.Task | None = None
        self._rules_task: asyncio.Task | None = None
        self.tls = False
        self.error: str | None = None
        self._sem = asyncio.Semaphore(8)

    @property
    def listening(self) -> bool:
        return self._runner is not None


    @property
    def ports(self) -> list[int]:
        return list(dict.fromkeys([self._cfg.sub_port, *self._cfg.sub_legacy_ports]))

    @property
    def base_url(self) -> str:
        scheme = "https" if self.tls else "http"
        return f"{scheme}://{public_host(self._cfg)}:{self._cfg.sub_port}"

    def page_url(self, token: str) -> str:
        return f"{self.base_url}/s/{token}"

    def sub_url(self, token: str) -> str:
        return f"{self.base_url}/sub/{token}"


    def _tls_ready(self) -> bool:
        cert, key = tls_paths(self._cfg)
        return cert.is_file() and key.is_file()

    def _build_ctx(self) -> ssl.SSLContext | None:
        cert, key = tls_paths(self._cfg)
        if not (cert.is_file() and key.is_file()):
            return None
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(str(cert), str(key))
        self._mtimes = (cert.stat().st_mtime, key.stat().st_mtime)
        return ctx

    def _app(self) -> web.Application:
        app = web.Application(middlewares=[_hardening], client_max_size=4096)
        app.router.add_get("/s/{token}", self._page)
        app.router.add_get("/s/{token}/where", self._where)
        app.router.add_post("/s/{token}/awg", self._awg_post)
        app.router.add_get("/s/{token}/" + sub.BRIDGE_HIDDIFY, self._hiddify_bridge)
        app.router.add_get("/s/{token}/" + sub.BRIDGE_AMNEZIA, self._amnezia_bridge)
        app.router.add_get("/sub/{token}", self._sub)
        app.router.add_get("/rules/{tag}.srs", self._rule_srs)
        app.router.add_get("/rules/{tag}.json", self._rule_json)
        return app

    async def start(self) -> bool:
        if self._cfg.sub_port <= 0:
            return False
        await self._listen()
        if self._runner is not None:
            self._reload_task = asyncio.create_task(self._reload_loop(), name="vpn-sub-tls-reload")
            self._rules_task = asyncio.create_task(self._rules_loop(), name="vpn-sub-rules")
        return self._runner is not None

    async def _listen(self) -> None:
        try:
            ctx = self._build_ctx()
        except (ssl.SSLError, OSError) as exc:
            log.warning("vpn: сертификат подписки не читается (%s)", exc)
            ctx = None
        if ctx is None and not self._cfg.sub_allow_http:
            self.error = "нет сертификата, а http запрещён ([vpn].sub_allow_http)"
            log.warning("vpn: страница подписки выключена: %s", self.error)
            return
        runner = web.AppRunner(self._app(), access_log=None)
        await runner.setup()
        port = self._cfg.sub_port
        try:
            for port in self.ports:
                site = web.TCPSite(runner, self._cfg.sub_bind, port, ssl_context=ctx)
                await site.start()
        except OSError as exc:
            await runner.cleanup()
            self.error = str(exc)
            log.warning("vpn: порт подписки %s не открылся: %s", port, exc)
            return
        self._runner, self._ctx, self.tls, self.error = runner, ctx, ctx is not None, None
        log.info(
            "vpn: подписка Hiddify слушает %s (%s)", self.base_url, "https" if self.tls else "http"
        )

    async def _rules_loop(self) -> None:
        try:
            await ru_rules.refresh_saved(self._rules_dir)
        except Exception:
            log.exception("vpn: наборы правил не скачаны при старте")
        while True:
            await asyncio.sleep(self._cfg.sub_update_interval_h * 3600)
            try:
                await ru_rules.refresh_saved(self._rules_dir)
            except Exception:
                log.exception("vpn: наборы правил не обновились по расписанию")


    async def stop(self) -> None:
        if self._rules_task is not None:
            self._rules_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._rules_task
        if self._reload_task is not None:
            self._reload_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reload_task
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    async def check_tls(self) -> None:
        ready = self._tls_ready()
        if ready and not self.tls:
            log.info("vpn: появился сертификат подписки — переключаюсь на https")
            old = self._runner
            self._runner = None
            if old is not None:
                await old.cleanup()
            await self._listen()
            return
        if ready and self.tls and self._ctx is not None:
            cert, key = tls_paths(self._cfg)
            stamp = (cert.stat().st_mtime, key.stat().st_mtime)
            if stamp != self._mtimes:
                try:
                    self._ctx.load_cert_chain(str(cert), str(key))
                except (ssl.SSLError, OSError) as exc:
                    log.warning("vpn: новый сертификат подписки не принят: %s", exc)
                    return
                self._mtimes = stamp
                log.info("vpn: сертификат подписки перечитан")

    async def _reload_loop(self) -> None:
        while True:
            await asyncio.sleep(RELOAD_EVERY_S)
            try:
                await self.check_tls()
            except Exception:
                log.exception("vpn: слежение за сертификатом подписки упало")


    async def _lookup(self, request: web.Request) -> sub.Subscription | None:
        token = request.match_info["token"]
        if not sub.valid_token_shape(token):
            return None
        async with self._sem:
            try:
                return await self._resolve(token)
            except Exception:
                log.exception("vpn: сборка подписки упала")
                return None


    def _new_nonce(self, token: str, node: str) -> str:
        now = time.monotonic()
        if len(self._nonces) >= NONCE_MAX:
            self._nonces = {k: v for k, v in self._nonces.items() if v[0] > now}
            if len(self._nonces) >= NONCE_MAX:
                self._nonces.clear()
        nonce = secrets.token_urlsafe(18)
        self._nonces[nonce] = (now + NONCE_TTL_S, token, node)
        return nonce

    def _take_nonce(self, nonce: str, token: str, node: str) -> bool:
        entry = self._nonces.pop(nonce, None)
        return entry is not None and entry[0] > time.monotonic() and entry[1:] == (token, node)

    def _rate_ok(self, token: str, node: str) -> bool:
        now = time.monotonic()
        last = self._awg_last.get((token, node))
        mine = [t for t in self._awg_by_token.get(token, []) if now - t < AWG_PER_TOKEN[1]]
        self._awg_all = [t for t in self._awg_all if now - t < AWG_GLOBAL[1]]
        if (
            (last is not None and now - last < AWG_PER_COUNTRY_S)
            or len(mine) >= AWG_PER_TOKEN[0]
            or len(self._awg_all) >= AWG_GLOBAL[0]
        ):
            return False
        self._awg_last[(token, node)] = now
        self._awg_by_token[token] = [*mine, now]
        self._awg_all.append(now)
        if len(self._awg_last) > 4000:
            self._awg_last.clear()
            self._awg_by_token.clear()
        return True

    def _same_origin(self, request: web.Request) -> bool:
        source = request.headers.get("Origin") or request.headers.get("Referer") or ""
        if not source or source == "null":
            return False
        return urlsplit(source).netloc == request.host


    @property
    def _links(self) -> sub.PageLinks:
        c = self._cfg
        return sub.PageLinks(
            hiddify_ios=c.hiddify_ios_app_store_url,
            hiddify_android=c.hiddify_google_play_url,
            hiddify_site=c.hiddify_site_url,
            amnezia_ios=c.amneziavpn_ios_app_store_url,
            amnezia_android=c.amneziavpn_google_play_url,
            amnezia_site=c.official_download_url,
        )

    @staticmethod
    def _html(text: str, status: int = 200) -> web.Response:
        return _Response(text=text, status=status, content_type="text/html", charset="utf-8")

    async def _page(self, request: web.Request) -> web.Response:
        found = await self._lookup(request)
        if found is None or not found.entries:
            return _not_found()
        token = request.match_info["token"]
        status = sub.detect_status(request.remote or "", found.nodes, self._cfg.awg_subnets())
        forms: dict[str, str] = {}
        if self._issue_awg is not None:
            forms = {
                n.node: self._new_nonce(token, n.node) for n in found.nodes if n.awg and n.device
            }
        body = sub.render_page(
            found,
            sub_url=self.sub_url(token),
            qr_data_uri=qr.svg_data_uri(self.sub_url(token) + "?format=singbox"),
            links=self._links,
            status=status,
            awg_forms=forms,
            platform=sub.detect_platform(request.headers.get("User-Agent", "")),
            path=f"/s/{token}",
            add_qr_data_uri=qr.svg_data_uri(
                sub.bridge_path(self.page_url(token), sub.BRIDGE_HIDDIFY)
            ),
        )
        resp = self._html(body)
        resp.headers["content-security-policy"] = sub.page_csp(found.nodes)
        return resp

    async def _hiddify_bridge(self, request: web.Request) -> web.Response:
        found = await self._lookup(request)
        if found is None or not found.entries:
            return _not_found()
        token = request.match_info["token"]
        return self._html(
            sub.render_hiddify_bridge(
                found,
                sub_url=self.sub_url(token),
                links=self._links,
                platform=sub.detect_platform(request.headers.get("User-Agent", "")),
                page_path=f"/s/{token}",
            )
        )

    async def _amnezia_bridge(self, request: web.Request) -> web.Response:
        found = await self._lookup(request)
        if found is None or not found.entries:
            return _not_found()
        token = request.match_info["token"]
        return self._html(
            sub.render_amnezia_bridge(
                found,
                links=self._links,
                platform=sub.detect_platform(request.headers.get("User-Agent", "")),
                page_path=f"/s/{token}",
            )
        )

    async def _where(self, request: web.Request) -> web.Response:
        found = await self._lookup(request)
        if found is None or not found.entries:
            return _not_found()
        addr = request.remote or ""
        answer = {
            "via": sub.detect_via(addr, found.nodes, self._cfg.awg_subnets()),
            "exit": sub.detect_exit(addr, found.nodes, self._cfg.awg_subnets()),
            "ip": addr,
        }
        resp = _Response(
            text=json.dumps(answer, ensure_ascii=False),
            content_type="application/json",
            charset="utf-8",
        )
        origin = request.headers.get("Origin", "")
        if origin and origin in {n.base for n in found.nodes if n.base}:
            resp.headers["access-control-allow-origin"] = origin
            resp.headers["vary"] = "Origin"
        return resp

    def _json(self, data: dict, status: int = 200) -> web.Response:
        return _Response(
            text=json.dumps(data, ensure_ascii=False),
            status=status,
            content_type="application/json",
            charset="utf-8",
        )

    def _awg_key_name(self, conf: str, found: sub.Subscription, node: sub.NodeInfo) -> str:
        base = f"{vpn_protocol.country_flag(node.name)} {found.device_label}".strip()
        if self._is_awg2_conf(conf):
            return f"{base} · {AWG2_KEY_SUFFIX}"
        return base

    def _is_awg2_conf(self, conf: str) -> bool:
        alt = self._cfg.awg_alt
        if alt is None:
            return False
        address = awg_conf.parse(conf).get("Address", "")
        try:
            client_ip = ipaddress.ip_interface(address).ip
        except ValueError:
            return False
        return client_ip in ipaddress.ip_network(alt.subnet, strict=False)

    async def _awg_post(self, request: web.Request) -> web.Response:
        if self._issue_awg is None or not self._same_origin(request):
            return _not_found()
        found = await self._lookup(request)
        if found is None or not found.entries or not found.chat_id:
            return _not_found()
        token = request.match_info["token"]
        form = await request.post()
        nonce, node_id = str(form.get("nonce") or ""), str(form.get("node") or "")
        action = str(form.get("action") or "")
        node = next((n for n in found.nodes if n.node == node_id), None)
        if node is None or not node.awg or not node.device or action not in (
            "issue",
            "reissue",
        ):
            return _not_found()
        if not self._take_nonce(nonce, token, node_id):
            return self._json({"ok": False, "error": "stale"}, 400)
        nxt = self._new_nonce(token, node_id)
        if action == "issue" and node.awg_key:
            return self._json({"ok": False, "error": "exists", "nonce": nxt}, 409)
        if not self._rate_ok(token, node_id):
            return self._json({"ok": False, "error": "rate", "nonce": nxt}, 429)
        try:
            result = await self._issue_awg(
                found.chat_id, found.device_label, node_id, replace=node.awg_key
            )
        except Exception as exc:
            log.warning("vpn: выдача AmneziaVPN со страницы не удалась: %s", exc)
            return self._json({"ok": False, "error": "failed", "nonce": nxt}, 502)
        conf = str(result.get("config_text") or "")
        if not conf:
            return self._json({"ok": False, "error": "failed", "nonce": nxt}, 502)
        try:
            key = amnezia_key.build_key(conf, self._awg_key_name(conf, found, node))
        except amnezia_key.ConfigError as exc:
            log.warning("vpn: ключ vpn:// для AmneziaVPN не собран: %s", exc)
            key = ""
        filename = vpn_protocol.secret_filename(
            vpn_protocol.TRANSPORT_AWG, found.device_label, str(result.get("location") or node.name)
        )
        return self._json(
            {
                "ok": True,
                "key": key,
                "conf": conf,
                "filename": filename,
                "qr": qr.svg_data_uri(conf),
                "add_qr": (
                    qr.svg_data_uri(
                        f"{sub.bridge_path(self.page_url(token), sub.BRIDGE_AMNEZIA)}#{key}",
                        error="l",
                    )
                    if key
                    else ""
                ),
                "nonce": nxt,
            }
        )

    async def _rule_srs(self, request: web.Request) -> web.Response:
        tag = request.match_info["tag"]
        if tag not in ru_rules.SRS_TAGS:
            return _not_found()
        data = await ru_rules.serve_rule_set(self._rules_dir, tag)
        if data is None:
            return _not_found()
        return _Response(body=data, headers={"content-type": "application/octet-stream"})

    async def _rule_json(self, request: web.Request) -> web.Response:
        tag = request.match_info["tag"]
        if tag != ru_rules.CIDR_TAG:
            return _not_found()
        return _Response(
            text=json.dumps(ru_rules.cidr_rules(), ensure_ascii=False),
            content_type="application/json",
            charset="utf-8",
        )

    async def _sub(self, request: web.Request) -> web.Response:
        found = await self._lookup(request)
        if found is None or not found.entries:
            return _not_found()
        fmt = request.query.get("format", sub.FORMAT_VLESS)
        if fmt not in sub.FORMATS:
            fmt = sub.FORMAT_VLESS
        token = request.match_info["token"]
        text, ctype = sub.render_body(found, fmt)
        headers = sub.render_headers(
            found,
            page_url=self.page_url(token),
            update_interval_h=self._cfg.sub_update_interval_h,
            support_url=self._cfg.sub_support_url,
            fmt=fmt,
        )
        return _Response(body=text.encode(), headers={**headers, "content-type": ctype})
