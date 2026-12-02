from __future__ import annotations

import asyncio
import logging
import urllib.error
import urllib.request
from importlib import resources
from pathlib import Path

log = logging.getLogger(__name__)

SRS_TAGS = ("ru-blocked", "ru-inside")
CIDR_TAG = "ru-cidr"
RULESET_BASE_URL = "https://github.com/itdoginfo/allow-domains/releases/download/latest/"
FETCH_TIMEOUT_S = 30.0
_HEADERS = {"User-Agent": "sa-home-bot"}
CIDR_DATA = resources.files("sa_home_bot.reality").joinpath("ru_cidrs.txt")


def fetch_rule_set_sync(url: str) -> bytes:
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as resp:
        return resp.read()


async def fetch_rule_set(tag: str) -> bytes:
    return await asyncio.to_thread(fetch_rule_set_sync, RULESET_BASE_URL + f"{tag}.srs")


def saved_path(rules_dir: Path, tag: str) -> Path:
    return rules_dir / f"{tag}.srs"


def save_rule_set(rules_dir: Path, tag: str, data: bytes) -> None:
    rules_dir.mkdir(parents=True, exist_ok=True)
    saved_path(rules_dir, tag).write_bytes(data)


def saved_rule_set(rules_dir: Path, tag: str) -> bytes | None:
    try:
        return saved_path(rules_dir, tag).read_bytes()
    except OSError:
        return None


async def serve_rule_set(rules_dir: Path, tag: str) -> bytes | None:
    try:
        data = await fetch_rule_set(tag)
    except (urllib.error.URLError, TimeoutError, OSError, ConnectionError) as exc:
        log.warning("vpn: исход набора правил %s недоступен: %s", tag, exc)
        return saved_rule_set(rules_dir, tag)
    save_rule_set(rules_dir, tag, data)
    return data


async def refresh_saved(rules_dir: Path) -> None:
    for tag in SRS_TAGS:
        try:
            save_rule_set(rules_dir, tag, await fetch_rule_set(tag))
        except (urllib.error.URLError, TimeoutError, OSError, ConnectionError) as exc:
            log.warning("vpn: набор правил %s не обновлён: %s", tag, exc)


def cidr_rules() -> dict:
    with CIDR_DATA.open() as data:
        lines = [line.strip() for line in data if line.strip()]
    return {"version": "3", "rules": [{"ip_cidr": [line]} for line in lines]}
