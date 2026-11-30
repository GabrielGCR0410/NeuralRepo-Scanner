"""Regressão ETAPA 4 (unpackers) — `installed_programs` (seletor de programas).

unpackers-core#14: a review 2026-06-11 pôs guards `isinstance` em
`InstallLocation`/`DisplayIcon` para que valores de registro NÃO-string não
fizessem a entrada sumir — mas `DisplayName` (em `_should_skip`),
`DisplayVersion`, `Publisher` (e `ReleaseType`) ainda chamavam `.strip()` direto.
Um `DisplayVersion` REG_DWORD (int) ou um `Publisher` REG_MULTI_SZ (list)
levantava AttributeError e o `except` por entrada DESCARTAVA o programa sem log.
O esperado é coagir o valor (int -> str, lista -> itens unidos, binário -> vazio).
"""
from __future__ import annotations

import pytest

from backend.unpackers import installed_programs as ip


@pytest.fixture(autouse=True)
def _registro_sintetico(monkeypatch):
    """Sem registro real nem Get-AppxPackage: só as entradas sintéticas do teste."""
    monkeypatch.setattr(ip, "is_supported", lambda: True)
    monkeypatch.setattr(ip, "_read_appx_packages", lambda: [])


def _raw(nome, **kw) -> dict:
    base = {
        "DisplayName": nome, "DisplayVersion": "1.0", "Publisher": "ACME",
        "InstallLocation": "", "DisplayIcon": None, "SystemComponent": None,
        "ReleaseType": "", "ParentKeyName": "", "source_hive": "HKLM",
    }
    base.update(kw)
    return base


def _listar(monkeypatch, entradas: list[dict]) -> dict[str, dict]:
    monkeypatch.setattr(ip, "_read_registry_entries", lambda: entradas)
    return {p["name"]: p for p in ip.list_installed_programs()}


def test_display_version_dword_nao_some_da_lista(monkeypatch):
    progs = _listar(monkeypatch, [
        _raw("App Normal"),
        _raw("App Versao DWORD", DisplayVersion=5),
    ])

    assert set(progs) == {"App Normal", "App Versao DWORD"}
    assert progs["App Versao DWORD"]["version"] == "5"


def test_publisher_multi_sz_nao_some_da_lista(monkeypatch):
    progs = _listar(monkeypatch, [_raw("App Publisher MultiSZ", Publisher=["ACME", "Inc"])])

    assert list(progs) == ["App Publisher MultiSZ"]
    assert progs["App Publisher MultiSZ"]["publisher"] == "ACME Inc"


def test_display_name_nao_string_e_coagido(monkeypatch):
    progs = _listar(monkeypatch, [
        _raw(12345),
        _raw(["Suite", "Contoso"]),
    ])

    assert set(progs) == {"12345", "Suite Contoso"}


def test_release_type_dword_nao_derruba_a_entrada(monkeypatch):
    progs = _listar(monkeypatch, [_raw("App ReleaseType DWORD", ReleaseType=2)])

    assert list(progs) == ["App ReleaseType DWORD"]


def test_valores_binarios_viram_vazio_sem_derrubar(monkeypatch):
    # REG_BINARY (bytes) não é texto: versão/publisher vazios; nome binário -> sem
    # nome legível -> pulado pelo filtro (mesma regra de DisplayName ausente).
    progs = _listar(monkeypatch, [
        _raw("App Binario", DisplayVersion=b"\x01\x02", Publisher=b"\x00"),
        _raw(b"\x41\x42"),
    ])

    assert list(progs) == ["App Binario"]
    assert progs["App Binario"]["version"] == ""
    assert progs["App Binario"]["publisher"] == ""


def test_update_com_nome_em_lista_continua_filtrado(monkeypatch):
    # A coerção não pode furar o filtro de atualizações/patches.
    progs = _listar(monkeypatch, [
        _raw(["Update for", "Contoso"]),
        _raw("Contoso Hotfix", ReleaseType=["Hotfix"]),
        _raw("Contoso"),
    ])

    assert list(progs) == ["Contoso"]
