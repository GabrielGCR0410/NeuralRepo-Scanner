"""Aba Conexões: hosts Ollama remotos e chaves do OpenRouter salvos pela interface.

Cobre as rotas (/api/conexoes/*), a aplicação em tempo de execução (os módulos
que copiaram a configuração no import passam a ver o valor novo, sem reiniciar),
a permissão de nuvem refazendo o registro de provedores, a chave que nunca volta
inteira, os nomes de dispositivo no painel e no badge, e a proteção das rotas.
A janela da Tailscale (PUT /api/conexoes/tailscale) tem os testes dela em
test_conexoes_tailscale.py.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import config
from backend import configuracao_local as cl
from backend import embed_index, llm_analyzer, llm_providers
from backend.routers import system as rotas_sistema
from backend.services import conexoes
from backend.services import device_telemetry as dt

# Montadas em partes para o scanner de segredos do pre-commit não as tomar por chaves reais.
CHAVE = "sk-or-v1-" + "0123456789abcdef" * 2
CHAVE_2 = "sk-or-v1-" + "fedcba9876543210" * 2  # pragma: allowlist secret

RAIZ_APP = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def isolado(tmp_path, monkeypatch):
    """Arquivo próprio por teste e estado do processo restaurado no fim."""
    monkeypatch.setenv("NEURALREPO_CONFIG_LOCAL_PATH", str(tmp_path / "configuracao_local.json"))
    originais = {k: getattr(config, k) for k in conexoes._PROPAGADOS}
    erro_boot = config.ERRO_CONFIG_LOCAL
    allow = set(config.QUARANTINE_ALLOWED_PROVIDERS)
    registro = dict(llm_providers._PROVIDERS)
    yield tmp_path / "configuracao_local.json"
    conexoes.aplicar(originais)
    config.QUARANTINE_ALLOWED_PROVIDERS.clear()
    config.QUARANTINE_ALLOWED_PROVIDERS.update(allow)
    llm_providers._PROVIDERS.clear()
    llm_providers._PROVIDERS.update(registro)
    config.ERRO_CONFIG_LOCAL = erro_boot
    cl.limpar_nomes()


@pytest.fixture
def cliente():
    from backend.app import app
    return TestClient(app)


# ---------------------------------------------------------------- listagem

def test_estado_inicial_mostra_o_host_do_env_como_somente_leitura(cliente):
    e = cliente.get("/api/conexoes").json()
    env = [h for h in e["hosts_remotos"] if h["origem"] == "env"]
    assert len(env) == 1 and env[0]["id"] == "env" and env[0]["em_uso"]
    assert env[0]["url"] == config.VALORES_DO_ENV["OLLAMA_REMOTO_URL"]
    assert e["host_remoto_em_uso"]["id"] == "env"
    assert e["chaves_openrouter"] == [] and e["chave_em_uso"]["id"] == "nenhum"
    assert e["arquivo"] == "configuracao_local.json"


# ------------------------------------------------------------ hosts remotos

def test_adicionar_host_vale_na_hora_em_todos_os_modulos(cliente, isolado):
    r = cliente.post("/api/conexoes/hosts", json={"url": "100.64.0.10", "nome": "GPU do lab"})
    assert r.status_code == 200, r.text
    e = r.json()
    novo = e["hosts_remotos"][0]
    assert novo["nome"] == "GPU do lab" and not novo["nome_automatico"] and novo["em_uso"]
    assert novo["criado_em"] and novo["usado_em"]
    url = "http://100.64.0.10:11434"
    assert e["host_remoto_em_uso"] == {"id": novo["id"], "url": url, "nome": "GPU do lab"}
    for modulo in (config, llm_analyzer, llm_providers, embed_index, rotas_sistema):
        assert modulo.OLLAMA_REMOTO_URL == url, modulo.__name__
    assert dt.rotulo_host(url) == "GPU do lab"
    gravado = json.loads(isolado.read_text(encoding="utf-8"))
    assert gravado["host_remoto_ativo"] == novo["id"]


def test_nome_vazio_e_preenchido_pelo_sistema(cliente, monkeypatch):
    monkeypatch.setattr(cl.socket, "gethostbyaddr",
                        lambda ip: ("estacao-gpu.tail1234.ts.net", [], [ip]))
    e = cliente.post("/api/conexoes/hosts", json={"url": "http://100.64.0.11:11434"}).json()
    item = e["hosts_remotos"][0]
    assert item["nome"] == "estacao-gpu" and item["nome_automatico"]


def test_adicionar_sem_usar_mantem_o_host_em_uso(cliente):
    e = cliente.post("/api/conexoes/hosts", json={"url": "10.0.0.5", "usar": False}).json()
    assert not e["hosts_remotos"][0]["em_uso"] and e["hosts_remotos"][0]["usado_em"] == ""
    assert config.OLLAMA_REMOTO_URL == config.VALORES_DO_ENV["OLLAMA_REMOTO_URL"]


def test_editar_usar_nenhum_env_e_apagar(cliente):
    a = cliente.post("/api/conexoes/hosts", json={"url": "100.64.0.5", "nome": "A"}).json()["hosts_remotos"][0]
    b = cliente.post("/api/conexoes/hosts", json={"url": "100.64.0.6", "nome": "B"}).json()["hosts_remotos"][1]
    assert config.OLLAMA_REMOTO_URL == "http://100.64.0.6:11434"

    e = cliente.put(f"/api/conexoes/hosts/{a['id']}", json={"url": "100.64.0.7", "nome": "A2"}).json()
    editado = next(h for h in e["hosts_remotos"] if h["id"] == a["id"])
    assert editado["url"] == "http://100.64.0.7:11434" and editado["nome"] == "A2"

    cliente.post(f"/api/conexoes/hosts/{a['id']}/usar")
    assert config.OLLAMA_REMOTO_URL == "http://100.64.0.7:11434" and config.NOME_HOST_REMOTO == "A2"

    e = cliente.post("/api/conexoes/hosts/nenhum/usar").json()
    assert config.OLLAMA_REMOTO_URL == "" and llm_analyzer.OLLAMA_REMOTO_URL == ""
    assert e["host_remoto_em_uso"]["id"] == "nenhum"
    assert not any(h["em_uso"] for h in e["hosts_remotos"])

    cliente.post("/api/conexoes/hosts/env/usar")
    assert config.OLLAMA_REMOTO_URL == config.VALORES_DO_ENV["OLLAMA_REMOTO_URL"]

    cliente.post(f"/api/conexoes/hosts/{b['id']}/usar")
    e = cliente.delete(f"/api/conexoes/hosts/{b['id']}").json()
    assert [h["id"] for h in e["hosts_remotos"] if h["origem"] == "interface"] == [a["id"]]
    # Apagar o host em uso deixa a análise no host local, e não no do .env.
    assert config.OLLAMA_REMOTO_URL == "" and e["host_remoto_em_uso"]["id"] == "nenhum"


def test_apagar_o_host_em_uso_deixa_a_analise_no_host_local(cliente):
    """O .env tem um host remoto, mas o usuário não o escolheu: sem o host
    apagado, fica "nenhum" (só o host local), em todos os módulos."""
    assert config.VALORES_DO_ENV["OLLAMA_REMOTO_URL"]
    a = cliente.post("/api/conexoes/hosts", json={"url": "100.64.0.5", "nome": "A"}).json()["hosts_remotos"][0]
    b = cliente.post("/api/conexoes/hosts", json={"url": "100.64.0.6", "nome": "B"}).json()["hosts_remotos"][1]
    e = cliente.delete(f"/api/conexoes/hosts/{a['id']}").json()   # A não estava em uso: B continua
    assert e["host_remoto_em_uso"]["id"] == b["id"] and config.OLLAMA_REMOTO_URL == "http://100.64.0.6:11434"
    e = cliente.delete(f"/api/conexoes/hosts/{b['id']}").json()
    assert cl.ler()["host_remoto_ativo"] == "nenhum"
    assert e["host_remoto_em_uso"] == {"id": "nenhum", "url": "", "nome": ""}
    assert not any(h["em_uso"] for h in e["hosts_remotos"])       # nem o do .env
    for modulo in (config, llm_analyzer, llm_providers, embed_index, rotas_sistema):
        assert modulo.OLLAMA_REMOTO_URL == "", modulo.__name__


@pytest.mark.parametrize("corpo, trecho", [
    ({"url": "http://169.254.169.254"}, "link-local"),
    ({"url": "ftp://10.0.0.1"}, "http://"),
    ({"url": ""}, "Informe"),
    ({"url": "10.0.0.5", "nome": "x" * 61}, "60 caracteres"),
])
def test_entrada_invalida_responde_400_sem_ecoar(cliente, corpo, trecho):
    r = cliente.post("/api/conexoes/hosts", json=corpo)
    assert r.status_code == 400 and trecho in r.json()["detail"]


def test_endereco_repetido_e_recusado(cliente):
    cliente.post("/api/conexoes/hosts", json={"url": "10.0.0.5"})
    r = cliente.post("/api/conexoes/hosts", json={"url": "http://10.0.0.5:11434"})
    assert r.status_code == 400 and "já está na lista" in r.json()["detail"]


def test_item_do_env_nao_se_edita_nem_apaga_pela_interface(cliente):
    assert cliente.delete("/api/conexoes/hosts/env").status_code == 400
    assert cliente.put("/api/conexoes/hosts/env", json={"nome": "x"}).status_code == 400


@pytest.mark.parametrize("item_id", ["h_ffffffff", "qualquer", "h_123"])
def test_item_inexistente_responde_404(cliente, item_id):
    assert cliente.post(f"/api/conexoes/hosts/{item_id}/usar").status_code == 404
    assert cliente.delete(f"/api/conexoes/chaves/{item_id}").status_code == 404


def test_host_local_salvo_e_restaurado(cliente, monkeypatch):
    monkeypatch.setattr(cl.socket, "gethostname", lambda: "PC-DO-GRUPO")
    e = cliente.put("/api/conexoes/host-local", json={"url": "127.0.0.1:11500", "nome": ""}).json()
    assert config.OLLAMA_LOCAL_URL == "http://127.0.0.1:11500"
    assert e["host_local"]["origem"] == "interface" and e["host_local"]["nome"] == "PC-DO-GRUPO"
    cliente.put("/api/conexoes/host-local", json={"restaurar": True})
    assert config.OLLAMA_LOCAL_URL == config.VALORES_DO_ENV["OLLAMA_LOCAL_URL"]


_SO_ESTE_COMPUTADOR = ('O host local precisa ser este computador: use 127.0.0.1 ou localhost (no Docker, '
                       'host.docker.internal). Para usar o Ollama de outro dispositivo, escolha "Host remoto '
                       'pela Tailscale".')


@pytest.mark.parametrize("url", [
    "http://192.168.1.10:11434", "10.0.0.40", "http://nas.lan:11434", "https://ollama.exemplo.com",
    "100.64.0.50:11434", "http://mini-pc.tail1234.ts.net:11434", "http://[fd7a:115c:a1e0::1]:11434",
])
def test_host_local_pela_interface_e_sempre_este_computador(cliente, isolado, url):
    """Com o host local em outra máquina, o código sairia deste computador sem as
    regras da Tailscale: a rota recusa e aponta para a janela dela."""
    r = cliente.put("/api/conexoes/host-local", json={"url": url, "nome": "Outro"})
    assert r.status_code == 400 and r.json()["detail"] == _SO_ESTE_COMPUTADOR
    assert url not in r.text
    assert not isolado.exists()
    assert config.OLLAMA_LOCAL_URL == config.VALORES_DO_ENV["OLLAMA_LOCAL_URL"]


@pytest.mark.parametrize("url, esperado", [
    ("127.0.0.1:11500", "http://127.0.0.1:11500"),
    ("http://localhost:11500/", "http://localhost:11500"),
    ("http://[::1]:11500", "http://[::1]:11500"),
    ("https://app.localhost:8443", "https://app.localhost:8443"),
    ("http://host.docker.internal:11434", "http://host.docker.internal:11434"),  # o servidor no Docker
])
def test_host_local_deste_computador_e_aceito(cliente, url, esperado):
    r = cliente.put("/api/conexoes/host-local", json={"url": url})
    assert r.status_code == 200, r.text
    assert config.OLLAMA_LOCAL_URL == esperado == r.json()["host_local"]["url_salva"]


_PADRAO_LOCAL = "http://127.0.0.1:11434"
_PADRAO_MORTO = "http://127.0.0.1:29"   # no lugar do padrão, quando ele entra em uso no processo dos testes
_AVISO_ENV = ('O OLLAMA_LOCAL_URL do .env não é um endereço deste computador e foi ignorado. O host local '
              'em uso é {url}. Para usar o Ollama de outra máquina, escolha "Host remoto pela Tailscale" '
              'na aba Conexões.')
_AVISO_ARQUIVO = ('O host local salvo em configuracao_local.json não é um endereço deste computador e foi '
                  'ignorado. O host local em uso é {url}. Para usar o Ollama de outra máquina, escolha '
                  '"Host remoto pela Tailscale" na aba Conexões.')


@pytest.mark.parametrize("url_env", [
    "http://192.168.1.10:11434", "10.0.0.40:11434", "http://nas.lan:11434",          # rede de casa
    "http://100.64.0.5:11434", "http://mini-pc.tail1234.ts.net:11434",                # Tailscale: é o host remoto
    "https://ollama.exemplo.com", "http://[::1",                                      # internet e URL ilegível
])
def test_host_local_do_env_em_outra_maquina_e_ignorado(cliente, monkeypatch, url_env):
    """O host local é sempre o computador que roda a aplicação. Um
    OLLAMA_LOCAL_URL do .env que aponte para outra máquina não entra em uso:
    vale o endereço salvo na aba ou, sem ele, o padrão, e a aba avisa."""
    monkeypatch.setattr(config, "VALORES_DO_ENV", {**config.VALORES_DO_ENV, "OLLAMA_LOCAL_URL": url_env})
    monkeypatch.setattr(config, "DEFINIDOS_NO_ENV", config.DEFINIDOS_NO_ENV | {"OLLAMA_LOCAL_URL"})
    # O padrão de verdade é a porta do Ollama desta máquina. Aqui ele entra em
    # uso no processo dos testes, então vai para uma porta morta, como os
    # outros hosts da suíte; o valor real é conferido num processo novo, abaixo.
    monkeypatch.setattr(cl, "URL_HOST_LOCAL_PADRAO", _PADRAO_MORTO)
    r = cliente.put("/api/conexoes/host-local", json={"url": "127.0.0.1:11500"})
    assert r.status_code == 200 and config.OLLAMA_LOCAL_URL == "http://127.0.0.1:11500"
    local = r.json()["host_local"]
    assert (local["origem"], local["aviso"]) == ("interface", _AVISO_ENV.format(url="http://127.0.0.1:11500"))

    r = cliente.put("/api/conexoes/host-local", json={"restaurar": True})
    assert r.status_code == 200, r.text
    for modulo in (config, llm_analyzer, llm_providers, embed_index, rotas_sistema):
        assert modulo.OLLAMA_LOCAL_URL == _PADRAO_MORTO, modulo.__name__
    local = r.json()["host_local"]
    assert (local["url"], local["url_salva"], local["origem"]) == (_PADRAO_MORTO, "", "padrao")
    assert local["aviso"] == _AVISO_ENV.format(url=_PADRAO_MORTO)
    assert url_env not in r.text                                    # o aviso não repete o valor
    assert cliente.get("/api/conexoes").json()["host_local"] == local


def test_host_local_do_env_neste_computador_nao_tem_aviso(cliente):
    local = cliente.get("/api/conexoes").json()["host_local"]
    assert (local["url"], local["origem"], local["aviso"]) == ("http://127.0.0.1:19", "env", "")


def test_host_local_salvo_em_outra_maquina_e_ignorado_e_sai_do_arquivo(cliente, isolado):
    """Um arquivo de antes da regra, com o host local em outra máquina: o
    endereço não entra em uso (vale o do .env), não volta para o campo da aba e
    sai do arquivo na próxima vez que o host local é salvo."""
    isolado.write_text(json.dumps({
        "versao": 2, "hosts_remotos": [], "host_remoto_ativo": "nenhum",
        "host_local": {"url": "http://192.168.1.10:11434", "nome": "Servidor"}}), encoding="utf-8")
    env_local = config.VALORES_DO_ENV["OLLAMA_LOCAL_URL"]
    r = cliente.get("/api/conexoes")
    local = r.json()["host_local"]
    assert (local["url"], local["url_salva"], local["nome_salvo"]) == (env_local, "", "")
    assert (local["origem"], local["aviso"]) == ("env", _AVISO_ARQUIVO.format(url=env_local))
    assert "192.168.1.10" not in r.text and "Servidor" not in r.text

    # Qualquer gravação reaplica a regra: o host local continua neste computador.
    assert cliente.post("/api/conexoes/hosts/nenhum/usar").status_code == 200
    assert config.OLLAMA_LOCAL_URL == env_local
    assert json.loads(isolado.read_text(encoding="utf-8"))["host_local"]["url"] == "http://192.168.1.10:11434"

    r = cliente.put("/api/conexoes/host-local", json={"nome": "Meu PC"})   # só o nome
    assert r.status_code == 200, r.text
    assert json.loads(isolado.read_text(encoding="utf-8"))["host_local"] == {"nome": "Meu PC"}
    assert r.json()["host_local"]["aviso"] == "" and config.OLLAMA_LOCAL_URL == env_local


def test_nome_salvo_com_o_endereco_ignorado_nao_rotula_este_computador(cliente, isolado, monkeypatch):
    """O nome salvo junto com o endereço de outra máquina era o nome dela. Com
    o endereço ignorado, o nome também é: não aparece neste computador, não
    volta para o campo da aba e sai do arquivo junto com o endereço, a não ser
    que o usuário salve um nome novo."""
    monkeypatch.setattr(cl.socket, "gethostname", lambda: "PC-DO-GRUPO")
    antigo = {"versao": 2, "hosts_remotos": [], "host_remoto_ativo": "nenhum",
              "host_local": {"url": "http://192.168.1.10:11434", "nome": "Mini"}}
    isolado.write_text(json.dumps(antigo), encoding="utf-8")
    r = cliente.get("/api/conexoes")
    local = r.json()["host_local"]
    assert (local["nome"], local["nome_automatico"], local["nome_salvo"]) == ("PC-DO-GRUPO", True, "")
    assert "Mini" not in r.text

    # Qualquer gravação aplica a regra no processo: o nome antigo não entra em uso.
    assert cliente.post("/api/conexoes/hosts/nenhum/usar").status_code == 200
    assert config.NOME_HOST_LOCAL == "" and dt.rotulo_host(config.OLLAMA_LOCAL_URL) == "PC-DO-GRUPO"

    # Salvar só o endereço: o nome antigo sai do arquivo com o endereço ignorado.
    r = cliente.put("/api/conexoes/host-local", json={"url": "127.0.0.1:11500"})
    assert r.status_code == 200, r.text
    assert json.loads(isolado.read_text(encoding="utf-8"))["host_local"] == {"url": "http://127.0.0.1:11500"}
    assert (r.json()["host_local"]["nome"], config.NOME_HOST_LOCAL) == ("PC-DO-GRUPO", "")

    # O "Salvar" do painel manda os dois campos; o nome vem vazio, como a aba o mostrou.
    isolado.write_text(json.dumps(antigo), encoding="utf-8")
    r = cliente.put("/api/conexoes/host-local", json={"url": "", "nome": ""})
    assert r.status_code == 200, r.text
    assert json.loads(isolado.read_text(encoding="utf-8"))["host_local"] == {}
    assert r.json()["host_local"]["nome_automatico"] is True


def test_nome_salvo_sem_endereco_continua_valendo(cliente, isolado):
    """Um nome salvo sozinho rotula o host local do .env (ou o padrão)."""
    isolado.write_text(json.dumps({"versao": 2, "hosts_remotos": [], "host_remoto_ativo": "nenhum",
                                   "host_local": {"nome": "Meu PC"}}), encoding="utf-8")
    local = cliente.get("/api/conexoes").json()["host_local"]
    assert (local["nome"], local["nome_automatico"], local["nome_salvo"]) == ("Meu PC", False, "Meu PC")
    assert local["aviso"] == ""


_AVISO_REMOTO = ('O host remoto configurado é o próprio host local ({url}) e foi ignorado: a análise usa só o '
                 'host local. Para usar o Ollama de outra máquina, escolha "Host remoto pela Tailscale" na '
                 'aba Conexões.')


def test_host_remoto_do_env_igual_ao_host_local_fica_fora_de_uso(cliente, isolado, monkeypatch):
    """O .env com este computador como host remoto e outra máquina como host
    local ("tentar aqui primeiro, a outra de reserva"). O host local do .env é
    ignorado e cai no padrão, que é o endereço do host remoto: o host remoto
    sai de uso, em vez de a análise chamar o mesmo Ollama duas vezes, e a aba
    mostra o host local em uso, com o aviso."""
    monkeypatch.setattr(config, "VALORES_DO_ENV", {**config.VALORES_DO_ENV,
                                                   "OLLAMA_LOCAL_URL": "http://100.64.0.5:11434",
                                                   "OLLAMA_REMOTO_URL": "http://localhost:29/"})
    monkeypatch.setattr(cl, "URL_HOST_LOCAL_PADRAO", _PADRAO_MORTO)   # entra em uso neste processo
    e = cliente.get("/api/conexoes").json()
    assert e["host_remoto_em_uso"] == {"id": "nenhum", "url": "", "nome": ""}
    assert [h["id"] for h in e["hosts_remotos"]] == ["env"] and not e["hosts_remotos"][0]["em_uso"]
    assert e["host_local"]["url"] == _PADRAO_MORTO
    assert e["host_local"]["aviso"] == " ".join(a.format(url=_PADRAO_MORTO) for a in (_AVISO_ENV, _AVISO_REMOTO))

    r = cliente.post("/api/conexoes/hosts/env/usar")               # continua sem poder entrar em uso
    assert r.status_code == 400 and "host local" in r.json()["detail"]

    # "Restaurar padrão" não trava: a situação não nasceu ali. A escolha passa
    # a "nenhum", que é o que já valia, e o aviso do host remoto sai.
    r = cliente.put("/api/conexoes/host-local", json={"restaurar": True})
    assert r.status_code == 200, r.text
    assert r.json()["host_local"]["aviso"] == _AVISO_ENV.format(url=_PADRAO_MORTO)
    assert r.json()["host_remoto_em_uso"]["id"] == "nenhum"
    assert json.loads(isolado.read_text(encoding="utf-8"))["host_remoto_ativo"] == "nenhum"
    for modulo in (config, llm_analyzer, llm_providers, embed_index, rotas_sistema):
        assert (modulo.OLLAMA_REMOTO_URL, modulo.OLLAMA_LOCAL_URL) == ("", _PADRAO_MORTO), modulo.__name__


@pytest.mark.parametrize("corpo, salvo", [
    ({"restaurar": True}, {}),
    ({"nome": "Meu PC"}, {"nome": "Meu PC"}),
    ({"url": "", "nome": ""}, {}),
], ids=["restaurar", "so-o-nome", "salvar-do-painel"])
def test_host_local_ignorado_com_o_remoto_igual_ao_do_env_sai_do_arquivo(cliente, isolado, corpo, salvo):
    """Arquivo de antes da regra: o host local em outra máquina e, como host
    remoto em uso, este computador, no endereço do host local do .env. Com o
    endereço salvo ignorado, os dois ficariam iguais: o host remoto sai de uso,
    e o painel "Host local" consegue gravar, tirar o endereço do arquivo e
    limpar os avisos."""
    env_local = config.VALORES_DO_ENV["OLLAMA_LOCAL_URL"]          # http://127.0.0.1:19, do hermetic_test_env
    isolado.write_text(json.dumps({
        "versao": 2, "host_remoto_ativo": "h_0000aaaa",
        "hosts_remotos": [{"id": "h_0000aaaa", "nome": "Este PC", "nome_automatico": False, "url": env_local,
                           "criado_em": "", "atualizado_em": "", "usado_em": ""}],
        "host_local": {"url": "http://192.168.1.10:11434", "nome": "Mini"}}), encoding="utf-8")
    e = cliente.get("/api/conexoes").json()
    assert e["host_remoto_em_uso"] == {"id": "nenhum", "url": "", "nome": ""}
    assert not any(h["em_uso"] for h in e["hosts_remotos"])
    assert e["host_local"]["aviso"] == " ".join(a.format(url=env_local) for a in (_AVISO_ARQUIVO, _AVISO_REMOTO))

    r = cliente.put("/api/conexoes/host-local", json=corpo)
    assert r.status_code == 200, r.text
    assert r.json()["host_local"]["aviso"] == ""
    gravado = json.loads(isolado.read_text(encoding="utf-8"))
    assert (gravado["host_local"], gravado["host_remoto_ativo"]) == (salvo, "nenhum")
    assert [h["url"] for h in gravado["hosts_remotos"]] == [env_local]     # o item continua salvo
    assert (config.OLLAMA_REMOTO_URL, config.OLLAMA_LOCAL_URL) == ("", env_local)


def test_host_local_ignorado_no_arquivo_e_no_env_cai_no_padrao(cliente, isolado, monkeypatch):
    monkeypatch.setattr(config, "VALORES_DO_ENV", {**config.VALORES_DO_ENV,
                                                   "OLLAMA_LOCAL_URL": "http://10.0.0.9:11434"})
    isolado.write_text(json.dumps({"versao": 2, "hosts_remotos": [],
                                   "host_local": {"url": "http://100.64.0.5:11434"}}), encoding="utf-8")
    local = cliente.get("/api/conexoes").json()["host_local"]
    assert (local["url"], local["origem"]) == (_PADRAO_LOCAL, "padrao")
    assert local["aviso"] == " ".join(a.format(url=_PADRAO_LOCAL) for a in (_AVISO_ARQUIVO, _AVISO_ENV))


def test_arquivo_ilegivel_nao_desfaz_a_regra_do_host_local(cliente, isolado, monkeypatch):
    """Com o arquivo de conexões ilegível, o servidor fica só com o host local.
    Ele continua sendo este computador, mesmo com outra máquina no .env."""
    monkeypatch.setattr(config, "VALORES_DO_ENV", {**config.VALORES_DO_ENV,
                                                   "OLLAMA_LOCAL_URL": "http://192.168.1.10:11434"})
    monkeypatch.setattr(cl, "URL_HOST_LOCAL_PADRAO", _PADRAO_MORTO)   # entra em uso neste processo
    isolado.write_text("{ quebrado", encoding="utf-8")
    e = cliente.get("/api/conexoes").json()
    assert "Corrija ou apague" in e["erro_arquivo"]
    assert e["host_local"]["url"] == _PADRAO_MORTO == config.OLLAMA_LOCAL_URL
    assert e["host_local"]["aviso"] == _AVISO_ENV.format(url=_PADRAO_MORTO)


# ---------------------------------------------------------------- chaves

def test_chave_nunca_volta_inteira(cliente):
    r = cliente.post("/api/conexoes/chaves", json={"api_key": CHAVE, "nome": "Conta do grupo"})
    assert r.status_code == 200 and CHAVE not in r.text and "0123456789abcdef" not in r.text
    item = r.json()["chaves_openrouter"][0]
    assert item["mascara"] == "sk-or-…cdef" and item["em_uso"]
    assert "api_key" not in item
    assert CHAVE not in cliente.get("/api/conexoes").text
    assert llm_providers.OPENROUTER_API_KEY == CHAVE == config.OPENROUTER_API_KEY


def test_trocar_chave_zera_o_circuit_breaker(cliente):
    prov = llm_providers._ALL_PROVIDERS["openrouter"]
    k = cliente.post("/api/conexoes/chaves", json={"api_key": CHAVE}).json()["chaves_openrouter"][0]
    prov._consecutive_fatal, prov._unavailable_until = 2, 9e12  # chave errada abriu o circuito
    cliente.put(f"/api/conexoes/chaves/{k['id']}", json={"api_key": CHAVE_2})
    assert prov._consecutive_fatal == 0 and prov._unavailable_until == 0.0
    assert llm_providers.OPENROUTER_API_KEY == CHAVE_2


def test_editar_so_o_nome_mantem_a_chave(cliente):
    k = cliente.post("/api/conexoes/chaves", json={"api_key": CHAVE}).json()["chaves_openrouter"][0]
    assert k["nome"] == "OpenRouter (…cdef)" and k["nome_automatico"]
    e = cliente.put(f"/api/conexoes/chaves/{k['id']}", json={"nome": "Pessoal", "api_key": ""}).json()
    assert e["chaves_openrouter"][0]["nome"] == "Pessoal"
    assert config.OPENROUTER_API_KEY == CHAVE


def test_nenhuma_chave_e_apagar(cliente):
    k = cliente.post("/api/conexoes/chaves", json={"api_key": CHAVE}).json()["chaves_openrouter"][0]
    cliente.post("/api/conexoes/chaves/nenhum/usar")
    assert config.OPENROUTER_API_KEY == ""
    cliente.post(f"/api/conexoes/chaves/{k['id']}/usar")
    assert config.OPENROUTER_API_KEY == CHAVE
    e = cliente.delete(f"/api/conexoes/chaves/{k['id']}").json()
    assert e["chaves_openrouter"] == [] and config.OPENROUTER_API_KEY == ""


# ---------------------------------------------------------------- nuvem

def test_desligar_e_ligar_a_nuvem_refaz_o_registro(cliente):
    cliente.post("/api/conexoes/chaves", json={"api_key": CHAVE})

    e = cliente.put("/api/conexoes/nuvem", json={"permitida": False}).json()
    assert e["nuvem_permitida"] is False and e["nuvem_origem"] == "interface"
    assert config.LLM_LOCAL_ONLY is True
    assert llm_providers.get_provider("openrouter") is None
    assert "openrouter" not in llm_analyzer._resolve_provider_chain()

    cliente.put("/api/conexoes/nuvem", json={"permitida": True})
    assert config.LLM_LOCAL_ONLY is False
    prov = llm_providers.get_provider("openrouter")
    assert prov is not None and prov.is_configured()

    e = cliente.put("/api/conexoes/nuvem", json={"permitida": None}).json()
    assert e["nuvem_origem"] == "env"
    assert config.LLM_LOCAL_ONLY == config.VALORES_DO_ENV["LLM_LOCAL_ONLY"]


# ---------------------------------------------------------------- persistência

def test_configuracao_salva_vale_num_processo_novo(cliente, isolado):
    cliente.post("/api/conexoes/hosts", json={"url": "10.0.0.8", "nome": "Persistido"})
    cliente.post("/api/conexoes/chaves", json={"api_key": CHAVE})
    cliente.put("/api/conexoes/nuvem", json={"permitida": False})
    env = os.environ.copy()
    env["NEURALREPO_CONFIG_LOCAL_PATH"] = str(isolado)
    codigo = ("import json; from backend import config as c; print(json.dumps([c.OLLAMA_REMOTO_URL, "
              "c.NOME_HOST_REMOTO, c.OPENROUTER_API_KEY == " + repr(CHAVE) + ", c.LLM_LOCAL_ONLY, "
              "sorted(c.QUARANTINE_ALLOWED_PROVIDERS)]))")
    proc = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ_APP, env=env,
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-1500:]
    assert json.loads(proc.stdout.strip().splitlines()[-1]) == [
        "http://10.0.0.8:11434", "Persistido", True, True, ["lmstudio", "ollama"]]


def test_hosts_do_env_tem_o_nome_do_papel(isolado):
    """O .env define os hosts por OLLAMA_REMOTO_URL e OLLAMA_LOCAL_URL. A suíte usa
    os mesmos nomes para pôr os dois em portas mortas (hermetic_test_env)."""
    assert config.VALORES_DO_ENV["OLLAMA_REMOTO_URL"] == "http://127.0.0.1:9"
    assert config.VALORES_DO_ENV["OLLAMA_LOCAL_URL"] == "http://127.0.0.1:19"
    env = os.environ.copy()
    env.update({"NEURALREPO_CONFIG_LOCAL_PATH": str(isolado),
                "OLLAMA_REMOTO_URL": "http://10.0.0.31:11434",
                "OLLAMA_LOCAL_URL": "http://127.0.0.1:11500"})
    codigo = ("import json; from backend import config as c; "
              "hosts = {'OLLAMA_REMOTO_URL', 'OLLAMA_LOCAL_URL'}; "
              "print(json.dumps([c.OLLAMA_REMOTO_URL, c.OLLAMA_LOCAL_URL, "
              "sorted(c.DEFINIDOS_NO_ENV & hosts)]))")
    proc = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ_APP, env=env,
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-1500:]
    assert json.loads(proc.stdout.strip().splitlines()[-1]) == [
        "http://10.0.0.31:11434", "http://127.0.0.1:11500",
        ["OLLAMA_LOCAL_URL", "OLLAMA_REMOTO_URL"]]


@pytest.mark.parametrize("env_local, salvo, esperado, avisos", [
    # O .env aponta para outra máquina: vale o padrão, e o terminal avisa.
    ("http://192.168.1.10:11434", None, _PADRAO_LOCAL, [_AVISO_ENV]),
    ("http://mini-pc.tail1234.ts.net:11434", None, _PADRAO_LOCAL, [_AVISO_ENV]),
    # Um endereço salvo antes da regra, fora deste computador: vale o do .env.
    ("http://127.0.0.1:19", "http://100.64.0.5:11434", "http://127.0.0.1:19", [_AVISO_ARQUIVO]),
    ("http://10.0.0.9:11434", "http://100.64.0.5:11434", _PADRAO_LOCAL, [_AVISO_ARQUIVO, _AVISO_ENV]),
    ("http://10.0.0.9:11434", "http://127.0.0.1:11500", "http://127.0.0.1:11500", [_AVISO_ENV]),
    # Este computador, inclusive pelo nome que o Docker dá a ele: sem aviso.
    ("http://host.docker.internal:11434", None, "http://host.docker.internal:11434", []),
    ("http://localhost:11500", "http://[::1]:11600", "http://[::1]:11600", []),
    ("", None, _PADRAO_LOCAL, []),                                   # vazio: não informado
    # Sem esquema, o cliente HTTP recusava o endereço: entra em uso com http://.
    ("localhost.:11434", None, "http://localhost:11434", []),
    ("http://10.0.0.9:11434", "127.0.0.1:11500", "http://127.0.0.1:11500", [_AVISO_ENV]),
    # O que a aba recusa não vale: com a barra invertida antes do @, o cliente
    # HTTP conectaria em 100.64.0.5, e não em 127.0.0.1.
    ("http://100.64.0.5:11434\\@127.0.0.1", None, _PADRAO_LOCAL, [_AVISO_ENV]),
    ("http://127.0.0.1:19", "http://100.64.0.5:11434\\@127.0.0.1", "http://127.0.0.1:19", [_AVISO_ARQUIVO]),
    ("ftp://127.0.0.1", None, _PADRAO_LOCAL, [_AVISO_ENV]),
], ids=["env-rede-de-casa", "env-tailscale", "arquivo", "arquivo-e-env", "env-com-salvo-valido",
        "docker", "loopback", "env-vazio", "env-sem-esquema", "arquivo-sem-esquema",
        "env-barra-invertida", "arquivo-barra-invertida", "env-ftp"])
def test_host_local_e_sempre_este_computador_num_processo_novo(isolado, env_local, salvo, esperado, avisos):
    """No boot, o config ignora o host local que não é deste computador, venha
    do OLLAMA_LOCAL_URL do .env ou do arquivo de conexões, usa o próximo da
    ordem (até http://127.0.0.1:11434) e avisa no terminal, pela saída de erro.
    O nome salvo junto com um endereço ignorado também não entra em uso."""
    if salvo is not None:
        isolado.write_text(json.dumps({"versao": 2, "hosts_remotos": [],
                                       "host_local": {"url": salvo, "nome": "Nome salvo"}}), encoding="utf-8")
    env = os.environ.copy()
    env.update({"NEURALREPO_CONFIG_LOCAL_PATH": str(isolado), "OLLAMA_LOCAL_URL": env_local,
                "PYTHONIOENCODING": "utf-8"})
    codigo = ("import json; from backend import config as c; from backend import llm_analyzer as la; "
              "print(json.dumps([c.OLLAMA_LOCAL_URL, la.OLLAMA_LOCAL_URL, list(c.AVISOS_HOST_LOCAL), "
              "c.NOME_HOST_LOCAL]))")
    proc = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ_APP, env=env,
                          capture_output=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr[-1500:]
    avisos = [a.format(url=esperado) for a in avisos]
    nome = "Nome salvo" if salvo is not None and _AVISO_ARQUIVO.format(url=esperado) not in avisos else ""
    assert json.loads(proc.stdout.strip().splitlines()[-1]) == [esperado, esperado, avisos, nome]
    for aviso in avisos:
        assert proc.stderr.count(aviso) == 1, proc.stderr[-1500:]
    if not avisos:
        assert "foi ignorado" not in proc.stderr


@pytest.mark.parametrize("env_remoto, env_local, local, avisos", [
    # O host local do .env é ignorado e cai no padrão, que é o host remoto do .env.
    ("http://127.0.0.1:11434", "http://100.64.0.5:11434", _PADRAO_LOCAL, [_AVISO_ENV, _AVISO_REMOTO]),
    # Os dois iguais no próprio .env, escritos de jeitos diferentes.
    ("http://localhost:11500/", "http://127.0.0.1:11500", "http://127.0.0.1:11500", [_AVISO_REMOTO]),
], ids=["local-ignorado", "iguais-no-env"])
def test_host_remoto_igual_ao_host_local_fica_fora_de_uso_num_processo_novo(isolado, env_remoto, env_local,
                                                                           local, avisos):
    """No boot, o host remoto que é o próprio host local não entra em uso, e o
    terminal avisa: a análise roda só no host local, sem chamar o mesmo Ollama
    duas vezes."""
    env = os.environ.copy()
    env.update({"NEURALREPO_CONFIG_LOCAL_PATH": str(isolado), "OLLAMA_LOCAL_URL": env_local,
                "OLLAMA_REMOTO_URL": env_remoto, "OLLAMA_REMOTO_NOME": "Reserva", "PYTHONIOENCODING": "utf-8"})
    codigo = ("import json; from backend import config as c; from backend import llm_analyzer as la; "
              "print(json.dumps([c.OLLAMA_REMOTO_URL, la.OLLAMA_REMOTO_URL, c.NOME_HOST_REMOTO, "
              "c.OLLAMA_LOCAL_URL, list(c.AVISOS_HOST_LOCAL), c.VALORES_DO_ENV['OLLAMA_REMOTO_URL']]))")
    proc = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ_APP, env=env,
                          capture_output=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr[-1500:]
    avisos = [a.format(url=local) for a in avisos]
    assert json.loads(proc.stdout.strip().splitlines()[-1]) == ["", "", "", local, avisos, env_remoto]
    for aviso in avisos:
        assert proc.stderr.count(aviso) == 1, proc.stderr[-1500:]


_LEITURA_DE_HOST = re.compile(
    r"""(?:os\.getenv|os\.environ\.get|os\.environ\[|environ\.get|getenv)\(?\s*["'](OLLAMA_[A-Z0-9_]*URL)["']""")


def test_so_os_nomes_novos_dos_hosts_sao_lidos_do_ambiente():
    """Os nomes antigos das variáveis dos hosts deixaram de ser lidos. Um nome a
    mais, como reserva, voltaria a aceitar o .env antigo sem aviso."""
    lidos = {}
    for pasta in ("backend", "scripts"):
        for arquivo in (RAIZ_APP / pasta).rglob("*.py"):
            for nome in _LEITURA_DE_HOST.findall(arquivo.read_text(encoding="utf-8", errors="replace")):
                lidos.setdefault(nome, []).append(str(arquivo.relative_to(RAIZ_APP)))
    assert set(lidos) == {"OLLAMA_REMOTO_URL", "OLLAMA_LOCAL_URL"}, lidos


# ---------------------------------------------------------------- testar host

class _OllamaVersao(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        corpo = json.dumps({"version": "0.9.9"}).encode() if self.path == "/api/version" else b"{}"
        self.send_response(200 if self.path == "/api/version" else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)


def test_testar_host(cliente):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _OllamaVersao)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = cliente.post("/api/conexoes/testar", json={"url": f"127.0.0.1:{srv.server_address[1]}"}).json()
        assert r["ok"] and r["versao"] == "0.9.9"
    finally:
        srv.shutdown()
    r = cliente.post("/api/conexoes/testar", json={"url": "http://127.0.0.1:9"}).json()
    assert r["ok"] is False and "recusou" in r["erro"]
    assert cliente.post("/api/conexoes/testar", json={"url": "file:///etc"}).status_code == 400


# ---------------------------------------------------------------- nomes

def test_badge_ao_vivo_recebe_o_nome_de_quem_atendeu(cliente):
    cliente.post("/api/conexoes/hosts", json={"url": "10.0.0.9", "nome": "Servidor da sala"})
    resp = {"provider": "ollama", "host": "http://10.0.0.9:11434"}
    assert llm_analyzer._quem_atendeu(resp) == "Servidor da sala"
    cliente.post("/api/conexoes/chaves", json={"api_key": CHAVE, "nome": "Conta do grupo"})
    assert llm_analyzer._quem_atendeu({"provider": "openrouter"}) == "Conta do grupo"
    assert llm_analyzer._quem_atendeu({"provider": "ollama", "host": "http://outro:1"}) == ""


def test_nomes_iguais_ganham_sufixo(monkeypatch):
    monkeypatch.setattr(cl.socket, "gethostbyaddr", lambda ip: ("vm.tail1.ts.net", [], [ip]))
    monkeypatch.setattr(cl.socket, "gethostname", lambda: "vm")
    remoto, local = cl.nomes_dos_hosts("http://100.64.0.12:11434", "", "http://127.0.0.1:11434", "")
    assert (remoto, local) == ("vm (remoto)", "vm")


# ---------------------------------------------------------------- proteção

def test_outra_origem_nao_troca_host_nem_liga_nuvem(cliente, isolado):
    tailscale = {"este_dispositivo": "pc-do-grupo.tail1234.ts.net", "ativo": 0,
                 "dispositivos": [{"id": None, "nome": None, "endereco": "100.66.6.6", "porta": None}]}
    for metodo, rota, corpo in (("POST", "/api/conexoes/hosts", {"url": "10.6.6.6"}),
                                ("PUT", "/api/conexoes/nuvem", {"permitida": True}),
                                ("POST", "/api/conexoes/chaves", {"api_key": CHAVE}),
                                ("PUT", "/api/conexoes/tailscale", tailscale)):
        r = cliente.request(metodo, rota, json=corpo, headers={"Sec-Fetch-Site": "cross-site"})
        assert r.status_code == 403, rota
    assert config.OLLAMA_REMOTO_URL not in ("http://10.6.6.6:11434", "http://100.66.6.6:11434")
    assert not isolado.exists()


def test_com_admin_token_a_leitura_tambem_exige_o_token(cliente, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_TOKEN", "token-forte-de-teste-0123456789")
    assert cliente.get("/api/conexoes").status_code == 401
    r = cliente.get("/api/conexoes", headers={"X-Admin-Token": "token-forte-de-teste-0123456789"})
    assert r.status_code == 200


# ------------------------------------------------- erro de validação (422)

_SURROGATE = chr(0xD800)  # meio caractere UTF-16 solto: o JSON aceita, o UTF-8 não


def _corpo_ascii(dados) -> dict:
    """Corpo JSON em ASCII, com o surrogate escapado (\\ud800), como um navegador mandaria."""
    return {"content": json.dumps(dados).encode("ascii"), "headers": {"content-type": "application/json"}}


@pytest.mark.parametrize("metodo, rota, dados", [
    ("PUT", "/api/conexoes/tailscale", {"este_dispositivo": _SURROGATE, "dispositivos": []}),
    ("PUT", "/api/conexoes/tailscale", {"este_dispositivo": "pc-do-grupo.tail1234.ts.net", "ativo": 0,
                                        "dispositivos": [
        {"id": None, "nome": _SURROGATE, "endereco": "100.64.0.10", "porta": None}]}),
    ("PUT", "/api/conexoes/tailscale", {"este_dispositivo": "pc-do-grupo.tail1234.ts.net", "ativo": 0,
                                        "dispositivos": [
        {"id": None, "nome": None, "endereco": _SURROGATE, "porta": None}]}),
    ("POST", "/api/conexoes/hosts", {"url": _SURROGATE}),
    ("PUT", "/api/conexoes/host-local", {"url": _SURROGATE}),
    ("POST", "/api/conexoes/testar", {"url": _SURROGATE}),
    ("POST", "/api/conexoes/chaves", {"api_key": _SURROGATE}),
], ids=["este", "nome", "endereco", "hosts", "host-local", "testar", "chaves"])
def test_surrogate_solto_responde_422_e_nao_500(cliente, isolado, metodo, rota, dados):
    """Antes, o 422 padrão tentava escrever o valor recebido em UTF-8 e virava 500."""
    r = cliente.request(metodo, rota, **_corpo_ascii(dados))
    assert r.status_code == 422, r.text
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert all(set(erro) == {"loc", "msg", "type"} for erro in r.json()["detail"])
    assert not isolado.exists()


def test_422_nao_repete_o_valor_recebido(cliente, isolado):
    chave = "k" * 401  # passa do limite de 400 da rota
    r = cliente.post("/api/conexoes/chaves", json={"api_key": chave})
    assert r.status_code == 422 and "k" * 50 not in r.text
    assert [erro["loc"] for erro in r.json()["detail"]] == [["body", "api_key"]]
    este = "x" * 301
    r = cliente.put("/api/conexoes/tailscale", json={"este_dispositivo": este, "dispositivos": []})
    assert r.status_code == 422 and "x" * 50 not in r.text
    assert not isolado.exists()


# ------------------------------------------------- achados da revisão adversarial

def test_arquivo_ilegivel_nao_e_sobrescrito_nem_vira_vazio(cliente, isolado):
    """Antes: ler() devolvia vazio e a próxima gravação apagava tudo o que estava salvo.
    Com o servidor rodando, o processo entra no mesmo fail-closed do boot."""
    cliente.post("/api/conexoes/hosts", json={"url": "10.0.0.20", "nome": "Salvo"})
    cliente.post("/api/conexoes/chaves", json={"api_key": CHAVE})
    cliente.put("/api/conexoes/nuvem", json={"permitida": True})
    assert "openrouter" in config.QUARANTINE_ALLOWED_PROVIDERS
    quebrado = isolado.read_text(encoding="utf-8").rstrip()[:-1]  # sem a última chave
    isolado.write_text(quebrado, encoding="utf-8")

    e = cliente.get("/api/conexoes").json()
    assert "Corrija ou apague" in e["erro_arquivo"] and e["hosts_remotos"] == []
    assert e["host_remoto_em_uso"]["url"] == "" and e["nuvem_permitida"] is False
    assert config.OLLAMA_REMOTO_URL == "" and config.OPENROUTER_API_KEY == ""
    assert config.LLM_LOCAL_ONLY is True and "openrouter" not in config.QUARANTINE_ALLOWED_PROVIDERS
    assert llm_providers.get_provider("openrouter") is None
    for metodo, rota, corpo in [
        ("POST", "/api/conexoes/hosts", {"url": "10.0.0.21"}),
        ("POST", "/api/conexoes/hosts/nenhum/usar", None),
        ("POST", "/api/conexoes/chaves", {"api_key": CHAVE_2}),
        ("PUT", "/api/conexoes/nuvem", {"permitida": True}),
        ("PUT", "/api/conexoes/host-local", {"restaurar": True}),
    ]:
        r = cliente.request(metodo, rota, json=corpo)
        assert r.status_code == 409, (rota, r.status_code, r.text)
        assert "Corrija ou apague" in r.json()["detail"]
    assert isolado.read_text(encoding="utf-8") == quebrado

    # Corrigido sem reiniciar: nada é religado por uma gravação qualquer; a aba
    # pede o reinício, que volta a ler o que está salvo (com confirmação dada antes).
    isolado.write_text(quebrado + "}", encoding="utf-8")
    assert "Reinicie" in cliente.get("/api/conexoes").json()["erro_arquivo"]
    r = cliente.post("/api/conexoes/hosts", json={"url": "10.0.0.22"})
    assert r.status_code == 409 and "Reinicie" in r.json()["detail"]
    assert config.LLM_LOCAL_ONLY is True and config.OPENROUTER_API_KEY == ""


def test_arquivo_ilegivel_no_boot_desliga_host_remoto_chave_e_nuvem(isolado):
    """Fail-closed: o .env pede nuvem e host remoto, mas a escolha salva na
    interface não pode ser lida, então nada sai da máquina até corrigir."""
    isolado.write_text('{"hosts_remotos": [', encoding="utf-8")
    env = os.environ.copy()
    env.update({"NEURALREPO_CONFIG_LOCAL_PATH": str(isolado), "LLM_LOCAL_ONLY": "false",
                "OLLAMA_REMOTO_URL": "http://10.0.0.30:11434", "OPENROUTER_API_KEY": CHAVE})
    codigo = ("import json; from backend import config as c; print(json.dumps([c.OLLAMA_REMOTO_URL, "
              "c.OPENROUTER_API_KEY, c.LLM_LOCAL_ONLY, sorted(c.QUARANTINE_ALLOWED_PROVIDERS), "
              "'Corrija ou apague' in c.ERRO_CONFIG_LOCAL]))")
    proc = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ_APP, env=env,
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-1500:]
    assert json.loads(proc.stdout.strip().splitlines()[-1]) == [
        "", "", True, ["lmstudio", "ollama"], True]


_REMOTO_EM_USO = ("Esse endereço é o do host remoto em uso. Escolha outro, ou deixe de usar o host "
                  "remoto antes.")


def test_host_remoto_nao_pode_ser_o_host_local(cliente):
    local = config.OLLAMA_LOCAL_URL
    r = cliente.post("/api/conexoes/hosts", json={"url": local})
    assert r.status_code == 400 and "host local" in r.json()["detail"]
    a = cliente.post("/api/conexoes/hosts", json={"url": "10.0.0.40"}).json()["hosts_remotos"][0]
    assert cliente.put(f"/api/conexoes/hosts/{a['id']}", json={"url": local}).status_code == 400
    # O host local também não vira o remoto em uso. Pela interface, ele é sempre
    # este computador, então o caso é um host nesta máquina, em outra porta.
    cliente.post("/api/conexoes/hosts", json={"url": "http://127.0.0.1:11500"})   # fica em uso
    for url in ("127.0.0.1:11500", "http://localhost:11500/"):
        r = cliente.put("/api/conexoes/host-local", json={"url": url})
        assert r.status_code == 400 and r.json()["detail"] == _REMOTO_EM_USO
    assert config.OLLAMA_LOCAL_URL == local


def test_host_local_nao_pode_ser_o_remoto_do_env_nem_um_host_salvo(cliente):
    """O hermetic_test_env põe o host remoto do .env em http://127.0.0.1:9, em uso
    enquanto a aba não escolhe outro. Um host salvo pela rota antiga, em outra
    porta deste computador, também fica impossível de usar como host local."""
    r = cliente.put("/api/conexoes/host-local", json={"url": "localhost:9"})
    assert r.status_code == 400 and r.json()["detail"] == _REMOTO_EM_USO
    cliente.post("/api/conexoes/hosts", json={"url": "http://127.0.0.1:11500", "usar": False})
    r = cliente.put("/api/conexoes/host-local", json={"url": "localhost:11500"})
    assert r.status_code == 400 and "dispositivo remoto salvo" in r.json()["detail"]
    assert config.OLLAMA_LOCAL_URL == config.VALORES_DO_ENV["OLLAMA_LOCAL_URL"]


def test_host_local_do_env_e_comparado_normalizado(cliente, monkeypatch):
    """O .env não passa pela validação da aba: sem porta, com barra ou localhost."""
    monkeypatch.setattr(config, "VALORES_DO_ENV",
                        {**config.VALORES_DO_ENV, "OLLAMA_LOCAL_URL": "http://localhost:11434/"})
    r = cliente.post("/api/conexoes/hosts", json={"url": "127.0.0.1"})
    assert r.status_code == 400 and "host local" in r.json()["detail"]


def test_renomear_host_antigo_igual_ao_local_continua_possivel(cliente, isolado):
    """Item salvo antes da regra: trocar só o nome não pode ser bloqueado por ela."""
    local = config.OLLAMA_LOCAL_URL
    isolado.write_text(json.dumps({"hosts_remotos": [{"id": "h_0000abcd", "nome": "Velho", "url": local}],
                                   "host_remoto_ativo": None}), encoding="utf-8")
    r = cliente.put("/api/conexoes/hosts/h_0000abcd", json={"url": local, "nome": "Novo nome"})
    assert r.status_code == 200, r.text
    assert any(h["nome"] == "Novo nome" for h in r.json()["hosts_remotos"])


def test_origem_padrao_quando_o_env_nao_define(cliente, monkeypatch):
    monkeypatch.setattr(config, "DEFINIDOS_NO_ENV", frozenset())
    e = cliente.get("/api/conexoes").json()
    assert e["host_local"]["origem"] == "padrao" and e["nuvem_origem"] == "padrao"
    monkeypatch.setattr(config, "DEFINIDOS_NO_ENV", frozenset({"OLLAMA_LOCAL_URL", "LLM_LOCAL_ONLY"}))
    e = cliente.get("/api/conexoes").json()
    assert e["host_local"]["origem"] == "env" and e["nuvem_origem"] == "env"


class _Gravador(set):
    """Allowlist que guarda o conteúdo depois de cada mudança."""

    def __init__(self, *a):
        super().__init__(*a)
        self.estados = []

    def _anota(self):
        self.estados.append(set(self))

    def clear(self):
        super().clear()
        self._anota()

    def difference_update(self, *a):
        super().difference_update(*a)
        self._anota()

    def update(self, *a):
        super().update(*a)
        self._anota()


def test_trocar_a_nuvem_nunca_deixa_a_allowlist_sem_o_ollama(cliente, monkeypatch):
    """Uma análise que leia a allowlist no meio da troca não pode vê-la vazia."""
    gravador = _Gravador(config.QUARANTINE_ALLOWED_PROVIDERS)
    for modulo in (config, llm_analyzer, llm_providers):
        if isinstance(vars(modulo).get("QUARANTINE_ALLOWED_PROVIDERS"), set):
            monkeypatch.setattr(modulo, "QUARANTINE_ALLOWED_PROVIDERS", gravador)
    cliente.put("/api/conexoes/nuvem", json={"permitida": False})
    cliente.put("/api/conexoes/nuvem", json={"permitida": True})
    assert gravador.estados and all("ollama" in e for e in gravador.estados), gravador.estados
    assert "openrouter" in gravador


def test_testar_host_que_nao_e_ollama_nao_da_500(cliente):
    class _Lista(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            corpo = b"[1]"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Lista)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = cliente.post("/api/conexoes/testar", json={"url": f"127.0.0.1:{srv.server_address[1]}"})
    finally:
        srv.shutdown()
    assert r.status_code == 200 and r.json()["ok"] is False
    assert "não parece um Ollama" in r.json()["erro"]


def test_testar_host_nao_segue_redirecionamento(cliente):
    visitados = []

    class _Redireciona(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            visitados.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/destino-interno")
            self.send_header("Content-Length", "0")
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Redireciona)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = cliente.post("/api/conexoes/testar", json={"url": f"127.0.0.1:{srv.server_address[1]}"}).json()
    finally:
        srv.shutdown()
    assert r["ok"] is False and visitados == ["/api/version"]


def test_testar_recusa_nome_que_aponta_para_link_local(cliente, monkeypatch):
    monkeypatch.setattr(conexoes.socket, "getaddrinfo",
                        lambda *a, **k: [(2, 1, 6, "", ("169.254.169.254", 0))])
    r = cliente.post("/api/conexoes/testar", json={"url": "metadados.exemplo"})
    assert r.status_code == 400 and "link-local" in r.json()["detail"]


@pytest.mark.parametrize("ips, proibido", [
    (["169.254.169.254"], True),
    (["192.168.0.5", "169.254.169.254"], True),     # qualquer IPv4 link-local
    (["fe80::1", "192.168.0.5"], False),            # nome .local comum na rede de casa
    (["fe80::1"], True),                            # só link-local
    (["::ffff:169.254.169.254"], True),
    (["0.0.0.0"], True), (["224.0.0.1"], True),
    (["100.64.0.10"], False), ([], False),
])
def test_politica_de_endereco_resolvido(ips, proibido):
    import ipaddress
    lista = []
    for ip in ips:
        ip = ipaddress.ip_address(ip)
        lista.append(ip.ipv4_mapped if getattr(ip, "ipv4_mapped", None) else ip)
    assert conexoes._endereco_proibido(lista) is proibido


def test_testar_com_dns_lento_nao_trava(cliente, monkeypatch):
    def _lento(*a, **k):
        time.sleep(1.0)
        return [(2, 1, 6, "", ("100.64.0.10", 0))]

    monkeypatch.setattr(conexoes.socket, "getaddrinfo", _lento)
    monkeypatch.setattr(conexoes, "_LIMITE_DNS_S", 0.2)
    inicio = time.monotonic()
    r = cliente.post("/api/conexoes/testar", json={"url": "lento.exemplo"}).json()
    assert time.monotonic() - inicio < 0.9
    assert r["ok"] is False and "DNS" in r["erro"]


def test_revalidacao_antiga_nao_sobrescreve_a_nova(monkeypatch):
    import backend.app as app_mod
    from backend.services import model_validator

    liberar = threading.Event()
    chamadas = []

    def _validar():
        rodada = len(chamadas)
        chamadas.append(rodada)
        if rodada == 0:
            liberar.wait(5)  # a primeira (host mudo) demora
        return {"rodada": rodada}

    monkeypatch.setattr(model_validator, "validate_models", _validar)
    # O atributo só nasce no startup ou numa revalidação: sem raising=False, o
    # teste dependia de outro ter rodado antes e falhava sozinho.
    monkeypatch.setattr(app_mod, "_models_validation_report", None, raising=False)
    conexoes._revalidar_modelos_em_segundo_plano()
    _esperar(lambda: chamadas == [0])
    conexoes._revalidar_modelos_em_segundo_plano()
    _esperar(lambda: app_mod._models_validation_report == {"rodada": 1})
    liberar.set()
    time.sleep(0.3)
    assert app_mod._models_validation_report == {"rodada": 1}


def test_busca_em_andamento_nao_regrava_o_host_que_saiu(monkeypatch):
    class _Tags:
        status_code = 200

        def json(self):
            return {"models": [{"name": "nomic-embed-text:latest"}]}

    def _get(url, timeout):
        embed_index.limpar_cache_de_hosts()  # a troca de host acontece no meio da consulta
        return _Tags()

    monkeypatch.setattr(embed_index.requests, "get", _get)
    monkeypatch.setattr(embed_index, "_host_cache", {})
    assert embed_index.host_com_modelo("nomic-embed-text", use_cache=False)
    assert embed_index._host_cache == {}


def _esperar(condicao, limite=5.0):
    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        if condicao():
            return
        time.sleep(0.02)
    raise AssertionError("condição não ocorreu a tempo")


def test_modo_seguro_em_execucao_fica_no_log_com_o_motivo(cliente, isolado, caplog):
    """A auditoria não pode atribuir à interface a troca feita pelo modo seguro."""
    import logging
    cliente.post("/api/conexoes/hosts", json={"url": "10.0.0.50"})
    isolado.write_text("{ quebrado", encoding="utf-8")
    caplog.clear()  # a linha do POST acima é mesmo da interface
    with caplog.at_level(logging.WARNING, logger="backend.services.conexoes"):
        cliente.get("/api/conexoes")
        cliente.get("/api/conexoes")
    erros = [r for r in caplog.records if r.levelno == logging.ERROR and "configuracao_local" in r.getMessage()]
    auditoria = [r.getMessage() for r in caplog.records if "AUDITORIA" in r.getMessage()]
    assert len(erros) == 1, "o motivo vai para o log uma vez, não a cada leitura"
    assert auditoria and all("modo seguro" in m and "pela interface" not in m for m in auditoria)


@pytest.mark.parametrize("url", ["http://[100.64.0.9]:11434", "http://[::1", "lixo sem esquema"])
def test_url_malformada_do_env_nao_derruba_a_comparacao(url):
    assert isinstance(conexoes._url_comparavel(url), str)
    assert conexoes._mesma_url(url, "http://10.0.0.5:11434") is False
