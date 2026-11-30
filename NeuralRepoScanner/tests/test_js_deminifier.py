"""Testes TDD — Sprint 52 estágio 2: wrapper do desminificador humanify (+Ollama local).

`backend/unpackers/js_deminifier` invoca o binário `humanify` (Rust, v3.0.1) em
subprocess seguro para des-minificar JS via LLM LOCAL (air-gapped: `humanify
ollama <f> --base-url http://host:11434/v1`). GATED por `ENABLE_JS_DEMINIFY`
(default OFF) e fail-secure (ferramenta ausente/falha → degrada, nunca levanta).

Determinismo: sem humanify/Ollama reais — `which_tool`/`run_external_tool` são
mockados (mesmo padrão dos descompiladores).
"""
from __future__ import annotations

from pathlib import Path

import pytest

jsd = pytest.importorskip("backend.unpackers.js_deminifier")
external_tool = pytest.importorskip("backend.unpackers.decompilers.external_tool")


def _ok_tool():
    return external_tool.ToolResult(ok=True, returncode=0)


def _src_com(tmp_path: Path, arquivos: dict[str, str]) -> Path:
    d = tmp_path / "src"
    d.mkdir()
    for rel, conteudo in arquivos.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(conteudo, encoding="utf-8")
    return d


# ---------------------------------------------------------------------
# Gate / disponibilidade
# ---------------------------------------------------------------------

def test_gate_desligado_por_padrao(monkeypatch):
    monkeypatch.delenv("ENABLE_JS_DEMINIFY", raising=False)
    assert jsd.deminify_enabled() is False


def test_gate_ligado_quando_env_true(monkeypatch):
    monkeypatch.setenv("ENABLE_JS_DEMINIFY", "true")
    assert jsd.deminify_enabled() is True


def test_is_available_falso_sem_ferramenta(monkeypatch):
    monkeypatch.setattr(jsd, "which_tool", lambda *a, **k: None)
    assert jsd.is_available() is False


def test_deminify_indisponivel_retorna_ok_false_sem_levantar(tmp_path, monkeypatch):
    monkeypatch.setattr(jsd, "which_tool", lambda *a, **k: None)
    src = _src_com(tmp_path, {"a.js": "function a(b){return b}"})
    res = jsd.deminify(src, tmp_path / "out")
    assert res.ok is False
    assert res.files_processed == 0


# ---------------------------------------------------------------------
# Processamento — comando, air-gap, cópia de contexto
# ---------------------------------------------------------------------

def test_deminify_processa_js_via_humanify(tmp_path, monkeypatch):
    monkeypatch.setattr(jsd, "which_tool", lambda *a, **k: "/opt/humanify")
    src = _src_com(tmp_path, {"app.js": "function a(b){return b*2}"})
    out = tmp_path / "out"
    chamadas = []

    def _fake_run(cmd, **kwargs):
        chamadas.append([str(x) for x in cmd])
        # humanify escreve no arquivo apontado por -o
        i = cmd.index("-o")
        Path(cmd[i + 1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[i + 1]).write_text("function double(value){return value*2}", encoding="utf-8")
        return _ok_tool()

    monkeypatch.setattr(jsd, "run_external_tool", _fake_run)

    res = jsd.deminify(src, out, model="qwen2.5-coder:7b", base_url="http://127.0.0.1:11434/v1")

    assert res.ok is True
    assert res.files_processed == 1
    assert (out / "app.js").read_text(encoding="utf-8").startswith("function double")
    # comando: subcomando ollama + base-url local + modelo
    cmd = chamadas[0]
    assert "ollama" in cmd
    assert "qwen2.5-coder:7b" in cmd
    assert any("11434/v1" in x for x in cmd)


def test_deminify_air_gapped_usa_base_url_local(tmp_path, monkeypatch):
    """O comando aponta para o Ollama LOCAL, nunca uma API externa."""
    monkeypatch.setattr(jsd, "which_tool", lambda *a, **k: "/opt/humanify")
    src = _src_com(tmp_path, {"a.js": "var x=1"})
    cap = {}

    def _fake_run(cmd, **kwargs):
        cap["cmd"] = [str(x) for x in cmd]
        i = cmd.index("-o"); Path(cmd[i + 1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[i + 1]).write_text("var x = 1", encoding="utf-8")
        return _ok_tool()

    monkeypatch.setattr(jsd, "run_external_tool", _fake_run)
    jsd.deminify(src, tmp_path / "out", base_url="http://100.90.12.34:11434/v1")

    base = cap["cmd"][cap["cmd"].index("--base-url") + 1]
    assert base.startswith("http://") and "11434" in base
    assert "openai.com" not in " ".join(cap["cmd"]).lower()
    assert "anthropic" not in " ".join(cap["cmd"]).lower()


def test_deminify_copia_nao_js_para_contexto(tmp_path, monkeypatch):
    monkeypatch.setattr(jsd, "which_tool", lambda *a, **k: "/opt/humanify")
    src = _src_com(tmp_path, {
        "app.js": "function a(){}",
        "package.json": '{"name":"x","main":"app.js"}',
    })
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        i = cmd.index("-o"); Path(cmd[i + 1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[i + 1]).write_text("function init(){}", encoding="utf-8")
        return _ok_tool()

    monkeypatch.setattr(jsd, "run_external_tool", _fake_run)
    res = jsd.deminify(src, out)

    assert (out / "package.json").read_text(encoding="utf-8") == '{"name":"x","main":"app.js"}'
    assert res.files_processed == 1


def test_deminify_pula_arquivo_grande_mas_copia(tmp_path, monkeypatch):
    monkeypatch.setattr(jsd, "which_tool", lambda *a, **k: "/opt/humanify")
    grande = "var x=" + ("1+" * 5000) + "1;"
    src = _src_com(tmp_path, {"big.js": grande, "small.js": "var y=1"})
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        i = cmd.index("-o"); Path(cmd[i + 1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[i + 1]).write_text("var y = 1", encoding="utf-8")
        return _ok_tool()

    monkeypatch.setattr(jsd, "run_external_tool", _fake_run)
    res = jsd.deminify(src, out, max_file_bytes=1000)

    # big.js foi copiado cru (não des-minificado); só small.js processado.
    assert res.files_processed == 1
    assert (out / "big.js").read_text(encoding="utf-8") == grande


def test_deminify_cap_de_arquivos(tmp_path, monkeypatch):
    monkeypatch.setattr(jsd, "which_tool", lambda *a, **k: "/opt/humanify")
    src = _src_com(tmp_path, {f"f{i}.js": "var x=1" for i in range(6)})
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        i = cmd.index("-o"); Path(cmd[i + 1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[i + 1]).write_text("var x = 1", encoding="utf-8")
        return _ok_tool()

    monkeypatch.setattr(jsd, "run_external_tool", _fake_run)
    res = jsd.deminify(src, out, max_files=2)

    assert res.files_processed == 2


def test_deminify_falha_da_ferramenta_nao_levanta(tmp_path, monkeypatch):
    monkeypatch.setattr(jsd, "which_tool", lambda *a, **k: "/opt/humanify")
    src = _src_com(tmp_path, {"a.js": "var x=1"})

    monkeypatch.setattr(jsd, "run_external_tool",
                        lambda *a, **k: external_tool.ToolResult(ok=False, error="boom"))
    res = jsd.deminify(src, tmp_path / "out")

    assert res.ok is False
    assert res.files_processed == 0
