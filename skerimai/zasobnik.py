"""Ikona w zasobniku sterowana z zewnątrz: czy działa, zamknięcie, uruchomienie, autostart z Windows.

Sam program ikony jest w `ikona.py` (punkt wejścia `skerimai-zasobnik`, bez okna konsoli). Działająca ikona trzyma
blokadę `zasobnik.lock` – druga kopia nie wystartuje, a `dziala()` widzi ją bez przeglądania procesów. Zamknięcie:
plik `zasobnik.stop`, który ikona sprawdza co sekundę.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .blokada import blokada
from .konfiguracja import Sciezki

NAZWA_AUTOSTARTU = "SkerimAI"
KLUCZ_AUTOSTARTU = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Wyłączenie w Menedżerze zadań → Uruchamianie zostawia wpis w Run, a tu zapisuje, że Windows ma go pominąć.
KLUCZ_ZATWIERDZEN = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
CZEKAJ_NA_ZAMKNIECIE_S = 15.0


def start_ikony() -> None:
    """Punkt wejścia `skerimai-zasobnik`: najpierw konsola, dopiero potem wczytanie programu ikony (~0,6 s)."""
    schowaj_wlasna_konsole()
    from .ikona import main

    main()


def start_okna_pamieci() -> None:
    """Punkt wejścia `skerimai-pamiec` (okno edycji pamięci) – konsola jak przy ikonie. Z argumentami to okno stanu,
    postępu polecenia albo wyszukiwania (`okno_stanu.main`) – ten sam program, bez osobnego pliku .exe w każdej kopii."""
    schowaj_wlasna_konsole()
    if len(sys.argv) > 1:
        from .okno_stanu import main as okno_stanu

        okno_stanu(sys.argv[1:])
        return
    from .okno_pamieci import main

    main()


def schowaj_wlasna_konsole() -> bool:
    """`pythonw.exe` w venv z Pythona 3.13.0 uruchamia konsolowy `python.exe`, więc ikona dostaje od Windows nowe,
    widoczne okno konsoli. Chowa je tylko wtedy, gdy konsola należy wyłącznie do tego procesu – uruchomiona
    z terminala ikona (albo testy) nie zabierze terminala. True, gdy było co schować."""
    if os.name != "nt":
        return False
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetConsoleWindow.restype = ctypes.c_void_p
    okno = kernel32.GetConsoleWindow()
    procesy = (ctypes.c_uint32 * 2)()
    if not okno or kernel32.GetConsoleProcessList(procesy, 2) != 1:
        return False
    user32 = ctypes.WinDLL("user32")
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.ShowWindow(okno, 0)  # SW_HIDE
    kernel32.FreeConsole()
    sys.stdin = sys.stdout = sys.stderr = None  # jak w pythonw – uchwyty odłączonej konsoli są już nieważne
    return True


def dziala(sciezki: Sciezki) -> bool:
    if not sciezki.blokada_zasobnika.is_file():
        return False
    with blokada(sciezki.blokada_zasobnika, 0) as wolna:
        return not wolna


def zakoncz(sciezki: Sciezki, czekaj_s: float = CZEKAJ_NA_ZAMKNIECIE_S) -> bool:
    """Prosi działającą ikonę o zamknięcie i czeka na nie. True, gdy ikona już nie działa (także gdy nie działała)."""
    if not dziala(sciezki):
        return True
    sciezki.koniec_zasobnika.write_bytes(b"")
    try:
        koniec = time.monotonic() + czekaj_s
        while dziala(sciezki):
            if time.monotonic() >= koniec:
                return False
            time.sleep(0.2)
        return True
    finally:
        sciezki.koniec_zasobnika.unlink(missing_ok=True)


def uruchom(program: Path, *argumenty: str) -> subprocess.Popen:
    """Bez czekania i bez potoków – ikona działa dalej po zamknięciu konsoli, z której ją uruchomiono."""
    if os.name == "nt":
        opcje = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        opcje = {"start_new_session": True}
    return subprocess.Popen([str(program), *argumenty], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, close_fds=True, **opcje)


# ---------------------------------------------------------------- autostart (HKCU, bez uprawnień administratora)

def polecenie_autostartu(program: Path) -> str:
    return f'"{program}"'


def wpis_autostartu() -> str | None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KLUCZ_AUTOSTARTU) as klucz:
            return str(winreg.QueryValueEx(klucz, NAZWA_AUTOSTARTU)[0])
    except OSError:
        return None


def ustaw_autostart(polecenie: str | None) -> None:
    """Wpisuje polecenie albo (None) usuwa wpis; inne programy w Run zostają."""
    import winreg

    if polecenie is None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KLUCZ_AUTOSTARTU, 0, winreg.KEY_SET_VALUE) as klucz:
                winreg.DeleteValue(klucz, NAZWA_AUTOSTARTU)
        except FileNotFoundError:
            pass
        return
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, KLUCZ_AUTOSTARTU) as klucz:
        winreg.SetValueEx(klucz, NAZWA_AUTOSTARTU, 0, winreg.REG_SZ, polecenie)


def autostart_wylaczony() -> bool:
    """Pierwszy bajt wpisu: parzysty – włączony, nieparzysty (03) – wyłączony przez użytkownika."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KLUCZ_ZATWIERDZEN) as klucz:
            dane = winreg.QueryValueEx(klucz, NAZWA_AUTOSTARTU)[0]
    except OSError:
        return False
    return isinstance(dane, bytes) and bool(dane) and dane[0] & 1 == 1


# ---------------------------------------------------------------- skrót w menu Start

# WScript.Shell przez Windows PowerShell 5.1 – bez dodatkowych pakietów; ścieżki przez zmienne środowiskowe
# (polskie litery, spacje), cel skrótu na wyjściu jako bajty UTF-8.
_SKRYPT_SKROTU = r"""$ErrorActionPreference = 'Stop'
$skrot = (New-Object -ComObject WScript.Shell).CreateShortcut($env:SKERIMAI_SKROT)
if ($env:SKERIMAI_CEL) {
    $skrot.TargetPath = $env:SKERIMAI_CEL
    $skrot.WorkingDirectory = Split-Path $env:SKERIMAI_CEL
    $skrot.Description = 'SkerimAI - ikona w zasobniku'
    $skrot.Save()
} else {
    $bajty = [System.Text.Encoding]::UTF8.GetBytes($skrot.TargetPath)
    [Console]::OpenStandardOutput().Write($bajty, 0, $bajty.Length)
}
"""


def _skrot_przez_powershell(skrot: Path, cel: Path | None) -> str:
    from .powiadomienie import powershell

    wynik = powershell(_SKRYPT_SKROTU, {"SKERIMAI_SKROT": str(skrot), "SKERIMAI_CEL": str(cel) if cel else ""})
    if wynik.returncode:
        raise OSError(wynik.stderr.decode("oem", "replace").strip()[:300] or f"PowerShell: kod {wynik.returncode}")
    return wynik.stdout.decode("utf-8", "replace").strip()


def cel_skrotu(skrot: Path) -> Path | None:
    """Program, na który wskazuje skrót .lnk; None – skrótu nie ma."""
    if not skrot.is_file():
        return None
    cel = _skrot_przez_powershell(skrot, None)
    return Path(cel) if cel else None


def utworz_skrot(skrot: Path, program: Path) -> None:
    skrot.parent.mkdir(parents=True, exist_ok=True)
    _skrot_przez_powershell(skrot, program)


# ---------------------------------------------------------------- procesy

@dataclass(frozen=True)
class Proces:
    pid: int
    rodzic: int
    nazwa: str


# Aplikacje, które uruchamiają serwer MCP SkerimAI – po nazwie pliku procesu-przodka. Claude Code i aplikacja
# Claude mają ten sam claude.exe. Pośrednicy (powłoki, node, uv) są pomijani przy szukaniu aplikacji.
_APLIKACJE = {"claude.exe": "Claude", "codex.exe": "Codex", "agy.exe": "Antigravity", "antigravity.exe": "Antigravity",
              "cursor.exe": "Cursor", "opencode.exe": "OpenCode"}
_POSREDNICY = frozenset({"cmd.exe", "conhost.exe", "node.exe", "uv.exe", "uvx.exe", "python.exe", "pythonw.exe",
                         "bun.exe", "powershell.exe", "pwsh.exe", "bash.exe", "sh.exe"})
_MAKS_PRZODKOW = 6


def aplikacja_procesu(pid: int, procesy: dict[int, Proces]) -> str:
    """Nazwa aplikacji, która uruchomiła proces: KreionAI, gdy jest wśród przodków (prowadzi silnik Claude Code),
    potem najbliższa znana aplikacja, potem najbliższy przodek niebędący pośrednikiem."""
    przodkowie, biezacy = [], procesy.get(pid)
    while biezacy is not None and len(przodkowie) < _MAKS_PRZODKOW:
        rodzic = procesy.get(biezacy.rodzic)
        if rodzic is None or rodzic.pid in (p.pid for p in przodkowie) or rodzic.pid == pid:
            break
        przodkowie.append(rodzic)
        biezacy = rodzic
    nazwy = [p.nazwa.lower() for p in przodkowie]
    if any("kreion" in n for n in nazwy):
        return "KreionAI"
    if znana := next((_APLIKACJE[n] for n in nazwy if n in _APLIKACJE), None):
        return znana
    inna = next((p.nazwa for p in przodkowie if p.nazwa.lower() not in _POSREDNICY), None)
    return inna.removesuffix(".exe").removesuffix(".EXE") if inna else "nieznany program"


def serwery_mcp(skrypty: Path | None = None, nazwa: str = "skerimai-mcp.exe") -> list[tuple[int, str]]:
    """Działające serwery MCP SkerimAI: (pid, aplikacja, która go uruchomiła). Ze `skrypty` – tylko serwery tej
    kopii (np. zainstalowanej; serwery kopii rozwojowej nie blokują jej aktualizacji). Ścieżki, której nie da się
    odczytać, nie wyklucza – lepiej pokazać za dużo niż przepuścić serwer, który zablokuje instalację."""
    procesy = {p.pid: p for p in lista_procesow()}
    wynik = []
    for proces in procesy.values():
        if proces.nazwa.lower() != nazwa.lower():
            continue
        if skrypty is not None:
            sciezka = sciezka_procesu(proces.pid)
            if sciezka is not None and not _w_katalogu(sciezka, skrypty):
                continue
        wynik.append((proces.pid, aplikacja_procesu(proces.pid, procesy)))
    return sorted(wynik)


def _w_katalogu(plik: Path, katalog: Path) -> bool:
    try:
        return os.path.normcase(str(plik.resolve().parent)) == os.path.normcase(str(katalog.resolve()))
    except OSError:
        return True


def opis_aplikacji(serwery: list[tuple[int, str]]) -> str:
    """„Claude (2), Antigravity” – kolejność od największej liczby serwerów."""
    ile = Counter(aplikacja for _, aplikacja in serwery)
    return ", ".join(f"{a} ({n})" if n > 1 else a for a, n in sorted(ile.items(), key=lambda x: (-x[1], x[0])))


def sciezka_procesu(pid: int) -> Path | None:
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    uchwyt = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not uchwyt:
        return None
    try:
        bufor, dlugosc = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
        if not kernel32.QueryFullProcessImageNameW(uchwyt, 0, bufor, ctypes.byref(dlugosc)):
            return None
        return Path(bufor.value)
    finally:
        kernel32.CloseHandle(uchwyt)


def zatrzymaj_procesy(pidy: list[int]) -> int:
    """TerminateProcess – serwer MCP nie ma czego zapisywać (archiwum zapisuje archiwizacja, nie serwer).
    Zwraca, ile procesów zatrzymano."""
    if os.name != "nt":
        return 0
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    zatrzymane = 0
    for pid in pidy:
        uchwyt = kernel32.OpenProcess(0x0001 | 0x00100000, False, pid)  # PROCESS_TERMINATE | SYNCHRONIZE
        if not uchwyt:
            continue
        try:
            if kernel32.TerminateProcess(uchwyt, 1):
                kernel32.WaitForSingleObject(uchwyt, 5000)
                zatrzymane += 1
        finally:
            kernel32.CloseHandle(uchwyt)
    return zatrzymane


def liczba_procesow(nazwa: str) -> int:
    """Ile działa procesów o tej nazwie pliku, np. skerimai-mcp.exe – jeden na otwartą sesję Claude Code lub Codex."""
    return sum(p.nazwa.lower() == nazwa.lower() for p in lista_procesow())


def lista_procesow() -> list[Proces]:
    """Wszystkie procesy (pid, rodzic, nazwa pliku) z migawki Toolhelp – bez uprawnień administratora."""
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes

    class Wpis(ctypes.Structure):  # PROCESSENTRY32W
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.Process32FirstW.argtypes = kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Wpis)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    migawka = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if migawka in (None, wintypes.HANDLE(-1).value):
        return []
    try:
        wpis = Wpis(dwSize=ctypes.sizeof(Wpis))
        procesy, jest = [], kernel32.Process32FirstW(migawka, ctypes.byref(wpis))
        while jest:
            procesy.append(Proces(wpis.th32ProcessID, wpis.th32ParentProcessID, wpis.szExeFile))
            jest = kernel32.Process32NextW(migawka, ctypes.byref(wpis))
        return procesy
    finally:
        kernel32.CloseHandle(migawka)


def zatrzymaj_serwery_mcp(skrypty: Path) -> str:
    """Zatrzymuje serwery MCP kopii w `skrypty` (przed jej aktualizacją). Zwraca opis aplikacji, z których były,
    np. „Claude (2), Antigravity”; pusty – nie było czego zatrzymać."""
    serwery = serwery_mcp(skrypty)
    zatrzymaj_procesy([pid for pid, _ in serwery])
    return opis_aplikacji(serwery)
