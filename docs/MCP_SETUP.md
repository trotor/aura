[Takaisin etusivulle](./)

# Auran liittäminen tekoälytyökaluihin

Aura on MCP-palvelin (Model Context Protocol), joka antaa tekoälyn hakea, ymmärtää ja rikastaa suomalaisia avoimia datasettejä.

Liittää voi kahdella tavalla:

| | **Julkinen instanssi** | **Oma asennus** |
|---|---|---|
| Vaatii | ei mitään | repon kloonaus + venv |
| Aineisto | ylläpidetty | oma, päivitettävissä `aura harvest` |
| Työkalut | haku ja tutkiminen | kaikki, myös kirjoittavat |
| Rikastukset | eivät tallennu | tallentuvat omaan kantaan |

**Aloita julkisesta instanssista.** Siirry omaan asennukseen jos tarvitset kirjoittavia työkaluja, oman aineistovalikoiman tai haluat kehittää Auraa.

---

# 1. Julkinen instanssi (ei asennusta)

Osoite on `https://aura.futuai.fi/mcp` — streamable HTTP, ei tunnuksia.

## Claude: selain ja sovellukset

**[Lisää Aura Claudeen](https://claude.ai/customize/connectors?modal=add-custom-connector&connectorName=Aura&connectorUrl=https%3A%2F%2Faura.futuai.fi%2Fmcp)**

1. Avaa linkki. Claude avaa lisäysikkunan, jossa nimi ja osoite ovat valmiina. Käsin: [Clauden liittimet](https://claude.ai/customize/connectors) → **Add** → **Add custom connector**, ja osoitteeksi `https://aura.futuai.fi/mcp`.
2. Paina **Continue**, jos se näkyy. Valitse kirjautumistavaksi **No sign-in** ja paina **Add**.
3. Avaa keskustelu, paina **+** ja laita Aura päälle kohdasta **Connectors**.

Ilmaisella tilillä voi olla yksi itse lisätty liitin.

**Team ja Enterprise:** omistaja lisää Auran kohdassa **Organization settings → Connectors** ([valmis linkki](https://claude.ai/admin-settings/connectors?modal=add-custom-connector&connectorName=Aura&connectorUrl=https%3A%2F%2Faura.futuai.fi%2Fmcp), tyypiksi **Web**). Sen jälkeen jäsenet ottavat sen käyttöön [omista liittimistään](https://claude.ai/customize/connectors/yours).

Etäpalvelinta ei lisätä `claude_desktop_config.json`-tiedostoon. Se on omalla koneella ajettavia palvelimia varten.

Ohje on tarkistettu 26.12.2026 [Anthropicin ohjeista](https://claude.com/docs/connectors/custom/add-unlisted).

## Claude Code

```bash
claude mcp add --transport http aura https://aura.futuai.fi/mcp
```

Komento lisää Auran nykyiseen projektiin. Kaikkiin projekteihin sen saa lisäämällä `--scope user`. Maksullisella Claude-tilillä Auran voi lisätä päätteestä myös claude.ai:n liittimeksi:

```bash
claude mcp add --web aura https://aura.futuai.fi/mcp
```

Tai lisää projektin `.mcp.json`-tiedostoon:

```json
{
  "mcpServers": {
    "aura": {
      "type": "http",
      "url": "https://aura.futuai.fi/mcp"
    }
  }
}
```

Tarkista `/mcp`-komennolla että palvelin näkyy yhdistettynä.

## Cursor

Lisää `.cursor/mcp.json` projektin juureen tai globaalisti `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "aura": {
      "url": "https://aura.futuai.fi/mcp"
    }
  }
}
```

## Windsurf

Lisää `~/.codeium/windsurf/mcp_config.json`:

```json
{
  "mcpServers": {
    "aura": {
      "serverUrl": "https://aura.futuai.fi/mcp"
    }
  }
}
```

## Muu MCP-yhteensopiva työkalu

Aura on standardi MCP-palvelin streamable HTTP -transportilla. Anna asiakkaalle osoite ilman loppukauttaviivaa:

```
https://aura.futuai.fi/mcp
```

Yhteyden voi todentaa ilman asiakasta:

```bash
curl https://aura.futuai.fi/health
# {"status":"ok","datasets":…}
```

## Mitä julkisesta instanssista puuttuu

Instanssi ajetaan **vain luku -tilassa** ja julkisella työkaluprofiililla: mukana ovat haku, aineiston tutkiminen, rivien kysely ja aluetiedot. Kantaa muokkaavat työkalut (esimerkiksi `enrich`, `harvest` ja `populate_reference`) ovat vain omassa asennuksessa.

Instanssia ylläpidetään erikseen eikä se seuraa tämän repon `main`-haaraa automaattisesti, joten sen aineistomäärä voi poiketa siitä mitä saat ajamalla itse.

---

# 2. Oma asennus

Vaatii repon ja virtuaaliympäristön:

```bash
git clone https://github.com/trotor/aura.git
cd aura
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

Tietokanta tulee repon mukana valmiina — harvestointia ei tarvitse ajaa käyttöä varten.

## Claude Code (toimii sellaisenaan)

Repo sisältää `.mcp.json`-tiedoston, joka konfiguroi kaiken automaattisesti:

```bash
cd /polku/aura
claude   # MCP-palvelin käynnistyy automaattisesti
```

Ei tarvitse muokata asetustiedostoja.

## Claude Desktop

```json
{
  "mcpServers": {
    "aura": {
      "command": "/polku/aura/.venv/bin/python",
      "args": ["-m", "aura.cli", "serve"]
    }
  }
}
```

> Käytä virtuaaliympäristön absoluuttista Python-polkua (`.venv/bin/python`).

## Cursor

`.cursor/mcp.json` projektin juureen tai `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "aura": {
      "command": "/polku/aura/.venv/bin/python",
      "args": ["-m", "aura.cli", "serve"]
    }
  }
}
```

## Windsurf

`~/.codeium/windsurf/mcp_config.json`:

```json
{
  "mcpServers": {
    "aura": {
      "command": "/polku/aura/.venv/bin/python",
      "args": ["-m", "aura.cli", "serve"]
    }
  }
}
```

## Muu MCP-yhteensopiva työkalu

Käynnistyskomento mille tahansa MCP-clientille:

```bash
/polku/aura/.venv/bin/python -m aura.cli serve
```

Tai `uv`:llä:

```bash
uv --directory /polku/aura run aura serve
```

---

# Työkalut

Julkisen profiilin työkalut, samat julkisessa instanssissa ja omassa asennuksessa:

| Työkalu | Kuvaus | Esimerkki |
|---------|--------|-----------|
| `find_data` | Hae aineistoja, myös alueella | `find_data("väestö", region="Tampere")` |
| `inspect_dataset` | Kuvaus, kentät, lisenssi, laatu ja saatavuus | `inspect_dataset("<dataset_id>")` |
| `query_source` | Rivit suoraan lähteestä | `query_source("<dataset_id>", area="Tampere")` |
| `area_snapshot` | Alueen hierarkia, tunnukset ja tarjolla oleva data | `area_snapshot("Tampere")` |
| `find_related` | Samankaltaiset aineistot | `find_related("<dataset_id>")` |

aura.futuai.fi:ssä on lisäksi valmiit tunnusluvut: `get_facts`, `time_series` ja `compare_areas`.

Ylläpidon ja rikastamisen työkalut (`AURA_TOOL_PROFILE=admin`) on kuvattu [viitteessä](REFERENCE.md).

## Esimerkkipromptit

### Suomeksi
- "Mitä avoimia datasettejä Helsingin kaupunki tarjoaa?"
- "Etsi ilmanlaatudataa ja kerro mitä formaatteja on saatavilla"
- "Vertaile joukkoliikenteen datasettejä eri lähteistä"
- "Mikä on Kuopion työttömyysaste?"

### In English
- "What open datasets are available about Finnish weather?"
- "Find traffic data APIs and describe their endpoints"
- "Show statistics about the open data catalog"

## Vianmääritys

### Julkinen instanssi

**"Palvelin ei vastaa"** — tarkista ensin että endpoint on pystyssä:

```bash
curl https://aura.futuai.fi/health
```

Jos tämä vastaa mutta asiakas ei yhdistä, kyse on lähes aina konfiguraation muodosta: asiakkaat eroavat siinä käyttävätkö ne avainta `url` (Cursor), `serverUrl` (Windsurf) vai erillistä `type: "http"` -kenttää (Claude Code). Tarkista asiakkaan oma dokumentaatio.

**"Työkalua ei löydy"** — kirjoittavat työkalut on poistettu julkisesta instanssista, ks. *Mitä julkisesta instanssista puuttuu*.

### Oma asennus

**"Palvelin ei käynnisty"**

1. Tarkista venv: `ls .venv/bin/python`
2. Asenna riippuvuudet: `source .venv/bin/activate && pip install -e .`
3. Testaa: `source .venv/bin/activate && aura serve`

**"Ei hakutuloksia"** — tietokanta tulee repon mukana valmiina. Jos se on tyhjä, aja harvestointi:

```bash
source .venv/bin/activate
aura harvest
```

**"Polku ei toimi"** — käytä absoluuttista polkua `.venv/bin/python`-tiedostoon asetustiedostoissa.
