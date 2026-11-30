#!/usr/bin/env bash
# Inicia o NeuralRepo Scanner no Linux ou no macOS (equivalente ao iniciar_servidor.bat).
#
# Uso, na pasta NeuralRepoScanner:
#   ./iniciar_servidor.sh            # sobe o servidor e abre o navegador
#   ./iniciar_servidor.sh --sem-navegador
#
# Porta: APP_PORT do .env (padrão 9000). Escuta só em 127.0.0.1.
# Python: ../venv, depois ./venv, depois python3 do PATH; o primeiro que importa
# uvicorn e backend.app. Não instala nada: prepare o ambiente antes (README).
set -euo pipefail
cd "$(dirname "$0")"

APP_PORT=9000
if [[ -f .env ]]; then
    valor=$(grep -E '^APP_PORT=' .env | tail -n1 | cut -d= -f2- | tr -d '\r' || true)
    [[ -n "${valor:-}" ]] && APP_PORT="$valor"
fi

PYEXE=""
for candidato in ../venv/bin/python venv/bin/python python3 python; do
    if command -v "$candidato" >/dev/null 2>&1 && "$candidato" -c "import uvicorn, backend.app" >/dev/null 2>&1; then
        PYEXE="$candidato"
        break
    fi
done
if [[ -z "$PYEXE" ]]; then
    echo "[ERRO] Nenhum Python encontrado importa 'uvicorn' e 'backend.app'."
    echo "Instale as dependências: python3 -m pip install -r requirements.txt"
    exit 1
fi

if "$PYEXE" -c "import socket,sys; s=socket.socket(); sys.exit(0 if s.connect_ex(('127.0.0.1', $APP_PORT)) == 0 else 1)"; then
    echo "[ERRO] A porta $APP_PORT já está em uso. Provavelmente outra instância está rodando."
    exit 1
fi

echo "Iniciando NeuralRepo Scanner em http://127.0.0.1:$APP_PORT (Python: $PYEXE)"
if [[ "${1:-}" != "--sem-navegador" ]]; then
    ( sleep 3
      if command -v xdg-open >/dev/null 2>&1; then xdg-open "http://127.0.0.1:$APP_PORT" >/dev/null 2>&1
      elif command -v open >/dev/null 2>&1; then open "http://127.0.0.1:$APP_PORT"
      fi ) &
fi
exec "$PYEXE" -m uvicorn backend.app:app --host 127.0.0.1 --port "$APP_PORT"
