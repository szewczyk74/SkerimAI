"""Okno „SkerimAI – szukaj” (menu ikony „Szukaj w historii…”): wyszukiwanie w archiwum bez modelu AI, czyli bez
tokenów – to samo wyszukiwanie co `skerimai szukaj` i `szukaj_w_historii` (odmiana, literówki, tekst dokumentów),
z listą trafień i podglądem wiadomości wokół trafienia. Uruchamiane jak okno stanu: `skerimai-pamiec --szukaj`.

Ukryte rozmowy i wiadomości są pomijane, jak u agenta. Wyszukiwanie działa w wątku z własnym połączeniem do bazy –
pierwsze nowe słowo wczytuje stemmer (kilka sekund), a okno w tym czasie nie zamarza.
"""

from __future__ import annotations

import os
import re
import sqlite3
import time
import tkinter as tk
from datetime import date
from pathlib import Path
from tkinter import ttk

from . import dialogi, edycja, wyglad
from .adaptery import ADAPTERY
from .baza import polacz
from .edycja import WSZYSTKIE
from .konfiguracja import Sciezki
from .model import ROLA_UZYTKOWNIK
from .okno_stanu import _Praca
from .tekst import liczba, tokenizuj
from .zapytania import (
    Filtry,
    OpisRozmowy,
    Trafienie,
    WiadomoscArchiwum,
    czas_lokalny,
    czytaj_rozmowe,
    szukaj,
)

TYTUL_OKNA = "SkerimAI – szukaj"
LIMIT = 50
KONTEKST_PRZED, KONTEKST_PO = 2, 3  # wiadomości wokół trafienia w podglądzie
WIECEJ = 10  # tyle dochodzi po „Wcześniejsze” / „Późniejsze”
_ZRODLA = {nazwa: zrodlo for zrodlo, nazwa in wyglad.NAZWY_ZRODEL.items()}
_MIN_PREFIKS = 4
# Litera zapytania pasuje też do swojej wersji z ogonkiem – „zrodlo” podświetla „źródło”.
_OGONKI = {"a": "aą", "c": "cć", "e": "eę", "l": "lł", "n": "nń", "o": "oó", "s": "sś", "z": "zźż"}
_PODSWIETLENIE = {False: "#fff1a8", True: "#6b5800"}  # jasny / ciemny motyw


def wzorzec_slowa(slowo: str) -> str:
    """Wyrażenie Tcl dla `Text.search`: początek słowa, rdzeń (bez 2 ostatnich liter dłuższego słowa – odmiana)
    i reszta słowa. Ogonki w obie strony: „źródło” i „zrodlo” znajdują to samo."""
    bez = slowo.lower().translate(str.maketrans("ąćęłńóśźż", "acelnoszz"))
    rdzen = bez[: max(_MIN_PREFIKS, len(bez) - 2)]
    czesci = [f"[{_OGONKI[z]}]" if z in _OGONKI else re.escape(z) for z in rdzen]
    return r"\m" + "".join(czesci) + r"\w*"


def data_filtra(tekst: str) -> str | None:
    """Pole „od” / „do”: puste – bez ograniczenia; RRRR-MM-DD albo DD.MM.RRRR. ValueError przy innym zapisie."""
    tekst = tekst.strip()
    if not tekst:
        return None
    if re.fullmatch(r"\d{1,2}\.\d{1,2}\.\d{4}", tekst):
        dzien, miesiac, rok = tekst.split(".")
        return date(int(rok), int(miesiac), int(dzien)).isoformat()
    return date.fromisoformat(tekst).isoformat()


def _jedna_linia(tekst: str) -> str:
    return " ".join(tekst.split())


class OknoSzukania:
    def __init__(self, okno: tk.Tk, sciezki: Sciezki, zapytanie: str = ""):
        self.okno = okno
        self.sciezki = sciezki
        self.polaczenie = polacz(sciezki.baza)  # podgląd i lista projektów; wyszukiwanie ma własne
        self.trafienia: list[Trafienie] = []
        self.slowa: list[str] = []  # słowa ostatniego wyszukiwania – do podświetlenia
        self.zajete = False
        self._numer = 0  # wynik starszego wyszukiwania, gdy trwa już nowsze, jest pomijany
        self.podglad: tuple[int, int, int] | None = None  # (trafienie, od wiadomości, ile)
        self.opis: OpisRozmowy | None = None
        self.zalaczniki: list[Path] = []
        self.paleta = wyglad.zastosuj_motyw(okno)
        self.praca = _Praca(okno)
        self._zbuduj()
        if zapytanie:
            self.szukane.set(zapytanie)
            self.szukaj()

    # ------------------------------------------------------------ budowa okna

    def _zbuduj(self) -> None:
        okno, paleta = self.okno, self.paleta
        okno.title(TYTUL_OKNA)
        okno.geometry("1200x780")
        okno.minsize(860, 520)
        okno.protocol("WM_DELETE_WINDOW", self.zamknij)

        self.stan = tk.StringVar(value="Wyszukiwanie działa bez modelu AI – nie zużywa tokenów. "
                                       "Ukryte rozmowy i wiadomości są pomijane, jak u agenta.")
        ttk.Label(okno, textvariable=self.stan, anchor="w", padding=(12, 4, 12, 6), style="Szary.TLabel").pack(
            side="bottom", fill="x")
        ttk.Separator(okno).pack(side="bottom", fill="x")
        glowna = ttk.Frame(okno, padding=(12, 12, 12, 6))
        glowna.pack(fill="both", expand=True)

        pasek = ttk.Frame(glowna)
        pasek.pack(fill="x")
        self.szukane = tk.StringVar()
        self.zrodlo = tk.StringVar(value=WSZYSTKIE)
        self.projekt = tk.StringVar(value=WSZYSTKIE)
        self.od = tk.StringVar()
        self.do = tk.StringVar()
        self.pole = ttk.Entry(pasek, textvariable=self.szukane, width=36)
        self.pole.pack(side="left", padx=(0, 6))
        self.pole.bind("<Return>", lambda _: self.szukaj())
        wyglad.Dymek(self.pole, "Słowa z rozmów i dokumentów – rozumie odmianę i poprawia literówki. Enter szuka")
        self.przycisk_szukaj = ttk.Button(pasek, text="Szukaj", command=self.szukaj, style="Accent.TButton")
        self.przycisk_szukaj.pack(side="left", padx=(0, 18))
        projekty = [WSZYSTKIE, *edycja.projekty(self.polaczenie)]
        for etykieta, zmienna, wartosci, szerokosc, stale in (
            ("Źródło", self.zrodlo, [WSZYSTKIE, *(wyglad.NAZWY_ZRODEL.get(z, z) for z in ADAPTERY)], 18, True),
            ("Projekt", self.projekt, projekty, 20, False),
        ):
            ttk.Label(pasek, text=etykieta, style="Szary.TLabel").pack(side="left")
            wybor = ttk.Combobox(pasek, textvariable=zmienna, values=wartosci, width=szerokosc,
                                 state="readonly" if stale else "normal")
            wybor.pack(side="left", padx=(6, 14))
            wybor.bind("<<ComboboxSelected>>", lambda _: self.szukaj(tylko_gdy_jest_zapytanie=True))
            wybor.bind("<Return>", lambda _: self.szukaj())
        for etykieta, zmienna in (("Od", self.od), ("Do", self.do)):
            ttk.Label(pasek, text=etykieta, style="Szary.TLabel").pack(side="left")
            pole = ttk.Entry(pasek, textvariable=zmienna, width=11)
            pole.pack(side="left", padx=(6, 14))
            pole.bind("<Return>", lambda _: self.szukaj())
            wyglad.Dymek(pole, "Data RRRR-MM-DD albo DD.MM.RRRR, włącznie; puste – bez ograniczenia")
        self.postep = ttk.Progressbar(pasek, mode="indeterminate", length=110)

        self.podzial = podzial = ttk.Panedwindow(glowna, orient="vertical")
        podzial.pack(fill="both", expand=True, pady=(12, 0))

        gora = ttk.Frame(podzial)
        podzial.add(gora, weight=2)
        ramka = ttk.Frame(gora)
        ramka.pack(fill="both", expand=True)
        kolumny = [("data", "Data", 130, "w", False), ("zrodlo", "Źródło", 110, "w", False),
                   ("projekt", "Projekt", 140, "w", False), ("tytul", "Rozmowa", 260, "w", False),
                   ("kto", "Kto", 44, "center", False), ("fragment", "Fragment", 520, "w", True)]
        self.lista = lista = ttk.Treeview(ramka, columns=[k[0] for k in kolumny], show="headings", selectmode="browse")
        for nazwa, naglowek, szerokosc, wyrownanie, rozciagaj in kolumny:
            lista.heading(nazwa, text=naglowek, anchor="center" if wyrownanie == "center" else wyrownanie)
            lista.column(nazwa, width=szerokosc, minwidth=40, anchor=wyrownanie, stretch=rozciagaj)
        lista.tag_configure("parzysta", background=paleta.zebra)
        przewijanie = ttk.Scrollbar(ramka, orient="vertical", command=lista.yview)
        lista.configure(yscrollcommand=przewijanie.set)
        przewijanie.pack(side="right", fill="y")
        lista.pack(fill="both", expand=True)
        lista.bind("<<TreeviewSelect>>", lambda _: self._wybrano())

        dol = ttk.Frame(podzial, padding=(0, 10, 0, 0))
        podzial.add(dol, weight=3)
        przyciski = ttk.Frame(dol)
        przyciski.pack(side="bottom", fill="x", pady=(8, 0))
        self.naglowek = ttk.Label(dol, font=(wyglad.CZCIONKA, 11, "bold"), anchor="w")
        self.naglowek.pack(fill="x")
        self.podtytul = ttk.Label(dol, style="Szary.TLabel", anchor="w")
        self.podtytul.pack(fill="x", pady=(0, 6))
        tekst_ramka = ttk.Frame(dol)
        tekst_ramka.pack(fill="both", expand=True)
        self.tresc = tk.Text(tekst_ramka, wrap="word", state="disabled", relief="flat", borderwidth=0,
                             highlightthickness=0, padx=14, pady=10, cursor="arrow")
        wyglad.ustaw_znaczniki_tresci(self.tresc, paleta)
        self.tresc.tag_configure("biezaca", background=paleta.kafel_tlo)
        self.tresc.tag_configure("trafienie", background=_PODSWIETLENIE[wyglad.ciemny_motyw(okno)])
        self.tresc.tag_raise("trafienie")
        przewijanie = ttk.Scrollbar(tekst_ramka, orient="vertical", command=self.tresc.yview)
        self.tresc.configure(yscrollcommand=przewijanie.set)
        przewijanie.pack(side="right", fill="y")
        self.tresc.pack(fill="both", expand=True)

        self.przyciski_podgladu = []
        for tekst, polecenie, podpowiedz in (
            ("◀ Wcześniejsze", self.wczesniejsze, f"{WIECEJ} wiadomości przed pokazanymi"),
            ("Późniejsze ▶", self.pozniejsze, f"{WIECEJ} wiadomości po pokazanych"),
            ("Cała rozmowa", self.cala_rozmowa, "Wszystkie wiadomości tej rozmowy"),
        ):
            przycisk = ttk.Button(przyciski, text=tekst, command=polecenie, state="disabled")
            przycisk.pack(side="left", padx=(0, 6))
            wyglad.Dymek(przycisk, podpowiedz)
            self.przyciski_podgladu.append(przycisk)
        ttk.Button(przyciski, text="Zamknij", command=self.zamknij).pack(side="right")
        self.przycisk_kopiuj = ttk.Button(przyciski, text="Kopiuj", command=self.kopiuj, state="disabled")
        self.przycisk_kopiuj.pack(side="right", padx=(0, 6))
        wyglad.Dymek(self.przycisk_kopiuj, "Pokazane wiadomości z nagłówkiem rozmowy – do wklejenia w rozmowę z AI")

        okno.bind("<Escape>", lambda _: self.zamknij())
        okno.bind("<Control-f>", lambda _: (self.pole.focus_set(), self.pole.select_range(0, "end")))
        self.pole.focus_set()
        self._pokaz_puste("Wpisz słowa i naciśnij Enter.")

    # ------------------------------------------------------------ wyszukiwanie

    def filtry(self) -> Filtry:
        """ValueError z opisem dla użytkownika, gdy data jest źle wpisana."""
        zrodlo, projekt = self.zrodlo.get(), self.projekt.get().strip()
        daty = []
        for nazwa, zmienna in (("od", self.od), ("do", self.do)):
            try:
                daty.append(data_filtra(zmienna.get()))
            except ValueError:
                raise ValueError(f"Data „{nazwa}”: wpisz RRRR-MM-DD albo DD.MM.RRRR.") from None
        return Filtry(
            zrodlo=None if zrodlo == WSZYSTKIE else _ZRODLA.get(zrodlo, zrodlo),
            projekt=None if projekt in ("", WSZYSTKIE) else projekt,
            od=daty[0], do=daty[1],
        )

    def szukaj(self, tylko_gdy_jest_zapytanie: bool = False) -> None:
        zapytanie = self.szukane.get().strip()
        if not zapytanie:
            if not tylko_gdy_jest_zapytanie:
                self.okno.bell()
                self.pole.focus_set()
            return
        try:
            filtry = self.filtry()
        except ValueError as blad:
            self.stan.set(str(blad))
            self.okno.bell()
            return
        self._numer += 1
        numer, start, baza = self._numer, time.monotonic(), self.sciezki.baza
        self._zajmij(True)
        self.stan.set("Szukam…")

        def praca() -> list[Trafienie]:
            polaczenie = polacz(baza)
            try:
                return szukaj(polaczenie, zapytanie, filtry, limit=LIMIT)
            finally:
                polaczenie.close()

        self.praca.zlec(praca, lambda wynik: self._znaleziono(numer, zapytanie, wynik, time.monotonic() - start))

    def _znaleziono(self, numer: int, zapytanie: str, wynik: list[Trafienie] | Exception, czas_s: float) -> None:
        if numer != self._numer or not self.okno.winfo_exists():
            return
        self._zajmij(False)
        if isinstance(wynik, Exception):
            self.stan.set(f"Nie udało się wyszukać: {type(wynik).__name__}: {wynik}")
            if isinstance(wynik, sqlite3.Error):
                dialogi.pokaz(self.okno, TYTUL_OKNA, f"Nie udało się wyszukać:\n{wynik}", blad=True)
            return
        self.trafienia, self.slowa = wynik, list(dict.fromkeys(tokenizuj(zapytanie)))
        self.lista.delete(*self.lista.get_children())
        for nr, t in enumerate(wynik):
            fragment = (f"📎 {t.zalacznik}: " if t.zalacznik else "") + _jedna_linia(t.fragment)
            self.lista.insert("", "end", iid=str(nr), tags=("parzysta",) if nr % 2 else (), values=(
                czas_lokalny(t.ts), wyglad.NAZWY_ZRODEL.get(t.zrodlo, t.zrodlo), t.projekt or "—",
                _jedna_linia(t.tytul or "(bez tytułu)"), "Ty" if t.rola == ROLA_UZYTKOWNIK else "AI", fragment))
        czas = f"{czas_s:.1f} s".replace(".", ",")
        if not wynik:
            self.stan.set(f"Nic nie znaleziono ({czas}). Spróbuj innych słów albo zdejmij filtry.")
            self._pokaz_puste("Brak trafień.")
            return
        najlepsze = f" – {LIMIT} najlepszych; zawęź słowami albo filtrami" if len(wynik) >= LIMIT else ""
        rozmowy = len({t.rozmowa_id for t in wynik})
        self.stan.set(f"{liczba(len(wynik), 'trafienie', 'trafienia', 'trafień')} "
                      f"w {liczba(rozmowy, 'rozmowie', 'rozmowach', 'rozmowach')} ({czas}){najlepsze}. "
                      "Bez modelu AI – bez tokenów.")
        self.lista.selection_set("0")
        self.lista.focus("0")
        self.lista.see("0")

    def _zajmij(self, zajete: bool) -> None:
        self.zajete = zajete
        self.przycisk_szukaj.configure(state="disabled" if zajete else "normal")
        self.okno.configure(cursor="watch" if zajete else "")
        if zajete:
            self.postep.pack(side="right")
            self.postep.start(12)
        else:
            self.postep.stop()
            self.postep.pack_forget()

    # ------------------------------------------------------------ podgląd

    def _wybrano(self) -> None:
        zaznaczone = self.lista.selection()
        if not zaznaczone:
            return
        nr = int(zaznaczone[0])
        lp = self.trafienia[nr].lp
        self._pokaz(nr, max(0, lp - KONTEKST_PRZED), lp - max(0, lp - KONTEKST_PRZED) + KONTEKST_PO + 1)

    def wczesniejsze(self) -> None:
        if self.podglad:
            nr, od, ile = self.podglad
            nowe_od = max(0, od - WIECEJ)
            self._pokaz(nr, nowe_od, ile + od - nowe_od, przewin="poczatek")

    def pozniejsze(self) -> None:
        if self.podglad:
            nr, od, ile = self.podglad
            self._pokaz(nr, od, ile + WIECEJ, przewin="koniec")

    def cala_rozmowa(self) -> None:
        if self.podglad and self.opis:
            self._pokaz(self.podglad[0], 0, max(self.opis.liczba_wiad, 1))

    def _pokaz(self, nr: int, od: int, ile: int, przewin: str = "trafienie") -> None:
        t = self.trafienia[nr]
        opis, wiadomosci = czytaj_rozmowe(self.polaczenie, t.rozmowa_id, od, ile)
        if opis is None:  # usunięta w oknie pamięci po wyszukaniu
            self._pokaz_puste("Tej rozmowy nie ma już w archiwum.")
            return
        self.podglad, self.opis = (nr, od, ile), opis
        self.naglowek.configure(text=_jedna_linia(opis.tytul or "(bez tytułu)"))
        self.podtytul.configure(text=" · ".join([
            wyglad.NAZWY_ZRODEL.get(opis.zrodlo, opis.zrodlo), opis.projekt or "bez projektu",
            f"rozmowa #{opis.id}", liczba(opis.liczba_wiad, "wiadomość", "wiadomości", "wiadomości"),
            f"{czas_lokalny(opis.pierwsza_ts)} – {czas_lokalny(opis.ostatnia_ts)}",
        ]))
        widoczne = [w for w in wiadomosci if not w.ukryta]
        pominiete = len(wiadomosci) - len(widoczne)

        self.zalaczniki = []
        self.tresc.configure(state="normal")
        self.tresc.delete("1.0", "end")
        for znacznik in self.tresc.tag_names():
            if znacznik.startswith("zalacznik-"):
                self.tresc.tag_delete(znacznik)
        if od > 0:
            self.tresc.insert("end", f"… {liczba(od, 'wcześniejsza wiadomość', 'wcześniejsze wiadomości', 'wcześniejszych wiadomości')}\n\n", ("meta",))
        for w in widoczne:
            self._wstaw_wiadomosc(w, biezaca=w.lp == t.lp, trafienie=t)
        po = opis.liczba_wiad - (od + len(wiadomosci))
        if po > 0:
            self.tresc.insert("end", f"… {liczba(po, 'dalsza wiadomość', 'dalsze wiadomości', 'dalszych wiadomości')}", ("meta",))
        if pominiete:
            self.tresc.insert("end", f"\n({liczba(pominiete, 'ukryta wiadomość pominięta', 'ukryte wiadomości pominięte', 'ukrytych wiadomości pominiętych')})", ("meta",))
        self._podswietl()
        self.tresc.configure(state="disabled")

        if przewin == "poczatek":
            self.tresc.see("1.0")
        elif przewin == "koniec":
            self.tresc.see("end")
        elif self.tresc.tag_ranges("biezaca"):
            self.tresc.see("end")  # trafienie u góry widoku, nie przy dolnej krawędzi
            self.tresc.see("biezaca.first")
        self.przyciski_podgladu[0].configure(state="normal" if od > 0 else "disabled")
        self.przyciski_podgladu[1].configure(state="normal" if po > 0 else "disabled")
        self.przyciski_podgladu[2].configure(state="normal" if od > 0 or po > 0 else "disabled")
        self.przycisk_kopiuj.configure(state="normal")

    def _wstaw_wiadomosc(self, w: WiadomoscArchiwum, biezaca: bool, trafienie: Trafienie) -> None:
        ty = w.rola == ROLA_UZYTKOWNIK
        dodatkowe = ("biezaca",) if biezaca else ()
        self.tresc.insert("end", "Ty" if ty else "AI", ("autor_ty" if ty else "autor_ai", *dodatkowe))
        self.tresc.insert("end", f"   [{w.lp}] · {czas_lokalny(w.ts)}" + (" · trafienie" if biezaca else "") + "\n",
                          ("meta", *dodatkowe))
        for fragment, znaczniki in wyglad.fragmenty(w.tekst.rstrip()):
            self.tresc.insert("end", fragment, (*znaczniki, *dodatkowe))
        self.tresc.insert("end", "\n", dodatkowe)
        if biezaca and trafienie.zalacznik:
            self.tresc.insert("end", f"\nTrafienie w dokumencie {trafienie.zalacznik}:\n", ("podpis",))
            self.tresc.insert("end", _jedna_linia(trafienie.fragment) + "\n", ("kafel",))
        for z in w.zalaczniki:
            nr = len(self.zalaczniki)
            plik = self.sciezki.zalaczniki / z.sciezka
            self.zalaczniki.append(plik)
            znacznik = f"zalacznik-{nr}"
            try:
                rozmiar = plik.stat().st_size
            except OSError:
                rozmiar = None
            self.tresc.insert("end", f"📎  {z.nazwa or z.sha256[:12]}", ("kafel", "odnosnik", znacznik))
            self.tresc.insert("end", f"   {wyglad.rozmiar_pliku(rozmiar)}\n", ("kafel", "rozmiar", znacznik))
            self.tresc.tag_bind(znacznik, "<Button-1>", lambda _, nr=nr: self.otworz_zalacznik(nr))
            self.tresc.tag_bind(znacznik, "<Enter>", lambda _: self.tresc.configure(cursor="hand2"))
            self.tresc.tag_bind(znacznik, "<Leave>", lambda _: self.tresc.configure(cursor="arrow"))
        self.tresc.insert("end", "\n")

    def _podswietl(self) -> None:
        """Słowa zapytania w podglądzie – także odmienione („grzałki” przy „grzałka”) i bez ogonków."""
        self.tresc.tag_remove("trafienie", "1.0", "end")
        dlugosc = tk.IntVar(self.okno)
        for slowo in self.slowa:
            wzorzec, indeks = wzorzec_slowa(slowo), "1.0"
            while indeks := self.tresc.search(wzorzec, indeks, stopindex="end", regexp=True, nocase=True,
                                              count=dlugosc):
                if not dlugosc.get():
                    break
                koniec = f"{indeks}+{dlugosc.get()}c"
                self.tresc.tag_add("trafienie", indeks, koniec)
                indeks = koniec

    def _pokaz_puste(self, tekst: str) -> None:
        self.podglad = self.opis = None
        self.naglowek.configure(text="")
        self.podtytul.configure(text="")
        self.tresc.configure(state="normal")
        self.tresc.delete("1.0", "end")
        self.tresc.insert("end", tekst, ("meta",))
        self.tresc.configure(state="disabled")
        for przycisk in (*self.przyciski_podgladu, self.przycisk_kopiuj):
            przycisk.configure(state="disabled")

    # ------------------------------------------------------------ polecenia

    def tekst_podgladu(self) -> str:
        naglowek = f"{self.naglowek.cget('text')}\n{self.podtytul.cget('text')}\n\n"
        return naglowek + self.tresc.get("1.0", "end").strip()

    def kopiuj(self) -> None:
        if self.podglad is None:
            return
        self.okno.clipboard_clear()
        self.okno.clipboard_append(self.tekst_podgladu())
        self.stan.set("Podgląd skopiowany do schowka.")

    def otworz_zalacznik(self, nr: int) -> None:
        plik = self.zalaczniki[nr]
        try:
            os.startfile(plik)  # program przypisany w Windows do tego rodzaju pliku
        except (OSError, AttributeError) as blad:
            dialogi.pokaz(self.okno, TYTUL_OKNA, f"Nie udało się otworzyć załącznika:\n{plik}\n\n{blad}", blad=True)

    def zamknij(self) -> None:
        self._numer += 1  # wynik trwającego wyszukiwania trafi już donikąd
        self.polaczenie.close()
        self.okno.destroy()
