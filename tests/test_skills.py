from pathlib import Path

import pytest

from codeagent.skills import Catalog, SkillError, discover, parse_skill

from .support import ROOT

VALID = """---
name: {name}
description: Do one kind of work. Use when the user asks for it.
metadata:
  version: "2.1.0"
---

1. Do the work.
"""


def write_skill(root: Path, name: str, text: str | None = None) -> Path:
    directory = root / name
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(VALID.format(name=name) if text is None else text, encoding="utf-8")
    return directory


def test_repository_skills_follow_the_specification() -> None:
    discovery = discover([(ROOT / "skills", "local")])
    assert discovery.problems == ()
    assert set(discovery.names()) == {"fix-failing-test", "tracker-report", "release-notes"}


def test_parse_reads_catalog_fields_and_body(tmp_path: Path) -> None:
    skill = parse_skill(write_skill(tmp_path, "do-work"))
    assert (skill.name, skill.version, skill.body) == ("do-work", "2.1.0", "1. Do the work.")
    assert skill.description.startswith("Do one kind of work")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("no frontmatter at all", "must start with YAML frontmatter"),
        ("---\nname: [unclosed\n---\nbody", "not valid YAML"),
        ("---\ndescription: x\n---\nbody", "needs a non-empty 'name'"),
        ("---\nname: broken\n---\nbody", "needs a non-empty 'description'"),
        ("---\nname: Broken_Name\ndescription: x\n---\nbody", "lowercase letters"),
        ("---\nname: other\ndescription: x\n---\nbody", "must match the directory name"),
        ("---\nname: broken\ndescription: x\n---\n", "has no instructions"),
        ("---\nname: off\ndescription: x\n---\nbody", "must be text"),
    ],
)
def test_invalid_skill_gives_a_clear_error(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(SkillError, match=message):
        parse_skill(write_skill(tmp_path, "broken", text))


def test_broken_skill_does_not_stop_the_others(tmp_path: Path) -> None:
    write_skill(tmp_path, "good-one")
    write_skill(tmp_path, "broken", "---\nname: broken\n---\nbody")
    write_skill(tmp_path, "good-two")
    discovery = discover([(tmp_path, "local")])
    assert discovery.names() == ("good-one", "good-two")
    assert [problem.path.name for problem in discovery.problems] == ["broken"]


def test_new_folder_is_found_on_the_next_discovery(tmp_path: Path) -> None:
    write_skill(tmp_path, "first")
    assert discover([(tmp_path, "local")]).names() == ("first",)
    write_skill(tmp_path, "second")
    assert discover([(tmp_path, "local")]).names() == ("first", "second")


def test_disabled_and_duplicate_skills(tmp_path: Path) -> None:
    write_skill(tmp_path / "a", "same")
    write_skill(tmp_path / "b", "same")
    write_skill(tmp_path / "b", "turned-off")
    discovery = discover([(tmp_path / "a", "market"), (tmp_path / "b", "local")], disabled=["turned-off"])
    assert discovery.names() == ("same",)
    assert discovery.get("same").source == "market"
    assert discovery.disabled == ("turned-off",)
    assert discovery.problems == ()
    assert "from market takes precedence" in discovery.shadowed[0].message


def test_catalog_lists_only_names_and_descriptions(tmp_path: Path) -> None:
    catalog = Catalog((parse_skill(write_skill(tmp_path, "do-work")),))
    prompt = catalog.prompt()
    assert "do-work: Do one kind of work" in prompt
    assert "1. Do the work." not in prompt
    assert Catalog().prompt() == ""


def test_load_skill_returns_instructions_and_a_journal_note(tmp_path: Path) -> None:
    catalog = Catalog((parse_skill(write_skill(tmp_path, "do-work")),))
    outcome = catalog.tool().execute({"name": "do-work"}, 10_000)
    assert outcome.ok
    assert outcome.streams["instructions"] == "1. Do the work."
    assert outcome.notes[0][0] == "skill_loaded"
    assert outcome.notes[0][1]["name"] == "do-work"


def test_digest_changes_with_any_file(tmp_path: Path) -> None:
    directory = write_skill(tmp_path, "do-work")
    before = parse_skill(directory).digest
    (directory / "notes.md").write_text("extra", encoding="utf-8")
    assert parse_skill(directory).digest != before
