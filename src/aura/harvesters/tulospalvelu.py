"""Harvester oikeusministeriön vaalitulospalvelulle."""

from __future__ import annotations

from typing import Any

from aura.harvesters.static import StaticHarvester

BASE = "https://tulospalvelu.vaalit.fi"

# Tulostasot: ehdokkaat, puolueet ja valitsijayhdistykset, alueet
_LEVELS = [
    ("ehd", "ehdokaskohtaiset tulokset"),
    ("puo", "puolueiden ja valitsijayhdistysten tulokset"),
    ("alu", "aluekohtaiset tulokset"),
]

_FORMATS = ["csv", "xml"]

# Sivuston oma käyttöehto sanatarkasti. Ei CC BY 4.0: se olisi väite jota
# lähde ei tue. _make_dataset() asettaisi oletuksena cc-by-4.0, joten
# oletus ohitetaan tässä.
LICENSE_ID = "other-open"
LICENSE_TITLE = "Tiedot ovat julkisia ja vapaasti käytettävissä"

# Vain vaalit joilla on varmennettu lataus (jokainen osoite HTTP 200,
# 2026-12-25). Presidentinvaalien lataukset puuttuivat vielä 2026-07-29.
# Pois jäävät EKV-2011 ja TPV-2012_1 (ei latauksia) sekä TPV-2018_2 (vaali
# ratkesi ensimmäisellä kierroksella). Presidentinvaalissa ei ole
# puoluetiedostoa.
_PRESIDENTIAL = ["presidentinvaali", "presidentinvaalit", "tasavallan presidentin vaali"]
_NO_PARTIES = ("ehd", "alu")

_ELECTIONS: list[dict[str, Any]] = [
    {
        "code": "E-2015",
        "title": "Eduskuntavaalit 2015",
        "keywords": ["eduskuntavaalit", "2015"],
    },
    {
        "code": "EKV-2019",
        "title": "Eduskuntavaalit 2019",
        "keywords": ["eduskuntavaalit", "2019"],
    },
    {
        "code": "EKV-2023",
        "title": "Eduskuntavaalit 2023",
        "keywords": ["eduskuntavaalit", "2023"],
    },
    {
        "code": "KV-2012",
        "title": "Kuntavaalit 2012",
        "keywords": ["kuntavaalit", "2012"],
    },
    {
        "code": "KV-2017",
        "title": "Kuntavaalit 2017",
        "keywords": ["kuntavaalit", "2017"],
    },
    {
        "code": "KV-2021",
        "title": "Kuntavaalit 2021",
        "keywords": ["kuntavaalit", "2021"],
    },
    {
        "code": "KV-2025",
        "title": "Kuntavaalit 2025",
        "keywords": ["kuntavaalit", "2025"],
    },
    {
        "code": "AV-2022",
        "title": "Aluevaalit 2022",
        "keywords": ["aluevaalit", "hyvinvointialue", "2022"],
    },
    {
        "code": "AV-2025",
        "title": "Aluevaalit 2025",
        "keywords": ["aluevaalit", "hyvinvointialue", "2025"],
    },
    {
        "code": "EPV-2014",
        "title": "Europarlamenttivaalit 2014",
        "keywords": ["europarlamenttivaalit", "EU-vaalit", "2014"],
    },
    {
        "code": "EPV-2019",
        "title": "Europarlamenttivaalit 2019",
        "keywords": ["europarlamenttivaalit", "EU-vaalit", "2019"],
    },
    {
        "code": "EPV-2024",
        "title": "Europarlamenttivaalit 2024",
        "keywords": ["europarlamenttivaalit", "EU-vaalit", "2024"],
    },
    {
        "code": "TPV-2012_2",
        "title": "Presidentinvaali 2012, 2. kierros",
        "keywords": [*_PRESIDENTIAL, "2012"],
        "levels": _NO_PARTIES,
    },
    {
        "code": "TPV-2018_1",
        "title": "Presidentinvaali 2018, 1. kierros",
        "keywords": [*_PRESIDENTIAL, "2018"],
        "levels": _NO_PARTIES,
    },
    {
        "code": "TPV-2024_1",
        "title": "Presidentinvaali 2024, 1. kierros",
        "keywords": [*_PRESIDENTIAL, "2024"],
        "levels": _NO_PARTIES,
    },
    {
        "code": "TPV-2024_2",
        "title": "Presidentinvaali 2024, 2. kierros",
        "keywords": [*_PRESIDENTIAL, "2024"],
        "levels": _NO_PARTIES,
    },
]


def _election_dataset(election: dict[str, Any]) -> dict[str, Any]:
    """Luo yhden vaalin tulosdatasetin konfiguraatio."""
    code = election["code"]
    low = code.lower()
    title = election["title"]
    levels = election.get("levels", ("ehd", "puo", "alu"))
    parties = "puo" in levels
    # Hyvinvointialueet korvaavat vaalipiirit alue- ja kuntavaaleissa 2025.
    wellbeing = code.startswith("AV-") or code == "KV-2025"
    district = "hyvinvointialueittain" if wellbeing else "vaalipiireittäin"
    scope = "ehdokas-, puolue- ja aluetasolla" if parties else "ehdokas- ja aluetasolla"

    # Tiedostot ovat vaalihakemiston juuressa. fi/-alihakemisto sisältää
    # vain HTML-sivut ja palauttaa latauksille 404.
    resources = [
        {
            "id": f"tulospalvelu-{low}-{level}-{fmt}",
            "name": f"{title} — {label} ({fmt.upper()}, zipattu)",
            "name_fi": f"{title} — {label} ({fmt.upper()}, zipattu)",
            # Sisällön muoto, ei pakkauksen: ``.csv.zip`` on kyseltävä
            # (aura.csvzip), ja ZIP jäisi haussa ei-kyseltäväksi.
            "format": fmt.upper(),
            "url": f"{BASE}/{code}/{low}_{level}_maa.{fmt}.zip",
        }
        for level, label in _LEVELS
        if level in levels
        for fmt in _FORMATS
    ]

    return {
        "id": f"tulospalvelu-{low}",
        "title": f"{title} — viralliset tulokset",
        "notes_fi": (
            f"{title}: oikeusministeriön viralliset vaalitulokset {scope}: äänet, "
            "ääniosuudet, valitut ja äänestysaktiivisuus. Tulokset ovat "
            f"äänestysalueittain, kunnittain, {district} ja koko maasta. CSV-tiedostoissa ei ole "
            "otsikkoriviä; query_source nimeää sarakkeet oikeusministeriön "
            "tiedostokuvauksen mukaan ja rajaa alueen area-parametrilla. "
            "Lähde: tulospalvelu.vaalit.fi (oikeusministeriö)."
        ),
        "keywords_fi": [
            "vaalitulokset",
            "vaalit",
            "äänestys",
            "ehdokkaat",
            *(["puolueet"] if parties else []),
            "oikeusministeriö",
            *election["keywords"],
        ],
        "license_id": LICENSE_ID,
        "license_title": LICENSE_TITLE,
        "resources": resources,
    }


class TulospalveluHarvester(StaticHarvester):
    """Kerää oikeusministeriön vaalitulospalvelun tulostiedostot.

    Tulospalvelu julkaisee jokaisen vaalin viralliset tulokset enintään
    kolmella tasolla (ehdokkaat, puolueet, alueet) sekä CSV- että XML-muodossa.
    Aineisto täydentää Tilastokeskuksen vaalitilastoja alkuperäisillä
    tulostiedostoilla.

    Käyttöehto sivustolla: "Tiedot ovat julkisia ja vapaasti käytettävissä."
    """

    name = "tulospalvelu"
    description = "Oikeusministeriön vaalitulospalvelu — viralliset vaalitulokset"
    url = "https://tulospalvelu.vaalit.fi"
    default_update_frequency = "vaaleittain"
    org_id = "oikeusministerio"
    org_name = "oikeusministerio"
    org_title = "Oikeusministeriö"

    datasets_config = [_election_dataset(e) for e in _ELECTIONS]
