from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / "src/sa_home_bot/devlab/skills/devlab/SKILL.md"
USAGE = ROOT / "src/sa_home_bot/devlab/hub/resources/usage.md"
CHANNEL = ROOT / "docs/devlab/channel.md"


def test_skill_mentions_session_level_and_channel():
    text = SKILL.read_text()
    assert "--session" in text
    assert "--level" in text
    assert "devlab-events" in text


def test_usage_mentions_events_and_channel():
    text = USAGE.read_text()
    assert "nodectl events" in text
    assert "devlab-events" in text


def test_channel_has_absolute_socket_path_and_session_header():
    text = CHANNEL.read_text()
    assert "./data/node.sock" not in text
    assert "X-Devlab-Session" in text
