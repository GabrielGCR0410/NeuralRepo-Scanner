"""Testes TDD — Sprint 57: wrapper do de-bundler wakaru (Rust, esbuild-aware).

`backend/unpackers/js_wakaru` invoca o `wakaru --unpack -o <dir> --force <f>` em
subprocess seguro para DESEMPACOTAR bundles webpack/browserify/**esbuild**/Bun/etc.
em módulos. É o debundler PREFERIDO (superset do webcrack). Determinístico/air-gapped.
GATED por `ENABLE_JS_DEBUNDLE` (default ON). Fail-secure. Mock de which_tool/run_external_tool.

Caso wakaru-específico: o wakaru sai com exit code 1 em "parser recovery" (top-level
await etc.) AINDA emitindo a saída → o sucesso é medido por ARQUIVOS, não pelo exit.
"""
from __future__ import annotations

from pathlib import Path

import pytest

jw = pytest.importorskip("backend.unpackers.js_wakaru")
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
    monkeypatch.setattr(jw, "which_tool", lambda *a, **k: "/opt/wakaru/wakaru.exe")
    monkeypatch.setenv("WAKARU_BIN", "/opt/wakaru/wakaru.exe")


# --- gate / disponibilidade ---

def test_gate_ligado_por_padrao(monkeypatch):
    monkeypatch.delenv("ENABLE_JS_DEBUNDLE", raising=False)
    assert jw.wakaru_enabled() is True


def test_gate_desligavel(monkeypatch):
    monkeypatch.setenv("ENABLE_JS_DEBUNDLE", "false")
    assert jw.wakaru_enabled() is False


def test_is_available_falso_sem_bin(monkeypatch):
    monkeypatch.setattr(jw, "which_tool", lambda *a, **k: None)
    assert jw.is_available() is False


def test_indisponivel_retorna_ok_false(tmp_path, monkeypatch):
    monkeypatch.setattr(jw, "which_tool", lambda *a, **k: None)
    src = _src_com(tmp_path, {"a.js": "var x=1"})
    res = jw.debundle(src, tmp_path / "out")
    assert res.ok is False
    assert res.files_processed == 0


# --- processamento ---

def test_processa_js_via_wakaru(tmp_path, monkeypatch):
    _disponivel(monkeypatch)
    src = _src_com(tmp_path, {"bundle.js": "(function(){})()"})
    out = tmp_path / "out"
    chamadas = []

    def _fake_run(cmd, **kwargs):
        chamadas.append([str(x) for x in cmd])
        i = cmd.index("-o")
        sub = Path(cmd[i + 1]); sub.mkdir(parents=True, exist_ok=True)
        (sub / "mod.js").write_text("const a = 1;", encoding="utf-8")
        return _ok_tool()

    monkeypatch.setattr(jw, "run_external_tool", _fake_run)
    res = jw.debundle(src, out)

    assert res.ok is True
    assert res.files_processed == 1
    cmd = chamadas[0]
    assert cmd[0] == "/opt/wakaru/wakaru.exe"
    assert "--unpack" in cmd and "-o" in cmd and "--force" in cmd
    assert list(out.rglob("mod.js"))


def test_sucesso_mesmo_com_exit_nao_zero(tmp_path, monkeypatch):
    """wakaru sai 1 em parser-recovery (top-level await) ainda emitindo módulos —
    o sucesso é medido por SAÍDA, não pelo exit code."""
    _disponivel(monkeypatch)
    src = _src_com(tmp_path, {"index.js": "x"})
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        i = cmd.index("-o"); sub = Path(cmd[i + 1]); sub.mkdir(parents=True, exist_ok=True)
        (sub / "JYn.js").write_text("export const x = 1;", encoding="utf-8")
        return external_tool.ToolResult(ok=False, returncode=1, error="parser recovered")

    monkeypatch.setattr(jw, "run_external_tool", _fake_run)
    res = jw.debundle(src, out)
    assert res.ok is True
    assert res.files_processed == 1


def test_copia_nao_js(tmp_path, monkeypatch):
    _disponivel(monkeypatch)
    src = _src_com(tmp_path, {"a.js": "x", "package.json": '{"name":"x"}'})
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        i = cmd.index("-o"); sub = Path(cmd[i + 1]); sub.mkdir(parents=True, exist_ok=True)
        (sub / "mod.js").write_text("const a = 1;", encoding="utf-8")
        return _ok_tool()

    monkeypatch.setattr(jw, "run_external_tool", _fake_run)
    jw.debundle(src, out)
    assert (out / "package.json").read_text(encoding="utf-8") == '{"name":"x"}'


def test_cap_de_arquivos(tmp_path, monkeypatch):
    _disponivel(monkeypatch)
    src = _src_com(tmp_path, {f"f{i}.js": "x" for i in range(5)})
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        i = cmd.index("-o"); sub = Path(cmd[i + 1]); sub.mkdir(parents=True, exist_ok=True)
        (sub / "mod.js").write_text("const a = 1;", encoding="utf-8")
        return _ok_tool()

    monkeypatch.setattr(jw, "run_external_tool", _fake_run)
    res = jw.debundle(src, out, max_files=2)
    assert res.files_processed == 2


def test_falha_sem_saida_copia_cru(tmp_path, monkeypatch):
    _disponivel(monkeypatch)
    src = _src_com(tmp_path, {"a.js": "x"})
    out = tmp_path / "out"
    monkeypatch.setattr(jw, "run_external_tool",
                        lambda *a, **k: external_tool.ToolResult(ok=False, error="boom"))
    res = jw.debundle(src, out)
    assert res.ok is False
    assert res.files_processed == 0
    assert (out / "a.js").exists()  # copiado cru (contexto)
