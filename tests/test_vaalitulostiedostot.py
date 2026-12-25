"""query_source: oikeusministeriön zipatut vaalitulostiedostot (aura-pro#35).

Tiedostoissa ei ole otsikkoriviä, merkistö on ISO-8859-1, kentät on täytetty
välilyönneillä tai etunollilla ja jokainen rivi päättyy puolipisteeseen.
ZIPin paikallisessa otsakkeessa ei ole kokoja (lippu 0x08), joten testidata
kirjoitetaan virtaan jota ei voi kelata.
"""

from __future__ import annotations

import asyncio
import io
import sqlite3
import struct
import zipfile
from collections.abc import AsyncIterator, Iterator
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastmcp import Client

from aura import csvzip, fetch, vaalitulos
from aura.database import init_db, upsert_dataset
from aura.formats import is_zipped_csv
from aura.models import Dataset, Resource
from aura.server import apply_tool_profile, mcp, reset_tool_profile

EHD = "https://tulospalvelu.vaalit.fi/KV-2025/kv-2025_ehd_maa.csv.zip"
PUO = "https://tulospalvelu.vaalit.fi/KV-2025/kv-2025_puo_maa.csv.zip"
ALU = "https://tulospalvelu.vaalit.fi/EKV-2023/ekv-2023_alu_maa.csv.zip"


class _Unseekable(io.RawIOBase):
    """Virta jota ei voi kelata: zipfile kirjoittaa koot datan perään."""

    def __init__(self) -> None:
        self.data = bytearray()

    def writable(self) -> bool:
        return True

    def write(self, b: Any) -> int:
        self.data += bytes(b)
        return len(b)


def make_zip(content: bytes, name: str = "kv-2025_teat_maa.csv") -> bytes:
    out = _Unseekable()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:  # type: ignore[arg-type]
        z.writestr(name, content)
    raw = bytes(out.data)
    assert raw[6] & 0x08  # sama rakenne kuin oikeissa tiedostoissa
    return raw


def ehd_row(
    kunta: str, tyyppi: str, alue: str, etu: str, suku: str, puolue: str, aanet: int, valittu: str
) -> bytes:
    cells = [""] * 45
    cells[0], cells[1], cells[2], cells[3] = "K   ", "08", kunta, tyyppi
    cells[4] = "****" if tyyppi == "K" else "001 "
    cells[7], cells[11] = "2     ", puolue.ljust(6)
    cells[14] = "0002"
    cells[15] = alue.ljust(40)
    cells[17], cells[18] = etu.ljust(50), suku.ljust(50)
    cells[19], cells[20] = "2", "028"
    cells[32], cells[33], cells[34] = "0000003", f"{aanet - 3:07d}", f"{aanet:07d}"
    cells[35], cells[36], cells[37] = "0003", "0013", "0468"
    cells[38], cells[39] = valittu, "0000016500"
    cells[42], cells[43], cells[44] = "V", "T", "20250416154759"
    return (";".join(cells) + ";\n").encode("latin-1")


EHD_CSV = b"".join(
    [
        ehd_row("491", "A", "Mikkeli 1", "Aino", "Äijälä", "KESK", 16, "0"),
        ehd_row("491", "K", "Mikkeli", "Aino", "Äijälä", "KESK", 160, "1"),
        ehd_row("091", "A", "Kruununhaka", "Roosa", "Kurki", "KOK", 10, "0"),
        ehd_row("091", "K", "Helsinki", "Roosa", "Kurki", "KOK", 1100, "3"),
        ehd_row("091", "K", "Helsinki", "Örjan", "Öberg", "RKP", 2200, "1"),
    ]
)


def serve(content: bytes, chunk: int = 37) -> Any:
    """Korvaa verkon: antaa sisällön pieninä paloina."""

    async def fake(url: str, client: Any = None) -> AsyncIterator[bytes]:
        for i in range(0, len(content), chunk):
            yield content[i : i + chunk]

    return patch.object(csvzip, "_chunks", fake)


# --- tunnistus ---


def test_zipattu_csv_tunnistetaan_vain_paatteesta() -> None:
    assert is_zipped_csv(EHD)
    assert is_zipped_csv("https://x.fi/a.CSV.ZIP?v=1")
    assert not is_zipped_csv("https://x.fi/a.zip")
    assert not is_zipped_csv("https://x.fi/a.xml.zip")


def test_sarakkeita_on_yhta_monta_kuin_virallisessa_kuvauksessa() -> None:
    for url, n in ((EHD, 45), (PUO, 53), (ALU, 114)):
        layout = vaalitulos.layout_for(url)
        assert layout is not None
        assert len(layout.columns) == n
        names = [c.name for c in layout.columns]
        assert len(set(names)) == n
        assert set(layout.core) <= set(names)


def test_muu_osoite_ei_saa_vaalitulosten_sarakkeita() -> None:
    assert vaalitulos.layout_for("https://x.fi/kv-2025_ehd_maa.csv.zip") is None


# --- purku ---


async def test_purku_virtana_ja_tyypit() -> None:
    with serve(make_zip(EHD_CSV)):
        t = await fetch.fetch_csv(EHD, {"Alueen tyyppi": ["kunta"]}, None, 50)
    assert t.error is None
    assert t.total == 3 and not t.truncated
    row = t.rows[0]
    assert row["Sukunimi"] == "Äijälä"
    assert row["Kuntanumero"] == "491"
    assert row["Äänet yhteensä"] == 160
    assert row["Osuus äänistä (%)"] == 46.8
    assert row["Valintatieto"] == "valittu"
    assert row["Alueen tyyppi"] == "kunta"


async def test_koodisuodatin_on_tasmallinen() -> None:
    """091 ei saa osua kuntaan 491, eikä 'valittu' arvoon 'ei valittu'."""
    with serve(make_zip(EHD_CSV)):
        t = await fetch.fetch_csv(EHD, {"Kuntanumero": ["91"]}, None, 50)
    assert {r["Kuntanumero"] for r in t.rows} == {"091"}
    with serve(make_zip(EHD_CSV)):
        t = await fetch.fetch_csv(EHD, {"Valintatieto": ["valittu"]}, None, 50)
    assert {r["Sukunimi"] for r in t.rows} == {"Äijälä", "Öberg"}


async def test_nimisuodatin_on_osittainen_ja_kirjainkoosta_riippumaton() -> None:
    with serve(make_zip(EHD_CSV)):
        t = await fetch.fetch_csv(EHD, {"sukunimi": ["öber"]}, None, 50)
    assert [r["Etunimi"] for r in t.rows] == ["Örjan"]


async def test_sarakkeet_ydin_oletuksena_ja_pyydetyt() -> None:
    with serve(make_zip(EHD_CSV)):
        t = await fetch.fetch_csv(EHD, {"Ikä vaalipäivänä": ["28"]}, None, 1)
    assert "Ikä vaalipäivänä" in t.columns  # suodatettu sarake näytetään
    assert len(t.columns) < 20
    with serve(make_zip(EHD_CSV)):
        t = await fetch.fetch_csv(EHD, None, ["Sukunimi", "Vertausluku"], 1)
    assert t.rows == [{"Sukunimi": "Äijälä", "Vertausluku": 16.5}]


async def test_ilman_suodattimia_luetaan_vain_alku() -> None:
    """Esikatselu ei lue 390 megatavua: määrä jää tuntemattomaksi."""
    with serve(make_zip(EHD_CSV)):
        t = await fetch.fetch_csv(EHD, None, None, 2)
    assert len(t.rows) == 2
    assert t.total is None and t.truncated
    assert any("Vertausluku" in n for n in t.notes)  # kaikki sarakkeet luetellaan


async def test_toinen_sivu_ilman_suodattimia() -> None:
    with serve(make_zip(EHD_CSV)):
        t = await fetch.fetch_csv(EHD, None, ["Sukunimi", "Alueen nimi"], 2, offset=2)
    assert [r["Alueen nimi"] for r in t.rows] == ["Kruununhaka", "Helsinki"]
    assert t.truncated


async def test_osumien_maara_kun_rivit_eivat_mahdu() -> None:
    with serve(make_zip(EHD_CSV)):
        t = await fetch.fetch_csv(EHD, {"Alueen tyyppi": ["K"]}, None, 1)
    assert len(t.rows) == 1 and t.total == 3 and t.truncated
    with serve(make_zip(EHD_CSV)):
        t = await fetch.fetch_csv(EHD, {"Alueen tyyppi": ["K"]}, None, 1, offset=2)
    assert [r["Sukunimi"] for r in t.rows] == ["Öberg"]
    assert t.total == 3 and not t.truncated


async def test_tuntematon_sarake_on_virhe() -> None:
    with serve(make_zip(EHD_CSV)):
        t = await fetch.fetch_csv(EHD, {"Puoluue": ["KOK"]}, None, 5)
    assert t.error_code == "unknown_filter"
    assert "Puolue" in (t.error or "")


async def test_purkuraja_katkaisee_ja_kertoo(monkeypatch: pytest.MonkeyPatch) -> None:
    """Purkupommi tai liian iso tiedosto: rivit ovat osittaisia, määrä tuntematon."""
    monkeypatch.setattr(csvzip, "MAX_UNZIPPED_BYTES", 900)
    with serve(make_zip(EHD_CSV)):
        t = await fetch.fetch_csv(EHD, {"Alueen tyyppi": ["K"]}, None, 50)
    assert t.total is None and t.truncated
    assert any("ei luettu loppuun" in n for n in t.notes)


async def test_aikaraja_katkaisee_ja_kertoo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(csvzip, "MAX_SECONDS", -1.0)
    with serve(make_zip(EHD_CSV)):
        t = await fetch.fetch_csv(EHD, {"Alueen tyyppi": ["K"]}, None, 50)
    assert t.total is None and t.truncated


@pytest.mark.parametrize("alku", [b"", make_zip(EHD_CSV)[:20]])
async def test_aikaraja_koskee_myos_otsakkeen_odotusta(
    alku: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Palvelin joka ei lähetä otsaketta loppuun ei saa varata yhteyttä."""

    async def jumissa(url: str, client: Any = None) -> AsyncIterator[bytes]:
        yield alku
        await asyncio.sleep(30)

    monkeypatch.setattr(csvzip, "MAX_SECONDS", 0.05)
    with patch.object(csvzip, "_chunks", jumissa), pytest.raises(httpx.ReadTimeout):
        await asyncio.wait_for(fetch.fetch_csv(EHD, None, None, 5), 3)


async def test_aikaraja_katkaisee_jumittuneen_latauksen(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = make_zip(EHD_CSV)

    async def jumissa(url: str, client: Any = None) -> AsyncIterator[bytes]:
        yield raw[:-150]
        await asyncio.sleep(30)

    monkeypatch.setattr(csvzip, "MAX_SECONDS", 0.05)
    with patch.object(csvzip, "_chunks", jumissa):
        t = await asyncio.wait_for(fetch.fetch_csv(EHD, {"Alueen tyyppi": ["K"]}, None, 5), 3)
    assert t.total is None and t.truncated


async def test_rivi_ilman_rivinvaihtoa_ei_kerry_muistiin(monkeypatch: pytest.MonkeyPatch) -> None:
    """Purkupommi yhdellä rivillä: rivien katto pysäyttää sen ennen kokorajaa."""
    luettu = 0

    async def paloina(url: str, client: Any = None) -> AsyncIterator[bytes]:
        nonlocal luettu
        raw = make_zip(b"a" * 20_000_000)
        for i in range(0, len(raw), 500):
            luettu += 1
            yield raw[i : i + 500]

    with patch.object(csvzip, "_chunks", paloina):
        t = await fetch.fetch_csv("https://x.fi/a.csv.zip", None, None, 5)
    assert t.error_code == "bad_archive"
    assert "rivi" in (t.error or "")
    assert luettu < 10


async def test_otsakkeen_nimen_pituus_on_rajattu() -> None:
    head = struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, 8, 8, 0, 0, 0, 0, 0, 60_000, 60_000)
    with serve(head):
        t = await fetch.fetch_csv(EHD, None, None, 5)
    assert t.error_code == "bad_archive"
    assert "otsake" in (t.error or "")


async def test_sarakkeiden_maara_on_rajattu() -> None:
    with serve(make_zip(b";".join([b"a"] * 5000) + b"\n1\n"), chunk=4096):
        t = await fetch.fetch_csv("https://x.fi/a.csv.zip", None, None, 5)
    assert t.error_code == "bad_archive"
    assert "saraketta" in (t.error or "")


async def test_solujen_maara_on_rajattu_ja_sivutus_jatkuu() -> None:
    otsikko = b";".join(b"s%d" % i for i in range(500))
    rivit = b"".join(b"%d\n" % i for i in range(40))
    with serve(make_zip(otsikko + b"\n" + rivit), chunk=4096):
        t = await fetch.fetch_csv("https://x.fi/a.csv.zip", None, None, 40)
    assert len(t.rows) == fetch.MAX_CELLS // 500
    assert t.truncated
    assert t.rows[1]["s0"] == 1 and t.rows[1]["s499"] in ("", None)


async def test_sivun_koko_on_rajattu_ja_sivutus_jatkuu(monkeypatch: pytest.MonkeyPatch) -> None:
    """Harva mutta valtava solu ei ohita solujen katkoa."""
    monkeypatch.setattr(fetch, "MAX_PAGE_CHARS", 25_000)
    rivit = b"".join(b"%d;a;" % i + b"x" * 10_000 + b"\n" for i in range(20))
    url = "https://x.fi/a.csv.zip"
    with serve(make_zip(b"id;laji;teksti\n" + rivit), chunk=4096):
        t = await fetch.fetch_csv(url, {"laji": ["a"]}, None, 20)
        assert [r["id"] for r in t.rows] == [0, 1, 2]
        assert t.truncated and t.total == 20
        t = await fetch.fetch_csv(url, None, None, 20, offset=3)
    assert [r["id"] for r in t.rows] == [3, 4, 5]
    assert t.truncated


async def test_sarakkeiden_nimet_lasketaan_sivun_kokoon(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nimet toistuvat vastauksen joka rivillä: pitkä otsikko moninkertaistuisi."""
    monkeypatch.setattr(fetch, "MAX_PAGE_CHARS", 25_000)
    otsikko = b"id;" + b"n" * 10_000
    with serve(make_zip(otsikko + b"\n" + b"1;2\n" * 20), chunk=4096):
        t = await fetch.fetch_csv("https://x.fi/a.csv.zip", None, None, 20)
    assert len(t.rows) == 3
    assert t.truncated


async def test_kokonainen_ylipitka_rivi_on_virhe() -> None:
    rivi = b"x" * (csvzip.MAX_LINE_BYTES + 1)
    with serve(make_zip(b"id\n" + rivi + b"\n1\n"), chunk=4096):
        t = await fetch.fetch_csv("https://x.fi/a.csv.zip", None, None, 5)
    assert t.error_code == "bad_archive"


async def test_katkennut_lataus_ei_vaita_olevansa_kokonainen() -> None:
    raw = make_zip(EHD_CSV)
    with serve(raw[: len(raw) // 2]):
        t = await fetch.fetch_csv(EHD, {"Alueen tyyppi": ["K"]}, None, 50)
    assert t.total is None and t.truncated


@pytest.mark.parametrize("content", [b"<html>404</html>", b"", make_zip(b"x", "lue.pdf")])
async def test_muu_sisalto_on_selva_virhe(content: bytes) -> None:
    with serve(content):
        t = await fetch.fetch_csv(EHD, None, None, 5)
    assert t.error_code == "bad_archive"


async def test_otsikollinen_zip_csv() -> None:
    """Muiden lähteiden zipattu CSV luetaan omalla otsikkorivillään."""
    with serve(make_zip("kunta;väkiluku\nTampere;260000\nPori;83000\n".encode(), "a.csv")):
        t = await fetch.fetch_csv("https://x.fi/a.csv.zip", {"kunta": ["tampere"]}, None, 5)
    assert t.rows == [{"kunta": "Tampere", "väkiluku": 260000}]
    assert t.total == 1


# --- työkalu ---


@pytest.fixture()
def public() -> Iterator[sqlite3.Connection]:
    c = sqlite3.connect(":memory:", check_same_thread=False)
    c.row_factory = sqlite3.Row
    init_db(c)
    c.executemany(
        "INSERT INTO ref_municipalities (code, name_fi, name_sv) VALUES (?,?,?)",
        [("091", "Helsinki", "Helsingfors"), ("491", "Mikkeli", "S:t Michel")],
    )
    c.executemany(
        "INSERT INTO ref_areas (level, code, name_fi, name_sv, vintage) VALUES (?,?,?,?,'2026')",
        [
            ("kunta", "091", "Helsinki", "Helsingfors"),
            ("kunta", "491", "Mikkeli", "S:t Michel"),
            ("maakunta", "06", "Pirkanmaa", "Birkaland"),
            ("hyvinvointialue", "08", "Pirkanmaan hyvinvointialue", ""),
            ("vaalipiiri", "07", "Pirkanmaan vaalipiiri", ""),
            ("vaalipiiri", "03", "Varsinais-Suomen vaalipiiri", ""),
            ("vaalipiiri", "13", "Lapin vaalipiiri", ""),
        ],
    )
    upsert_dataset(
        c,
        Dataset(
            id="tulospalvelu-kv-2025",
            name="tulospalvelu-kv-2025",
            title="Kuntavaalit 2025 — viralliset tulokset",
            source="tulospalvelu",
            resources=[Resource(id="e", name="Ehdokkaat", format="CSV", url=EHD)],
        ),
    )
    c.commit()
    apply_tool_profile(mcp, profile="public")
    try:
        with patch("aura.server._get_conn", return_value=c):
            yield c
    finally:
        reset_tool_profile(mcp)


async def _call(args: dict[str, Any]) -> dict[str, Any]:
    async with Client(mcp) as client:
        res = await client.call_tool("query_source", args)
        assert res.structured_content is not None
        return dict(res.structured_content)


async def test_area_rajaa_kunnan_tulosriveihin(public: sqlite3.Connection) -> None:
    with serve(make_zip(EHD_CSV)):
        data = await _call({"dataset_id": "tulospalvelu-kv-2025", "area": "Helsingissä"})
    assert {r["Alueen nimi"] for r in data["rows"]} == {"Helsinki"}
    assert data["total"] == 2
    assert any("kunta Helsinki (091)" in n for n in data["notes"])


async def test_area_ei_ohita_omaa_tasosuodatinta(public: sqlite3.Connection) -> None:
    with serve(make_zip(EHD_CSV)):
        data = await _call(
            {
                "dataset_id": "tulospalvelu-kv-2025",
                "area": "Helsinki",
                "filters": {"Alueen tyyppi": ["äänestysalue"]},
            }
        )
    assert [r["Alueen nimi"] for r in data["rows"]] == ["Kruununhaka"]


def test_aluetasot_vaalin_mukaan(public: sqlite3.Connection) -> None:
    """Alue- ja kuntavaaleissa 2025 on hyvinvointialueet, muissa vaalipiirit."""
    avain = "Vaalipiirin/hyvinvointialueen numero"
    f, _ = vaalitulos.area_filters(public, EHD, "Pirkanmaa") or ({}, "")
    assert f == {avain: ["08"], "Alueen tyyppi": ["R"]}
    f, _ = vaalitulos.area_filters(public, ALU, "Pirkanmaa") or ({}, "")
    assert f == {avain: ["07"], "Alueen tyyppi": ["V"]}
    f, _ = vaalitulos.area_filters(public, ALU, "koko maa") or ({}, "")
    assert f == {"Alueen tyyppi": ["M"]}
    for name, code in (("Varsinais-Suomi", "03"), ("Lappi", "13"), ("Lapin vaalipiiri", "13")):
        f, _ = vaalitulos.area_filters(public, ALU, name) or ({}, "")
        assert f.get(avain) == [code], name
    assert vaalitulos.area_filters(public, ALU, "Atlantis") is None


def _url(election: str, kind: str = "alu") -> str:
    return f"https://tulospalvelu.vaalit.fi/{election}/{election.lower()}_{kind}_maa.csv.zip"


@pytest.mark.parametrize(
    ("election", "lappi", "pirkanmaa", "taso"),
    [
        # Ennen vuotta 2015 vaalipiirejä oli 15: numero 13 oli Keski-Suomi.
        ("KV-2012", "15", "07", "R"),
        ("EPV-2014", "15", "07", "V"),
        ("TPV-2012_2", "15", "07", "V"),
        ("E-2015", "13", "07", "V"),
        # Kuntavaaleissa 2012 ja 2017 koodi R tarkoittaa vaalipiiriä.
        ("KV-2017", "13", "07", "R"),
        ("KV-2021", "13", "07", "V"),
    ],
)
def test_vaalipiirien_numerointi_vaihtui(
    public: sqlite3.Connection, election: str, lappi: str, pirkanmaa: str, taso: str
) -> None:
    avain = "Vaalipiirin/hyvinvointialueen numero"
    for name, code in (
        ("Lappi", lappi),
        ("Lapin vaalipiiri", lappi),
        ("Pirkanmaa", pirkanmaa),
    ):
        f, label = vaalitulos.area_filters(public, _url(election), name) or ({}, "")
        assert f == {avain: [code], "Alueen tyyppi": [taso]}, name
        assert "vaalipiiri" in label


def test_vanha_vaalipiiri_nimella(public: sqlite3.Connection) -> None:
    avain = "Vaalipiirin/hyvinvointialueen numero"
    f, _ = vaalitulos.area_filters(public, _url("KV-2012"), "Pohjois-Karjala") or ({}, "")
    assert f[avain] == ["11"]


def test_tason_selite_on_vaalin_mukainen() -> None:
    def label(election: str) -> str:
        layout = vaalitulos.layout_for(_url(election))
        assert layout is not None
        return str(layout.columns[3].value("R"))

    assert label("KV-2017") == "vaalipiiri"
    assert label("KV-2025") == "hyvinvointialue"


def test_lakkautettu_kunta(public: sqlite3.Connection) -> None:
    """Vuoden 2012 tiedostossa Nastola on vielä oma rivinsä, 2023 osa Lahtea.

    "Lappi" on vaalipiiri, ei Raumaan liitetty Lapin kunta.
    """
    public.executemany(
        "INSERT INTO ref_municipality_changes"
        " (old_code, old_name_fi, new_code, new_name_fi, effective_year, source)"
        " VALUES (?,?,?,?,?,'testi')",
        [("532", "Nastola", "091", "Helsinki", 2016), ("406", "Lappi", "091", "Helsinki", 2009)],
    )
    f, label = vaalitulos.area_filters(public, ALU, "Nastola") or ({}, "")
    assert f["Kuntanumero"] == ["091", "532"]
    assert "Nastola (532)" in label
    f, _ = vaalitulos.area_filters(public, ALU, "Lappi") or ({}, "")
    assert f["Vaalipiirin/hyvinvointialueen numero"] == ["13"]


def test_sarakkeiden_paikat_ovat_kuvauksen_mukaiset() -> None:
    """Kenttänumerot virallisesta kuvauksesta: siirtynyt sarake antaisi väärän luvun."""
    expected = {
        ALU: {
            14: "Äänioikeutetut yhteensä",
            20: "Valittavien lukumäärä",
            29: "Valittavien lukumäärä 1. vertailuvaalissa",
            30: "2. vertailuvaali",
            37: "Ennakkoon äänestäneet",
            41: "Äänestäneet yhteensä",
            57: "Äänestysprosentti",
            66: "Hyväksytyt äänet yhteensä",
            69: "Mitättömät äänet yhteensä",
            73: "Laskentavaihe",
            83: "Äänioikeutetut: ulkomailla asuvat suomalaiset",
            99: "Vaalipäivänä äänestäneet: muiden maiden kansalaiset",
            113: "Mitättömät ennakkoäänet: tyhjä äänestyslippu",
        },
        PUO: {
            11: "Puolue",
            19: "Pienin ehdokasnumero",
            30: "Osuus äänistä 1. vertailuvaalissa (%)",
            41: "Äänet yhteensä",
            44: "Osuus äänistä (%)",
            45: "Paikat",
            48: "Paikkamuutos 1. vertailuvaalista",
            51: "Laskennan tila",
        },
        EHD: {
            12: "Puolue",
            15: "Ehdokasnumero",
            21: "Ikä vaalipäivänä",
            30: "Aluevaltuutettu",
            35: "Äänet yhteensä",
            39: "Valintatieto",
            42: "Lopullinen sija",
        },
    }
    for url, numbers in expected.items():
        layout = vaalitulos.layout_for(url)
        assert layout is not None
        for number, name in numbers.items():
            assert layout.columns[number - 1].name == name


async def test_tuntematon_alue(public: sqlite3.Connection) -> None:
    data = await _call({"dataset_id": "tulospalvelu-kv-2025", "area": "Atlantis"})
    assert data["error"]["code"] == "unknown_area"


# --- verkko ---


async def test_verkkovirhe_nousee_httpx_virheena(public: sqlite3.Connection) -> None:
    async def fake(url: str, client: Any = None) -> AsyncIterator[bytes]:
        raise httpx.ReadTimeout("hidas")
        yield b""

    with patch.object(csvzip, "_chunks", fake):
        data = await _call({"dataset_id": "tulospalvelu-kv-2025"})
    assert data["error"]["code"] == "timeout"


# --- muut CSV:n lukijat ---


async def test_esikatselu_ja_skeemaprobe_purkavat_paketin() -> None:
    from aura.probe import tabular
    from aura.probe.types import ProbeStatus

    async with httpx.AsyncClient() as client:
        with serve(make_zip(EHD_CSV)):
            res = await tabular.probe({"url": EHD, "format": "CSV"}, client)
    assert res.status is ProbeStatus.OK
    names = [f[0] for f in res.fields]
    assert len(names) == 45  # kaikki sarakkeet, ei vain ydintä
    assert "Vertausluku" in names


async def test_vanha_query_data_suodattaa_paketin() -> None:
    from aura.tools.data import _query_csv

    with serve(make_zip(EHD_CSV)):
        body = await _query_csv(EHD, {"Kuntanumero": ["091"], "Alueen tyyppi": ["K"]}, None, 5)
    assert "Kurki" in body and "Äijälä" not in body


async def test_web_esikatselu(public: sqlite3.Connection) -> None:
    from aura.web.routes.api import _zipped_csv_preview

    with serve(make_zip(EHD_CSV)):
        data = await _zipped_csv_preview(EHD, 2)
    assert data["type"] == "csv"
    assert "Sukunimi" in data["headers"] and len(data["rows"]) == 2
    assert all(isinstance(c, str) for row in data["rows"] for c in row)
