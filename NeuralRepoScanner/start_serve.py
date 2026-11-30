"""Sobe o servidor via Python puro (alternativa ao iniciar_servidor.bat).

Usa a porta APP_PORT do .env desta instalação (padrão 9000).
"""
import os
import sys

# Este script mora DENTRO da v1: o pacote `backend` está ao lado dele.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import uvicorn  # noqa: E402
from backend.app import app  # noqa: E402
from backend.config import APP_PORT  # noqa: E402

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=APP_PORT, log_level="info")
