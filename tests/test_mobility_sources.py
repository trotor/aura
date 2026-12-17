import sqlite3

import pytest

from aura.afir import query_afir, render_page
from aura.database import init_db
from aura.harvesters import HARVESTERS
from aura.harvesters.mobility import FintrafficHarvester


@pytest.mark.asyncio
async def test_new_static_sources() -> None:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    init_db(db)
    for name in ("openstreetmap", "fingrid"):
        for _ in range(2):
            await HARVESTERS[name](conn=db).harvest()
    assert db.execute("SELECT count(*) FROM datasets").fetchone()[0] == 5
    assert (
        db.execute("SELECT license_id FROM datasets WHERE source='openstreetmap'").fetchone()[0]
        == "ODbL-1.0"
    )
    assert (
        db.execute("SELECT count(*) FROM datasets WHERE access_level='registration'").fetchone()[0]
        == 4
    )


def test_catalog_uses_download_url() -> None:
    h = FintrafficHarvester(conn=sqlite3.connect(":memory:"))
    url = "https://afir.digitraffic.fi/api/charging-network/v1/locations"
    ds = h._to_dataset(
        {
            "id": "test",
            "title": "Verkko",
            "resources": [
                {"id": "one", "url": "https://www.digitraffic.fi/", "download_url": url + "/all"},
            ],
        }
    )
    assert ds.resources[0].url == url


@pytest.mark.asyncio
async def test_afir_pagination_and_filter_guard() -> None:
    data = {
        "pagination": {"nextCursor": "abc"},
        "statuses": [
            {"evseId": "first", "status": "UNKNOWN"},
            {"evseId": "second"},
        ],
    }
    page = render_page("locations/statuses", data, 1)
    assert "UNKNOWN" in page and "second" not in page and "abc" in page
    assert "Sallitut" in await query_afir("locations", {"limit": ["ALL"]}, 1)
