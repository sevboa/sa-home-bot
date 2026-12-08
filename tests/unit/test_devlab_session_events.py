from __future__ import annotations

import json
from typing import Any

import pytest

from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.hub.mcp_tools import Context
from sa_home_bot.devlab.hub.store import HubStore

SESSION_ID = "sess-abc123"
PROJECT = "demo"
MODEL = "glm"
TASK = "# goal\nbounds: b"


def test_protocol_header_session():
    assert protocol.HEADER_SESSION == "X-Devlab-Session"


def test_protocol_msg_deviation():
    assert protocol.MSG_DEVIATION == "deviation"


def test_protocol_param_session():
    assert protocol.PARAM_SESSION == "session"


@pytest.mark.parametrize("name,value", [
    ("LEVEL_LOW", "low"),
    ("LEVEL_HIGH", "high"),
])
def test_protocol_level_constants(name, value):
    assert getattr(protocol, name) == value


def test_protocol_deviation_kinds():
    expected = frozenset({
        "step_rejected",
        "finish_rejected",
        "model_failed",
        "context_overflow",
        "stuck",
        "script_failed",
        "test_failed_red",
    })
    assert protocol.DEVIATION_KINDS == expected


def test_context_has_session_field():
    hints = Context.__annotations__
    assert "session" in hints


@pytest.fixture
async def store(tmp_path):
    (tmp_path / "hub").mkdir()
    s = HubStore(tmp_path / "hub")
    await s.open()
    yield s
    await s.close()


async def test_hub_queue_submit_stores_session_in_params(store):
    await store.queue.add_project(PROJECT)
    job = await store.queue.submit(
        client="laptop",
        project=PROJECT,
        model=MODEL,
        task=TASK,
        session=SESSION_ID,
    )
    assert job.params.get(protocol.PARAM_SESSION) == SESSION_ID


async def test_hub_queue_emit_job_includes_session_and_level(store):
    events: list[tuple[str, dict[str, Any]]] = []

    async def capture(name, data):
        events.append((name, data))

    store.queue._emitter = capture
    await store.queue.add_project(PROJECT)
    job = await store.queue.submit(
        client="laptop",
        project=PROJECT,
        model=MODEL,
        task=TASK,
        session=SESSION_ID,
    )
    await store.queue._emit_job(job, protocol.MSG_STARTED)
    assert len(events) >= 1
    event_name, event_data = events[-1]
    assert event_name == "devlab_job"
    assert event_data.get("session") == SESSION_ID
    assert "level" in event_data


async def test_hub_queue_emit_job_level_from_deviation_kind(store):
    events: list[tuple[str, dict[str, Any]]] = []

    async def capture(name, data):
        events.append((name, data))

    store.queue._emitter = capture
    await store.queue.add_project(PROJECT)
    job = await store.queue.submit(
        client="laptop",
        project=PROJECT,
        model=MODEL,
        task=TASK,
        session=SESSION_ID,
    )
    await store.queue._emit_job(job, "step_rejected")
    event_name, event_data = events[-1]
    assert event_data.get("level") == protocol.LEVEL_HIGH
    assert event_data.get("session") == SESSION_ID


async def test_epic_has_session_field():
    from sa_home_bot.devlab.hub.epics import Epic

    hints = Epic.__annotations__
    assert "session" in hints


async def test_hub_epics_enqueue_passes_session(store):
    from sa_home_bot.devlab.hub.epics import Epic, EpicTask

    await store.queue.add_project(PROJECT)
    epic_cols = (
        "id, client, project, base_branch, branch, status,"
        " question, created, finished, notes, priority"
    )
    epic_vals = (
        "epic1", "laptop", PROJECT, "base/x",
        "epic/epic1", "running", "", "2025-01-01T00:00:00",
        None, "", 0,
    )
    await store._db.conn.execute(
        f"INSERT INTO epics ({epic_cols})"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        epic_vals,
    )
    task_cols = (
        "epic_id, idx, title, task, model, profile,"
        " paths, depends_on, job_id, outcome, commit_sha,"
        " marked, failures, architect_job_id, architect_answers"
    )
    task_vals = (
        "epic1", 0, "task0", TASK, MODEL, "executor",
        "[]", "[]", None, "", "", None, 0, None, 0,
    )
    await store._db.conn.execute(
        f"INSERT INTO epic_tasks ({task_cols})"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        task_vals,
    )
    await store._db.conn.commit()
    epic = Epic(
        id="epic1",
        client="laptop",
        project=PROJECT,
        base_branch="base/x",
        branch="epic/epic1",
        status="running",
        question="",
        created="2025-01-01T00:00:00",
        finished=None,
        session=SESSION_ID,
    )
    task = EpicTask(
        idx=0,
        title="task0",
        task=TASK,
        model=MODEL,
        profile="executor",
        paths=[],
        depends_on=[],
        job_id=None,
        outcome="",
        commit="",
        marked=None,
        failures=0,
        architect_job_id=None,
        architect_answers=0,
    )
    await store.epics._enqueue(epic, task, [task])
    cur = await store._db.conn.execute(
        "SELECT params FROM jobs"
        " WHERE id = (SELECT job_id FROM epic_tasks"
        " WHERE epic_id = ? AND idx = ?)",
        ("epic1", 0),
    )
    row = await cur.fetchone()
    assert row is not None
    params = json.loads(row["params"])
    assert params.get(protocol.PARAM_SESSION) == SESSION_ID
