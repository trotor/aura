"""Testit THL:n tilastokuutioiden harvesterille."""

import sqlite3
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from aura.database import init_db
from aura.harvesters import HARVESTERS
from aura.harvesters.thl import API_URL, SUBJECTS, ThlHarvester, ThlSubject

BASE = "https://sampo.thl.fi/pivot/prod"


def _memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    init_db(conn)
    return conn


def _item(lang: str, path: str, label: str) -> dict[str, str]:
    return {"href": f"{BASE}/{lang}/{path}.json", "label": label, "class": "dataset"}


TTR_ITEMS = [
    _item("fi", "ttr/cases/fact_ttr_cases", "Tartuntatautirekisterin tapaukset"),
    _item("sv", "ttr/cases/fact_ttr_cases", "Fall i registret"),
    _item("en", "ttr/cases/fact_ttr_cases", "Infectious disease cases"),
    _item("fi", "ttr/tb/fact_ttr_tb", "Tuberkuloosi"),
    {"href": f"{BASE}/fi/ttr/x.json", "label": "Ei kuutio", "class": "collection"},
]


async def _run(h: ThlHarvester, pages: dict[str, Any]) -> int:
    async def fake_get(url, **_):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = pages[url]
        resp.raise_for_status = MagicMock()
        return resp

    client = AsyncMock()
    client.get = AsyncMock(side_effect=fake_get)
    with patch.object(h, "_make_client") as make:
        make.return_value.__aenter__ = AsyncMock(return_value=client)
        make.return_value.__aexit__ = AsyncMock(return_value=False)
        return await h.harvest()


class TestConfig:
    def test_registered(self):
        assert HARVESTERS["thl"] is ThlHarvester

    def test_subject_codes_unique(self):
        codes = [s.code for s in SUBJECTS]
        assert len(codes) == len(set(codes))


class TestCubes:
    def test_languages_merge_into_one_dataset(self):
        h = ThlHarvester(conn=_memory_db())
        subject = ThlSubject("ttr", "Tartuntatautirekisteri", ("tartuntataudit",))
        datasets = h._subject_to_datasets(subject, TTR_ITEMS)
        assert len(datasets) == 2
        cases = next(d for d in datasets if "cases" in d.id)
        assert cases.id == "thl-ttr-cases-fact-ttr-cases"
        assert cases.title_fi == "Tartuntatautirekisterin tapaukset"
        assert cases.title_sv == "Fall i registret"
        assert cases.title_en == "Infectious disease cases"
        assert cases.organization_title == "Terveyden ja hyvinvoinnin laitos (THL)"
        assert "tartuntataudit" in cases.keywords_fi
        json_url = next(r.url for r in cases.resources if r.format == "JSON")
        web_url = next(r.url for r in cases.resources if r.format == "HTML")
        assert json_url == f"{BASE}/fi/ttr/cases/fact_ttr_cases.json"
        assert web_url == f"{BASE}/fi/ttr/cases/fact_ttr_cases"

    def test_foreign_href_is_ignored(self):
        h = ThlHarvester(conn=_memory_db())
        subject = ThlSubject("ttr", "T", ())
        items = [{"href": "https://evil.example/fi/x.json", "label": "X", "class": "dataset"}]
        assert h._subject_to_datasets(subject, items) == []


class TestHarvest:
    @pytest.mark.asyncio
    async def test_harvest_stores_cubes(self):
        conn = _memory_db()
        h = ThlHarvester(conn=conn)
        h.subjects = (ThlSubject("ttr", "Tartuntatautirekisteri", ()),)
        pages = {f"{API_URL}/ttr.json": {"link": {"item": TTR_ITEMS}}}
        assert await _run(h, pages) == 2
        n = conn.execute("SELECT COUNT(*) FROM datasets WHERE source = 'thl'").fetchone()[0]
        assert n == 2

    @pytest.mark.asyncio
    async def test_empty_subject_is_an_error(self):
        """Tuntematon aihe vastaa 200 ja tyhjä lista: se ei saa olla hiljainen nolla."""
        conn = _memory_db()
        h = ThlHarvester(conn=conn)
        h.subjects = (
            ThlSubject("ttr", "Tartuntatautirekisteri", ()),
            ThlSubject("poistunut", "Poistunut", ()),
        )
        pages = {
            f"{API_URL}/ttr.json": {"link": {"item": TTR_ITEMS}},
            f"{API_URL}/poistunut.json": {"link": {"item": []}},
        }
        with pytest.raises(RuntimeError, match="poistunut"):
            await _run(h, pages)
        # Muiden aiheiden kuutiot tallentuvat silti.
        n = conn.execute("SELECT COUNT(*) FROM datasets WHERE source = 'thl'").fetchone()[0]
        assert n == 2
