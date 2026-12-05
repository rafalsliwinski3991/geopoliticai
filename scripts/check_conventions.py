"""Check two review-blocking conventions: test sections and constant placement.

Run from the project root:

    python3 scripts/check_conventions.py [--root DIR] [--write-baseline]

Rule `test-sections`: every `test_*` function or method in a Python file under a
`tests/` directory holds `# Arrange`, `# Act`, `# Assert` in that order, or
`# Arrange` then `# Act + Assert` (the rs-unit-tests skill's rule).

Rule `constant-placement`: a module-level assignment to an UPPER_SNAKE name after
the module's first `def` or `class` is a finding, unless its value refers to a
function or class the module defines above it (`LIMITS = Limits(...)`).

Inside a git work tree the files are the ones git lists (tracked plus untracked,
minus what `.gitignore` excludes), so virtualenvs and build output drop out on
their own. Outside git the tree is walked, pruning hidden and skipped
directories. A file that is not valid UTF-8 is reported and skipped.

Today's offenders live in the baseline, one finding per line. The check fails on
a finding the baseline does not list and on a baseline line that no longer
matches a finding, so the baseline can only shrink.

Stdlib only: CI may run this with a bare python3.
"""

import argparse
import ast
import io
import os
import re
import subprocess
import sys
import tokenize
from collections.abc import Iterator
from pathlib import Path

BASELINE = "scripts/conventions_baseline.txt"
SKIP_DIRS = {"node_modules", "migrations"}
SKIP_PATHS = (("alembic", "versions"),)
CONSTANT_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
SECTION_COMMENT = re.compile(r"^\s*#\s*(Arrange|Act \+ Assert|Act|Assert)\b")


def _skipped(rel: Path) -> bool:
    dirs = rel.parts[:-1]
    if any(part.startswith(".") or part in SKIP_DIRS for part in dirs):
        return True
    return any(
        dirs[i : i + len(skip)] == skip for skip in SKIP_PATHS for i in range(len(dirs))
    )


def _git_python_files(root: Path) -> list[Path] | None:
    """Python files git lists under root, or None when root is not in a work tree."""
    try:
        listed = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=root,
            capture_output=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    names = {name for name in listed.decode("utf-8", "replace").split("\0") if name}
    return [root / name for name in sorted(names) if name.endswith(".py")]


def _walked_python_files(root: Path) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS
        )
        for name in sorted(filenames):
            if name.endswith(".py"):
                yield Path(dirpath) / name


def _python_files(root: Path) -> Iterator[Path]:
    listed = _git_python_files(root)
    files = _walked_python_files(root) if listed is None else listed
    for path in files:
        rel = path.relative_to(root)
        if path.is_file() and not _skipped(rel):
            yield path


def _comments_by_line(text: str) -> dict[int, str]:
    """Map each line number to its comment; a `#` inside a string is not one."""
    tokens = tokenize.generate_tokens(io.StringIO(text).readline)
    return {t.start[0]: t.string for t in tokens if t.type == tokenize.COMMENT}


def _sections_ok(comments: list[str]) -> bool:
    sections = [m.group(1) for c in comments if (m := SECTION_COMMENT.match(c))]
    if "Arrange" not in sections:
        return False
    rest = sections[sections.index("Arrange") + 1 :]
    if "Act + Assert" in rest:
        return True
    if "Act" not in rest:
        return False
    return "Assert" in rest[rest.index("Act") + 1 :]


def _test_functions(tree: ast.Module):
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test_"):
                yield node.name, node
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(
                    item, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and item.name.startswith("test_"):
                    yield f"{node.name}.{item.name}", item


def _test_section_findings(rel: str, tree: ast.Module, comments: dict[int, str]):
    for name, node in _test_functions(tree):
        span = range(node.lineno, node.end_lineno + 1)
        if not _sections_ok([comments[n] for n in span if n in comments]):
            yield f"test-sections {rel}::{name}"


def _assigned_constants(node: ast.stmt) -> list[str]:
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, ast.AnnAssign):
        targets = [node.target]
    else:
        return []
    return [
        t.id for t in targets if isinstance(t, ast.Name) and CONSTANT_NAME.match(t.id)
    ]


def _constant_findings(rel: str, tree: ast.Module):
    defined: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
            continue
        names = _assigned_constants(node)
        if not defined or not names or node.value is None:
            continue
        used = {n.id for n in ast.walk(node.value) if isinstance(n, ast.Name)}
        if used & defined:
            continue
        for name in names:
            yield f"constant-placement {rel}:{name}"


def find(root: Path) -> list[str]:
    """Return every finding under root, sorted, with paths relative to root."""
    findings: list[str] = []
    for path in _python_files(root):
        rel_path = path.relative_to(root)
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            print(f"skipped, not UTF-8: {rel_path.as_posix()}", file=sys.stderr)
            continue
        try:
            tree = ast.parse(text, filename=str(path))
        except SyntaxError:
            continue
        rel = rel_path.as_posix()
        if "tests" in rel_path.parts[:-1]:
            findings.extend(_test_section_findings(rel, tree, _comments_by_line(text)))
        findings.extend(_constant_findings(rel, tree))
    return sorted(findings)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=".", help="project root (default: .)")
    parser.add_argument(
        "--write-baseline",
        action="store_true",
        help="record every current finding in the baseline and exit 0",
    )
    args = parser.parse_args(argv)
    root = Path(args.root)
    baseline_path = root / BASELINE
    findings = find(root)

    if args.write_baseline:
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text("".join(f"{f}\n" for f in findings))
        print(f"Wrote {len(findings)} findings to {BASELINE}.")
        return 0

    baseline = set()
    if baseline_path.exists():
        baseline = {
            line.strip()
            for line in baseline_path.read_text().splitlines()
            if line.strip()
        }
    new = [f for f in findings if f not in baseline]
    stale = sorted(baseline - set(findings))
    for finding in new:
        print(f"new finding: {finding}")
    for line in stale:
        print(f"fixed, remove from {BASELINE}: {line}")
    if new or stale:
        return 1
    print(f"Conventions clean ({len(findings)} baselined findings).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
