"""Etapa 4 (llm-providers#17) — validador de modelos no boot e nomes sem tag.

ACHADO: _check_one comparava strings exatas. MODELO_BUSCA='bge-m3' contra o host
'bge-m3:latest' virava "fallback parcial" (ok=False, all_ok=False) com o WARNING
"'bge-m3' nao existe exato ... pode ser tamanho/versao diferente!" — mas o Ollama
resolve nome sem tag como ':latest', é o MESMO modelo. Com ['bge-m3:567m',
'bge-m3:latest'] no host ainda podia apontar o '567m' (ordem de set).

Air-gapped: _list_remote_models dublado.
"""
from __future__ import annotations

import logging

import pytest

from backend.services import model_validator as V


def _valida(monkeypatch, tags, analise="llama3.1:8b", busca="bge-m3"):
    monkeypatch.setattr(V, "_list_remote_models", lambda host, timeout=(1.0, 3.0): list(tags))
    return V.validate_models(modelo_analise=analise, modelo_busca=busca, hosts=["http://h"])


def test_nome_sem_tag_casa_o_latest(monkeypatch, caplog):
    rel = _valida(monkeypatch, ["bge-m3:latest", "llama3.1:8b"])
    assert rel["busca"]["ok"] is True
    assert rel["busca"]["matched"] == ["bge-m3:latest"]
    assert rel["busca"]["partial_fallback"] == {}
    assert rel["all_ok"] is True
    caplog.set_level(logging.WARNING)
    V.log_validation_warnings(rel)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_nome_sem_tag_prefere_o_latest_entre_varias_tags(monkeypatch):
    rel = _valida(monkeypatch, ["bge-m3:567m", "bge-m3:latest", "llama3.1:8b"])
    assert rel["busca"]["matched"] == ["bge-m3:latest"] and rel["busca"]["ok"] is True


def test_nome_com_namespace_sem_tag(monkeypatch):
    rel = _valida(monkeypatch, ["usuario/modelo:latest", "llama3.1:8b"], busca="usuario/modelo")
    assert rel["busca"]["ok"] is True


def test_sem_latest_no_host_continua_fallback_parcial(monkeypatch):
    """'bge-m3' (= bge-m3:latest) ausente, só outra tag: aviso legítimo, como antes."""
    rel = _valida(monkeypatch, ["bge-m3:567m", "llama3.1:8b"])
    assert rel["busca"]["partial_fallback"] == {"bge-m3": "bge-m3:567m"}
    assert rel["busca"]["ok"] is False


def test_fallback_parcial_com_tag_e_deterministico(monkeypatch):
    """Tag pedida ausente: aponta a 1ª tag da família em ordem — a mesma ordem em
    que build_ollama_attempt_plan tenta os matches por família."""
    for tags in (["llama3.2:latest", "llama3.2:1b"], ["llama3.2:1b", "llama3.2:latest"]):
        rel = _valida(monkeypatch, tags + ["bge-m3:latest"], analise="llama3.2:3b")
        assert rel["analise"]["partial_fallback"] == {"llama3.2:3b": "llama3.2:1b"}


def test_nome_exato_e_ausente_inalterados(monkeypatch):
    rel = _valida(monkeypatch, ["llama3.1:8b", "bge-m3:latest"],
                  analise="llama3.1:8b,nao-existe:1b", busca="bge-m3:latest")
    assert rel["analise"]["matched"] == ["llama3.1:8b"]
    assert rel["analise"]["missing"] == ["nao-existe:1b"]
    assert rel["busca"]["ok"] is True
