"""Testes da guarda anti-SSRF de URLs de clonagem (H-1).

Determinísticos e SEM rede real: o único caso que exercita resolução DNS
(host de nome fora da allowlist apontando para IP privado) injeta um resolver
stub via parâmetro `resolver=` OU monkeypatcha `socket.getaddrinfo`. Nenhum
teste toca a rede — coerente com o motor air-gapped.

Cobre a política de `validate_clone_url`:
  - BLOQUEIA: file://, IP de metadados (169.254.169.254), git:// para IP
    privado, https para loopback, ssh para host que resolve a IP privado e
    (H-1) IP literal em forma decimal/hex/octal, `localhost`/`*.localhost` e
    nome fora da allowlist com DNS off (fail-closed — fecha nip.io-style).
  - PERMITE: https://github.com/o/r(.git), git@github.com:o/r.git, lp:proj,
    https://gitlab.com/o/r, raw.github.com — tudo via allowlist de NOME, sem DNS.
"""
from __future__ import annotations

import pytest

from backend.vcs.url_guard import (
    _host_from_url,
    _is_blocked_ip,
    validate_clone_url,
)


# ---------------------------------------------------------------------
# Casos que devem BLOQUEAR (levantar ValueError com mensagem segura)
# ---------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "file:///C:/Windows/System32/config",
    "file:///etc/passwd",
    "http://169.254.169.254/latest/meta-data/",
    "https://169.254.169.254/",
    "git://10.0.0.5/x",
    "https://127.0.0.1/repo.git",
    "https://[::1]/repo.git",
    "git://192.168.0.1/x",
])
def test_bloqueia_urls_inseguras(url):
    with pytest.raises(ValueError):
        validate_clone_url(url)


@pytest.mark.parametrize("url", [
    # H-1: IP literal disfarçado que mapeia para 127.0.0.1 (loopback). Tudo é
    # parse puro (int/inet_aton) — sem DNS, coerente com o motor air-gapped.
    "http://2130706433/",          # decimal inteiro
    "https://2130706433/",         # decimal inteiro (https)
    "http://0x7f000001/",          # hexadecimal
    "http://0177.0.0.1/",          # octal/misto (via inet_aton)
    # H-1: nomes loopback reservados pela RFC 6761 (sempre loopback).
    "http://localhost/r",
    "git@localhost:/etc/x",        # SCP-like para localhost
    # H-1: nome fora da allowlist com DNS off → fail-closed (fecha nip.io-style
    # que resolveria para 127.0.0.1 num host com DNS).
    "https://127.0.0.1.nip.io/r",
])
def test_bloqueia_bypasses_ssrf_h1(url):
    """H-1: IP literal disfarçado, localhost e nome fora da allowlist (fail-closed).

    Todos provados empiricamente alcançando loopback antes do fix; agora devem
    BLOQUEAR. Determinístico e sem rede real.
    """
    with pytest.raises(ValueError):
        validate_clone_url(url)


def test_bloqueia_vazio_e_flag_injection():
    with pytest.raises(ValueError):
        validate_clone_url("")
    with pytest.raises(ValueError):
        validate_clone_url("   ")
    with pytest.raises(ValueError):
        validate_clone_url("--upload-pack=/bin/sh")
    with pytest.raises(ValueError):
        validate_clone_url("  -oProxyCommand=evil")


def test_mensagem_de_erro_e_segura_nao_vaza_detalhe():
    """A mensagem nunca deve conter o host/IP/path interno (information disclosure)."""
    try:
        validate_clone_url("file:///etc/shadow")
        assert False, "deveria ter levantado ValueError"
    except ValueError as e:
        msg = str(e)
        assert "/etc/shadow" not in msg
        assert "URL de repositório inválida" in msg


def test_bloqueia_ssh_para_host_que_resolve_ip_privado_via_resolver_stub():
    """SSH para um host de NOME (fora da allowlist) que resolve a IP privado.

    Injetamos um resolver stub determinístico (sem rede) — espelha o que o
    deploy faria com REVERSA_CLONE_RESOLVE_DNS ligado.
    """
    def _stub_resolver(host, port, *args, **kwargs):
        # Formato de retorno do socket.getaddrinfo: (family, type, proto, canon, sockaddr)
        return [(2, 1, 6, "", ("10.1.2.3", 0))]

    with pytest.raises(ValueError):
        validate_clone_url("ssh://git@interno.empresa.local/x", resolver=_stub_resolver)


def test_bloqueia_host_que_nao_resolve_fail_closed():
    """Host fora da allowlist que não resolve → fail-closed (rejeita)."""
    def _stub_falha(host, port, *args, **kwargs):
        raise OSError("Name or service not known")

    with pytest.raises(ValueError):
        validate_clone_url("https://host-inexistente.invalid/r", resolver=_stub_falha)


def test_bloqueia_socket_getaddrinfo_monkeypatch(monkeypatch):
    """Mesma defesa, mas via monkeypatch de socket.getaddrinfo + env ligada.

    Garante que o caminho de produção (REVERSA_CLONE_RESOLVE_DNS=true) também
    bloqueia, sem tocar a rede real.
    """
    import socket as _socket

    def _fake_getaddrinfo(host, port, *args, **kwargs):
        return [(2, 1, 6, "", ("172.16.5.5", 0))]

    monkeypatch.setenv("REVERSA_CLONE_RESOLVE_DNS", "true")
    monkeypatch.setattr(_socket, "getaddrinfo", _fake_getaddrinfo)

    with pytest.raises(ValueError):
        validate_clone_url("https://algum-host-fora.example/r")


# ---------------------------------------------------------------------
# Casos que devem PERMITIR (passar silenciosamente, sem DNS)
# ---------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "https://github.com/owner/repo",
    "https://github.com/owner/repo.git",
    "git@github.com:owner/repo.git",
    "lp:meu-projeto",
    "https://gitlab.com/owner/repo",
    "https://bitbucket.org/owner/repo.git",
    "git://github.com/owner/repo.git",
    "ssh://git@github.com/owner/repo.git",
    "https://raw.github.com/owner/repo",  # subdomínio via sufixo
])
def test_permite_urls_legitimas_sem_dns(url):
    # Se isso tocasse a rede, a suíte air-gapped quebraria. Como github.com et al.
    # estão na allowlist de NOME, validate_clone_url NÃO chama getaddrinfo.
    validate_clone_url(url)  # não deve levantar


@pytest.mark.parametrize("url", [
    # H-1 regressão: forges allowlistados continuam PASSANDO sem rede.
    "https://github.com/o/r",
    "https://github.com/o/r.git",
    "git@github.com:o/r.git",
    "lp:proj",
    "https://gitlab.com/o/r",
    "https://raw.github.com/o/r",   # subdomínio via sufixo de allowlist
])
def test_permite_forges_allowlistados_h1(url):
    """H-1 regressão: clones legítimos de forges allowlistados não quebram."""
    validate_clone_url(url)  # não deve levantar


def test_bloqueia_host_fora_allowlist_dns_off_fail_closed():
    """H-1 (fail-closed): host de nome fora da allowlist com DNS off BLOQUEIA.

    Antes do fix, passava silenciosamente — o que deixava truques de nome que
    resolvem para loopback (nip.io-style) e hosts internos furarem a guarda.
    Agora é secure-by-default: sem DNS no caminho normal, nome desconhecido
    rejeita. Para liberar host arbitrário por nome, usa-se
    REVERSA_CLONE_ALLOWED_HOSTS (incl. `*`) ou REVERSA_CLONE_RESOLVE_DNS=true.
    """
    # example.com NÃO está na allowlist default; sem resolver e sem env ligada,
    # agora rejeita (fail-closed) sem tocar a rede.
    with pytest.raises(ValueError):
        validate_clone_url("svn://example.com/repo")


def test_allowlist_configuravel_via_env(monkeypatch):
    """REVERSA_CLONE_ALLOWED_HOSTS sobrescreve a allowlist default."""
    monkeypatch.setenv("REVERSA_CLONE_ALLOWED_HOSTS", "git.internal.corp")
    # github.com agora NÃO está na allowlist; mas com DNS desligado (default)
    # ainda passa por nome (air-gapped). Para forçar bloqueio, ligamos DNS e
    # mandamos resolver para IP público fictício -> passa; privado -> bloqueia.
    validate_clone_url("https://git.internal.corp/o/r")  # na nova allowlist


def test_allowlist_estrela_desliga(monkeypatch):
    """Valor '*' desliga a allowlist (power-user) — host por nome passa."""
    monkeypatch.setenv("REVERSA_CLONE_ALLOWED_HOSTS", "*")
    validate_clone_url("https://qualquer-host.example/o/r")
    # IP privado literal ainda bloqueia mesmo com allowlist off.
    with pytest.raises(ValueError):
        validate_clone_url("https://10.0.0.1/r")


# ---------------------------------------------------------------------
# Helpers puros (sem rede)
# ---------------------------------------------------------------------

@pytest.mark.parametrize("url,host", [
    ("https://github.com/owner/repo", "github.com"),
    ("https://github.com/owner/repo.git", "github.com"),
    ("git@github.com:owner/repo.git", "github.com"),
    ("ssh://git@gitlab.com/o/r.git", "gitlab.com"),
    ("git://10.0.0.5/x", "10.0.0.5"),
    ("lp:meu-projeto", "launchpad.net"),
    ("https://127.0.0.1:8443/r", "127.0.0.1"),
    ("svn://user@svn.example.com/repo", "svn.example.com"),
])
def test_host_from_url(url, host):
    assert _host_from_url(url) == host


@pytest.mark.parametrize("ip,blocked", [
    ("127.0.0.1", True),
    ("10.0.0.5", True),
    ("192.168.1.1", True),
    ("172.16.0.1", True),
    ("169.254.169.254", True),
    ("169.254.0.1", True),       # link-local
    ("::1", True),               # loopback IPv6
    ("0.0.0.0", True),           # unspecified
    ("fe80::1", True),           # link-local IPv6
    ("8.8.8.8", False),          # público
    ("1.1.1.1", False),          # público
    ("nao-e-ip", False),         # não é IP → não é trabalho deste helper
])
def test_is_blocked_ip(ip, blocked):
    assert _is_blocked_ip(ip) is blocked
