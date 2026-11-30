"""Testes TDD — Pendência 1: descompilador nativo (Ghidra/IDA headless).

Descompila binario NATIVO (C/C++/Rust/Go -> pseudo-C) via ferramenta headless, e
o roteamento correspondente em `route_local_target` (kind=native -> descompila ->
pipeline; indisponivel/falha -> Inventario honesto, degradacao graciosa
air-gapped). Espelha `test_dotnet_decompiler.py`.

>>> ESTADO: implementacao NAO existe ainda. `pytest.importorskip` mantem a suite
verde ate a codificacao (autorizada explicitamente pelo usuario). Quando
`backend/unpackers/decompilers/native_decompiler.py` nascer, estes testes ficam
VERMELHOS e guiam o dev (TDD).

Determinismo: sem Ghidra/IDA reais — `run_external_tool`/`which_tool` e o pipeline
sao mockados. Estilo AAA, PT-BR.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

external_tool = pytest.importorskip(
    "backend.unpackers.decompilers.external_tool",
    reason="v2 — external_tool ainda nao implementado",
)
native = pytest.importorskip(
    "backend.unpackers.decompilers.native_decompiler",
    reason="Pendência 1 — native_decompiler ainda nao implementado (codificacao sob autorizacao)",
)


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------

def _ok_tool_result():
    return external_tool.ToolResult(
        ok=True, stdout="", stderr="", returncode=0, timed_out=False, error=""
    )


def _make_native_dir(tmp_path: Path) -> Path:
    """Pasta nativa pura: binarios sem runtime gerenciado (sem asar/jar/runtimeconfig)."""
    d = tmp_path / "AppNativo"
    d.mkdir()
    (d / "app.exe").write_bytes(b"MZ\x00\x00native-binary")
    (d / "engine.dll").write_bytes(b"MZ\x00\x00native-lib")
    return d


def _survey_native() -> dict:
    return {
        "project_type": "", "total_files": 2, "binary_count": 2,
        "binaries_detected": [
            {"name": "app.exe", "path": "app.exe", "is_pe": True},
            {"name": "engine.dll", "path": "engine.dll", "is_pe": True},
        ],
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

def test_dado_ferramenta_no_path_quando_is_available_entao_true(monkeypatch):
    monkeypatch.setattr(native, "which_tool", lambda *a, **k: "/opt/ghidra/analyzeHeadless")
    assert native.is_available() is True


def test_dado_ferramenta_ausente_quando_is_available_entao_false(monkeypatch):
    monkeypatch.setattr(native, "which_tool", lambda *a, **k: None)
    assert native.is_available() is False


def test_dado_ferramenta_ausente_quando_decompila_entao_ok_false_sem_levantar(monkeypatch, tmp_path):
    monkeypatch.setattr(native, "which_tool", lambda *a, **k: None)
    out = tmp_path / "out"

    res = native.decompile(_make_native_dir(tmp_path), out, timeout=30)

    assert res.ok is False
    assert res.files_recovered == 0


# ---------------------------------------------------------------------
# Comando — lista (sem shell), referencia a ferramenta e o out_dir
# ---------------------------------------------------------------------

def test_dado_binario_quando_decompila_entao_comando_e_lista_com_ferramenta_e_out_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(native, "which_tool", lambda *a, **k: "/opt/ghidra/analyzeHeadless")
    chamada = {}

    def _fake_run(cmd, **kwargs):
        chamada["cmd"] = cmd
        return _ok_tool_result()

    monkeypatch.setattr(native, "run_external_tool", _fake_run)
    out = tmp_path / "out"

    native.decompile(_make_native_dir(tmp_path), out, timeout=30)

    cmd = chamada["cmd"]
    assert isinstance(cmd, list)
    assert any(str(out) in str(x) for x in cmd)


# ---------------------------------------------------------------------
# BUG-TO-TEST (correcao 2026-06-10): o postScript `ExportDecompiledC.java`
# precisa ser ENCONTRAVEL pelo Ghidra. Sem `-scriptPath` apontando para um
# diretorio que o contenha, o headless nao acha o script -> 0 .c -> Inventario.
# Exigimos o `-scriptPath` no comando E o script versionado em disco.
# ---------------------------------------------------------------------

def test_dado_binario_quando_decompila_entao_cmd_inclui_scriptpath_com_script_no_disco(monkeypatch, tmp_path):
    monkeypatch.setattr(native, "which_tool", lambda *a, **k: "/opt/ghidra/analyzeHeadless")
    chamada = {}

    def _fake_run(cmd, **kwargs):
        chamada["cmd"] = [str(x) for x in cmd]
        return _ok_tool_result()

    monkeypatch.setattr(native, "run_external_tool", _fake_run)

    native.decompile(_make_native_dir(tmp_path), tmp_path / "out", timeout=30)

    cmd = chamada["cmd"]
    assert "-scriptPath" in cmd, "faltou -scriptPath; Ghidra nao acharia o postScript"
    assert "-postScript" in cmd
    script_dir = cmd[cmd.index("-scriptPath") + 1]
    script_name = cmd[cmd.index("-postScript") + 1]
    assert (Path(script_dir) / script_name).is_file(), (
        f"o postScript {script_name} precisa existir em {script_dir}")


def test_dado_ghidra_quando_decompila_entao_env_injeta_cache_do_usuario(monkeypatch, tmp_path):
    # BUG-TO-TEST (2026-06-10): o env MINIMO do run_external_tool (allowlist M-2)
    # nao inclui APPDATA/LOCALAPPDATA. Sem eles o Ghidra nao acha seu cache de
    # simbolos/packed-db e RECOMPUTA tudo a cada execucao -> estoura o timeout. O
    # wrapper deve injeta-los via env override (preservando o resto do env minimo).
    monkeypatch.setattr(native, "which_tool", lambda *a, **k: "/opt/ghidra/analyzeHeadless")
    monkeypatch.setenv("APPDATA", r"C:\Users\x\AppData\Roaming")
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\x\AppData\Local")
    capt = {}

    def _fake_run(cmd, **kwargs):
        capt["env"] = kwargs.get("env")
        return _ok_tool_result()

    monkeypatch.setattr(native, "run_external_tool", _fake_run)

    native.decompile(_make_native_dir(tmp_path), tmp_path / "out", timeout=30)

    env = capt["env"]
    assert env is not None, "o wrapper deve passar env override ao run_external_tool"
    assert env.get("APPDATA"), "Ghidra precisa de APPDATA p/ achar o cache de simbolos"
    assert env.get("LOCALAPPDATA"), "Ghidra precisa de LOCALAPPDATA p/ o packed-db cache"


# ---------------------------------------------------------------------
# Sucesso — conta os .c (pseudo-C) emitidos
# ---------------------------------------------------------------------

def test_dado_descompilacao_ok_quando_emite_c_entao_files_recovered_conta(monkeypatch, tmp_path):
    monkeypatch.setattr(native, "which_tool", lambda *a, **k: "/opt/ghidra/analyzeHeadless")
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        out.mkdir(parents=True, exist_ok=True)
        (out / "app.c").write_text("int main(void){return 0;}", encoding="utf-8")
        (out / "engine.c").write_text("void sub_401000(void){}", encoding="utf-8")
        return _ok_tool_result()

    monkeypatch.setattr(native, "run_external_tool", _fake_run)

    res = native.decompile(_make_native_dir(tmp_path), out, timeout=30)

    assert res.ok is True
    assert res.files_recovered == 2


def test_dado_descompilacao_sem_arquivos_quando_decompila_entao_ok_false(monkeypatch, tmp_path):
    monkeypatch.setattr(native, "which_tool", lambda *a, **k: "/opt/ghidra/analyzeHeadless")
    out = tmp_path / "out"
    monkeypatch.setattr(
        native, "run_external_tool",
        lambda *a, **k: (out.mkdir(parents=True, exist_ok=True), _ok_tool_result())[1],
    )

    res = native.decompile(_make_native_dir(tmp_path), out, timeout=30)

    assert res.ok is False
    assert res.files_recovered == 0


# ---------------------------------------------------------------------
# Roteamento — kind=native passa a tentar descompilar ANTES do Inventario
# ---------------------------------------------------------------------

def test_dado_kind_native_com_descompilador_ok_quando_roteia_entao_pipeline_na_fonte(monkeypatch, tmp_path):
    from backend.unpackers.router import route_local_target

    d = _make_native_dir(tmp_path)
    out = tmp_path / "ws" / "decomp_saida"
    out.mkdir(parents=True)
    (out / "app.c").write_text("int main(void){return 0;}", encoding="utf-8")

    monkeypatch.setattr(native, "is_available", lambda: True)
    monkeypatch.setattr(native, "decompile", lambda *a, **k: external_tool.DecompileResult(
        ok=True, out_dir=out, files_recovered=1, tool="ghidra",
        tool_version="11", partial=False, error=""))
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = route_local_target(str(d), _survey_native(), orch, "completo")

    orch.execute_full_pipeline.assert_called_once()
    _, kwargs = orch.execute_full_pipeline.call_args
    assert Path(kwargs["local_path"]) == out
    assert kwargs["repo_name_override"] == token
    assert result["program_kind"] == "native"


def test_dado_kind_native_com_descompilador_indisponivel_quando_roteia_entao_inventario(monkeypatch, tmp_path):
    from backend.unpackers.router import route_local_target

    d = _make_native_dir(tmp_path)
    monkeypatch.setattr(native, "is_available", lambda: False)
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = route_local_target(str(d), _survey_native(), orch, "completo")

    orch.execute_full_pipeline.assert_not_called()
    assert result["status"] == "Inventario"
    assert result["program_kind"] == "native"


def test_dado_kind_native_descompilado_mas_blueprint_vazio_quando_roteia_entao_inventario(monkeypatch, tmp_path):
    from backend.unpackers.router import route_local_target

    d = _make_native_dir(tmp_path)
    out = tmp_path / "ws" / "decomp_x"
    out.mkdir(parents=True)
    (out / "a.c").write_text("void f(void){}", encoding="utf-8")
    monkeypatch.setattr(native, "is_available", lambda: True)
    monkeypatch.setattr(native, "decompile", lambda *a, **k: external_tool.DecompileResult(
        ok=True, out_dir=out, files_recovered=1, tool="ghidra",
        tool_version="11", partial=False, error=""))
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Falha", "blueprint_ok": False})

    result, token = route_local_target(str(d), _survey_native(), orch, "completo")

    assert result["status"] == "Inventario"
    assert result["program_kind"] == "native"


def test_dado_gate_desligado_quando_kind_native_entao_inventario_direto(monkeypatch, tmp_path):
    # ENABLE_DECOMPILERS=false restaura o comportamento v1: native -> Inventario
    # sem nem consultar o descompilador.
    from backend.unpackers.router import route_local_target

    monkeypatch.setenv("ENABLE_DECOMPILERS", "false")
    d = _make_native_dir(tmp_path)
    chamou = {"decompile": False}
    monkeypatch.setattr(native, "is_available", lambda: True)
    monkeypatch.setattr(
        native, "decompile",
        lambda *a, **k: chamou.__setitem__("decompile", True),
    )
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = route_local_target(str(d), _survey_native(), orch, "completo")

    orch.execute_full_pipeline.assert_not_called()
    assert result["status"] == "Inventario"
    assert chamou["decompile"] is False, "gate off não deve nem chamar o descompilador"


# NOTA (golden de integracao real): durante a codificacao, adicionar um teste
# `@pytest.mark.skipif(not native.is_available())` que descompila um binario nativo
# minusculo REAL (fixture versionada) e assevera >=1 .c recuperado — ancorando o
# wrapper na ferramenta canonica, nao so nos mocks.
