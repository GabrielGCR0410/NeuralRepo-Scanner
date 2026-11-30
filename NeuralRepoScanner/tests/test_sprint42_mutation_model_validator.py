"""Sprint 42.B2-followup — Mutation Testing de backend/services/model_validator.py.

Testes alvejados para matar mutações nas branches de:
- `_list_remote_models` (host vazio, timeout, status≠200, JSON malformado, models[].name vazio)
- `_check_one` (match exato, match parcial via base, missing)
- `validate_models` (defaults via config, hosts vivos, all_ok)
- `log_validation_warnings` (sem hosts vivos, missing, partial_fallback)

Todos os testes mockam `requests.get` para rodar sem rede — apto para cosmic-ray.
"""
from __future__ import annotations

import logging
from unittest.mock import MagicMock, patch

import pytest
import requests

from backend.services.model_validator import (
    _list_remote_models,
    _check_one,
    validate_models,
    log_validation_warnings,
)


# ===========================================================
# _list_remote_models
# ===========================================================

def test_list_remote_models_host_vazio_retorna_lista_vazia():
    """host vazio → return [] sem chamar requests."""
    with patch("backend.services.model_validator.requests.get") as mock_get:
        assert _list_remote_models("") == []
        mock_get.assert_not_called()


def test_list_remote_models_host_none_retorna_lista_vazia():
    """host=None (falsy) → return [] sem chamar requests."""
    with patch("backend.services.model_validator.requests.get") as mock_get:
        assert _list_remote_models(None) == []  # type: ignore[arg-type]
        mock_get.assert_not_called()


def test_list_remote_models_status_200_extrai_nomes():
    """Status 200 + JSON com models[] → lista de nomes."""
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "models": [
            {"name": "deepseek-r1:32b"},
            {"name": "llama3.2:3b"},
            {"name": "qwen2.5-coder:32b"},
        ]
    }
    with patch("backend.services.model_validator.requests.get", return_value=fake_resp):
        result = _list_remote_models("http://host")
        assert result == ["deepseek-r1:32b", "llama3.2:3b", "qwen2.5-coder:32b"]


def test_list_remote_models_status_404_retorna_vazio():
    """Status ≠ 200 → return []."""
    fake_resp = MagicMock()
    fake_resp.status_code = 404
    with patch("backend.services.model_validator.requests.get", return_value=fake_resp):
        assert _list_remote_models("http://host") == []


def test_list_remote_models_status_500_retorna_vazio():
    """Status 500 também ≠ 200 → return []."""
    fake_resp = MagicMock()
    fake_resp.status_code = 500
    with patch("backend.services.model_validator.requests.get", return_value=fake_resp):
        assert _list_remote_models("http://host") == []


def test_list_remote_models_exception_retorna_vazio():
    """Quando requests.get levanta, função engole e retorna []."""
    with patch("backend.services.model_validator.requests.get",
               side_effect=requests.ConnectionError("nope")):
        assert _list_remote_models("http://host") == []


def test_list_remote_models_filtra_nomes_vazios():
    """models[] com `name` vazio ou ausente → não aparece na saída."""
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "models": [
            {"name": "valido:32b"},
            {"name": ""},
            {},  # sem name
            {"name": "outro:3b"},
        ]
    }
    with patch("backend.services.model_validator.requests.get", return_value=fake_resp):
        result = _list_remote_models("http://host")
        assert result == ["valido:32b", "outro:3b"]


def test_list_remote_models_json_sem_models_key():
    """JSON sem chave `models` → return [] (default)."""
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {}
    with patch("backend.services.model_validator.requests.get", return_value=fake_resp):
        assert _list_remote_models("http://host") == []


def test_list_remote_models_usa_endpoint_api_tags():
    """A URL chamada deve ser `{host}/api/tags`."""
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"models": []}
    with patch("backend.services.model_validator.requests.get",
               return_value=fake_resp) as mock_get:
        _list_remote_models("http://foo:11434")
        args, _kwargs = mock_get.call_args
        assert args[0] == "http://foo:11434/api/tags"


def test_list_remote_models_passa_timeout_default():
    """Default timeout=(1.0, 3.0) deve ser passado ao requests.get."""
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"models": []}
    with patch("backend.services.model_validator.requests.get",
               return_value=fake_resp) as mock_get:
        _list_remote_models("http://host")
        _, kwargs = mock_get.call_args
        assert kwargs.get("timeout") == (1.0, 3.0)


def test_list_remote_models_timeout_customizado_e_repassado():
    """Quando passado timeout custom, é repassado ao requests.get."""
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"models": []}
    with patch("backend.services.model_validator.requests.get",
               return_value=fake_resp) as mock_get:
        _list_remote_models("http://host", timeout=(2.0, 5.0))
        _, kwargs = mock_get.call_args
        assert kwargs.get("timeout") == (2.0, 5.0)


# ===========================================================
# _check_one
# ===========================================================

def test_check_one_modelo_exato_vai_para_matched():
    """Modelo pedido existe exato → matched + sem missing + sem fallback."""
    report = _check_one("X", "deepseek-r1:32b", {"deepseek-r1:32b", "llama3.2:3b"})
    assert report["matched"] == ["deepseek-r1:32b"]
    assert report["missing"] == []
    assert report["partial_fallback"] == {}
    assert report["ok"] is True


def test_check_one_modelo_missing_completo():
    """Modelo inexistente sem nenhum prefixo igual → missing, ok=False."""
    report = _check_one("X", "modelo-fantasma:99b", {"deepseek-r1:32b"})
    assert report["matched"] == []
    assert "modelo-fantasma:99b" in report["missing"]
    assert report["ok"] is False


def test_check_one_match_parcial_via_base():
    """`llama3.2:3b` pedido + `llama3.2:latest` disponível → partial_fallback."""
    report = _check_one("X", "llama3.2:3b", {"llama3.2:latest"})
    assert report["matched"] == ["llama3.2:latest"]
    assert report["missing"] == []
    assert report["partial_fallback"] == {"llama3.2:3b": "llama3.2:latest"}
    assert report["ok"] is False  # partial fallback conta como NOT ok


def test_check_one_csv_com_multiplos_modelos():
    """CSV com 2 modelos: 1 exato + 1 missing."""
    report = _check_one("X", "a:32b,b:99b", {"a:32b"})
    assert "a:32b" in report["matched"]
    assert "b:99b" in report["missing"]


def test_check_one_csv_com_espacos_e_vazios():
    """CSV `' a:32b , , b:3b '` → strips e filtra vazios."""
    report = _check_one("X", " a:32b , , b:3b ", {"a:32b", "b:3b"})
    assert report["requested"] == ["a:32b", "b:3b"]
    assert report["matched"] == ["a:32b", "b:3b"]


def test_check_one_requested_csv_vazio():
    """CSV vazio → requested=[] e ok=True (nada para verificar)."""
    report = _check_one("X", "", {"a:32b"})
    assert report["requested"] == []
    assert report["matched"] == []
    assert report["missing"] == []
    assert report["ok"] is True


def test_check_one_requested_csv_none():
    """`None` → tratado como CSV vazio (via `or ""`)."""
    report = _check_one("X", None, {"a:32b"})  # type: ignore[arg-type]
    assert report["requested"] == []
    assert report["ok"] is True


def test_check_one_label_preservado_no_report():
    """O label passado é repassado intacto no dict retornado."""
    report = _check_one("LABEL_TESTE", "x:1b", set())
    assert report["label"] == "LABEL_TESTE"


def test_check_one_ok_false_quando_so_partial_fallback():
    """Sem missing mas com partial_fallback → ok=False (porque len(partial)>0)."""
    report = _check_one("X", "llama3.2:3b", {"llama3.2:latest"})
    assert report["missing"] == []
    assert len(report["partial_fallback"]) == 1
    assert report["ok"] is False


def test_check_one_ok_false_quando_so_missing():
    """Com missing mas sem partial_fallback → ok=False."""
    report = _check_one("X", "z:99b", {"a:32b"})
    assert report["missing"] == ["z:99b"]
    assert report["partial_fallback"] == {}
    assert report["ok"] is False


def test_check_one_ok_true_apenas_quando_zero_missing_e_zero_fallback():
    """ok=True só quando AMBAS missing e partial_fallback estão vazios."""
    report = _check_one("X", "a:32b,b:3b", {"a:32b", "b:3b"})
    assert report["missing"] == []
    assert report["partial_fallback"] == {}
    assert report["ok"] is True


def test_check_one_partial_pega_primeiro_candidato():
    """Quando há múltiplos candidatos partial, pega o primeiro encontrado."""
    # Não é estável em ordem entre sets, mas verificamos que pega ALGUM
    report = _check_one("X", "llama3.2:3b", {"llama3.2:latest", "llama3.2:1b", "llama3.2:8b"})
    fb = report["partial_fallback"].get("llama3.2:3b")
    assert fb is not None
    assert fb.startswith("llama3.2:")


# ===========================================================
# validate_models
# ===========================================================

def test_validate_models_all_ok_quando_tudo_exato():
    """Args explícitos + todos os modelos batem exato → all_ok=True."""
    with patch("backend.services.model_validator._list_remote_models",
               return_value=["a:32b", "b:32b"]):
        report = validate_models(
            modelo_analise="a:32b",
            modelo_busca="b:32b",
            hosts=["http://host"],
        )
    assert report["all_ok"] is True
    assert report["hosts_alive"] == ["http://host"]


def test_validate_models_all_ok_false_se_qualquer_um_falha():
    """Se analise OU busca falha, all_ok=False (operador AND)."""
    with patch("backend.services.model_validator._list_remote_models",
               return_value=["a:32b"]):
        report = validate_models(
            modelo_analise="a:32b",      # OK
            modelo_busca="modelo-x:99b", # missing
            hosts=["http://host"],
        )
    assert report["all_ok"] is False
    assert report["analise"]["ok"] is True
    assert report["busca"]["ok"] is False


def test_validate_models_all_ok_false_se_analise_falha():
    """Inverso do anterior — analise falha, busca OK."""
    with patch("backend.services.model_validator._list_remote_models",
               return_value=["b:32b"]):
        report = validate_models(
            modelo_analise="modelo-x:99b",
            modelo_busca="b:32b",
            hosts=["http://host"],
        )
    assert report["all_ok"] is False


def test_validate_models_dois_hosts_unifica_modelos():
    """Modelos de hosts diferentes são unidos na união (set update)."""
    def fake_list(host, **kwargs):
        return {"http://h1": ["a:32b"], "http://h2": ["b:32b"]}.get(host, [])

    with patch("backend.services.model_validator._list_remote_models",
               side_effect=fake_list):
        report = validate_models(
            modelo_analise="a:32b",
            modelo_busca="b:32b",
            hosts=["http://h1", "http://h2"],
        )
    assert report["all_ok"] is True
    assert sorted(report["hosts_alive"]) == ["http://h1", "http://h2"]


def test_validate_models_host_morto_nao_entra_em_hosts_alive():
    """Host que retorna [] (morto/error) NÃO aparece em hosts_alive."""
    def fake_list(host, **kwargs):
        return {"http://vivo": ["a:32b"], "http://morto": []}.get(host, [])

    with patch("backend.services.model_validator._list_remote_models",
               side_effect=fake_list):
        report = validate_models(
            modelo_analise="a:32b",
            modelo_busca="a:32b",
            hosts=["http://vivo", "http://morto"],
        )
    assert "http://vivo" in report["hosts_alive"]
    assert "http://morto" not in report["hosts_alive"]


def test_validate_models_zero_hosts_vivos_all_ok_false():
    """Sem hosts vivos, nenhum modelo é encontrado → all_ok=False."""
    with patch("backend.services.model_validator._list_remote_models",
               return_value=[]):
        report = validate_models(
            modelo_analise="a:32b",
            modelo_busca="b:32b",
            hosts=["http://h1", "http://h2"],
        )
    assert report["hosts_alive"] == []
    assert report["all_ok"] is False


def test_validate_models_le_config_quando_args_none():
    """Quando args são None, lê de backend.config (defaults reais)."""
    with patch("backend.services.model_validator._list_remote_models",
               return_value=[]):
        # Sem mockar config — só verifica que NÃO levanta
        report = validate_models()
    assert "analise" in report
    assert "busca" in report
    assert "hosts_alive" in report


def test_validate_models_hosts_total_eh_int():
    """`hosts_total` sempre é int."""
    with patch("backend.services.model_validator._list_remote_models",
               return_value=[]):
        report = validate_models(
            modelo_analise="a", modelo_busca="b", hosts=["http://h"]
        )
    assert isinstance(report["hosts_total"], int)
    assert report["hosts_total"] == 1


def test_validate_models_estrutura_completa_do_report():
    """Report deve ter todas as chaves esperadas."""
    with patch("backend.services.model_validator._list_remote_models",
               return_value=["a:32b"]):
        report = validate_models(
            modelo_analise="a:32b", modelo_busca="a:32b", hosts=["http://h"]
        )
    for key in ("all_ok", "hosts_alive", "hosts_total", "analise", "busca"):
        assert key in report
    for sub in ("requested", "matched", "missing", "partial_fallback", "ok", "label"):
        assert sub in report["analise"]
        assert sub in report["busca"]


# ===========================================================
# log_validation_warnings
# ===========================================================

def test_log_warnings_sem_hosts_alive_emite_warning_e_returna(caplog):
    """Sem hosts_alive → emite warning específico e retorna (early return)."""
    with caplog.at_level(logging.WARNING, logger="backend.services.model_validator"):
        log_validation_warnings({"hosts_alive": [], "analise": {}, "busca": {}})

    msgs = " ".join(r.message for r in caplog.records)
    assert "NENHUM host Ollama" in msgs


def test_log_warnings_sem_hosts_alive_nao_emite_warnings_de_modelos(caplog):
    """Sem hosts vivos, NÃO deve iterar pelos sub-reports."""
    with caplog.at_level(logging.WARNING, logger="backend.services.model_validator"):
        log_validation_warnings({
            "hosts_alive": [],
            "analise": {"missing": ["x"], "partial_fallback": {"y": "z"}},
            "busca": {},
        })

    # Não deve haver warning sobre missing 'x' nem partial 'y'
    msgs = " ".join(r.message for r in caplog.records)
    assert "'x'" not in msgs
    assert "'y'" not in msgs


def test_log_warnings_missing_modelos_loga_cada_um(caplog):
    """Cada modelo missing gera um warning separado."""
    with caplog.at_level(logging.WARNING, logger="backend.services.model_validator"):
        log_validation_warnings({
            "hosts_alive": ["http://h"],
            "analise": {"label": "MODELO_ANALISE", "missing": ["foo:99b"], "partial_fallback": {}},
            "busca": {"label": "MODELO_BUSCA", "missing": [], "partial_fallback": {}},
        })

    msgs = " ".join(r.message for r in caplog.records)
    assert "foo:99b" in msgs
    assert "MODELO_ANALISE" in msgs


def test_log_warnings_partial_fallback_loga_cada_um(caplog):
    """Cada par de partial_fallback gera um warning separado."""
    with caplog.at_level(logging.WARNING, logger="backend.services.model_validator"):
        log_validation_warnings({
            "hosts_alive": ["http://h"],
            "analise": {
                "label": "MODELO_ANALISE", "missing": [],
                "partial_fallback": {"llama3.2:3b": "llama3.2:latest"},
            },
            "busca": {"label": "MODELO_BUSCA", "missing": [], "partial_fallback": {}},
        })

    msgs = " ".join(r.message for r in caplog.records)
    assert "llama3.2:3b" in msgs
    assert "llama3.2:latest" in msgs
    assert "fallback" in msgs.lower()


def test_log_warnings_sem_problemas_nao_emite_warnings(caplog):
    """Tudo OK → zero warnings."""
    with caplog.at_level(logging.WARNING, logger="backend.services.model_validator"):
        log_validation_warnings({
            "hosts_alive": ["http://h"],
            "analise": {"label": "A", "missing": [], "partial_fallback": {}},
            "busca": {"label": "B", "missing": [], "partial_fallback": {}},
        })
    assert len(caplog.records) == 0


def test_log_warnings_partial_fallback_none_tratado_como_vazio(caplog):
    """`partial_fallback: None` (via `or {}`) → não levanta, vira dict vazio."""
    with caplog.at_level(logging.WARNING, logger="backend.services.model_validator"):
        log_validation_warnings({
            "hosts_alive": ["http://h"],
            "analise": {"label": "A", "missing": [], "partial_fallback": None},
            "busca": {"label": "B", "missing": [], "partial_fallback": None},
        })
    # Não deve levantar; logs vazios
    assert len(caplog.records) == 0


# ===========================================================
# Reforço de mutação — matar sobreviventes reais
# ===========================================================

def test_list_remote_models_status_199_retorna_vazio():
    """Status 199 (< 200) → []. Mata mutação `!= 200` → `> 200` ou `< 200`."""
    fake_resp = MagicMock()
    fake_resp.status_code = 199
    fake_resp.json.return_value = {"models": [{"name": "x"}]}
    with patch("backend.services.model_validator.requests.get", return_value=fake_resp):
        # Status 199 != 200 → retorna []. Mata `> 200` (199 não > 200, então passaria pelo if)
        assert _list_remote_models("http://host") == []


def test_list_remote_models_status_201_retorna_vazio():
    """Status 201 (> 200) → []. Mata mutação `!= 200` → `> 200` (201 > 200 entra no if).

    Combinado com 199: 199 mata o `> 200` (não > 200 → não entra if → retorna lista),
    201 mata o `< 200` (não < 200 → não entra if → retorna lista).
    """
    fake_resp = MagicMock()
    fake_resp.status_code = 201
    fake_resp.json.return_value = {"models": [{"name": "x"}]}
    with patch("backend.services.model_validator.requests.get", return_value=fake_resp):
        # Status 201 != 200 → retorna []
        assert _list_remote_models("http://host") == []


def test_check_one_partial_pega_PRIMEIRO_candidato_quando_dois_disponiveis():
    """Mata NumberReplacer em `candidates_partial[0]` → `[1]`.

    Como sets não têm ordem, precisamos garantir que aceita o primeiro (qualquer
    que seja). O risco do mutator é trocar `[0]` por `[1]`. Para detectar:
    quando há SÓ 1 candidato (lista de tamanho 1), `[1]` causa IndexError →
    o teste passa em produção mas falha sob mutação.
    """
    # all_models tem 1 único candidato `llama3.2:latest` para `llama3.2:3b`
    report = _check_one("X", "llama3.2:3b", {"llama3.2:latest"})
    # Mutator → candidates_partial[1] → IndexError → função levanta → teste falha
    assert report["partial_fallback"] == {"llama3.2:3b": "llama3.2:latest"}
    assert report["matched"] == ["llama3.2:latest"]


def test_validate_models_apenas_modelo_analise_none_le_de_config():
    """Mata `if modelo_analise is None or busca is None or hosts is None`:
    quando SÓ modelo_analise é None, ainda deve ler de config (entra no if)."""
    with patch("backend.services.model_validator._list_remote_models", return_value=[]):
        # Passa modelo_busca e hosts explicitamente, mas modelo_analise=None
        report = validate_models(
            modelo_analise=None,
            modelo_busca="b:3b",
            hosts=["http://h"],
        )
        # Deve ter lido modelo_analise da config (não None)
        assert isinstance(report["analise"]["requested"], list)


def test_validate_models_apenas_modelo_busca_none_le_de_config():
    """Mata mutações no segundo termo do `or`."""
    with patch("backend.services.model_validator._list_remote_models", return_value=[]):
        report = validate_models(
            modelo_analise="a:3b",
            modelo_busca=None,
            hosts=["http://h"],
        )
        assert isinstance(report["busca"]["requested"], list)


def test_validate_models_apenas_hosts_none_le_de_config():
    """Mata mutações no terceiro termo do `or`."""
    with patch("backend.services.model_validator._list_remote_models", return_value=[]):
        report = validate_models(
            modelo_analise="a:3b",
            modelo_busca="b:3b",
            hosts=None,
        )
        # hosts foi lido de config — deve haver hosts_total >= 0
        assert isinstance(report["hosts_total"], int)


def test_validate_models_nenhum_none_NAO_le_config():
    """Quando TODOS args são preenchidos, NÃO entra no if → não importa de config."""
    with patch("backend.services.model_validator._list_remote_models",
               return_value=["explicit:3b"]):
        report = validate_models(
            modelo_analise="explicit:3b",
            modelo_busca="explicit:3b",
            hosts=["http://h"],
        )
        # Verifica que usou EXATAMENTE o que passamos (não config)
        assert "explicit:3b" in report["analise"]["requested"]
        assert report["all_ok"] is True


def test_validate_models_hosts_como_tuple_calcula_hosts_total():
    """Mata `if not isinstance(hosts, list)` — passa tuple e verifica hosts_total.

    Quando hosts é tuple (não list), código usa len(list(hosts)) que CONSOME o
    iterator. Quando é list, usa len(hosts) direto.
    """
    with patch("backend.services.model_validator._list_remote_models", return_value=[]):
        report = validate_models(
            modelo_analise="a:3b",
            modelo_busca="b:3b",
            hosts=("http://h1", "http://h2"),  # tuple, não lista
        )
        assert report["hosts_total"] == 2


def test_validate_models_hosts_como_lista_calcula_hosts_total():
    """Caso normal: hosts é lista → hosts_total = len(hosts) direto."""
    with patch("backend.services.model_validator._list_remote_models", return_value=[]):
        report = validate_models(
            modelo_analise="a:3b",
            modelo_busca="b:3b",
            hosts=["http://h1", "http://h2", "http://h3"],
        )
        assert report["hosts_total"] == 3


def test_check_one_match_parcial_quando_base_NAO_e_prefixo_completo():
    """Mata Eq_GtE em `m.split(':')[0] == base`: garante que o teste é IGUALDADE
    exata, não comparação ordinal.

    Se mutator trocar `==` por `>=`, modelos com base lexicograficamente >=
    o pedido seriam aceitos como partial — comportamento incorreto.
    """
    # all_models = {'aaa:1'} (base 'aaa'), pedido = 'llama:3b' (base 'llama')
    # 'aaa' == 'llama' → False (corrigido)
    # 'aaa' >= 'llama' → False (a < l)
    # Então neste caso não há diferença observável. Mas:
    # all_models = {'zzz:1'}, pedido = 'llama:3b'
    # 'zzz' == 'llama' → False
    # 'zzz' >= 'llama' → True (z > l)  ← mutator deixaria isso passar!
    report = _check_one("X", "llama:3b", {"zzz:1"})
    # Não deve haver match parcial — bases são totalmente diferentes
    assert report["partial_fallback"] == {}
    assert report["missing"] == ["llama:3b"]
    assert report["matched"] == []


# ===========================================================
# Round 3: matar 10 sobreviventes restantes para chegar a 90%
# ===========================================================

def test_validate_models_apenas_modelo_analise_none_le_de_config_e_usa_valor(monkeypatch):
    """Mata múltiplas mutações em L96/L98/L100 (AddNot, Is_IsNot, OrWithAnd).

    Quando modelo_analise=None, o código DEVE ler `backend.config.MODELO_ANALISE`.
    Verificamos pelo VALOR específico no requested, não só pelo tipo.
    """
    import backend.config as cfg
    monkeypatch.setattr(cfg, "MODELO_ANALISE", "configvalueanalise:3b")
    monkeypatch.setattr(cfg, "MODELO_BUSCA", "configvaluebusca:3b")
    with patch("backend.services.model_validator._list_remote_models",
               return_value=[]):
        report = validate_models(
            modelo_analise=None,
            modelo_busca="passed_busca:3b",
            hosts=["http://h"],
        )
        # Mutator AddNot (L96:7): não entra no if → modelo_analise fica None → requested=[]
        # Mutator L98 AddNot/Is_IsNot: pula leitura específica de MODELO_ANALISE
        assert "configvalueanalise:3b" in report["analise"]["requested"], (
            f"Esperava configvalueanalise no requested: {report['analise']['requested']}"
        )
        # E busca foi explícito → usa valor passado
        assert "passed_busca:3b" in report["busca"]["requested"]


def test_validate_models_apenas_modelo_busca_none_le_da_config_valor(monkeypatch):
    """Mata mutações L100 (`if modelo_busca is None`)."""
    import backend.config as cfg
    monkeypatch.setattr(cfg, "MODELO_ANALISE", "cfg_analise:3b")
    monkeypatch.setattr(cfg, "MODELO_BUSCA", "cfg_busca_unico:3b")
    with patch("backend.services.model_validator._list_remote_models",
               return_value=[]):
        report = validate_models(
            modelo_analise="passed_analise:3b",
            modelo_busca=None,
            hosts=["http://h"],
        )
        assert "cfg_busca_unico:3b" in report["busca"]["requested"]
        assert "passed_analise:3b" in report["analise"]["requested"]


def test_validate_models_apenas_hosts_none_le_da_config(monkeypatch):
    """Mata mutações em L96 (3º termo do `or`) e L102/103 (hosts=...)."""
    import backend.config as cfg
    monkeypatch.setattr(cfg, "MODELO_ANALISE", "cfg_a:3b")
    monkeypatch.setattr(cfg, "MODELO_BUSCA", "cfg_b:3b")
    monkeypatch.setattr(cfg, "OLLAMA_REMOTO_URL", "http://remoto.test")
    monkeypatch.setattr(cfg, "OLLAMA_LOCAL_URL", "http://local.test")
    with patch("backend.services.model_validator._list_remote_models",
               return_value=[]):
        report = validate_models(
            modelo_analise="passed_a:3b",
            modelo_busca="passed_b:3b",
            hosts=None,
        )
        # hosts foi lido de config → hosts_total deve refletir os 2 hosts
        assert report["hosts_total"] == 2


def test_validate_models_todos_explicitos_NAO_le_config(monkeypatch):
    """Quando TODOS args preenchidos, NÃO lê config — usa exatamente o passado."""
    import backend.config as cfg
    # Seta valores de config bem distintos
    monkeypatch.setattr(cfg, "MODELO_ANALISE", "from_config_NUNCA_DEVE_APARECER")
    monkeypatch.setattr(cfg, "MODELO_BUSCA", "from_config_TAMBEM_NUNCA")
    with patch("backend.services.model_validator._list_remote_models",
               return_value=["explicito:3b"]):
        report = validate_models(
            modelo_analise="explicito:3b",
            modelo_busca="explicito:3b",
            hosts=["http://h"],
        )
        # Mutator AddNot (L96:7) inverteria: entraria no if → modelos viriam da config
        # Asserção: "from_config_*" NÃO deve aparecer
        for val in report["analise"]["requested"]:
            assert "from_config" not in val
        for val in report["busca"]["requested"]:
            assert "from_config" not in val
        assert report["analise"]["requested"] == ["explicito:3b"]
        assert report["busca"]["requested"] == ["explicito:3b"]


def test_validate_models_modelo_analise_e_busca_none_le_ambos_da_config(monkeypatch):
    """2 None + hosts setado: lê AMBOS modelo_analise e modelo_busca da config."""
    import backend.config as cfg
    monkeypatch.setattr(cfg, "MODELO_ANALISE", "cfg_dual_a:3b")
    monkeypatch.setattr(cfg, "MODELO_BUSCA", "cfg_dual_b:3b")
    with patch("backend.services.model_validator._list_remote_models",
               return_value=[]):
        report = validate_models(
            modelo_analise=None,
            modelo_busca=None,
            hosts=["http://h"],
        )
        assert "cfg_dual_a:3b" in report["analise"]["requested"]
        assert "cfg_dual_b:3b" in report["busca"]["requested"]


def test_validate_models_apenas_modelo_busca_passado_le_resto_da_config(monkeypatch):
    """modelo_analise=None + hosts=None + modelo_busca passado."""
    import backend.config as cfg
    monkeypatch.setattr(cfg, "MODELO_ANALISE", "cfg_only_a:3b")
    monkeypatch.setattr(cfg, "MODELO_BUSCA", "cfg_should_be_overridden:3b")
    monkeypatch.setattr(cfg, "OLLAMA_REMOTO_URL", "http://x.test")
    monkeypatch.setattr(cfg, "OLLAMA_LOCAL_URL", "http://y.test")
    with patch("backend.services.model_validator._list_remote_models",
               return_value=[]):
        report = validate_models(
            modelo_analise=None,
            modelo_busca="passed_busca_only:3b",
            hosts=None,
        )
        assert "cfg_only_a:3b" in report["analise"]["requested"]
        assert "passed_busca_only:3b" in report["busca"]["requested"]
        assert "cfg_should_be_overridden:3b" not in report["busca"]["requested"]
        # 2 hosts da config
        assert report["hosts_total"] == 2
