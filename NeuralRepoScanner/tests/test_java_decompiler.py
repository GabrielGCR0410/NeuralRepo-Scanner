"""Testes TDD — `backend/unpackers/decompilers/java_decompiler.py` (v2).

Descompila distribuicao Java (`.class`/`.jar` -> Java) via CFR (`java -jar cfr.jar`),
e o roteamento (kind=java -> descompila -> pipeline; indisponivel/falha ->
Inventario honesto).

>>> ESTADO: implementacao NAO existe ainda. `pytest.importorskip` mantem a suite
verde. Quando os modulos forem criados, estes testes ficam VERMELHOS (TDD).
Codificacao so sob autorizacao explicita.

Determinismo: sem `java`/CFR reais — `is_available`/`decompile`/`run_external_tool`
e o pipeline sao mockados. Estilo AAA, PT-BR.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

external_tool = pytest.importorskip(
    "backend.unpackers.decompilers.external_tool",
    reason="v2 — external_tool ainda nao implementado",
)
java = pytest.importorskip(
    "backend.unpackers.decompilers.java_decompiler",
    reason="v2 — java_decompiler ainda nao implementado (codificacao sob autorizacao)",
)


def _ok_tool_result():
    return external_tool.ToolResult(
        ok=True, stdout="", stderr="", returncode=0, timed_out=False, error=""
    )


def _make_java_dir(tmp_path: Path) -> Path:
    """Pasta com marcador Java (app.jar) -> classifica como JAVA."""
    d = tmp_path / "AppJava"
    d.mkdir()
    (d / "app.jar").write_bytes(b"PK\x03\x04 jar da aplicacao")
    return d


def _survey_java() -> dict:
    return {
        "project_type": "mixed", "total_files": 1, "binary_count": 1,
        "binaries_detected": [{"name": "app.jar", "path": "app.jar"}],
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
# is_available / degradacao graciosa
# ---------------------------------------------------------------------

def test_dado_java_ausente_quando_is_available_entao_false(monkeypatch):
    # Sem o executavel `java`, CFR nao roda -> indisponivel.
    monkeypatch.setattr(java, "which_tool", lambda *a, **k: None)
    assert java.is_available() is False


def test_dado_ferramenta_ausente_quando_decompila_entao_ok_false_sem_levantar(monkeypatch, tmp_path):
    monkeypatch.setattr(java, "is_available", lambda: False)
    res = java.decompile(_make_java_dir(tmp_path), tmp_path / "out", timeout=30)
    assert res.ok is False
    assert res.files_recovered == 0


# ---------------------------------------------------------------------
# Sucesso — conta os .java emitidos pelo CFR
# ---------------------------------------------------------------------

def test_dado_cfr_ok_quando_emite_java_entao_files_recovered_conta(monkeypatch, tmp_path):
    monkeypatch.setattr(java, "is_available", lambda: True)
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        # CFR "emitiria" os .java em out_dir; alem disso o comando deve ser lista
        # com `java` (literal ou caminho p/ java[.exe]) e `-jar` (sem shell).
        assert isinstance(cmd, list)
        assert any(Path(str(x)).stem == "java" or str(x) == "java" for x in cmd)
        assert "-jar" in cmd
        out.mkdir(parents=True, exist_ok=True)
        (out / "Main.java").write_text("class Main {}", encoding="utf-8")
        (out / "Util.java").write_text("class Util {}", encoding="utf-8")
        return _ok_tool_result()

    monkeypatch.setattr(java, "run_external_tool", _fake_run)

    res = java.decompile(_make_java_dir(tmp_path), out, timeout=30)

    assert res.ok is True
    assert res.files_recovered == 2


# ---------------------------------------------------------------------
# Roteamento (v2-S5) — kind=java
# ---------------------------------------------------------------------

def test_dado_kind_java_com_descompilador_ok_quando_roteia_entao_pipeline_na_fonte(monkeypatch, tmp_path):
    from backend.unpackers.router import route_local_target

    d = _make_java_dir(tmp_path)
    out = tmp_path / "ws" / "decomp_java"
    out.mkdir(parents=True)
    (out / "Main.java").write_text("class Main {}", encoding="utf-8")

    monkeypatch.setattr(java, "is_available", lambda: True)
    monkeypatch.setattr(java, "decompile", lambda *a, **k: external_tool.DecompileResult(
        ok=True, out_dir=out, files_recovered=1, tool="cfr",
        tool_version="0.152", partial=False, error=""))
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = route_local_target(str(d), _survey_java(), orch, "completo")

    orch.execute_full_pipeline.assert_called_once()
    _, kwargs = orch.execute_full_pipeline.call_args
    assert Path(kwargs["local_path"]) == out
    assert kwargs["repo_name_override"] == token
    assert result["program_kind"] == "java"


def test_dado_kind_java_com_descompilador_indisponivel_quando_roteia_entao_inventario(monkeypatch, tmp_path):
    from backend.unpackers.router import route_local_target

    d = _make_java_dir(tmp_path)
    monkeypatch.setattr(java, "is_available", lambda: False)
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = route_local_target(str(d), _survey_java(), orch, "completo")

    orch.execute_full_pipeline.assert_not_called()
    assert result["status"] == "Inventario"
    assert result["program_kind"] == "java"


# ---------------------------------------------------------------------
# BUG-TO-TEST (correcao 2026-06-10): CFR so aceita .class/.jar (ARQUIVO),
# nunca um diretorio. O wrapper passava `str(target_dir)` (o diretorio) ->
# CFR falhava ("Acesso negado") -> 0 .java -> Inventario. Estes testes exigem
# que o alvo enviado ao CFR seja sempre um arquivo .jar/.class.
# ---------------------------------------------------------------------

def test_dado_dir_com_jar_quando_decompila_entao_passa_o_arquivo_jar_nao_o_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(java, "is_available", lambda: True)
    d = _make_java_dir(tmp_path)  # contem app.jar
    out = tmp_path / "out"
    capturado = {}

    def _fake_run(cmd, **kwargs):
        capturado["cmd"] = [str(x) for x in cmd]
        out.mkdir(parents=True, exist_ok=True)
        (out / "App.java").write_text("class App {}", encoding="utf-8")
        return _ok_tool_result()

    monkeypatch.setattr(java, "run_external_tool", _fake_run)
    res = java.decompile(d, out, timeout=30)

    assert res.ok is True
    cmd = capturado["cmd"]
    assert str(d) not in cmd, "passou o DIRETORIO ao CFR (bug); CFR rejeita diretorio"
    assert any(t.lower().endswith(".jar") for t in cmd), "deve passar o arquivo .jar"


def test_dado_dir_so_com_class_quando_decompila_entao_passa_cada_class(monkeypatch, tmp_path):
    monkeypatch.setattr(java, "is_available", lambda: True)
    d = tmp_path / "ClassesApp"
    (d / "pkg").mkdir(parents=True)
    (d / "Main.class").write_bytes(b"\xca\xfe\xba\xbe\x00\x00\x00")
    (d / "pkg" / "Util.class").write_bytes(b"\xca\xfe\xba\xbe\x00\x00\x00")
    out = tmp_path / "out"
    chamadas = []

    def _fake_run(cmd, **kwargs):
        toks = [str(x) for x in cmd]
        chamadas.append(toks)
        out.mkdir(parents=True, exist_ok=True)
        alvo = next(t for t in toks if t.lower().endswith(".class"))
        nome = Path(alvo).stem
        (out / f"{nome}.java").write_text(f"class {nome} {{}}", encoding="utf-8")
        return _ok_tool_result()

    monkeypatch.setattr(java, "run_external_tool", _fake_run)
    res = java.decompile(d, out, timeout=30)

    assert res.ok is True
    assert res.files_recovered == 2
    for toks in chamadas:
        assert str(d) not in toks, "passou o DIRETORIO ao CFR (bug)"
        assert any(t.lower().endswith(".class") for t in toks)


def test_dado_dir_sem_class_nem_jar_quando_decompila_entao_ok_false(monkeypatch, tmp_path):
    monkeypatch.setattr(java, "is_available", lambda: True)
    d = tmp_path / "Vazio"
    d.mkdir()
    (d / "leiame.txt").write_text("sem bytecode aqui", encoding="utf-8")
    res = java.decompile(d, tmp_path / "out", timeout=30)
    assert res.ok is False
    assert res.files_recovered == 0


# NOTA (golden test real): durante a implementacao (v2-S3), adicionar um teste
# `@pytest.mark.skipif(not java.is_available())` que descompila um .jar minusculo
# REAL e assevera que recupera >=1 .java com conteudo conhecido.
@pytest.mark.skipif(not java.is_available(), reason="CFR/java reais ausentes (air-gapped)")
def test_golden_real_cfr_descompila_class(tmp_path):
    """Golden real: compila um .class via javac e descompila com o CFR de verdade."""
    import shutil
    import subprocess

    javac = shutil.which("javac")
    java_path = None
    import os as _os
    jp = _os.environ.get("JAVA_PATH")
    if jp and Path(jp).is_file():
        javac = str(Path(jp).with_name("javac.exe")) if Path(jp).with_name("javac.exe").is_file() else javac
    if not javac:
        pytest.skip("javac ausente para gerar o .class de teste")

    src = tmp_path / "Hello.java"
    src.write_text('public class Hello { public static void main(String[] a){ System.out.println("oi"); } }',
                   encoding="utf-8")
    subprocess.run([javac, str(src)], cwd=str(tmp_path), check=True, timeout=120)
    (tmp_path / "Hello.java").unlink()

    out = tmp_path / "out"
    res = java.decompile(tmp_path, out, timeout=120)
    assert res.ok is True
    assert res.files_recovered >= 1
    textos = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in out.rglob("*.java"))
    assert "class Hello" in textos
