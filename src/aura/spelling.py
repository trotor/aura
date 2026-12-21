"""Kirjoitusvirheen korjausehdotus nollatulokselle ("tarkoititko").

Sanasto on korpuksen oma (``decompound.load_lexicon``): perusmuodot, jotka
esiintyvät vähintään kahdessa aineistossa. Ehdotus tehdään vain sanoille,
joita sanasto ei tunne sellaisenaan eikä perusmuotona, ja vain kun
lähin sana on enintään kahden muokkauksen päässä (lyhyillä yhden).

Ehdotusta ei koskaan käytetä hiljaa: kutsuja tarjoaa sen käyttäjälle.
"""

from __future__ import annotations

from aura.decompound import MIN_PART_LENGTH, Lexicon
from aura.lemmatize import lemma, tokenize

#: Pidempiä kyselyitä ei korjata: nollatulos johtuu silloin harvoin
#: yksittäisestä kirjoitusvirheestä, ja haku sanastosta maksaa sanaa kohden.
MAX_TOKENS = 5

#: Tätä lyhyemmälle sanalle sallitaan vain yksi muokkaus. ``kunta`` ja
#: ``kanta`` ovat yhden muokkauksen päässä toisistaan, joten kahdella
#: lyhyt sana osuisi melkein mihin tahansa.
SHORT_WORD = 6


def _distance(a: str, b: str, limit: int) -> int:
    """Levenshtein-etäisyys; palauttaa ``limit + 1`` heti kun raja ylittyy."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > limit:
            return limit + 1
        prev = cur
    return prev[-1]


def _closest(word: str, lexicon: Lexicon) -> tuple[int, str] | None:
    """Lähin sanaston sana ja etäisyys; tasatilanteessa yleisin."""
    limit = 1 if len(word) < SHORT_WORD else 2
    best: tuple[int, int, str] | None = None
    for candidate, count in lexicon.counts.items():
        if abs(len(candidate) - len(word)) > limit:
            continue
        d = _distance(word, candidate, limit)
        if d <= limit and (best is None or (d, -count, candidate) < best):
            best = (d, -count, candidate)
    return (best[0], best[2]) if best else None


def suggest_query(query: str, lexicon: Lexicon) -> str | None:
    """Korjattu kysely, tai ``None`` jos korjattavaa ei löydy.

    Tuntematon sana korvataan lähimmällä sanaston sanalla. Vertailu tehdään
    sekä sanalle että sen perusmuodolle: taivutettu ``asumtohinnat`` on
    lähempänä sanaston ``asuntohinta``a perusmuotona.
    """
    tokens = tokenize(query)
    if not tokens or len(tokens) > MAX_TOKENS or not lexicon.counts:
        return None
    out: list[str] = []
    changed = False
    for token in tokens:
        base = lemma(token)
        if (
            len(token) < MIN_PART_LENGTH
            or not token.isalpha()
            or lexicon.knows(token)
            or lexicon.knows(base)
        ):
            out.append(token)
            continue
        found = [c for c in (_closest(token, lexicon), _closest(base, lexicon)) if c]
        if not found:
            out.append(token)
            continue
        out.append(min(found)[1])
        changed = True
    return " ".join(out) if changed else None
