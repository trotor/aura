"""Fintraffic AFIR v1: rajattu sivu latausverkon tietoja."""

import json
from typing import Any

from aura.constants import user_agent
from aura.net import DEFAULT_LIMIT, public_client

BASE = "https://afir.digitraffic.fi/api/charging-network/v1/"
COMMON = {"operatorPartyId", "operatorCountryCode"}
LOCATION = COMMON | {
    "evseId",
    "powerType",
    "maxPower",
    "id",
    "connectorFormat",
    "connectorType",
    "cursor",
    "evseStatus",
    "minPower",
}
PARAMS = {
    "locations": LOCATION,
    "locations/statuses": LOCATION | {"modifiedAfter", "modifiedBeforeOrAt"},
    "operators": COMMON,
    "tariffs": COMMON | {"tariffId", "cursor", "includeExpired", "includeUnused"},
}


def render_page(key: str, data: Any, limit: int) -> str:
    """Näytä yksi sivu. Älä tulkitse tilaa tai moniosaisia hintoja."""
    cursor = ""
    if key == "operators":
        rows = data
    else:
        cursor = data["pagination"].get("nextCursor")
        rows = data[
            {"locations": "features", "locations/statuses": "statuses", "tariffs": "tariffs"}[key]
        ]
    if not isinstance(rows, list):
        raise ValueError("Odottamaton AFIR-vastaus")
    shown = rows[: max(1, limit)]
    if key == "locations":
        shown = [
            {
                "coordinates": row["geometry"]["coordinates"],
                "name": row["properties"].get("name"),
                "address": row["properties"].get("address"),
                "id": row["properties"]["id"],
                "evses": [
                    {"id": point["id"], "connectors": point["connectors"]}
                    for point in row["properties"]["evses"]
                ],
            }
            for row in shown
        ]
    header = f"Fintraffic / Digitraffic (CC BY 4.0) — sivulta {len(shown)}/{len(rows)}"
    if key != "operators":
        header += f" · aineiston modifiedAt: {data.get('modifiedAt') or 'tuntematon'}"
    if cursor:
        header += f"\nSeuraavan sivun cursor: {cursor}"
    return header + "\n\n" + json.dumps(shown, ensure_ascii=False)


async def query_afir(key: str, filters: dict[str, list[str]], limit: int) -> str:
    """Välitä vain kyseisen päätepisteen tuntemat suodattimet."""
    if any(k not in PARAMS[key] or len(v) != 1 for k, v in filters.items()):
        return "Anna yksi arvo per suodatin. Sallitut: " + ", ".join(sorted(PARAMS[key]))
    async with public_client(
        max_content_length=DEFAULT_LIMIT,
        timeout=30,
        headers={"Digitraffic-User": user_agent(), "Accept-Encoding": "gzip"},
    ) as client:
        response = await client.get(BASE + key, params={k: v[0] for k, v in filters.items()})
        response.raise_for_status()
        return render_page(key, response.json(), limit)
