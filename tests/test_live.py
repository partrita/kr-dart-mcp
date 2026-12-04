"""Live OpenDART checks. Skipped unless DART_API_KEY is set, and never run in CI.

    DART_API_KEY=... pytest -m live
"""

from __future__ import annotations

import os

import pytest

from kr_dart_mcp import client

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not os.getenv("DART_API_KEY"), reason="DART_API_KEY is not set"),
]


def test_search_real_company() -> None:
    body = client.search_company("삼성전자")
    assert body["results"], "삼성전자 should be in the DART corporation table"
    assert body["results"][0]["stock_code"] == "005930"


def test_real_disclosures_for_a_recent_window() -> None:
    corp_code = client.resolve_corp_code("005930")
    body = client.list_disclosures(corp_code, days=365, limit=3)
    assert body["corp_code"] == corp_code
    assert isinstance(body["disclosures"], list)
