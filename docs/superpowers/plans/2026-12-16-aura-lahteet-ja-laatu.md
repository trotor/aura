# Auran lähteet ja vastausten luotettavuus

## Toimeksianto toteuttavalle tekoälylle

Aloita tehtävästä 1 ja tee siitä oma tarkastettava muutos. Jatka tehtäviin 2–4 erillisinä muutoksina. Tehtävä 3 voidaan tehdä riippumatta latausdatasta. Lue ensin CONTRIBUTING.md ja tarkista työpuun tila. Käytä väliaikaista tietokantaa. Älä korvaa käyttäjän data/aura.db:tä. Raportoi kunkin vaiheen jälkeen muutetut tiedostot, ajetut testit, esimerkkikyselyn tulos ja avoimet rajoitteet.

## Lähtötilanne 16.12.2026

Paikallisessa kannassa oli 13 897 aineistoa, 46 eri source-arvoa ja 175 Digitraffic-aineistoa. Luvut kuvaavat paikallista kopiota. Tuotantokantaa ei tarkastettu. src/aura/harvesters/digitraffic.py lukee tie-, rata- ja meriliikenteen OpenAPI-kuvaukset. Finap tuo viisi staattista palvelukategoriaa. Resurssien URL-osoitteista ei löytynyt afir.digitraffic.fi-palvelua. Pelkkä maininta latauspisteestä muun aineiston kuvauksessa ei osoita valtakunnallisen verkon kattavuutta.

## 1. Lisää latausverkko hakuun (P0)

Käyttäjän pitää löytää [Fintrafficin sähköautojen latausverkko](https://catalog.digitraffic.fi/dataset/22e07e7c-f18d-4ffb-a1f9-aa6d7fb718e2) ja erottaa sijainnit, saatavuus ja hinnat.

- [ ] Tarkista kaikki kolme resurssia julkaisijan katalogista ja [rajapintakuvauksesta](https://afir.digitraffic.fi/swagger/). Varmista koneellisesti luettavan kuvauksen osoite, käyttöehdot, lisenssit, vaaditut otsakkeet, kokorajat ja päivitystiheys. Kirjaa tarkistuspäivä. Käytä pieniä testinäytteitä.
- [ ] Laajenna DigitrafficHarvesterin APIS-määritystä avaimella afir, jos nykyinen jäsennin tukee kuvausta. Muussa tapauksessa lisää saman lähteen alle kolme erikseen kuvattua resurssia nykyistä tunnistekäytäntöä noudattaen. Estä päällekkäiset tuonnit. Tarkista erityisesti source_configin tie-palvelimeen viittaava oletus ja todellinen pyyntöosoite fetch.py:ssä.
- [ ] Lisää kuvaavat suomenkieliset nimet ja hakusanat sekä ruotsin- ja englanninkieliset vastineet. Säilytä julkaisija, lisenssi ja suora resurssilinkki. Indeksoi rajapinnat. Yksittäiset asemat kuuluvat kyselytuloksiin.
- [ ] Laajenna tests/test_digitraffic.py:tä. Simuloi onnistuminen, muuttunut skeema ja AFIR-palvelun aikakatkaisu. Aja tuonti kahdesti ja varmista tunnisteiden pysyvyys, vanhojen lähteiden säilyminen ja virheen näkyminen lokissa. Tarkista myös prune.py:n toiminta osittaisessa epäonnistumisessa.

**Valmis kun** jokaisella haulla ”sähköauton latausasemat”, ”laddstationer” ja ”EV charging” löytyy oikea lähde viiden ensimmäisen joukosta edustavassa katalogissa. Saatavuus- ja hintahaun pitää löytää oma resurssinsa. Tallenna tulokset ennen muutosta ja sen jälkeen.

## 2. Vastaa paikalliseen latauskysymykseen (P1)

Tavoitekysymys on ”Missä on lähin vapaa vähintään 150 kW:n CCS-latauspiste?”

- [ ] Seuraa nykyinen kyselypolku src/aura/tools-hakemistosta verkkohakuun ja vastaukseen. Käytä olemassa olevaa työkalua, jos se tukee tarvittavia suodattimia. Pyydä lähtöpiste, jos se puuttuu. Aloita koordinaateista ja säteestä. Kerro, että etäisyys on linnuntietä.
- [ ] Mittaa vastauskoot ennen toteutustavan valintaa. Suosi palvelinpuolen rajausta. Jos saatavilla on vain koko maan aineisto, rakenna rajattu ja jaettu välimuisti nykyisiä verkkorajoja noudattaen. Päivitä sijainnit ja tilat erikseen julkaisijan ohjeiden mukaan.
- [ ] Yhdistä sijainti, latauspiste ja liitin dokumentoiduilla tunnisteilla. Varmista, että teho ja pistoke täsmäävät samalla liittimellä ja saatavuus koskee oikeaa pistettä. Näytä lähde, havaintoaika ja hakuaika erillään. Puuttuva tai vanhentunut tila on tuntematon. Jos tuoreutta ei voi todentaa, älä lupaa vapaata pistettä.
- [ ] Lisää hinnat vasta kun tariffien kohdistus on testattu. Näytä energia-, aika- ja aloitusmaksut ehtoineen. Älä päättele halvinta asemaa keskenään vertailukelvottomista tariffeista.

**Valmis kun** verkkoyhteydetön testi palauttaa lähimmän ehdot täyttävän pisteen, ohittaa lähempänä olevan varatun pisteen eikä yhdistä eri liittimien ominaisuuksia. Testaa myös vanha tila, puuttuva hinta, katkennut tilapalvelu ja aidosti tyhjä tulos. Käyttäjän pitää erottaa virhe tyhjästä tuloksesta.

## 3. Tee lähteiden kattavuus tarkistettavaksi (P1)

docs/SOURCES.md esittää sekä noin 6 500 että 4 421 aineistoa. README.md ilmoittaa yli 13 300. Lukujen perusteella on vaikea päätellä, mitä palvelusta löytyy.

- [ ] Tarkista scripts/generate_catalog.py ja tuota samasta tietokantakopiosta päivätty yhteenveto aineistoista, resursseista ja lähteistä. Erota rekisteröity kerääjä, kantaan tuotu lähde ja onnistuneesti kokeiltu resurssi. Hyödynnä probe-, availability- ja health-moduuleja. Näytä puuttuva mittaus tuntemattomana.
- [ ] Korvaa ristiriitaiset käsin ylläpidetyt summat yhdellä generoidulla osiolla. Säilytä käsin kirjoitetut lähdekuvaukset. Linkitä README-kieliversiot samaan yhteenvetoon. Lisää lähdekohtainen viimeisin onnistuminen, jos historiatieto on saatavilla.
- [ ] Lisää pieni testikanta, jossa yhdellä aineistolla on useita resursseja ja yksi lähde on epäonnistunut. Tarkista laskenta ja saman syötteen toistettavuus CI:ssä ilman verkkoyhteyttä.

**Valmis kun** uusi lähde näkyy seuraavassa raportissa ilman käsin tehtyä lukumuutosta ja epäonnistunut tarkistus erottuu puuttuvasta aineistosta.

## 4. Arvioi seuraavat lähteet (P2)

Tee ensin vertailu. Alla olevat ehdokkaat vaativat rajapinta- ja käyttöehtotarkistuksen.

| Ehdokas | Käyttäjän kysymys | Ensimmäinen kokeilu |
|---|---|---|
| [Fintrafficin liikennedatakatalogi](https://catalog.digitraffic.fi/) | Mitä muuta liikennedataa Aurasta puuttuu? | Vertaa resurssien normalisoituja URL-osoitteita nykyisiin Digitraffic-, Finap-, Digitransit- ja avoindata.fi-tietueisiin. Listaa aidosti uudet aineistot. |
| [Fingridin avoin data](https://data.fingrid.fi/) | Paljonko Suomessa tuotettiin tuulivoimaa viime tunnilla? | Tarkista tunnistautuminen, käyttörajat, yksiköt ja aikavyöhykkeet. Erota ennuste ja toteuma. |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) | Mitä palveluita latausaseman lähellä on? | Vertaa yhden kunnan palvelupisteitä nykyiseen Overture-aineistoon. Selvitä lisenssivelvoitteet ennen yhdistämistä. |

Valitse yksi pilotti uuden kattavuuden, käyttöehtojen, ylläpitokulun ja testattavuuden perusteella. Kirjaa myös hylkäysperusteet. Hyödynnä src/aura/url_normalize.py- ja dedup.py-moduuleja. Säilytä eri julkaisijoiden alkuperätiedot.

## Tarkistus ennen luovutusta

Aja aluksi `.venv/bin/python -m pytest tests/test_digitraffic.py -q` (lähtötilanteessa 5 läpäistyä testiä). Aja muutetut testit, lopuksi koko testisarja sekä projektin lint- ja tyyppitarkistukset. Pidä oikeaan palveluun tehtävä rajattu savutesti erillään CI:stä. Ilmoita erikseen, jos vastaukset on varmennettu vain testiaineistolla.
