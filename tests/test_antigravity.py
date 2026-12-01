import gzip
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from skerimai.adaptery.antigravity import Antigravity, _sciezka_z_uri
from skerimai.archiwizator import archiwizuj
from skerimai.model import ROLA_ASYSTENT, ROLA_UZYTKOWNIK
from skerimai.zapytania import Filtry, lista_rozmow, szukaj

SESJA_GLOWNA = "11111111-1111-1111-1111-111111111111"
SESJA_T3 = "22222222-2222-2222-2222-222222222222"
SESJA_SUBAGENT = "33333333-3333-3333-3333-333333333333"
SESJA_IDE = "44444444-4444-4444-4444-444444444444"


def zapisz_transkrypcje(katalog: Path, sesja: str, rekordy: list[dict], nazwa: str = "transcript.jsonl") -> Path:
    plik = katalog / "brain" / sesja / ".system_generated" / "logs" / nazwa
    plik.parent.mkdir(parents=True, exist_ok=True)
    plik.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rekordy), encoding="utf-8")
    return plik


def utworz_podsumowania(katalog: Path, wiersze: list[tuple[str, str, str, str, str]]) -> None:
    katalog.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(katalog / "conversation_summaries.db")) as baza, baza:
        baza.execute(
            "CREATE TABLE conversation_summaries ("
            "conversation_id TEXT PRIMARY KEY, title TEXT, preview TEXT, workspace_uris TEXT, parent_conversation_id TEXT)"
        )
        baza.executemany(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
            wiersze,
        )


@pytest.fixture
def katalogi_antigravity(tmp_path: Path) -> list[Path]:
    cli = tmp_path / "antigravity-cli"
    ide = tmp_path / "antigravity-ide"
    acp = tmp_path / "antigravity-acp"

    zapisz_transkrypcje(cli, SESJA_GLOWNA, [
        {
            "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
            "created_at": "2026-11-25T10:00:00Z",
            "content": "<USER_REQUEST>\nJak uruchomić testy?\n</USER_REQUEST>\n"
                       "<ADDITIONAL_METADATA>\nThe current local time is: 2026-11-25T11:00:00+01:00.\n</ADDITIONAL_METADATA>\n"
                       "<USER_SETTINGS_CHANGE>\nModel Selection changed\n</USER_SETTINGS_CHANGE>",
        },
        {
            "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
            "created_at": "2026-11-25T10:00:01Z",
            "thinking": "tajne przemyślenia modelu",
            "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest"}}],
        },
        {
            "step_index": 2, "source": "MODEL", "type": "GENERIC",
            "created_at": "2026-11-25T10:00:02Z",
            "content": "wynik narzędzia z sekretem",
        },
        {
            "step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE",
            "created_at": "2026-11-25T10:00:03Z",
            "content": "Sprawdzam konfigurację pytest.",
        },
        {
            "step_index": 4, "source": "MODEL", "type": "PLANNER_RESPONSE",
            "created_at": "2026-11-25T10:00:05Z",
            "content": "Uruchom `.venv\\Scripts\\python -m pytest`.",
        },
        {
            "step_index": 5, "source": "USER_EXPLICIT", "type": "USER_INPUT",
            "created_at": "2026-11-25T10:01:00Z",
            "content": "<USER_REQUEST>\nDzięki!\n</USER_REQUEST>",
        },
    ])
    zapisz_transkrypcje(cli, SESJA_SUBAGENT, [
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-11-25T10:00:00Z",
         "content": "<USER_REQUEST>\nZadanie subagenta\n</USER_REQUEST>"},
        {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-11-25T10:00:01Z",
         "content": "Wynik subagenta"},
    ])
    utworz_podsumowania(cli, [
        (SESJA_GLOWNA, "Uruchamianie testów", "Uruchamianie testów", '["file:///C:/Projekty/SkerimAI"]', ""),
        (SESJA_SUBAGENT, "Subagent", "Subagent", '["file:///C:/Projekty/SkerimAI"]', SESJA_GLOWNA),
        (SESJA_IDE, "", "Skrypt usuwania tła", '["file:///c%3A/Projekty2/png"]', ""),
    ])

    # W IDE nie ma własnego conversation_summaries.db – metadane przychodzą z bazy CLI/ACP.
    zapisz_transkrypcje(ide, SESJA_IDE, [
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-08-27T14:00:00Z",
         "content": "<USER_REQUEST>\nUsuń tło z obrazka\n</USER_REQUEST>"},
        {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-08-27T14:00:05Z",
         "content": "Gotowe, tło usunięte."},
    ])

    # W T3 Code istnieją oba pliki – adapter ma wybrać `transcript_full.jsonl` i zdjąć wstawki T3.
    zapisz_transkrypcje(acp, SESJA_T3, [
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-11-25T20:13:14Z",
         "content": "<USER_REQUEST>\n<t3_code_instructions>ucięte...", "truncated_fields": ["content"]},
    ], nazwa="transcript.jsonl")
    zapisz_transkrypcje(acp, SESJA_T3, [
        {
            "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
            "created_at": "2026-11-25T20:13:14Z",
            "content": "<USER_REQUEST>\n<t3_code_instructions>\n## T3 Code interaction mode: Default\n</t3_code_instructions>\n\n"
                       "<user_request>\nDodaj integrację z Antigravity\n</user_request>"
                       "<runtime_info>running in T3 Code</runtime_info>\n"
                       "<workspace_folders>\n- C:\\Projekty\\SkerimAI\n</workspace_folders>\n</USER_REQUEST>\n"
                       "<ADDITIONAL_METADATA>\ntime\n</ADDITIONAL_METADATA>",
        },
        {
            "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
            "created_at": "2026-11-25T20:13:16Z",
            "content": "Zaczynam integrację.",
        },
    ], nazwa="transcript_full.jsonl")
    utworz_podsumowania(acp, [
        (SESJA_T3, "T3 Code Interaction Mode", "T3 Code Interaction Mode", '["file:///C:/Projekty/SkerimAI"]', ""),
    ])

    return [cli, ide, acp]


def test_znajduje_sesje_bez_subagentow_i_wybiera_pelna_transkrypcje(katalogi_antigravity):
    sesje = Antigravity(katalogi_antigravity).znajdz_sesje()

    assert set(sesje) == {SESJA_GLOWNA, SESJA_IDE, SESJA_T3}
    assert sesje[SESJA_T3][0].name == "transcript_full.jsonl"
    assert sesje[SESJA_GLOWNA][0].name == "transcript.jsonl"


def test_wczytuje_wiadomosci_tury_i_usuwa_wstawki(katalogi_antigravity):
    adapter = Antigravity(katalogi_antigravity)
    sesje = adapter.znajdz_sesje()

    r = adapter.wczytaj(SESJA_GLOWNA, sesje[SESJA_GLOWNA])
    assert r.tytul == "Uruchamianie testów"
    assert (r.projekt, r.cwd) == ("SkerimAI", r"C:\Projekty\SkerimAI")
    assert [w.rola for w in r.wiadomosci] == [ROLA_UZYTKOWNIK, ROLA_ASYSTENT, ROLA_UZYTKOWNIK]
    assert r.wiadomosci[0].tekst == "Jak uruchomić testy?"
    assert r.wiadomosci[1].tekst == "Sprawdzam konfigurację pytest.\n\nUruchom `.venv\\Scripts\\python -m pytest`."
    assert r.wiadomosci[2].tekst == "Dzięki!"
    assert not any("tajne przemyślenia" in w.tekst or "sekretem" in w.tekst or "ADDITIONAL_METADATA" in w.tekst
                   for w in r.wiadomosci)

    t3 = adapter.wczytaj(SESJA_T3, sesje[SESJA_T3])
    assert t3.wiadomosci[0].tekst == "Dodaj integrację z Antigravity"
    assert t3.tytul == "Dodaj integrację z Antigravity"  # pomija sztuczny tytuł „T3 Code Interaction Mode”

    ide = adapter.wczytaj(SESJA_IDE, sesje[SESJA_IDE])
    assert (ide.projekt, ide.cwd, ide.tytul) == ("png", r"C:\Projekty2\png", "Skrypt usuwania tła")


def test_dekoduje_sciezki_z_workspace_uris():
    assert _sciezka_z_uri('["file:///c%3A/Projekty2/Wizualizacja"]') == r"C:\Projekty2\Wizualizacja"
    assert _sciezka_z_uri('["file:///C:/Projekty/SkerimAI"]') == r"C:\Projekty\SkerimAI"
    assert _sciezka_z_uri('["file:///home/jan/projekt"]') == "/home/jan/projekt"
    assert _sciezka_z_uri("") is None
    assert _sciezka_z_uri("nie-json") is None


def test_brak_katalogow_i_uszkodzona_baza_podsumowan(tmp_path: Path):
    assert Antigravity(tmp_path / "nie-ma").znajdz_sesje() == {}

    katalog = tmp_path / "zepsuty"
    zapisz_transkrypcje(katalog, SESJA_GLOWNA, [
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
         "created_at": "2026-11-25T10:00:00Z", "content": "<USER_REQUEST>\nPytanie bez bazy\n</USER_REQUEST>"},
    ])
    (katalog / "conversation_summaries.db").write_text("to nie jest sqlite", encoding="utf-8")

    adapter = Antigravity(katalog)
    sesje = adapter.znajdz_sesje()
    rozmowa = adapter.wczytaj(SESJA_GLOWNA, sesje[SESJA_GLOWNA])
    assert rozmowa.tytul == "Pytanie bez bazy"
    assert rozmowa.projekt is None


def test_archiwizacja_i_wyszukiwanie(katalogi_antigravity, sciezki, polaczenie):
    adapter = Antigravity(katalogi_antigravity)

    raport = archiwizuj(polaczenie, sciezki, [adapter])

    assert raport.zaktualizowane == 3
    assert {r.projekt for r in lista_rozmow(polaczenie)} == {"SkerimAI", "png"}
    trafienia = szukaj(polaczenie, "integrację", Filtry(zrodlo="antigravity"))
    assert trafienia and all(t.tytul == "Dodaj integrację z Antigravity" for t in trafienia)
    surowa = gzip.decompress((sciezki.surowe / "antigravity" / f"{SESJA_GLOWNA}.jsonl.gz").read_bytes()).decode("utf-8")
    assert "tajne przemyślenia modelu" in surowa and "wynik narzędzia z sekretem" in surowa

    assert archiwizuj(polaczenie, sciezki, [adapter]).zaktualizowane == 0
