"""Etapa 4 (brokers_arquivos) — backend/vcs (sem rede; binários e DNS falsos).

Achados cobertos:

  * vcs-sources#22 — com só o Breezy (`brz`) no PATH, `installed_status()`
    dizia bzr instalado com versão '' (`version()` herdado rodava só `bzr`).
  * vcs-sources#13 — o url_guard aceita http:// e git:// (legítimos para
    hg/svn/bzr), mas o GitProvider roda o git com GIT_ALLOW_PROTOCOL=https:ssh:
    a task era aceita e SEMPRE falhava em background ('transport not allowed').
  * vcs-sources#3 — `_is_blocked_ip` não barrava o espaço compartilhado CGNAT
    100.64.0.0/10 (Tailscale — onde mora o Ollama do próprio projeto): IP
    literal 100.x passava no validate_clone_url e redirect para ele era seguido.
  * vcs-sources#12 — com REVERSA_CLONE_ALLOWED_HOSTS='*', os nomes "rooted"
    'localhost.', 'x.localhost.' e '127.0.0.1.' (ponto final) escapavam das
    checagens de loopback e de IP literal.
  * vcs-sources#21 — com REVERSA_CLONE_RESOLVE_DNS=true o guard validava UMA
    resposta de DNS e o git resolvia o nome de novo na conexão: um domínio de
    rebinding (TTL 0) dava IP público ao guard e 127.0.0.1 ao git.
"""
from __future__ import annotations

import subprocess

import pytest

from backend.vcs import bzr as bzr_mod


def _cp(cmd, rc, out=""):
    return subprocess.CompletedProcess(cmd, rc, stdout=out, stderr="")


# ---------------------------------------------------------------------
# vcs-sources#22 — versão do Breezy quando só `brz` existe
# ---------------------------------------------------------------------
def test_bzr_so_com_breezy_reporta_a_versao_do_brz(monkeypatch):
    from backend.vcs.detector import installed_status

    def _run(cmd, timeout=180, cwd=None, env=None):
        if cmd[0] == "brz":
            return _cp(cmd, 0, "Breezy (brz) 3.3.4\nPython interpreter: ...\n")
        return _cp(cmd, 127)

    monkeypatch.setattr(bzr_mod, "run_cmd", _run)
    status = installed_status()["bzr"]
    assert status["installed"] is True
    assert status["version"] == "Breezy (brz) 3.3.4"


def test_bzr_classico_continua_com_a_propria_versao(monkeypatch):
    def _run(cmd, timeout=180, cwd=None, env=None):
        return _cp(cmd, 0, "Bazaar (bzr) 2.7.0\n") if cmd[0] == "bzr" else _cp(cmd, 127)

    monkeypatch.setattr(bzr_mod, "run_cmd", _run)
    assert bzr_mod.BazaarProvider().version() == "Bazaar (bzr) 2.7.0"


def test_bzr_ausente_tem_versao_vazia(monkeypatch):
    monkeypatch.setattr(bzr_mod, "run_cmd", lambda cmd, **k: _cp(cmd, 127))
    assert bzr_mod.BazaarProvider().version() == ""


# ---------------------------------------------------------------------
# vcs-sources#13 — http:// e git:// viram https:// no clone do git
# ---------------------------------------------------------------------
@pytest.fixture
def git_falso(monkeypatch):
    from backend.vcs import git as git_mod

    chamadas = []

    def _run(cmd, timeout=180, cwd=None, env=None):
        chamadas.append((cmd, env))
        return _cp(cmd, 0)

    monkeypatch.setattr(git_mod, "run_cmd", _run)
    monkeypatch.delenv("GIT_CLONE_ALLOWED_PROTOCOLS", raising=False)
    return git_mod.GitProvider(), chamadas


@pytest.mark.parametrize("url,clonada", [
    ("http://github.com/owner/repo", "https://github.com/owner/repo"),
    ("HTTP://github.com/owner/repo.git", "https://github.com/owner/repo.git"),
    ("git://github.com/owner/repo.git", "https://github.com/owner/repo.git"),
    ("git://git.example.org:9418/proj.git", "https://git.example.org/proj.git"),
    ("https://gitlab.com/g/p", "https://gitlab.com/g/p"),
    ("ssh://git@github.com/o/r.git", "ssh://git@github.com/o/r.git"),
    ("git@github.com:o/r.git", "git@github.com:o/r.git"),
])
def test_clone_git_promove_esquemas_que_o_git_recusaria(tmp_path, git_falso, url, clonada):
    prov, chamadas = git_falso
    prov.clone(url, tmp_path / "dst")
    cmd, env = chamadas[-1]
    assert cmd[-2] == clonada and cmd[-3] == "--"
    assert env["GIT_ALLOW_PROTOCOL"] == "https:ssh"


def test_operador_que_libera_http_mantem_a_url(tmp_path, git_falso, monkeypatch):
    prov, chamadas = git_falso
    monkeypatch.setenv("GIT_CLONE_ALLOWED_PROTOCOLS", "http:https:ssh")
    prov.clone("http://git.intranet.example/r.git", tmp_path / "dst")
    assert chamadas[-1][0][-2] == "http://git.intranet.example/r.git"


# ---------------------------------------------------------------------
# vcs-sources#3 — CGNAT/Tailscale (100.64.0.0/10) é rede interna
# ---------------------------------------------------------------------
@pytest.mark.parametrize("ip", ["100.64.0.1", "100.90.12.34", "100.127.255.254", "::ffff:100.100.100.100"])
def test_cgnat_e_bloqueado(ip):
    from backend.vcs.url_guard import _is_blocked_ip
    assert _is_blocked_ip(ip) is True


@pytest.mark.parametrize("ip", ["100.63.255.255", "100.128.0.1", "8.8.8.8", "140.82.112.3"])
def test_ip_publico_vizinho_continua_liberado(ip):
    from backend.vcs.url_guard import _is_blocked_ip
    assert _is_blocked_ip(ip) is False


@pytest.mark.parametrize("url", [
    "https://100.90.12.34:11434/api/tags",
    "ssh://git@100.100.100.100/x",
    "git://100.64.0.1/x",
])
def test_clone_para_ip_cgnat_e_recusado(url):
    from backend.vcs.url_guard import validate_clone_url
    with pytest.raises(ValueError):
        validate_clone_url(url)


def test_redirect_para_ip_cgnat_nao_e_seguido():
    from backend.github_scanner import _location_is_safe
    assert _location_is_safe("http://100.90.12.34:11434/api/tags") is False
    assert _location_is_safe("https://140.82.112.3/x") is True


# ---------------------------------------------------------------------
# vcs-sources#12 — ponto final do FQDN não fura as checagens
# ---------------------------------------------------------------------
@pytest.mark.parametrize("url", [
    "http://localhost./", "https://localhost.:8003/x", "http://foo.localhost./",
    "http://127.0.0.1./", "http://2130706433./", "http://10.0.0.5../x", "http://./x",
])
def test_nome_rooted_nao_escapa_com_allowlist_desligada(monkeypatch, url):
    from backend.vcs.url_guard import validate_clone_url
    monkeypatch.setenv("REVERSA_CLONE_ALLOWED_HOSTS", "*")
    with pytest.raises(ValueError):
        validate_clone_url(url)


@pytest.mark.parametrize("url,env", [
    ("https://github.com./o/r", None),
    ("https://example.org./o/r.git", "*"),
])
def test_nome_publico_rooted_continua_valido(monkeypatch, url, env):
    from backend.vcs.url_guard import validate_clone_url
    if env is None:
        monkeypatch.delenv("REVERSA_CLONE_ALLOWED_HOSTS", raising=False)
    else:
        monkeypatch.setenv("REVERSA_CLONE_ALLOWED_HOSTS", env)
    validate_clone_url(url)


# ---------------------------------------------------------------------
# vcs-sources#21 — DNS rebinding: o clone git usa o IP que foi validado
# ---------------------------------------------------------------------
def _dns_roteirizado(monkeypatch, respostas):
    """socket.getaddrinfo falso: cada resolução consome a próxima resposta."""
    import socket

    resolvidos = []

    def _getaddrinfo(host, port, *a, **k):
        ip = respostas.pop(0) if len(respostas) > 1 else respostas[0]
        resolvidos.append((host, ip))
        fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(fam, socket.SOCK_STREAM, 6, "", (ip, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", _getaddrinfo)
    return resolvidos


def _pin(cmd):
    return [c for c in cmd if c.startswith("http.curloptResolve=")]


def test_clone_fixa_o_ip_validado(tmp_path, git_falso, monkeypatch):
    prov, chamadas = git_falso
    monkeypatch.setenv("REVERSA_CLONE_RESOLVE_DNS", "true")
    _dns_roteirizado(monkeypatch, ["8.8.8.8"])
    prov.clone("https://repo.exemplo-publico.org/x/y.git", tmp_path / "dst")
    cmd = chamadas[-1][0]
    assert _pin(cmd) == ["http.curloptResolve=repo.exemplo-publico.org:443:8.8.8.8"]
    assert cmd.index("-c") < cmd.index("clone")


def test_rebinding_entre_validacao_e_clone_e_barrado(tmp_path, git_falso, monkeypatch):
    from backend.vcs.url_guard import validate_clone_url

    prov, chamadas = git_falso
    monkeypatch.setenv("REVERSA_CLONE_RESOLVE_DNS", "true")
    resolvidos = _dns_roteirizado(monkeypatch, ["8.8.8.8", "127.0.0.1"])
    url = "https://rebind.attacker.example/x/y.git"
    validate_clone_url(url)  # o que o orquestrador faz antes de clonar: passa
    with pytest.raises(ValueError):
        prov.clone(url, tmp_path / "dst")
    assert chamadas == []  # o git nunca rodou
    assert [ip for _, ip in resolvidos] == ["8.8.8.8", "127.0.0.1"]


def test_ipv6_e_porta_explicita_no_pin(tmp_path, git_falso, monkeypatch):
    prov, chamadas = git_falso
    monkeypatch.setenv("REVERSA_CLONE_RESOLVE_DNS", "true")
    _dns_roteirizado(monkeypatch, ["2606:4700::1111"])
    prov.clone("https://git.exemplo.org:8443/r.git", tmp_path / "dst")
    assert _pin(chamadas[-1][0]) == ["http.curloptResolve=git.exemplo.org:8443:[2606:4700::1111]"]


@pytest.mark.parametrize("url,dns", [
    ("https://repo.exemplo-publico.org/x.git", "false"),   # modo DNS desligado
    ("https://github.com/o/r.git", "true"),                # allowlist: não resolve
    ("git@github.com:o/r.git", "true"),                    # SSH: sem pin (curl)
])
def test_sem_resolucao_sem_pin(tmp_path, git_falso, monkeypatch, url, dns):
    prov, chamadas = git_falso
    monkeypatch.setenv("REVERSA_CLONE_RESOLVE_DNS", dns)
    _dns_roteirizado(monkeypatch, ["8.8.8.8"])
    prov.clone(url, tmp_path / "dst")
    assert _pin(chamadas[-1][0]) == [] and "-c" not in chamadas[-1][0]
