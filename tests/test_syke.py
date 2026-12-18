"""Testit SYKE-harvesterille (GeoNetworkin hakurajapinta)."""

import sqlite3
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from aura.database import init_db
from aura.harvesters import HARVESTERS
from aura.harvesters.syke import PROTECTED_AREAS_ID, SEARCH_URL, SykeHarvester


def _memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    init_db(conn)
    return conn


def _record(**over: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "uuid": "{99B49F97-D0C6-49D3-9116-1593B9111CBC}",
        "resourceTitleObject": {
            "default": "Pohjavesialueet",
            "langfin": "Pohjavesialueet",
            "langeng": "Groundwater areas",
        },
        "resourceAbstractObject": {"langfin": "Suomen pohjavesialueet."},
        "licenseObject": [
            {"default": "Creative Commons Nimeä 4.0 Kansainvälinen"},
            {"default": "no limitations", "link": "http://inspire.ec.europa.eu/"
             "metadata-codelist/LimitationsOnPublicAccess/noLimitations"},
        ],
        "contact": [{"role": "pointOfContact",
                     "organisationObject": {"langfin": "Suomen ympäristökeskus"}}],
        "contactForResource": [{"role": "owner",
                                "organisationObject": {"langfin": "Metsähallitus"}}],
        "tag": [{"default": "pohjavesi", "langfin": "pohjavesi", "langeng": "groundwater"}],
        "cl_maintenanceAndUpdateFrequency": [{"key": "annually"}],
        "dateStamp": "2026-01-15T22:00:00.000Z",
        "link": [
            {"hash": "h1", "protocol": "",
             "urlObject": {"default": "https://wwwd3.ymparisto.fi/d3/gis_data/pv.zip"},
             "nameObject": {"default": "Syken Avoin tieto -palvelu"}},
            {"hash": "h2", "protocol": "",
             "urlObject": {"default": "https://paikkatiedot.ymparisto.fi/geoserver/pv/wfs"},
             "nameObject": {"default": "WFS-latauspalvelu"}},
        ],
    }
    record.update(over)
    return record


class TestConfig:
    def test_registered(self):
        assert HARVESTERS["syke"] is SykeHarvester

    def test_points_at_geonetwork(self):
        """ckan.ymparisto.fi ohjaa vanhentuneiden osoitteiden sivulle (12/2026)."""
        assert "metatieto.ymparisto.fi/geonetwork" in SykeHarvester.url
        assert "ckan" not in SEARCH_URL


class TestRecord:
    def test_keeps_ckan_guid_as_id(self):
        ds = SykeHarvester(conn=_memory_db())._to_dataset(_record())
        assert ds is not None
        assert ds.id == "{99B49F97-D0C6-49D3-9116-1593B9111CBC}"
        assert ds.source == "syke"

    def test_maps_fields(self):
        ds = SykeHarvester(conn=_memory_db())._to_dataset(_record())
        assert ds is not None
        assert ds.title_fi == "Pohjavesialueet"
        assert ds.title_en == "Groundwater areas"
        assert ds.notes_fi == "Suomen pohjavesialueet."
        assert ds.license_id == "cc-by-4.0"
        assert ds.access_level == "open"
        assert ds.organization_title == "Metsähallitus"
        assert ds.keywords_fi == ["pohjavesi"]
        assert ds.keywords_en == ["groundwater"]
        assert ds.update_frequency == "vuosittain"

    def test_resources(self):
        ds = SykeHarvester(conn=_memory_db())._to_dataset(_record())
        assert ds is not None
        formats = [r.format for r in ds.resources]
        assert formats == ["HTML", "ZIP", "WFS"]
        assert "catalog.search#/metadata/" in ds.resources[0].url

    def test_unknown_license_is_not_defaulted(self):
        rec = _record(licenseObject=[{"default": "Käyttöoikeus sopimuksen mukaan"}])
        ds = SykeHarvester(conn=_memory_db())._to_dataset(rec)
        assert ds is not None
        assert ds.license_id == ""

    def test_inspire_restriction_means_restricted(self):
        rec = _record(licenseObject=[{"default": "Rajattu", "link": "http://inspire.ec.europa.eu/"
                      "metadata-codelist/LimitationsOnPublicAccess/INSPIRE_Directive_Article13_1e"}])
        ds = SykeHarvester(conn=_memory_db())._to_dataset(rec)
        assert ds is not None
        assert ds.access_level == "restricted"

    def test_untitled_is_skipped(self):
        assert SykeHarvester(conn=_memory_db())._to_dataset(_record(resourceTitleObject={})) is None


class TestSuojelualueidenKerrokset:
    """Ulkoinen arvio 27.9.2026: suojelualueiden WFS osui rakennussuojelun kerrokseen."""

    def _raw(self, uuid: str = PROTECTED_AREAS_ID) -> dict[str, Any]:
        return _record(
            uuid=uuid,
            resourceTitleObject={"langfin": "Luonnonsuojelu- ja erämaa-alueet"},
            link=[
                {"hash": "z", "urlObject": {"default": "https://x.fi/a.zip"},
                 "nameObject": {"default": "ZIP"}},
                {"hash": "w", "nameObject": {"default": "SuojellutAlueet WFS-latauspalvelu"},
                 "urlObject": {"default":
                               "https://paikkatiedot.ymparisto.fi/geoserver/inspire_ps/wfs"}},
            ],
        )

    def test_kerrokset_lisataan_ensimmaisiksi(self):
        from aura.preview import _pick_resource
        from aura.wfs import type_name_from_url

        ds = SykeHarvester(conn=_memory_db())._to_dataset(self._raw())
        assert ds is not None
        layers = [type_name_from_url(r.url) for r in ds.resources[:3]]
        assert layers == [
            "inspire_ps:PS.ProtectedSitesValtionOmistamaLuonnonsuojelualue",
            "inspire_ps:PS.ProtectedSitesYksityistenMaillaOlevaLuonnonsuojelualue",
            "inspire_ps:PS.ProtectedSitesEramaaAlue",
        ]
        assert ds.resources[0].name_fi == "Valtion omistamat luonnonsuojelualueet (WFS)"
        assert ds.num_resources == 6
        picked = _pick_resource([r.model_dump() for r in ds.resources])
        assert picked is not None and "ValtionOmistama" in picked["url"]

    def test_muut_aineistot_ennallaan(self):
        other = SykeHarvester(conn=_memory_db())._to_dataset(self._raw(uuid="{MUU}"))
        assert other is not None
        assert len(other.resources) == 3


class TestHarvest:
    @pytest.mark.asyncio
    async def test_pages_until_total(self):
        conn = _memory_db()
        h = SykeHarvester(conn=conn)
        pages = [
            {"hits": {"total": {"value": 2}, "hits": [{"_source": _record(uuid="{A}")}]}},
            {"hits": {"total": {"value": 2}, "hits": [{"_source": _record(uuid="{B}")}]}},
        ]
        bodies: list[dict[str, Any]] = []

        async def fake_post(url, json=None, **_):
            bodies.append(json)
            resp = MagicMock()
            resp.json.return_value = pages[len(bodies) - 1]
            resp.raise_for_status = MagicMock()
            return resp

        client = AsyncMock()
        client.post = AsyncMock(side_effect=fake_post)
        with patch.object(h, "_make_client") as make:
            make.return_value.__aenter__ = AsyncMock(return_value=client)
            make.return_value.__aexit__ = AsyncMock(return_value=False)
            assert await h.harvest() == 2
        assert [b["from"] for b in bodies] == [0, 1]
        ids = {r[0] for r in conn.execute("SELECT id FROM datasets WHERE source='syke'")}
        assert ids == {"{A}", "{B}"}
