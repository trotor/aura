"""Datalähteiden keräimet."""

from __future__ import annotations

from aura.harvesters.asub import AsubHarvester
from aura.harvesters.avoindata import AvoindataHarvester
from aura.harvesters.base import BaseHarvester
from aura.harvesters.digitraffic import DigitrafficHarvester
from aura.harvesters.digitransit import DigitransitHarvester
from aura.harvesters.eduskunta import EduskuntaHarvester
from aura.harvesters.etk import EtkHarvester
from aura.harvesters.etsin import EtsinHarvester
from aura.harvesters.finap import FinapHarvester
from aura.harvesters.finavia import FinaviaHarvester
from aura.harvesters.fingrid import FingridHarvester
from aura.harvesters.finlex import FinlexHarvester
from aura.harvesters.fluentoutdoors import FluentOutdoorsHarvester
from aura.harvesters.fmi import FmiHarvester
from aura.harvesters.gtk import GtkHarvester
from aura.harvesters.hri import HriHarvester
from aura.harvesters.kelasto import KelastoHarvester
from aura.harvesters.kirjastot import KirjastotHarvester
from aura.harvesters.koodistot import KoodistotHarvester
from aura.harvesters.kunnat import KunnatHarvester
from aura.harvesters.lajitietokeskus import LajitietokeskusHarvester
from aura.harvesters.lipas import LipasHarvester
from aura.harvesters.lipas_api import LipasApiHarvester
from aura.harvesters.luke import LukeHarvester
from aura.harvesters.luke_kartta import LukeKarttaHarvester
from aura.harvesters.luke_opendata import LukeOpendataHarvester
from aura.harvesters.metsakeskus import MetsakeskusHarvester
from aura.harvesters.mml import MmlHarvester
from aura.harvesters.mobility import FintrafficHarvester, OsmHarvester
from aura.harvesters.overture import OvertureHarvester
from aura.harvesters.paikkatietoikkuna import PaikkatietoikkunaHarvester
from aura.harvesters.paituli import PaituliHarvester
from aura.harvesters.pohtiva import PohtivaHarvester
from aura.harvesters.prh import PrhHarvester
from aura.harvesters.ptv import PtvHarvester
from aura.harvesters.ruokavirasto import RuokavirastoHarvester
from aura.harvesters.sanastot import SanastotHarvester
from aura.harvesters.smartsmear import SmartSmearHarvester
from aura.harvesters.sotkanet import SotkanetHarvester
from aura.harvesters.statfin import StatfinHarvester
from aura.harvesters.statfin_geo import StatfinGeoHarvester

# noqa: F401 — StaticHarvester ei käytetä suoraan, mutta viedään osaksi API:a
from aura.harvesters.static import StaticHarvester  # noqa: F401
from aura.harvesters.stuk import StukHarvester
from aura.harvesters.syke import SykeHarvester
from aura.harvesters.taustakartat import TaustakartatHarvester
from aura.harvesters.thl import ThlHarvester
from aura.harvesters.traficom import TraficomHarvester
from aura.harvesters.traficom_tilastot import TraficomTilastotHarvester
from aura.harvesters.tulospalvelu import TulospalveluHarvester
from aura.harvesters.vaalirahoitus import VaalirahoitusHarvester
from aura.harvesters.valtiokonttori import ValtiokonttoriHarvester
from aura.harvesters.vayla import VaylaHarvester
from aura.harvesters.vipunen import VipunenHarvester

# Rekisteri kaikista harvestereista
HARVESTERS: dict[str, type[BaseHarvester]] = {
    "vipunen": VipunenHarvester,
    "prh": PrhHarvester,
    "kelasto": KelastoHarvester,
    "kirjastot": KirjastotHarvester,
    "avoindata.fi": AvoindataHarvester,
    "hri.fi": HriHarvester,
    "syke": SykeHarvester,
    "statfin": StatfinHarvester,
    "statfin-geo": StatfinGeoHarvester,
    "luke": LukeHarvester,
    "etk": EtkHarvester,
    "asub": AsubHarvester,
    "etsin": EtsinHarvester,
    "thl": ThlHarvester,
    "digitraffic": DigitrafficHarvester,
    "fintraffic": FintrafficHarvester,
    "fingrid": FingridHarvester,
    "openstreetmap": OsmHarvester,
    "digitransit": DigitransitHarvester,
    "eduskunta": EduskuntaHarvester,
    "finap": FinapHarvester,
    "finavia": FinaviaHarvester,
    "finlex": FinlexHarvester,
    "fmi": FmiHarvester,
    "gtk": GtkHarvester,
    "traficom": TraficomHarvester,
    "traficom-tilastot": TraficomTilastotHarvester,
    "tulospalvelu": TulospalveluHarvester,
    "metsakeskus": MetsakeskusHarvester,
    "taustakartat": TaustakartatHarvester,
    "overture": OvertureHarvester,
    "ruokavirasto": RuokavirastoHarvester,
    "vaalirahoitus": VaalirahoitusHarvester,
    "valtiokonttori": ValtiokonttoriHarvester,
    "mml": MmlHarvester,
    "vayla": VaylaHarvester,
    "stuk": StukHarvester,
    "lipas": LipasHarvester,
    "lipas-api": LipasApiHarvester,
    "fluentoutdoors": FluentOutdoorsHarvester,
    "paikkatietoikkuna": PaikkatietoikkunaHarvester,
    "paituli": PaituliHarvester,
    "pohtiva": PohtivaHarvester,
    "ptv": PtvHarvester,
    "kunnat": KunnatHarvester,
    "lajitietokeskus": LajitietokeskusHarvester,
    "koodistot": KoodistotHarvester,
    "sanastot": SanastotHarvester,
    "luke-opendata": LukeOpendataHarvester,
    "luke-kartta": LukeKarttaHarvester,
    "smartsmear": SmartSmearHarvester,
    "sotkanet": SotkanetHarvester,
}


def get_harvester(name: str) -> type[BaseHarvester]:
    """Hae harvester nimellä."""
    if name not in HARVESTERS:
        available = ", ".join(HARVESTERS.keys())
        raise ValueError(f"Tuntematon harvester: {name}. Saatavilla: {available}")
    return HARVESTERS[name]


def get_all_harvesters() -> dict[str, type[BaseHarvester]]:
    """Palauta kaikki rekisteröidyt harvesterit."""
    return HARVESTERS.copy()
