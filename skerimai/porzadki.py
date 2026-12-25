"""Okresowe porządki w archiwum – raz na tydzień, w procesie w tle zleconym przez ikonę (`hook`)
albo od razu: `skerimai porzadkuj`.

- Scalenie indeksów FTS5. Każda zmiana sesji zapisuje rozmowę od nowa, a FTS5 trzyma skasowane wpisy w starych
  segmentach: po trzech miesiącach indeks miał 81 MB zamiast 20 MB.
- Przepakowanie surowych kopii z gzip na zstd (`surowe.przepakuj`), porcjami, aż przejrzy wszystkie.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone

from . import surowe
from .baza import INDEKSY, polacz
from .blokada import blokada
from .konfiguracja import Sciezki

log = logging.getLogger("skerimai")

CO_ILE = timedelta(days=7)
LIMIT_PRZEPAKOWANIA_S = 15.0
_WOLNE_STRONY = 0.2  # VACUUM przepisuje całą bazę – dopiero gdy tyle pliku to puste miejsce


def porzadkuj(sciezki: Sciezki, od_razu: bool = False) -> list[str]:
    """Zaległe porządki (`od_razu`: wszystkie, bez limitu czasu); opis tego, co zrobiono."""
    if not sciezki.baza.is_file():
        return []
    opisy = []
    polaczenie = polacz(sciezki.baza)
    try:
        if od_razu or _pora(polaczenie, "indeks"):
            opis = scal_indeks(polaczenie, sciezki, 30 if od_razu else 0)
            if opis:
                _zapamietaj(polaczenie, "indeks")
                opisy.append(opis)
        if od_razu or _pora(polaczenie, "surowe"):
            ile, wszystkie = surowe.przepakuj(sciezki, None if od_razu else LIMIT_PRZEPAKOWANIA_S)
            if wszystkie:
                _zapamietaj(polaczenie, "surowe")
            if ile:
                opisy.append(f"surowe kopie przepakowane na zstd: {ile}" + ("" if wszystkie else " (reszta później)"))
    finally:
        polaczenie.close()
    return opisy


def scal_indeks(polaczenie: sqlite3.Connection, sciezki: Sciezki, czekaj_s: float = 0) -> str | None:
    """None, gdy archiwum jest zajęte – wtedy spróbujemy następnym razem."""
    with blokada(sciezki.blokada, czekaj_s) as uzyskana:
        if not uzyskana:
            return None
        przed = _rozmiar(polaczenie)
        try:
            for tabela in INDEKSY:
                polaczenie.execute(f"INSERT INTO {tabela} ({tabela}) VALUES ('optimize')")
                polaczenie.commit()
            wolne = polaczenie.execute("PRAGMA freelist_count").fetchone()[0]
            if wolne > _WOLNE_STRONY * polaczenie.execute("PRAGMA page_count").fetchone()[0]:
                polaczenie.execute("VACUUM")
            polaczenie.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.OperationalError as blad:  # np. właśnie zapisuje okno „pamięć”
            polaczenie.rollback()
            if "locked" not in str(blad):
                raise
            return None
        return f"indeks scalony, baza {przed} → {_rozmiar(polaczenie)} MB"


def _rozmiar(polaczenie: sqlite3.Connection) -> int:
    strony = polaczenie.execute("PRAGMA page_count").fetchone()[0]
    return round(strony * polaczenie.execute("PRAGMA page_size").fetchone()[0] / 1024 / 1024)


def _pora(polaczenie: sqlite3.Connection, nazwa: str) -> bool:
    wiersz = polaczenie.execute("SELECT kiedy FROM porzadki WHERE nazwa = ?", (nazwa,)).fetchone()
    return wiersz is None or datetime.now(timezone.utc) - datetime.fromisoformat(wiersz["kiedy"]) >= CO_ILE


def _zapamietaj(polaczenie: sqlite3.Connection, nazwa: str) -> None:
    with polaczenie:
        polaczenie.execute("INSERT OR REPLACE INTO porzadki (nazwa, kiedy) VALUES (?, ?)",
                           (nazwa, datetime.now(timezone.utc).isoformat()))
