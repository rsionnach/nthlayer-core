"""Manifest catalogue.

Loads OpenSRM manifests from a directory, caches them in memory, and
detects changes via polling. Workers read manifests from core's API
instead of loading YAML files directly.

Usage:
    catalogue = ManifestCatalogue("/path/to/specs")
    catalogue.load()          # initial load
    changed = catalogue.poll()  # check for changes, returns list of changed service names
    manifest = catalogue.get("fraud-detect")
    all_manifests = catalogue.list_all()
"""

from __future__ import annotations

import math
import structlog
from pathlib import Path
from typing import Any

from nthlayer_common.manifest import (
    ManifestLoadError,
    load_manifest,
    threshold_to_v2_entry,
)
from nthlayer_common.manifest.models import Dependency, ReliabilityManifest, SourceFormat

logger = structlog.get_logger()


class ManifestCatalogue:
    """In-memory manifest catalogue with file-system change detection.

    Loads all .yaml/.yml files from a directory, parses them as manifests,
    and caches the parsed results keyed by service name. Polling checks
    file mtimes and reloads changed files.
    """

    def __init__(self, manifests_dir: str | Path | None = None):
        self._dir: Path | None = None
        if manifests_dir is not None:
            self._dir = Path(manifests_dir).resolve()
        self._manifests: dict[str, ReliabilityManifest] = {}
        self._mtimes: dict[str, float] = {}  # path → mtime

    @property
    def directory(self) -> Path | None:
        return self._dir

    def load(self) -> list[str]:
        """Load all manifests from the directory. Returns list of service names loaded."""
        if self._dir is None or not self._dir.is_dir():
            return []

        loaded = []
        for yaml_file in sorted(self._dir.glob("*.yaml")) + sorted(self._dir.glob("*.yml")):
            name = self._load_file(yaml_file)
            if name:
                loaded.append(name)

        logger.info("catalogue_loaded", count=len(loaded), directory=str(self._dir))
        return loaded

    def poll(self) -> list[str]:
        """Check for changed/new/deleted manifest files. Returns list of changed service names."""
        if self._dir is None or not self._dir.is_dir():
            return []

        changed: list[str] = []
        current_files: set[str] = set()

        for yaml_file in sorted(self._dir.glob("*.yaml")) + sorted(self._dir.glob("*.yml")):
            file_key = str(yaml_file)
            current_files.add(file_key)

            try:
                mtime = yaml_file.stat().st_mtime
            except OSError:
                continue

            if file_key not in self._mtimes or self._mtimes[file_key] < mtime:
                name = self._load_file(yaml_file)
                if name:
                    changed.append(name)

        # Detect deleted files
        deleted_files = set(self._mtimes.keys()) - current_files
        for file_key in deleted_files:
            # Find which service this file belonged to
            for svc_name, manifest in list(self._manifests.items()):
                if manifest.source_file == file_key:
                    del self._manifests[svc_name]
                    changed.append(svc_name)
                    break
            del self._mtimes[file_key]

        if changed:
            logger.info("catalogue_changed", changed=changed)

        return changed

    def get(self, service_name: str) -> ReliabilityManifest | None:
        """Get a manifest by service name."""
        return self._manifests.get(service_name)

    def list_all(self) -> list[ReliabilityManifest]:
        """List all loaded manifests."""
        return list(self._manifests.values())

    def to_dict_list(self) -> list[dict[str, Any]]:
        """Serialise all manifests to a list of dicts for API responses."""
        return [manifest_to_dict(m) for m in self._manifests.values()]

    def _load_file(self, yaml_file: Path) -> str | None:
        """Load a single manifest file. Returns service name or None on failure."""
        try:
            mtime = yaml_file.stat().st_mtime  # capture before parse to avoid TOCTOU
            manifest = load_manifest(yaml_file, suppress_deprecation_warning=True)
            # Serialise once before caching: a manifest the emitter refuses
            # (ValueError) is skipped here like any rejected manifest, rather
            # than making every GET /manifests a 500.
            manifest_to_dict(manifest)
            self._manifests[manifest.name] = manifest
            self._mtimes[str(yaml_file)] = mtime
            return manifest.name
        except (ManifestLoadError, FileNotFoundError, ValueError, OSError) as e:
            logger.warning("catalogue_load_failed", file=str(yaml_file), error=str(e))
            return None


# A dependency's expected guarantees, as the parser holds them (v2
# expected_availability / expected_latency_p99 map to slo.availability /
# slo.latency_p99), each with the JSON type the OpenAPI item declares.
# workers' correlate compares trace edges against them [opensrm-sxur].
# DependencySLO.throughput is not served: no parser in common sets it.
# common keeps availability as each format declares it: a v2 Ratio
# (0.9995), a legacy percentage (99.95), which is converted to a ratio here
# as generate's specs/contracts.py::_expected_ratio does [opensrm-2rdw].
# srm/v1 also declares a percentage; it is deprecated and not converted, so
# its value is dropped as before. common's v2 parser does not check
# latency_p99, so a value of the wrong type, or an availability that is not
# a finite 0-1 ratio once converted, is dropped (and logged) rather than
# served: against the schema, correlate would raise on it, and a percentage
# compared with an observed ratio would flag every edge. A NaN would also
# fail the JSON encoding of the whole /manifests list.
_DEPENDENCY_SLO_TYPES: dict[str, tuple[type, ...]] = {
    "availability": (int, float),
    "latency_p99": (str,),
}


def _is_servable(key: str, value: object) -> bool:
    """Whether a guarantee value may be served: the JSON type the OpenAPI
    item declares for *key* (a bool is not a number here), and, for
    availability, a finite ratio from 0 to 1. An int is compared exactly,
    never converted: one too large for a float would raise OverflowError
    in math.isfinite [opensrm-sgyg]."""
    if isinstance(value, bool) or not isinstance(value, _DEPENDENCY_SLO_TYPES[key]):
        return False
    if key == "availability":
        if isinstance(value, int):
            return 0 <= value <= 1
        return math.isfinite(value) and 0 <= value <= 1
    return True


# The v2 entity ref kind that names a resource (a database, cache or queue),
# never an API (opensrm AUTHORING 7.5), and the type served for one.
_RESOURCE_REF_KIND = "resource"
_RESOURCE_TYPE = "resource"


def _dependency_type(d: Dependency) -> str:
    """The dependency's kind: ``resource`` for a v2 ``resource:`` ref the
    parser typed as its default ``api``, else ``Dependency.type``.

    v2 has no dependency ``type`` key; the ref kind carries it, and common
    loads a dependency without the key as ``api`` [opensrm-lvgx, decision
    v2-dependency-type.md]. A declared ``type`` other than ``api`` is still
    honoured; a declared ``api`` cannot be told from the default, so on a
    ``resource:`` ref it is served as ``resource`` too. Only the v2 parser
    sets ``service_ref``, so other formats keep their type."""
    if d.type == "api" and d.service_ref:
        kind, _, _ = d.service_ref.partition(":")
        if kind == _RESOURCE_REF_KIND:
            return _RESOURCE_TYPE
    return d.type


def _as_ratio_if_legacy(key: str, value: object, source_format: SourceFormat) -> object:
    """*value* as served: a legacy-format availability is a percentage,
    divided by 100 to the ratio v2 declares [opensrm-2rdw]. Any other value,
    a value that is not a number, and an int too large for a float to hold
    (the division would raise OverflowError, opensrm-sgyg) are returned as
    they are, for _is_servable to judge; such an int is far outside 0-1, so
    it is dropped."""
    if (key == "availability" and source_format == SourceFormat.LEGACY
            and isinstance(value, (int, float)) and not isinstance(value, bool)):
        try:
            return value / 100.0
        except OverflowError:
            return value
    return value


def _dependency_to_dict(
    d: Dependency, service: str, source_format: SourceFormat
) -> dict[str, Any]:
    """One dependency: name, type and critical, plus ``slo`` with only the
    guarantees the manifest sets, absent when it sets none. *service* names
    the owning manifest in the warning for a dropped value; *source_format*
    says how its availability is declared."""
    served: dict[str, Any] = {
        "name": d.name, "type": _dependency_type(d), "critical": d.critical}
    if d.slo is None:
        return served
    slo: dict[str, Any] = {}
    for key in _DEPENDENCY_SLO_TYPES:
        value = getattr(d.slo, key)
        if value is None:
            continue
        value = _as_ratio_if_legacy(key, value, source_format)
        if not _is_servable(key, value):
            logger.warning("dependency_guarantee_dropped", service=service,
                           dependency=d.name, key=key,
                           value_type=type(value).__name__,
                           source_format=source_format.value)
            continue
        slo[key] = value
    if slo:
        served["slo"] = slo
    return served


def manifest_to_dict(m: ReliabilityManifest) -> dict[str, Any]:
    """Convert a ReliabilityManifest to a JSON-serialisable dict for the API."""
    result: dict[str, Any] = {
        "name": m.name,
        "team": m.team,
        "tier": m.tier,
        "type": m.type,
        "namespace": m.namespace,
        "source_format": m.source_format.value,
    }

    if m.description:
        result["description"] = m.description
    if m.labels:
        result["labels"] = m.labels

    # The owner's own pointers: v2 keeps them in the opensrm.nthlayer.io/runbook
    # and /documentation annotations, srm/v1 in spec.ownership; common's
    # parsers map both to Ownership. Only the keys set, and no ownership key
    # when neither is [opensrm-tko8.3]. A string only: the legacy loader copies
    # service.runbook_url untyped, where the v2 parser refuses a non-string.
    pointers: dict[str, str] = {}
    if m.ownership is not None:
        for key in ("runbook", "documentation"):
            value = getattr(m.ownership, key)
            if isinstance(value, str) and value:
                pointers[key] = value
    if pointers:
        result["ownership"] = pointers

    # SLOs
    result["slos"] = []
    for slo in m.slos:
        slo_dict: dict[str, Any] = {
            "name": slo.name,
            "target": slo.target,
            "slo_type": slo.slo_type,
            "window": slo.window,
        }
        if slo.judgment_type:
            slo_dict["judgment_type"] = slo.judgment_type
        # The bound a latency SLO's target is a share under: v2's
        # latency-threshold annotation or the legacy format's threshold_ms.
        # Both parsers refuse one that is not a finite number above zero
        # [opensrm-m88zk].
        if slo.threshold_ms is not None:
            slo_dict["threshold_ms"] = slo.threshold_ms
        if slo.indicator_query:
            slo_dict["indicator_query"] = slo.indicator_query
        # The ratio's own sources (an OpenSLO ratioMetric's good or bad over
        # total), so a consumer reading core need not re-derive them from
        # indicator_query; bad + total leaves indicator_query unset
        # (opensrm-zo0o). Each omitted when the parser set none
        # [opensrm-hyfe].
        for key in ("good_query", "total_query", "bad_query"):
            query = getattr(slo, key)
            if query:
                slo_dict[key] = query
        if slo.description:
            slo_dict["description"] = slo.description
        result["slos"].append(slo_dict)

    # Judgment thresholds: error-magnitude bounds live beside slos, not in them
    # (opensrm-l33e). Each item is exactly the v2 spec.judgment_threshold entry,
    # built by nthlayer-common's validated emitter rather than copied field by
    # field here, so serialisation needs no change in core when common adds a
    # field (opensrm-7zpz); the closed OpenAPI item schemas (paths_other.py)
    # and docs/api/openapi.json DO need updating, and
    # test_every_served_manifest_validates_against_openapi_manifest fails
    # until they are. srm/v1 thresholds arrive already lifted to v2.
    result["judgment_thresholds"] = [
        threshold_to_v2_entry(t) for t in m.judgment_thresholds
    ]

    # Dependencies
    result["dependencies"] = [
        _dependency_to_dict(d, m.name, m.source_format) for d in m.dependencies]

    # Contracts
    if m.contracts:
        result["contracts"] = [
            {
                "name": c.name,
                "promise": {
                    "availability": c.promise.availability,
                    "latency_p99": c.promise.latency_p99,
                },
            }
            for c in m.contracts
        ]

    return result
