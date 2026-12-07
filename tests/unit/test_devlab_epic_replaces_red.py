from __future__ import annotations

import pytest

from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.hub.mcp_tools import Context, epic_submit
from sa_home_bot.devlab.hub.store import HubStore
from sa_home_bot.utils.process import run

CLIENT = "claude"
EXECUTOR = "mycraft"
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


async def claim(store):
    job = await store.queue.claim(EXECUTOR, [MODEL])
    assert job is not None
    return job


async def executor_finishes(store, job_id, name="f.txt", parent=None, content="x"):
    job = await store.queue.get_job(job_id)
    parent = parent or await git(store, "rev-parse", S.HEADS_REF_PREFIX + job.base_branch)
    sha = await commit(store, parent, name, content)
    await git(store, "update-ref", S.HEADS_REF_PREFIX + S.AGENT_BRANCH_PREFIX + job_id, sha)
    await store.queue.post_from_executor(job_id, S.MSG_DONE, {}, executor=EXECUTOR)
    return sha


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


async def test_submit_with_replaces_carries_red_tests_from_old_epic(store):
    old_tasks = plan(2)
    old_tasks[0]["profile"] = S.PROFILE_TESTER
    ctx = Context(store, CLIENT)
    old_result = await epic_submit(ctx, PROJECT, BASE, old_tasks)
    old_epic_id = old_result["epic"]["id"]

    tester_job = await claim(store)
    await finish_tester(store, tester_job.id, ["tests/unit/test_old.py::test_a"])

    new_tasks = plan(1)
    await epic_submit(ctx, PROJECT, BASE, new_tasks, replaces=old_epic_id)
    job = await claim(store)
    assert job.params[S.PARAM_EPIC_RED_TESTS] == ["tests/unit/test_old.py::test_a"]


async def test_submit_without_replaces_has_empty_red_tests(store):
    ctx = Context(store, CLIENT)
    await epic_submit(ctx, PROJECT, BASE, plan(1))
    job = await claim(store)
    assert job.params[S.PARAM_EPIC_RED_TESTS] == []


async def test_replaces_red_tests_merged_with_current_epic_tester(store):
    old_tasks = plan(2)
    old_tasks[0]["profile"] = S.PROFILE_TESTER
    ctx = Context(store, CLIENT)
    old_result = await epic_submit(ctx, PROJECT, BASE, old_tasks)
    old_epic_id = old_result["epic"]["id"]

    tester_job = await claim(store)
    await finish_tester(store, tester_job.id, ["tests/unit/test_old.py::test_a"])

    new_tasks = plan(3)
    new_tasks[0]["profile"] = S.PROFILE_TESTER
    new_tasks[2]["depends_on"] = [0]
    await epic_submit(ctx, PROJECT, BASE, new_tasks, replaces=old_epic_id)

    tester_job = await claim(store)
    assert tester_job.params[S.PARAM_EPIC_RED_TESTS] == []
    await finish_tester(store, tester_job.id, ["tests/unit/test_shared.py::test_x"])

    dev_job = await claim(store)
    expected = ["tests/unit/test_old.py::test_a", "tests/unit/test_shared.py::test_x"]
    assert dev_job.params[S.PARAM_EPIC_RED_TESTS] == expected
