"""The component-state contract: core stores a component's state as sent.

opensrm-youu: PUT /component-state kept three keys and dropped the rest with
a 200, so no worker module restored anything after a restart. The contract
pinned here is generic on purpose (Rob, 2026-11-29): whatever JSON object a
component PUTs comes back from GET, plus `component`. The keys each worker
module writes are checked where the modules live, in the front door's seam
test (opensrm-gjf0), not copied here.
"""

from __future__ import annotations

import json

import pytest
import structlog
from httpx import ASGITransport, AsyncClient

from nthlayer_core.server import app, set_store
from nthlayer_core.store import MAX_COMPONENT_STATE_DEPTH, InvalidComponentState, Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    set_store(s)
    yield s
    s.close()
    set_store(None)


@pytest.fixture
async def client(store):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


_NESTED = {
    "cursor": "2026-11-29T08:00:00+00:00",
    "windows": {"w-1": {"events": [{"id": "e1", "n": 1}, {"id": "e2", "n": None}], "open": True}},
    "levels": {"svc-a": "advisor"},
    "counts": [0, 1, -2, 3.5, 12345678901234567890],
    "flags": {"on": True, "off": False, "unset": None},
    "empty": {"list": [], "object": {}, "string": ""},
    "unicode": "naïve — 日本語 ✓",
    "deep": {"a": {"b": {"c": {"d": [[[1]]]}}}},
}

def _nested(depth: int, container: str) -> dict:
    """A body `depth` levels deep: the top-level object, then objects (or
    arrays inside it) down to a scalar."""
    inner: object = 1
    for _ in range(depth - 1):
        inner = {"a": inner} if container == "object" else [inner]
    return {"a": inner}


def _nested_raw(depth: int, container: str) -> bytes:
    """The JSON text of `_nested(depth, container)`, built as text."""
    if container == "object":
        return b'{"a": ' * depth + b"1" + b"}" * depth
    return b'{"a": ' + b"[" * (depth - 1) + b"1" + b"]" * (depth - 1) + b"}"


def test_the_raw_builder_matches_the_nested_one():
    for container in ("object", "array"):
        for depth in (1, 2, 7):
            assert json.loads(_nested_raw(depth, container)) == _nested(depth, container)


def _depth(value: object) -> int:
    """Levels of objects and arrays, counted independently of the store."""
    depth, level = 0, [value]
    while level:
        depth += 1
        nxt = []
        for item in level:
            if isinstance(item, dict):
                nxt.extend(v for v in item.values() if isinstance(v, (dict, list)))
            elif isinstance(item, list):
                nxt.extend(v for v in item if isinstance(v, (dict, list)))
        level = nxt
    return depth


def test_the_depth_limit_is_512():
    """The published value (OpenAPI, docs/architecture.md). Every supported
    Python encodes and decodes well past it: 3.11 fails near 965."""
    assert MAX_COMPONENT_STATE_DEPTH == 512


def test_the_api_description_states_the_limit():
    """The PUT description and its 422 both state the limit core enforces."""
    from nthlayer_core.openapi_spec import OPENAPI

    put = OPENAPI["paths"]["/component-state/{component}"]["put"]
    for text in (put["description"], put["responses"]["422"]["description"]):
        assert f"{MAX_COMPONENT_STATE_DEPTH} " in text, text


_BODIES = [
    pytest.param(_NESTED, id="nested"),
    pytest.param({}, id="empty-object"),
    pytest.param({"only": None}, id="single-null"),
    # Core's old column names carry no meaning any more: they are just keys.
    pytest.param({"last_cursor": "c", "hysteresis_state": [1], "dedup_cache": "x"}, id="old-column-names"),
    pytest.param({"last_cursor": None, "hysteresis_state": None, "dedup_cache": None}, id="old-names-null"),
    # Nor does the name of the column the body is stored in.
    pytest.param({"state": {"state": 1}}, id="key-named-state"),
    pytest.param({"": 1, " ": 2, "a.b": 3, "a/b": 4}, id="odd-keys"),
]


class TestRoundTrip:
    @pytest.mark.parametrize("body", _BODIES)
    async def test_get_returns_the_body_plus_component(self, client, body):
        put = await client.put("/component-state/mod", json=body)
        assert put.status_code == 200
        assert put.json() == {"ok": True, "component": "mod"}
        got = await client.get("/component-state/mod")
        assert got.status_code == 200
        assert got.json() == {**body, "component": "mod"}

    @pytest.mark.parametrize("body", _BODIES)
    def test_the_store_does_the_same(self, store, body):
        store.put_component_state("mod", body)
        assert store.get_component_state("mod") == {**body, "component": "mod"}

    @pytest.mark.parametrize("container", ["object", "array"])
    async def test_a_body_nested_to_the_limit_round_trips(self, client, container):
        """The limit is accepted and read back on every supported Python. It
        was the interpreter's recursion limit before, which differed: 3.11
        refused bodies 3.12 stored, and stored some it could not read."""
        body = _nested(MAX_COMPONENT_STATE_DEPTH, container)
        assert _depth(body) == MAX_COMPONENT_STATE_DEPTH
        assert (await client.put("/component-state/mod", json=body)).status_code == 200
        assert (await client.get("/component-state/mod")).json() == {**body, "component": "mod"}

    async def test_a_second_put_replaces_the_whole_state(self, client):
        await client.put("/component-state/mod", json={"a": 1, "b": {"c": 2}})
        await client.put("/component-state/mod", json={"b": {"d": 3}})
        assert (await client.get("/component-state/mod")).json() == {
            "b": {"d": 3}, "component": "mod"}

    async def test_components_do_not_share_state(self, client):
        await client.put("/component-state/one", json={"k": 1})
        await client.put("/component-state/two", json={"k": 2})
        assert (await client.get("/component-state/one")).json() == {"k": 1, "component": "one"}
        assert (await client.get("/component-state/two")).json() == {"k": 2, "component": "two"}

    async def test_state_survives_a_new_store_on_the_same_file(self, client, store, tmp_path):
        await client.put("/component-state/mod", json=_NESTED)
        store.close()
        reopened = Store(tmp_path / "test.db")
        try:
            assert reopened.get_component_state("mod") == {**_NESTED, "component": "mod"}
        finally:
            reopened.close()

    def test_the_caller_s_dict_is_not_changed(self, store):
        body = {"a": {"b": 1}}
        store.put_component_state("mod", body)
        assert body == {"a": {"b": 1}}

    async def test_never_put_is_404(self, client):
        resp = await client.get("/component-state/mod")
        assert resp.status_code == 404
        assert resp.json() == {"error": "not_found", "detail": {"component": "mod"}}


class TestRefused:
    """A body core cannot hand back faithfully is refused, and what was
    stored before it stays."""

    _BEFORE = {"kept": True}

    async def _refused(self, client, **put_kwargs) -> dict:
        await client.put("/component-state/mod", json=self._BEFORE)
        resp = await client.put("/component-state/mod", **put_kwargs)
        assert resp.status_code == 422
        assert (await client.get("/component-state/mod")).json() == {
            **self._BEFORE, "component": "mod"}
        error = resp.json()
        # Every refusal says why, in the error envelope's detail.
        assert isinstance(error["detail"]["message"], str) and error["detail"]["message"]
        return error

    @pytest.mark.parametrize("raw", [
        b"[]", b'[{"a": 1}]', b'"text"', b"3", b"1.5", b"true", b"null", b"",
    ])
    async def test_a_body_that_is_not_an_object(self, client, raw):
        error = await self._refused(
            client, content=raw, headers={"content-type": "application/json"})
        assert error["error"] == "invalid_json"

    async def test_a_body_that_is_not_json(self, client):
        error = await self._refused(
            client, content=b"{not json", headers={"content-type": "application/json"})
        assert error["error"] == "invalid_json"

    @pytest.mark.parametrize("value", ["mod", "other", None, 1, {"x": 1}])
    async def test_a_body_with_its_own_component_key(self, client, value):
        """GET adds `component`; a stored one would be overwritten on the
        way out, so the PUT is refused whatever the value."""
        error = await self._refused(client, json={"component": value, "cursor": "c"})
        assert error["error"] == "reserved_key"
        assert error["detail"]["key"] == "component"

    async def test_its_own_checks_answer_not_the_one_every_body_gets(self, client):
        """The store refuses NaN itself, after the reserved key, so the
        generic check of a body stands aside on this route."""
        headers = {"content-type": "application/json"}
        error = await self._refused(
            client, content=b'{"component": 1, "a": NaN}', headers=headers)
        assert error["error"] == "reserved_key"
        error = await self._refused(client, content=b'{"a": NaN}', headers=headers)
        assert (error["error"], list(error["detail"])) == ("invalid_json", ["message"])
        assert error["detail"]["message"].startswith("component state is not expressible")

    async def test_component_as_a_nested_key_is_fine(self, client):
        body = {"incidents": [{"component": "respond"}], "meta": {"component": 1}}
        assert (await client.put("/component-state/mod", json=body)).status_code == 200
        assert (await client.get("/component-state/mod")).json() == {**body, "component": "mod"}

    @pytest.mark.parametrize("raw", [
        b'{"x": NaN}', b'{"x": Infinity}', b'{"a": {"b": [1, -Infinity]}}',
    ])
    async def test_a_number_json_cannot_carry(self, client, raw):
        """Python's parser reads NaN and Infinity; a response cannot send them."""
        error = await self._refused(
            client, content=raw, headers={"content-type": "application/json"})
        assert error["error"] == "invalid_json"

    @pytest.mark.parametrize("raw", [
        b'{"cursor": "\\ud800"}', b'{"a": ["ok", "x\\udfffy"]}', b'{"\\ud800": 1}',
    ])
    async def test_text_that_is_not_valid_unicode(self, client, raw):
        """A lone surrogate parses, but no response could send it back: it
        used to be stored with a 200 and then fail every GET with a 500."""
        error = await self._refused(
            client, content=raw, headers={"content-type": "application/json"})
        assert error["error"] == "invalid_json"

    async def test_a_surrogate_pair_is_ordinary_text(self, client):
        raw = b'{"emoji": "\\ud83d\\ude00"}'
        put = await client.put(
            "/component-state/mod", content=raw, headers={"content-type": "application/json"})
        assert put.status_code == 200
        assert (await client.get("/component-state/mod")).json() == {
            "emoji": "\U0001f600", "component": "mod"}

    @pytest.mark.parametrize("container", ["object", "array"])
    @pytest.mark.parametrize("extra", [1, 500, 1000, 8000])
    async def test_a_body_nested_past_the_limit(self, client, container, extra):
        """Refused at one level over, and at the depths where 3.11 used to
        store a state it then failed to read (about 965) or refused one
        3.12 stored (1,000 to 8,000). Sent as bytes: on 3.11 the client's
        own json.dumps cannot encode these depths."""
        raw = _nested_raw(MAX_COMPONENT_STATE_DEPTH + extra, container)
        error = await self._refused(
            client, content=raw, headers={"content-type": "application/json"})
        assert error["error"] == "invalid_json"

    @pytest.mark.parametrize("container", ["object", "array"])
    def test_one_level_over_is_refused_by_the_store(self, store, container):
        """Below every Python's recursion limit, so only the set limit can
        refuse it."""
        store.put_component_state("mod", {"kept": True})
        with pytest.raises(InvalidComponentState) as refused:
            store.put_component_state("mod", _nested(MAX_COMPONENT_STATE_DEPTH + 1, container))
        assert refused.value.code == "not_json"
        assert str(MAX_COMPONENT_STATE_DEPTH) in str(refused.value)
        assert store.get_component_state("mod") == {"kept": True, "component": "mod"}

    @pytest.mark.parametrize("position", ["before", "after", "both"])
    @pytest.mark.parametrize("bad", ["too-deep-object", "too-deep-array", "non-string-key"])
    def test_the_walk_reaches_a_bad_branch_beside_plain_values(self, store, position, bad):
        """The walk must not stop at the first plain value it meets: the
        offending branch sits among scalars, before and after it in the
        object, and inside a list of scalars."""
        branch = {
            "too-deep-object": _nested(MAX_COMPONENT_STATE_DEPTH, "object"),
            "too-deep-array": _nested(MAX_COMPONENT_STATE_DEPTH, "array"),
            "non-string-key": {"inner": {1: "y"}},
        }[bad]
        state: dict = {}
        if position in ("before", "both"):
            state.update({"x": 1, "s": "text", "n": None})
        state["bad"] = ["plain", 2, branch, 3.5]
        if position in ("after", "both"):
            state.update({"y": True, "z": [1, 2]})
        store.put_component_state("mod", {"kept": True})
        with pytest.raises(InvalidComponentState) as refused:
            store.put_component_state("mod", state)
        assert refused.value.code == "not_json"
        assert store.get_component_state("mod") == {"kept": True, "component": "mod"}

    @pytest.mark.parametrize("where", [
        "list-after-a-sibling-object", "list-after-a-sibling-list",
        "list-between-containers", "object-after-a-sibling-object",
        "object-after-a-sibling-list", "object-between-containers",
        "third-of-three-nested-siblings",
    ])
    @pytest.mark.parametrize("bad", ["too-deep-object", "too-deep-array", "non-string-key"])
    def test_the_walk_reaches_a_bad_branch_beside_other_containers(self, store, where, bad):
        """Every child container is walked, not only the first at each
        level: the offending branch comes after (or between) sibling objects
        and arrays that are themselves fine."""
        branch = {
            "too-deep-object": _nested(MAX_COMPONENT_STATE_DEPTH, "object"),
            "too-deep-array": _nested(MAX_COMPONENT_STATE_DEPTH, "array"),
            "non-string-key": {"inner": {1: "y"}},
        }[bad]
        fine_object, fine_list = {"ok": 1, "deeper": {"still": [1]}}, [1, {"ok": True}, [2]]
        state = {
            "list-after-a-sibling-object": {"k": [fine_object, branch]},
            "list-after-a-sibling-list": {"k": [fine_list, branch]},
            "list-between-containers": {"k": [fine_object, branch, fine_list]},
            "object-after-a-sibling-object": {"a": fine_object, "b": branch},
            "object-after-a-sibling-list": {"a": fine_list, "b": branch},
            "object-between-containers": {"a": fine_object, "b": branch, "c": fine_list},
            "third-of-three-nested-siblings": {
                "a": {"x": fine_object, "y": fine_list, "z": {"p": fine_list, "q": branch}}},
        }[where]
        store.put_component_state("mod", {"kept": True})
        with pytest.raises(InvalidComponentState) as refused:
            store.put_component_state("mod", state)
        assert refused.value.code == "not_json"
        assert store.get_component_state("mod") == {"kept": True, "component": "mod"}

    @pytest.mark.parametrize("state", [
        pytest.param({"a": 1, 2: "x"}, id="after-a-string-key"),
        pytest.param({2: "x", "a": 1}, id="before-a-string-key"),
        pytest.param({"a": 1, "b": 2, "c": 3, None: 4}, id="last-of-four"),
        pytest.param({"a": {"b": 1, None: 2}}, id="nested-after-a-string-key"),
        pytest.param({"a": [{"b": 1, "c": 2, 3.5: "x"}]}, id="in-a-list-after-string-keys"),
    ])
    def test_every_key_of_an_object_is_checked(self, store, state):
        """One non-string key among string keys is enough. json.dumps would
        write it as a string, so the state would come back different."""
        store.put_component_state("mod", {"kept": True})
        with pytest.raises(InvalidComponentState) as refused:
            store.put_component_state("mod", state)
        assert refused.value.code == "not_json"
        assert store.get_component_state("mod") == {"kept": True, "component": "mod"}

    @pytest.mark.parametrize("container", ["list", "object"])
    @pytest.mark.parametrize("bad", ["too-deep-object", "too-deep-array", "non-string-key"])
    def test_a_bad_branch_after_many_siblings(self, store, container, bad):
        """The walk does not stop after the first few children: the bad
        branch is the last of 25, among fine objects, arrays and scalars."""
        branch = {
            "too-deep-object": _nested(MAX_COMPONENT_STATE_DEPTH, "object"),
            "too-deep-array": _nested(MAX_COMPONENT_STATE_DEPTH, "array"),
            "non-string-key": {"inner": {1: "y"}},
        }[bad]
        fine = [child for i in range(8) for child in ([i], {"i": i}, i)]
        children = [*fine, branch]
        assert len(children) == 25
        state = ({"k": children} if container == "list"
                 else {f"k{i:02d}": child for i, child in enumerate(children)})
        store.put_component_state("mod", {"kept": True})
        with pytest.raises(InvalidComponentState) as refused:
            store.put_component_state("mod", state)
        assert refused.value.code == "not_json"
        assert store.get_component_state("mod") == {"kept": True, "component": "mod"}

    @pytest.mark.parametrize("order", ["shallow-first", "deep-first"])
    def test_a_shared_object_is_counted_at_its_deepest_place(self, store, order):
        """A Python caller can put one object in two places. Depth is where
        it sits, not where it was first met: 401 levels from the top is fine,
        the same object under 200 more levels is not. Both key orders, so
        the walk meets the shallow place first in one of them."""
        shared = _nested(400, "object")
        wrapper: dict = shared
        for _ in range(200):
            wrapper = {"a": wrapper}
        state = ({"shallow": shared, "deep": wrapper} if order == "shallow-first"
                 else {"deep": wrapper, "shallow": shared})
        assert _depth(state) == 1 + 200 + 400
        store.put_component_state("mod", {"kept": True})
        with pytest.raises(InvalidComponentState) as refused:
            store.put_component_state("mod", state)
        assert refused.value.code == "not_json"
        assert store.get_component_state("mod") == {"kept": True, "component": "mod"}

    @pytest.mark.parametrize("bad", ["too-deep-object", "too-deep-array"])
    async def test_a_too_deep_branch_beside_plain_values_over_http(self, client, bad):
        container = "object" if bad == "too-deep-object" else "array"
        inner = _nested_raw(MAX_COMPONENT_STATE_DEPTH, container)
        raw = b'{"x": 1, "s": "t", "deep": [1, ' + inner + b', "z"], "y": 2}'
        error = await self._refused(
            client, content=raw, headers={"content-type": "application/json"})
        assert error["error"] == "invalid_json"

    @pytest.mark.parametrize("shape", ["dict", "list", "two-references", "through-a-tuple"])
    def test_the_store_refuses_a_state_that_contains_itself(self, store, shape):
        """Only a Python caller can build one. It must be refused, not walked
        forever."""
        state: dict = {"a": 1}
        if shape == "dict":
            state["self"] = state
        elif shape == "list":
            state["items"] = [1, state]
        elif shape == "two-references":
            state["x"] = state
            state["y"] = state
        else:
            state["t"] = (state,)
        store.put_component_state("mod", {"kept": True})
        with pytest.raises(InvalidComponentState) as refused:
            store.put_component_state("mod", state)
        assert refused.value.code == "not_json"
        assert store.get_component_state("mod") == {"kept": True, "component": "mod"}

    async def test_a_body_nested_beyond_what_can_be_parsed(self, client):
        raw = b'{"a": ' + b"[" * 200_000 + b"]" * 200_000 + b"}"
        error = await self._refused(
            client, content=raw, headers={"content-type": "application/json"})
        assert error["error"] == "invalid_json"

    def test_the_store_refuses_a_state_nested_too_deeply(self, store):
        state: dict = {}
        inner = state
        for _ in range(100_000):
            inner["a"] = {}
            inner = inner["a"]
        store.put_component_state("mod", {"kept": True})
        with pytest.raises(InvalidComponentState) as refused:
            store.put_component_state("mod", state)
        assert refused.value.code == "not_json"
        assert str(refused.value) == "component state is nested deeper than 512 levels"
        assert store.get_component_state("mod") == {"kept": True, "component": "mod"}

    @pytest.mark.parametrize("state,code", [
        ([], "not_an_object"), ("text", "not_an_object"), (None, "not_an_object"),
        ({"component": "mod"}, "reserved_key"),
        ({"x": float("nan")}, "not_json"), ({"x": float("inf")}, "not_json"),
        ({"x": object()}, "not_json"), ({1: "int key"}, "not_json"),
        # A non-string key at any depth, inside objects and inside lists.
        ({"a": {1: "x"}}, "not_json"), ({"a": {"b": {"c": {2: "x"}}}}, "not_json"),
        ({"a": [{1: "x"}]}, "not_json"), ({"a": [[{"b": [{None: 1}]}]]}, "not_json"),
        ({"a": ({1: "x"},)}, "not_json"),
        ({"x": "\ud800"}, "not_json"), ({"\udfff": 1}, "not_json"),
    ])
    def test_the_store_refuses_them_too(self, store, state, code):
        store.put_component_state("mod", {"kept": True})
        with pytest.raises(InvalidComponentState) as refused:
            store.put_component_state("mod", state)
        assert refused.value.code == code
        assert store.get_component_state("mod") == {"kept": True, "component": "mod"}


def _reference_breaks(value: object) -> bool:
    """True when a state breaks the contract: a non-string key anywhere, or
    objects and arrays nested more than MAX_COMPONENT_STATE_DEPTH levels.
    Written for these tests, independent of the store's walk: it goes level
    by level, visiting each level's containers in order, where the store
    walks depth-first from a stack. It only has to handle acyclic input."""
    level, depth = [value], 0
    while level:
        containers = [item for item in level if isinstance(item, (dict, list))]
        if not containers:
            return False
        depth += 1
        if depth > MAX_COMPONENT_STATE_DEPTH:
            return True
        level = []
        for item in containers:
            if isinstance(item, dict):
                if any(not isinstance(key, str) for key in item):
                    return True
                level.extend(item.values())
            else:
                level.extend(item)
    return False


# Too deep as an object or an array, and an object of five keys whose one
# non-string key sits at each position in turn.
_BAD_KINDS = ("too-deep-object", "too-deep-array", *(f"bad-key-at-{i}" for i in range(5)))
assert len(_BAD_KINDS) == 7


def _bad(kind: str) -> object:
    """A branch that breaks the contract wherever it is placed below the
    top-level object: the too-deep ones are themselves 512 levels deep."""
    if kind == "too-deep-object":
        return _nested(MAX_COMPONENT_STATE_DEPTH, "object")
    if kind == "too-deep-array":
        inner: object = 1
        for _ in range(MAX_COMPONENT_STATE_DEPTH):
            inner = [inner]
        return inner
    position = int(kind.removeprefix("bad-key-at-"))
    keys: list[object] = ["a", "b", "c", "d"]
    keys.insert(position, None)
    return {key: i for i, key in enumerate(keys)}


def _fine(i: int) -> object:
    return ([i], {"i": i, "j": [i]}, i, "s", None)[i % 5]


def _corpus() -> list[tuple[str, object, bool]]:
    """(label, state, breaks the contract) for every placement of each of
    _BAD_KINDS: at each index of a 25-child list and object at the top, and
    in each slot of a tree of five children per container, three container
    levels deep (objects and arrays alternating). Then one non-string key at
    every position of a 25-key object and at every depth the limit allows.
    Plus five states with no bad branch, which must be accepted.

    Why it exists: the store walks a state with its own stack
    (`_structure_problem`), and the provenance kill check kept finding walks
    that skipped some children (the first few, the last, every second, past
    the fourth, beside a sibling container) yet passed every hand-written
    case. Here every placement is tried and checked against an independent
    breadth-first reference, `_reference_breaks`.

    To add a case: append it here with its `breaks` flag, then update the
    counts in test_the_corpus_reaches_every_placement. They are written out
    on purpose, so a change that quietly drops cases fails there."""
    cases: list[tuple[str, object, bool]] = []
    width = 25
    for kind in _BAD_KINDS:
        for index in range(width):
            children = [_fine(i) for i in range(width)]
            children[index] = _bad(kind)
            cases.append((f"top-list[{index}]-{kind}", {"k": children}, True))
            obj = {f"k{i:02d}": _fine(i) for i in range(width)}
            obj[f"k{index:02d}"] = _bad(kind)
            cases.append((f"top-object[{index}]-{kind}", obj, True))

    def tree(path: tuple[int, ...], level: int, target: tuple[int, ...], kind: str) -> object:
        if path == target:
            return _bad(kind)
        if level == 4:
            return _fine(sum(path))
        kids = [tree(path + (i,), level + 1, target, kind) for i in range(5)]
        return {f"c{i}": kid for i, kid in enumerate(kids)} if level % 2 else kids

    targets = [(a,) for a in range(5)] + [(a, b) for a in range(5) for b in range(5)] + \
        [(a, b, c) for a in range(5) for b in range(5) for c in range(5)]
    for kind in _BAD_KINDS:
        for target in targets:
            cases.append((f"tree{list(target)}-{kind}", {"root": tree((), 1, target, kind)}, True))
    # The key check, closed the same way: one non-string key at every
    # position of a 25-key object at the top, and an object holding one at
    # every depth the limit allows, reached through objects or through arrays.
    for index in range(width):
        keys: list[object] = [f"k{i:02d}" for i in range(width - 1)]
        keys.insert(index, None)
        cases.append((f"top-key[{index}]", {key: i for i, key in enumerate(keys)}, True))
    for depth in range(1, MAX_COMPONENT_STATE_DEPTH + 1):
        for container in ("object", "array"):
            if container == "array" and depth == 1:
                continue    # the top level is always an object
            # The object holding the bad key sits at exactly `depth`, so
            # only the key, never the depth limit, makes the state bad.
            inner: object = {"a": 1, None: 2, "b": 3}
            if container == "object":
                for _ in range(depth - 1):
                    inner = {"a": inner}
                state = inner
            else:
                for _ in range(depth - 2):
                    inner = [inner]
                state = {"k": inner}
            cases.append((f"key-at-depth[{depth}]-via-{container}", state, True))
    # (9,) names no slot, so this tree holds no bad branch.
    cases.append(("tree-all-fine", {"root": tree((), 1, (9,), _BAD_KINDS[0])}, False))
    cases.append(("top-list-all-fine", {"k": [_fine(i) for i in range(width)]}, False))
    cases.append(("top-object-all-fine", {f"k{i:02d}": _fine(i) for i in range(width)}, False))
    cases.append(("at-the-limit", _nested(MAX_COMPONENT_STATE_DEPTH, "object"), False))
    cases.append(("at-the-limit-in-a-list", {"k": [1, _nested(MAX_COMPONENT_STATE_DEPTH - 2, "array")]}, False))
    return cases


def test_the_corpus_reaches_every_placement():
    """Guards the corpus itself: it has the cases the loop below claims, and
    the reference checker marks each as its label says."""
    cases = _corpus()
    placements = 7 * 25 * 2 + 7 * (5 + 25 + 125)
    key_cases = 25 + MAX_COMPONENT_STATE_DEPTH + (MAX_COMPONENT_STATE_DEPTH - 1)
    assert len(cases) == placements + key_cases + 5
    for label, state, breaks in cases:
        assert _reference_breaks(state) is breaks, label
    # A bad key at the limit is bad for its key alone: the same state with
    # that key made a string keeps the contract.
    for label, state, _ in cases:
        if label.startswith("key-at-depth[") and f"[{MAX_COMPONENT_STATE_DEPTH}]" in label:
            fixed = json.loads(json.dumps(state))
            assert _reference_breaks(fixed) is False, label
    # The fine cases are the last five; every other case holds a bad branch.
    assert sum(breaks for _, _, breaks in cases) == placements + key_cases


def test_the_store_agrees_with_the_reference_for_every_placement(tmp_path):
    """Wherever in a state the bad branch sits (any index of a large list or
    object, any container of a nested tree, first, middle or last), the store
    refuses it exactly when the independent reference checker does, and
    accepts and returns every state that keeps the contract."""
    store = Store(tmp_path / "corpus.db")
    disagreements = []
    try:
        for label, state, breaks in _corpus():
            try:
                store.put_component_state("mod", state)
            except InvalidComponentState as refused:
                if not breaks or refused.code != "not_json":
                    disagreements.append((label, "refused", refused.code))
                continue
            if breaks:
                disagreements.append((label, "stored", None))
            elif store.get_component_state("mod") != {**state, "component": "mod"}:
                disagreements.append((label, "stored-differently", None))
    finally:
        store.close()
    assert disagreements == []


class TestStoredSizeIsLogged:
    """No size cap yet: the size is logged so one can be chosen from data."""

    async def test_one_line_per_put_with_the_stored_size(self, client, store):
        body = {"unicode": "日本語", "list": [1, 2, 3]}
        with structlog.testing.capture_logs() as logs:
            await client.put("/component-state/mod", json=body)
        stored = store._get_conn().execute(
            "SELECT state FROM component_state WHERE component = 'mod'").fetchone()["state"]
        assert json.loads(stored) == body
        assert logs == [{
            "event": "component_state_stored", "log_level": "info",
            "component": "mod", "bytes": len(stored.encode("utf-8")),
        }]

    async def test_a_refused_put_logs_no_size(self, client):
        with structlog.testing.capture_logs() as logs:
            await client.put("/component-state/mod", json={"component": "mod"})
        assert [entry["event"] for entry in logs] == []

    def test_the_store_returns_the_size(self, store):
        assert store.put_component_state("mod", {}) == len(b"{}")
        bigger = store.put_component_state("mod", {"k": "v" * 1000})
        assert bigger > 1000
