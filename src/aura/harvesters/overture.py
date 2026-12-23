"""Harvester Overture Maps -aineistoille (GeoParquet S3:ssä)."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from aura.harvesters.static import StaticHarvester

logger = logging.getLogger(__name__)

# Overture pitää S3:ssa vain kaksi viimeisintä kuukausijulkaisua, joten kiinteä
# versio vanhenee parissa kuukaudessa. harvest() lukee uusimman STAC-luettelosta;
# tämä on varalla, jos luettelo ei vastaa.
FALLBACK_RELEASE = "2026-12-16.0"
STAC_BASE = "https://stac.overturemaps.org"
S3_BASE = "s3://overturemaps-us-west-2/release"

_RELEASE_PLACEHOLDER = "%RELEASE%"
_RELEASE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}\.\d+")


def _theme(
    theme_id: str, title: str, description: str,
    keywords: list[str], size_gb: int,
) -> dict[str, object]:
    """Luo Overture-teeman konfiguraatio."""
    return {
        "id": f"overture-{theme_id}",
        "title": title,
        "notes_fi": description,
        "keywords_fi": keywords,
        "license_id": "ODbL-1.0",
        "license_title": "ODbL",
        "geographical_coverage": ["Maailma"],
        "estimated_size_bytes": size_gb * 1024**3,
        "resources": [
            {
                "id": f"overture-{theme_id}-s3",
                "name": f"{title} (S3 GeoParquet)",
                "name_fi": f"{title} — S3 GeoParquet",
                "format": "GeoParquet",
                "url": f"{S3_BASE}/{_RELEASE_PLACEHOLDER}/theme={theme_id}/",
            },
            {
                "id": f"overture-{theme_id}-stac",
                "name": f"{title} (STAC)",
                "name_fi": f"{title} — STAC-luettelo",
                "format": "JSON",
                "url": f"{STAC_BASE}/{_RELEASE_PLACEHOLDER}/{theme_id}/catalog.json",
            },
        ],
    }


_DUCKDB_EXAMPLE = (
    "DuckDB-esimerkki Suomen rajauksella:\n"
    "```sql\n"
    "SELECT * FROM read_parquet('s3://overturemaps-us-west-2/release/"
    f"{_RELEASE_PLACEHOLDER}/theme={{theme}}/type={{type}}/*')\n"
    "WHERE bbox.xmin > 19.5 AND bbox.xmax < 31.6\n"
    "  AND bbox.ymin > 59.7 AND bbox.ymax < 70.1;\n"
    "```"
)


class OvertureHarvester(StaticHarvester):
    """Kerää Overture Maps Foundation -aineistojen metatiedot.

    Overture Maps on Linux Foundationin alainen hanke joka tuottaa
    avoimen, maailmanlaajuisen kartta-aineiston GeoParquet-muodossa.
    Data on saatavilla S3:ssä; tiedostot luetellaan STAC-luettelossa.
    """

    name = "overture"
    description = "Overture Maps — globaali avoin kartta-aineisto (GeoParquet)"
    url = "https://overturemaps.org"
    default_update_frequency = "kuukausittain"
    org_id = "overture"
    org_name = "overture"
    org_title = "Overture Maps Foundation"

    datasets_config = [
        _theme(
            "buildings",
            "Overture Maps: Rakennukset",
            "Maailmanlaajuinen rakennusaineisto GeoParquet-muodossa."
            " Sisältää rakennusten geometriat ja attribuutit.\n\n"
            + _DUCKDB_EXAMPLE.format(theme="buildings", type="building"),
            ["rakennus", "Overture Maps", "GeoParquet", "globaali"],
            50,
        ),
        _theme(
            "transportation",
            "Overture Maps: Liikenneverkko",
            "Maailmanlaajuinen liikenneverkkoaineisto GeoParquet-muodossa."
            " Tiet, polut, rautatiet ja muut kulkuväylät.\n\n"
            + _DUCKDB_EXAMPLE.format(theme="transportation", type="segment"),
            ["liikenne", "tieverkko", "Overture Maps", "GeoParquet", "globaali"],
            80,
        ),
        _theme(
            "places",
            "Overture Maps: Paikat (POI)",
            "Maailmanlaajuinen paikka- ja POI-aineisto GeoParquet-muodossa."
            " Ravintolat, kaupat, palvelut ja muut kiinnostavat kohteet.\n\n"
            + _DUCKDB_EXAMPLE.format(theme="places", type="place"),
            ["paikka", "POI", "Overture Maps", "GeoParquet", "globaali"],
            10,
        ),
        _theme(
            "addresses",
            "Overture Maps: Osoitteet",
            "Maailmanlaajuinen osoiteaineisto GeoParquet-muodossa."
            " Strukturoidut osoitteet geokoodauksineen.\n\n"
            + _DUCKDB_EXAMPLE.format(theme="addresses", type="address"),
            ["osoite", "geokoodaus", "Overture Maps", "GeoParquet", "globaali"],
            30,
        ),
        _theme(
            "divisions",
            "Overture Maps: Hallinnolliset alueet",
            "Maailmanlaajuinen hallinnollisten alueiden aineisto GeoParquet-muodossa."
            " Valtiot, maakunnat, kunnat ja muut hallintoalueet.\n\n"
            + _DUCKDB_EXAMPLE.format(theme="divisions", type="division_area"),
            ["hallinto", "alue", "kunta", "Overture Maps", "GeoParquet", "globaali"],
            5,
        ),
        _theme(
            "base",
            "Overture Maps: Perusgeometria",
            "Maailmanlaajuinen perusgeometria-aineisto GeoParquet-muodossa."
            " Vesistöt, maasto, maankäyttöalueet ja infrastruktuuri.\n\n"
            + _DUCKDB_EXAMPLE.format(theme="base", type="land_use"),
            ["maasto", "vesistö", "maankäyttö", "Overture Maps", "GeoParquet", "globaali"],
            40,
        ),
    ]

    async def harvest(self) -> int:
        release = await self._latest_release()
        logger.info("[%s] Julkaisu: %s", self.name, release)
        self.datasets_config = self._with_release(release)
        return await super().harvest()

    async def _latest_release(self) -> str:
        """Lue uusimman julkaisun tunnus STAC-luettelosta."""
        try:
            async with self._make_client() as client:
                response = await self._fetch(client, f"{STAC_BASE}/catalog.json")
            latest = response.json().get("latest")
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            logger.warning(
                "[%s] STAC-luettelo ei vastaa (%s), käytetään julkaisua %s",
                self.name, exc, FALLBACK_RELEASE,
            )
            return FALLBACK_RELEASE
        if not isinstance(latest, str) or not _RELEASE_PATTERN.fullmatch(latest):
            logger.warning(
                "[%s] Outo julkaisutunnus %r, käytetään julkaisua %s",
                self.name, latest, FALLBACK_RELEASE,
            )
            return FALLBACK_RELEASE
        return latest

    @classmethod
    def _with_release(cls, release: str) -> list[dict[str, Any]]:
        """Palauta konfiguraatio, jossa paikkamerkit on korvattu julkaisulla."""
        raw = json.dumps(cls.datasets_config)
        config: list[dict[str, Any]] = json.loads(raw.replace(_RELEASE_PLACEHOLDER, release))
        return config
