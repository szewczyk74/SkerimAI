"""Adapter rozmów Antigravity: aplikacja, CLI (`agy`), IDE oraz silnik Antigravity w T3 Code.

Transkrypcje leżą w `<katalog>/brain/<id>/.system_generated/logs/`:
- `transcript_full.jsonl` – pełne rekordy bez przycinania (nowsze sesje, także T3 Code),
- `transcript.jsonl` – wariant skrócony (starsze sesje bez `_full`).

Wiadomości użytkownika to rekordy `USER_INPUT` (`source: USER_EXPLICIT`), z których zdejmujemy wstawki
harnessa (`<USER_REQUEST>`, `<ADDITIONAL_METADATA>`, `<USER_SETTINGS_CHANGE>`, a z T3 Code także
`<t3_code_instructions>`, `<user_request>`, `<runtime_info>`, `<workspace_folders>`). Odpowiedzi modelu to
`PLANNER_RESPONSE` – do archiwum trafia sam `content`, a `thinking`, wywołania i wyniki narzędzi zostają w
surowej kopii.

Metadane (tytuł, katalog roboczy `workspace_uris` i `parent_conversation_id` do pomijania subagentów) pochodzą
z `conversation_summaries.db` w katalogach Antigravity.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote, urlsplit

from ..model import ROLA_ASYSTENT, ROLA_UZYTKOWNIK, Rozmowa, Wiadomosc
from .wspolne import czytaj_jsonl, nazwa_katalogu, tytul_z_pierwszej

log = logging.getLogger("skerimai")

_ZEWNETRZNY_WNIOSEK = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_WNIOSEK_T3 = re.compile(r"<user_request>\s*(.*?)\s*</user_request>", re.DOTALL)
_WSTAWKI = re.compile(
    r"<(?P<tag>t3_code_instructions|runtime_info|workspace_folders|ADDITIONAL_METADATA|"
    r"USER_SETTINGS_CHANGE|SYSTEM_MESSAGE)\b[^>]*>.*?</(?P=tag)>",
    re.DOTALL,
)
# T3 dokleja na początku pierwszej wiadomości instrukcję „## T3 Code interaction mode: Default” –
# gdy pierwsza wiadomość jest krótka, Antigravity potrafi wziąć ten nagłówek za tytuł rozmowy.
_POMIJANE_TYTULY = frozenset({"T3 Code Interaction Mode"})


@dataclass(frozen=True)
class _Podsumowanie:
    tytul: str = ""
    podglad: str = ""
    cwd: str | None = None
    rodzic: str = ""


def domyslne_katalogi(dom: Path | None = None) -> list[Path]:
    """Katalogi danych Antigravity: App, CLI, IDE oraz profile Antigravity w T3 Code."""
    dom = dom or Path.home()
    katalogi = [
        dom / ".gemini" / "antigravity",
        dom / ".gemini" / "antigravity-cli",
        dom / ".gemini" / "antigravity-ide",
    ]
    t3 = dom / ".t3" / "userdata" / "providers" / "antigravity"
    if t3.is_dir():
        katalogi.extend(sorted(p for p in t3.glob("*/antigravity-acp") if p.is_dir()))
    return katalogi


class Antigravity:
    nazwa = "antigravity"

    def __init__(self, katalogi: Path | Iterable[Path] | None = None):
        if katalogi is None:
            self._katalogi: list[Path] | None = None
        elif isinstance(katalogi, Path):
            self._katalogi = [katalogi]
        else:
            self._katalogi = list(katalogi)
        self._podsumowania: dict[str, _Podsumowanie] = {}

    def _zrodla(self) -> list[Path]:
        return domyslne_katalogi() if self._katalogi is None else self._katalogi

    def znajdz_sesje(self) -> dict[str, list[Path]]:
        katalogi = [k for k in self._zrodla() if k.is_dir()]
        self._podsumowania = _wczytaj_podsumowania(katalogi)

        sesje: dict[str, Path] = {}
        for katalog in katalogi:
            brain = katalog / "brain"
            if not brain.is_dir():
                continue
            for katalog_sesji in sorted(brain.iterdir()):
                if not katalog_sesji.is_dir():
                    continue
                sesja = katalog_sesji.name
                podsumowanie = self._podsumowania.get(sesja)
                if podsumowanie and podsumowanie.rodzic:
                    continue  # rozmowa subagenta
                logi = katalog_sesji / ".system_generated" / "logs"
                pelny = logi / "transcript_full.jsonl"
                skrocony = logi / "transcript.jsonl"
                plik = pelny if pelny.is_file() else (skrocony if skrocony.is_file() else None)
                if plik is None:
                    continue
                poprzedni = sesje.get(sesja)
                if poprzedni is None or _lepszy_plik(plik, poprzedni):
                    sesje[sesja] = plik
        return {sesja: [plik] for sesja, plik in sesje.items()}

    def wczytaj(self, sesja: str, pliki: list[Path]) -> Rozmowa:
        rekordy = [r for plik in pliki for r in czytaj_jsonl(plik)]
        rekordy.sort(key=lambda r: (r.get("step_index") if isinstance(r.get("step_index"), int) else 0))

        rozmowa = Rozmowa(zrodlo=self.nazwa, sesja=sesja, pliki=list(pliki))
        biezacy_asystent: Wiadomosc | None = None

        for rekord in rekordy:
            typ = rekord.get("type")
            czas = rekord.get("created_at") if isinstance(rekord.get("created_at"), str) else None
            if typ == "USER_INPUT":
                zrodlo = rekord.get("source")
                if zrodlo not in (None, "USER_EXPLICIT"):
                    continue
                tekst = _tekst_uzytkownika(rekord.get("content"))
                if tekst:
                    rozmowa.wiadomosci.append(Wiadomosc(ROLA_UZYTKOWNIK, czas, tekst))
                    biezacy_asystent = None
            elif typ == "PLANNER_RESPONSE":
                tresc = rekord.get("content")
                tekst = tresc.strip() if isinstance(tresc, str) else ""
                if not tekst:
                    continue
                if biezacy_asystent is None:
                    biezacy_asystent = Wiadomosc(ROLA_ASYSTENT, czas, tekst)
                    rozmowa.wiadomosci.append(biezacy_asystent)
                else:
                    biezacy_asystent.tekst += "\n\n" + tekst

        podsumowanie = self._podsumowania.get(sesja)
        if podsumowanie:
            rozmowa.cwd = podsumowanie.cwd
            rozmowa.projekt = nazwa_katalogu(rozmowa.cwd)
            tytul = podsumowanie.tytul.strip()
            if tytul in _POMIJANE_TYTULY:
                tytul = ""
            if not tytul:
                tytul = podsumowanie.podglad.strip()
            if tytul in _POMIJANE_TYTULY:
                tytul = ""
            rozmowa.tytul = tytul or tytul_z_pierwszej(rozmowa)
        else:
            rozmowa.tytul = tytul_z_pierwszej(rozmowa)
        return rozmowa


def _lepszy_plik(nowy: Path, obecny: Path) -> bool:
    """Gdy ta sama sesja leży w dwóch miejscach: `transcript_full.jsonl` wygrywa ze skróconym, potem nowszy."""
    nowy_pelny = nowy.name == "transcript_full.jsonl"
    obecny_pelny = obecny.name == "transcript_full.jsonl"
    if nowy_pelny != obecny_pelny:
        return nowy_pelny
    try:
        return nowy.stat().st_mtime_ns > obecny.stat().st_mtime_ns
    except OSError:
        return False


def _tekst_uzytkownika(tresc: object) -> str:
    if not isinstance(tresc, str):
        return ""
    tekst = tresc
    if dopasowanie := _ZEWNETRZNY_WNIOSEK.search(tekst):
        tekst = dopasowanie.group(1)
    if dopasowanie := _WNIOSEK_T3.search(tekst):
        tekst = dopasowanie.group(1)
    return _WSTAWKI.sub("", tekst).strip()


def _wczytaj_podsumowania(katalogi: list[Path]) -> dict[str, _Podsumowanie]:
    """Tytuły, katalogi robocze i rodzice subagentów z `conversation_summaries.db` (zbiorczo ze wszystkich kopii)."""
    wynik: dict[str, _Podsumowanie] = {}
    for katalog in katalogi:
        baza_plik = katalog / "conversation_summaries.db"
        if not baza_plik.is_file():
            continue
        try:
            with closing(sqlite3.connect(f"{baza_plik.as_uri()}?mode=ro", uri=True)) as baza:
                wiersze = baza.execute(
                    "SELECT conversation_id, title, preview, workspace_uris, parent_conversation_id "
                    "FROM conversation_summaries"
                ).fetchall()
        except sqlite3.Error as blad:
            log.warning("Antigravity: nie udało się odczytać %s: %s", baza_plik, blad)
            continue
        for sesja, tytul, podglad, uri_json, rodzic in wiersze:
            if not isinstance(sesja, str) or not sesja:
                continue
            nowe = _Podsumowanie(
                tytul=str(tytul or ""),
                podglad=str(podglad or ""),
                cwd=_sciezka_z_uri(uri_json),
                rodzic=str(rodzic or ""),
            )
            stare = wynik.get(sesja)
            if stare is None:
                wynik[sesja] = nowe
            else:
                wynik[sesja] = _Podsumowanie(
                    tytul=stare.tytul or nowe.tytul,
                    podglad=stare.podglad or nowe.podglad,
                    cwd=stare.cwd or nowe.cwd,
                    rodzic=stare.rodzic or nowe.rodzic,
                )
    return wynik


def _sciezka_z_uri(uri_json: object) -> str | None:
    """Pierwsza ścieżka `file://` z JSON-owej listy `workspace_uris` (np. `file:///c%3A/Projekty/app`)."""
    if not isinstance(uri_json, str) or not uri_json.strip():
        return None
    try:
        lista = json.loads(uri_json)
    except ValueError:
        return None
    if not isinstance(lista, list):
        return None
    for element in lista:
        if not isinstance(element, str) or not element.startswith("file:"):
            continue
        sciezka = unquote(urlsplit(element).path)
        if not sciezka:
            continue
        if len(sciezka) >= 3 and sciezka[0] == "/" and sciezka[2] == ":":
            sciezka = sciezka[1].upper() + sciezka[2:]
            return str(PureWindowsPath(sciezka))
        return sciezka
    return None
