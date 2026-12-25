"""Oikeusministeriön vaalitulostiedostojen sarakkeet ja aluerajaus.

Tulospalvelun CSV-tiedostoissa **ei ole otsikkoriviä**. Sarakkeet on kuvattu
vaalikohtaisissa PDF:issä (``tulospalvelu.vaalit.fi/<vaali>/ohje/``), ja ne
on kirjoitettu tähän niiden mukaan. Kuvaukset 2012–2025 verrattiin kenttä
kentältä 25.12.2026: sarakkeiden määrä, järjestys ja merkitys ovat samat
kaikissa vaaleissa, joten kolme sarakejakoa riittää. Ainoa ero on kenttä 30:
ennen vuotta 2022 "maakuntavaltuutettu", joka ei ollut käytössä. **Koodit
eivät ole samat**: vaalipiirien numerointi vaihtui 2015 ja tasokoodin ``R``
merkitys 2025 (``_district_level``, ``_DISTRICTS_BEFORE_2015``).

Arvojen esitys on lähteen oma: luvut etunollilla, prosentit ilman
desimaalipilkkua (``0468`` = 46,8) ja vertausluku kolmella desimaalilla.
"""

from __future__ import annotations

import re
import sqlite3
import urllib.parse
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from aura.areas import _name_candidates, resolve_area

HOST = "tulospalvelu.vaalit.fi"

_FILE = re.compile(r"/([A-Z]+-\d{4}(?:_\d)?)/[a-z0-9_-]+_(ehd|puo|alu)_maa\.csv\.zip$")

LEVEL = "Alueen tyyppi"
MUNICIPALITY = "Kuntanumero"
DISTRICT = "Vaalipiirin/hyvinvointialueen numero"

#: Sarakkeen laji: teksti, koodi (täsmällinen, etunollat säilyvät), luku,
#: prosentti (yksi desimaali) tai vertausluku (kolme desimaalia).
TEXT, CODE, INT, PERCENT, QUOTIENT = "text", "code", "int", "percent", "quotient"
_DIVISOR = {PERCENT: 10, QUOTIENT: 1000}


@dataclass(frozen=True)
class Column:
    name: str
    kind: str = TEXT
    #: Koodi → selite. Selite näytetään arvona, ja suodatin hyväksyy kummankin.
    labels: Mapping[str, str] = field(default_factory=dict)

    def value(self, raw: str) -> Any:
        """Kentän arvo: tyhjä ja tähdet (``***`` = ei koske tasoa) ovat None."""
        text = raw.strip()
        if not text or not text.strip("*"):
            return None
        if self.labels:
            return self.labels.get(text, text)
        if self.kind in (TEXT, CODE):
            return text
        try:
            number = int(text)
        except ValueError:
            return text
        divisor = _DIVISOR.get(self.kind)
        return number / divisor if divisor else number

    def accepts(self, wanted: list[str]) -> Any:
        """Ehto raa'alle kentälle. Koodit ja luvut täsmällisesti, tekstit osittain.

        Osittainen vertailu koodiin olisi väärin: "91" osuisi kuntaan 491 ja
        "valittu" arvoon "ei valittu".
        """
        values = [str(w).strip().lower() for w in wanted]
        if self.kind == TEXT and not self.labels:
            return lambda raw: any(v in raw.lower() for v in values)
        if self.labels:
            codes = {k.lower() for k, label in self.labels.items() if label.lower() in values}
            allowed = codes | set(values)
            return lambda raw: raw.strip().lower() in allowed
        if self.kind == CODE:
            stripped = {v.lstrip("0") or "0" for v in values}
            return lambda raw: (raw.strip().lower().lstrip("0") or "0") in stripped and bool(
                raw.strip()
            )
        numbers = {_number(v) for v in values}
        return lambda raw: self.value(raw) in numbers


def _number(text: str) -> float | None:
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


@dataclass(frozen=True)
class Layout:
    election: str
    kind: str
    columns: tuple[Column, ...]
    #: Sarakkeet jotka näytetään, kun käyttäjä ei valitse itse.
    core: tuple[str, ...]


def _columns(spec: str) -> Iterator[Column]:
    """``nimi|laji`` riveittäin; laji puuttuu = teksti."""
    for line in spec.strip().splitlines():
        name, _, kind = line.strip().partition("|")
        yield Column(name, kind or TEXT, _LABELS.get(name, {}))


_LABELS: dict[str, dict[str, str]] = {
    LEVEL: {
        "A": "äänestysalue",
        "K": "kunta",
        "V": "vaalipiiri",
        "R": "hyvinvointialue",
        "M": "koko maa",
    },
    "Vaalilaji": {
        "PV": "presidentinvaali",
        "E": "eduskuntavaalit",
        "K": "kuntavaalit",
        "EPV": "europarlamenttivaalit",
        "AV": "aluevaalit",
    },
    "Sukupuoli": {"1": "mies", "2": "nainen"},
    # 0 = tieto on vain ehdokasasettelutasolla, ei tällä rivillä.
    "Valintatieto": {
        "0": "ei tietoa tällä aluetasolla",
        "1": "valittu",
        "2": "varalla",
        "3": "ei valittu",
        "4": "ei vaalikelpoinen",
    },
    "Laskennan tila": {"K": "laskenta kesken", "V": "valmis"},
    "Laskentavaihe": {"A": "alustava laskenta", "T": "tarkastuslaskenta"},
    "Kuntamuoto": {"1": "kaupunki", "2": "muu kunta"},
    "Kunnan kielisuhde": {
        "1": "suomi",
        "2": "ruotsi",
        "3": "suomi+ruotsi",
        "4": "ruotsi+suomi",
    },
}

_ID = f"""
Vaalilaji|code
{DISTRICT}|code
{MUNICIPALITY}|code
{LEVEL}|code
Äänestysaluetunnus|code
Vaalipiirin/hyvinvointialueen lyhenne|code
Vaalipiirin/hyvinvointialueen lyhenne ruotsiksi|code
"""

_CANDIDATES = (
    _ID
    + """
Pysyvä puoluetunniste|code
Vakiopuoluenumero|code
Listajärjestysnumero|int
Vaaliliittonumero|int
Puolue|code
Puolue ruotsiksi|code
Puolue englanniksi|code
Ehdokasnumero|code
Alueen nimi
Alueen nimi ruotsiksi
Etunimi
Sukunimi
Sukupuoli|code
Ikä vaalipäivänä|int
Ammatti
Kotikunnan koodi|code
Kotikunta
Kotikunta ruotsiksi
Ehdokkaan kieli|code
Europarlamentaarikko|code
Kansanedustaja|code
Kunnanvaltuutettu|code
Aluevaltuutettu|code
1. vertailuvaali|code
Äänet 1. vertailuvaalissa|int
Ennakkoäänet|int
Vaalipäivän äänet|int
Äänet yhteensä|int
Osuus ennakkoäänistä (%)|percent
Osuus vaalipäivän äänistä (%)|percent
Osuus äänistä (%)|percent
Valintatieto|code
Vertausluku|quotient
Sija|int
Lopullinen sija|int
Laskennan tila|code
Laskentavaihe|code
Viimeisin päivitys|code
"""
)

_PARTIES = (
    _ID
    + """
Pysyvä puoluetunniste|code
Vakiopuoluenumero|code
Listajärjestysnumero|int
Puolue|code
Puolue ruotsiksi|code
Puolue englanniksi|code
Alueen nimi
Alueen nimi ruotsiksi
Puolueen nimi
Puolueen nimi ruotsiksi
Puolueen nimi englanniksi
Pienin ehdokasnumero|int
Suurin ehdokasnumero|int
Vaaliliittonumero|int
Vaaliliitto
Vaaliliitto ruotsiksi
1. vertailuvaali|code
Ennakkoäänet 1. vertailuvaalissa|int
Vaalipäivän äänet 1. vertailuvaalissa|int
Äänet 1. vertailuvaalissa|int
Osuus ennakkoäänistä 1. vertailuvaalissa (%)|percent
Osuus vaalipäivän äänistä 1. vertailuvaalissa (%)|percent
Osuus äänistä 1. vertailuvaalissa (%)|percent
Paikat 1. vertailuvaalissa|int
2. vertailuvaali|code
Ennakkoäänet 2. vertailuvaalissa|int
Vaalipäivän äänet 2. vertailuvaalissa|int
Äänet 2. vertailuvaalissa|int
Osuus ennakkoäänistä 2. vertailuvaalissa (%)|percent
Osuus vaalipäivän äänistä 2. vertailuvaalissa (%)|percent
Osuus äänistä 2. vertailuvaalissa (%)|percent
Ennakkoäänet|int
Vaalipäivän äänet|int
Äänet yhteensä|int
Osuus ennakkoäänistä (%)|percent
Osuus vaalipäivän äänistä (%)|percent
Osuus äänistä (%)|percent
Paikat|int
Äänimäärän muutos 1. vertailuvaalista|int
Ääniosuuden muutos 1. vertailuvaalista|percent
Paikkamuutos 1. vertailuvaalista|int
Äänimäärän muutos 2. vertailuvaalista|int
Ääniosuuden muutos 2. vertailuvaalista|percent
Laskennan tila|code
Laskentavaihe|code
Viimeisin päivitys|code
"""
)


def _comparison(n: int) -> str:
    """Aluetiedoston vertailuvaalin kentät 22–28 / 30–36."""
    return f"""
{n}. vertailuvaali|code
Äänioikeutetut Suomessa asuvat {n}. vertailuvaalissa|int
Ennakkoäänestysprosentti Suomessa asuvat {n}. vertailuvaalissa|percent
Vaalipäivän äänestysprosentti Suomessa asuvat {n}. vertailuvaalissa|percent
Äänestysprosentti Suomessa asuvat {n}. vertailuvaalissa|percent
Hyväksytyt äänet {n}. vertailuvaalissa|int
Mitättömät äänet {n}. vertailuvaalissa|int
"""


def _with_men(*names: str) -> str:
    return "\n".join(f"{n}|int\n{n}, miehet|int" for n in names)


_GROUPS = (
    "Suomessa asuvat suomalaiset",
    "muut EU-kansalaiset",
    "Norjan ja Islannin kansalaiset",
    "muiden maiden kansalaiset",
)

#: Mitättömyyden perusteet 1–7 virallisen kuvauksen mukaan.
_INVALID_REASONS = (
    "vaalikuoressa muuta kuin yksi vaalilippu",
    "vaalikuoressa asiaton merkintä",
    "muu kuin virallinen äänestyslippu",
    "leimaamaton äänestyslippu",
    "ehdokkaan numero epäselvä",
    "asiaton merkintä äänestyslipussa",
    "tyhjä äänestyslippu",
)

_AREAS = "\n".join(
    [
        _ID.strip(),
        """Toiseen alueeseen yhdistetty äänestysalue|code
Ennakko- ja vaalipäivän äänet yhdistetty|code
Alueen nimi
Alueen nimi ruotsiksi
Kuntamuoto|code
Kunnan kielisuhde|code
Äänioikeutetut yhteensä|int
Äänioikeutetut miehet|int
Äänioikeutetut naiset|int
Äänioikeutetut Suomessa asuvat|int
Äänioikeutetut Suomessa asuvat miehet|int
Äänioikeutetut Suomessa asuvat naiset|int
Valittavien lukumäärä|int
Äänestysalueiden lukumäärä|int""",
        _comparison(1).strip(),
        "Valittavien lukumäärä 1. vertailuvaalissa|int",
        _comparison(2).strip(),
        _with_men(
            "Ennakkoon äänestäneet",
            "Vaalipäivänä äänestäneet",
            "Äänestäneet yhteensä",
            "Ennakkoon äänestäneet Suomessa asuvat",
            "Vaalipäivänä äänestäneet Suomessa asuvat",
            "Äänestäneet Suomessa asuvat yhteensä",
            "Ennakkoon äänestäneet ulkomailla asuvat suomalaiset",
            "Vaalipäivänä äänestäneet ulkomailla asuvat suomalaiset",
            "Äänestäneet ulkomailla asuvat suomalaiset yhteensä",
        ),
        """Ennakkoäänestysprosentti|percent
Vaalipäivän äänestysprosentti|percent
Äänestysprosentti|percent
Ennakkoäänestysprosentti Suomessa asuvat|percent
Vaalipäivän äänestysprosentti Suomessa asuvat|percent
Äänestysprosentti Suomessa asuvat|percent
Ennakkoäänestysprosentti ulkomailla asuvat suomalaiset|percent
Vaalipäivän äänestysprosentti ulkomailla asuvat suomalaiset|percent
Äänestysprosentti ulkomailla asuvat suomalaiset|percent
Hyväksytyt ennakkoäänet|int
Hyväksytyt vaalipäivän äänet|int
Hyväksytyt äänet yhteensä|int
Mitättömät ennakkoäänet|int
Mitättömät vaalipäivän äänet|int
Mitättömät äänet yhteensä|int
Ennakkoäänistä laskettu (%)|percent
Vaalipäivän äänistä laskettu (%)|percent
Äänistä laskettu (%)|percent
Laskentavaihe|code
Viimeisin päivitys|code""",
        _with_men(
            "Äänioikeutetut: Suomessa asuvat suomalaiset",
            "Äänioikeutetut: muut EU-kansalaiset",
            "Äänioikeutetut: Norjan ja Islannin kansalaiset",
            "Äänioikeutetut: muiden maiden kansalaiset",
            "Äänioikeutetut: ulkomailla asuvat suomalaiset",
        ),
        "\n".join(
            _with_men(f"Ennakkoon äänestäneet: {g}", f"Vaalipäivänä äänestäneet: {g}")
            for g in _GROUPS
        ),
        "\n".join(
            f"Mitättömät ennakkoäänet: {r}|int\nMitättömät vaalipäivän äänet: {r}|int"
            for r in _INVALID_REASONS
        ),
    ]
)

_NON_EMPTY = {
    "ehd": _CANDIDATES,
    "puo": _PARTIES,
    "alu": _AREAS,
}
_COLUMNS = {
    kind: tuple(_columns("\n".join(x for x in spec.splitlines() if x.strip())))
    for kind, spec in _NON_EMPTY.items()
}
_CORE = {
    "ehd": (
        LEVEL,
        MUNICIPALITY,
        "Alueen nimi",
        "Ehdokasnumero",
        "Etunimi",
        "Sukunimi",
        "Puolue",
        "Ennakkoäänet",
        "Vaalipäivän äänet",
        "Äänet yhteensä",
        "Osuus äänistä (%)",
        "Valintatieto",
        "Lopullinen sija",
    ),
    "puo": (
        LEVEL,
        MUNICIPALITY,
        "Alueen nimi",
        "Puolue",
        "Puolueen nimi",
        "Äänet yhteensä",
        "Osuus äänistä (%)",
        "Paikat",
        "1. vertailuvaali",
        "Ääniosuuden muutos 1. vertailuvaalista",
        "Paikkamuutos 1. vertailuvaalista",
    ),
    "alu": (
        LEVEL,
        MUNICIPALITY,
        "Alueen nimi",
        "Äänioikeutetut yhteensä",
        "Äänestäneet yhteensä",
        "Äänestysprosentti",
        "Hyväksytyt äänet yhteensä",
        "Mitättömät äänet yhteensä",
        "Valittavien lukumäärä",
        "Laskentavaihe",
    ),
}


def layout_for(url: str) -> Layout | None:
    """Tulostiedoston sarakejako, tai None jos osoite ei ole tulospalvelun CSV."""
    split = urllib.parse.urlsplit(url)
    match = _FILE.search(split.path)
    if split.hostname != HOST or match is None:
        return None
    election, kind = match.groups()
    level, code = _district_level(election)
    labels = {**_LABELS[LEVEL], code: level}
    columns = tuple(replace(c, labels=labels) if c.name == LEVEL else c for c in _COLUMNS[kind])
    return Layout(election, kind, columns, _CORE[kind])


def _district_level(election: str) -> tuple[str, str]:
    """Kunnan ja koko maan välinen taso: (Auran taso, tiedoston koodi).

    Hyvinvointialueet ovat käytössä aluevaaleissa ja niiden kanssa yhtä aikaa
    toimitettavissa kuntavaaleissa (vuodesta 2025), muissa vaalipiirit.
    Kuntavaaleissa 2012 ja 2017 vaalipiirin koodi on poikkeuksellisesti ``R``
    (tarkistettu kaikista 16 aluetiedostosta 25.12.2026).
    """
    kind, _, year = election.partition("-")
    if kind == "AV" or (kind == "KV" and int(year[:4]) >= 2025):
        return "hyvinvointialue", "R"
    return "vaalipiiri", "R" if election in ("KV-2012", "KV-2017") else "V"


#: Vaalipiirit ennen vuoden 2015 uudistusta. Numerot 08–15 tarkoittivat eri
#: piirejä kuin nyt: 13 oli Keski-Suomi, nykyisin Lappi.
_DISTRICTS_BEFORE_2015 = {
    "01": "Helsingin vaalipiiri",
    "02": "Uudenmaan vaalipiiri",
    "03": "Varsinais-Suomen vaalipiiri",
    "04": "Satakunnan vaalipiiri",
    "05": "Ahvenanmaan maakunnan vaalipiiri",
    "06": "Hämeen vaalipiiri",
    "07": "Pirkanmaan vaalipiiri",
    "08": "Kymen vaalipiiri",
    "09": "Etelä-Savon vaalipiiri",
    "10": "Pohjois-Savon vaalipiiri",
    "11": "Pohjois-Karjalan vaalipiiri",
    "12": "Vaasan vaalipiiri",
    "13": "Keski-Suomen vaalipiiri",
    "14": "Oulun vaalipiiri",
    "15": "Lapin vaalipiiri",
}


def _districts(conn: sqlite3.Connection, election: str, level: str) -> dict[str, str]:
    if level == "vaalipiiri" and int(election.partition("-")[2][:4]) < 2015:
        return _DISTRICTS_BEFORE_2015
    rows = conn.execute("SELECT code, name_fi FROM ref_areas WHERE level = ?", (level,))
    return {str(code): str(name) for code, name in rows}


def _find_district(districts: Mapping[str, str], level: str, area: str) -> str | None:
    """Piirin koodi: "Lapin vaalipiiri" tai "Lappi" (taso on osa virallista nimeä)."""
    wanted = {c.lower() for c in _name_candidates(area.strip())}
    for code, name in sorted(districts.items()):
        stem = name.removesuffix(f" {level}").removesuffix(" maakunnan")
        if area.strip().lower() == name.lower() or wanted & {
            c.lower() for c in _name_candidates(stem)
        }:
            return code
    return None


def _former_code(conn: sqlite3.Connection, area: str) -> str | None:
    """Lakkautetun kunnan oma koodi nimestä tai koodista."""
    for name in _name_candidates(area.strip()):
        row = conn.execute(
            "SELECT old_code FROM ref_municipality_changes"
            " WHERE old_name_fi = ? COLLATE NOCASE OR old_code = ?",
            (name, name),
        ).fetchone()
        if row:
            return str(row[0])
    return None


def area_filters(
    conn: sqlite3.Connection, url: str, area: str
) -> tuple[dict[str, list[str]], str] | None:
    """Alue → tulostiedoston suodattimet ja selite. None = aluetta ei tunnistettu.

    Suodatin valitsee alueen **oman** tulosrivin, ei sen äänestysalueita:
    kunnan rivi on jo niiden summa. "Pirkanmaa" tarkoittaa tiedoston omaa
    tasoa, eli hyvinvointialuetta tai vaalipiiriä vaalin mukaan.
    """
    layout = layout_for(url)
    if layout is None:
        return None
    level, level_code = _district_level(layout.election)
    districts = _districts(conn, layout.election, level)
    named = area.strip().lower().endswith(("vaalipiiri", "hyvinvointialue"))
    match = None if named else resolve_area(conn, area, levels=("koko_maa", "kunta"))
    if match is None or match.note:
        # Huomautus = tulkittiin lakkautetuksi kunnaksi. Elävä alue voittaa:
        # "Lappi" on vaalipiiri eikä vuonna 2009 Raumaan liitetty kunta.
        district = _find_district(districts, level, area)
        if district:
            label = f"{districts[district]} ({district})"
            return {DISTRICT: [district], LEVEL: [level_code]}, label
    if match is None:
        return None
    found = match.area
    if found.level == "koko_maa":
        return {LEVEL: ["M"]}, "koko maa"
    codes = [found.code]
    label = f"kunta {found.name_fi} ({found.code})"
    old = _former_code(conn, area) if match.note else None
    if old:
        # Vanhoissa vaaleissa lakkautetulla kunnalla on oma tulosrivinsä.
        codes.append(old)
        label += f" ja ennen kuntaliitosta {area.strip()} ({old})"
    return {MUNICIPALITY: codes, LEVEL: ["K"]}, label
