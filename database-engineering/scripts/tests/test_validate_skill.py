import pytest

import validate_skill
from _report import UsageError

GOOD = "---\nname: my-skill\ndescription: Does X. Use when Y.\n---\n\n# My skill\n\nSee [a](references/a.md#part-two).\n"


@pytest.fixture
def skill(tmp_path):
    root = tmp_path / "my-skill"
    (root / "references").mkdir(parents=True)
    (root / "SKILL.md").write_text(GOOD)
    (root / "references" / "a.md").write_text("# A\n\n## Part two\n\nText.\n")
    return root


def rules(root):
    return {f.rule for f in validate_skill.SkillValidator(root).run().findings}


def test_valid_skill(skill):
    assert rules(skill) == set()


@pytest.mark.parametrize("old, new, rule", [
    ("---\nname", "name", "SKILL001"),
    ("description: Does", "description: [Does", "SKILL001"),
    ("my-skill\ndesc", "My-Skill\ndesc", "SKILL002"),
    ("my-skill\ndesc", "other\ndesc", "SKILL002"),
    ("Does X. Use when Y.", "x" * 1025, "SKILL002"),
    ("Does X. Use when Y.", "Does <b>X</b>.", "SKILL002"),
    ("name: my", "extra: 1\nname: my", "SKILL002"),
    ("name: my", "metadata:\n  version: 1.0\nname: my", "SKILL002"),
    ("a.md#part-two", "missing.md", "SKILL004"),
    ("#part-two", "#part-three", "SKILL004"),
    ("references/a.md#part-two", "../other.md", "SKILL004"),
    ("See [a](references/a.md#part-two).", "Nothing.", "SKILL005"),
    ("# My skill", "# My skill\n\nTO" + "DO: write", "SKILL008"),
    ("# My skill", "# My skill" + "\nline" * 600, "SKILL003"),
])
def test_rule_fires(skill, old, new, rule):
    (skill / "SKILL.md").write_text(GOOD.replace(old, new, 1))
    assert rule in rules(skill)


def test_empty_and_long_reference(skill):
    ref = skill / "references" / "a.md"
    ref.write_text("# A\n\n## Part two\n" + "line\n" * 120)
    assert rules(skill) == {"SKILL007"}
    ref.write_text("")
    assert "SKILL006" in rules(skill)


def test_links_in_code_blocks_and_urls_are_ignored(skill):
    (skill / "SKILL.md").write_text(GOOD + "\n```\n[x](nope.md)\n```\n[site](https://example.com/none)\n")
    assert rules(skill) == set()


def test_engine_file_sections(skill):
    (skill / "SKILL.md").write_text(GOOD + "\n[e](references/engines/e.md)\n")
    (skill / "references" / "engines").mkdir()
    engine = skill / "references" / "engines" / "e.md"
    engine.write_text("# E\n" + "".join(f"\n## {s}\n\nText.\n" for s in validate_skill.ENGINE_SECTIONS))
    assert rules(skill) == set()
    engine.write_text(engine.read_text().replace("## Common mistakes", "## Pitfalls"))
    assert rules(skill) == {"SKILL009"}


def test_missing_skill_md(tmp_path):
    with pytest.raises(UsageError):
        validate_skill.SkillValidator(tmp_path).run()
    assert validate_skill.main([str(tmp_path)]) == 2
