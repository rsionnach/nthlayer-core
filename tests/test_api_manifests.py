"""Tests for manifest catalogue API endpoints."""

import copy
import time

import pytest
import structlog
import yaml
from httpx import ASGITransport, AsyncClient
from jsonschema import Draft202012Validator
from nthlayer_common.manifest import ManifestLoadError, load_manifest
from nthlayer_common.manifest.models import Dependency, DependencySLO, SourceFormat

from nthlayer_core.catalogue import (
    ManifestCatalogue,
    _dependency_to_dict,
    _dependency_type,
)
from nthlayer_core.openapi_spec import OPENAPI
from nthlayer_core.server import app, set_catalogue, set_store
from nthlayer_core.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    set_store(s)
    yield s
    s.close()
    set_store(None)


@pytest.fixture
def specs_dir(tmp_path):
    d = tmp_path / "specs"
    d.mkdir()
    return d


def _write_v1_spec(specs_dir, name, team="payments", tier="critical", svc_type="api", slos=None):
    """Write a minimal srm/v1 spec file."""
    spec = {
        "apiVersion": "srm/v1",
        "kind": "ServiceReliabilityManifest",
        "metadata": {"name": name, "team": team, "tier": tier},
        "spec": {
            "type": svc_type,
            "slos": slos or {"availability": {"target": 99.9, "window": "30d"}},
        },
    }
    path = specs_dir / f"{name}.yaml"
    path.write_text(yaml.dump(spec))
    return path


@pytest.fixture
def catalogue(specs_dir):
    _write_v1_spec(specs_dir, "fraud-detect", team="payments-ml", svc_type="ai-gate",
                   slos={"reversal_rate": {"target": 0.015, "window": "2m"},
                         "availability": {"target": 99.9}})
    _write_v1_spec(specs_dir, "payment-api", svc_type="api")
    _write_v1_spec(specs_dir, "checkout-svc", team="orders", svc_type="api")

    cat = ManifestCatalogue(specs_dir)
    cat.load()
    set_catalogue(cat)
    yield cat
    set_catalogue(None)


@pytest.fixture
async def client(store, catalogue):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


class TestGetManifests:
    async def test_list_all(self, client):
        resp = await client.get("/manifests")
        assert resp.status_code == 200
        manifests = resp.json()
        assert len(manifests) == 3
        names = {m["name"] for m in manifests}
        assert names == {"fraud-detect", "payment-api", "checkout-svc"}

    async def test_manifest_has_expected_fields(self, client):
        resp = await client.get("/manifests")
        m = next(x for x in resp.json() if x["name"] == "fraud-detect")
        assert m["team"] == "payments-ml"
        assert m["tier"] == "critical"
        assert m["type"] == "ai-gate"
        assert m["source_format"] == "srm_v1"
        assert len(m["slos"]) == 2

    async def test_slo_includes_judgment_type(self, client):
        resp = await client.get("/manifests")
        m = next(x for x in resp.json() if x["name"] == "fraud-detect")
        judgment_slos = [s for s in m["slos"] if s.get("judgment_type")]
        assert len(judgment_slos) == 1
        assert judgment_slos[0]["judgment_type"] == "reversal_rate"


# Threshold fixtures are inlined from the spec's own examples (core CI does not
# check out opensrm), copied entry for entry from opensrm main @ 859424a (the
# opensrm-7zpz merge); no entry is edited from its source. Each list names its
# source file under opensrm/spec/v2/examples/. Against core 2.x's copy, the
# _V2_THRESHOLDS segments entry changed with its source: it gained
# `metric: high_confidence_failure` and `measurement.confidence_threshold`,
# as OPENSRM-CORE-v2 §5.5.1 now requires; the other two lists are new.
# To refresh: diff each entry against the named opensrm file at the opensrm
# commit core targets; edit the inline copy, never load from the sibling.

# judgment-thresholds/all-five-types.yaml (decision 3c, opensrm-l33e).
_V2_THRESHOLDS = [
    {"type": "segments", "metric": "high_confidence_failure",
     "measurement": {"confidence_threshold": 0.9},
     "segment_dimension": "customer_tier",
     "segment_values": ["enterprise", "smb", "consumer"],
     "bounds": {"maximum_variance_from_overall": 0.05}},
    {"type": "stability",
     "probe": {"frozen_input_set": "s3://probes/credit-decision-2026q1.jsonl",
               "frequency": "daily"},
     "bounds": {"maximum_drift": 0.02}},
    {"type": "calibration", "measurement": {"bins": 10, "window": "30d"},
     "bounds": {"maximum_brier_score": 0.05}},
    {"type": "audit_backlog", "bounds": {"maximum_age": "24h"}},
    {"type": "feedback_latency",
     "bounds": {"maximum_p50": "1h", "maximum_p90": "24h"}},
]

# judgment-thresholds/segments-two-dimensions.yaml: reversal_rate and outcomes.
_V2_SEGMENTS_TWO_DIMENSIONS = [
    {"type": "segments", "metric": "reversal_rate",
     "measurement": {"source": "lineage"},
     "segment_dimension": "customer_tier",
     "segment_values": ["enterprise", "smb", "consumer"],
     "bounds": {"maximum_variance_from_overall": 0.05}},
    {"type": "segments", "metric": "outcomes",
     "outcome_signal": {"source": "retro-consumer", "window": "1h"},
     "measurement": {"window": "7d"},
     "segment_dimension": "region",
     "segment_values": ["eu", "us", "apac"],
     "bounds": {"maximum_variance_from_overall": 0.08}},
]

# services/ai-gate.yaml judgment_threshold: reversal_rate and escalation.
_V2_AI_GATE_THRESHOLDS = [
    {"type": "segments", "metric": "reversal_rate",
     "measurement": {"source": "lineage"},
     "segment_dimension": "customer_tier",
     "segment_values": ["enterprise", "smb", "consumer"],
     "bounds": {"maximum_variance_from_overall": 0.05}},
    {"type": "segments", "metric": "escalation",
     "segment_dimension": "customer_tier",
     "segment_values": ["enterprise", "smb", "consumer"],
     "bounds": {"maximum_variance_from_overall": 0.10}},
]


def _write_v2_spec(specs_dir, name, thresholds=None):
    spec = {
        "apiVersion": "opensrm.nthlayer.io/v2",
        "kind": "ServiceManifest",
        "metadata": {"name": name, "labels": {"tier": "critical"}},
        "spec": {
            "owner": {"group": "group:default/risk"},
            "service": {"name": name, "type": "ai-gate"},
        },
    }
    if thresholds is not None:
        spec["spec"]["judgment_threshold"] = thresholds
    (specs_dir / f"{name}.yaml").write_text(yaml.dump(spec))


def _with_default_window(entry):
    """*entry* as served: a segments `measurement.window` defaults to 30d.

    The default is the spec's (OPENSRM-CORE-v2 §5.5.1: "window: any metric;
    population window, default 30d"), so the served entry states it.
    """
    if entry["type"] != "segments":
        return entry
    served = dict(entry)
    served["measurement"] = {"window": "30d", **entry.get("measurement", {})}
    return served


class TestJudgmentThresholds:
    async def test_all_five_types_serialised_as_v2_entries(self, client, catalogue, specs_dir):
        _write_v2_spec(specs_dir, "credit-decision-agent", _V2_THRESHOLDS)
        catalogue.load()
        resp = await client.get("/manifests/credit-decision-agent")
        assert resp.status_code == 200
        served = resp.json()["judgment_thresholds"]
        # Each item is the declared spec.judgment_threshold entry, in order:
        # segment_dimension/segment_values/probe at entry level, no empty
        # `measurement` on types that define none.
        assert served == [_with_default_window(e) for e in _V2_THRESHOLDS]
        assert served[0]["measurement"] == {"confidence_threshold": 0.9, "window": "30d"}
        assert "measurement" not in served[3]
        assert "measurement" not in served[4]

    @pytest.mark.parametrize(
        ("name", "declared"),
        [
            pytest.param("pricing-agent", _V2_SEGMENTS_TWO_DIMENSIONS,
                         id="reversal_rate+outcomes"),
            pytest.param("refund-approver", _V2_AI_GATE_THRESHOLDS,
                         id="reversal_rate+escalation"),
        ],
    )
    async def test_segments_metric_and_parameter_served(
        self, client, catalogue, specs_dir, name, declared
    ):
        _write_v2_spec(specs_dir, name, declared)
        catalogue.load()
        served = (await client.get(f"/manifests/{name}")).json()["judgment_thresholds"]
        assert served == [_with_default_window(e) for e in declared]

    async def test_outcomes_signal_window_is_not_the_population_window(
        self, client, catalogue, specs_dir
    ):
        _write_v2_spec(specs_dir, "pricing-agent", _V2_SEGMENTS_TWO_DIMENSIONS)
        catalogue.load()
        served = (await client.get("/manifests/pricing-agent")).json()["judgment_thresholds"]
        outcomes = next(t for t in served if t["metric"] == "outcomes")
        assert outcomes["outcome_signal"] == {"source": "retro-consumer", "window": "1h"}
        assert outcomes["measurement"] == {"window": "7d"}

    async def test_escalation_carries_no_parameter(self, client, catalogue, specs_dir):
        _write_v2_spec(specs_dir, "refund-approver", _V2_AI_GATE_THRESHOLDS)
        catalogue.load()
        served = (await client.get("/manifests/refund-approver")).json()["judgment_thresholds"]
        escalation = next(t for t in served if t["metric"] == "escalation")
        assert escalation["measurement"] == {"window": "30d"}
        assert "outcome_signal" not in escalation

    async def test_served_thresholds_reload_as_the_same_manifest(
        self, client, catalogue, specs_dir, tmp_path
    ):
        """A served item is a valid spec.judgment_threshold entry, not a look-alike.

        Writing the served list back as a manifest's judgment_threshold must
        load, and serve the identical list again.
        """
        declared = _V2_THRESHOLDS + _V2_SEGMENTS_TWO_DIMENSIONS + _V2_AI_GATE_THRESHOLDS
        _write_v2_spec(specs_dir, "everything", declared)
        catalogue.load()
        first = (await client.get("/manifests/everything")).json()["judgment_thresholds"]
        assert len(first) == len(declared)
        _write_v2_spec(specs_dir, "everything-again", first)
        catalogue.load()
        resp = await client.get("/manifests/everything-again")
        assert resp.status_code == 200
        assert resp.json()["judgment_thresholds"] == first

    async def test_thresholds_do_not_appear_under_slos(self, client, catalogue, specs_dir):
        _write_v2_spec(specs_dir, "credit-decision-agent", _V2_THRESHOLDS)
        catalogue.load()
        body = (await client.get("/manifests/credit-decision-agent")).json()
        slo_types = {s.get("judgment_type") for s in body["slos"]}
        assert not slo_types & {"segments", "stability", "calibration"}

    async def test_manifest_without_thresholds_has_empty_list(self, client):
        resp = await client.get("/manifests")
        assert resp.json()
        for m in resp.json():
            assert m["judgment_thresholds"] == []

    async def test_srm_v1_calibration_surfaces_as_threshold(self, client, catalogue, specs_dir):
        _write_v1_spec(specs_dir, "cal-svc", svc_type="ai-gate",
                       slos={"calibration": {"target": 0.05, "window": "30d"}})
        catalogue.load()
        body = (await client.get("/manifests/cal-svc")).json()
        # Expected bound and bins: 10 come from nthlayer-common's srm/v1 lift
        # (nthlayer_common.manifest.thresholds.srm_v1_threshold; docs/upgrading-4.0.md).
        assert body["judgment_thresholds"] == [{
            "type": "calibration",
            "bounds": {"maximum_expected_calibration_error": 0.05},
            "measurement": {"bins": 10, "window": "30d"},
        }]
        assert all(s.get("judgment_type") != "calibration" for s in body["slos"])


    async def test_srm_v1_feedback_latency_target_lifts_to_p50_seconds(
        self, client, catalogue, specs_dir
    ):
        _write_v1_spec(specs_dir, "fl-svc", svc_type="ai-gate",
                       slos={"feedback_latency": {"target": 3600}})
        catalogue.load()
        body = (await client.get("/manifests/fl-svc")).json()
        # Expected bound is nthlayer-common's srm/v1 lift
        # (nthlayer_common.manifest.thresholds.srm_v1_threshold): a whole-second
        # target becomes maximum_p50 "<n>s". feedback_latency defines no
        # measurement (OPENSRM-CORE-v2 §5.5), so the entry has none.
        assert body["judgment_thresholds"] == [{
            "type": "feedback_latency",
            "bounds": {"maximum_p50": "3600s"},
        }]


def _manifest_validator():
    """Validator for the published Manifest schema, resolving its $refs.

    The schema refers to sibling components (#/components/schemas/...), so it
    is checked with the whole OpenAPI document as the root it resolves against.
    """
    root = {"$ref": "#/components/schemas/Manifest", "components": OPENAPI["components"]}
    Draft202012Validator.check_schema(root)
    return Draft202012Validator(root)


class TestManifestSchemaConformance:
    async def test_every_served_manifest_validates_against_openapi_manifest(
        self, client, catalogue, specs_dir
    ):
        """The served body must satisfy the schema the spec publishes for it.

        test_openapi.py only proves the dict equals the checked-in JSON, so a
        wrong schema regenerated consistently passes there. This is the check
        against real output, with every threshold type, every segments metric
        and both srm/v1 lifts in play.
        """
        _write_v2_spec(specs_dir, "credit-decision-agent", _V2_THRESHOLDS)
        _write_v2_spec(specs_dir, "pricing-agent", _V2_SEGMENTS_TWO_DIMENSIONS)
        _write_v2_spec(specs_dir, "refund-approver", _V2_AI_GATE_THRESHOLDS)
        _write_v1_spec(specs_dir, "cal-svc", svc_type="ai-gate",
                       slos={"calibration": {"target": 0.05, "window": "30d"}})
        _write_v1_spec(specs_dir, "fl-svc", svc_type="ai-gate",
                       slos={"feedback_latency": {"target": 3600}})
        catalogue.load()
        manifests = (await client.get("/manifests")).json()
        # 3 from the `catalogue` fixture + the 5 written above.
        assert len(manifests) == 8
        served = [t for m in manifests for t in m["judgment_thresholds"]]
        assert {t["type"] for t in served} == {
            "segments", "stability", "calibration", "audit_backlog", "feedback_latency"
        }
        assert {t["metric"] for t in served if t["type"] == "segments"} == {
            "reversal_rate", "high_confidence_failure", "outcomes", "escalation"
        }
        validator = _manifest_validator()
        for m in manifests:
            errors = [e.message for e in validator.iter_errors(m)]
            assert not errors, (m["name"], errors)

    # Item shapes core 3.0 (common 5.0) no longer serves. Each must be refused by
    # the published schema, or a client validating against it would accept a
    # stale or misspelled threshold.
    @pytest.mark.parametrize(
        "item",
        [
            pytest.param(
                {"type": "segments", "bounds": {"maximum_variance_from_overall": 0.05},
                 "measurement": {"segment_dimension": "customer_tier",
                                 "segment_values": ["enterprise"]}},
                id="2.x-segments-shape",
            ),
            pytest.param(
                {"type": "stability", "bounds": {"maximum_drift": 0.02},
                 "measurement": {"probe": {"frozen_input_set": "s3://p.jsonl",
                                           "frequency": "daily"}}},
                id="2.x-stability-shape",
            ),
            pytest.param(
                {"type": "audit_backlog", "bounds": {"maximum_age": "24h"},
                 "measurement": {}},
                id="2.x-empty-measurement",
            ),
            pytest.param(
                {"type": "segments", "metric": "audit_sampling",
                 "measurement": {"window": "30d"},
                 "segment_dimension": "customer_tier", "segment_values": ["smb"],
                 "bounds": {"maximum_variance_from_overall": 0.05}},
                id="segments-audit_sampling-metric",
            ),
            pytest.param(
                {"type": "segments", "metric": "reversal_rate",
                 "measurement": {"window": "30d"},
                 "segment_dimension": "customer_tier", "segment_values": ["smb"],
                 "bounds": {"maximum_variance_from_overall": 0.05}},
                id="reversal_rate-without-source",
            ),
            pytest.param(
                {"type": "segments", "metric": "escalation",
                 "measurement": {"window": "30d"},
                 "outcome_signal": {"source": "s", "window": "1h"},
                 "segment_dimension": "customer_tier", "segment_values": ["smb"],
                 "bounds": {"maximum_variance_from_overall": 0.05}},
                id="outcome_signal-on-escalation",
            ),
            pytest.param(
                {"type": "calibration", "measurement": {"bins": 10, "window": "30d"},
                 "bounds": {"maximum_brier_score": 0.05}, "description": "x"},
                id="undefined-entry-key",
            ),
        ],
    )
    async def test_schema_refuses_item_shapes_not_served(self, client, item):
        validator = _manifest_validator()
        served = (await client.get("/manifests/payment-api")).json()
        # Baseline: the real served manifest is clean, so any error below is
        # the substituted item's.
        assert not list(validator.iter_errors(served))
        errors = list(validator.iter_errors({**served, "judgment_thresholds": [item]}))
        assert errors
        assert all(e.absolute_path[0] == "judgment_thresholds" for e in errors)


def _served(entry):
    """A deep copy of *entry* as served, for a test to damage in one place."""
    return copy.deepcopy(_with_default_window(entry))


def _drop(entry, *path):
    *parents, key = path
    target = entry
    for p in parents:
        target = target[p]
    del target[key]
    return entry


def _put(entry, value, *path):
    *parents, key = path
    target = entry
    for p in parents:
        target = target[p]
    target[key] = value
    return entry


_HCF, _REVERSAL, _OUTCOMES, _ESCALATION = (
    _V2_THRESHOLDS[0], _V2_SEGMENTS_TWO_DIMENSIONS[0],
    _V2_SEGMENTS_TWO_DIMENSIONS[1], _V2_AI_GATE_THRESHOLDS[1],
)


class TestSegmentsSchemaSingleDefects:
    """Each case is a served segments entry, copied from a spec example, with
    exactly one defect the spec's JudgmentThresholdSpec forbids (or, for the
    always-present window, core's served narrowing of it). One defect per case
    pins one constraint of the published JudgmentThresholdSegments schema."""

    @pytest.mark.parametrize(
        "entry", [_HCF, _REVERSAL, _OUTCOMES, _ESCALATION],
        ids=["high_confidence_failure", "reversal_rate", "outcomes", "escalation"],
    )
    async def test_undamaged_base_validates(self, client, entry):
        validator = _manifest_validator()
        served = (await client.get("/manifests/payment-api")).json()
        manifest = {**served, "judgment_thresholds": [_served(entry)]}
        assert not list(validator.iter_errors(manifest))

    @pytest.mark.parametrize(
        "item",
        [
            pytest.param(_drop(_served(_ESCALATION), "metric"), id="no-metric"),
            pytest.param(_drop(_served(_ESCALATION), "measurement", "window"),
                         id="no-measurement-window"),
            pytest.param(_drop(_served(_HCF), "measurement", "confidence_threshold"),
                         id="high_confidence_failure-without-confidence_threshold"),
            pytest.param(_drop(_served(_OUTCOMES), "outcome_signal"),
                         id="outcomes-without-outcome_signal"),
            pytest.param(_put(_served(_ESCALATION), "lineage", "measurement", "source"),
                         id="source-on-escalation"),
            pytest.param(_put(_served(_REVERSAL), 0.9, "measurement",
                              "confidence_threshold"),
                         id="confidence_threshold-on-reversal_rate"),
            pytest.param(_put(_served(_ESCALATION), "0d", "measurement", "window"),
                         id="zero-measurement-window"),
            pytest.param(_put(_served(_ESCALATION), [], "segment_values"),
                         id="empty-segment_values"),
        ],
    )
    async def test_schema_refuses_single_defect(self, client, item):
        validator = _manifest_validator()
        served = (await client.get("/manifests/payment-api")).json()
        errors = list(validator.iter_errors({**served, "judgment_thresholds": [item]}))
        assert errors
        assert all(e.absolute_path[0] == "judgment_thresholds" for e in errors)


class TestRejectedManifests:
    async def test_calibration_under_judgment_slo_is_omitted_not_fatal(
        self, client, catalogue, specs_dir
    ):
        # Shape of opensrm/spec/v2/tests/invalid/n22-calibration-as-judgment-slo.yaml
        # as an inline spec.judgment_slo item.
        rejected = {
            "apiVersion": "opensrm.nthlayer.io/v2",
            "kind": "ServiceManifest",
            "metadata": {"name": "bad-cal", "labels": {"tier": "critical"}},
            "spec": {
                "owner": {"group": "group:default/risk"},
                "service": {"name": "bad-cal", "type": "ai-gate"},
                "judgment_slo": [{
                    "service": "bad-cal",
                    "judgment_type": "calibration",
                    "measurement": {"bins": 10, "window": "30d", "method": "brier_score"},
                    "target": {"maximum_brier_score": 0.05},
                }],
            },
        }
        rejected_path = specs_dir / "bad-cal.yaml"
        rejected_path.write_text(yaml.dump(rejected))
        # Guard against an unrelated failure standing in for the real rejection.
        with pytest.raises(ManifestLoadError) as excinfo:
            load_manifest(rejected_path)
        assert "judgment_threshold" in str(excinfo.value)

        _write_v2_spec(specs_dir, "good-v2", _V2_THRESHOLDS)
        catalogue.load()
        resp = await client.get("/manifests")
        assert resp.status_code == 200
        names = {m["name"] for m in resp.json()}
        assert "good-v2" in names
        assert "bad-cal" not in names
        assert names >= {"fraud-detect", "payment-api", "checkout-svc"}


    async def test_4x_segments_without_metric_is_omitted_not_fatal(
        self, client, catalogue, specs_dir
    ):
        # The 4.x-era segments shape: no `metric`, which OPENSRM-CORE-v2
        # §5.5.1 now requires (spec/v2/schema.json JudgmentThresholdSpec
        # segments `required`). Its siblings must still load and be served.
        stale = [{"type": "segments", "segment_dimension": "customer_tier",
                  "segment_values": ["enterprise", "smb", "consumer"],
                  "bounds": {"maximum_variance_from_overall": 0.05}}]
        _write_v2_spec(specs_dir, "stale-segments", stale)
        # Guard against an unrelated failure standing in for the real rejection.
        with pytest.raises(ManifestLoadError) as excinfo:
            load_manifest(specs_dir / "stale-segments.yaml")
        assert "metric" in str(excinfo.value)

        _write_v2_spec(specs_dir, "good-v2", _V2_THRESHOLDS)
        catalogue.load()
        resp = await client.get("/manifests")
        assert resp.status_code == 200
        names = {m["name"] for m in resp.json()}
        assert "stale-segments" not in names
        assert names == {"fraud-detect", "payment-api", "checkout-svc", "good-v2"}
        assert (await client.get("/manifests/stale-segments")).status_code == 404

    async def test_manifest_the_emitter_rejects_is_omitted_not_fatal(
        self, client, catalogue, specs_dir, monkeypatch
    ):
        """A manifest that loads but cannot be serialised is skipped at load.

        Serialising at request time would turn one such manifest into a 500
        for GET /manifests as a whole. threshold_to_v2_entry raises ValueError
        for a threshold the parser could never produce; no real manifest
        reaches that today, so the emitter is made to raise for one service.
        """
        import nthlayer_core.catalogue as catalogue_module

        real_emitter = catalogue_module.threshold_to_v2_entry

        def emitter(threshold):
            if threshold.bounds.get("maximum_drift") == 0.02:  # stability entry
                raise ValueError("emitter refused")
            return real_emitter(threshold)

        monkeypatch.setattr(catalogue_module, "threshold_to_v2_entry", emitter)
        _write_v2_spec(specs_dir, "unserialisable", _V2_THRESHOLDS)
        _write_v2_spec(specs_dir, "pricing-agent", _V2_SEGMENTS_TWO_DIMENSIONS)
        loaded = catalogue.load()
        assert "unserialisable" not in loaded
        assert "pricing-agent" in loaded

        resp = await client.get("/manifests")
        assert resp.status_code == 200
        assert {m["name"] for m in resp.json()} == {
            "fraud-detect", "payment-api", "checkout-svc", "pricing-agent"
        }
        assert (await client.get("/manifests/unserialisable")).status_code == 404


class TestGetManifest:
    async def test_get_existing(self, client):
        resp = await client.get("/manifests/payment-api")
        assert resp.status_code == 200
        assert resp.json()["name"] == "payment-api"
        assert resp.json()["type"] == "api"

    async def test_get_nonexistent(self, client):
        resp = await client.get("/manifests/nonexistent")
        assert resp.status_code == 404
        assert resp.json()["error"] == "not_found"


class TestManifestsReload:
    async def test_reload_detects_new_file(self, client, catalogue, specs_dir):
        _write_v1_spec(specs_dir, "order-service", team="orders")
        resp = await client.post("/manifests/-/reload")
        assert resp.status_code == 200
        body = resp.json()
        assert "order-service" in body["changed"]
        assert body["total"] == 4

    async def test_reload_detects_modified_file(self, client, catalogue, specs_dir):
        time.sleep(0.05)  # ensure mtime changes
        _write_v1_spec(specs_dir, "payment-api", tier="high")
        resp = await client.post("/manifests/-/reload")
        assert resp.status_code == 200
        assert "payment-api" in resp.json()["changed"]

        # Verify the updated manifest
        get_resp = await client.get("/manifests/payment-api")
        assert get_resp.json()["tier"] == "high"

    async def test_reload_detects_deleted_file(self, client, catalogue, specs_dir):
        (specs_dir / "checkout-svc.yaml").unlink()
        resp = await client.post("/manifests/-/reload")
        assert resp.status_code == 200
        assert "checkout-svc" in resp.json()["changed"]
        assert resp.json()["total"] == 2

    async def test_reload_no_changes(self, client):
        resp = await client.post("/manifests/-/reload")
        assert resp.status_code == 200
        assert resp.json()["changed"] == []


class TestCatalogueUnit:
    def test_empty_catalogue(self):
        cat = ManifestCatalogue(None)
        assert cat.load() == []
        assert cat.list_all() == []

    def test_nonexistent_directory(self, tmp_path):
        cat = ManifestCatalogue(tmp_path / "nonexistent")
        assert cat.load() == []

    def test_invalid_yaml_skipped(self, specs_dir):
        (specs_dir / "bad.yaml").write_text("{{invalid")
        _write_v1_spec(specs_dir, "good-service")
        cat = ManifestCatalogue(specs_dir)
        loaded = cat.load()
        assert loaded == ["good-service"]


# -- Owner pointers and ratio sources [opensrm-tko8.3, opensrm-hyfe] --

# The annotation block of OpenSRM v2 AUTHORING.md §7.2 and
# spec/v2/examples/migration/api-full-v2.yaml, verbatim: where v2 keeps the
# pointers v1's spec.ownership carried.
_SPEC_ANNOTATIONS = {
    "backstage.io/component-ref": "component:default/payment-api",
    "backstage.io/techdocs-ref": "dir:.",
    "opensrm.nthlayer.io/runbook": "https://wiki.example.com/payment-api-runbook",
    "opensrm.nthlayer.io/documentation": "https://docs.example.com/payment-api",
    "pagerduty.com/service-id": "PXXXXXX",
    "slack.com/channel": "#payments-team",
}


def _ratio_part(query):
    # OpenSLO v1 ratioMetric part (specification.md, vendored in
    # nthlayer-common tests/fixtures/openslo/ratio-metric-v1.md).
    return {"metricSource": {"type": "Prometheus", "spec": {"query": query}}}


def _openslo(name, ratio):
    return {
        "apiVersion": "openslo/v1",
        "kind": "SLO",
        "metadata": {"name": name},
        "spec": {
            "indicator": {"metadata": {"name": name},
                          "spec": {"ratioMetric": ratio}},
            "objectives": [{"target": 0.999}],
        },
    }


def _write_v2_service(specs_dir, name, annotations=None, slos=None):
    metadata = {"name": name, "labels": {"tier": "critical"}}
    if annotations is not None:
        metadata["annotations"] = annotations
    spec = {
        "apiVersion": "opensrm.nthlayer.io/v2",
        "kind": "ServiceManifest",
        "metadata": metadata,
        "spec": {
            "owner": {"group": "group:default/payments"},
            "service": {"name": name, "type": "api"},
            "slo": slos or [],
        },
    }
    (specs_dir / f"{name}.yaml").write_text(yaml.dump(spec))


TOTAL = "sum(rate(http_requests_total[5m]))"
GOOD = 'sum(rate(http_requests_total{status!~"5.."}[5m]))'
BAD = 'sum(rate(http_requests_total{status=~"5.."}[5m]))'


class TestOwnerPointers:
    async def test_the_spec_annotations_are_served_as_ownership(
        self, client, catalogue, specs_dir
    ):
        _write_v2_service(specs_dir, "payment-v2", _SPEC_ANNOTATIONS)
        catalogue.load()
        served = (await client.get("/manifests/payment-v2")).json()
        assert served["ownership"] == {
            "runbook": "https://wiki.example.com/payment-api-runbook",
            "documentation": "https://docs.example.com/payment-api",
        }

    @pytest.mark.parametrize("key", ["runbook", "documentation"])
    async def test_only_the_pointer_set_is_served(self, client, catalogue, specs_dir, key):
        annotation = f"opensrm.nthlayer.io/{key}"
        _write_v2_service(specs_dir, "one-pointer", {annotation: _SPEC_ANNOTATIONS[annotation]})
        catalogue.load()
        served = (await client.get("/manifests/one-pointer")).json()
        assert served["ownership"] == {key: _SPEC_ANNOTATIONS[annotation]}

    @pytest.mark.parametrize("annotations", [
        pytest.param(None, id="no-annotations"),
        pytest.param({"slack.com/channel": "#payments-team"}, id="other-annotations"),
        pytest.param({"opensrm.nthlayer.io/runbook": ""}, id="empty-pointer"),
    ])
    async def test_no_pointer_serves_no_ownership(
        self, client, catalogue, specs_dir, annotations
    ):
        _write_v2_service(specs_dir, "no-pointers", annotations)
        catalogue.load()
        served = (await client.get("/manifests/no-pointers")).json()
        assert "ownership" not in served


class TestLegacyRunbook:
    """The legacy format's service.runbook_url, the one pointer source common
    does not type-check (nthlayer-common parser/loader.py, _extract_ownership:
    ``runbook=service_data.get("runbook_url")``)."""

    def _write_legacy(self, specs_dir, runbook_url):
        service = {"name": "legacy-svc", "team": "payments", "tier": "critical",
                   "type": "api", "runbook_url": runbook_url}
        (specs_dir / "legacy-svc.yaml").write_text(yaml.dump({"service": service}))

    async def test_a_string_runbook_url_is_served(self, client, catalogue, specs_dir):
        self._write_legacy(specs_dir, "https://wiki.example.com/legacy-svc")
        catalogue.load()
        served = (await client.get("/manifests/legacy-svc")).json()
        assert served["ownership"] == {"runbook": "https://wiki.example.com/legacy-svc"}

    # "" is the one empty pointer that reaches core: the v2 parser already
    # reads an empty annotation as no pointer.
    @pytest.mark.parametrize("runbook_url", [
        pytest.param(12345, id="not-a-string"),
        pytest.param("", id="empty"),
    ])
    async def test_a_runbook_url_that_points_nowhere_is_not_served(
        self, client, catalogue, specs_dir, runbook_url
    ):
        self._write_legacy(specs_dir, runbook_url)
        catalogue.load()
        served = (await client.get("/manifests/legacy-svc")).json()
        assert "ownership" not in served
        assert not list(_manifest_validator().iter_errors(served))


class TestRatioSources:
    async def test_good_over_total_serves_both_and_no_bad(self, client, catalogue, specs_dir):
        _write_v2_service(specs_dir, "good-total", slos=[
            _openslo("availability", {"total": _ratio_part(TOTAL), "good": _ratio_part(GOOD)}),
        ])
        catalogue.load()
        (slo,) = (await client.get("/manifests/good-total")).json()["slos"]
        assert (slo["good_query"], slo["total_query"]) == (GOOD, TOTAL)
        assert "bad_query" not in slo
        assert slo["indicator_query"] == f"({GOOD}) / ({TOTAL})"

    async def test_bad_over_total_serves_both_and_no_good(self, client, catalogue, specs_dir):
        _write_v2_service(specs_dir, "bad-total", slos=[
            _openslo("errors", {"total": _ratio_part(TOTAL), "bad": _ratio_part(BAD)}),
        ])
        catalogue.load()
        (slo,) = (await client.get("/manifests/bad-total")).json()["slos"]
        assert (slo["bad_query"], slo["total_query"]) == (BAD, TOTAL)
        assert "good_query" not in slo
        assert "indicator_query" not in slo

    async def test_an_slo_with_no_ratio_serves_no_sources(self, client):
        # The catalogue fixture's srm/v1 SLOs carry no ratio queries.
        slos = (await client.get("/manifests/payment-api")).json()["slos"]
        assert slos
        for slo in slos:
            assert not {"good_query", "total_query", "bad_query"} & set(slo)


class TestPointerAndSourceSchema:
    async def test_served_pointers_and_sources_validate(self, client, catalogue, specs_dir):
        _write_v2_service(specs_dir, "full", _SPEC_ANNOTATIONS, slos=[
            _openslo("availability", {"total": _ratio_part(TOTAL), "good": _ratio_part(GOOD)}),
            _openslo("errors", {"total": _ratio_part(TOTAL), "bad": _ratio_part(BAD)}),
        ])
        catalogue.load()
        served = (await client.get("/manifests/full")).json()
        assert set(served["ownership"]) == {"runbook", "documentation"}
        assert {k for s in served["slos"] for k in s} >= {"good_query", "bad_query", "total_query"}
        assert not [e.message for e in _manifest_validator().iter_errors(served)]

    @pytest.mark.parametrize("ownership", [
        pytest.param({"runbook": "https://x", "slack": "#x"}, id="undefined-key"),
        pytest.param({}, id="empty"),
        pytest.param({"runbook": ""}, id="empty-pointer"),
        pytest.param({"runbook": 5}, id="not-a-string"),
        pytest.param({"documentation": ""}, id="empty-documentation"),
        pytest.param({"documentation": 5}, id="documentation-not-a-string"),
        pytest.param("https://x", id="not-an-object"),
    ])
    async def test_schema_refuses_ownership_not_served(self, client, ownership):
        served = (await client.get("/manifests/payment-api")).json()
        validator = _manifest_validator()
        assert not list(validator.iter_errors(served))
        assert list(validator.iter_errors({**served, "ownership": ownership}))

    @pytest.mark.parametrize(
        "key", ["good_query", "total_query", "bad_query", "indicator_query"])
    async def test_schema_refuses_a_source_that_is_not_a_string(self, client, key):
        served = (await client.get("/manifests/payment-api")).json()
        slos = [{**served["slos"][0], key: ["x"]}]
        assert list(_manifest_validator().iter_errors({**served, "slos": slos}))


# -- Dependency guarantees [opensrm-sxur] --

# The v2 dependency entry from opensrm spec/v2/examples/service-manifest-full.yaml
# (§7: expected_availability is a Ratio, expected_latency_p99 a Duration).
_FULL_EXAMPLE_DEPENDENCY = {
    "service": "component:default/fraud-detection",
    "contract_ref": "contract:fraud/fraud-check-api",
    "expected_availability": 0.995,
    "expected_latency_p99": "100ms",
    "fallback": {"type": "graceful_degradation",
                 "description": "Proceed with reduced fraud confidence"},
}


def _write_v2_with_dependencies(specs_dir, name, dependencies):
    spec = {
        "apiVersion": "opensrm.nthlayer.io/v2",
        "kind": "ServiceManifest",
        "metadata": {"name": name, "labels": {"tier": "critical"}},
        "spec": {
            "owner": {"group": "group:default/payments"},
            "service": {"name": name, "type": "api"},
            "slo": [],
            "dependencies": dependencies,
        },
    }
    (specs_dir / f"{name}.yaml").write_text(yaml.dump(spec))


async def _dependencies(client, catalogue, specs_dir, dependencies):
    _write_v2_with_dependencies(specs_dir, "checkout-v2", dependencies)
    catalogue.load()
    served = (await client.get("/manifests/checkout-v2")).json()
    validator = Draft202012Validator(
        {"$ref": "#/components/schemas/Manifest", "components": OPENAPI["components"]})
    assert not list(validator.iter_errors(served))
    return served["dependencies"]


class TestDependencyGuarantees:
    async def test_the_expected_guarantees_are_served(self, client, catalogue, specs_dir):
        (dep,) = await _dependencies(client, catalogue, specs_dir, [_FULL_EXAMPLE_DEPENDENCY])
        assert dep["name"] == "fraud-detection"
        assert dep["slo"] == {"availability": 0.995, "latency_p99": "100ms"}

    @pytest.mark.parametrize("key, served", [
        ("expected_availability", {"availability": 0.995}),
        ("expected_latency_p99", {"latency_p99": "100ms"}),
    ])
    async def test_only_the_guarantees_set_are_served(
        self, client, catalogue, specs_dir, key, served
    ):
        dep = {"service": _FULL_EXAMPLE_DEPENDENCY["service"],
               key: _FULL_EXAMPLE_DEPENDENCY[key]}
        (got,) = await _dependencies(client, catalogue, specs_dir, [dep])
        assert got["slo"] == served

    async def test_no_guarantee_serves_no_slo(self, client, catalogue, specs_dir):
        dep = {"service": "resource:default/payments-db"}
        (got,) = await _dependencies(client, catalogue, specs_dir, [dep])
        assert "slo" not in got
        assert set(got) == {"name", "type", "critical"}

    async def test_the_served_shape_is_what_correlate_reads(self, client, catalogue, specs_dir):
        # workers correlate/worker.py reads dep.get("slo", {}) and its
        # "availability" (compared with 1 - errors/requests) and
        # "latency_p99" (parsed as "<n>ms").
        (dep,) = await _dependencies(client, catalogue, specs_dir, [_FULL_EXAMPLE_DEPENDENCY])
        slo = dep.get("slo", {})
        assert 0 < slo.get("availability") <= 1
        assert slo.get("latency_p99").endswith("ms")

    @pytest.mark.parametrize("availability", [0, 1])
    async def test_an_int_ratio_is_served(self, client, catalogue, specs_dir, availability):
        # The v2 schema's Ratio is a number from 0 to 1 inclusive
        # (spec/v2/schema.json definitions.Ratio), so expected_availability: 1
        # and 0 are valid, and YAML loads them as ints, which common's v2
        # parser keeps. An int is compared exactly, not as a float
        # [opensrm-sgyg], and both ends of the range are served.
        dep = {"service": _FULL_EXAMPLE_DEPENDENCY["service"],
               "expected_availability": availability}
        (got,) = await _dependencies(client, catalogue, specs_dir, [dep])
        assert got["slo"] == {"availability": availability}

    @pytest.mark.parametrize("missing", ["name", "type", "critical"])
    def test_the_schema_requires_name_type_and_critical(self, missing):
        dep_schema = OPENAPI["components"]["schemas"]["Manifest"]["properties"][
            "dependencies"]["items"]
        item = {"name": "fraud-detection", "type": "api", "critical": False}
        assert not list(Draft202012Validator(dep_schema).iter_errors(item))
        del item[missing]
        assert list(Draft202012Validator(dep_schema).iter_errors(item))

    @pytest.mark.parametrize("slo", [
        pytest.param({}, id="empty"),
        pytest.param({"availability": "0.995"}, id="availability-not-a-number"),
        pytest.param({"latency_p99": 100}, id="latency-not-a-string"),
        pytest.param({"availability": 99.95}, id="availability-a-percentage"),
        pytest.param({"availability": -0.5}, id="availability-negative"),
        pytest.param({"availability": True}, id="availability-a-boolean"),
        pytest.param({"throughput": "100rps"}, id="throughput-not-served"),
        pytest.param({"availability": 0.995, "expected_availability": 0.995}, id="unknown-key"),
    ])
    def test_the_schema_refuses_a_malformed_slo(self, slo):
        dep_schema = OPENAPI["components"]["schemas"]["Manifest"]["properties"][
            "dependencies"]["items"]
        item = {"name": "fraud-detection", "type": "api", "critical": False, "slo": slo}
        assert list(Draft202012Validator(dep_schema).iter_errors(item))

    @pytest.mark.parametrize("latency", [
        pytest.param(200, id="int"),
        pytest.param(0.2, id="float"),
        pytest.param(True, id="bool"),
        pytest.param(["100ms"], id="list"),
    ])
    async def test_a_non_string_latency_is_not_served(
        self, client, catalogue, specs_dir, latency
    ):
        # common's v2 parser does not type-check expected_latency_p99, so a
        # manifest can load with one; the served body must still validate
        # (asserted in _dependencies) and keep the availability it set.
        dep = {"service": _FULL_EXAMPLE_DEPENDENCY["service"],
               "expected_availability": 0.995, "expected_latency_p99": latency}
        with structlog.testing.capture_logs() as logs:
            (got,) = await _dependencies(client, catalogue, specs_dir, [dep])
        assert got["slo"] == {"availability": 0.995}
        # Once per serialisation, at load and per listing, hence a set.
        assert {(e["service"], e["dependency"], e["key"], e["value_type"], e["source_format"])
                for e in logs if e["event"] == "dependency_guarantee_dropped"} == {
            ("checkout-v2", got["name"], "latency_p99", type(latency).__name__, "opensrm_v2")}

    async def test_only_a_wrong_typed_latency_serves_no_slo(
        self, client, catalogue, specs_dir
    ):
        dep = {"service": _FULL_EXAMPLE_DEPENDENCY["service"], "expected_latency_p99": 200}
        (got,) = await _dependencies(client, catalogue, specs_dir, [dep])
        assert "slo" not in got


# The legacy format's Dependencies resource with an upstream entry's slo,
# shaped as nthlayer-common v6.3.0's tests/test_legacy_loader_shape_contract.py
# (lines 154-171: upstream payment-api, criticality high, slo availability
# 99.9 / latency_p99 200ms). common's _legacy_dependency_slo reads that slo
# unchecked, and its availability is a percentage.
def _write_legacy_with_upstream(specs_dir, slo):
    doc = {
        "service": {"name": "legacy-pay", "team": "payments", "tier": "critical",
                    "type": "api"},
        "resources": [{"kind": "Dependencies", "name": "upstream",
                       "spec": {"upstream": [{"name": "ledger", "criticality": "high",
                                              "slo": slo}]}}],
    }
    (specs_dir / "legacy-pay.yaml").write_text(yaml.dump(doc))


class TestLegacyDependencyGuarantees:
    async def _served(self, client, catalogue, specs_dir, slo):
        _write_legacy_with_upstream(specs_dir, slo)
        catalogue.load()
        listing = await client.get("/manifests")
        assert listing.status_code == 200
        (manifest,) = [m for m in listing.json() if m["name"] == "legacy-pay"]
        validator = Draft202012Validator(
            {"$ref": "#/components/schemas/Manifest", "components": OPENAPI["components"]})
        assert not list(validator.iter_errors(manifest))
        (dep,) = manifest["dependencies"]
        return dep

    async def test_a_percentage_availability_is_served_as_a_ratio(
        self, client, catalogue, specs_dir
    ):
        # The legacy format declares a percentage; served as the ratio v2
        # declares, as generate's _expected_ratio converts it [opensrm-2rdw].
        dep = await self._served(client, catalogue, specs_dir,
                                 {"availability": 99.95, "latency_p99": "200ms"})
        assert dep["slo"] == {"availability": 99.95 / 100, "latency_p99": "200ms"}

    @pytest.mark.parametrize("percent, ratio", [(0, 0.0), (99.9, 0.999), (100, 1.0)])
    async def test_the_percentage_range_maps_to_the_ratio_range(
        self, client, catalogue, specs_dir, percent, ratio
    ):
        dep = await self._served(client, catalogue, specs_dir, {"availability": percent})
        assert dep["slo"]["availability"] == pytest.approx(ratio)

    async def test_a_ratio_looking_value_is_still_a_percentage(
        self, client, catalogue, specs_dir
    ):
        # 0.999 in the legacy format means 0.999 percent, not 99.9.
        dep = await self._served(client, catalogue, specs_dir, {"availability": 0.999})
        assert dep["slo"]["availability"] == pytest.approx(0.00999)


class TestGuaranteeGuard:
    """An availability that is not a ratio is dropped from the dependency and
    logged. Built from common's models, not a manifest: common's v2 parser
    refuses these at load, and so does its legacy parser after 6.3.0, core's
    floor. The srm/v1 parser lets them through."""

    @staticmethod
    def _served(availability, source_format):
        dependency = Dependency(name="ledger", type="api", slo=DependencySLO(
            availability=availability, latency_p99="200ms"))
        with structlog.testing.capture_logs() as logs:
            served = _dependency_to_dict(dependency, "pay", source_format)
        return served["slo"], [
            (e["event"], e["service"], e["dependency"], e["key"], e["value_type"],
             e["source_format"]) for e in logs]

    # A legacy availability is a percentage, logged as the ratio it became, or
    # with its own type where it cannot be converted.
    @pytest.mark.parametrize("percentage, logged_type", [
        pytest.param(float("nan"), "float", id="nan"),
        pytest.param(float("inf"), "float", id="inf"),
        pytest.param(-0.5, "float", id="negative"),
        pytest.param(100.5, "float", id="over-100"),
        pytest.param(150, "float", id="int-over-100"),
        pytest.param(True, "bool", id="boolean"),
        pytest.param("99.9", "str", id="string"),
        # Too large for a float: dividing it raises [opensrm-sgyg].
        pytest.param(10**400, "int", id="huge-int"),
    ])
    def test_a_legacy_percentage_out_of_range_is_dropped(self, percentage, logged_type):
        assert self._served(percentage, SourceFormat.LEGACY) == ({"latency_p99": "200ms"}, [
            ("dependency_guarantee_dropped", "pay", "ledger", "availability", logged_type,
             "legacy")])

    @pytest.mark.parametrize("ratio, logged_type", [
        pytest.param(float("nan"), "float", id="nan"),
        pytest.param(-0.5, "float", id="negative"),
        pytest.param(1.005, "float", id="over-one"),
        pytest.param(2, "int", id="int-over-one"),
        pytest.param(-1, "int", id="int-negative"),
        pytest.param(True, "bool", id="boolean"),
        pytest.param("0.999", "str", id="string"),
        # Too large for a float: math.isfinite would raise [opensrm-sgyg].
        pytest.param(10**400, "int", id="huge-int"),
    ])
    def test_a_v2_ratio_out_of_range_is_dropped(self, ratio, logged_type):
        assert self._served(ratio, SourceFormat.OPENSRM_V2) == ({"latency_p99": "200ms"}, [
            ("dependency_guarantee_dropped", "pay", "ledger", "availability", logged_type,
             "opensrm_v2")])

    @pytest.mark.parametrize("ratio", [0, 1, 0.0, 0.9995, 1.0])
    def test_a_v2_ratio_is_served_as_it_is(self, ratio):
        assert self._served(ratio, SourceFormat.OPENSRM_V2) == (
            {"availability": ratio, "latency_p99": "200ms"}, [])


# v2 dependencies name their kind by the entity ref (opensrm spec/v2/AUTHORING.md
# 7.5: "type: database is carried by the entity ref kind (resource: rather than
# component:)"; schema.json definitions.Dependency has no type key). common
# loads a dependency without the key as type api [opensrm-lvgx].
class TestDependencyKind:
    @pytest.mark.parametrize("ref, served", [
        ("resource:default/payments-db", "resource"),
        ("resource:default/redis", "resource"),
        ("component:default/fraud-detection", "api"),
    ])
    async def test_the_kind_comes_from_the_ref(self, client, catalogue, specs_dir, ref, served):
        (dep,) = await _dependencies(client, catalogue, specs_dir, [{"service": ref}])
        assert dep["type"] == served

    def test_a_type_that_is_set_wins_over_the_ref(self):
        """Called directly: v2 has no such key, and a common newer than core's
        floor refuses a manifest that has one."""
        assert _dependency_type(Dependency(
            name="payments-db", type="database",
            service_ref="resource:default/payments-db")) == "database"

    async def test_a_legacy_database_keeps_its_type(self, client, catalogue, specs_dir):
        # A legacy databases entry, shaped as nthlayer-common v6.3.0's
        # tests/test_legacy_loader_shape_contract.py (lines 158-165, orders-db),
        # loads as type database (that file's line 594); no service_ref, so
        # the ref-kind rule never applies.
        doc = {
            "service": {"name": "legacy-orders", "team": "payments", "tier": "critical",
                        "type": "api"},
            "resources": [{"kind": "Dependencies", "name": "deps", "spec": {"databases": [
                {"name": "orders-db", "type": "postgresql", "criticality": "critical"}]}}],
        }
        (specs_dir / "legacy-orders.yaml").write_text(yaml.dump(doc))
        catalogue.load()
        (manifest,) = [m for m in (await client.get("/manifests")).json()
                       if m["name"] == "legacy-orders"]
        (dep,) = manifest["dependencies"]
        assert (dep["name"], dep["type"]) == ("orders-db", "database")


# -- Latency bound [opensrm-m88zk] --

_LATENCY_THRESHOLD = "opensrm.nthlayer.io/latency-threshold"


def _latency_slo(name, bound, ratio=None):
    """opensrm spec/v2/examples/service-manifest-full.yaml's inline latency
    SLO (CORE §4.2.1: a Duration, whole number and unit). With *ratio*, the
    requests it counts too, as in examples/slos/payment-latency-p99.yaml."""
    slo = {
        "apiVersion": "openslo/v1",
        "kind": "SLO",
        "metadata": {"name": name, "annotations": {_LATENCY_THRESHOLD: bound}},
        "spec": {"service": "payment-service",
                 "objectives": [{"displayName": "99% in time", "target": 0.99}]},
    }
    if ratio is not None:
        slo["spec"]["indicator"] = {"metadata": {"name": name}, "spec": {"ratioMetric": ratio}}
    return slo


def _availability_slo():
    return _openslo("availability", {"total": _ratio_part(TOTAL), "good": _ratio_part(GOOD)})


class TestLatencyBound:
    """A latency SLO's target is a share of requests; threshold_ms is the
    bound they are counted under, without which the share says nothing."""

    @pytest.mark.parametrize("bound, milliseconds", [
        ("1ms", 1), ("500ms", 500), ("1001ms", 1001), ("2s", 2000), ("15m", 900_000),
    ])
    async def test_the_annotation_is_served_in_milliseconds(
        self, client, catalogue, specs_dir, bound, milliseconds
    ):
        _write_v2_service(specs_dir, "payment-v2", slos=[_latency_slo("slow-requests", bound)])
        catalogue.load()
        served = (await client.get("/manifests/payment-v2")).json()
        (slo,) = served["slos"]
        assert slo["threshold_ms"] == milliseconds
        assert (slo["slo_type"], slo["target"]) == ("latency", 99.0)
        assert not [e.message for e in _manifest_validator().iter_errors(served)]

    async def test_each_slo_has_its_own_or_none(self, client, catalogue, specs_dir):
        _write_v2_service(specs_dir, "payment-v2", slos=[
            _latency_slo("fast", "100ms"), _availability_slo(),
            _latency_slo("slow", "3s", {"total": _ratio_part(TOTAL), "good": _ratio_part(GOOD)}),
        ])
        catalogue.load()
        listed = {m["name"]: m for m in (await client.get("/manifests")).json()}
        assert [s.get("threshold_ms", "absent") for s in listed["payment-v2"]["slos"]] == [
            100, "absent", 3000]
        assert listed["payment-v2"]["slos"][2]["good_query"] == GOOD

    @pytest.mark.parametrize("name, bound, slo_type", [
        ("latency-p95", {"indicator": {
            "type": "latency", "percentile": 95, "threshold_ms": 250.5}}, "latency"),
        ("errors-p99", {"threshold_ms": 250.5}, "error_rate"),
        ("good-requests", {"indicator": {
            "type": "availability", "threshold_ms": 250.5}}, "availability"),
    ])
    async def test_a_legacy_threshold_is_served_too(
        self, client, catalogue, specs_dir, name, bound, slo_type
    ):
        """The legacy format's own key, as common's critical-api template has
        it. Its slo_type is the indicator's, else read from the name, so an
        SLO of another type can have a bound too, and it is served."""
        (specs_dir / "legacy-svc.yaml").write_text(yaml.dump({
            "service": {"name": "legacy-svc", "team": "payments", "tier": "critical",
                        "type": "api"},
            "resources": [{"kind": "SLO", "name": name, "spec": {
                "objective": 95.0, "window": "30d", **bound,
            }}],
        }))
        catalogue.load()
        served = (await client.get("/manifests/legacy-svc")).json()
        assert [(s["slo_type"], s["threshold_ms"]) for s in served["slos"]] == [
            (slo_type, 250.5)]
        assert not [e.message for e in _manifest_validator().iter_errors(served)]

    @pytest.mark.parametrize("value", [0, -1, "500ms", None, True])
    async def test_the_schema_refuses_a_bound_not_served(self, client, value):
        served = (await client.get("/manifests/payment-api")).json()
        assert "threshold_ms" not in served["slos"][0]
        slos = [{**served["slos"][0], "threshold_ms": value}]
        assert list(_manifest_validator().iter_errors({**served, "slos": slos}))
