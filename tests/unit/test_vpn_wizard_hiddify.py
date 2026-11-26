from __future__ import annotations

import pytest

from sa_home_bot.bot import vpn_devices as vd
from sa_home_bot.bot import vpn_settings
from sa_home_bot.bot import vpn_wizard as w
from sa_home_bot.config import Settings, VpnConfig
from sa_home_bot.proto.messages import ProtoError
from sa_home_bot.vpn import protocol as vpn_protocol

from .vpn_support import (
    GUEST_FULL,
    FakeNodeLink,
    all_buttons,
    button_texts,
    last_edit,
    make_conn,
    make_srv,
    press,
)

SUB_ANSWER = {
    "page_url": "https://1.2.3.4:8444/s/tok",
    "sub_url": "https://1.2.3.4:8444/sub/tok",
    "singbox_url": "https://1.2.3.4:8444/sub/tok?format=singbox",
}
BRIDGE = "https://1.2.3.4:8444/s/tok/hiddify"

STORE_LINES = {
    "i": ("hiddify_ios_app_store_url", "App Store"),
    "a": ("hiddify_google_play_url", "Google Play"),
}


class NewLink(FakeNodeLink):
    def __init__(self, *, fail_all: bool = False) -> None:
        super().__init__()
        self.fail_all = fail_all

    async def command(self, action, args=None, dst=None, *, timeout=None):
        self.calls.append((action, args or {}))
        self.dsts.append(dst)
        if action == vpn_protocol.ACTION_ISSUE:
            if self.fail_all:
                raise ProtoError("bad_request", "нет")
            return {"device_label": args["device_label"], "transport": "reality"}
        if action == vpn_protocol.ACTION_GET_SUBSCRIPTION:
            return SUB_ANSWER
        return {}


def _empty():
    return [
        make_srv("jeeves", "🇳🇱 Нидерланды", [], transports=["reality"]),
        make_srv("wooster", "🇺🇸 США", [], transports=["reality", "awg"]),
    ]


def _usage(label, *, hs=None):
    servers = _empty()
    for s in servers:
        s["device_usage"] = [
            {
                "device_label": label,
                "used_bytes": 0,
                "connections": [make_conn("reality", hs)],
            }
        ]
    return servers


@pytest.fixture(autouse=True)
def _servers(monkeypatch):
    from sa_home_bot.bot import vpn_nodes

    state = {"servers": _empty()}

    async def fake_fanout(node_link, action, args):
        if action == vpn_protocol.ACTION_GET_SUBSCRIPTION:
            return [SUB_ANSWER]
        return state["servers"]

    monkeypatch.setattr(vpn_nodes, "fanout", fake_fanout)
    return state


async def _press(data, *, link=None, cfg=None):
    return await press(
        data,
        sub=GUEST_FULL,
        link=link or NewLink(),
        cfg=cfg or Settings(vpn=VpnConfig()),
    )


@pytest.mark.parametrize("code", ["i", "a"])
async def test_create_answers_with_store_line_add_button_and_check_step(code, _servers):
    cb, link, _ = await _press(f"act:vpn:issue:~w{code}")
    assert len(cb.message.edits) == 1 and not cb.message.answers
    text, markup = last_edit(cb)
    label = link.calls[0][1]["device_label"]
    key = vd.device_key(label)
    attr, store_name = STORE_LINES[code]
    store_url = getattr(VpnConfig(), attr)
    assert f"<code>{SUB_ANSWER['singbox_url']}</code>" in text
    assert text.count("<code>") == 1
    assert f'<a href="{store_url}">{store_name}</a>' in text
    assert sum(store_name in line for line in text.split("\n")) == 1
    assert "①" not in text and "②" not in text and "кнопка ниже" not in text
    assert "AmneziaVPN" not in text
    buttons = all_buttons(markup)
    assert button_texts(markup) == [w.ADD_BUTTON, "✅ Готово", "🙋 Не получается"]
    assert [len(row) for row in markup.inline_keyboard] == [1, 2]
    assert [b.url for b in buttons if b.url] == [BRIDGE]
    assert VpnConfig().hiddify_ios_app_store_url not in [b.url for b in buttons]
    assert VpnConfig().hiddify_google_play_url not in [b.url for b in buttons]
    ready = buttons[1]
    assert ready.callback_data.endswith(f":wd{code}{key}")
    _servers["servers"] = _usage(label)
    cb, _, _ = await _press(ready.callback_data)
    assert last_edit(cb)[0] == w.CHECK_TEXT
    assert button_texts(last_edit(cb)[1]) == ["✅ Да!", "❌ Нет"]


async def test_create_computer_keeps_page_link_branch(_servers):
    cb, link, _ = await _press("act:vpn:issue:~wc")
    label = link.calls[0][1]["device_label"]
    key = vd.device_key(label)
    text, markup = last_edit(cb)
    assert text == vpn_settings.page_link_text(label, SUB_ANSWER["page_url"])
    assert markup == vpn_settings.new_device_link_keyboard(SUB_ANSWER["page_url"], key)
    assert button_texts(markup) == ["📶 Открыть настройки", "⬅️ К устройству"]
    assert all_buttons(markup)[0].url == SUB_ANSWER["page_url"]
    assert not [b for b in all_buttons(markup) if b.url and b.text == w.ADD_BUTTON]
