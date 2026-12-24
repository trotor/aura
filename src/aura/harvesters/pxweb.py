"""Yhteinen kantaluokka PxWeb-pohjaisille harvestereille."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, NamedTuple

import httpx

from aura.database import add_enrichment, get_enrichments, upsert_dataset
from aura.harvesters.base import BaseHarvester
from aura.models import Dataset, Resource

logger = logging.getLogger(__name__)

#: Tilaston nimen aihe: "Yritystukitilasto" → "Yritystuki".
_STATISTIC_NAME_RE = re.compile(r"\b(\w{4,})tilasto(?:t)?\b", re.IGNORECASE)


class PxWebDatabase(NamedTuple):
    """Yksi PxWeb-palvelimen tietokanta (``/api/v1/fi/<dbid>/``).

    Sama palvelin voi tarjota useita tietokantoja. Tilastokeskuksella
    StatFinin vieressä ovat esimerkiksi Paavo ja kuntien talous.
    """

    dbid: str
    #: Tunnisteen etuliitteen osa: ``<harvesterin etuliite>-<slug>-<taulu>``.
    slug: str
    #: Vain nämä ylimmän tason kansiot. Tyhjä = koko puu. Rajaus pitää
    #: arkistot poissa: Paavon ``arkisto`` on 92 vanhaa vuosiversiota.
    folders: tuple[str, ...] = ()
    #: Kuvauksen pohja tietokannan tauluille.
    notes: str = ""
    #: Avainsanat jokaiselle tietokannan taululle. Taulun otsikko ei yleensä
    #: kerro tietokantaa ("3. Asukkaiden käytettävissä olevat rahatulot"),
    #: ja avainsana painaa haussa kuvausta enemmän.
    keywords_fi: tuple[str, ...] = ()
    keywords_en: tuple[str, ...] = ()
    #: Kerää vain uusin vuosikansio (``2026``), joka valitaan ajonaikaisesti
    #: tietokannan juuresta. Tilastokeskus korvasi Paavon ja kuntien
    #: avainlukujen ``uusin``-kansion vuosikansioilla joulukuussa 2026, ja
    #: kovakoodattu ``uusin`` vastasi 400:lla.
    latest_year_folder: bool = False


class PxWebHarvester(BaseHarvester):
    """Kantaluokka PxWeb API -pohjaisille harvestereille.

    PxWeb-rajapinta on puumainen: juuritaso → aihealueet → alataso → taulut.
    Jokainen taulu on yksi datasetti.

    Aliluokan tarvitsee määritellä:
        - name, description, url
        - pxweb_base_url: PxWeb API:n juuri-URL
        - root_path: Juuripolun nimi (esim. "StatFin", "LUKE")
        - web_base_url: Ihmisluettavan URL:n juuri
        - org_id, org_name, org_title: Organisaatiotiedot
        - dataset_id_prefix: Datasetin ID:n etuliite (esim. "statfin", "luke")
        - notes_template: Kuvauksen pohja (esim. "Tilastokeskuksen tilastotaulu")
    """

    pxweb_base_url: str = ""
    root_path: str = ""
    web_base_url: str = ""
    org_id: str = ""
    org_name: str = ""
    org_title: str = ""
    dataset_id_prefix: str = ""
    notes_template: str = "Tilastotaulu"
    #: Haetaanko englanninkieliset otsikot ``/en/``-puusta. Samat tunnisteet
    #: kuin suomenkielisessä puussa, joten taulu yhdistyy polulla.
    harvest_english: bool = True
    #: Käännöskielet joiden puusta otsikot haetaan. Ruotsi lisättiin
    #: ulkoisen arvion (27.9.2026) jälkeen: ``title_sv`` oli PxWeb-tauluilla
    #: aina tyhjä, vaikka StatFin, Luke ja Traficom tarjoavat ``/sv/``-puun
    #: samoilla tunnisteilla. ``harvest_english = False`` jättää englannin pois.
    harvest_languages: tuple[str, ...] = ("en", "sv")
    #: Vain nämä ylimmän tason kansiot ``root_path``in alta. Tyhjä = koko puu.
    root_folders: tuple[str, ...] = ()
    #: Avainsanat jotka lisätään jokaiselle kerättävälle taululle.
    database_keywords_fi: tuple[str, ...] = ()
    database_keywords_en: tuple[str, ...] = ()
    #: Kieli jonka puusta taulut kerätään. Lähes kaikilla palvelimilla
    #: suomi, mutta ÅSUBin PxWebissä ei ole ``/fi/``-puuta lainkaan: se
    #: vastaa 404:llä, ja ``_crawl_folder`` kirjaisi sen hiljaa nollaksi.
    #: Ruotsinkielinen otsikko tallentuu ``title_sv``:hen, ei ``title_fi``:hin.
    primary_language: str = "fi"
    #: Aluekattavuus jokaiselle taululle. Tyhjä = ``_make_dataset``in
    #: oletus (Suomi).
    geographical_coverage: tuple[str, ...] = ()

    @classmethod
    def source_config(cls) -> dict[str, Any]:
        config = super().source_config()
        config.update({
            "harvester_type": "pxweb",
            "query_protocol": "pxweb",
            "api_base_url": cls.pxweb_base_url,
        })
        return config

    async def harvest(self) -> int:
        async with self._make_client(timeout=60.0) as client:
            # Englanninkielinen puu ensin: suomenkielisen puun taulut saavat
            # otsikon ja kansioiden nimet sieltä. Ilman niitä englanninkielinen
            # kysely ei osu PxWeb-tauluun lainkaan, koska otsikko on vain
            # suomeksi.
            self._english: dict[str, tuple[str, list[str]]] = {}
            self._swedish: dict[str, tuple[str, list[str]]] = {}
            roots = [
                f"{self.root_path}/{folder}" for folder in self.root_folders
            ] or [self.root_path]
            for lang in self.harvest_languages:
                if lang == "en" and not self.harvest_english:
                    continue
                if lang == self.primary_language:
                    continue
                into = self._translations(lang)
                if into is None:
                    continue
                for root in roots:
                    await self._crawl_language(
                        client, f"{self.pxweb_base_url}/{lang}/{root}/", root, [], into,
                    )
                logger.info("[%s] Otsikoita kielellä %s: %d", self.name, lang, len(into))
            total = 0
            for root in roots:
                total += await self._crawl_folder(
                    client,
                    f"{self.pxweb_base_url}/{self.primary_language}/{root}/",
                    path=root,
                )

        logger.info("[%s] Harvest valmis: %d taulua", self.name, total)
        return total

    async def _crawl_folder(
        self,
        client: httpx.AsyncClient,
        url: str,
        path: str,
        folders: tuple[str, ...] = (),
    ) -> int:
        """Käy rekursiivisesti läpi PxWeb-puun.

        ``folders`` on polun kansioiden nimet. Tilaston nimi on vain siellä:
        polussa on koodi (``yrtt``), eikä taulun otsikko mainitse tilastoa.
        """
        try:
            response = await self._fetch(client, url)
            items = response.json()
        except Exception as e:
            logger.warning("[%s] Virhe haettaessa %s: %s", self.name, url, e)
            return 0

        count = 0
        for item in items:
            item_id = item.get("id", "")
            item_type = item.get("type", "")

            if item_type == "l":
                sub_url = f"{url}{item_id}/"
                name = str(item.get("text", "")).strip()
                count += await self._crawl_folder(
                    client,
                    sub_url,
                    f"{path}/{item_id}",
                    (*folders, name) if name else folders,
                )
            elif item_type == "t":
                dataset = self._table_to_dataset(item, path, url, folders)
                upsert_dataset(self.conn, dataset)
                count += 1

        if count > 0:
            self.conn.commit()
            logger.info("[%s] Haettu %d taulua polusta %s", self.name, count, path)

        return count

    def _translations(self, lang: str) -> dict[str, tuple[str, list[str]]] | None:
        """Kielen käännöstaulu (``polku/taulu → (otsikko, kansiot)``), tai None."""
        if lang == "en":
            return self._english
        if lang == "sv":
            return self._swedish
        return None

    async def _crawl_english(
        self, client: httpx.AsyncClient, url: str, path: str, folders: list[str]
    ) -> None:
        """Kerää englanninkieliset otsikot (``_crawl_language`` englannille)."""
        await self._crawl_language(client, url, path, folders, self._english)

    async def _crawl_language(
        self,
        client: httpx.AsyncClient,
        url: str,
        path: str,
        folders: list[str],
        into: dict[str, tuple[str, list[str]]],
    ) -> None:
        """Kerää ``polku/taulu → (otsikko, kansioiden nimet)`` käännöspuusta.

        Virhe ei kaada keruuta: käännetty otsikko on lisä, ja puuttuva
        kansio tarkoittaa vain että sen tauluilla ei ole käännöstä.
        """
        try:
            items = (await self._fetch(client, url)).json()
        except Exception as e:
            logger.debug("[%s] Käännöskansio ohitettiin %s: %s", self.name, url, e)
            return
        for item in items:
            item_id = item.get("id", "")
            text = str(item.get("text", "")).strip()
            if item.get("type") == "l":
                await self._crawl_language(
                    client, f"{url}{item_id}/", f"{path}/{item_id}", [*folders, text], into
                )
            elif item.get("type") == "t" and text:
                into[f"{path}/{item_id}"] = (text, folders)

    def _table_to_dataset(
        self,
        item: dict[str, Any],
        path: str,
        base_url: str,
        folders: tuple[str, ...] = (),
    ) -> Dataset:
        """Muunna PxWeb-taulu Dataset-olioksi."""
        table_id = item.get("id", "")
        title = item.get("text", "")
        updated = item.get("updated", "")

        dataset_id = f"{self.dataset_id_prefix}-{table_id}"
        table_url = f"{base_url}{table_id}"

        # PxWebin selainkäyttöliittymä koodaa kansiopolun **kaksoisalaviivoilla**,
        # ei kauttaviivoilla: API-polku ``StatFin/adopt`` on selaimessa
        # ``StatFin/StatFin__adopt``. Kauttaviivamuoto vastaa 404:llä.
        #
        # Tämä oli rikki kaikilla PxWeb-lähteillä: 2 186 datasetin HTML-resurssi
        # osoitti sivulle jota ei ole. Rikkinäinen linkki ei näy missään
        # mittarissa, koska haku ja query_data käyttävät PXWEB-resurssia.
        web_path = path.replace("/", "__")
        web_url = f"{self.web_base_url}/{self.root_path}/{web_path}/{table_id}"

        freq = self._guess_frequency(path)

        title_en, folders_en = getattr(self, "_english", {}).get(
            f"{path}/{table_id}", ("", [])
        )
        title_sv, _ = getattr(self, "_swedish", {}).get(f"{path}/{table_id}", ("", []))
        title_fi = title
        if self.primary_language == "sv":
            title_fi, title_sv = "", title
        # Muunkieliset kansioiden nimet eivät kuulu suomenkielisiin kenttiin.
        names = folders if self.primary_language == "fi" else ()
        statistic = f": {' / '.join(names)}" if names else ""
        keywords_fi = [
            *self.database_keywords_fi,
            *self._path_to_keywords(path),
            *self._folder_keywords(names),
        ]
        extra: dict[str, Any] = {}
        if self.geographical_coverage:
            extra["geographical_coverage"] = list(self.geographical_coverage)

        return self._make_dataset(
            id=dataset_id,
            name=f"{self.dataset_id_prefix}-{table_id.replace('.px', '').lower()}",
            title=title,
            title_fi=title_fi,
            title_en=title_en,
            title_sv=title_sv,
            keywords_en=[*self.database_keywords_en, *(f for f in folders_en if f)],
            notes_fi=f"{self.notes_template}{statistic}. Polku: {path}/{table_id}",
            update_frequency=freq,
            organization_id=self.org_id,
            organization_name=self.org_name,
            organization_title=self.org_title,
            metadata_modified=updated,
            keywords_fi=list(dict.fromkeys(keywords_fi)),
            num_resources=2,
            resources=[
                Resource(
                    id=f"{dataset_id}-pxweb",
                    name=f"{table_id} (PxWeb API)",
                    name_fi=f"{title} — PxWeb-rajapinta",
                    format="PXWEB",
                    url=table_url,
                ),
                Resource(
                    id=f"{dataset_id}-web",
                    name=f"{table_id} (web)",
                    name_fi=f"{title} — verkkosivu",
                    format="HTML",
                    url=web_url,
                ),
            ],
            estimated_size_bytes=5_000_000,
            **extra,
        )

    @staticmethod
    def _guess_frequency(path: str) -> str:
        """Arvioi päivitystiheys polusta: PxWeb ei kerro sitä.

        ``kk`` hyväksytään vain omana sanaosanaan (``_kk``, ``kk/``).
        Pelkkä osamerkkijono osui myös sanoihin kuten "eläkkeen", jolloin
        lähes jokainen ETK:n taulu olisi merkitty kuukausittaiseksi.
        """
        path_lower = path.lower()
        tokens = [t for t in re.split(r"[^0-9a-zåäö]+", path_lower) if t]
        if "kuukau" in path_lower or "kk" in tokens:
            return "kuukausittain"
        if "neljännes" in path_lower or "vuosinelj" in path_lower:
            return "neljännesvuosittain"
        return "vuosittain"

    async def harvest_dimensions(self, limit: int = 0) -> int:
        """Hae taulujen dimensiotiedot ja tallenna enrichmenteiksi.

        Hakee jokaisen PxWeb-taulun muuttujat (variables) API:sta ja
        tallentaa ne data_fields-rikastuksena. Ohittaa jo rikastetut.

        Args:
            limit: Enimmäismäärä tauluja (0 = kaikki).

        Returns:
            Rikastettujen taulujen lukumäärä.
        """
        # Hae kaikki tämän lähteen PxWeb-resurssit
        rows = self.conn.execute(
            """
            SELECT d.id, r.url FROM datasets d
            JOIN resources r ON r.dataset_id = d.id
            WHERE d.source = ? AND r.format = 'PXWEB'
            ORDER BY d.id
            """,
            (self.name,),
        ).fetchall()

        # Suodata jo rikastetut
        to_enrich = []
        for row in rows:
            existing = get_enrichments(self.conn, row[0])
            if any(e["field"] == "data_fields" for e in existing):
                continue
            to_enrich.append((row[0], row[1]))

        if limit > 0:
            to_enrich = to_enrich[:limit]

        if not to_enrich:
            logger.info("[%s] Kaikki taulut on jo rikastettu", self.name)
            return 0

        logger.info(
            "[%s] Rikastetaan %d / %d taulua dimensiotiedoilla",
            self.name, len(to_enrich), len(rows),
        )

        enriched = 0
        async with self._make_client(timeout=30.0) as client:
            for i, (dataset_id, api_url) in enumerate(to_enrich):
                try:
                    resp = await self._fetch(client, api_url)
                    meta = resp.json()
                except Exception as e:
                    logger.debug("[%s] Ohitetaan %s: %s", self.name, dataset_id, e)
                    continue

                variables = meta.get("variables", [])
                if not variables:
                    continue

                fields = []
                time_var = None
                for var in variables:
                    code = var.get("code", "")
                    text = var.get("text", code)
                    values = var.get("values", [])
                    value_texts = var.get("valueTexts", [])
                    field_info: dict[str, Any] = {
                        "code": code,
                        "name": text,
                        "value_count": len(values),
                    }
                    # Näytä muutama esimerkkiarvo
                    examples = value_texts[:5] if value_texts else values[:5]
                    if examples:
                        field_info["examples"] = examples
                    fields.append(field_info)

                    # Tunnista aikadimensio
                    if code.lower() in ("vuosi", "year", "kuukausi", "month",
                                         "vuosineljännes", "quarter"):
                        time_var = var

                add_enrichment(
                    self.conn,
                    dataset_id,
                    "data_fields",
                    json.dumps(fields, ensure_ascii=False),
                    confidence="verified",
                    source_type="harvest",
                    source_detail=f"PxWeb API {api_url}",
                )

                # Tallenna ajallinen kattavuus aikadimension perusteella
                if time_var:
                    time_values = time_var.get("values", [])
                    if len(time_values) >= 2:
                        temporal = f"{time_values[0]}–{time_values[-1]}"
                        add_enrichment(
                            self.conn,
                            dataset_id,
                            "temporal_coverage",
                            temporal,
                            confidence="verified",
                            source_type="harvest",
                            source_detail=f"PxWeb API {api_url}",
                        )

                enriched += 1
                if (i + 1) % 100 == 0:
                    logger.info(
                        "[%s] Rikastettu %d / %d taulua",
                        self.name, enriched, len(to_enrich),
                    )

        logger.info(
            "[%s] Dimensiorikastus valmis: %d taulua", self.name, enriched,
        )
        return enriched

    def _path_to_keywords(self, path: str) -> list[str]:
        """Muunna polku avainsanoiksi."""
        parts = path.split("/")
        skip = {self.root_path, *self.root_folders}
        return [p for p in parts if p and p not in skip]

    @staticmethod
    def _folder_keywords(folders: tuple[str, ...]) -> list[str]:
        """Kansioiden nimet ja niiden tilastojen aiheet avainsanoiksi.

        Aihe tarvitaan erikseen, koska yhdyssana indeksoituu yhtenä sanana:
        haku "yritystuki" ei osu sanaan "Yritystukitilasto".
        """
        keywords: list[str] = []
        for name in folders:
            keywords += [name, *_STATISTIC_NAME_RE.findall(name)]
        return keywords
