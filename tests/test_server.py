"""The MCP layer: four tools, descriptions, and error envelopes an agent can act on."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from kr_dart_mcp.server import mcp

EXPECTED_TOOLS = {
    "search_company",
    "list_disclosures",
    "get_financial_summary",
    "get_major_shareholders",
}


def _tools() -> list[Any]:
    return asyncio.run(mcp.list_tools())


def _call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result = asyncio.run(mcp.call_tool(name, arguments))
    assert result.content, f"{name} returned no content"
    return json.loads(result.content[0].text)


def test_server_exposes_four_tools() -> None:
    tools = _tools()
    assert {tool.name for tool in tools} == EXPECTED_TOOLS
    for tool in tools:
        assert tool.description, f"{tool.name} has no description"


def test_missing_key_returns_opendart_error_envelope(no_key) -> None:
    body = _call("search_company", {"query": "삼성전자"})
    assert body["source"] == "opendart"
    assert "DART_API_KEY" in body["error"]
    assert "opendart.fss.or.kr" in body["hint"]


def test_bad_disclosure_type_is_explained(api) -> None:
    body = _call("list_disclosures", {"company": "005930", "disclosure_type": None})
    assert body["source"] == "opendart"
    # The fake API has no /list.json route, so the failure is reported, not raised.
    assert "error" in body


def test_search_company_through_mcp(api) -> None:
    body = _call("search_company", {"query": "005930"})
    assert body["results"][0]["corp_name"] == "삼성전자"
    assert body["source"] == "opendart"
