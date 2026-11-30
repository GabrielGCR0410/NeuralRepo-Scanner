"""Testes TDD — `backend/unpackers/decompilers/python_decompiler.py` (v2).

Recupera fonte de um executavel Python CONGELADO (PyInstaller/cx_Freeze). Fluxo
de DOIS ESTAGIOS: (1) extrair o arquivo PyInstaller -> `.pyc`; (2) descompilar
cada `.pyc` -> `.py` via `decompyle3`. Mais o roteamento (kind=python_frozen ->
descompila -> pipeline; indisponivel/falha -> Inventario honesto).

>>> ESTADO: implementacao NAO existe ainda. `pytest.importorskip` mantem a suite
verde. Quando os modulos forem criados, estes testes ficam VERMELHOS (TDD).
Codificacao so sob autorizacao explicita.

ESCOPO destes testes: o CONTRATO observavel (DecompileResult: ok/partial/
files_recovered) e o ROTEAMENTO. Os testes UNITARIOS do estagio de EXTRACAO do
arquivo PyInstaller (containment via safe_join/is_within_root, limites de
bytes/arquivos — reusando o padrao do `asar_reader`) e da chamada por-`.pyc` do
`decompyle3` sao adicionados na implementacao (v2-S4), pois dependem do desenho
do extrator. Aqui garantimos o contrato e a degradacao graciosa. Estilo AAA, PT-BR.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

external_tool = pytest.importorskip(
    "backend.unpackers.decompilers.external_tool",
    reason="v2 — external_tool ainda nao implementado",
)
python_dec = pytest.importorskip(
    "backend.unpackers.decompilers.python_decompiler",
    reason="v2 — python_decompiler ainda nao implementado (codificacao sob autorizacao)",
)


def _make_python_frozen_dir(tmp_path: Path) -> Path:
    """Pasta de app PyInstaller (multiplos marcadores -> classifica PYTHON_FROZEN)."""
    d = tmp_path / "AppFrozen"
    d.mkdir()
    (d / "App.exe").write_bytes(b"MZ\x00\x00frozen")
    (d / "base_library.zip").write_bytes(b"PK\x03\x04")
    (d / "python311.dll").write_bytes(b"MZ\x00\x00")
    (d / "select.pyd").write_bytes(b"MZ\x00\x00")
    return d


def _survey_python_frozen() -> dict:
    return {
        "project_type": "", "total_files": 4, "binary_count": 3,
        "binaries_detected": [
            {"name": "App.exe", "path": "App.exe"},
            {"name": "python311.dll", "path": "python311.dll"},
            {"name": "select.pyd", "path": "select.pyd"},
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
# Degradacao graciosa — decompyle3/extrator ausente
# ---------------------------------------------------------------------

def test_dado_descompilador_indisponivel_quando_decompila_entao_ok_false_sem_levantar(monkeypatch, tmp_path):
    # decompyle3 ausente (ou extrator indisponivel): decompile NAO levanta.
    monkeypatch.setattr(python_dec, "is_available", lambda: False)
    res = python_dec.decompile(_make_python_frozen_dir(tmp_path), tmp_path / "out", timeout=60)
    assert res.ok is False
    assert res.files_recovered == 0


# ---------------------------------------------------------------------
# Roteamento (v2-S5) — kind=python_frozen
# ---------------------------------------------------------------------

def test_dado_kind_python_frozen_com_descompilador_ok_quando_roteia_entao_pipeline_na_fonte(monkeypatch, tmp_path):
    from backend.unpackers.router import route_local_target

    d = _make_python_frozen_dir(tmp_path)
    out = tmp_path / "ws" / "decomp_py"
    out.mkdir(parents=True)
    (out / "main.py").write_text("def main():\n    return 1\n", encoding="utf-8")

    monkeypatch.setattr(python_dec, "is_available", lambda: True)
    monkeypatch.setattr(python_dec, "decompile", lambda *a, **k: external_tool.DecompileResult(
        ok=True, out_dir=out, files_recovered=1, tool="decompyle3",
        tool_version="3.9", partial=False, error=""))
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = route_local_target(str(d), _survey_python_frozen(), orch, "completo")

    orch.execute_full_pipeline.assert_called_once()
    _, kwargs = orch.execute_full_pipeline.call_args
    assert Path(kwargs["local_path"]) == out
    assert kwargs["repo_name_override"] == token
    assert result["program_kind"] == "python_frozen"


def test_dado_kind_python_frozen_indisponivel_quando_roteia_entao_inventario(monkeypatch, tmp_path):
    from backend.unpackers.router import route_local_target

    d = _make_python_frozen_dir(tmp_path)
    monkeypatch.setattr(python_dec, "is_available", lambda: False)
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = route_local_target(str(d), _survey_python_frozen(), orch, "completo")

    orch.execute_full_pipeline.assert_not_called()
    assert result["status"] == "Inventario"
    assert result["program_kind"] == "python_frozen"


def test_dado_descompilacao_parcial_com_arquivos_quando_roteia_entao_ainda_vai_ao_pipeline(monkeypatch, tmp_path):
    # Arrange — comum em .pyc: alguns falham, mas o que foi recuperado ja vale o
    # pipeline (partial=True, files_recovered>0). NAO deve cair no Inventario.
    from backend.unpackers.router import route_local_target

    d = _make_python_frozen_dir(tmp_path)
    out = tmp_path / "ws" / "decomp_py_partial"
    out.mkdir(parents=True)
    (out / "core.py").write_text("VALUE = 1\n", encoding="utf-8")

    monkeypatch.setattr(python_dec, "is_available", lambda: True)
    monkeypatch.setattr(python_dec, "decompile", lambda *a, **k: external_tool.DecompileResult(
        ok=True, out_dir=out, files_recovered=1, tool="decompyle3",
        tool_version="3.9", partial=True, error="3 de 10 .pyc falharam"))
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Parcial", "blueprint_ok": True})

    result, token = route_local_target(str(d), _survey_python_frozen(), orch, "completo")

    orch.execute_full_pipeline.assert_called_once()
    assert result["program_kind"] == "python_frozen"


# ---------------------------------------------------------------------
# Roteamento IN-HOUSE (2026-06-10) — quando o externo (decompyle3) esta
# ausente, o extrator in-house `python_bytecode` (marshal+dis) recupera um
# SKELETON e o pipeline roda sobre ele. Precedencia: externo > in-house >
# Inventario. Seam por atributo de modulo (B2): mock de `python_bytecode.extract`.
# ---------------------------------------------------------------------

from backend.unpackers.extractors import python_bytecode  # noqa: E402


def test_dado_externo_ausente_e_inhouse_recupera_quando_roteia_entao_pipeline_no_skeleton(monkeypatch, tmp_path):
    from backend.unpackers.router import route_local_target

    d = _make_python_frozen_dir(tmp_path)
    skeleton = tmp_path / "ws" / "skeleton_py"
    skeleton.mkdir(parents=True)
    (skeleton / "exemplo.py").write_text('"""skeleton"""\n# dis: ...\n', encoding="utf-8")

    monkeypatch.setenv("ENABLE_INHOUSE_EXTRACTORS", "true")
    monkeypatch.setattr(python_dec, "is_available", lambda: False)  # externo ausente
    monkeypatch.setattr(python_bytecode, "extract", lambda *a, **k: external_tool.DecompileResult(
        ok=True, out_dir=skeleton, files_recovered=1, tool="inhouse-python-bytecode",
        tool_version="", partial=False, error=""))
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = route_local_target(str(d), _survey_python_frozen(), orch, "completo")

    orch.execute_full_pipeline.assert_called_once()
    _, kwargs = orch.execute_full_pipeline.call_args
    assert Path(kwargs["local_path"]) == skeleton
    assert kwargs["repo_name_override"] == token
    assert result["program_kind"] == "python_frozen"
    assert result.get("source_fidelity") == "skeleton"


def test_dado_externo_ausente_e_inhouse_off_quando_roteia_entao_inventario_sem_chamar_extract(monkeypatch, tmp_path):
    from backend.unpackers.router import route_local_target

    d = _make_python_frozen_dir(tmp_path)
    chamou = {"extract": False}
    monkeypatch.setenv("ENABLE_INHOUSE_EXTRACTORS", "false")  # gate desligado
    monkeypatch.setattr(python_dec, "is_available", lambda: False)
    monkeypatch.setattr(python_bytecode, "extract",
                        lambda *a, **k: chamou.__setitem__("extract", True))
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = route_local_target(str(d), _survey_python_frozen(), orch, "completo")

    orch.execute_full_pipeline.assert_not_called()
    assert result["status"] == "Inventario"
    assert chamou["extract"] is False, "gate off nao deve nem chamar o extrator in-house"


def test_dado_externo_ausente_e_inhouse_falha_quando_roteia_entao_inventario(monkeypatch, tmp_path):
    from backend.unpackers.router import route_local_target

    d = _make_python_frozen_dir(tmp_path)
    monkeypatch.setenv("ENABLE_INHOUSE_EXTRACTORS", "true")
    monkeypatch.setattr(python_dec, "is_available", lambda: False)
    monkeypatch.setattr(python_bytecode, "extract", lambda *a, **k: external_tool.DecompileResult(
        ok=False, out_dir=None, files_recovered=0, tool="inhouse-python-bytecode",
        tool_version="", partial=False, error="nenhum .pyc valido"))
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = route_local_target(str(d), _survey_python_frozen(), orch, "completo")

    orch.execute_full_pipeline.assert_not_called()
    assert result["status"] == "Inventario"
    assert result["program_kind"] == "python_frozen"


# NOTA (v2-S4 — testes a adicionar na implementacao):
#   * extracao do arquivo PyInstaller: containment (safe_join/is_within_root),
#     limites de bytes/arquivos/profundidade (reuso do padrao asar_reader),
#     rejeicao de entradas que escapam — golden com um .exe PyInstaller minusculo
#     REAL (fixture) sob `@pytest.mark.skipif(not python_dec.is_available())`.
#   * chamada por-.pyc do decompyle3: sucesso/erro -> partial; timeout por arquivo.
