from __future__ import annotations

import pytest

from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.hub.epic_plan import PlanTask
from sa_home_bot.devlab.hub.store import HubStore
from sa_home_bot.utils.process import run

CLIENT = "claude"
EXECUTOR = "mycraft"
MODEL = "qwen"
PROJECT = "demo"
BASE = "base/start"
S = protocol


def task(title, text):
    return PlanTask(title, text, "m")


def test_neighbors_note_lists_other_tasks_of_plan():
    from sa_home_bot.devlab.hub.epic_plan import neighbors_note

    tasks = [task("a", "сделать a"), task("b", "сделать b"), task("c", "сделать c")]
    assert neighbors_note(tasks, 1) == (
        "\n\n**Остальные задачи эпика:**\n"
        "- задача 0 (a): сделать a\n"
        "- задача 2 (c): сделать c\n"
    )


def test_neighbors_note_is_empty_without_other_tasks():
    from sa_home_bot.devlab.hub.epic_plan import neighbors_note

    assert neighbors_note([task("a", "сделать a")], 0) == ""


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


async def submit(store, tasks=None):
    return await store.epics.submit(CLIENT, PROJECT, BASE, plan() if tasks is None else tasks)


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


async def test_tester_task_text_carries_neighbors_block(store):
    tasks = plan(3)
    tasks[0]["profile"] = S.PROFILE_TESTER
    await submit(store, tasks)
    job = await claim(store)
    assert "**Остальные задачи эпика:**" in job.task
    assert "- задача 1 (шаг 1): # шаг 1" in job.task
    assert "- задача 2 (шаг 2): # шаг 2" in job.task
    assert job.task.count("# шаг 0") == 1


@pytest.mark.parametrize(("profile",), [("executor",), ("docs",)])
async def test_non_tester_task_text_has_no_neighbors_block(store, profile):
    tasks = plan(2)
    tasks[0]["profile"] = S.PROFILE_TESTER
    tasks[1]["profile"] = profile
    await submit(store, tasks)
    tester = await claim(store)
    await finish_tester(store, tester.id, [])
    developer = await claim(store)
    assert "**Остальные задачи эпика:**" not in developer.task
