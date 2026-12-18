"""Testit ETK:n ja ÅSUBin PxWeb-harvestereille sekä kantaluokan muutoksille."""

import sqlite3
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from aura.database import init_db
from aura.harvesters import HARVESTERS
from aura.harvesters.asub import AsubHarvester
from aura.harvesters.etk import EtkHarvester
from aura.harvesters.pxweb import PxWebHarvester


def _memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    init_db(conn)
    return conn


def _fake_client(pages: dict[str, list[dict[str, str]]], seen: list[str]) -> AsyncMock:
    async def fake_get(url, **_):
        seen.append(url)
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = pages[url]
        resp.raise_for_status = MagicMock()
        return resp

    client = AsyncMock()
    client.get = AsyncMock(side_effect=fake_get)
    return client


async def _run(h: PxWebHarvester, client: AsyncMock) -> int:
    with patch.object(h, "_make_client") as make:
        make.return_value.__aenter__ = AsyncMock(return_value=client)
        make.return_value.__aexit__ = AsyncMock(return_value=False)
        return await h.harvest()


class TestRegistration:
    def test_registered(self):
        assert HARVESTERS["etk"] is EtkHarvester
        assert HARVESTERS["asub"] is AsubHarvester

    def test_inherit_pxweb(self):
        assert issubclass(EtkHarvester, PxWebHarvester)
        assert issubclass(AsubHarvester, PxWebHarvester)

    def test_id_prefixes_are_unique(self):
        prefixes = [
            cls.dataset_id_prefix
            for cls in HARVESTERS.values()
            if issubclass(cls, PxWebHarvester)
        ]
        assert len(prefixes) == len(set(prefixes))


class TestFrequency:
    def test_elakkeen_is_not_monthly(self):
        """"eläkkeen" sisältää kk:n, mutta ei tarkoita kuukausittaista."""
        path = "ETK/105Lakisaateisen_elakkeen_saajat"
        assert PxWebHarvester._guess_frequency(path) == "vuosittain"

    def test_kk_token_is_monthly(self):
        assert PxWebHarvester._guess_frequency("StatFin/tyti_kk") == "kuukausittain"
        assert PxWebHarvester._guess_frequency("LUKE/kk/maito") == "kuukausittain"

    def test_kuukausi_word_is_monthly(self):
        assert PxWebHarvester._guess_frequency("X/Kuukausitilastot") == "kuukausittain"

    def test_quarterly(self):
        assert (
            PxWebHarvester._guess_frequency("X/neljännesvuosi") == "neljännesvuosittain"
        )


class TestEtk:
    def test_table_becomes_dataset(self):
        h = EtkHarvester(conn=_memory_db())
        item = {"id": "110_kaikki.px", "text": "Eläkkeensaajat", "updated": "2026-05-01"}
        ds = h._table_to_dataset(
            item,
            "ETK/110kaikki_elakkeensaajat",
            "https://tilastot.etk.fi/api/v1/fi/ETK/110kaikki_elakkeensaajat/",
        )
        assert ds.id == "etk-110_kaikki.px"
        assert ds.source == "etk"
        assert ds.organization_title == "Eläketurvakeskus"
        assert ds.license_id == "cc-by-4.0"
        assert ds.update_frequency == "vuosittain"
        assert "eläke" in ds.keywords_fi
        web = next(r.url for r in ds.resources if r.format == "HTML")
        assert web == (
            "https://tilastot.etk.fi/pxweb/fi/ETK/ETK__110kaikki_elakkeensaajat/110_kaikki.px"
        )


class TestAsub:
    def test_swedish_title_goes_to_title_sv(self):
        h = AsubHarvester(conn=_memory_db())
        item = {"id": "AR001.px", "text": "Arbetslösa per kommun", "updated": ""}
        ds = h._table_to_dataset(
            item, "Statistik/AR", "https://pxweb.asub.ax/PXWeb/api/v1/sv/Statistik/AR/"
        )
        assert ds.title == "Arbetslösa per kommun"
        assert ds.title_sv == "Arbetslösa per kommun"
        assert ds.title_fi == ""
        assert ds.geographical_coverage == ["Ahvenanmaa"]
        assert "Ahvenanmaa" in ds.keywords_fi
        assert "AR" not in ds.keywords_fi
        pxweb = next(r.url for r in ds.resources if r.format == "PXWEB")
        assert "/sv/Statistik/AR/AR001.px" in pxweb
        web = next(r.url for r in ds.resources if r.format == "HTML")
        assert web.endswith("/pxweb/sv/Statistik/Statistik__AR/AR001.px")

    @pytest.mark.asyncio
    async def test_harvest_crawls_swedish_tree_not_finnish(self):
        """ÅSUBilla ei ole /fi/-puuta: keruu, joka hakisi sitä, saisi hiljaa nollan."""
        conn = _memory_db()
        h = AsubHarvester(conn=conn)
        base = h.pxweb_base_url
        pages = {
            f"{base}/en/Statistik/": [{"id": "AR", "type": "l", "text": "Labour market"}],
            f"{base}/en/Statistik/AR/": [
                {"id": "AR001.px", "type": "t", "text": "Unemployed by municipality"},
            ],
            f"{base}/sv/Statistik/": [{"id": "AR", "type": "l", "text": "Arbetsmarknad"}],
            f"{base}/sv/Statistik/AR/": [
                {"id": "AR001.px", "type": "t", "text": "Arbetslösa per kommun", "updated": ""},
            ],
        }
        seen: list[str] = []
        assert await _run(h, _fake_client(pages, seen)) == 1
        assert not any("/fi/" in u for u in seen)
        row = conn.execute(
            "SELECT title_fi, title_en, title_sv, keywords_en FROM datasets"
            " WHERE id = 'asub-AR001.px'"
        ).fetchone()
        assert row["title_fi"] == ""
        assert row["title_en"] == "Unemployed by municipality"
        assert row["title_sv"] == "Arbetslösa per kommun"
        assert "Labour market" in row["keywords_en"]
