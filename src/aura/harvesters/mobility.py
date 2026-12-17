"""Liikennedatakatalogi ja Suomen OpenStreetMap-ote."""

from typing import Any

from aura.harvesters.ckan import CkanHarvester
from aura.harvesters.static import StaticHarvester
from aura.models import Dataset


class FintrafficHarvester(CkanHarvester):
    """NAP-katalogin aineistot, mukaan lukien operaattorien omat verkot."""

    name = "fintraffic"
    description = "Fintraffic — Liikennedatakatalogi"
    url = "https://catalog.digitraffic.fi"
    ckan_base_url = url + "/api/3/action"
    ckan_source = name
    source_language = "fi"

    def _to_dataset(self, raw: dict[str, Any]) -> Dataset:
        # MobilityDCAT erottaa esittelysivun ja ladattavan resurssin.
        resources = []
        for resource in raw.get("resources", []):
            download = resource.get("download_url") or ""
            if download.startswith("https://afir.digitraffic.fi/"):
                # Katalogin vanha /all-polku poistui AFIR v1:stä.
                download = download.removesuffix("/all")
            if download.startswith(("https://", "http://")):
                resources.append({**resource, "url": download})
            else:
                resources.append(resource)
        dataset = super()._to_dataset({**raw, "resources": resources})
        licenses = {r.get("license_id") for r in resources}
        if licenses == {"http://publications.europa.eu/resource/authority/licence/CC_BY_4_0"}:
            dataset.license_id = "cc-by-4.0"
            dataset.license_title = "CC BY 4.0"
        return dataset


class OsmHarvester(StaticHarvester):
    """Geofabrikin päivittämä Suomen karttaote."""

    name = "openstreetmap"
    description = "OpenStreetMap — Suomen kartta-aineisto"
    url = "https://download.geofabrik.de/europe/finland/"
    org_id = org_name = "openstreetmap"
    org_title = "OpenStreetMap contributors / Geofabrik"
    datasets_config = [
        {
            "id": "openstreetmap-finland",
            "title": "OpenStreetMap — Suomen tiet, rakennukset ja palvelupisteet",
            "title_en": "OpenStreetMap Finland — roads, buildings and points of interest",
            "notes_fi": "Suomen OSM-ote. Latausasemat tunnisteella amenity=charging_station. "
            "© OpenStreetMap contributors, https://www.openstreetmap.org/copyright",
            "keywords_fi": ["kartta", "palvelut", "latausasemat", "osm"],
            "license_id": "odbl-1.0",
            "license_title": "Open Database License 1.0",
            "resources": [
                {"format": "HTML", "url": url},
                {
                    "format": "PBF",
                    "url": "https://download.geofabrik.de/europe/finland-latest.osm.pbf",
                },
            ],
        }
    ]
