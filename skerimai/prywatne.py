"""Fragmenty prywatne: `<private>…</private>` albo `<prywatne>…</prywatne>` w rozmowie nie trafiają do archiwum.

Aplikacja AI widzi je normalnie, w bieżącej rozmowie, ale archiwizator zastępuje je znacznikiem „[prywatne]”
w wiadomościach, tytule, indeksie i surowej kopii. To ochrona z góry – w odróżnieniu od wymazywania sekretu,
które działa po fakcie.

- Znacznik otwierający bez zamykającego ukrywa resztę tekstu – lepiej za dużo niż sekret w archiwum.
- Znacznik tuż przy odwrotnym apostrofie (`` `<private>` ``) to zwykły tekst, nie znacznik – inaczej rozmowa
  *o* znacznikach traciłaby resztę wiadomości.
- Model może powtórzyć prywatną treść w odpowiedzi albo w myśleniu – tego SkerimAI nie wytnie.
"""

from __future__ import annotations

import json
import re

ZNACZNIK = "[prywatne]"

_PARA = re.compile(r"(?<!`)<(private|prywatne)>.*?</\1>(?!`)", re.DOTALL | re.IGNORECASE)
_OTWARTY = re.compile(r"(?<!`)<(?:private|prywatne)>.*", re.DOTALL | re.IGNORECASE)
# Szybkie sito przed regexem i parsowaniem JSON – w surowej kopii także postać z ucieczką <.
_SLOWO = re.compile(r"private|prywatne", re.IGNORECASE)
_SLOWO_BAJTY = re.compile(rb"(?i)private|prywatne")
_BOM = b"\xef\xbb\xbf"


def tekst(tresc: str | None) -> str | None:
    """Tekst bez fragmentów prywatnych."""
    if not tresc or "<" not in tresc or not _SLOWO.search(tresc):
        return tresc
    return _OTWARTY.sub(ZNACZNIK, _PARA.sub(ZNACZNIK, tresc))


def bajty(dane: bytes) -> bytes:
    """Surowa kopia (JSONL) bez fragmentów prywatnych.

    Wiersz ze znacznikiem jest parsowany i zapisywany od nowa – zamiana na bajtach mogłaby objąć kilka napisów
    JSON (otwarcie w jednym polu, zamknięcie w innym) i zepsuć wiersz. Fragment prywatny jest wycinany z każdego
    napisu osobno, także z wyników narzędzi i z JSON-a zagnieżdżonego w napisie. Wiersz, który nie jest JSON-em
    (np. niedopisany ostatni) – zamiana na tekście."""
    if not _SLOWO_BAJTY.search(dane):
        return dane
    return b"\n".join(_wiersz(w) for w in dane.split(b"\n"))


def _wiersz(wiersz: bytes) -> bytes:
    if not _SLOWO_BAJTY.search(wiersz):
        return wiersz
    poczatek = _BOM if wiersz.startswith(_BOM) else b""
    koniec = b"\r" if wiersz.endswith(b"\r") else b""
    tresc = wiersz[len(poczatek):len(wiersz) - len(koniec)]
    try:
        rekord = json.loads(tresc)
    except ValueError:
        napis = tresc.decode("utf-8", "surrogateescape")
        nowy = tekst(napis)
        return wiersz if nowy == napis else poczatek + nowy.encode("utf-8", "surrogateescape") + koniec
    nowy_rekord = _oczysc(rekord)
    if nowy_rekord == rekord:
        return wiersz
    try:
        zapis = json.dumps(nowy_rekord, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except UnicodeEncodeError:  # samotny surogat z \udXXX w źródle – w UTF-8 tylko jako ucieczka
        zapis = json.dumps(nowy_rekord, separators=(",", ":")).encode("ascii")
    return poczatek + zapis + koniec


def _oczysc(wartosc):
    if isinstance(wartosc, str):
        return tekst(wartosc)
    if isinstance(wartosc, list):
        return [_oczysc(w) for w in wartosc]
    if isinstance(wartosc, dict):
        return {k: _oczysc(w) for k, w in wartosc.items()}
    return wartosc
