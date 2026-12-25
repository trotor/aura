"""Alueen nimi hakukyselyssä: "väestö Tampere", "kuntavaalit Oulussa".

Käyttäjä kirjoittaa alueen kyselyyn eikä ``region``-parametriin. Sellaisenaan
nimi on vain yksi hakusana muiden joukossa: "väestö Tampere" nosti kärkeen
Tampereen arseeniriskialueet, koska valtakunnallinen väestötaulu ei mainitse
Tamperetta kuvauksessaan (Tampere on sen dimensioarvo).

**Nimi ei korvaa kyselyä.** Aineisto, jonka otsikossa ovat kaikki sanat, on
paras osuma ("Kuntavaalit, Oulun vaalipiiri"), ja aluerajaus kadottaisi sen.
Siksi tulokset kootaan kolmessa osassa (``search_with_area``).

**Tunnistus on varovainen.** Moni kunnannimi on tavallinen sana: Kolari,
Virrat, Multia. Väärä tulkinta rajaisi haun väärin, puuttuva tulkinta jättää
sen ennalleen.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from aura.areas import AreaMatch, members, resolve_area
from aura.database import _has_lemma_column, build_dataset_filters
from aura.decompound import load_lexicon
from aura.lemmatize import build_fts_query, lemma, tokenize
from aura.vocabularies import synonym_variants_ranked

#: Tasot jotka tunnistetaan kyselystä. Seutukunta ja suuralue ovat
#: samannimisiä kuin kunnat ja maakunnat, joten ne eivät toisi mitään.
_LEVELS = ("kunta", "maakunta", "hyvinvointialue")

#: Kunnat, joiden nimi on myös tavallinen sana (myös taivutettuna). Näissä
#: vaaditaan iso alkukirjain muualla kuin kyselyn alussa. Sama koskee kaikkia
#: lakkautettuja kuntia (Pohja, Eno, Kisko, Ruukki, Karjala).
_COMMON_WORDS = frozenset(
    {
        "aura",
        "ii",
        "kannus",
        "kolari",
        "luoto",
        "multia",
        "nokia",
        "perho",
        "rusko",
        "salla",
        "salo",
        "simo",
        "vaala",
        "virrat",
    }
)

#: Genetiivi + tällainen sana on laitoksen tai paikan nimi, ei aluerajaus:
#: "Tampereen yliopisto", "Helsingin seudun liikenne".
_NAME_HEADS = (
    "yliopisto",
    "ammattikorkeakoulu",
    "seutu",
    "seudun",
    "satama",
    "lentoasema",
    "käräjäoikeus",
    "hovioikeus",
    "hallinto-oikeus",
    "hiippakunta",
    "vaalipiiri",
)

#: Sana heti alueen perässä joka kuuluu alueen nimeen: vartalo → taso.
_LEVEL_WORDS = (
    ("hyvinvointialue", "hyvinvointialue"),
    ("maakun", "maakunta"),
    ("kunta", "kunta"),
    ("kunna", "kunta"),
    ("kaupun", "kunta"),
)

#: Pisin taivutuspääte: Uudellamaalla on kuusi merkkiä pidempi kuin Uusimaa.
#: Pidempi sana on eri sana, jonka lemmatisoija palautti väärin
#: ("lopettaneiden" → Loppi).
_MAX_ENDING = 6

#: Täyden kyselyn tulosikkuna. Vakio, jotta sivutus pysyy johdonmukaisena.
_WINDOW = 200

_WORD = re.compile(r"\S+")
_EDGE = ".,;:!?()\"'”“"


@dataclass(frozen=True)
class QueryArea:
    """Kyselystä tunnistettu alue."""

    match: AreaMatch
    #: Kysely ilman alueen nimeä.
    rest: str
    #: Alueen nimi niin kuin käyttäjä kirjoitti sen.
    text: str


def _level_word(word: str) -> str | None:
    """Tason nimi, jos sana on "hyvinvointialueen", "kaupungissa" tms."""
    for stem, level in _LEVEL_WORDS:
        if word.lower().startswith(stem) and len(word) - len(stem) <= _MAX_ENDING:
            return level
    return None


def _resolve_word(conn: sqlite3.Connection, word: str, first: bool) -> AreaMatch | None:
    if len(word) < 2 or not word[0].isalpha():
        return None
    match = resolve_area(conn, word, levels=_LEVELS)
    if match is None:
        return None
    name = match.area.name_fi.lower()
    if not match.note and len(word) - len(name) > _MAX_ENDING:
        return None
    # Monikko ei ole paikannimi: "lahdet" on lahti, ei Lahti.
    if word.lower().endswith("t") and not name.endswith("t"):
        return None
    ambiguous = name in _COMMON_WORDS or bool(match.note)
    if ambiguous and (first or not word[0].isupper()):
        return None
    return match


def _resolve_level(conn: sqlite3.Connection, word: str, level: str) -> AreaMatch | None:
    """ "Pirkanmaan" + hyvinvointialue: taso on osa virallista nimeä."""
    return resolve_area(conn, word, levels=(level,)) or resolve_area(
        conn, f"{word} {level}", levels=(level,)
    )


def detect_area(conn: sqlite3.Connection, query: str) -> QueryArea | None:
    """Tunnista kyselystä yksi alue, tai None.

    Ei tulkintaa, jos alueita on useita (vertailu) tai jos jäljelle ei jäisi
    hakusanaa.
    """
    words = [w.strip(_EDGE) for w in _WORD.findall(query)]
    found: list[tuple[int, int, AreaMatch]] = []
    i = 0
    while i < len(words):
        match = _resolve_word(conn, words[i], first=i == 0) if words[i] else None
        if match is None:
            i += 1
            continue
        following = words[i + 1].lower() if i + 1 < len(words) else ""
        if words[i].lower().endswith("n") and following.startswith(_NAME_HEADS):
            return None
        end = i + 1
        level = _level_word(following)
        if level:
            match = _resolve_level(conn, words[i], level) or match
            end = i + 2
        found.append((i, end, match))
        i = end
    if len({(m.area.level, m.area.code) for _, _, m in found}) != 1:
        return None
    used = {k for start, end, _ in found for k in range(start, end)}
    rest = " ".join(w for k, w in enumerate(words) if k not in used and w)
    if not tokenize(rest):
        return None
    start, end, match = found[0]
    return QueryArea(match, rest, " ".join(words[start:end]))


def region_names(conn: sqlite3.Connection, match: AreaMatch) -> list[str]:
    """Nimet joilla alueen aineistot on merkitty: alueen kunnat ja maakunta itse."""
    names = [a.name_fi for a in members(conn, match.area)]
    if match.area.level != "kunta" or not names:
        names.append(match.area.name_fi)
    return names


def _title_covers(row: dict[str, Any], wanted: set[str]) -> bool:
    title = str(row.get("title_fi") or row.get("title") or "")
    return wanted <= {lemma(t) for t in tokenize(title)}


def _strict_ids(conn: sqlite3.Connection, query: str) -> set[str]:
    """Aineistot joihin kyselyn tai sen arkisanamuunnelman jokainen sana osuu."""
    has_lemmas = _has_lemma_column(conn)
    lexicon = load_lexicon(conn) if has_lemmas else None
    ids: set[str] = set()
    for text in (query, *(variant for variant, _ in synonym_variants_ranked(query, lexicon))):
        expression = build_fts_query(
            text, strict=True, lemma_column="lemmas" if has_lemmas else None
        )
        if not expression:
            continue
        rows = conn.execute(
            "SELECT d.id FROM datasets_fts JOIN datasets d ON d.rowid = datasets_fts.rowid"
            " WHERE datasets_fts MATCH ?",
            (expression,),
        )
        ids.update(str(r[0]) for r in rows)
    return ids


def _inside(conn: sqlite3.Connection, ids: list[str], names: list[str]) -> set[str]:
    """Aineistot jotka täyttävät saman aluerajauksen kuin ``region``-parametri."""
    if not ids:
        return set()
    conditions, params = build_dataset_filters(region_names=names)
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT d.id FROM datasets d WHERE d.id IN ({marks}) AND {' AND '.join(conditions)}",
        [*ids, *params],
    )
    return {str(r[0]) for r in rows}


def search_with_area(
    conn: sqlite3.Connection,
    query: str,
    found: QueryArea,
    search: Callable[..., list[dict[str, Any]]],
    *,
    limit: int,
    offset: int = 0,
    **filters: Any,
) -> list[dict[str, Any]]:
    """Hae alueen kanssa. Järjestys:

    1. täyden kyselyn osumat joiden otsikossa ovat kaikki sanat
    2. kysely ilman alueen nimeä, rajattuna alueeseen
    3. muut täyden kyselyn osumat

    Kohtaan 2 kelpaavat vain osumat jotka vastaavat koko loppukyselyyn tai sen
    sanastomuunnelmaan (``_strict_ids``); löysät jäävät viimeisiksi. Mitattu
    25.12.2026: kaikkien osumien nostaminen pudotti kysymyssetin nDCG@10:n
    0,494 → 0,430, ja "luomutuottajat Kainuu" sai kärkeensä
    hoitotukitilastoja luomurekisterin ohi.

    Riveillä on lisäkenttä ``matches_area``: täyttikö aineisto aluerajauksen.
    """
    window = max(_WINDOW, limit + offset)
    full = search(conn, query, limit=window, **filters)
    filters.pop("expanded_query", None)
    names = region_names(conn, found.match)
    local = search(conn, found.rest, limit=window, region_names=names, **filters)
    wanted = {lemma(t) for t in tokenize(query)}
    exact = [r for r in full if _title_covers(r, wanted)]
    strict = _strict_ids(conn, found.rest)
    first = [r for r in local if str(r["id"]) in strict]
    merged: dict[str, dict[str, Any]] = {}
    for row in [*exact, *first, *full, *local]:
        merged.setdefault(str(row["id"]), row)
    page = list(merged.values())[offset : offset + limit]
    inside = _inside(conn, [str(r["id"]) for r in page], names)
    return [{**row, "matches_area": str(row["id"]) in inside} for row in page]
