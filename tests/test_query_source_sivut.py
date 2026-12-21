"""query_source: suomalaiset luvut, sivutetut listat ja eduskunnan kirjainkoko."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import pytest

from aura import fetch

# --- Suomalaiset luvut: välilyönti tuhaterottimena, pilkku desimaalina ---


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("9 626,06", 9626.06),
        ("9\u00a0626,06", 9626.06),
        ("9\u202f626,06", 9626.06),
        ("1 234", 1234),
        ("1 234 567", 1234567),
        ("-1 234,5", -1234.5),
        ("12,5", 12.5),
    ],
)
def test_suomalainen_luku_jasentyy(raw: str, expected: float) -> None:
    value = fetch._num(raw)
    assert value == expected
    assert type(value) is type(expected)


@pytest.mark.parametrize(
    "raw",
    [
        "12 34",  # ryhmä ei ole kolme numeroa
        "2024 2025",  # kaksi vuotta, ei tuhaterotin
        "00 100",  # etunolla: koodi
        "1 234,",
        "1  234",
        "Aho 123",
    ],
)
def test_muu_valilyonnillinen_jaa_tekstiksi(raw: str) -> None:
    assert fetch._num(raw) == raw


@pytest.mark.asyncio
async def test_vaalirahoituksen_kulut_lukuina() -> None:
    csv_text = b"'Ehdokas';'Kulut'\n'Aho';'9 626,06'\n'Orpo';'25 000'\n"

    async def fake(url: str, *a: Any, **kw: Any) -> tuple[bytes, bool]:
        return csv_text, False

    with patch.object(fetch, "_download", fake):
        table = await fetch.fetch_csv("https://x.fi/kulut.csv", None, None, 50)
    assert [r["Kulut"] for r in table.rows] == [9626.06, 25000]


# --- Paljas lista rajapinnasta: sivun koko ei ole lähteen koko ---


def _json_download(payload: Any, seen: list[str] | None = None) -> Any:
    async def fake(url: str, *a: Any, **kw: Any) -> tuple[bytes, bool]:
        if seen is not None:
            seen.append(url)
        return json.dumps(payload).encode(), False

    return fake


def _records(n: int) -> list[dict[str, Any]]:
    return [{"id": i, "nimi": f"aloite {i}"} for i in range(n)]


@pytest.mark.asyncio
async def test_rajapinnan_tasasivu_ei_vaita_kokonaismaaraa() -> None:
    # Kansalaisaloite.fi palauttaa oletuksena 20 aloitetta paljaana listana.
    with patch.object(fetch, "_download", _json_download(_records(20))):
        table = await fetch.fetch_json(
            "https://www.kansalaisaloite.fi/api/v1/initiatives", None, 50
        )
    assert table.total is None
    assert table.truncated is True
    assert any("sivu" in n for n in table.notes)


@pytest.mark.asyncio
async def test_limit_parametrin_tayttava_vastaus_on_sivu() -> None:
    with patch.object(fetch, "_download", _json_download(_records(37))):
        table = await fetch.fetch_json("https://x.fi/aloitteet?limit=37", None, 50)
    assert table.total is None
    assert table.truncated is True


@pytest.mark.asyncio
async def test_suodatettu_sivu_ei_myoskaan_vaita_kokonaismaaraa() -> None:
    with patch.object(fetch, "_download", _json_download(_records(20))):
        table = await fetch.fetch_json(
            "https://www.kansalaisaloite.fi/api/v1/initiatives", {"nimi": ["aloite 1"]}, 50
        )
    assert table.total is None


@pytest.mark.asyncio
async def test_epatasainen_rajapintavastaus_on_kokonainen() -> None:
    with patch.object(fetch, "_download", _json_download(_records(7))):
        table = await fetch.fetch_json("https://x.fi/api/v1/things", None, 50)
    assert table.total == 7
    assert table.truncated is False


@pytest.mark.asyncio
async def test_staattinen_tiedosto_on_kokonainen() -> None:
    with patch.object(fetch, "_download", _json_download(_records(20))):
        table = await fetch.fetch_json("https://x.fi/data/aloitteet.json", None, 50)
    assert table.total == 20
    assert table.truncated is False


@pytest.mark.asyncio
async def test_lahteen_oma_kokonaismaara_voittaa_yha() -> None:
    data = {"totalResults": 500, "results": _records(20)}
    with patch.object(fetch, "_download", _json_download(data)):
        table = await fetch.fetch_json("https://x.fi/api/search", None, 50)
    assert table.total == 500


# --- Eduskunta: palvelin vertaa kirjainkoon huomioiden ---

MEMBERS_URL = "https://avoindata.eduskunta.fi/api/v1/tables/MemberOfParliament/rows"
ORPO = {
    "page": 0,
    "perPage": 100,
    "hasMore": False,
    "columnNames": ["personId", "lastname", "firstname"],
    "rowData": [["1", "Orpo", "Petteri"]],
}
EMPTY = {**ORPO, "rowData": []}
PAGE = {**ORPO, "hasMore": True, "rowData": [["2", "Aho", "Esko"]]}


def _eduskunta(by_value: dict[str, Any], seen: list[str]) -> Any:
    async def fake(url: str, *a: Any, **kw: Any) -> tuple[bytes, bool]:
        seen.append(url)
        value = dict(
            p.split("=", 1) for p in url.split("?", 1)[1].split("&") if "=" in p
        ).get("columnValue") if "?" in url else None
        payload = by_value.get(value, EMPTY) if value is not None else PAGE
        return json.dumps(payload).encode(), False

    return fake


@pytest.mark.asyncio
async def test_eduskunta_pienella_kirjoitettu_nimi_loytyy() -> None:
    seen: list[str] = []
    with patch.object(fetch, "_download", _eduskunta({"Orpo": ORPO}, seen)):
        table = await fetch.fetch_json(MEMBERS_URL, {"lastname": ["orpo"]}, 50)
    assert [r["firstname"] for r in table.rows] == ["Petteri"]
    assert "columnValue=Orpo" in seen[-1]
    assert any("'Orpo'" in n for n in table.notes)


@pytest.mark.asyncio
async def test_eduskunta_tasmallinen_osuma_ei_tee_lisakyselyja() -> None:
    seen: list[str] = []
    with patch.object(fetch, "_download", _eduskunta({"Orpo": ORPO}, seen)):
        table = await fetch.fetch_json(MEMBERS_URL, {"lastname": ["Orpo"]}, 50)
    assert len(seen) == 1
    assert not any("'Orpo'" in n for n in table.notes)
    assert table.rows


@pytest.mark.asyncio
async def test_eduskunta_kirjainkokoyritykset_rajattu() -> None:
    # Ei osumaa millään muodolla: enintään kaksi lisäyritystä, sitten sivu.
    seen: list[str] = []
    with patch.object(fetch, "_download", _eduskunta({}, seen)):
        await fetch.fetch_json(MEMBERS_URL, {"lastname": ["von der leyen"]}, 50)
    filtered = [u for u in seen if "columnValue" in u]
    assert len(filtered) <= 3
    assert len(set(filtered)) == len(filtered)
    assert "columnValue" not in seen[-1]
