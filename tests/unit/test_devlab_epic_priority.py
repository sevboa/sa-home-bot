from __future__ import annotations

import pytest

from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.hub.errors import HubError
from sa_home_bot.devlab.hub.store import HubStore
from sa_home_bot.utils.process import run

CLIENT = "claude"
MODEL = "qwen"
PROJECT = "demo"
BASE = "base/start"
S = protocol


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


@pytest.fixture
async def store(tmp_path):
    hub_store = HubStore(tmp_path)
    await hub_store.open()
    await hub_store.add_project(PROJECT)
    await git(
        hub_store,
        "update-ref",
        S.HEADS_REF_PREFIX + BASE,
        await commit(hub_store, None, "a.txt", "base"),
    )
    yield hub_store
    await hub_store.close()


def repo_of(store):
    return str(store.git_root / f"{PROJECT}{S.GIT_REPO_SUFFIX}")


async def git(store, *argv):
    result = await run(["git", "--git-dir", repo_of(store), *argv])
    assert result.returncode == 0, result.stderr_text
    return result.stdout_text.strip()


async def commit(store, parent, name, content):
    blob = await git_input(store, content)
    base_tree = await git(store, "rev-parse", f"{parent}^{{tree}}") if parent else None
    lines = []
    if base_tree:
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


async def test_submit_with_priority_sets_all_jobs(store):
    await store.epics.submit(CLIENT, PROJECT, BASE, plan(), priority=5)
    jobs = await store.queue.list_jobs(CLIENT)
    assert len(jobs) >= 1
    for job in jobs:
        assert job.priority == 5


async def test_submit_without_priority_defaults_to_zero(store):
    await store.epics.submit(CLIENT, PROJECT, BASE, plan())
    jobs = await store.queue.list_jobs(CLIENT)
    assert len(jobs) >= 1
    for job in jobs:
        assert job.priority == 0


async def test_submit_with_negative_priority(store):
    await store.epics.submit(CLIENT, PROJECT, BASE, plan(), priority=-1)
    jobs = await store.queue.list_jobs(CLIENT)
    assert len(jobs) >= 1
    for job in jobs:
        assert job.priority == -1


async def test_submit_with_bool_priority_raises(store):
    with pytest.raises(HubError):
        await store.epics.submit(CLIENT, PROJECT, BASE, plan(), priority=True)


async def test_submit_with_string_priority_raises(store):
    with pytest.raises(HubError):
        await store.epics.submit(CLIENT, PROJECT, BASE, plan(), priority="high")


async def test_replaces_with_new_priority(store):
    old = await store.epics.submit(CLIENT, PROJECT, BASE, plan(), priority=1)
    await store.epics.delete(old["id"])
    new = await store.epics.submit(CLIENT, PROJECT, BASE, plan(), priority=9)
    jobs = await store.queue.list_jobs(CLIENT)
    new_epic_jobs = [j for j in jobs if j.params.get(protocol.PARAM_EPIC) == new["id"]]
    for job in new_epic_jobs:
        assert job.priority == 9


async def test_architect_job_gets_epic_priority(store):
    await store.epics.submit(
        CLIENT, PROJECT, BASE, plan(1), priority=7, notes="архитектор"
    )
    jobs = await store.queue.list_jobs(CLIENT)
    assert len(jobs) >= 1
    for job in jobs:
        assert job.priority == 7
