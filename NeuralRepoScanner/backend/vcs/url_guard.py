"""Guarda anti-SSRF para URLs de clonagem de repositórios (H-1).

Valida a URL ANTES de qualquer clonagem ou agendamento de task, fechando o
vetor de Server-Side Request Forgery: um atacante poderia mandar
`file:///etc/passwd`, `git://10.0.0.5/x` ou `http://169.254.169.254/` (endpoint
de metadados de cloud) para o pipeline Reversa clonar/ler recursos internos.

Política (ver `validate_clone_url`):
  - rejeita URL vazia e URL que começa com `-` (evita injeção de flag no CLI);
  - bloqueia `file://` e esquemas locais/perigosos; permite `https` (e `http`,
    ainda sujeito à checagem de host/IP), `ssh`/`git+ssh`/`svn+ssh`/`bzr+ssh`,
    `svn://`, `git://`, `bzr://`, o atalho `lp:` (Launchpad) e o formato
    SCP-like `git@host:path`;
  - allowlist de hosts CONFIGURÁVEL via `REVERSA_CLONE_ALLOWED_HOSTS` (CSV).
    Hosts na allowlist (forges confiáveis) passam SEM tocar a rede;
  - host fora da allowlist que seja um IP literal é checado direto contra a
    blocklist (privado/loopback/link-local/reservado/multicast/metadata);
  - host fora da allowlist que seja um NOME só é resolvido por DNS quando a
    resolução está habilitada (`REVERSA_CLONE_RESOLVE_DNS=true` OU `resolver`
    injetado nos testes). Default desligado mantém o motor air-gapped: nenhuma
    chamada de rede no caminho normal/CI. Com resolução ligada, qualquer IP
    resolvido privado/reservado rejeita, e falha de resolução também rejeita
    (fail-closed, host desconhecido). Os IPs validados são devolvidos e o clone
    git por HTTP(S) os FIXA (anti-DNS-rebinding, vcs-sources#21); SSH/hg/svn/bzr
    resolvem o nome de novo — para esses, a allowlist é a proteção.

Helpers puros (`_host_from_url`, `_is_blocked_ip`) são expostos para teste
determinístico sem rede.

Air-gapped: este módulo NUNCA faz chamada de rede de forma incondicional. A
resolução DNS é opt-in e os testes monkeypatcham `socket.getaddrinfo`.
"""
from __future__ import annotations

import ipaddress
import logging
import os
import socket
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

# Mensagem única e SEGURA exposta ao chamador — nunca vaza host/IP/detalhe
# interno (evita information disclosure e probing do filesystem/rede interna).
_MSG_INSEGURA = "URL de repositório inválida ou não permitida."

# Esquemas explicitamente permitidos (em minúsculas). `http` é permitido no
# nível de esquema mas continua sujeito à checagem de host/IP — assim
# `http://169.254.169.254/` (metadata) é barrado pelo IP, não pelo esquema.
_ALLOWED_SCHEMES = frozenset({
    "https", "http",
    "ssh", "git+ssh", "svn+ssh", "bzr+ssh",
    "svn", "git", "bzr",
})

# Esquemas que NUNCA podem clonar — acesso a arquivo/recurso local ou a
# protocolos perigosos que permitiriam ler o filesystem/serviços do servidor.
_BLOCKED_SCHEMES = frozenset({
    "file", "data", "javascript", "blob",
    "ftp", "ftps", "tftp", "gopher", "dict", "ldap", "ldaps",
    "smb", "cifs", "unix", "local", "view-source",
})

# Allowlist DEFAULT de hosts/forges confiáveis. Match por igualdade OU por
# sufixo de domínio (`.github.com` cobre `raw.github.com`, etc.). Hosts aqui
# pulam DNS — são forges públicos conhecidos.
_DEFAULT_ALLOWED_HOSTS = (
    "github.com",
    "gitlab.com",
    "bitbucket.org",
    "codeberg.org",
    "gitee.com",
    "sr.ht",
    "git.sr.ht",
    "sourcehut.org",
    "launchpad.net",
)

# IP do serviço de metadados de cloud (AWS/GCP/Azure usam 169.254.169.254).
# Já é link-local, mas listamos explicitamente para clareza/defesa em camadas.
_METADATA_IP = "169.254.169.254"


def _allowed_hosts() -> tuple[str, ...] | None:
    """Lê a allowlist de hosts da env (CSV). `*` desliga a allowlist.

    Devolve `None` quando a allowlist está desligada (power-user, `*`), ou a
    tupla de hosts normalizados (minúsculas, sem espaços) caso contrário.
    """
    raw = os.getenv("REVERSA_CLONE_ALLOWED_HOSTS")
    if raw is None:
        return _DEFAULT_ALLOWED_HOSTS
    raw = raw.strip()
    if raw == "*":
        return None  # allowlist desligada explicitamente
    hosts = tuple(
        h.strip().lower() for h in raw.split(",") if h.strip()
    )
    # CSV vazio / só vírgulas → cai no default (fail-closed: nunca abre tudo
    # por engano de configuração).
    return hosts or _DEFAULT_ALLOWED_HOSTS


def _resolve_dns_enabled() -> bool:
    """Resolução DNS para hosts fora da allowlist está habilitada?

    Default DESLIGADO: mantém o motor air-gapped e a suíte sem rede real.
    Ligue com `REVERSA_CLONE_RESOLVE_DNS=true` em deploy exposto a URLs
    arbitrárias de usuários não confiáveis.
    """
    return os.getenv("REVERSA_CLONE_RESOLVE_DNS", "false").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _host_from_url(url: str) -> str | None:
    """Extrai o host de uma URL de clonagem (puro, sem rede).

    Cobre URLs com esquema (`https://host/...`, `git://host/x`,
    `ssh://git@host/x`), o formato SCP-like (`git@host:path`) e o atalho
    `lp:projeto` (Launchpad — host implícito `launchpad.net`).

    Devolve o host em minúsculas (sem porta, sem userinfo, sem colchetes de
    IPv6) ou `None` se não for possível determinar.
    """
    if not url:
        return None
    u = url.strip()
    if not u:
        return None

    low = u.lower()

    # Atalho Launchpad `lp:projeto` → host implícito launchpad.net.
    if low.startswith("lp:"):
        return "launchpad.net"

    # SCP-like git@host:path (sem `://`). Detecta `user@host:` antes de
    # qualquer `/`. Ex.: git@github.com:owner/repo.git
    if "://" not in u and "@" in u:
        before_slash = u.split("/", 1)[0]
        if ":" in before_slash and "@" in before_slash:
            userinfo_host = before_slash.split(":", 1)[0]
            host = userinfo_host.split("@", 1)[-1]
            return host.strip().lower() or None

    # Caminho padrão: URL com esquema.
    try:
        parts = urlsplit(u)
    except ValueError:
        return None
    host = parts.hostname  # já remove userinfo, porta e colchetes IPv6
    if host:
        return host.strip().lower() or None
    return None


def _scheme_from_url(url: str) -> str | None:
    """Extrai o esquema (minúsculas) de uma URL, ou `None` se não houver.

    `lp:` e SCP-like (`git@host:path`) NÃO têm esquema de rede — devolvem
    `None` e são tratados como permitidos pelos seus próprios formatos.
    """
    u = url.strip()
    low = u.lower()
    if low.startswith("lp:"):
        return None  # atalho Launchpad, sem esquema de rede
    if "://" not in u and "@" in u:
        before_slash = u.split("/", 1)[0]
        if ":" in before_slash and "@" in before_slash:
            return None  # SCP-like, sem esquema de rede
    try:
        scheme = urlsplit(u).scheme
    except ValueError:
        return None
    return scheme.strip().lower() or None


def _is_blocked_ip(ip: str) -> bool:
    """True se o IP é inseguro para clonagem (puro, sem rede).

    Bloqueia privado, loopback, link-local, reservado, multicast,
    unspecified, o espaço compartilhado CGNAT 100.64.0.0/10 e o IP de
    metadados de cloud (169.254.169.254). Um valor que nem é IP devolve False
    (não é trabalho deste helper decidir isso).

    vcs-sources#3: 100.64.0.0/10 (Tailscale — onde fica o Ollama do próprio
    projeto) não é privado nem reservado para o `ipaddress`, só NÃO-global;
    `not is_global` cobre esse espaço (e sua forma IPv4-mapeada).
    """
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if str(addr) == _METADATA_IP:
        return True
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
        or not addr.is_global
    )


def _host_is_literal_ip(host: str) -> str | None:
    """Se `host` é um IP literal em QUALQUER forma, devolve a forma canônica.

    Cobre, em ordem e SEM tocar a rede (tudo é parse puro):
      1. `ipaddress.ip_address(host)` — dotted-decimal v4, v6 (colchetes já
         removidos por `_host_from_url`);
      2. host só dígitos → `ipaddress.ip_address(int(host))` dentro do range v4
         (0..2**32-1) — fecha o bypass do IP decimal inteiro (`2130706433`);
      3. host com prefixo `0x`/`0X` → `ipaddress.ip_address(int(host, 16))`
         dentro do range v4 — fecha o bypass hexadecimal (`0x7f000001`);
      4. `socket.inet_aton(host)` → IP empacotado — cobre as formas octal,
         hex-dotted e parcial (`0177.0.0.1`, `127.1`, etc.). `inet_aton` é
         PARSE puro, não faz DNS.

    Devolve a string canônica do IP na primeira tentativa que produzir um IP,
    ou `None` se `host` não for IP literal em nenhuma forma (ex.: nome de
    domínio como `github.com`, que `inet_aton` rejeita).
    """
    # 1) Forma canônica dotted v4 / v6.
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass

    # 2) Inteiro decimal puro (ex.: 2130706433 == 127.0.0.1).
    if host.isdigit():
        try:
            value = int(host)
            if 0 <= value <= 0xFFFFFFFF:
                return str(ipaddress.ip_address(value))
        except ValueError:
            pass

    # 3) Hexadecimal com prefixo 0x/0X (ex.: 0x7f000001 == 127.0.0.1).
    if host[:2] in ("0x", "0X"):
        try:
            value = int(host, 16)
            if 0 <= value <= 0xFFFFFFFF:
                return str(ipaddress.ip_address(value))
        except ValueError:
            pass

    # 4) Octal / hex-dotted / parcial via inet_aton (parse puro, sem DNS).
    try:
        packed = socket.inet_aton(host)
        return str(ipaddress.ip_address(packed))
    except (OSError, ValueError):
        pass

    return None


def _host_in_allowlist(host: str, allowlist: tuple[str, ...]) -> bool:
    """Match por igualdade OU sufixo de domínio (`.github.com`)."""
    host = host.lower().rstrip(".")
    for allowed in allowlist:
        allowed = allowed.lower().rstrip(".")
        if not allowed:
            continue
        if host == allowed or host.endswith("." + allowed):
            return True
    return False


def validate_clone_url(url: str, *, resolver=None) -> list[str] | None:
    """Valida a URL de clonagem. Levanta `ValueError` (mensagem segura) se
    insegura; passa silenciosamente se OK.

    Devolve os IPs VALIDADOS quando o host foi resolvido por DNS (modo
    `REVERSA_CLONE_RESOLVE_DNS`), senão `None`. vcs-sources#21: quem clona deve
    usar exatamente esses IPs — o git resolveria o nome de novo na conexão, e
    um domínio de rebinding (TTL 0) daria um IP público ao guard e 127.0.0.1 ao
    git. O GitProvider fixa esses IPs no clone HTTP(S) (`http.curloptResolve`);
    SSH, hg, svn e bzr NÃO são fixados — em deploy exposto a URLs arbitrárias,
    prefira a allowlist (`REVERSA_CLONE_ALLOWED_HOSTS`) ao modo DNS.

    Args:
        url: URL ou identificador do repositório.
        resolver: callable opcional no estilo `socket.getaddrinfo` — injetado
            nos testes para evitar rede real. Quando fornecido, força a
            resolução de hosts fora da allowlist mesmo com a env desligada
            (o stub é determinístico). Em produção fica `None` e a resolução
            só ocorre se `REVERSA_CLONE_RESOLVE_DNS` estiver ligada.
    """
    if url is None:
        raise ValueError(_MSG_INSEGURA)
    raw = url
    stripped = raw.lstrip()
    if not stripped:
        raise ValueError(_MSG_INSEGURA)
    # Injeção de flag no CLI (ex.: `--upload-pack=...`).
    if stripped.startswith("-"):
        raise ValueError(_MSG_INSEGURA)

    scheme = _scheme_from_url(raw)
    if scheme is not None:
        if scheme in _BLOCKED_SCHEMES:
            logger.warning("validate_clone_url: esquema bloqueado %r", scheme)
            raise ValueError(_MSG_INSEGURA)
        if scheme not in _ALLOWED_SCHEMES:
            logger.warning("validate_clone_url: esquema não permitido %r", scheme)
            raise ValueError(_MSG_INSEGURA)

    # vcs-sources#12: FQDN "rooted" ('localhost.', '127.0.0.1.') é o mesmo host
    # sem o ponto final — sem tirá-lo, com a allowlist '*', ele escapava das
    # checagens de loopback e de IP literal (como já faz _location_is_safe).
    host = (_host_from_url(raw) or "").rstrip(".")
    if not host:
        logger.warning("validate_clone_url: host indeterminado na URL")
        raise ValueError(_MSG_INSEGURA)

    # Nomes loopback reservados pela RFC 6761: `localhost` e `*.localhost`
    # SEMPRE resolvem para loopback. Bloqueia sem rede, antes da allowlist.
    if host == "localhost" or host.endswith(".localhost"):
        logger.warning("validate_clone_url: host loopback reservado bloqueado")
        raise ValueError(_MSG_INSEGURA)

    # IP literal (qualquer forma: dotted/v6/decimal/hex/octal): checa direto,
    # sem rede.
    literal_ip = _host_is_literal_ip(host)
    if literal_ip is not None:
        if _is_blocked_ip(literal_ip):
            logger.warning("validate_clone_url: IP literal bloqueado")
            raise ValueError(_MSG_INSEGURA)
        return  # IP público literal — sem allowlist de nome para conferir

    allowlist = _allowed_hosts()
    if allowlist is None:
        # Allowlist desligada (`*`) — power-user assume o risco; host por nome
        # passa sem DNS. (IP literal já foi tratado acima.)
        return
    if _host_in_allowlist(host, allowlist):
        return  # forge confiável — não toca a rede

    # Host de NOME fora da allowlist. Só resolvemos se habilitado/injetado.
    resolve = resolver is not None or _resolve_dns_enabled()
    if not resolve:
        # SECURE-BY-DEFAULT (fail-closed): sem DNS no caminho normal, um nome
        # fora da allowlist NÃO pode passar silenciosamente — senão truques de
        # nome que resolvem para loopback (ex.: 127.0.0.1.nip.io) e hosts
        # internos furariam a guarda. Para permitir hosts arbitrários por nome,
        # use REVERSA_CLONE_ALLOWED_HOSTS (incluindo `*`) ou ligue a resolução
        # DNS com REVERSA_CLONE_RESOLVE_DNS=true.
        logger.warning(
            "validate_clone_url: host fora da allowlist com DNS off (fail-closed)"
        )
        raise ValueError(_MSG_INSEGURA)

    getaddr = resolver or socket.getaddrinfo
    try:
        infos = getaddr(host, None)
    except Exception:
        # Não resolveu → fail-closed (host desconhecido/inalcançável).
        logger.warning("validate_clone_url: host fora da allowlist não resolveu")
        raise ValueError(_MSG_INSEGURA)

    ips: list[str] = []
    for info in infos:
        try:
            sockaddr = info[4]
            ips.append(sockaddr[0])
        except (IndexError, TypeError):
            continue
    if not ips:
        logger.warning("validate_clone_url: resolução não retornou IP")
        raise ValueError(_MSG_INSEGURA)
    for ip in ips:
        if _is_blocked_ip(ip):
            logger.warning("validate_clone_url: host resolve para IP bloqueado")
            raise ValueError(_MSG_INSEGURA)
    return list(dict.fromkeys(ips))  # vcs-sources#21: IPs a fixar no clone
