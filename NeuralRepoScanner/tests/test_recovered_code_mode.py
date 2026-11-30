"""TDD — Sprint 57: modo 'código recuperado' não poda build/dist/out.

Apps Electron/Vite servem o código sob `.vite/build/`. Em modo recuperado, o grafo e
o surveyor devem INCLUIR esses dirs (o código recuperado vive lá), sem regredir o
comportamento normal (repo de fonte: build/ é saída gerada, podada).
"""
from __future__ import annotations

import backend.unpackers.safe_extract as se
from backend.code_graph import _coletar_arquivos_codigo
from backend.local_surveyor import survey_local_directory


def _mk(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.js").write_text("export const a = 1;\n", encoding="utf-8")
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "b.js").write_text("export const b = 2;\n", encoding="utf-8")
    return tmp_path


def test_graph_poda_build_no_modo_normal(tmp_path):
    _mk(tmp_path)
    nomes = {p.name for p in _coletar_arquivos_codigo(tmp_path)}
    assert "a.js" in nomes
    assert "b.js" not in nomes  # build/ podado (regressão zero)


def test_graph_inclui_build_no_modo_recuperado(tmp_path):
    _mk(tmp_path)
    tok = se.set_recovered_code_mode(True)
    try:
        nomes = {p.name for p in _coletar_arquivos_codigo(tmp_path)}
    finally:
        se.reset_recovered_code_mode(tok)
    assert "a.js" in nomes
    assert "b.js" in nomes  # build/ INCLUÍDO em modo recuperado


def test_survey_conta_build_so_no_modo_recuperado(tmp_path):
    _mk(tmp_path)
    s_normal = survey_local_directory(str(tmp_path))
    tok = se.set_recovered_code_mode(True)
    try:
        s_rec = survey_local_directory(str(tmp_path))
    finally:
        se.reset_recovered_code_mode(tok)
    assert s_rec["total_files"] > s_normal["total_files"]


def test_filtrar_ignore_noop_fora_do_modo():
    """Regressão zero: fora do modo, o ignore é devolvido intacto (identidade)."""
    assert se.is_recovered_code_mode() is False
    base = {"build", "dist", "node_modules"}
    assert se.filtrar_ignore_para_modo(base) is base


def test_modo_recuperado_reset_volta_ao_normal(tmp_path):
    _mk(tmp_path)
    tok = se.set_recovered_code_mode(True)
    se.reset_recovered_code_mode(tok)
    assert se.is_recovered_code_mode() is False
    nomes = {p.name for p in _coletar_arquivos_codigo(tmp_path)}
    assert "b.js" not in nomes  # voltou a podar build/
