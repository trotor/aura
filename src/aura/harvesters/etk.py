"""Harvester Eläketurvakeskuksen (ETK) tilastotietokannalle.

ETK:n tilastotietokanta on PxWeb-palvelin (``tilastot.etk.fi``), jossa on
eläketilastot: lakisääteisen eläkkeen saajat, työ- ja kansaneläkkeensaajat,
eläkkeelle siirtyminen ja eläkkeellesiirtymisikä, eläkemenot ja
työeläkevakuutetut. Sotkanetissa näistä on vain 17 indikaattoria.

Lisenssi on CC BY 4.0, lähteeksi mainitaan Eläketurvakeskus
(https://www.etk.fi/tilastot/tilastotietokanta/, tarkistettu 18.12.2026).
"""

from __future__ import annotations

from aura.harvesters.pxweb import PxWebHarvester


class EtkHarvester(PxWebHarvester):
    """Kerää tilastotaulut ETK:n PxWeb-tilastotietokannasta.

    Sama PxWeb-rajapinta kuin Tilastokeskuksella. Puu on suomeksi,
    ruotsiksi ja englanniksi samoilla tunnisteilla.
    """

    name = "etk"
    description = "Eläketurvakeskus (ETK) — eläketilastot"
    url = "https://tilastot.etk.fi/pxweb/fi/ETK/"
    pxweb_base_url = "https://tilastot.etk.fi/api/v1"
    root_path = "ETK"
    web_base_url = "https://tilastot.etk.fi/pxweb/fi"
    org_id = "elaketurvakeskus"
    org_name = "elaketurvakeskus"
    org_title = "Eläketurvakeskus"
    dataset_id_prefix = "etk"
    notes_template = "Eläketurvakeskuksen tilastotaulu"
    database_keywords_fi = ("eläke", "eläketurva", "Eläketurvakeskus")
    database_keywords_en = ("pension", "Finnish Centre for Pensions")
