"""Regressão do bug de produção 'type list is not supported' (Sprint 43).

Causa raiz: o LLM (sobretudo modelos menores) às vezes devolve `aplicabilidade`
como LISTA de objetos (`[{'projeto':..,'razao':..}]`) e `cuidados_implementacao`
como lista de strings. As colunas são TEXT, então o SQLite recusa o bind
(`Error binding parameter 7: type 'list' is not supported`) e a análise falha;
no lote, a sessão ficava suja e derrubava TODOS os repos seguintes.

Correção em 3 camadas (defesa em profundidade) + rollback de cascata:
  1) coerce_data_text_fields na ORIGEM (_aplicar_seguranca_deterministica);
  2) _apply_repo_fields coage no setattr (persistência);
  3) coerce nos loops do batch (app.py) — coberto indiretamente.
"""
from __future__ import annotations

import json

from backend import llm_analyzer as A
from backend.services import repo_persistence as P


# Forma EXATA que quebrou em produção (AppFlowy).
APLIC_LISTA = [{"projeto": "Buscador de Produtos", "razao": "usa LLM Ollama"}]
CUIDADOS_LISTA = ["Nenhuma ação específica é necessária.", "Verifique conflitos de porta."]


# ---------- _coerce_para_texto ----------
def test_coerce_lista_de_dicts_vira_texto_legivel():
    out = P._coerce_para_texto("aplicabilidade", APLIC_LISTA)
    assert isinstance(out, str)
    assert "Buscador de Produtos" in out and "usa LLM Ollama" in out


def test_coerce_lista_de_strings_join():
    out = P._coerce_para_texto("cuidados_implementacao", CUIDADOS_LISTA)
    assert isinstance(out, str)
    assert "Nenhuma ação" in out and "conflitos de porta" in out


def test_coerce_dict_vira_texto():
    out = P._coerce_para_texto("aplicabilidade", {"projeto": "X", "razao": "Y"})
    assert isinstance(out, str) and "X" in out and "Y" in out


def test_coerce_campo_json_preserva_json():
    out = P._coerce_para_texto("regras_negocio_json", [{"a": 1}])
    assert isinstance(out, str) and json.loads(out) == [{"a": 1}]


def test_coerce_tags_vira_json():
    out = P._coerce_para_texto("tags", ["x", "y"])
    assert json.loads(out) == ["x", "y"]


def test_coerce_preserva_str_none_e_numero():
    assert P._coerce_para_texto("aplicabilidade", "texto puro") == "texto puro"
    assert P._coerce_para_texto("aplicabilidade", None) is None
    assert P._coerce_para_texto("vram_estimada", 8) == "8"
    assert P._coerce_para_texto("seguro", True) == "True"


# ---------- coerce_data_text_fields ----------
def test_coerce_data_text_fields_normaliza_in_place():
    data = {
        "aplicabilidade": APLIC_LISTA,
        "cuidados_implementacao": CUIDADOS_LISTA,
        "observacoes_seguranca": ["risco A", "risco B"],
        "seguro": "Sim",
    }
    P.coerce_data_text_fields(data)
    assert isinstance(data["aplicabilidade"], str)
    assert isinstance(data["cuidados_implementacao"], str)
    assert isinstance(data["observacoes_seguranca"], str)
    assert data["seguro"] == "Sim"  # string intacta


def test_coerce_data_text_fields_resiliente_a_nao_dict():
    assert P.coerce_data_text_fields(None) is None
    assert P.coerce_data_text_fields("x") == "x"


# ---------- _apply_repo_fields (persistência) ----------
def test_apply_repo_fields_nunca_seta_lista():
    class Fake:
        pass
    target = Fake()
    data = {"aplicabilidade": APLIC_LISTA, "cuidados_implementacao": CUIDADOS_LISTA,
            "seguro": "Sim", "nivel_risco": "Baixo"}
    P._apply_repo_fields(target, data, fonte="github")
    assert isinstance(target.aplicabilidade, str)
    assert isinstance(target.cuidados, str)
    # Nenhum atributo de texto do mapa pode ter sobrado como lista/dict
    for field, _keys, _preserve in P._REPO_FIELD_MAP:
        val = getattr(target, field, None)
        assert not isinstance(val, (list, dict)), f"{field} ficou como {type(val)}"


# ---------- fonte: _aplicar_seguranca_deterministica normaliza ----------
def test_aplicar_seguranca_normaliza_data_na_origem():
    res = {"success": True, "data": {
        "aplicabilidade": APLIC_LISTA,
        "cuidados_implementacao": CUIDADOS_LISTA,
        "seguro": "Sim", "nivel_risco": "Baixo",
    }}
    out = A._aplicar_seguranca_deterministica(res, [], "repo-x")
    assert isinstance(out["data"]["aplicabilidade"], str)
    assert isinstance(out["data"]["cuidados_implementacao"], str)


def test_aplicar_seguranca_lista_com_finding_critical_fail_closed_e_normaliza():
    # Junta os 2 fixes: data com lista + achado CRITICAL => fail-closed + sem lista.
    res = {"success": True, "data": {
        "aplicabilidade": APLIC_LISTA, "seguro": "Sim", "nivel_risco": "Baixo",
    }}
    findings = [{"severidade": "CRITICAL", "categoria": "reverse_shell",
                 "descricao": "rev shell", "evidencia": "x", "regra": "REVERSE_SHELL"}]
    out = A._aplicar_seguranca_deterministica(res, findings, "repo-x")
    assert isinstance(out["data"]["aplicabilidade"], str)
    assert out["data"]["seguro"] == "Não"  # fail-closed manteve-se
