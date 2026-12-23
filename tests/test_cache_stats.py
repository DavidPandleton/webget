"""Tes `cache_stats()` dan `webget cache stats [--json]`.

Ringkasan direktori cache: jumlah file .json (kecuali strategy_memory.json),
total byte, dan mtime tertua/terbaru sebagai epoch (atau None kalau kosong).
"""

from __future__ import annotations

import json
import os

import pytest

from webget import cache


@pytest.fixture
def cache_dir(tmp_path, monkeypatch):
    """Arahkan cache ke tmp_path lewat shim `webget_cli.CACHE_DIR`."""
    import webget_cli

    d = tmp_path / "cache"
    d.mkdir()
    monkeypatch.setattr(webget_cli, "CACHE_DIR", str(d))
    return d


def _put(cache_dir, i):
    cache.cache_put(
        url=f"https://x.test/{i}",
        cookies=None,
        headers=None,
        max_chars=1000,
        data={"markdown": f"isi {i}", "status": "success"},
    )


def test_cache_stats_dir_kosong(cache_dir):
    stats = cache.cache_stats()
    assert stats == {
        "entries": 0,
        "bytes": 0,
        "oldest": None,
        "newest": None,
        "dir": str(cache_dir),
    }


def test_cache_stats_dua_entry(cache_dir):
    _put(cache_dir, 1)
    _put(cache_dir, 2)
    stats = cache.cache_stats()
    assert stats["entries"] == 2
    assert stats["bytes"] > 0
    assert stats["dir"] == str(cache_dir)
    assert stats["oldest"] is not None and stats["newest"] is not None
    assert stats["oldest"] <= stats["newest"]


def test_cache_stats_strategy_memory_tidak_dihitung(cache_dir):
    _put(cache_dir, 1)
    # File non-JSON dan strategy_memory.json harus diabaikan.
    (cache_dir / "strategy_memory.json").write_text("{}")
    (cache_dir / "notes.txt").write_text("bukan cache")
    stats = cache.cache_stats()
    assert stats["entries"] == 1
    assert stats["bytes"] == os.path.getsize(
        os.path.join(str(cache_dir), next(n for n in os.listdir(str(cache_dir)) if n.endswith(".json") and n != "strategy_memory.json"))
    )


def test_cli_cache_stats_json(cache_dir, capsys):
    from webget import cli

    _put(cache_dir, 1)
    cli.cmd_cache_stats(json_out=True)
    out = capsys.readouterr().out
    payload = json.loads(out)  # harus JSON valid
    assert payload["entries"] == 1
    assert payload["dir"] == str(cache_dir)
    assert payload["oldest"] is not None
