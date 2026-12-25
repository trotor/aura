"""query_source — hae aineiston sisältö strukturoituna.

Korvaa ``query_data``n. Sama reititys protokollan mukaan, mutta vastaus on
rivejä eikä markdownia, ja jokaisella vastauksella on lähdetieto: kyselyn
täsmällinen URL (PxWebissä myös POST-runko), lisenssi ja hakuaika.

Kyselyn logiikka on ``aura.fetch``issä; tämä moduuli valitsee resurssin,
tulkitsee aluerajauksen ja muotoilee vastauksen.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any

import httpx
from fastmcp import Context
from fastmcp.tools import ToolResult
from pydantic import Field

import aura.server as _server
from aura import fetch, kiinteisto, vaalitulos
from aura.areas import resolve_area
from aura.database import get_dataset, get_source
from aura.formats import is_zipped_csv, resource_format
from aura.preview import _pick_resource
from aura.responses import (
    Envelope,
    Model,
    NextAction,
    Provenance,
    fail,
    now_iso,
    respond,
    schema_of,
)
from aura.server import mcp
from aura.tools.query import _find_pxweb_url
from aura.tools.spatial import _resolve_area
from aura.wfs import type_name_from_url

_POSTAL_CODE = re.compile(r"^\d{5}$")


class ResourceRef(Model):
    index: int | None = None
    name: str = ""
    format: str = ""
    url: str = ""
    layer: str | None = Field(default=None, description="WFS: kysytty kerros (typeName)")


class Dimension(Model):
    code: str
    text: str = ""
    values: int = 0
    time: bool = False
    area: bool = False
    optional: bool = False
    span: str | None = Field(default=None, description="Aikadimensio: ensimmäinen–viimeinen arvo")
    examples: list[dict[str, str]] = Field(default_factory=list)


class QuerySourceResult(Envelope):
    dataset_id: str = ""
    protocol: str = ""
    resource: ResourceRef | None = None
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    offset: int = 0
    total: int | None = Field(default=None, description="Osumien kokonaismäärä jos lähde kertoi")
    truncated: bool = False
    dimensions: list[Dimension] | None = Field(
        default=None, description="PxWeb: taulun dimensiot koodeineen (suodattimien rakentamiseen)"
    )
    codes: dict[str, dict[str, str]] | None = Field(
        default=None, description="PxWeb: rivien nimet → koodit dimensioittain"
    )
    layers: list[str] | None = Field(
        default=None, description="WFS: palvelun kerrokset, jos kerrosta ei annettu"
    )
    provenance: Provenance | None = None


def _protocol(fmt: str, url: str, dataset: dict[str, Any], query_protocol: str) -> str:
    if fmt == "PXWEB" or (query_protocol == "pxweb" and _find_pxweb_url(dataset)):
        return "pxweb"
    if fmt == "WFS" and fetch.is_stored_query(url):
        return "fmi_stored_query"
    if fmt == "ODATA" or query_protocol == "odata":
        return "odata"
    if fmt == "WFS":
        return "wfs"
    if fmt == "CSV":
        return "csv"
    if fmt in ("JSON", "GEOJSON", "API"):
        return "json"
    return ""


def _example_call(dataset_id: str, table: fetch.Table) -> NextAction | None:
    if not table.dimensions:
        return None
    filters: dict[str, list[str]] = {}
    for d in table.dimensions:
        if d["time"]:
            filters[d["code"]] = ["uusin"]
        elif d["examples"] and not d["optional"]:
            filters[d["code"]] = [d["examples"][0]["text"]]
    return NextAction(
        tool="query_source",
        args={"dataset_id": dataset_id, "filters": filters},
        why="Esimerkkikysely: vaihda arvot. Aluedimensioon kelpaa kunnan nimi tai koodi.",
    )


#: Protokollat joissa ``offset`` toimii. WFS ja FMI palauttaisivat samat rivit
#: uudelleen, ja agentti jäisi silmukkaan.
_PAGED = frozenset({"pxweb", "odata", "csv", "json"})


def _page(table: fetch.Table, max_rows: int, offset: int) -> fetch.Table:
    """Sivu kokonaan luetuista riveistä. Yksi ylimääräinen rivi kertoo jatkosta."""
    more = len(table.rows) > offset + max_rows
    table.rows = table.rows[offset : offset + max_rows]
    table.truncated = table.truncated or more
    table.more_rows = more
    return table


def _follow_ups(
    call: dict[str, Any], table: fetch.Table, offset: int, elections: bool
) -> list[NextAction]:
    """Mitä onnistuneen kyselyn jälkeen: seuraava sivu, muut vuodet, yksi alue."""
    out: list[NextAction] = []
    end = offset + len(table.rows)
    if table.truncated and table.protocol in _PAGED and table.more_rows is not False:
        of = f"; yhteensä {table.total}" if table.total is not None else ""
        out.append(
            NextAction(
                tool="query_source",
                args={**call, "offset": end},
                why=f"Seuraavat rivit riviltä {end + 1}{of}.",
            )
        )
    filters: dict[str, list[str]] = call.get("filters") or {}
    used = {key.lower() for key in filters}
    for dim in table.dimensions or []:
        if {str(dim["code"]).lower(), str(dim["text"]).lower()} & used:
            continue
        if dim["time"] and _YEARS.match(dim["span"] or ""):
            if dim["values"] > fetch.DEFAULT_TIME_VALUES:
                out.append(
                    NextAction(
                        tool="query_source",
                        args={**call, "filters": {**filters, dim["code"]: [dim["span"]]}},
                        why=f"Kaikki vuodet {dim['span']}; nyt näkyvät uusimmat "
                        f"{fetch.DEFAULT_TIME_VALUES}.",
                    )
                )
        elif dim["area"] and not call.get("area") and len(dim["examples"]) > 1:
            out.append(
                NextAction(
                    tool="query_source",
                    args={**call, "area": dim["examples"][1]["text"]},
                    why="Yksi alue: vaihda tilalle kunnan, maakunnan tai muun alueen nimi.",
                )
            )
    if elections and not call.get("area"):
        out.append(
            NextAction(
                tool="query_source",
                args={**call, "area": "koko maa"},
                why="Yhden alueen tulos: vaihda tilalle kunta tai vaalipiiri.",
            )
        )
    return out


_YEARS = re.compile(r"^\d{4}-\d{4}$")
_LAYER_PARAMS = ("layers", "layer", "typename", "typenames")


def _layer_hints(dataset: dict[str, Any]) -> list[str]:
    """Vihjeet WFS-kerroksen valintaan: otsikko ja muiden resurssien kerrosnimet.

    Esikatselukuvan tai WMS-resurssin ``LAYERS``-parametri kertoo usein
    julkaisijan oman nimen kerrokselle (Helsingin kiinteistöt:
    ``avoindata:Kiinteistot``), vaikka WFS-resurssi on pelkkä
    kyvykkyysosoite.
    """
    hints: list[str] = []
    for title in (dataset.get("title_fi"), dataset.get("title")):
        if title and title not in hints:
            hints.append(str(title))
    for res in dataset.get("resources", []):
        query = urllib.parse.urlsplit(res.get("url") or "").query
        for key, values in urllib.parse.parse_qs(query).items():
            if key.lower() not in _LAYER_PARAMS:
                continue
            for value in values:
                hints.extend(v.strip() for v in value.split(",") if v.strip())
    return hints


async def _wfs_by_parcels(
    url: str,
    filters: dict[str, list[str]] | None,
    max_rows: int,
    parcels: list[kiinteisto.Parcel],
    **kwargs: Any,
) -> fetch.Table:
    """WFS-kysely palsta kerrallaan, rivit yhdistettynä ilman toistoja.

    Kiinteistön palstat voivat olla kilometrien päässä toisistaan, jolloin
    yhteinen suorakaide kattaisi ison alueen ja ``max_rows`` täyttyisi
    naapurien kohteilla.
    """
    merged: fetch.Table | None = None
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    truncated = False
    for parcel in parcels:
        table = await fetch.fetch_wfs(url, filters, max_rows, parcel.bbox, **kwargs)
        if table.error:
            return table
        merged = merged or table
        truncated = truncated or table.truncated
        for row in table.rows:
            key = json.dumps(row, sort_keys=True, default=str)
            if key not in seen:
                seen.add(key)
                rows.append(row)
        if len(rows) >= max_rows:
            truncated = True
            break
    assert merged is not None  # parcels ei ole tyhjä
    merged.rows = rows[:max_rows]
    merged.truncated = truncated or len(rows) > max_rows
    if len(parcels) > 1:
        merged.total = None
    merged.notes.append(
        "Rajaus palstojen suorakaiteilla: mukana voi olla naapurikiinteistöjen kohteita, "
        "jotka osuvat suorakaiteeseen."
    )
    return merged


def _layer_call(
    dataset_id: str, res_ref: ResourceRef, table: fetch.Table, layer: str
) -> NextAction | None:
    """Ehdota kerroksen valintaa, kun palvelu valitsi sen käyttäjän puolesta.

    Ulkoinen arvio 27.9.2026: kerroksettoman WFS-resurssin kysely palautti
    palvelun ensimmäisen kerroksen (Paavossa postinumerorajat, ei
    tunnuslukuja) eikä vastaus kertonut, että muita kerroksia on.
    """
    if layer or not table.layers or len(table.layers) < 2 or not table.layer:
        return None
    if type_name_from_url(res_ref.url):
        return None
    how = "aineiston nimen perusteella" if table.layer_matched else "automaattisesti (ensimmäinen)"
    return NextAction(
        tool="query_source",
        args={"dataset_id": dataset_id, "resource_index": res_ref.index, "layer": table.layer},
        why=f"Kerros valittiin {how}; vaihda layer, vaihtoehdot: layers",
    )


@mcp.tool(tags={"public"}, output_schema=schema_of(QuerySourceResult))
async def query_source(
    dataset_id: str,
    filters: dict[str, list[str]] | None = None,
    area: str = "",
    columns: list[str] | None = None,
    resource_index: int | None = None,
    format_hint: str = "",
    max_rows: int = fetch.DEFAULT_ROWS,
    layer: str = "",
    offset: int = 0,
    ctx: Context | None = None,
) -> ToolResult:
    """Hae aineiston sisältö riveinä: PxWeb, WFS, FMI, OData, CSV, JSON.

    Ilman suodattimia palauttaa esikatselun — PxWeb-taulusta dimensiot ja
    niiden koodit, joista suodattimet rakennetaan. Suodattimien kanssa
    palauttaa rivit, kokonaismäärän ja kyselyn täsmällisen URL:n.

    Args:
        dataset_id: Aineiston tunniste (id tai name).
        filters: ``{"kenttä": ["arvo", ...]}``. PxWebissä avain on dimension
            koodi tai nimi ja arvo koodi tai nimi ("Tampere", "837",
            "KU837"); aikadimensio ymmärtää "uusin" ja "2020-2024". FMI:n
            tallennetuissa kyselyissä avaimet ovat kyselyn parametreja
            (place, fmisid, parameters, starttime).
        area: Aluerajaus. PxWebissä rajaa aluedimension, WFS:ssä bbox:iin
            (kunta, karttalehti tai "minx,miny,maxx,maxy"), postinumeroon
            ("00100"), jos kerroksessa on postinumerokenttä, tai
            kiinteistön palstoihin (kiinteistötunnus, esim. "174-401-3-6").
            Vaalituloksissa valitsee alueen oman tulosrivin.
        columns: Palautettavat sarakkeet (CSV, OData).
        resource_index: Resurssin indeksi; oletus valitaan automaattisesti.
        format_hint: Suosi tätä formaattia, esim. "WFS" tai "CSV".
        max_rows: Rivien enimmäismäärä (oletus 50, katto 500).
        layer: WFS-kerros (typeName), jos palvelussa on useita.
        offset: Ohita ensimmäiset N riviä (PxWeb, CSV, JSON, OData).
    """
    max_rows = max(1, min(max_rows, fetch.MAX_ROWS))
    offset = max(0, offset)
    # Kutsu sellaisena kuin se tuli: jatkokutsut muuttavat siitä yhden asian.
    call: dict[str, Any] = {
        "dataset_id": dataset_id,
        "filters": filters,
        "area": area,
        "columns": columns,
        "resource_index": resource_index,
        "format_hint": format_hint,
        "max_rows": max_rows if max_rows != fetch.DEFAULT_ROWS else None,
        "layer": layer,
    }
    call = {k: v for k, v in call.items() if v not in (None, "", [], {})}
    conn = _server._get_conn(ctx)
    dataset = get_dataset(conn, dataset_id)
    if dataset is None:
        return fail(
            QuerySourceResult,
            "dataset_not_found",
            f"Aineistoa '{dataset_id}' ei löytynyt.",
            hint="Hae tunniste find_data-työkalulla.",
            suggested_call=NextAction(tool="find_data", args={"query": dataset_id}),
            dataset_id=dataset_id,
        )
    ds_id = dataset["id"]
    source_info = get_source(conn, dataset.get("source", "")) or {}
    resource = _pick_resource(dataset.get("resources", []), resource_index, format_hint)
    # Tyhjä formaatti päätellään URL:sta: jo kerätyssä kannassa SYKE:n
    # WFS-resurssit ovat formaatittomia kunnes lähde kerätään uudelleen.
    fmt = resource_format(resource) if resource else ""
    url = (resource or {}).get("url", "") or ""
    protocol = _protocol(fmt, url, dataset, source_info.get("query_protocol", ""))
    res_ref = ResourceRef(
        index=dataset.get("resources", []).index(resource) if resource else None,
        name=(resource or {}).get("name_fi") or (resource or {}).get("name", "") or "",
        format=fmt,
        url=url,
        layer=(layer or type_name_from_url(url)) if protocol == "wfs" else None,
    )
    if protocol == "pxweb":
        url = _find_pxweb_url(dataset) or url
        res_ref.url = url
        res_ref.format = "PXWEB"

    if not protocol:
        formats = sorted({(r.get("format") or "?").upper() for r in dataset.get("resources", [])})
        return fail(
            QuerySourceResult,
            "unsupported_format",
            f"Resurssin formaattia '{fmt or '?'}' ei voi kysellä.",
            hint=f"Aineiston formaatit: {', '.join(formats)}. Lataa URL:sta: {url}"
            if url
            else f"Aineiston formaatit: {', '.join(formats)}.",
            dataset_id=ds_id,
            resource=res_ref,
        )

    if offset and protocol not in _PAGED:
        return fail(
            QuerySourceResult,
            "offset_not_supported",
            f"offset ei toimi {protocol.upper()}-resurssilla.",
            hint="Rajaa area- tai filters-parametrilla tai nosta max_rows (katto 500).",
            dataset_id=ds_id,
            resource=res_ref,
            protocol=protocol,
        )

    bbox = None
    area_note = ""
    postal_code = ""
    notes_pre: list[str] = []
    if layer and protocol != "wfs":
        notes_pre.append(f"layer koskee vain WFS-resursseja; ohitettiin ({protocol}).")
    lookup: kiinteisto.Lookup | None = None
    if area:
        try:
            tunnus = kiinteisto.parse_tunnus(area)
        except ValueError as exc:
            return fail(
                QuerySourceResult, "unknown_area", str(exc), dataset_id=ds_id, resource=res_ref
            )
        if tunnus is not None and protocol != "wfs":
            return fail(
                QuerySourceResult,
                "area_not_supported",
                f"Kiinteistötunnus rajaa vain paikkatietoa (WFS); resurssi on {protocol.upper()}.",
                hint=f"Kunnan tasolla rajaa kuntakoodilla: area='{tunnus[:3]}'.",
                dataset_id=ds_id,
                resource=res_ref,
            )
        if tunnus is not None:
            lookup = await kiinteisto.find_parcels(tunnus, conn=conn)
            short = kiinteisto.format_tunnus(tunnus)
            if lookup.note:
                notes_pre.append(lookup.note)
            if not lookup.parcels:
                if lookup.provider and not lookup.error:
                    return fail(
                        QuerySourceResult,
                        "property_not_found",
                        f"Kiinteistöä {short} ei löytynyt lähteestä {lookup.provider}.",
                        hint="Tarkista tunnus. Kunnan rajapinnassa ovat vain kunnan "
                        "ylläpitämät kiinteistöt (asemakaava-alueet). " + lookup.hint,
                        dataset_id=ds_id,
                        resource=res_ref,
                    )
                return fail(
                    QuerySourceResult,
                    "property_geometry_unavailable",
                    lookup.error or f"Kiinteistön {short} rajoja ei ole saatavilla.",
                    hint=lookup.hint,
                    dataset_id=ds_id,
                    resource=res_ref,
                )
            count = len(lookup.parcels)
            area_note = (
                f"kiinteistö {short}, {count} {'palsta' if count == 1 else 'palstaa'} "
                f"({lookup.provider})"
            )

    if lookup is not None:
        pass
    elif area and protocol == "wfs" and _POSTAL_CODE.match(area.strip()):
        # Postinumero rajataan attribuutilla, ei bbox:lla (ks. fetch_wfs).
        postal_code = area.strip()
        match = resolve_area(conn, postal_code, levels=("postinumero",))
        area_note = (
            f"postinumeroalue {postal_code} {match.area.name_fi}".rstrip()
            if match
            else f"postinumero {postal_code} (ei postinumerotaulussa; suodatettiin silti)"
        )
    elif area and protocol in ("wfs", "fmi_stored_query"):
        bbox, area_note = _resolve_area(conn, area)
        if bbox is None:
            return fail(QuerySourceResult, "unknown_area", area_note, dataset_id=ds_id)
    elif area and protocol == "json" and "sotkanet.fi" in url:
        # Sotkanet palauttaa kaikki alueet; rivit on jo nimetty Tilastokeskuksen
        # tunnuksilla (region_code/region_level, ks. fetch._annotate_sotkanet),
        # joten alue rajataan niillä. Ilman tätä "Oulu" → area_not_supported
        # (telemetria 28.9.2026).
        match = resolve_area(conn, area)
        if match is None:
            return fail(
                QuerySourceResult,
                "unknown_area",
                f"Aluetta '{area}' ei tunnistettu.",
                hint="Anna kunnan, maakunnan tai hyvinvointialueen nimi tai koodi.",
                dataset_id=ds_id,
                resource=res_ref,
            )
        filters = {
            **(filters or {}),
            "region_code": [match.area.code],
            "region_level": [match.area.level],
        }
        area_note = f"{match.area.level} {match.area.name_fi} ({match.area.code})"
        if match.note:
            notes_pre.append(match.note)
    elif area and protocol == "csv" and vaalitulos.layout_for(url):
        found = vaalitulos.area_filters(conn, url, area)
        if found is None:
            return fail(
                QuerySourceResult,
                "unknown_area",
                f"Aluetta '{area}' ei ole vaalitulosten aluetasoissa.",
                hint="Anna kunta, 'koko maa' tai vaalipiiri; alue- ja kuntavaaleissa 2025 "
                "vaalipiirin sijasta hyvinvointialue.",
                dataset_id=ds_id,
                resource=res_ref,
            )
        filters = {**found[0], **(filters or {})}
        area_note = found[1]
    elif area and protocol not in ("pxweb",):
        return fail(
            QuerySourceResult,
            "area_not_supported",
            f"Aluerajaus ei toimi {protocol.upper()}-resurssilla.",
            hint="Suodata filters-parametrilla alueen sarakkeella.",
            dataset_id=ds_id,
            resource=res_ref,
        )

    try:
        if protocol == "pxweb":
            table = await fetch.fetch_pxweb(
                url, filters, max_rows, conn, area=area, offset=offset
            )
        elif protocol == "fmi_stored_query":
            table = await fetch.fetch_fmi(url, filters, max_rows, bbox)
        elif protocol == "wfs" and lookup is not None:
            table = await _wfs_by_parcels(
                url,
                filters,
                max_rows,
                lookup.parcels,
                layer=layer,
                layer_hints=_layer_hints(dataset),
            )
        elif protocol == "wfs":
            table = await fetch.fetch_wfs(
                url,
                filters,
                max_rows,
                bbox,
                layer=layer,
                postal_code=postal_code,
                layer_hints=_layer_hints(dataset),
            )
        elif protocol == "odata":
            table = await fetch.fetch_odata(url, filters, columns, max_rows, offset)
        elif protocol == "csv" and is_zipped_csv(url):
            table = await fetch.fetch_csv(url, filters, columns, max_rows, offset)
        elif protocol == "csv":
            table = _page(
                await fetch.fetch_csv(url, filters, columns, offset + max_rows + 1),
                max_rows,
                offset,
            )
        else:
            table = _page(
                await fetch.fetch_json(url, filters, offset + max_rows + 1, conn), max_rows, offset
            )
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        # 401/403 eivät kerro että aineisto puuttuu: lähde voi torjua juuri
        # tämän palvelimen (CDN:n palvelinosoite-esto antaa 403 kaikkiin
        # polkuihin), vaikka sama osoite toimii käyttäjän omalta koneelta.
        hint = None
        if code == 403:
            error_code = "source_refused"
            hint = (
                "Lähde torjui tämän palvelimen pyynnön. Moni lähde estää "
                f"palvelinosoitteita, vaikka aineisto on julkinen: hae suoraan {url}"
            )
        elif code == 401:
            error_code = "auth_required"
            hint = f"Lähde vaatii tunnistautumisen. Aineiston tiedot: {url}"
        else:
            error_code = "rate_limited" if code == 429 else "http_error"
        return fail(
            QuerySourceResult,
            error_code,
            f"Lähde vastasi HTTP {code}.",
            hint=hint,
            dataset_id=ds_id,
            resource=res_ref,
            protocol=protocol,
        )
    except httpx.TimeoutException:
        return fail(
            QuerySourceResult,
            "timeout",
            "Lähde ei vastannut ajoissa.",
            dataset_id=ds_id,
            resource=res_ref,
            protocol=protocol,
        )
    except httpx.HTTPError as exc:
        return fail(
            QuerySourceResult,
            "connection_error",
            f"Yhteysvirhe: {exc}",
            dataset_id=ds_id,
            resource=res_ref,
            protocol=protocol,
        )

    if table.total is not None:
        table.truncated = table.total > offset + len(table.rows)

    provenance = Provenance(
        source=dataset.get("organization_title", "") or dataset.get("source", ""),
        source_url=table.request_url or url,
        license=dataset.get("license_title") or None,
        retrieved_at=now_iso(),
        dataset_id=ds_id,
        query=table.request_body,
    )
    notes = notes_pre + list(table.notes)
    if area_note:
        notes.insert(0, f"Aluerajaus: {area_note}")
    if protocol == "wfs" and table.layer:
        res_ref.layer = table.layer
    dims = [Dimension(**d) for d in table.dimensions] if table.dimensions is not None else None

    layer_call = _layer_call(ds_id, res_ref, table, layer)
    if table.error:
        example = _example_call(ds_id, table)
        hint = "Korjaa suodattimet dimensions-kentän koodeilla." if dims else None
        if table.layers and table.error_code == "area_not_supported":
            hint = "Kerrokset: " + ", ".join(table.layers[:10])
        return fail(
            QuerySourceResult,
            table.error_code or "query_failed",
            table.error,
            hint=hint,
            suggested_call=example,
            dataset_id=ds_id,
            resource=res_ref,
            protocol=protocol,
            dimensions=dims,
            layers=table.layers,
            notes=notes,
            provenance=provenance,
        )

    next_actions: list[NextAction] = []
    if layer_call:
        next_actions.append(layer_call)
    if dims is not None and not table.rows:
        example = _example_call(ds_id, table)
        if example:
            next_actions.append(example)
    if table.rows:
        next_actions.extend(_follow_ups(call, table, offset, bool(vaalitulos.layout_for(url))))

    payload = QuerySourceResult(
        dataset_id=ds_id,
        protocol=protocol,
        resource=res_ref,
        columns=table.columns,
        rows=table.rows,
        row_count=len(table.rows),
        offset=offset,
        total=table.total,
        truncated=table.truncated,
        dimensions=dims,
        codes=table.codes,
        layers=table.layers if layer_call else None,
        provenance=provenance,
        notes=notes,
        next_actions=next_actions,
    )
    if table.rows:
        summary = [
            f"{len(table.rows)} riviä ({protocol}) aineistosta {ds_id}"
            + (f", yhteensä {table.total}" if table.total is not None else "")
            + "."
        ]
        first = table.rows[0]
        summary.append("Ensimmäinen: " + ", ".join(f"{k}={v}" for k, v in list(first.items())[:6]))
    elif dims is not None:
        summary = [f"{len(dims)} dimensiota: " + ", ".join(f"{d.code} ({d.text})" for d in dims)]
    else:
        summary = ["Kysely ei palauttanut rivejä."]
    summary.append(f"Lähde: {provenance.source} — {provenance.license or 'lisenssi ei tiedossa'}")
    return respond(payload, summary)
