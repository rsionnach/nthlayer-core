"""The actions the workflows run, and what may change them [opensrm-sut3q].

A tag or a branch can be moved to other code, and some of these jobs publish to
PyPI or are given the release App's key. So an action from outside GitHub is
pinned to a commit, and the commit is only changed by a merge someone made.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"

# The version is what a reader checks, and what Dependabot moves with the commit.
PINNED = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+")
GITHUBS_OWN = re.compile(r"actions/[\w.-]+@v\d+")


def _workflows() -> dict[str, str]:
    files = [p for p in WORKFLOWS.iterdir() if p.suffix in (".yml", ".yaml")]
    return {path.name: path.read_text(encoding="utf-8") for path in files}


def _uses_lines(text: str) -> list[str]:
    """Each `uses:` value as written, its comment included, which YAML drops."""
    return [line.split("uses:", 1)[1].strip() for line in text.splitlines()
            if re.match(r"\s*(- )?uses:", line)]


def test_an_action_from_outside_github_is_pinned_to_a_commit():
    for name, text in _workflows().items():
        for uses in _uses_lines(text):
            assert GITHUBS_OWN.fullmatch(uses) or PINNED.fullmatch(uses), (name, uses)


def test_every_action_a_workflow_runs_is_one_of_those_lines():
    """So a `uses` written another way, or a reusable workflow, is not missed."""
    for name, text in _workflows().items():
        jobs = yaml.safe_load(text)["jobs"].values()
        run = [part["uses"] for job in jobs for part in (job, *job.get("steps", []))
               if "uses" in part]
        assert run == [uses.split(" #")[0] for uses in _uses_lines(text)], name


def test_each_action_is_pinned_to_one_commit_everywhere():
    pins: dict[str, set[str]] = {}
    for text in _workflows().values():
        for uses in _uses_lines(text):
            pins.setdefault(uses.partition("@")[0], set()).add(uses.partition("@")[2])
    assert {"astral-sh/setup-uv", "googleapis/release-please-action",
            "pypa/gh-action-pypi-publish"} <= pins.keys()
    assert {action: refs for action, refs in pins.items() if len(refs) > 1} == {}


def test_no_workflow_merges_a_pull_request():
    """An update that merges unread moves a pin as a tag would move. A new job
    that could merge another way is caught by the list of privileged jobs."""
    for name, text in _workflows().items():
        assert not re.search(r"pr\s+merge|pulls/\S+/merge|auto-?merge|mergePullRequest",
                             text, re.IGNORECASE), name


def _is_privileged(workflow: dict, job: dict) -> bool:
    """It can write to the repo, ask for the identity PyPI trusts, or read a
    secret. With no `permissions` at all, a repo setting decides: count it."""
    permissions = job.get("permissions", workflow.get("permissions", "write-all"))
    granted = permissions.values() if isinstance(permissions, dict) else [permissions]
    return (any(str(level).startswith("write") for level in granted)
            or re.search(r"\bsecrets\b", f"{job} {workflow.get('env')}") is not None)


def test_the_privileged_jobs_are_these_and_keep_no_uv_cache():
    """setup-uv caches by default on GitHub's runners, and other jobs write it."""
    uv_inputs = {}
    for name, text in _workflows().items():
        workflow = yaml.safe_load(text)
        for job_id, job in workflow["jobs"].items():
            if _is_privileged(workflow, job):
                uv_inputs[name, job_id] = [
                    step.get("with") for step in job.get("steps", [])
                    if step.get("uses", "").startswith("astral-sh/setup-uv@")]
    assert uv_inputs == {
        ("release-please.yml", "release-please"): [],
        ("release.yml", "publish"): [{"enable-cache": False}],
        ("lock-refresh.yml", "refresh"): [{"enable-cache": False}],
    }
