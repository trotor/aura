"""Testit Overture Maps -harvesterille."""

import json
import sqlite3

import httpx
import pytest

from aura.database import init_db
from aura.harvesters.overture import FALLBACK_RELEASE, OvertureHarvester


def _memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    init_db(conn)
    return conn


def _harvester() -> OvertureHarvester:
    return OvertureHarvester(conn=_memory_db())


class TestConfig:
    """Konfiguraation rakenne."""

    def test_formats(self):
        """Data on GeoParquetia, tiedostoluettelo JSONia."""
        h = _harvester()
        for cfg in h.datasets_config:
            assert [r["format"] for r in cfg["resources"]] == ["GeoParquet", "JSON"]

    def test_two_resources_per_theme(self):
        """Jokaisella teemalla on 2 resurssia (S3 + STAC-luettelo)."""
        h = _harvester()
        for cfg in h.datasets_config:
            assert len(cfg["resources"]) == 2
            assert cfg["resources"][0]["url"].startswith("s3://")
            assert cfg["resources"][1]["url"].startswith("https://")

    def test_odbl_license(self):
        """Kaikki datasetit käyttävät ODbL-lisenssiä."""
        h = _harvester()
        for cfg in h.datasets_config:
            assert cfg["license_title"] == "ODbL"


def _stub(monkeypatch, handler) -> OvertureHarvester:
    h = _harvester()
    h.request_delay = 0
    h.max_retries = 1
    monkeypatch.setattr("aura.harvesters.base.DEFAULT_RETRY_BASE_DELAY", 0)
    monkeypatch.setattr(
        h, "_make_client",
        lambda timeout=30.0: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return h


def _stored(h: OvertureHarvester) -> str:
    rows = h.conn.execute("SELECT url FROM resources").fetchall()
    rows += h.conn.execute("SELECT notes_fi FROM datasets").fetchall()
    return json.dumps([row[0] for row in rows])


class TestHarvest:
    """harvest()-metodin kokonaistoiminta."""

    @pytest.mark.asyncio
    async def test_uses_latest_release(self, monkeypatch):
        """Osoitteet ja DuckDB-esimerkit osoittavat luettelon uusimpaan julkaisuun."""
        h = _stub(monkeypatch, lambda request: httpx.Response(200, json={"latest": "2027-03-17.0"}))
        assert await h.harvest() == 6
        stored = _stored(h)
        assert stored.count("release/2027-03-17.0/theme=") == 12  # 6 osoitetta + 6 esimerkkiä
        assert stored.count("stac.overturemaps.org/2027-03-17.0/") == 6
        assert "%RELEASE%" not in stored
        assert "source.coop" not in stored

    @pytest.mark.asyncio
    @pytest.mark.parametrize("response", [
        httpx.Response(404),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json=["lista"]),
        httpx.Response(200, json={"latest": "../../muualle"}),
        httpx.Response(200, json={}),
    ])
    async def test_falls_back_when_catalog_is_unusable(self, monkeypatch, response):
        h = _stub(monkeypatch, lambda request: response)
        assert await h.harvest() == 6
        assert f"release/{FALLBACK_RELEASE}/theme=" in _stored(h)
