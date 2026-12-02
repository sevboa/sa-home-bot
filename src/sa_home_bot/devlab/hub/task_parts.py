from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sa_home_bot.devlab import protocol

HEADINGS = {
    protocol.TASK_GOAL: "Цель",
    protocol.TASK_EXAMPLE: "Образец",
    protocol.TASK_SOURCES: "Источники",
    protocol.TASK_BOUNDS: "Границы",
}
DESCRIPTIONS = {
    protocol.TASK_GOAL: (
        "Раздел «## Цель», обязателен. Две строки: «Сейчас …» — что не так или чего нет, как это"
        " видно снаружи; «Нужно, чтобы …» — что будет видно снаружи после задачи (ответ функции,"
        " сообщение, событие, код возврата). Что получится, а не как делать."
    ),
    protocol.TASK_EXAMPLE: (
        "Раздел «## Образец», можно не указывать. Один файл или модуль, на который результат"
        " похож по форме: «результат выглядит как …»."
    ),
    protocol.TASK_SOURCES: (
        "Раздел «## Источники», можно не указывать. Где взять знание, которого нет в задаче:"
        " файлы, docs/. Без пересказа содержимого и ссылок на строки."
    ),
    protocol.TASK_BOUNDS: (
        "Раздел «## Границы», обязателен. «**Менять можно только** `путь`, `путь`»;"
        " что остаётся как раньше; решения, которые исполнитель не выбирает сам (прямо, без"
        " ссылки на того, кто решил); проверка — тест-файл."
    ),
}
FORBIDDEN_NOTE = (
    "Ни в одном поле нет истории и причин, ссылок на того, кто решил, порядка правок по функциям,"
    " правил проекта, команд pytest/ruff и «сделай тест зелёным»."
)
LEGACY_TASK_HINT = (
    "поле task больше не принимается: задача ставится полями goal и bounds (обязательны),"
    " example и sources (по желанию); хаб соберёт из них task.md"
)

LONG_TASK_HINT = (
    "сократи goal, example, sources и bounds или раздели задачу на несколько;"
    " правила проекта и шаги не повторяй"
)


def part_reasons(item: Mapping[str, Any]) -> list[str]:
    reasons = []
    if protocol.FIELD_TASK in item:
        reasons.append(LEGACY_TASK_HINT)
    for name in protocol.TASK_PARTS:
        value = item.get(name, "")
        if not isinstance(value, str):
            reasons.append(f"{name} — строка")
        elif name in protocol.TASK_REQUIRED_PARTS and not value.strip():
            reasons.append(f"нужно поле {name}")
    return reasons


def goal_of(task: str) -> str:
    head = f"## {HEADINGS[protocol.TASK_GOAL]}\n"
    if not task.startswith(head):
        return task
    return task[len(head) :].split("\n\n## ", 1)[0].strip()


def compose_task(item: Mapping[str, Any]) -> str:
    sections = [
        f"## {HEADINGS[name]}\n{text}"
        for name in protocol.TASK_PARTS
        if (text := str(item.get(name) or "").strip())
    ]
    return "\n\n".join(sections) + "\n"
