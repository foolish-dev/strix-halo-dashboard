from __future__ import annotations

from pathlib import Path

from halo_dash.config import load_config


def _load(tmp_path: Path, monkeypatch, text: str):
    for name in ("HALO_LITELLM_URL", "HALO_LITELLM_DATABASE_URL", "HALO_LISTEN"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return load_config(path)


def test_empty_litellm_url_turns_the_version_lookup_off(tmp_path: Path, monkeypatch):
    assert _load(tmp_path, monkeypatch, 'litellm_url: ""\n').litellm_url is None
    assert _load(tmp_path, monkeypatch, "litellm_url:\n").litellm_url is None


def test_missing_litellm_url_keeps_the_default(tmp_path: Path, monkeypatch):
    assert _load(tmp_path, monkeypatch, "language: en\n").litellm_url == "http://127.0.0.1:4000"


def test_litellm_url_from_the_file_is_used(tmp_path: Path, monkeypatch):
    config = _load(tmp_path, monkeypatch, 'litellm_url: " http://10.0.0.5:4000 "\n')
    assert config.litellm_url == "http://10.0.0.5:4000"
