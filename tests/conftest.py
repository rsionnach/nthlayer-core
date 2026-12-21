"""Suite-wide fixtures."""

from __future__ import annotations

import pytest

from nthlayer_core.auth import set_auth


@pytest.fixture(autouse=True)
def _auth_from_a_clean_environment(monkeypatch):
    """Every test starts with no tokens file and no installed auth config.

    Without this, a NTHLAYER_CORE_TOKENS_FILE in the developer's shell would
    put the whole suite in token mode, and a config installed by one test
    would leak into the next [opensrm-xgm4].
    """
    monkeypatch.delenv("NTHLAYER_CORE_TOKENS_FILE", raising=False)
    set_auth(None)
    yield
    set_auth(None)
