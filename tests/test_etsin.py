"""Testit Fairdata Etsin -harvesterille (Metax v3)."""

import sqlite3
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from aura.database import init_db
from aura.harvesters import HARVESTERS
from aura.harvesters.etsin import API_URL, OPEN_ACCESS, EtsinHarvester


def _memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    init_db(conn)
    return conn


def _record(**over: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": "abc-123",
        "state": "published",
        "persistent_identifier": "doi:10.23729/fd-1",
        "title": {"fi": "Ahvenen poikasnäytteet", "en": "Perch larvae samples"},
        "description": {"fi": "Näytteet rannikon laguuneista.", "en": "Samples."},
        "access_rights": {
            "access_type": {"url": OPEN_ACCESS},
            "license": [{
                "url": "http://uri.suomi.fi/codelist/fairdata/license/code/CC-BY-4.0",
                "pref_label": {"fi": "Creative Commons Nimeä 4.0 (CC BY 4.0)"},
            }],
        },
        "actors": [
            {"roles": ["creator"], "person": {"name": "Matti Meikäläinen"},
             "organization": {"url": "x/code/4100010",
                              "pref_label": {"fi": "Luonnonvarakeskus"}}},
            {"roles": ["publisher"],
             "organization": {"url": "x/code/10122-6130",
                              "pref_label": {"fi": "Tietoarkisto"},
                              "parent": {"url": "x/code/10122",
                                         "pref_label": {"fi": "Tampereen yliopisto"}}}},
        ],
        "keyword": ["ahven", "laguuni"],
        "theme": [{"pref_label": {"fi": "kalat", "en": "fish"}}],
        "field_of_science": [],
        "spatial": [{"geographic_name": "Suomen rannikko"}],
        "remote_resources": [],
        "modified": "2026-12-17T10:00:00Z",
        "issued": "2026-12-17",
    }
    record.update(over)
    return record


class TestConfig:
    def test_registered(self):
        assert HARVESTERS["etsin"] is EtsinHarvester


class TestRecord:
    def test_maps_fields(self):
        ds = EtsinHarvester(conn=_memory_db())._record_to_dataset(_record())
        assert ds is not None
        assert ds.id == "etsin-abc-123"
        assert ds.source == "etsin"
        assert ds.title_fi == "Ahvenen poikasnäytteet"
        assert ds.title_en == "Perch larvae samples"
        assert ds.license_id == "cc-by-4.0"
        assert ds.geographical_coverage == ["Suomen rannikko"]
        assert "kalat" in ds.keywords_fi and "ahven" in ds.keywords_fi
        assert "fish" in ds.keywords_en

    def test_publisher_is_top_organization(self):
        """Tietoarkisto on Tampereen yliopiston yksikkö: julkaisija on yliopisto."""
        ds = EtsinHarvester(conn=_memory_db())._record_to_dataset(_record())
        assert ds is not None
        assert ds.organization_title == "Tampereen yliopisto"
        assert ds.organization_id == "etsin-10122"

    def test_no_person_names_stored(self):
        ds = EtsinHarvester(conn=_memory_db())._record_to_dataset(_record())
        assert ds is not None
        assert "Meikäläinen" not in ds.model_dump_json()

    def test_missing_license_is_not_defaulted(self):
        """Kantaluokan CC BY 4.0 -oletus ei saa koskea lisenssitöntä tietuetta."""
        rec = _record(access_rights={"access_type": {"url": OPEN_ACCESS}, "license": []})
        ds = EtsinHarvester(conn=_memory_db())._record_to_dataset(rec)
        assert ds is not None
        assert ds.license_id == ""

    def test_no_spatial_means_no_coverage(self):
        """Tutkimusaineisto ei välttämättä koske Suomea: ei oletusta "Suomi"."""
        ds = EtsinHarvester(conn=_memory_db())._record_to_dataset(_record(spatial=[]))
        assert ds is not None
        assert ds.geographical_coverage == []

    def test_resources(self):
        rec = _record(remote_resources=[
            {"title": {"en": "data.csv"}, "download_url": "https://example.org/data.csv",
             "file_type": {"pref_label": {"en": "CSV"}}},
        ])
        ds = EtsinHarvester(conn=_memory_db())._record_to_dataset(rec)
        assert ds is not None
        urls = [r.url for r in ds.resources]
        assert urls[0] == "https://etsin.fairdata.fi/dataset/abc-123"
        assert "https://doi.org/10.23729/fd-1" in urls
        assert "https://example.org/data.csv" in urls
        assert ds.num_resources == 3

    def test_untitled_record_is_skipped(self):
        assert EtsinHarvester(conn=_memory_db())._record_to_dataset(_record(title={})) is None


def _run(h: EtsinHarvester, pages: dict[str, Any]) -> Any:
    async def fake_get(url, **_):
        payload = pages[url]
        if isinstance(payload, Exception):
            raise payload
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = payload
        resp.raise_for_status = MagicMock()
        return resp

    client = AsyncMock()
    client.get = AsyncMock(side_effect=fake_get)
    make = patch.object(h, "_make_client")
    return client, make


class TestHarvest:
    @pytest.mark.asyncio
    async def test_follows_next_and_keeps_only_open(self):
        conn = _memory_db()
        h = EtsinHarvester(conn=conn)
        first = f"{API_URL}?limit=100&latest_versions=true"
        second = f"{API_URL}?limit=100&latest_versions=true&offset=100"
        restricted = _record(id="r-1", access_rights={"access_type": {
            "url": "http://uri.suomi.fi/codelist/fairdata/access_type/code/restricted"}})
        pages = {
            first: {"results": [_record(id="a-1"), restricted], "next": second},
            second: {"results": [_record(id="a-2")], "next": None},
        }
        client, make = _run(h, pages)
        with make as m:
            m.return_value.__aenter__ = AsyncMock(return_value=client)
            m.return_value.__aexit__ = AsyncMock(return_value=False)
            assert await h.harvest() == 2
        ids = {r[0] for r in conn.execute("SELECT id FROM datasets WHERE source='etsin'")}
        assert ids == {"etsin-a-1", "etsin-a-2"}

    @pytest.mark.asyncio
    async def test_failed_page_raises(self):
        """Epäonnistunutta sivua ei ohiteta hiljaa (vrt. CKAN-sivujen ohitus)."""
        h = EtsinHarvester(conn=_memory_db())
        h.max_retries = 1
        h.request_delay = 0
        first = f"{API_URL}?limit=100&latest_versions=true"
        client, make = _run(h, {first: httpx.ConnectError("boom")})
        with make as m, pytest.raises(httpx.ConnectError):
            m.return_value.__aenter__ = AsyncMock(return_value=client)
            m.return_value.__aexit__ = AsyncMock(return_value=False)
            with patch("aura.harvesters.base.asyncio.sleep", AsyncMock()):
                await h.harvest()

    @pytest.mark.asyncio
    async def test_organization_filter(self):
        conn = _memory_db()
        h = EtsinHarvester(conn=conn)
        h.organizations = ("luke.fi",)
        url = f"{API_URL}?limit=100&latest_versions=true&metadata_owner__organization=luke.fi"
        client, make = _run(h, {url: {"results": [_record()], "next": None}})
        with make as m:
            m.return_value.__aenter__ = AsyncMock(return_value=client)
            m.return_value.__aexit__ = AsyncMock(return_value=False)
            assert await h.harvest() == 1


class TestPaginationGuard:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("next_url", [
        "https://evil.example/v3/datasets?limit=100",
        f"{API_URL}?limit=100&latest_versions=true",
    ])
    async def test_foreign_or_repeated_next_raises(self, next_url):
        """Vieras isäntä tai jo haettu sivu ei kelpaa ``next``-linkiksi."""
        h = EtsinHarvester(conn=_memory_db())
        first = f"{API_URL}?limit=100&latest_versions=true"
        client, make = _run(h, {first: {"results": [], "next": next_url}})
        with make as m, pytest.raises(RuntimeError, match="sivutuslinkki"):
            m.return_value.__aenter__ = AsyncMock(return_value=client)
            m.return_value.__aexit__ = AsyncMock(return_value=False)
            await h.harvest()
