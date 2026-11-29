from __future__ import annotations

import base64

import pytest

from sa_home_bot.bot import vpn_devices as vd
from sa_home_bot.bot import vpn_keyboards, vpn_nodes, vpn_settings, vpn_wizard
from sa_home_bot.config import Settings, VpnConfig
from sa_home_bot.vpn import protocol as vpn_protocol
from sa_home_bot.vpn import qr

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
LABEL = "📱 Rose"
KEY = vd.device_key(LABEL)
PAGE_URL = "https://1.2.3.4:8444/s/tok"
BRIDGE = vpn_wizard.add_url(PAGE_URL)
STORE_NAME = "App Store"
STORE_URL = VpnConfig().hiddify_ios_app_store_url


def _servers():
    srv = make_srv("jeeves", "🇳🇱 Нидерланды", [], transports=["reality"])
    srv["device_usage"] = [
        {"device_label": LABEL, "used_bytes": 0, "connections": [make_conn("reality")]}
    ]
    return [srv]


@pytest.fixture(autouse=True)
def _state(monkeypatch):
    state = {"servers": _servers()}

    async def fake_fanout(node_link, action, args):
        if action == vpn_protocol.ACTION_GET_SUBSCRIPTION:
            return [SUB_ANSWER]
        if action == vpn_protocol.ACTION_DEVICE_ONLINE:
            return []
        return state["servers"]

    monkeypatch.setattr(vpn_nodes, "fanout", fake_fanout)
    return state


async def _press(data):
    return await press(
        data,
        sub=GUEST_FULL,
        link=FakeNodeLink(),
        cfg=Settings(vpn=VpnConfig()),
    )


async def test_master_other_answers_other_text_and_back_to_step():
    cb, _, _ = await _press(f"act:vpn:vpn_card:woci{KEY}")
    text, markup = last_edit(cb)
    assert text == vpn_wizard.OTHER_TEXT and "Amnezia" not in text
    assert button_texts(markup) == [vpn_keyboards.CALL_FOR_HELP_TEXT, "⬅️ Назад к шагу"]
    assert all_buttons(markup)[-1].callback_data.endswith(f":wci{KEY}")


async def test_check_and_done_answer_as_before():
    cb, _, _ = await _press(f"act:vpn:vpn_card:wdi{KEY}")
    text, markup = last_edit(cb)
    assert text == vpn_wizard.CHECK_TEXT and "Amnezia" not in text
    assert button_texts(markup) == ["✅ Да!", "❌ Нет"]
    cb, _, _ = await _press("act:vpn:vpn_card:wy")
    assert last_edit(cb)[0] == vpn_wizard.DONE_TEXT
    assert button_texts(last_edit(cb)[1]) == [vpn_keyboards.HOME_TEXT]


async def test_hiddify_screen_is_one_message_of_target_form():
    _, _, notifier = await _press(f"act:vpn:vpn_card:h{KEY}")
    assert len(notifier.sent) == 1
    text = notifier.sent[0][1]
    assert f"<code>{SUB_ANSWER['singbox_url']}</code>" in text
    assert text.count("<code>") == 1
    assert f'<a href="{STORE_URL}">{STORE_NAME}</a>' in text
    assert sum(STORE_NAME in line for line in text.split("\n")) == 1
    assert "①" not in text and "②" not in text and "кнопка ниже" not in text
    assert "AmneziaVPN" not in text
    buttons = all_buttons(notifier.markups[0])
    add = [b for b in buttons if b.text == vpn_wizard.ADD_BUTTON]
    assert len(add) == 1 and add[0].url == BRIDGE and add[0].callback_data is None


async def test_sub_link_screen_code_add_button_and_qr_photo():
    _, _, notifier = await _press(f"act:vpn:vpn_card:k{KEY}")
    assert len(notifier.sent) == 1
    chat, text = notifier.sent[0]
    assert chat == 778
    assert text == vpn_wizard.sub_link_text(LABEL, SUB_ANSWER["singbox_url"])
    assert text.count("<code>") == 1
    markup = notifier.markups[0]
    assert button_texts(markup) == [vpn_wizard.ADD_BUTTON]
    assert all_buttons(markup)[0].url == BRIDGE
    assert all_buttons(markup)[0].callback_data is None
    assert len(notifier.photos) == 1
    photo_chat, photo, caption = notifier.photos[0]
    assert photo_chat == 778
    assert photo == base64.b64decode(qr.png_b64(SUB_ANSWER["singbox_url"]))
    assert caption == vpn_wizard.SUB_QR_CAPTION


async def test_settings_link_screen_page_text_with_page_button():
    _, _, notifier = await _press(f"act:vpn:vpn_card:l{KEY}")
    assert len(notifier.sent) == 1 and not notifier.photos
    chat, text = notifier.sent[0]
    assert chat == 778
    assert text == vpn_settings.page_link_text(LABEL, PAGE_URL)
    markup = notifier.markups[0]
    assert button_texts(markup) == [vpn_settings.PAGE_BUTTON]
    assert all_buttons(markup)[0].url == PAGE_URL
    assert all_buttons(markup)[0].callback_data is None
