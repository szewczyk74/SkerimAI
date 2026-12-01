import gzip
import json

from skerimai import prywatne
from skerimai.adaptery.claude_code import ClaudeCode
from skerimai.archiwizator import archiwizuj
from skerimai.zapytania import Filtry, szukaj
from tests.conftest import asystent, uzytkownik, zapisz_jsonl


def test_wycina_fragment_w_znacznikach():
    assert prywatne.tekst("hasło do bazy: <private>Tajne123!</private>, użyj go") == "hasło do bazy: [prywatne], użyj go"


def test_polski_znacznik_wielkosc_liter_i_kilka_linii():
    tekst = "a <PRYWATNE>linia 1\nlinia 2</PRYWATNE> b <private>x</private> c"
    assert prywatne.tekst(tekst) == "a [prywatne] b [prywatne] c"


def test_niezamkniety_znacznik_ukrywa_reszte():
    assert prywatne.tekst("login: jan <private>hasło Tajne123! i dalej") == "login: jan [prywatne]"


def test_znacznik_w_odwrotnych_apostrofach_to_zwykly_tekst():
    tekst = "Dodaj obsługę `<private>…</private>` i `<prywatne>` w archiwizatorze, potem testy."
    assert prywatne.tekst(tekst) == tekst


def test_tekst_bez_znacznikow_bez_zmian():
    assert prywatne.tekst("private void foo() {}") == "private void foo() {}"
    assert prywatne.tekst(None) is None


def test_surowa_kopia_wycina_z_kazdego_napisu_i_zostaje_poprawnym_jsonl():
    rekord = {"message": {"content": [{"type": "text", "text": "klucz <private>sk-ABC</private> koniec"}]},
              "wynik": json.dumps({"stdout": "<prywatne>sk-ABC</prywatne>"})}
    # otwarcie w jednym polu, zamknięcie w innym – zamiana na bajtach zjadłaby strukturę JSON
    rozdzielony = {"a": "x <private>sk-ABC", "b": "y</private> z"}
    dane = (json.dumps(rekord, ensure_ascii=False) + "\r\n" + json.dumps(rozdzielony) + "\n"
            + '{"bez":"zmian"}\n').encode("utf-8")

    wynik = prywatne.bajty(dane)

    assert b"sk-ABC" not in wynik
    wiersze = wynik.split(b"\n")
    assert wiersze[0].endswith(b"\r")
    assert [json.loads(w) for w in wiersze if w.strip()][2] == {"bez": "zmian"}
    assert json.loads(wiersze[1]) == {"a": "x [prywatne]", "b": "y</private> z"}
    assert wiersze[2] == b'{"bez":"zmian"}'


def test_surowa_kopia_z_ucieczka_unicode_i_bom():
    dane = b'\xef\xbb\xbf{"t":"\\u003cprivate\\u003esk-ABC\\u003c/private\\u003e"}\n'
    wynik = prywatne.bajty(dane)
    assert wynik.startswith(b"\xef\xbb\xbf")
    assert json.loads(wynik[3:]) == {"t": "[prywatne]"}


def test_surowa_kopia_bez_znacznikow_identyczna():
    dane = b'{"kod":"private int x;"}\n{"a":1}\n'
    assert prywatne.bajty(dane) == dane


def test_archiwum_nie_zawiera_fragmentu_prywatnego(tmp_path, sciezki, polaczenie):
    katalog = tmp_path / "projects"
    zapisz_jsonl(katalog / "C--Projekty-sklep-pl" / "sesja-p.jsonl", [
        uzytkownik("Połącz z bazą, hasło <private>Kurtyna77</private>, i sprawdź tabelę zamówień",
                   "2026-12-01T20:00:00.000Z"),
        asystent([{"type": "text", "text": "Sprawdzam tabelę zamówień."}], "2026-12-01T20:00:05.000Z"),
    ])

    archiwizuj(polaczenie, sciezki, [ClaudeCode(katalog)])

    teksty = [w[0] for w in polaczenie.execute("SELECT tekst FROM wiadomosci ORDER BY lp")]
    assert teksty[0] == "Połącz z bazą, hasło [prywatne], i sprawdź tabelę zamówień"
    tytul = polaczenie.execute("SELECT tytul FROM rozmowy").fetchone()[0]
    assert "Kurtyna77" not in tytul and "[prywatne]" in tytul
    assert szukaj(polaczenie, "Kurtyna77", Filtry()) == []
    assert szukaj(polaczenie, "zamówień", Filtry())
    kopia = gzip.decompress((sciezki.surowe / "claude_code" / "sesja-p.jsonl.gz").read_bytes())
    assert b"Kurtyna77" not in kopia
    for wiersz in kopia.splitlines():
        json.loads(wiersz)


def test_tytul_uciety_w_srodku_fragmentu_prywatnego(tmp_path, sciezki, polaczenie):
    katalog = tmp_path / "projects"
    poczatek = "Zaloguj się do panelu sklepu i zmień ustawienia wysyłki, dane logowania: "
    zapisz_jsonl(katalog / "C--Projekty-sklep-pl" / "sesja-t.jsonl", [
        uzytkownik(poczatek + "<private>admin / BardzoDlugieHaslo2026</private>", "2026-12-01T20:00:00.000Z"),
    ])

    archiwizuj(polaczenie, sciezki, [ClaudeCode(katalog)])

    tytul = polaczenie.execute("SELECT tytul FROM rozmowy").fetchone()[0]
    assert "admin" not in tytul and "Bardzo" not in tytul
    assert "<priva" not in tytul and tytul.startswith(poczatek.strip())
