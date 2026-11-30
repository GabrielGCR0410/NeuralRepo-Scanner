"""Testes TDD — `backend/unpackers/decompilers/dotnet_decompiler.py` (v2).

Descompila binario gerenciado .NET (IL -> C#) via `ilspycmd`, e o roteamento
correspondente em `route_local_target` (kind=dotnet -> descompila -> pipeline; se
indisponivel/falha -> Inventario honesto, degradacao graciosa air-gapped).

>>> ESTADO: implementacao NAO existe ainda. `pytest.importorskip` mantem a suite
verde ate a codificacao. Quando os modulos forem criados, estes testes ficam
VERMELHOS e guiam o dev (TDD). Codificacao so sob autorizacao explicita.

Determinismo: sem `ilspycmd` real — `run_external_tool`/`which_tool` e o pipeline
sao mockados. O `decompile` recupera contagem varrendo `out_dir`, entao os testes
pre-criam os `.cs` que a ferramenta "emitiria". Estilo AAA, PT-BR.

Seam de roteamento (v2-S5): o router deve chamar `dotnet_decompiler.is_available()`
e `.decompile(...)` por ATRIBUTO de modulo (patchavel), como ja faz com
`survey_local_directory` — e isso que estes testes exercitam.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

external_tool = pytest.importorskip(
    "backend.unpackers.decompilers.external_tool",
    reason="v2 — external_tool ainda nao implementado",
)
dotnet = pytest.importorskip(
    "backend.unpackers.decompilers.dotnet_decompiler",
    reason="v2 — dotnet_decompiler ainda nao implementado (codificacao sob autorizacao)",
)


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------

def _ok_tool_result():
    """ToolResult de sucesso (ferramenta rodou e saiu 0)."""
    return external_tool.ToolResult(
        ok=True, stdout="", stderr="", returncode=0, timed_out=False, error=""
    )


def _make_dotnet_dir(tmp_path: Path) -> Path:
    """Pasta com marcador .NET gerenciado (App.dll + *.runtimeconfig.json)."""
    d = tmp_path / "AppNet"
    d.mkdir()
    (d / "App.dll").write_bytes(b"MZ\x00\x00managed-assembly")
    (d / "App.runtimeconfig.json").write_text('{"runtimeOptions":{}}', encoding="utf-8")
    return d


def _survey_dotnet() -> dict:
    return {
        "project_type": "", "total_files": 2, "binary_count": 1,
        "binaries_detected": [{"name": "App.dll", "path": "App.dll"}],
        "configs": [], "assets": {}, "code_files_by_lang": {},
    }


def _fake_orch(tmp_path: Path, *, pipeline_result: dict) -> MagicMock:
    orch = MagicMock()
    orch.workspace_dir = tmp_path / "ws"
    orch.sdd_base = tmp_path / "sdd"
    orch.workspace_dir.mkdir(parents=True, exist_ok=True)
    orch.sdd_base.mkdir(parents=True, exist_ok=True)
    orch.execute_full_pipeline = MagicMock(return_value=pipeline_result)
    return orch


# ---------------------------------------------------------------------
# is_available — degradacao graciosa air-gapped
# ---------------------------------------------------------------------

def test_dado_ilspycmd_no_path_quando_is_available_entao_true(monkeypatch):
    monkeypatch.setattr(dotnet, "which_tool", lambda *a, **k: "/usr/bin/ilspycmd")
    assert dotnet.is_available() is True


def test_dado_ilspycmd_ausente_quando_is_available_entao_false(monkeypatch):
    monkeypatch.setattr(dotnet, "which_tool", lambda *a, **k: None)
    assert dotnet.is_available() is False


def test_dado_ferramenta_ausente_quando_decompila_entao_result_ok_false_sem_levantar(monkeypatch, tmp_path):
    # Arrange — ilspycmd indisponivel: decompile NAO levanta, devolve ok=False.
    monkeypatch.setattr(dotnet, "which_tool", lambda *a, **k: None)
    out = tmp_path / "out"

    # Act
    res = dotnet.decompile(_make_dotnet_dir(tmp_path), out, timeout=30)

    # Assert
    assert res.ok is False
    assert res.files_recovered == 0


# ---------------------------------------------------------------------
# Comando — ilspycmd com o assembly e o out_dir (sem shell, via run_external_tool)
# ---------------------------------------------------------------------

def test_dado_assembly_quando_decompila_entao_comando_contem_ilspycmd_e_out_dir(monkeypatch, tmp_path):
    # Arrange
    monkeypatch.setattr(dotnet, "which_tool", lambda *a, **k: "/usr/bin/ilspycmd")
    chamada = {}

    def _fake_run(cmd, **kwargs):
        chamada["cmd"] = cmd
        chamada["kwargs"] = kwargs
        return _ok_tool_result()

    monkeypatch.setattr(dotnet, "run_external_tool", _fake_run)
    out = tmp_path / "out"

    # Act
    dotnet.decompile(_make_dotnet_dir(tmp_path), out, timeout=30)

    # Assert — comando e LISTA, referencia o ilspycmd e o diretorio de saida.
    cmd = chamada["cmd"]
    assert isinstance(cmd, list)
    assert any("ilspycmd" in str(x) for x in cmd)
    assert any(str(out) in str(x) for x in cmd)


# ---------------------------------------------------------------------
# Sucesso — conta os .cs emitidos
# ---------------------------------------------------------------------

def test_dado_descompilacao_ok_quando_emite_cs_entao_files_recovered_conta(monkeypatch, tmp_path):
    # Arrange — a ferramenta "emite" 2 .cs no out_dir.
    monkeypatch.setattr(dotnet, "which_tool", lambda *a, **k: "/usr/bin/ilspycmd")
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        out.mkdir(parents=True, exist_ok=True)
        (out / "Program.cs").write_text("class Program {}", encoding="utf-8")
        (out / "Service.cs").write_text("class Service {}", encoding="utf-8")
        return _ok_tool_result()

    monkeypatch.setattr(dotnet, "run_external_tool", _fake_run)

    # Act
    res = dotnet.decompile(_make_dotnet_dir(tmp_path), out, timeout=30)

    # Assert
    assert res.ok is True
    assert res.files_recovered == 2


def test_dado_descompilacao_sem_arquivos_quando_decompila_entao_ok_false(monkeypatch, tmp_path):
    # Arrange — ferramenta sai 0 mas nao emite nada util -> trata como falha.
    monkeypatch.setattr(dotnet, "which_tool", lambda *a, **k: "/usr/bin/ilspycmd")
    out = tmp_path / "out"
    monkeypatch.setattr(dotnet, "run_external_tool", lambda *a, **k: (out.mkdir(parents=True, exist_ok=True), _ok_tool_result())[1])

    res = dotnet.decompile(_make_dotnet_dir(tmp_path), out, timeout=30)

    assert res.ok is False
    assert res.files_recovered == 0


# ---------------------------------------------------------------------
# Roteamento (v2-S5) — kind=dotnet
# ---------------------------------------------------------------------

def test_dado_kind_dotnet_com_descompilador_ok_quando_roteia_entao_pipeline_na_fonte(monkeypatch, tmp_path):
    # Arrange — descompilador disponivel e bem-sucedido (emite 1 .cs num out_dir).
    from backend.unpackers.router import route_local_target

    d = _make_dotnet_dir(tmp_path)
    out = tmp_path / "ws" / "decomp_saida"
    out.mkdir(parents=True)
    (out / "Program.cs").write_text("class Program {}", encoding="utf-8")

    monkeypatch.setattr(dotnet, "is_available", lambda: True)
    monkeypatch.setattr(dotnet, "decompile", lambda *a, **k: external_tool.DecompileResult(
        ok=True, out_dir=out, files_recovered=1, tool="ilspycmd",
        tool_version="9.0", partial=False, error=""))
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    # Act
    result, token = route_local_target(str(d), _survey_dotnet(), orch, "completo")

    # Assert — pipeline rodou sobre a FONTE recuperada, com override=token.
    orch.execute_full_pipeline.assert_called_once()
    _, kwargs = orch.execute_full_pipeline.call_args
    assert Path(kwargs["local_path"]) == out
    assert kwargs["repo_name_override"] == token
    assert result["program_kind"] == "dotnet"


def test_dado_kind_dotnet_com_descompilador_indisponivel_quando_roteia_entao_inventario(monkeypatch, tmp_path):
    # Arrange — ilspycmd ausente: cai para o Inventario (degradacao graciosa),
    # SEM chamar o pipeline. Preserva o comportamento honesto da v1.
    from backend.unpackers.router import route_local_target

    d = _make_dotnet_dir(tmp_path)
    monkeypatch.setattr(dotnet, "is_available", lambda: False)
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    # Act
    result, token = route_local_target(str(d), _survey_dotnet(), orch, "completo")

    # Assert
    orch.execute_full_pipeline.assert_not_called()
    assert result["status"] == "Inventario"
    assert result["program_kind"] == "dotnet"


def test_dado_kind_dotnet_descompilado_mas_blueprint_vazio_quando_roteia_entao_inventario(monkeypatch, tmp_path):
    # Arrange — descompila OK mas o pipeline gera Blueprint vazio (codigo gerado
    # ilegivel) -> fallback para Inventario, nunca "Falha" crua (igual Electron).
    from backend.unpackers.router import route_local_target

    d = _make_dotnet_dir(tmp_path)
    out = tmp_path / "ws" / "decomp_x"
    out.mkdir(parents=True)
    (out / "A.cs").write_text("class A {}", encoding="utf-8")
    monkeypatch.setattr(dotnet, "is_available", lambda: True)
    monkeypatch.setattr(dotnet, "decompile", lambda *a, **k: external_tool.DecompileResult(
        ok=True, out_dir=out, files_recovered=1, tool="ilspycmd",
        tool_version="9.0", partial=False, error=""))
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Falha", "blueprint_ok": False})

    # Act
    result, token = route_local_target(str(d), _survey_dotnet(), orch, "completo")

    # Assert
    assert result["status"] == "Inventario"
    assert result["program_kind"] == "dotnet"


# NOTA (golden test de integracao real): durante a implementacao (v2-S2), o dev
# deve adicionar um teste `@pytest.mark.skipif(not dotnet.is_available())` que
# descompila um assembly .NET minusculo REAL (fixture binaria versionada) e
# assevera que recupera >=1 .cs com conteudo conhecido — ancorando o wrapper na
# ferramenta canonica, nao so nos mocks.
