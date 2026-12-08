from __future__ import annotations

import json
from typing import Any

import pytest

from sa_home_bot.devlab import protocol as S
from sa_home_bot.devlab.hub.mcp_tools import Context, epic_submit
from sa_home_bot.devlab.hub.store import HubStore
from sa_home_bot.utils.process import run

PROJECT = "demo"
BASE = "base/start"
CLIENT = "claude"
EXECUTOR = "mycraft"
MODEL = "qwen"


class RecordingEmitter:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, event_type: str, data: dict[str, Any]) -> None:
        self.events.append((event_type, data))


@pytest.fixture
async def store(tmp_path):
    emitter = RecordingEmitter()
    hub_store = HubStore(tmp_path, emitter=emitter)
    await hub_store.open()
    await hub_store.add_project(PROJECT)
    await git(
        hub_store,
        "update-ref",
        S.HEADS_REF_PREFIX + BASE,
        await commit(hub_store, None, "a.txt", "base"),
    )
    yield hub_store, emitter
    await hub_store.close()


def repo_of(store):
    return str(store.git_root / f"{PROJECT}{S.GIT_REPO_SUFFIX}")


async def git(store, *argv):
    result = await run(["git", "--git-dir", repo_of(store), *argv])
    assert result.returncode == 0, result.stderr_text
    return result.stdout_text.strip()


async def commit(store, parent, name, content):
    blob = await git_input(store, content)
    lines = []
    if parent:
        base_tree = await git(store, "rev-parse", f"{parent}^{{tree}}")
        listing = await git(store, "ls-tree", base_tree)
        lines = [line for line in listing.splitlines() if not line.endswith("\t" + name)]
    lines.append(f"100644 blob {blob}\t{name}")
    tree = await mktree(store, "\n".join(lines) + "\n")
    args = ["-c", "user.name=t", "-c", "user.email=t@t", "commit-tree", tree, "-m", name]
    if parent:
        args += ["-p", parent]
    return await git(store, *args)


async def git_input(store, content):
    result = await run(
        ["git", "--git-dir", repo_of(store), "hash-object", "-w", "--stdin"],
        input=content.encode(),
    )
    return result.stdout_text.strip()


async def mktree(store, entries):
    result = await run(["git", "--git-dir", repo_of(store), "mktree"], input=entries.encode())
    assert result.returncode == 0, result.stderr_text
    return result.stdout_text.strip()


def plan(count=2):
    return [
        {
            "title": f"шаг {i}",
            "goal": f"# шаг {i}",
            "bounds": "b",
            "model": MODEL,
            "paths": [f"src/m{i}.py", f"tests/unit/test_m{i}.py"],
            "depends_on": [i - 1] if i else [],
        }
        for i in range(count)
    ]


async def finish_tester(store, job_id, tests):
    items = "".join(f"\n- {test}" for test in tests)
    summary = "готово\n\n" + S.RED_TESTS_MARKER + items
    job = await store.queue.get_job(job_id)
    parent = await git(store, "rev-parse", S.HEADS_REF_PREFIX + job.base_branch)
    sha = await commit(store, parent, f"{job_id}.txt", "x")
    await git(store, "update-ref", S.HEADS_REF_PREFIX + S.AGENT_BRANCH_PREFIX + job_id, sha)
    await store.queue.post_from_executor(
        job_id, S.MSG_DONE, {S.PAYLOAD_SUMMARY: summary}, executor=EXECUTOR
    )


async def test_stop_queued_emits_job_with_stopped_kind(store):
    hub_store, emitter = store
    job = await hub_store.queue.submit(CLIENT, PROJECT, MODEL, "task")
    assert job.status == S.STATUS_QUEUED
    emitter.events.clear()
    await hub_store.queue.post_from_client(CLIENT, job.id, S.MSG_STOP, {})
    stopped_events = [
        (et, d) for et, d in emitter.events
        if et == S.EVENT_TYPE_DEVLAB_JOB and d["kind"] == S.MSG_STOPPED
    ]
    assert len(stopped_events) == 1
    assert stopped_events[0][1]["job_id"] == job.id


async def test_stop_running_emits_single_stopped(store):
    hub_store, emitter = store
    job = await hub_store.queue.submit(CLIENT, PROJECT, MODEL, "task")
    await hub_store.queue.claim(EXECUTOR, [MODEL])
    emitter.events.clear()
    await hub_store.queue.post_from_client(CLIENT, job.id, S.MSG_STOP, {})
    await hub_store.queue.post_from_executor(job.id, S.MSG_STOPPED, {}, executor=EXECUTOR)
    stopped_events = [
        (et, d) for et, d in emitter.events
        if et == S.EVENT_TYPE_DEVLAB_JOB and d["kind"] == S.MSG_STOPPED
    ]
    assert len(stopped_events) == 1


async def test_enqueue_dev_updates_carried_red(store):
    hub_store, _emitter = store
    ctx = Context(hub_store, CLIENT)

    old_tasks = plan(2)
    old_tasks[0]["profile"] = S.PROFILE_TESTER
    old_result = await epic_submit(ctx, PROJECT, BASE, old_tasks)
    old_epic_id = old_result["epic"]["id"]

    old_tester_job = await hub_store.queue.claim(EXECUTOR, [MODEL])
    assert old_tester_job is not None
    await finish_tester(
        hub_store,
        old_tester_job.id,
        ["tests/a.py::t1", "tests/a.py::t2", "tests/b.py::t3"],
    )

    new_tasks = plan(2)
    new_tasks[0]["profile"] = S.PROFILE_TESTER
    new_tasks[0]["paths"] = ["tests/a.py"]
    new_result = await epic_submit(ctx, PROJECT, BASE, new_tasks, replaces=old_epic_id)
    new_epic_id = new_result["epic"]["id"]

    new_tester_job = await hub_store.queue.claim(EXECUTOR, [MODEL])
    assert new_tester_job is not None
    await finish_tester(hub_store, new_tester_job.id, ["tests/a.py::t1"])

    dev_job = await hub_store.queue.claim(EXECUTOR, [MODEL])
    assert dev_job is not None

    epic = await hub_store.epics._load(new_epic_id)
    carried = json.loads(epic.carried_red) if epic.carried_red else []
    assert carried == ["tests/a.py::t1", "tests/a.py::t2", "tests/b.py::t3"]

    dev_job_full = await hub_store.queue.get_job(dev_job.id)
    red_tests = dev_job_full.params.get(S.PARAM_EPIC_RED_TESTS, [])
    assert red_tests == ["tests/a.py::t1", "tests/b.py::t3"]


async def test_red_tests_match_last_tester_run(store):
    hub_store, _emitter = store
    tasks = plan(2)
    tasks[0]["profile"] = S.PROFILE_TESTER
    ctx = Context(hub_store, CLIENT)
    await epic_submit(ctx, PROJECT, BASE, tasks)

    tester_job = await hub_store.queue.claim(EXECUTOR, [MODEL])
    assert tester_job is not None

    await finish_tester(hub_store, tester_job.id, ["test_c.py::test_z"])

    dev_job = await hub_store.queue.claim(EXECUTOR, [MODEL])
    assert dev_job is not None

    dev_job_full = await hub_store.queue.get_job(dev_job.id)
    red_tests = dev_job_full.params.get(S.PARAM_EPIC_RED_TESTS, [])
    assert "test_c.py::test_z" in red_tests
