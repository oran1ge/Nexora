from collections.abc import Iterable
from pathlib import Path

import yaml


def is_markdown_file(path: str) -> bool:
    return Path(path).suffix.casefold() in {".md", ".markdown"}


def shared_document_yaml(lines: Iterable[str]) -> str | None:
    source = iter(lines)
    try:
        opening = next(source)
    except StopIteration:
        return None
    if opening.removeprefix("\ufeff").rstrip("\r\n") != "---":
        return None

    header = []
    for line in source:
        if line.rstrip("\r\n") != "---":
            header.append(line)
            continue
        text = "".join(header)
        try:
            yaml.compose(text, Loader=yaml.SafeLoader)
        except (yaml.YAMLError, RecursionError):
            return None
        return text if any(line.strip() for line in source) else None
    return None
