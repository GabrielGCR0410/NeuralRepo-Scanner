"""Conexões salvas pela interface: hosts Ollama remotos, chaves do OpenRouter.

Na aba Conexões o usuário mantém uma lista de hosts Ollama remotos (por exemplo,
outra máquina da rede ou da tailnet) e uma lista de chaves do OpenRouter, cada
item com um nome. Ele escolhe qual usar, edita, apaga e acrescenta. O host local
e a permissão de nuvem também ficam aqui. Nada disso vai para o código: tudo
fica em `configuracao_local.json`, na pasta da aplicação, que está no .gitignore
e no .dockerignore.

O host remoto costuma ser outro dispositivo do usuário na mesma rede Tailscale
(a VPN que liga os aparelhos dele). A janela "Host remoto pela Tailscale" guarda
o ID deste dispositivo e o de cada dispositivo remoto: o IP que a Tailscale
mostra ou o nome completo na MagicDNS (o DNS interno da Tailscale), terminado em
.ts.net. Nada aqui consulta a Tailscale ou o DNS: validar_id_tailscale só
confere o formato, o domínio da MagicDNS e as faixas de IP. Os IPs para os
quais um nome aponta são conferidos ao salvar, em services/conexoes.

O host local é sempre este computador, o que roda a aplicação. O endereço
digitado na interface é conferido ao salvar (normalizar_url_host_local). O
OLLAMA_LOCAL_URL do .env e um endereço já salvo no arquivo são conferidos
quando entram em uso (host_local_em_uso): o que não for deste computador é
ignorado, com aviso. Para usar outro dispositivo, o caminho é a Tailscale. O
host remoto em uso nunca é o próprio host local (host_remoto_em_uso).

Precedência do que está em uso: o item escolhido na interface; se nenhum foi
escolhido, o .env; senão, o padrão do código (sem host remoto, host local em
127.0.0.1:11434, sem chave). "nenhum" é uma escolha explícita: não usar host
remoto ou chave, mesmo que o .env tenha um.

Quando o nome fica vazio, o sistema preenche: o nome da máquina na rede (DNS
reverso, que na Tailscale devolve o nome do dispositivo), o nome deste
computador para endereços locais, ou um rótulo genérico.

Este módulo não importa `backend.config`: o config.py o usa no boot para ler o
arquivo antes de definir as constantes.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

VERSAO = 2
_PASTA_APP = Path(__file__).resolve().parent.parent

NOME_PADRAO = {
    "host_remoto": "Host remoto",
    "host_local": "Este computador",
    "openrouter": "OpenRouter",
}
NENHUM = "nenhum"          # escolha explícita de não usar host remoto / chave
MAX_ITENS = 50             # por lista; evita um arquivo sem limite

_lock = threading.RLock()


def caminho() -> Path:
    """Arquivo da configuração local (NEURALREPO_CONFIG_LOCAL_PATH muda o lugar)."""
    return Path(os.getenv("NEURALREPO_CONFIG_LOCAL_PATH") or _PASTA_APP / "configuracao_local.json")


def agora_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def novo_id(prefixo: str) -> str:
    return f"{prefixo}_{secrets.token_hex(4)}"


# ---------------------------------------------------------------------------
# Leitura e gravação
# ---------------------------------------------------------------------------

def _vazio() -> dict:
    return {"versao": VERSAO, "hosts_remotos": [], "host_remoto_ativo": None,
            "host_local": {}, "chaves_openrouter": [], "chave_openrouter_ativa": None,
            "nuvem_permitida": None, "tailscale_este_dispositivo": ""}


_CAMPOS_ITEM = {
    "hosts_remotos": ("id", "nome", "nome_automatico", "url", "criado_em", "atualizado_em", "usado_em"),
    "chaves_openrouter": ("id", "nome", "nome_automatico", "api_key", "criado_em", "atualizado_em", "usado_em"),
}
_CAMPO_VALOR = {"hosts_remotos": "url", "chaves_openrouter": "api_key"}


def _texto(v) -> str:
    return v.strip() if isinstance(v, str) else ""


def _normalizar_lista(bruto, lista: str) -> list[dict]:
    itens, vistos = [], set()
    for b in bruto if isinstance(bruto, list) else []:
        if not isinstance(b, dict):
            continue
        item = {k: _texto(b.get(k)) for k in _CAMPOS_ITEM[lista] if k != "nome_automatico"}
        item["nome_automatico"] = bool(b.get("nome_automatico"))
        if not item["id"] or not item[_CAMPO_VALOR[lista]] or item["id"] in vistos:
            continue
        vistos.add(item["id"])
        itens.append(item)
    return itens[:MAX_ITENS]


def _id_migrado(prefixo: str, valor: str) -> str:
    """Id estável para um item migrado: o mesmo arquivo v1 dá o mesmo id em toda
    leitura (com id aleatório, Usar/Editar/Apagar relíam o arquivo e davam 404)."""
    return f"{prefixo}_{hashlib.sha256(valor.encode('utf-8')).hexdigest()[:8]}"


def _migrar_v1(bruto: dict, dados: dict) -> None:
    """Formato da primeira versão (um host e uma chave, sem lista)."""
    host = bruto.get("host_remoto")
    if isinstance(host, dict) and _texto(host.get("url")):
        item = {"id": _id_migrado("h", _texto(host.get("url"))), "nome": _texto(host.get("nome")), "nome_automatico": False,
                "url": _texto(host.get("url")), "criado_em": "", "atualizado_em": "", "usado_em": ""}
        dados["hosts_remotos"].append(item)
        dados["host_remoto_ativo"] = item["id"]
    chave = bruto.get("openrouter")
    if isinstance(chave, dict) and _texto(chave.get("api_key")):
        item = {"id": _id_migrado("k", _texto(chave.get("api_key"))), "nome": _texto(chave.get("nome")), "nome_automatico": False,
                "api_key": _texto(chave.get("api_key")), "criado_em": "", "atualizado_em": "",
                "usado_em": ""}
        dados["chaves_openrouter"].append(item)
        dados["chave_openrouter_ativa"] = item["id"]


class ArquivoIlegivel(RuntimeError):
    """O arquivo existe, mas não pôde ser lido. A mensagem vai para a interface."""


def _ilegivel(arq: Path, motivo: str) -> ArquivoIlegivel:
    return ArquivoIlegivel(
        f"Não foi possível ler {arq.name} ({motivo}). Corrija ou apague o arquivo e "
        "reinicie o servidor. Até lá, nada é gravado nele, nenhum host remoto ou chave "
        "salvos são usados e a nuvem fica desligada.")


def ler() -> dict:
    """Conteúdo do arquivo, normalizado. Arquivo ausente = vazio.

    Arquivo que existe e não pode ser lido (JSON quebrado, sem permissão, raiz que
    não é um objeto) levanta ArquivoIlegivel. Tratá-lo como vazio faria o boot
    voltar ao .env sem aviso (inclusive ligando a nuvem que a interface tinha
    desligado) e a próxima gravação apagaria todos os hosts e chaves salvos.
    O BOM que o Bloco de Notas antigo põe no início é aceito.
    """
    dados = _vazio()
    arq = caminho()
    if not arq.is_file():
        return dados
    try:
        bruto = json.loads(arq.read_text(encoding="utf-8-sig"))
    except OSError as e:
        raise _ilegivel(arq, e.strerror or type(e).__name__) from None
    except ValueError as e:
        raise _ilegivel(arq, f"JSON inválido: {e}") from None
    if not isinstance(bruto, dict):
        raise _ilegivel(arq, "o conteúdo não é um objeto JSON")
    if "hosts_remotos" not in bruto and "chaves_openrouter" not in bruto:
        _migrar_v1(bruto, dados)
    else:
        for lista in _CAMPOS_ITEM:
            dados[lista] = _normalizar_lista(bruto.get(lista), lista)
    for lista, campo_ativo in (("hosts_remotos", "host_remoto_ativo"),
                               ("chaves_openrouter", "chave_openrouter_ativa")):
        ativo = bruto.get(campo_ativo, dados[campo_ativo])
        ids = {i["id"] for i in dados[lista]}
        if ativo == NENHUM or (isinstance(ativo, str) and ativo in ids):
            dados[campo_ativo] = ativo
    local = bruto.get("host_local")
    if isinstance(local, dict):
        dados["host_local"] = {k: _texto(local.get(k)) for k in ("url", "nome") if _texto(local.get(k))}
    if isinstance(bruto.get("nuvem_permitida"), bool):
        dados["nuvem_permitida"] = bruto["nuvem_permitida"]
    # ID deste dispositivo na Tailscale. Um nome DNS tem até 253 caracteres:
    # mais que isso não veio da interface. Arquivo sem o campo = vazio.
    este = _texto(bruto.get("tailscale_este_dispositivo"))
    dados["tailscale_este_dispositivo"] = este if len(este) <= 253 else ""
    return dados


def gravar(dados: dict) -> Path:
    """Grava de forma atômica, legível só pelo dono quando o sistema permite."""
    arq = caminho()
    arq.parent.mkdir(parents=True, exist_ok=True)
    conteudo = json.dumps({**_vazio(), **dados, "versao": VERSAO}, ensure_ascii=False, indent=2)
    with _lock:
        fd, tmp = tempfile.mkstemp(prefix=".configuracao_local.", dir=str(arq.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(conteudo)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass  # nosec B110 - Windows ignora o modo; o arquivo fica no perfil do usuário
            os.replace(tmp, arq)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass  # nosec B110 - limpeza best-effort do temporário
            raise
    return arq


def item_por_id(dados: dict, lista: str, item_id: str) -> dict | None:
    return next((i for i in dados[lista] if i["id"] == item_id), None)


def selecao(dados: dict) -> dict:
    """O que está em uso segundo o arquivo, campo a campo.

    Para host remoto e chave: None = o arquivo não decide (vale o .env);
    {"url"/"api_key": "", "nome": ""} = "nenhum" escolhido; senão, o item ativo.
    host_local: None = .env; senão {"url": ..., "nome": ...}, com vazio quando só
    um dos dois foi salvo. nuvem_permitida: None = .env.
    """
    def _ativo(lista, campo_ativo, campo_valor):
        ativo = dados.get(campo_ativo)
        if ativo == NENHUM:
            return {campo_valor: "", "nome": ""}
        item = item_por_id(dados, lista, ativo) if ativo else None
        return {campo_valor: item[campo_valor], "nome": item["nome"]} if item else None

    local = dados.get("host_local") or {}
    return {
        "host_remoto": _ativo("hosts_remotos", "host_remoto_ativo", "url"),
        "openrouter": _ativo("chaves_openrouter", "chave_openrouter_ativa", "api_key"),
        "host_local": {"url": local.get("url", ""), "nome": local.get("nome", "")} if local else None,
        "nuvem_permitida": dados.get("nuvem_permitida"),
    }


def selecao_bloqueada() -> dict:
    """Seleção para quando o arquivo está ilegível: sem host remoto, sem chave e
    sem nuvem (fail-closed); o host local continua o do .env ou o padrão."""
    return {"host_remoto": {"url": "", "nome": ""}, "openrouter": {"api_key": "", "nome": ""},
            "host_local": None, "nuvem_permitida": False}


# ---------------------------------------------------------------------------
# Validação
# ---------------------------------------------------------------------------

class ValorInvalido(ValueError):
    """Entrada do usuário rejeitada; a mensagem vai para a interface."""


# Rótulo de nome de máquina (RFC 1123): letras, dígitos e hífen, sem hífen nas pontas.
_ROTULO_DNS = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
# Formas numéricas que não são IPv4 com pontos (decimal, hexa, octal): os
# navegadores e o libc as interpretam como IP, mas ninguém as digita de propósito.
_IP_DISFARCADO = re.compile(r"^(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+))*$", re.IGNORECASE)


def _validar_nome_de_host(host: str) -> None:
    # O ponto final ("169.254.169.254.") é aceito pelo resolvedor e não pode
    # esconder um IP da checagem abaixo.
    try:
        ip = ipaddress.ip_address(host.rstrip("."))
    except ValueError:
        ip = None
    if ip is not None:
        if ip.is_unspecified or ip.is_multicast or ip.is_link_local:
            raise ValorInvalido("Esse endereço não serve para um host Ollama "
                                "(0.0.0.0, multicast ou link-local, como 169.254.x.x).")
        return
    if _IP_DISFARCADO.match(host.rstrip(".")):
        raise ValorInvalido("Escreva o IP no formato com pontos (ex.: 100.64.0.10).")
    rotulos = host.rstrip(".").split(".")
    if len(host) > 253 or not all(_ROTULO_DNS.match(r) for r in rotulos):
        raise ValorInvalido("Nome de host inválido: use letras, números, hífen e pontos.")


def normalizar_url_host(valor: str) -> str:
    """Valida e normaliza a URL de um host Ollama: http(s)://host[:porta].

    Aceita IP privado, de tailnet ou nome de máquina, porque é o host do próprio
    usuário. Recusa credenciais na URL, caminho, consulta, esquemas que não sejam
    http ou https, nome de host com caracteres inválidos, IP em notação decimal
    ou hexadecimal e IPs que não servem para um host (0.0.0.0, multicast,
    link-local como o 169.254.169.254 de metadados de nuvem). Um nome de máquina
    não é resolvido aqui; o teste de conexão (services/conexoes.testar_host)
    confere os endereços para os quais ele aponta. Sem esquema, assume http;
    sem porta, assume 11434.
    """
    texto = (valor or "").strip()
    if not texto:
        raise ValorInvalido("Informe o endereço do host.")
    if "://" not in texto:
        texto = "http://" + texto
    try:
        partes = urlparse(texto)
    except ValueError:
        # Colchete sem par ou sem um IPv6 dentro: o urlparse recusa, e o erro
        # virava 500 nas rotas.
        raise ValorInvalido("Endereço inválido. Use colchetes só em IPv6, como em "
                            "http://[fd7a:115c:a1e0::1]:11434.") from None
    if partes.scheme not in ("http", "https"):
        raise ValorInvalido("Use um endereço http:// ou https://.")
    if partes.username or partes.password:
        raise ValorInvalido("Não coloque usuário ou senha no endereço.")
    if partes.path not in ("", "/") or partes.query or partes.fragment:
        raise ValorInvalido("Informe só o endereço e a porta, sem caminho (ex.: http://100.64.0.10:11434).")
    host = partes.hostname
    if not host:
        raise ValorInvalido("Endereço sem nome de host ou IP.")
    _validar_nome_de_host(host)
    try:
        porta = partes.port
    except ValueError:
        raise ValorInvalido("Porta inválida.") from None
    if porta == 0:
        raise ValorInvalido("Porta inválida.")
    porta = porta or 11434
    host_fmt = f"[{host}]" if ":" in host else host
    return f"{partes.scheme}://{host_fmt}:{porta}"


_MSG_HOST_LOCAL_FORA = ('O host local precisa ser este computador: use 127.0.0.1 ou localhost (no '
                        'Docker, host.docker.internal). Para usar o Ollama de outro dispositivo, '
                        'escolha "Host remoto pela Tailscale".')
# host.docker.internal é o computador que roda o Docker, visto de dentro do
# contêiner: é por ele que o servidor no Docker chega ao Ollama da máquina.
_NOMES_DESTE_COMPUTADOR = ("localhost", "host.docker.internal")


def e_este_computador(host: str) -> bool:
    """O host é este computador? IP de loopback (127.0.0.0/8 e ::1, também
    escrito como ::ffff:127.x.y.z), localhost, um nome terminado em .localhost
    ou host.docker.internal.

    É a regra do host local digitado na aba, e o scripts/verificar_modo_local.py
    usa a mesma para dizer se um host do Ollama é desta máquina."""
    host = (host or "").strip().lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if host in _NOMES_DESTE_COMPUTADOR or host.endswith(".localhost"):
        return True
    ip = _ip_ou_none(host)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip is not None and ip.is_loopback


def normalizar_url_host_local(valor: str) -> str:
    """Valida e normaliza a URL do host local digitada na interface.

    Segue as regras de normalizar_url_host, e o host precisa ser este
    computador (e_este_computador). Outro endereço (da rede de casa, da
    internet ou da Tailscale) é recusado com uma mensagem que aponta para a
    janela da Tailscale: com o host local em outra máquina, o código sairia
    deste computador sem as regras dela. O OLLAMA_LOCAL_URL do .env e o
    endereço já salvo no arquivo passam pela mesma validação quando entram em
    uso (url_do_host_local, chamada por host_local_em_uso).

    O ponto final do nome sai (localhost. vira localhost, e 127.0.0.1. vira
    127.0.0.1): com ele, o sistema trataria o endereço como um nome a procurar
    no DNS, e não como este computador.
    """
    url = normalizar_url_host(valor)
    partes = urlparse(url)
    host = partes.hostname or ""
    if not e_este_computador(host):
        raise ValorInvalido(_MSG_HOST_LOCAL_FORA)
    if host.endswith("."):
        url = f"{partes.scheme}://{host.rstrip('.')}:{partes.port}"
    return url


URL_HOST_LOCAL_PADRAO = "http://127.0.0.1:11434"

_MSG_HOST_LOCAL_IGNORADO = ('{origem} não é um endereço deste computador e foi ignorado. O host local '
                            'em uso é {url}. Para usar o Ollama de outra máquina, escolha "Host remoto '
                            'pela Tailscale" na aba Conexões.')


def url_e_deste_computador(url: str) -> bool:
    """Uma chamada HTTP a essa URL fica neste computador (e_este_computador)?

    Serve para um endereço que não passou pela validação da interface, com ou
    sem caminho (o scripts/verificar_modo_local.py confere assim cada host
    configurado). Sem esquema vale http. A leitura segue normalizar_url_host no
    que decide o destino: só http e https, sem usuário nem senha, e com um nome
    de host válido. Barra invertida, espaço e caractere de controle também dão
    False: com eles, o urlparse e o cliente HTTP cortam o endereço em lugares
    diferentes. Em "http://100.64.0.5:11434\\@127.0.0.1", o urlparse lê o host
    127.0.0.1, e o requests conecta em 100.64.0.5. Uma URL vazia, ou que não
    pode ser lida, não é deste computador.
    """
    texto = url.strip() if isinstance(url, str) else ""
    if not texto:
        return False
    if "://" not in texto:
        texto = "http://" + texto
    if "\\" in texto or any(c.isspace() or not c.isprintable() for c in texto):
        return False
    try:
        partes = urlparse(texto)
        host = partes.hostname or ""
        partes.port  # porta que não é número
        if partes.scheme not in ("http", "https") or "@" in partes.netloc or not host:
            return False
        _validar_nome_de_host(host)
    except ValueError:  # colchete sem par, porta ou nome de host inválidos
        return False
    return e_este_computador(host)


def url_do_host_local(valor: str) -> str | None:
    """Endereço que entra em uso como host local, para um valor que não veio da
    interface (o OLLAMA_LOCAL_URL do .env ou o arquivo de conexões). None
    quando o valor não vale.

    O valor passa pela mesma validação da aba (normalizar_url_host_local), que
    recusa outra máquina, usuário e senha, caminho e esquema que não seja http
    ou https. O endereço em uso é montado com as partes conferidas (esquema,
    host e porta), para o cliente HTTP ler o mesmo endereço que a regra leu:
    sem esquema, vira http://, e o ponto final do nome e a barra do fim saem.
    Sem porta, continua sem porta (vale a do esquema, 80 ou 443), como sempre
    foi no .env.
    """
    texto = valor.strip() if isinstance(valor, str) else ""
    try:
        normalizar_url_host_local(texto)
    except ValorInvalido:
        return None
    partes = urlparse(texto if "://" in texto else "http://" + texto)
    host = (partes.hostname or "").rstrip(".")
    host_fmt = f"[{host}]" if ":" in host else host
    return f"{partes.scheme}://{host_fmt}" + (f":{partes.port}" if partes.port else "")


def host_local_em_uso(url_salva: str, url_do_env: str, nome_salvo: str = "") -> dict:
    """Host local em uso: o salvo pela interface, senão o do .env, senão o padrão.

    O host local é sempre o computador que roda a aplicação. Por isso, um
    endereço que não valha como host local (url_do_host_local: outra máquina,
    ou um endereço que não pode ser lido) é ignorado, venha do arquivo de
    conexões ou do OLLAMA_LOCAL_URL do .env, e vale o próximo da ordem. É o
    único lugar que decide isso: o config.py o usa no boot, e services/conexoes,
    a cada mudança e para montar a aba.

    Devolve {"url", "fonte", "avisos", "nome_salvo"}. `fonte` diz de onde veio
    a URL: "arquivo", "env" ou "padrao". `avisos` traz uma frase para cada
    valor ignorado, pronta para o terminal e para a aba. Um valor vazio não é
    ignorado: só não foi informado. `nome_salvo` é o nome salvo que vale: com o
    endereço salvo ignorado, o nome que estava com ele também é (era o nome da
    outra máquina, e não pode aparecer neste computador). Um nome salvo sem
    endereço vale, e rotula o host do .env ou o padrão.
    """
    candidatos = {"arquivo": _texto(url_salva), "env": _texto(url_do_env)}
    lidos = {origem: url_do_host_local(valor) for origem, valor in candidatos.items() if valor}
    fonte = next((origem for origem, lido in lidos.items() if lido), "padrao")
    url = lidos.get(fonte, URL_HOST_LOCAL_PADRAO)
    nomes = {"arquivo": f"O host local salvo em {caminho().name}", "env": "O OLLAMA_LOCAL_URL do .env"}
    avisos = [_MSG_HOST_LOCAL_IGNORADO.format(origem=nomes[origem], url=url)
              for origem, lido in lidos.items() if lido is None]
    salvo_ignorado = "arquivo" in lidos and lidos["arquivo"] is None
    return {"url": url, "fonte": fonte, "avisos": avisos,
            "nome_salvo": "" if salvo_ignorado else _texto(nome_salvo)}


_MSG_HOST_REMOTO_E_O_LOCAL = ('O host remoto configurado é o próprio host local ({url}) e foi ignorado: a '
                              'análise usa só o host local. Para usar o Ollama de outra máquina, escolha '
                              '"Host remoto pela Tailscale" na aba Conexões.')


def url_comparavel(url: str) -> str:
    """Forma normalizada para comparar endereços (o do .env não passa pela
    validação da interface: pode vir sem porta, com barra ou com localhost)."""
    try:
        normal = normalizar_url_host(url)
    except ValueError:  # ValorInvalido, inclusive o do colchete malformado
        normal = (url or "").strip().rstrip("/")
    return normal.lower().replace("://localhost:", "://127.0.0.1:")


def mesma_url(a: str, b: str) -> bool:
    return bool(a) and bool(b) and url_comparavel(a) == url_comparavel(b)


def endereco_e_porta(url: str) -> tuple[str, int | None]:
    """Host (sem colchetes) e porta da URL de um host Ollama.

    Sem porta na URL (o .env pode trazê-la assim), vale a padrão do esquema, que
    é a que as chamadas ao Ollama usam. URL que não pode ser lida dá ("", None).
    """
    try:
        partes = urlparse((url or "").strip())
        host = partes.hostname or ""
    except ValueError:
        return "", None
    if not host:
        return "", None
    try:
        porta = partes.port
    except ValueError:
        return host, None
    if porta is None:
        porta = 443 if partes.scheme == "https" else 80
    return host, porta


def mesmo_host(a: str, b: str) -> bool:
    """As duas URLs são o mesmo Ollama? Vale a mesma porta no mesmo dispositivo,
    ainda que escrito de outro jeito: nome curto e completo da MagicDNS, IPv6
    com e sem zeros, IPv4 mapeado em IPv6 (::ffff:) e localhost no lugar de
    127.0.0.1. Um nome e um IP nunca contam como o mesmo (mesmo_dispositivo)."""
    if mesma_url(a, b):
        return True
    host_a, porta_a = endereco_e_porta(a)
    host_b, porta_b = endereco_e_porta(b)
    return porta_a is not None and porta_a == porta_b and mesmo_dispositivo(host_a, host_b)


def host_remoto_em_uso(url_escolhida: str, nome_escolhido: str, url_local: str) -> dict:
    """Host remoto em uso: o escolhido (na interface ou no .env), a não ser que
    seja o próprio host local.

    O host remoto em uso nunca é o host local. As rotas da aba já recusam essa
    escolha, mas o host local pode mudar sem passar por elas: quando o endereço
    do .env ou do arquivo é ignorado (host_local_em_uso), o host local cai no
    próximo da ordem, que pode ser justamente o endereço escolhido como remoto.
    Nesse caso (mesmo_host), o host remoto fica fora de uso, e a análise roda só
    no host local, em vez de chamar o mesmo Ollama duas vezes.

    Devolve {"url", "nome", "avisos"}: com o host remoto fora de uso, url e
    nome vêm vazios e `avisos` traz a frase para o terminal e para a aba.
    """
    if url_escolhida and mesmo_host(url_escolhida, url_local):
        return {"url": "", "nome": "", "avisos": [_MSG_HOST_REMOTO_E_O_LOCAL.format(url=url_local)]}
    return {"url": url_escolhida, "nome": nome_escolhido, "avisos": []}


def validar_nome(valor: str | None) -> str:
    nome = " ".join((valor or "").split())
    if len(nome) > 60:
        raise ValorInvalido("Use um nome de até 60 caracteres.")
    return nome


def validar_chave_openrouter(valor: str) -> str:
    chave = (valor or "").strip()
    if not chave:
        raise ValorInvalido("Informe a chave.")
    if any(c.isspace() for c in chave) or len(chave) > 300:
        raise ValorInvalido("Chave inválida: sem espaços e com até 300 caracteres.")
    return chave


# ---------------------------------------------------------------------------
# Dispositivos da Tailscale
# ---------------------------------------------------------------------------
# A Tailscale dá a cada dispositivo um IP fixo nestas faixas: o IPv4 sai da
# faixa CGNAT (a de endereços compartilhados entre clientes de operadora) e o
# IPv6, de um prefixo próprio. Dá também um nome na MagicDNS: curto (mini-pc) ou
# completo (mini-pc.tail1234.ts.net). O "ID na Tailscale" que a janela pede é o
# IP ou o nome completo, copiado do aplicativo da Tailscale. O nome curto não
# serve: o sistema o resolve de novo a cada análise, e com a Tailscale desligada
# o Windows pode achá-lo pela rede de casa (por LLMNR e NetBIOS, que perguntam o
# nome aos aparelhos da rede local, ou pelo DNS do roteador). Por lá, o código
# iria sem a criptografia da Tailscale. O nome completo é da MagicDNS, e a rede
# de casa não responde por ele. Consultar a Tailscale exigiria a nuvem dela e
# uma chave de API, então nada aqui faz isso.

FAIXAS_TAILSCALE = (ipaddress.ip_network("100.64.0.0/10"),
                    ipaddress.ip_network("fd7a:115c:a1e0::/48"))
PORTA_OLLAMA = 11434

_MSG_SO_NOME_OU_IP = "Coloque só o nome ou o IP; a porta tem campo próprio."
_MSG_FORA_DA_TAILSCALE = ("Esse IP não é da Tailscale. Use o IP 100.x.y.z que a Tailscale "
                          "mostra para o dispositivo, ou o nome completo dele, terminado em .ts.net.")
_MSG_NOME_FORA_DA_TAILSCALE = ("Esse nome não é da Tailscale. Use o nome completo terminado em "
                               ".ts.net (como mini-pc.tail1234.ts.net) ou o IP 100.x.y.z.")
_MSG_NOME_CURTO = ("Use o IP 100.x.y.z ou o nome completo terminado em .ts.net (como "
                   "mini-pc.tail1234.ts.net). Um nome curto pode ser achado na rede de casa "
                   "quando a Tailscale está desligada.")
_MSG_NOME_INCOMPLETO = ("Esse nome está incompleto. Use o nome completo que a Tailscale mostra "
                        "para o dispositivo (como mini-pc.tail1234.ts.net) ou o IP 100.x.y.z.")
_MSG_DESTE_COMPUTADOR = "Esse é o endereço deste computador: para ele, use o host local."
_MSG_ZONA = ("Tire a zona do IPv6 (o trecho a partir do %): use o IP que a Tailscale "
             "mostra para o dispositivo, ou o nome completo dele, terminado em .ts.net.")
_MSG_IPV6_INVALIDO = ("Esse IPv6 não é válido: use o IP que a Tailscale mostra para o "
                      "dispositivo, ou o nome completo dele, terminado em .ts.net.")
# O nome completo na MagicDNS é <dispositivo>.<tailnet>.ts.net (a tailnet é a
# rede da conta na Tailscale): pelo menos quatro rótulos. Com menos
# (tail1234.ts.net, mini-pc.ts.net), falta o dispositivo ou a tailnet. Outro
# nome com ponto (nas.lan, exemplo.com, 192.168.1.10.nip.io) é da rede de casa
# ou da internet, e por ele o código iria sem a criptografia da Tailscale.
_DOMINIO_MAGICDNS = ".ts.net"
_ROTULOS_DO_NOME_COMPLETO = 4


class EnderecoDesteComputador(ValorInvalido):
    """O ID é o endereço deste computador para ele mesmo: loopback ou localhost."""


class AlemDoNomeOuIp(ValorInvalido):
    """O ID trouxe algo além do nome ou do IP: esquema, caminho, usuário, espaço
    ou porta."""


def _ip_ou_none(texto: str):
    try:
        return ipaddress.ip_address(texto)
    except ValueError:
        return None


def ip_da_tailscale(ip) -> bool:
    """O IP está numa faixa da Tailscale? IPv4 mapeado em IPv6 vale como o IPv4."""
    try:
        ip = ipaddress.ip_address(ip)
    except (TypeError, ValueError):
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in rede for rede in FAIXAS_TAILSCALE)


def forma_do_id(valor) -> str:
    """ID na forma de comparar: minúsculas, sem ponto final e sem colchetes; IP
    na forma canônica, com o IPv4 mapeado em IPv6 convertido para o IPv4."""
    texto = valor.strip().lower().rstrip(".") if isinstance(valor, str) else ""
    if texto.startswith("[") and texto.endswith("]"):
        texto = texto[1:-1]
    ip = _ip_ou_none(texto)
    if ip is None:
        return texto
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return str(ip)


def validar_id_tailscale(valor: str, rotulo: str) -> str:
    """Confere o ID de um dispositivo na Tailscale e devolve a forma normalizada.

    Aceita um IP das faixas da Tailscale, com o IPv6 com ou sem colchetes, ou o
    nome completo na MagicDNS (mini-pc.tail1234.ts.net): terminado em .ts.net,
    com pelo menos quatro rótulos, as regras de nome de máquina da RFC 1123 e
    até 253 caracteres. Devolve em minúsculas, sem o ponto final e sem
    colchetes; o IPv4 mapeado em IPv6 (::ffff:100.64.0.10) vira o IPv4.
    Recusa o nome curto (mini-pc) e o nome incompleto (tail1234.ts.net), cada
    um com a mensagem que explica o motivo; esquema, caminho, usuário, espaço
    no meio e porta (que tem campo próprio; com AlemDoNomeOuIp); zona de IPv6;
    IP fora das faixas; nome com ponto fora do domínio .ts.net; IP em forma
    decimal, hexadecimal ou octal; e o endereço deste computador (com
    EnderecoDesteComputador). `rotulo` só entra na mensagem de campo vazio;
    nenhuma mensagem repete o valor.

    Os IPs para os quais o nome completo aponta são conferidos por quem salva
    (services/conexoes).
    """
    texto = valor.strip().lower().rstrip(".") if isinstance(valor, str) else ""
    if not texto:
        raise ValorInvalido(f"Informe o {rotulo}.")
    if "://" in texto or "/" in texto or "@" in texto or any(c.isspace() for c in texto):
        raise AlemDoNomeOuIp(_MSG_SO_NOME_OU_IP)
    colchetes = texto.startswith("[")
    if colchetes:
        fim = texto.find("]")
        resto = texto[fim + 1:] if fim != -1 else ""
        if fim == -1 or (resto and not resto.startswith(":")):
            raise ValorInvalido(_MSG_IPV6_INVALIDO)
        if resto:  # [fd7a:115c:a1e0::1]:11434
            raise AlemDoNomeOuIp(_MSG_SO_NOME_OU_IP)
        texto = texto[1:fim]
    if "%" in texto and isinstance(_ip_ou_none(texto.split("%", 1)[0]), ipaddress.IPv6Address):
        raise ValorInvalido(_MSG_ZONA)
    ip = None if "%" in texto else _ip_ou_none(texto)
    if ip is None:
        if colchetes or texto.count(":") > 1:
            cabeca, _, cauda = texto.rpartition(":")
            if not colchetes and cauda.isdigit() and isinstance(_ip_ou_none(cabeca), ipaddress.IPv6Address):
                raise AlemDoNomeOuIp(_MSG_SO_NOME_OU_IP)  # IPv6 com a porta no fim
            raise ValorInvalido(_MSG_IPV6_INVALIDO)
        if ":" in texto:  # mini-pc:11434 ou 100.64.0.10:11434
            raise AlemDoNomeOuIp(_MSG_SO_NOME_OU_IP)
        if texto == "localhost" or texto.endswith(".localhost"):
            raise EnderecoDesteComputador(_MSG_DESTE_COMPUTADOR)
        _validar_nome_de_host(texto)  # forma numérica disfarçada e RFC 1123
        if "." not in texto:
            raise ValorInvalido(_MSG_NOME_CURTO)
        # O próprio ts.net é da Tailscale, só que incompleto (abaixo).
        if texto != "ts.net" and not texto.endswith(_DOMINIO_MAGICDNS):
            raise ValorInvalido(_MSG_NOME_FORA_DA_TAILSCALE)
        if texto.count(".") + 1 < _ROTULOS_DO_NOME_COMPLETO:
            raise ValorInvalido(_MSG_NOME_INCOMPLETO)
        return texto
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        raise EnderecoDesteComputador(_MSG_DESTE_COMPUTADOR)
    if not ip_da_tailscale(ip):
        raise ValorInvalido(_MSG_FORA_DA_TAILSCALE)
    return str(ip)


def url_do_dispositivo(id_tailscale: str, porta: int | None = None) -> str:
    """URL do Ollama de um dispositivo: http://<ID>:<porta>, com o IPv6 entre
    colchetes. Sem porta, vale a do Ollama (11434).

    Espera um ID já validado (validar_id_tailscale). A URL passa por
    normalizar_url_host, como a de qualquer host remoto.
    """
    host = (id_tailscale or "").strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if porta is None:
        porta = PORTA_OLLAMA
    elif isinstance(porta, bool) or not isinstance(porta, int) or not 1 <= porta <= 65535:
        raise ValorInvalido("Use uma porta de 1 a 65535.")
    host_fmt = f"[{host}]" if ":" in host else host
    return normalizar_url_host(f"http://{host_fmt}:{porta}")


def mesmo_dispositivo(a, b) -> bool:
    """Os dois IDs apontam para o mesmo dispositivo da Tailscale?

    IPs comparam como endereço. Nomes comparam sem diferenciar maiúsculas, e o
    nome curto da MagicDNS vale o completo (mini-pc e mini-pc.tail1234.ts.net):
    quando um dos dois não tem ponto, basta o primeiro rótulo ser igual. A janela
    não aceita mais o nome curto, mas ele ainda pode vir de um item salvo antes
    dessa regra, ou do .env. Um IP e um nome nunca contam como o mesmo, porque
    saber isso exigiria consultar o DNS.
    """
    x, y = forma_do_id(a), forma_do_id(b)
    if not x or not y:
        return False
    if x == y:
        return True
    if _e_ip(x) or _e_ip(y) or ("." in x and "." in y):
        return False
    return x.split(".")[0] == y.split(".")[0]


# ---------------------------------------------------------------------------
# Nomes automáticos
# ---------------------------------------------------------------------------

def _e_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _e_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _dns_reverso(ip: str, timeout_s: float) -> str | None:
    """Nome do IP por DNS reverso, sem travar além de timeout_s."""
    resultado: dict = {}

    def _consultar():
        try:
            resultado["nome"] = socket.gethostbyaddr(ip)[0]
        except (OSError, UnicodeError):
            pass

    t = threading.Thread(target=_consultar, daemon=True)
    t.start()
    t.join(timeout_s)
    return resultado.get("nome")


def _primeiro_rotulo(nome: str) -> str:
    rotulo = nome.split(".")[0].strip()
    return rotulo[:60] if rotulo and not rotulo.isdigit() else ""


def nome_automatico_host(url: str, campo: str = "host_remoto", timeout_s: float = 1.0) -> str:
    """Nome para um host quando o usuário não deu nenhum.

    Endereço local: o nome deste computador. Nome de máquina (ex.:
    mini-pc.tailxxxx.ts.net): o primeiro rótulo. IP: o nome devolvido pelo
    DNS reverso, se houver (a MagicDNS da Tailscale devolve o nome do
    dispositivo). Sem nada disso, um rótulo genérico.
    """
    try:
        host = (urlparse(url).hostname or "").strip()
    except ValueError:  # URL do .env com colchete malformado: a aba dava 500
        host = ""
    if not host:
        return NOME_PADRAO.get(campo, "Host")
    if _e_loopback(host):
        if campo == "host_remoto":
            # Um "host remoto" nesta máquina (outra porta) não leva o nome dela,
            # senão os dois hosts apareceriam com o mesmo nome.
            return NOME_PADRAO["host_remoto"]
        return _primeiro_rotulo(socket.gethostname() or "") or NOME_PADRAO["host_local"]
    if not _e_ip(host):
        return _primeiro_rotulo(host) or NOME_PADRAO.get(campo, "Host")
    reverso = _dns_reverso(host, timeout_s)
    if reverso and reverso != host:
        rotulo = _primeiro_rotulo(reverso)
        if rotulo:
            return rotulo
    return NOME_PADRAO.get(campo, "Host")


_nomes_lock = threading.Lock()
_nomes_cache: dict[tuple[str, str], str] = {}


def nome_exibido(campo: str, url: str, informado: str = "") -> str:
    """Nome que aparece na interface: o informado pelo usuário ou o automático.

    O automático é calculado uma vez por endereço (o DNS reverso pode levar até
    1 s) e guardado; limpar_nomes() esquece tudo quando a configuração muda.
    """
    if informado:
        return informado
    if not url:
        return NOME_PADRAO.get(campo, "Host")
    chave = (campo, url)
    with _nomes_lock:
        if chave in _nomes_cache:
            return _nomes_cache[chave]
    nome = nome_automatico_host(url, campo)
    with _nomes_lock:
        _nomes_cache[chave] = nome
    return nome


def nomes_dos_hosts(url_remoto: str, nome_remoto: str,
                    url_local: str, nome_local: str) -> tuple[str, str]:
    """Nomes do host remoto e do local, sem repetir: se coincidirem, o remoto
    ganha o sufixo " (remoto)" para o usuário saber qual é qual."""
    remoto = nome_exibido("host_remoto", url_remoto, nome_remoto)
    local = nome_exibido("host_local", url_local, nome_local)
    if url_remoto and remoto.casefold() == local.casefold():
        remoto = f"{remoto} (remoto)"
    return remoto, local


def limpar_nomes() -> None:
    with _nomes_lock:
        _nomes_cache.clear()


def nome_automatico_chave(chave: str) -> str:
    final = chave[-4:] if len(chave) >= 8 else ""
    return f"OpenRouter (…{final})" if final else NOME_PADRAO["openrouter"]


def mascarar_chave(chave: str) -> str:
    """Só o começo do prefixo e os 4 últimos caracteres; nunca a chave inteira."""
    if not chave:
        return ""
    if len(chave) < 12:
        return "…"
    prefixo = chave[:6] if chave.startswith("sk-") else ""
    return f"{prefixo}…{chave[-4:]}"
