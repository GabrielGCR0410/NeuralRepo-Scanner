"""Testes TDD — Sprint 55: wrapper do de-bundler webcrack (determinístico, zero-LLM).

`backend/unpackers/js_debundler` invoca o `webcrack` (Node, v2.16) em subprocess
seguro (`node <cli-wrapper.js> <f> -o <dir> -f`) para DESEMPACOTAR bundles
webpack/browserify em módulos e UNMINIFICAR (estrutura legível). É o estágio do
MEIO do pipeline JS: source-map → **webcrack (determinístico)** → humanify (LLM).

Determinístico e air-gapped (sem rede/LLM). GATED por `ENABLE_JS_DEBUNDLE` (default
ON; só roda se a ferramenta existir). Fail-secure (mesmo padrão dos descompiladores).
Mock de `which_tool`/`run_external_tool`.
"""
from __future__ import annotations

from pathlib import Path

import pytest

jsd = pytest.importorskip("backend.unpackers.js_debundler")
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


def _disponivel(monkeypatch):
    monkeypatch.setattr(jsd, "which_tool", lambda *a, **k: "/usr/bin/node")
    monkeypatch.setenv("WEBCRACK_CLI", "/opt/webcrack/cli.js")
    monkeypatch.setattr(jsd.os.path, "isfile", lambda p: True)


# ---------------------------------------------------------------------
# Gate / disponibilidade
# ---------------------------------------------------------------------

def test_gate_ligado_por_padrao(monkeypatch):
    monkeypatch.delenv("ENABLE_JS_DEBUNDLE", raising=False)
    assert jsd.debundle_enabled() is True


def test_gate_desligavel(monkeypatch):
    monkeypatch.setenv("ENABLE_JS_DEBUNDLE", "false")
    assert jsd.debundle_enabled() is False


def test_is_available_falso_sem_node(monkeypatch):
    monkeypatch.setattr(jsd, "which_tool", lambda *a, **k: None)
    monkeypatch.setenv("WEBCRACK_CLI", "/opt/webcrack/cli.js")
    assert jsd.is_available() is False


def test_is_available_falso_sem_cli(monkeypatch):
    monkeypatch.setattr(jsd, "which_tool", lambda *a, **k: "/usr/bin/node")
    monkeypatch.delenv("WEBCRACK_CLI", raising=False)
    assert jsd.is_available() is False


def test_debundle_indisponivel_retorna_ok_false(tmp_path, monkeypatch):
    monkeypatch.setattr(jsd, "which_tool", lambda *a, **k: None)
    src = _src_com(tmp_path, {"a.js": "var x=1"})
    res = jsd.debundle(src, tmp_path / "out")
    assert res.ok is False
    assert res.files_processed == 0


# ---------------------------------------------------------------------
# Processamento — comando, saída, cópia de contexto
# ---------------------------------------------------------------------

def test_debundle_processa_js_via_webcrack(tmp_path, monkeypatch):
    _disponivel(monkeypatch)
    src = _src_com(tmp_path, {"bundle.js": "(function(m){})([])"})
    out = tmp_path / "out"
    chamadas = []

    def _fake_run(cmd, **kwargs):
        chamadas.append([str(x) for x in cmd])
        i = cmd.index("-o")
        sub = Path(cmd[i + 1])
        sub.mkdir(parents=True, exist_ok=True)
        (sub / "deobfuscated.js").write_text("module.exports = function (x) { return x; };", encoding="utf-8")
        return _ok_tool()

    monkeypatch.setattr(jsd, "run_external_tool", _fake_run)
    res = jsd.debundle(src, out)

    assert res.ok is True
    assert res.files_processed == 1
    # comando: node + cli + -o + -f
    cmd = chamadas[0]
    assert cmd[0] == "/usr/bin/node"
    assert "/opt/webcrack/cli.js" in cmd
    assert "-o" in cmd and "-f" in cmd
    # saída legível existe sob out
    assert list(out.rglob("deobfuscated.js"))


def test_debundle_remove_bundle_json_e_deobfuscated_redundante(tmp_path, monkeypatch):
    """Quando webcrack DESEMPACOTA (gera index.js + módulos), o deobfuscated.js
    monolítico e o bundle.json (metadado) são redundantes → removidos."""
    _disponivel(monkeypatch)
    src = _src_com(tmp_path, {"bundle.js": "x"})
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        i = cmd.index("-o")
        sub = Path(cmd[i + 1]); sub.mkdir(parents=True, exist_ok=True)
        (sub / "deobfuscated.js").write_text("// monolito", encoding="utf-8")
        (sub / "bundle.json").write_text("{}", encoding="utf-8")
        (sub / "index.js").write_text("require('./1.js')", encoding="utf-8")
        (sub / "1.js").write_text("module.exports = function (x, y) { return x + y; };", encoding="utf-8")
        return _ok_tool()

    monkeypatch.setattr(jsd, "run_external_tool", _fake_run)
    jsd.debundle(src, out)

    assert not list(out.rglob("bundle.json")), "bundle.json (metadado) deveria ser removido"
    assert not list(out.rglob("deobfuscated.js")), "deobfuscated.js redundante deveria ser removido quando há módulos"
    assert list(out.rglob("index.js")) and list(out.rglob("1.js"))


def test_debundle_mantem_deobfuscated_quando_nao_desempacotou(tmp_path, monkeypatch):
    """Rollup/Vite: webcrack só unminifica (deobfuscated.js), sem módulos → mantém."""
    _disponivel(monkeypatch)
    src = _src_com(tmp_path, {"vite.js": "x"})
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        i = cmd.index("-o")
        sub = Path(cmd[i + 1]); sub.mkdir(parents=True, exist_ok=True)
        (sub / "deobfuscated.js").write_text("const readable = 1;", encoding="utf-8")
        return _ok_tool()

    monkeypatch.setattr(jsd, "run_external_tool", _fake_run)
    res = jsd.debundle(src, out)

    assert res.files_processed == 1
    assert list(out.rglob("deobfuscated.js"))


def test_debundle_copia_nao_js(tmp_path, monkeypatch):
    _disponivel(monkeypatch)
    src = _src_com(tmp_path, {"a.js": "x", "package.json": '{"name":"x"}'})
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        i = cmd.index("-o"); sub = Path(cmd[i + 1]); sub.mkdir(parents=True, exist_ok=True)
        (sub / "deobfuscated.js").write_text("const a = 1;", encoding="utf-8")
        return _ok_tool()

    monkeypatch.setattr(jsd, "run_external_tool", _fake_run)
    jsd.debundle(src, out)
    assert (out / "package.json").read_text(encoding="utf-8") == '{"name":"x"}'


def test_debundle_cap_de_arquivos(tmp_path, monkeypatch):
    _disponivel(monkeypatch)
    src = _src_com(tmp_path, {f"f{i}.js": "x" for i in range(5)})
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        i = cmd.index("-o"); sub = Path(cmd[i + 1]); sub.mkdir(parents=True, exist_ok=True)
        (sub / "deobfuscated.js").write_text("const a = 1;", encoding="utf-8")
        return _ok_tool()

    monkeypatch.setattr(jsd, "run_external_tool", _fake_run)
    res = jsd.debundle(src, out, max_files=2)
    assert res.files_processed == 2


def test_debundle_falha_nao_levanta(tmp_path, monkeypatch):
    _disponivel(monkeypatch)
    src = _src_com(tmp_path, {"a.js": "x"})
    monkeypatch.setattr(jsd, "run_external_tool",
                        lambda *a, **k: external_tool.ToolResult(ok=False, error="boom"))
    res = jsd.debundle(src, tmp_path / "out")
    assert res.ok is False
    assert res.files_processed == 0
