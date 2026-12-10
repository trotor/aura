"""Resurssien elävä saatavuustarkistus.

**Miksi.** Julkaisijan palvelin voi lakata vastaamasta niin, että katalogi
osoittaa siihen yhä. Tallennetut tarkistukset (``aura.health``) kattavat
vain osan resursseista ja vanhenevat ajojen välissä, joten käyttäjä saattoi
saada kymmenen samanarvoista latauslinkkiä, joista kahdeksan ei vastannut
lainkaan — eikä mikään kertonut sitä ennen kuin hän oli kokeillut kaikkia.

Tarkistus tehdään siksi kysyttäessä, ja se on mitoitettu kulkemaan joka
``inspect_dataset``-kutsun mukana:

- **isäntä kerrallaan.** Ensimmäinen resurssi tarkistetaan yksin. Jos isäntä
  ei vastaa lainkaan (aikakatkaisu, yhteys, nimi), saman isännän loput
  merkitään samalla syyllä odottamatta jokaista erikseen. Muuten loput
  tarkistetaan pienellä rinnakkaisuudella.
- **yksi aikaraja koko tarkistukselle.** Kesken jääneet jäävät tilaan
  ``None`` ("ei ehditty tarkistaa") eivätkä päädy välimuistiin.
- **runkoa ei lueta.** HEAD, ja jos palvelin ei hyväksy sitä, GET
  ``Range: bytes=0-0`` virtana, joka suljetaan heti otsakkeiden jälkeen.
- **väärä hälytys on kalliimpi kuin puuttuva.** Vain yhteysvirheet ja
  HTTP 404/410/5xx tarkoittavat "ei saatavilla". 401/403/429 kertovat
  että palvelin torjui juuri tämän tarkistajan (esim. CloudFront estää
  palvelinosoitteita) tai rajoittaa kuormaa — ne jäävät tilaan ``None``.

Pyynnöt kulkevat ``aura.net``-julkisuustarkistuksen läpi: katalogin osoite
voi osoittaa minne tahansa.

Mitattu 10.12.2026: 300 resurssia, jotka tallennettu tarkistus oli merkinnyt
toimiviksi (200 WFS/WMS/API/JSON, 100 muuta), 5,3 sekunnissa. 288 vastasi,
8 jäi tilaan ``None`` (429, 400, 403, hidas vastaus) ja 4 merkittiin
tavoittamattomiksi. Kaikki neljä varmistettiin käsin 40 sekunnin
aikarajalla oikeasti rikkinäisiksi (410, 404, 503, yhteys ei aukea):
vääriä hälytyksiä 0/300, tallennettu tieto oli vanhentunut.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from aura.constants import user_agent
from aura.health import SKIP_HEAD_PATTERNS, probe_url
from aura.net import BlockedURLError, ensure_public

#: Ympäristömuuttuja jolla elävä tarkistus kytketään pois (``0``).
LIVE_ENV = "AURA_LIVE_AVAILABILITY"

#: Yhden pyynnön aikarajat. Yhteys on lyhyempi: vastaamaton isäntä on
#: yleisin vika, ja se on tunnistettava nopeasti.
REQUEST_TIMEOUT = httpx.Timeout(5.0, connect=3.0)
#: Koko tarkistuksen aikaraja sekunteina.
DEADLINE_SECONDS = 6.0
#: Saman isännän rinnakkaiset pyynnöt ensimmäisen onnistuneen jälkeen.
#: Mitattu 10.12.2026: 30 resurssin avoindata.fi-aineisto (linkit
#: ohjautuvat S3:een) jätti arvolla 3 neljä resurssia aikarajan ulkopuolelle
#: (6,0 s); arvolla 5 kaikki valmistuivat 4,5 sekunnissa.
PER_HOST_CONCURRENCY = 5
#: Tuloksen elinaika välimuistissa.
CACHE_TTL_SECONDS = 600.0
CACHE_MAX_ENTRIES = 4096
#: Yhtäaikaiset tarkistukset koko prosessissa. Rajaa sen, kuinka paljon
#: liikennettä julkinen reitti voi saada palvelimen tekemään.
MAX_CONCURRENT_CHECKS = 4
#: Kuinka kauan vuoroa odotetaan, kun raja on täynnä. Sen jälkeen vastataan
#: "ei ehditty tarkistaa" eikä jonoteta: julkinen reitti ei saa ruuhkauttaa
#: inspect_datasetia.
GATE_WAIT_SECONDS = 1.0

NOT_CHECKED = "ei ehditty tarkistaa"


@dataclass
class ResourceStatus:
    """Yhden resurssin tila. ``available=None`` = ei tiedetä."""

    available: bool | None
    reason: str = ""
    status_code: int | None = None
    host: str = ""
    archived: dict[str, str] | None = field(default=None)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"available": self.available}
        if self.reason:
            out["reason"] = self.reason
        if self.status_code is not None:
            out["status_code"] = self.status_code
        if self.archived:
            out["archived"] = self.archived
        return out


_cache: OrderedDict[tuple[str, str], tuple[float, ResourceStatus]] = OrderedDict()
_gate: asyncio.Semaphore | None = None
_gate_loop: asyncio.AbstractEventLoop | None = None


def _now() -> float:
    return time.monotonic()


def live_enabled() -> bool:
    return os.environ.get(LIVE_ENV, "1").strip().lower() not in ("0", "false", "no", "off")


def clear_cache() -> None:
    _cache.clear()


def _public_hooks() -> dict[str, list[Callable[[httpx.Request], Awaitable[None]]]]:
    return {"request": [ensure_public]}


#: Pyyntökoukut. Testit korvaavat tämän, koska testien isännät eivät ratkea.
_client_hooks = _public_hooks


def _classify(code: int, host: str) -> ResourceStatus:
    if code < 400:
        return ResourceStatus(available=True, status_code=code, host=host)
    if code in (404, 410) or code >= 500:
        return ResourceStatus(available=False, reason=f"HTTP {code}", status_code=code, host=host)
    if code in (401, 403):
        why = "palvelin torjui tarkistuksen, aineisto voi vaatia tunnistautumisen"
    elif code == 429:
        why = "palvelin rajoitti pyyntöjä"
    else:
        why = "palvelin ei hyväksynyt tarkistuspyyntöä"
    return ResourceStatus(available=None, reason=f"HTTP {code}: {why}", status_code=code, host=host)


async def _probe_status(client: httpx.AsyncClient, url: str, fmt: str | None) -> ResourceStatus:
    host = httpx.URL(url).host
    target = probe_url(url, fmt)
    try:
        if not any(p in url.lower() for p in SKIP_HEAD_PATTERNS):
            response = await client.head(target, follow_redirects=True)
            if response.status_code < 400:
                return _classify(response.status_code, host)
            # Kaikki palvelimet eivät tue HEADia (myös 404 HEADiin on nähty),
            # joten virhe varmistetaan GETillä kuten aura.healthissa.
        async with client.stream(
            "GET", target, follow_redirects=True, headers={"Range": "bytes=0-0"}
        ) as response:
            return _classify(response.status_code, host)
    except httpx.ConnectTimeout:
        return ResourceStatus(available=False, reason="aikakatkaisu", host=host)
    except httpx.TimeoutException:
        # Yhteys aukesi mutta vastaus viipyi: isäntä on elossa, aineistosta
        # ei tiedetä. Hidas GetCapabilities ei saa merkitä palvelua kuolleeksi.
        return ResourceStatus(
            available=None, reason="vastaus ei valmistunut aikarajassa", host=host
        )
    except BlockedURLError as exc:
        if isinstance(exc.__cause__, OSError):
            return ResourceStatus(available=False, reason="nimeä ei löydy", host=host)
        return ResourceStatus(available=None, reason="osoitetta ei tarkistettu", host=host)
    except httpx.ConnectError:
        return ResourceStatus(available=False, reason="yhteys ei auennut", host=host)
    except httpx.HTTPError as exc:
        return ResourceStatus(
            available=None, reason=f"tarkistus epäonnistui: {type(exc).__name__}", host=host
        )


def _host_down(status: ResourceStatus) -> bool:
    """Ei HTTP-vastausta lainkaan: isäntä ei vastaa."""
    return status.available is False and status.status_code is None


def _remember(key: tuple[str, str], status: ResourceStatus) -> None:
    _cache[key] = (_now(), status)
    _cache.move_to_end(key)
    while len(_cache) > CACHE_MAX_ENTRIES:
        _cache.popitem(last=False)


def _cached(key: tuple[str, str]) -> ResourceStatus | None:
    hit = _cache.get(key)
    if hit is None:
        return None
    stamp, status = hit
    if _now() - stamp > CACHE_TTL_SECONDS:
        del _cache[key]
        return None
    return status


def _process_gate() -> asyncio.Semaphore:
    global _gate, _gate_loop
    loop = asyncio.get_running_loop()
    if _gate is None or _gate_loop is not loop:
        _gate = asyncio.Semaphore(MAX_CONCURRENT_CHECKS)
        _gate_loop = loop
    return _gate


async def _check_host(
    client: httpx.AsyncClient,
    keys: list[tuple[str, str]],
    results: dict[tuple[str, str], ResourceStatus],
) -> None:
    first, rest = keys[0], keys[1:]
    status = await _probe_status(client, first[0], first[1] or None)
    results[first] = status
    _remember(first, status)
    if _host_down(status):
        for key in rest:
            results[key] = status
            _remember(key, status)
        return
    gate = asyncio.Semaphore(PER_HOST_CONCURRENCY)

    async def one(key: tuple[str, str]) -> None:
        async with gate:
            s = await _probe_status(client, key[0], key[1] or None)
        results[key] = s
        _remember(key, s)

    await asyncio.gather(*(one(k) for k in rest))


async def _run_hosts(
    by_host: dict[str, list[tuple[str, str]]],
    results: dict[tuple[str, str], ResourceStatus],
    transport: httpx.AsyncBaseTransport | None,
    deadline: float,
) -> None:
    async with httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT,
        headers={"User-Agent": user_agent()},
        event_hooks=_client_hooks(),
        transport=transport,
    ) as client:
        tasks = [
            asyncio.ensure_future(_check_host(client, host_keys, results))
            for host_keys in by_host.values()
        ]
        _, pending = await asyncio.wait(tasks, timeout=deadline)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


async def check_resources(
    items: list[tuple[str, str | None]],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    deadline: float = DEADLINE_SECONDS,
) -> list[ResourceStatus]:
    """Tarkista ``(url, formaatti)``-parit. Palauttaa tilat samassa järjestyksessä."""
    keys = [(url or "", (fmt or "").upper()) for url, fmt in items]
    results: dict[tuple[str, str], ResourceStatus] = {}
    by_host: dict[str, list[tuple[str, str]]] = {}
    for key in dict.fromkeys(keys):
        url = key[0]
        if not url.lower().startswith(("http://", "https://")):
            results[key] = ResourceStatus(available=None, reason="ei HTTP-osoite")
            continue
        if (hit := _cached(key)) is not None:
            results[key] = hit
            continue
        try:
            host = httpx.URL(url).host.lower()
        except httpx.InvalidURL:
            results[key] = ResourceStatus(available=None, reason="virheellinen osoite")
            continue
        by_host.setdefault(host, []).append(key)

    if by_host:
        gate = _process_gate()
        try:
            await asyncio.wait_for(gate.acquire(), timeout=GATE_WAIT_SECONDS)
        except TimeoutError:
            by_host = {}
        else:
            try:
                await _run_hosts(by_host, results, transport, deadline)
            finally:
                gate.release()

    return [results.get(key) or ResourceStatus(available=None, reason=NOT_CHECKED) for key in keys]


# --- Aineistotason arvio: tarkistus + arkistokopiot + huomautukset ---------

#: Enintään näin monta resurssia tarkistetaan yhdellä kutsulla.
MAX_PROBED_RESOURCES = 30
#: Arkistokoukun aikaraja sekunteina. Arkistopalvelut voivat olla hitaita
#: tai poissa käytöstä; vastaus ei saa odottaa niitä.
ARCHIVE_DEADLINE_SECONDS = 6.0
ARCHIVE_HOOK = "inspect_dataset.archived_copies"


def _valid_copy(value: Any) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None
    url = str(value.get("url") or "")
    if not url.startswith("https://"):
        return None
    return {
        "url": url,
        "captured_at": str(value.get("captured_at") or ""),
        "source": str(value.get("source") or ""),
    }


async def _archived_copies(
    conn: Any, dataset: dict[str, Any], missing: list[dict[str, Any]]
) -> dict[int, dict[str, str]]:
    from aura import extensions

    if not missing or not extensions.has(ARCHIVE_HOOK):
        return {}
    try:
        contributions = await asyncio.wait_for(
            extensions.call_all(ARCHIVE_HOOK, conn=conn, dataset=dataset, resources=missing),
            timeout=ARCHIVE_DEADLINE_SECONDS,
        )
    except TimeoutError:
        return {}
    wanted = {r["index"] for r in missing}
    out: dict[int, dict[str, str]] = {}
    for contribution in contributions:
        if not isinstance(contribution, dict):
            continue
        for index, value in contribution.items():
            if index in wanted and index not in out and (copy := _valid_copy(value)):
                out[index] = copy
    return out


async def assess_dataset(
    conn: Any,
    dataset: dict[str, Any],
    resources: list[dict[str, Any]],
    *,
    formats: list[str] | None = None,
) -> list[ResourceStatus] | None:
    """Tarkista aineiston resurssit ja liitä arkistokopiot vastaamattomille.

    Palauttaa ``None`` jos elävä tarkistus on pois päältä. ``formats``
    antaa resurssien päätellyt formaatit (OGC-palvelut mitataan
    GetCapabilitiesilla); muuten käytetään resurssin omaa kenttää.
    """
    if not live_enabled():
        return None
    shown = resources[:MAX_PROBED_RESOURCES]
    fmts = formats or [str(r.get("format") or "") for r in shown]
    statuses = await check_resources(
        [(str(r.get("url") or ""), fmts[i] if i < len(fmts) else None) for i, r in enumerate(shown)]
    )
    # Välimuistin oliot ovat jaettuja: kopioidaan ennen arkistolinkin liittämistä.
    statuses = [ResourceStatus(s.available, s.reason, s.status_code, s.host) for s in statuses]
    missing = [
        {
            "index": i,
            "url": str(shown[i].get("url") or ""),
            "format": fmts[i] if i < len(fmts) else "",
        }
        for i, s in enumerate(statuses)
        if s.available is False
    ]
    for index, copy in (await _archived_copies(conn, dataset, missing)).items():
        statuses[index].archived = copy
    return statuses


def _ranges(indices: list[int]) -> str:
    parts: list[str] = []
    start = prev = indices[0]
    for i in indices[1:]:
        if i == prev + 1:
            prev = i
            continue
        parts.append(f"{start}–{prev}" if prev > start else str(start))
        start = prev = i
    parts.append(f"{start}–{prev}" if prev > start else str(start))
    return ", ".join(parts)


def unavailable_notes(statuses: list[ResourceStatus]) -> list[str]:
    """Huomautukset vastaamattomista resursseista, isäntä ja syy kerrallaan."""
    groups: dict[tuple[str, str], list[int]] = {}
    for i, s in enumerate(statuses):
        if s.available is False:
            groups.setdefault((s.host, s.reason), []).append(i)
    notes: list[str] = []
    for (host, reason), indices in groups.items():
        which = (
            f"Resurssit {_ranges(indices)} eivät vastanneet"
            if len(indices) > 1
            else f"Resurssi {indices[0]} ei vastannut"
        )
        where = f"{host}: {reason}" if host else reason
        notes.append(
            f"{which} ({where}). Auran palvelin ei saanut niistä vastausta; "
            "vika on todennäköisesti julkaisijan päässä."
        )
    archived = [s.archived for s in statuses if s.archived]
    if archived:
        sources = ", ".join(sorted({a["source"] for a in archived if a.get("source")}))
        notes.append(
            f"Arkistokopio löytyi {len(archived)} resurssille"
            + (f" ({sources})" if sources else "")
            + ": resources[].archived. Kopio on arkistoinnin hetken versio, "
            "ei julkaisijan nykyinen tiedosto."
        )
    return notes
