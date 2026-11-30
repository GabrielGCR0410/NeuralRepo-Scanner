"""Sprint 49 Bloco 1 — Ancoragem doc↔código no manifest.json (TDD, RED→GREEN).

Problema: `_write_manifest` hasheia apenas os ARTEFATOS gerados — nada ancora
a documentação ao snapshot do código que foi escaneado. Auditar "este
Blueprint descreve qual versão do código?" era impossível pelos artefatos.

Fix sob teste: `_write_manifest(sdd_dir, repo_path=None)` ganha o bloco
`source` com `commit_hash` (git rev-parse HEAD, fail-safe) + `source_digest`
(SHA-256 da lista ordenada `(relpath, size, mtime_ns)` percorrida com a mesma
poda segura dos demais walkers) + contagem e flag de truncamento honesta.
Regressão zero: sem `repo_path`, o manifest é byte-equivalente ao legado.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from backend.reversa_orchestrator import ReversaOrchestrator
import backend.reversa_orchestrator as orch_mod

_GIT_DISPONIVEL = shutil.which("git") is not None


@pytest.fixture
def orch(tmp_path):
    return ReversaOrchestrator(
        workspace_dir=tmp_path / "ws",
        sdd_base=tmp_path / "sdd",
        state_base=tmp_path / "state",
    )


@pytest.fixture
def sdd_dir(orch):
    d = orch.sdd_base / "repo_teste"
    d.mkdir(parents=True)
    (d / "Blueprint_Reversa_repo_teste.md").write_text("# Blueprint\nReal.", encoding="utf-8")
    return d


@pytest.fixture
def fonte(tmp_path):
    """Diretório-fonte mínimo (o 'repo escaneado')."""
    repo = tmp_path / "fonte"
    (repo / "billing").mkdir(parents=True)
    (repo / "billing" / "invoice.py").write_text(
        "class InvoiceProcessor:\n    def calcular(self):\n        return 42\n",
        encoding="utf-8",
    )
    (repo / "main.py").write_text("print('ola')\n", encoding="utf-8")
    return repo


def _le_manifest(sdd_dir) -> dict:
    return json.loads((sdd_dir / "manifest.json").read_text(encoding="utf-8"))


def _git(repo, *args) -> str:
    out = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, timeout=30, check=True,
    )
    return out.stdout.strip()


# ---------------------------------------------------------------------------
# commit_hash
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not _GIT_DISPONIVEL, reason="git não disponível no PATH")
def test_manifest_inclui_commit_hash_em_repo_git(orch, sdd_dir, fonte):
    _git(fonte, "init")
    _git(fonte, "config", "user.email", "t@t.local")
    _git(fonte, "config", "user.name", "Teste")
    _git(fonte, "add", ".")
    _git(fonte, "commit", "-m", "commit inicial")
    head = _git(fonte, "rev-parse", "HEAD")

    orch._write_manifest(sdd_dir, repo_path=str(fonte))

    source = _le_manifest(sdd_dir).get("source")
    assert source, "manifest deve ganhar o bloco 'source' quando repo_path é passado"
    assert source["commit_hash"] == head


def test_manifest_sem_git_grava_commit_none_sem_quebrar(orch, sdd_dir, fonte):
    """Pasta local sem .git é caso NORMAL (scan_local/upload): commit None,
    digest presente, manifest gravado sem erro."""
    orch._write_manifest(sdd_dir, repo_path=str(fonte))

    manifest = _le_manifest(sdd_dir)
    source = manifest.get("source")
    assert source is not None
    assert source["commit_hash"] is None
    assert source["source_digest"], "digest da fonte deve existir mesmo sem git"
    # Artefatos continuam hasheados como antes
    assert "Blueprint_Reversa_repo_teste.md" in manifest["files"]


# ---------------------------------------------------------------------------
# source_digest — sensível a mudança, estável sem mudança, cego ao podado
# ---------------------------------------------------------------------------

def test_manifest_source_digest_muda_quando_fonte_muda(orch, sdd_dir, fonte):
    orch._write_manifest(sdd_dir, repo_path=str(fonte))
    digest_antes = _le_manifest(sdd_dir)["source"]["source_digest"]

    # Mudança de TAMANHO (não depende de resolução de mtime do filesystem)
    (fonte / "main.py").write_text("print('ola')\nprint('mudou')\n", encoding="utf-8")

    orch._write_manifest(sdd_dir, repo_path=str(fonte))
    digest_depois = _le_manifest(sdd_dir)["source"]["source_digest"]
    assert digest_antes != digest_depois


def test_manifest_source_digest_estavel_sem_mudanca(orch, sdd_dir, fonte):
    orch._write_manifest(sdd_dir, repo_path=str(fonte))
    d1 = _le_manifest(sdd_dir)["source"]["source_digest"]
    orch._write_manifest(sdd_dir, repo_path=str(fonte))
    d2 = _le_manifest(sdd_dir)["source"]["source_digest"]
    assert d1 == d2


def test_manifest_digest_ignora_pastas_podadas(orch, sdd_dir, fonte):
    """`node_modules`/`.git` são podados pelos walkers do projeto — lixo ali
    não pode mudar a identidade da fonte."""
    orch._write_manifest(sdd_dir, repo_path=str(fonte))
    digest_antes = _le_manifest(sdd_dir)["source"]["source_digest"]

    (fonte / "node_modules").mkdir()
    (fonte / "node_modules" / "lixo.js").write_text("x", encoding="utf-8")
    (fonte / ".git").mkdir(exist_ok=True)
    (fonte / ".git" / "interno").write_text("y", encoding="utf-8")

    orch._write_manifest(sdd_dir, repo_path=str(fonte))
    digest_depois = _le_manifest(sdd_dir)["source"]["source_digest"]
    assert digest_antes == digest_depois


# ---------------------------------------------------------------------------
# Regressão zero + fail-safe
# ---------------------------------------------------------------------------

def test_manifest_sem_repo_path_mantem_comportamento_legado(orch, sdd_dir):
    """Chamada legada (sem repo_path) → manifest SEM bloco source, com a
    mesma estrutura de antes (generated_at + files)."""
    manifest = orch._write_manifest(sdd_dir)
    assert "source" not in manifest
    assert "source" not in _le_manifest(sdd_dir)
    assert "generated_at" in manifest
    assert "files" in manifest


def test_manifest_anchor_erro_nao_quebra_gravacao(orch, sdd_dir, fonte, monkeypatch):
    """Fail-safe: erro inesperado no anchoring NÃO pode impedir a gravação do
    manifest dos artefatos (gravação de artefatos nunca quebra)."""
    def _explode(*a, **k):
        raise RuntimeError("falha simulada no digest")

    monkeypatch.setattr(orch_mod, "_source_digest", _explode)

    manifest = orch._write_manifest(sdd_dir, repo_path=str(fonte))

    assert (sdd_dir / "manifest.json").exists()
    assert "files" in manifest
    source = manifest.get("source") or {}
    assert "error" in source, "o erro deve ficar registrado de forma honesta no bloco source"
