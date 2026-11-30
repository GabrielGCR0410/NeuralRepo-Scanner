"""Configuração local feita pela interface (backend/configuracao_local.py).

Cobre leitura e gravação do arquivo, validação do que o usuário digita (inclusive
o ID de um dispositivo na Tailscale), nomes automáticos dos dispositivos e a
máscara da chave do OpenRouter.
"""
from __future__ import annotations

import json
import os
import socket
import sys

from pathlib import Path

import pytest

from backend import configuracao_local as cl


@pytest.fixture
def arquivo(tmp_path, monkeypatch):
    destino = tmp_path / "configuracao_local.json"
    monkeypatch.setenv("NEURALREPO_CONFIG_LOCAL_PATH", str(destino))
    return destino


# ------------------------------------------------------- leitura e gravação

def _host(id_="h_0000000a", url="http://10.1.2.3:11434", nome="Servidor"):
    return {"id": id_, "nome": nome, "nome_automatico": False, "url": url,
            "criado_em": "2026-10-06T10:00:00-03:00", "atualizado_em": "", "usado_em": ""}


def test_arquivo_ausente_e_vazio(arquivo):
    dados = cl.ler()
    assert dados["hosts_remotos"] == [] and dados["chaves_openrouter"] == []
    assert dados["host_remoto_ativo"] is None and dados["nuvem_permitida"] is None
    assert cl.selecao(dados) == {"host_remoto": None, "openrouter": None,
                                 "host_local": None, "nuvem_permitida": None}


def test_gravar_e_ler_de_volta(arquivo):
    chave = {"id": "k_0000000b", "nome": "Conta", "nome_automatico": False,
             "api_key": "sk-or-v1-abc", "criado_em": "", "atualizado_em": "", "usado_em": ""}  # pragma: allowlist secret
    cl.gravar({"hosts_remotos": [_host()], "host_remoto_ativo": "h_0000000a",
               "chaves_openrouter": [chave], "chave_openrouter_ativa": "k_0000000b",
               "nuvem_permitida": False})
    dados = cl.ler()
    assert dados["hosts_remotos"] == [_host()]
    assert dados["chaves_openrouter"][0]["api_key"] == "sk-or-v1-abc"  # pragma: allowlist secret
    assert dados["nuvem_permitida"] is False
    sel = cl.selecao(dados)
    assert sel["host_remoto"] == {"url": "http://10.1.2.3:11434", "nome": "Servidor"}
    assert sel["openrouter"] == {"api_key": "sk-or-v1-abc", "nome": "Conta"}  # pragma: allowlist secret
    assert json.loads(arquivo.read_text(encoding="utf-8"))["versao"] == cl.VERSAO


def test_nenhum_e_escolha_explicita(arquivo):
    cl.gravar({"hosts_remotos": [_host()], "host_remoto_ativo": cl.NENHUM})
    assert cl.selecao(cl.ler())["host_remoto"] == {"url": "", "nome": ""}


def test_item_ativo_inexistente_e_ignorado(arquivo):
    cl.gravar({"hosts_remotos": [_host()], "host_remoto_ativo": "h_ffffffff"})
    dados = cl.ler()
    assert dados["host_remoto_ativo"] is None
    assert cl.selecao(dados)["host_remoto"] is None  # vale o .env


@pytest.mark.skipif(sys.platform == "win32", reason="permissões POSIX")
def test_arquivo_gravado_so_para_o_dono(arquivo):
    cl.gravar({"hosts_remotos": [_host()]})
    assert oct(os.stat(arquivo).st_mode & 0o777) == "0o600"


@pytest.mark.parametrize("conteudo", ["{ isto não é json", "[1, 2]", '"texto"', "{\"a\": 1,}"])
def test_arquivo_ilegivel_nao_vira_vazio(arquivo, conteudo):
    """Tratado como vazio, a próxima gravação apagaria os hosts e chaves salvos
    e o boot voltaria ao .env sem aviso. O motivo vai na mensagem."""
    arquivo.write_text(conteudo, encoding="utf-8")
    with pytest.raises(cl.ArquivoIlegivel) as erro:
        cl.ler()
    assert arquivo.name in str(erro.value) and "Corrija ou apague" in str(erro.value)
    assert arquivo.read_text(encoding="utf-8") == conteudo


def test_bom_do_bloco_de_notas_e_aceito(arquivo):
    arquivo.write_bytes("\ufeff".encode("utf-8") + json.dumps(
        {"hosts_remotos": [_host()], "host_remoto_ativo": "h_0000000a"}).encode("utf-8"))
    assert cl.selecao(cl.ler())["host_remoto"]["url"] == "http://10.1.2.3:11434"


def test_selecao_bloqueada_e_fail_closed():
    sel = cl.selecao_bloqueada()
    assert sel["host_remoto"] == {"url": "", "nome": ""}
    assert sel["openrouter"] == {"api_key": "", "nome": ""}
    assert sel["nuvem_permitida"] is False and sel["host_local"] is None


def test_itens_malformados_sao_ignorados(arquivo):
    arquivo.write_text(json.dumps({
        "hosts_remotos": [_host(), {"id": "h_0000000b"}, "texto", _host(nome="Repetido"),
                          {**_host("h_0000000c"), "senha": "x", "nome": 42}],
        "chaves_openrouter": "sk-or-direto",
        "nuvem_permitida": "sim",
    }), encoding="utf-8")
    dados = cl.ler()
    assert [h["id"] for h in dados["hosts_remotos"]] == ["h_0000000a", "h_0000000c"]
    assert "senha" not in dados["hosts_remotos"][1] and dados["hosts_remotos"][1]["nome"] == ""
    assert dados["chaves_openrouter"] == []
    assert dados["nuvem_permitida"] is None


def test_formato_antigo_e_migrado(arquivo):
    arquivo.write_text(json.dumps({
        "versao": 1,
        "host_remoto": {"url": "http://10.9.9.9:11434", "nome": "Antigo"},
        "openrouter": {"api_key": "sk-or-v1-antiga"},  # pragma: allowlist secret
        "nuvem_permitida": True,
    }), encoding="utf-8")
    dados = cl.ler()
    assert dados["hosts_remotos"][0]["url"] == "http://10.9.9.9:11434"
    assert dados["host_remoto_ativo"] == dados["hosts_remotos"][0]["id"]
    assert dados["chave_openrouter_ativa"] == dados["chaves_openrouter"][0]["id"]
    assert cl.selecao(dados)["openrouter"]["api_key"] == "sk-or-v1-antiga"  # pragma: allowlist secret
    assert dados["nuvem_permitida"] is True


def test_formato_antigo_da_os_mesmos_ids_em_toda_leitura(arquivo):
    """Usar/Editar/Apagar releem o arquivo: com id novo a cada leitura, o id
    que a aba recebeu não existia mais e tudo dava 404."""
    arquivo.write_text(json.dumps({
        "host_remoto": {"url": "http://10.9.9.9:11434"},
        "openrouter": {"api_key": "sk-or-v1-antiga"},  # pragma: allowlist secret
    }), encoding="utf-8")
    a, b = cl.ler(), cl.ler()
    assert a["hosts_remotos"][0]["id"] == b["hosts_remotos"][0]["id"]
    assert a["chaves_openrouter"][0]["id"] == b["chaves_openrouter"][0]["id"]
    assert cl.item_por_id(b, "hosts_remotos", a["hosts_remotos"][0]["id"]) is not None


def test_arquivo_padrao_esta_fora_do_git():
    """O arquivo guarda a chave e os endereços: nunca pode ser versionado."""
    import shutil
    import subprocess

    git = shutil.which("git")
    raiz = Path(__file__).resolve().parents[2]
    if not git or not (raiz / ".git").exists():
        pytest.skip("sem repositório git")
    for nome in ("NeuralRepoScanner/configuracao_local.json", "NeuralRepoScanner/.configuracao_local.tmp1"):
        r = subprocess.run([git, "-C", str(raiz), "check-ignore", "-q", nome])
        assert r.returncode == 0, f"{nome} não está no .gitignore"


# ---------------------------------------------------------------- validação

@pytest.mark.parametrize("entrada, esperado", [
    ("http://100.64.0.10:11434", "http://100.64.0.10:11434"),
    ("100.64.0.10", "http://100.64.0.10:11434"),
    ("100.64.0.10:8080", "http://100.64.0.10:8080"),
    ("https://servidor.local", "https://servidor.local:11434"),
    ("http://mini-pc.tail1234.ts.net:11434/", "http://mini-pc.tail1234.ts.net:11434"),
    ("  http://192.168.0.5:11434  ", "http://192.168.0.5:11434"),
    ("http://[fd7a:115c:a1e0::1]:11434", "http://[fd7a:115c:a1e0::1]:11434"),
])
def test_url_de_host_valida(entrada, esperado):
    assert cl.normalizar_url_host(entrada) == esperado


@pytest.mark.parametrize("entrada", [
    "", "   ", "ftp://10.0.0.1", "file:///etc/passwd", "http://user:" + "senha" + "@10.0.0.1:11434",
    "http://10.0.0.1:11434/api/tags", "http://10.0.0.1:11434?x=1", "http://:11434",
    "http://10.0.0.1:99999", "javascript:alert(1)",
    # IP link-local com ponto final: o resolvedor aceita, a checagem não pode deixar passar
    "http://169.254.169.254.:80", "169.254.169.254.",
    # Colchete sem par ou sem IPv6 dentro: o urlparse levantava ValueError e a rota dava 500
    "http://[::1", "http://[100.64.0.10]:11434", "[mini-pc]:11434",
])
def test_url_de_host_invalida(entrada):
    with pytest.raises(cl.ValorInvalido):
        cl.normalizar_url_host(entrada)


_SO_ESTE_COMPUTADOR = ('O host local precisa ser este computador: use 127.0.0.1 ou localhost (no Docker, '
                       'host.docker.internal). Para usar o Ollama de outro dispositivo, escolha "Host remoto '
                       'pela Tailscale".')


@pytest.mark.parametrize("entrada, esperado", [
    ("127.0.0.1:11500", "http://127.0.0.1:11500"),
    ("http://127.10.0.1", "http://127.10.0.1:11434"),               # toda a faixa 127.0.0.0/8
    ("localhost", "http://localhost:11434"),
    ("https://LOCALHOST.:8443", "https://localhost:8443"),          # sem o ponto final do nome
    ("127.0.0.1.:11500", "http://127.0.0.1:11500"),
    ("http://app.localhost:11500", "http://app.localhost:11500"),
    ("http://[::1]:11500", "http://[::1]:11500"),
    ("http://[::ffff:127.0.0.1]:11434", "http://[::ffff:127.0.0.1]:11434"),
    ("http://host.docker.internal:11434", "http://host.docker.internal:11434"),  # o Docker chega à máquina
])
def test_host_local_e_este_computador(entrada, esperado):
    assert cl.normalizar_url_host_local(entrada) == esperado


@pytest.mark.parametrize("entrada", [
    "http://192.168.1.10:11434", "10.0.0.5", "8.8.8.8:11434",          # rede de casa e internet
    "http://nas.lan:11434", "https://ollama.exemplo.com", "nas",        # nomes da rede de casa e da internet
    "100.64.0.50:11434", "http://[fd7a:115c:a1e0::1]:11434",             # Tailscale: é o host remoto
    "http://mini-pc.tail1234.ts.net:11434",
    "localhost.exemplo.com", "127.0.0.1.nip.io", "host.docker.internal.exemplo.com",
    "http://[::127.0.0.1]:11434",                                        # IPv4 compatível: não é o loopback
])
def test_host_local_fora_deste_computador_e_recusado(entrada):
    with pytest.raises(cl.ValorInvalido) as erro:
        cl.normalizar_url_host_local(entrada)
    assert str(erro.value) == _SO_ESTE_COMPUTADOR


def test_host_local_invalido_mantem_a_mensagem_da_url():
    with pytest.raises(cl.ValorInvalido, match="^Informe o endereço do host.$"):
        cl.normalizar_url_host_local("  ")
    with pytest.raises(cl.ValorInvalido, match=r"^Use um endereço http:// ou https://\.$"):
        cl.normalizar_url_host_local("ftp://127.0.0.1")


@pytest.mark.parametrize("url, deste", [
    ("http://127.0.0.1:11434", True), ("http://127.0.0.1:19", True), ("127.0.0.1:11500", True),
    ("localhost", True), ("http://LOCALHOST.:11434/", True), ("https://app.localhost:8443", True),
    ("http://[::1]:11434", True), ("http://[::ffff:127.0.0.1]:11434", True),
    ("http://host.docker.internal:11434", True),
    ("http://192.168.1.10:11434", False), ("10.0.0.5", False), ("http://nas.lan:11434", False),
    ("http://100.64.0.5:11434", False), ("http://mini-pc.tail1234.ts.net:11434", False),
    ("http://localhost.exemplo.com:11434", False), ("http://host.docker.internal.exemplo.com", False),
    ("http://[::1", False), ("http://:11434", False), ("", False), ("   ", False), (None, False),
    ("http://127.0.0.1:1234/v1", True),                       # com caminho: LM Studio e desminificador
    # Barra invertida antes do @: o urlparse lê 127.0.0.1, e o cliente HTTP conecta em 100.64.0.5.
    ("http://100.64.0.5:11434\\@127.0.0.1", False), ("http://100.64.0.5:11434\\@127.0.0.1:11434", False),
    ("http://100.64.0.5:1234\\@127.0.0.1/v1", False), ("http://127.0.0.1:11434\\x", False),
    ("http://127.0.0.1@100.64.0.5:11434", False), ("http://usuario@127.0.0.1:11434", False),
    ("ftp://127.0.0.1", False), ("file://localhost/etc", False),
    ("http://127.0.0.1:11434 http://100.64.0.5", False), ("http://127.0.0.1\t:11434", False),
    ("http://127.0.0.1:porta", False), ("http://127.1:11434", False),
])
def test_url_e_deste_computador(url, deste):
    """A regra do host local para um valor que não passou pela aba (o .env e o
    arquivo): a mesma de e_este_computador, lida da URL do jeito que o cliente
    HTTP a lê."""
    assert cl.url_e_deste_computador(url) is deste


@pytest.mark.parametrize("valor, em_uso", [
    ("http://127.0.0.1:11434", "http://127.0.0.1:11434"),
    ("  http://127.0.0.1:19  ", "http://127.0.0.1:19"),
    ("http://[::1]:11434", "http://[::1]:11434"),
    ("http://[::ffff:127.0.0.1]:11434", "http://[::ffff:127.0.0.1]:11434"),
    ("http://host.docker.internal:11434", "http://host.docker.internal:11434"),
    ("https://app.localhost:8443", "https://app.localhost:8443"),
    # Sem esquema, o cliente HTTP recusava o endereço e o host local nunca respondia.
    ("localhost:11434", "http://localhost:11434"), ("127.0.0.1:11500", "http://127.0.0.1:11500"),
    ("localhost.:11434", "http://localhost:11434"),
    # Sem porta, continua sem porta: vale a do esquema, como sempre foi no .env.
    ("localhost", "http://localhost"), ("http://127.0.0.1", "http://127.0.0.1"),
    ("https://127.0.0.1", "https://127.0.0.1"),
    # O ponto final do nome e a barra do fim saem.
    ("http://LOCALHOST.:11434/", "http://localhost:11434"), ("http://127.0.0.1.:11434", "http://127.0.0.1:11434"),
    # Não vale: outra máquina, ou um endereço que a aba também recusa.
    ("http://192.168.1.10:11434", None), ("http://mini-pc.tail1234.ts.net:11434", None),
    ("http://100.64.0.5:11434\\@127.0.0.1", None), ("http://127.0.0.1@100.64.0.5:11434", None),
    ("ftp://127.0.0.1", None), ("http://127.0.0.1:11434/v1", None), ("http://127.0.0.1:11434?x=1", None),
    ("http://usuario@127.0.0.1:11434", None), ("http://127.1:11434", None), ("http://[::1", None),
    ("http://127.0.0.1:0", None), ("", None), ("   ", None), (None, None),
])
def test_url_do_host_local(valor, em_uso):
    """O valor do .env ou do arquivo só vale como host local se passar pela
    validação da aba, e o endereço em uso é montado com as partes conferidas:
    o cliente HTTP (requests) lê nele o mesmo host que a regra leu."""
    import requests
    from urllib3.util import parse_url

    assert cl.url_do_host_local(valor) == em_uso
    if em_uso is not None:
        pedido = requests.Request("GET", em_uso + "/api/tags").prepare().url
        assert cl.e_este_computador(parse_url(pedido).host)
        assert cl.url_e_deste_computador(em_uso)


_PADRAO = "http://127.0.0.1:11434"
_IGNORADO = ('{origem} não é um endereço deste computador e foi ignorado. O host local em uso é {url}. '
             'Para usar o Ollama de outra máquina, escolha "Host remoto pela Tailscale" na aba Conexões.')
_DO_ENV, _DO_ARQUIVO = "O OLLAMA_LOCAL_URL do .env", "O host local salvo em configuracao_local.json"


@pytest.mark.parametrize("salva, env, url, fonte, ignorados", [
    ("", "", _PADRAO, "padrao", []),
    ("", "http://127.0.0.1:19", "http://127.0.0.1:19", "env", []),
    ("http://127.0.0.1:11500", "http://127.0.0.1:19", "http://127.0.0.1:11500", "arquivo", []),
    ("", "http://host.docker.internal:11434", "http://host.docker.internal:11434", "env", []),
    # Outra máquina no .env: vale o padrão, ou o endereço salvo na aba.
    ("", "http://192.168.1.10:11434", _PADRAO, "padrao", [_DO_ENV]),
    ("", "http://mini-pc.tail1234.ts.net:11434", _PADRAO, "padrao", [_DO_ENV]),
    ("http://localhost:11500", "http://100.64.0.5:11434", "http://localhost:11500", "arquivo", [_DO_ENV]),
    # Outra máquina no arquivo (salva antes da regra): vale o .env, ou o padrão.
    ("http://100.64.0.5:11434", "http://127.0.0.1:19", "http://127.0.0.1:19", "env", [_DO_ARQUIVO]),
    ("http://100.64.0.5:11434", "", _PADRAO, "padrao", [_DO_ARQUIVO]),
    ("http://100.64.0.5:11434", "http://10.0.0.9:11434", _PADRAO, "padrao", [_DO_ARQUIVO, _DO_ENV]),
    (None, None, _PADRAO, "padrao", []),
    # Sem esquema: entra em uso com http://, sem o ponto final do nome.
    ("", "localhost.:11434", "http://localhost:11434", "env", []),
    ("127.0.0.1:11500", "", "http://127.0.0.1:11500", "arquivo", []),
    # O que a aba recusa também não vale aqui: a barra invertida antes do @
    # (o cliente HTTP conectaria em 100.64.0.5), outro esquema e um caminho.
    ("http://100.64.0.5:11434\\@127.0.0.1", "http://127.0.0.1:19", "http://127.0.0.1:19", "env", [_DO_ARQUIVO]),
    ("", "http://100.64.0.5:11434\\@127.0.0.1", _PADRAO, "padrao", [_DO_ENV]),
    ("", "ftp://127.0.0.1", _PADRAO, "padrao", [_DO_ENV]),
    ("http://127.0.0.1:11434/v1", "ftp://127.0.0.1", _PADRAO, "padrao", [_DO_ARQUIVO, _DO_ENV]),
])
def test_host_local_em_uso_e_sempre_este_computador(arquivo, salva, env, url, fonte, ignorados):
    """O único lugar que decide o host local: o salvo, senão o do .env, senão o
    padrão, ignorando o que não for deste computador. Cada valor ignorado ganha
    um aviso, que não repete o valor."""
    resultado = cl.host_local_em_uso(salva, env)
    assert resultado == {"url": url, "fonte": fonte, "nome_salvo": "",
                         "avisos": [_IGNORADO.format(origem=o, url=url) for o in ignorados]}
    assert cl.url_e_deste_computador(resultado["url"])
    assert cl.URL_HOST_LOCAL_PADRAO == _PADRAO


@pytest.mark.parametrize("salva, vale", [
    ("http://127.0.0.1:11500", "Meu PC"),
    ("", "Meu PC"),                              # nome sem endereço: rotula o host do .env ou o padrão
    ("http://192.168.1.10:11434", ""),           # era o nome da outra máquina
    ("http://100.64.0.5:11434\\@127.0.0.1", ""),
])
def test_nome_salvo_com_o_endereco_ignorado_tambem_e_ignorado(arquivo, salva, vale):
    assert cl.host_local_em_uso(salva, "http://127.0.0.1:19", "  Meu PC ")["nome_salvo"] == vale


_REMOTO_E_O_LOCAL = ('O host remoto configurado é o próprio host local ({url}) e foi ignorado: a análise usa '
                     'só o host local. Para usar o Ollama de outra máquina, escolha "Host remoto pela '
                     'Tailscale" na aba Conexões.')


@pytest.mark.parametrize("remoto, local, e_o_local", [
    ("http://127.0.0.1:11434", "http://127.0.0.1:11434", True),
    ("http://localhost:11434/", "http://127.0.0.1:11434", True),       # o do .env, escrito de outro jeito
    ("http://127.0.0.1:11500", "http://127.0.0.1:11434", False),      # outra porta deste computador
    ("http://100.64.0.5:11434", "http://127.0.0.1:11434", False),
    ("http://mini-pc.tail1234.ts.net:11434", "http://localhost:11434", False),
    ("", "http://127.0.0.1:11434", False),                            # sem host remoto
])
def test_host_remoto_em_uso_nunca_e_o_host_local(remoto, local, e_o_local):
    """O host remoto escolhido que é o próprio host local fica fora de uso, com
    a frase que explica; qualquer outro vale como está."""
    esperado = ({"url": "", "nome": "", "avisos": [_REMOTO_E_O_LOCAL.format(url=local)]} if e_o_local
                else {"url": remoto, "nome": "GPU do lab", "avisos": []})
    assert cl.host_remoto_em_uso(remoto, "GPU do lab", local) == esperado


def test_nome_validado():
    assert cl.validar_nome("  Meu   Mini PC ") == "Meu Mini PC"
    assert cl.validar_nome(None) == ""
    with pytest.raises(cl.ValorInvalido):
        cl.validar_nome("x" * 61)


def test_chave_validada():
    assert cl.validar_chave_openrouter("  sk-or-v1-abc  ") == "sk-or-v1-abc"  # pragma: allowlist secret
    for ruim in ("", "sk-or com espaço", "x" * 301):
        with pytest.raises(cl.ValorInvalido):
            cl.validar_chave_openrouter(ruim)


# ------------------------------------------------------------ nomes automáticos

def test_nome_de_host_local_e_o_nome_deste_computador(monkeypatch):
    monkeypatch.setattr(cl.socket, "gethostname", lambda: "PC-DO-GRUPO.local")
    assert cl.nome_automatico_host("http://127.0.0.1:11434", "host_local") == "PC-DO-GRUPO"
    assert cl.nome_automatico_host("http://localhost:11434", "host_local") == "PC-DO-GRUPO"


def test_nome_de_host_por_nome_de_maquina():
    assert cl.nome_automatico_host("http://pc-remoto.tail1234.ts.net:11434") == "pc-remoto"


def test_nome_de_host_por_dns_reverso(monkeypatch):
    monkeypatch.setattr(cl.socket, "gethostbyaddr",
                        lambda ip: ("estacao-gpu.tail1234.ts.net", [], [ip]))
    assert cl.nome_automatico_host("http://100.64.0.10:11434") == "estacao-gpu"


def test_nome_de_host_sem_dns_reverso_e_generico(monkeypatch):
    def _falha(ip):
        raise socket.herror("sem nome")
    monkeypatch.setattr(cl.socket, "gethostbyaddr", _falha)
    assert cl.nome_automatico_host("http://100.64.0.10:11434") == "Host remoto"


def test_dns_reverso_lento_nao_trava(monkeypatch):
    import time

    monkeypatch.setattr(cl.socket, "gethostbyaddr", lambda ip: time.sleep(5) or ("x", [], []))
    inicio = time.monotonic()
    assert cl.nome_automatico_host("http://100.64.0.10:11434", timeout_s=0.2) == "Host remoto"
    assert time.monotonic() - inicio < 1.5


def test_url_malformada_do_env_ganha_o_nome_generico():
    """O .env não passa pela validação da aba: com o colchete sem par, a aba dava 500."""
    assert cl.nome_automatico_host("http://[::1") == "Host remoto"
    assert cl.nome_automatico_host("http://[100.64.0.10]:11434", "host_local") == "Este computador"


def test_nome_automatico_da_chave_e_mascara():
    assert cl.nome_automatico_chave("sk-or-v1-0123456789abcd") == "OpenRouter (…abcd)"  # pragma: allowlist secret
    assert cl.mascarar_chave("sk-or-v1-0123456789abcd") == "sk-or-…abcd"  # pragma: allowlist secret
    assert cl.mascarar_chave("") == ""
    assert cl.mascarar_chave("curta") == "…"
    assert "0123456789" not in cl.mascarar_chave("sk-or-v1-0123456789abcd")  # pragma: allowlist secret


# ------------------------------------------------------------ Tailscale

def test_este_dispositivo_no_arquivo_e_normalizado(arquivo):
    assert cl._vazio()["tailscale_este_dispositivo"] == "" and cl.VERSAO == 2
    assert cl.ler()["tailscale_este_dispositivo"] == ""  # arquivo ausente
    for bruto, esperado in [("  pc-do-grupo  ", "pc-do-grupo"), (42, ""), (None, ""), (["pc-do-grupo"], ""),
                            ("a" * 253, "a" * 253), ("a" * 254, "")]:
        arquivo.write_text(json.dumps({"hosts_remotos": [], "tailscale_este_dispositivo": bruto}),
                           encoding="utf-8")
        assert cl.ler()["tailscale_este_dispositivo"] == esperado, bruto
    # Arquivo gravado antes do campo existir: vale vazio, e o resto continua lá.
    arquivo.write_text(json.dumps({"versao": 2, "hosts_remotos": [_host()]}), encoding="utf-8")
    assert cl.ler()["tailscale_este_dispositivo"] == ""
    cl.gravar({**cl.ler(), "tailscale_este_dispositivo": "pc-do-grupo"})
    gravado = json.loads(arquivo.read_text(encoding="utf-8"))
    assert gravado["tailscale_este_dispositivo"] == "pc-do-grupo" and gravado["versao"] == 2
    assert cl.ler()["hosts_remotos"] == [_host()]


@pytest.mark.parametrize("entrada, esperado", [
    ("100.64.0.10", "100.64.0.10"),
    ("  100.127.255.255  ", "100.127.255.255"),       # o fim da faixa 100.64.0.0/10
    ("100.64.0.10.", "100.64.0.10"),
    ("fd7a:115c:a1e0::1", "fd7a:115c:a1e0::1"),
    ("[FD7A:115C:A1E0:0000::1]", "fd7a:115c:a1e0::1"),
    ("fd7a:115c:a1e0:ffff:ffff:ffff:ffff:ffff", "fd7a:115c:a1e0:ffff:ffff:ffff:ffff:ffff"),
    ("::ffff:100.64.0.10", "100.64.0.10"),            # IPv4 mapeado em IPv6 vale como o IPv4
    ("Mini-PC.tail1234.ts.net.", "mini-pc.tail1234.ts.net"),
    ("gpu.Gato-Crocodilo.TS.NET", "gpu.gato-crocodilo.ts.net"),  # tailnet com nome em palavras
    ("a.b.ts.net", "a.b.ts.net"),                     # o mínimo: dispositivo, tailnet, ts e net
    ("servico.mini-pc.tail1234.ts.net", "servico.mini-pc.tail1234.ts.net"),
])
def test_id_tailscale_valido(entrada, esperado):
    assert cl.validar_id_tailscale(entrada, "ID na Tailscale") == esperado


_FORA = ("Esse IP não é da Tailscale. Use o IP 100.x.y.z que a Tailscale mostra para o "
         "dispositivo, ou o nome completo dele, terminado em .ts.net.")
_DESTE = "Esse é o endereço deste computador: para ele, use o host local."
_SO_NOME = "Coloque só o nome ou o IP; a porta tem campo próprio."
_PONTOS = "Escreva o IP no formato com pontos (ex.: 100.64.0.10)."
_ZONA = ("Tire a zona do IPv6 (o trecho a partir do %): use o IP que a Tailscale mostra para "
         "o dispositivo, ou o nome completo dele, terminado em .ts.net.")
_IPV6 = ("Esse IPv6 não é válido: use o IP que a Tailscale mostra para o dispositivo, ou o nome "
         "completo dele, terminado em .ts.net.")
_NOME = "Nome de host inválido: use letras, números, hífen e pontos."
_NOME_FORA = ("Esse nome não é da Tailscale. Use o nome completo terminado em .ts.net (como "
              "mini-pc.tail1234.ts.net) ou o IP 100.x.y.z.")
# O nome curto é resolvido de novo a cada análise e, com a Tailscale desligada,
# pode ser achado pela rede de casa. O nome completo só existe na MagicDNS.
_CURTO = ("Use o IP 100.x.y.z ou o nome completo terminado em .ts.net (como mini-pc.tail1234.ts.net). "
          "Um nome curto pode ser achado na rede de casa quando a Tailscale está desligada.")
_INCOMPLETO = ("Esse nome está incompleto. Use o nome completo que a Tailscale mostra para o "
               "dispositivo (como mini-pc.tail1234.ts.net) ou o IP 100.x.y.z.")
_MENSAGENS = (_FORA, _DESTE, _SO_NOME, _PONTOS, _ZONA, _IPV6, _NOME, _NOME_FORA, _CURTO, _INCOMPLETO)


@pytest.mark.parametrize("entrada, mensagem", [
    ("", "Informe o ID na Tailscale."), ("   ", "Informe o ID na Tailscale."),
    (None, "Informe o ID na Tailscale."),
    ("192.168.1.10", _FORA), ("10.0.0.5", _FORA), ("8.8.8.8", _FORA),
    ("100.128.0.1", _FORA), ("100.63.255.255", _FORA),          # vizinhos da faixa 100.64.0.0/10
    ("169.254.169.254", _FORA), ("fe80::1", _FORA),               # link-local
    ("fd7a:115c:a1e1::1", _FORA),                                 # fora de fd7a:115c:a1e0::/48
    ("::ffff:192.168.1.10", _FORA), ("0.0.0.0", _FORA), ("::", _FORA), ("224.0.0.1", _FORA),
    ("127.0.0.1", _DESTE), ("127.10.0.1", _DESTE), ("::1", _DESTE), ("[::1]", _DESTE),
    ("::ffff:127.0.0.1", _DESTE), ("localhost", _DESTE), ("LOCALHOST.", _DESTE),
    ("app.localhost", _DESTE),
    ("mini-pc:11434", _SO_NOME), ("100.64.0.10:11434", _SO_NOME), ("mini-pc:", _SO_NOME),
    ("[fd7a:115c:a1e0::1]:11434", _SO_NOME), ("fd7a:115c:a1e0::1:11434", _SO_NOME),
    ("http://mini-pc", _SO_NOME), ("mini-pc/api", _SO_NOME), ("eu@mini-pc", _SO_NOME),
    ("mini pc", _SO_NOME),
    ("1681915914", _PONTOS),                                      # 100.64.0.10 em decimal
    ("0x64.0x40.0.0xa", _PONTOS), ("0144.0100.0.012", _PONTOS),   # hexadecimal e octal
    ("100.64.10", _PONTOS),
    ("fe80::1%eth0", _ZONA), ("[fd7a:115c:a1e0::1%3]", _ZONA), ("fd7a:115c:a1e0::1%25eth0", _ZONA),
    ("fd7a::1::2", _IPV6), ("[mini-pc]", _IPV6), ("[fd7a::1", _IPV6), ("[fd7a::1]x", _IPV6),
    ("mini_pc", _NOME), ("-mini", _NOME), ("a" * 64, _NOME), ("mini%pc", _NOME),
    ("x." * 127 + "x", _NOME),                                    # 255 caracteres: passa do limite de 253
    ("mini-pc..tail1234.ts.net", _NOME),                          # rótulo vazio
    # Nome com ponto fora da MagicDNS: por ele, o código iria sem a criptografia da Tailscale.
    ("nas.lan", _NOME_FORA), ("impressora.local", _NOME_FORA), ("exemplo.com", _NOME_FORA),
    ("192.168.1.10.nip.io", _NOME_FORA), ("10.0.0.5.sslip.io", _NOME_FORA),
    ("mini-pc.ts.net.exemplo.com", _NOME_FORA), ("mini-pc.tailscale.net", _NOME_FORA),
    # Nome curto: pode sair pela rede de casa quando a Tailscale está desligada.
    ("mini-pc", _CURTO), ("MINI-PC.", _CURTO), ("pc-do-grupo", _CURTO), ("gpu-lab", _CURTO),
    # Nome que termina em .ts.net, mas sem o dispositivo ou sem a tailnet.
    ("tail1234.ts.net", _INCOMPLETO), ("mini-pc.ts.net", _INCOMPLETO), ("x.ts.net", _INCOMPLETO),
    ("ts.net", _INCOMPLETO), ("TS.NET.", _INCOMPLETO),
])
def test_id_tailscale_invalido_sem_repetir_o_valor(entrada, mensagem):
    with pytest.raises(cl.ValorInvalido) as erro:
        cl.validar_id_tailscale(entrada, "ID na Tailscale")
    # A mensagem é sempre um texto fixo: nada do que foi digitado entra nela.
    assert str(erro.value) == mensagem
    assert isinstance(erro.value, cl.EnderecoDesteComputador) is (mensagem == _DESTE)
    assert isinstance(erro.value, cl.AlemDoNomeOuIp) is (mensagem == _SO_NOME)
    texto = entrada.strip().lower().rstrip(".") if isinstance(entrada, str) else ""
    if texto and not any(texto in fixa.lower() for fixa in _MENSAGENS):
        # (mini-pc e tail1234.ts.net fazem parte do exemplo fixo das mensagens)
        assert entrada.strip() not in str(erro.value)


def test_rotulo_entra_so_na_mensagem_de_campo_vazio():
    with pytest.raises(cl.ValorInvalido, match=r"^Informe o ID deste dispositivo na Tailscale\.$"):
        cl.validar_id_tailscale("", "ID deste dispositivo na Tailscale")


@pytest.mark.parametrize("ip, da_tailscale", [
    ("100.64.0.0", True), ("100.127.255.255", True), ("100.100.100.100", True),
    ("100.63.255.255", False), ("100.128.0.0", False), ("192.168.0.5", False),
    ("fd7a:115c:a1e0::1", True), ("fd7a:115c:a1e0:ffff::1", True), ("fd7a:115c:a1e1::1", False),
    ("::ffff:100.64.0.10", True), ("fe80::1", False), ("mini-pc", False), (None, False),
])
def test_ip_da_tailscale(ip, da_tailscale):
    assert cl.ip_da_tailscale(ip) is da_tailscale


@pytest.mark.parametrize("id_, porta, url", [
    ("100.64.0.10", None, "http://100.64.0.10:11434"),
    ("100.64.0.10", 8080, "http://100.64.0.10:8080"),
    ("fd7a:115c:a1e0::1", None, "http://[fd7a:115c:a1e0::1]:11434"),
    ("[fd7a:115c:a1e0::1]", 1, "http://[fd7a:115c:a1e0::1]:1"),
    ("pc-do-grupo.tail1234.ts.net", 65535, "http://pc-do-grupo.tail1234.ts.net:65535"),
    ("mini-pc.tail1234.ts.net", None, "http://mini-pc.tail1234.ts.net:11434"),
])
def test_url_do_dispositivo(id_, porta, url):
    assert cl.url_do_dispositivo(id_, porta) == url


@pytest.mark.parametrize("porta", [0, 65536, -1, True, "11434", 1.5])
def test_url_do_dispositivo_recusa_porta_invalida(porta):
    with pytest.raises(cl.ValorInvalido, match=r"^Use uma porta de 1 a 65535\.$"):
        cl.url_do_dispositivo("100.64.0.10", porta)


# A janela não aceita mais o nome curto, mas ele ainda pode vir de um item salvo
# antes dessa regra (ou do .env): a comparação continua valendo para ele.
@pytest.mark.parametrize("a, b, igual", [
    ("mini-pc", "mini-pc", True),
    ("Mini-PC", "mini-pc.", True),
    ("mini-pc", "mini-pc.tail1234.ts.net", True),              # nome curto e completo da MagicDNS
    ("MINI-PC.tail1234.ts.net", "mini-pc", True),
    ("mini-pc.tail1234.ts.net", "Mini-PC.Tail1234.ts.net.", True),
    ("mini-pc.tail1234.ts.net", "mini-pc.tail9999.ts.net", False),  # outra rede Tailscale
    ("mini-pc", "mini-pc2", False),
    ("mini-pc", "outro.tail1234.ts.net", False),
    ("100.64.0.10", "100.64.0.10", True),
    ("100.64.0.10", "::ffff:100.64.0.10", True),
    ("fd7a:115c:a1e0::1", "[FD7A:115C:A1E0:0:0:0:0:1]", True),
    ("100.64.0.10", "100.64.0.11", False),
    ("100.64.0.10", "mini-pc", False),                         # IP x nome: só o DNS saberia
    ("fd7a::1", "fd7a::1.exemplo", False),
    ("", "", False), ("", "mini-pc", False), (None, "mini-pc", False),
])
def test_mesmo_dispositivo(a, b, igual):
    assert cl.mesmo_dispositivo(a, b) is igual
    assert cl.mesmo_dispositivo(b, a) is igual
