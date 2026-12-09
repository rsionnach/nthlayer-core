"""Independent-reference corpus for the derived outcome read [opensrm-5lo1].

``reference`` below is written from the owner rulings and A1 §4.6 C2/C3 as
stated in the bead brief, NOT from the store's derivation code: it was
written without reading it. Every scenario in the corpus is stored in a
fresh ``Store`` and every read path that derives outcome state
(get_verdict, query_verdicts, ancestors_of, descendants_of) must agree with
the reference on ``outcome`` and ``derived`` for every verdict it returns.

The rules the reference encodes, for a verdict D:

- Outcome children of D: (a) any verdict with a relation
  {kind: outcome_of, id: D, target_kind: verdict}; (b) a legacy child: type
  ``outcome_resolution``, ``parent_ids`` containing D directly, and NO
  outcome_of relation (other relation kinds do not disqualify it). Found both
  ways, it counts once.
- In effect: the latest child by ``created_at`` (fromisoformat, naive read as
  UTC); a non-string or unparseable created_at ranks below every parseable
  one; ties (equal instants, any offset) go to the child stored later.
- Returned ``outcome``: the in-effect child's dict ``outcome`` if it has one,
  else {status: outcome_status, resolution: resolution}; with no outcome
  children, the stored outcome (absent stays absent).
- ``derived`` = {reversed: some verdict has a {kind: reverses, id: D}
  relation, or D was overridden in place before opensrm-9pz6 (its stored
  ``outcome`` is a mapping with status ``overridden`` and D itself names
  nothing by ``outcome_of`` or ``reverses``: ruling 3 of 2026-12-09, a child
  holding that status records its target's outcome, not its own);
  outcome_in_effect_id: the in-effect child's id or None}.

Fixture shapes come from the brief: decisions are common ``to_dict``
verdicts (pending, or overridden in place) or legacy dicts with no
``outcome`` key; legacy outcome children are shaped exactly like the
pre-5lo1 core /outcome output.
"""

from __future__ import annotations

import itertools
import random
from datetime import datetime, timezone
from typing import Any

from nthlayer_common.verdicts.models import (
    Judgment,
    Outcome,
    Override,
    Producer,
    Relation,
    Subject,
    Verdict,
)
from nthlayer_common.verdicts.serialise import to_dict

from nthlayer_core.store import Store

ABSENT = object()

# -- The reference ----------------------------------------------------------


def _relations(v: dict[str, Any]) -> list[dict[str, Any]]:
    rels = v.get("relations")
    return rels if isinstance(rels, list) else []


def _has_relation(v: dict[str, Any], kind: str, target: str | None = None) -> bool:
    return any(
        isinstance(r, dict)
        and r.get("kind") == kind
        and (target is None or r.get("id") == target)
        and (kind != "outcome_of" or target is None or r.get("target_kind") == "verdict")
        for r in _relations(v)
    )


def _rank(v: dict[str, Any], index: int) -> tuple[int, datetime, int]:
    raw = v.get("created_at")
    if isinstance(raw, str):
        try:
            ts = datetime.fromisoformat(raw)
        except ValueError:
            ts = None
        if ts is not None:
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            return (1, ts, index)
    return (0, datetime.min.replace(tzinfo=timezone.utc), index)


def reference(stored: list[dict[str, Any]]) -> dict[str, tuple[Any, dict[str, Any]]]:
    """{id: (outcome or ABSENT, derived)} for every stored verdict."""
    result: dict[str, tuple[Any, dict[str, Any]]] = {}
    for d in stored:
        did = d["id"]
        children: list[tuple[int, dict[str, Any]]] = []
        for index, c in enumerate(stored):
            canonical = _has_relation(c, "outcome_of", did)
            legacy = (
                c.get("type") == "outcome_resolution"
                and did in (c.get("parent_ids") or [])
                and not _has_relation(c, "outcome_of")
            )
            if canonical or legacy:
                children.append((index, c))
        stored_outcome = d.get("outcome")
        in_place = (
            isinstance(stored_outcome, dict)
            and stored_outcome.get("status") == "overridden"
            and not _has_relation(d, "outcome_of")
            and not _has_relation(d, "reverses")
        )
        reversed_ = in_place or any(_has_relation(v, "reverses", did) for v in stored)
        if children:
            _, effect = max(children, key=lambda ic: _rank(ic[1], ic[0]))
            if isinstance(effect.get("outcome"), dict):
                outcome = effect["outcome"]
            else:
                outcome = {
                    "status": effect["outcome_status"],
                    "resolution": effect.get("resolution"),
                }
            effect_id = effect["id"]
        else:
            outcome = d.get("outcome", ABSENT)
            effect_id = None
        result[did] = (outcome, {"reversed": reversed_, "outcome_in_effect_id": effect_id})
    return result


# -- Fixture builders --------------------------------------------------------

_BASE = datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc)
_STATUSES = ("confirmed", "overridden", "partial", "superseded")

# Timestamp kinds for outcome children. A1 and A1_OFFSET are the same instant
# in different offsets; NAIVE_A1 is that instant again, naive (read as UTC);
# Z_EARLY uses the Z suffix; BAD and NUM do not parse.
TIMESTAMPS: dict[str, Any] = {
    "A1": "2026-01-01T10:00:00+00:00",
    "A1_OFFSET": "2026-01-01T12:00:00+02:00",
    "NAIVE_A1": "2026-01-01T10:00:00",
    "A_LATE": "2026-01-01T11:00:00+00:00",
    "NAIVE_MID": "2026-01-01T10:30:00",
    "Z_EARLY": "2026-01-01T09:00:00Z",
    "BAD": "not-a-date",
    "NUM": 1767261600,
}
assert len(TIMESTAMPS) == 8


def _verdict(
    vid: str,
    *,
    vtype: str,
    parent_ids: list[str] | None = None,
    relations: list[Relation] | None = None,
    outcome: Outcome | None = None,
) -> dict[str, Any]:
    v = Verdict(
        id=vid,
        version=1,
        timestamp=_BASE,
        producer=Producer(system="corpus"),
        subject=Subject(type="custom", ref=vid, summary=vid, service="svc"),
        judgment=Judgment(action="custom", confidence=0.5),
        outcome=outcome or Outcome(),
        verdict_type=vtype,
        parent_ids=list(parent_ids or []),
        service="svc",
        relations=list(relations or []),
    )
    return to_dict(v)


def decision(vid: str, kind: str) -> dict[str, Any]:
    if kind == "pending":
        return _verdict(vid, vtype="triage")
    if kind == "overridden":
        return _verdict(
            vid,
            vtype="triage",
            outcome=Outcome(
                status="overridden",
                override=Override(by="op", action="reject", reasoning="in place"),
            ),
        )
    assert kind == "legacy"
    return {
        "id": vid,
        "type": "triage",
        "service": "svc",
        "created_at": _BASE.isoformat(),
        "parent_ids": [],
        "chain_depth": 0,
        "pipeline_latency_ms": None,
    }


DECISION_KINDS = ("pending", "overridden", "legacy")


def _canonical_child(cid, target, parent_ids, status, outcome_of=None) -> dict[str, Any]:
    return _verdict(
        cid,
        vtype="outcome_resolution",
        parent_ids=parent_ids,
        relations=[Relation(kind="outcome_of", id=outcome_of or target, target_kind="verdict")],
        outcome=Outcome(status=status, resolution=f"res-{cid}", closed_at=_BASE),
    )


def _legacy_child(cid, parent_ids, status, relations=None) -> dict[str, Any]:
    child = {
        "id": cid,
        "type": "outcome_resolution",
        "service": "svc",
        "created_at": _BASE.isoformat(),
        "parent_ids": list(parent_ids),
        "chain_depth": 1,
        "pipeline_latency_ms": None,
        "outcome_status": status,
        "resolution": f"res-{cid}",
        "reasoning": f"why-{cid}",
    }
    if relations is not None:
        child["relations"] = relations
    return child


def child(shape: str, cid: str, target: str, other: str, n: int) -> list[dict[str, Any]]:
    """The verdict(s) one child shape adds; ``target`` is D, ``other`` is X."""
    status = _STATUSES[n % len(_STATUSES)]
    if shape == "canonical":
        return [_canonical_child(cid, target, [target], status)]
    if shape == "canonical_no_parent":
        return [_canonical_child(cid, target, [], status)]
    if shape == "canonical_other_parent":
        return [_canonical_child(cid, target, [other], status)]
    if shape == "resolution_of_other":
        # parent_ids names D, but outcome_of names X: an outcome of X only.
        return [_canonical_child(cid, target, [target], status, outcome_of=other)]
    if shape == "legacy":
        return [_legacy_child(cid, [target], status)]
    if shape == "legacy_annotates":
        return [_legacy_child(cid, [target], status, [
            {"kind": "annotates", "id": other, "target_kind": "verdict"},
        ])]
    if shape == "legacy_two_parents":
        return [_legacy_child(cid, [other, target], status)]
    if shape == "chain":
        return [_verdict(cid, vtype="investigation", parent_ids=[target])]
    if shape == "grandchild":
        mid = f"{cid}-mid"
        return [
            _verdict(mid, vtype="investigation", parent_ids=[target]),
            _legacy_child(cid, [mid], status),
        ]
    if shape == "reverses":
        return [_verdict(
            cid, vtype="operator_note",
            relations=[Relation(kind="reverses", id=target, target_kind="verdict")],
        )]
    if shape == "override":
        # The /override child of opensrm-9pz6 (ruling 1, 2026-12-09): both a
        # reverses and an outcome_of relation, outcome status overridden.
        return [_verdict(
            cid, vtype="outcome_resolution", parent_ids=[target],
            relations=[
                Relation(kind="reverses", id=target, target_kind="verdict"),
                Relation(kind="outcome_of", id=target, target_kind="verdict"),
            ],
            outcome=Outcome(
                status="overridden",
                override=Override(by="op", action="reject", at=_BASE),
                closed_at=_BASE,
            ),
        )]
    raise AssertionError(shape)


SHAPES = (
    "canonical", "canonical_no_parent", "canonical_other_parent",
    "resolution_of_other", "legacy", "legacy_annotates", "legacy_two_parents",
    "chain", "grandchild", "reverses", "override",
)
OUTCOME_SHAPES = ("canonical", "legacy", "legacy_annotates", "legacy_two_parents")
assert len(SHAPES) == 11 and len(OUTCOME_SHAPES) == 4


def build(decisions: list[tuple[str, str]], children: list[tuple[str, str, Any]]) -> list[dict]:
    """decisions: (id, kind); children: (shape, target id, created_at).

    Decision "X" is always present as the 'other' verdict shapes point at.
    """
    stored = [decision(vid, kind) for vid, kind in decisions]
    if not any(vid == "X" for vid, _ in decisions):
        stored.append(decision("X", "pending"))
    for n, (shape, target, ts) in enumerate(children):
        made = child(shape, f"c{n}-{target}", target, "X", n)
        made[-1]["created_at"] = ts
        stored.extend(made)
    return stored


# -- The corpus --------------------------------------------------------------


def _corpus() -> list[tuple[str, list[dict]]]:
    scenarios: list[tuple[str, list[dict]]] = []
    ts_values = list(TIMESTAMPS.items())
    ordered_ts = ["Z_EARLY", "A1", "NAIVE_MID", "A_LATE"]

    # E1: every decision kind x every ordered shape tuple of length 0..2,
    # with distinct aware timestamps rising, then falling, by position.
    for kind in DECISION_KINDS:
        for length in range(3):
            for shapes in itertools.product(SHAPES, repeat=length):
                for direction in (1, -1) if length else (1,):
                    names = ordered_ts[:length][::direction]
                    kids = [(s, "D", TIMESTAMPS[t]) for s, t in zip(shapes, names)]
                    scenarios.append((f"E1 {kind} {shapes} {names}", build([("D", kind)], kids)))

    # E2: every ordered pair of outcome shapes x every ordered pair of
    # timestamp kinds; decision kind rotates.
    i = 0
    for shapes in itertools.product(OUTCOME_SHAPES, repeat=2):
        for (n1, t1), (n2, t2) in itertools.product(ts_values, repeat=2):
            kind = DECISION_KINDS[i % 3]
            i += 1
            kids = [(shapes[0], "D", t1), (shapes[1], "D", t2)]
            scenarios.append((f"E2 {kind} {shapes} {(n1, n2)}", build([("D", kind)], kids)))

    # E3: three outcome children, every timestamp triple from the tie-prone
    # subset, shapes drawn deterministically.
    tie_set = ["A1", "A1_OFFSET", "NAIVE_A1", "BAD", "NUM"]
    for j, names in enumerate(itertools.product(tie_set, repeat=3)):
        shapes = [OUTCOME_SHAPES[(j + k) % 4] for k in range(3)]
        kids = [(s, "D", TIMESTAMPS[t]) for s, t in zip(shapes, names)]
        kind = DECISION_KINDS[j % 3]
        scenarios.append((f"E3 {kind} {shapes} {names}", build([("D", kind)], kids)))

    # R: seeded random multi-decision graphs, 0-3 children per decision,
    # 0-2 reverses per decision.
    rng = random.Random(5101)
    for r in range(400):
        ids = ["D0", "D1", "X"][: rng.randint(1, 3)]
        decs = [(vid, rng.choice(DECISION_KINDS)) for vid in ids]
        kids = []
        for vid in [d for d, _ in decs] + (["X"] if "X" not in ids else []):
            for _ in range(rng.randint(0, 3)):
                kids.append((rng.choice(SHAPES), vid, rng.choice(ts_values)[1]))
            for _ in range(rng.randint(0, 2)):
                kids.append(("reverses", vid, rng.choice(ts_values)[1]))
        rng.shuffle(kids)
        scenarios.append((f"R{r} {decs} {kids}", build(decs, kids)))
    return scenarios


CORPUS = _corpus()
SCENARIO_COUNT = len(CORPUS)
SCENARIO_FLOOR = 2000
assert SCENARIO_COUNT > SCENARIO_FLOOR, SCENARIO_COUNT


def _expected(ref, vid):
    outcome, derived = ref[vid]
    return outcome, derived


def _actual(v):
    return v.get("outcome", ABSENT), v.get("derived", ABSENT)


def _check(store: Store, stored: list[dict], label: str) -> list[str]:
    ref = reference(stored)
    problems: list[str] = []

    def compare(where: str, returned: list[dict]) -> None:
        for v in returned:
            if _actual(v) != _expected(ref, v["id"]):
                problems.append(
                    f"{label} :: {where} {v['id']}: got {_actual(v)!r}, "
                    f"want {_expected(ref, v['id'])!r}"
                )

    for v in stored:
        store.put_verdict(v)
    for v in stored:
        compare("get_verdict", [store.get_verdict(v["id"])])
    page = store.query_verdicts(limit=10_000)
    assert {v["id"] for v in page} == {v["id"] for v in stored}, label
    compare("query_verdicts", page)
    for v in stored:
        compare(f"ancestors_of({v['id']})", store.ancestors_of(v["id"]))
        compare(f"descendants_of({v['id']})", store.descendants_of(v["id"]))
    # Reads derive, never write: stored rows are unchanged.
    for v in stored:
        assert store._get_stored_verdict(v["id"]) == v, label
    return problems


def test_reference_rejects_a_wrong_answer():
    """The reference is not vacuous: it distinguishes the cases it judges."""
    stored = build([("D", "pending")], [
        ("legacy", "D", TIMESTAMPS["A_LATE"]),
        ("canonical", "D", TIMESTAMPS["A1"]),
        ("reverses", "D", TIMESTAMPS["A1"]),
    ])
    outcome, derived = reference(stored)["D"]
    assert derived == {"reversed": True, "outcome_in_effect_id": "c0-D"}
    assert outcome == {"status": "confirmed", "resolution": "res-c0-D"}
    tie = build([("D", "legacy")], [
        ("canonical", "D", TIMESTAMPS["A1_OFFSET"]),
        ("legacy", "D", TIMESTAMPS["A1"]),
    ])
    assert reference(tie)["D"][1]["outcome_in_effect_id"] == "c1-D"
    none = build([("D", "legacy")], [("grandchild", "D", TIMESTAMPS["A1"])])
    assert reference(none)["D"] == (ABSENT, {"reversed": False, "outcome_in_effect_id": None})


def test_corpus_agrees_with_reference(tmp_path):
    problems: list[str] = []
    for n, (label, stored) in enumerate(CORPUS):
        store = Store(tmp_path / f"s{n}.db")
        try:
            problems.extend(_check(store, stored, label))
        finally:
            store.close()
    assert not problems, f"{len(problems)} disagreements; first: {problems[:5]}"
