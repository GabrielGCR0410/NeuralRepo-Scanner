"""Serviço de autenticação compartilhado para endpoints de efeito pesado (M-1).

Centraliza a dependência `require_admin`, antes definida só em
`routers/system.py`. Agora é reutilizada por:

- `routers/system.py`        — /api/system/shutdown, /restart
- `routers/reversa.py`       — analyze, analyze_local, scan_local,
                               upload_archive, batch, queue, uninstall, reset
- `routers/analyze.py`       — analyze, update_all, analyze_file

Modelo de segurança (mantém o comportamento histórico de `system.require_admin`):

Camada 1 — loopback-only: por padrão só aceita requisições de 127.0.0.1/::1.
Defina ADMIN_ALLOW_REMOTE=true para liberar acesso remoto (ex.: atrás de
reverse proxy autenticado). Fecha o risco de 1 POST disparar uma operação
pesada/destrutiva se a porta APP_PORT for exposta na tailnet.

Camada 2 — token opcional: se ADMIN_TOKEN estiver setado no .env, exige o
header X-Admin-Token correspondente (comparação constant-time). Vazio = sem
token (mantém compatibilidade do uso local single-user).

Camada anti-CSRF (Etapa 3, security#2 — cobre também data-routers#5 e
services-misc#5): o loopback NÃO distingue a UI de uma página maliciosa aberta no
mesmo navegador — as duas saem de 127.0.0.1, e uma requisição "simples" (form,
fetch no-cors, multipart) não passa por preflight CORS. O navegador, porém,
carimba a origem real em Sec-Fetch-Site/Origin (cabeçalhos que a página não
forja): requisição marcada como de OUTRA origem é recusada com 403, antes de
qualquer efeito. Mesma regra de `routers/system._exigir_mesma_origem` (e do
CrossOriginProtection do Go 1.25) — ver `_motivo_cross_site`. Cliente sem esses
cabeçalhos (curl, scripts, TestClient) não é navegador — não carrega a
"autoridade ambiente" que o CSRF explora — e segue liberado.

IMPORTANTE (compat TestClient): o TestClient do Starlette usa
`request.client.host = "testclient"` (NÃO 127.0.0.1) e Host `testserver`.
O host sintético "testclient" está na allowlist de loopback abaixo — sem ele,
TODOS os testes de endpoint que batem nesses POSTs sem token (e sem mexer no
client) quebrariam com 403. O frontend real (browser em 127.0.0.1) continua
liberado: loopback é sempre permitido e ADMIN_TOKEN vazio (default) = sem token.
"""
from __future__ import annotations

import logging
import secrets
from urllib.parse import urlsplit

from fastapi import Header, HTTPException, Request

logger = logging.getLogger(__name__)

# "testclient" é o host sintético do TestClient do Starlette (nunca aparece via
# rede real); incluído para não quebrar a suíte de testes.
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}

# Sec-Fetch-Site aceitos: a própria UI (same-origin) ou ação direta do usuário
# (barra de endereço/favorito = none). "same-site" NÃO basta: outro servidor em
# 127.0.0.1/localhost (outra porta) é same-site e não é esta aplicação.
_SEC_FETCH_SITE_OK = {"same-origin", "none"}


def _motivo_cross_site(request) -> str | None:
    """Por que a requisição parece CSRF (vinda de outra origem no navegador), ou None.

    Regra única com `routers/system._exigir_mesma_origem`:
    - `Sec-Fetch-Site` presente (navegadores atuais): só passa `same-origin`/`none`;
    - sem ele (navegador antigo): o `Origin`, se vier, tem de ser o próprio servidor
      — mesmo host:porta do header Host (nunca uma lista fixa de portas);
      `Origin: null` (iframe sandbox, arquivo HTML local) é recusado;
    - sem nenhum dos dois não é navegador: nada a recusar aqui.
    """
    headers = getattr(request, "headers", None) or {}
    site = (headers.get("sec-fetch-site") or "").strip().lower()
    if site:
        return None if site in _SEC_FETCH_SITE_OK else f"Sec-Fetch-Site={site}"
    origem = headers.get("origin")
    if origem is None:
        return None
    try:
        host_origem = urlsplit(origem.strip()).netloc.lower()
    except ValueError:  # Origin malformado → trata como outra origem
        host_origem = ""
    host = (headers.get("host") or "").strip().lower()
    if host and host_origem == host:
        return None
    return f"Origin={origem[:100]}"


def _token_confere(recebido: str, esperado: str) -> bool:
    """Compara o X-Admin-Token com o ADMIN_TOKEN em tempo constante, em BYTES.

    Etapa 4 (security#12): `secrets.compare_digest(str, str)` levanta TypeError
    com caractere não-ASCII — um header com byte >= 0x80 dava 500 (não 401) e um
    ADMIN_TOKEN acentuado ('senha-ção') derrubava todo endpoint admin. O
    Starlette decodifica o header em latin-1, então `.encode("latin-1")` devolve
    os bytes crus do fio (cliente que mandou UTF-8); a forma UTF-8 da própria str
    cobre o cliente que mandou latin-1 (e a chamada direta com str).
    """
    alvo = esperado.encode("utf-8", "surrogatepass")
    candidatos = [recebido.encode("utf-8", "surrogatepass")]
    try:
        candidatos.append(recebido.encode("latin-1"))
    except UnicodeEncodeError:
        pass  # não veio do fio HTTP (fora do latin-1): só a forma UTF-8 vale
    confere = False
    for candidato in candidatos:  # sem curto-circuito: as duas comparações rodam
        confere |= secrets.compare_digest(candidato, alvo)
    return confere


def require_admin(request: Request, x_admin_token: str | None = Header(default=None)) -> None:
    """Protege endpoints de efeito pesado/destrutivo (M-1).

    Camada 1 — loopback-only: por padrão só aceita requisições de 127.0.0.1/::1.
    Defina ADMIN_ALLOW_REMOTE=true para liberar acesso remoto (ex.: atrás de
    reverse proxy autenticado).

    Anti-CSRF — recusa (403) o que o navegador marca como vindo de outra origem
    (Sec-Fetch-Site/Origin); ver `_motivo_cross_site`.

    Camada 2 — token opcional: se ADMIN_TOKEN estiver setado no .env, exige o
    header X-Admin-Token correspondente (comparação constant-time). Vazio = sem
    token (mantém compatibilidade do uso local single-user).
    """
    from backend.config import ADMIN_TOKEN, ADMIN_ALLOW_REMOTE

    host = request.client.host if request.client else None
    if not ADMIN_ALLOW_REMOTE and host not in _LOOPBACK_HOSTS:
        logger.warning(
            f"[admin] acesso NEGADO a {request.url.path} de host não-loopback: {host}"
        )
        raise HTTPException(
            status_code=403,
            detail=("Endpoint restrito a acesso local (loopback). "
                    "Defina ADMIN_ALLOW_REMOTE=true para liberar acesso remoto."),
        )

    motivo = _motivo_cross_site(request)
    if motivo:
        logger.warning(f"[admin] requisição cross-site RECUSADA (CSRF) em {request.url.path}: {motivo}")
        raise HTTPException(
            status_code=403,
            detail=("Requisição de outra origem recusada (proteção CSRF): ações "
                    "administrativas só podem partir da própria interface."),
        )

    if ADMIN_TOKEN:
        if not x_admin_token or not _token_confere(x_admin_token, ADMIN_TOKEN):
            raise HTTPException(status_code=401, detail="X-Admin-Token ausente ou inválido.")
