import logging
import requests
import base64
import binascii
import json
import time
import re
import urllib.parse

import os
import socket

from backend.config import GITHUB_TOKEN as _GITHUB_TOKEN
from backend.file_parser import caminho_do_projeto_gitlab
from backend.license_detector import classify_github, licenca_info_json
from backend.vcs.url_guard import (
    _host_from_url,
    _host_is_literal_ip,
    _is_blocked_ip,
    _scheme_from_url,
)

logger = logging.getLogger(__name__)

# --- M-10: limites de leitura de corpo (anti-DoS / memória) ------------------
# README/raw podem ser grandes legitimamente; JSON de API é pequeno. Capamos
# os dois para que um servidor hostil (ou um redirect para um sink gigante)
# não estoure a memória do processo.
MAX_BYTES_RAW = 2 * 1024 * 1024      # 2 MiB — README / arquivos raw
MAX_BYTES_JSON = 256 * 1024          # 256 KiB — respostas de API JSON
# Árvore recursiva (`/git/trees/{branch}?recursive=1`) é JSON minificado de UMA
# linha e, em repos grandes, passa LEGITIMAMENTE de 2 MiB. Capá-la em MAX_BYTES_RAW
# truncava o corpo e fazia `.json()` estourar JSONDecodeError ("Unterminated
# string ... char ~2097142") que vazava pro card. Cap dedicado, maior mas ainda
# bounded (anti-DoS preservado); acima disso, o parse defensivo degrada p/ vazio.
MAX_BYTES_TREE = int(os.getenv("GITHUB_MAX_BYTES_TREE", str(32 * 1024 * 1024)))  # 32 MiB

# Quantos redirects manuais seguimos antes de desistir (fail-closed).
_MAX_REDIRECTS = 5

# Códigos HTTP de redirecionamento que carregam um header `Location`.
_REDIRECT_STATUS = frozenset({301, 302, 303, 307, 308})

# Esquemas que um header `Location` PODE legitimamente carregar. Tudo o mais
# (file://, gopher://, dict://, ldap://, etc.) é rejeitado — um redirect HTTP só
# faz sentido para outro recurso HTTP(S). Espelha a allowlist de esquemas de
# `url_guard`, mas estreitada para o contexto de fetch HTTP (sem ssh/git/svn).
_LOCATION_ALLOWED_SCHEMES = frozenset({"http", "https"})


def _location_resolve_dns_enabled() -> bool:
    """Resolução DNS do host do `Location` está habilitada?

    Espelha `url_guard._resolve_dns_enabled`: default DESLIGADO (air-gapped,
    suíte sem rede). Ligue com `REVERSA_CLONE_RESOLVE_DNS=true` em deploy
    exposto a redirects de servidores não confiáveis.
    """
    return os.getenv("REVERSA_CLONE_RESOLVE_DNS", "false").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _location_is_safe(location: str, *, resolver=None) -> bool:
    """Valida o header `Location` de um redirect contra SSRF (M-10).

    Parse PURO por padrão (sem DNS, determinístico/air-gapped):

      1. ESQUEMA: só `http`/`https` passam. Qualquer outro esquema
         (`file://`, `gopher://`, `dict://`, `ldap://`, `data:`, etc.) é
         rejeitado — um redirect HTTP só pode apontar para outro recurso
         HTTP(S); o resto seria leitura de filesystem/serviço interno.
      2. HOST literal: rejeita IP privado, loopback, link-local, reservado,
         multicast e o IP de metadados de cloud (169.254.169.254) — em
         qualquer forma de IP literal (dotted, IPv6, decimal, hex, octal).
         Nomes loopback reservados pela RFC 6761 (`localhost`, `*.localhost`)
         também são barrados. Host indeterminado rejeita (fail-closed).
      3. HOST por NOME (opt-in): quando `resolver` é injetado (testes) OU a env
         `REVERSA_CLONE_RESOLVE_DNS` está ligada, resolve o host e rejeita se
         QUALQUER IP for interno (reusa `url_guard._is_blocked_ip`). Falha de
         resolução também rejeita (fail-closed). Default sem DNS mantém o
         comportamento parse-puro air-gapped — fetches legítimos de
         subdomínios públicos (objects.githubusercontent.com, etc.) seguem
         normalmente.

    Args:
        resolver: callable opcional no estilo `socket.getaddrinfo` — injetado
            nos testes para evitar rede real e forçar a checagem por nome.
    """
    loc = location or ""

    # 1) Esquema: só HTTP(S). Um Location relativo (sem esquema) já foi
    # resolvido contra a URL atual pelo chamador (`urljoin`), então aqui o
    # esquema sempre existe para Locations bem-formados.
    scheme = _scheme_from_url(loc)
    if scheme is None or scheme not in _LOCATION_ALLOWED_SCHEMES:
        return False

    host = _host_from_url(loc)
    if not host:
        return False
    # FQDN "rooted" (com ponto final) é equivalente ao host sem o ponto. Remove
    # o(s) ponto(s) final(is) para que "127.0.0.1." / "localhost." não escapem do
    # check de IP-literal nem do de loopback (RFC 6761) — bypass pego na review.
    host = host.rstrip(".")
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return False

    # 2) IP literal (qualquer forma) — checa direto, sem rede.
    literal_ip = _host_is_literal_ip(host)
    if literal_ip is not None:
        return not _is_blocked_ip(literal_ip)

    # 3) Host por NOME: só resolve se injetado/habilitado (opt-in, fail-closed).
    resolve = resolver is not None or _location_resolve_dns_enabled()
    if not resolve:
        return True  # parse-puro air-gapped: nome público passa sem DNS

    getaddr = resolver or socket.getaddrinfo
    try:
        infos = getaddr(host, None)
    except Exception:
        return False  # não resolveu → fail-closed
    ips: list[str] = []
    for info in infos:
        try:
            ips.append(info[4][0])
        except (IndexError, TypeError):
            continue
    if not ips:
        return False
    return not any(_is_blocked_ip(ip) for ip in ips)


def _read_capped(response: requests.Response, max_bytes: int) -> bytes:
    """Lê o corpo da resposta em streaming, abortando acima de `max_bytes`.

    Evita carregar na memória um corpo gigante (M-10): itera em chunks e
    interrompe assim que o acumulado ultrapassa o limite, devolvendo os
    bytes lidos até o ponto de corte (truncados, nunca o corpo inteiro).
    """
    chunks: list[bytes] = []
    total = 0
    try:
        iterator = response.iter_content(chunk_size=64 * 1024)
        for chunk in iterator:
            if not isinstance(chunk, (bytes, bytearray)):
                # Resposta não-streaming (ex.: mock de teste sem iter_content
                # real). Abandona o streaming e cai no fallback abaixo.
                raise TypeError("iter_content não produziu bytes")
            if not chunk:
                continue
            chunks.append(bytes(chunk))
            total += len(chunk)
            if total >= max_bytes:
                logger.warning(
                    "safe_get: corpo excedeu o cap de %d bytes; truncando", max_bytes
                )
                break
    except (TypeError, AttributeError):
        # `iter_content` ausente ou não-iterável: tenta o corpo já materializado
        # (`.content`) só quando for bytes de verdade; caso contrário, vazio.
        raw = getattr(response, "content", b"")
        return (raw[:max_bytes] if isinstance(raw, (bytes, bytearray)) else b"")
    finally:
        try:
            response.close()
        except Exception:
            pass
    return b"".join(chunks)[:max_bytes]


def _redirect_tira_credenciais(de_url: str, para_url: str) -> bool:
    """True se um redirect de `de_url` para `para_url` não pode levar credenciais.

    Mesmo critério do `requests` (`should_strip_auth`), sem a exceção de portas:
    host diferente ou rebaixamento de https para http.
    """
    de, para = urllib.parse.urlsplit(de_url), urllib.parse.urlsplit(para_url)
    if (de.hostname or "").lower() != (para.hostname or "").lower():
        return True
    return de.scheme.lower() == "https" and para.scheme.lower() != "https"


def safe_get(
    url: str,
    *,
    max_bytes: int,
    headers: dict | None = None,
    params: dict | None = None,
    timeout: int = 15,
    resolver=None,
) -> requests.Response | None:
    """GET endurecido contra SSRF por redirect e corpo sem cap (M-10).

    - `allow_redirects=False`: cada 30x é validado MANUALMENTE — o header
      `Location` passa por `_location_is_safe` (parse puro, sem DNS) antes de
      re-emitir o GET; Location com esquema não-HTTP(S) (`file://`, `gopher://`,
      `dict://`, `ldap://`, etc.) ou host privado/loopback/link-local/metadata
      é rejeitado (retorna `None`). `resolver` opcional (testes / env
      `REVERSA_CLONE_RESOLVE_DNS`) ativa também a checagem por nome via DNS.
    - `stream=True` + leitura em chunks capada a `max_bytes`; o corpo lido é
      reanexado a `response._content` para que `.text`/`.json()` funcionem
      normalmente nos chamadores.

    Devolve a `Response` final (corpo já materializado e capado) ou `None` em
    falha de rede / redirect inseguro / excesso de saltos.
    """
    current_url = url
    for _ in range(_MAX_REDIRECTS + 1):
        try:
            response = requests.get(
                current_url,
                headers=headers,
                params=params,
                timeout=timeout,
                allow_redirects=False,
                stream=True,
            )
        except requests.exceptions.Timeout:
            return None
        except Exception:
            return None

        if response.status_code in _REDIRECT_STATUS:
            location = response.headers.get("Location", "")
            response.close()
            if not location:
                logger.warning("safe_get: redirect %s sem Location", response.status_code)
                return None
            # Resolve Location relativo contra a URL atual antes de validar.
            next_url = urllib.parse.urljoin(current_url, location)
            if not _location_is_safe(next_url, resolver=resolver):
                logger.warning("safe_get: Location de redirect rejeitado (SSRF)")
                return None
            # vcs-sources#16: como o `requests` faz nos redirects dele, o
            # Authorization (GITHUB_TOKEN/HF_TOKEN) e o Cookie não seguem para
            # OUTRO host nem num rebaixamento https->http — antes o mesmo dict
            # de headers ia para qualquer destino público.
            if headers and _redirect_tira_credenciais(current_url, next_url):
                headers = {k: v for k, v in headers.items()
                           if k.lower() not in ("authorization", "cookie")}
            current_url = next_url
            continue

        # Resposta final: materializa o corpo capado e devolve.
        body = _read_capped(response, max_bytes)
        response._content = body
        return response

    logger.warning("safe_get: excedeu o limite de %d redirects", _MAX_REDIRECTS)
    return None


def _safe_json(response, default):
    """Parse defensivo de `response.json()` (M-10 / bug árvore 2 MiB).

    Um corpo de API capado/truncado (ou um servidor devolvendo lixo) faz
    `.json()` levantar `json.JSONDecodeError`. Antes, essa exceção subia crua
    e virava o erro do card ("Unterminated string ... char 2097142"). Aqui
    capturamos e DEGRADAMOS para `default` ({} ou []), logando um warning para
    diagnosticabilidade — nunca derrubamos a análise inteira por causa de um
    payload grande/quebrado. `response` None também cai no default.
    """
    if response is None:
        return default
    try:
        return response.json()
    except (json.JSONDecodeError, ValueError) as e:
        logger.warning("safe_json: corpo não-JSON/truncado (%s); degradando.", e)
        return default


def _host_e_segmentos(repo_url: str) -> tuple[str, list[str]]:
    """Host (minúsculo, sem `www.`) e segmentos do path de uma URL de repositório.

    vcs-sources#6: `http://`, `https://www.` e host com maiúsculas (formas que
    `find_repo_urls` e os documentos do usuário trazem) eram recusados como
    "provedor não suportado" ou viravam `repos/http://commits` na API.
    """
    try:
        partes = urllib.parse.urlsplit((repo_url or "").strip())
    except ValueError:
        return "", []
    host = (partes.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host, [s for s in partes.path.split("/") if s]


def _owner_repo_github(repo_url: str) -> tuple[str, str] | None:
    """(owner, repo) de uma URL do GitHub em qualquer variante, ou None."""
    host, segmentos = _host_e_segmentos(repo_url)
    if host != "github.com" or len(segmentos) < 2:
        return None
    return segmentos[0], re.sub(r'\.git$', '', segmentos[1])


def get_repo_details(repo_url: str) -> dict:
    """Roteia a URL para o parser correspondente (GitHub, GitLab, Bitbucket).

    O roteamento é pelo HOST já normalizado (esquema, `www.` e caixa não
    importam — vcs-sources#6).
    """
    host, _segmentos = _host_e_segmentos(repo_url)
    if host == "github.com":
        return _get_github_details(repo_url)
    elif host == "gitlab.com":
        return _get_gitlab_details(repo_url)
    elif host == "bitbucket.org":
        return _get_bitbucket_details(repo_url)
    else:
        return {"error": "Provedor de repositório não suportado."}


def _get_github_details(repo_url: str) -> dict:
    """Coleta metadados, README e árvore de arquivos de um repositório GitHub."""
    parts = _host_e_segmentos(repo_url)[1]
    if len(parts) < 2:
        return {"error": f"URL inválida: {repo_url}"}

    special_paths = {"orgs", "settings", "features", "marketplace", "explore", "topics"}
    if parts[0] in special_paths:
        return {"error": f"URL é uma página especial: {repo_url}"}

    owner, repo_name = parts[0], re.sub(r'\.git$', '', parts[1])
    headers = {"Accept": "application/vnd.github.v3+json"}
    gh_token = _GITHUB_TOKEN
    if gh_token:
        headers["Authorization"] = f"token {gh_token}"

    base_api = f"https://api.github.com/repos/{owner}/{repo_name}"
    repo_info_res = _request_with_retry(base_api, headers)
    if repo_info_res is None:
        return {"error": f"Não foi possível acessar {repo_url}"}
    if repo_info_res.status_code == 403:
        hint = " Configure GITHUB_TOKEN." if not gh_token else ""
        return {"error": f"Rate limit do GitHub atingido.{hint}"}
    if repo_info_res.status_code != 200:
        return {"error": f"Erro {repo_info_res.status_code} em {repo_url}"}

    repo_data = _safe_json(repo_info_res, {})

    readme_res = _request_with_retry(f"{base_api}/readme", headers)
    readme_content = ""
    if readme_res and readme_res.status_code == 200:
        r_data = _safe_json(readme_res, {})
        # Acesso defensivo: JSON válido pode vir sem 'content' (resposta parcial/
        # atípica). `r_data["content"]` cru levantaria KeyError — o mesmo tipo de
        # exceção que o fix do bug mira. Só decodifica quando 'content' existe.
        if r_data.get("encoding") == "base64" and r_data.get("content"):
            try:
                readme_content = base64.b64decode(r_data["content"]).decode('utf-8', errors='ignore')
            except (ValueError, binascii.Error):
                readme_content = ""  # base64 malformado -> README vazio, nunca crash

    default_branch = repo_data.get('default_branch') or 'main'
    # Cap DEDICADO p/ a árvore (MAX_BYTES_TREE > MAX_BYTES_RAW): repo grande tem
    # árvore recursiva >2 MiB legitimamente. `_safe_json` degrada p/ {} se ainda
    # assim truncar/quebrar -> file_tree vazio, nunca exceção crua no card.
    tree_res = _request_with_retry(
        f"{base_api}/git/trees/{default_branch}?recursive=1", headers, max_bytes=MAX_BYTES_TREE
    )
    file_tree = []
    # security#0: a varredura de segurança precisa da árvore COMPLETA — o file_tree
    # abaixo é filtrado por extensão (insumo do prompt) e nele .env, id_rsa, *.key,
    # *.exe e *.pkl nunca apareciam para as regras de PATH.
    security_paths: list[str] = []
    if tree_res and tree_res.status_code == 200:
        important_extensions = ['.py', '.js', '.ts', '.html', '.css', '.md', '.json', '.yml', '.yaml', '.txt', '.sh', '.jsx', '.tsx', 'Dockerfile']
        for item in _safe_json(tree_res, {}).get("tree", []):
            # Acesso defensivo (.get): item atípico sem 'type'/'path' não derruba
            # o loop com KeyError (simetria com o ramo GitLab).
            caminho = item.get("path", "")
            if item.get("type") == "blob" and caminho and len(security_paths) < 5000:
                security_paths.append(caminho)
            if item.get("type") == "blob" and caminho and (any(caminho.endswith(ext) for ext in important_extensions) or "requirements" in caminho):
                file_tree.append(caminho)
        file_tree = file_tree[:200]

    # vcs-sources#10: classificação da licença (Sprint 33.C) a partir do objeto
    # `license` da própria API — o runner a grava em `licenca_info_json`.
    licenca = repo_data.get("license") if isinstance(repo_data.get("license"), dict) else {}
    licenca_info = classify_github(licenca.get("spdx_id") or licenca.get("key"), licenca.get("name"))

    return {
        "url": repo_url,
        "name": repo_data.get("name", repo_name),
        "description": repo_data.get("description", ""),
        "stars": repo_data.get("stargazers_count", 0),
        "readme": readme_content[:15000],
        "file_tree": file_tree,
        "security_paths": security_paths,
        "licenca_info_json": licenca_info_json(licenca_info),
        # vcs-sources#15: a branch padrão REAL (ex.: 'master' no llama.cpp) —
        # antes era lida e descartada, e os links de rastreabilidade usavam 'main'.
        "default_branch": default_branch,
    }


def _get_gitlab_details(repo_url: str) -> dict:
    """Coleta metadados, README e árvore de arquivos de um repositório GitLab."""
    # vcs-sources#7: o id do projeto é o caminho COMPLETO (subgrupos inclusos)
    # até '/-/' ou rota reservada — só 'parts[0]/parts[1]' apontava para um
    # GRUPO. O '.git' sai só como sufixo ('user.gitlab.io' continua inteiro).
    caminho = caminho_do_projeto_gitlab(repo_url)
    if not caminho:
        return {"error": f"URL GitLab inválida: {repo_url}"}
    parts = caminho.split("/")

    project_path = urllib.parse.quote(caminho, safe="")
    base_api = f"https://gitlab.com/api/v4/projects/{project_path}"

    repo_res = _request_with_retry(base_api)
    if not repo_res or repo_res.status_code != 200:
        return {"error": f"Erro do GitLab para {repo_url}"}

    repo_data = _safe_json(repo_res, {})
    branch = repo_data.get("default_branch", "main")

    readme_res = _request_with_retry(f"{base_api}/repository/files/README.md/raw?ref={branch}")
    readme_content = readme_res.text if readme_res and readme_res.status_code == 200 else ""
    if not readme_content:
        res2 = _request_with_retry(f"{base_api}/repository/files/readme.md/raw?ref={branch}")
        if res2 and res2.status_code == 200:
            readme_content = res2.text

    # Cap dedicado (igual ao GitHub): a árvore recursiva do GitLab também passa
    # de 2 MiB em projeto grande; sem isso degradaria SILENCIOSAMENTE para [].
    tree_res = _request_with_retry(
        f"{base_api}/repository/tree?recursive=true&ref={branch}&per_page=100", max_bytes=MAX_BYTES_TREE
    )
    file_tree = []
    if tree_res and tree_res.status_code == 200:
        file_tree = [item.get("path", "") for item in _safe_json(tree_res, []) if item.get("type") == "blob"]

    return {
        "url": repo_url,
        "name": repo_data.get("name", parts[-1]),
        "description": repo_data.get("description", ""),
        "stars": repo_data.get("star_count", 0),
        "readme": readme_content[:15000],
        "file_tree": file_tree[:200],
        "default_branch": branch,  # vcs-sources#15
    }


def _get_bitbucket_details(repo_url: str) -> dict:
    """Coleta metadados e README de um repositório Bitbucket."""
    parts = re.sub(r'https?://(?:www\.)?bitbucket\.org/', '', repo_url).strip("/").split("/")
    if len(parts) < 2:
        return {"error": f"URL Bitbucket inválida: {repo_url}"}

    # vcs-sources#8: '.git' só sai como SUFIXO ('my.github.io' continua inteiro).
    owner, repo_name = parts[0], re.sub(r'\.git$', '', parts[1])
    base_api = f"https://api.bitbucket.org/2.0/repositories/{owner}/{repo_name}"

    repo_res = _request_with_retry(base_api)
    if not repo_res or repo_res.status_code != 200:
        return {"error": f"Erro do Bitbucket para {repo_url}"}

    repo_data = _safe_json(repo_res, {})
    branch = repo_data.get("mainbranch", {}).get("name", "master")

    readme_url = f"https://bitbucket.org/{owner}/{repo_name}/raw/{branch}/README.md"
    readme_res = _request_with_retry(readme_url)
    readme_content = readme_res.text if readme_res and readme_res.status_code == 200 else ""

    return {
        "url": repo_url,
        "name": repo_data.get("name", repo_name),
        "description": repo_data.get("description", ""),
        "stars": 0,
        "readme": readme_content[:15000],
        "file_tree": ["(Árvore de arquivos não suportada pelo Bitbucket API público)"],
        "default_branch": branch,  # vcs-sources#15
    }


def get_latest_commit(repo_url: str) -> str | None:
    """Retorna o SHA do commit mais recente de um repositório GitHub. Retorna None se não for GitHub ou em caso de erro."""
    owner_repo = _owner_repo_github(repo_url)
    if owner_repo is None:
        return None

    owner, repo_name = owner_repo
    headers = {"Accept": "application/vnd.github.v3+json"}
    gh_token = _GITHUB_TOKEN
    if gh_token:
        headers["Authorization"] = f"token {gh_token}"

    res = _request_with_retry(f"https://api.github.com/repos/{owner}/{repo_name}/commits?per_page=1", headers)
    if res and res.status_code == 200:
        commits = _safe_json(res, [])
        if commits:
            return commits[0].get("sha", "")
    return None


def get_commits_since(repo_url: str, since_sha: str) -> list[str]:
    """
    Retorna lista de mensagens dos commits feitos após o SHA informado.
    Limita a 20 commits para não sobrecarregar o contexto do LLM.
    """
    owner_repo = _owner_repo_github(repo_url)
    if owner_repo is None:
        return []

    owner, repo_name = owner_repo
    headers = {"Accept": "application/vnd.github.v3+json"}
    gh_token = _GITHUB_TOKEN
    if gh_token:
        headers["Authorization"] = f"token {gh_token}"

    res = _request_with_retry(f"https://api.github.com/repos/{owner}/{repo_name}/commits?per_page=20", headers)
    if not res or res.status_code != 200:
        return []

    messages = []
    for commit in _safe_json(res, []):
        sha = commit.get("sha", "")
        if sha == since_sha:
            break
        msg = commit.get("commit", {}).get("message", "").split("\n")[0]
        if msg:
            messages.append(msg)

    return messages


def _request_with_retry(
    url: str,
    headers: dict = None,
    max_retries: int = 2,
    max_bytes: int = MAX_BYTES_RAW,
) -> requests.Response | None:
    """Faz uma requisição HTTP GET com retry e backoff para rate limits.

    M-10: delega a `safe_get` (sem seguir redirects automaticamente, com
    validação anti-SSRF do `Location` e corpo capado a `max_bytes`).
    """
    if headers is None:
        headers = {}

    for attempt in range(max_retries + 1):
        try:
            response = safe_get(url, max_bytes=max_bytes, headers=headers, timeout=15)
            if response is None:
                # Redirect inseguro / excesso de saltos / falha de rede:
                # não há resposta para inspecionar — aplica a política de retry
                # como timeout (uma nova tentativa pode pegar outro destino).
                if attempt < max_retries:
                    time.sleep(2)
                    continue
                return None

            if response.status_code == 403 and attempt < max_retries:
                remaining = response.headers.get("X-RateLimit-Remaining", "1")
                if remaining == "0":
                    reset_time = response.headers.get("X-RateLimit-Reset", "")
                    wait = 5
                    if reset_time:
                        try:
                            wait = max(min(int(reset_time) - int(time.time()) + 1, 30), 2)
                        except Exception:
                            wait = 5
                    time.sleep(wait)
                    continue
                else:
                    return response

            return response

        except Exception:
            # safe_get já trata erros de rede devolvendo None; este except é
            # defesa em profundidade para qualquer falha ao inspecionar a
            # resposta (headers/status).
            if attempt < max_retries:
                time.sleep(2)
                continue
            return None

    return None
