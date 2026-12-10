"""upsert_dataset päivittää perusmuodot (datasets.lemmas) samalla kertaa.

Aiemmin ``ON CONFLICT DO UPDATE`` päivitti otsikot ja kuvaukset mutta ei
perusmuotoja: uudelleen kerätyn aineiston perusmuodot olivat vanhan sisällön
mukaiset, ja uudelta aineistolta ne puuttuivat, kunnes ``index_lemmas``
ajettiin koko korpukselle (yksittäinen harvest ei sitä tee).
"""

from __future__ import annotations

import sqlite3

import pytest

from aura.database import init_db, search_datasets, upsert_dataset
from aura.lemmatize import LEMMATIZER_AVAILABLE, lemma
from aura.models import Dataset

pytestmark = pytest.mark.skipif(not LEMMATIZER_AVAILABLE, reason="simplemma puuttuu")


@pytest.fixture()
def conn() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    init_db(c)
    return c


def _lemmas(conn: sqlite3.Connection, dataset_id: str) -> set[str]:
    row = conn.execute("SELECT lemmas FROM datasets WHERE id = ?", (dataset_id,)).fetchone()
    return set((row["lemmas"] or "").split())


def test_uusi_aineisto_saa_perusmuodot(conn: sqlite3.Connection) -> None:
    upsert_dataset(conn, Dataset(id="d1", name="d1", title_fi="Kuntien tilinpäätökset"))

    assert lemma("kuntien") in _lemmas(conn, "d1")


def test_uudelleenkeruu_paivittaa_perusmuodot(conn: sqlite3.Connection) -> None:
    upsert_dataset(conn, Dataset(id="d1", name="d1", title_fi="Kuntien tilinpäätökset"))
    upsert_dataset(conn, Dataset(id="d1", name="d1", title_fi="Metsien hakkuut"))

    words = _lemmas(conn, "d1")
    assert lemma("metsien") in words
    assert lemma("kuntien") not in words


def test_uusi_aineisto_loytyy_perusmuodon_kautta(conn: sqlite3.Connection) -> None:
    # Otsikko taivutettuna, haku toisessa taivutusmuodossa: pintamuodot eivät
    # osu toisiinsa, vain perusmuoto yhdistää ne.
    upsert_dataset(conn, Dataset(id="d1", name="d1", title_fi="Kuntien tilinpäätökset"))
    conn.commit()

    assert lemma("kunnat") == lemma("kuntien")
    assert [d["id"] for d in search_datasets(conn, "kunnat")] == ["d1"]
