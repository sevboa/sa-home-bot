from __future__ import annotations

import pytest

from sa_home_bot.bot import vpn_callbacks as cb
from sa_home_bot.bot import vpn_devices as vd
from sa_home_bot.bot import vpn_screens, vpn_settings, vpn_wizard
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

GB = 10**9

PAGE_URL = "https://1.2.3.4:8444/s/tok"
BRIDGE_URL = vpn_wizard.add_url(PAGE_URL)
SUB_ANSWER = {
    "page_url": PAGE_URL,
    "sub_url": "https://1.2.3.4:8444/sub/tok",
    "singbox_url": "https://1.2.3.4:8444/sub/tok?format=singbox",
}

PHONE_LABEL = "📱 Rose"
ANDROID_LABEL = "🤖 Ivy"
PC_LABEL = "💻 Iris"

MANAGE_TEXT = "⚙️ Управление устройствами"
HELP_TEXT = "❓ Помощь"
PROXY_TEXT = "✈️ Прокси Telegram"
REPORT_TEXT = "⚠️ Сообщить о проблеме"
GUESTS_TEXT = "👥 Все гости"
CHECK_TEXT = "🛰 Проверка сети"
TAIL_TEXTS = [MANAGE_TEXT, HELP_TEXT, PROXY_TEXT, REPORT_TEXT, GUESTS_TEXT, CHECK_TEXT]


def _servers(label):
    server = make_srv(
        "jeeves",
        "🇳🇱 Нидерланды",
        [],
        transports=["reality"],
        remaining_bytes=500 * GB,
    )
    server["device_usage"] = [
        {"device_label": label, "used_bytes": 0, "connections": [make_conn("reality")]}
    ]
    return [server]


def _device(label):
    return vd.build_devices(_servers(label))[0]


def _home(label, *, page_url=None, single=True):
    return vpn_screens.home_keyboard(
        _servers(label),
        subscription=GUEST_FULL,
        self_serve_nodes=[],
        has_devices=True,
        single_device=_device(label) if single else None,
        page_url=page_url,
    )


def _first_row(markup):
    return all_buttons(markup)[:2]


@pytest.fixture(autouse=True)
def _page_state(monkeypatch):
    from sa_home_bot.bot import vpn_nodes

    state = {"page": True, "label": PHONE_LABEL}

    async def fake_fanout(node_link, action, args):
        if action == vpn_protocol.ACTION_GET_SUBSCRIPTION:
            return [SUB_ANSWER] if state["page"] else []
        return _servers(state["label"])

    monkeypatch.setattr(vpn_nodes, "fanout", fake_fanout)
    return state


@pytest.mark.parametrize("label", [PHONE_LABEL, ANDROID_LABEL])
async def test_home_phone_with_page_first_button_adds_hiddify(label):
    markup = _home(label, page_url=PAGE_URL)
    first, link = _first_row(markup)
    assert first.text == vpn_wizard.ADD_BUTTON and first.url == BRIDGE_URL
    assert first.callback_data is None
    assert link.text == vpn_wizard.LINK_BUTTON
    assert link.callback_data == cb.card_cb(cb.SCREEN_SUBLINK, vd.device_key(label))
    assert link.url is None


async def test_home_computer_with_page_first_button_opens_page():
    markup = _home(PC_LABEL, page_url=PAGE_URL)
    first, link = _first_row(markup)
    assert first.text == vpn_settings.PAGE_BUTTON and first.url == PAGE_URL
    assert first.callback_data is None
    assert link.text == vpn_wizard.LINK_BUTTON
    assert link.callback_data == cb.card_cb(cb.SCREEN_SUBLINK, vd.device_key(PC_LABEL))


async def test_home_without_page_keeps_hiddify_callback():
    markup = _home(PHONE_LABEL, page_url=None)
    first, link = _first_row(markup)
    assert first.text == vpn_wizard.ADD_BUTTON
    assert first.url is None
    assert first.callback_data == cb.card_cb(cb.SCREEN_HIDDIFY, vd.device_key(PHONE_LABEL))
    assert link.text == vpn_wizard.LINK_BUTTON
    assert link.callback_data == cb.card_cb(cb.SCREEN_SUBLINK, vd.device_key(PHONE_LABEL))


async def test_home_rest_rows_unchanged_when_page_exists():
    markup = _home(PHONE_LABEL, page_url=PAGE_URL)
    assert button_texts(markup) == [vpn_wizard.ADD_BUTTON, vpn_wizard.LINK_BUTTON, *TAIL_TEXTS]


async def test_home_multiple_devices_keep_no_device_buttons():
    markup = _home(PHONE_LABEL, page_url=PAGE_URL, single=False)
    texts = button_texts(markup)
    assert vpn_wizard.ADD_BUTTON not in texts
    assert vpn_wizard.LINK_BUTTON not in texts
    assert vpn_settings.PAGE_BUTTON not in texts
    assert texts == TAIL_TEXTS


async def test_home_screen_with_page_shows_card_first_button():
    callback, _link, _notifier = await press(
        "act:vpn:vpn_card", sub=GUEST_FULL, link=FakeNodeLink(), cfg=None
    )
    text, markup = last_edit(callback)
    assert text.startswith("📶 <b>VPN</b>")
    buttons = all_buttons(markup)
    assert buttons[0].text == vpn_wizard.ADD_BUTTON and buttons[0].url == BRIDGE_URL
    assert buttons[0].callback_data is None
    assert buttons[1].text == vpn_wizard.LINK_BUTTON
    assert buttons[1].callback_data == cb.card_cb(cb.SCREEN_SUBLINK, vd.device_key(PHONE_LABEL))
    assert button_texts(markup) == [vpn_wizard.ADD_BUTTON, vpn_wizard.LINK_BUTTON, *TAIL_TEXTS]


async def test_home_screen_computer_with_page_opens_page(_page_state):
    _page_state["label"] = PC_LABEL
    callback, _link, _notifier = await press(
        "act:vpn:vpn_card", sub=GUEST_FULL, link=FakeNodeLink(), cfg=None
    )
    text, markup = last_edit(callback)
    assert text.startswith("📶 <b>VPN</b>")
    buttons = all_buttons(markup)
    assert buttons[0].text == vpn_settings.PAGE_BUTTON and buttons[0].url == PAGE_URL
    assert buttons[0].callback_data is None
    assert buttons[1].text == vpn_wizard.LINK_BUTTON
    assert buttons[1].callback_data == cb.card_cb(cb.SCREEN_SUBLINK, vd.device_key(PC_LABEL))
    assert button_texts(markup) == [
        vpn_settings.PAGE_BUTTON,
        vpn_wizard.LINK_BUTTON,
        *TAIL_TEXTS,
    ]


async def test_home_screen_without_page_keeps_hiddify_callback(_page_state):
    _page_state["page"] = False
    callback, _link, _notifier = await press(
        "act:vpn:vpn_card", sub=GUEST_FULL, link=FakeNodeLink(), cfg=None
    )
    text, markup = last_edit(callback)
    assert text.startswith("📶 <b>VPN</b>")
    buttons = all_buttons(markup)
    assert buttons[0].text == vpn_wizard.ADD_BUTTON and buttons[0].url is None
    assert buttons[0].callback_data == cb.card_cb(cb.SCREEN_HIDDIFY, vd.device_key(PHONE_LABEL))
    assert buttons[1].text == vpn_wizard.LINK_BUTTON
    assert buttons[1].callback_data == cb.card_cb(cb.SCREEN_SUBLINK, vd.device_key(PHONE_LABEL))
    assert button_texts(markup) == [vpn_wizard.ADD_BUTTON, vpn_wizard.LINK_BUTTON, *TAIL_TEXTS]
