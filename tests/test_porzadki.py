"""Surowe kopie w zstd, przepakowanie dawnych .gz i scalanie indeksu."""

import gzip
import os

import pytest

from skerimai import edycja, hook, porzadki, surowe
from skerimai.adaptery.claude_code import ClaudeCode
from skerimai.archiwizator import archiwizuj
from skerimai.blokada import blokada
from skerimai.zapytania import szukaj


def dawna_kopia(sciezki, sesja, dane, czas=1_000_000_000):
    plik = sciezki.surowe / "codex" / f"{sesja}.jsonl.gz"
    plik.parent.mkdir(parents=True, exist_ok=True)
    plik.write_bytes(gzip.compress(dane))
    os.utime(plik, (czas, czas))
    return plik


def test_powtorzony_obraz_zapisany_raz(tmp_path):
    obraz = os.urandom(300_000).hex().encode()
    plik = tmp_path / "sesja.v1.jsonl.zst"

    surowe.zapisz(plik, (obraz + b"\n") * 4)

    assert surowe.czytaj(plik) == (obraz + b"\n") * 4
    assert plik.stat().st_size < 1.2 * len(obraz) / 2
    assert [p.name for p in tmp_path.iterdir()] == ["sesja.v1.jsonl.zst"]


@pytest.mark.parametrize("dane", [b"", b"{}\n"])
def test_male_kopie(tmp_path, dane):
    surowe.zapisz(tmp_path / "s.jsonl.zst", dane)
    assert surowe.czytaj(tmp_path / "s.jsonl.zst") == dane


def test_obcieta_kopia_to_blad_a_nie_pusta_tresc(tmp_path):
    plik = tmp_path / "s.jsonl.zst"
    surowe.zapisz(plik, os.urandom(5000))
    plik.write_bytes(plik.read_bytes()[:-100])
    with pytest.raises(surowe.BLEDY_ODCZYTU):
        surowe.czytaj(plik)


def test_archiwizacja_zastepuje_dawna_kopie(projekty, sciezki, polaczenie):
    dawna = sciezki.surowe / "claude_code" / "sesja-1.jsonl.gz"
    dawna.parent.mkdir(parents=True)
    dawna.write_bytes(gzip.compress(b"stare"))

    archiwizuj(polaczenie, sciezki, [ClaudeCode(projekty)])

    assert not dawna.exists() and dawna.with_name("sesja-1.jsonl.zst").is_file()


def test_przepakowanie_zachowuje_tresc_i_czas(sciezki):
    dawna = dawna_kopia(sciezki, "a.b", b"tresc\n" * 100)

    assert surowe.przepakuj(sciezki) == (1, True)

    nowa = dawna.with_name("a.b.jsonl.zst")
    assert surowe.czytaj(nowa) == b"tresc\n" * 100 and nowa.stat().st_mtime == 1_000_000_000
    assert surowe.pliki(sciezki) == [nowa]


def test_przepakowanie_wybiera_nowsza_z_dwoch_kopii(sciezki):
    """Serwer MCP sprzed aktualizacji może jeszcze dopisać .gz obok nowego .zst."""
    for sesja, czas in (("starsza", 1_000_000_000), ("nowsza", 3_000_000_000)):
        dawna = dawna_kopia(sciezki, sesja, b"z gz", czas)
        nowa = dawna.with_name(f"{sesja}.jsonl.zst")
        nowa.write_bytes(surowe._spakuj(b"z zst"))
        os.utime(nowa, (2_000_000_000, 2_000_000_000))

    surowe.przepakuj(sciezki)

    assert {p.name: surowe.czytaj(p) for p in surowe.pliki(sciezki)} == {
        "starsza.jsonl.zst": b"z zst", "nowsza.jsonl.zst": b"z gz"}


def test_uszkodzona_kopia_zostaje_a_reszta_idzie_dalej(sciezki):
    uszkodzona = dawna_kopia(sciezki, "a", b"x" * 1000)
    uszkodzona.write_bytes(uszkodzona.read_bytes()[:20])
    dawna_kopia(sciezki, "b", b"dobra")

    assert surowe.przepakuj(sciezki) == (1, True)
    assert [p.name for p in surowe.pliki(sciezki)] == ["a.jsonl.gz", "b.jsonl.zst"]


def test_bledne_przepakowanie_nie_usuwa_oryginalu(sciezki, monkeypatch):
    dawna = dawna_kopia(sciezki, "a", b"dobra tresc")
    monkeypatch.setattr(surowe, "_spakuj", lambda dane, spakuj=surowe._spakuj: spakuj(dane[:-1]))

    assert surowe.przepakuj(sciezki) == (0, True)
    assert list(dawna.parent.iterdir()) == [dawna]


def test_przepakowanie_porcjami_i_przy_zajetym_archiwum(sciezki):
    dawna_kopia(sciezki, "a", b"x")

    assert surowe.przepakuj(sciezki, limit_s=0) == (0, False)
    with blokada(sciezki.blokada, 0):
        assert surowe.przepakuj(sciezki, limit_s=5) == (0, False)
    assert surowe.przepakuj(sciezki, limit_s=5) == (1, True)


def test_scalenie_indeksu_raz_na_tydzien(projekty, sciezki, polaczenie):
    for _ in range(6):
        archiwizuj(polaczenie, sciezki, [ClaudeCode(projekty)], pelne=True)
    segmenty = "SELECT count(DISTINCT segid) FROM fts_wiadomosci_idx"
    assert polaczenie.execute(segmenty).fetchone()[0] > 1
    przed = [(t.rozmowa_id, t.lp) for t in szukaj(polaczenie, "NodeJsTools")]

    assert porzadki.porzadkuj(sciezki)[0].startswith("indeks scalony")

    assert polaczenie.execute(segmenty).fetchone()[0] == 1
    assert przed and [(t.rozmowa_id, t.lp) for t in szukaj(polaczenie, "NodeJsTools")] == przed
    assert porzadki.porzadkuj(sciezki) == []  # dopiero za tydzień

    with polaczenie:
        polaczenie.execute("UPDATE porzadki SET kiedy = '2026-01-01T00:00:00+00:00'")
    assert len(porzadki.porzadkuj(sciezki)) == 1


def test_zajete_archiwum_odklada_scalenie(projekty, sciezki, polaczenie):
    with blokada(sciezki.blokada, 0):
        assert porzadki.scal_indeks(polaczenie, sciezki) is None
    assert porzadki.scal_indeks(polaczenie, sciezki)


def test_blad_porzadkow_nie_zatrzymuje_archiwizacji(sciezki, monkeypatch):
    def awaria(sciezki):
        raise RuntimeError("dysk")

    monkeypatch.setattr(hook, "porzadkuj", awaria)
    hook.porzadki_w_tle(sciezki, "zasobnik")


def test_dawna_kopia_przy_wymazywaniu_i_usuwaniu(projekty, sciezki, polaczenie):
    archiwizuj(polaczenie, sciezki, [ClaudeCode(projekty)])
    nowa = sciezki.surowe / "claude_code" / "sesja-1.jsonl.zst"
    dawna = surowe.dawna(nowa)
    dawna.write_bytes(gzip.compress(b"haslo TajneHaslo99 koniec"))
    os.utime(dawna, (1_000_000_000, 1_000_000_000))

    assert edycja.wymaz_sekret(polaczenie, sciezki, "TajneHaslo99").surowe == 1
    assert surowe.czytaj(dawna) == b"haslo [wymazano] koniec"
    assert dawna.stat().st_mtime == 1_000_000_000

    numer = polaczenie.execute("SELECT id FROM rozmowy WHERE sesja = 'sesja-1'").fetchone()[0]
    edycja.usun_rozmowy(polaczenie, sciezki, [numer])
    assert not nowa.exists() and not dawna.exists()
