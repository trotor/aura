"""Yhteiset testikiinnitykset."""

from __future__ import annotations

from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _nollaa_tyokaluprofiili() -> Iterator[None]:
    """Palauta ``mcp``-singletonin työkaluprofiili jokaisen testin jälkeen.

    ``create_asgi_app`` ja ``serve`` ottavat julkisen profiilin käyttöön,
    ja se on näkyvyysmuunnos moduulitason palvelimessa. Ilman nollausta
    yksi ASGI-testi piilottaisi ylläpitotyökalut kaikilta sen jälkeen
    ajettavilta testeiltä.
    """
    yield
    from aura.server import mcp, reset_tool_profile

    reset_tool_profile(mcp)


@pytest.fixture(autouse=True)
def _elava_saatavuus_pois(monkeypatch: pytest.MonkeyPatch) -> None:
    """Elävä saatavuustarkistus pois oletuksena: testit eivät saa tehdä
    verkkopyyntöjä katalogin osoitteisiin. Tarkistusta testataan erikseen
    (test_availability.py) ja kytketään päälle siellä missä sitä tarvitaan."""
    monkeypatch.setenv("AURA_LIVE_AVAILABILITY", "0")
