"""FastMCP entry point for kr-dart-mcp.

Four tools cover the questions an agent asks about a Korean listed company: who it is,
what it filed, how it is doing financially and who owns it. Every failure becomes an
``{"error": ..., "source": "opendart"}`` envelope so the agent can read it, fix the query
and try again without the MCP session dying.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

try:  # MCP Python SDK 2.x
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:  # MCP Python SDK 1.x
    from mcp.server.fastmcp import FastMCP  # type: ignore[no-redef]

from pydantic import Field

from . import client

INSTRUCTIONS = """\
Use this server for questions about Korean listed companies (KOSPI, KOSDAQ, KONEX).

- search_company to turn a company name, 6-digit ticker or 8-digit DART code into a DART
  corporation code. Do this first when you only have a name.
- list_disclosures for recent filings (periodic reports, major events, ownership changes).
- get_financial_summary for headline annual/quarterly figures in KRW.
- get_major_shareholders for the largest shareholder and related parties.

Amounts are KRW as integers; dates are YYYY-MM-DD. An API key (DART_API_KEY) is required
and every tool explains what to do when it is missing. Always cite the filing number
(rcept_no) or the DART viewer URL when you report a fact.

Note: OpenDART only covers companies that must file with DART; private companies appear in
search but have few filings.
"""

mcp = FastMCP("kr-dart-mcp", instructions=INSTRUCTIONS)

_HINT = (
    "Issue a free OpenDART key at https://opendart.fss.or.kr (오픈API > 인증키 신청) "
    "and start the server with DART_API_KEY=<40-character key>."
)


def _failure(exc: Exception) -> dict[str, Any]:
    body: dict[str, Any] = {"error": str(exc) or type(exc).__name__, "source": "opendart"}
    if isinstance(exc, client.MissingKey):
        body["hint"] = _HINT
    elif isinstance(exc, ValueError):
        body["hint"] = "Check the argument format and try again."
    return body


@mcp.tool()
def search_company(
    query: Annotated[
        str,
        Field(
            description=(
                "Company name in Korean or English (e.g. '삼성전자'), 6-digit ticker "
                "(e.g. '005930') or 8-digit DART code (e.g. '00126380')."
            )
        ),
    ],
    limit: Annotated[int, Field(ge=1, le=20, description="Maximum matches to return.")] = 5,
) -> dict[str, Any]:
    """Find a company and return its DART corporation code, ticker and official names.

    Works offline after the corporation table has been cached once. Use the returned
    corp_code with the other tools; they also accept the ticker directly.
    """
    try:
        return client.search_company(query, limit=limit)
    except Exception as exc:  # noqa: BLE001 - reported to the agent
        return _failure(exc)


@mcp.tool()
def list_disclosures(
    company: Annotated[
        str,
        Field(description="Company name, 6-digit ticker or 8-digit DART code."),
    ],
    days: Annotated[
        int, Field(ge=1, le=365, description="Look back this many days from today.")
    ] = 30,
    disclosure_type: Annotated[
        Literal[
            "periodic",
            "major",
            "issuance",
            "ownership",
            "other",
            "audit",
            "fund",
            "asset-backed",
            "exchange",
            "ftc",
        ]
        | None,
        Field(
            description=(
                "Filter by filing type: periodic (정기공시, A), major (주요사항보고, B), "
                "issuance (발행공시, C), ownership (지분공시, D), other (기타공시, E), "
                "audit (외부감사, F), fund (G), asset-backed (H), exchange (거래소, I), "
                "ftc (공정위, J). Omit for all types."
            )
        ),
    ] = None,
    limit: Annotated[int, Field(ge=1, le=100, description="Filings to return.")] = 10,
) -> dict[str, Any]:
    """List recent DART filings for one company, newest first.

    Each item carries the receipt date, report title, filer, receipt number and a
    dart.fss.or.kr viewer URL. Use it to find the latest 사업보고서, 유상증자, 최대주주 변경
    or any other event before answering questions about company news.
    """
    try:
        return client.list_disclosures(
            company, days=days, disclosure_type=disclosure_type, limit=limit
        )
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


@mcp.tool()
def get_financial_summary(
    company: Annotated[
        str,
        Field(description="Company name, 6-digit ticker or 8-digit DART code."),
    ],
    year: Annotated[
        int,
        Field(ge=2015, le=2035, description="Fiscal year of the report (OpenDART covers 2015+)."),
    ],
    report: Annotated[
        Literal["annual", "half", "q1", "q3"],
        Field(description="annual (사업보고서), half (반기), q1 (1분기) or q3 (3분기)."),
    ] = "annual",
    consolidated: Annotated[
        bool,
        Field(description="Prefer consolidated (CFS) statements over separate (OFS)."),
    ] = True,
) -> dict[str, Any]:
    """Headline accounts for one fiscal period: revenue, operating profit, net income,
    total assets, liabilities, equity and cash.

    Amounts are KRW integers with the previous period alongside. When the preferred
    statement type is not filed the other one is used and `fallback` says so. For the full
    account list, call list_disclosures and open the filing — this tool is deliberately
    compact.
    """
    try:
        return client.get_financial_summary(
            company, year=year, report=report, consolidated=consolidated
        )
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


@mcp.tool()
def get_major_shareholders(
    company: Annotated[
        str,
        Field(description="Company name, 6-digit ticker or 8-digit DART code."),
    ],
    year: Annotated[int, Field(ge=2015, le=2035, description="Fiscal year of the report.")],
    report: Annotated[
        Literal["annual", "half", "q1", "q3"],
        Field(description="Report that carries the ownership table; annual is the usual one."),
    ] = "annual",
    limit: Annotated[int, Field(ge=1, le=100, description="Shareholders to return.")] = 20,
) -> dict[str, Any]:
    """Largest shareholder and related parties: shares and stake at the start and end of
    the period, sorted by closing stake.

    Use it for ownership structure, control changes and stake movement questions.
    """
    try:
        return client.get_major_shareholders(company, year=year, report=report, limit=limit)
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


def main() -> None:
    """Run the server over stdio (the transport MCP clients launch)."""
    mcp.run()


if __name__ == "__main__":
    main()
