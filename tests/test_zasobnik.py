import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from skerimai import zasobnik
from skerimai.blokada import blokada

windows = pytest.mark.skipif(os.name != "nt", reason="autostart i lista procesów tylko w Windows")


def udawana_ikona(sciezki, gotowa: threading.Event) -> None:
    """Jak prawdziwa ikona: trzyma blokadę i co chwilę sprawdza prośbę o zamknięcie."""
    with blokada(sciezki.blokada_zasobnika, 0) as jedyna:
        assert jedyna
        gotowa.set()
        while not sciezki.koniec_zasobnika.exists():
            time.sleep(0.05)


def test_zamyka_dzialajaca_ikone(sciezki):
    gotowa = threading.Event()
    watek = threading.Thread(target=udawana_ikona, args=(sciezki, gotowa))
    watek.start()
    assert gotowa.wait(5)

    assert zasobnik.dziala(sciezki)
    assert zasobnik.zakoncz(sciezki)

    watek.join(5)
    assert not zasobnik.dziala(sciezki)
    assert not sciezki.koniec_zasobnika.exists()


def test_bez_dzialajacej_ikony(sciezki):
    assert not zasobnik.dziala(sciezki)
    assert zasobnik.zakoncz(sciezki)
    assert not sciezki.katalog.exists()  # samo sprawdzenie niczego nie zakłada


def test_ikona_ktora_sie_nie_zamyka(sciezki):
    with blokada(sciezki.blokada_zasobnika, 0):
        assert not zasobnik.zakoncz(sciezki, czekaj_s=0.3)
    assert not sciezki.koniec_zasobnika.exists()


@windows
def test_autostart_zmienia_tylko_swoj_wpis():
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, zasobnik.KLUCZ_AUTOSTARTU) as klucz:
        winreg.SetValueEx(klucz, "InnyProgram", 0, winreg.REG_SZ, "inny.exe")

    zasobnik.ustaw_autostart(zasobnik.polecenie_autostartu(Path(r"C:\uv\Scripts\skerimai-zasobnik.exe")))
    assert zasobnik.wpis_autostartu() == r'"C:\uv\Scripts\skerimai-zasobnik.exe"'
    zasobnik.ustaw_autostart(None)
    zasobnik.ustaw_autostart(None)  # drugi raz – bez błędu

    assert zasobnik.wpis_autostartu() is None
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, zasobnik.KLUCZ_AUTOSTARTU) as klucz:
        assert winreg.QueryValueEx(klucz, "InnyProgram")[0] == "inny.exe"


@windows
@pytest.mark.parametrize(("dane", "wylaczony"), [
    (bytes([2]) + bytes(11), False),
    (bytes([3]) + bytes(11), True),
    (None, False),
])
def test_autostart_wylaczony_w_menedzerze_zadan(dane, wylaczony):
    import winreg

    if dane is not None:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, zasobnik.KLUCZ_ZATWIERDZEN) as klucz:
            winreg.SetValueEx(klucz, zasobnik.NAZWA_AUTOSTARTU, 0, winreg.REG_BINARY, dane)

    assert zasobnik.autostart_wylaczony() is wylaczony


@windows
def test_chowa_tylko_wlasna_konsole(tmp_path):
    """Własna konsola (jak python.exe z launchera venv 3.13.0) – schowana; wspólna z terminalem – nietknięta."""
    sonda = ("import sys; from skerimai import zasobnik; wynik = zasobnik.schowaj_wlasna_konsole(); "
             "open(sys.argv[1], 'w').write(str(wynik))")
    ukryte = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0)  # bez mignięcia w teście
    kod = Path(zasobnik.__file__).parents[1]

    # Bazowy interpreter, nie launcher venv – ten jest konsolowy i też siedziałby w nowej konsoli. W ikonie launcherem
    # jest pythonw.exe, który do konsoli się nie podłącza.
    for plik, opcje in ((tmp_path / "wlasna.txt", {"creationflags": subprocess.CREATE_NEW_CONSOLE, "startupinfo": ukryte}),
                        (tmp_path / "wspolna.txt", {})):
        subprocess.run([sys._base_executable, "-c", sonda, str(plik)], cwd=kod, timeout=30, stdin=subprocess.DEVNULL,
                       **opcje)

    assert (tmp_path / "wlasna.txt").read_text() == "True"
    assert (tmp_path / "wspolna.txt").read_text() == "False"


@windows
def test_liczy_procesy_po_nazwie_pliku(tmp_path):
    nazwa = f"skerimai-test-{os.getpid()}.exe"
    shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "ping.exe", tmp_path / nazwa)
    assert zasobnik.liczba_procesow(nazwa) == 0

    procesy = [subprocess.Popen([str(tmp_path / nazwa), "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL) for _ in range(2)]
    try:
        assert zasobnik.liczba_procesow(nazwa.upper()) == 2
    finally:
        for proces in procesy:
            proces.kill()
            proces.wait()
    assert zasobnik.liczba_procesow(nazwa) == 0


def test_aplikacja_procesu_po_przodkach():
    P = zasobnik.Proces
    procesy = {p.pid: p for p in [
        P(1, 0, "explorer.exe"), P(2, 1, "claude.exe"), P(3, 2, "cmd.exe"), P(4, 3, "skerimai-mcp.exe"),
        P(10, 1, "KreionAI.exe"), P(11, 10, "claude.exe"), P(12, 11, "skerimai-mcp.exe"),
        P(20, 1, "agy.exe"), P(21, 20, "skerimai-mcp.exe"),
        P(30, 1, "Nowy Edytor.exe"), P(31, 30, "node.exe"), P(32, 31, "skerimai-mcp.exe"),
        P(40, 999, "skerimai-mcp.exe"),  # rodzic już zakończony
    ]}

    assert zasobnik.aplikacja_procesu(4, procesy) == "Claude"
    assert zasobnik.aplikacja_procesu(12, procesy) == "KreionAI"
    assert zasobnik.aplikacja_procesu(21, procesy) == "Antigravity"
    assert zasobnik.aplikacja_procesu(32, procesy) == "Nowy Edytor"
    assert zasobnik.aplikacja_procesu(40, procesy) == "nieznany program"


def test_opis_aplikacji():
    assert zasobnik.opis_aplikacji([(1, "Antigravity"), (2, "Claude"), (3, "Claude")]) == "Claude (2), Antigravity"
    assert zasobnik.opis_aplikacji([]) == ""


@pytest.mark.skipif(os.name != "nt", reason="procesy Windows")
def test_serwery_mcp_i_zatrzymanie(tmp_path):
    """Udawany serwer (kopia ping.exe pod nazwą serwera): widać go tylko w jego katalogu, a zatrzymanie go kończy."""
    import shutil
    import subprocess

    serwer = tmp_path / "Scripts" / "skerimai-mcp-test.exe"
    serwer.parent.mkdir()
    shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "ping.exe", serwer)
    proces = subprocess.Popen([str(serwer), "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL)
    try:
        [(pid, _)] = zasobnik.serwery_mcp(serwer.parent, nazwa=serwer.name)
        assert pid == proces.pid
        assert zasobnik.serwery_mcp(tmp_path, nazwa=serwer.name) == []  # inna kopia – nie ta
        assert zasobnik.zatrzymaj_procesy([pid]) == 1
        assert proces.wait(5) is not None
    finally:
        proces.kill()
