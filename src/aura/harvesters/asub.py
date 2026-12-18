"""Harvester Ahvenanmaan tilasto- ja tutkimustoimiston (ÅSUB) PxWebille.

ÅSUB julkaisee Ahvenanmaan omat tilastot PxWeb-palvelimella
(``pxweb.asub.ax``): työmarkkinat, väestö, asuminen, yritykset, tulot,
maatalous, koulutus, vaalit, ympäristö ja julkinen talous.

Palvelimella ei ole suomenkielistä puuta (``/fi/`` vastaa 404:llä), joten
taulut kerätään ruotsiksi ja englanninkieliset otsikot haetaan ``/en/``-
puusta. Kerätään vain tietokanta ``Statistik``. ``Utredning`` sisältää
ennusteita ja skenaarioita (työmarkkinabarometri, koulutus ja
työmarkkinat 2035), eivätkä ne ole tilastoja.

Lisenssi on CC BY 4.0, lähteeksi mainitaan ÅSUB
(https://www.asub.ax/sv/om-asub/om-asubax/anvandarvillkor-och-hanvisningar,
tarkistettu 18.12.2026).
"""

from __future__ import annotations

from aura.harvesters.pxweb import PxWebHarvester


class AsubHarvester(PxWebHarvester):
    """Kerää ÅSUBin tilastotaulut ruotsinkielisestä PxWeb-puusta."""

    name = "asub"
    description = "Ålands statistik- och utredningsbyrå (ÅSUB) — Ahvenanmaan tilastot"
    url = "https://pxweb.asub.ax/PXWeb/pxweb/sv/Statistik/"
    pxweb_base_url = "https://pxweb.asub.ax/PXWeb/api/v1"
    root_path = "Statistik"
    web_base_url = "https://pxweb.asub.ax/PXWeb/pxweb/sv"
    org_id = "asub"
    org_name = "asub"
    org_title = "Ålands statistik- och utredningsbyrå (ÅSUB)"
    dataset_id_prefix = "asub"
    notes_template = "ÅSUBin tilastotaulu (ruotsiksi)"
    primary_language = "sv"
    harvest_languages = ("en",)
    geographical_coverage = ("Ahvenanmaa",)
    database_keywords_fi = ("Ahvenanmaa", "Åland", "ÅSUB")
    database_keywords_en = ("Åland", "Aland Islands", "ÅSUB")

    def _path_to_keywords(self, path: str) -> list[str]:
        """Kansioiden tunnisteet ovat lyhenteitä (``AR``, ``BOBY``).

        Ne eivät auta haussa, joten avainsanoiksi jäävät tietokannan
        avainsanat ja englanninkieliset kansioiden nimet.
        """
        return []
