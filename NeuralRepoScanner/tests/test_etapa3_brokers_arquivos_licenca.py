"""Etapa 3 (brokers_arquivos) — vcs-sources#10: classificação de licença nunca era gravada.

Bug: a Sprint 33.C criou `license_detector` (tiers permissive/copyleft/
restricted/unknown), a coluna `licenca_info_json` e o badge do histórico, mas
nenhum código de produção chamava o detector: 0 de 542 análises tinham o campo
e o badge nunca aparecia.

Parte corrigida aqui (arquivos deste lote): os coletores de metadados já
devolvem `licenca_info_json` — GitHub pelo objeto `license` da API, Hugging
Face pela licença do card/tags — e o roadmap_broker grava o campo nos repos que
ele mesmo cadastra. Copiar o campo para `data` nos runners do app.py é pedido
cruzado. Rede sempre mockada.
"""
from __future__ import annotations

import json

import pytest


class _Resp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self.ok = status_code == 200
        self._payload = payload if payload is not None else {}
        self.text = ""
        self.headers = {}

    def json(self):
        return self._payload


def _github_com_licenca(monkeypatch, licenca):
    import backend.github_scanner as gs

    def _fake(url, headers=None, max_retries=2, max_bytes=0):
        if url == "https://api.github.com/repos/o/r":
            return _Resp(200, {"name": "r", "description": "d", "default_branch": "main", "license": licenca})
        return _Resp(404)

    monkeypatch.setattr(gs, "_request_with_retry", _fake)


@pytest.mark.parametrize("licenca,tier,identificador", [
    ({"key": "mit", "spdx_id": "MIT", "name": "MIT License"}, "permissive", "MIT"),
    ({"key": "gpl-3.0", "spdx_id": "GPL-3.0", "name": "GNU General Public License v3.0"}, "copyleft", "GPL-3.0"),
    ({"key": "other", "spdx_id": "NOASSERTION", "name": "Other"}, "unknown", "NOASSERTION"),
    (None, "unknown", ""),
])
def test_detalhes_do_github_trazem_a_licenca_classificada(monkeypatch, licenca, tier, identificador):
    from backend.github_scanner import get_repo_details

    _github_com_licenca(monkeypatch, licenca)
    det = get_repo_details("https://github.com/o/r")

    info = json.loads(det["licenca_info_json"])
    assert info["tier"] == tier
    assert info["identifier"] == identificador
    assert info["source"] == "github_api"
    assert info["commercial_safe"] is (tier == "permissive")


@pytest.mark.parametrize("card,tags,tier", [
    ({"license": "apache-2.0"}, [], "permissive"),
    ({}, ["license:agpl-3.0"], "copyleft"),
    ({}, [], "unknown"),
])
def test_metadados_do_hf_trazem_a_licenca_classificada(monkeypatch, card, tags, tier):
    import backend.hf_scanner as hf

    monkeypatch.setattr(hf, "safe_get", lambda url, **k: _Resp(200, {
        "id": "org/modelo", "author": "org", "cardData": card, "tags": tags}))

    meta = hf.get_hf_metadata("https://huggingface.co/org/modelo")

    info = json.loads(meta["licenca_info_json"])
    assert info["tier"] == tier and info["source"] == "metadata"


def test_roadmap_broker_grava_a_licenca_do_repo_que_cadastra(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend import roadmap_broker
    from backend.database import Base, RepositorioAnalisado
    from backend.routers.history import _repo_to_dict

    proj = tmp_path / "Proj"
    proj.mkdir()
    (proj / "Roadmap_de_Necessidades_Proj.md").write_bytes(
        b"# Roadmap\n\n### Pedido do Proj: [Busca]\n\n- **Desafio A**: Preciso de busca.\n\n**Status**: Aberto\n")
    engine = create_engine(f"sqlite:///{tmp_path / 'rb.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Sessao = sessionmaker(bind=engine)
    licenca = json.dumps({"identifier": "MIT", "tier": "permissive", "commercial_safe": True,
                          "alert": "", "source": "github_api"})

    monkeypatch.setattr(roadmap_broker, "PROJECTS_PATH", str(tmp_path))
    monkeypatch.setattr(roadmap_broker, "SessionLocal", Sessao)
    monkeypatch.setattr(roadmap_broker, "_call_ollama", lambda *a, **k: {"success": True, "data": ["busca"]})
    monkeypatch.setattr(roadmap_broker, "search_github", lambda q, limit=5: [
        {"name": "busca", "url": "https://github.com/o/busca", "description": "d", "stars": 5}])
    monkeypatch.setattr(roadmap_broker, "search_huggingface", lambda q, limit=3: [])
    monkeypatch.setattr(roadmap_broker, "get_repo_details", lambda url: {
        "url": url, "name": "busca", "readme": "", "file_tree": [], "licenca_info_json": licenca})
    monkeypatch.setattr(roadmap_broker, "analyze_repository", lambda det, ctx: {
        "success": True, "data": {"repositorio": "busca", "descricao_simplificada": "Busca"}})
    monkeypatch.setattr(roadmap_broker, "_rerankar_solucoes", lambda s, *a, **k: s)
    monkeypatch.setattr(roadmap_broker, "traduzir_solucoes_para_ptbr", lambda s: s)
    monkeypatch.setattr(roadmap_broker, "read_local_context", lambda *a, **k: "")

    try:
        res = roadmap_broker.scan_and_process_roadmaps()
        assert res["erros"] == [] and len(res["processados"]) == 1
        db = Sessao()
        try:
            repo = db.query(RepositorioAnalisado).filter_by(url="https://github.com/o/busca").one()
            assert repo.licenca_info_json == licenca
            assert _repo_to_dict(repo)["licenca_info"]["tier"] == "permissive"
        finally:
            db.close()
    finally:
        engine.dispose()
