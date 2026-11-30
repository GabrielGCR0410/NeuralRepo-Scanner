"""Etapa 2 — testes dos pedidos cruzados resolvidos na integração.

Cada teste cobre uma mudança feita FORA do arquivo de posse do agente que a
pediu (os agentes trabalharam com posse exclusiva de arquivos).
"""
from __future__ import annotations

import json

from fastapi.testclient import TestClient


def _pasta_com_dono(base, nome: str, url: str) -> None:
    pasta = base / nome
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / "manifest.json").write_text(
        json.dumps({"source": {"source_url": url}}), encoding="utf-8")
    for i in range(3):
        (pasta / f"artefato_{i}.md").write_text("conteúdo " * 50, encoding="utf-8")


def test_open_folder_usa_identidade_do_pipeline_para_homonimos(monkeypatch):
    """open_folder abre a pasta do MESMO owner da URL, não a do homônimo.

    Pedido cruzado do agente `orquestrador`: com `_safe_repo_name(url)` (último
    segmento da URL), a URL de anthropics/skills abria a pasta `skills` de outro
    owner, embora os artefatos dela vivam em `skills__anthropics`.
    """
    import os

    import backend.reversa_orchestrator as ro
    from backend.app import app

    orch = ro.get_default_orchestrator()
    _pasta_com_dono(orch.sdd_base, "skills", "https://github.com/outro-owner/skills")
    _pasta_com_dono(orch.sdd_base, "skills__anthropics", "https://github.com/anthropics/skills")
    abertas: list[str] = []
    monkeypatch.setattr(os, "startfile", lambda p: abertas.append(p), raising=False)

    client = TestClient(app)
    r = client.post("/api/reversa/open_folder", json={"url": "https://github.com/anthropics/skills"})
    assert r.status_code == 200, r.text
    assert r.json()["path"].endswith("skills__anthropics")

    r2 = client.post("/api/reversa/open_folder", json={"url": "https://github.com/outro-owner/skills"})
    assert r2.status_code == 200, r2.text
    assert r2.json()["path"].endswith(os.sep + "skills")


class _Repo:
    """Linha do histórico mínima para aplicar_rev_data (só atributos)."""
    sdd_spec_md = "SDD antigo, longo e detalhado " * 20
    domain_md = "Domínio antigo detalhado " * 20
    regras_negocio_json = '{"regras": ["regra antiga detalhada"] }' * 5
    reversa_doc_level = reversa_status = reversa_artifacts_dir = reversa_state_json = ""


def test_aplicar_rev_data_mantem_doc_mais_completo_quando_a_fonte_e_a_mesma():
    from backend.services.repo_persistence import aplicar_rev_data

    repo = _Repo()
    aplicar_rev_data(repo, {"sdd_md": "SDD novo curto", "status": "Sucesso"}, "completo")
    assert repo.sdd_spec_md.startswith("SDD antigo")  # keep-most-complete preservado


def test_aplicar_rev_data_substitui_docs_quando_a_fonte_mudou():
    """Pedido cruzado do agente `orquestrador` (reversa-orch#0): com `fonte_mudou`
    os docs novos substituem os antigos (que descrevem o código anterior), mas um
    doc novo VAZIO continua não apagando nada."""
    from backend.services.repo_persistence import aplicar_rev_data

    repo = _Repo()
    aplicar_rev_data(repo, {"sdd_md": "SDD novo curto", "domain_md": "",
                            "regras_negocio": ["regra nova"], "fonte_mudou": True,
                            "status": "Sucesso"}, "completo")
    assert repo.sdd_spec_md == "SDD novo curto"
    assert repo.domain_md.startswith("Domínio antigo")  # novo vazio não apaga
    assert "regra nova" in repo.regras_negocio_json


def test_aceitar_atualizacao_regenera_a_reversa(tmp_path, monkeypatch):
    """Pedido cruzado do agente `orquestrador`: aceitar a atualização dispara a RE
    com `regenerar=True`, e o runner repassa o flag ao pipeline."""
    import backend.app as app
    from tests.test_accept_update import _add_repo, _client, _iso_db

    db_module, TS = _iso_db(tmp_path, monkeypatch)
    rid = _add_repo(TS, db_module, url="https://github.com/a/b", nome="b", update_pendente=True)
    chamadas: list = []
    monkeypatch.setattr(app, "_reversa_single_runner", lambda *a, **k: chamadas.append((a, k)))
    resp = _client().post(f"/api/reversa/accept_update/{rid}", json={"accept": True})
    assert resp.status_code == 200, resp.text
    assert chamadas and chamadas[0][1].get("regenerar") is True
    # Etapa 4 (reversa-router#16): o runner falso não encerra a task; sem removê-la,
    # ela segue 'pending' e o dedup por URL recusa o accept_update de outro teste.
    app.active_tasks.pop(resp.json()["task_id"], None)

    monkeypatch.undo()
    db_module, TS = _iso_db(tmp_path, monkeypatch)
    recebidos: dict = {}

    class _OrchFake:
        def execute_full_pipeline(self, url, **kw):
            recebidos.update(kw)
            return {"status": "Sucesso"}

    import backend.reversa_orchestrator as ro
    monkeypatch.setattr(ro, "get_default_orchestrator", lambda: _OrchFake())
    app.active_tasks["t-regen"] = {"status": "pending"}
    app._reversa_single_runner("t-regen", "https://github.com/a/b", "completo", None, regenerar=True)
    assert recebidos.get("regenerar") is True


def test_reavaliacao_so_deterministica_preserva_a_analise_anterior(tmp_path, monkeypatch):
    """Pedido cruzado do agente `llm_seguranca_agentes`: quando o LLM falha e só há o
    veredito determinístico (fail-closed), a reavaliação grava Não/Crítico mas NÃO
    zera descrição, aplicabilidade, cuidados nem o nome da análise anterior."""
    import backend.app as app
    from backend import llm_analyzer as A
    from backend.state import active_tasks
    from tests.test_etapa2_llm_seguranca_agentes_failclosed import (
        FALHA_ESCALATION, README_REVERSE_SHELL, _iso_db as _iso_db_failclosed,
    )

    db_module, TS = _iso_db_failclosed(tmp_path, monkeypatch)
    url = "https://github.com/acme/ferramenta"
    db = TS()
    db.add(db_module.RepositorioAnalisado(
        url=url, nome="Ferramenta Útil", seguro="Sim", nivel_risco="Baixo",
        descricao="Descrição da análise anterior", aplicabilidade="Aplicável ao Projeto X",
        cuidados="Cuidados anteriores", licenca_comercial="MIT"))
    db.commit()
    db.close()

    monkeypatch.setattr(app, "read_local_context", lambda base_path=None: "")
    monkeypatch.setattr(app, "get_repo_details", lambda u: {
        "name": "ferramenta", "readme": README_REVERSE_SHELL, "file_tree": [], "stars": 1})
    monkeypatch.setattr(A, "_call_ollama_with_escalation", lambda *a, **k: dict(FALHA_ESCALATION))

    tid = "t-etapa2-integracao-so-deterministico"
    try:
        app.update_all_runner(tid, [url])
    finally:
        active_tasks.pop(tid, None)

    db = TS()
    try:
        row = db.query(db_module.RepositorioAnalisado).filter_by(url=url).first()
        assert (row.seguro, row.nivel_risco) == ("Não", "Crítico")
        assert row.descricao == "Descrição da análise anterior"
        assert row.aplicabilidade == "Aplicável ao Projeto X"
        assert row.cuidados == "Cuidados anteriores"
        assert row.licenca_comercial == "MIT"
        assert row.nome == "Ferramenta Útil"
        assert "REVERSE_SHELL" in (row.observacoes_seguranca or "") or row.observacoes_seguranca
    finally:
        db.close()
