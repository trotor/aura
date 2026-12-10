"""query_source: lähteen torjunta (401/403) on oma virheensä.

Tausta: lähde voi torjua juuri tämän palvelimen pyynnöt (CDN:n
palvelinosoite-esto antaa 403 kaikkiin polkuihin), vaikka sama pyyntö
toimii käyttäjän omalta koneelta. Pelkkä "Lähde vastasi HTTP 403" ei
kertonut sitä, eikä sitä, mistä aineiston saa silti.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import httpx
import jsonschema
import pytest
from fastmcp import Client

from aura import fetch
from aura.database import init_db, upsert_dataset
from aura.models import Dataset, Resource
from aura.server import apply_tool_profile, mcp, reset_tool_profile

CSV_URL = "https://lahde.example.fi/data/taulu.csv"


@pytest.fixture()
def public() -> Iterator[sqlite3.Connection]:
    c = sqlite3.connect(":memory:", check_same_thread=False)
    c.row_factory = sqlite3.Row
    init_db(c)
    upsert_dataset(
        c,
        Dataset(
            id="taulu",
            name="taulu",
            title="Taulu",
            source="avoindata.fi",
            resources=[Resource(id="t-csv", name="CSV", format="CSV", url=CSV_URL)],
        ),
    )
    c.commit()
    apply_tool_profile(mcp, profile="public")
    try:
        with patch("aura.server._get_conn", return_value=c):
            yield c
    finally:
        reset_tool_profile(mcp)


def _raising(status: int) -> Any:
    async def fake_csv(url: str, *args: Any, **kwargs: Any) -> fetch.Table:
        request = httpx.Request("GET", url)
        response = httpx.Response(status, request=request)
        raise httpx.HTTPStatusError("virhe", request=request, response=response)

    return fake_csv


async def _call() -> tuple[dict[str, Any], list[str]]:
    async with Client(mcp) as client:
        tools = {t.name: t for t in await client.list_tools()}
        result = await client.call_tool(
            "query_source", {"dataset_id": "taulu"}, raise_on_error=False
        )
    data = result.structured_content
    assert isinstance(data, dict)
    jsonschema.validate(data, tools["query_source"].output_schema)
    lines = result.content[0].text.splitlines()  # type: ignore[union-attr]
    assert len(lines) <= 5
    return data, lines


async def test_403_kertoo_torjunnan_ja_suoran_osoitteen(public: sqlite3.Connection) -> None:
    with patch.object(fetch, "fetch_csv", _raising(403)):
        data, lines = await _call()

    error = data["error"]
    assert error["code"] == "source_refused"
    assert "HTTP 403" in error["message"]
    assert "torjui tämän palvelimen" in error["hint"]
    assert CSV_URL in error["hint"]
    assert any(CSV_URL in line for line in lines)


async def test_401_vaatii_tunnistautumisen(public: sqlite3.Connection) -> None:
    with patch.object(fetch, "fetch_csv", _raising(401)):
        data, _ = await _call()

    assert data["error"]["code"] == "auth_required"
    assert CSV_URL in data["error"]["hint"]


async def test_muu_virhe_ennallaan(public: sqlite3.Connection) -> None:
    with patch.object(fetch, "fetch_csv", _raising(500)):
        data, _ = await _call()

    assert data["error"]["code"] == "http_error"
    assert data["error"].get("hint") is None
