"""Resurssien elävä saatavuustarkistus (aura.availability).

Tausta: julkaisijan palvelin voi lakata vastaamasta niin, että katalogi
osoittaa siihen yhä. Tallennetut tarkistukset kattavat vain osan
resursseista ja vanhenevat, joten käyttäjä saattoi saada kymmenen
samanarvoista latauslinkkiä, joista kahdeksan ei toiminut. Tarkistus
tehdään nyt kysyttäessä: lyhyt HEAD/GET per resurssi, isäntä kerrallaan.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterator

import httpx
import pytest

from aura import availability
from aura.availability import ResourceStatus, check_resources

DEAD = "https://kuollut.example.fi/tiedostot"
LIVE = "https://elava.example.fi/data"


@pytest.fixture(autouse=True)
def _tyhja_valimuisti(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    availability.clear_cache()
    # Testien isännät eivät ratkea; julkisuustarkistus ohitetaan, jotta
    # MockTransport saa pyynnöt. Itse tarkistus on testattu test_net.py:ssä.
    monkeypatch.setattr(availability, "_client_hooks", lambda: {})
    yield
    availability.clear_cache()


def _transport(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def _dead_host_handler(calls: list[str]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.host == "kuollut.example.fi":
            raise httpx.ConnectTimeout("timed out", request=request)
        return httpx.Response(200)

    return handler


async def test_vastaamaton_isanta_merkitaan_kerran_eika_jokaista_resurssia_odoteta() -> None:
    calls: list[str] = []
    items = [(f"{DEAD}/ostot_{y}.xlsx.zip", "XLSX") for y in range(2016, 2024)]
    items += [(f"{LIVE}/ostot_2024.xlsx.zip", "XLSX"), (f"{LIVE}/ostot_2025.xlsx.zip", "XLSX")]

    result = await check_resources(items, transport=_transport(_dead_host_handler(calls)))

    assert [s.available for s in result] == [False] * 8 + [True] * 2
    assert all(s.reason == "aikakatkaisu" for s in result[:8])
    assert all(s.host == "kuollut.example.fi" for s in result[:8])
    # Kuolleeseen isäntään yritettiin vain kerran; loput seitsemän päätellään.
    assert sum("kuollut" in c for c in calls) == 1


@pytest.mark.parametrize(
    ("status", "available"),
    [
        (200, True),
        (206, True),
        (404, False),
        (410, False),
        (503, False),
        (401, None),
        (403, None),
        (429, None),
    ],
)
async def test_http_tila_luokitellaan(status: int, available: bool | None) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status)

    [s] = await check_resources([(f"{LIVE}/x.csv", "CSV")], transport=_transport(handler))

    assert s.available is available
    assert s.status_code == status
    if available is None:
        # Torjunta tai rajoitus ei kerro että aineisto puuttuu: palvelin
        # voi estää juuri tämän palvelimen (CloudFront 403) tai kuormittaa.
        assert s.reason.startswith(f"HTTP {status}")


async def test_head_hylatty_kokeillaan_getilla_lukematta_runkoa() -> None:
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "HEAD":
            return httpx.Response(405)
        assert request.headers.get("Range") == "bytes=0-0"
        return httpx.Response(200, content=b"x" * 1000)

    [s] = await check_resources([(f"{LIVE}/x.csv", "CSV")], transport=_transport(handler))

    assert s.available is True
    assert methods == ["HEAD", "GET"]


async def test_ogc_palvelu_mitataan_getcapabilitiesilla() -> None:
    seen: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200)

    [s] = await check_resources(
        [("https://kartta.example.fi/geoserver/wfs", "WFS")], transport=_transport(handler)
    )

    assert s.available is True
    assert [u.params.get("request") for u in seen] == ["GetCapabilities"]


async def test_tulos_valimuistissa() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200)

    items = [(f"{LIVE}/a.csv", "CSV")]
    await check_resources(items, transport=_transport(handler))
    await check_resources(items, transport=_transport(handler))

    assert len(calls) == 1


async def test_valimuisti_vanhenee(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200)

    now = [1000.0]
    monkeypatch.setattr(availability, "_now", lambda: now[0])
    items = [(f"{LIVE}/a.csv", "CSV")]
    await check_resources(items, transport=_transport(handler))
    now[0] += availability.CACHE_TTL_SECONDS + 1
    await check_resources(items, transport=_transport(handler))

    assert len(calls) == 2


async def test_aikaraja_jattaa_keskeneraiset_tarkistamatta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow_probe(client: httpx.AsyncClient, url: str, fmt: str | None) -> ResourceStatus:
        if "hidas" in url:
            await asyncio.sleep(5)
        return ResourceStatus(available=True, host=httpx.URL(url).host)

    monkeypatch.setattr(availability, "_probe_status", slow_probe)
    started = time.monotonic()
    result = await check_resources(
        [(f"{LIVE}/nopea.csv", "CSV"), ("https://hidas.example.fi/x.csv", "CSV")],
        deadline=0.2,
    )

    assert time.monotonic() - started < 1.0
    assert result[0].available is True
    assert result[1].available is None
    assert result[1].reason == "ei ehditty tarkistaa"


async def test_keskeneraista_ei_tallenneta_valimuistiin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow_probe(client: httpx.AsyncClient, url: str, fmt: str | None) -> ResourceStatus:
        await asyncio.sleep(5)
        return ResourceStatus(available=True)

    monkeypatch.setattr(availability, "_probe_status", slow_probe)
    await check_resources([(f"{LIVE}/x.csv", "CSV")], deadline=0.05)

    assert availability._cache == {}


async def test_ei_julkinen_osoite_jaa_tarkistamatta(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(availability, "_client_hooks", availability._public_hooks)
    [s] = await check_resources([("http://127.0.0.1:9/x.csv", "CSV")])

    assert s.available is None
    assert s.reason == "osoitetta ei tarkistettu"


async def test_tuntematon_nimi_on_tavoittamaton(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(availability, "_client_hooks", availability._public_hooks)

    async def fail(*args: object, **kwargs: object) -> object:
        raise OSError("nodename nor servname provided")

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", fail)
    [s] = await check_resources([("https://poistunut.example.fi/x.csv", "CSV")])

    assert s.available is False
    assert s.reason == "nimeä ei löydy"


async def test_ei_http_osoitetta_ei_tarkisteta() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("ei pyyntöä")

    [s] = await check_resources([("ftp://x/y", "CSV")], transport=_transport(handler))

    assert s.available is None


def test_elava_tarkistus_pois_ymparistomuuttujalla(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AURA_LIVE_AVAILABILITY", "0")
    assert availability.live_enabled() is False
    monkeypatch.setenv("AURA_LIVE_AVAILABILITY", "1")
    assert availability.live_enabled() is True


# --- Väärät hälytykset: vain yhteyden puuttuminen on "isäntä ei vastaa" -----


async def test_lukuaikakatkaisu_ei_ole_kuollut_isanta() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if "hidas" in request.url.path:
            raise httpx.ReadTimeout("hidas vastaus", request=request)
        return httpx.Response(200)

    items = [(f"{LIVE}/hidas.xml", "XML"), (f"{LIVE}/a.csv", "CSV"), (f"{LIVE}/b.csv", "CSV")]
    result = await check_resources(items, transport=_transport(handler))

    assert result[0].available is None
    assert result[0].reason == "vastaus ei valmistunut aikarajassa"
    # Isäntä vastasi, joten muut tarkistetaan eikä niitä päätellä.
    assert [s.available for s in result[1:]] == [True, True]


async def test_yhteysvirhe_on_kuollut_isanta() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    [s] = await check_resources([(f"{LIVE}/a.csv", "CSV")], transport=_transport(handler))

    assert s.available is False
    assert s.reason == "yhteys ei auennut"


async def test_head_404_tarkistetaan_viela_getilla() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404 if request.method == "HEAD" else 206)

    [s] = await check_resources([(f"{LIVE}/a.csv", "CSV")], transport=_transport(handler))

    assert s.available is True


async def test_tayttynyt_portti_ei_jonota_rajatta(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(availability, "MAX_CONCURRENT_CHECKS", 1)
    monkeypatch.setattr(availability, "GATE_WAIT_SECONDS", 0.05)
    availability._gate = None
    release = asyncio.Event()

    async def blocking_probe(
        client: httpx.AsyncClient, url: str, fmt: str | None
    ) -> ResourceStatus:
        await release.wait()
        return ResourceStatus(available=True)

    monkeypatch.setattr(availability, "_probe_status", blocking_probe)
    first = asyncio.ensure_future(check_resources([(f"{LIVE}/a.csv", "CSV")]))
    await asyncio.sleep(0.01)
    started = time.monotonic()
    [s] = await check_resources([(f"{LIVE}/b.csv", "CSV")])

    assert time.monotonic() - started < 0.5
    assert s.available is None and s.reason == availability.NOT_CHECKED
    release.set()
    await first
    availability._gate = None
