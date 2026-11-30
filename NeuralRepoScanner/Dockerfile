# NeuralRepo Scanner — Dockerfile mínimo
#
# Objetivo: reprodutibilidade de ambiente. Air-gapped por padrão — não embute
# segredos, .env é montado em tempo de execução.
#
# Build:
#   docker build -t neuralrepo-scanner:v1 .
#
# Run (montando .env, banco e artefatos). Dentro do container o uvicorn precisa
# escutar em 0.0.0.0 para a porta publicada alcançá-lo; como a requisição chega
# pelo IP da bridge Docker (não loopback), os endpoints admin exigem
# ADMIN_ALLOW_REMOTE=true + ADMIN_TOKEN (header X-Admin-Token). A porta é
# publicada SÓ no loopback do host:
#   docker run --rm -p 127.0.0.1:9000:9000 \
#     --env-file .env \
#     -e APP_HOST=0.0.0.0 -e ADMIN_ALLOW_REMOTE=true -e ADMIN_TOKEN=<segredo de 16+ caracteres> \
#     -e OLLAMA_LOCAL_URL=http://host.docker.internal:11434 \
#     -e PROJECTS_PATH=/app/Projetos_Demo -v "$(pwd)/../Projetos_Demo:/app/Projetos_Demo" \
#     -v "$(pwd)/repos.db:/app/repos.db" \
#     -v "$(pwd)/../_reversa_sdd:/app/_reversa_sdd" \
#     -v "$(pwd)/../_workspaces:/app/_workspaces" \
#     -e NEURALREPO_CONFIG_LOCAL_PATH=/app/conexoes/configuracao_local.json \
#     -v "$(pwd)/conexoes_docker:/app/conexoes" \
#     neuralrepo-scanner:v1
#
# O -e PROJECTS_PATH vale por cima do --env-file: um PROJECTS_PATH relativo no
# .env apontaria para /Projetos_Demo, que não existe no container. O README
# (seção Docker) explica cada parte.
#
# Notas:
#  - Base 3.12-slim alinhada com `.python-version` (3.12).
#  - Não copia `.env` nem `repos.db` na imagem (segredo / estado mutável).
#  - PDF export (WeasyPrint) requer libs do sistema; instalamos as runtime libs
#    para garantir caminho `weasyprint` quando o usuário instalar via pip.
#  - O processo Ollama roda FORA do container, e o container só fala HTTP com
#    ele. O host local (OLLAMA_LOCAL_URL) é sempre o computador que roda o
#    container: use http://host.docker.internal:11434, o nome que o Docker dá
#    a ele (o endereço de outra máquina nessa variável é ignorado). Outra
#    máquina entra, opcionalmente, como host remoto (a aba Conexões ou
#    OLLAMA_REMOTO_URL). No Linux, acrescente
#    --add-host=host.docker.internal:host-gateway e faça o Ollama escutar fora
#    do loopback (OLLAMA_HOST=0.0.0.0); o README explica.

FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Dependências de sistema mínimas: git para clone, libs runtime opcionais para WeasyPrint.
RUN apt-get update && apt-get install -y --no-install-recommends \
        git \
        ca-certificates \
        libpango-1.0-0 \
        libpangoft2-1.0-0 \
        libcairo2 \
        libgdk-pixbuf-2.0-0 \
        shared-mime-info \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Camada 1: dependências (cacheável)
COPY requirements.txt ./
RUN pip install -r requirements.txt

# Camada 2: código
COPY backend ./backend
COPY frontend ./frontend
# Modelo HTML do relatório do benchmark A/B de skills (lido por routers/benchmark.py).
COPY skills ./skills
COPY conftest.py hermetic_test_env.py ./
COPY pytest.ini ./

# SDD / workspaces / banco ficam fora da imagem — montar via volume. Na imagem a
# v1 é /app, cujo "pai" seria "/": as raízes de artefatos são fixadas por env em
# /app/_reversa_sdd e /app/_workspaces (os mesmos caminhos montados acima).
ENV REVERSA_SDD_BASE=/app/_reversa_sdd \
    REVERSA_WORKSPACE_BASE=/app/_workspaces \
    PROJECTS_PATH=/app/Projetos_Demo \
    APP_PORT=9000
RUN mkdir -p /app/_reversa_sdd /app/_workspaces /app/Projetos_Demo /app/Artefatos_de_Teste

EXPOSE 9000

# SEGURANCA (auditoria Fix 4): por padrao escuta SO em loopback (127.0.0.1) para
# NAO expor a API (que nao tem auth global) na rede. Para servir externamente,
# defina APP_HOST=0.0.0.0 CONSCIENTEMENTE, atras de reverse proxy autenticado +
# ADMIN_TOKEN (e ADMIN_ALLOW_REMOTE=true, senao os endpoints admin respondem 403
# para requisicoes vindas da bridge), e publique a porta so no loopback do host:
#   docker run -e APP_HOST=0.0.0.0 -e ADMIN_ALLOW_REMOTE=true -e ADMIN_TOKEN=... -p 127.0.0.1:9000:9000 ...
# O `exec` preserva a propagacao de sinais (SIGTERM/SIGINT) ao uvicorn.
# Override com `docker run ... <novo comando>` para testes/CI.
ENV APP_HOST=127.0.0.1
CMD ["sh", "-c", "exec uvicorn backend.app:app --host ${APP_HOST} --port ${APP_PORT}"]
