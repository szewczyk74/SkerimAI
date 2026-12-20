import time

import pytest

from skerimai import okno_pamieci, okno_szukania
from skerimai.adaptery.claude_code import ClaudeCode
from skerimai.archiwizator import archiwizuj
from skerimai.edycja import ukryj_rozmowy
from skerimai.okno_szukania import OknoSzukania, data_filtra, wzorzec_slowa

tk = pytest.importorskip("tkinter")


@pytest.fixture
def korzen():
    okno_pamieci.wskaz_biblioteki_tcl()
    try:
        korzen = tk.Tk()
    except tk.TclError as blad:
        pytest.skip(f"brak Tcl/Tk: {blad}")
    korzen.withdraw()
    yield korzen
    try:
        korzen.destroy()
    except tk.TclError:  # okno zamknięte w teście
        pass


@pytest.fixture
def okno(projekty, sciezki, polaczenie, korzen):
    archiwizuj(polaczenie, sciezki, [ClaudeCode(projekty)])
    return OknoSzukania(korzen, sciezki)


def szukaj(okno: OknoSzukania, zapytanie: str) -> list[tuple]:
    okno.szukane.set(zapytanie)
    okno.szukaj()
    koniec = time.monotonic() + 30
    while okno.zajete and time.monotonic() < koniec:
        okno.okno.update()
        time.sleep(0.02)
    okno.okno.update()
    assert not okno.zajete
    return [tuple(okno.lista.item(i, "values")) for i in okno.lista.get_children()]


def podswietlone(okno: OknoSzukania) -> list[str]:
    zakresy = okno.tresc.tag_ranges("trafienie")
    return [okno.tresc.get(p, k) for p, k in zip(zakresy[::2], zakresy[1::2])]


def test_wzorzec_odmiana_i_ogonki():
    assert wzorzec_slowa("grzałka") == r"\mgr[zźż][aą][lł]\w*"
    assert wzorzec_slowa("kod") == r"\mk[oó]d\w*"
    assert wzorzec_slowa("2026") == r"\m2026\w*"


def test_data_filtra():
    assert data_filtra("") is None
    assert data_filtra(" 2026-09-20 ") == "2026-09-20"
    assert data_filtra("5.9.2026") == "2026-09-05"
    with pytest.raises(ValueError):
        data_filtra("wczoraj")


def test_trafienia_i_podglad_z_podswietleniem(okno):
    wiersze = szukaj(okno, "grzałka")

    assert [(w[1], w[2], w[3], w[4]) for w in wiersze] == [
        ("Claude Code", "budzik", "Grzałka utrzymuje cache budzika", "Ty"),
        ("Claude Code", "budzik", "Grzałka utrzymuje cache budzika", "AI"),
    ]
    assert "2 trafienia w 1 rozmowie" in okno.stan.get()
    # pierwsze trafienie zaznaczone, podgląd z całą (krótką) rozmową i odmienionymi słowami
    assert okno.naglowek.cget("text") == "Grzałka utrzymuje cache budzika"
    assert "budzik · rozmowa #" in okno.podtytul.cget("text")
    tekst = okno.tresc.get("1.0", "end")
    assert "Grzałka utrzymuje cache budzika" in tekst and "grzałki pingują" in tekst
    assert podswietlone(okno) == ["Grzałka", "grzałki"]
    assert okno.tresc.tag_ranges("biezaca")
    assert str(okno.przycisk_kopiuj.cget("state")) == "normal"


def test_filtry_i_brak_wynikow(okno):
    assert szukaj(okno, "instalacja") != []
    okno.projekt.set("budzik")
    assert szukaj(okno, "instalacja") == []
    assert okno.stan.get().startswith("Nic nie znaleziono")

    okno.projekt.set("wszystkie")
    okno.od.set("28.09.2026")
    assert szukaj(okno, "instalacja") == []
    okno.od.set("2026-09-27")
    assert szukaj(okno, "instalacja") != []

    okno.do.set("jutro")
    liczba = len(okno.lista.get_children())
    okno.szukaj()
    assert okno.stan.get() == "Data „do”: wpisz RRRR-MM-DD albo DD.MM.RRRR."
    assert len(okno.lista.get_children()) == liczba  # bez nowego wyszukiwania


def test_ukryte_rozmowy_pominiete(okno, polaczenie):
    [rozmowa] = [w[0] for w in polaczenie.execute("SELECT id FROM rozmowy WHERE projekt = 'budzik'")]
    ukryj_rozmowy(polaczenie, [rozmowa])
    assert szukaj(okno, "grzałka") == []


def test_wczesniejsze_pozniejsze_i_kopiuj(okno, monkeypatch):
    monkeypatch.setattr(okno_szukania, "KONTEKST_PRZED", 0)
    monkeypatch.setattr(okno_szukania, "KONTEKST_PO", 0)
    wiersze = szukaj(okno, "outlook")
    assert len(wiersze) == 1
    _, od, ile = okno.podglad
    assert ile == 1 and od > 0
    assert "wcześniejsz" in okno.tresc.get("1.0", "end")

    okno.wczesniejsze()
    assert okno.podglad[1] == max(0, od - okno_szukania.WIECEJ)
    okno.cala_rozmowa()
    assert okno.podglad[1] == 0 and okno.podglad[2] == okno.opis.liczba_wiad
    assert str(okno.przyciski_podgladu[2].cget("state")) == "disabled"

    okno.kopiuj()
    schowek = okno.okno.clipboard_get()
    assert schowek.startswith("Problem z NodeJsTools\nClaude Code · sklep.pl")
    assert "Sprawdź moją pocztę w Outlook" in schowek


def test_zapytanie_przy_otwarciu_i_zamkniecie_w_trakcie(projekty, sciezki, polaczenie, korzen):
    archiwizuj(polaczenie, sciezki, [ClaudeCode(projekty)])
    okno = OknoSzukania(korzen, sciezki, "codex")
    assert okno.zajete
    okno.zamknij()  # wynik wyszukiwania w tle nie trafi już do zamkniętego okna
    koniec = time.monotonic() + 2
    while time.monotonic() < koniec:
        try:
            korzen.update()
        except tk.TclError:
            break
        time.sleep(0.02)
