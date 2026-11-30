"""Teste L-1: evaluate_github_url não segue redirects (não vaza Authorization).

Contexto da correção (L-1, LOW): em `backend/size_advisor.py`, as duas chamadas
`requests.get` ao endpoint base do repositório e ao endpoint `/languages` usavam
`allow_redirects` no default (True). Com um `github_token`, o header
`Authorization` seguiria um redirect 3xx para um host arbitrário, vazando a
credencial. A correção fixa `allow_redirects=False` em AMBAS as chamadas — o host
é fixo (api.github.com) e não deveria redirecionar; um 3xx cai no ramo != 200.

Este teste é air-gapped: o fake substitui `requests.get` no namespace de
size_advisor, captura os kwargs de cada chamada e devolve respostas simuladas
(.status_code / .json()), sem nenhum acesso à rede.
"""
from __future__ import annotations

from unittest.mock import patch


class _FakeResponse:
    """Resposta HTTP simulada — só o necessário para o advisor (sem rede)."""

    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict:
        return self._payload


def test_evaluate_github_url_ambas_chamadas_sem_redirect():
    """Prova que ambas as requisições passam allow_redirects=False.

    O fake captura os kwargs de cada `requests.get` e devolve respostas 200
    simuladas (repo base + /languages). Verificamos que a flag está presente e
    é False nas DUAS chamadas, evitando que o header Authorization siga um 3xx.
    """
    from backend.size_advisor import evaluate_github_url

    captured: list[dict] = []

    def fake_get(url, **kwargs):
        captured.append(kwargs)
        # 1a chamada = endpoint base do repo (size em KB);
        # 2a chamada = endpoint /languages.
        if url.endswith("/languages"):
            return _FakeResponse(200, {"Python": 1000, "JavaScript": 500})
        return _FakeResponse(200, {"size": 1024})  # 1 MB em KB

    # `size: 1024` KB => 1 MB => ~341 arquivos estimados, o que cruza o limiar de
    # "complexo" e faz _decide() recomendar nuvem. Nesse ramo, rank_models_for_task
    # bate na rede (OpenRouter + câmbio), adicionando requests.get extras que o
    # fake acima capturaria — poluindo a contagem e violando o air-gap quando há
    # OPENROUTER_API_KEY no ambiente. Neutralizamos o ranking (irrelevante para
    # este teste, que só verifica allow_redirects nas chamadas ao GitHub).
    def _fake_rank(*a, **k):
        return {"models": [], "usd_brl": 0.0, "fx_source": "test"}

    with patch("backend.size_advisor.requests.get", side_effect=fake_get), \
         patch("backend.openrouter_catalog.rank_models_for_task", side_effect=_fake_rank):
        result = evaluate_github_url(
            "https://github.com/owner/repo", github_token="token-secreto"
        )

    # As duas requisições aconteceram (base + /languages)
    assert len(captured) == 2, f"esperava 2 chamadas, veio {len(captured)}"

    # AMBAS devem passar allow_redirects=False explicitamente
    for i, kwargs in enumerate(captured):
        assert "allow_redirects" in kwargs, (
            f"chamada {i} não passou allow_redirects: {kwargs}"
        )
        assert kwargs["allow_redirects"] is False, (
            f"chamada {i} deveria ter allow_redirects=False: {kwargs}"
        )

    # Sanidade: o advisor processou as respostas simuladas normalmente
    assert result.metrics.source == "github_api"
    assert result.metrics.total_size_mb == 1.0


def test_evaluate_github_url_redirect_3xx_tratado_como_falha():
    """Um 3xx na chamada base não é tratado como sucesso.

    Como agora não seguimos redirects, um 302 vira o status retornado e deve
    cair no ramo `status_code != 200` — sem crash e sem dados de avaliação.
    """
    from backend.size_advisor import evaluate_github_url

    def fake_get(url, **kwargs):
        # API não deveria redirecionar; se vier 302, tratamos como não-OK.
        return _FakeResponse(302, {})

    with patch("backend.size_advisor.requests.get", side_effect=fake_get):
        result = evaluate_github_url(
            "https://github.com/owner/repo", github_token="token-secreto"
        )

    assert result.recommend_cloud is False
    assert "302" in " ".join(result.reasons)
