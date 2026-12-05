from __future__ import annotations

import pytest

from sa_home_bot.devlab.hub.task_parts import check_files_of

TAIL = "Тест не меняй; если считаешь, что он расходится с поведением, спроси."
FILE_A = "tests/unit/test_task_parts_check_files_a.py"
FILE_B = "tests/unit/test_task_parts_check_files_b.py"


@pytest.mark.parametrize(
    ("bounds", "files"),
    [
        (
            f"Проверка: {FILE_A}, {TAIL}",
            [FILE_A],
        ),
        (
            f"Проверка: {FILE_A}, {FILE_B}. {TAIL}",
            [FILE_A, FILE_B],
        ),
        (
            f"Проверка: {FILE_A}. {TAIL}",
            [FILE_A],
        ),
        (
            "Границы: можно менять только tests/unit/test_other.py.",
            [],
        ),
        (
            "Проверка: ",
            [],
        ),
    ],
)
def test_check_files_of_returns_only_check_line_test_files(bounds, files):
    assert check_files_of(bounds) == files
