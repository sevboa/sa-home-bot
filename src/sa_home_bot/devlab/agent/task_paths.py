
from __future__ import annotations

import re


def _extract_paths(text: str) -> set[str]:
    paths = set()
    backtick_paths = re.findall(r'`([^`]+)`', text)
    for path in backtick_paths:
        cleaned = path.rstrip('.,;')
        if cleaned and '/' in cleaned and '.' in cleaned:
            paths.add(cleaned)

    if not paths:
        words = re.findall(r'\b[\w./-]+\.[\w/]+\b', text)
        for word in words:
            cleaned = word.rstrip('.,;')
            if cleaned and '/' in cleaned and '.' in cleaned:
                paths.add(cleaned)

    return paths


def free_read_paths(task_text: str) -> set[str]:
    paths = set()
    for section in ["## Образец", "## Источники"]:
        pattern = rf"{re.escape(section)}\n(.*?)(?=\n##|$)"
        match = re.search(pattern, task_text, re.DOTALL)
        if match:
            content = match.group(1)
            paths.update(_extract_paths(content))
    return paths


def draft_path(task_text: str, write_prefixes: tuple[str, ...]) -> str | None:
    pattern = r'\*\*Менять можно только\*\*\s*(.*?)(?=\n\n|\n##|$)'
    match = re.search(pattern, task_text, re.DOTALL)
    if match:
        content = match.group(1)
        paths = _extract_paths(content)
        for path in sorted(paths):
            for prefix in write_prefixes:
                if path.startswith(prefix):
                    return path

    pattern = r"## Менять можно только\n(.*?)(?=\n##|$)"
    match = re.search(pattern, task_text, re.DOTALL)
    if match:
        content = match.group(1)
        for line in content.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                for prefix in write_prefixes:
                    if line.startswith(prefix):
                        return line

    return None
