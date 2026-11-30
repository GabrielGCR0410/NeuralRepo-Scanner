"""Etapa 2 (brokers_arquivos) — ponta a ponta pelos endpoints reais (brokers#0/#4).

`POST /api/process_roadmaps` e `POST /api/process_radars` rodam DUAS vezes sobre
uma cópia de `Projetos_Demo/` em tmp (um Roadmap com 2 pedidos pendentes), com
LLM, GitHub, HF, rerank e tradução mockados e banco SQLite isolado. Prova:

  * idempotência — a 2ª rodada não muda nenhum byte, não consulta nada de novo
    e cada pedido/funcionalidade tem exatamente UMA resposta;
  * nenhum arquivo novo (nem temporário) no portfólio;
  * o conteúdo do usuário é preservado byte a byte: toda diferença é inserção
    de linhas de resposta do broker (fins de linha inclusive).
"""
from __future__ import annotations

import difflib
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import radar_broker, roadmap_broker
from backend.state import active_tasks

_DEMO = Path(__file__).resolve().parents[2] / "Projetos_Demo"

_LINHAS_DO_BROKER = (
    # roadmap_broker
    "Resposta do [Verificador de Repositórios]:", "Possíveis resoluções do problema/desafio",
    'Repositório "', "Nome:", "Descrição do Repositório (ou Skill):", "Link de acesso:",
    # radar_broker
    "## Soluções do Verificador [", "Para a funcionalidade \"", "Descrição:", "Link:",
)


def _snapshot(raiz: Path) -> dict:
    return {str(p.relative_to(raiz)): p.read_bytes() for p in sorted(raiz.rglob("*")) if p.is_file()}


def _so_insercoes(antes: bytes, depois: bytes) -> None:
    a = antes.decode("utf-8").splitlines(keepends=True)
    d = depois.decode("utf-8").splitlines(keepends=True)
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, d, autojunk=False).get_opcodes():
        assert op in ("equal", "insert"), (op, a[i1:i2], d[j1:j2])
        for linha in d[j1:j2] if op == "insert" else ():
            if linha.strip():
                assert linha.startswith(_LINHAS_DO_BROKER), linha


@pytest.mark.skipif(not _DEMO.is_dir(), reason="Projetos_Demo ausente")
def test_process_roadmaps_e_radars_duas_vezes_pelos_endpoints(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.app import app
    from backend.database import Base

    portfolio = tmp_path / "Projetos_Demo"
    shutil.copytree(_DEMO, portfolio)
    roadmap = portfolio / "Assistente_Estudos_IA" / "Roadmap_de_Necessidades_Assistente_Estudos_IA.md"
    roadmap.write_bytes(roadmap.read_bytes() + (
        "\n---\n\n### Pedido do Assistente_Estudos_IA: [Quiz automático]\n\n"
        "- **Desafio A**: Preciso gerar perguntas de múltipla escolha a partir das anotações.\n\n"
        "**Status**: Aberto\n").encode("utf-8"))

    engine = create_engine(f"sqlite:///{tmp_path / 'e2e.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Sessao = sessionmaker(bind=engine)

    chamadas = {"llm": 0, "github": [], "hf": []}

    def _llm(prompt, model=None, **_kw):
        chamadas["llm"] += 1
        return {"success": True, "data": ["spaced repetition", "speech to text"]}

    def _gh(q, limit=5, **_kw):
        chamadas["github"].append(q)
        slug = q.replace(" ", "-")
        return [{"name": slug, "url": f"https://github.com/o/{slug}", "description": f"sobre {q}", "stars": 3}]

    def _hf(q, limit=10, **_kw):
        chamadas["hf"].append(q)
        return []

    for mod in (roadmap_broker, radar_broker):
        monkeypatch.setattr(mod, "PROJECTS_PATH", str(portfolio))
        monkeypatch.setattr(mod, "SessionLocal", Sessao)
        monkeypatch.setattr(mod, "_call_ollama", _llm, raising=False)
        monkeypatch.setattr(mod, "search_github", _gh)
        monkeypatch.setattr(mod, "search_huggingface", _hf)
        monkeypatch.setattr(mod, "_rerankar_solucoes", lambda sols, ctx, *a, **k: sols)
        monkeypatch.setattr(mod, "traduzir_solucoes_para_ptbr", lambda sols: sols)
    monkeypatch.setattr(roadmap_broker, "get_repo_details", lambda url: {"error": "offline"})
    monkeypatch.setattr(roadmap_broker, "read_local_context", lambda *a, **k: "")

    antes = _snapshot(portfolio)
    rodadas = []
    active_tasks.clear()
    try:
        with TestClient(app) as client:
            for _ in range(2):
                for endpoint in ("/api/process_roadmaps", "/api/process_radars"):
                    r = client.post(endpoint)
                    assert r.status_code == 200, r.text
                    tarefa = active_tasks[r.json()["task_id"]]
                    assert tarefa["status"] == "completed", tarefa
                    assert tarefa["result"]["erros"] == []
                rodadas.append((_snapshot(portfolio), chamadas["llm"], len(chamadas["github"])))
    finally:
        active_tasks.clear()
        engine.dispose()

    (depois_1, llm_1, gh_1), (depois_2, llm_2, gh_2) = rodadas
    # Idempotência: a 2ª rodada não mudou nada nem consultou nada.
    assert depois_2 == depois_1
    assert (llm_2, gh_2) == (llm_1, gh_1)
    # Nenhum arquivo novo (nem temporário .broker_*.tmp).
    assert set(depois_1) == set(antes)

    for nome, dados in antes.items():
        base = Path(nome).name
        if not base.startswith(("Roadmap_de_Necessidades", "Radar_de_Reaproveitamento")):
            assert depois_1[nome] == dados, nome
            continue
        _so_insercoes(dados, depois_1[nome])
        texto = depois_1[nome].decode("utf-8")
        if base.startswith("Roadmap_de_Necessidades"):
            for bloco in roadmap_broker._split_into_request_blocks(texto):
                pid = roadmap_broker._extract_project_id(bloco)
                cab = f"Resposta do [Verificador de Repositórios]: Atendendo ao pedido de '{pid}'"
                assert bloco.count(cab) == 1 and texto.count(cab) == 1, (nome, pid)
        else:
            for linha in dados.decode("utf-8").splitlines():
                if linha.startswith("- [ ] "):
                    assert texto.count(f'Para a funcionalidade "{linha[6:]}"') == 1, (nome, linha)

    # Radar: nenhuma consulta foi a primeira palavra solta de uma funcionalidade.
    primeiras = {ln[6:].split()[0] for nome, d in antes.items()
                 if Path(nome).name.startswith("Radar_de_Reaproveitamento")
                 for ln in d.decode("utf-8").splitlines() if ln.startswith("- [ ] ")}
    assert not (set(chamadas["github"]) & primeiras)
