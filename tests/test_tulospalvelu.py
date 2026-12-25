"""Testit oikeusministeriön tulospalvelu-harvesterille."""

import sqlite3

from aura.database import init_db
from aura.harvesters.tulospalvelu import TulospalveluHarvester


def _memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    init_db(conn)
    return conn


class TestConfig:
    def test_name(self) -> None:
        assert TulospalveluHarvester.name == "tulospalvelu"

    def test_sixteen_elections(self) -> None:
        """16 vaalia joilla on varmennettu lataus — ei enempää eikä vähempää."""
        assert len(TulospalveluHarvester.datasets_config) == 16

    def test_presidential_elections_by_round(self) -> None:
        """Presidentinvaalien ladattavat kierrokset (HTTP 200, 25.12.2026).

        TPV-2012_1 ja TPV-2018_2 puuttuvat: edellisellä ei ole latauksia, ja
        vuonna 2018 vaali ratkesi ensimmäisellä kierroksella.
        """
        titles = {
            c["id"]: c["title"]
            for c in TulospalveluHarvester.datasets_config
            if "tpv" in c["id"]
        }
        assert set(titles) == {
            "tulospalvelu-tpv-2012_2",
            "tulospalvelu-tpv-2018_1",
            "tulospalvelu-tpv-2024_1",
            "tulospalvelu-tpv-2024_2",
        }
        assert titles["tulospalvelu-tpv-2024_2"] == (
            "Presidentinvaali 2024, 2. kierros — viralliset tulokset"
        )


class TestResources:
    def test_resources_per_election(self) -> None:
        """Presidentinvaalissa ei ole puoluetiedostoa: ``_puo_`` palauttaa 404."""
        for cfg in TulospalveluHarvester.datasets_config:
            urls = " ".join(r["url"] for r in cfg["resources"])
            if "tpv" in cfg["id"]:
                assert len(cfg["resources"]) == 4, cfg["id"]
                assert "_puo_" not in urls
                assert "puolue" not in cfg["notes_fi"]
            else:
                assert len(cfg["resources"]) == 6, cfg["id"]

    def test_format_is_content_not_packaging(self) -> None:
        """Zipattu CSV on kyseltävä, joten formaatti on CSV eikä ZIP."""
        for cfg in TulospalveluHarvester.datasets_config:
            for r in cfg["resources"]:
                expected = "CSV" if r["url"].endswith(".csv.zip") else "XML"
                assert r["format"] == expected

    def test_url_pattern(self) -> None:
        cfg = next(
            c
            for c in TulospalveluHarvester.datasets_config
            if c["id"] == "tulospalvelu-ekv-2023"
        )
        urls = {r["url"] for r in cfg["resources"]}
        assert "https://tulospalvelu.vaalit.fi/EKV-2023/ekv-2023_ehd_maa.csv.zip" in urls
        assert "https://tulospalvelu.vaalit.fi/EKV-2023/ekv-2023_alu_maa.xml.zip" in urls

    def test_files_are_not_under_fi_directory(self) -> None:
        """fi/-polku palauttaa 404 — kaava on juuressa."""
        for cfg in TulospalveluHarvester.datasets_config:
            for r in cfg["resources"]:
                assert "/fi/" not in r["url"], r["url"]

    def test_all_levels_present(self) -> None:
        cfg = TulospalveluHarvester.datasets_config[0]
        urls = " ".join(r["url"] for r in cfg["resources"])
        assert "_ehd_maa." in urls
        assert "_puo_maa." in urls
        assert "_alu_maa." in urls


class TestHarvest:
    async def test_harvest_writes_all_datasets(self) -> None:
        conn = _memory_db()
        h = TulospalveluHarvester(conn=conn)
        count = await h.harvest()
        assert count == 16
        rows = conn.execute(
            "SELECT COUNT(*) c FROM datasets WHERE source = 'tulospalvelu'"
        ).fetchone()
        assert rows["c"] == 16

    async def test_licence_matches_site_terms(self) -> None:
        """Sivusto sanoo 'julkisia ja vapaasti käytettävissä' — ei CC BY 4.0.

        Suunnitelma odotti tässä CC-BY-4.0:aa, mutta se olisi väite jota
        lähde ei tue. Sama periaate kuin POHTIVAn kohdalla (task 4):
        lisenssiä ei keksitä, se kirjataan sellaisena kuin lähde sen
        ilmoittaa.
        """
        conn = _memory_db()
        h = TulospalveluHarvester(conn=conn)
        await h.harvest()
        row = conn.execute(
            "SELECT license_id, license_title FROM datasets "
            "WHERE id = 'tulospalvelu-ekv-2023'"
        ).fetchone()
        assert row["license_id"] == "other-open"
        assert "vapaasti käytettävissä" in row["license_title"]


class TestNotes:
    def test_kuvaus_ei_mainitse_muita_vaaleja(self) -> None:
        """Yhteinen lause "kuntavaaleissa 2025" toi jokaisen vaalin hakuun
        "kuntavaalit 2025"."""
        for cfg in TulospalveluHarvester.datasets_config:
            year = cfg["title"].split(",")[0].split(" ")[1]
            years = {w.strip(".,:()") for w in cfg["notes_fi"].split() if w[:2] == "20"}
            assert years == {year}, cfg["id"]

    def test_kuvaus_kertoo_aluetason(self) -> None:
        notes = {c["id"]: c["notes_fi"] for c in TulospalveluHarvester.datasets_config}
        assert "hyvinvointialueittain" in notes["tulospalvelu-kv-2025"]
        assert "vaalipiireittäin" in notes["tulospalvelu-kv-2021"]
        assert "hyvinvointialueittain" not in notes["tulospalvelu-kv-2021"]
