"""query_source: PxWebin leveä muoto, sivutus ja jatkokutsut (aura-pro#39)."""

from __future__ import annotations

import itertools
import json
import sqlite3
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import jsonschema
import pytest
from fastmcp import Client

from aura import fetch
from aura.database import init_db, upsert_dataset
from aura.models import Dataset, Resource
from aura.server import apply_tool_profile, mcp, reset_tool_profile

ALUEET = {"SSS": "KOKO MAA", **{f"KU{i:03d}": f"Kunta {i}" for i in range(1, 61)}}
VUODET = [str(y) for y in range(2010, 2026)]


def _meta() -> dict[str, Any]:
    return {
        "title": "Väestö",
        "variables": [
            {
                "code": "Alue",
                "text": "Alue",
                "values": list(ALUEET),
                "valueTexts": list(ALUEET.values()),
            },
            {
                "code": "Sukupuoli",
                "text": "Sukupuoli",
                "values": ["1", "2"],
                "valueTexts": ["Miehet", "Naiset"],
            },
            {
                "code": "Vuosi",
                "text": "Vuosi",
                "values": VUODET,
                "valueTexts": VUODET,
                "time": True,
            },
        ],
    }


def _stat(selection: list[dict[str, Any]]) -> dict[str, Any]:
    """Palvelimen vastaus valinnalle: arvo on solun järjestysnumero."""
    chosen = {s["code"]: s["selection"]["values"] for s in selection}
    texts = {
        v["code"]: dict(zip(v["values"], v["valueTexts"], strict=True))
        for v in _meta()["variables"]
    }
    ids = [v["code"] for v in _meta()["variables"]]
    n = len(list(itertools.product(*(chosen[i] for i in ids))))
    return {
        "id": ids,
        "size": [len(chosen[i]) for i in ids],
        "dimension": {
            i: {
                "label": i,
                "category": {
                    "index": {c: k for k, c in enumerate(chosen[i])},
                    "label": {c: texts[i][c] for c in chosen[i]},
                },
            }
            for i in ids
        },
        "value": [None if k == 1 else k for k in range(n)],
        "status": {"1": "..."},
    }


class _Resp:
    status_code, text = 200, ""

    def __init__(self, payload: Any) -> None:
        self.payload = payload

    def json(self) -> Any:
        return self.payload

    def raise_for_status(self) -> None:
        return None


@pytest.fixture()
def public() -> Iterator[sqlite3.Connection]:
    c = sqlite3.connect(":memory:", check_same_thread=False)
    c.row_factory = sqlite3.Row
    init_db(c)
    for ds_id, fmt, url in (
        ("statfin-x.px", "PXWEB", "https://statfin.stat.fi/PxWeb/api/v1/fi/StatFin/x.px"),
        ("csv", "CSV", "https://x.fi/a.csv"),
        ("json", "JSON", "https://x.fi/a.json"),
        ("odata", "ODATA", "https://x.fi/odata/A"),
        ("wfs", "WFS", "https://x.fi/geoserver/wfs?typeName=a:b"),
    ):
        upsert_dataset(
            c,
            Dataset(
                id=ds_id,
                name=ds_id,
                title=ds_id,
                source="testi",
                resources=[Resource(id=f"r-{ds_id}", name="R", format=fmt, url=url)],
            ),
        )
    c.commit()

    async def get(self: Any, url: str, **kw: Any) -> _Resp:
        if "odata" in url:
            skip = int(url.split("$skip=")[1].split("&")[0]) if "$skip=" in url else 0
            top = int(url.split("$top=")[1].split("&")[0])
            rows = [{"id": i} for i in range(7)][skip : skip + top]
            return _Resp({"@odata.count": 7, "value": rows})
        return _Resp(_meta())

    async def post(self: Any, url: str, **kw: Any) -> _Resp:
        return _Resp(_stat(kw["json"]["query"]))

    async def download(url: str, *a: Any, **kw: Any) -> tuple[bytes, bool]:
        if url.endswith("json"):
            return json.dumps([{"id": i} for i in range(7)]).encode(), False
        return ("id;nimi\n" + "".join(f"{i};n{i}\n" for i in range(7))).encode(), False

    apply_tool_profile(mcp, profile="public")
    try:
        with (
            patch("aura.server._get_conn", return_value=c),
            patch("httpx.AsyncClient.get", get),
            patch("httpx.AsyncClient.post", post),
            patch.object(fetch, "_download", download),
        ):
            yield c
    finally:
        reset_tool_profile(mcp)


async def _call(args: dict[str, Any]) -> dict[str, Any]:
    """Kutsu ja tarkista, että jokainen ehdotettu jatkokutsu on kelvollinen."""
    async with Client(mcp) as client:
        tools = {t.name: t for t in await client.list_tools()}
        res = await client.call_tool("query_source", args, raise_on_error=False)
        data = res.structured_content
        assert isinstance(data, dict)
        jsonschema.validate(data, tools["query_source"].output_schema)
        for action in data.get("next_actions", []):
            jsonschema.validate(action["args"], tools[action["tool"]].input_schema)
    return data


def _action(data: dict[str, Any], word: str) -> dict[str, Any]:
    return next(a for a in data["next_actions"] if word in a["why"])


# --- leveä muoto ---


async def test_mahtuva_vastaus_pysyy_pitkana(public: sqlite3.Connection) -> None:
    data = await _call(
        {"dataset_id": "statfin-x.px", "filters": {"Alue": ["SSS"], "Vuosi": ["2024-2025"]}}
    )
    assert data["columns"] == ["Alue", "Sukupuoli", "Vuosi", "value", "status"]
    assert data["total"] == 4 and not data["truncated"]
    assert data["rows"][1] == {
        "Alue": "KOKO MAA",
        "Sukupuoli": "Miehet",
        "Vuosi": "2025",
        "value": None,
        "status": "...",
    }


async def test_vuodet_sarakkeiksi_kun_solut_eivat_mahdu(public: sqlite3.Connection) -> None:
    """3 aluetta × 2 sukupuolta × 16 vuotta = 96 solua: ennen 50 ensimmäistä,
    eli viimeinen alue puuttui kokonaan. Leveänä kuusi riviä."""
    data = await _call(
        {
            "dataset_id": "statfin-x.px",
            "filters": {"Alue": ["SSS", "KU001", "KU002"], "Vuosi": ["2010-2025"]},
        }
    )
    assert data["row_count"] == data["total"] == 6
    assert not data["truncated"]
    assert data["columns"] == ["Alue", "Sukupuoli", *VUODET, "status"]
    first, last = data["rows"][0], data["rows"][-1]
    assert first["2010"] == 0 and first["2025"] == 15
    assert first["2011"] is None and first["status"] == {"2011": "..."}
    assert last["Alue"] == "Kunta 2" and last["2025"] == 95
    assert "status" not in last
    assert any("sarakkeina" in n for n in data["notes"])


async def test_yksi_vuosi_ei_levene(public: sqlite3.Connection) -> None:
    data = await _call(
        {"dataset_id": "statfin-x.px", "filters": {"Vuosi": ["uusin"]}, "max_rows": 3}
    )
    assert "value" in data["columns"]


def test_aika_keskella_dimensioita() -> None:
    """Leveä muoto laskee solun paikan oikein, vaikka aika ei ole viimeinen."""
    data = {
        "id": ["Vuosi", "Alue"],
        "size": [2, 3],
        "dimension": {
            "Vuosi": {"category": {"index": ["2020", "2021"]}},
            "Alue": {"category": {"index": ["a", "b", "c"]}},
        },
        "value": [1, 2, 3, 4, 5, 6],
    }
    rows, _, total = fetch.flatten_jsonstat(data, 10, wide="Vuosi")
    assert total == 3
    assert rows[1] == {"Alue": "b", "2020": 2, "2021": 5}


def test_solukatto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "MAX_CELLS", 4)
    data = {
        "id": ["Alue", "Vuosi"],
        "size": [3, 2],
        "dimension": {
            "Alue": {"category": {"index": ["a", "b", "c"]}},
            "Vuosi": {"category": {"index": ["2020", "2021"]}},
        },
        "value": [1, 2, 3, 4, 5, 6],
    }
    rows, _, total = fetch.flatten_jsonstat(data, 10, wide="Vuosi")
    assert len(rows) == 2 and total == 3


# --- sivutus ---


@pytest.mark.parametrize("ds_id", ["csv", "json", "odata"])
async def test_seuraava_sivu_jatkokutsulla(public: sqlite3.Connection, ds_id: str) -> None:
    """Jatkokutsu ajetaan sellaisenaan loppuun: jokainen rivi kerran."""
    args: dict[str, Any] | None = {"dataset_id": ds_id, "max_rows": 3}
    seen: list[int] = []
    for _ in range(5):
        if args is None:
            break
        data = await _call(args)
        seen += [r["id"] for r in data["rows"]]
        follow = [a for a in data["next_actions"] if "Seuraavat" in a["why"]]
        assert data["truncated"] is bool(follow)
        args = follow[0]["args"] if follow else None
    assert seen == list(range(7))


async def test_pxweb_sivutus_levealla(public: sqlite3.Connection) -> None:
    args = {
        "dataset_id": "statfin-x.px",
        "filters": {"Alue": ["SSS", "KU001", "KU002"], "Vuosi": ["2010-2025"]},
        "max_rows": 4,
    }
    first = await _call(args)
    assert first["row_count"] == 4 and first["total"] == 6 and first["truncated"]
    action = _action(first, "Seuraavat")
    assert action["args"] == {**args, "offset": 4}
    second = await _call(action["args"])
    assert [r["Alue"] for r in second["rows"]] == ["Kunta 2", "Kunta 2"]
    assert not second["truncated"]


async def test_offset_wfs_on_selva_virhe(public: sqlite3.Connection) -> None:
    """Ohitettu offset antaisi samat rivit uudelleen ja agentti jäisi silmukkaan."""
    data = await _call({"dataset_id": "wfs", "offset": 50})
    assert data["error"]["code"] == "offset_not_supported"


# --- jatkokutsut ---


async def test_jatko_muut_vuodet_ja_alue(public: sqlite3.Connection) -> None:
    data = await _call({"dataset_id": "statfin-x.px", "filters": {"Sukupuoli": ["Miehet"]}})
    years = _action(data, "vuodet")
    assert years["args"]["filters"] == {"Sukupuoli": ["Miehet"], "Vuosi": ["2010-2025"]}
    area = _action(data, "alue")
    assert area["args"]["area"] == "Kunta 1"
    again = await _call(area["args"])
    assert {r["Alue"] for r in again["rows"]} == {"Kunta 1"}


async def test_ei_turhia_ehdotuksia(public: sqlite3.Connection) -> None:
    data = await _call(
        {
            "dataset_id": "statfin-x.px",
            "filters": {"vuosi": ["2010-2025"], "Sukupuoli": ["1"]},
            "area": "Kunta 1",
        }
    )
    assert data["next_actions"] == []
