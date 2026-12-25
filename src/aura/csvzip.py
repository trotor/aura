"""Zipattu CSV virtana: puretaan rivi kerrallaan, lopetetaan kun rivit riittävät.

Oikeusministeriön ehdokastiedosto on 20–40 Mt pakattuna ja yli 400 Mt
purettuna, joten sitä ei voi ladata eikä purkaa muistiin. ZIPin
keskushakemisto on tiedoston lopussa, mutta sitä ei tarvita: yhden CSV:n
paketissa tiedosto alkaa heti ja deflate-virta kertoo itse loppunsa.

Rajat suojaavat palvelinta (purkupommi, aura#174). Purettujen tavujen määrä ja
kokonaisaika katkaisevat luvun: ``Reader.complete`` jää epätodeksi ja kutsuja
kertoo, ettei tiedostoa luettu loppuun. Ylipitkä rivi tai otsake on viallinen
paketti.
"""

from __future__ import annotations

import asyncio
import struct
import time
import zlib
from collections.abc import AsyncIterator

import httpx

#: Suurin purettu koko. Isoin tunnettu tiedosto (aluevaalit 2022, ehdokkaat)
#: on noin 750 Mt.
MAX_UNZIPPED_BYTES = 1_500_000_000
#: Kokonaisaika latauksesta viimeiseen riviin.
MAX_SECONDS = 40.0
#: Pisin rivi. Virheellinen tai vihamielinen tiedosto ilman rivinvaihtoja
#: kertyisi muuten kokonaan muistiin.
MAX_LINE_BYTES = 1 << 18
#: Paikallisen otsakkeen tiedostonimi ja lisäkentät yhteensä.
MAX_HEADER_BYTES = 4096
#: Purku tehdään enintään tämän kokoisissa paloissa.
_CHUNK = 1 << 20

_LOCAL_HEADER = struct.Struct("<IHHHHHIIIHH")
_SIGNATURE = 0x04034B50
_ENCRYPTED = 0x01
_DEFLATED = 8


class BadArchiveError(ValueError):
    """Sisältö ei ole ZIP, jonka ensimmäinen tiedosto on CSV."""


async def _chunks(url: str, client: httpx.AsyncClient | None = None) -> AsyncIterator[bytes]:
    """Vastauksen tavut. Annettua asiakasta ei suljeta (ks. ``preview._asiakas``)."""
    from aura.fetch import _client

    if client is None:
        async with _client() as own:
            async for chunk in _chunks(url, own):
                yield chunk
        return
    async with client.stream("GET", url, follow_redirects=True) as resp:
        resp.raise_for_status()
        async for chunk in resp.aiter_bytes():
            yield chunk


def _data_offset(head: bytes) -> int | None:
    """Pakatun datan alku, tai None jos otsake ei ole vielä kokonaan luettu."""
    if len(head) < _LOCAL_HEADER.size:
        return None
    signature, _, flags, method, _, _, _, _, _, name_len, extra_len = _LOCAL_HEADER.unpack_from(
        head
    )
    if signature != _SIGNATURE:
        raise BadArchiveError("vastaus ei ole ZIP-tiedosto")
    if name_len + extra_len > MAX_HEADER_BYTES:
        raise BadArchiveError("ZIP-otsake on liian pitkä")
    start: int = _LOCAL_HEADER.size + name_len + extra_len
    if len(head) < start:
        return None
    name = head[_LOCAL_HEADER.size : _LOCAL_HEADER.size + name_len].decode("utf-8", "replace")
    if not name.lower().endswith((".csv", ".txt")):
        raise BadArchiveError(f"paketin ensimmäinen tiedosto '{name}' ei ole CSV")
    if flags & _ENCRYPTED or method != _DEFLATED:
        raise BadArchiveError(f"tiedoston '{name}' pakkausta ei tueta")
    return start


async def _until(stream: AsyncIterator[bytes], deadline: float) -> AsyncIterator[bytes]:
    """Virta aikarajaan asti: jumittunut lataus nostaa ``TimeoutError``in.

    Raja koskee vain odotusta, ei kutsujan omaa työtä palojen välissä.
    """
    while True:
        try:
            async with asyncio.timeout(max(0.0, deadline - time.monotonic())):
                data = await anext(stream)
        except StopAsyncIteration:
            return
        yield data


class Reader:
    """Lukee paketin ensimmäisen CSV:n rivit tavuina.

    ``complete`` on tosi vain, kun tiedosto luettiin loppuun asti.
    """

    def __init__(self, url: str, client: httpx.AsyncClient | None = None) -> None:
        self.url = url
        self.client = client
        self.complete = False

    async def batches(self) -> AsyncIterator[list[bytes]]:
        """Kokonaiset rivit paloittain (ilman rivinvaihtoa)."""
        deadline = time.monotonic() + MAX_SECONDS
        decompressor = zlib.decompressobj(-zlib.MAX_WBITS)
        head = b""
        rest = b""
        size = 0
        started = False
        stream = _chunks(self.url, self.client)
        try:
            async for data in _until(stream, deadline):
                if not started:
                    head += data
                    start = _data_offset(head)
                    if start is None:
                        continue
                    data, head, started = head[start:], b"", True
                while data and not decompressor.eof:
                    try:
                        out = decompressor.decompress(data, _CHUNK)
                    except zlib.error as exc:
                        raise BadArchiveError(f"paketti on viallinen: {exc}") from exc
                    data = decompressor.unconsumed_tail
                    size += len(out)
                    lines = (rest + out).split(b"\n")
                    rest = lines.pop()
                    if max(len(rest), *map(len, lines), 0) > MAX_LINE_BYTES:
                        raise BadArchiveError("rivi on liian pitkä CSV:ksi")
                    if lines:
                        yield lines
                    if size > MAX_UNZIPPED_BYTES or time.monotonic() > deadline:
                        return
                    # Purku ja suodatus ovat laskentaa: anna muille pyynnöille
                    # vuoro jokaisen palan jälkeen.
                    await asyncio.sleep(0)
                if decompressor.eof:
                    self.complete = True
                    if rest:
                        yield [rest]
                    return
        except TimeoutError as exc:
            if not started:
                raise httpx.ReadTimeout("ZIP-otsake ei tullut ajoissa") from exc
            return
        finally:
            await stream.aclose()  # type: ignore[attr-defined]
        if not started:
            raise BadArchiveError("vastaus ei ole ZIP-tiedosto")
