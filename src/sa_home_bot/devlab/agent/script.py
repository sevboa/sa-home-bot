from __future__ import annotations

import json
from dataclasses import dataclass

from sa_home_bot.devlab.agent.notes import NOTES_LIMIT_CHARS
from sa_home_bot.devlab.agent.sandbox import IGNORED_DIRS

CONTROL_STEP_DONE = "step_done"
CONTROL_FINISH = "finish"
CONTROL_ASK_OWNER = "ask_owner"
SCRIPT_GREP_MAX_MATCHES = 200
SCRIPT_GREP_MAX_FILE_BYTES = 200_000
SCRIPT_FILENAME = "<script>"
SCRIPT_FAILED_HEAD = "[скрипт упал]"
SCRIPT_OUTPUT_CHARS = 8_000
SCRIPT_CLIPPED_HINT = (
    "; печатай только нужное: grep() и ls() возвращают список строк, срез [:n] режет строки"
)
ASK_OWNER_REFUSED = "ask_owner недоступен профилю тестера: вопрос не отправлен"
BASE_TEST_NOTE_RED = (
    "упал тест, существовавший до правок задания; у профиля тестера запись открыта "
    "только в tests/"
)
HOST_CLOSED = "хост закрыл канал: вызов из скрипта не выполнен"
PROCESS_FORBIDDEN = (
    "процесс не запущен: subprocess и os.system в скрипте закрыты, "
    "процессы запускаются через run()/run_tests()"
)
SCRIPT_API: tuple[tuple[str, str, str], ...] = (
    (
        "ls",
        'def ls(prefix: str = "") -> list[str]: ...',
        "отсортированный список путей файлов проекта, начинающихся с prefix",
    ),
    (
        "glob",
        "def glob(pattern: str) -> list[str]: ...",
        "пути файлов проекта по шаблону от корня: * внутри каталога, ** через каталоги, ? один "
        "символ; glob(\"src/**/*.py\")",
    ),
    (
        "read",
        "def read(path: str, start: int = 1, end: int | None = None) -> str: ...",
        "текст файла, строки start..end (с 1, end включительно), без start и end — весь файл; "
        "точный текст, годится для old в edit(); нет файла, файл не текстовый или start за "
        "концом файла — EditError («в файле N строк»)",
    ),
    (
        "read_numbered",
        "def read_numbered(path: str, start: int = 1, end: int | None = None) -> str: ...",
        "то же с номерами «n<TAB>строка», для просмотра; для old в edit() не годится",
    ),
    (
        "read_many",
        "def read_many(paths: list[str]) -> dict[str, str]: ...",
        "словарь путь → текст файла целиком, как read(); нет файла — EditError",
    ),
    (
        "grep",
        'def grep(pattern: str, prefix: str = "", context: int = 0) -> list[str]: ...',
        "регулярное выражение Python по строкам файлов с путём от prefix; возвращает список "
        "строк «путь:n:строка» (контекст «путь-n-строка»), не больше 200; оболочки нет, срез "
        "делай в Python: grep(...)[:40], а не | head",
    ),
    (
        "edit",
        "def edit(path: str, old: str, new: str) -> None: ...",
        "заменить в файле единственное вхождение old на new сразу; 0 или больше 1 вхождения "
        "(в тексте номера строк совпадений), закрытый путь, новые комментарии или докстринги "
        "в .py под src/ и tests/ — EditError, правка не применяется",
    ),
    (
        "write",
        "def write(path: str, content: str) -> None: ...",
        "создать или перезаписать файл сразу; закрытый путь или новые комментарии и докстринги "
        "в .py под src/ и tests/ — EditError, правка не применяется",
    ),
    (
        "run",
        "def run(command: str) -> Result: ...",
        "разрешённая команда строкой без оболочки: без |, &&, > и подстановок (pytest…, ruff…); "
        "вернёт Result; недопустимая команда — Result с кодом 126, исключения нет",
    ),
    (
        "run_tests",
        "def run_tests(paths: list[str]) -> Result: ...",
        "pytest по списку путей тестов (можно путь::имя_теста); вернёт Result; если упал тест, "
        "существовавший до правок задания, в output строка «упал тест, существовавший до правок "
        "задания»",
    ),
    (
        CONTROL_STEP_DONE,
        "def step_done(text: str) -> None: ...",
        "необязательная промежуточная проверка шага с итогом text (finish() сам закрывает все "
        "шаги); страж прогонит изменённые тесты; "
        "принят — возвращает управление, скрипт идёт дальше; не принят — StepRejected с "
        "причиной, скрипт останавливается",
    ),
    (
        CONTROL_FINISH,
        "def finish(summary: str) -> NoReturn: ...",
        "завершить задание с итогом summary; страж проверит дифф, тесты и правила проекта; "
        "завершает скрипт; длинный итог — в тройных кавычках: "
        "finish(\"\"\"Итог: \"x\" готов.\"\"\")",
    ),
    (
        CONTROL_ASK_OWNER,
        "def ask_owner(question: str) -> NoReturn: ...",
        "вопрос владельцу (длинный — в тройных кавычках, как у finish()); ответ придёт "
        "следующим сообщением; завершает скрипт",
    ),
    (
        "diff",
        "def diff() -> str: ...",
        "унифицированный дифф всех изменённых текстовых файлов рабочей копии против базы "
        "задания (src, tests, docs и остальные)",
    ),
    (
        "note",
        "def note(text: str) -> None: ...",
        "дописать заметку в файл заметок задания: он переживает свёртку истории и перезапуск, "
        "его текст показан тебе в начале; пиши сигнатуры, пути, ожидаемые значения, решения, "
        f"что уже сделано; лимит {NOTES_LIMIT_CHARS} симв., при переполнении заметка не "
        "пишется, а печатается просьба сжать через notes_set()",
    ),
    (
        "notes",
        "def notes() -> str: ...",
        "текущий текст заметок задания",
    ),
    (
        "notes_set",
        "def notes_set(text: str) -> None: ...",
        "заменить все заметки целиком, чтобы сжать их, когда они заполнены",
    ),
    (
        "Result",
        "class Result: ...",
        "итог run()/run_tests(): code: int, output: str (хвост вывода), ok: bool (code == "
        "0); print(r) печатает «[код N]» и вывод; run_tests() добавляет в output строки "
        "«комментарии запрещены: путь:строка …» и ставит ok=False, если в изменённых .py "
        "файлах src/ и tests/ есть комментарии или докстринги",
    ),
    (
        "StepRejected",
        "class StepRejected(Exception): ...",
        "страж не принял step_done(): причина в тексте исключения, скрипт останавливается",
    ),
    (
        "EditError",
        "class EditError(Exception): ...",
        "правка или чтение не удались: фрагмент не найден или найден не один раз, файла нет или "
        "он не текстовый, start за концом файла, путь закрыт",
    ),
)
SCRIPT_READ_EXAMPLE = """# Намерение: прочитать load и его тест в переменные, найти описание в docs
src = read("src/pkg/a.py", 40, 90)
test = read("tests/test_a.py")
print(src)
print(test)
print("\\n".join(grep(r"load\\(", "docs/pkg.md")))"""
SCRIPT_MARKUP_EXAMPLE = """# Намерение: прочитать load по оглавлению (a.py L40-90), вывод в заметку
src = read("src/pkg/a.py", 40, 90)
signature = next(r for r in src.splitlines() if r.startswith("def load"))
print(signature)
note(f"a.py:40-90 {signature.strip()}: возвращает 1, тест ждёт 2")"""
SCRIPT_TEST_EXAMPLE = """# Намерение: тест на 2, убедиться, что красный по нужной причине, шаг 1
old_test = next(r for r in test.splitlines(keepends=True) if "load() == 1" in r)
edit("tests/test_a.py", old_test, old_test.replace("== 1", "== 2"))
red = run_tests(["tests/test_a.py"])
print("до правки:", "красный" if not red.ok else "зелёный: тест не ловит ошибку")
print(red)"""
SCRIPT_CODE_EXAMPLE = """# Намерение: правка load по красному выводу, прогон теста, шаг 2
old = next(r for r in src.splitlines(keepends=True) if "return 1" in r)
edit("src/pkg/a.py", old, old.replace("1", "2"))
r = run_tests(["tests/test_a.py"])
print(r)"""
SCRIPT_EDIT_EXAMPLE = """# Намерение: тест на 2 (сначала красный), правка load, шаги 1–2
old_test = next(r for r in test.splitlines(keepends=True) if "load() == 1" in r)
edit("tests/test_a.py", old_test, old_test.replace("== 1", "== 2"))
red = run_tests(["tests/test_a.py"])
print("до правки:", "красный" if not red.ok else "зелёный: тест не ловит ошибку")
old = next(r for r in src.splitlines(keepends=True) if "return 1" in r)
edit("src/pkg/a.py", old, old.replace("1", "2"))
r = run_tests(["tests/test_a.py"])
print(r)"""
SCRIPT_FINAL_EXAMPLE = """# Намерение: запись в docs, шаг 3, ruff и финал
write("docs/pkg.md", read("docs/pkg.md") + "\\n- 2026-11-22: load возвращает 2.\\n")
r = run("ruff check src/pkg/a.py tests/test_a.py")
print(r)
if r.ok:
    finish(\"\"\"load возвращает 2; тесты, ruff и docs готовы\"\"\")"""

SCRIPT_RUN_TESTS_R2_ABOUT = (
    "pytest по списку путей тестов (можно путь::имя_теста); вернёт Result; зелёный прогон — "
    "одна строка итога, красный — только упавшие тесты с коротким трейсом; если упал тест, "
    "существовавший до правок задания, в output строка «упал тест, существовавший до правок "
    "задания»"
)
SCRIPT_CHECK_R2 = (
    "check",
    "def check(paths: list[str] | None = None) -> Result: ...",
    "одним вызовом: узкие тесты (paths или изменённые тестовые файлы задания) и стражи проекта "
    "(ruff и др.); Result со сводкой «OK …» или «FAIL …» по каждой проверке",
)


def with_check_api(
    api: tuple[tuple[str, str, str], ...],
    run_tests_about: str,
    check: tuple[str, str, str],
) -> tuple[tuple[str, str, str], ...]:
    result: list[tuple[str, str, str]] = []
    for name, stub, about in api:
        if name == "run_tests":
            result.append((name, stub, run_tests_about))
            result.append(check)
        else:
            result.append((name, stub, about))
    return tuple(result)


SCRIPT_API_R2 = with_check_api(SCRIPT_API, SCRIPT_RUN_TESTS_R2_ABOUT, SCRIPT_CHECK_R2)
SCRIPT_R2_READ_EXAMPLE = """# Намерение: прочитать всё нужное для задачи за один вызов
files = read_many(["src/pkg/a.py", "tests/test_a.py", "docs/pkg.md"])
for path, text in files.items():
    print(f"=== {path} ===")
    print(text)
print("\\n".join(grep(r"load\\(", "src/pkg", context=2)))"""
SCRIPT_R2_EDIT_EXAMPLE = """# Намерение: тест, правка load, docs, проверка и finish одним вызовом
src, test = files["src/pkg/a.py"], files["tests/test_a.py"]
old_test = next(r for r in test.splitlines(keepends=True) if "load() == 1" in r)
edit("tests/test_a.py", old_test, old_test.replace("== 1", "== 2"))
old = next(r for r in src.splitlines(keepends=True) if "return 1" in r)
edit("src/pkg/a.py", old, old.replace("1", "2"))
write("docs/pkg.md", files["docs/pkg.md"] + "\\n- 2026-11-23: load возвращает 2.\\n")
r = check(["tests/test_a.py"])
print(r)
if r.ok:
    finish(\"\"\"load возвращает 2; тесты, ruff и стражи зелёные\"\"\")"""

PROLOGUE = r'''import ast
import builtins
import fnmatch
import hashlib
import importlib
import importlib.util
import io
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import traceback
import types

_START = time.monotonic()
_IGNORED = frozenset(_CONFIG["ignored"])
_EMPTY_SEARCH_HINT_AFTER = 2
_HARD_READ_LIMIT_FACTOR = 2
_ROOT = os.getcwd()
for _path in (os.path.join(_ROOT, "src"), _ROOT):
    if os.path.isdir(_path):
        sys.path.insert(0, _path)

_real_popen_init = subprocess.Popen.__init__
_real_open = builtins.open
_BACKUPS = {}
_STATE = {
    "green": None,
    "tests": None,
    "reads": 0,
    "drafted": False,
    "over_limit": False,
    "depth": 0,
    "max_test_funcs": 0,
    "owned_test_files": set(),
    "empty_searches": {},
}


def _forbidden(*args, **kwargs):
    raise EditError(_CONFIG["forbidden"])


subprocess.Popen.__init__ = _forbidden
for _name in dir(os):
    if _name in ("system", "popen", "fork", "forkpty") or _name.startswith(
        ("exec", "spawn", "posix_spawn")
    ):
        setattr(os, _name, _forbidden)


class EditError(Exception):
    pass


class Result:
    def __init__(self, code, output):
        self.code = code
        self.output = output

    @property
    def ok(self):
        return self.code == 0

    def __str__(self):
        return f"[код {self.code}]\n{self.output}".rstrip()

    __repr__ = __str__


class StepRejected(Exception):
    pass


class _Signal(BaseException):
    def __init__(self, tool, args):
        super().__init__(tool)
        self.tool = tool
        self.payload = args


def _signal(tool, key, value):
    raise _Signal(tool, {key: str(value)})


def _call(name, args):
    global _START
    began = time.monotonic()
    _send({"call": name, "args": args})
    head = _wire_in.readline()
    if not head:
        raise EditError(_CONFIG["host_closed"])
    reply = json.loads(_wire_in.read(int(head)).decode())
    _START += time.monotonic() - began
    return reply


def step_done(text):
    if not isinstance(text, str):
        raise TypeError("step_done: аргумент text должен быть строкой")
    reply = _call("step_done", {"title": text})
    if not reply.get("ok"):
        raise StepRejected(str(reply.get("reason", "")))


def diff():
    reply = _call("diff", {})
    if not reply.get("ok"):
        raise EditError(str(reply.get("reason", "")))
    return str(reply.get("value", ""))


def _notes_send(op, text):
    reply = _call("notes", {"op": op, "text": text})
    if not reply.get("ok"):
        print(str(reply.get("reason", "")))
        return None
    return str(reply.get("value", ""))


def note(text):
    if not isinstance(text, str):
        raise TypeError("note: аргумент text должен быть строкой")
    _notes_send("add", text)


def notes():
    return _notes_send("get", "") or ""


def notes_set(text):
    if not isinstance(text, str):
        raise TypeError("notes_set: аргумент text должен быть строкой")
    _notes_send("replace", text)


def finish(summary):
    _signal("finish", "summary", summary)


def ask_owner(question):
    if _CONFIG.get("ask_refused"):
        raise EditError(_CONFIG["ask_refused"])
    _signal("ask_owner", "question", question)


def _relative(path):
    path = os.fspath(path)
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    return os.path.relpath(os.path.join(_ROOT, path), _ROOT).replace(os.sep, "/")


def _matches(relative, patterns):
    return any(
        fnmatch.fnmatch(relative, pattern)
        or (pattern.endswith("/") and relative.startswith(pattern))
        for pattern in patterns
    )


def _violation(relative):
    if _resource_file(relative) is not None:
        return f"путь {relative} — ресурс только для чтения (исходники зависимости), правка закрыта"
    if relative.startswith("../") or os.path.isabs(relative):
        return f"путь {relative} вне проекта: запись открыта только для путей внутри проекта"
    if _matches(relative, _CONFIG.get("locked", [])):
        return (
            f"путь {relative} — тест-файл тестера, запись закрыта; её открывает отвечающий, "
            "когда возвращает задание с этим путём в unlock"
        )
    if _matches(relative, _CONFIG["closed"]):
        return f"путь {relative} закрыт для правок правилами проекта"
    prefixes = _CONFIG["write_prefixes"]
    if prefixes and not any(relative.startswith(prefix) for prefix in prefixes):
        return f"путь {relative} вне путей роли: {', '.join(prefixes)}"
    return None


def _backup(path):
    relative = _relative(path)
    if relative in _BACKUPS or relative.startswith("../"):
        return
    try:
        with _real_open(relative, "rb") as handle:
            _BACKUPS[relative] = handle.read()
    except OSError:
        _BACKUPS[relative] = None


_OPEN_WRITE_HINT = (
    "open() на запись в проекте не сохраняет файл: новый файл — write(path, content), "
    "правка — edit(path, old, new); например, write(\"plans/x.json\", "
    "json.dumps(data, ensure_ascii=False, indent=1))"
)


def _open(file, mode="r", *args, **kwargs):
    if isinstance(file, (str, bytes, os.PathLike)) and any(
        flag in str(kwargs.get("mode", mode)) for flag in "wax+"
    ):
        if _violation(_relative(file)) is None:
            raise EditError(_OPEN_WRITE_HINT)
        _backup(file)
    return _real_open(file, mode, *args, **kwargs)


builtins.open = _open
io.open = _open


def _walk():
    for root, dirs, files in os.walk("."):
        dirs[:] = [d for d in dirs if d not in _IGNORED]
        for name in files:
            yield os.path.relpath(os.path.join(root, name), ".").replace(os.sep, "/")


def _resource_roots():
    roots = {}
    for item in _CONFIG.get("resources", []):
        try:
            found = importlib.util.find_spec(item["package"])
        except (ImportError, ValueError):
            found = None
        locations = list(found.submodule_search_locations or []) if found else []
        if locations:
            roots[item["prefix"]] = locations[0]
    return roots


_RESOURCES = _resource_roots()


def _resource_file(relative):
    for prefix, root in _RESOURCES.items():
        if relative.startswith(prefix):
            return os.path.join(root, relative[len(prefix):])
    return None


def _resource_walk(prefix):
    for top, root in _RESOURCES.items():
        if not (top.startswith(prefix) or prefix.startswith(top)):
            continue
        for base, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in _IGNORED]
            for name in files:
                if name.endswith(".pyc"):
                    continue
                inner = os.path.relpath(os.path.join(base, name), root).replace(os.sep, "/")
                yield top + inner


def _listing(prefix):
    yield from _walk()
    if prefix:
        yield from _resource_walk(prefix)


def _resources_note():
    if not _RESOURCES:
        return ""
    return "; исходники зависимостей только для чтения: " + ", ".join(_RESOURCES)


def _missing_path_hint(prefix):
    if os.path.exists(prefix.rstrip("/") or ".") or _resource_file(prefix) is not None:
        return
    print(f"[путь {prefix} не найден в проекте{_resources_note()}]")


def _stats():
    found = {}
    for relative in _walk():
        try:
            info = os.stat(relative)
        except OSError:
            continue
        found[relative] = (info.st_size, info.st_mtime_ns)
    return found


_BASE = _stats()
_ORIGINAL = frozenset(_BASE)
_BASE_TEST_NOTE = _CONFIG.get("base_test_note") or (
    "упал тест, существовавший до правок задания"
)


def ls(prefix=""):
    found = sorted(relative for relative in _listing(prefix) if relative.startswith(prefix))
    if not found and prefix:
        _missing_path_hint(prefix)
    return found


def _bytes(path):
    real = _resource_file(_relative(path)) or path
    try:
        with _real_open(real, "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        raise EditError(f"файл {path} не найден") from None


def _text(path):
    try:
        return _bytes(path).decode()
    except UnicodeDecodeError:
        raise EditError(f"файл {path} не текстовый") from None


def _journal(path, text, start, end, total):
    if not _CONFIG.get("markup"):
        return
    last = total if end is None else min(end, total)
    if last < start:
        return
    digest = hashlib.sha1(text.encode()).hexdigest()
    reply = _call(
        "reads",
        {"path": _relative(path), "digest": digest, "start": start, "end": last, "total": total},
    )
    hint = reply.get("value") if reply.get("ok") else None
    if isinstance(hint, str) and hint:
        print(hint)


def _journal_read(path, text, start, end, total):
    last = min(end, total)
    if _CONFIG.get("claude_read"):
        _unchanged(path, text, start, last, total)
    else:
        _journal(path, text, start, last, total)


def _unchanged(path, text, start, end, total):
    if end < start:
        return None
    digest = hashlib.sha1(text.encode()).hexdigest()
    reply = _call(
        "seen",
        {"path": _relative(path), "digest": digest, "start": start, "end": end, "total": total},
    )
    value = reply.get("value") if reply.get("ok") else None
    if isinstance(value, str) and value:
        print(value)


def _span(path, total, start, end, offset, limit):
    if start is None:
        start = 1 if offset is None else offset
    if end is None and limit is not None:
        end = start + max(0, limit) - 1
    elif end is not None and end < start:
        count = end
        end = start + max(0, count) - 1
        print(f"[read: end {count} меньше start {start}, взято как число строк: {start}-{end}]")
    start = max(1, start)
    if start > max(1, total):
        raise EditError(f"в файле {path} {total} строк")
    return start, total if end is None else min(end, total)


def read(path, start=None, end=None, *, offset=None, limit=None):
    text = _text(path)
    lines = text.splitlines(keepends=True)
    start, end = _span(path, len(lines), start, end, offset, limit)
    _journal_read(path, text, start, end, len(lines))
    return "".join(lines[start - 1 : end])


def read_numbered(path, start=None, end=None, *, offset=None, limit=None):
    text = _text(path)
    lines = text.splitlines()
    start, end = _span(path, len(lines), start, end, offset, limit)
    _journal_read(path, text, start, end, len(lines))
    return "\n".join(f"{n}\t{lines[n - 1]}" for n in range(start, end + 1))


def read_many(paths):
    return {path: read(path) for path in paths}


def _glob_regex(pattern):
    out = ""
    index = 0
    pattern = pattern[2:] if pattern.startswith("./") else pattern
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out += "(?:.*/)?"
            index += 3
        elif pattern.startswith("**", index):
            out += ".*"
            index += 2
        elif pattern[index] == "*":
            out += "[^/]*"
            index += 1
        elif pattern[index] == "?":
            out += "[^/]"
            index += 1
        else:
            out += re.escape(pattern[index])
            index += 1
    return re.compile(out + r"\Z")


def glob(pattern, *args, **kwargs):
    compiled = _glob_regex(pattern)
    bare = pattern[2:] if pattern.startswith("./") else pattern
    literal = re.split(r"[*?\[]", bare, maxsplit=1)[0]
    return sorted(relative for relative in _listing(literal) if compiled.match(relative))


def _todo_send(op, items):
    reply = _call("todo", {"op": op, "items": items})
    if not reply.get("ok"):
        print(str(reply.get("reason", "")))
        return None
    return str(reply.get("value", ""))


def todo(items=None):
    if items is None:
        return _todo_send("get", []) or ""
    if isinstance(items, str):
        items = [items]
    entries = []
    for item in items:
        if isinstance(item, str):
            entries.append([item, "pending"])
        elif (
            isinstance(item, (list, tuple))
            and len(item) == 2
            and all(isinstance(part, str) for part in item)
        ):
            entries.append([item[0], item[1]])
        else:
            raise TypeError("todo: элементы — строки или пары (текст, статус)")
    _todo_send("set", entries)


def _grep_prefixes(args, prefix, path, paths, file):
    found = []
    context = 0
    for item in (*args, prefix, path, paths, file):
        if item is None:
            continue
        if isinstance(item, (list, tuple, set, frozenset)):
            found.extend(str(part) for part in item)
        elif isinstance(item, int) and not isinstance(item, bool):
            context = item
        else:
            found.append(os.fspath(item))
    return found or [""], context


def grep(
    pattern=None, *args, context=None, regex=None, prefix=None, path=None, paths=None, file=None
):
    if pattern is None:
        pattern = regex
    if pattern is None:
        raise TypeError("grep: не передан pattern")
    prefixes, positional_context = _grep_prefixes(args, prefix, path, paths, file)
    if context is None:
        context = positional_context
    try:
        compiled = re.compile(pattern)
    except re.error:
        compiled = re.compile(re.escape(pattern))
        print("[шаблон не регулярное выражение: искал как текст]")
    found = []
    total = 0
    for name in sorted({found for start in prefixes for found in ls(start)}):
        if os.path.getsize(_resource_file(name) or name) > _CONFIG["max_bytes"]:
            continue
        try:
            lines = _text(name).splitlines()
        except (EditError, OSError):
            continue
        hits = []
        for index, line in enumerate(lines):
            if compiled.search(line):
                hits.append(index)
                total += 1
                if total >= _CONFIG["max_matches"]:
                    break
        shown = sorted({
            near
            for hit in hits
            for near in range(max(0, hit - context), min(len(lines), hit + context + 1))
        })
        marks = set(hits)
        for index in shown:
            sep = ":" if index in marks else "-"
            found.append(f"{name}{sep}{index + 1}{sep}{lines[index]}")
        if total >= _CONFIG["max_matches"]:
            found.append(f"... показаны первые {_CONFIG['max_matches']} совпадений")
            break
    if not found:
        _note_empty_search(pattern)
    return found


def _note_empty_search(pattern):
    count = _STATE["empty_searches"].get(pattern, 0) + 1
    _STATE["empty_searches"][pattern] = count
    if count >= _EMPTY_SEARCH_HINT_AFTER:
        print(
            f"[«{pattern}» не найден уже {count} раз{_resources_note()}. Имени, которого нет ни в "
            "проекте, ни в ресурсах, ещё нет: если задача его вводит, искать дальше не нужно]"
        )


def _draft_stats():
    found = {}
    for prefix in _CONFIG["write_prefixes"]:
        top = prefix if prefix.endswith("/") else os.path.dirname(prefix)
        if top and not os.path.isdir(top):
            continue
        for root, dirs, files in os.walk(top or "."):
            dirs[:] = [d for d in dirs if d not in _IGNORED]
            for name in files:
                relative = os.path.relpath(os.path.join(root, name), ".").replace(os.sep, "/")
                if not relative.startswith(prefix):
                    continue
                try:
                    info = os.stat(relative)
                except OSError:
                    continue
                found[relative] = (info.st_size, info.st_mtime_ns)
    return found


def _draft_digest(relative):
    try:
        with _real_open(relative, "rb") as handle:
            data = handle.read()
    except OSError:
        return None, None
    return data, hashlib.sha256(data).hexdigest()


def _draft_snapshot():
    return {
        relative: (stat, _draft_digest(relative)[1]) for relative, stat in _draft_stats().items()
    }


def _catch_up_drafts():
    seen = _STATE["draft_seen"]
    now = {}
    for relative, stat in _draft_stats().items():
        previous = seen.get(relative)
        if previous and previous[0] == stat:
            now[relative] = previous
            continue
        data, digest = _draft_digest(relative)
        if data is None:
            continue
        now[relative] = (stat, digest)
        if previous is None and not data:
            continue
        _account(relative, data, previous is None or previous[1] != digest)
    _STATE["draft_seen"] = now


def _draft_where():
    return ", ".join(_CONFIG["write_prefixes"])


def _draft_refusal(limit):
    where = _draft_where()
    draft_path = _CONFIG.get("draft_path")
    if _CONFIG.get("draft_needs_tests", False):
        next_step = f'write("{draft_path}", ...)' if draft_path else "запиши новый тест в tests/"
        return (
            f"Чтение не выполнено. В tests/ нет нового теста, а чтений до черновика {limit}.\n"
            f"Лимит сбрасывается, когда в tests/ появляется новая функция test_. "
            f"Следующий шаг: {next_step}."
        )
    next_step = f'write("{draft_path}", ...)' if draft_path else f"запиши файл в {where}"
    return (
        f"Чтение не выполнено. В {where} нет черновика, а чтений до черновика {limit}.\n"
        f"Лимит сбрасывается при записи файла в {where}. Следующий шаг: {next_step}."
    )


def _over_limit_note():
    if not _STATE["over_limit"]:
        return None
    _STATE["over_limit"] = False
    limit = _CONFIG.get("draft_after_reads", 0)
    if _CONFIG.get("draft_needs_tests", False):
        reset = ", когда в tests/ появляется новая функция test_"
        what = "без нового теста"
    else:
        reset = f" при записи файла в {_draft_where()}"
        what = f"без правки {_draft_where()}"
    return (
        f"[лимит чтений превышен: {_STATE['reads']} чтений подряд {what}, лимит {limit}; "
        f"чтения выполнены, с {limit * _HARD_READ_LIMIT_FACTOR}-го закрываются, кроме своих "
        f"файлов. Следующий шаг: {_next_step()}. Лимит сбрасывается{reset} или run_tests().]"
    )


def _next_step():
    if _CONFIG.get("draft_needs_tests", False):
        return (
            "запусти run_tests() своих тестов; если красные только от отсутствующего кода "
            "или нового поведения — finish()"
        )
    if any(prefix.startswith("plans/") for prefix in _CONFIG["write_prefixes"]):
        return "допиши план в plans/ или вызови finish(), если план готов"
    return "правь свои файлы и запусти run_tests()"


def _own_path(path):
    if not isinstance(path, (str, os.PathLike)):
        return False
    relative = _relative(path)
    return relative in _STATE["owned_test_files"] or any(
        relative.startswith(prefix) for prefix in _CONFIG["write_prefixes"]
    )


def _own_read(name, args, kwargs):
    if name in ("read", "read_numbered"):
        return _own_path(args[0] if args else kwargs.get("path"))
    if name == "read_many":
        paths = args[0] if args else kwargs.get("paths")
        return isinstance(paths, (list, tuple)) and all(_own_path(path) for path in paths)
    return False


def _hard_limit_refusal(limit):
    return (
        f"Чтение не выполнено: {_STATE['reads']} чтений подряд, лимит {limit}. Дальше читаются "
        f"только свои файлы ({_draft_where()}). Следующий шаг: {_next_step()}. "
        "Лимит сбрасывается правкой своего файла или run_tests()."
    )


def _is_empty_search(name, result):
    if name in ("ls", "glob"):
        return not result
    if name == "grep":
        return not result
    return False


def _is_free_read(function_name, args, kwargs):
    if function_name not in ("read", "read_numbered", "read_many"):
        return False
    free_reads = _CONFIG.get("free_reads", [])
    if not free_reads:
        return False
    if function_name in ("read", "read_numbered"):
        path = args[0] if args else kwargs.get("path")
        return isinstance(path, str) and path in free_reads
    if function_name == "read_many":
        paths = args[0] if args else kwargs.get("paths")
        return isinstance(paths, (list, tuple)) and all(p in free_reads for p in paths)
    return False


def _gated(function):
    def wrapper(*args, **kwargs):
        limit = _CONFIG.get("draft_after_reads", 0)
        if not limit or _STATE["depth"]:
            return function(*args, **kwargs)
        if _is_free_read(function.__name__, args, kwargs):
            return function(*args, **kwargs)
        _catch_up_drafts()
        if _STATE["reads"] >= limit:
            if not _STATE["drafted"]:
                raise EditError(_draft_refusal(limit))
            if _STATE["reads"] >= limit * _HARD_READ_LIMIT_FACTOR and not _own_read(
                function.__name__, args, kwargs
            ):
                raise EditError(_hard_limit_refusal(limit))
            _STATE["over_limit"] = True
        _STATE["depth"] += 1
        try:
            result = function(*args, **kwargs)
            if not _is_empty_search(function.__name__, result):
                _STATE["reads"] += 1
            return result
        finally:
            _STATE["depth"] -= 1

    wrapper.__name__ = function.__name__
    wrapper.__doc__ = function.__doc__
    return wrapper


for _name in ("ls", "read", "read_numbered", "read_many", "glob", "grep"):
    globals()[_name] = _gated(globals()[_name])
glob.glob = glob
glob.iglob = lambda *args, **kwargs: iter(glob(*args, **kwargs))
_STATE["draft_seen"] = _draft_snapshot() if _CONFIG.get("draft_after_reads", 0) else {}


def _writable(path):
    if not isinstance(path, str) or not path.strip():
        raise EditError("путь должен быть непустой строкой")
    relative = _relative(path)
    reason = _violation(relative)
    if reason:
        raise EditError(reason)
    return relative


def _changed(relative, data):
    try:
        with _real_open(relative, "rb") as handle:
            return handle.read() != data
    except OSError:
        return True


def _count_test_funcs(path, data=None):
    try:
        if data is not None:
            text = data.decode()
        else:
            text = _text(path)
        tree = ast.parse(text, filename=path)
        count = 0
        for node in ast.walk(tree):
            if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name.startswith("test_")):
                count += 1
        return count
    except (SyntaxError, OSError, EditError, UnicodeDecodeError):
        return 0


def _account(relative, data, content_changed):
    needs_tests = _CONFIG.get("draft_needs_tests", False)
    is_test_file = relative.startswith("tests/") and (
        relative.endswith(".py") and (
            os.path.basename(relative).startswith("test_")
            or os.path.basename(relative).endswith("_test.py")
        )
    )
    drafted_now = False
    if needs_tests and is_test_file:
        _STATE["owned_test_files"].add(relative)
        total = 0
        for f in _STATE["owned_test_files"]:
            if f == relative:
                total += _count_test_funcs(f, data)
            else:
                total += _count_test_funcs(f)
        if total > _STATE["max_test_funcs"]:
            _STATE["max_test_funcs"] = total
            _STATE["reads"] = 0
            drafted_now = True
    elif not needs_tests and content_changed:
        _STATE["reads"] = 0
        drafted_now = True
    if drafted_now:
        _STATE["drafted"] = True


def _store(relative, data):
    if data and not data.endswith(b"\n") and b"\0" not in data:
        crlf = b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")
        data += b"\r\n" if crlf else b"\n"
    _backup(relative)
    changed = _changed(relative, data)
    _account(relative, data, changed)
    parent = os.path.dirname(relative)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with _real_open(relative, "wb") as handle:
        handle.write(data)
    if _CONFIG.get("draft_after_reads", 0) and relative.startswith(
        tuple(_CONFIG["write_prefixes"])
    ):
        info = os.stat(relative)
        stat = (info.st_size, info.st_mtime_ns)
        _STATE["draft_seen"][relative] = (stat, hashlib.sha256(data).hexdigest())
    _report_store(relative, changed)


def _report_store(relative, changed):
    is_plan = relative.startswith("plans/") and relative.endswith(".json")
    if not changed:
        tail = " Если план готов — вызови finish()." if is_plan else ""
        print(f"[файл {relative} не изменился: этот текст в нём уже записан.{tail}]")
    elif is_plan:
        print(f"[план {relative} сохранён. Если план готов — finish(): страж проверит его]")


def _check_comments(relative, before, after):
    if not relative.endswith(".py") or not relative.startswith(("src/", "tests/")):
        return
    reply = _call("check_comments", {"path": relative, "old": before, "new": after})
    notes = reply.get("value") if reply.get("ok") else None
    if isinstance(notes, list) and notes:
        raise EditError("\n".join(map(str, notes)) + "\n(правка не применена)")


def edit(path, old, new):
    relative = _writable(path)
    if not isinstance(old, str) or not isinstance(new, str):
        raise EditError("old и new должны быть строками")
    text = _text(relative)
    found = text.count(old)
    if not old or found != 1:
        where = ""
        if found > 1:
            lines = []
            position = text.find(old)
            while position != -1 and len(lines) < 5:
                lines.append(str(text.count("\n", 0, position) + 1))
                position = text.find(old, position + 1)
            where = f" (строки {', '.join(lines)})"
        raise EditError(
            f"фрагмент old найден {found} раз в {relative}{where}: правка не применена; "
            "edit() применяется, когда old встречается в файле ровно один раз"
        )
    updated = text.replace(old, new, 1)
    _check_comments(relative, text, updated)
    _store(relative, updated.encode())


def write(path, content):
    relative = _writable(path)
    if not isinstance(content, str):
        raise EditError("content должен быть строкой")
    if _CONFIG.get("write_new_only") and relative in _ORIGINAL and _text(relative):
        raise EditError(
            f"файл {relative} был до задания: write() только для новых файлов, "
            "меняй его через edit(path, old, new)"
        )
    try:
        previous = _text(relative)
    except EditError:
        previous = None
    _check_comments(relative, previous, content)
    _store(relative, content.encode())


def _clip(text):
    limit = _CONFIG["output_chars"]
    if len(text) <= limit:
        return text
    return f"[показан конец: {limit} симв. из {len(text)}]\n{text[-limit:]}"


_PROGRESS = re.compile(r"^[.FEsxX]+(\s*\[\s*\d+%\])?\s*$")


def _is_pytest(argv):
    return argv[:1] == ["pytest"] or argv[1:3] == ["-m", "pytest"]


def _compact_flags(argv):
    flags = []
    if not any(arg.startswith("--tb") for arg in argv):
        flags.append("--tb=short")
    if not any(arg == "--quiet" or re.match(r"-q+$", arg) for arg in argv):
        flags.append("-q")
    if "no:cacheprovider" not in argv:
        flags += ["-p", "no:cacheprovider"]
    return flags


def _compact_pytest(text, code):
    lines = text.splitlines()
    if code == 0:
        filled = [line for line in lines if line.strip()]
        return filled[-1] if filled else ""
    return "\n".join(line for line in lines if not _PROGRESS.match(line))


def _execute(argv, limit):
    compact = bool(_CONFIG.get("compact_tests")) and _is_pytest(argv)
    if compact:
        argv = [*argv, *_compact_flags(argv)]
    left = _CONFIG["budget"] - (time.monotonic() - _START)
    timeout = min(limit, left)
    if timeout < 1:
        return Result(-1, "не хватает времени на выполнение скрипта")
    process = subprocess.Popen.__new__(subprocess.Popen)
    try:
        _real_popen_init(
            process,
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as error:
        return Result(127, f"{type(error).__name__}: {error}")
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass
        process.communicate()
        return Result(-1, f"[таймаут {timeout:g} с]")
    finally:
        _BASE.clear()
        _BASE.update({k: v for k, v in _stats().items() if k not in _BACKUPS})
    text = output.decode(errors="replace")
    if compact:
        text = _compact_pytest(text, process.returncode)
    return Result(process.returncode, _clip(text))


def run(command):
    try:
        argv = shlex.split(command)
    except (ValueError, AttributeError) as error:
        return Result(2, f"команда не разобрана: {error}")
    if argv and argv[0] == "git":
        return Result(1, "git в песочнице нет: изменения показывает diff()")
    if not any(argv[: len(allowed)] == allowed for allowed in _CONFIG["allowed"]):
        listed = ", ".join(" ".join(allowed) for allowed in _CONFIG["allowed"])
        return Result(126, f"команда не разрешена; разрешены: {listed}")
    return _execute(argv, _CONFIG["command_timeout"])


def run_tests(paths):
    if not _CONFIG["test_argv"]:
        return Result(127, "команда тестов не задана")
    listed = [paths] if isinstance(paths, str) else list(paths)
    tokens = " ".join(listed).split()
    if not tokens:
        return Result(2, "paths обязателен: укажи свои тесты, весь набор проверит finish")
    if any(token.startswith("-") for token in tokens):
        return Result(2, "paths — только пути тестов, без флагов pytest")
    for token in tokens:
        if token.startswith("/") or ".." in token.split("/"):
            return Result(2, f"путь {token!r} недопустим: нужен относительный путь внутри проекта")
    if _STATE["drafted"]:
        _STATE["reads"] = 0
    result = _execute([*_CONFIG["test_argv"], *tokens], _CONFIG["test_timeout"])
    notes = _call("comments", {}).get("value")
    if isinstance(notes, list) and notes:
        output = "\n".join(part for part in [result.output, *map(str, notes)] if part)
        result = Result(result.code or 1, output)
    failed = [
        [match.group(1), match.group(2)]
        for match in re.finditer(r"^FAILED (\S+?)::(?:\S+::)?([^\s\[]+)", result.output, re.M)
    ]
    if failed and _call("base_tests", {"failed": failed}).get("value") is True:
        result = Result(result.code, f"{result.output}\n{_BASE_TEST_NOTE}")
    if _CONFIG.get("expect_red") and not result.ok:
        red = _red_note(result.output)
        if red:
            result = Result(result.code, f"{result.output}\n{red}")
    _STATE["green"] = result.ok
    _STATE["tests"] = _test_counts(tokens, result.output)
    return result


_RED_LINE = re.compile(r"^(?:FAILED|ERROR) \S+(?: - (.*))?$", re.M)
_MISSING_CODE = ("ModuleNotFoundError", "ImportError", "AttributeError", "NotImplementedError")
_TEST_FAULTS = ("NameError", "SyntaxError", "IndentationError", "fixture '")


def _red_kind(reason):
    if any(mark in reason for mark in _TEST_FAULTS):
        return "test"
    if reason.startswith(_MISSING_CODE):
        return "missing"
    return "behaviour"


def _red_note(output):
    kinds = {"missing": 0, "behaviour": 0, "test": 0}
    for reason in _RED_LINE.findall(output):
        kinds[_red_kind(reason)] += 1
    if not any(kinds.values()):
        return None
    head = (
        f"[красные: {kinds['missing']} — нет нового кода (ImportError/AttributeError), "
        f"{kinds['behaviour']} — assert или другая ошибка поведения, {kinds['test']} — ошибка "
        "в самом тесте (NameError/SyntaxError/фикстура)."
    )
    if kinds["test"]:
        return head + " Почини ошибки в самом тесте; остальные красные для тестера — норма.]"
    return head + (
        " Для тестера это норма: тест красный от отсутствующего кода или нового поведения. "
        "Если тесты покрывают задачу — finish().]"
    )


_TEST_SUMMARY = re.compile(r"^[=\s]*((?:\d+ \w+, )*\d+ \w+) in [\d.]+s", re.M)


def _test_counts(tokens, output):
    found = _TEST_SUMMARY.findall(output)
    if not found:
        return None
    counts = {}
    for number, kind in re.findall(r"(\d+) (\w+)", found[-1]):
        counts[kind] = counts.get(kind, 0) + int(number)
    failed = counts.get("failed", 0) + counts.get("error", 0) + counts.get("errors", 0)
    return [" ".join(sorted(tokens)), failed, counts.get("passed", 0)]


def _section(label, result):
    if result.ok:
        filled = [line for line in result.output.splitlines() if line.strip()]
        return f"OK {label}: {filled[-1] if filled else 'ок'}"
    return f"FAIL {label}:\n{result.output}"


def check(paths=None):
    tests = [paths] if isinstance(paths, str) else list(paths or [])
    if not tests:
        tests = _call("changed_tests", {}).get("value") or []
    sections = []
    ok = True
    if tests and _CONFIG["test_argv"]:
        result = run_tests(tests)
        ok = ok and result.ok
        sections.append(_section("тесты " + " ".join(tests), result))
    for argv in _CONFIG.get("checks", []):
        result = _execute(argv, _CONFIG["command_timeout"])
        ok = ok and result.ok
        sections.append(_section(" ".join(argv), result))
    _STATE["green"] = ok
    if not sections:
        return Result(0, "нечего проверять: изменённых тестов и стражей нет")
    return Result(0 if ok else 1, "\n".join(sections))


def _finalize():
    changed = set()
    for relative, old in _BACKUPS.items():
        try:
            with _real_open(relative, "rb") as handle:
                current = handle.read()
        except OSError:
            current = None
        if current != old:
            changed.add(relative)
    now = _stats()
    for relative in now.keys() | _BASE.keys():
        if relative not in _BACKUPS and now.get(relative) != _BASE.get(relative):
            changed.add(relative)
    notes = []
    for relative in sorted(changed):
        reason = _violation(relative)
        if reason is None:
            continue
        if relative in _BACKUPS:
            if _BACKUPS[relative] is None:
                os.remove(relative)
            else:
                with _real_open(relative, "wb") as handle:
                    handle.write(_BACKUPS[relative])
            notes.append(f"[правка отклонена, файл возвращён как был: {reason}]")
        else:
            notes.append(f"[правка недопустима, откатить не удалось: {reason}]")
    return notes
'''

_WORKER = r'''
def _show(value):
    if value in ("", [], {}):
        print(repr(value))
    elif isinstance(value, str):
        print(value)
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        print("\n".join(value))
    elif isinstance(value, dict) and all(isinstance(item, str) for item in value.values()):
        print("\n".join(f"=== {key} ===\n{item}" for key, item in value.items()))
    else:
        print(repr(value))


_wire_in = os.fdopen(os.dup(0), "rb")
_wire_out = os.fdopen(os.dup(1), "wb")
_null = os.open(os.devnull, os.O_RDWR)
for _fd in (0, 1, 2):
    os.dup2(_null, _fd)
sys.stdin = io.StringIO("")
_KNOWN_MODULES = frozenset(sys.modules)
_real_import = builtins.__import__


def _import(name, globals=None, locals=None, fromlist=(), level=0):
    if name == "glob" and level == 0:
        return glob
    return _real_import(name, globals, locals, fromlist, level)


_namespace = {
    "__name__": "__main__",
    "__builtins__": {**vars(builtins), "__import__": _import},
    **{name: globals()[name] for name in _CONFIG["names"]},
}
_API = {name: _namespace[name] for name in _CONFIG["names"]}


def _restore_api():
    notes = []
    for name, original in _API.items():
        current = _namespace.get(name, original)
        if current is original:
            continue
        _namespace[name] = original
        if isinstance(current, types.ModuleType):
            notes.append(
                f"[note] import {name} shadowed the API function {name}; it is restored"
                f" - use the module as import {name} as {name}mod"
            )
        else:
            notes.append(
                f"[note] assigning {name} shadowed the API function {name}; it is restored"
                " - use another variable name"
            )
    return notes


def _drop_project_modules():
    stale = [
        name
        for name, module in list(sys.modules.items())
        if name not in _KNOWN_MODULES
        and str(getattr(module, "__file__", None) or "").startswith(_ROOT + os.sep)
    ]
    for name in stale:
        del sys.modules[name]
    importlib.invalidate_caches()


def _run_one(code):
    global _START
    _START = time.monotonic()
    _BACKUPS.clear()
    _BASE.clear()
    _BASE.update(_stats())
    _STATE["green"] = None
    _STATE["tests"] = None
    _drop_project_modules()
    buffer = io.StringIO()
    failed = False
    refusal = None
    control = None
    sys.stdout = buffer
    try:
        try:
            tree = ast.parse(code, _CONFIG["filename"])
            last = None
            if tree.body and isinstance(tree.body[-1], ast.Expr):
                last = ast.Expression(tree.body.pop().value)
            exec(compile(tree, _CONFIG["filename"], "exec"), _namespace)
            if last is not None:
                value = eval(compile(last, _CONFIG["filename"], "eval"), _namespace)
                if value is not None:
                    _show(value)
        except _Signal as signal_exit:
            control = {"tool": signal_exit.tool, "args": signal_exit.payload}
        except SystemExit as exit_request:
            failed = exit_request.code not in (None, 0)
        except EditError as error:
            refusal = str(error)
            print(refusal)
        except StepRejected as error:
            print(f"StepRejected: {error}")
        except BaseException as error:
            failed = True
            traceback.print_exception(
                type(error), error, error.__traceback__.tb_next, file=sys.stdout
            )
        over = _over_limit_note()
        if over:
            print(over)
        for note in _restore_api():
            print(note)
        try:
            for note in _finalize():
                print(note)
        except Exception as error:
            print(f"[проверка путей записи не удалась: {error}]")
    finally:
        sys.stdout = sys.__stdout__
    return {
        "output": buffer.getvalue(),
        "failed": failed,
        "refusal": refusal,
        "control": control,
        "green": _STATE["green"],
        "tests": _STATE["tests"],
    }


def _send(payload):
    data = json.dumps(payload).encode()
    _wire_out.write(str(len(data)).encode() + b"\n" + data)
    _wire_out.flush()


while True:
    _head = _wire_in.readline()
    if not _head:
        break
    _request = json.loads(_wire_in.read(int(_head)).decode())
    _send(_run_one(_request["code"]))
'''


@dataclass(frozen=True)
class ScriptControl:
    tool: str
    args: dict[str, str]


@dataclass(frozen=True)
class TestCounts:
    key: str
    failed: int
    passed: int


@dataclass(frozen=True)
class ScriptRun:
    output: str
    failed: bool
    control: ScriptControl | None = None
    green: bool | None = None
    refusal: str | None = None
    tests: TestCounts | None = None


def _tests(payload: object) -> TestCounts | None:
    if not isinstance(payload, list) or len(payload) != 3:
        return None
    key, failed, passed = payload
    if not isinstance(key, str) or not isinstance(failed, int) or not isinstance(passed, int):
        return None
    return TestCounts(key, failed, passed)


def api_stubs(query: str = "", api: tuple[tuple[str, str, str], ...] = SCRIPT_API) -> str:
    needle = query.strip().lower()
    return "\n".join(
        f"{stub}  # {about}"
        for name, stub, about in api
        if needle in name.lower() or needle in about.lower()
    )


def api_functions(claude_read: bool = False, compact: bool = False) -> frozenset[str]:
    names = {name for name, stub, _ in SCRIPT_API if stub.startswith("def ")}
    if claude_read:
        return frozenset(names | {"todo"})
    if compact:
        return frozenset(names | {"check"})
    return frozenset(names)


def worker_argv(config: dict[str, object], python: str = "python") -> list[str]:
    full = {
        **config,
        "ignored": sorted(IGNORED_DIRS),
        "forbidden": PROCESS_FORBIDDEN,
        "host_closed": HOST_CLOSED,
        "max_bytes": SCRIPT_GREP_MAX_FILE_BYTES,
        "max_matches": SCRIPT_GREP_MAX_MATCHES,
        "ask_refused": ASK_OWNER_REFUSED if config.get("expect_red") else "",
        "base_test_note": BASE_TEST_NOTE_RED if config.get("expect_red") else "",
        "names": [name for name, _, _ in SCRIPT_API]
        + ["Result", "EditError"]
        + (["todo"] if config.get("claude_read") else [])
        + (["check"] if config.get("compact_tests") else []),
        "filename": SCRIPT_FILENAME,
    }
    source = f"_CONFIG = json.loads({json.dumps(full)!r})\n"
    return [python, "-I", "-c", f"import json\n{source}{PROLOGUE}\n{_WORKER}"]


def request_payload(code: str) -> bytes:
    return json.dumps({"code": code}).encode()


def _control(payload: object) -> ScriptControl | None:
    if not isinstance(payload, dict):
        return None
    tool, args = payload.get("tool"), payload.get("args")
    if not isinstance(tool, str) or not isinstance(args, dict):
        return None
    return ScriptControl(tool, args)


def parse_reply(data: bytes) -> ScriptRun:
    text = data.decode(errors="replace")
    try:
        payload = json.loads(data)
    except ValueError:
        return ScriptRun(text.rstrip(), True)
    if not isinstance(payload, dict) or not isinstance(payload.get("output"), str):
        return ScriptRun(text.rstrip(), True)
    green = payload.get("green")
    refusal = payload.get("refusal")
    return ScriptRun(
        payload["output"].rstrip(),
        bool(payload.get("failed", True)),
        _control(payload.get("control")),
        green if isinstance(green, bool) else None,
        refusal if isinstance(refusal, str) and refusal else None,
        _tests(payload.get("tests")),
    )
