"""Etapa 3 (validator_sistema) — regressões do benchmark A/B (`backend/services/skill_ab_benchmark.py`).

- frontend#11: com o LLM fora do ar, `_call_ollama_text` devolve "" (contrato: falha
  total → string vazia), cada braço media 0 LOC e o benchmark voltava `status: "ok"` com
  ganho 0.0 — e ia para o histórico (evaluations.json) como se tivesse rodado. Pior: se
  só o braço treatment falhasse, 0 LOC virava um "ganho" enorme e falso.
- llm-providers#6: o checklist de segurança promete fail-safe ("JSON inválido →
  indisponivel"), mas só a chamada estava no try: JSON em lista/string dava
  AttributeError e `cortes` como lista de objetos dava TypeError no relatório — um 500
  DEPOIS de todos os minutos de geração, sem persistir nada. `cortes` como string saía
  letra por letra ("n,e,n,h,u,m").
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import backend.reversa_agents as ra
import backend.services.skill_ab_benchmark as bench

_CODIGO_LONGO = "=== FILE: a.js ===\nconst a=1;\nconst b=2;\nconst c=3;\n"
_CODIGO_CURTO = "=== FILE: a.js ===\nconst a=1;\n"


@pytest.fixture(autouse=True)
def _historico_em_tmp(tmp_path, monkeypatch):
    """O histórico do benchmark vai para um diretório temporário (nunca para a árvore)."""
    monkeypatch.setenv("BENCHMARK_CACHE_DIR", str(tmp_path / "bcache"))


def _llm_texto(respostas: dict, chamadas: list | None = None):
    """`_call_ollama_text` falso: responde pelo braço do prompt ('' = falha total)."""
    def _fake(prompt, *a, **k):
        braco = "treatment" if "RULESET" in prompt else ("terse" if "concisely" in prompt else "baseline")
        if chamadas is not None:
            chamadas.append(braco)
        r = respostas[braco]
        return r.pop(0) if isinstance(r, list) else r
    return _fake


def _checklist(data):
    return lambda *a, **k: {"success": True, "data": data}


# ----------------------------- frontend#11 -----------------------------

@pytest.mark.parametrize("tipo", ["codigo", "prosa"])
def test_llm_fora_do_ar_nao_vira_benchmark_ok(monkeypatch, tipo):
    """Gatilho do achado: todos os providers fora → toda geração volta ''."""
    chamadas: list = []
    monkeypatch.setattr(ra, "_call_ollama_text",
                        _llm_texto({"baseline": "", "terse": "", "treatment": ""}, chamadas))
    monkeypatch.setattr(ra, "_call_ollama", lambda *a, **k: pytest.fail("checklist sem código"))

    out = bench.run_benchmark("seja conciso", [{"nome": "t1", "spec": "a"}, {"nome": "t2", "spec": "b"},
                                               {"nome": "t3", "spec": "c"}], n=2, tipo=tipo)

    assert out["status"] == "indisponivel"               # antes: "ok" com ganho 0.0
    assert "LLM" in out["motivo"]
    assert out["tasks"] == [] and out["media_delta"] is None
    # Desiste no 1º braço sem saída nenhuma: não gasta as outras gerações (timeouts/custo).
    assert chamadas == ["baseline", "baseline"]


def test_so_o_braco_treatment_falhar_nao_inventa_ganho(monkeypatch):
    """Baseline gerou 3 LOC e o treatment voltou '' (LLM caiu no meio): antes o delta
    saía -3 — um ganho falso de 100%."""
    monkeypatch.setattr(ra, "_call_ollama_text",
                        _llm_texto({"baseline": _CODIGO_LONGO, "treatment": ""}))

    out = bench.run_benchmark("seja conciso", [{"nome": "t1", "spec": "a"}], n=1, com_seguranca=False)

    assert out["status"] == "indisponivel"
    assert "t1/treatment" in out["motivo"]


def test_falha_isolada_de_uma_repeticao_nao_entra_na_media(monkeypatch):
    """n=2 e UMA geração de cada braço falha: a média usa só a geração válida (não
    divide por 2 com um 0 inventado) e a falha fica registrada."""
    monkeypatch.setattr(ra, "_call_ollama_text", _llm_texto({
        "baseline": [_CODIGO_LONGO, ""], "treatment": ["", _CODIGO_CURTO]}))

    out = bench.run_benchmark("seja conciso", [{"nome": "t1", "spec": "a"}], n=2, com_seguranca=False)

    assert out["status"] == "ok"
    t = out["tasks"][0]
    assert (t["baseline"]["loc"], t["treatment"]["loc"], t["delta"]) == (3.0, 1.0, -2.0)
    assert out["geracoes_falhas"] == 2


def test_endpoint_com_llm_fora_nao_grava_historico(monkeypatch):
    """Pelo caminho da UI: POST /api/benchmark/run devolve 'indisponivel' (a UI mostra o
    status em vermelho), sem relatório e SEM entrada nova no histórico."""
    monkeypatch.setattr(ra, "_call_ollama_text", lambda *a, **k: "")
    from backend.app import app
    cliente = TestClient(app)

    r = cliente.post("/api/benchmark/run", json={"ruleset": "seja conciso",
                                                 "tasks": [{"nome": "tarefa-1", "spec": "validador de email"}]})

    assert r.status_code == 200
    assert r.json()["status"] == "indisponivel"
    assert "report_md" not in r.json()
    assert bench.ler_historico() == []
    assert cliente.get("/api/benchmark/history").json()["total"] == 0


def test_benchmark_normal_continua_ok_e_sem_falhas(monkeypatch):
    monkeypatch.setattr(ra, "_call_ollama_text",
                        _llm_texto({"baseline": _CODIGO_LONGO, "treatment": _CODIGO_CURTO}))

    out = bench.run_benchmark("seja conciso", [{"nome": "t1", "spec": "a"}], n=1, com_seguranca=False)

    assert out["status"] == "ok"
    assert out["tasks"][0]["delta"] == -2.0
    assert out["geracoes_falhas"] == 0


# ----------------------------- llm-providers#6 -----------------------------

_ARQS = [("a.js", "const a = 1;")]


@pytest.mark.parametrize("data", [
    ["validacao_input", "error_handling"],        # JSON válido, mas LISTA
    "tudo certo",                                 # JSON válido, mas STRING
    {"resultado": "ok"},                          # objeto sem "checks" nem "cortes"
], ids=["lista", "string", "sem_chaves"])
def test_checklist_fora_do_formato_fica_indisponivel(monkeypatch, data):
    monkeypatch.setattr(ra, "_call_ollama", _checklist(data))

    out = bench.checklist_seguranca(_ARQS)             # antes: AttributeError em lista/string

    assert out == {"status": "indisponivel", "checks": {}, "cortes": []}


@pytest.mark.parametrize("cortes, esperado", [
    ([{"descricao": "sem validação de input"}], ["sem validação de input"]),
    ([{"descricao": "sem try/except", "severidade": "alta"}], ["sem try/except; alta"]),
    ("nenhum corte", ["nenhum corte"]),
    (["removeu o try/except", 3, None, ""], ["removeu o try/except", "3"]),
    ({"descricao": "sem teste"}, ["sem teste"]),
], ids=["lista_de_objetos", "objeto_com_2_campos", "string", "misto", "objeto_solto"])
def test_checklist_normaliza_cortes_para_texto(monkeypatch, cortes, esperado):
    monkeypatch.setattr(ra, "_call_ollama", _checklist({"checks": {"validacao_input": False},
                                                        "cortes": cortes}))

    out = bench.checklist_seguranca(_ARQS)

    assert out["status"] == "ok"
    assert out["cortes"] == esperado
    assert out["checks"] == {"validacao_input": False}


def test_checks_fora_do_formato_viram_dict_vazio(monkeypatch):
    monkeypatch.setattr(ra, "_call_ollama", _checklist({"checks": ["x"], "cortes": []}))
    assert bench.checklist_seguranca(_ARQS) == {"status": "ok", "checks": {}, "cortes": []}


def test_relatorio_md_nunca_quebra_nem_soletra_os_cortes():
    """Relatório robusto mesmo se receber `cortes` crus (objeto/string)."""
    res = {"tipo": "codigo", "metric": "loc", "gate": "piloto", "n": 1, "modelo": "m", "media_delta": -1,
           "tasks": [
               {"nome": "t1", "baseline": {"loc": 2}, "treatment": {"loc": 1}, "delta": -1,
                "seguranca": {"status": "ok", "cortes": [{"descricao": "sem validação"}]}},
               {"nome": "t2", "baseline": {"loc": 2}, "treatment": {"loc": 1}, "delta": -1,
                "seguranca": {"status": "ok", "cortes": "nenhum corte"}},
           ]}

    md = bench.render_report_md(res)                  # antes: TypeError no join

    assert "| sem validação |" in md
    assert "| nenhum corte |" in md and "n,e,n,h,u,m" not in md


@pytest.mark.parametrize("data, seg_esperada", [
    ({"checks": {}, "cortes": [{"descricao": "sem validação"}]}, "sem validação"),
    ([{"descricao": "x"}], "indisponivel"),
], ids=["cortes_objetos", "json_lista"])
def test_endpoint_nao_da_500_depois_da_geracao(monkeypatch, data, seg_esperada):
    """Gatilho do achado pela UI: o formato do checklist quebrava o POST com 500 DEPOIS
    de todas as gerações; agora o benchmark conclui, renderiza e persiste."""
    monkeypatch.setattr(ra, "_call_ollama_text",
                        _llm_texto({"baseline": _CODIGO_LONGO, "treatment": _CODIGO_CURTO}))
    monkeypatch.setattr(ra, "_call_ollama", _checklist(data))
    from backend.app import app

    r = TestClient(app).post("/api/benchmark/run", json={"ruleset": "seja conciso",
                                                         "tasks": [{"nome": "t", "spec": "x"}]})

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok"
    assert seg_esperada in r.json()["report_md"]
    assert len(bench.ler_historico()) == 1
