"""Tes --version / -V: satu baris 'webget <versi>' lalu exit 0, tanpa jaringan."""

from __future__ import annotations

import io
import sys
from contextlib import redirect_stdout

import pytest

from webget import cli


def _run(args):
    """Jalankan cli.main() dengan argv tiruan; kembalikan (exit_code, stdout)."""
    old_argv = sys.argv
    buf = io.StringIO()
    try:
        sys.argv = ["webget"] + args
        with redirect_stdout(buf):
            cli.main()
        return 0, buf.getvalue()
    except SystemExit as e:
        return e.code, buf.getvalue()
    finally:
        sys.argv = old_argv


def _expected_version():
    from importlib import metadata

    try:
        return f"webget {metadata.version('webget-cli')}"
    except metadata.PackageNotFoundError:
        return "webget 0.0.0"


class TestVersionFlags:
    @pytest.mark.parametrize("flag", ["--version", "-V"])
    def test_mencetak_satu_baris_lalu_exit_0(self, flag):
        code, keluar = _run([flag])
        assert code == 0
        lines = keluar.splitlines()
        assert len(lines) == 1, f"expected satu baris, dapat {lines!r}"
        assert lines[0] == _expected_version()

    def test_version_tanpa_perintah_tidak_menjalankan_search(self, monkeypatch):
        """--version sendiri tidak boleh jatuh ke jalur s/u (tanpa jaringan)."""
        def _boom(*args, **kwargs):
            raise AssertionError("search/scrape tidak boleh terpanggil")

        monkeypatch.setattr(cli, "search", _boom)
        code, keluar = _run(["--version"])
        assert code == 0
        assert keluar.strip().startswith("webget ")

    def test_tidak_ada_flag_lalu_help(self):
        code, keluar = _run([])
        assert code == 0
        assert "webget - local search" in keluar

    def test_fallback_0000_ketika_metadata_hilang(self, monkeypatch):
        dari_webget = cli._metadata.version
        monkeypatch.setattr(
            cli._metadata,
            "version",
            lambda nama: "0.16.2" if nama == "webget-cli" else dari_webget(nama),
        )
        assert cli._version_string() == "webget 0.16.2"

        # Simulasikan metadata tidak ada -> fallback 0.0.0
        monkeypatch.setattr(
            cli._metadata,
            "version",
            lambda nama: (_ for _ in ()).throw(
                cli._metadata.PackageNotFoundError(nama)
            ),
        )
        assert cli._version_string() == "webget 0.0.0"
