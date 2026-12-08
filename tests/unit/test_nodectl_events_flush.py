from __future__ import annotations

import argparse
from unittest.mock import AsyncMock, MagicMock

import pytest

from sa_home_bot import nodectl


@pytest.fixture
def events_args():
    return argparse.Namespace(
        command="events",
        node=None,
        endpoint=None,
        type=None,
        session=None,
        level=None,
        token_file=None,
    )


def test_events_mode_sets_line_buffering(monkeypatch, events_args):
    calls = []
    def spy_reconfigure(**kwargs):
        calls.append(kwargs)

    fake_stdout = MagicMock()
    fake_stdout.reconfigure = spy_reconfigure

    monkeypatch.setattr(nodectl.sys, "stdout", fake_stdout)

    mock_client = AsyncMock()
    mock_client.connect = AsyncMock()
    mock_client.hello = AsyncMock(return_value=MagicMock(node="test-node"))
    mock_client.join = AsyncMock()
    mock_client.close = AsyncMock()

    monkeypatch.setattr(nodectl, "ProtoClient", MagicMock(return_value=mock_client))
    monkeypatch.setattr(nodectl, "_resolve_endpoint", lambda args: ("tcp://localhost:1234", "tok"))

    import asyncio
    asyncio.run(nodectl._run(events_args))

    assert any(kw.get("line_buffering") is True for kw in calls), (
        "nodectl events must call sys.stdout.reconfigure(line_buffering=True)"
    )
