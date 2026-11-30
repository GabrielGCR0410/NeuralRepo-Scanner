"""Bootstrap do Behave.

Carrega o app FastAPI uma vez por feature via TestClient.
"""
import sys
from pathlib import Path

# Garante que `backend` é importável
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Ambiente hermético ANTES de importar o backend: sem `.env` real e sem gravar no
# banco/artefatos de produção (antes, `behave` inseria dados no repos.db real).
import hermetic_test_env  # noqa: E402

hermetic_test_env.ativar()


def before_all(context):
    """Sobe o TestClient antes de qualquer cenário."""
    from fastapi.testclient import TestClient
    from backend.app import app
    context.client = TestClient(app)


def after_all(context):
    """Fecha o cliente ao fim."""
    if hasattr(context, "client"):
        try:
            context.client.close()
        except Exception:
            pass  # nosec B110 - cleanup, sem impacto se falhar
