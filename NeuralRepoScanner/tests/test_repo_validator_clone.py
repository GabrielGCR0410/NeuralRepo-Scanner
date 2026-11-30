"""Sprint 58.2 — repo-validator: clone de URL + cache isolado (A1)."""
from __future__ import annotations

from pathlib import Path

import backend.services.repo_validator as rv
from backend.unpackers.decompilers.external_tool import ToolResult


def test_normalizar_alvo_formatos():
    assert rv.normalizar_alvo("owner/repo") == ("owner", "repo")
    assert rv.normalizar_alvo("https://github.com/owner/repo") == ("owner", "repo")
    assert rv.normalizar_alvo("https://github.com/owner/repo.git") == ("owner", "repo")
    assert rv.normalizar_alvo("git@github.com:owner/repo.git") == ("owner", "repo")
    assert rv.normalizar_alvo("texto aleatorio sem repo") == (None, None)


def test_cache_base_usa_env(tmp_path, monkeypatch):
    monkeypatch.setenv("VALIDATOR_CACHE_DIR", str(tmp_path / "cache"))
    base = rv.cache_base()
    assert base == (tmp_path / "cache")
    assert base.is_dir()


def test_clonar_bloqueado_sem_rede(monkeypatch):
    monkeypatch.delenv("VALIDATOR_ALLOW_NETWORK", raising=False)
    out = rv.clonar("owner/repo")
    assert out["status"] == "bloqueado"
    assert "VALIDATOR_ALLOW_NETWORK" in out["motivo"]


def test_clonar_alvo_invalido(monkeypatch):
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")
    out = rv.clonar("?? nao e repo ??")
    assert out["status"] == "erro"


def test_clonar_ok_com_rede_mock(tmp_path, monkeypatch):
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")
    monkeypatch.setenv("VALIDATOR_CACHE_DIR", str(tmp_path / "cache"))
    chamadas = []

    def _fake(cmd, *, cwd=None, timeout=120, **k):
        chamadas.append(cmd)
        Path(cmd[-1]).mkdir(parents=True, exist_ok=True)  # simula o clone criando o dir
        return ToolResult(ok=True)

    monkeypatch.setattr(rv, "run_external_tool", _fake)
    out = rv.clonar("owner/repo")
    assert out["status"] == "ok"
    assert out["owner"] == "owner" and out["repo"] == "repo"
    assert rv.caminho_contido(out["repo_dir"], tmp_path / "cache")  # destino contido no cache
    assert chamadas[0][:3] == ["git", "clone", "--depth"]


def test_clonar_reuso_de_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")
    monkeypatch.setenv("VALIDATOR_CACHE_DIR", str(tmp_path / "cache"))
    (tmp_path / "cache" / "owner-repo").mkdir(parents=True)
    out = rv.clonar("owner/repo")
    assert out["status"] == "reuso"
    assert out["reused"] is True
