"""URL patterns por provedor: transforma `(repo_url, arquivo, linha)` em link clicável (Sprint 18).

Suporta GitHub, GitLab, Bitbucket, Hugging Face e Sourcehut. Cada provedor
tem uma sintaxe ligeiramente diferente para apontar a um arquivo:linha:

- GitHub:      {url}/blob/{branch}/{path}#L{line}
- GitLab:      {url}/-/blob/{branch}/{path}#L{line}
- Bitbucket:   {url}/src/{branch}/{path}#lines-{line}
- HF (HuggingFace): {url}/blob/{branch}/{path}#L{line}
- Sourcehut:   {url}/tree/{branch}/item/{path}#L{line}
- Local (Sprint 60): {url}/{path}#L{line}, com `{url}` já como URI `file:///...`

O `repo_url` deve ser o URL canônico do repositório (ex:
`https://github.com/owner/repo`), sem sufixo `.git` ou `/tree/...`. Para a fonte
LOCAL (terceira fonte do sistema), `repo_url` é o caminho absoluto da pasta
analisada — `D:\\Projetos\\Sistema`, `/home/u/proj`, `\\\\servidor\\share` ou um
`file://` já formado.

Quando `pattern` explícito é passado (usuário sobrescreveu via banco), ele
substitui o detectado. Quando o repo não casa com nenhum padrão conhecido,
`link_para` retorna `""` (não levanta — o caller decide se mostra ou não).
"""
from __future__ import annotations

import logging
import re
from urllib.parse import quote, urlparse, urlsplit

logger = logging.getLogger(__name__)


# Templates oficiais por provedor.
# Placeholders aceitos: {url}, {branch}, {path}, {line}
DEFAULT_PATTERNS: dict[str, str] = {
    "github": "{url}/blob/{branch}/{path}#L{line}",
    "gitlab": "{url}/-/blob/{branch}/{path}#L{line}",
    "bitbucket": "{url}/src/{branch}/{path}#lines-{line}",
    "huggingface": "{url}/blob/{branch}/{path}#L{line}",
    "sourcehut": "{url}/tree/{branch}/item/{path}#L{line}",
    "codeberg": "{url}/src/branch/{branch}/{path}#L{line}",
    "gitee": "{url}/blob/{branch}/{path}#L{line}",
    # Sprint 60 (lacuna #2): a TERCEIRA fonte do sistema é o disco local, e ela
    # não tinha provedor — análise local produzia matriz de rastreabilidade e
    # chat com o campo `link` sempre vazio, enquanto GitHub e HF traziam link
    # clicável. `{url}` já vem como URI `file:///...` (ver `_para_file_uri`);
    # o `#L{line}` é inerte no navegador mas preserva a linha para quem consome
    # o link programaticamente (e mantém a forma igual à dos outros provedores).
    "local": "{url}/{path}#L{line}",
}

# Heurísticas de detecção por domínio
_DOMAIN_MAP: dict[str, str] = {
    "github.com": "github",
    "www.github.com": "github",
    "gitlab.com": "gitlab",
    "www.gitlab.com": "gitlab",
    "bitbucket.org": "bitbucket",
    "www.bitbucket.org": "bitbucket",
    "huggingface.co": "huggingface",
    "www.huggingface.co": "huggingface",
    "git.sr.ht": "sourcehut",
    "codeberg.org": "codeberg",
    "gitee.com": "gitee",
}


# Sprint 60 (lacuna #2) — reconhecimento de caminho LOCAL.
# Só formas ABSOLUTAS contam: `D:\x`, `D:/x`, `/home/u/x`, `\\servidor\share`,
# `file://...`. Uma string solta ("not a url") ou um caminho relativo continua
# devolvendo `None`, como sempre — senão qualquer texto viraria "provedor local".
_RE_DRIVE_WINDOWS = re.compile(r"^[A-Za-z]:[\\/]")


def _eh_caminho_local(valor: str) -> bool:
    """True quando `valor` é um caminho de disco absoluto (ou URI `file://`)."""
    v = (valor or "").strip()
    if not v:
        return False
    if v.lower().startswith("file://"):
        return True
    if _RE_DRIVE_WINDOWS.match(v):
        return True
    if v.startswith("\\\\"):  # UNC \\servidor\share
        return True
    if v.startswith("/"):     # POSIX absoluto
        return True
    return False


def _para_file_uri(caminho: str) -> str:
    """Converte um caminho de disco em URI `file:///...` (sem barra final).

    Independente do SO em que o processo roda: o alvo da reversa pode ter sido
    escaneado numa máquina Windows e o Blueprint lido em outra. Espaços e
    acentos são percent-encoded para que o resultado seja um URI válido.
    """
    p = (caminho or "").strip().replace("\\", "/")
    if p.lower().startswith("file:///"):
        return p.rstrip("/")
    if p.lower().startswith("file://"):
        p = p[len("file://"):]
    p = p.rstrip("/")
    encoded = quote(p, safe="/:@")
    if _RE_DRIVE_WINDOWS.match(p):     # D:/x -> file:///D:/x
        return f"file:///{encoded}"
    if p.startswith("//"):             # //servidor/share -> file://servidor/share
        return f"file:{encoded}"
    if p.startswith("/"):              # /home/u/x -> file:///home/u/x
        return f"file://{encoded}"
    return f"file:///{encoded}"


def detect_provider(repo_url: str) -> str | None:
    """Detecta o provedor pelo domínio (ou `local`, para caminho de disco).

    Retorna `None` só quando não é nem domínio conhecido nem caminho absoluto.
    """
    if not repo_url:
        return None
    try:
        host = urlparse(repo_url).hostname or ""
        provedor = _DOMAIN_MAP.get(host.lower())
        if provedor:
            return provedor
        # Sprint 60 (lacuna #2): a fonte local passa a ter provedor próprio.
        return "local" if _eh_caminho_local(repo_url) else None
    except Exception as e:
        logger.debug(f"detect_provider falhou para {repo_url}: {e}")
        return None


def detect_pattern(repo_url: str) -> str | None:
    """Devolve o template apropriado para a URL, ou `None` se não houver match."""
    provider = detect_provider(repo_url)
    return DEFAULT_PATTERNS.get(provider) if provider else None


# vcs-sources#14 — onde termina a RAIZ do repositório no caminho da URL.
# Rotas reservadas do GitLab (nenhum grupo/projeto pode ter esse nome): a partir do
# 3º segmento marcam o fim do caminho do projeto, que pode ter subgrupos
# (`grupo/sub/proj/-/tree/x`, legado `grupo/proj/tree/x`).
_GITLAB_ROTAS_RESERVADAS = frozenset({
    "-", "badges", "blame", "blob", "builds", "commits", "create", "create_dir",
    "edit", "environments", "files", "find_file", "new", "preview", "raw",
    "refs", "tree", "update", "wikis",
})
# Host desconhecido (ex.: GitLab self-hosted com `pattern` do banco): a navegação
# só é reconhecida DEPOIS de `<dono>/<repo>`.
_SEGMENTOS_DE_NAVEGACAO = frozenset({"-", "tree", "blob", "src"})


def _profundidade_da_raiz(provedor: str | None, segmentos: list[str]) -> int:
    """Quantos segmentos do caminho formam a raiz do repositório.

    Padrão `<dono>/<repo>` (2); datasets/Spaces do Hugging Face têm 3; no GitLab a
    raiz vai até o `/-/` (ou outra rota reservada) — sem nenhuma, o caminho inteiro.
    """
    if provedor == "huggingface" and segmentos and segmentos[0].lower() in ("datasets", "spaces"):
        return 3
    if provedor in ("gitlab", None):
        fim = _GITLAB_ROTAS_RESERVADAS if provedor == "gitlab" else _SEGMENTOS_DE_NAVEGACAO
        for i, segmento in enumerate(segmentos):
            if i >= 2 and segmento.lower() in fim:
                return i
        return len(segmentos)
    return 2


def _normalize_repo_url(repo_url: str) -> str:
    """Remove sufixos comuns (`.git`, trailing slash, `/tree/...`).

    vcs-sources#14: só corta o que vem DEPOIS da raiz do repositório
    (`_profundidade_da_raiz`). Antes a regex tirava o PRIMEIRO `/(tree|blob|src)/<x>`
    do caminho — mesmo quando era o dono ou o repo (`github.com/owner/src`,
    `bitbucket.org/src/proj`) — e deixava o `/-` do GitLab (`.../-/-/blob/...`).
    """
    if not repo_url:
        return ""
    u = repo_url.strip()
    # Remove fragment / query
    u = u.split("#", 1)[0].split("?", 1)[0]
    # Remove sufixo .git
    if u.endswith(".git"):
        u = u[:-4]
    # Remove trailing slash
    u = u.rstrip("/")
    try:
        partes = urlsplit(u)
    except ValueError:
        return u
    if not partes.scheme or not partes.netloc:
        # Sem esquema/host não há como achar a raiz: mantém o corte histórico.
        return re.sub(r"/(tree|blob|src)/[^/]+(/.*)?$", "", u)
    segmentos = [s for s in partes.path.split("/") if s]
    provedor = _DOMAIN_MAP.get((partes.hostname or "").lower())
    raiz = _profundidade_da_raiz(provedor, segmentos)
    if len(segmentos) <= raiz:
        return u
    base = segmentos[:raiz]
    if base[-1].endswith(".git"):
        base[-1] = base[-1][:-4]
    return f"{partes.scheme}://{partes.netloc}/" + "/".join(base)


def link_para(
    repo_url: str,
    arquivo: str,
    linha: int | str = 1,
    pattern: str | None = None,
    branch: str = "main",
) -> str:
    """Constrói o link clicável `arquivo:linha` para um repositório.

    Args:
        repo_url: URL canônico do repositório (ex: https://github.com/owner/repo)
        arquivo: path relativo ao repo (ex: src/auth.py)
        linha: número da linha (1-based)
        pattern: template explícito, sobrescreve a detecção automática
        branch: branch a usar (default "main"); ignorado se o template não usar {branch}

    Returns:
        URL absoluta clicável, ou string vazia se o provider não for reconhecido
        e nenhum pattern explícito for fornecido.
    """
    if not arquivo or not repo_url:
        return ""

    provider = detect_provider(repo_url) if not pattern else None
    tpl = pattern or (DEFAULT_PATTERNS.get(provider) if provider else None)
    if not tpl:
        return ""

    try:
        # Sprint 60 (lacuna #2): base local vira URI `file:///...`; as demais
        # seguem a normalização web (tira `.git`, barra final, `/tree/<branch>`).
        url_clean = _para_file_uri(repo_url) if provider == "local" else _normalize_repo_url(repo_url)
        path_clean = arquivo.lstrip("/").replace("\\", "/")
        line_num = int(linha) if linha else 1
        if line_num < 1:
            line_num = 1
        return tpl.format(url=url_clean, branch=branch or "main", path=path_clean, line=line_num)
    except (KeyError, ValueError, IndexError) as e:
        logger.debug(f"link_para falhou para {repo_url}+{arquivo}: {e}")
        return ""


def enrich_fontes(
    repo_url: str,
    fontes: list[dict],
    pattern: str | None = None,
    branch: str = "main",
) -> list[dict]:
    """Anexa o campo `link` (string clicável) a cada item de `fontes`.

    Cada item de `fontes` deve ter ao menos `arquivo` (string) e `linha` (int).
    Item sem arquivo recebe `link=""`. A função NÃO modifica o dict original —
    retorna uma nova lista com cópias enriquecidas.

    Args:
        repo_url: URL do repositório (ou path local — nesse caso, links ficam vazios)
        fontes: lista produzida pelo /api/reversa/chat
        pattern: template explícito (sobrescreve detecção)
        branch: branch para o template

    Returns:
        Lista de dicts com a chave `link` adicionada.
    """
    out: list[dict] = []
    for f in fontes or []:
        copy = dict(f)
        arquivo = copy.get("arquivo", "")
        linha = copy.get("linha", 1)
        copy["link"] = link_para(repo_url, arquivo, linha, pattern=pattern, branch=branch) if arquivo else ""
        out.append(copy)
    return out
