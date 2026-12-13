"""Discover local Skill metadata and read bounded text from a Skill directory."""

from codecs import BOM_UTF8
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
import os
from pathlib import Path, PurePosixPath
import re
import stat
from typing import BinaryIO

import yaml
from yaml.nodes import MappingNode, ScalarNode


_MANIFEST = "SKILL.md"
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_MAX_FILE_BYTES = 256 * 1024
_MAX_FRONTMATTER_BYTES = 16 * 1024
_FIELD_LIMITS = {"name": 128, "description": 1024, "license": 256}
_YAML_STRING = "tag:yaml.org,2002:str"
_YAML_MAPPING = "tag:yaml.org,2002:map"
_NON_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")
_YAML_SUFFIXES = {".yaml", ".yml"}
_TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".text", *_YAML_SUFFIXES}
_TEXT_FILENAMES = {"readme", "license", "notice", "copying"}
_RESERVED_CONFIG_STEMS = {"config", "settings", "mcp", "openai"}
_SAFE_FILE_OPENS = (
    os.open in os.supports_dir_fd
    and os.listdir in os.supports_fd
    and os.scandir in os.supports_fd
    and all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK"))
)


@dataclass(frozen=True, slots=True)
class LocalSkill:
    id: str
    name: str
    description: str
    _directory: Path = field(repr=False)
    license: str | None = None

    def plugin(self) -> dict:
        plugin = {
            "id": self.id,
            "kind": "skill",
            "name": self.name,
            "description": self.description,
            "source_label": "本机 Skills",
        }
        if self.license is not None:
            plugin["license"] = self.license
        return plugin

    def read(self, path: str = "SKILL.md") -> str | None:
        """Read the full manifest or a supported relative text reference."""
        parts = _reference_parts(path)
        if parts is None or not _SAFE_FILE_OPENS:
            return None
        try:
            with _open_directory(self._directory.joinpath(*parts[:-1])) as directory_fd:
                with _open_text_file(directory_fd, parts[-1]) as stream:
                    data = stream.read(_MAX_FILE_BYTES + 1)
            if len(data) > _MAX_FILE_BYTES:
                return None
            text = data.decode("utf-8-sig")
        except (OSError, ValueError):
            return None
        return None if _NON_TEXT.search(text) else text


def discover_local_skills(roots: tuple[Path, ...]) -> dict[str, LocalSkill]:
    """Find one level of Skills under each root, keeping the first valid ID."""
    skills = {}
    if not _SAFE_FILE_OPENS:
        return skills
    for root in roots:
        try:
            directory = root.resolve(strict=True)
            with _open_directory(directory) as root_fd:
                for slug in sorted(os.listdir(root_fd)):
                    if len(slug) > 64 or not _SLUG.fullmatch(slug):
                        continue
                    skill_id = f"local-{slug}"
                    if skill_id in skills:
                        continue
                    metadata = _skill_metadata(root_fd, slug)
                    if metadata is not None:
                        skills[skill_id] = LocalSkill(
                            id=skill_id,
                            name=metadata["name"],
                            description=metadata["description"],
                            _directory=directory / slug,
                            license=metadata.get("license"),
                        )
        except (OSError, ValueError, RuntimeError):
            continue
    return skills


def _reference_parts(path: str) -> tuple[str, ...] | None:
    if not isinstance(path, str) or "\\" in path or ":" in path or path.endswith("/"):
        return None
    reference = PurePosixPath(path)
    parts = reference.parts
    if not parts or reference.is_absolute() or any(part.startswith(".") for part in parts):
        return None
    suffix = reference.suffix.casefold()
    if suffix not in _TEXT_SUFFIXES and reference.name.casefold() not in _TEXT_FILENAMES:
        return None
    if parts[0].casefold() == "agents":
        return None
    if len(parts) == 1 and suffix in _YAML_SUFFIXES and reference.stem.casefold() in _RESERVED_CONFIG_STEMS:
        return None
    return parts


@contextmanager
def _open_directory(path: Path, *, parent_fd: int | None = None) -> Iterator[int]:
    # Open one component at a time so replacing a parent with a symlink cannot redirect the read.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parts = iter(path.parts)
    directory_fd = os.open(next(parts), flags, dir_fd=parent_fd)
    try:
        for part in parts:
            child_fd = os.open(part, flags, dir_fd=directory_fd)
            os.close(directory_fd)
            directory_fd = child_fd
        yield directory_fd
    finally:
        os.close(directory_fd)


@contextmanager
def _open_text_file(directory_fd: int, name: str) -> Iterator[BinaryIO]:
    # Nonblocking open lets us reject FIFOs without waiting for a writer.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    file_fd = os.open(name, flags, dir_fd=directory_fd)
    try:
        info = os.fstat(file_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_FILE_BYTES:
            raise ValueError("Expected a size-limited regular file")
        with os.fdopen(file_fd, "rb", closefd=False) as stream:
            yield stream
    finally:
        os.close(file_fd)


def _skill_metadata(root_fd: int, slug: str) -> dict[str, str] | None:
    try:
        with _open_directory(Path(slug), parent_fd=root_fd) as directory_fd:
            with os.scandir(directory_fd) as entries:
                if not any(entry.name == _MANIFEST for entry in entries):
                    return None
            with _open_text_file(directory_fd, _MANIFEST) as stream:
                return read_skill_metadata(stream)
    except (OSError, ValueError, RecursionError, yaml.YAMLError):
        return None


def read_skill_metadata(stream: BinaryIO) -> dict[str, str] | None:
    """Read supported metadata from the frontmatter of a Skill manifest."""
    opening = stream.readline(_MAX_FRONTMATTER_BYTES + 1)
    if opening.removeprefix(BOM_UTF8).rstrip(b" \t\r\n") != b"---":
        return None

    remaining = _MAX_FRONTMATTER_BYTES - len(opening)
    header = bytearray()
    while remaining > 0:
        line = stream.readline(remaining + 1)
        if not line or len(line) > remaining:
            return None
        if line.rstrip(b" \t\r\n") == b"---":
            break
        header.extend(line)
        remaining -= len(line)
    else:
        return None

    # Compose YAML nodes without constructing values or expanding mapping merges.
    document = yaml.compose(header.decode("utf-8"), Loader=yaml.SafeLoader)
    if not isinstance(document, MappingNode) or document.tag != _YAML_MAPPING:
        return None
    metadata = {}
    for key, value in document.value:
        if not isinstance(key, ScalarNode) or key.tag != _YAML_STRING or key.value not in _FIELD_LIMITS:
            continue
        if key.value in metadata or not isinstance(value, ScalarNode) or value.tag != _YAML_STRING:
            return None
        text = value.value.strip()
        if not text or _NON_TEXT.search(value.value):
            return None
        limit = _FIELD_LIMITS[key.value]
        if len(text) > limit and key.value != "description":
            return None
        metadata[key.value] = text if len(text) <= limit else text[:limit - 1].rstrip() + "…"
    return metadata if "name" in metadata and "description" in metadata else None
