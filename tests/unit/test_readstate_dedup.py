from __future__ import annotations

from sa_home_bot.devlab.agent.readstate import UNCHANGED_NOTE, RepeatLog

DIGEST = "abc123"
PATH = "f"


def test_covering_call_returns_earliest_not_max():
    log = RepeatLog()
    log.check(PATH, DIGEST, 50, 100, 20)
    log.check(PATH, DIGEST, 100, 130, 43)
    result = log.check(PATH, DIGEST, 50, 100, 45)
    expected = UNCHANGED_NOTE.format(path=PATH, call=20)
    assert result == expected


def test_sync_removes_calls_not_in_context():
    log = RepeatLog()
    log.check(PATH, DIGEST, 50, 100, 20)
    log.check(PATH, DIGEST, 100, 130, 43)
    log.sync({43})
    result = log.check(PATH, DIGEST, 50, 100, 46)
    assert result == ""


def test_sync_keeps_only_live_calls_in_note():
    log = RepeatLog()
    log.check(PATH, DIGEST, 50, 100, 20)
    log.check(PATH, DIGEST, 100, 130, 43)
    log.sync({20, 43})
    result = log.check(PATH, DIGEST, 60, 120, 47)
    note_call = int(result.split("call ")[1].split(" ")[0])
    assert note_call in {20, 43}


def test_sync_empty_set_forgets_all():
    log = RepeatLog()
    log.check(PATH, DIGEST, 50, 100, 20)
    log.check(PATH, DIGEST, 100, 130, 43)
    log.sync(set())
    result = log.check(PATH, DIGEST, 50, 100, 46)
    assert result == ""
