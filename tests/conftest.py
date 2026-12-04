"""Shared test fixtures: a fake OpenDART HTTP layer and a corpCode.xml ZIP builder."""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass, field
from typing import Any
from xml.etree.ElementTree import Element, SubElement, tostring

import pytest

from kr_dart_mcp import client


def build_corp_zip(rows: list[tuple[str, str, str, str]]) -> bytes:
    """Build the ZIP that ``corpCode.xml`` actually returns."""
    root = Element("result")
    for corp_code, name, eng_name, stock_code in rows:
        entry = SubElement(root, "list")
        for tag, value in (
            ("corp_code", corp_code),
            ("corp_name", name),
            ("corp_eng_name", eng_name),
            ("stock_code", stock_code),
            ("modify_date", "20260101"),
        ):
            SubElement(entry, tag).text = value
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("CORPCODE.xml", tostring(root, encoding="utf-8"))
    return buffer.getvalue()


CORPS = [
    ("00126380", "삼성전자", "Samsung Electronics Co., Ltd.", "005930"),
    ("00164779", "SK하이닉스", "SK hynix Inc.", "000660"),
    ("00266961", "(주)엔씨소프트", "NCSOFT Corporation", "036570"),
    ("00999999", "한올바이오파마", "Hanall Biopharma Co., Ltd.", "009420"),
]


@dataclass
class FakeAPI:
    """Records requests and serves canned bodies keyed by endpoint path."""

    routes: dict[str, Any] = field(default_factory=dict)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def __call__(self, path: str, params: dict[str, Any]) -> bytes:
        self.calls.append((path, dict(params)))
        if path not in self.routes:
            raise AssertionError(f"unexpected OpenDART call: {path} {params}")
        body = self.routes[path]
        if isinstance(body, bytes):
            return body
        return json.dumps(body, ensure_ascii=False).encode()


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> FakeAPI:
    fake = FakeAPI(routes={"/corpCode.xml": build_corp_zip(CORPS)})
    monkeypatch.setenv("DART_API_KEY", "t" * 40)
    monkeypatch.setenv("DART_MCP_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(client, "_http_get", fake)
    client.clear_cache()
    yield fake
    client.clear_cache()


@pytest.fixture
def no_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    monkeypatch.delenv("DART_API_KEY", raising=False)
    monkeypatch.setenv("DART_MCP_CACHE_DIR", str(tmp_path / "cache"))
    client.clear_cache()
    yield
    client.clear_cache()
