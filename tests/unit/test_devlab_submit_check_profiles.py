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
TEST_FILE = "tests/unit/test_check_profiles.py"
EXIT_HINT = "тестер в depends_on или эпик через архитектора"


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
    listing = []
    if base_tree:
        listing = (await git(store, "ls-tree", "-r", "--full-name", base_tree)).splitlines()
    items = []
    for line in listing:
        prefix, _, path = line.partition("\x09")
        if path != name:
            items.append((prefix, path))
    items.append((f"100644 blob {blob}", name))
    tree = await build_tree(store, items)
    args = ["-c", "user.name=t", "-c", "user.email=t@t", "commit-tree", tree, "-m", name]
    if parent:
        args += ["-p", parent]
    return await git(store, *args)


async def build_tree(store, items):
    dirs = {}
    top = []
    for prefix, path in items:
        if "/" in path:
            head, rest = path.split("/", 1)
            dirs.setdefault(head, []).append((prefix, rest))
        else:
            top.append(prefix + "\x09" + path)
    for head, sub in dirs.items():
        sha = await build_tree(store, sub)
        top.append(f"040000 tree {sha}\x09{head}")
    return await mktree(store, "\x0a".join(top) + "\x0a")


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


def bounds(check=None):
    lines = ["**Менять можно только** tests/unit/test_check_profiles.py."]
    if check:
        lines.append(f"Разработчик: «{check}. Тест не меняй».")
    return "\n".join(lines)


async def submit(
    store,
    goal="цель",
    bounds_text=None,
    base_branch=BASE,
    depends_on=None,
    profile=protocol.DEFAULT_PROFILE,
):
    ctx = mcp_tools.Context(store, CLIENT)
    return await mcp_tools.submit(
        ctx,
        PROJECT,
        MODEL,
        goal,
        bounds_text or bounds(),
        base_branch=base_branch,
        depends_on=depends_on or [],
        profile=profile,
    )


async def test_submit_without_check_line_keeps_old_behaviour(store):
    view = await submit(store)
    job = await store.queue.get_job(view["job"]["id"])
    assert "цель" in job.task
    assert "tests/unit/test_check_profiles.py" in job.task
    assert job.params[S.PARAM_PROFILE] == protocol.DEFAULT_PROFILE
    assert job.base_branch == BASE


async def test_submit_accepts_check_file_in_base_branch_tests(store):
    parent = await git(store, "rev-parse", S.HEADS_REF_PREFIX + BASE)
    sha = await commit(store, parent, TEST_FILE, "def test_ok():\n    assert True\n")
    await git(store, "update-ref", S.HEADS_REF_PREFIX + BASE, sha)
    assert TEST_FILE in await repos.tests_listing(store.git_root, PROJECT, BASE)
    view = await submit(store, bounds_text=f"Проверка: {TEST_FILE}")
    job = await store.queue.get_job(view["job"]["id"])
    assert f"Проверка: {TEST_FILE}" in job.task


async def test_submit_accepts_check_file_in_tester_dep_task(store):
    dep = await store.queue.submit(
        CLIENT, PROJECT, MODEL, f"тест {TEST_FILE}\nПроверка: {TEST_FILE}",
        profile=protocol.PROFILE_TESTER,
    )
    view = await submit(
        store,
        bounds_text=f"Проверка: {TEST_FILE}",
        base_branch="",
        depends_on=[dep.id],
    )
    job = await store.queue.get_job(view["job"]["id"])
    assert job.base_branch == protocol.AGENT_BRANCH_PREFIX + dep.id


async def test_submit_rejects_check_file_missing_everywhere(store):
    with pytest.raises(HubError, match=TEST_FILE) as exc:
        await submit(store, bounds_text=f"Проверка: {TEST_FILE}")
    assert EXIT_HINT in str(exc.value)


@pytest.mark.parametrize(
    ("profile",),
    [("executor-code",), ("executor-code-free",)],
)
async def test_submit_rejects_check_file_for_developer_profiles(store, profile):
    with pytest.raises(HubError, match=TEST_FILE) as exc:
        await submit(store, bounds_text=f"Проверка: {TEST_FILE}", profile=profile)
    assert EXIT_HINT in str(exc.value)


async def test_submit_rejects_missing_of_multi_check_line(store):
    parent = await git(store, "rev-parse", S.HEADS_REF_PREFIX + BASE)
    sha = await commit(store, parent, TEST_FILE, "def test_ok():\n    assert True\n")
    await git(store, "update-ref", S.HEADS_REF_PREFIX + BASE, sha)
    missing = "tests/unit/test_other_check.py"
    with pytest.raises(HubError, match=missing) as exc:
        await submit(
            store,
            bounds_text=f"Проверка: {TEST_FILE}, {missing}",
            profile="executor-code",
        )
    assert EXIT_HINT in str(exc.value)


async def test_submit_accepts_multi_check_line_when_both_in_base(store):
    parent = await git(store, "rev-parse", S.HEADS_REF_PREFIX + BASE)
    sha = await commit(store, parent, TEST_FILE, "def test_ok():\n    assert True\n")
    other = "tests/unit/test_other_check.py"
    sha = await commit(store, sha, other, "def test_other():\n    assert True\n")
    await git(store, "update-ref", S.HEADS_REF_PREFIX + BASE, sha)
    view = await submit(
        store, bounds_text=f"Проверка: {TEST_FILE}, {other}", profile="executor-code"
    )
    job = await store.queue.get_job(view["job"]["id"])
    assert f"Проверка: {TEST_FILE}, {other}" in job.task


@pytest.mark.parametrize(("profile",), [("tester",), ("architect",)])
async def test_submit_skips_check_for_non_developer_profiles(store, profile):
    view = await submit(
        store, bounds_text=f"Проверка: {TEST_FILE}", base_branch=BASE, profile=profile
    )
    job = await store.queue.get_job(view["job"]["id"])
    assert job.params[S.PARAM_PROFILE] == profile


async def test_submit_rejects_check_file_in_non_tester_dep(store):
    dep = await store.queue.submit(
        CLIENT, PROJECT, MODEL, f"тест {TEST_FILE}\nПроверка: {TEST_FILE}"
    )
    with pytest.raises(HubError, match=TEST_FILE) as exc:
        await submit(
            store,
            bounds_text=f"Проверка: {TEST_FILE}",
            base_branch="",
            depends_on=[dep.id],
        )
    assert EXIT_HINT in str(exc.value)
