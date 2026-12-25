"""Alueen nimi kyselytekstissä (aura-pro#36): "väestö Tampere"."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest
from fastmcp import Client

from aura.area_search import detect_area, region_names, search_with_area
from aura.database import init_db, search_datasets, upsert_dataset
from aura.models import Dataset, Resource
from aura.server import apply_tool_profile, mcp, reset_tool_profile

KUNNAT = [
    ("837", "Tampere", "Tammerfors", "06", "Pirkanmaa"),
    ("564", "Oulu", "Uleåborg", "17", "Pohjois-Pohjanmaa"),
    ("853", "Turku", "Åbo", "02", "Varsinais-Suomi"),
    ("316", "Kolari", "", "19", "Lappi"),
    ("734", "Salo", "", "02", "Varsinais-Suomi"),
    ("398", "Lahti", "Lahtis", "07", "Päijät-Häme"),
    ("433", "Loppi", "", "05", "Kanta-Häme"),
    ("205", "Kajaani", "Kajana", "18", "Kainuu"),
]


@pytest.fixture()
def conn() -> Iterator[sqlite3.Connection]:
    c = sqlite3.connect(":memory:", check_same_thread=False)
    c.row_factory = sqlite3.Row
    init_db(c)
    areas = {("maakunta", r[3], r[4], "") for r in KUNNAT}
    areas |= {("kunta", r[0], r[1], r[2]) for r in KUNNAT}
    areas |= {("hyvinvointialue", "08", "Pirkanmaan hyvinvointialue", "")}
    c.executemany(
        "INSERT INTO ref_areas (level, code, name_fi, name_sv, vintage) VALUES (?,?,?,?,'2026')",
        sorted(areas),
    )
    c.executemany(
        "INSERT INTO ref_municipalities (code, name_fi, name_sv, region_code, region_name_fi)"
        " VALUES (?,?,?,?,?)",
        KUNNAT,
    )
    c.executemany(
        "INSERT INTO ref_area_membership (municipality_code, level, area_code, vintage)"
        " VALUES (?,'maakunta',?,'2026')",
        [(r[0], r[3]) for r in KUNNAT],
    )
    c.execute(
        "INSERT INTO ref_municipality_changes"
        " (old_code, old_name_fi, new_code, new_name_fi, effective_year, source)"
        " VALUES ('532','Nastola','398','Lahti',2016,'testi')"
    )

    def add(ds_id: str, title: str, coverage: list[str], notes: str = "") -> None:
        upsert_dataset(
            c,
            Dataset(
                id=ds_id,
                name=ds_id,
                title=title,
                title_fi=title,
                notes_fi=notes,
                source="testi",
                geographical_coverage=coverage,
                resources=[Resource(id=f"r-{ds_id}", name="R", format="CSV", url="https://x/a")],
            ),
        )

    add("arseeni", "Tampereen arseeniriskialueet", ["Tampere"])
    add("vaesto", "Väestö iän mukaan alueittain", ["Suomi"])
    add("vaali-oulu", "Ehdokkaat kuntavaaleissa, Oulun vaalipiiri", ["Suomi"])
    add("vaali", "Äänestystiedot kuntavaaleissa", ["Suomi"])
    add("turku-vaesto", "Väestö Turussa", ["Turku"])
    c.execute(
        "INSERT INTO enrichments (dataset_id, field, value, source_type)"
        " VALUES ('vaesto','region_level','x','auto')"
    )
    c.execute(
        "INSERT INTO enrichments (dataset_id, field, value, source_type)"
        " VALUES ('vaali','region_level','x','auto')"
    )
    c.commit()
    apply_tool_profile(mcp, profile="public")
    try:
        with patch("aura.server._get_conn", return_value=c):
            yield c
    finally:
        reset_tool_profile(mcp)


@pytest.mark.parametrize(
    ("query", "level", "name", "rest"),
    [
        ("väestö Tampere", "kunta", "Tampere", "väestö"),
        ("väestö tampere", "kunta", "Tampere", "väestö"),
        ("kuntavaalit Oulussa", "kunta", "Oulu", "kuntavaalit"),
        ("Oulun väestö 2024", "kunta", "Oulu", "väestö 2024"),
        ("työttömyys Kainuu", "maakunta", "Kainuu", "työttömyys"),
        ("befolkning Åbo", "kunta", "Turku", "befolkning"),
        ("Tampereen kaupungin budjetti", "kunta", "Tampere", "budjetti"),
        (
            "Pirkanmaan hyvinvointialueen talous",
            "hyvinvointialue",
            "Pirkanmaan hyvinvointialue",
            "talous",
        ),
        ("väestö Salo", "kunta", "Salo", "väestö"),
        ("väestö Nastola", "kunta", "Lahti", "väestö"),
    ],
)
def test_alue_tunnistetaan(
    conn: sqlite3.Connection, query: str, level: str, name: str, rest: str
) -> None:
    found = detect_area(conn, query)
    assert found is not None
    assert (found.match.area.level, found.match.area.name_fi, found.rest) == (level, name, rest)


@pytest.mark.parametrize(
    "query",
    [
        "väestö",
        "Tampere",  # ei jää hakusanaa
        "Tampere Turku väestö",  # vertailu, ei yhtä aluetta
        "Tampereen yliopisto tutkimus",  # laitoksen nimi
        "Oulun vaalipiiri kuntavaalit",
        "kolarit 2024",  # liikenneonnettomuudet
        "Kolarit 2024",
        "väestö salo",  # metsä vai kunta?
        "lahdet ja salmet",
        "lopettaneiden yritysten määrä",  # ei Loppi
        "väestö nastola",  # lakkautettu kunta vain isolla
        "väestö 837",
        "avoin data suomi",
        "",
    ],
)
def test_ei_tulkintaa(conn: sqlite3.Connection, query: str) -> None:
    assert detect_area(conn, query) is None


def test_maakunnan_nimet(conn: sqlite3.Connection) -> None:
    found = detect_area(conn, "väestö Varsinais-Suomi")
    assert found is not None
    assert set(region_names(conn, found.match)) == {"Turku", "Salo", "Varsinais-Suomi"}


def _ids(conn: sqlite3.Connection, query: str, **kw: Any) -> list[str]:
    found = detect_area(conn, query)
    assert found is not None
    rows = search_with_area(conn, query, found, search_datasets, **{"limit": 10, **kw})
    return [r["id"] for r in rows]


def test_valtakunnallinen_taulu_ennen_nimiosumaa(conn: sqlite3.Connection) -> None:
    ids = _ids(conn, "väestö Tampere")
    assert ids[0] == "vaesto"
    assert "arseeni" in ids  # ei pois, vain alemmas
    # Toisen kunnan aineisto ei ole alueen osuma.
    assert ids.index("vaesto") < ids.index("turku-vaesto")


def test_otsikko_jossa_kaikki_sanat_on_ensin(conn: sqlite3.Connection) -> None:
    """Pelkkä aluerajaus kadottaisi Oulun vaalipiirin taulun."""
    assert _ids(conn, "kuntavaalit Oulussa")[:2] == ["vaali-oulu", "vaali"]


def test_sivutus_ei_toista_eika_hukkaa(conn: sqlite3.Connection) -> None:
    whole = _ids(conn, "väestö Tampere")
    paged = [i for o in range(len(whole)) for i in _ids(conn, "väestö Tampere", limit=1, offset=o)]
    assert paged == whole


async def _find(args: dict[str, Any]) -> dict[str, Any]:
    async with Client(mcp) as client:
        res = await client.call_tool("find_data", args)
        assert res.structured_content is not None
        return {**res.structured_content, "_text": res.content[0].text}  # type: ignore[union-attr]


async def test_find_data_kertoo_tulkinnan(conn: sqlite3.Connection) -> None:
    data = await _find({"query": "väestö Tampere"})
    assert data["query"] == "väestö Tampere"
    assert data["region"]["code"] == "837"
    assert data["results"][0]["id"] == "vaesto"
    assert any("Tulkittiin alueeksi Tampere" in n for n in data["notes"])
    assert "Tulkittiin alueeksi Tampere" in data["_text"]
    coverage = {r["id"]: r.get("coverage") for r in data["results"]}
    assert coverage["vaesto"] == "nationwide"
    assert coverage["arseeni"] == "own"
    # Turun aineisto ei ole koko maan aineisto.
    assert coverage["turku-vaesto"] is None


async def test_find_data_oma_region_ohittaa_tulkinnan(conn: sqlite3.Connection) -> None:
    data = await _find({"query": "väestö Tampere", "region": "Turku"})
    assert data["region"]["code"] == "853"
    assert not any("Tulkittiin" in n for n in data["notes"])


async def test_find_data_tunnusluku_saa_alueen(conn: sqlite3.Connection) -> None:
    from aura import extensions

    seen: list[tuple[str, Any]] = []

    def hook(conn: Any, query: str, region: Any) -> list[dict[str, Any]]:
        seen.append((query, region.code if region else None))
        return []

    extensions.register("find_data.indicators", hook)
    try:
        await _find({"query": "väkiluku Tampere"})
    finally:
        extensions.clear("find_data.indicators")
    assert seen == [("väkiluku", "837")]
