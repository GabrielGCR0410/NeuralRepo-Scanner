"""Regressão ETAPA 3 (unpackers) — `installed_programs` (seletor de programas).

unpackers-core#10: `_read_appx_packages` rodava `subprocess.run(text=True)` sem
encoding -> decodificava com a code page do locale (cp1252; ou UTF-8 no modo
UTF-8), mas o PowerShell 5.1 escreve a saída redirecionada na code page OEM
(cp850 no PT-BR). Um único app da Store com 'ü'/'É' (bytes 0x81/0x90, indefinidos
em cp1252) matava a thread leitora -> stdout None -> TODOS os apps da Store
sumiam do seletor, sem log.

unpackers-core#11: `_derive_install_location` usava às cegas a pasta do
`DisplayIcon` — todo jogo da Steam registra o ícone em
`Steam\\steam\\games\\<sha>.ico` (cache COMPARTILHADO só de ícones), então o botão
"Fazer Eng. Reversa" escaneava essa pasta — e devolvia um `InstallLocation` que
é o caminho do .exe (Google Drive) como se fosse pasta.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from backend.unpackers import installed_programs as ip

# Dois "pacotes" literais no lugar do Get-AppxPackage real (determinístico).
_PACOTES_PS = (
    "@([pscustomobject]@{Name='Contoso.App'; Version='1.0.0.0'; "
    "InstallLocation='C:\\Program Files\\WindowsApps\\Contoso'; PublisherDisplayName='Contoso'}, "
    "[pscustomobject]@{Name='Muller.Ferramentas'; Version='2.0'; "
    "InstallLocation='C:\\Apps\\Müller Ferramentas'; "
    "PublisherDisplayName='Müller ÉD Itaú Econômica'})"
)


@pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell") is None,
    reason="PowerShell 5.1 (Windows) indisponível",
)
def test_appx_com_acentos_da_code_page_oem_nao_esvazia_a_lista(monkeypatch):
    # PowerShell REAL; só a origem dos pacotes é trocada por objetos literais.
    run_real = subprocess.run

    def _run_com_pacotes_fixos(cmd, *args, **kwargs):
        script = cmd[-1]
        assert "Get-AppxPackage" in script
        cmd = list(cmd[:-1]) + [script.replace("Get-AppxPackage", _PACOTES_PS, 1)]
        return run_real(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _run_com_pacotes_fixos)

    entradas = ip._read_appx_packages()

    por_nome = {e["DisplayName"]: e for e in entradas}
    assert set(por_nome) == {"Contoso.App", "Muller.Ferramentas"}
    assert por_nome["Muller.Ferramentas"]["Publisher"] == "Müller ÉD Itaú Econômica"
    assert por_nome["Muller.Ferramentas"]["InstallLocation"] == "C:\\Apps\\Müller Ferramentas"
    assert all(e["source_hive"] == "AppX" for e in entradas)


def test_saida_nao_utf8_nao_derruba_os_demais_pacotes(monkeypatch):
    # Byte inválido em UTF-8 (0x81) num pacote: os outros continuam na lista.
    bruto = (
        b'\xef\xbb\xbf[{"Name":"A\xc3\xa7\xc3\xa3o.App","Version":"1.0",'
        b'"InstallLocation":"C:\\\\X","PublisherDisplayName":"Ita\xc3\xba"},'
        b'{"Name":"Bad\x81","Version":"2","InstallLocation":"","PublisherDisplayName":"x"}]'
    )

    def _fake_run(cmd, *args, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout=bruto, stderr=b"")

    monkeypatch.setattr(subprocess, "run", _fake_run)

    entradas = ip._read_appx_packages()

    nomes = [e["DisplayName"] for e in entradas]
    assert len(nomes) == 2
    assert nomes[0] == "Ação.App"
    assert entradas[0]["Publisher"] == "Itaú"


# ---------------------------------------------------------------------
# unpackers-core#11 — pasta de instalação derivada do registro
# ---------------------------------------------------------------------

def _entrada(nome: str, *, install_location="", display_icon="") -> dict:
    return {
        "DisplayName": nome, "DisplayVersion": "1.0", "Publisher": "X",
        "InstallLocation": install_location, "DisplayIcon": display_icon,
        "SystemComponent": None, "ReleaseType": "", "ParentKeyName": "",
        "source_hive": "HKLM",
    }


def _listar(monkeypatch, entradas: list[dict]) -> dict[str, dict]:
    monkeypatch.setattr(ip, "is_supported", lambda: True)
    monkeypatch.setattr(ip, "_read_registry_entries", lambda: entradas)
    monkeypatch.setattr(ip, "_read_appx_packages", lambda: [])
    return {p["name"]: p for p in ip.list_installed_programs()}


def test_jogos_steam_nao_apontam_para_o_cache_de_icones(monkeypatch, tmp_path: Path):
    games = tmp_path / "Program Files (x86)" / "Steam" / "steam" / "games"
    games.mkdir(parents=True)
    for i in range(5):
        (games / f"{i:02x}d96ad0c1.ico").write_bytes(b"\x00\x00\x01\x00")
    (games / "appcache.vdf").write_bytes(b"vdf")
    entradas = [
        _entrada(f"Jogo {i} ™", display_icon=str(games / f"{i:02x}d96ad0c1.ico"))
        for i in range(5)
    ]

    progs = _listar(monkeypatch, entradas)

    assert len(progs) == 5
    for p in progs.values():
        assert p["install_location"] == ""       # botão desabilitado (honesto)
        assert p["kind"] == "desconhecido"


def test_install_location_que_e_o_exe_vira_a_pasta_do_exe(monkeypatch, tmp_path: Path):
    pasta = tmp_path / "Google" / "Drive File Stream" / "131.0.2.0"
    pasta.mkdir(parents=True)
    exe = pasta / "GoogleDriveFS.exe"
    exe.write_bytes(b"MZ")

    progs = _listar(monkeypatch, [_entrada("Google Drive", install_location=f'"{exe}"')])

    assert Path(progs["Google Drive"]["install_location"]) == pasta
    assert progs["Google Drive"]["kind"] == "native"


def test_ico_solto_na_pasta_real_do_programa_continua_valendo(monkeypatch, tmp_path: Path):
    pasta = tmp_path / "Meu Programa ção"
    pasta.mkdir()
    (pasta / "app.exe").write_bytes(b"MZ")
    (pasta / "app.ico").write_bytes(b"\x00\x00\x01\x00")

    progs = _listar(monkeypatch, [_entrada("Meu Programa", display_icon=str(pasta / "app.ico"))])

    assert Path(progs["Meu Programa"]["install_location"]) == pasta


def test_install_location_de_pasta_continua_igual(monkeypatch, tmp_path: Path):
    pasta = tmp_path / "Apps [x64]" / "Foo"
    pasta.mkdir(parents=True)

    # Separador final como o registro grava (`\` no Windows); no POSIX a barra
    # invertida é caractere comum, então o equivalente é `/`.
    progs = _listar(monkeypatch, [_entrada("Foo", install_location=str(pasta) + os.sep)])

    assert Path(progs["Foo"]["install_location"]) == pasta
