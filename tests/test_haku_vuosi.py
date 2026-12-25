"""Haku: kyselyn vuosi ja aineiston otsikon vuosi (aura-pro#38)."""

from __future__ import annotations

import sqlite3

import pytest

from aura.database import init_db, search_datasets, upsert_dataset, wrong_year
from aura.models import Dataset


@pytest.mark.parametrize(
    ("title", "years", "expected"),
    [
        ("Presidentinvaalien 2012 tulokset", "2024", 1),
        ("Presidentinvaali 2024", "2024", 0),
        ("Äänestystiedot, 1994-2024", "2012", 0),
        # Aikasarja päivittyy, vaikka otsikko ei: sitä ei alenneta.
        ("Väestö, 1990–2022", "2024", 0),
        ("Väestö, 1990-", "2024", 0),
        ("Väestöennuste", "2024", 0),
        ("Vertailu 2012 ja 2024", "2024", 0),
        ("Kartta 2019", "2018 2019", 0),
        ("Lehtijako 20125", "2024", 0),
        ("", "2024", 0),
    ],
)
def test_vaara_vuosi_otsikosta(title: str, years: str, expected: int) -> None:
    assert wrong_year(title, years) == expected


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    init_db(conn)
    for ds_id, title in (
        ("v2006", "Presidentinvaalien 2006 tulokset"),
        ("v2012", "Presidentinvaalien 2012 tulokset"),
        ("a2024", "Ehdokkaiden saamat äänimäärät presidentinvaalissa, 2024"),
    ):
        upsert_dataset(conn, Dataset(id=ds_id, name=ds_id, title=title, title_fi=title, source="x"))
    conn.commit()
    return conn


def test_kysytty_vuosi_ennen_muita_vuosia() -> None:
    ids = [r["id"] for r in search_datasets(_db(), "presidentinvaali 2024 tulos")]
    assert ids[0] == "a2024"
    assert set(ids) == {"v2006", "v2012", "a2024"}  # alemmas, ei pois


def test_ilman_vuotta_jarjestys_ennallaan() -> None:
    ids = [r["id"] for r in search_datasets(_db(), "presidentinvaali tulos")]
    assert ids[0] in ("v2006", "v2012")
