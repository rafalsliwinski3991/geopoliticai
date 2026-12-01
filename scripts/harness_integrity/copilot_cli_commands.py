"""Expose the Copilot prompt workflows as CLI skills."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def write_skills(root: Path) -> None:
    """Create one CLI entry point per Copilot prompt."""
    for prompt in sorted((root / ".github/prompts").glob("*.prompt.md")):
        name = prompt.name.removesuffix(".prompt.md")
        lines = prompt.read_text().splitlines()
        description = next(
            line for line in lines[1:] if line.startswith("description: ")
        )
        json.loads(description.removeprefix("description: "))
        skill = root / ".github/skills" / name / "SKILL.md"
        if skill.exists():
            raise FileExistsError(f"CLI command collides with existing skill: {skill}")
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text(
            f"---\nname: {name}\n{description}\n---\n\n"
            f"Read `.github/prompts/{prompt.name}` and execute its workflow using "
            "Copilot CLI tools. Treat its frontmatter as VS Code metadata, not tool "
            "permissions. The user's input is:\n\n$ARGUMENTS\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    write_skills(ROOT)
