"""Harvester Fairdatan Etsin-palvelulle (Metax v3 -rajapinta).

Etsin (etsin.fairdata.fi) on suomalaisten tutkimusaineistojen hakupalvelu.
Sen tiedot tulevat CSC:n Metax-palvelusta, jonka avoin REST-rajapinta
(``metax.fairdata.fi/v3/datasets``) listaa julkaistut aineistot ilman
tunnistautumista.

Luonnonvarakeskus siirsi avoimen tutkimusdatansa opendata.luke.fi:n
CKAN-portaalista Etsiniin syksyllä 2026. Tämä harvester korvaa siksi
``luke-opendata``-lähteen (trotor/aura-pro#7) ja tuo samalla muiden
yliopistojen ja tutkimuslaitosten avoimet aineistot.

Rajaukset:

- **Vain avoimet aineistot.** Etsinissä on myös rajattuja, luvanvaraisia
  ja embargossa olevia aineistoja, joita ei voi ladata. Ne jätetään pois.
- **Vain uusin versio.** Sama aineisto voi olla useana versiona.
- **Ei henkilöiden nimiä.** Tekijät ovat usein yksityishenkilöitä.
  Julkaisijaksi tallennetaan vain organisaatio.
- **Lisenssi tietuekohtaisesti.** Kantaluokan oletusta (CC BY 4.0) ei
  käytetä: lisenssitön tietue jää ilman lisenssiä.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from aura.database import upsert_dataset
from aura.harvesters.base import BaseHarvester
from aura.models import Dataset, Resource

logger = logging.getLogger(__name__)

API_URL = "https://metax.fairdata.fi/v3/datasets"
ETSIN_URL = "https://etsin.fairdata.fi/dataset"
OPEN_ACCESS = "http://uri.suomi.fi/codelist/fairdata/access_type/code/open"
PAGE_SIZE = 100


def _label(value: Any, *langs: str) -> str:
    """Monikielisen kentän arvo ensimmäisellä löytyvällä kielellä."""
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        return ""
    for lang in langs or ("fi", "en", "sv", "und"):
        text = value.get(lang)
        if text:
            return str(text).strip()
    return ""


def _top_organization(org: dict[str, Any]) -> dict[str, Any]:
    """Ylin organisaatio: ``Tietoarkisto`` → ``Tampereen yliopisto``."""
    while isinstance(org.get("parent"), dict):
        org = org["parent"]
    return org


def _publisher(record: dict[str, Any]) -> dict[str, Any]:
    """Julkaisijaorganisaatio, tai luoja-organisaatio jos julkaisijaa ei ole."""
    actors = record.get("actors") or []
    for role in ("publisher", "creator"):
        for actor in actors:
            org = actor.get("organization")
            if role in (actor.get("roles") or []) and isinstance(org, dict):
                return _top_organization(org)
    return {}


def _is_open(record: dict[str, Any]) -> bool:
    access = (record.get("access_rights") or {}).get("access_type") or {}
    return access.get("url") == OPEN_ACCESS and record.get("state") == "published"


def _pid_url(pid: str) -> str:
    """Pysyvän tunnisteen ratkaisijaosoite (DOI tai URN)."""
    if pid.startswith("doi:"):
        return f"https://doi.org/{pid[4:]}"
    if pid.startswith("urn:"):
        return f"https://urn.fi/{pid}"
    return ""


class EtsinHarvester(BaseHarvester):
    """Kerää avoimet tutkimusaineistot Metax v3 -rajapinnasta."""

    name = "etsin"
    description = "Fairdata Etsin — suomalaiset avoimet tutkimusaineistot"
    url = "https://etsin.fairdata.fi"
    #: Rajaa organisaatioihin (Metaxin ``metadata_owner.organization``,
    #: esim. ``luke.fi``). Tyhjä = kaikki avoimet aineistot.
    organizations: tuple[str, ...] = ()

    @classmethod
    def source_config(cls) -> dict[str, Any]:
        config = super().source_config()
        config.update({"harvester_type": "rest", "api_base_url": API_URL})
        return config

    async def harvest(self) -> int:
        total = 0
        async with self._make_client(timeout=60.0) as client:
            for org in self.organizations or ("",):
                total += await self._harvest_pages(client, org)
        logger.info("[%s] Harvest valmis: %d avointa aineistoa", self.name, total)
        return total

    async def _harvest_pages(self, client: httpx.AsyncClient, org: str) -> int:
        """Käy sivut läpi ``next``-linkkiä seuraten.

        Epäonnistunut sivu kaataa keruun eikä sitä ohiteta: ohitettu sivu
        jättäisi sata aineistoa pois ilman että kukaan huomaa.
        """
        params = f"limit={PAGE_SIZE}&latest_versions=true"
        if org:
            params += f"&metadata_owner__organization={org}"
        url: str | None = f"{API_URL}?{params}"
        count = 0
        seen = 0
        visited: set[str] = set()
        while url:
            # ``next`` tulee rajapinnan vastauksesta: seurataan vain Metaxin
            # omaa osoitetta eikä samaa sivua kahdesti (silmukka).
            if not url.startswith(f"{API_URL}?") or url in visited:
                msg = f"[{self.name}] Odottamaton sivutuslinkki: {url}"
                raise RuntimeError(msg)
            visited.add(url)
            page = (await self._fetch(client, url)).json()
            for record in page.get("results") or []:
                seen += 1
                if not _is_open(record):
                    continue
                dataset = self._record_to_dataset(record)
                if dataset is None:
                    continue
                upsert_dataset(self.conn, dataset)
                count += 1
            self.conn.commit()
            url = page.get("next")
        logger.info(
            "[%s] %s: %d / %d tietuetta avoimia",
            self.name, org or "kaikki", count, seen,
        )
        return count

    def _record_to_dataset(self, record: dict[str, Any]) -> Dataset | None:
        metax_id = str(record.get("id") or "")
        title = record.get("title") or {}
        title_any = _label(title)
        if not metax_id or not title_any:
            return None

        description = record.get("description") or {}
        org = _publisher(record)
        org_code = str(org.get("url", "")).rsplit("/", 1)[-1]
        org_title = _label(org.get("pref_label"))

        licenses = (record.get("access_rights") or {}).get("license") or []
        license_id = license_title = ""
        if licenses:
            first = licenses[0]
            license_id = str(first.get("url", "")).rsplit("/", 1)[-1].lower()
            license_title = _label(first.get("pref_label"), "fi", "en")

        keywords_fi: list[str] = []
        keywords_en: list[str] = []
        for concept in [*(record.get("theme") or []), *(record.get("field_of_science") or [])]:
            label = concept.get("pref_label")
            if _label(label, "fi"):
                keywords_fi.append(_label(label, "fi"))
            if _label(label, "en"):
                keywords_en.append(_label(label, "en"))
        free = [str(k).strip() for k in record.get("keyword") or [] if str(k).strip()]
        if _label(title, "fi"):
            keywords_fi.extend(free)
        else:
            keywords_en.extend(free)

        places = [
            str(s.get("geographic_name")).strip()
            for s in record.get("spatial") or []
            if s.get("geographic_name")
        ]

        resources = [
            Resource(
                id=f"etsin-{metax_id}-etsin",
                name="Etsin",
                name_fi=f"{title_any} — Etsin",
                format="HTML",
                url=f"{ETSIN_URL}/{metax_id}",
            ),
        ]
        pid_url = _pid_url(str(record.get("persistent_identifier") or ""))
        if pid_url:
            resources.append(Resource(
                id=f"etsin-{metax_id}-pid",
                name="Pysyvä tunniste",
                name_fi=f"{title_any} — pysyvä tunniste",
                format="HTML",
                url=pid_url,
            ))
        seen_urls = {r.url for r in resources}
        for i, remote in enumerate(record.get("remote_resources") or []):
            link = remote.get("download_url") or remote.get("access_url") or ""
            if not link or link in seen_urls:
                continue
            seen_urls.add(link)
            resources.append(Resource(
                id=f"etsin-{metax_id}-r{i}",
                name=_label(remote.get("title")) or link,
                format=_label((remote.get("file_type") or {}).get("pref_label"), "en"),
                url=link,
            ))

        return self._make_dataset(
            id=f"etsin-{metax_id}",
            name=f"etsin-{metax_id}",
            title=title_any,
            title_fi=_label(title, "fi"),
            title_en=_label(title, "en"),
            title_sv=_label(title, "sv"),
            notes=_label(description),
            notes_fi=_label(description, "fi"),
            notes_en=_label(description, "en"),
            notes_sv=_label(description, "sv"),
            license_id=license_id,
            license_title=license_title,
            organization_id=f"etsin-{org_code}" if org_code else "",
            organization_name=f"etsin-{org_code}" if org_code else "",
            organization_title=org_title,
            metadata_created=str(record.get("issued") or record.get("created") or ""),
            metadata_modified=str(record.get("modified") or ""),
            keywords_fi=list(dict.fromkeys(keywords_fi)),
            keywords_en=list(dict.fromkeys(keywords_en)),
            geographical_coverage=places,
            num_resources=len(resources),
            resources=resources,
        )
