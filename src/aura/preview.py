"""Data preview -apufunktiot.

Käytetään ``query_data``-työkalusta ja ``aura.probe``:sta. Ei rekisteröi omia
MCP-työkaluja.

Sijaitsee ``aura.tools``-paketin **ulkopuolella** tarkoituksella — ks.
``aura.schema_infer`` samasta syystä kirjoitettuna.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx

from aura.constants import PREVIEWABLE_FORMATS, user_agent
from aura.formats import is_zipped_csv, resource_format
from aura.net import DEFAULT_LIMIT, public_client
from aura.wfs import fetch_features

logger = logging.getLogger(__name__)

_MAX_DOWNLOAD_BYTES = 1_048_576  # 1 MB
_STREAM_CHUNK_LIMIT = 8192  # 8 KB for CSV streaming
_HTTP_TIMEOUT = 15.0


def _pick_resource(
    resources: list[dict[str, Any]],
    resource_index: int | None = None,
    format_hint: str = "",
) -> dict[str, Any] | None:
    """Valitse paras resurssi esikatseluun."""
    if not resources:
        return None
    if resource_index is not None:
        if 0 <= resource_index < len(resources):
            return resources[resource_index]
        return None
    # Formaatiton resurssi arvioidaan URL:sta päätellyllä formaatilla
    # (aura.formats): SYKE:n WFS-palvelut ovat katalogissa ilman formaattia,
    # ja ilman päättelyä valinta osui aineiston ZIP-lataukseen.
    if format_hint:
        hint = format_hint.upper()
        for r in resources:
            if resource_format(r) == hint:
                return r
    # Suosi formaatteja joille kysely osaa tehdä jotain. Koneluettavuus on
    # eri asia: XLSX on koneluettava mutta esikatselu ei osaa avata sitä.
    queryable = [r for r in resources if resource_format(r) in PREVIEWABLE_FORMATS]
    # WFS-resurssi joka nimeää tason on tarkempi kuin palvelun oletustaso:
    # Paavon tilastotaso lisättiin rajatason rinnalle, mutta valinta osui
    # rajatasoon (vain postinumero ja nimi) koska se oli listassa ensin.
    named = [
        r
        for r in queryable
        if resource_format(r) == "WFS" and "typename" in str(r.get("url", "")).lower()
    ]
    if named:
        return named[0]
    if queryable:
        return queryable[0]
    return resources[0]


def _format_md_table(headers: list[str], rows: list[list[str]]) -> str:
    """Muodosta markdown-taulukko."""
    if not headers:
        return ""
    parts = ["| " + " | ".join(headers) + " |"]
    parts.append("| " + " | ".join("---" for _ in headers) + " |")
    for row in rows:
        # Padaa/truncatoi rivit header-pituuteen
        padded = list(row) + [""] * max(0, len(headers) - len(row))
        cells = [str(c).replace("|", "\\|").replace("\n", " ")[:80] for c in padded[:len(headers)]]
        parts.append("| " + " | ".join(cells) + " |")
    return "\n".join(parts)


@asynccontextmanager
async def _asiakas(
    client: httpx.AsyncClient | None,
) -> AsyncIterator[httpx.AsyncClient]:
    """Käytä annettua asiakasta, tai avaa ja sulje oma.

    Annettua asiakasta **ei suljeta**: se kuuluu kutsujalle, joka voi käyttää
    sitä vielä. Tämä on olennaista probe-ajossa, jossa yksi asiakas palvelee
    tuhansia noutoja — ja jossa asiakkaaseen on kiinnitetty tapahtumakoukut,
    jotka poimivat vastauksesta saatavuustiedot. Oma yhteys ohittaisi koukut,
    jolloin ne tiedot jäisivät saamatta juuri niiltä resursseilta joita on
    eniten.
    """
    if client is not None:
        yield client
        return
    # Ei kokorajaa otsakkeen perusteella: CSV luetaan virtana ja vain alku,
    # joten iso tiedosto on sallittu. Rajat ovat lukukohdissa.
    async with public_client(
        timeout=_HTTP_TIMEOUT,
        headers={"User-Agent": user_agent()},
    ) as oma:
        yield oma


async def zipped_csv_md(
    url: str,
    filters: dict[str, list[str]] | None,
    columns: list[str] | None,
    max_rows: int,
    client: httpx.AsyncClient | None = None,
) -> str:
    """Zipattu CSV markdown-taulukkona, oletuksena kaikki sarakkeet."""
    from aura import vaalitulos
    from aura.fetch import fetch_zipped_csv

    layout = vaalitulos.layout_for(url)
    if columns is None and layout:
        columns = [c.name for c in layout.columns]
    table = await fetch_zipped_csv(url, filters, columns, max_rows, client=client)
    if table.error:
        return table.error
    if not table.rows:
        return "Ei suodattimia vastaavia rivejä." if filters else "CSV-tiedosto on tyhjä."
    rows = [["" if v is None else str(v) for v in r.values()] for r in table.rows]
    total = f" (osumia {table.total})" if table.total is not None else ""
    return _format_md_table(table.columns, rows) + f"\n\n*Näytetään {len(rows)} riviä{total}.*"


async def _preview_csv(
    url: str, max_rows: int, client: httpx.AsyncClient | None = None
) -> str:
    """Esikatsele CSV-resurssi."""
    if is_zipped_csv(url):
        return await zipped_csv_md(url, None, None, max_rows, client)
    async with _asiakas(client) as client_:
        async with client_.stream("GET", url, follow_redirects=True) as resp:
            resp.raise_for_status()
            content = b""
            async for chunk in resp.aiter_bytes():
                content += chunk
                if len(content) > _STREAM_CHUNK_LIMIT:
                    break

    text = content.decode("utf-8", errors="replace")

    # Tunnista erotin: puolipiste vai pilkku
    first_line = text.split("\n", 1)[0]
    delimiter = ";" if first_line.count(";") > first_line.count(",") else ","

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows_list: list[list[str]] = []
    for csv_row in reader:
        rows_list.append(csv_row)
        if len(rows_list) > max_rows + 1:
            break

    if not rows_list:
        return "CSV-tiedosto on tyhjä."

    headers = rows_list[0]
    data_rows = rows_list[1 : max_rows + 1]
    total_note = f"\n\n*Näytetään {len(data_rows)} ensimmäistä riviä.*"
    return _format_md_table(headers, data_rows) + total_note


async def _preview_json(
    url: str, max_rows: int, client: httpx.AsyncClient | None = None
) -> str:
    """Esikatsele JSON/GeoJSON-resurssi."""
    async with _asiakas(client) as client_:
        # Luetaan virtana ja katkaistaan rajaan: koko vastausta ei ladata
        # muistiin ennen rajausta, kuten aiemmin ``resp.text[:raja]``.
        async with client_.stream("GET", url, follow_redirects=True) as resp:
            resp.raise_for_status()
            content = b""
            async for chunk in resp.aiter_bytes():
                content += chunk
                if len(content) >= _MAX_DOWNLOAD_BYTES:
                    break
        text = content[:_MAX_DOWNLOAD_BYTES].decode(resp.encoding or "utf-8", "replace")

    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        snippet = text[:2000]
        return f"Vastaus ei ole kelvollista JSON:ia. Alku:\n```\n{snippet}\n```"

    # GeoJSON FeatureCollection
    if isinstance(data, dict) and data.get("type") == "FeatureCollection":
        features = data.get("features", [])
        if not features:
            return "GeoJSON FeatureCollection on tyhjä."
        rows = [f.get("properties", {}) for f in features[:max_rows]]
        headers = list(rows[0].keys()) if rows else []
        table_rows = [[str(r.get(h, "")) for h in headers] for r in rows]
        return (
            f"**GeoJSON** — {len(features)} kohdetta\n\n"
            + _format_md_table(headers, table_rows)
        )

    # Lista objekteja
    if isinstance(data, list) and data and isinstance(data[0], dict):
        headers = list(data[0].keys())
        table_rows = [[str(r.get(h, "")) for h in headers] for r in data[:max_rows]]
        return (
            f"**JSON** — {len(data)} kohdetta\n\n"
            + _format_md_table(headers, table_rows)
        )

    # Muu JSON
    snippet = json.dumps(data, ensure_ascii=False, indent=2)[:3000]
    return f"**JSON:**\n```json\n{snippet}\n```"


async def _preview_pxweb(
    url: str,
    dataset: dict[str, Any],
    enrichments: list[dict[str, Any]],
) -> str:
    """Esikatsele PxWeb-taulu: näytä dimensiot ja esimerkkiarvot."""
    # Tarkista löytyykö data_fields enrichment jo valmiina
    for e in enrichments:
        if e.get("field") == "data_fields":
            try:
                fields = json.loads(e["value"])
                parts = ["**PxWeb-taulun dimensiot** (enrichmentistä):\n"]
                for f in fields:
                    name = f.get("name", f.get("code", "?"))
                    code = f.get("code", "")
                    count = f.get("value_count", 0)
                    examples = f.get("examples", [])
                    ex_str = ", ".join(str(x) for x in examples[:5])
                    parts.append(f"- **{name}** (`{code}`): {count} arvoa")
                    if ex_str:
                        parts.append(f"  Esim: {ex_str}")
                ds_ref = dataset.get("name", dataset.get("id", ""))
                parts.append(
                    f'\nKysele dataa: `query_data(dataset_id="{ds_ref}", '
                    "filters={...})`"
                )
                return "\n".join(parts)
            except (json.JSONDecodeError, KeyError):
                pass

    # Hae metadata API:sta
    try:
        async with public_client(
        max_content_length=DEFAULT_LIMIT,
            timeout=_HTTP_TIMEOUT,
            headers={"User-Agent": user_agent()},
        ) as client:
            resp = await client.get(url, follow_redirects=True)
            resp.raise_for_status()
            meta = resp.json()
    except Exception as e:
        return f"PxWeb-metatietojen haku epäonnistui: {e}"

    title = meta.get("title", "")
    variables = meta.get("variables", [])
    if not variables:
        return "PxWeb-taululla ei ole muuttujia."

    parts = []
    if title:
        parts.append(f"**{title}**\n")
    parts.append("**Dimensiot:**\n")

    for var in variables:
        code = var.get("code", "")
        text = var.get("text", code)
        values = var.get("values", [])
        value_texts = var.get("valueTexts", [])
        examples = value_texts[:5] if value_texts else values[:5]
        ex_str = ", ".join(str(x) for x in examples)
        parts.append(f"- **{text}** (`{code}`): {len(values)} arvoa")
        if ex_str:
            parts.append(f"  Esim: {ex_str}")

    ds_name = dataset.get("name", dataset.get("id", ""))
    parts.append(
        f"\nKysele dataa: `query_pxweb(dataset_id=\"{ds_name}\", "
        "filters={...})`"
    )
    return "\n".join(parts)


async def _preview_wfs(url: str, max_rows: int, bbox: str | None = None) -> str:
    """Esikatsele WFS-palvelu: hae muutama kohde (valinnaisella bbox-rajauksella).

    Protokollan erot hoituvat ``aura.wfs.fetch_features``-funktiossa, joka
    neuvottelee formaatista ja kerroksesta. Täällä vastaus vain muotoillaan.
    """
    try:
        result = await fetch_features(url, max_rows, bbox=bbox, timeout=_HTTP_TIMEOUT)
    except Exception as e:
        return f"WFS-esikatselu epäonnistui: {e}\n\nPalvelun URL: {url}"

    if result.error:
        return f"WFS-palvelu vastasi virheellä: {result.error}\n\nPalvelun URL: {url}"
    if not result.rows:
        return f"WFS-palvelu ei palauttanut kohteita.\n\nURL: {url}"

    muoto = " (GML)" if result.output_format == "gml" else ""
    # Kokonaismäärä vain jos palvelu kertoi sen. Rivimäärällä korvattuna
    # esikatselu väittäisi aineiston olevan sen kokoinen kuin mitä pyydettiin.
    maara = (
        f"{result.total} kohdetta yhteensä"
        if result.total
        else f"{len(result.rows)} kohdetta näytetään (palvelu ei kertonut kokonaismäärää)"
    )
    return (
        f"**WFS**{muoto} — {maara}\n\n"
        + _format_md_table(result.headers, result.rows)
    )


async def _preview_odata(url: str, max_rows: int) -> str:
    """Esikatsele OData-palvelu: hae muutama rivi."""
    sep = "&" if "?" in url else "?"
    query_url = f"{url}{sep}$top={max_rows}"
    try:
        async with public_client(
        max_content_length=DEFAULT_LIMIT,
            timeout=_HTTP_TIMEOUT,
            headers={"User-Agent": user_agent()},
        ) as client:
            resp = await client.get(query_url, follow_redirects=True)
            resp.raise_for_status()
            data = resp.json()
    except Exception as e:
        return f"OData-esikatselu epäonnistui: {e}\n\nURL: {url}"

    rows = data.get("value", [])
    if not rows:
        return f"OData-palvelu ei palauttanut rivejä.\n\nURL: {url}"

    headers = [k for k in rows[0].keys() if not k.startswith("@")]
    table_rows = [[str(r.get(h, "")) for h in headers] for r in rows[:max_rows]]
    return (
        f"**OData** — {len(rows)} riviä\n\n"
        + _format_md_table(headers, table_rows)
    )


async def preview_data(
    dataset_id: str,
    resource_index: int | None = None,
    format_hint: str = "",
    max_rows: int = 10,
    ctx: Any = None,
) -> str:
    """Backward-compat alias: delegoi query_data-työkaluun."""
    from aura.tools.data import query_data

    return await query_data(
        dataset_id=dataset_id,
        resource_index=resource_index,
        format_hint=format_hint,
        max_rows=max_rows,
        ctx=ctx,
    )
