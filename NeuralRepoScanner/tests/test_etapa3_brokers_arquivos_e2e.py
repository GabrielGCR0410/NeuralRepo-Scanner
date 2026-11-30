"""Etapa 3 (brokers_arquivos) — ponta a ponta: TODOS os escritores de Radar/Roadmap, 2 vezes.

Numa cópia de `Projetos_Demo/` em tmp, cada rodada executa, pelos endpoints
reais, `POST /api/process_roadmaps`, `/api/process_radars`, `/api/push_suggestions`
e `/api/translate_responses`, mais a injeção de uma análise no Radar
(`update_project_radar`, como fazem os runners de análise). LLM, GitHub, HF,
rerank e tradução são falsos e determinísticos; banco SQLite isolado.

Prova (brokers#1/#5/#6/#10/#22/#23 juntos, sobre os arquivos do portfólio):
  * idempotência — a 2ª rodada não muda NENHUM byte do portfólio;
  * nenhum arquivo novo (nem temporário .broker_*/.radar_*);
  * conteúdo do usuário preservado: toda diferença para o original é INSERÇÃO
    de linhas dos brokers, com os fins de linha do próprio arquivo.
"""
from __future__ import annotations

import difflib
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import radar_broker, roadmap_broker, suggestion_engine, translate_broker
import backend.radar_integrator as ri
from backend.state import active_tasks

_DEMO = Path(__file__).resolve().parents[2] / "Projetos_Demo"

_LINHAS_DOS_BROKERS = (
    # roadmap_broker
    "Resposta do [Verificador de Repositórios]:", "Possíveis resoluções do problema/desafio",
    'Repositório "', "Nome:", "Descrição do Repositório (ou Skill):", "Link de acesso:",
    # radar_broker
    "## Soluções do Verificador [", "Para a funcionalidade \"", "Descrição:", "Link:",
    # suggestion_engine
    "## Sugestões de Melhoria Proativas [", "Com base na análise do seu Blueprint", "- **RepoSeguro**:",
    "*O projeto pode decidir autonomamente",
    # radar_integrator
    "## [meilisearch](https://github.com/meilisearch/meilisearch)", "- **Status de Segurança:**",
    "- **Descrição:**", "- **Aplicabilidade:**", "- **Cuidados na Implementação:**",
    "- **Data de Análise:**", ri.ENTRY_END_MARKER,
)


def _snapshot(raiz: Path) -> dict:
    return {str(p.relative_to(raiz)): p.read_bytes() for p in sorted(raiz.rglob("*")) if p.is_file()}


def _so_insercoes_dos_brokers(antes: bytes, depois: bytes) -> None:
    a = antes.decode("utf-8").splitlines(keepends=True)
    d = depois.decode("utf-8").splitlines(keepends=True)
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, d, autojunk=False).get_opcodes():
        assert op in ("equal", "insert"), (op, a[i1:i2], d[j1:j2])
        for linha in d[j1:j2] if op == "insert" else ():
            if linha.strip():
                assert linha.startswith(_LINHAS_DOS_BROKERS), linha
    if b"\r\n" in antes:
        assert depois.count(b"\n") == depois.count(b"\r\n")
    else:
        assert b"\r\n" not in depois


@pytest.mark.skipif(not _DEMO.is_dir(), reason="Projetos_Demo ausente")
def test_todos_os_escritores_duas_vezes_idempotentes_e_so_insercoes(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.app import app
    from backend.database import Base, RepositorioAnalisado

    portfolio = tmp_path / "Projetos_Demo"
    shutil.copytree(_DEMO, portfolio)

    engine = create_engine(f"sqlite:///{tmp_path / 'e2e.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Sessao = sessionmaker(bind=engine)
    db = Sessao()
    db.add(RepositorioAnalisado(url="https://github.com/org/reposeguro", nome="RepoSeguro",
                                descricao="Biblioteca auditada", nivel_risco="Baixo"))
    db.commit()
    db.close()

    def _llm(prompt, model=None, **_kw):
        if "select up to 3 repositories" in prompt:
            return {"success": True, "data": [{"nome": "RepoSeguro", "justificativa": "Base auditada para o projeto"}]}
        return {"success": True, "data": ["spaced repetition", "speech to text"]}

    def _gh(q, limit=5, **_kw):
        slug = q.replace(" ", "-")
        return [{"name": slug, "url": f"https://github.com/o/{slug}", "description": f"about {q}", "stars": 3}]

    for mod in (roadmap_broker, radar_broker):
        monkeypatch.setattr(mod, "SessionLocal", Sessao)
        monkeypatch.setattr(mod, "_call_ollama", _llm, raising=False)
        monkeypatch.setattr(mod, "search_github", _gh)
        monkeypatch.setattr(mod, "search_huggingface", lambda q, limit=10, **_kw: [])
        monkeypatch.setattr(mod, "_rerankar_solucoes", lambda sols, ctx, *a, **k: sols)
        monkeypatch.setattr(mod, "traduzir_solucoes_para_ptbr", lambda sols: sols)
    for mod in (roadmap_broker, radar_broker, suggestion_engine, translate_broker, ri):
        monkeypatch.setattr(mod, "PROJECTS_PATH", str(portfolio))
    monkeypatch.setattr(roadmap_broker, "get_repo_details", lambda url: {"error": "offline"})
    monkeypatch.setattr(roadmap_broker, "read_local_context", lambda *a, **k: "")
    monkeypatch.setattr(suggestion_engine, "SessionLocal", Sessao)
    monkeypatch.setattr(suggestion_engine, "_call_ollama", _llm)
    monkeypatch.setattr(suggestion_engine, "read_local_context", lambda *a, **k: "")
    # Tradução determinística e idempotente (texto já traduzido volta igual).
    monkeypatch.setattr(translate_broker, "_translate_text_to_ptbr",
                        lambda v: v if v.startswith("(pt) ") else "(pt) " + v)

    analise = {"descricao_simplificada": "Busca full-text", "aplicabilidade": "Sistema_Biblioteca",
               "cuidados_implementacao": "Licença MIT", "nivel_risco": "Baixo", "seguro": "Sim",
               "atualizado_em": "2026-09-26"}

    # Tasks desses tipos deixadas por outros testes fariam o dedup devolver a task velha.
    _KINDS = ("process_roadmaps", "process_radars", "push_suggestions")
    for tid, info in list(active_tasks.items()):
        if isinstance(info, dict) and info.get("kind") in _KINDS:
            active_tasks.pop(tid, None)
    tasks_antes = set(active_tasks.keys())

    antes = _snapshot(portfolio)
    rodadas = []
    try:
        with TestClient(app) as client:
            for _ in range(2):
                for endpoint in ("/api/process_roadmaps", "/api/process_radars",
                                 "/api/push_suggestions", "/api/translate_responses"):
                    r = client.post(endpoint)
                    assert r.status_code == 200, r.text
                    tarefa = active_tasks[r.json()["task_id"]]
                    assert tarefa["status"] == "completed", tarefa
                    assert not (tarefa["result"] or {}).get("erros"), tarefa["result"]
                assert ri.update_project_radar("Sistema_Biblioteca", "meilisearch",
                                               "https://github.com/meilisearch/meilisearch", dict(analise))
                rodadas.append(_snapshot(portfolio))
    finally:
        for tid in set(active_tasks.keys()) - tasks_antes:
            active_tasks.pop(tid, None)
        engine.dispose()

    depois_1, depois_2 = rodadas
    assert depois_2 == depois_1                     # 2ª rodada: nenhum byte muda
    assert set(depois_1) == set(antes)              # nenhum arquivo novo/temporário

    mudaram = {nome for nome in antes if depois_1[nome] != antes[nome]}
    assert mudaram and all(Path(n).name.startswith(("Roadmap_de_Necessidades", "Radar_de_Reaproveitamento"))
                           for n in mudaram), mudaram
    for nome in mudaram:
        _so_insercoes_dos_brokers(antes[nome], depois_1[nome])

    radar = depois_1[str(Path("Sistema_Biblioteca") / "Radar_de_Reaproveitamento_Sistema_Biblioteca.md")].decode("utf-8")
    assert radar.count("## [meilisearch]") == 1 and radar.count(ri.ENTRY_END_MARKER) == 1
    for nome, dados in depois_1.items():
        if Path(nome).name.startswith("Roadmap_de_Necessidades"):
            texto = dados.decode("utf-8")
            assert texto.count("- **RepoSeguro**:") == 1, nome
            assert "Nome: (pt) " in texto and "Descrição do Repositório (ou Skill): (pt) " in texto, nome
