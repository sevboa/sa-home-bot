from __future__ import annotations

import pytest

from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.hub import mcp_tools, repos
from sa_home_bot.devlab.hub.errors import HubError
from sa_home_bot.devlab.hub.store import HubStore
from sa_home_bot.utils.process import run

CLIENT = "claude"
EXECUTOR = "mycraft"
MODEL = "qwen"
PROJECT = "demo"
BASE = "base/start"
S = protocol
NOTE = "решения: план в plans/epic.json, образец — test_devlab_epics, agent/* не трогаем"
OTHER_NOTE = "новая записка"


def plan(count=3):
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


async def executor_finishes(store, job_id, name="f.txt", parent=None, content="x"):
    job = await store.queue.get_job(job_id)
    parent = parent or await git(store, "rev-parse", S.HEADS_REF_PREFIX + job.base_branch)
    sha = await commit(store, parent, name, content)
    await git(store, "update-ref", S.HEADS_REF_PREFIX + S.AGENT_BRANCH_PREFIX + job_id, sha)
    await store.queue.post_from_executor(job_id, S.MSG_DONE, {}, executor=EXECUTOR)
    return sha


async def claim(store):
    job = await store.queue.claim(EXECUTOR, [MODEL])
    assert job is not None
    return job


async def test_submit_without_notes_keeps_empty_note_and_old_behaviour(store):
    view = await store.epics.submit(CLIENT, PROJECT, BASE, plan())
    assert view[S.FIELD_NOTES] == ""
    assert view["status"] == S.EPIC_RUNNING
    assert view["current"] == 0
    jobs = await store.queue.list_jobs(CLIENT)
    assert len(jobs) == 1
    assert jobs[0].params[S.PARAM_EPIC] == view["id"]


async def test_submit_with_notes_shows_note_while_running(store):
    view = await store.epics.submit(CLIENT, PROJECT, BASE, plan(), notes=NOTE)
    assert view[S.FIELD_NOTES] == NOTE
    job = await claim(store)
    assert job.params[S.PARAM_EPIC] == view["id"]
    await executor_finishes(store, job.id, name="f0.txt")
    mid = await store.epics.view(CLIENT, view["id"])
    assert mid["status"] == S.EPIC_RUNNING
    assert mid[S.FIELD_NOTES] == NOTE


async def test_note_survives_waiting_owner_on_merge_conflict(store):
    view = await store.epics.submit(CLIENT, PROJECT, BASE, plan(2), notes=NOTE)
    job = await claim(store)
    base = await git(store, "rev-parse", S.HEADS_REF_PREFIX + BASE)
    await git(
        store,
        "update-ref",
        S.HEADS_REF_PREFIX + view["branch"],
        await commit(store, base, "a.txt", "left"),
    )
    await executor_finishes(store, job.id, name="a.txt", parent=base, content="right")
    now = await store.epics.view(CLIENT, view["id"])
    assert now["status"] == S.EPIC_WAITING_OWNER
    assert now[S.FIELD_NOTES] == NOTE


async def test_done_epic_erases_note(store):
    view = await store.epics.submit(CLIENT, PROJECT, BASE, plan(1), notes=NOTE)
    job = await claim(store)
    await executor_finishes(store, job.id, name="f0.txt")
    final = await store.epics.view(CLIENT, view["id"])
    assert final["status"] == S.EPIC_DONE
    assert final["current"] is None
    assert final["finished"]
    assert final[S.FIELD_NOTES] == ""


async def test_stopped_epic_erases_note_and_resume_keeps_it_empty(store):
    view = await store.epics.submit(CLIENT, PROJECT, BASE, plan(2), notes=NOTE)
    await claim(store)
    result = await store.epics.stop(view["id"])
    assert result == {"id": view["id"], "status": S.EPIC_STOPPED}
    now = await store.epics.view(CLIENT, view["id"])
    assert now["status"] == S.EPIC_STOPPED
    assert now[S.FIELD_NOTES] == ""
    await store.epics.resume(view["id"])
    resumed = await store.epics.view(CLIENT, view["id"])
    assert resumed["status"] == S.EPIC_RUNNING
    assert resumed[S.FIELD_NOTES] == ""
    await store.epics.resume_all()
    assert (await store.epics.view(CLIENT, view["id"]))[S.FIELD_NOTES] == ""


async def test_mcp_submit_passes_note_and_replaces_carries_old_note(store):
    ctx = mcp_tools.Context(store, CLIENT)
    old = (await mcp_tools.epic_submit(ctx, PROJECT, BASE, plan(1), notes=NOTE))["epic"]
    assert old[S.FIELD_NOTES] == NOTE
    new = (await mcp_tools.epic_submit(ctx, PROJECT, BASE, plan(2), replaces=old["id"]))["epic"]
    assert new["id"] != old["id"]
    assert new[S.FIELD_NOTES] == NOTE
    with pytest.raises(HubError, match="нет"):
        await store.epics.view(CLIENT, old["id"])
    assert not await repos.branch_exists(store.git_root, PROJECT, old["branch"])


async def test_mcp_submit_with_explicit_note_overrides_carried_one(store):
    ctx = mcp_tools.Context(store, CLIENT)
    old = (await mcp_tools.epic_submit(ctx, PROJECT, BASE, plan(1), notes=NOTE))["epic"]
    new = (await mcp_tools.epic_submit(
        ctx, PROJECT, BASE, plan(2), notes=OTHER_NOTE, replaces=old["id"]
    ))["epic"]
    assert new[S.FIELD_NOTES] == OTHER_NOTE


async def test_rejected_plan_keeps_old_note(store):
    ctx = mcp_tools.Context(store, CLIENT)
    old = (await mcp_tools.epic_submit(ctx, PROJECT, BASE, plan(1), notes=NOTE))["epic"]
    with pytest.raises(HubError, match="план отклонён"):
        await mcp_tools.epic_submit(ctx, PROJECT, BASE, plan(1) * 2, replaces=old["id"])
    assert (await store.epics.view(CLIENT, old["id"]))[S.FIELD_NOTES] == NOTE
