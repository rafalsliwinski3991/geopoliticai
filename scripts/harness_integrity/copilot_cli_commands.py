"""Expose the Copilot prompt workflows as CLI skills."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read_description(prompt: Path) -> str:
    """Return the frontmatter's `description:` line; its value must be a JSON string."""
    lines = prompt.read_text().splitlines()
    frontmatter = lines[1 : lines.index("---", 1)] if "---" in lines[1:] else []
    for line in frontmatter:
        if line.startswith("description: "):
            try:
                value = json.loads(line.removeprefix("description: "))
            except json.JSONDecodeError:
                value = None
            if isinstance(value, str):
                return line
    raise ValueError(f"{prompt.name}: needs a double-quoted frontmatter description")


def write_skills(root: Path) -> None:
    """Create one CLI entry point per Copilot prompt."""
    for prompt in sorted((root / ".github/prompts").glob("*.prompt.md")):
        name = prompt.name.removesuffix(".prompt.md")
        description = read_description(prompt)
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
