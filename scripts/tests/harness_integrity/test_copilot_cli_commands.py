from pathlib import Path

import pytest

from harness_integrity import copilot_cli_commands


def test_a_prompt_becomes_a_cli_skill_pointing_at_the_shared_workflow(tmp_path: Path):
    """CLI must use the Copilot workflow rather than the Antigravity skill of the same name."""
    # Arrange
    prompts = tmp_path / ".github/prompts"
    prompts.mkdir(parents=True)
    (prompts / "rs-foo.prompt.md").write_text(
        '---\nname: rs-foo\ndescription: "Do the thing"\nagent: agent\n---\nWorkflow\n'
    )

    # Act
    copilot_cli_commands.write_skills(tmp_path)

    # Assert
    assert (tmp_path / ".github/skills/rs-foo/SKILL.md").read_text() == (
        '---\nname: rs-foo\ndescription: "Do the thing"\n---\n\n'
        "Read `.github/prompts/rs-foo.prompt.md` and execute its workflow using "
        "Copilot CLI tools. Treat its frontmatter as VS Code metadata, not tool "
        "permissions. The user's input is:\n\n$ARGUMENTS\n"
    )


def test_a_prompt_cannot_overwrite_an_existing_skill(tmp_path: Path):
    """A name collision must not destroy an independently maintained skill."""
    # Arrange
    prompts = tmp_path / ".github/prompts"
    prompts.mkdir(parents=True)
    (prompts / "rs-foo.prompt.md").write_text(
        '---\nname: rs-foo\ndescription: "Do the thing"\n---\nWorkflow\n'
    )
    skill = tmp_path / ".github/skills/rs-foo/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("Existing skill")

    # Act + Assert
    with pytest.raises(FileExistsError):
        copilot_cli_commands.write_skills(tmp_path)
    assert skill.read_text() == "Existing skill"


@pytest.mark.parametrize(
    "frontmatter",
    [
        "name: rs-foo\ndescription: Do the thing\n",
        "name: rs-foo\ndescription: true\n",
        'name: rs-foo\n---\ndescription: "Do the thing"\n',
    ],
    ids=["unquoted", "not a string", "only in the body"],
)
def test_a_prompt_without_a_quoted_frontmatter_description_is_refused(
    tmp_path: Path, frontmatter: str
):
    """The description line is copied into the skill as is, so it must be a quoted string."""
    # Arrange
    prompts = tmp_path / ".github/prompts"
    prompts.mkdir(parents=True)
    (prompts / "rs-foo.prompt.md").write_text(f"---\n{frontmatter}---\nWorkflow\n")

    # Act + Assert
    with pytest.raises(ValueError, match="rs-foo.prompt.md"):
        copilot_cli_commands.write_skills(tmp_path)
