from __future__ import annotations

import pytest

from sa_home_bot.devlab import protocol


@pytest.fixture
def session_id():
    return "test-session-42"


@pytest.fixture
def make_event(session_id):
    def _make(**overrides):
        base = {
            "job_id": "job-001",
            "kind": protocol.MSG_STEP_DONE,
            "project": "demo",
            "epic": "",
            "profile": "",
            "text": "шаг сделан",
            "session": session_id,
            "level": protocol.LEVEL_LOW,
        }
        base.update(overrides)
        return base
    return _make


async def test_on_event_passes_matching_session_low(make_event, session_id):
    from sa_home_bot.devlab.channel import ChannelServer

    sent: list[str] = []

    async def send(line: str) -> None:
        sent.append(line)

    server = ChannelServer(session=session_id, detail=protocol.LEVEL_LOW, send=send)
    event = make_event(level=protocol.LEVEL_LOW)
    result = await server.on_event(event)
    assert result is True
    assert len(sent) == 1
    expected = (
        "devlab_job job_id=job-001 kind=step_done project=demo epic= "
        "profile= text=шаг сделан session=test-session-42 level=low"
    )
    assert sent[0] == expected


async def test_on_event_filters_different_session(make_event, session_id):
    from sa_home_bot.devlab.channel import ChannelServer

    sent: list[str] = []

    async def send(line: str) -> None:
        sent.append(line)

    server = ChannelServer(session=session_id, detail=protocol.LEVEL_LOW, send=send)
    event = make_event(session="other-session", level=protocol.LEVEL_LOW)
    result = await server.on_event(event)
    assert result is False
    assert len(sent) == 0


async def test_on_event_filters_high_level_when_detail_low(make_event, session_id):
    from sa_home_bot.devlab.channel import ChannelServer

    sent: list[str] = []

    async def send(line: str) -> None:
        sent.append(line)

    server = ChannelServer(session=session_id, detail=protocol.LEVEL_LOW, send=send)
    event = make_event(level=protocol.LEVEL_HIGH)
    result = await server.on_event(event)
    assert result is False
    assert len(sent) == 0


async def test_on_event_passes_high_level_when_detail_high(make_event, session_id):
    from sa_home_bot.devlab.channel import ChannelServer

    sent: list[str] = []

    async def send(line: str) -> None:
        sent.append(line)

    server = ChannelServer(session=session_id, detail=protocol.LEVEL_HIGH, send=send)
    event = make_event(level=protocol.LEVEL_HIGH)
    result = await server.on_event(event)
    assert result is True
    assert len(sent) == 1


async def test_on_event_passes_low_level_when_detail_high(make_event, session_id):
    from sa_home_bot.devlab.channel import ChannelServer

    sent: list[str] = []

    async def send(line: str) -> None:
        sent.append(line)

    server = ChannelServer(session=session_id, detail=protocol.LEVEL_HIGH, send=send)
    event = make_event(level=protocol.LEVEL_LOW)
    result = await server.on_event(event)
    assert result is True
    assert len(sent) == 1


async def test_set_detail_changes_level(make_event, session_id):
    from sa_home_bot.devlab.channel import ChannelServer

    sent: list[str] = []

    async def send(line: str) -> None:
        sent.append(line)

    server = ChannelServer(session=session_id, detail=protocol.LEVEL_LOW, send=send)
    server.set_detail(protocol.LEVEL_HIGH)

    event = make_event(level=protocol.LEVEL_HIGH)
    result = await server.on_event(event)
    assert result is True
    assert len(sent) == 1


async def test_set_detail_invalid_level_raises(make_event, session_id):
    from sa_home_bot.devlab.channel import ChannelServer

    sent: list[str] = []

    async def send(line: str) -> None:
        sent.append(line)

    server = ChannelServer(session=session_id, detail=protocol.LEVEL_LOW, send=send)
    with pytest.raises(ValueError):
        server.set_detail("invalid")


async def test_on_event_non_devlab_job_returns_false(make_event, session_id):
    from sa_home_bot.devlab.channel import ChannelServer

    sent: list[str] = []

    async def send(line: str) -> None:
        sent.append(line)

    server = ChannelServer(session=session_id, detail=protocol.LEVEL_LOW, send=send)
    event = make_event()
    event["type"] = "other_event"
    result = await server.on_event(event)
    assert result is False
    assert len(sent) == 0
