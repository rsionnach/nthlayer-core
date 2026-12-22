"""Print the nthlayer-common tag CI checks out: ``v<floor>`` [opensrm-nzs2.2].

CI tests core against the nthlayer-common its floor declares, not against
common's floating ``main``, so a common release changes nothing here until this
repo raises its floor. Decision:
nthlayer/docs/superpowers/decisions/dependency-pinning-and-release-cadence.md.

Usage: ``python3 scripts/common_floor_tag.py [pyproject.toml]`` prints
``v6.3.0`` and exits 0; on anything it cannot read as exactly one ``>=X.Y.Z``
floor it prints the reason to stderr and exits 2. Standard library only: CI
runs it on the runner's own python3, before uv has installed anything.
"""
from __future__ import annotations

import sys
import tomllib
from pathlib import Path

PACKAGE = "nthlayer-common"
DEFAULT_PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"

# Characters that end a PEP 508 name: extras, a specifier, a marker, or a URL.
_NAME_ENDS = frozenset("[<>=!~;@ (")


class FloorError(ValueError):
    """The declaration has no single ``>=X.Y.Z`` floor."""


def _canonical(name: str) -> str:
    """PEP 503: lower case, every run of ``-``, ``_`` and ``.`` one ``-``."""
    parts = name.lower().replace("_", "-").replace(".", "-").split("-")
    return "-".join(part for part in parts if part)


def _split_name(requirement: str) -> tuple[str, str]:
    """Return (name, rest) of one PEP 508 requirement string."""
    for index, char in enumerate(requirement):
        if char in _NAME_ENDS:
            return requirement[:index].strip(), requirement[index:]
    return requirement.strip(), ""


def _specifiers(rest: str) -> list[str]:
    """The comma-separated version clauses, extras and marker dropped."""
    rest = rest.split(";", 1)[0].strip()
    if rest.startswith("["):
        close = rest.find("]")
        if close < 0:
            raise FloorError(f"unclosed extras in {rest!r}")
        rest = rest[close + 1:].strip()
    if rest.startswith("(") and rest.endswith(")"):
        rest = rest[1:-1]
    return [clause.strip() for clause in rest.split(",") if clause.strip()]


def _release(text: str) -> str:
    parts = text.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise FloorError(f"floor {text!r} is not a plain X.Y.Z release")
    return text


def floor_tag(dependencies: list[str]) -> str:
    """The ``v<floor>`` tag of nthlayer-common in ``dependencies``."""
    matches = [
        rest for name, rest in map(_split_name, dependencies)
        if _canonical(name) == PACKAGE
    ]
    if len(matches) != 1:
        raise FloorError(f"{PACKAGE} is declared {len(matches)} times, not once")
    floors = []
    for clause in _specifiers(matches[0]):
        if clause.startswith(">=") and not clause.startswith(">=="):
            floors.append(_release(clause[2:].strip()))
        elif clause.startswith((">", "==", "~=", "===")):
            raise FloorError(f"{clause!r} is not a >= floor")
    if len(floors) != 1:
        raise FloorError(f"{PACKAGE} has {len(floors)} >= floors, not one")
    return f"v{floors[0]}"


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else DEFAULT_PYPROJECT
    try:
        with path.open("rb") as handle:
            dependencies = tomllib.load(handle)["project"]["dependencies"]
        print(floor_tag(dependencies))
    except (OSError, KeyError, tomllib.TOMLDecodeError, FloorError) as error:
        print(f"common_floor_tag: {path}: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
