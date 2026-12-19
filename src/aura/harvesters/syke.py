"""Harvester Suomen ympäristökeskuksen (SYKE) metatietopalvelulle.

SYKE siirsi aineistojensa kuvailut CKANista (``ckan.ymparisto.fi``)
GeoNetworkiin (``metatieto.ymparisto.fi/geonetwork``) joulukuussa 2026.
Vanha CKAN-rajapinta ohjaa sivulle, joka kertoo osoitteen vanhentuneen,
joten CKAN-harvesteri kaatui 301:een.

GeoNetworkin hakurajapinta (Elasticsearch, ``/srv/api/search/records/_search``)
on avoin. Tietueen ``uuid`` on sama ``{GUID}`` kuin CKANin tunniste, joten
vanhat rivit ja niiden rikastukset säilyvät.

Kuvailuissa on enemmän kuin CKANissa: lisenssiteksti, INSPIRE-
käyttörajoitukset, avainsanat, englanninkieliset otsikot ja omistaja.
Lisenssi päätellään tekstistä (CC BY 4.0 tai CC0); muuten se jätetään
tyhjäksi eikä kantaluokan oletusta käytetä. INSPIRE-rajoituskoodi
(artikla 13) ilman "noLimitations"-merkintää tarkoittaa rajattua aineistoa.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from aura.database import upsert_dataset
from aura.formats import infer_format
from aura.harvesters.base import BaseHarvester
from aura.models import Dataset, Resource

logger = logging.getLogger(__name__)

GEONETWORK_URL = "https://metatieto.ymparisto.fi/geonetwork"
SEARCH_URL = f"{GEONETWORK_URL}/srv/api/search/records/_search"
RECORD_PAGE = f"{GEONETWORK_URL}/srv/fin/catalog.search#/metadata/"
PAGE_SIZE = 100

_FREQUENCY = {
    "continual": "jatkuvasti",
    "daily": "päivittäin",
    "weekly": "viikoittain",
    "monthly": "kuukausittain",
    "quarterly": "neljännesvuosittain",
    "biannually": "puolivuosittain",
    "annually": "vuosittain",
    "asNeeded": "tarvittaessa",
    "irregular": "epäsäännöllisesti",
}

#: "Luonnonsuojelu- ja erämaa-alueet" SYKE:n CKANissa.
PROTECTED_AREAS_ID = "{C8FC4A42-A2C3-40C4-92CD-2299C688514E}"
PROTECTED_AREAS_WFS = "https://paikkatiedot.ymparisto.fi/geoserver/inspire_ps/wfs"

#: Kerros → (resurssin tunnisteen pääte, nimi). Kerrokset luettu palvelun
#: omista kyvyistä (GetCapabilities 27.9.2026); kohteita 1 091, 17 020 ja 12.
PROTECTED_AREA_LAYERS: tuple[tuple[str, str, str], ...] = (
    (
        "inspire_ps:PS.ProtectedSitesValtionOmistamaLuonnonsuojelualue",
        "valtio",
        "Valtion omistamat luonnonsuojelualueet (WFS)",
    ),
    (
        "inspire_ps:PS.ProtectedSitesYksityistenMaillaOlevaLuonnonsuojelualue",
        "yksityinen",
        "Yksityisten maiden luonnonsuojelualueet (WFS)",
    ),
    (
        "inspire_ps:PS.ProtectedSitesEramaaAlue",
        "eramaa",
        "Erämaa-alueet (WFS)",
    ),
)


class SykeHarvester(BaseHarvester):
    """Kerää SYKE:n aineistot GeoNetworkin hakurajapinnasta."""

    name = "syke"
    description = "Suomen ympäristökeskus — ympäristö-, vesistö- ja paikkatiedot"
    url = GEONETWORK_URL

    @classmethod
    def source_config(cls) -> dict[str, Any]:
        config = super().source_config()
        config.update({"harvester_type": "geonetwork", "api_base_url": SEARCH_URL})
        return config

    async def harvest(self) -> int:
        """Käy haun sivut läpi. Epäonnistunut sivu kaataa keruun."""
        count = 0
        offset = 0
        async with self._make_client(timeout=60.0) as client:
            while True:
                body = {
                    "from": offset,
                    "size": PAGE_SIZE,
                    "sort": [{"uuid": "asc"}],
                    "query": {"match_all": {}},
                }
                response = await client.post(
                    SEARCH_URL, json=body, headers={"Accept": "application/json"}
                )
                response.raise_for_status()
                hits = response.json().get("hits") or {}
                page = hits.get("hits") or []
                for hit in page:
                    dataset = self._to_dataset(hit.get("_source") or {})
                    if dataset is None:
                        continue
                    upsert_dataset(self.conn, dataset)
                    count += 1
                self.conn.commit()
                offset += len(page)
                total = (hits.get("total") or {}).get("value", 0)
                if not page or offset >= total:
                    break
        logger.info("[%s] Harvest valmis: %d aineistoa", self.name, count)
        return count

    def _to_dataset(self, record: dict[str, Any]) -> Dataset | None:
        uuid = str(record.get("uuid") or "")
        titles = record.get("resourceTitleObject") or {}
        title = _text(titles)
        if not uuid or not title:
            return None
        abstract = record.get("resourceAbstractObject") or {}
        license_texts = [_text(x) for x in _as_list(record.get("licenseObject"))]
        license_id, license_title = _license(" ".join(license_texts))
        restriction_codes = {
            str(x.get("link", "")).rsplit("/", 1)[-1]
            for x in _as_list(record.get("licenseObject"))
            if isinstance(x, dict) and x.get("link")
        }
        restricted = (
            any(c.startswith("INSPIRE_Directive_Article13") for c in restriction_codes)
            and "noLimitations" not in restriction_codes
        )
        owner = _organization(record)
        org_slug = _slug(owner)
        tags = [x for x in _as_list(record.get("tag")) if isinstance(x, dict)]
        frequency = ""
        for item in _as_list(record.get("cl_maintenanceAndUpdateFrequency")):
            if isinstance(item, dict):
                frequency = _FREQUENCY.get(str(item.get("key", "")), "")
                break

        resources = [
            Resource(
                id=f"{uuid}-metatieto",
                name="SYKE:n metatietopalvelu",
                name_fi=f"{title} — kuvailu metatietopalvelussa",
                format="HTML",
                url=f"{RECORD_PAGE}{uuid}",
            )
        ]
        seen = {resources[0].url}
        for link in _as_list(record.get("link")):
            if not isinstance(link, dict):
                continue
            url = _text(link.get("urlObject") or {}).strip()
            if not url or url in seen:
                continue
            seen.add(url)
            name = _text(link.get("nameObject") or {}) or url
            protocol = str(link.get("protocol") or "")
            fmt = infer_format(url) or ("DOI" if protocol == "DOI" else "HTML")
            resources.append(Resource(
                id=f"{uuid}-{link.get('hash') or len(resources)}",
                name=name,
                name_fi=name,
                format=fmt,
                url=url,
            ))

        dataset = self._make_dataset(
            id=uuid,
            name=_slug(title) or uuid,
            title=title,
            title_fi=titles.get("langfin") or title,
            title_en=titles.get("langeng", ""),
            title_sv=titles.get("langswe", ""),
            notes=_text(abstract),
            notes_fi=abstract.get("langfin") or _text(abstract),
            notes_en=abstract.get("langeng", ""),
            license_id=license_id,
            license_title=license_title,
            organization_id=f"syke-{org_slug}" if org_slug else "syke",
            organization_name=f"syke-{org_slug}" if org_slug else "syke",
            organization_title=owner or "Suomen ympäristökeskus",
            metadata_created=str(record.get("createDate") or ""),
            metadata_modified=str(record.get("dateStamp") or record.get("changeDate") or ""),
            keywords_fi=_unique(x.get("langfin") or x.get("default", "") for x in tags),
            keywords_en=_unique(x.get("langeng", "") for x in tags),
            update_frequency=frequency,
            access_level="restricted" if restricted else "open",
            num_resources=len(resources),
            resources=resources,
        )
        if dataset.id == PROTECTED_AREAS_ID:
            _add_protected_area_layers(dataset)
        return dataset


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _text(obj: Any) -> str:
    """GeoNetworkin monikielinen kenttä: suomi, oletus tai englanti."""
    if isinstance(obj, str):
        return obj.strip()
    if not isinstance(obj, dict):
        return ""
    for key in ("langfin", "default", "langeng", "langswe"):
        value = obj.get(key)
        if value:
            return str(value).strip()
    return ""


def _unique(values: Any) -> list[str]:
    return list(dict.fromkeys(str(v).strip() for v in values if v and str(v).strip()))


def _slug(text: str) -> str:
    table = str.maketrans({"ä": "a", "ö": "o", "å": "a"})
    return re.sub(r"[^a-z0-9]+", "-", text.lower().translate(table)).strip("-")[:100]


def _organization(record: dict[str, Any]) -> str:
    """Aineiston omistaja, muuten ensimmäinen yhteystahon organisaatio."""
    contacts = [c for c in _as_list(record.get("contactForResource")) if isinstance(c, dict)]
    contacts += [c for c in _as_list(record.get("contact")) if isinstance(c, dict)]
    for role in ("owner", None):
        for contact in contacts:
            if role is None or contact.get("role") == role:
                name = _text(contact.get("organisationObject") or {})
                if name:
                    return name
    return ""


def _license(text: str) -> tuple[str, str]:
    """Lisenssi tekstistä. Tuntematon jää tyhjäksi."""
    lowered = text.lower()
    if "nimeä 4.0" in lowered or "cc by 4.0" in lowered or "attribution 4.0" in lowered:
        return "cc-by-4.0", "CC BY 4.0"
    if "cc0" in lowered:
        return "cc0-1.0", "CC0 1.0"
    return "", ""


def _add_protected_area_layers(dataset: Dataset) -> None:
    """Kuratoitu lisäys: suojelualueiden WFS-kerrokset omina resursseinaan.

    Ulkoinen arvio 27.9.2026: aineiston ainoa WFS-resurssi on koko
    ``inspire_ps``-palvelu ilman kerrosta, ja palvelun ensimmäinen kerros on
    *rakennusten* suojelu — kysely palautti siis väärää aineistoa. Aineiston
    omat kerrokset lisätään resursseiksi palvelun omien kykyjen perusteella.
    Ne tulevat ensimmäisiksi, koska kyselyn oletusvalinta ottaa ensimmäisen
    kyseltävän resurssin. Lisäys on idempotentti: jos SYKE julkaisee kerrokset
    itse, samaa URL:ia ei lisätä toiseen kertaan.
    """
    existing = {r.url for r in dataset.resources}
    added = [
        Resource(
            id=f"{dataset.id}-wfs-{suffix}",
            name=title,
            name_fi=title,
            format="WFS",
            url=f"{PROTECTED_AREAS_WFS}?service=WFS&typeName={layer}",
            description_fi=f"Kerros {layer} (kuratoitu lisäys palvelun kyvyistä).",
        )
        for layer, suffix, title in PROTECTED_AREA_LAYERS
        if f"{PROTECTED_AREAS_WFS}?service=WFS&typeName={layer}" not in existing
    ]
    dataset.resources = [*added, *dataset.resources]
    dataset.num_resources = len(dataset.resources)
