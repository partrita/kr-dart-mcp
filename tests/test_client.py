"""Unit tests for the OpenDART client. No network access: the HTTP layer is faked."""

from __future__ import annotations

import datetime as dt

import pytest

from kr_dart_mcp import client
from tests.conftest import build_corp_zip


def test_company_lookup_by_ticker_name_and_code(api) -> None:
    by_ticker = client.search_company("005930")
    assert by_ticker["count"] == 1
    assert by_ticker["results"][0]["corp_name"] == "삼성전자"

    by_name = client.search_company("  삼성 전자 ")
    assert by_name["results"][0]["corp_code"] == "00126380"

    by_code = client.search_company("00164779")
    assert by_code["results"][0]["stock_code"] == "000660"


def test_company_lookup_folds_legal_suffix(api) -> None:
    assert client.search_company("엔씨소프트")["results"][0]["corp_code"] == "00266961"
    assert client.search_company("(주)엔씨소프트")["results"][0]["corp_code"] == "00266961"


def test_company_lookup_ranks_listed_companies_first(api) -> None:
    results = client.search_company("한올", limit=5)["results"]
    assert results[0]["corp_code"] == "00999999"
    assert results[0]["stock_code"] == "009420"


def test_company_lookup_unknown_reports_zero_with_hint(api) -> None:
    body = client.search_company("없는회사이름")
    assert body["count"] == 0
    assert "hint" in body


def test_corp_table_is_cached_after_first_download(api) -> None:
    client.search_company("삼성전자")
    client.clear_cache()
    client.search_company("삼성전자")
    downloads = [path for path, _ in api.calls if path == "/corpCode.xml"]
    assert len(downloads) == 1  # second lookup reads the cached ZIP


def test_missing_key_without_cache_raises_missing_key(no_key) -> None:
    with pytest.raises(client.MissingKey):
        client.search_company("삼성전자")


def test_non_zip_corp_code_body_is_reported(api) -> None:
    api.routes["/corpCode.xml"] = (
        '<?xml version="1.0"?><result><status>010</status>'
        "<message>등록되지 않은 인증키입니다.</message></result>"
    ).encode()
    client.clear_cache()
    with pytest.raises(client.DartError, match="010"):
        client.search_company("삼성전자")


def test_status_010_is_a_key_error(api) -> None:
    api.routes["/list.json"] = {"status": "010", "message": "등록되지 않은 인증키입니다."}
    with pytest.raises(client.DartError, match="DART_API_KEY"):
        client.list_disclosures("삼성전자")


def test_status_013_is_empty_not_an_error(api) -> None:
    api.routes["/hyslrSttus.json"] = {"status": "013", "message": "조회된 데이터가 없습니다."}
    body = client.get_major_shareholders("삼성전자", year=2025)
    assert body["shareholders"] == []
    assert body["count"] == 0


def test_list_disclosures_normalises_rows(api) -> None:
    api.routes["/list.json"] = {
        "status": "000",
        "message": "정상",
        "total_count": 42,
        "list": [
            {
                "corp_cls": "Y",
                "corp_name": "삼성전자",
                "corp_code": "00126380",
                "stock_code": "005930",
                "report_nm": "사업보고서 (2025.12)",
                "rcept_no": "20260310002820",
                "flr_nm": "삼성전자",
                "rcept_dt": "20260310",
                "rm": "",
            },
            {
                "corp_code": "00126380",
                "report_nm": "  주식등의대량보유상황보고서(약식)  ",
                "rcept_no": "20260309000111",
                "flr_nm": "국민연금공단",
                "rcept_dt": "20260309",
                "rm": "유",
            },
        ],
    }
    body = client.list_disclosures(
        "005930", days=30, disclosure_type="periodic", limit=1, end=dt.date(2026, 3, 31)
    )
    assert body["period"] == "2026-03-01..2026-03-31"
    assert body["disclosure_type"] == "A"
    assert body["total_count"] == 42
    assert body["count"] == 1
    assert body["omitted"] == 1
    first = body["disclosures"][0]
    assert first["date"] == "2026-03-10"
    assert first["report"] == "사업보고서 (2025.12)"
    assert first["url"].endswith("20260310002820")
    assert "note" not in first  # empty remark is dropped
    params = next(p for path, p in api.calls if path == "/list.json")
    assert params["pblntf_ty"] == "A"
    assert params["bgn_de"] == "20260301"


def test_unknown_disclosure_type_is_rejected(api) -> None:
    with pytest.raises(ValueError):
        client.list_disclosures("삼성전자", disclosure_type="news")


FINANCIAL_ROWS = [
    {
        "rcept_no": "20260310002820",
        "reprt_code": "11011",
        "bsns_year": "2025",
        "corp_code": "00126380",
        "sj_div": "IS",
        "sj_nm": "손익계산서",
        "account_id": "ifrs-full_Revenue",
        "account_nm": "영업수익",
        "thstrm_amount": "300,870,903,000,000",
        "frmtrm_amount": "258,935,494,000,000",
        "bfefrmtrm_amount": "279,604,799,000,000",
        "currency": "KRW",
    },
    {
        "sj_div": "IS",
        "sj_nm": "손익계산서",
        "account_id": "ifrs-full_OperatingIncomeLoss",
        "account_nm": "영업이익",
        "thstrm_amount": "32,725,961,000,000",
        "frmtrm_amount": "6,566,976,000,000",
        "currency": "KRW",
    },
    {
        "sj_div": "IS",
        "sj_nm": "손익계산서",
        "account_id": "ifrs-full_ProfitLoss",
        "account_nm": "당기순이익",
        "thstrm_amount": "34,451,351,000,000",
        "frmtrm_amount": "15,487,100,000,000",
        "currency": "KRW",
    },
    {
        "sj_div": "BS",
        "sj_nm": "재무상태표",
        "account_id": "-표준계정코드 미사용-",
        "account_nm": "자산총계",
        "thstrm_amount": "514,531,948,000,000",
        "frmtrm_amount": "455,905,980,000,000",
        "currency": "KRW",
    },
    {
        "sj_div": "SCE",
        "sj_nm": "자본변동표",
        "account_id": "-표준계정코드 미사용-",
        "account_nm": "자본총계",
        "thstrm_amount": "1",  # must not win over the balance-sheet row
        "currency": "KRW",
    },
    {
        "sj_div": "BS",
        "sj_nm": "재무상태표",
        "account_id": "ifrs-full_Equity",
        "account_nm": "자본총계",
        "thstrm_amount": "402,192,044,000,000",
        "frmtrm_amount": "360,543,624,000,000",
        "currency": "KRW",
    },
]


def test_financial_summary_picks_headline_accounts(api) -> None:
    api.routes["/fnlttSinglAcntAll.json"] = {"status": "000", "list": FINANCIAL_ROWS}
    body = client.get_financial_summary("005930", year=2025)
    accounts = {item["account"]: item for item in body["accounts"]}
    assert body["fs_div"] == "CFS"
    assert body["report"] == "annual"
    assert body["account_count"] == len(FINANCIAL_ROWS)
    assert accounts["영업수익"]["current"] == 300_870_903_000_000
    assert accounts["영업수익"]["previous"] == 258_935_494_000_000
    assert accounts["영업이익"]["current"] == 32_725_961_000_000
    assert accounts["자산총계"]["current"] == 514_531_948_000_000
    assert accounts["자본총계"]["current"] == 402_192_044_000_000
    assert accounts["자본총계"]["statement"] == "재무상태표"
    assert body["fs_div"] == "CFS"
    params = next(p for path, p in api.calls if path == "/fnlttSinglAcntAll.json")
    assert params["bsns_year"] == "2025"
    assert params["reprt_code"] == "11011"


def test_financial_summary_falls_back_to_separate_statements(api) -> None:
    api.routes["/fnlttSinglAcntAll.json"] = {"status": "013", "list": []}
    body = client.get_financial_summary("00126380", year=2024)
    assert body["accounts"] == []
    assert "fallback" in body
    assert "hint" in body


def test_financial_summary_quarter_maps_to_report_name(api) -> None:
    api.routes["/fnlttSinglAcntAll.json"] = {"status": "000", "list": FINANCIAL_ROWS}
    body = client.get_financial_summary("00126380", year=2025, report="q3")
    assert body["report"] == "q3"
    params = next(p for path, p in api.calls if path == "/fnlttSinglAcntAll.json")
    assert params["reprt_code"] == "11014"


SHAREHOLDER_ROWS = [
    {
        "rcept_no": "20260310002820",
        "corp_cls": "Y",
        "corp_code": "00126380",
        "corp_name": "삼성전자",
        "bsns_year": "2025",
        "reprt_code": "11011",
        "nm": "삼성생명보험",
        "relate": "계열회사",
        "stock_knd": "보통주",
        "bsis_posesn_stock_co": "508,157,148",
        "bsis_posesn_stock_qota_rt": "8.51",
        "trmend_posesn_stock_co": "508,157,148",
        "trmend_posesn_stock_qota_rt": "8.51",
        "rm": "",
        "stlm_dt": "2025-12-31",
    },
    {
        "corp_name": "삼성전자",
        "nm": "이재용",
        "relate": "최대주주 본인",
        "stock_knd": "보통주",
        "bsis_posesn_stock_co": "1,266,991,133",
        "bsis_posesn_stock_qota_rt": "21.22",
        "trmend_posesn_stock_co": "1,266,991,133",
        "trmend_posesn_stock_qota_rt": "21.2",
        "rm": "특별관계자 포함",
        "stlm_dt": "2025-12-31",
    },
]


def test_major_shareholders_are_sorted_and_typed(api) -> None:
    api.routes["/hyslrSttus.json"] = {"status": "000", "list": SHAREHOLDER_ROWS}
    body = client.get_major_shareholders("005930", year=2025, limit=1)
    assert body["period_end"] == "2025-12-31"
    assert body["count"] == 1
    assert body["omitted"] == 1
    top = body["shareholders"][0]
    assert top["name"] == "이재용"
    assert top["pct_end"] == 21.2
    assert top["shares_end"] == 1_266_991_133
    assert top["note"] == "특별관계자 포함"
    params = next(p for path, p in api.calls if path == "/hyslrSttus.json")
    assert params["bsns_year"] == "2025"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1,234", 1234),
        ("-", None),
        ("", None),
        (None, None),
        ("3.5", 3.5),
    ],
)
def test_amount_parsing(raw: object, expected: object) -> None:
    assert client.as_amount(raw) == expected


def test_parse_corp_codes_rejects_unrelated_zip() -> None:
    with pytest.raises(client.DartError):
        client.parse_corp_codes(b"PK\x03\x04broken")
    assert build_corp_zip([])  # the fixture builder still produces a ZIP
