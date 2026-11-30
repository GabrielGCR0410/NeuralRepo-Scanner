"""Avisos da interface em Chromium headless: URL do GitLab e do Bitbucket, falhas
comuns explicadas em frase simples e modelos ausentes na aba LLM.

Mesmo harness das etapas 2 a 4 (`test_etapa3_router_frontend_ui.py`): `index.html`
+ `script_v4.js` REAIS, rede 100% interceptada (mesma origem -> app FastAPI via
`TestClient`; CDNs -> stubs; resto abortado), rotas de análise e de provedores
mockadas por teste. Sem Playwright ou sem o Chromium dele, os testes são pulados.

Cobre:
  * o campo principal aceitava só GitHub e Hugging Face, embora o backend colete
    também GitLab e Bitbucket (github_scanner.get_repo_details);
  * o alerta de fim de análise mostrava só o erro técnico: 'conexao recusada em
    <host>' (Ollama fora do ar) e 'Não foi possível acessar <url>' (sem internet);
  * a aba LLM ignorava `models_validation`: modelo ausente, ou trocado por outro da
    mesma família, passava sem aviso;
  * a aba LLM mostra só os provedores permitidos no momento (`allowed_providers`):
    com a nuvem desligada, o Ollama e o LM Studio, sem citar provedor de nuvem
    nem uma quantidade fixa de provedores.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.test_etapa2_router_frontend_ui import cliente_app, navegador  # noqa: F401 — fixtures
from tests.test_etapa3_router_frontend_ui import _status, abrir_pagina  # noqa: F401

_HTML = Path(__file__).resolve().parents[1] / "frontend" / "index.html"


def _mocks_analise(corpos: list, status_final: dict) -> dict:
    """POST /api/analyze guarda o corpo e cria a tarefa an-1, que já vem encerrada."""
    def _analisar(req):
        corpos.append(json.loads(req.post_data))
        return 200, {"task_id": "an-1", "status": "pending"}

    return {
        ("POST", r"/api/analyze"): _analisar,
        ("GET", r"/api/status/an-1"): lambda req: (200, status_final),
    }


def _analisar(sessao, url: str) -> None:
    sessao.page.fill("#repoUrl", url)
    sessao.page.click("#analyzeBtn")


# ---------------------------------------------------------------------------
# URL do GitLab e do Bitbucket
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "https://gitlab.com/grupo/projeto",
    "https://bitbucket.org/equipe/repositorio",
])
def test_url_do_gitlab_e_do_bitbucket_vai_para_a_analise(abrir_pagina, url):
    corpos = []
    sessao = abrir_pagina(_mocks_analise(corpos, _status("cancelled")))
    _analisar(sessao, url)

    sessao.esperar_que(lambda: sessao.dialogos, timeout_s=8)
    assert [c["url"] for c in corpos] == [url]
    assert not [d for d in sessao.dialogos if "URL válida" in d], sessao.dialogos


def test_url_de_outro_host_e_recusada_citando_os_quatro(abrir_pagina):
    corpos = []
    sessao = abrir_pagina(_mocks_analise(corpos, _status("cancelled")))
    _analisar(sessao, "https://example.com/dono/repo")

    sessao.esperar_que(lambda: sessao.dialogos)
    assert sessao.dialogos == ["alert: Por favor, insira uma URL válida do GitHub, GitLab, "
                               "Bitbucket ou Hugging Face."]
    assert corpos == []


# ---------------------------------------------------------------------------
# Falhas comuns em frase simples
# ---------------------------------------------------------------------------

def test_ollama_fora_do_ar_vira_frase_simples_com_o_detalhe(abrir_pagina):
    # Formato real: _motivos_das_falhas junta os provedores com '; ', e o
    # OllamaProvider junta as tentativas com ' | '.
    erro = ("Todos os 2 providers falharam. Motivos: ollama: Ollama falhou em todos os "
            "hosts/modelos -> llama3.1:8b-instruct-q4_K_M@Este computador: conexao recusada em "
            "http://127.0.0.1:11434 | llama3.2:latest@Este computador: conexao recusada em "
            "http://127.0.0.1:11434; lmstudio: lmstudio: timeout")
    sessao = abrir_pagina(_mocks_analise([], _status("error", error=erro)))
    _analisar(sessao, "https://github.com/octocat/Hello-World")

    sessao.esperar_que(lambda: sessao.dialogos, timeout_s=8)
    assert sessao.dialogos[0].startswith(
        "alert: Erro de processamento: O Ollama não respondeu em http://127.0.0.1:11434: "
        "confira se ele está aberto.\n"), sessao.dialogos
    assert f"Detalhe: {erro}" in sessao.dialogos[0]


@pytest.mark.parametrize("erro, esperado", [
    ("Não foi possível acessar https://github.com/octocat/Hello-World",
     "Não foi possível acessar https://github.com/octocat/Hello-World\n"
     "Sem internet? Offline, use a aba Skills."),
    ("Rate limit do GitHub atingido.", "Rate limit do GitHub atingido."),  # sem dica
], ids=["sem-internet", "outro-erro"])
def test_dica_de_internet_so_quando_a_coleta_nao_alcanca_o_host(abrir_pagina, erro, esperado):
    sessao = abrir_pagina(_mocks_analise([], _status("error", error=erro)))
    _analisar(sessao, "https://github.com/octocat/Hello-World")

    sessao.esperar_que(lambda: sessao.dialogos, timeout_s=8)
    assert sessao.dialogos[0] == f"alert: Erro de processamento: {esperado}"


# ---------------------------------------------------------------------------
# Modelos ausentes na aba LLM
# ---------------------------------------------------------------------------

_OLLAMA = {"name": "ollama", "configured": True, "available": True, "latency_ms": 12,
           "usage": {"calls": 0, "success": 0, "failed": 0, "fallback_triggered": 0,
                     "last_model": "", "last_at": None},
           "circuit": {"is_open": False, "consecutive_fatal": 0}}


def _aba_llm(abrir_pagina, validacao):
    corpo = {"providers": [_OLLAMA], "active_chain": ["ollama"], "order_configured": "ollama",
             "pin": None, "local_only": True, "allowed_providers": ["lmstudio", "ollama"],
             "models_validation": validacao}
    sessao = abrir_pagina({("GET", r"/api/llm/providers"): lambda req: (200, corpo)})
    sessao.page.click("#tabBtnLlm")
    sessao.page.locator("#llmProvidersList .llm-provider-card").first.wait_for(
        state="visible", timeout=10000)
    return sessao


def test_aviso_de_modelos_ausentes_fica_acima_dos_cards(abrir_pagina):
    sessao = _aba_llm(abrir_pagina, {
        "all_ok": False, "hosts_alive": ["http://127.0.0.1:11434"], "hosts_total": 1,
        "analise": {"label": "MODELO_ANALISE", "missing": ["llama3.1:8b-instruct-q4_K_M"],
                    "partial_fallback": {}, "ok": False},
        "busca": {"label": "MODELO_BUSCA", "missing": [],
                  "partial_fallback": {"qwen2.5-coder:32b": "qwen2.5-coder:3b"}, "ok": False},
    })
    texto = sessao.page.inner_text("#llmModelsWarning")
    assert "Modelos ausentes: llama3.1:8b-instruct-q4_K_M." in texto
    assert "Em uso no lugar: qwen2.5-coder:32b → qwen2.5-coder:3b." in texto
    assert "Rode ollama pull <modelo> ou ajuste MODELO_ANALISE ou MODELO_BUSCA no .env." in texto
    primeiro = sessao.page.evaluate(
        "() => document.getElementById('llmProvidersList').firstElementChild.id")
    assert primeiro == "llmModelsWarning"


@pytest.mark.parametrize("validacao", [
    None,  # a conferência do boot ainda não terminou
    {"all_ok": True, "hosts_alive": ["http://127.0.0.1:11434"],
     "analise": {"label": "MODELO_ANALISE", "missing": [], "partial_fallback": {}},
     "busca": {"label": "MODELO_BUSCA", "missing": [], "partial_fallback": {}}},
], ids=["sem-relatorio", "tudo-certo"])
def test_sem_problema_nos_modelos_nao_ha_aviso(abrir_pagina, validacao):
    sessao = _aba_llm(abrir_pagina, validacao)
    assert sessao.page.locator("#llmModelsWarning").count() == 0


def test_sem_host_ollama_no_ar_o_aviso_nao_lista_os_modelos(abrir_pagina):
    """Sem host no ar, o validador dá todos os modelos como ausentes."""
    sessao = _aba_llm(abrir_pagina, {
        "all_ok": False, "hosts_alive": [], "hosts_total": 1,
        "analise": {"label": "MODELO_ANALISE", "partial_fallback": {},
                    "missing": ["llama3.1:8b-instruct-q4_K_M", "llama3.2:latest"]},
        "busca": {"label": "MODELO_BUSCA", "missing": ["qwen2.5-coder:32b"], "partial_fallback": {}},
    })
    texto = sessao.page.inner_text("#llmModelsWarning")
    assert "nenhum host Ollama no ar" in texto
    assert "Modelos ausentes" not in texto


def test_nome_de_modelo_no_aviso_e_texto_e_nao_html(abrir_pagina):
    sessao = _aba_llm(abrir_pagina, {
        "all_ok": False, "hosts_alive": ["http://127.0.0.1:11434"],
        "analise": {"label": "MODELO_ANALISE", "partial_fallback": {},
                    "missing": ['<img src=x onerror="window.__xss=1">']},
        "busca": None,
    })
    assert sessao.page.locator("#llmModelsWarning img").count() == 0
    assert '<img src=x onerror="window.__xss=1">' in sessao.page.inner_text("#llmModelsWarning")
    assert sessao.page.evaluate("() => window.__xss === undefined")


# ---------------------------------------------------------------------------
# Aba LLM: só os provedores permitidos no momento
# ---------------------------------------------------------------------------

_NUVEM = ("openrouter", "nvidia", "xai", "openai", "google")


def _provedor(nome: str, **extra) -> dict:
    return {**_OLLAMA, "name": nome, **extra}


# A rota real já tira os provedores fora da allowlist. A resposta dublada traz
# cinco, com os de nuvem na cadeia, para o filtro da interface ser o único a agir.
_CINCO = ["ollama", "openrouter", "nvidia", "lmstudio", "google"]


def _aba_llm_com(abrir_pagina, provedores, **campos):
    corpo = {"providers": provedores, "active_chain": [p["name"] for p in provedores],
             "order_configured": ",".join(p["name"] for p in provedores), "pin": None,
             "models_validation": None, **campos}
    sessao = abrir_pagina({("GET", r"/api/llm/providers"): lambda req: (200, corpo)})
    sessao.page.click("#tabBtnLlm")
    sessao.page.locator("#llmProvidersList .llm-provider-card").first.wait_for(
        state="visible", timeout=10000)
    return sessao


def _cards(sessao) -> list[str]:
    """Nome de cada card, como está na página (o CSS o mostra em maiúsculas)."""
    return sessao.page.locator("#llmProvidersList .llm-provider-card h3").all_text_contents()


def _cadeia(sessao) -> list[str]:
    return sessao.page.locator("#llmChainBadge .llm-chain-pill").all_text_contents()


def test_com_a_nuvem_desligada_a_aba_llm_mostra_so_os_provedores_locais(abrir_pagina):
    """O padrão: só o Ollama e o LM Studio aparecem, nos cards e na cadeia, e
    nada na aba cita um provedor de nuvem nem uma quantidade de provedores."""
    sessao = _aba_llm_com(
        abrir_pagina,
        [_provedor(n, usage={**_OLLAMA["usage"], "last_model": f"modelo-de-{n}"}) for n in _CINCO],
        local_only=True, allowed_providers=["lmstudio", "ollama"])
    assert _cards(sessao) == ["ollama", "lmstudio"]
    assert _cadeia(sessao) == ["1. ollama", "2. lmstudio"]

    texto = sessao.page.inner_text("#llmTab")
    assert "Status e estatísticas dos provedores em uso." in texto
    assert "só os provedores locais aparecem" in texto
    for nome in _NUVEM:
        assert nome not in texto.lower(), nome
    assert not re.search(r"\d+\s+(providers|provedores)", texto, re.IGNORECASE)
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_com_a_nuvem_permitida_o_provedor_de_nuvem_permitido_aparece(abrir_pagina):
    sessao = _aba_llm_com(abrir_pagina, [_provedor(n) for n in _CINCO],
                          local_only=False, allowed_providers=["lmstudio", "ollama", "openrouter"])
    assert _cards(sessao) == ["ollama", "openrouter", "lmstudio"]   # na ordem da resposta
    assert _cadeia(sessao) == ["1. ollama", "2. openrouter", "3. lmstudio"]
    texto = sessao.page.inner_text("#llmProvidersList").lower()
    assert "nvidia" not in texto and "google" not in texto        # fora da lista: continuam de fora


def test_sem_a_lista_de_permitidos_a_aba_llm_mostra_todos(abrir_pagina):
    """Resposta sem `allowed_providers` (ou com o campo fora do formato): a aba
    não esconde nada por engano."""
    sessao = _aba_llm_com(abrir_pagina, [_provedor(n) for n in _CINCO], local_only=True)
    assert _cards(sessao) == _CINCO
    assert _cadeia(sessao) == [f"{i}. {n}" for i, n in enumerate(_CINCO, 1)]

    sessao = _aba_llm_com(abrir_pagina, [_provedor(n) for n in _CINCO], allowed_providers=None)
    assert _cards(sessao) == _CINCO


def test_nome_do_provedor_e_comparado_sem_diferenca_de_caixa(abrir_pagina):
    sessao = _aba_llm_com(abrir_pagina, [_provedor("Ollama"), _provedor("LMStudio"), _provedor("OpenRouter")],
                          local_only=True, allowed_providers=["lmstudio", " OLLAMA "])
    assert _cards(sessao) == ["Ollama", "LMStudio"]


def test_sem_provedor_permitido_na_resposta_a_aba_llm_avisa(abrir_pagina):
    corpo = {"providers": [_provedor("openrouter")], "active_chain": ["openrouter"],
             "local_only": True, "allowed_providers": ["lmstudio", "ollama"], "models_validation": None}
    sessao = abrir_pagina({("GET", r"/api/llm/providers"): lambda req: (200, corpo)})
    sessao.page.click("#tabBtnLlm")
    sessao.esperar("() => document.getElementById('llmProvidersList').textContent.includes('Nenhum provedor')")
    assert sessao.page.inner_text("#llmProvidersList") == "Nenhum provedor em uso."
    assert _cards(sessao) == [] and _cadeia(sessao) == []


def test_provedor_local_sem_resposta_nao_fala_em_chave(abrir_pagina):
    """O LM Studio fechado vem como não configurado. Ele não usa chave: o card
    diz que o servidor não respondeu."""
    sessao = _aba_llm_com(
        abrir_pagina,
        [_provedor("ollama"), _provedor("lmstudio", configured=False, available=False),
         _provedor("openrouter", configured=False, available=False)],
        local_only=False, allowed_providers=["lmstudio", "ollama", "openrouter"])
    cards = sessao.page.locator("#llmProvidersList .llm-provider-card")
    assert "Configurado: ✗ (o servidor não respondeu)" in cards.nth(1).inner_text()
    assert "API key" not in cards.nth(1).inner_text()
    assert "Configurado: ✗ (sem API key)" in cards.nth(2).inner_text()


def test_valores_da_resposta_dos_provedores_sao_texto_e_nao_html(abrir_pagina):
    """Nome, cadeia, modelo, motivo e os números dos cards vêm da resposta:
    nenhum deles vira HTML na aba."""
    hostil = '<img src=x onerror="window.__xss=1">'
    uso = {"calls": hostil, "success": hostil, "failed": hostil, "fallback_triggered": hostil,
           "last_model": hostil, "last_at": None}
    aberto = {"is_open": True, "consecutive_fatal": hostil, "cooldown_remaining_s": hostil,
              "last_reason": hostil}
    sessao = _aba_llm_com(
        abrir_pagina,
        [_provedor(hostil, latency_ms=hostil, usage=uso, circuit=aberto),
         _provedor("ollama", latency_ms=hostil, usage=uso,
                   circuit={"is_open": False, "consecutive_fatal": hostil})],
        local_only=True, allowed_providers=[hostil, "ollama"])
    assert _cards(sessao) == [hostil, "ollama"]
    assert _cadeia(sessao) == [f"1. {hostil}", "2. ollama"]
    assert sessao.page.locator("#llmTab img").count() == 0
    primeiro = sessao.page.locator("#llmProvidersList .llm-provider-card").first.inner_text()
    assert f"Motivo: {hostil}" in primeiro and "por 0s." in primeiro
    assert sessao.page.evaluate("() => window.__xss === undefined")
    assert sessao.erros_pagina == []


def test_index_carrega_a_versao_nova_do_script():
    """Cache-busting: sem subir o ?v=, o navegador serve o script_v4.js antigo."""
    html = _HTML.read_text(encoding="utf-8")
    assert int(re.search(r'script_v4\.js\?v=(\d+)', html).group(1)) >= 37
