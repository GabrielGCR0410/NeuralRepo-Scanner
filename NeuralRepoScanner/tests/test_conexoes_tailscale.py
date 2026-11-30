"""Janela "Host remoto pela Tailscale" da aba Conexões (PUT /api/conexoes/tailscale).

A janela grava de uma vez o ID deste dispositivo na Tailscale e a lista completa
dos dispositivos remotos, cada um pelo IP 100.x.y.z ou pelo nome completo na
MagicDNS (o DNS interno da Tailscale), terminado em .ts.net. Cobre o que é
aceito e o que é recusado (o nome curto, o nome incompleto e o nome que aponta
para fora da Tailscale), a escolha do dispositivo em uso (ou só do host local),
a regra de o host remoto em uso nunca ser o host local nem este dispositivo, o
que acontece com os itens que saem da lista, com o do .env e com o que outra
aba salvou, a gravação tudo ou nada e o campo na_tailscale do teste de conexão.

O arquivo de conexões é isolado por teste pela fixture `isolado` de
test_conexoes.py, e o hermetic_test_env bloqueia a rede (DNS e conexões): sem
um resolvedor simulado, nenhum nome resolve.
"""
from __future__ import annotations

import ipaddress
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import requests
from fastapi.testclient import TestClient

from backend import config
from backend import configuracao_local as cl
from backend import embed_index, llm_analyzer, llm_providers
from backend.routers import system as rotas_sistema
from backend.services import conexoes
from backend.services import device_telemetry as dt
from tests.test_conexoes import isolado  # noqa: F401 — fixture autouse

ROTA = "/api/conexoes/tailscale"
ESTE = "pc-do-grupo.tail1234.ts.net"
RAIZ_APP = Path(__file__).resolve().parents[1]
MODULOS_QUE_COPIAM = (config, llm_analyzer, llm_providers, embed_index, rotas_sistema)


@pytest.fixture
def cliente():
    from backend.app import app
    return TestClient(app)


def _disp(endereco, nome=None, porta=None, id_=None):
    return {"id": id_, "nome": nome, "endereco": endereco, "porta": porta}


def _salvar(cliente, dispositivos, ativo=None, este=ESTE, **extra):
    return cliente.put(ROTA, json={"este_dispositivo": este, "dispositivos": dispositivos, "ativo": ativo,
                                   **extra})


def _da_interface(estado):
    return [h for h in estado["hosts_remotos"] if h["origem"] == "interface"]


def _do_env(estado):
    return [h for h in estado["hosts_remotos"] if h["origem"] == "env"]


def _de_volta(item, **mudancas):
    """A linha da janela para um item da lista, como a interface a manda de volta."""
    return {"id": item["id"], "nome": item["nome"], "endereco": item["endereco"],
            "porta": item["porta"], **mudancas}


# ---------------------------------------------------------------- o que é aceito

def test_grava_cada_formato_de_id_com_a_url_certa(cliente):
    r = _salvar(cliente, [
        _disp("100.64.0.10", "GPU do lab"),
        _disp("fd7a:115c:a1e0::a", porta=11500),
        _disp("[FD7A:115C:A1E0:0:0:0:0:B]"),
        _disp("mini-pc.tail1234.ts.net", porta=8080),
        _disp("  Estacao.tail1234.ts.net.  "),
        _disp("::ffff:100.64.0.20"),
    ], ativo=1)
    assert r.status_code == 200, r.text
    e = r.json()
    itens = _da_interface(e)
    assert [(h["url"], h["endereco"], h["porta"]) for h in itens] == [
        ("http://100.64.0.10:11434", "100.64.0.10", 11434),
        ("http://[fd7a:115c:a1e0::a]:11500", "fd7a:115c:a1e0::a", 11500),
        ("http://[fd7a:115c:a1e0::b]:11434", "fd7a:115c:a1e0::b", 11434),
        ("http://mini-pc.tail1234.ts.net:8080", "mini-pc.tail1234.ts.net", 8080),
        ("http://estacao.tail1234.ts.net:11434", "estacao.tail1234.ts.net", 11434),
        ("http://100.64.0.20:11434", "100.64.0.20", 11434),
    ]
    assert [h["em_uso"] for h in itens] == [False, True, False, False, False, False]
    assert e["host_remoto_em_uso"]["url"] == "http://[fd7a:115c:a1e0::a]:11500"
    assert e["tailscale"] == {"este_dispositivo": ESTE}
    gravado = json.loads(cl.caminho().read_text(encoding="utf-8"))
    assert gravado["tailscale_este_dispositivo"] == ESTE
    assert [h["url"] for h in gravado["hosts_remotos"]] == [h["url"] for h in itens]


# ---------------------------------------------------------------- o que é recusado

_FORA = "não é da Tailscale"
_DESTE = "é o endereço deste computador"
_SO_NOME = "a porta tem campo próprio"
_CURTO = ("Use o IP 100.x.y.z ou o nome completo terminado em .ts.net (como mini-pc.tail1234.ts.net). "
          "Um nome curto pode ser achado na rede de casa quando a Tailscale está desligada.")
_INCOMPLETO = ("Esse nome está incompleto. Use o nome completo que a Tailscale mostra para o "
               "dispositivo (como mini-pc.tail1234.ts.net) ou o IP 100.x.y.z.")


def _na_linha(n, mensagem):
    """A mensagem como a janela a recebe para a linha N: "Dispositivo N: " e o
    motivo começando com minúscula."""
    return f"Dispositivo {n}: {mensagem[0].lower()}{mensagem[1:]}"


@pytest.mark.parametrize("endereco, trecho", [
    ("192.168.1.10", _FORA), ("10.0.0.5", _FORA), ("8.8.8.8", _FORA),
    ("100.128.0.1", _FORA), ("100.63.255.255", _FORA),      # vizinhos da faixa 100.64.0.0/10
    ("169.254.169.254", _FORA), ("fe80::1", _FORA),           # link-local
    ("fd7a:115c:a1e1::1", _FORA),                             # fora de fd7a:115c:a1e0::/48
    ("::ffff:192.168.1.10", _FORA),                           # IPv4 de fora escrito como IPv6
    ("127.0.0.1", _DESTE), ("::1", _DESTE), ("localhost", _DESTE), ("::ffff:127.0.0.1", _DESTE),
    ("mini-pc:11434", _SO_NOME), ("100.64.0.10:11434", _SO_NOME),
    ("[fd7a:115c:a1e0::1]:11434", _SO_NOME), ("http://mini-pc", _SO_NOME),
    ("mini-pc/api", _SO_NOME), ("eu@mini-pc", _SO_NOME), ("mini pc", _SO_NOME),
    ("1681915914", "formato com pontos"),                     # 100.64.0.10 em decimal
    ("0x6440000a", "formato com pontos"),
    ("fe80::1%eth0", "zona do IPv6"), ("fd7a:115c:a1e0::1%3", "zona do IPv6"),
    ("mini_pc", "nome de host inválido"),
    ("", "informe o ID na Tailscale"),
    # Nome com ponto fora da MagicDNS: rede de casa, internet ou um IP embutido no nome.
    ("nas.lan", _FORA), ("impressora.local", _FORA), ("exemplo.com", _FORA),
    ("192.168.1.10.nip.io", _FORA), ("10.0.0.5.sslip.io", _FORA), ("mini-pc.ts.net.exemplo.com", _FORA),
    # Nome curto: com a Tailscale desligada, pode ser achado pela rede de casa.
    ("gpu-lab", "use o IP 100.x.y.z ou o nome completo"), ("PC-DA-SALA.", "rede de casa"),
    # Nome terminado em .ts.net, mas sem o dispositivo ou sem a tailnet.
    ("tail9999.ts.net", "esse nome está incompleto"), ("gpu-lab.ts.net", "esse nome está incompleto"),
])
def test_endereco_recusado_responde_400_sem_repetir_o_valor(cliente, endereco, trecho):
    r = _salvar(cliente, [_disp(endereco)])
    assert r.status_code == 400, r.text
    detalhe = r.json()["detail"]
    assert detalhe.startswith("Dispositivo 1: ") and trecho in detalhe, detalhe
    if endereco:
        assert endereco not in detalhe
    assert not cl.caminho().exists()


@pytest.mark.parametrize("este, remoto", [
    ("pc-do-grupo.tail1234.ts.net", "pc-do-grupo.tail1234.ts.net"),
    ("pc-do-grupo.tail1234.ts.net", "PC-do-Grupo.Tail1234.TS.net."),  # o mesmo nome, escrito de outro jeito
    ("100.64.0.5", "::ffff:100.64.0.5"),
    ("fd7a:115c:a1e0::5", "[FD7A:115C:A1E0:0:0:0:0:5]"),
])
def test_remoto_nao_pode_ser_este_dispositivo(cliente, este, remoto):
    r = _salvar(cliente, [_disp("100.64.0.9"), _disp(remoto, porta=11500)], este=este)
    assert r.status_code == 400
    assert r.json()["detail"] == "Dispositivo 2: é este mesmo dispositivo. Para ele, use o host local."
    assert not cl.caminho().exists()


def test_item_antigo_com_nome_curto_tambem_e_comparado_com_este_dispositivo(cliente):
    """Um host salvo pela rota antiga com o nome curto (antes da regra do nome
    completo) é o mesmo dispositivo que o nome completo dele."""
    cliente.post("/api/conexoes/hosts", json={"url": "http://pc-do-grupo:11434", "usar": False})
    antigo = _da_interface(cliente.get("/api/conexoes").json())[0]
    antes = cl.caminho().read_bytes()
    r = _salvar(cliente, [_de_volta(antigo)], este="PC-do-Grupo.tail1234.ts.net")
    assert r.status_code == 400
    assert r.json()["detail"] == "Dispositivo 1: é este mesmo dispositivo. Para ele, use o host local."
    assert cl.caminho().read_bytes() == antes


_LOOPBACK_NO_ESTE = ("Informe o ID que a Tailscale mostra para este dispositivo: o IP 100.x.y.z "
                     "ou o nome completo, terminado em .ts.net.")
# O campo "Este dispositivo" não tem porta ao lado: a mensagem não pode citar uma.
_SO_NOME_NO_ESTE = "Coloque só o nome ou o IP deste dispositivo, sem http:// e sem porta."


@pytest.mark.parametrize("este, mensagem", [
    ("", "Informe o ID deste dispositivo na Tailscale."),
    ("   ", "Informe o ID deste dispositivo na Tailscale."),
    ("localhost", _LOOPBACK_NO_ESTE),
    ("127.0.0.1", _LOOPBACK_NO_ESTE),
    ("192.168.1.10", "Esse IP não é da Tailscale. Use o IP 100.x.y.z que a Tailscale mostra "
                     "para o dispositivo, ou o nome completo dele, terminado em .ts.net."),
    ("nas.lan", "Esse nome não é da Tailscale. Use o nome completo terminado em .ts.net (como "
                "mini-pc.tail1234.ts.net) ou o IP 100.x.y.z."),
    # A mesma regra das linhas: só o IP ou o nome completo.
    ("pc-do-grupo", _CURTO),
    ("PC-do-Grupo.", _CURTO),
    ("tail1234.ts.net", _INCOMPLETO),
    ("pc-do-grupo.ts.net", _INCOMPLETO),
    ("pc-do-grupo:11434", _SO_NOME_NO_ESTE),
    ("http://pc-do-grupo", _SO_NOME_NO_ESTE),
    ("[fd7a:115c:a1e0::1]:11434", _SO_NOME_NO_ESTE),
])
def test_este_dispositivo_e_obrigatorio_e_validado(cliente, este, mensagem):
    r = _salvar(cliente, [_disp("100.64.0.10")], ativo=0, este=este)
    assert r.status_code == 400 and r.json()["detail"] == mensagem
    assert not cl.caminho().exists()


def test_endereco_repetido_e_recusado(cliente):
    for dispositivos in (
        [_disp("100.64.0.10"), _disp("100.64.0.10", porta=11434)],
        [_disp("mini-pc.tail1234.ts.net"), _disp("Mini-PC.Tail1234.TS.NET.")],  # o mesmo nome, outro jeito
        [_disp("fd7a:115c:a1e0::1"), _disp("[fd7a:115c:a1e0:0::1]")],
    ):
        r = _salvar(cliente, dispositivos)
        assert r.status_code == 400
        assert r.json()["detail"] == "Dispositivo 2: esse endereço já está na lista."
    assert not cl.caminho().exists()
    # O mesmo dispositivo em outra porta é outro Ollama.
    r = _salvar(cliente, [_disp("mini-pc.tail1234.ts.net"), _disp("mini-pc.tail1234.ts.net", porta=11500)])
    assert r.status_code == 200 and len(_da_interface(r.json())) == 2


@pytest.mark.parametrize("porta", [0, 70000, -1, True, "abc"])
def test_porta_fora_da_faixa_responde_422(cliente, porta):
    assert _salvar(cliente, [_disp("100.64.0.10", porta=porta)]).status_code == 422
    assert not cl.caminho().exists()


def test_limite_de_50_dispositivos(cliente):
    dispositivos = [_disp(f"100.64.0.{i}") for i in range(1, 52)]
    assert _salvar(cliente, dispositivos).status_code == 422
    assert not cl.caminho().exists()
    # Sem passar pela rota, o serviço aplica a mesma regra.
    with pytest.raises(cl.ValorInvalido, match="até 50 dispositivos"):
        conexoes.salvar_tailscale(ESTE, dispositivos, None)
    with pytest.raises(cl.ValorInvalido, match=r"^Dispositivo 1: use uma porta de 1 a 65535\.$"):
        conexoes.salvar_tailscale(ESTE, [_disp("100.64.0.10", porta=0)], None)
    # 50 cabem, e os nomes automáticos saem de uma vez (o DNS reverso roda em paralelo).
    r = _salvar(cliente, dispositivos[:50], ativo=49)
    assert r.status_code == 200, r.text
    itens = _da_interface(r.json())
    assert len(itens) == 50 and itens[49]["em_uso"] and all(h["nome"] == "Host remoto" for h in itens)


@pytest.mark.parametrize("item_id", ["h_ffffffff", "env", "nenhum", "k_0000abcd", "h_123", "", "H_0000ABCD"])
def test_id_que_nao_e_de_item_salvo_responde_404(cliente, item_id):
    r = _salvar(cliente, [_disp("100.64.0.10", id_=item_id)])
    assert r.status_code == 404 and r.json()["detail"] == "Item não encontrado."
    assert not cl.caminho().exists()


def test_id_desconhecido_tambem_e_recusado_no_servico():
    for item_id in ("h_ffffffff", "env", "nenhum"):
        with pytest.raises(conexoes.NaoEncontrado):
            conexoes.salvar_tailscale(ESTE, [_disp("100.64.0.10", id_=item_id)], None)
    assert not cl.caminho().exists()


def test_o_mesmo_item_em_duas_linhas_e_recusado(cliente):
    a = _da_interface(_salvar(cliente, [_disp("100.64.0.10")]).json())[0]
    r = _salvar(cliente, [_de_volta(a), _de_volta(a, endereco="100.64.0.11")])
    assert r.status_code == 400
    assert r.json()["detail"] == "Dispositivo 2: esse item já aparece em outra linha."


@pytest.mark.parametrize("ativo, quantos", [(0, 0), (1, 1), (5, 2)])
def test_ativo_fora_da_lista_responde_400(cliente, ativo, quantos):
    dispositivos = [_disp(f"100.64.0.{10 + i}") for i in range(quantos)]
    r = _salvar(cliente, dispositivos, ativo=ativo)
    assert r.status_code == 400 and r.json()["detail"] == "Escolha qual dispositivo usar."
    assert not cl.caminho().exists()


@pytest.mark.parametrize("ativo", [-1, True])
def test_ativo_que_nao_e_posicao_responde_422(cliente, ativo):
    assert _salvar(cliente, [_disp("100.64.0.10")], ativo=ativo).status_code == 422


def test_lista_de_dispositivos_e_obrigatoria(cliente):
    """É a lista completa e o que não vier é apagado: sem ela, nada muda."""
    _salvar(cliente, [_disp("100.64.0.10")], ativo=0)
    assert cliente.put(ROTA, json={"este_dispositivo": ESTE}).status_code == 422
    assert len(cl.ler()["hosts_remotos"]) == 1


# ---------------------------------------------------------------- o que fica em uso

@pytest.mark.parametrize("corpo_extra", [{"ativo": None}, {}])
def test_sem_dispositivo_em_uso_a_analise_fica_no_host_local(cliente, corpo_extra):
    """"Host local (padrão)": os dispositivos ficam salvos e nenhum é usado, nem o do .env."""
    corpo = {"este_dispositivo": ESTE, "dispositivos": [_disp("100.64.0.10"), _disp("mini-pc.tail1234.ts.net")],
             **corpo_extra}
    r = cliente.put(ROTA, json=corpo)
    assert r.status_code == 200, r.text
    e = r.json()
    assert cl.ler()["host_remoto_ativo"] == "nenhum"
    assert e["host_remoto_em_uso"] == {"id": "nenhum", "url": "", "nome": ""}
    assert len(_da_interface(e)) == 2 and len(_do_env(e)) == 1
    assert not any(h["em_uso"] for h in e["hosts_remotos"])
    for modulo in MODULOS_QUE_COPIAM:
        assert modulo.OLLAMA_REMOTO_URL == "", modulo.__name__


def test_dispositivo_escolhido_vale_na_hora_em_todos_os_modulos(cliente):
    e = _salvar(cliente, [_disp("100.64.0.10", "GPU do lab"), _disp("mini-pc.tail1234.ts.net", "Mini PC", 11500)],
                ativo=1).json()
    a, b = _da_interface(e)
    url = "http://mini-pc.tail1234.ts.net:11500"
    assert b["em_uso"] and b["usado_em"] and not a["em_uso"] and a["usado_em"] == ""
    assert e["host_remoto_em_uso"] == {"id": b["id"], "url": url, "nome": "Mini PC"}
    for modulo in MODULOS_QUE_COPIAM:
        assert modulo.OLLAMA_REMOTO_URL == url, modulo.__name__
    assert config.NOME_HOST_REMOTO == "Mini PC" and dt.rotulo_host(url) == "Mini PC"
    assert cl.ler()["host_remoto_ativo"] == b["id"]

    e = _salvar(cliente, [_de_volta(a), _de_volta(b)], ativo=0).json()
    assert e["host_remoto_em_uso"]["id"] == a["id"]
    for modulo in MODULOS_QUE_COPIAM:
        assert modulo.OLLAMA_REMOTO_URL == "http://100.64.0.10:11434", modulo.__name__
    assert config.NOME_HOST_REMOTO == "GPU do lab"


# ---------------------------------------------------------------- a lista completa

def test_item_fora_da_lista_e_apagado_e_o_do_env_fica_intacto(cliente, monkeypatch):
    e = _salvar(cliente, [_disp("100.64.0.10", "A"), _disp("100.64.0.11", "B")], ativo=1).json()
    a, b = _da_interface(e)
    env_antes = _do_env(e)
    assert len(env_antes) == 1 and env_antes[0]["url"] == config.VALORES_DO_ENV["OLLAMA_REMOTO_URL"]

    monkeypatch.setattr(cl, "agora_iso", lambda: "2030-01-02T03:04:05-03:00")
    e = _salvar(cliente, [_de_volta(a), _disp("mini-pc.tail1234.ts.net", "C")], ativo=0).json()
    mantido, novo = _da_interface(e)
    assert (mantido["nome"], novo["nome"]) == ("A", "C")
    # Item igual mantém id e datas; o em uso ganha usado_em.
    assert (mantido["id"], mantido["criado_em"], mantido["atualizado_em"]) == (
        a["id"], a["criado_em"], a["atualizado_em"])
    assert mantido["usado_em"] == "2030-01-02T03:04:05-03:00"
    assert novo["id"] not in (a["id"], b["id"]) and novo["id"].startswith("h_")
    assert novo["criado_em"] == novo["atualizado_em"] == "2030-01-02T03:04:05-03:00"
    assert novo["usado_em"] == ""
    assert b["id"] not in cl.caminho().read_text(encoding="utf-8")
    assert _do_env(e) == env_antes

    # Mudar o endereço é uma alteração: atualizado_em muda; id e criado_em ficam.
    monkeypatch.setattr(cl, "agora_iso", lambda: "2031-01-02T03:04:05-03:00")
    e = _salvar(cliente, [_de_volta(mantido, endereco="100.64.0.12"), _de_volta(novo)]).json()
    alterado, igual = _da_interface(e)
    assert (alterado["id"], alterado["url"], alterado["criado_em"], alterado["atualizado_em"]) == (
        a["id"], "http://100.64.0.12:11434", a["criado_em"], "2031-01-02T03:04:05-03:00")
    assert igual["atualizado_em"] == "2030-01-02T03:04:05-03:00"

    # Lista vazia: todos os da interface saem; o do .env continua listado.
    e = _salvar(cliente, []).json()
    assert _da_interface(e) == [] and cl.ler()["hosts_remotos"] == []
    assert [h["url"] for h in _do_env(e)] == [env_antes[0]["url"]]


def test_nome_vazio_ganha_nome_automatico(cliente, monkeypatch):
    monkeypatch.setattr(cl.socket, "gethostbyaddr", lambda ip: ("estacao-gpu.tail1234.ts.net", [], [ip]))
    e = _salvar(cliente, [_disp("100.64.0.10"), _disp("mini-pc.tail1234.ts.net", "  "),
                          _disp("100.64.0.11", "Meu PC")]).json()
    a, b, c = _da_interface(e)
    assert (a["nome"], a["nome_automatico"]) == ("estacao-gpu", True)   # DNS reverso da MagicDNS
    assert (b["nome"], b["nome_automatico"]) == ("mini-pc", True)       # primeiro rótulo do nome
    assert (c["nome"], c["nome_automatico"]) == ("Meu PC", False)

    # A janela devolve o nome que mostrou. Endereço igual: o automático fica, sem
    # nova consulta. Endereço novo: o automático é refeito. Nome apagado: volta a
    # ser automático.
    monkeypatch.setattr(cl.socket, "gethostbyaddr", lambda ip: ("outro-nome.tail1234.ts.net", [], [ip]))
    monkeypatch.setattr(cl, "agora_iso", lambda: "2030-01-02T03:04:05-03:00")
    e = _salvar(cliente, [_de_volta(a), _de_volta(b, endereco="gpu-2.tail1234.ts.net"),
                          _de_volta(c, nome="")]).json()
    a2, b2, c2 = _da_interface(e)
    assert (a2["nome"], a2["nome_automatico"], a2["atualizado_em"]) == ("estacao-gpu", True, a["atualizado_em"])
    assert (b2["nome"], b2["nome_automatico"]) == ("gpu-2", True)
    assert (c2["nome"], c2["nome_automatico"]) == ("outro-nome", True)


def test_host_salvo_antes_da_janela_nao_trava_a_gravacao(cliente):
    """Um host salvo por URL (rede de casa, https) volta da janela sem mudança e
    fica como estava. Mudar o endereço dele exige um ID da Tailscale."""
    cliente.post("/api/conexoes/hosts", json={"url": "https://192.168.0.5:8443", "nome": "Servidor antigo"})
    antigo = _da_interface(cliente.get("/api/conexoes").json())[0]
    assert (antigo["endereco"], antigo["porta"]) == ("192.168.0.5", 8443)
    r = _salvar(cliente, [_de_volta(antigo), _disp("100.64.0.10")], ativo=1)
    assert r.status_code == 200, r.text
    mantido = _da_interface(r.json())[0]
    assert (mantido["id"], mantido["url"], mantido["nome"], mantido["criado_em"]) == (
        antigo["id"], "https://192.168.0.5:8443", "Servidor antigo", antigo["criado_em"])
    r = _salvar(cliente, [_de_volta(mantido, endereco="192.168.0.6")])
    assert r.status_code == 400 and r.json()["detail"].startswith("Dispositivo 1: esse IP não é da Tailscale.")


@pytest.mark.parametrize("url_antiga, trecho", [
    ("http://192.168.0.5:11434", "esse IP não é da Tailscale."),
    ("https://ollama.exemplo.com:8443", "esse nome não é da Tailscale."),
    ("http://localhost:11500", "esse é o endereço deste computador"),
    ("http://mini-pc:11434", "use o IP 100.x.y.z ou o nome completo"),    # nome curto
    ("http://tail1234.ts.net:11434", "esse nome está incompleto."),
])
def test_janela_nao_poe_em_uso_um_host_antigo_fora_da_tailscale(cliente, url_antiga, trecho):
    """O item salvo antes da janela continua na lista, mas marcá-lo em "Usar" faria
    o código sair por fora da Tailscale: a janela recusa e nada é gravado."""
    cliente.post("/api/conexoes/hosts", json={"url": url_antiga, "usar": False})
    antigo = _da_interface(cliente.get("/api/conexoes").json())[0]
    antes = cl.caminho().read_bytes()
    r = _salvar(cliente, [_disp("100.64.0.10"), _de_volta(antigo)], ativo=1)
    assert r.status_code == 400, r.text
    assert r.json()["detail"].startswith(f"Dispositivo 2: {trecho}")
    assert cl.caminho().read_bytes() == antes
    assert config.OLLAMA_REMOTO_URL == config.VALORES_DO_ENV["OLLAMA_REMOTO_URL"]


def test_item_antigo_com_nome_curto_fica_salvo_mas_nao_entra_em_uso(cliente, monkeypatch):
    """Um host salvo antes da regra, com o nome curto, volta da janela sem
    mudança e fica como estava. Em uso, não, nem pela janela nem pelo "Usar"
    do painel, mesmo que agora o nome aponte para a Tailscale: a cada análise
    ele seria resolvido de novo, e com a Tailscale desligada poderia sair pela
    rede de casa."""
    monkeypatch.setattr(conexoes, "_resolver", _resolvedor({"mini-pc": ["100.64.0.10"]}))
    cliente.post("/api/conexoes/hosts", json={"url": "http://mini-pc:11434", "usar": False})
    antigo = _da_interface(cliente.get("/api/conexoes").json())[0]
    r = _salvar(cliente, [_de_volta(antigo), _disp("100.64.0.20")], ativo=1)
    assert r.status_code == 200, r.text
    mantido, outro = _da_interface(r.json())
    assert (mantido["id"], mantido["url"]) == (antigo["id"], "http://mini-pc:11434")
    antes = cl.caminho().read_bytes()
    r = _salvar(cliente, [_de_volta(mantido), _de_volta(outro)], ativo=0)
    assert r.status_code == 400 and r.json()["detail"] == _na_linha(1, _CURTO)
    r = cliente.post(f"/api/conexoes/hosts/{mantido['id']}/usar")
    assert r.status_code == 400 and r.json()["detail"] == _CURTO
    # O nome completo do mesmo dispositivo, na mesma porta, é repetido.
    r = _salvar(cliente, [_de_volta(mantido), _disp("Mini-PC.tail1234.ts.net")])
    assert r.status_code == 400 and r.json()["detail"] == "Dispositivo 2: esse endereço já está na lista."
    assert cl.caminho().read_bytes() == antes
    assert config.OLLAMA_REMOTO_URL == "http://100.64.0.20:11434"


@pytest.mark.parametrize("url_local, remoto", [
    ("http://100.64.0.5:11434", "100.64.0.5"),
    ("http://mini-pc:11434", "mini-pc.tail1234.ts.net"),          # nome curto (do .env) x completo
    ("http://mini-pc.tail1234.ts.net:11434", "MINI-PC.Tail1234.TS.NET."),
    ("http://[::ffff:100.64.0.5]:11434", "100.64.0.5"),           # IPv4 mapeado em IPv6
    ("http://[fd7a:115c:a1e0:0:0::5]:11434", "fd7a:115c:a1e0::5"),  # IPv6 com e sem zeros
])
def test_host_local_do_env_num_dispositivo_da_tailscale_e_ignorado(cliente, monkeypatch, url_local, remoto):
    """O host local é sempre este computador: um OLLAMA_LOCAL_URL do .env que
    aponte para um dispositivo da Tailscale não entra em uso. O dispositivo
    pode ser salvo e usado como host remoto, e o host local fica no padrão."""
    monkeypatch.setattr(config, "VALORES_DO_ENV", {**config.VALORES_DO_ENV, "OLLAMA_LOCAL_URL": url_local})
    # O padrão (a porta do Ollama desta máquina) entra em uso no processo dos
    # testes: aqui ele vai para uma porta morta, como os outros hosts da suíte.
    padrao = "http://127.0.0.1:29"
    monkeypatch.setattr(cl, "URL_HOST_LOCAL_PADRAO", padrao)
    r = _salvar(cliente, [_disp(remoto)], ativo=0)
    assert r.status_code == 200, r.text
    item = _da_interface(r.json())[0]
    assert r.json()["host_local"]["url"] == padrao
    assert "foi ignorado" in r.json()["host_local"]["aviso"]
    for modulo in MODULOS_QUE_COPIAM:
        assert (modulo.OLLAMA_REMOTO_URL, modulo.OLLAMA_LOCAL_URL) == (item["url"], padrao), modulo.__name__


def test_dispositivo_em_uso_nunca_e_o_host_local(cliente, monkeypatch):
    """Nenhum caminho deixa o host remoto em uso igual ao local: a janela, o
    "Usar" do painel e a troca do host local conferem a regra."""
    a, b = _da_interface(_salvar(cliente, [_disp("100.64.0.10"), _disp("100.64.0.5")], ativo=0).json())
    local = config.VALORES_DO_ENV["OLLAMA_LOCAL_URL"]
    # O host local é sempre este computador: o endereço de um dispositivo, em
    # uso ou não, nem chega às outras regras.
    for url in ("100.64.0.5:11434", "http://[::ffff:100.64.0.10]:11434"):
        r = cliente.put("/api/conexoes/host-local", json={"url": url})
        assert r.status_code == 400 and r.json()["detail"].startswith("O host local precisa ser este computador")
    assert config.OLLAMA_LOCAL_URL == local

    # Um arquivo de antes da regra, com o host local igual a B: o endereço é
    # ignorado (o host local continua neste computador), e B pode entrar em uso
    # pela janela e pelo "Usar" do painel.
    dados = cl.ler()
    dados["host_local"] = {"url": "http://100.64.0.5:11434"}
    cl.gravar(dados)
    r = _salvar(cliente, [_de_volta(a), _de_volta(b)], ativo=1)
    assert r.status_code == 200, r.text
    assert "configuracao_local.json" in r.json()["host_local"]["aviso"]
    assert (config.OLLAMA_REMOTO_URL, config.OLLAMA_LOCAL_URL) == ("http://100.64.0.5:11434", local)
    assert cliente.post(f"/api/conexoes/hosts/{a['id']}/usar").status_code == 200
    assert cliente.post(f"/api/conexoes/hosts/{b['id']}/usar").status_code == 200
    assert (config.OLLAMA_REMOTO_URL, config.OLLAMA_LOCAL_URL) == ("http://100.64.0.5:11434", local)

    # O host do .env também não entra em uso igual ao local.
    monkeypatch.setattr(config, "VALORES_DO_ENV", {**config.VALORES_DO_ENV, "OLLAMA_REMOTO_URL": local})
    r = cliente.post("/api/conexoes/hosts/env/usar")
    assert r.status_code == 400 and "host local" in r.json()["detail"]
    assert config.OLLAMA_REMOTO_URL == "http://100.64.0.5:11434"


_VOLTA_AO_REMOTO = ("O host local do .env (ou o padrão, quando o .env não define um) é o host remoto em "
                    "uso. Deixe de usar o host remoto antes de voltar a ele.")


@pytest.mark.parametrize("corpo", [{"restaurar": True}, {"url": "", "nome": "Meu PC"}, {"url": "   "}],
                         ids=["restaurar", "endereco-vazio", "endereco-so-espacos"])
def test_voltar_ao_host_local_do_env_nao_o_iguala_ao_remoto_em_uso(cliente, corpo):
    """O host local é sempre este computador, mas um host remoto salvo pela
    rota antiga, por URL, pode ser outra porta dele, igual ao host local do
    .env. "Restaurar padrão", ou salvar com o endereço apagado, voltaria a esse
    endereço: a análise ficaria com o mesmo Ollama duas vezes, sem reserva de
    verdade."""
    do_env = config.VALORES_DO_ENV["OLLAMA_LOCAL_URL"]          # http://127.0.0.1:19, do hermetic_test_env
    assert cliente.put("/api/conexoes/host-local", json={"url": "127.0.0.1:11500"}).status_code == 200
    assert cliente.post("/api/conexoes/hosts", json={"url": do_env}).status_code == 200   # fica em uso
    antes = cl.caminho().read_bytes()
    r = cliente.put("/api/conexoes/host-local", json=corpo)
    assert r.status_code == 400 and r.json()["detail"] == _VOLTA_AO_REMOTO
    assert cl.caminho().read_bytes() == antes
    assert (config.OLLAMA_REMOTO_URL, config.OLLAMA_LOCAL_URL) == (do_env, "http://127.0.0.1:11500")
    # Com "Host local (padrão)", o host remoto sai de uso, e aí dá para voltar.
    assert cliente.post("/api/conexoes/hosts/nenhum/usar").status_code == 200
    r = cliente.put("/api/conexoes/host-local", json=corpo)
    assert r.status_code == 200, r.text
    assert (config.OLLAMA_REMOTO_URL, config.OLLAMA_LOCAL_URL) == ("", do_env)


@pytest.mark.parametrize("url_antiga, mensagem", [
    ("http://192.168.0.5:11434", "Esse IP não é da Tailscale."),
    ("https://ollama.exemplo.com:8443", "Esse nome não é da Tailscale."),
    ("http://localhost:11500", "Esse é o endereço deste computador"),
    ("http://mini-pc:11434", _CURTO),
    ("http://tail1234.ts.net:11434", _INCOMPLETO),
])
def test_usar_do_painel_so_poe_em_uso_um_endereco_da_tailscale(cliente, url_antiga, mensagem):
    """O "Usar" do painel não passa pela janela, e segue as mesmas regras dela."""
    antigo = cliente.post("/api/conexoes/hosts", json={"url": url_antiga, "usar": False}).json()
    antigo = _da_interface(antigo)[0]
    antes = cl.caminho().read_bytes()
    r = cliente.post(f"/api/conexoes/hosts/{antigo['id']}/usar")
    assert r.status_code == 400 and r.json()["detail"].startswith(mensagem), r.text
    assert cl.caminho().read_bytes() == antes
    assert config.OLLAMA_REMOTO_URL == config.VALORES_DO_ENV["OLLAMA_REMOTO_URL"]


def test_usar_do_painel_confere_os_ips_do_nome(cliente, monkeypatch):
    nome = "nas.tail1234.ts.net"
    item = _da_interface(_salvar(cliente, [_disp(nome)]).json())[0]
    monkeypatch.setattr(conexoes, "_resolver", _resolvedor({nome: ["192.168.1.10"]}))
    r = cliente.post(f"/api/conexoes/hosts/{item['id']}/usar")
    assert r.status_code == 400 and r.json()["detail"].startswith("Esse nome aponta para um IP fora da Tailscale.")
    monkeypatch.setattr(conexoes, "_resolver", _resolvedor({nome: ["100.64.0.30"]}))
    assert cliente.post(f"/api/conexoes/hosts/{item['id']}/usar").status_code == 200
    assert config.OLLAMA_REMOTO_URL == "http://nas.tail1234.ts.net:11434"


@pytest.mark.parametrize("este, url", [
    ("100.64.0.7", "100.64.0.7"),
    ("100.64.0.7", "http://100.64.0.7:11500"),                     # em qualquer porta
    ("100.64.0.7", "http://[::ffff:100.64.0.7]:11434"),
    ("pc-do-grupo.tail1234.ts.net", "http://PC-do-Grupo.tail1234.ts.net:11500"),
])
def test_usar_do_painel_recusa_este_dispositivo(cliente, monkeypatch, este, url):
    """Um item igual a "Este dispositivo" (salvo pela rota antiga, que não passa
    pela janela) não entra em uso pelo "Usar" do painel: o host remoto seria
    este mesmo computador, e a análise ficaria sem reserva."""
    consultas = []
    monkeypatch.setattr(conexoes, "_resolver", _resolvedor({}, consultas))
    assert _salvar(cliente, [], este=este).status_code == 200
    item = _da_interface(cliente.post("/api/conexoes/hosts", json={"url": url, "usar": False}).json())[0]
    antes = cl.caminho().read_bytes()
    r = cliente.post(f"/api/conexoes/hosts/{item['id']}/usar")
    assert r.status_code == 400
    assert r.json()["detail"] == "É este mesmo dispositivo. Para ele, use o host local."
    assert cl.caminho().read_bytes() == antes and config.OLLAMA_REMOTO_URL == ""
    assert consultas == []  # recusado antes da consulta ao DNS


# ---------------------------------------------------------------- nome resolvido ao salvar

def _resolvedor(mapa, consultas=None):
    """_resolver simulado: IPs de cada nome (ausente = não resolve)."""
    def _resolver(host):
        if consultas is not None:
            consultas.append(host)
        return _ips(*mapa[host]) if host in mapa else []
    return _resolver


@pytest.mark.parametrize("ips", [
    ["192.168.1.10"],                          # um DNS que responde por .ts.net fora da Tailscale
    ["100.64.0.10", "192.168.1.10"],           # basta um IP de fora
    ["fe80::1"],
])
def test_nome_que_aponta_para_fora_da_tailscale_e_recusado(cliente, monkeypatch, ips):
    monkeypatch.setattr(conexoes, "_resolver", _resolvedor({"nas.tail1234.ts.net": ips}))
    r = _salvar(cliente, [_disp("100.64.0.20"), _disp("nas.tail1234.ts.net")], ativo=0)
    assert r.status_code == 400
    assert r.json()["detail"] == ("Dispositivo 2: esse nome aponta para um IP fora da Tailscale. Confira "
                                  "se a Tailscale está ligada, ou use o IP 100.x.y.z que ela mostra para "
                                  "o dispositivo.")
    assert not cl.caminho().exists()


def test_nome_que_aponta_para_a_tailscale_ou_nao_resolve_e_aceito(cliente, monkeypatch):
    consultas = []
    monkeypatch.setattr(conexoes, "_resolver", _resolvedor(
        {"mini-pc.tail1234.ts.net": ["100.64.0.10", "fd7a:115c:a1e0::a"], "gpu.tail1234.ts.net": ["100.64.0.11"]},
        consultas))
    r = _salvar(cliente, [_disp("mini-pc.tail1234.ts.net"), _disp("gpu.tail1234.ts.net"),
                          _disp("desligado.tail1234.ts.net"), _disp("100.64.0.12")], ativo=0)
    assert r.status_code == 200, r.text
    # Só os nomes são consultados; um IP não precisa de DNS.
    assert sorted(consultas) == ["desligado.tail1234.ts.net", "gpu.tail1234.ts.net", "mini-pc.tail1234.ts.net"]


def test_so_o_nome_novo_alterado_ou_em_uso_e_consultado(cliente, monkeypatch):
    """Um item mantido que não vai para uso fica como estava, sem consulta: o DNS
    lento de um dispositivo desligado não atrasa salvar os outros."""
    a, b = _da_interface(_salvar(cliente, [_disp("mini-pc.tail1234.ts.net"), _disp("gpu-lab.tail1234.ts.net")],
                                 ativo=0).json())
    consultas = []
    monkeypatch.setattr(conexoes, "_resolver", _resolvedor({}, consultas))
    assert _salvar(cliente, [_de_volta(a), _de_volta(b)], ativo=0).status_code == 200
    assert consultas == ["mini-pc.tail1234.ts.net"]
    consultas.clear()
    assert _salvar(cliente, [_de_volta(a), _de_volta(b, endereco="gpu-2.tail1234.ts.net")],
                   ativo=None).status_code == 200
    assert consultas == ["gpu-2.tail1234.ts.net"]
    # Em uso, o item mantido também é conferido.
    monkeypatch.setattr(conexoes, "_resolver", _resolvedor({"mini-pc.tail1234.ts.net": ["192.168.1.10"]}))
    r = _salvar(cliente, [_de_volta(a), _de_volta(b, endereco="gpu-2.tail1234.ts.net")], ativo=0)
    assert r.status_code == 400 and r.json()["detail"].startswith("Dispositivo 1: esse nome aponta para um IP fora")


# ---------------------------------------------------------------- outra aba

def test_dispositivo_salvo_em_outra_aba_nao_e_apagado(cliente):
    """A janela manda os ids que carregou: só eles podem ser apagados. Um
    dispositivo salvo depois, em outra aba, fica na lista."""
    x = _da_interface(_salvar(cliente, [_disp("100.64.0.10", "X")], ativo=0).json())[0]
    carregados = [x["id"]]                                   # a aba A abre a janela com [X]
    e = _salvar(cliente, [_de_volta(x), _disp("100.64.0.11", "Y")], ativo=1).json()   # a aba B
    y = _da_interface(e)[1]

    r = _salvar(cliente, [_de_volta(x, nome="X renomeado")], ativo=0, carregados=carregados)
    assert r.status_code == 200, r.text
    assert [(h["id"], h["nome"]) for h in _da_interface(r.json())] == [(x["id"], "X renomeado"), (y["id"], "Y")]
    assert r.json()["host_remoto_em_uso"]["id"] == x["id"]   # a escolha da aba A vale

    # Um dispositivo novo igual ao que a outra aba salvou é recusado.
    r = _salvar(cliente, [_de_volta(x), _disp("100.64.0.11")], ativo=0, carregados=carregados)
    assert r.status_code == 400
    assert r.json()["detail"] == ("Dispositivo 2: esse endereço foi salvo em outra aba ou janela. Feche "
                                  "esta janela e abra de novo para ver a lista atual.")

    # Removido na janela: X sai; Y, que ela não carregou, fica.
    r = _salvar(cliente, [], carregados=carregados)
    assert [h["id"] for h in _da_interface(r.json())] == [y["id"]]
    assert r.json()["host_remoto_em_uso"]["id"] == "nenhum"


_ESTE_EM_OUTRA_ABA = ("Um dispositivo salvo em outra aba ou janela tem o ID deste dispositivo. Feche "
                      "esta janela e abra de novo para ver a lista atual.")


def test_dispositivo_de_outra_aba_igual_a_este_dispositivo_e_recusado(cliente):
    """A janela A abriu com [X]; depois, a aba B salvou Y. A janela A não grava
    "Este dispositivo" igual a Y: Y continuaria salvo (ela não o carregou), e o
    "Usar" do painel poria este computador em uso como host remoto."""
    x = _da_interface(_salvar(cliente, [_disp("100.64.0.10", "X")], ativo=0).json())[0]
    carregados = [x["id"]]                                                       # a janela A abre com [X]
    _salvar(cliente, [_de_volta(x), _disp("100.64.0.7", "Y", porta=11500)], ativo=0)  # a aba B
    antes = cl.caminho().read_bytes()
    for este in ("100.64.0.7", "::ffff:100.64.0.7"):                             # em qualquer porta
        r = _salvar(cliente, [_de_volta(x)], ativo=0, este=este, carregados=carregados)
        assert r.status_code == 400 and r.json()["detail"] == _ESTE_EM_OUTRA_ABA
    assert cl.caminho().read_bytes() == antes

    # Reaberta, a janela mostra Y, e a linha dele cai na regra de sempre.
    x, y = _da_interface(cliente.get("/api/conexoes").json())
    carregados = [x["id"], y["id"]]
    r = _salvar(cliente, [_de_volta(x), _de_volta(y)], ativo=0, este="100.64.0.7", carregados=carregados)
    assert r.status_code == 400
    assert r.json()["detail"] == "Dispositivo 2: é este mesmo dispositivo. Para ele, use o host local."
    r = _salvar(cliente, [_de_volta(x)], ativo=0, este="100.64.0.7", carregados=carregados)
    assert r.status_code == 200, r.text
    assert [h["id"] for h in _da_interface(r.json())] == [x["id"]]
    assert r.json()["tailscale"] == {"este_dispositivo": "100.64.0.7"}


def test_carregados_tem_os_mesmos_limites_da_lista(cliente):
    assert _salvar(cliente, [], carregados=["h_0000abcd"] * 51).status_code == 422
    assert _salvar(cliente, [], carregados=["h_" + "0" * 30]).status_code == 422
    # Um id que não é de item salvo é só ignorado: não há o que apagar.
    assert _salvar(cliente, [_disp("100.64.0.10")], ativo=0, carregados=["h_ffffffff", "env"]).status_code == 200


# ---------------------------------------------------------------- tudo ou nada

@pytest.mark.parametrize("terceira, status", [
    (_disp("192.168.1.10"), 400),
    (_disp("100.64.0.12", nome="x" * 61), 400),
    (_disp("Mini-PC.tail1234.ts.net."), 400),      # repete a 2ª linha
    (_disp("mini-pc"), 400),                        # nome curto
    (_disp("100.64.0.12", id_="h_ffffffff"), 404),
])
def test_linha_invalida_nao_grava_nada(cliente, terceira, status):
    _salvar(cliente, [_disp("100.64.0.10", "Primeiro")], ativo=0)
    arquivo = cl.caminho()
    antes = arquivo.read_bytes()
    r = _salvar(cliente, [_disp("100.64.0.11"), _disp("mini-pc.tail1234.ts.net"), terceira], ativo=1,
                este="outro-pc.tail1234.ts.net")
    assert r.status_code == status, r.text
    if status == 400:
        assert r.json()["detail"].startswith("Dispositivo 3: ")
    assert arquivo.read_bytes() == antes
    assert config.OLLAMA_REMOTO_URL == "http://100.64.0.10:11434"


def test_arquivo_ilegivel_responde_409_e_fica_intacto(cliente):
    arquivo = cl.caminho()
    arquivo.write_text('{"hosts_remotos": [', encoding="utf-8")
    r = _salvar(cliente, [_disp("100.64.0.10")], ativo=0)
    assert r.status_code == 409 and "Corrija ou apague" in r.json()["detail"]
    assert arquivo.read_text(encoding="utf-8") == '{"hosts_remotos": ['
    e = cliente.get("/api/conexoes").json()
    assert e["tailscale"] == {"este_dispositivo": ""} and e["hosts_remotos"] == []
    assert config.OLLAMA_REMOTO_URL == ""


# ---------------------------------------------------------------- estado da aba

def test_estado_traz_este_dispositivo_e_endereco_e_porta_de_cada_host(cliente):
    e = cliente.get("/api/conexoes").json()
    assert e["tailscale"] == {"este_dispositivo": ""}
    assert [(h["endereco"], h["porta"]) for h in _do_env(e)] == [("127.0.0.1", 9)]  # o do hermetic_test_env
    _salvar(cliente, [_disp("fd7a:115c:a1e0::a", "V6")], este="  PC-do-Grupo.Tail1234.TS.net. ")
    e = cliente.get("/api/conexoes").json()
    assert e["tailscale"] == {"este_dispositivo": "pc-do-grupo.tail1234.ts.net"}
    assert [(h["endereco"], h["porta"]) for h in e["hosts_remotos"]] == [
        ("fd7a:115c:a1e0::a", 11434), ("127.0.0.1", 9)]


@pytest.mark.parametrize("url_env, endereco, porta", [
    ("http://pc-remoto.tail1234.ts.net", "pc-remoto.tail1234.ts.net", 80),  # sem porta: a do esquema
    ("https://[FD7A:115C:A1E0::9]/", "fd7a:115c:a1e0::9", 443),
    ("http://100.64.0.9:11500", "100.64.0.9", 11500),
    ("http://[::1", "", None),                       # malformada: a aba não pode dar 500
])
def test_host_do_env_tambem_traz_endereco_e_porta(cliente, monkeypatch, url_env, endereco, porta):
    monkeypatch.setattr(config, "VALORES_DO_ENV", {**config.VALORES_DO_ENV, "OLLAMA_REMOTO_URL": url_env})
    r = cliente.get("/api/conexoes")
    assert r.status_code == 200, r.text
    assert [(h["url"], h["endereco"], h["porta"]) for h in _do_env(r.json())] == [(url_env, endereco, porta)]


def test_cadastro_salvo_vale_num_processo_novo(cliente):
    r = _salvar(cliente, [_disp("100.64.0.10", "Primeiro"), _disp("mini-pc.tail1234.ts.net", "Mini PC", 11500)],
                ativo=1, este="PC-do-Grupo.tail1234.ts.net")
    assert r.status_code == 200, r.text
    env = os.environ.copy()
    env["NEURALREPO_CONFIG_LOCAL_PATH"] = str(cl.caminho())
    codigo = ("import json; from backend import config as c; from backend import configuracao_local as cl; "
              "d = cl.ler(); print(json.dumps([c.OLLAMA_REMOTO_URL, c.NOME_HOST_REMOTO, "
              "d['tailscale_este_dispositivo'], [h['url'] for h in d['hosts_remotos']]]))")
    proc = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ_APP, env=env,
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-1500:]
    assert json.loads(proc.stdout.strip().splitlines()[-1]) == [
        "http://mini-pc.tail1234.ts.net:11500", "Mini PC", "pc-do-grupo.tail1234.ts.net",
        ["http://100.64.0.10:11434", "http://mini-pc.tail1234.ts.net:11500"]]


def test_com_admin_token_a_rota_exige_o_token(cliente, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_TOKEN", "token-forte-de-teste-0123456789")
    corpo = {"este_dispositivo": ESTE, "dispositivos": [_disp("100.66.6.6")], "ativo": 0}
    assert cliente.put(ROTA, json=corpo).status_code == 401
    assert not cl.caminho().exists() and config.OLLAMA_REMOTO_URL != "http://100.66.6.6:11434"


# ---------------------------------------------------------------- testar conexão

class _Versao:
    ok, status_code = True, 200

    def json(self):
        return {"version": "0.9.9"}


def _ips(*textos):
    return [ipaddress.ip_address(t) for t in textos]


@pytest.mark.parametrize("ips, esperado", [
    (_ips("100.64.0.10", "fd7a:115c:a1e0::a"), True),
    (_ips("100.64.0.10"), True),
    (_ips("100.64.0.10", "192.168.0.5"), False),     # basta um endereço de fora
    (_ips("8.8.8.8"), False),
])
def test_testar_diz_se_o_host_e_da_tailscale(cliente, monkeypatch, ips, esperado):
    monkeypatch.setattr(conexoes, "_resolver", lambda host: ips)
    monkeypatch.setattr(conexoes.requests, "get", lambda *a, **k: _Versao())
    r = cliente.post("/api/conexoes/testar", json={"url": "mini-pc.tail1234.ts.net"})
    assert r.status_code == 200, r.text
    corpo = r.json()
    assert corpo["na_tailscale"] is esperado and corpo["ok"] is True and corpo["versao"] == "0.9.9"
    assert set(corpo) == {"ok", "url", "versao", "erro", "nome_sugerido", "na_tailscale"}


def test_testar_sem_resolver_o_nome_nao_sabe_se_e_da_tailscale(cliente, monkeypatch):
    def _sem_rota(*a, **k):
        raise requests.ConnectionError("sem rota")

    monkeypatch.setattr(conexoes.requests, "get", _sem_rota)
    monkeypatch.setattr(conexoes, "_resolver", lambda host: [])      # nome desconhecido
    r = cliente.post("/api/conexoes/testar", json={"url": "mini-pc"}).json()
    assert r["ok"] is False and "recusou" in r["erro"] and r["na_tailscale"] is None
    monkeypatch.setattr(conexoes, "_resolver", lambda host: None)    # DNS lento
    r = cliente.post("/api/conexoes/testar", json={"url": "mini-pc"}).json()
    assert r["ok"] is False and "DNS" in r["erro"] and r["na_tailscale"] is None
