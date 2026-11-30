"""Testes TDD — seletor de programas instalados (`backend/unpackers/installed_programs.py`).

Enumera os programas instalados (registro do Windows) e os pre-classifica
(electron/.NET/Java/native/python_frozen), para a UI listar e o usuario escolher
qual fazer Engenharia Reversa. Determinismo TOTAL: o acesso ao registro e
isolado num seam (`_read_registry_entries`) patchavel por monkeypatch — os
testes exercitam filtro/dedup/classificacao SEM registro real; a classificacao
rapida (`_quick_kind`) e testada com diretorios temporarios reais.

>>> ESTADO: implementacao sob autorizacao do usuario ("Sim, completo").
`importorskip` mantem a suite verde ate o modulo nascer. Estilo AAA, PT-BR.
"""
from __future__ import annotations

from pathlib import Path

import pytest

ip = pytest.importorskip(
    "backend.unpackers.installed_programs",
    reason="seletor de programas instalados ainda nao implementado",
)


@pytest.fixture(autouse=True)
def _no_real_appx(monkeypatch):
    """Por padrao NENHUM teste dispara o subprocess REAL de Get-AppxPackage
    (determinismo + sem PowerShell na CI). Os testes de AppX sobrescrevem."""
    monkeypatch.setattr(ip, "_read_appx_packages", lambda: [], raising=False)


def _raw(name, **kw) -> dict:
    """Monta uma entrada CRUA de registro (como `_read_registry_entries` devolve)."""
    return {
        "DisplayName": name,
        "DisplayVersion": kw.get("version", ""),
        "Publisher": kw.get("publisher", ""),
        "InstallLocation": kw.get("install_location", ""),
        "DisplayIcon": kw.get("display_icon", ""),
        "SystemComponent": kw.get("system_component"),
        "ReleaseType": kw.get("release_type", ""),
        "ParentKeyName": kw.get("parent", ""),
        "source_hive": kw.get("hive", "HKLM"),
    }


# ---------------------------------------------------------------------
# Degradacao graciosa (SO sem winreg) + parsing basico
# ---------------------------------------------------------------------

def test_dado_winreg_indisponivel_quando_lista_entao_vazia(monkeypatch):
    monkeypatch.setattr(ip, "is_supported", lambda: False)
    assert ip.list_installed_programs() == []


def test_dado_entrada_basica_quando_lista_entao_parseia_campos(monkeypatch, tmp_path):
    inst = tmp_path / "Foo"
    inst.mkdir()
    monkeypatch.setattr(ip, "is_supported", lambda: True)
    monkeypatch.setattr(ip, "_read_registry_entries", lambda: [
        _raw("Foo App", version="1.2.3", publisher="FooCorp", install_location=str(inst)),
    ])

    progs = ip.list_installed_programs()

    assert len(progs) == 1
    p = progs[0]
    assert p["name"] == "Foo App"
    assert p["version"] == "1.2.3"
    assert p["publisher"] == "FooCorp"
    assert Path(p["install_location"]) == inst
    assert "kind" in p


# ---------------------------------------------------------------------
# Filtros (ruido de updates/components) + dedup
# ---------------------------------------------------------------------

def test_dado_sem_nome_ou_system_component_quando_lista_entao_pula(monkeypatch):
    monkeypatch.setattr(ip, "is_supported", lambda: True)
    monkeypatch.setattr(ip, "_read_registry_entries", lambda: [
        _raw("", install_location="x"),                          # sem DisplayName -> pula
        _raw("Componente", system_component=1, install_location="x"),  # system component -> pula
        _raw("App Real", install_location="x"),
    ])

    nomes = [p["name"] for p in ip.list_installed_programs()]
    assert nomes == ["App Real"]


def test_dado_updates_e_duplicatas_quando_lista_entao_filtra_e_dedup(monkeypatch):
    monkeypatch.setattr(ip, "is_supported", lambda: True)
    monkeypatch.setattr(ip, "_read_registry_entries", lambda: [
        _raw("App", version="1.0", install_location="x"),
        _raw("App", version="1.0", install_location="x"),          # duplicata exata -> dedup
        _raw("Security Update for App (KB123)", release_type="Update", install_location="x"),
    ])

    nomes = [p["name"] for p in ip.list_installed_programs()]
    assert nomes.count("App") == 1, "duplicata nome+versao deveria ser deduplicada"
    assert not any("Update" in n for n in nomes), "update nao deveria entrar na lista"


def test_dado_entrada_que_levanta_quando_lista_entao_pula_sem_derrubar(monkeypatch):
    class Boom(dict):
        def get(self, k, default=None):
            if k == "DisplayName":
                raise RuntimeError("registro corrompido")
            return super().get(k, default)

    monkeypatch.setattr(ip, "is_supported", lambda: True)
    monkeypatch.setattr(ip, "_read_registry_entries",
                        lambda: [Boom(), _raw("OK", install_location="x")])

    # Fail-safe: a entrada problematica e pulada, a lista nao levanta.
    nomes = [p["name"] for p in ip.list_installed_programs()]
    assert nomes == ["OK"]


# ---------------------------------------------------------------------
# install_location derivada do DisplayIcon quando InstallLocation vazio
# ---------------------------------------------------------------------

def test_dado_install_location_nao_string_quando_lista_entao_entrada_nao_some(monkeypatch):
    # REG_DWORD/REG_BINARY em entrada corrompida: NAO pode levantar e fazer a
    # entrada sumir silenciosamente (review 2026-06-11). isinstance trata o tipo.
    monkeypatch.setattr(ip, "is_supported", lambda: True)
    monkeypatch.setattr(ip, "_read_registry_entries", lambda: [
        {"DisplayName": "AppCorrompido", "DisplayVersion": "1.0", "Publisher": "Z",
         "InstallLocation": 1, "DisplayIcon": None, "SystemComponent": None,
         "ReleaseType": "", "ParentKeyName": "", "source_hive": "HKLM"},
    ])
    progs = ip.list_installed_programs()
    assert [p["name"] for p in progs] == ["AppCorrompido"]
    assert progs[0]["install_location"] == ""  # DWORD nao e caminho -> vazio honesto


def test_icon_path_entre_aspas_com_virgula():
    # DisplayIcon com caminho ENTRE ASPAS contendo virgula nao pode ser truncado.
    assert ip._icon_path('"C:\\Program Files\\App, Inc\\app.exe",0') == \
        "C:\\Program Files\\App, Inc\\app.exe"
    # Sem aspas: corta no indice do icone (apos a virgula).
    assert ip._icon_path("C:\\App\\app.exe,0") == "C:\\App\\app.exe"


def test_quick_kind_dotnet_em_subpasta(tmp_path):
    d = tmp_path / "NetSub"
    (d / "bin").mkdir(parents=True)
    (d / "bin" / "App.dll").write_bytes(b"MZ")
    (d / "bin" / "App.runtimeconfig.json").write_text("{}", encoding="utf-8")
    assert ip._quick_kind(str(d)) == "dotnet"


def test_quick_kind_java_em_subpasta(tmp_path):
    d = tmp_path / "JavaSub"
    (d / "lib").mkdir(parents=True)
    (d / "lib" / "app.jar").write_bytes(b"PK\x03\x04")
    assert ip._quick_kind(str(d)) == "java"


def test_quick_kind_cx_freeze_lib_library(tmp_path):
    d = tmp_path / "CxApp"
    (d / "lib").mkdir(parents=True)
    (d / "lib" / "library.zip").write_bytes(b"PK\x03\x04")
    assert ip._quick_kind(str(d)) == "python_frozen"


def test_dado_install_location_vazio_quando_tem_display_icon_entao_deriva_pasta(monkeypatch, tmp_path):
    inst = tmp_path / "Bar"
    inst.mkdir()
    exe = inst / "bar.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(ip, "is_supported", lambda: True)
    monkeypatch.setattr(ip, "_read_registry_entries", lambda: [
        _raw("Bar", install_location="", display_icon=f"{exe},0"),
    ])

    progs = ip.list_installed_programs()
    assert len(progs) == 1
    assert Path(progs[0]["install_location"]) == inst


# ---------------------------------------------------------------------
# _quick_kind — classificacao rapida (top-level), espelha markers do classifier
# ---------------------------------------------------------------------

def test_quick_kind_electron(tmp_path):
    d = tmp_path / "ElectronApp"
    (d / "resources").mkdir(parents=True)
    (d / "resources" / "app.asar").write_bytes(b"x")
    assert ip._quick_kind(str(d)) == "electron"


def test_quick_kind_dotnet(tmp_path):
    d = tmp_path / "NetApp"
    d.mkdir()
    (d / "App.dll").write_bytes(b"MZ")
    (d / "App.runtimeconfig.json").write_text("{}", encoding="utf-8")
    assert ip._quick_kind(str(d)) == "dotnet"


def test_quick_kind_java(tmp_path):
    d = tmp_path / "JavaApp"
    d.mkdir()
    (d / "app.jar").write_bytes(b"PK\x03\x04")
    assert ip._quick_kind(str(d)) == "java"


def test_quick_kind_python_frozen(tmp_path):
    d = tmp_path / "PyApp"
    d.mkdir()
    (d / "base_library.zip").write_bytes(b"PK\x03\x04")
    assert ip._quick_kind(str(d)) == "python_frozen"


def test_quick_kind_native(tmp_path):
    d = tmp_path / "NativeApp"
    d.mkdir()
    (d / "game.exe").write_bytes(b"MZ")
    (d / "engine.dll").write_bytes(b"MZ")
    assert ip._quick_kind(str(d)) == "native"


def test_quick_kind_native_binario_em_subpasta(tmp_path):
    # Layout Adobe-like: launcher numa subpasta, nada no top-level.
    d = tmp_path / "AcrobatLike"
    (d / "Acrobat").mkdir(parents=True)
    (d / "Acrobat" / "Acrobat.exe").write_bytes(b"MZ")
    assert ip._quick_kind(str(d)) == "native"


def test_quick_kind_desconhecido_pasta_sem_binario(tmp_path):
    # Sem marcador, sem .exe/.dll no top-level nem em subpastas -> desconhecido
    # (NUNCA "source", que confundiria — programa instalado nao e codigo-fonte).
    d = tmp_path / "SoDocs"
    (d / "docs").mkdir(parents=True)
    (d / "docs" / "leiame.txt").write_text("oi", encoding="utf-8")
    assert ip._quick_kind(str(d)) == "desconhecido"


def test_quick_kind_desconhecido_sem_pasta(tmp_path):
    assert ip._quick_kind(str(tmp_path / "naoexiste")) == "desconhecido"
    assert ip._quick_kind("") == "desconhecido"


def test_quick_kind_electron_store_layout(tmp_path):
    # Layout Store/MSIX: o app Electron real fica em `app/` (ex.: Claude:
    # app/resources/app.asar). Deve classificar electron, nao native.
    d = tmp_path / "StoreApp"
    (d / "app" / "resources").mkdir(parents=True)
    (d / "app" / "resources" / "app.asar").write_bytes(b"x")
    (d / "app" / "Claude.exe").write_bytes(b"MZ")
    assert ip._quick_kind(str(d)) == "electron"


# ---------------------------------------------------------------------
# Apps MSIX/Store (Get-AppxPackage) — Claude e cia. nao ficam no registro
# ---------------------------------------------------------------------

def test_dado_appx_quando_lista_entao_mescla_com_marca_store(monkeypatch):
    monkeypatch.setattr(ip, "is_supported", lambda: True)
    monkeypatch.setattr(ip, "_read_registry_entries", lambda: [
        _raw("App Registro", version="1.0", install_location="x"),
    ])
    monkeypatch.setattr(ip, "_read_appx_packages", lambda: [
        {"DisplayName": "Claude", "DisplayVersion": "1.1", "Publisher": "Anthropic",
         "InstallLocation": "C:/WindowsApps/Claude", "DisplayIcon": None,
         "SystemComponent": None, "ReleaseType": "", "ParentKeyName": "",
         "source_hive": "AppX"},
    ])
    by_name = {p["name"]: p for p in ip.list_installed_programs()}
    assert by_name["App Registro"]["source"] == "registry"
    assert by_name["Claude"]["source"] == "store"
    assert by_name["Claude"]["publisher"] == "Anthropic"


def test_dado_appx_falha_quando_lista_entao_registro_segue(monkeypatch):
    # Get-AppxPackage indisponivel/erro -> [] sem derrubar; registro continua.
    monkeypatch.setattr(ip, "is_supported", lambda: True)
    monkeypatch.setattr(ip, "_read_registry_entries", lambda: [_raw("Reg", install_location="x")])

    def _boom():
        raise RuntimeError("powershell ausente")
    monkeypatch.setattr(ip, "_read_appx_packages", _boom)

    assert [p["name"] for p in ip.list_installed_programs()] == ["Reg"]


def test_quick_kind_electron_vence_dotnet_em_colisao(tmp_path):
    # App Electron real costuma ter .dll/.exe junto do asar — electron deve vencer.
    d = tmp_path / "App"
    (d / "resources").mkdir(parents=True)
    (d / "resources" / "app.asar").write_bytes(b"x")
    (d / "App.dll").write_bytes(b"MZ")
    assert ip._quick_kind(str(d)) == "electron"


# ---------------------------------------------------------------------
# Endpoint GET /api/reversa/installed_programs
# ---------------------------------------------------------------------

def test_endpoint_installed_programs(monkeypatch):
    from fastapi.testclient import TestClient
    import backend.unpackers.installed_programs as ipmod
    from backend.app import app

    # is_supported() faz `import winreg` (False fora do Windows) — mockamos para
    # determinismo cross-platform (o endpoint o chama de verdade).
    monkeypatch.setattr(ipmod, "is_supported", lambda: True)
    monkeypatch.setattr(ipmod, "list_installed_programs", lambda: [
        {"name": "Foo", "publisher": "X", "version": "1.0",
         "install_location": "C:/Foo", "kind": "electron", "source_hive": "HKLM"},
        {"name": "Bar", "publisher": "Y", "version": "2.0",
         "install_location": "C:/Bar", "kind": "native", "source_hive": "HKLM"},
    ])

    client = TestClient(app)
    r = client.get("/api/reversa/installed_programs")
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 2
    assert body["supported"] is True
    assert {p["name"] for p in body["programs"]} == {"Foo", "Bar"}

    # filtro ?kind
    r2 = client.get("/api/reversa/installed_programs?kind=electron")
    assert r2.status_code == 200
    nomes = [p["name"] for p in r2.json()["programs"]]
    assert nomes == ["Foo"]
