"""Testes TDD — integracao dos extratores in-house no route_local_target.

Nova PRECEDENCIA para kinds dotnet/java/python_frozen:
  1. descompilador EXTERNO (se is_available) -> pipeline na FONTE real;
  2. senao -> EXTRATOR IN-HOUSE (estrutura+disasm) -> pipeline no SKELETON;
  3. senao / in-house desligado / in-house falha -> Inventario.

>>> ESTADO: integracao NAO existe; gate em `hasattr(router, "_EXTRACTORS")`
mantem a suite verde ate a codificacao.

Determinismo: orch FALSO (mock) + extrator in-house mockado por ATRIBUTO de
modulo (seam B2). Sem rede, sem Ollama.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

external_tool = pytest.importorskip("backend.unpackers.decompilers.external_tool")
dotnet_metadata = pytest.importorskip(
    "backend.unpackers.extractors.dotnet_metadata",
    reason="extratores in-house ainda nao implementados",
)


def _router_pronto():
    import backend.unpackers.router as r
    if not hasattr(r, "_EXTRACTORS"):
        pytest.skip("integracao in-house no router ainda nao implementada")
    return r


def _make_dotnet_dir(tmp_path: Path) -> Path:
    d = tmp_path / "AppNet"
    d.mkdir()
    (d / "App.dll").write_bytes(b"MZ\x00\x00managed")
    (d / "App.runtimeconfig.json").write_text('{"runtimeOptions":{}}', encoding="utf-8")
    return d


def _survey_dotnet() -> dict:
    return {"project_type": "", "total_files": 2, "binary_count": 1,
            "binaries_detected": [{"name": "App.dll", "path": "App.dll"}],
            "configs": [], "assets": {}, "code_files_by_lang": {}}


def _fake_orch(tmp_path: Path, *, pipeline_result: dict) -> MagicMock:
    orch = MagicMock()
    orch.workspace_dir = tmp_path / "ws"
    orch.sdd_base = tmp_path / "sdd"
    orch.workspace_dir.mkdir(parents=True, exist_ok=True)
    orch.sdd_base.mkdir(parents=True, exist_ok=True)
    orch.execute_full_pipeline = MagicMock(return_value=pipeline_result)
    return orch


def _import_dotnet_decompiler():
    from backend.unpackers.decompilers import dotnet_decompiler
    return dotnet_decompiler


def test_dado_externo_ausente_e_inhouse_on_quando_roteia_entao_pipeline_no_skeleton(monkeypatch, tmp_path):
    # Arrange — ilspycmd ausente; extrator in-house recupera um .cs skeleton.
    r = _router_pronto()
    monkeypatch.setenv("ENABLE_INHOUSE_EXTRACTORS", "true")
    monkeypatch.setattr(_import_dotnet_decompiler(), "is_available", lambda: False)

    skeleton = tmp_path / "ws" / "skeleton"
    skeleton.mkdir(parents=True)
    (skeleton / "App.cs").write_text("namespace App { class Program { } }", encoding="utf-8")
    monkeypatch.setattr(dotnet_metadata, "extract", lambda *a, **k: external_tool.DecompileResult(
        ok=True, out_dir=skeleton, files_recovered=1, tool="inhouse-dotnet-metadata",
        tool_version="", partial=False, error=""))

    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    # Act
    result, token = r.route_local_target(str(_make_dotnet_dir(tmp_path)), _survey_dotnet(), orch, "completo")

    # Assert — pipeline rodou sobre o SKELETON in-house, com override=token.
    orch.execute_full_pipeline.assert_called_once()
    _, kwargs = orch.execute_full_pipeline.call_args
    assert Path(kwargs["local_path"]) == skeleton
    assert kwargs["repo_name_override"] == token
    assert result["program_kind"] == "dotnet"


def test_dado_inhouse_desligado_e_externo_ausente_quando_roteia_entao_inventario(monkeypatch, tmp_path):
    # Arrange — ENABLE_INHOUSE_EXTRACTORS=false restaura o comportamento atual.
    r = _router_pronto()
    monkeypatch.setenv("ENABLE_INHOUSE_EXTRACTORS", "false")
    monkeypatch.setattr(_import_dotnet_decompiler(), "is_available", lambda: False)
    chamou = {"inhouse": False}
    monkeypatch.setattr(dotnet_metadata, "extract", lambda *a, **k: chamou.__setitem__("inhouse", True))

    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    # Act
    result, token = r.route_local_target(str(_make_dotnet_dir(tmp_path)), _survey_dotnet(), orch, "completo")

    # Assert — sem in-house: cai no Inventario, pipeline nao chamado.
    orch.execute_full_pipeline.assert_not_called()
    assert result["status"] == "Inventario"
    assert chamou["inhouse"] is False, "in-house desligado nao deve nem ser chamado"


def test_dado_inhouse_sem_recuperar_quando_roteia_entao_inventario(monkeypatch, tmp_path):
    # Arrange — externo ausente e in-house tambem falha (0 arquivos) -> Inventario.
    r = _router_pronto()
    monkeypatch.setenv("ENABLE_INHOUSE_EXTRACTORS", "true")
    monkeypatch.setattr(_import_dotnet_decompiler(), "is_available", lambda: False)
    monkeypatch.setattr(dotnet_metadata, "extract", lambda *a, **k: external_tool.DecompileResult(
        ok=False, out_dir=None, files_recovered=0, tool="inhouse-dotnet-metadata",
        tool_version="", partial=False, error="sem metadados"))

    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    # Act
    result, token = r.route_local_target(str(_make_dotnet_dir(tmp_path)), _survey_dotnet(), orch, "completo")

    # Assert
    orch.execute_full_pipeline.assert_not_called()
    assert result["status"] == "Inventario"
    assert result["program_kind"] == "dotnet"
