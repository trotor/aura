"""Fingridin sähköjärjestelmän avoimet aikasarjat."""

from aura.harvesters.static import StaticHarvester

SERIES = {
    181: "Tuulivoimatuotanto Suomessa – reaaliaikatieto",
    192: "Sähköntuotanto Suomessa – reaaliaikatieto",
    193: "Sähkönkulutus Suomessa – reaaliaikatieto",
    245: "Tuulivoiman tuotantoennuste – päivitys 15 minuutin välein",
}


class FingridHarvester(StaticHarvester):
    """Linkitä palveluun ja merkitse API-avaimen tarve näkyvästi."""

    name = "fingrid"
    description = "Fingrid — sähköntuotanto, sähkönkulutus ja tuulivoima"
    url = "https://data.fingrid.fi"
    org_id = org_name = "fingrid"
    org_title = "Fingrid Oyj"
    datasets_config = [
        {
            "id": f"fingrid-{number}",
            "title": title,
            "notes_fi": f"Fingridin aikasarja {number} (MW). REST-rajapinta vaatii API-avaimen.",
            "keywords_fi": ["sähkö", "energia", "Fingrid", *title.split(" – ")[0].split()],
            "access_level": "registration",
            "resources": [
                {"format": "HTML", "url": f"https://data.fingrid.fi/datasets/{number}"},
                {
                    "format": "API",
                    "url": f"https://data.fingrid.fi/api/datasets/{number}/data",
                    "name_fi": "Fingrid REST API (vaatii x-api-key-otsakkeen)",
                },
            ],
        }
        for number, title in SERIES.items()
    ]
