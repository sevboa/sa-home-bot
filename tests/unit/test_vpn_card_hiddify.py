from __future__ import annotations

import pytest

from sa_home_bot.bot import vpn_callbacks as cb
from sa_home_bot.bot import vpn_devices as vd
from sa_home_bot.bot import vpn_report, vpn_settings
from sa_home_bot.bot import vpn_wizard as w
from sa_home_bot.config import Settings, VpnConfig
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

OLD_WAYS_TEXT = "🗂 Старые способы"
DELETE_TEXT = "🗑 Удалить устройство"
TO_DEVICES_TEXT = "⬅️ К устройствам"
GET_SETTINGS_TEXT = "📥 Получить настройки"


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
        link=link or FakeNodeLink(),
        cfg=cfg or Settings(vpn=VpnConfig()),
    )


@pytest.mark.parametrize("emoji", ["📱", "🤖"])
async def test_card_with_page_keeps_add_old_ways_delete_and_back(emoji, _servers):
    label = f"{emoji} Rose"
    key = vd.device_key(label)
    _servers["servers"] = _usage(label)
    callback, _link, _notifier = await _press(f"act:vpn:vpn_card:d{key}")
    text, markup = last_edit(callback)
    assert SUB_ANSWER["singbox_url"] in text
    assert SUB_ANSWER["page_url"] not in text
    buttons = all_buttons(markup)
    assert button_texts(markup) == [
        w.ADD_BUTTON,
        OLD_WAYS_TEXT,
        DELETE_TEXT,
        TO_DEVICES_TEXT,
    ]
    assert buttons[0].url == BRIDGE and buttons[0].callback_data is None
    assert [b.callback_data for b in buttons[1:]] == [
        cb.card_cb(cb.SCREEN_PICK, key),
        cb.card_cb(cb.SCREEN_DELETE, key),
        cb.card_cb(cb.SCREEN_LIST),
    ]
    assert w.LINK_BUTTON not in button_texts(markup)


async def test_card_computer_first_button_opens_subscription_page(_servers):
    label = "💻 Iris"
    key = vd.device_key(label)
    _servers["servers"] = _usage(label)
    callback, _link, _notifier = await _press(f"act:vpn:vpn_card:d{key}")
    text, markup = last_edit(callback)
    assert SUB_ANSWER["page_url"] in text
    assert SUB_ANSWER["singbox_url"] not in text
    assert SUB_ANSWER["sub_url"] not in text
    buttons = all_buttons(markup)
    assert button_texts(markup) == [
        vpn_settings.PAGE_BUTTON,
        OLD_WAYS_TEXT,
        DELETE_TEXT,
        TO_DEVICES_TEXT,
    ]
    assert buttons[0].url == SUB_ANSWER["page_url"]
    assert buttons[0].callback_data is None
    assert w.ADD_BUTTON not in button_texts(markup)
    assert [b.callback_data for b in buttons[1:]] == [
        cb.card_cb(cb.SCREEN_PICK, key),
        cb.card_cb(cb.SCREEN_DELETE, key),
        cb.card_cb(cb.SCREEN_LIST),
    ]


async def test_card_without_page_keeps_old_view(_servers, monkeypatch):
    from sa_home_bot.bot import vpn_nodes
    from sa_home_bot.vpn import protocol as vpn_protocol

    async def fake_fanout_no_page(node_link, action, args):
        if action == vpn_protocol.ACTION_GET_SUBSCRIPTION:
            return [{"sub_url": "https://1.2.3.4:8444/sub/tok"}]
        return _servers["servers"]

    monkeypatch.setattr(vpn_nodes, "fanout", fake_fanout_no_page)

    label = "📱 Rose"
    key = vd.device_key(label)
    _servers["servers"] = _usage(label)
    callback, _link, _notifier = await _press(f"act:vpn:vpn_card:d{key}")
    text, markup = last_edit(callback)
    assert SUB_ANSWER["singbox_url"] not in text
    assert SUB_ANSWER["page_url"] not in text
    buttons = all_buttons(markup)
    assert button_texts(markup) == [
        GET_SETTINGS_TEXT,
        vd.REISSUE_BUTTON,
        DELETE_TEXT,
        vpn_report.REPORT_BUTTON,
        TO_DEVICES_TEXT,
    ]
    assert [b.callback_data for b in buttons[:3]] == [
        cb.card_cb(cb.SCREEN_PICK, key),
        cb.card_cb(cb.SCREEN_REISSUE, key),
        cb.card_cb(cb.SCREEN_DELETE, key),
    ]
    assert buttons[3].callback_data == vpn_report.report_cb(vpn_report.MENU, key)
    assert not [b for b in buttons if b.url]
    assert w.ADD_BUTTON not in button_texts(markup)


@pytest.mark.parametrize("code", ["i", "a"])
async def test_hiddify_add_answers_single_message_like_wizard_connect_step(code, _servers):
    label = f"{w.PLATFORMS[code].emoji} Rose"
    key = vd.device_key(label)
    _servers["servers"] = _usage(label)
    callback, _link, notifier = await _press(f"act:vpn:vpn_card:h{key}")
    assert len(notifier.sent) == 1 and not callback.message.edits
    text, markup = notifier.sent_with_markup[0][1:]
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


async def test_hiddify_add_computer_answers_page_link_view(_servers):
    label = "💻 Iris"
    key = vd.device_key(label)
    _servers["servers"] = _usage(label)
    callback, _link, notifier = await _press(f"act:vpn:vpn_card:h{key}")
    assert len(notifier.sent) == 1 and not callback.message.edits
    text, markup = notifier.sent_with_markup[0][1:]
    assert text == vpn_settings.page_link_text(label, SUB_ANSWER["page_url"])
    assert markup == vpn_settings.new_device_link_keyboard(SUB_ANSWER["page_url"], key)
    assert button_texts(markup) == ["📶 Открыть настройки", "⬅️ К устройству"]
    assert all_buttons(markup)[0].url == SUB_ANSWER["page_url"]
    assert not [b for b in all_buttons(markup) if b.url and b.text == w.ADD_BUTTON]
