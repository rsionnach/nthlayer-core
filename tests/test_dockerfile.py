"""Drift gate for the container image's Dockerfile [opensrm-415r].

The image runs the same ``nthlayer-core serve`` a pip install does. These
tests read the Dockerfile and check it against what the package itself
declares, so a renamed console script, subcommand, flag or store variable
fails here instead of in a container that will not start:

- ENTRYPOINT names the console script ``pyproject.toml`` declares and a
  subcommand ``cli.build_parser`` has;
- every CMD flag is a flag of that subcommand, and the CMD port is the
  EXPOSEd one;
- ``NTHLAYER_STORE_PATH`` (the variable ``server._get_store`` reads) points
  into the declared VOLUME;
- the final stage runs as a non-root user.

Building and running the image is ``scripts/docker_smoke.sh`` (needs
docker, so not part of this suite).
"""
from __future__ import annotations

import argparse
import json
import pathlib
import shlex
import tomllib

from nthlayer_core.cli import build_parser

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCKERFILE = REPO_ROOT / "Dockerfile"
PYPROJECT = REPO_ROOT / "pyproject.toml"
SERVER_SRC = REPO_ROOT / "src" / "nthlayer_core" / "server.py"


def _final_stage() -> list[tuple[str, str]]:
    """(INSTRUCTION, arguments) pairs of the last build stage, with
    backslash continuations joined and comments dropped."""
    joined: list[str] = []
    pending = ""
    for raw in DOCKERFILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        joined.append(pending + line)
        pending = ""
    stages: list[list[tuple[str, str]]] = []
    for line in joined:
        instruction, _, args = line.partition(" ")
        instruction = instruction.upper()
        if instruction == "FROM":
            stages.append([])
        elif not stages:
            continue  # a global ARG before the first FROM belongs to no stage
        stages[-1].append((instruction, args.strip()))
    assert stages, "Dockerfile has no FROM"
    return stages[-1]


def _one(instruction: str) -> str:
    found = [args for name, args in _final_stage() if name == instruction]
    assert len(found) == 1, f"final stage has {len(found)} {instruction} instructions"
    return found[0]


def _exec_form(instruction: str) -> list[str]:
    value = json.loads(_one(instruction))
    assert isinstance(value, list) and all(isinstance(v, str) for v in value)
    return value


def _env() -> dict[str, str]:
    env: dict[str, str] = {}
    for name, args in _final_stage():
        if name != "ENV":
            continue
        for pair in shlex.split(args):
            key, sep, value = pair.partition("=")
            assert sep, f"ENV {pair!r} is not KEY=value"
            env[key] = value
    return env


def _subparser(name: str) -> argparse.ArgumentParser:
    actions = [
        a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)
    ]
    assert len(actions) == 1
    assert name in actions[0].choices, f"nthlayer-core has no {name!r} subcommand"
    return actions[0].choices[name]


def test_entrypoint_is_the_declared_console_script_and_a_real_subcommand():
    script, subcommand = _exec_form("ENTRYPOINT")
    scripts = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["scripts"]
    assert script in scripts
    _subparser(subcommand)


def test_cmd_flags_belong_to_the_subcommand_and_the_port_is_exposed():
    _, subcommand = _exec_form("ENTRYPOINT")
    cmd = _exec_form("CMD")  # `--flag value` pairs, nothing else
    flags = cmd[0::2]
    known = {opt for action in _subparser(subcommand)._actions for opt in action.option_strings}
    assert flags, "CMD passes no flags"
    assert set(flags) <= known, f"unknown flags: {sorted(set(flags) - known)}"
    args = dict(zip(cmd[0::2], cmd[1::2], strict=True))
    assert args["--host"] == "0.0.0.0", "a container must listen on every interface"
    assert args["--port"] == _one("EXPOSE")


def test_store_path_is_the_variable_core_reads_and_lies_in_the_volume():
    assert 'os.environ.get("NTHLAYER_STORE_PATH"' in SERVER_SRC.read_text(encoding="utf-8")
    store = pathlib.PurePosixPath(_env()["NTHLAYER_STORE_PATH"])
    volumes = [pathlib.PurePosixPath(v) for v in json.loads(_one("VOLUME"))]
    assert any(volume in store.parents for volume in volumes)


def test_final_stage_runs_as_a_non_root_user():
    user = _one("USER").split(":")[0]
    assert user not in {"root", "0"}
