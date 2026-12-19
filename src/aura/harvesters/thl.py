"""Harvester THL:n avoimille tilastokuutioille (sampo.thl.fi).

THL julkaisee rekisteriensä tiivisteitä kuutioina, joita voi kysyä
JSON-stat-muodossa: tartuntataudit, rokotukset, perusterveydenhuollon
käynnit ja odotusajat (Avohilmo), erikoissairaanhoidon toimenpiteet,
syntyneet, hedelmöityshoidot, lastensuojelu, henkilöstö ja terveysmenot.
Sotkanetissa näistä on vain valmiiksi laskettuja indikaattoreita.

Rajapinnassa ei ole koko luetteloa: ``/pivot/prod/api/<aihe>.json``
listaa yhden aiheen kuutiot kolmella kielellä, mutta aiheiden lista
puuttuu. Aiheet on siksi lueteltu tässä (``SUBJECTS``, tarkistettu
18.12.2026). Tuntematon aihe vastaa 200:lla ja tyhjällä listalla, joten
tyhjä aihe on virhe eikä hiljainen nolla: aihe on poistunut tai nimetty
uudelleen, ja lista on päivitettävä.

Lisenssi on CC BY 4.0 (THL:n avoin data, avoindata.fi, tarkistettu
18.12.2026).
"""

from __future__ import annotations

import logging
import re
from typing import Any, NamedTuple

from aura.database import upsert_dataset
from aura.harvesters.base import BaseHarvester
from aura.models import Dataset, Resource

logger = logging.getLogger(__name__)

API_URL = "https://sampo.thl.fi/pivot/prod/api"
CUBE_PREFIX = "https://sampo.thl.fi/pivot/prod/"


class ThlSubject(NamedTuple):
    code: str
    title: str
    keywords_fi: tuple[str, ...]


SUBJECTS: tuple[ThlSubject, ...] = (
    ThlSubject("avo", "Perusterveydenhuollon avohoito (Avohilmo)",
               ("perusterveydenhuolto", "avohoito", "Avohilmo", "odotusajat",
                "terveyskeskus", "neuvola", "suun terveydenhuolto", "kotihoito")),
    ThlSubject("thil", "Erikoissairaanhoidon toimenpiteet (Hilmo)",
               ("erikoissairaanhoito", "toimenpiteet", "Hilmo", "sairaala")),
    ThlSubject("thilpalaute", "Hoitoilmoitusrekisterin diagnoosit (Hilmo)",
               ("diagnoosit", "osastohoito", "Hilmo", "erikoissairaanhoito")),
    ThlSubject("ttr", "Tartuntatautirekisteri",
               ("tartuntataudit", "tartuntatautirekisteri", "infektiot")),
    ThlSubject("epirapo", "Hengitystieinfektiot ja COVID-19",
               ("COVID-19", "koronavirus", "hengitystieinfektiot", "sairaalahoito")),
    ThlSubject("vaccreg", "Rokotusrekisteri",
               ("rokotukset", "rokotuskattavuus", "rokotusrekisteri")),
    ThlSubject("synre", "Syntyneet ja synnytykset",
               ("syntyneet", "synnytykset", "synnyttäjät", "vastasyntyneet")),
    ThlSubject("ivf", "Hedelmöityshoidot", ("hedelmöityshoidot", "IVF")),
    ThlSubject("lasu", "Lastensuojelu", ("lastensuojelu", "sijaishuolto")),
    ThlSubject("henkilo", "Sosiaali- ja terveydenhuollon henkilöstö",
               ("henkilöstö", "sote-henkilöstö", "ammattinimikkeet")),
    ThlSubject("talous", "Terveydenhuollon menot ja rahoitus",
               ("terveysmenot", "terveydenhuollon menot", "rahoitus")),
    ThlSubject("toitu", "Toimeentulotuki", ("toimeentulotuki",)),
    ThlSubject("teaviisari", "Terveydenedistämisaktiivisuus (TEAviisari)",
               ("TEAviisari", "terveyden edistäminen", "kunnat")),
)

_LANG_RE = re.compile(r"^(fi|sv|en)/(.+)\.json$")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


class ThlHarvester(BaseHarvester):
    """Kerää THL:n tilastokuutiot aihekohtaisista listauksista."""

    name = "thl"
    description = "THL — tilastokuutiot (tartuntataudit, rokotukset, Avohilmo, Hilmo ym.)"
    url = "https://sampo.thl.fi/pivot/prod/fi/"
    subjects: tuple[ThlSubject, ...] = SUBJECTS

    @classmethod
    def source_config(cls) -> dict[str, Any]:
        config = super().source_config()
        config.update({"harvester_type": "rest", "api_base_url": API_URL})
        return config

    async def harvest(self) -> int:
        total = 0
        empty: list[str] = []
        async with self._make_client(timeout=30.0) as client:
            for subject in self.subjects:
                listing = (await self._fetch(client, f"{API_URL}/{subject.code}.json")).json()
                items = (listing.get("link") or {}).get("item") or []
                datasets = self._subject_to_datasets(subject, items)
                if not datasets:
                    empty.append(subject.code)
                    continue
                for dataset in datasets:
                    upsert_dataset(self.conn, dataset)
                self.conn.commit()
                total += len(datasets)
                logger.info("[%s] %s: %d kuutiota", self.name, subject.code, len(datasets))
        if empty:
            msg = (
                f"[{self.name}] Aiheilla ei ollut kuutioita: {', '.join(empty)}. "
                "Aihe on poistunut tai nimetty uudelleen; päivitä SUBJECTS."
            )
            raise RuntimeError(msg)
        logger.info("[%s] Harvest valmis: %d kuutiota", self.name, total)
        return total

    def _subject_to_datasets(
        self, subject: ThlSubject, items: list[dict[str, Any]]
    ) -> list[Dataset]:
        """Yhdistä saman kuution fi-, sv- ja en-linkit yhdeksi aineistoksi."""
        cubes: dict[str, dict[str, str]] = {}
        for item in items:
            href = str(item.get("href") or "")
            if item.get("class") != "dataset" or not href.startswith(CUBE_PREFIX):
                continue
            match = _LANG_RE.match(href[len(CUBE_PREFIX):])
            if not match:
                continue
            lang, path = match.groups()
            cube = cubes.setdefault(path, {})
            cube[lang] = str(item.get("label") or "").strip()
            cube[f"{lang}_href"] = href
        return [
            self._cube_to_dataset(subject, path, cube)
            for path, cube in sorted(cubes.items())
            if cube.get("fi") or cube.get("en") or cube.get("sv")
        ]

    def _cube_to_dataset(
        self, subject: ThlSubject, path: str, cube: dict[str, str]
    ) -> Dataset:
        dataset_id = f"thl-{_slug(path)}"
        title = cube.get("fi") or cube.get("en") or cube.get("sv") or path
        lang = "fi" if cube.get("fi") else ("en" if cube.get("en") else "sv")
        json_url = cube[f"{lang}_href"]
        return self._make_dataset(
            id=dataset_id,
            name=dataset_id,
            title=title,
            title_fi=cube.get("fi", ""),
            title_en=cube.get("en", ""),
            title_sv=cube.get("sv", ""),
            notes_fi=(
                f"THL:n tilastokuutio, aihe: {subject.title}. Kuutiota voi kysyä "
                "JSON-stat-muodossa (parametrit row, column ja filter) tai "
                f"selata THL:n kuutiokäyttöliittymässä. Polku: {path}"
            ),
            organization_id="thl",
            organization_name="thl",
            organization_title="Terveyden ja hyvinvoinnin laitos (THL)",
            keywords_fi=["THL", subject.title, *subject.keywords_fi],
            keywords_en=["THL", "Finnish Institute for Health and Welfare"],
            num_resources=2,
            resources=[
                Resource(
                    id=f"{dataset_id}-json",
                    name=f"{title} (JSON-stat)",
                    name_fi=f"{title} — JSON-stat-rajapinta",
                    format="JSON",
                    url=json_url,
                ),
                Resource(
                    id=f"{dataset_id}-web",
                    name=f"{title} (web)",
                    name_fi=f"{title} — kuutiokäyttöliittymä",
                    format="HTML",
                    url=json_url.removesuffix(".json"),
                ),
            ],
        )
