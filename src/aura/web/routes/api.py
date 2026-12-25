"""JSON API -endpointit (kartta, esikatselu)."""

from __future__ import annotations

import json
import logging
import math
import sqlite3
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from aura.fetch import csv_dialect, fetch_zipped_csv, json_records
from aura.formats import is_zipped_csv, resource_format
from aura.net import DEFAULT_LIMIT, public_client, read_capped
from aura.web.app import get_db

logger = logging.getLogger(__name__)

router = APIRouter()

#: Virheviesti joka ei kerro syytä. Tarkka syy (yhteys evätty, nimi ei
#: ratkea) kertoisi kutsujalle mitä palvelimen verkossa on.
FETCH_FAILED = "Palvelua ei voitu hakea"
NOT_IN_CATALOG = "Osoite ei ole katalogin resurssi"


def catalog_endpoint(conn: sqlite3.Connection, url: str) -> str | None:
    """Palauta palvelun perusosoite, jos se on jonkin katalogin resurssin osoite.

    Karttanäkymä kutsuu näitä reittejä vain resurssin omalla osoitteella,
    joten rajaus ei muuta käyttöä. Ilman sitä reitti oli avoin
    välityspalvelin mihin tahansa osoitteeseen (8.10.2026).
    """
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    # Käyttäjätunnus osoitteessa (``https://a@b/``) ja kenoviiva ovat
    # jäsentimien välisten erojen klassisia lähteitä; katalogissa niitä ei ole.
    if "@" in parts.netloc or "\\" in url:
        return None
    base = f"{parts.scheme}://{parts.netloc}{parts.path}"
    # Ehdokkaat haetaan etuliitteellä, mutta hyväksytään vain **täsmälleen**
    # sama skeema, isäntä, portti ja polku. Pelkkä etuliite päästäisi läpi
    # eri isännän: ``https://kartta.hel`` on ``https://kartta.hel.fi/…``:n alku.
    pattern = base.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = conn.execute(
        "SELECT url FROM resources WHERE url LIKE ? ESCAPE '\\' LIMIT 200", (pattern,)
    ).fetchall()
    wanted = base.casefold()
    for (candidate,) in rows:
        c = urlsplit(str(candidate))
        if f"{c.scheme}://{c.netloc}{c.path}".casefold() == wanted:
            return base
    return None


async def _fetch_service(base_url: str, params: dict[str, str], timeout: float) -> tuple[str, str]:
    """Hae palvelusta suojatusti; palauta (content-type, teksti)."""
    async with public_client(timeout=timeout) as client:
        resp, body = await read_capped(client, base_url, params=params, follow_redirects=True)
        resp.raise_for_status()
        text = body.decode(resp.encoding or "utf-8", "replace")
        return resp.headers.get("content-type", ""), text

BOUNDARIES_DIR = Path(__file__).parent.parent.parent.parent.parent / "data" / "boundaries"

# Cache kuntarajoille (muutettu EPSG:4326 GeoJSON)
_municipality_geojson_cache: dict[str, Any] | None = None


def _tm35_to_wgs84(e: float, n: float) -> tuple[float, float]:
    """Likimääräinen EPSG:3067 (TM35FIN) → EPSG:4326 (WGS84) muunnos.

    Käyttää yksinkertaista affiinista approksimaatiota joka riittää
    kuntarajojen visualisointiin karttapohjalla.
    """
    # TM35FIN keskimeridiaani 27°E, scale 0.9996
    # Yksinkertainen approksimaatio Suomen alueelle
    lat = n / 111320.0
    lon = 27.0 + (e - 500000.0) / (111320.0 * math.cos(math.radians(lat)))
    return lat, lon


def _load_municipality_geojson() -> dict[str, Any]:
    """Lataa kuntarajat GeoPackagesta ja muunna GeoJSON-muotoon."""
    global _municipality_geojson_cache
    if _municipality_geojson_cache is not None:
        return _municipality_geojson_cache

    gpkg_path = BOUNDARIES_DIR / "kuntajako_1000k.gpkg"
    if not gpkg_path.exists():
        return {"type": "FeatureCollection", "features": []}

    conn = sqlite3.connect(str(gpkg_path))
    conn.row_factory = sqlite3.Row

    features: list[dict[str, Any]] = []

    # Kokeile eri tapoja lukea kuntarajat (MbrMinX → RTree fallback)
    queries = [
        """
        SELECT natcode, namefin, nameswe,
               MbrMinX(multipolygon) as minx, MbrMinY(multipolygon) as miny,
               MbrMaxX(multipolygon) as maxx, MbrMaxY(multipolygon) as maxy
        FROM Kunta
        """,
        """
        SELECT k.natcode, k.namefin, k.nameswe,
               r.minx, r.miny, r.maxx, r.maxy
        FROM Kunta k
        JOIN rtree_Kunta_multipolygon r ON k.id = r.id
        """,
    ]

    rows = None
    for query in queries:
        try:
            rows = conn.execute(query).fetchall()
            break
        except (sqlite3.OperationalError, sqlite3.DatabaseError):
            continue

    if rows is None:
        logger.warning("Kuntarajoja ei voitu lukea GeoPackagesta")
        conn.close()
        return {"type": "FeatureCollection", "features": []}

    for row in rows:
        # Muunna bbox WGS84:ksi ja luo yksinkertainen rectangle-polygoni
        min_lat, min_lon = _tm35_to_wgs84(row["minx"], row["miny"])
        max_lat, max_lon = _tm35_to_wgs84(row["maxx"], row["maxy"])

        feature: dict[str, Any] = {
            "type": "Feature",
            "properties": {
                "code": row["natcode"],
                "name": row["namefin"],
                "name_sv": row["nameswe"] or "",
            },
            "geometry": {
                "type": "Polygon",
                "coordinates": [[
                    [min_lon, min_lat],
                    [max_lon, min_lat],
                    [max_lon, max_lat],
                    [min_lon, max_lat],
                    [min_lon, min_lat],
                ]],
            },
        }
        features.append(feature)

    conn.close()

    geojson: dict[str, Any] = {
        "type": "FeatureCollection",
        "features": features,
    }
    _municipality_geojson_cache = geojson
    return geojson


@router.get("/geo/municipalities")
async def municipalities_geojson() -> dict[str, Any]:
    """Kuntarajat GeoJSON-muodossa (EPSG:4326)."""
    return _load_municipality_geojson()


@router.get("/geo/dataset-counts")
async def dataset_counts_by_municipality(request: Request) -> dict[str, Any]:
    """Datasettimäärät kunnittain geographical_coverage-kentän perusteella."""
    conn = get_db(request)

    rows = conn.execute(
        """
        SELECT geographical_coverage FROM datasets
        WHERE geographical_coverage != '' AND geographical_coverage != '[]'
        """
    ).fetchall()

    counts: dict[str, int] = {}
    for row in rows:
        try:
            coverage = json.loads(row["geographical_coverage"])
            if isinstance(coverage, list):
                for area in coverage:
                    area = area.strip().title()
                    counts[area] = counts.get(area, 0) + 1
        except (json.JSONDecodeError, TypeError):
            pass

    return {"counts": counts}


@router.get("/wms/capabilities")
async def wms_capabilities(request: Request, url: str = Query(...)) -> dict[str, Any]:
    """Parsii WMS GetCapabilities XML:n ja palauttaa tasot."""
    base_url = catalog_endpoint(get_db(request), url)
    if base_url is None:
        return {"error": NOT_IN_CATALOG, "layers": []}
    try:
        ct, xml_text = await _fetch_service(
            base_url, {"service": "WMS", "request": "GetCapabilities"}, 20.0
        )
    except Exception:
        logger.info("WMS capabilities epäonnistui: %s", base_url, exc_info=True)
        return {"error": FETCH_FAILED, "layers": []}
    if "html" in ct:
        return {"error": "URL palauttaa HTML-sivun eikä WMS-palvelua", "layers": []}
    return _parse_wms_capabilities(xml_text)


def _parse_wms_capabilities(xml_text: str) -> dict[str, Any]:
    """Parsii WMS GetCapabilities XML:stä tasot."""
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        return {"error": f"XML-parsintavirhe: {e}", "layers": []}

    # Etsi namespace
    ns = ""
    if root.tag.startswith("{"):
        ns = root.tag.split("}")[0] + "}"

    layers: list[dict[str, str]] = []
    bbox: list[float] | None = None

    # Etsi kaikki Layer-elementit joilla on Name
    for layer_el in root.iter(f"{ns}Layer"):
        name_el = layer_el.find(f"{ns}Name")
        title_el = layer_el.find(f"{ns}Title")
        if name_el is not None and name_el.text:
            layers.append({
                "name": name_el.text,
                "title": (title_el.text or name_el.text) if title_el is not None else name_el.text,
            })

        # Koeta lukea bbox
        if bbox is None:
            bbox_el = layer_el.find(f"{ns}EX_GeographicBoundingBox")
            if bbox_el is not None:
                try:
                    bbox = [
                        float(bbox_el.findtext(f"{ns}westBoundLongitude", "0")),
                        float(bbox_el.findtext(f"{ns}southBoundLatitude", "0")),
                        float(bbox_el.findtext(f"{ns}eastBoundLongitude", "0")),
                        float(bbox_el.findtext(f"{ns}northBoundLatitude", "0")),
                    ]
                except (ValueError, TypeError):
                    pass

            # Vaihtoehtoinen bbox (WMS 1.1.1)
            if bbox is None:
                latlonbox = layer_el.find(f"{ns}LatLonBoundingBox")
                if latlonbox is not None:
                    try:
                        bbox = [
                            float(latlonbox.get("minx", "0")),
                            float(latlonbox.get("miny", "0")),
                            float(latlonbox.get("maxx", "0")),
                            float(latlonbox.get("maxy", "0")),
                        ]
                    except (ValueError, TypeError):
                        pass

    result: dict[str, Any] = {"layers": layers}
    if bbox:
        result["bbox"] = bbox
    return result


@router.get("/wfs/capabilities")
async def wfs_capabilities(request: Request, url: str = Query(...)) -> dict[str, Any]:
    """Parsii WFS GetCapabilities XML:n ja palauttaa featuretyypit."""
    base_url = catalog_endpoint(get_db(request), url)
    if base_url is None:
        return {"error": NOT_IN_CATALOG, "feature_types": []}
    try:
        ct, xml_text = await _fetch_service(
            base_url, {"service": "WFS", "request": "GetCapabilities"}, 20.0
        )
    except Exception:
        logger.info("WFS capabilities epäonnistui: %s", base_url, exc_info=True)
        return {"error": FETCH_FAILED, "feature_types": []}
    if "html" in ct:
        return {"error": "URL palauttaa HTML-sivun eikä WFS-palvelua", "feature_types": []}
    return _parse_wfs_capabilities(xml_text)


def _parse_wfs_capabilities(xml_text: str) -> dict[str, Any]:
    """Parsii WFS GetCapabilities XML:stä featuretyypit."""
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        return {"error": f"XML-parsintavirhe: {e}", "feature_types": []}

    feature_types: list[dict[str, str]] = []

    # Etsi FeatureType-elementit kaikista namespacesta
    for el in root.iter():
        if el.tag.endswith("FeatureType") or el.tag == "FeatureType":
            name = ""
            title = ""
            for child in el:
                tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
                if tag == "Name" and child.text:
                    name = child.text
                elif tag == "Title" and child.text:
                    title = child.text
            if name:
                feature_types.append({"name": name, "title": title or name})

    return {"feature_types": feature_types}


@router.get("/wfs/features")
async def wfs_features(
    request: Request,
    url: str = Query(...),
    type_name: str = Query(..., alias="typeName"),
    max_features: int = Query(default=500, le=2000, alias="maxFeatures"),
) -> dict[str, Any]:
    """Hakee WFS-featuret GeoJSON-muodossa."""
    base_url = catalog_endpoint(get_db(request), url)
    if base_url is None:
        return {"error": NOT_IN_CATALOG}
    try:
        params = {
            "service": "WFS",
            "request": "GetFeature",
            "typeName": type_name,
            "outputFormat": "application/json",
            "srsName": "EPSG:4326",
            "maxFeatures": str(max_features),
            "count": str(max_features),  # WFS 2.0 käyttää count-parametria
        }
        _, text = await _fetch_service(base_url, params, 30.0)
        geojson = json.loads(text)
    except Exception:
        logger.info("WFS features epäonnistui: %s", base_url, exc_info=True)
        return {"error": FETCH_FAILED}
    return {"geojson": geojson}


def _json_preview(data: Any, max_rows: int) -> dict[str, Any]:
    """JSON-vastaus esikatselutaulukoksi samalla jäsentimellä kuin query_source.

    Erillinen jäsennin näytti eduskunnan ``columnNames``/``rowData``-vastauksen
    raakana JSONina, vaikka query_source osaa sen.
    """
    records, _path = json_records(data)
    if records:
        return {"type": "table", "rows": records[:max_rows], "total": len(records)}
    return {"type": "json", "data": data}


def _csv_preview(text: str, max_rows: int) -> dict[str, Any]:
    """CSV-teksti esikatseluksi samalla erottimen ja lainausmerkin päättelyllä
    kuin query_source. Aiempi ``csv.reader`` oletti pilkun ja lainausmerkin
    ``"``, joten puolipiste-CSV:n otsikkorivi oli yhdessä sarakkeessa."""
    import csv
    import io

    delimiter, quotechar = csv_dialect(text.split("\n", 1)[0])
    reader = csv.reader(io.StringIO(text), delimiter=delimiter, quotechar=quotechar)
    rows_list: list[list[str]] = []
    for csv_row in reader:
        rows_list.append(csv_row)
        if len(rows_list) > max_rows + 1:
            break
    if not rows_list:
        return {"type": "csv", "headers": [], "rows": []}
    header = rows_list[0]
    keep = [i for i, h in enumerate(header) if h]
    return {
        "type": "csv",
        "headers": [header[i] for i in keep],
        "rows": [[r[i] if i < len(r) else "" for i in keep] for r in rows_list[1 : max_rows + 1]],
    }


async def _zipped_csv_preview(url: str, max_rows: int) -> dict[str, Any]:
    """Zipatun CSV:n alku samassa muodossa kuin ``_csv_preview``."""
    table = await fetch_zipped_csv(url, None, None, max_rows)
    if table.error:
        return {"type": "error", "message": table.error, "url": url}
    return {
        "type": "csv",
        "headers": table.columns,
        "rows": [["" if v is None else str(v) for v in r.values()] for r in table.rows],
    }


@router.get("/availability/{dataset_id:path}")
async def dataset_availability(request: Request, dataset_id: str) -> dict[str, Any]:
    """Aineiston resurssien saatavuus juuri nyt (aineistosivun merkinnät).

    Tarkistaa vain katalogin omat osoitteet, ja tulokset ovat välimuistissa
    (``aura.availability``), joten reitti ei toimi välityspalvelimena.
    """
    from aura import availability
    from aura.database import get_dataset

    conn = get_db(request)
    dataset = get_dataset(conn, dataset_id)
    if dataset is None:
        raise HTTPException(status_code=404, detail="Aineistoa ei löytynyt")
    resources = dataset.get("resources", [])
    statuses = await availability.assess_dataset(
        conn, dataset, resources, formats=[resource_format(r) for r in resources]
    )
    if statuses is None:
        return {"resources": []}
    return {
        "resources": [
            {
                "id": r.get("id"),
                **{k: v for k, v in s.as_dict().items() if k != "status_code"},
            } for r, s in zip(resources, statuses, strict=False)
        ]
    }


@router.get("/preview/{resource_id}")
async def preview_resource(
    request: Request,
    resource_id: str,
    max_rows: int = Query(default=10, le=100),
) -> dict[str, Any]:
    """Resurssin esikatselu: hae ensimmäiset rivit ja palauta rakenteisena."""
    import httpx

    conn = get_db(request)
    row = conn.execute(
        "SELECT * FROM resources WHERE id = ?", (resource_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Resurssia ei löytynyt")

    resource = dict(row)
    url = resource.get("url", "")
    fmt = resource_format(resource)

    if not url:
        return {"type": "empty", "message": "Resurssilla ei ole URL:ia"}

    # JSON/API -esikatselu
    if fmt in ("JSON", "API", "GEOJSON"):
        try:
            async with public_client(timeout=15.0, max_content_length=DEFAULT_LIMIT) as client:
                resp = await client.get(url, follow_redirects=True)
                resp.raise_for_status()
                text = resp.text

            try:
                data = json.loads(text)
            except (json.JSONDecodeError, ValueError):
                # Virheellinen JSON — näytä raakadata esikatseluna
                snippet = text[:3000]
                return {"type": "text", "content": snippet, "url": url}

            return _json_preview(data, max_rows)
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            message = f"Palvelin palautti virheen {code}"
            if code in (401, 403):
                # Lähde voi torjua palvelimen osoitteen, vaikka linkki toimii
                # käyttäjän omassa selaimessa (CDN:n palvelinosoite-esto).
                message = (
                    f"Lähde torjui esikatselupalvelimen pyynnön (HTTP {code}). "
                    "Avaa resurssin linkki suoraan selaimessa."
                )
            return {"type": "error", "message": message, "url": url}
        except Exception as e:
            msg = str(e)
            # Tee httpx-virheilmoituksista luettavampia
            if "timed out" in msg.lower() or "timeout" in msg.lower():
                msg = "Aikakatkaisu: palvelin ei vastannut ajoissa"
            elif "connect" in msg.lower():
                msg = "Yhteysvirhe: palvelimeen ei saatu yhteyttä"
            return {"type": "error", "message": msg}

    # CSV-esikatselu
    if fmt == "CSV":
        try:
            if is_zipped_csv(url):
                return await _zipped_csv_preview(url, max_rows)
            async with public_client(timeout=15.0, max_content_length=DEFAULT_LIMIT) as client:
                async with client.stream("GET", url, follow_redirects=True) as resp:
                    resp.raise_for_status()
                    content = b""
                    async for chunk in resp.aiter_bytes():
                        content += chunk
                        if len(content) > 8192:
                            break

            text = content.decode("utf-8-sig", errors="replace")
            preview = _csv_preview(text, max_rows)
            if preview["headers"]:
                return preview
        except Exception as e:
            return {"type": "error", "message": str(e)}

    # WFS/WMS
    if fmt in ("WFS", "WMS", "WCS"):
        return {
            "type": "ogc",
            "service": fmt,
            "url": url,
            "message": f"{fmt}-palvelu: {url}",
        }

    # Muu formaatti
    return {"type": "link", "url": url, "format": fmt}
