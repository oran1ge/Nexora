import os

import pytest

from nexora_demo.local_skills import discover_local_skills


@pytest.fixture
def make_skill():
    def write(root, slug, header=None):
        directory = root / slug
        directory.mkdir(parents=True)
        if header is None:
            header = f"name: {slug}\ndescription: A synthetic skill."
        (directory / "SKILL.md").write_text(f"---\n{header}\n---\n# Sample body\n", encoding="utf-8")
        return directory

    return write


def test_plugin_uses_yaml_metadata_and_directory_id(tmp_path, make_skill):
    directory = make_skill(tmp_path, "sample-review")
    manifest = (
        '---\r\nname: "Sample: review" # Display name\r\n'
        "description: >-\r\n  Checks wording.\r\n  Uses synthetic examples.\r\n"
        "license: 'MIT'\r\nmetadata: {version: 1, labels: [sample]}\r\n"
        "---\r\n# Sample\r\n"
    )
    (directory / "SKILL.md").write_bytes(b"\xef\xbb\xbf" + manifest.encode("utf-8"))

    skill = discover_local_skills((tmp_path,))["local-sample-review"]

    assert skill.plugin() == {
        "id": "local-sample-review",
        "kind": "skill",
        "name": "Sample: review",
        "description": "Checks wording. Uses synthetic examples.",
        "license": "MIT",
        "source_label": "本机 Skills",
    }
    assert skill.read() == manifest


def test_discovery_is_shallow_and_prefers_first_valid_root(tmp_path, make_skill):
    first = tmp_path / "z-preferred"
    second = tmp_path / "a-secondary"
    make_skill(first, "shared", "name: First example\ndescription: Preferred.")
    make_skill(second, "shared", "name: Second example\ndescription: Lower priority.")
    make_skill(first, "fallback", "name: Broken\ndescription: [")
    make_skill(second, "fallback")
    make_skill(first / "group", "nested")
    make_skill(first, ".hidden")
    make_skill(first, "Uppercase")
    make_skill(first, "with_underscore")
    make_skill(first, "-leading-hyphen")
    make_skill(first, "repeated--hyphen")
    make_skill(first, "x" * 65)
    (first / "file").touch()
    (first / "SKILL.md").write_text("---\nname: Root\ndescription: Root fixture.\n---\n", encoding="utf-8")
    wrong_case = first / "wrong-case" / "skill.md"
    wrong_case.parent.mkdir()
    wrong_case.write_bytes((first / "SKILL.md").read_bytes())
    (first / "directory-manifest" / "SKILL.md").mkdir(parents=True)
    make_skill(tmp_path / "unconfigured", "standalone")

    skills = discover_local_skills((tmp_path / "missing", first / "file", first, second))

    assert set(skills) == {"local-shared", "local-fallback"}
    assert skills["local-shared"].plugin()["name"] == "First example"
    assert skills["local-fallback"].plugin() == {
        "id": "local-fallback",
        "kind": "skill",
        "name": "fallback",
        "description": "A synthetic skill.",
        "source_label": "本机 Skills",
    }


@pytest.mark.parametrize(
    "manifest",
    [
        b"# Missing YAML header\n",
        b"---\nname: Missing terminator\ndescription: Sample.\n",
        b"---\n- name: Sequence\n---\n",
        b"---\nname: Broken\ndescription: [unfinished\n---\n",
        b"---\nname: Missing description\n---\n",
        b"---\nname: Blank description\ndescription: '   '\n---\n",
        b"---\nname: Nonstring description\ndescription: [words]\n---\n",
        b"---\nname: !example Tagged name\ndescription: Sample.\n---\n",
        b"---\nname: Duplicate\nname: Other\ndescription: Sample.\n---\n",
        b"---\nname: Invalid UTF-8\ndescription: \xff\n---\n",
        b'---\nname: Escaped control\ndescription: "example\\0text"\n---\n',
        b"---\nname: Large header\ndescription: Sample.\n# " + b"x" * 16384 + b"\n---\n",
        b"---\nname: Large body\ndescription: Sample.\n---\n" + b"x" * (256 * 1024),
        b"---\nname: Deep YAML\ndescription: Sample.\nmetadata: " + b"[" * 1000 + b"]" * 1000 + b"\n---\n",
    ],
    ids=[
        "missing-header", "unclosed-header", "nonmapping", "malformed-yaml", "missing-description",
        "blank-description", "wrong-field-type", "tagged-string", "duplicate-key", "invalid-utf8",
        "escaped-control", "large-header", "large-body", "deep-yaml",
    ],
)
def test_discovery_skips_invalid_or_oversized_manifests(tmp_path, make_skill, manifest):
    directory = make_skill(tmp_path, "unusable")
    (directory / "SKILL.md").write_bytes(manifest)
    make_skill(tmp_path, "usable")

    assert set(discover_local_skills((tmp_path,))) == {"local-usable"}


def test_discovery_rejects_linked_skill_directories_and_manifests(tmp_path, make_skill):
    outside = make_skill(tmp_path / "outside", "sample")
    root = tmp_path / "configured"
    make_skill(root, "regular")
    (root / "linked-directory").symlink_to(outside, target_is_directory=True)
    linked_manifest = root / "linked-manifest" / "SKILL.md"
    linked_manifest.parent.mkdir()
    linked_manifest.symlink_to(outside / "SKILL.md")

    assert set(discover_local_skills((root,))) == {"local-regular"}


def test_read_loads_current_manifest_and_text_references_on_demand(tmp_path, make_skill):
    directory = make_skill(tmp_path, "sample")
    skill = discover_local_skills((tmp_path,))["local-sample"]
    manifest = (directory / "SKILL.md").read_text(encoding="utf-8") + "\nUpdated body.\n"
    (directory / "SKILL.md").write_text(manifest, encoding="utf-8")
    references = {
        "README.md": "# Sample references\n",
        "LICENSE": "Synthetic license fixture\n",
        "references/guide.markdown": "# 指南\n",
        "examples/nested/config.yml": "sample: value\n",
        "examples/nested/rules.yaml": "- sample\n",
        "assets/example.txt": "Sample text\n",
    }
    for path, content in references.items():
        file = directory / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")

    assert skill.read() == manifest
    for path, content in references.items():
        assert skill.read(path) == content
    assert skill.read("./references/guide.markdown") == "# 指南\n"
    assert skill.read("references/missing.md") is None


def test_verbose_local_description_is_shortened_in_the_catalog_without_changing_source(tmp_path, make_skill):
    directory = make_skill(tmp_path, "verbose")
    manifest = "---\nname: Verbose\ndescription: " + "x" * 1200 + "\n---\n# Original skill\n"
    (directory / "SKILL.md").write_text(manifest, encoding="utf-8")

    skill = discover_local_skills((tmp_path,))["local-verbose"]
    assert len(skill.plugin()["description"]) == 1024
    assert skill.read() == manifest


def test_read_rejects_unsafe_paths_even_when_files_exist(tmp_path, make_skill):
    directory = make_skill(tmp_path, "sample")
    other = make_skill(tmp_path, "other")
    forbidden = (
        ".hidden.md",
        "references/.private/example.yaml",
        "Agents/OpenAI.YAML",
        "settings.yml",
        "config.yaml",
        "runnable.sh",
        "C:/reference.md",
        "reference\\guide.md",
    )
    for path in (*forbidden, "references/allowed.md"):
        file = directory / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("Synthetic data\n", encoding="utf-8")
    skill = discover_local_skills((tmp_path,))["local-sample"]

    for path in (
        *forbidden,
        str(directory / "references/allowed.md"),
        str(other / "SKILL.md"),
        "../other/SKILL.md",
        "references/../SKILL.md",
        "references/allowed.md/",
        "",
    ):
        assert skill.read(path) is None, path


def test_read_rejects_file_and_directory_symlinks(tmp_path, make_skill):
    directory = make_skill(tmp_path, "sample")
    outside = make_skill(tmp_path, "outside")
    skill = discover_local_skills((tmp_path,))["local-sample"]
    (directory / "linked.md").symlink_to(outside / "SKILL.md")
    (directory / "linked-directory").symlink_to(outside, target_is_directory=True)
    (directory / "loop.txt").symlink_to("loop.txt")
    (directory / "alias.md").symlink_to("SKILL.md")

    for path in ("linked.md", "linked-directory/SKILL.md", "loop.txt", "alias.md"):
        assert skill.read(path) is None, path


def test_read_rejects_a_symlink_replacing_an_ancestor_of_the_skill_root(tmp_path, make_skill):
    parent = tmp_path / "original"
    root = parent / "skills"
    make_skill(root, "sample")
    skill = discover_local_skills((root,))["local-sample"]
    replacement = tmp_path / "replacement"
    make_skill(replacement / "skills", "sample")
    parent.rename(tmp_path / "renamed")
    parent.symlink_to(replacement, target_is_directory=True)

    assert skill.read() is None


def test_read_rejects_binary_oversized_and_nonregular_files(tmp_path, make_skill):
    directory = make_skill(tmp_path, "sample")
    skill = discover_local_skills((tmp_path,))["local-sample"]
    (directory / "nul.md").write_bytes(b"printable\x00data")
    (directory / "binary.txt").write_bytes(b"\xff\xfe\x80")
    (directory / "folder.md").mkdir()
    os.mkfifo(directory / "pipe.txt")
    at_limit = "文" * ((256 * 1024) // 3) + "x"
    (directory / "limit.txt").write_text(at_limit, encoding="utf-8")
    (directory / "oversized.txt").write_text(at_limit + "x", encoding="utf-8")

    assert skill.read("limit.txt") == at_limit
    for path in ("nul.md", "binary.txt", "folder.md", "pipe.txt", "oversized.txt"):
        assert skill.read(path) is None, path
