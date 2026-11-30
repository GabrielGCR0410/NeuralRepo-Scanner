"""Regressão M-10 (fixup pós-#4): host com PONTO FINAL (FQDN "rooted") no header
`Location` não pode escapar do check de IP-literal/loopback.

Bypass confirmado pela validação adversarial do Workflow #4: `http://127.0.0.1./x`
e `http://localhost./x` passavam (o ponto final fazia o host ser tratado como
"nome", driblando `_host_is_literal_ip` e o check RFC 6761 de localhost) no modo
parse-puro (DNS off, default air-gapped). Fix: `host.rstrip(".")` antes dos checks.

Air-gapped: parse puro, sem rede.
"""
from __future__ import annotations

from backend.github_scanner import _location_is_safe


def test_location_ip_loopback_com_ponto_final_e_bloqueado():
    # 127.0.0.1. (rooted) equivale a 127.0.0.1 -> deve BLOQUEAR.
    assert _location_is_safe("http://127.0.0.1./x") is False
    assert _location_is_safe("https://127.0.0.1.../x") is False  # múltiplos pontos


def test_location_metadata_e_privado_com_ponto_final_bloqueados():
    assert _location_is_safe("http://169.254.169.254./latest/meta-data/") is False
    assert _location_is_safe("https://10.0.0.5./trunk") is False


def test_location_localhost_com_ponto_final_e_bloqueado():
    # localhost. e sub.localhost. (RFC 6761) -> sempre loopback -> BLOQUEAR.
    assert _location_is_safe("http://localhost./x") is False
    assert _location_is_safe("http://sub.localhost./x") is False
    assert _location_is_safe("http://LOCALHOST./x") is False  # case-insensitive


def test_location_host_publico_com_ponto_final_segue_valido():
    # FQDN rooted público é legítimo (parse-puro, DNS off) -> NÃO regredir.
    assert _location_is_safe("https://objects.githubusercontent.com./pkg") is True
    assert _location_is_safe("https://codeload.github.com./owner/repo/zip") is True
