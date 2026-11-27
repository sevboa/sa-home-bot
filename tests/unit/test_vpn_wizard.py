from __future__ import annotations

import pytest

from sa_home_bot.bot import vpn_devices as vd
from sa_home_bot.bot import vpn_help, vpn_keyboards, vpn_nodes, vpn_settings
from sa_home_bot.bot import vpn_wizard as w
from sa_home_bot.config import Settings, VpnConfig
from sa_home_bot.proto.messages import ProtoError
from sa_home_bot.subscriptions.book import SubscriptionBook
from sa_home_bot.subscriptions.models import Subscription
from sa_home_bot.vpn import protocol as vpn_protocol

from .vpn_support import (
    ADMIN,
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
ADD_URL = "https://1.2.3.4:8444/s/tok/hiddify"

OWNER = Subscription(chat_id=1, name="owner", allowed_commands=frozenset({"*"}))


class User:
    full_name = "Алексей"
    username = "alex"


class Link(FakeNodeLink):
    def __init__(self, *, fail_nodes=(), fail_all=False):
        super().__init__()
        self.fail_nodes = set(fail_nodes)
        self.fail_all = fail_all

    async def command(self, action, args=None, dst=None, *, timeout=None):
        self.calls.append((action, args or {}))
        self.dsts.append(dst)
        if action == vpn_protocol.ACTION_ISSUE:
            if self.fail_all or dst.node in self.fail_nodes:
                raise ProtoError("bad_request", "нет")
            return {"device_label": args["device_label"], "transport": "reality"}
        if action == vpn_protocol.ACTION_GET_VLESS:
            return {"config_text": '{"singbox": 1}', "location": "🇳🇱 Нидерланды"}
        if action == vpn_protocol.ACTION_GET_SUBSCRIPTION:
            return SUB_ANSWER
        return {}


def _empty():
    return [
        make_srv("jeeves", "🇳🇱 Нидерланды", [], transports=["reality"]),
        make_srv("wooster", "🇺🇸 США", [], transports=["reality", "awg"]),
    ]


def _with(label, *, hs=None, nodes=("jeeves", "wooster")):
    srv = _empty()
    for s in srv:
        if s["node"] in nodes:
            s["device_usage"] = [
                {
                    "device_label": label,
                    "used_bytes": 0,
                    "connections": [make_conn("reality", hs)],
                }
            ]
    return srv


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    vpn_help.reset_throttle()
    state = {"servers": _empty()}

    async def fake_fanout(node_link, action, args):
        if action == vpn_protocol.ACTION_GET_SUBSCRIPTION:
            return [SUB_ANSWER]
        if action == vpn_protocol.ACTION_DEVICE_ONLINE:
            state["online_args"] = args
            return state.get("online", [])
        return state["servers"]

    monkeypatch.setattr(vpn_nodes, "fanout", fake_fanout)
    return state


def _cfg(**kw):
    return Settings(vpn=VpnConfig(**kw))


async def _press(data, sub=GUEST_FULL, link=None, chat_id=778, cfg=None, book=None, notifier=None):
    return await press(
        data,
        sub=sub,
        link=link or Link(),
        chat_id=chat_id,
        cfg=cfg or _cfg(),
        book=book,
        notifier=notifier,
        user=User(),
    )


async def test_no_devices_shows_wizard_intro():
    cb, _, _ = await _press("act:vpn:vpn_card")
    text, markup = last_edit(cb)
    assert text == (
        "📶 <b>VPN</b>\n\nПодключим ваш телефон или компьютер?\n"
        "Проведу по шагам — займёт пару минут."
    )
    assert button_texts(markup) == ["📱 Подключить по шагам", "⚙️ Я разберусь сам"]


async def test_expert_choice_shows_old_card_and_is_not_remembered():
    cb, _, _ = await _press("act:vpn:vpn_card:wx")
    text, markup = last_edit(cb)
    assert "Подключим" not in text and "Устройств нет" not in "".join(button_texts(markup))
    assert "⚙️ Управление устройствами" in button_texts(markup) or "📱 Приложение" in button_texts(
        markup
    )
    cb, _, _ = await _press("act:vpn:vpn_card")
    assert "Подключим ваш телефон" in last_edit(cb)[0]


async def test_no_wizard_without_issue_right_or_reality_or_in_group(_env):
    view = Subscription(
        chat_id=5, name="v", allowed_commands=frozenset({"usage@vpn", "vpn_card@vpn"})
    )
    cb, _, _ = await _press("act:vpn:vpn_card", sub=view, chat_id=5)
    assert "Подключим" not in last_edit(cb)[0]
    cb, _, _ = await _press("act:vpn:vpn_card", chat_id=-100)
    assert "Подключим" not in last_edit(cb)[0]
    _env["servers"] = [make_srv("jeeves", "🇳🇱", [], transports=["awg"])]
    cb, _, _ = await _press("act:vpn:vpn_card")
    assert "Подключим" not in last_edit(cb)[0]


async def test_wizard_button_in_list_not_on_home_when_devices_exist(_env):
    _env["servers"] = _with("📱 iPhone")
    cb, _, _ = await _press("act:vpn:vpn_card")
    assert "📱 Подключить по шагам" not in button_texts(cb.message.edit_markups[-1])
    cb, _, _ = await _press("act:vpn:vpn_card:m")
    assert "📱 Подключить по шагам" in button_texts(cb.message.edit_markups[-1])


async def test_pick_screen():
    cb, _, _ = await _press("act:vpn:vpn_card:wp")
    text, markup = last_edit(cb)
    assert text == "Какое у вас устройство?"
    assert button_texts(markup) == [
        "🍎 iPhone / iPad / Mac",
        "🤖 Android",
        "💻 Компьютер",
        "⬅️ Назад",
    ]


@pytest.fixture(autouse=True)
def _first_flower(monkeypatch):
    monkeypatch.setattr(w.random, "choice", lambda seq: seq[0])


async def test_create_issues_vless_in_every_country_and_shows_page_step():
    cb, link, _ = await _press("act:vpn:issue:~wi", cfg=_cfg(wizard_settings_file=False))
    issues = [
        (d.node, a)
        for (act, a), d in zip(link.calls, link.dsts, strict=True)
        if act == vpn_protocol.ACTION_ISSUE
    ]
    assert sorted(n for n, _ in issues) == ["jeeves", "wooster"]
    assert all(
        a == {"chat_id": 778, "device_label": "📱 Rose", "transport": "reality"} for _, a in issues
    )
    assert all(a["transport"] == "reality" for _, a in issues)
    text, markup = last_edit(cb)
    assert text == w.connect_text("📱 Rose", SUB_ANSWER["singbox_url"], "i", VpnConfig())
    assert "<code>https://1.2.3.4:8444/sub/tok?format=singbox</code>" in text
    assert "AmneziaVPN" not in text
    buttons = all_buttons(markup)
    assert (buttons[0].text, buttons[0].url) == ("➕ Добавить в Hiddify", ADD_URL)
    assert button_texts(markup)[1:] == ["✅ Готово", "🙋 Не получается"]


@pytest.mark.parametrize(
    ("code", "label", "store"),
    [
        ("i", "📱 Rose", VpnConfig().hiddify_ios_app_store_url),
        ("a", "🤖 Rose", VpnConfig().hiddify_google_play_url),
    ],
)
async def test_platforms(code, label, store):
    cb, link, _ = await _press(f"act:vpn:issue:~w{code}", cfg=_cfg(wizard_settings_file=False))
    assert link.calls[0][1]["device_label"] == label
    text, markup = last_edit(cb)
    assert f'<a href="{store}">' in text
    assert all_buttons(markup)[0].url == ADD_URL


async def test_platform_computer_shows_page_step():
    cb, link, _ = await _press("act:vpn:issue:~wc", cfg=_cfg(wizard_settings_file=False))
    assert link.calls[0][1]["device_label"] == "💻 Rose"
    text, markup = last_edit(cb)
    assert text == vpn_settings.page_link_text("💻 Rose", SUB_ANSWER["page_url"])
    assert all_buttons(markup)[0].url == SUB_ANSWER["page_url"]


async def test_default_path_never_issues_awg():
    _, link, _ = await _press("act:vpn:issue:~wa", cfg=_cfg(wizard_settings_file=False))
    issued = [a for act, a in link.calls if act == vpn_protocol.ACTION_ISSUE]
    assert issued and {a["transport"] for a in issued} == {"reality"}
    assert not [c for c in link.calls if c[0] == vpn_protocol.ACTION_GET_VLESS]


def test_device_names_are_flowers_with_platform_emoji():
    ip = w.PLATFORMS["i"]
    rose, lily = vpn_protocol.FLOWER_NAMES[:2]
    assert w.next_label(ip, set()) == f"📱 {rose}"
    assert w.next_label(ip, {f"🤖 {rose}"}) == f"📱 {lily}"
    assert w.next_label(w.PLATFORMS["a"], {rose}) == f"🤖 {lily}"
    every = set(vpn_protocol.FLOWER_NAMES)
    assert w.next_label(ip, every) == f"📱 {rose} 2"


async def test_second_android_gets_another_flower(_env):
    _env["servers"] = _with("🤖 Rose")
    _, link, _ = await _press("act:vpn:issue:~wa")
    assert link.calls[0][1]["device_label"] == "🤖 Lily"


async def test_partial_node_failure_continues():
    cb, link, _ = await _press(
        "act:vpn:issue:~wi", link=Link(fail_nodes={"wooster"}), cfg=_cfg(wizard_settings_file=False)
    )
    assert last_edit(cb)[0].startswith("📶 <b>VPN · ")


async def test_all_nodes_failing_says_so_and_offers_help():
    cb, _, _ = await _press("act:vpn:issue:~wi", link=Link(fail_all=True))
    text, markup = last_edit(cb)
    assert "серверы сейчас не отвечают" in text and "позовите на помощь" in text
    assert button_texts(markup) == ["🔁 Попробовать ещё раз", "🙋 Позвать на помощь", "⬅️ Назад"]


async def test_create_refused_in_group():
    cb, link, _ = await _press("act:vpn:issue:~wi", chat_id=-100)
    assert cb.answered[0][1].get("show_alert")
    assert not [c for c in link.calls if c[0] == vpn_protocol.ACTION_ISSUE]


LABEL = "📱 iPhone"
KEY = vd.device_key(LABEL)


async def test_no_file_step_by_default_page_first(_env):
    _env["servers"] = _with(LABEL)
    cb, _, notifier = await _press(f"act:vpn:vpn_card:wbi{KEY}")
    assert cb.message.edits[-1].startswith("📶 <b>VPN · ")
    assert not notifier.documents


async def test_no_file_step_when_vless_already_worked(_env):
    other = _with("🤖 Android", hs="2026-10-01T10:00:00+00:00")
    for s, mine in zip(other, _with(LABEL), strict=True):
        s["device_usage"] += mine["device_usage"]
    _env["servers"] = other
    cb, _, _ = await _press(f"act:vpn:vpn_card:wai{KEY}")
    text, markup = last_edit(cb)
    assert text.startswith("📶 <b>VPN · ") and "Шаг" not in text
    ready = [b for b in all_buttons(markup) if b.text == "✅ Готово"][0]
    assert ready.callback_data.endswith(f":wdi{KEY}")


async def test_no_file_step_when_flag_off(_env):
    _env["servers"] = _with(LABEL)
    cb, _, _ = await _press(f"act:vpn:vpn_card:wai{KEY}", cfg=_cfg(wizard_settings_file=False))
    assert cb.message.edits[-1].startswith("📶 <b>VPN · ")


async def test_own_handshake_still_page_step(_env):
    _env["servers"] = _with(LABEL, hs="2026-10-10T10:00:00+00:00")
    cb, _, _ = await _press(f"act:vpn:vpn_card:wai{KEY}")
    assert cb.message.edits[-1].startswith("📶 <b>VPN · ")


async def test_file_step_never_in_group(_env):
    _env["servers"] = _with(LABEL)
    _, _, notifier = await _press(f"act:vpn:vpn_card:wbi{KEY}", chat_id=-100)
    assert not notifier.documents


async def test_connect_step_has_subscription_button(_env):
    _env["servers"] = _with(LABEL)
    cb, _, _ = await _press(f"act:vpn:vpn_card:wci{KEY}")
    connect = all_buttons(last_edit(cb)[1])[0]
    assert connect.text == "➕ Добавить в Hiddify" and connect.url == ADD_URL


async def test_check_and_done_screens(_env):
    _env["servers"] = _with(LABEL)
    cb, _, _ = await _press(f"act:vpn:vpn_card:wdi{KEY}")
    text, markup = last_edit(cb)
    assert text == w.CHECK_TEXT and "«Нажмите для подключения»" in text and "Amnezia" not in text
    assert button_texts(markup) == ["✅ Да!", "❌ Нет"]
    cb, _, _ = await _press("act:vpn:vpn_card:wy")
    assert last_edit(cb)[0] == w.DONE_TEXT and "Amnezia" not in w.DONE_TEXT
    assert button_texts(last_edit(cb)[1]) == ["📶 На главную"]


async def test_fail_screen_and_other_country(_env):
    cb, _, _ = await _press(f"act:vpn:vpn_card:wfci{KEY}")
    text, markup = last_edit(cb)
    assert text == "Ничего страшного."
    assert button_texts(markup) == [
        "🔄 Обновить подписку в Hiddify",
        "🙋 Позвать на помощь",
        "⬅️ Назад к шагу",
    ]
    assert not any("Спросить Альфреда" in t for t in button_texts(markup))
    back = all_buttons(markup)[-1].callback_data
    assert back.endswith(f":wci{KEY}")
    cb, _, _ = await _press(f"act:vpn:vpn_card:woci{KEY}")
    assert last_edit(cb)[0] == w.OTHER_TEXT and "Amnezia" not in w.OTHER_TEXT


def _book():
    return SubscriptionBook([OWNER, GUEST_FULL])


async def test_help_notifies_owner_with_context_and_card_button(_env):
    _env["servers"] = _with(LABEL)
    cb, _, notifier = await _press(f"act:vpn:vpn_card:whci{KEY}", book=_book())
    assert len(notifier.sent) == 1
    chat, text = notifier.sent[0]
    assert chat == 1
    assert text.startswith(
        "⚠️ VPN: проблема у <b>Алексей</b> (@alex)\n"
        "Причина: Застрял(а) на шаге 1 из 1 (iPhone)\n"
        f"Устройство: {LABEL} · VLESS · Hiddify\n"
    )
    reply_btn, card_btn = notifier.markups[0].inline_keyboard[0]
    assert reply_btn.callback_data == "act:vpn:reply:778"
    assert card_btn.callback_data == "act:vpn:peers:g778"
    assert last_edit(cb)[0] == "✅ Передал владельцу. Ответ придёт сюда."


async def test_help_throttled_per_person(_env, monkeypatch):
    _env["servers"] = _with(LABEL)
    clock = [1000.0]
    monkeypatch.setattr(vpn_help.time, "monotonic", lambda: clock[0])
    book = _book()
    _, _, n1 = await _press(f"act:vpn:vpn_card:whci{KEY}", book=book)
    cb, _, n2 = await _press(f"act:vpn:vpn_card:whci{KEY}", book=book)
    assert len(n1.sent) == 1 and not n2.sent
    assert cb.answered[0][0] == ("Уже передал, ждите ответа.",)
    other, _, n3 = await _press(
        f"act:vpn:vpn_card:whci{KEY}", book=book, chat_id=779, sub=GUEST_FULL
    )
    assert len(n3.sent) == 1
    clock[0] += 601
    _, _, n4 = await _press(f"act:vpn:vpn_card:whci{KEY}", book=book)
    assert len(n4.sent) == 1


async def test_help_when_device_not_created(_env):
    _, _, notifier = await _press("act:vpn:vpn_card:whni", book=_book())
    assert "Причина: Не удалось подготовить подключение (iPhone)" in notifier.sent[0][1]


async def test_help_on_check_step_and_without_book(_env):
    _env["servers"] = _with(LABEL)
    _, _, notifier = await _press(f"act:vpn:vpn_card:whdi{KEY}", book=_book())
    assert "на проверке" in notifier.sent[0][1]
    cb, _, n = await _press(f"act:vpn:vpn_card:whdi{KEY}", book=None)
    assert not n.sent and "некому передать" in last_edit(cb)[0]


def test_every_wizard_callback_fits_64_bytes():
    key = "f" * 8
    markups = [w.intro_keyboard(), w.pick_keyboard(), vpn_keyboards.done_keyboard()]
    for p in w.PLATFORMS:
        platform = w.PLATFORMS[p]
        markups.append(w.create_failed_keyboard(p))
        for step in (w.CONNECT, w.CHECK, w.NOT_CREATED):
            markups.append(w.fail_keyboard(step, p, key))
            markups.append(w.back_to_step_keyboard(step, p, key, help_button=True))
            markups.append(w.unavailable_keyboard(step, p, key))
        for step in (w.CONNECT, w.CHECK):
            markups.append(w.step_keyboard(step, platform, key, page_url="https://x/s/t"))
    for markup in markups:
        for button in all_buttons(markup):
            if button.callback_data:
                assert len(button.callback_data.encode()) <= 64, button.callback_data
    assert ADMIN


def _online(*conns, node="jeeves", label="🇳🇱 Нидерланды"):
    return {"node": node, "label": label, "connections": list(conns)}


async def test_check_not_connected_offers_recheck_settings_help_home(_env):
    _env["servers"] = _with(LABEL)
    _env["online"] = [
        _online({"transport": "reality", "online": False, "seen_at": None}),
        _online(node="wooster", label="🇺🇸 США"),
    ]
    cb, _, _ = await _press(f"act:vpn:vpn_card:wdi{KEY}")
    assert _env["online_args"] == {"chat_id": 778, "device_label": LABEL}
    assert cb.message.edits[0] == f"⏳ Проверяю подключение «{LABEL}»…"
    text, markup = last_edit(cb)
    assert text == w.CHECK_TEXT and "Amnezia" not in text
    assert button_texts(markup) == ["✅ Да!", "❌ Нет"]
    cb, _, _ = await _press(all_buttons(markup)[0].callback_data)
    text, markup = last_edit(cb)
    assert text == w.not_connected_text(LABEL)
    assert f"профиль «VPN · {LABEL}»" in text and "Amnezia" not in text
    assert button_texts(markup) == [
        "🔄 Проверить ещё раз",
        "➕ Добавить в Hiddify",
        vpn_keyboards.CALL_FOR_HELP_TEXT,
        vpn_keyboards.HOME_TEXT,
    ]
    recheck, settings, help_, home = all_buttons(markup)
    assert recheck.callback_data == f"act:vpn:vpn_card:wei{KEY}"
    assert settings.url == ADD_URL
    assert help_.callback_data.endswith(f":whdi{KEY}")
    _env["online"] = [_online({"transport": "reality", "online": True, "seen_at": "x"})]
    cb, _, _ = await _press(recheck.callback_data)
    assert last_edit(cb)[0].startswith("🎉 Готово! Подключено через <b>VLESS · Hiddify</b>")
    cb, _, _ = await _press(home.callback_data)
    assert all_buttons(last_edit(cb)[1])[0].text == "➕ Добавить в Hiddify"


async def test_check_connected_names_method_and_freshest_server(_env):
    _env["servers"] = _with(LABEL)
    _env["online"] = [
        _online({"transport": "reality", "online": True, "seen_at": "2026-10-19T10:00:00+00:00"}),
        _online(
            {"transport": "awg", "online": True, "seen_at": "2026-10-19T10:05:00+00:00"},
            node="wooster",
            label="🇺🇸 США",
        ),
    ]
    cb, _, _ = await _press(f"act:vpn:vpn_card:wdi{KEY}")
    text, markup = last_edit(cb)
    assert text.startswith("🎉 Готово! Подключено через <b>AmneziaVPN</b>, сервер <b>🇺🇸 США</b>.")
    assert button_texts(markup) == [vpn_keyboards.HOME_TEXT]


def test_online_connection_ignores_offline_and_empty():
    assert w.online_connection([]) is None
    assert w.online_connection([_online({"transport": "awg", "online": False})]) is None
    assert w.online_connection([_online({"transport": "reality", "online": True})]) == (
        "reality",
        "🇳🇱 Нидерланды",
    )


async def test_home_with_single_device_puts_hiddify_buttons_first(_env):
    _env["servers"] = _with(LABEL)
    cb, _, _ = await _press("act:vpn:vpn_card")
    add, link = all_buttons(last_edit(cb)[1])[:2]
    assert (add.text, link.text) == ("➕ Добавить в Hiddify", "🔗 Ссылка подписки")
    assert add.url and add.callback_data is None and link.callback_data.endswith(f":k{KEY}")


async def test_home_with_two_devices_has_no_device_buttons(_env):
    servers = _with(LABEL)
    for s, other in zip(servers, _with("🤖 Android"), strict=True):
        s["device_usage"] += other["device_usage"]
    _env["servers"] = servers
    cb, _, _ = await _press("act:vpn:vpn_card")
    assert "🔗 Ссылка подписки" not in button_texts(last_edit(cb)[1])


async def test_add_to_hiddify_screen_sends_steps_with_store_and_bridge(_env):
    _env["servers"] = _with(LABEL)
    _, _, notifier = await _press(f"act:vpn:vpn_card:h{KEY}")
    assert notifier.sent[0][1] == w.connect_text(LABEL, SUB_ANSWER["singbox_url"], "i", VpnConfig())
    add = all_buttons(notifier.markups[0])[0]
    assert add.url == ADD_URL


async def test_subscription_link_screen_sends_link_and_qr(_env):
    _env["servers"] = _with(LABEL)
    _, _, notifier = await _press(f"act:vpn:vpn_card:k{KEY}")
    assert "<code>https://1.2.3.4:8444/sub/tok?format=singbox</code>" in notifier.sent[0][1]
    assert all_buttons(notifier.markups[0])[0].url == ADD_URL
    assert len(notifier.photos) == 1


async def test_hiddify_screens_refused_in_group(_env):
    _env["servers"] = _with(LABEL)
    _, _, notifier = await _press(f"act:vpn:vpn_card:k{KEY}", chat_id=-100)
    assert not notifier.sent and not notifier.photos


async def test_old_page_and_other_country_callbacks_still_work(_env):
    _env["servers"] = _with(LABEL)
    _, _, notifier = await _press(f"act:vpn:vpn_card:l{KEY}")
    assert "https://1.2.3.4:8444/s/tok" in notifier.sent[0][1]
    cb, _, _ = await _press(f"act:vpn:vpn_card:wbi{KEY}")
    assert last_edit(cb)[0].startswith("📶 <b>VPN · ")
