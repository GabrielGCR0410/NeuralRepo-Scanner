"""Teste de saúde do endpoint /api/health/llm.

Pula automaticamente quando o servidor não está rodando (CI offline-safe).
Rodar com servidor live:
    pytest backend/tests/test_health.py -v
"""
import pytest
import requests


import os

_PORT = int(os.environ.get("NEURALREPO_TEST_PORT", "9000"))
HEALTH_URL = f"http://localhost:{_PORT}/api/health/llm"


def _server_up() -> bool:
    """Retorna True se o servidor responde em até 1s."""
    try:
        requests.get(f"http://localhost:{_PORT}/", timeout=1)
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _server_up(), reason=f"Servidor não está rodando em :{_PORT}")
def test_health_llm():
    """Valida que /api/health/llm retorna 200 com JSON contendo `active_host` ou `hosts`."""
    response = requests.get(HEALTH_URL, timeout=10)
    assert response.status_code == 200, f"Status inesperado: {response.status_code}"  # nosec B101 - assert e padrao em testes
    data = response.json()
    # O endpoint pode retornar `hosts` (estrutura nova) ou `active_host` (legado)
    assert "hosts" in data or "active_host" in data, f"Resposta sem chaves esperadas: {data}"  # nosec B101 - assert e padrao em testes


if __name__ == "__main__":
    # Permite executar como script standalone também
    pytest.main([__file__, "-v"])
