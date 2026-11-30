"""GitProvider — encapsula a lógica antiga de `clone_target_repository` (Sprint 17)."""
from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from backend.vcs.base import VCSProvider, force_remove_dir, run_cmd


_GIT_URL_PATTERNS = (
    re.compile(r"^https?://(www\.)?(github|gitlab|bitbucket|codeberg|gitee|sourcehut)\.\w+/"),
    re.compile(r"^git@"),
    re.compile(r"\.git/?$"),
    re.compile(r"^git://"),
    re.compile(r"^ssh://git@"),
)


def _promover_para_https(url: str, protocolos_permitidos: str) -> str:
    """`http://` e `git://` viram `https://` quando o git não os aceitaria.

    vcs-sources#13: o url_guard aceita http/git (legítimos para hg/svn/bzr), mas
    o clone roda com `GIT_ALLOW_PROTOCOL` (default `https:ssh`): a task era
    aceita e SEMPRE falhava em background com 'transport ... not allowed'. O
    host e o caminho ficam iguais (a validação anti-SSRF continua valendo); a
    porta do git-daemon (9418) sai. Se o operador liberou o esquema em
    `GIT_CLONE_ALLOWED_PROTOCOLS`, a URL não muda.
    """
    permitidos = {p.strip().lower() for p in protocolos_permitidos.split(":")}
    esquema, sep, resto = url.strip().partition("://")
    esquema = esquema.lower()
    if not sep or esquema not in ("http", "git") or esquema in permitidos or "https" not in permitidos:
        return url
    if esquema == "git":
        host, barra, caminho = resto.partition("/")
        resto = re.sub(r":9418$", "", host) + barra + caminho
    return f"https://{resto}"


def _fixar_ips_validados(url: str) -> list[str]:
    """`-c http.curloptResolve=host:porta:ips` com os IPs que o url_guard validou.

    vcs-sources#21: no modo `REVERSA_CLONE_RESOLVE_DNS`, a validação resolvia o
    nome UMA vez e o git o resolvia de novo ao conectar — DNS rebinding (TTL 0)
    passava um IP público pelo guard e entregava 127.0.0.1 ao git. Aqui o nome é
    resolvido e validado de novo (um IP interno nesta resolução levanta
    ValueError: o clone não roda) e o git conecta exatamente nesses IPs. Só
    HTTP(S) (o curl do git); fora do modo DNS, ou com host na allowlist/IP
    literal (nada resolvido), não muda nada.
    """
    from backend.vcs.url_guard import _resolve_dns_enabled, validate_clone_url

    if not _resolve_dns_enabled():
        return []
    ips = validate_clone_url(url)
    partes = urlsplit(url)
    if not ips or partes.scheme.lower() not in ("http", "https") or not partes.hostname:
        return []
    porta = partes.port or (443 if partes.scheme.lower() == "https" else 80)
    enderecos = ",".join(f"[{ip}]" if ":" in ip else ip for ip in ips)
    return ["-c", f"http.curloptResolve={partes.hostname}:{porta}:{enderecos}"]


class GitProvider(VCSProvider):
    name = "git"
    binary = "git"
    dir_marker = ".git"

    def matches_url(self, url: str) -> bool:
        u = url.strip()
        return any(p.search(u) for p in _GIT_URL_PATTERNS)

    def clone(self, url, target_path, depth=200, credentials=None, timeout=180):
        target_path = Path(target_path)
        if target_path.exists():
            force_remove_dir(target_path)

        if url.lstrip().startswith("-"):
            raise ValueError(f"URL de repositório inválida (não pode iniciar com '-'): {url!r}")

        # H-1 (defesa em profundidade): restringe protocolos que o git aceita e
        # desliga prompts interativos de credenciais. `GIT_ALLOW_PROTOCOL` lista
        # explicitamente os esquemas permitidos (qualquer outro — ext::, file://,
        # etc. — é recusado pelo próprio git). O default `https:ssh` cobre os
        # fluxos legítimos (github/gitlab https + git@ ssh). É config-urável via
        # `GIT_CLONE_ALLOWED_PROTOCOLS` para cenários que precisem de file:// sem
        # enfraquecer o default de produção.
        allowed_protocols = os.getenv("GIT_CLONE_ALLOWED_PROTOCOLS", "https:ssh")
        url = _promover_para_https(url, allowed_protocols)  # vcs-sources#13
        cmd = ["git"] + _fixar_ips_validados(url) + ["clone"]
        if depth and depth > 0:
            cmd += ["--depth", str(depth)]
        cmd += ["--", url, str(target_path)]
        env = {
            **os.environ,
            "GIT_ALLOW_PROTOCOL": allowed_protocols,
            "GIT_TERMINAL_PROMPT": "0",
        }
        res = run_cmd(cmd, timeout=timeout, env=env)
        if res.returncode != 0:
            raise Exception(f"git clone falhou: {(res.stderr or res.stdout or '').strip()}")
        return str(target_path)

    def log(self, repo_path, max_entries=80):
        """Equivalente ao antigo `git log --oneline -N`."""
        res = run_cmd(
            ["git", "log", "--oneline", f"-{max_entries}"],
            cwd=repo_path,
            timeout=30,
        )
        if res.returncode != 0:
            return []
        return [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()]
