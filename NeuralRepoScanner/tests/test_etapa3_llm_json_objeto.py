"""Etapa 3 (llm-analyzer#1, xcut-contracts#4, llm-providers#2) — JSON que não é objeto.

ACHADO: `extract_json` devolvia QUALQUER valor JSON e os providers só tratavam
`None` como JSON inválido. Um modelo (comum nos 3B) que responde `[{...}]` (o
objeto embrulhado numa lista), `"Sim"`, `42` ou `true` a um prompt que pede um
OBJETO virava {'success': True, 'data': <não-dict>}:
  * o escalonamento de `_call_ollama_with_escalation` nunca tentava o próximo
    modelo (sucesso não escala);
  * analyze_repository/analyze_skill/analyze_hf_resource/analyze_updates
    devolviam success com data lista/str/int — o analyze_task_runner quebrava em
    `data["modelo_usado"] = ...` ('Erro interno', nada persistido) e o
    check_updates_runner em `d.get(...)` (repo não atualizado).

CORREÇÃO:
  * `extract_json` só aceita CONTÊINER JSON (objeto ou array): escalar vira JSON
    inválido em todos os providers (failover/fallback/escalonamento rodam).
    Array continua válido no provider — `_rerankar_solucoes` e os brokers pedem
    arrays de propósito.
  * Nos caminhos que pedem OBJETO (escalonamento, analyze_skill, analyze_updates),
    uma lista com UM objeto é desembrulhada; qualquer outro formato é falha com
    sinal escalável "JSON inválido".

Air-gapped: HTTP e LLM dublados; banco em tmp_path.
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend import llm_analyzer as A
from backend import llm_providers as P

CTX_OK = {"limit": 128000, "estimated_input_tokens": 100, "reserved_output_tokens": 1536}

VEREDITO = {
    "repositorio": "demo", "descricao_simplificada": "Faz X.", "seguro": "Sim",
    "nivel_risco": "Baixo", "observacoes_seguranca": "ok", "aplicabilidade": "",
    "cuidados_implementacao": "",
}


# ---------------------------------------------------------------------------
# extract_json / providers: escalar não é JSON válido; array continua válido
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bruto", ["42", '"Sim"', "true", "null", "3.5", '"{\\"a\\": 1}"'])
def test_extract_json_rejeita_escalar_de_topo(bruto):
    assert P.extract_json(bruto) is None


def test_extract_json_continua_aceitando_objeto_e_array():
    assert P.extract_json('{"a": 1}') == {"a": 1}
    assert P.extract_json('[{"i": 0, "relevancia": 8}]') == [{"i": 0, "relevancia": 8}]
    assert P.extract_json('Aqui: ["q1", "q2"]') == ["q1", "q2"]


class _Stream:
    """Resposta streaming mínima estilo Ollama (chunk único + done)."""

    status_code = 200

    def __init__(self, texto: str):
        self._texto = texto

    def iter_lines(self):
        yield json.dumps({"response": self._texto, "done": False}).encode()
        yield json.dumps({"response": "", "done": True}).encode()

    def close(self):
        pass


def test_ollama_call_json_escalar_faz_failover_para_o_proximo_do_plano(monkeypatch):
    respostas = {"big:32b": "42", "small:3b": json.dumps(VEREDITO)}
    pedidos = []

    def fake_post(url, json=None, **kw):
        pedidos.append(json["model"])
        return _Stream(respostas[json["model"]])

    monkeypatch.setattr(P.requests, "post", fake_post)
    monkeypatch.setattr(A, "build_ollama_attempt_plan",
                        lambda m: [("http://remoto", "big:32b"), ("http://local", "small:3b")])
    res = P.OllamaProvider().call_json("prompt", model="big:32b")
    assert pedidos == ["big:32b", "small:3b"]
    assert res["success"] is True
    assert res["model"] == "small:3b"
    assert res["data"]["seguro"] == "Sim"


def test_openrouter_call_json_escalar_e_json_invalido(monkeypatch):
    class _Resp:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": '"Sim"'}}]}

    monkeypatch.setattr(P.requests, "post", lambda *a, **k: _Resp())
    prov = P.OpenRouterProvider()
    monkeypatch.setattr(type(prov), "api_key", "chave-falsa")
    res = prov.call_json("prompt", model="google/gemini-2.5-flash")
    assert res["success"] is False
    assert "JSON" in res["error"]


# ---------------------------------------------------------------------------
# _call_ollama_with_escalation: desembrulha [{...}] e escala o resto
# ---------------------------------------------------------------------------

def _escalar_com(monkeypatch, respostas: dict):
    chamados = []

    def fake_chain(prompt, mode="json", model=None, num_predict=1536, progress_callback=None):
        chamados.append(model)
        return {"success": True, "data": respostas[model], "provider": "ollama", "model": model}

    monkeypatch.setattr(A, "_call_llm_with_fallback", fake_chain)
    monkeypatch.setattr(A, "check_context_size", lambda *a, **k: dict(CTX_OK))
    return chamados


def test_escalonamento_desembrulha_lista_com_um_objeto(monkeypatch):
    chamados = _escalar_com(monkeypatch, {"m1:8b": [dict(VEREDITO)], "m2:3b": dict(VEREDITO)})
    res = A._call_ollama_with_escalation("p", models_csv="m1:8b,m2:3b")
    assert chamados == ["m1:8b"]
    assert res["success"] is True
    assert res["data"] == VEREDITO
    assert res["_escalated"] is False


@pytest.mark.parametrize("ruim", [[dict(VEREDITO), dict(VEREDITO)], ["a", "b"], "Sim", 42, None])
def test_escalonamento_json_que_nao_e_objeto_tenta_o_proximo_modelo(monkeypatch, ruim):
    chamados = _escalar_com(monkeypatch, {"m1:8b": ruim, "m2:3b": dict(VEREDITO)})
    res = A._call_ollama_with_escalation("p", models_csv="m1:8b,m2:3b")
    assert chamados == ["m1:8b", "m2:3b"]
    assert res["success"] is True
    assert res["data"] == VEREDITO
    assert res["_model_used"] == "m2:3b"
    assert res["_escalated"] is True


def test_escalonamento_ultimo_modelo_nao_objeto_vira_erro(monkeypatch):
    _escalar_com(monkeypatch, {"m1:8b": ["x"]})
    res = A._call_ollama_with_escalation("p", models_csv="m1:8b")
    assert not res.get("success")
    assert "json inválido" in res["error"].lower()


def test_analyze_repository_nunca_entrega_sucesso_com_data_nao_dict(monkeypatch):
    _escalar_com(monkeypatch, {m.strip(): ["a", "b"] for m in A.MODELO_ANALISE.split(",")})
    res = A.analyze_repository({"name": "demo", "readme": "Biblioteca de utilidades.",
                                "file_tree": ["a.py"]}, "ctx")
    assert not (res.get("success") and not isinstance(res.get("data"), dict))
    assert "error" in res


# ---------------------------------------------------------------------------
# analyze_skill / analyze_updates (via _call_ollama)
# ---------------------------------------------------------------------------

def test_analyze_skill_desembrulha_lista_com_um_objeto(monkeypatch):
    skill = {"skill": "s", "projeto_origem": "p", "descricao_simplificada": "d",
             "seguro": "Sim", "nivel_risco": "Baixo", "observacoes_seguranca": "",
             "aplicabilidade": "", "cuidados_implementacao": ""}
    monkeypatch.setattr(A, "_call_ollama", lambda *a, **k: {"success": True, "data": [dict(skill)]})
    res = A.analyze_skill({"nome": "s", "arquivo": "s.md", "conteudo": "Escreve testes."}, "ctx")
    assert res["success"] is True
    assert isinstance(res["data"], dict)
    assert res["data"]["seguro"] == "Sim"


def test_analyze_skill_json_escalar_vira_erro(monkeypatch):
    monkeypatch.setattr(A, "_call_ollama", lambda *a, **k: {"success": True, "data": "Sim"})
    res = A.analyze_skill({"nome": "s", "arquivo": "s.md", "conteudo": "Escreve testes."}, "ctx")
    assert "error" in res
    assert not res.get("success")


def test_analyze_updates_desembrulha_e_rejeita(monkeypatch):
    d = {"resumo_mudancas": "r", "impacto_nos_projetos": "i", "acao_recomendada": "a"}
    monkeypatch.setattr(A, "_call_ollama", lambda *a, **k: {"success": True, "data": [dict(d)]})
    assert A.analyze_updates("repo", ["feat: x"], "ctx")["data"] == d

    monkeypatch.setattr(A, "_call_ollama", lambda *a, **k: {"success": True, "data": ["r", "i"]})
    res = A.analyze_updates("repo", ["feat: x"], "ctx")
    assert "error" in res and not res.get("success")


# ---------------------------------------------------------------------------
# Nível runner: o que era 'Erro interno' agora é persistido
# ---------------------------------------------------------------------------

def _iso_db(tmp_path, monkeypatch):
    import backend.database as db_module
    engine = create_engine(f"sqlite:///{tmp_path / 'json_objeto.db'}",
                           connect_args={"check_same_thread": False})
    db_module.Base.metadata.create_all(bind=engine)
    TS = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_module, "SessionLocal", TS)
    return db_module, TS


def test_analyze_task_runner_com_resposta_embrulhada_em_lista_persiste(tmp_path, monkeypatch):
    db_module, TS = _iso_db(tmp_path, monkeypatch)
    import backend.app as app
    from backend.state import active_tasks

    url = "https://github.com/acme/demo"
    monkeypatch.setattr(app, "read_local_context", lambda base_path=None: "")
    monkeypatch.setattr(app, "get_repo_details", lambda u: {
        "name": "demo", "readme": "Biblioteca de utilidades.", "file_tree": ["a.py"], "stars": 1})
    monkeypatch.setattr(app, "update_project_radar", lambda **k: None)
    _escalar_com(monkeypatch, {m.strip(): [dict(VEREDITO)] for m in A.MODELO_ANALISE.split(",")})

    tid = "t-etapa3-llm-json-lista"
    try:
        app.analyze_task_runner(tid, url)
        assert active_tasks[tid]["status"] == "completed", active_tasks[tid].get("error")
    finally:
        active_tasks.pop(tid, None)

    db = TS()
    try:
        row = db.query(db_module.RepositorioAnalisado).filter_by(url=url).first()
        assert row is not None
        assert (row.seguro, row.nivel_risco) == ("Sim", "Baixo")
    finally:
        db.close()


def test_check_updates_runner_com_resposta_embrulhada_em_lista_atualiza(tmp_path, monkeypatch):
    db_module, TS = _iso_db(tmp_path, monkeypatch)
    import backend.app as app
    from backend.state import active_tasks

    url = "https://github.com/acme/lib"
    db = TS()
    db.add(db_module.RepositorioAnalisado(url=url, nome="lib", hash_ultimo_commit="old"))
    db.commit()
    db.close()

    d = {"resumo_mudancas": "Novo parser", "impacto_nos_projetos": "nenhum",
         "acao_recomendada": "atualizar"}
    monkeypatch.setattr(app, "read_local_context", lambda base_path=None: "")
    monkeypatch.setattr(app, "get_latest_commit", lambda u: "newsha")
    monkeypatch.setattr(app, "get_commits_since", lambda u, sha: ["feat: novo parser"])
    monkeypatch.setattr(app, "_escrever_changelog", lambda *a, **k: False)
    monkeypatch.setattr(A, "_call_ollama", lambda *a, **k: {"success": True, "data": [dict(d)]})

    tid = "t-etapa3-llm-json-updates"
    try:
        app.check_updates_runner(tid)
        resultado = active_tasks[tid]["result"]
        assert resultado["erros"] == []
        assert [r["url"] for r in resultado["atualizados"]] == [url]
    finally:
        active_tasks.pop(tid, None)

    db = TS()
    try:
        row = db.query(db_module.RepositorioAnalisado).filter_by(url=url).first()
        assert row.hash_ultimo_commit == "newsha"
        assert "Novo parser" in row.ultimas_atualizacoes
    finally:
        db.close()
