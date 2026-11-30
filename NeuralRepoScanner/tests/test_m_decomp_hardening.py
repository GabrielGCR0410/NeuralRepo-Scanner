"""Testes de regressao — endurecimento dos descompiladores (grupo DECOMP).

Cobre tres correcoes de seguranca/robustez na 3a capacidade (descompilar
.NET/Java/Python congelado), todas em `backend/unpackers/decompilers/` + o
`router.py`:

  * M-2 (env herdado com segredos): `run_external_tool` NUNCA repassa o
    `os.environ` inteiro ao subprocess. Monta um env de allowlist e jamais
    propaga `*_TOKEN`/`*_API_KEY`/`*_KEY` — nem na allowlist, nem via override
    legitimo do caller. Um binario NAO confiavel jamais deve enxergar segredos.
  * M-8 (sem cap de volume de saida): apos a ferramenta rodar, medimos o volume
    emitido em `out_dir`; estourou o teto (bytes ou contagem) -> `ok=False`,
    `out_dir` apagado -> o router degrada para o Inventario.
  * M-13 (out_dir stale): antes do `mkdir` do destino determinISTICO, removemos
    qualquer residuo de uma execucao anterior, para que `files_recovered` conte
    SO o que a corrida atual emitiu.

Determinismo / air-gapped: sem `ilspycmd`/`java`/CFR/`decompyle3` reais — o
subprocess e `run_external_tool` sao monkeypatchados; nenhuma rede, nenhum
binario externo. Estilo AAA, PT-BR.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

external_tool = pytest.importorskip(
    "backend.unpackers.decompilers.external_tool",
    reason="v2 — external_tool ainda nao implementado",
)
dotnet = pytest.importorskip(
    "backend.unpackers.decompilers.dotnet_decompiler",
    reason="v2 — dotnet_decompiler ainda nao implementado",
)
java = pytest.importorskip(
    "backend.unpackers.decompilers.java_decompiler",
    reason="v2 — java_decompiler ainda nao implementado",
)


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------

class _FakeCompleted:
    """Stub de `subprocess.CompletedProcess` (so o que `run_external_tool` le)."""

    def __init__(self):
        self.returncode = 0
        self.stdout = ""
        self.stderr = ""


def _make_dotnet_dir(tmp_path: Path) -> Path:
    d = tmp_path / "AppNet"
    d.mkdir()
    (d / "App.dll").write_bytes(b"MZ\x00\x00managed")
    (d / "App.runtimeconfig.json").write_text("{}", encoding="utf-8")
    return d


def _ok_tool_result():
    return external_tool.ToolResult(
        ok=True, stdout="", stderr="", returncode=0, timed_out=False, error=""
    )


# =====================================================================
# M-2 — env minimo: nada de segredos no subprocess
# =====================================================================

def test_m2_dado_segredos_no_ambiente_quando_run_external_tool_entao_subprocess_nao_os_ve(monkeypatch):
    # Arrange — ambiente do servidor cheio de segredos + uma chave allowlist.
    monkeypatch.setenv("GITHUB_TOKEN", "tok-secreto")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secreto")
    monkeypatch.setenv("XAI_API_KEY", "xai-secreto")
    monkeypatch.setenv("SOME_PRIVATE_KEY", "rsa-secreto")
    monkeypatch.setenv("PATH", os.environ.get("PATH", "") or "/usr/bin")

    capturado = {}

    def _fake_run(cmd, **kwargs):
        capturado["env"] = kwargs.get("env")
        return _FakeCompleted()

    # Patch do subprocess.run REAL usado internamente por run_external_tool.
    monkeypatch.setattr(external_tool.subprocess, "run", _fake_run)

    # Act
    external_tool.run_external_tool(["ferramenta", "arg"], timeout=5)

    # Assert — env foi passado (nao None = nao herda os.environ) e SEM segredos.
    env = capturado["env"]
    assert env is not None, "subprocess deve receber um env explicito, nunca None"
    assert "GITHUB_TOKEN" not in env
    assert "OPENAI_API_KEY" not in env
    assert "XAI_API_KEY" not in env
    assert "SOME_PRIVATE_KEY" not in env
    # Nenhuma chave de segredo, varrendo o env inteiro (defesa generica).
    for nome in env:
        assert not nome.upper().endswith(("_TOKEN", "_API_KEY", "_KEY"))
    # A allowlist legitima (PATH) atravessa.
    assert "PATH" in env


def test_m2_dado_override_legitimo_e_segredo_quando_run_external_tool_entao_so_legitimo_passa(monkeypatch):
    # Arrange — caller injeta JAVA_HOME (legitimo) e tenta colar um *_KEY (deve cair).
    monkeypatch.setenv("PATH", os.environ.get("PATH", "") or "/usr/bin")
    capturado = {}

    def _fake_run(cmd, **kwargs):
        capturado["env"] = kwargs.get("env")
        return _FakeCompleted()

    monkeypatch.setattr(external_tool.subprocess, "run", _fake_run)

    # Act
    external_tool.run_external_tool(
        ["java", "-version"],
        timeout=5,
        env={"JAVA_HOME": "/opt/java", "SNEAKY_API_KEY": "vazado"},
    )

    # Assert — override legitimo entra; o de segredo e descartado.
    env = capturado["env"]
    assert env.get("JAVA_HOME") == "/opt/java"
    assert "SNEAKY_API_KEY" not in env


def test_m2_build_minimal_env_nao_herda_chaves_fora_da_allowlist(monkeypatch):
    # Arrange — variavel arbitraria (nao-segredo, fora da allowlist) nao deve vazar.
    monkeypatch.setenv("MINHA_VAR_QUALQUER", "valor")
    monkeypatch.setenv("PATH", os.environ.get("PATH", "") or "/usr/bin")

    # Act
    env = external_tool._build_minimal_env()

    # Assert
    assert "MINHA_VAR_QUALQUER" not in env
    assert "PATH" in env


def test_m2_decompilador_dotnet_propaga_protecao_de_env(monkeypatch, tmp_path):
    # Arrange — descompilador real (dotnet) passa por run_external_tool, entao
    # herda a protecao M-2. Capturamos o env no subprocess.run real.
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setenv("PATH", os.environ.get("PATH", "") or "/usr/bin")
    monkeypatch.setattr(dotnet, "which_tool", lambda *a, **k: "/usr/bin/ilspycmd")

    capturado = {}
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        # Simula a ferramenta emitindo 1 .cs para o decompile contar.
        out.mkdir(parents=True, exist_ok=True)
        (out / "Program.cs").write_text("class P {}", encoding="utf-8")
        capturado["env"] = kwargs.get("env")
        return _FakeCompleted()

    monkeypatch.setattr(external_tool.subprocess, "run", _fake_run)

    # Act
    res = dotnet.decompile(_make_dotnet_dir(tmp_path), out, timeout=5)

    # Assert
    assert res.ok is True
    assert "GITHUB_TOKEN" not in capturado["env"]


# =====================================================================
# M-8 — cap de volume de saida -> ok=False + out_dir apagado
# =====================================================================

def test_m8_dado_saida_excede_cap_de_arquivos_quando_decompila_entao_ok_false_e_out_dir_limpo(monkeypatch, tmp_path):
    # Arrange — ferramenta "emite" varios .cs; cap de arquivos = 1 -> estoura.
    monkeypatch.setattr(dotnet, "which_tool", lambda *a, **k: "/usr/bin/ilspycmd")
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        out.mkdir(parents=True, exist_ok=True)
        for i in range(5):
            (out / f"F{i}.cs").write_text("class F {}", encoding="utf-8")
        return _ok_tool_result()

    monkeypatch.setattr(dotnet, "run_external_tool", _fake_run)

    # Act — cap explicito baixo dispara o estouro.
    res = dotnet.decompile(_make_dotnet_dir(tmp_path), out, timeout=5, max_files=1)

    # Assert — falha graciosa e a saida foi removida (nada stale fica para tras).
    assert res.ok is False
    assert res.files_recovered == 0
    assert "excede" in res.error
    assert not out.exists()


def test_m8_dado_saida_excede_cap_de_bytes_quando_decompila_entao_ok_false(monkeypatch, tmp_path):
    # Arrange — um .java grande estoura o cap de bytes (=10).
    monkeypatch.setattr(java, "is_available", lambda: True)
    monkeypatch.setattr(java, "which_tool", lambda *a, **k: "/usr/bin/java")
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        out.mkdir(parents=True, exist_ok=True)
        (out / "Big.java").write_text("X" * 5000, encoding="utf-8")
        return _ok_tool_result()

    monkeypatch.setattr(java, "run_external_tool", _fake_run)

    d = tmp_path / "AppJava"
    d.mkdir()
    (d / "app.jar").write_bytes(b"PK\x03\x04")

    # Act
    res = java.decompile(d, out, timeout=5, max_total_bytes=10)

    # Assert
    assert res.ok is False
    assert res.files_recovered == 0
    assert not out.exists()


def test_m8_dado_saida_dentro_do_cap_quando_decompila_entao_ok_true(monkeypatch, tmp_path):
    # Arrange — controle: dentro do cap, sucesso normal (nao regride o feliz).
    monkeypatch.setattr(dotnet, "which_tool", lambda *a, **k: "/usr/bin/ilspycmd")
    out = tmp_path / "out"

    def _fake_run(cmd, **kwargs):
        out.mkdir(parents=True, exist_ok=True)
        (out / "A.cs").write_text("class A {}", encoding="utf-8")
        return _ok_tool_result()

    monkeypatch.setattr(dotnet, "run_external_tool", _fake_run)

    # Act — caps generosos.
    res = dotnet.decompile(
        _make_dotnet_dir(tmp_path), out, timeout=5, max_files=100, max_total_bytes=10_000_000
    )

    # Assert
    assert res.ok is True
    assert res.files_recovered == 1
    assert out.exists()


# =====================================================================
# M-13 — out_dir limpo antes de re-executar (sem arquivos stale)
# =====================================================================

def test_m13_dado_out_dir_com_residuo_quando_re_decompila_entao_so_conta_a_corrida_atual(monkeypatch, tmp_path):
    # Arrange — out_dir ja contem .cs de uma "execucao anterior" (stale). A nova
    # corrida deve limpar isso ANTES de gerar, e contar SO os novos arquivos.
    monkeypatch.setattr(dotnet, "which_tool", lambda *a, **k: "/usr/bin/ilspycmd")
    out = tmp_path / "out"
    out.mkdir(parents=True)
    (out / "Stale1.cs").write_text("class S1 {}", encoding="utf-8")
    (out / "Stale2.cs").write_text("class S2 {}", encoding="utf-8")
    (out / "Stale3.cs").write_text("class S3 {}", encoding="utf-8")

    def _fake_run(cmd, **kwargs):
        # Apos o force_clean_dir + mkdir, o out_dir esta vazio: emitimos so 1 novo.
        assert not list(out.glob("Stale*.cs")), "out_dir nao foi limpo antes do run"
        out.mkdir(parents=True, exist_ok=True)
        (out / "Novo.cs").write_text("class Novo {}", encoding="utf-8")
        return _ok_tool_result()

    monkeypatch.setattr(dotnet, "run_external_tool", _fake_run)

    # Act
    res = dotnet.decompile(_make_dotnet_dir(tmp_path), out, timeout=5)

    # Assert — conta SO o arquivo da corrida atual, nada de stale.
    assert res.ok is True
    assert res.files_recovered == 1
    assert (out / "Novo.cs").exists()
    assert not (out / "Stale1.cs").exists()


def test_m13_force_clean_dir_remove_arvore_e_e_noop_quando_inexistente(tmp_path):
    # Arrange — diretorio com conteudo aninhado.
    alvo = tmp_path / "alvo"
    (alvo / "sub").mkdir(parents=True)
    (alvo / "sub" / "x.txt").write_text("conteudo", encoding="utf-8")

    # Act — remove a arvore inteira...
    external_tool.force_clean_dir(alvo)
    # ...e e no-op (sem levantar) quando o caminho nao existe.
    external_tool.force_clean_dir(alvo)

    # Assert
    assert not alvo.exists()
