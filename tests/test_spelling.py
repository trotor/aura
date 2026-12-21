"""Kirjoitusvirheen "tarkoititko"-ehdotus nollatulokselle."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest
from fastmcp import Client

from aura.database import init_db, upsert_dataset
from aura.decompound import Lexicon, reset_lexicon
from aura.models import Dataset
from aura.server import apply_tool_profile, mcp, reset_tool_profile
from aura.spelling import _distance, suggest_query

LEX = Lexicon(
    {
        "työttömyys": 40,
        "joukkoliikenne": 30,
        "aikataulu": 25,
        "asuntohinta": 12,
        "kunta": 900,
        "kanta": 50,
        "väestö": 300,
    },
    2000,
)


def test_etaisyys() -> None:
    assert _distance("kunta", "kanta", 2) == 1
    assert _distance("tyottomyys", "työttömyys", 2) == 2
    assert _distance("abc", "abcdef", 2) == 3


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("tyottomyys", "työttömyys"),
        ("joukkoliikene", "joukkoliikenne"),
        ("joukkoliikene aikatalu", "joukkoliikenne aikataulu"),
        ("väestä", "väestö"),
    ],
)
def test_korjaus(query: str, expected: str) -> None:
    assert suggest_query(query, LEX) == expected


@pytest.mark.parametrize(
    "query",
    [
        "työttömyys",  # tunnettu sana: ei korjattavaa
        "xyzzyq",  # ei mitään lähellä
        "2024",  # numero
        "ja",  # liian lyhyt
        "a b c d e f",  # liian pitkä kysely
        "",
    ],
)
def test_ei_ehdotusta(query: str) -> None:
    assert suggest_query(query, LEX) is None


def test_lyhyelle_sanalle_vain_yksi_muokkaus() -> None:
    # "kuuta" on yhden päässä sanasta "kunta"; "koota" kahden päässä.
    assert suggest_query("kuuta", LEX) == "kunta"
    assert suggest_query("koota", Lexicon({"kunta": 9}, 100)) is None


def test_tasatilanteessa_yleisin() -> None:
    # "kenta" on yhden päässä sekä "kunta"sta että "kanta"sta.
    assert suggest_query("kenta", LEX) == "kunta"


# --- find_data ---


@pytest.fixture()
def public() -> Iterator[sqlite3.Connection]:
    reset_lexicon()
    c = sqlite3.connect(":memory:", check_same_thread=False)
    c.row_factory = sqlite3.Row
    init_db(c)
    for i in range(3):
        upsert_dataset(
            c,
            Dataset(
                id=f"tyottomyys-{i}",
                name=f"tyottomyys-{i}",
                title=f"Työttömyys {i}",
                title_fi=f"Työttömyys {i}",
                keywords_fi=["työttömyys"],
                source="statfin",
            ),
        )
    c.commit()
    apply_tool_profile(mcp, profile="public")
    try:
        with patch("aura.server._get_conn", return_value=c):
            yield c
    finally:
        reset_tool_profile(mcp)
        reset_lexicon()


async def _find(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    async with Client(mcp) as client:
        result = await client.call_tool("find_data", args, raise_on_error=False)
    assert isinstance(result.structured_content, dict)
    return result.structured_content, result.content[0].text  # type: ignore[union-attr]


async def test_find_data_ehdottaa_korjausta(public: sqlite3.Connection) -> None:
    data, text = await _find({"query": "työttömyyz", "source": "statfin"})
    assert data["count"] == 0
    assert data["next_actions"][0] == {
        "tool": "find_data",
        "args": {"query": "työttömyys", "source": "statfin"},
        "why": "Tarkoititko: työttömyys",
    }
    assert "Tarkoititko 'työttömyys'?" in text


async def test_ei_ehdotusta_joka_ei_osu_suodattimilla(public: sqlite3.Connection) -> None:
    # Korjattu sana löytyy, mutta ei tästä lähteestä: ehdotus olisi tyhjä haku.
    data, _ = await _find({"query": "työttömyyz", "source": "hri.fi"})
    assert data["count"] == 0
    assert not any(a["tool"] == "find_data" for a in data["next_actions"])


async def test_osumat_eivat_saa_ehdotusta(public: sqlite3.Connection) -> None:
    data, _ = await _find({"query": "työttömyys"})
    assert data["count"] == 3
    assert not any("Tarkoititko" in n for n in data["notes"])
