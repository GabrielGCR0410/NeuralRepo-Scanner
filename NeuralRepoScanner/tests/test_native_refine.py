"""Testes TDD — Sprint 53: refino LLM do pseudo-C do Ghidra (nativo).

`backend/unpackers/decompilers/llm_refiner.refine_dir` pós-processa os `.c` crus
do Ghidra, refinando-os via LLM LOCAL (air-gapped). É GATED por
`ENABLE_NATIVE_REFINE` (default OFF) e degrada graciosamente: desligado, sem
modelo, ou falha do LLM → mantém o pseudo-C cru (regressão zero).

Determinismo: sem LLM real — `llm_call` é injetado nos testes de unidade e
`_default_llm_call` é monkeypatchado no teste de integração com o native_decompiler.
"""
from __future__ import annotations

from pathlib import Path

import pytest


def _escreve_c(diretorio: Path, nome: str, conteudo: str) -> Path:
    diretorio.mkdir(parents=True, exist_ok=True)
    p = diretorio / nome
    p.write_text(conteudo, encoding="utf-8")
    return p


# ---------------------------------------------------------------------
# Gate / degradação graciosa
# ---------------------------------------------------------------------

def test_refino_desligado_por_padrao_e_noop(tmp_path, monkeypatch):
    from backend.unpackers.decompilers import llm_refiner

    monkeypatch.delenv("ENABLE_NATIVE_REFINE", raising=False)
    c = _escreve_c(tmp_path / "out", "a.c", "void sub_401000(void){}")

    def _nao_chamar(*a, **k):
        raise AssertionError("LLM não deveria ser chamado com o refino desligado")

    res = llm_refiner.refine_dir(tmp_path / "out", llm_call=_nao_chamar)

    assert res.used_llm is False
    assert res.files_refined == 0
    assert c.read_text(encoding="utf-8") == "void sub_401000(void){}"


def test_refino_sem_modelo_configurado_e_noop(tmp_path, monkeypatch):
    from backend.unpackers.decompilers import llm_refiner

    monkeypatch.setenv("ENABLE_NATIVE_REFINE", "true")
    monkeypatch.delenv("MODELO_NATIVE_REFINE", raising=False)
    _escreve_c(tmp_path / "out", "a.c", "void f(void){}")

    res = llm_refiner.refine_dir(tmp_path / "out", llm_call=lambda *a, **k: "x", model=None)

    assert res.used_llm is False
    assert res.files_refined == 0


def test_refino_llm_falha_mantem_pseudo_c(tmp_path, monkeypatch):
    from backend.unpackers.decompilers import llm_refiner

    monkeypatch.setenv("ENABLE_NATIVE_REFINE", "true")
    c = _escreve_c(tmp_path / "out", "a.c", "void sub_1(void){}")

    def _explode(*a, **k):
        raise RuntimeError("ollama offline")

    res = llm_refiner.refine_dir(tmp_path / "out", llm_call=_explode, model="local-model")

    assert res.used_llm is False
    assert c.read_text(encoding="utf-8") == "void sub_1(void){}"


# ---------------------------------------------------------------------
# Caminho feliz
# ---------------------------------------------------------------------

def test_refino_aplica_quando_habilitado_e_com_modelo(tmp_path, monkeypatch):
    from backend.unpackers.decompilers import llm_refiner

    monkeypatch.setenv("ENABLE_NATIVE_REFINE", "true")
    c = _escreve_c(tmp_path / "out", "a.c", "int sub_401000(int p){return p;}")

    res = llm_refiner.refine_dir(
        tmp_path / "out",
        llm_call=lambda *a, **k: "int identidade(int valor){ return valor; }",
        model="llm4decompile-ref",
    )

    assert res.used_llm is True
    assert res.files_refined == 1
    texto = c.read_text(encoding="utf-8")
    assert "identidade" in texto
    assert "Refinado por LLM" in texto  # disclaimer honesto


def test_refino_air_gapped_usa_modelo_local(tmp_path, monkeypatch):
    """O modelo passado ao LLM é o configurado (local), nunca uma API externa."""
    from backend.unpackers.decompilers import llm_refiner

    monkeypatch.setenv("ENABLE_NATIVE_REFINE", "true")
    monkeypatch.setenv("MODELO_NATIVE_REFINE", "llm4decompile-6.7b:local")
    _escreve_c(tmp_path / "out", "a.c", "void sub_1(void){}")
    capt = {}

    def _captura(prompt, *, model, **k):
        capt["model"] = model
        return "void funcao(void){}"

    llm_refiner.refine_dir(tmp_path / "out", llm_call=_captura)

    assert capt["model"] == "llm4decompile-6.7b:local"


def test_refino_strip_fences(tmp_path, monkeypatch):
    from backend.unpackers.decompilers import llm_refiner

    monkeypatch.setenv("ENABLE_NATIVE_REFINE", "true")
    c = _escreve_c(tmp_path / "out", "a.c", "void sub_1(void){}")

    res = llm_refiner.refine_dir(
        tmp_path / "out",
        llm_call=lambda *a, **k: "```c\nvoid limpo(void){}\n```",
        model="m",
    )

    assert res.files_refined == 1
    texto = c.read_text(encoding="utf-8")
    assert "```" not in texto
    assert "void limpo(void){}" in texto


def test_refino_pula_arquivo_grande(tmp_path, monkeypatch):
    from backend.unpackers.decompilers import llm_refiner

    monkeypatch.setenv("ENABLE_NATIVE_REFINE", "true")
    grande = "x" * 5000
    _escreve_c(tmp_path / "out", "big.c", grande)

    res = llm_refiner.refine_dir(
        tmp_path / "out",
        llm_call=lambda *a, **k: "void pequeno(void){}",
        model="m",
        max_chars=1000,
    )

    assert res.files_refined == 0


# ---------------------------------------------------------------------
# Integração com o native_decompiler
# ---------------------------------------------------------------------

native = pytest.importorskip("backend.unpackers.decompilers.native_decompiler")
external_tool = pytest.importorskip("backend.unpackers.decompilers.external_tool")


def _make_native_dir(tmp_path: Path) -> Path:
    d = tmp_path / "AppNativo"
    d.mkdir()
    (d / "app.exe").write_bytes(b"MZ\x00\x00native")
    return d


def test_native_decompile_refina_quando_gate_on(tmp_path, monkeypatch):
    monkeypatch.setattr(native, "which_tool", lambda *a, **k: "/opt/ghidra/analyzeHeadless")
    monkeypatch.setenv("ENABLE_NATIVE_REFINE", "true")
    monkeypatch.setenv("MODELO_NATIVE_REFINE", "llm4decompile-ref:local")
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        out.mkdir(parents=True, exist_ok=True)
        (out / "app.c").write_text("void sub_401000(void){}", encoding="utf-8")
        return external_tool.ToolResult(ok=True, returncode=0)

    monkeypatch.setattr(native, "run_external_tool", _fake_run)
    # Mocka o LLM local (sem rede): import tardio em refine_dir resolve este símbolo.
    from backend.unpackers.decompilers import llm_refiner
    monkeypatch.setattr(llm_refiner, "_default_llm_call",
                        lambda prompt, *, model, **k: "void entrada_principal(void){}")

    res = native.decompile(_make_native_dir(tmp_path), out, timeout=30)

    assert res.ok is True
    assert res.files_recovered == 1
    texto = (out / "app.c").read_text(encoding="utf-8")
    assert "entrada_principal" in texto
    assert "Refinado por LLM" in texto


def test_native_decompile_refino_off_mantem_pseudo_c(tmp_path, monkeypatch):
    """Regressão zero: gate desligado -> o .c permanece o pseudo-C cru do Ghidra."""
    monkeypatch.setattr(native, "which_tool", lambda *a, **k: "/opt/ghidra/analyzeHeadless")
    monkeypatch.delenv("ENABLE_NATIVE_REFINE", raising=False)
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        out.mkdir(parents=True, exist_ok=True)
        (out / "app.c").write_text("void sub_401000(void){}", encoding="utf-8")
        return external_tool.ToolResult(ok=True, returncode=0)

    monkeypatch.setattr(native, "run_external_tool", _fake_run)

    res = native.decompile(_make_native_dir(tmp_path), out, timeout=30)

    assert res.ok is True
    assert (out / "app.c").read_text(encoding="utf-8") == "void sub_401000(void){}"
