"""Numer wersji podawany przez serwer MCP (`stan_archiwum`, `initialize`) jest numerem wydania."""

import tomllib
from pathlib import Path

import skerimai


def test_wersja_pakietu_taka_jak_w_pyproject():
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    assert skerimai.__version__ == tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
