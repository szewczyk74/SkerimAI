"""Surowe kopie sesji: `surowe/<źródło>/<sesja>.jsonl.zst` (do wersji 0.2.8 `.jsonl.gz` – nadal czytane).

W sesjach z obrazami ten sam zrzut (base64) powtarza się co kilka–kilkanaście megabajtów. Okno gzip (32 KB) tego nie
widzi, a zstd z oknem do 128 MB zapisuje go raz – pliki są ~2–4 razy mniejsze, a pakowanie ~10 razy szybsze.
"""

from __future__ import annotations

import gzip
import logging
import os
import time
import zlib
from pathlib import Path

import zstandard

from .blokada import blokada
from .konfiguracja import Sciezki

log = logging.getLogger("skerimai")

ROZSZERZENIE = ".jsonl.zst"
DAWNE_ROZSZERZENIE = ".jsonl.gz"
BLEDY_ODCZYTU = (OSError, EOFError, zlib.error, zstandard.ZstdError)
_POZIOM = 3  # wyższe poziomy: ten sam rozmiar, 2–3 razy wolniej
_MAKS_OKNO = 27  # 128 MB – więcej wymagałoby zmiany limitu przy rozpakowaniu


def sciezka(sciezki: Sciezki, zrodlo: str, sesja: str) -> Path:
    return sciezki.surowe / zrodlo / f"{sesja}{ROZSZERZENIE}"


def dawna(plik: Path) -> Path:
    """Ta sama kopia w formacie sprzed zstd."""
    return plik.with_name(plik.name.removesuffix(ROZSZERZENIE) + DAWNE_ROZSZERZENIE)


def pliki(sciezki: Sciezki) -> list[Path]:
    """Wszystkie kopie, także w dawnym formacie."""
    if not sciezki.surowe.is_dir():
        return []
    return sorted(p for r in (ROZSZERZENIE, DAWNE_ROZSZERZENIE) for p in sciezki.surowe.rglob(f"*{r}"))


def czytaj(plik: Path) -> bytes:
    dane = plik.read_bytes()
    if plik.suffix == ".gz":
        return gzip.decompress(dane)
    # Jednorazowo (rozmiar jest w nagłówku), nie przez decompressobj: ten przy 188 MB liczył ponad 40 s zamiast 0,2 s.
    return zstandard.ZstdDecompressor().decompress(dane)


def _spakuj(dane: bytes) -> bytes:
    okno = min(_MAKS_OKNO, max(10, len(dane).bit_length()))  # małe pliki nie potrzebują bufora 128 MB
    parametry = zstandard.ZstdCompressionParameters.from_level(
        _POZIOM, source_size=len(dane), window_log=okno, enable_ldm=True, write_checksum=True)
    return zstandard.ZstdCompressor(compression_params=parametry).compress(dane)


def _podmien(plik: Path, spakowane: bytes) -> None:
    tymczasowy = plik.with_name(plik.name + ".tmp")
    tymczasowy.write_bytes(spakowane)
    os.replace(tymczasowy, plik)


def zapisz(plik: Path, dane: bytes) -> None:
    """Zapisuje kopię (`plik` z `sciezka`) i usuwa jej dawny odpowiednik."""
    plik.parent.mkdir(parents=True, exist_ok=True)
    _podmien(plik, _spakuj(dane))
    dawna(plik).unlink(missing_ok=True)


def popraw(plik: Path, dane: bytes) -> None:
    """Zmieniona treść istniejącej kopii – w jej formacie i z jej czasem zmiany (po nim `przepakuj` poznaje,
    która z dwóch kopii tej samej sesji jest nowsza)."""
    stan = plik.stat()
    _podmien(plik, gzip.compress(dane) if plik.suffix == ".gz" else _spakuj(dane))
    os.utime(plik, ns=(stan.st_atime_ns, stan.st_mtime_ns))


def przepakuj(sciezki: Sciezki, limit_s: float | None = None) -> tuple[int, bool]:
    """Kopie `.gz` na zstd: (ile przepakowano, czy przejrzano wszystkie). Każdy plik pod osobną, krótką blokadą
    archiwizatora; po `limit_s` albo przy zajętym archiwum reszta zostaje na następny raz."""
    koniec = None if limit_s is None else time.monotonic() + limit_s
    przepakowane = 0
    for stary in [p for p in pliki(sciezki) if p.suffix == ".gz"]:
        if koniec is not None and time.monotonic() >= koniec:
            return przepakowane, False
        with blokada(sciezki.blokada, 0 if limit_s is not None else 30) as uzyskana:
            if not uzyskana:
                return przepakowane, False
            try:
                przepakowane += _przepakuj_plik(stary)
            except BLEDY_ODCZYTU:
                log.warning("Nie udało się przepakować %s – zostaje bez zmian", stary, exc_info=True)
    return przepakowane, True


def _przepakuj_plik(stary: Path) -> bool:
    try:
        stan = stary.stat()
    except FileNotFoundError:  # w międzyczasie zapisana od nowa przez archiwizator albo usunięta
        return False
    nowy = stary.with_name(stary.name.removesuffix(DAWNE_ROZSZERZENIE) + ROZSZERZENIE)
    if nowy.exists() and nowy.stat().st_mtime_ns >= stan.st_mtime_ns:
        czytaj(nowy)  # uszkodzona nowsza kopia: wyjątek, dawna zostaje
        stary.unlink()
        return False
    dane = czytaj(stary)
    tymczasowy = nowy.with_name(nowy.name + ".tmp")
    try:
        tymczasowy.write_bytes(_spakuj(dane))
        rozpakowane = zstandard.ZstdDecompressor().decompress(tymczasowy.read_bytes(), max_output_size=len(dane))
        if rozpakowane != dane:
            raise zstandard.ZstdError(f"{stary.name}: treść po przepakowaniu jest inna")
        os.utime(tymczasowy, ns=(stan.st_atime_ns, stan.st_mtime_ns))
        os.replace(tymczasowy, nowy)
    finally:
        tymczasowy.unlink(missing_ok=True)
    stary.unlink()
    return True
