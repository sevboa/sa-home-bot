from __future__ import annotations

import pytest

from sa_home_bot.devlab import protocol
from sa_home_bot.devlab.hub.store import HubStore
from sa_home_bot.utils.process import run

CLIENT = "claude"
EXECUTOR = "mycraft"
MODEL = "qwen"
PROJECT = "demo"
BASE = "base/start"
NOTE = "правь ветку аккуратно"
QUESTION = "какой файл править для теста?"
TAIL = "правь src/m0.py и верни задание"
TAIL_MULTI = "правь src/m0.py\nПояснение: деталь"
TEST_A = "tests/unit/test_m0.py::test_a"
REMARK = TEST_A + " — тест не проверяет кейс"
RAZBOR = "сейчас не могу ответить"
PLAIN = "просто итог без метки"
S = protocol


def plan(count=2):
    return [
        {
            "title": f"заголовок {i}",
            "task": f"# тело {i}",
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


async def claim(store):
    job = await store.queue.claim(EXECUTOR, [MODEL])
    assert job is not None
    return job


async def fail(store):
    job = await claim(store)
    await store.queue.post_from_executor(job.id, S.MSG_FAILED, {}, executor=EXECUTOR)
    return job


async def submit(store, tasks=None):
    return await store.epics.submit(
        CLIENT, PROJECT, BASE, plan() if tasks is None else tasks, notes=NOTE
    )


async def ask_question(store, job_id, text):
    await store.queue.post_from_executor(
        job_id, S.MSG_QUESTION, {S.PAYLOAD_TEXT: text}, executor=EXECUTOR
    )


async def architect_jobs(store):
    jobs = await store.queue.list_jobs(CLIENT)
    return [job for job in jobs if job.params.get(S.PARAM_PROFILE) == S.PROFILE_ARCHITECT_ANSWER]


async def reopen_setup(store):
    tasks = plan()
    tasks[0]["profile"] = S.PROFILE_TESTER
    view = await submit(store, tasks)
    tester = await claim(store)
    await finish_tester(store, tester.id, [TEST_A])
    worker = await claim(store)
    assert worker.params[S.PARAM_EPIC_RED_TESTS] == [TEST_A]
    return view, tester, worker


@pytest.mark.parametrize(
    "tail",
    [TAIL, TAIL_MULTI],
    ids=["одна строка", "несколько строк"],
)
async def test_answer_label_passes_tail_to_waiting_job(store, tail):
    view = await submit(store)
    job = await claim(store)
    await ask_question(store, job.id, QUESTION)
    architects = await architect_jobs(store)
    assert len(architects) == 1
    await store.queue.post_from_executor(
        architects[0].id,
        S.MSG_DONE,
        {S.PAYLOAD_SUMMARY: S.ANSWER_REPLY + tail},
        executor=EXECUTOR,
    )
    messages = await store.queue.poll(job_id=job.id)
    answers = [m for m in messages if m.kind == S.MSG_ANSWER]
    assert len(answers) == 1
    assert answers[0].payload[S.PAYLOAD_TEXT] == tail
    assert (await store.queue.get_job(job.id)).status == S.STATUS_RUNNING
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_RUNNING
    assert view["question"] == ""
    assert len(await architect_jobs(store)) == 1


async def test_answer_label_resumes_failed_job(store):
    view = await submit(store)
    job = await claim(store)
    await fail(store)
    await fail(store)
    architects = await architect_jobs(store)
    assert len(architects) == 1
    await store.queue.post_from_executor(
        architects[0].id,
        S.MSG_DONE,
        {S.PAYLOAD_SUMMARY: S.ANSWER_REPLY + TAIL},
        executor=EXECUTOR,
    )
    messages = await store.queue.poll(job_id=job.id)
    resumes = [m for m in messages if m.kind == S.MSG_RESUME]
    assert len(resumes) == 1
    assert resumes[0].payload[S.PAYLOAD_TEXT] == TAIL
    assert (await store.queue.get_job(job.id)).status == S.STATUS_QUEUED
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_RUNNING
    assert view["question"] == ""
    assert view["tasks"][0]["job_id"] == job.id
    assert view["tasks"][0]["outcome"] == ""
    assert view["tasks"][0]["failures"] == 0
    assert (await store.queue.claim(EXECUTOR, [MODEL])).id == job.id


async def test_bad_test_label_reopens_tester_and_stops_worker(store):
    view, tester, worker = await reopen_setup(store)
    await ask_question(store, worker.id, QUESTION)
    architects = await architect_jobs(store)
    assert len(architects) == 1
    await store.queue.post_from_executor(
        architects[0].id,
        S.MSG_DONE,
        {S.PAYLOAD_SUMMARY: S.ANSWER_BAD_TEST + REMARK},
        executor=EXECUTOR,
    )
    assert (await store.queue.get_job(worker.id)).status == S.STATUS_STOPPED
    messages = await store.queue.poll(job_id=worker.id)
    assert any(m.kind == S.MSG_STOP for m in messages)
    now = await store.epics.view(CLIENT, view["id"])
    assert now["status"] == S.EPIC_RUNNING
    assert now["current"] == 0
    assert now["tasks"][0]["outcome"] == ""
    assert now["tasks"][0]["job_id"] != tester.id
    assert now["tasks"][1]["job_id"] == worker.id
    assert now["tasks"][1]["outcome"] == ""
    reopened = await claim(store)
    assert reopened.params[S.PARAM_PROFILE] == S.PROFILE_TESTER
    assert reopened.params[S.PARAM_EPIC] == view["id"]
    assert REMARK in reopened.task
    assert (await store.queue.claim(EXECUTOR, [MODEL])) is None
    await finish_tester(store, reopened.id, [])
    messages = await store.queue.poll(job_id=worker.id)
    assert any(m.kind == S.MSG_RESUME for m in messages)
    assert (await store.queue.get_job(worker.id)).status == S.STATUS_QUEUED
    assert (await store.queue.claim(EXECUTOR, [MODEL])).id == worker.id
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_RUNNING
    assert view["question"] == ""
    assert view["tasks"][0]["outcome"] == "done"
    assert view["tasks"][1]["outcome"] == ""
    assert view["tasks"][1]["job_id"] == worker.id


async def test_bad_test_label_reopens_tester_after_failure(store):
    view, tester, worker = await reopen_setup(store)
    await fail(store)
    await fail(store)
    architects = await architect_jobs(store)
    assert len(architects) == 1
    await store.queue.post_from_executor(
        architects[0].id,
        S.MSG_DONE,
        {S.PAYLOAD_SUMMARY: S.ANSWER_BAD_TEST + REMARK},
        executor=EXECUTOR,
    )
    assert (await store.queue.get_job(worker.id)).status == S.STATUS_STOPPED
    assert any(m.kind == S.MSG_STOP for m in await store.queue.poll(job_id=worker.id))
    now = await store.epics.view(CLIENT, view["id"])
    assert now["status"] == S.EPIC_RUNNING
    assert now["tasks"][0]["outcome"] == ""
    assert now["tasks"][0]["job_id"] != tester.id
    reopened = await claim(store)
    assert REMARK in reopened.task
    await finish_tester(store, reopened.id, [])
    assert any(m.kind == S.MSG_RESUME for m in await store.queue.poll(job_id=worker.id))
    assert (await store.queue.get_job(worker.id)).status == S.STATUS_QUEUED
    assert (await store.queue.claim(EXECUTOR, [MODEL])).id == worker.id
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_RUNNING
    assert view["question"] == ""
    assert view["tasks"][0]["outcome"] == "done"
    assert view["tasks"][1]["outcome"] == ""
    assert view["tasks"][1]["failures"] == 0


@pytest.mark.parametrize(
    ("case", "fragments"),
    [
        ("unknown", (QUESTION, RAZBOR)),
        ("failed", (QUESTION,)),
        ("plain", (QUESTION, PLAIN)),
    ],
    ids=["непонимаю", "провал архитектора", "итог без метки"],
)
async def test_unknown_verdicts_send_question_to_client(store, case, fragments):
    view = await submit(store)
    job = await claim(store)
    await ask_question(store, job.id, QUESTION)
    architects = await architect_jobs(store)
    assert len(architects) == 1
    if case == "failed":
        await store.queue.post_from_executor(architects[0].id, S.MSG_FAILED, {}, executor=EXECUTOR)
    else:
        summary = (S.ANSWER_UNKNOWN + RAZBOR) if case == "unknown" else PLAIN
        await store.queue.post_from_executor(
            architects[0].id, S.MSG_DONE, {S.PAYLOAD_SUMMARY: summary}, executor=EXECUTOR
        )
    inbox = await store.queue.inbox(CLIENT)
    waiting = [m for m in inbox if m.kind == S.MSG_EPIC_WAITING]
    assert len(waiting) == 1
    text = waiting[0].payload[S.PAYLOAD_TEXT]
    for fragment in fragments:
        assert fragment in text
    view = await store.epics.view(CLIENT, view["id"])
    assert view["status"] == S.EPIC_WAITING_OWNER
    for fragment in fragments:
        assert fragment in view["question"]
    assert (await store.queue.get_job(job.id)).status == S.STATUS_WAITING_OWNER
    assert len(await architect_jobs(store)) == 1
