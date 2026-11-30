"""Conftest do projeto-raiz: skip automático para testes que exigem servidor live.

Os testes legados `test_backend.py` e `test_e2e_search.py` (na raiz, fora de
`tests/`) fazem requests HTTP — e, no caso do E2E, dirigem um browser Playwright
— contra `http://127.0.0.1:8003`. Quando o servidor não está rodando, OU está no
ar mas lento/saturado demais para responder a tempo, eles estouram o timeout
(8s no urllib, 30s no Playwright) e FALHAM, virando ruído ambiental na suíte.

Para eliminar esse ruído, antes de CADA teste desses módulos fazemos um
health-check HTTP rápido (timeout curto). Se o servidor não responde a tempo, o
teste é PULADO (`skip`) em vez de falhar.

Por que HTTP e não TCP: um simples TCP-connect check (a porta aceita conexão?)
passaria mesmo com o servidor no ar mas lento demais para servir requests — que
é justamente o caso que gerava as falhas por timeout. O health-check HTTP exige
uma RESPOSTA de verdade dentro do timeout curto.

Por que por teste (hook `pytest_runtest_setup`) e não só na coleta: se o servidor
degradar no meio de uma execução longa, os testes seguintes pulam em vez de
falhar. Para o restante da suíte (não live-server) o hook é um no-op barato —
apenas compara strings do nodeid, sem tocar a rede.

Host/porta podem ser sobrescritos via env (`NEURALREPO_TEST_HOST`,
`NEURALREPO_TEST_PORT`) — útil para apontar a outro servidor ou para validar o
próprio skip apontando a uma porta morta.
"""
from __future__ import annotations

import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

# HERMETICIDADE — tem de rodar ANTES de qualquer `import backend...` (este é o
# primeiro conftest carregado): sem `.env` real, sem chaves de provider, e banco/
# artefatos/índices/log de custo num diretório temporário. Ver hermetic_test_env.py.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hermetic_test_env  # noqa: E402

hermetic_test_env.ativar()

import pytest  # noqa: E402


_SERVER_HOST = os.environ.get("NEURALREPO_TEST_HOST", "127.0.0.1")
_SERVER_PORT = int(os.environ.get("NEURALREPO_TEST_PORT", "9000"))

# Os testes live disparam operações REAIS (análises, uploads, DELETE) no servidor
# que responder na porta — ou seja, no servidor de PRODUÇÃO com o banco real.
# Por isso são OPT-IN: só rodam com NEURALREPO_LIVE_TESTS=1 (idealmente contra um
# servidor de teste). Antes rodavam sozinhos sempre que algo respondia na porta.
_LIVE_OPT_IN = os.environ.get("NEURALREPO_LIVE_TESTS", "").strip().lower() in ("1", "true", "yes", "on")

# Módulos legados que dependem de um servidor uvicorn vivo em :APP_PORT.
_LIVE_SERVER_FILES = ("test_backend.py", "test_e2e_search.py", "test_health.py")


def _server_http_responsive(timeout: float = 3.0) -> bool:
    """O servidor RESPONDE a um `GET /` (qualquer status) dentro do timeout curto?

    Qualquer resposta HTTP — inclusive 404/500 — conta como "vivo e responsivo";
    só timeout ou erro de conexão (recusada, host inalcançável) contam como
    indisponível. É mais forte que um TCP-connect check, que passaria mesmo com
    o servidor aceitando conexões mas lento demais para responder.
    """
    try:
        urllib.request.urlopen(f"http://{_SERVER_HOST}:{_SERVER_PORT}/", timeout=timeout)
        return True
    except urllib.error.HTTPError:
        return True  # respondeu com status de erro → está vivo e responsivo
    except Exception:
        return False  # timeout, conexão recusada, etc.


def _is_live_server_test(nodeid: str) -> bool:
    """True se o teste mora num dos módulos legados que exigem servidor live."""
    return any(arquivo in nodeid for arquivo in _LIVE_SERVER_FILES)


def pytest_runtest_setup(item):
    """Pula (em vez de falhar) testes live-server quando o servidor não responde a tempo.

    Checagem por teste: se o servidor cair ou ficar lento no meio de uma execução
    longa, os testes seguintes desses módulos pulam em vez de estourar timeout.
    """
    if _is_live_server_test(item.nodeid) and not _LIVE_OPT_IN:
        pytest.skip(
            "teste E2E live é opt-in (dispara operações reais no servidor): defina "
            "NEURALREPO_LIVE_TESTS=1 e aponte NEURALREPO_TEST_PORT para um servidor de teste."
        )
    if _is_live_server_test(item.nodeid) and not _server_http_responsive():
        pytest.skip(
            f"servidor uvicorn em {_SERVER_HOST}:{_SERVER_PORT} não respondeu ao "
            "health-check HTTP a tempo — teste E2E legado pulado (inicie/aqueça o "
            "servidor para rodá-lo)."
        )
