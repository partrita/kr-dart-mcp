"""Thin client for the OpenDART (금융감독원 전자공시) OpenAPI.

Every function returns plain JSON-serialisable data with the fields an agent actually needs:
amounts as integers, dates as ``YYYY-MM-DD``, empty fields removed. Network, key and
upstream-status problems are raised as :class:`DartError` and turned into an
``{"error": ..., "source": "opendart"}`` envelope by ``server.py``.

The corporation-code table (``corpCode.xml``) is distributed as a ZIP file and is cached
locally so repeated calls do not re-download ~120,000 rows.
"""

from __future__ import annotations

import io
import json
import os
import re
import time
import zipfile
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import httpx

API_ROOT = "https://opendart.fss.or.kr/api"
DART_VIEWER = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo="
USER_AGENT = "kr-dart-mcp/0.1 (+https://github.com/partrita/kr-dart-mcp)"

REPORT_CODES = {
    "annual": "11011",  # 사업보고서
    "half": "11012",  # 반기보고서
    "q1": "11013",  # 1분기보고서
    "q3": "11014",  # 3분기보고서
}
REPORT_LABELS = {
    "11011": "annual",
    "11012": "half",
    "11013": "q1",
    "11014": "q3",
}

# pblntf_ty: 공시유형 (OpenDART 개발가이드 > 공시정보 > 공시검색)
DISCLOSURE_TYPES = {
    "periodic": "A",  # 정기공시
    "major": "B",  # 주요사항보고
    "issuance": "C",  # 발행공시
    "ownership": "D",  # 지분공시
    "other": "E",  # 기타공시
    "audit": "F",  # 외부감사관련
    "fund": "G",  # 펀드공시
    "asset-backed": "H",  # 자산유동화
    "exchange": "I",  # 거래소공시
    "ftc": "J",  # 공정위공시
}
_TYPE_CODES = {code: name for name, code in DISCLOSURE_TYPES.items()}

# Headline accounts, matched by XBRL standard account id first and Korean name second.
# Account names change between years (삼성전자 "매출액" vs "영업수익"), the ids do not.
HEADLINE_ACCOUNTS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("ifrs-full_Revenue",), ("매출액", "영업수익", "수익(매출액)")),
    (("ifrs-full_OperatingIncomeLoss",), ("영업이익", "영업이익(손실)")),
    (("ifrs-full_ProfitLoss",), ("당기순이익", "당기순이익(손실)", "분기순이익")),
    (("ifrs-full_Assets",), ("자산총계",)),
    (("ifrs-full_Liabilities",), ("부채총계",)),
    (("ifrs-full_Equity",), ("자본총계",)),
    (("ifrs-full_CashAndCashEquivalents",), ("현금및현금성자산",)),
)

_EMPTY_STATUS = "013"  # 조회된 데이터가 없습니다
_CORP_CACHE_TTL_SECONDS = 7 * 24 * 3600
_CORP_CACHE_VERSION = 2


class DartError(RuntimeError):
    """An OpenDART call failed or returned an error status."""

    def __init__(self, message: str, *, status: str | None = None) -> None:
        super().__init__(message)
        self.status = status


class MissingKey(DartError):
    """DART_API_KEY is not configured and no cached corporation table exists."""


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def api_key() -> str | None:
    key = os.getenv("DART_API_KEY", "").strip()
    return key or None


def _timeout() -> float:
    try:
        return float(os.getenv("DART_MCP_TIMEOUT", "20"))
    except ValueError:
        return 20.0


def cache_dir() -> Path:
    override = os.getenv("DART_MCP_CACHE_DIR", "").strip()
    root = Path(override) if override else Path.home() / ".cache" / "kr-dart-mcp"
    return root


# ---------------------------------------------------------------------------
# HTTP layer
# ---------------------------------------------------------------------------


def _http_get(path: str, params: dict[str, Any]) -> bytes:
    """GET an OpenDART endpoint and return the raw body.

    The API key travels in the query string, so it is never echoed back in an error
    message: only the endpoint path, HTTP status and exception type are reported.
    """
    key = api_key()
    if key is None:
        raise MissingKey(
            "DART_API_KEY is not set. Issue a free key at https://opendart.fss.or.kr "
            "(오픈API > 인증키 신청) and set DART_API_KEY before starting the server."
        )
    query = {"crtfc_key": key, **params}
    try:
        with httpx.Client(
            timeout=_timeout(),
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        ) as client:
            response = client.get(f"{API_ROOT}{path}", params=query)
    except httpx.HTTPError as exc:
        raise DartError(f"OpenDART {path} request failed: {type(exc).__name__}") from None
    if response.status_code != 200:
        raise DartError(f"OpenDART {path} returned HTTP {response.status_code}")
    return response.content


def _status_of(payload: Any) -> tuple[str, str]:
    if isinstance(payload, dict):
        return str(payload.get("status", "")), str(payload.get("message", "")).strip()
    return "", ""


def _fetch_json(path: str, params: dict[str, Any]) -> dict[str, Any]:
    body = _http_get(path, params)
    try:
        payload = json.loads(body)
    except ValueError:
        raise DartError(
            f"OpenDART {path} returned a non-JSON body (first bytes: {body[:60]!r})"
        ) from None
    status, message = _status_of(payload)
    if status == "000":
        return payload
    if status == _EMPTY_STATUS:
        # Not an error: the key is valid, the company simply has no data for the period.
        return {"status": status, "message": message, "list": []}
    if status == "010":
        raise DartError(
            "OpenDART rejected the API key (status 010: 등록되지 않은 인증키입니다). "
            "Check DART_API_KEY."
        )
    raise DartError(f"OpenDART {path} status {status or '?'}: {message or 'unknown error'}")


# ---------------------------------------------------------------------------
# Small normalisers
# ---------------------------------------------------------------------------


def as_amount(value: Any) -> int | None:
    """Parse a DART amount such as ``"508,157,148"`` or ``"-"`` into an int."""
    if value is None:
        return None
    text = str(value).strip().replace(",", "").replace(" ", "")
    if text in {"", "-", "－", "N/A"}:
        return None
    try:
        return int(text)
    except ValueError:
        try:
            number = float(text)
        except ValueError:
            return None
        return int(number) if number.is_integer() else round(number, 4)


def as_pct(value: Any) -> float | None:
    number = as_amount(value)
    return None if number is None else round(float(number), 2)


def as_date(value: Any) -> str | None:
    """``20260310`` → ``2026-03-10``; already-formatted values pass through."""
    text = str(value or "").strip()
    if re.fullmatch(r"\d{8}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text or None


def trim(text: Any, limit: int = 200) -> str | None:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    if not value:
        return None
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _compact(**fields: Any) -> dict[str, Any]:
    """Drop ``None`` values so responses do not carry empty keys."""
    return {key: value for key, value in fields.items() if value is not None}


def _clip(items: list[Any], limit: int) -> tuple[list[Any], int]:
    if limit <= 0 or len(items) <= limit:
        return items, 0
    return items[:limit], len(items) - limit


# ---------------------------------------------------------------------------
# Corporation codes
# ---------------------------------------------------------------------------


def _text(node: ElementTree.Element, tag: str) -> str:
    return (node.findtext(tag) or "").strip()


def _name_key(name: str) -> str:
    """Fold a company name for whitespace/suffix-insensitive matching."""
    value = name.casefold()
    for token in ("(주)", "㈜", "주식회사", "(유)", "유한회사"):
        value = value.replace(token, "")
    return re.sub(r"[\s\-.,·]+", "", value)


def parse_corp_codes(raw: bytes) -> list[tuple[str, str, str, str, str]]:
    """Parse the ``corpCode.xml`` ZIP into ``(corp_code, name, eng, stock, name_key)``."""
    if not raw.startswith(b"PK"):
        try:
            root = ElementTree.fromstring(raw)
            status, message = _status_of(
                {"status": root.findtext("status"), "message": root.findtext("message")}
            )
        except ElementTree.ParseError:
            raise DartError("corpCode.xml response was neither a ZIP nor XML") from None
        raise DartError(f"corpCode.xml status {status or '?'}: {message or 'unknown error'}")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = [n for n in archive.namelist() if n.upper().endswith("CORPCODE.XML")]
            if not names:
                raise DartError("corpCode.xml ZIP does not contain CORPCODE.xml")
            payload = archive.read(names[0])
    except zipfile.BadZipFile:
        raise DartError("corpCode.xml response was not a valid ZIP") from None

    root = ElementTree.fromstring(payload)
    rows: list[tuple[str, str, str, str, str]] = []
    for node in root.findall("list"):
        corp_code = _text(node, "corp_code")
        name = _text(node, "corp_name")
        if not corp_code or not name:
            continue
        rows.append(
            (
                corp_code,
                name,
                _text(node, "corp_eng_name"),
                _text(node, "stock_code").upper(),
                _name_key(name),
            )
        )
    if not rows:
        raise DartError("corpCode.xml contained no corporations")
    return rows


def _cache_file() -> Path:
    return cache_dir() / f"corpCodes.v{_CORP_CACHE_VERSION}.zip"


def _fresh(path: Path) -> bool:
    try:
        return time.time() - path.stat().st_mtime < _CORP_CACHE_TTL_SECONDS
    except OSError:
        return False


def _download_corp_codes(path: Path) -> list[tuple[str, str, str, str, str]]:
    raw = _http_get("/corpCode.xml", {})
    rows = parse_corp_codes(raw)  # validates the ZIP / reports the upstream status
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(raw)
        tmp.replace(path)
    except OSError:
        pass  # A read-only cache directory is not fatal; keep the rows in memory.
    return rows


@lru_cache(maxsize=1)
def _corp_rows() -> tuple[tuple[str, str, str, str, str], ...]:
    path = _cache_file()
    if path.exists():
        raw = path.read_bytes()
        if _fresh(path):
            return tuple(parse_corp_codes(raw))
        if api_key() is None:
            return tuple(parse_corp_codes(raw))  # stale but usable; refresh needs a key
    if api_key() is None:
        raise MissingKey(
            "The DART corporation table is not cached yet and DART_API_KEY is not set. "
            "Set DART_API_KEY once to download corpCode.xml (~120,000 companies, cached for "
            "7 days), or set DART_MCP_CACHE_DIR to an existing cache."
        )
    return tuple(_download_corp_codes(path))


def clear_cache() -> None:
    """Drop the in-process corporation table (used by tests and long-lived servers)."""
    _corp_rows.cache_clear()


def _lookup(query: str, limit: int) -> list[tuple[str, str, str, str, str]]:
    needle = query.strip()
    if not needle:
        raise ValueError("query must not be empty")
    key = _name_key(needle)
    upper = needle.upper()
    rows = _corp_rows()

    ranked: list[tuple[int, tuple[str, str, str, str, str]]] = []
    for row in rows:
        corp_code, name, _eng, stock, name_key = row
        if upper in {stock, corp_code}:
            rank = 0
        elif name_key == key:
            rank = 1
        elif key and name_key.startswith(key):
            rank = 2
        elif key and key in name_key:
            rank = 3
        else:
            rank = 4
        if rank < 4:
            ranked.append((rank, row))
    ranked.sort(key=lambda item: (item[0], not item[1][3], len(item[1][1])))
    return [row for _rank, row in ranked[:limit]]


def search_company(query: str, limit: int = 5) -> dict[str, Any]:
    """Resolve a company name, 6-digit ticker or 8-digit DART code to a DART code."""
    rows = _lookup(query, limit)
    results = [
        _compact(
            corp_code=corp_code,
            corp_name=name,
            corp_eng_name=eng or None,
            stock_code=stock or None,
        )
        for corp_code, name, eng, stock, _key in rows
    ]
    return _compact(
        query=query.strip(),
        source="opendart",
        count=len(results),
        results=results,
        hint=None if results else "No match. Try the exact Korean name or the 6-digit ticker.",
    )


def resolve_corp_code(value: str) -> str:
    """Accept a DART code or a ticker and return the 8-digit DART code."""
    text = value.strip()
    if re.fullmatch(r"\d{8}", text):
        return text
    matches = _lookup(text, 1)
    if not matches:
        raise DartError(f"Unknown company: {value!r}. Use search_company first.")
    return matches[0][0]


# ---------------------------------------------------------------------------
# Disclosures
# ---------------------------------------------------------------------------


def _type_code(disclosure_type: str | None) -> str | None:
    if not disclosure_type:
        return None
    value = disclosure_type.strip()
    if value in DISCLOSURE_TYPES:
        return DISCLOSURE_TYPES[value]
    if len(value) == 1 and value.upper() in _TYPE_CODES:
        return value.upper()
    raise ValueError(
        f"Unknown disclosure_type {disclosure_type!r}; use one of "
        f"{', '.join(sorted(DISCLOSURE_TYPES))} or a raw code A-J."
    )


def _window(days: int, end: date | None) -> tuple[str, str]:
    last = end or date.today()
    first = last - timedelta(days=max(days, 0))
    return first.strftime("%Y%m%d"), last.strftime("%Y%m%d")


def list_disclosures(
    corp_code: str,
    *,
    days: int = 30,
    disclosure_type: str | None = None,
    limit: int = 10,
    end: date | None = None,
) -> dict[str, Any]:
    """Recent filings for one company, newest first."""
    code = resolve_corp_code(corp_code)
    bgn_de, end_de = _window(days, end)
    params: dict[str, Any] = {
        "corp_code": code,
        "bgn_de": bgn_de,
        "end_de": end_de,
        "page_no": 1,
        "page_count": min(max(limit, 1), 100),
        "sort": "date",
        "sort_mth": "desc",
    }
    type_code = _type_code(disclosure_type)
    if type_code:
        params["pblntf_ty"] = type_code
    payload = _fetch_json("/list.json", params)

    rows = payload.get("list") or []
    items = [
        _compact(
            date=as_date(row.get("rcept_dt")),
            report=trim(row.get("report_nm"), 160),
            filer=trim(row.get("flr_nm"), 60),
            rcept_no=trim(row.get("rcept_no"), 20),
            url=DART_VIEWER + str(row.get("rcept_no", "")),
            note=trim(row.get("rm"), 20),
        )
        for row in rows
    ]
    items, omitted = _clip(items, limit)
    return _compact(
        corp_code=code,
        source="opendart",
        period=f"{as_date(bgn_de)}..{as_date(end_de)}",
        disclosure_type=type_code,
        total_count=int(payload.get("total_count") or len(items) + omitted),
        count=len(items),
        omitted=omitted,
        disclosures=items,
    )


# ---------------------------------------------------------------------------
# Financial statements
# ---------------------------------------------------------------------------


def _report_code(report: str) -> str:
    value = report.strip().lower()
    if value in REPORT_CODES:
        return REPORT_CODES[value]
    if value in REPORT_LABELS:
        return value
    raise ValueError(f"Unknown report {report!r}; use one of {', '.join(REPORT_CODES)}.")


def _pick_accounts(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    picked: list[dict[str, Any]] = []
    for ids, names in HEADLINE_ACCOUNTS:
        match = None
        for row in rows:
            if row.get("account_id") in ids:
                match = row
                break
        if match is None:
            for row in rows:
                if trim(row.get("account_nm"), 40) in names and row.get("sj_div") != "SCE":
                    match = row
                    break
        if match is None:
            continue
        picked.append(
            _compact(
                account=trim(match.get("account_nm"), 40),
                current=as_amount(match.get("thstrm_amount")),
                previous=as_amount(match.get("frmtrm_amount")),
                unit=match.get("currency") or None,
                statement=match.get("sj_nm") or None,
            )
        )
    return picked


def get_financial_summary(
    corp_code: str,
    *,
    year: int,
    report: str = "annual",
    consolidated: bool = True,
) -> dict[str, Any]:
    """Headline accounts (revenue, operating profit, net income, assets, equity, cash)."""
    code = resolve_corp_code(corp_code)
    reprt = _report_code(report)
    fiscal_year = int(year)
    order = ["CFS", "OFS"] if consolidated else ["OFS", "CFS"]
    payload: dict[str, Any] = {}
    used = order[0]
    for fs_div in order:
        payload = _fetch_json(
            "/fnlttSinglAcntAll.json",
            {
                "corp_code": code,
                "bsns_year": str(fiscal_year),
                "reprt_code": reprt,
                "fs_div": fs_div,
            },
        )
        used = fs_div
        if payload.get("list"):
            break
    rows = payload.get("list") or []
    accounts = _pick_accounts(rows)
    result: dict[str, Any] = {
        "corp_code": code,
        "source": "opendart",
        "year": fiscal_year,
        "report": REPORT_LABELS.get(reprt, reprt),
        "fs_div": used,
        "account_count": len(rows),
        "accounts": accounts,
    }
    if used != order[0]:
        result["fallback"] = f"No {order[0]} statements; used {used} instead."
    if rows and not accounts:
        result["hint"] = "Accounts found but none of the headline items matched; try another year."
    if not rows:
        result["hint"] = "OpenDART has no statement data for this company, year and report."
    return result


# ---------------------------------------------------------------------------
# Major shareholders
# ---------------------------------------------------------------------------


def get_major_shareholders(
    corp_code: str,
    *,
    year: int,
    report: str = "annual",
    limit: int = 20,
) -> dict[str, Any]:
    """Largest shareholder and related parties with start/end shares and stakes."""
    code = resolve_corp_code(corp_code)
    reprt = _report_code(report)
    payload = _fetch_json(
        "/hyslrSttus.json",
        {"corp_code": code, "bsns_year": str(year), "reprt_code": reprt},
    )
    rows = payload.get("list") or []
    holders = [
        _compact(
            name=trim(row.get("nm"), 60),
            relation=trim(row.get("relate"), 40),
            stock_kind=trim(row.get("stock_knd"), 20),
            shares_start=as_amount(row.get("bsis_posesn_stock_co")),
            pct_start=as_pct(row.get("bsis_posesn_stock_qota_rt")),
            shares_end=as_amount(row.get("trmend_posesn_stock_co")),
            pct_end=as_pct(row.get("trmend_posesn_stock_qota_rt")),
            note=trim(row.get("rm"), 60),
        )
        for row in rows
    ]
    holders.sort(key=lambda item: item.get("pct_end") or 0.0, reverse=True)
    holders, omitted = _clip(holders, limit)
    period_end = next((as_date(row.get("stlm_dt")) for row in rows if row.get("stlm_dt")), None)
    return {
        "corp_code": code,
        "source": "opendart",
        "year": year,
        "report": REPORT_LABELS.get(reprt, reprt),
        "period_end": period_end,
        "count": len(holders),
        "omitted": omitted,
        "shareholders": holders,
    }
