"""Tes search: href relatif tidak boleh lolos sebagai hasil.

Ditemukan 2026-12-24: ddgs mode auto kadang mengembalikan href relatif
"/go/v1/<token>" (skema redirect mesin pencari yang tidak dinormalisasi
engine-nya; engine yahoo di ddgs cuma menulis ulang link "/RU="). webget
meloloskan href itu apa adanya, jadi 'webget su' mencoba scrape
"/go/v1/..." dan semua hasil berstatus error dengan markdown kosong.

Aturan yang dikunci di sini:
  * href wajib absolut http(s); relatif dibuang.
  * href protocol-relative "//host/path" diperbaiki jadi "https://host/path".
  * engine yang hasilnya habis setelah pembuangan dihitung gagal: failover
    lanjut ke engine lain, dan health ledger mencatat kegagalan.
"""

from __future__ import annotations

from typing import ClassVar

import pytest

import webget  # noqa: F401 - pastikan paket terdaftar sebelum submodul
from webget import health
from webget.search import known_engines, search, search_with_provenance


class FakeDDGS:
    """ddgs palsu: backend -> list baris. Backend tak terdaftar -> []."""

    script: ClassVar[dict] = {}
    calls: ClassVar[list] = []

    def __init__(self, *a, **kw):
        pass

    def text(self, query, max_results=5, **kw):
        backend = kw.get("backend")
        FakeDDGS.calls.append(backend)
        return [dict(r) for r in FakeDDGS.script.get(backend, [])]


@pytest.fixture
def fake(monkeypatch, tmp_path):
    FakeDDGS.script = {}
    FakeDDGS.calls = []
    monkeypatch.setattr("ddgs.DDGS", FakeDDGS)
    monkeypatch.setenv("WEBGET_ENGINE_HEALTH", str(tmp_path / "engine_health.json"))
    return FakeDDGS


class TestHrefRelatif:
    def test_href_relatif_dibuang_hasil_absolut_tetap(self, fake):
        fake.script["brave"] = [
            {"title": "Rel", "href": "/go/v1/AfKEtoken", "body": "x"},
            {"title": "Abs", "href": "https://a.test/page", "body": "y"},
        ]
        out = search("q", engine="brave")
        assert [r["url"] for r in out] == ["https://a.test/page"]

    def test_protocol_relative_diperbaiki(self, fake):
        fake.script["brave"] = [{"title": "P", "href": "//cdn.test/x", "body": ""}]
        out = search("q", engine="brave")
        assert out[0]["url"] == "https://cdn.test/x"

    def test_skema_selain_http_dibuang(self, fake):
        fake.script["brave"] = [
            {"title": "J", "href": "javascript:alert(1)", "body": ""},
            {"title": "A", "href": "https://a.test/", "body": ""},
        ]
        out = search("q", engine="brave")
        assert [r["url"] for r in out] == ["https://a.test/"]

    def test_href_spasi_di_strip(self, fake):
        fake.script["brave"] = [{"title": "S", "href": "  https://a.test/  ", "body": ""}]
        out = search("q", engine="brave")
        assert out[0]["url"] == "https://a.test/"


class TestFailoverSaatSemuaRelatif:
    def test_auto_relatif_semua_failover_ke_engine_bernama(self, fake):
        """Kasus nyata: auto mengembalikan 5 href /go/v1, harus failover."""
        fake.script[None] = [{"title": "Rel", "href": "/go/v1/token", "body": ""}]
        for eng in known_engines():
            fake.script[eng] = [{"title": "OK", "href": f"https://{eng}.test/", "body": ""}]
        out, prov = search_with_provenance("q")
        assert out and out[0]["url"].startswith("https://")
        assert prov["engine"] in known_engines()
        assert prov["requested"] == "auto"
        assert prov["failed_over"] is True

    def test_semua_relatif_kembali_kosong_bukan_url_rusak(self, fake):
        fake.script["brave"] = [{"title": "Rel", "href": "/go/v1/token", "body": ""}]
        out = search("q", engine="brave")
        assert out == []

    def test_ledger_mencatat_gagal_saat_hasil_habis_dibuang(self, fake):
        fake.script["brave"] = [{"title": "Rel", "href": "/go/v1/token", "body": ""}]
        search("q", engine="brave")
        entri = health.load().get("brave")
        assert entri is not None, "engine tidak tercatat sama sekali"
        assert entri["ok"] == 0.0, f"engine dicatat {entri['ok']}, padahal hasilnya habis dibuang"
