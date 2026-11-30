"""Conexões salvas: hosts Ollama remotos, chaves do OpenRouter, host local, nuvem.

Camada entre as rotas da aba Conexões e o arquivo local
(backend/configuracao_local.py). Cada operação lê o arquivo, altera, grava e
aplica o resultado no processo em execução, sem reiniciar o servidor:

- os módulos que copiaram a configuração no import (llm_analyzer,
  llm_providers, embed_index, routers.system) recebem os valores novos;
- a allowlist de provedores e o registro de provedores são recalculados no
  lugar (o mesmo objeto), quando a permissão de nuvem muda;
- os caches que guardam algo derivado de host ou chave são esvaziados, e o
  circuit breaker do OpenRouter é zerado quando a chave muda (uma chave errada
  abria o circuito por 5 minutos mesmo depois de corrigida).

A janela "Host remoto pela Tailscale" grava tudo de uma vez (salvar_tailscale):
o ID deste dispositivo na Tailscale e a lista dos dispositivos remotos, com o
que fica em uso. O host remoto em uso nunca é o host local, por qualquer
caminho que mude um dos dois: a janela, o "Usar" do painel, a troca do host
local, o "Restaurar padrão" e o endereço do host local apagado. Pela janela e
pelo "Usar", só entra em uso um endereço da Tailscale (o IP ou o nome completo
terminado em .ts.net) que não seja este dispositivo. O host local é sempre este
computador: o endereço digitado na interface é recusado se for de outra
máquina, e o do .env ou o já salvo no arquivo, nesse caso, é ignorado com aviso
(_host_local). Se, com isso, o host remoto escolhido ficar igual ao host local,
ele sai de uso, também com aviso (_host_remoto). Apagar o dispositivo em uso
deixa a análise no host local ("nenhum"), e não no host remoto do .env.

Nenhuma função daqui devolve a chave do OpenRouter inteira: o estado para a
interface leva só a máscara.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import requests

from backend import configuracao_local as cl

logger = logging.getLogger(__name__)

_lock = threading.RLock()

LISTA_HOSTS = "hosts_remotos"
LISTA_CHAVES = "chaves_openrouter"
ATIVO = {LISTA_HOSTS: "host_remoto_ativo", LISTA_CHAVES: "chave_openrouter_ativa"}
ID_DO_ENV = "env"   # item virtual: o valor que vem do .env, só leitura

# Atributos que os módulos copiam de backend.config no import.
_PROPAGADOS = ("OLLAMA_REMOTO_URL", "OLLAMA_LOCAL_URL", "OPENROUTER_API_KEY",
               "LLM_LOCAL_ONLY", "NOME_HOST_REMOTO", "NOME_HOST_LOCAL", "NOME_OPENROUTER")


_AUSENTE = object()


class NaoEncontrado(LookupError):
    """Item de conexão inexistente (rota responde 404)."""


# A comparação de endereços fica em configuracao_local, porque o config.py
# também precisa dela no boot (cl.host_remoto_em_uso) e não importa este módulo.
_url_comparavel = cl.url_comparavel
_mesma_url = cl.mesma_url
_endereco_e_porta = cl.endereco_e_porta
_mesmo_host = cl.mesmo_host


# ---------------------------------------------------------------------------
# Valores efetivos e aplicação em tempo de execução
# ---------------------------------------------------------------------------

def _host_local(dados: dict, sel: dict | None = None) -> dict:
    """Host local em uso, com a fonte, os avisos e o nome salvo que vale
    (cl.host_local_em_uso): o endereço salvo no arquivo, senão o do .env, senão
    o padrão, ignorando o que não for deste computador."""
    from backend import config

    sel = cl.selecao(dados) if sel is None else sel
    salvo = sel["host_local"] or {}
    return cl.host_local_em_uso(salvo.get("url", ""), config.VALORES_DO_ENV["OLLAMA_LOCAL_URL"],
                                salvo.get("nome", ""))


def _host_remoto(sel: dict, url_local: str) -> dict:
    """Host remoto em uso (cl.host_remoto_em_uso): o item escolhido no arquivo
    ou, sem escolha, o do .env. Se for o próprio host local, fica fora de uso,
    e `avisos` traz a frase que explica."""
    from backend import config

    env = config.VALORES_DO_ENV
    escolhido = sel["host_remoto"]
    if escolhido is None:
        escolhido = {"url": env["OLLAMA_REMOTO_URL"], "nome": env["NOME_HOST_REMOTO"]}
    return cl.host_remoto_em_uso(escolhido["url"], escolhido["nome"], url_local)


def valores_efetivos(dados: dict, sel: dict | None = None) -> dict:
    """Valores em uso: o que o arquivo escolhe por cima do que veio do .env.

    O host local é sempre este computador: o endereço de outra máquina, salvo
    no arquivo ou vindo do .env, não entra em uso (_host_local), e o nome salvo
    com ele também não. O host remoto escolhido não entra em uso quando é o
    próprio host local (_host_remoto)."""
    from backend import config

    env = config.VALORES_DO_ENV
    sel = cl.selecao(dados) if sel is None else sel

    def _campo(nome_sel, chave, padrao):
        s = sel[nome_sel]
        return s[chave] if s is not None else padrao

    local = _host_local(dados, sel)
    remoto = _host_remoto(sel, local["url"])
    nuvem = sel["nuvem_permitida"]
    return {
        "OLLAMA_REMOTO_URL": remoto["url"],
        "NOME_HOST_REMOTO": remoto["nome"],
        "OLLAMA_LOCAL_URL": local["url"],
        "NOME_HOST_LOCAL": local["nome_salvo"] or env["NOME_HOST_LOCAL"],
        "OPENROUTER_API_KEY": _campo("openrouter", "api_key", env["OPENROUTER_API_KEY"]),
        "NOME_OPENROUTER": _campo("openrouter", "nome", env["NOME_OPENROUTER"]),
        "LLM_LOCAL_ONLY": (not nuvem) if nuvem is not None else env["LLM_LOCAL_ONLY"],
    }


def _modulos_backend():
    return [m for nome, m in list(sys.modules.items())
            if m is not None and (nome == "backend" or nome.startswith("backend."))]


def aplicar(novos: dict, origem: str = "pela interface") -> dict:
    """Leva `novos` para config e para os módulos que os copiaram no import.

    Só troca o atributo de um módulo se ele ainda tem o valor antigo de config,
    isto é, se foi copiado de lá. Devolve os campos que mudaram. `origem` vai
    para a linha de auditoria do log.
    """
    from backend import config

    mudou = {k: v for k, v in novos.items() if getattr(config, k, None) != v}
    for nome, valor in mudou.items():
        antigo = getattr(config, nome, None)
        for mod in _modulos_backend():
            if mod is config:
                continue
            atual = vars(mod).get(nome, _AUSENTE)
            if atual is not _AUSENTE and atual == antigo:
                setattr(mod, nome, valor)
        setattr(config, nome, valor)

    if "LLM_LOCAL_ONLY" in mudou:
        _recalcular_provedores(config)
    if mudou:
        _limpar_caches(chave_mudou="OPENROUTER_API_KEY" in mudou)
        _revalidar_modelos_em_segundo_plano()
        campos = ", ".join(sorted(mudou))
        logger.warning(f"AUDITORIA: conexões alteradas {origem} ({campos}).")
    return mudou


def _recalcular_provedores(config) -> None:
    """Allowlist e registro de provedores, alterados no lugar.

    config, llm_analyzer e llm_providers apontam para o MESMO set da allowlist;
    alterá-lo no lugar vale para todos. O registro _PROVIDERS é um dict montado
    no import e também é refeito no lugar, porque get_provider() lê dele.
    """
    permitidos = config.provedores_permitidos(config._ALLOWED_DECLARADOS, config.LLM_LOCAL_ONLY)
    vistos = set()
    for mod in [config, *_modulos_backend()]:
        conjunto = vars(mod).get("QUARANTINE_ALLOWED_PROVIDERS")
        if isinstance(conjunto, set) and id(conjunto) not in vistos:
            vistos.add(id(conjunto))
            # Tira só o que saiu e põe o que entrou: uma análise em andamento que
            # leia a allowlist no meio da troca nunca a vê vazia (sem o ollama).
            conjunto.difference_update(conjunto - permitidos)
            conjunto.update(permitidos)
    lp = sys.modules.get("backend.llm_providers")
    if lp is not None:
        novos = {n: p for n, p in lp._ALL_PROVIDERS.items() if n in lp.QUARANTINE_ALLOWED_PROVIDERS}
        for nome in [n for n in lp._PROVIDERS if n not in novos]:
            lp._PROVIDERS.pop(nome, None)
        lp._PROVIDERS.update(novos)


def _limpar_caches(chave_mudou: bool) -> None:
    """Esvazia o que guarda host, rótulo ou chave antigos."""
    cl.limpar_nomes()
    try:
        from backend import hosts_sem_resposta
        hosts_sem_resposta.limpar()
    except ImportError:
        pass
    try:
        from backend import llm_analyzer as la
        with la._models_lock:
            la._models_cache.clear()
        with la._tags_detail_lock:
            la._tags_detail_cache.update({"by_host": {}, "at": 0.0})
        with la._health_cache_lock:
            la._health_cache.update({"value": None, "at": 0.0})
        with la._ps_cache_lock:
            la._ps_cache["by_host"].clear()
            la._ps_cache["warned"].clear()
    except (ImportError, AttributeError) as e:
        logger.debug(f"conexoes: caches do llm_analyzer não limpos ({e})")
    try:
        from backend import embed_index
        embed_index.limpar_cache_de_hosts()
    except (ImportError, AttributeError):
        pass
    try:
        from backend.services import device_telemetry as dt
        with dt._ps_lock:
            dt._ps_cache.clear()
    except (ImportError, AttributeError):
        pass
    if chave_mudou:
        try:
            from backend import llm_providers as lp
            prov = lp._ALL_PROVIDERS.get("openrouter")
            if prov is not None:
                with prov._circuit_lock:
                    prov._consecutive_fatal = 0
                    prov._unavailable_until = 0.0
                    prov._last_circuit_reason = ""
        except (ImportError, AttributeError):
            pass


_revalidacao = {"geracao": 0}
_revalidacao_lock = threading.Lock()


def _revalidar_modelos_em_segundo_plano() -> None:
    """O relatório de modelos do boot cita os hosts; refaz com os hosts novos.

    Só a revalidação mais recente grava o relatório: uma antiga e lenta (host
    mudo) que termine depois não sobrescreve o resultado da troca seguinte.
    """
    app_mod = sys.modules.get("backend.app")
    if app_mod is None:
        return
    with _revalidacao_lock:
        _revalidacao["geracao"] += 1
        minha = _revalidacao["geracao"]

    def _rodar():
        try:
            from backend.services.model_validator import validate_models
            relatorio = validate_models()
        except Exception as e:  # nosec B110 - relatório informativo, nunca derruba a troca
            logger.debug(f"conexoes: revalidação de modelos falhou ({e})")
            return
        with _revalidacao_lock:
            if _revalidacao["geracao"] == minha:
                app_mod._models_validation_report = relatorio

    threading.Thread(target=_rodar, name="revalidar-modelos", daemon=True).start()


def _salvar_e_aplicar(dados: dict) -> None:
    cl.gravar(dados)
    aplicar(valores_efetivos(dados))


_MSG_REINICIAR = ("O arquivo de conexões estava ilegível e o servidor passou a usar só o host "
                  "local, sem nuvem. Reinicie o servidor para voltar a usar o que está salvo nele.")


def _ler() -> dict:
    """cl.ler() para a aba: arquivo ilegível agora ou desde o boot bloqueia tudo.

    Ilegível com o servidor rodando: aplica o mesmo fail-closed do boot (sem
    host remoto, sem chave, sem nuvem), em vez de seguir com valores que o
    usuário não consegue mais ver nem desligar. Depois disso, mesmo com o
    arquivo corrigido, as alterações esperam o reinício: gravar por cima
    religaria a nuvem e a chave salvas sem nenhuma confirmação.
    """
    from backend import config

    try:
        dados = cl.ler()
    except cl.ArquivoIlegivel as e:
        if not getattr(config, "ERRO_CONFIG_LOCAL", ""):
            logger.error(f"configuracao_local: {e}")
        config.ERRO_CONFIG_LOCAL = str(e)
        aplicar(valores_efetivos(cl._vazio(), cl.selecao_bloqueada()),
                origem="pelo modo seguro (arquivo de conexões ilegível)")
        raise
    if getattr(config, "ERRO_CONFIG_LOCAL", ""):
        raise cl.ArquivoIlegivel(_MSG_REINICIAR)
    return dados


# ---------------------------------------------------------------------------
# Estado para a interface
# ---------------------------------------------------------------------------

def _origem(da_interface: bool, nome_config: str) -> str:
    """De onde vem o valor em uso: interface, .env ou padrão do código."""
    from backend import config

    if da_interface:
        return "interface"
    return "env" if nome_config in config.DEFINIDOS_NO_ENV else "padrao"


def estado() -> dict:
    """Tudo o que a aba Conexões mostra. A chave do OpenRouter vai só mascarada.

    Com o arquivo ilegível, as listas vêm vazias, `erro_arquivo` traz o motivo e
    os valores em uso são os que o processo está usando agora.
    """
    from backend import config

    with _lock:
        try:
            dados = _ler()
        except cl.ArquivoIlegivel as e:
            return _estado_bloqueado(config, str(e))
    env = config.VALORES_DO_ENV
    sel = cl.selecao(dados)
    efetivo = valores_efetivos(dados)
    local = _host_local(dados, sel)
    # O host remoto escolhido que é o próprio host local não está em uso: nenhum
    # item aparece como "em uso", e o aviso diz o que aconteceu.
    remoto = _host_remoto(sel, local["url"])
    remoto_fora_de_uso = bool(remoto["avisos"])

    hosts = []
    for item in dados[LISTA_HOSTS]:
        endereco, porta = _endereco_e_porta(item["url"])
        hosts.append({
            "id": item["id"], "nome": item["nome"] or cl.nome_exibido("host_remoto", item["url"]),
            "nome_automatico": item["nome_automatico"] or not item["nome"], "url": item["url"],
            "endereco": endereco, "porta": porta,
            "criado_em": item["criado_em"], "atualizado_em": item["atualizado_em"],
            "usado_em": item["usado_em"],
            "em_uso": dados["host_remoto_ativo"] == item["id"] and not remoto_fora_de_uso,
            "origem": "interface",
        })
    if env["OLLAMA_REMOTO_URL"]:
        endereco, porta = _endereco_e_porta(env["OLLAMA_REMOTO_URL"])
        hosts.append({
            "id": ID_DO_ENV,
            "nome": env["NOME_HOST_REMOTO"] or cl.nome_exibido("host_remoto", env["OLLAMA_REMOTO_URL"]),
            "nome_automatico": not env["NOME_HOST_REMOTO"], "url": env["OLLAMA_REMOTO_URL"],
            "endereco": endereco, "porta": porta,
            "criado_em": "", "atualizado_em": "", "usado_em": "",
            "em_uso": sel["host_remoto"] is None and not remoto_fora_de_uso, "origem": "env",
        })

    chaves = []
    for item in dados[LISTA_CHAVES]:
        chaves.append({
            "id": item["id"], "nome": item["nome"] or cl.nome_automatico_chave(item["api_key"]),
            "nome_automatico": item["nome_automatico"] or not item["nome"],
            "mascara": cl.mascarar_chave(item["api_key"]),
            "criado_em": item["criado_em"], "atualizado_em": item["atualizado_em"],
            "usado_em": item["usado_em"], "em_uso": dados["chave_openrouter_ativa"] == item["id"],
            "origem": "interface",
        })
    if env["OPENROUTER_API_KEY"]:
        chaves.append({
            "id": ID_DO_ENV,
            "nome": env["NOME_OPENROUTER"] or cl.nome_automatico_chave(env["OPENROUTER_API_KEY"]),
            "nome_automatico": not env["NOME_OPENROUTER"],
            "mascara": cl.mascarar_chave(env["OPENROUTER_API_KEY"]),
            "criado_em": "", "atualizado_em": "", "usado_em": "",
            "em_uso": sel["openrouter"] is None, "origem": "env",
        })

    nome_remoto, nome_local = cl.nomes_dos_hosts(
        efetivo["OLLAMA_REMOTO_URL"], efetivo["NOME_HOST_REMOTO"],
        efetivo["OLLAMA_LOCAL_URL"], efetivo["NOME_HOST_LOCAL"])
    local_salvo = dados.get("host_local") or {}
    # Um endereço salvo que não é deste computador foi ignorado: nem ele nem o
    # nome salvo com ele voltam para os campos da aba, e o aviso diz o que
    # aconteceu.
    do_arquivo = local["fonte"] == "arquivo"
    return {
        "hosts_remotos": hosts,
        "host_remoto_em_uso": {
            "id": (cl.NENHUM if remoto_fora_de_uso
                   else dados["host_remoto_ativo"] if sel["host_remoto"] is not None
                   else (ID_DO_ENV if env["OLLAMA_REMOTO_URL"] else cl.NENHUM)),
            "url": efetivo["OLLAMA_REMOTO_URL"],
            "nome": nome_remoto if efetivo["OLLAMA_REMOTO_URL"] else "",
        },
        "tailscale": {"este_dispositivo": dados.get("tailscale_este_dispositivo", "")},
        "host_local": {
            "url": efetivo["OLLAMA_LOCAL_URL"], "nome": nome_local,
            "nome_automatico": not efetivo["NOME_HOST_LOCAL"],
            "url_salva": local_salvo.get("url", "") if do_arquivo else "",
            "nome_salvo": local["nome_salvo"],
            "origem": ("interface" if do_arquivo else
                       _origem(False, "OLLAMA_LOCAL_URL") if local["fonte"] == "env" else "padrao"),
            "aviso": " ".join(local["avisos"] + remoto["avisos"]),
        },
        "chaves_openrouter": chaves,
        "chave_em_uso": {
            "id": (dados["chave_openrouter_ativa"] if sel["openrouter"] is not None
                   else (ID_DO_ENV if env["OPENROUTER_API_KEY"] else cl.NENHUM)),
            "nome": next((c["nome"] for c in chaves if c["em_uso"]), ""),
        },
        "nuvem_permitida": not efetivo["LLM_LOCAL_ONLY"],
        "nuvem_origem": _origem(sel["nuvem_permitida"] is not None, "LLM_LOCAL_ONLY"),
        "arquivo": cl.caminho().name,
        "erro_arquivo": "",
    }


def _estado_bloqueado(config, erro: str) -> dict:
    """Estado sem as listas do arquivo, com o que o processo usa agora."""
    remoto, local = cl.nomes_dos_hosts(config.OLLAMA_REMOTO_URL, config.NOME_HOST_REMOTO,
                                       config.OLLAMA_LOCAL_URL, config.NOME_HOST_LOCAL)
    avisos = cl.host_local_em_uso("", config.VALORES_DO_ENV["OLLAMA_LOCAL_URL"])["avisos"]
    return {
        "hosts_remotos": [],
        "host_remoto_em_uso": {"id": "" if config.OLLAMA_REMOTO_URL else cl.NENHUM,
                               "url": config.OLLAMA_REMOTO_URL,
                               "nome": remoto if config.OLLAMA_REMOTO_URL else ""},
        "tailscale": {"este_dispositivo": ""},
        "host_local": {"url": config.OLLAMA_LOCAL_URL, "nome": local,
                       "nome_automatico": not config.NOME_HOST_LOCAL,
                       "url_salva": "", "nome_salvo": "", "origem": "", "aviso": " ".join(avisos)},
        "chaves_openrouter": [],
        "chave_em_uso": {"id": "" if config.OPENROUTER_API_KEY else cl.NENHUM,
                         "nome": config.NOME_OPENROUTER if config.OPENROUTER_API_KEY else ""},
        "nuvem_permitida": not config.LLM_LOCAL_ONLY,
        "nuvem_origem": "",
        "arquivo": cl.caminho().name,
        "erro_arquivo": erro,
    }


# ---------------------------------------------------------------------------
# Operações
# ---------------------------------------------------------------------------

def _item(dados: dict, lista: str, item_id: str) -> dict:
    item = cl.item_por_id(dados, lista, item_id)
    if item is None:
        raise NaoEncontrado(item_id)
    return item


def _nome_do_host(nome: str | None, url: str) -> tuple[str, bool]:
    nome = cl.validar_nome(nome)
    return (nome, False) if nome else (cl.nome_automatico_host(url, "host_remoto"), True)


def _nome_da_chave(nome: str | None, chave: str) -> tuple[str, bool]:
    nome = cl.validar_nome(nome)
    return (nome, False) if nome else (cl.nome_automatico_chave(chave), True)


_MSG_E_O_HOST_LOCAL = ("Esse endereço é o do host local. Um host remoto precisa "
                       "ser outra máquina ou outra porta.")
_MSG_E_UM_DISPOSITIVO_SALVO = ("Esse endereço é o de um dispositivo remoto salvo. Escolha outro, ou "
                               "remova o dispositivo na janela \"Host remoto pela Tailscale\" antes.")
_MSG_E_O_REMOTO_EM_USO = ("Esse endereço é o do host remoto em uso. Escolha outro, ou deixe de usar "
                          "o host remoto antes.")
_MSG_VOLTA_AO_REMOTO_EM_USO = ("O host local do .env (ou o padrão, quando o .env não define um) é o "
                               "host remoto em uso. Deixe de usar o host remoto antes de voltar a ele.")
_MSG_E_ESTE_DISPOSITIVO = "É este mesmo dispositivo. Para ele, use o host local."


def _recusar_se_for_o_host_local(dados: dict, url: str) -> None:
    """Com o host remoto igual ao local, a análise ficaria sem reserva de verdade."""
    if _mesmo_host(url, valores_efetivos(dados)["OLLAMA_LOCAL_URL"]):
        raise cl.ValorInvalido(_MSG_E_O_HOST_LOCAL)


def adicionar_host(url: str, nome: str | None = None, usar: bool = True) -> dict:
    url = cl.normalizar_url_host(url)
    nome, automatico = _nome_do_host(nome, url)
    with _lock:
        dados = _ler()
        if any(i["url"] == url for i in dados[LISTA_HOSTS]):
            raise cl.ValorInvalido("Esse endereço já está na lista.")
        _recusar_se_for_o_host_local(dados, url)
        if len(dados[LISTA_HOSTS]) >= cl.MAX_ITENS:
            raise cl.ValorInvalido(f"A lista já tem {cl.MAX_ITENS} hosts; apague algum antes.")
        agora = cl.agora_iso()
        item = {"id": cl.novo_id("h"), "nome": nome, "nome_automatico": automatico, "url": url,
                "criado_em": agora, "atualizado_em": agora, "usado_em": agora if usar else ""}
        dados[LISTA_HOSTS].append(item)
        if usar:
            dados["host_remoto_ativo"] = item["id"]
        _salvar_e_aplicar(dados)
    return estado()


def editar_host(item_id: str, url: str | None = None, nome: str | None = None) -> dict:
    with _lock:
        dados = _ler()
        item = _item(dados, LISTA_HOSTS, item_id)
        if url is not None and url.strip():
            nova = cl.normalizar_url_host(url)
            if nova != item["url"]:
                if any(i["url"] == nova for i in dados[LISTA_HOSTS]):
                    raise cl.ValorInvalido("Esse endereço já está na lista.")
                _recusar_se_for_o_host_local(dados, nova)
            item["url"] = nova
            if item["nome_automatico"] and nome is None:
                item["nome"] = cl.nome_automatico_host(nova, "host_remoto")
        if nome is not None:
            item["nome"], item["nome_automatico"] = _nome_do_host(nome, item["url"])
        item["atualizado_em"] = cl.agora_iso()
        _salvar_e_aplicar(dados)
    return estado()


def apagar_host(item_id: str) -> dict:
    """Apaga um host salvo. Se era o que estava em uso, a análise fica no host
    local ("nenhum"): voltar ao host remoto do .env poria em uso um host que o
    usuário não escolheu na aba."""
    with _lock:
        dados = _ler()
        item = _item(dados, LISTA_HOSTS, item_id)
        dados[LISTA_HOSTS].remove(item)
        if dados["host_remoto_ativo"] == item_id:
            dados["host_remoto_ativo"] = cl.NENHUM
        _salvar_e_aplicar(dados)
    return estado()


def usar_host(item_id: str) -> dict:
    """Escolhe o host remoto em uso: um id da lista, "env" ou "nenhum".

    É o "Usar" do painel, que não passa pela janela: um item da lista só entra
    em uso com as mesmas regras do dispositivo marcado nela (_poder_usar),
    inclusive a de não ser este dispositivo. O host do .env não é conferido
    assim (é o arquivo do próprio usuário), mas também não entra em uso igual
    ao host local.
    """
    from backend import config

    with _lock:
        dados = _ler()
        if item_id == ID_DO_ENV:
            _recusar_se_for_o_host_local(dados, config.VALORES_DO_ENV["OLLAMA_REMOTO_URL"])
            dados["host_remoto_ativo"] = None
        elif item_id == cl.NENHUM:
            dados["host_remoto_ativo"] = cl.NENHUM
        else:
            item = _item(dados, LISTA_HOSTS, item_id)
            _poder_usar(dados, item["url"])
            item["usado_em"] = cl.agora_iso()
            dados["host_remoto_ativo"] = item_id
        _salvar_e_aplicar(dados)
    return estado()


# ---------------------------------------------------------------------------
# Janela "Host remoto pela Tailscale"
# ---------------------------------------------------------------------------

_ROTULO_ESTE = "ID deste dispositivo na Tailscale"
_ROTULO_REMOTO = "ID na Tailscale"
# Para o campo "Este dispositivo", duas mensagens padrão não ajudam: a do
# loopback ("use o host local"), porque o usuário está justamente descrevendo
# este computador, e a do esquema e da porta, que cita um campo de porta que
# esse campo não tem.
_MSG_ESTE_E_LOOPBACK = ("Informe o ID que a Tailscale mostra para este dispositivo: "
                        "o IP 100.x.y.z ou o nome completo, terminado em .ts.net.")
_MSG_ESTE_SO_NOME_OU_IP = "Coloque só o nome ou o IP deste dispositivo, sem http:// e sem porta."
_MSG_NOME_APONTA_FORA = ("Esse nome aponta para um IP fora da Tailscale. Confira se a Tailscale "
                         "está ligada, ou use o IP 100.x.y.z que ela mostra para o dispositivo.")
_MSG_SALVO_EM_OUTRA_ABA = ("esse endereço foi salvo em outra aba ou janela. Feche esta janela e "
                           "abra de novo para ver a lista atual.")
_MSG_ESTE_SALVO_EM_OUTRA_ABA = ("Um dispositivo salvo em outra aba ou janela tem o ID deste dispositivo. "
                                "Feche esta janela e abra de novo para ver a lista atual.")


def _erro_da_linha(n: int, erro: Exception) -> cl.ValorInvalido:
    """Erro de uma linha da janela: "Dispositivo N: " e o motivo, que passa a
    começar com minúscula (uma sigla, como IPv6, fica como está)."""
    motivo = str(erro)
    if len(motivo) > 1 and motivo[0].isupper() and motivo[1].islower():
        motivo = motivo[0].lower() + motivo[1:]
    return cl.ValorInvalido(f"Dispositivo {n}: {motivo}")


def _mesmo_endereco(url: str, endereco, porta) -> bool:
    """A linha traz o mesmo endereço e a mesma porta que a URL salva já tem?"""
    host, porta_url = _endereco_e_porta(url)
    porta = cl.PORTA_OLLAMA if porta is None else porta
    return bool(host) and porta == porta_url and cl.forma_do_id(endereco) == cl.forma_do_id(host)


def _linha_tailscale(n: int, bruto: dict, salvo: dict | None, este: str, dados: dict) -> dict:
    """Valida uma linha da janela (N conta de 1) sem gravar nada.

    Item salvo que volta com o mesmo endereço e a mesma porta ("mantido") fica
    com a URL que já tinha, sem passar pelas regras novas: um host salvo antes
    da janela (por URL, com https ou fora das faixas da Tailscale) não trava a
    gravação das outras linhas. Mudar o endereço ou a porta exige um ID da
    Tailscale, e pôr o item em uso também (_conferir_em_uso).
    """
    porta = bruto.get("porta")
    try:
        mantido = salvo is not None and _mesmo_endereco(salvo["url"], bruto.get("endereco"), porta)
        if mantido:
            url = salvo["url"]
            endereco, porta = _endereco_e_porta(url)
        else:
            endereco = cl.validar_id_tailscale(bruto.get("endereco"), _ROTULO_REMOTO)
            url = cl.url_do_dispositivo(endereco, porta)
            porta = cl.PORTA_OLLAMA if porta is None else porta
            _recusar_se_for_o_host_local(dados, url)
        nome = cl.validar_nome(bruto.get("nome"))
    except cl.ValorInvalido as e:
        raise _erro_da_linha(n, e) from None
    if cl.mesmo_dispositivo(endereco, este):
        raise cl.ValorInvalido(f"Dispositivo {n}: é este mesmo dispositivo. Para ele, use o host local.")
    if salvo is not None and salvo["nome_automatico"] and nome == salvo["nome"]:
        nome = ""  # a janela devolveu o nome automático que mostrou: continua automático
    if nome:
        automatico = False
    elif salvo is not None and salvo["nome_automatico"] and salvo["nome"] and url == salvo["url"]:
        nome, automatico = salvo["nome"], True  # endereço igual: mantém o automático atual
    else:
        nome, automatico = None, True  # calculado depois, para todas as linhas de uma vez
    return {"salvo": salvo, "url": url, "endereco": endereco, "porta": porta,
            "nome": nome, "nome_automatico": automatico, "mantido": mantido}


def _conferir_em_uso(n: int, linha: dict, dados: dict) -> None:
    """O dispositivo marcado em "Usar" precisa ser da Tailscale e não pode ser o
    host local. Vale também para um item salvo antes da janela que voltou sem
    mudança: os outros itens assim ficam como estavam, mas a janela não põe em
    uso um endereço da rede de casa."""
    try:
        if linha["mantido"]:
            cl.validar_id_tailscale(linha["endereco"], _ROTULO_REMOTO)
        _recusar_se_for_o_host_local(dados, linha["url"])
    except cl.ValorInvalido as e:
        raise _erro_da_linha(n, e) from None


def _poder_usar(dados: dict, url: str) -> None:
    """Um host salvo só entra em uso pela interface se o endereço for da
    Tailscale (o IP, ou o nome completo que, quando resolve, também aponta para
    ela), se não for este dispositivo e se não for o host local. Vale para o
    "Usar" do painel; a janela confere o mesmo ao salvar."""
    host, _porta = _endereco_e_porta(url)
    endereco = cl.validar_id_tailscale(host, _ROTULO_REMOTO)
    if cl.mesmo_dispositivo(endereco, dados.get("tailscale_este_dispositivo")):
        raise cl.ValorInvalido(_MSG_E_ESTE_DISPOSITIVO)
    _recusar_se_for_o_host_local(dados, url)
    # Por último: a consulta ao DNS pode levar até _LIMITE_DNS_S.
    if _e_nome(endereco) and _nomes_fora_da_tailscale([endereco]):
        raise cl.ValorInvalido(_MSG_NOME_APONTA_FORA)


def _e_nome(endereco: str) -> bool:
    try:
        ipaddress.ip_address(endereco)
    except ValueError:
        return True
    return False


def _nomes_fora_da_tailscale(nomes: list[str]) -> set[str]:
    """Nomes para os quais o DNS devolve algum IP fora das faixas da Tailscale.

    Só chegam aqui nomes completos da MagicDNS (o nome curto é recusado antes,
    em validar_id_tailscale). Um deles ainda pode apontar para fora da
    Tailscale, por exemplo com um DNS que responde por .ts.net, e por esse IP o
    código iria sem a criptografia dela. As consultas rodam em paralelo, cada
    uma com o limite de _resolver. Nome que não resolve, ou cujo DNS não
    responde a tempo, passa: sem a Tailscale ligada, não dá para saber para
    onde ele aponta.
    """
    unicos = list(dict.fromkeys(nomes))
    if not unicos:
        return set()
    with ThreadPoolExecutor(max_workers=len(unicos), thread_name_prefix="conferir-nome") as grupo:
        resolvidos = dict(zip(unicos, grupo.map(_resolver, unicos)))
    return {nome for nome, ips in resolvidos.items() if _na_tailscale(ips) is False}


def _nomes_automaticos(urls: list[str]) -> dict[str, str]:
    """Nome automático de cada URL, calculado em paralelo: o DNS reverso de um
    IP leva até 1 s, e a janela pode trazer até 50 dispositivos de uma vez."""
    unicos = list(dict.fromkeys(urls))
    if not unicos:
        return {}
    with ThreadPoolExecutor(max_workers=len(unicos), thread_name_prefix="nome-automatico") as grupo:
        return dict(zip(unicos, grupo.map(lambda url: cl.nome_automatico_host(url, "host_remoto"), unicos)))


def salvar_tailscale(este_dispositivo: str, dispositivos: list[dict], ativo: int | None,
                     carregados: list[str] | None = None) -> dict:
    """Grava de uma vez o que a janela "Host remoto pela Tailscale" mostra.

    `dispositivos` é a lista dos hosts remotos salvos pela interface, na ordem
    da janela, cada um {"id", "nome", "endereco", "porta"} (id None para um
    dispositivo novo; porta None para 11434). O host do .env não entra na lista
    e não muda.

    `carregados` são os ids que a janela mostrou ao abrir. O item carregado que
    não voltou foi removido nela e é apagado; o que foi salvo depois (em outra
    aba ou pela API) continua salvo, depois dos da janela, e por isso também
    não pode ser este dispositivo: a janela pede para ser reaberta, e aí mostra
    o item. Sem `carregados` (None), a lista é a completa: todo item salvo que
    não veio é apagado.

    `ativo` é a posição do dispositivo que passa a ser usado, ou None para usar
    só o host local (host_remoto_ativo "nenhum": os dispositivos ficam salvos).

    Tudo é validado antes de gravar: com uma linha inválida, nada é gravado, e o
    erro dela começa com "Dispositivo N: ". Um nome novo ou alterado, e o do
    dispositivo em uso, é resolvido no DNS e recusado se apontar para um IP fora
    da Tailscale. Id que não é de um item salvo dá NaoEncontrado. Devolve
    estado().
    """
    with _lock:
        dados = _ler()
        try:
            este = cl.validar_id_tailscale(este_dispositivo, _ROTULO_ESTE)
        except cl.EnderecoDesteComputador:
            raise cl.ValorInvalido(_MSG_ESTE_E_LOOPBACK) from None
        except cl.AlemDoNomeOuIp:
            raise cl.ValorInvalido(_MSG_ESTE_SO_NOME_OU_IP) from None
        dispositivos = list(dispositivos or [])
        if len(dispositivos) > cl.MAX_ITENS:
            raise cl.ValorInvalido(f"A lista pode ter até {cl.MAX_ITENS} dispositivos.")
        if ativo is not None and (isinstance(ativo, bool) or not isinstance(ativo, int)
                                  or not 0 <= ativo < len(dispositivos)):
            raise cl.ValorInvalido("Escolha qual dispositivo usar.")

        salvos = {i["id"]: i for i in dados[LISTA_HOSTS]}
        enviados = {d.get("id") for d in dispositivos if isinstance(d, dict) and isinstance(d.get("id"), str)}
        vistos_na_janela = None if carregados is None else {c for c in carregados if isinstance(c, str)}
        # Salvo depois que a janela abriu: não foi ela que o tirou da lista.
        extras = [] if vistos_na_janela is None else [
            i for i in dados[LISTA_HOSTS] if i["id"] not in vistos_na_janela and i["id"] not in enviados]
        if len(dispositivos) + len(extras) > cl.MAX_ITENS:
            raise cl.ValorInvalido(f"A lista pode ter até {cl.MAX_ITENS} dispositivos.")
        # Em qualquer porta: é o mesmo computador, e a análise ficaria sem reserva.
        if any(cl.mesmo_dispositivo(_endereco_e_porta(e["url"])[0], este) for e in extras):
            raise cl.ValorInvalido(_MSG_ESTE_SALVO_EM_OUTRA_ABA)
        linhas, ids = [], set()
        for n, bruto in enumerate(dispositivos, start=1):
            bruto = bruto if isinstance(bruto, dict) else {}
            item_id = bruto.get("id")
            salvo = None
            if item_id is not None:
                salvo = salvos.get(item_id) if isinstance(item_id, str) else None
                if salvo is None:
                    raise NaoEncontrado(str(item_id))
                if item_id in ids:
                    raise cl.ValorInvalido(f"Dispositivo {n}: esse item já aparece em outra linha.")
                ids.add(item_id)
            linha = _linha_tailscale(n, bruto, salvo, este, dados)
            # O mesmo dispositivo na mesma porta, mesmo escrito de outro jeito
            # (nome curto e completo, IPv6 com e sem zeros), é o mesmo host.
            if any(o["porta"] == linha["porta"] and cl.mesmo_dispositivo(o["endereco"], linha["endereco"])
                   for o in linhas):
                raise cl.ValorInvalido(f"Dispositivo {n}: esse endereço já está na lista.")
            if any(_mesmo_host(linha["url"], e["url"]) for e in extras):
                raise cl.ValorInvalido(f"Dispositivo {n}: {_MSG_SALVO_EM_OUTRA_ABA}")
            linhas.append(linha)
        if ativo is not None:
            _conferir_em_uso(ativo + 1, linhas[ativo], dados)
        # Item mantido que não vai para uso fica como estava, sem consulta.
        a_conferir = [i for i, lin in enumerate(linhas)
                      if (not lin["mantido"] or i == ativo) and _e_nome(lin["endereco"])]
        fora = _nomes_fora_da_tailscale([linhas[i]["endereco"] for i in a_conferir])
        for i in a_conferir:
            if linhas[i]["endereco"] in fora:
                raise _erro_da_linha(i + 1, cl.ValorInvalido(_MSG_NOME_APONTA_FORA))

        nomes = _nomes_automaticos([lin["url"] for lin in linhas if lin["nome"] is None])
        agora = cl.agora_iso()
        lista = []
        for posicao, lin in enumerate(linhas):
            nome = lin["nome"] if lin["nome"] is not None else nomes[lin["url"]]
            novo = {"url": lin["url"], "nome": nome, "nome_automatico": lin["nome_automatico"]}
            if lin["salvo"] is None:
                item = {"id": cl.novo_id("h"), **novo, "criado_em": agora, "atualizado_em": agora,
                        "usado_em": ""}
            else:
                item = dict(lin["salvo"])
                if any(item[k] != v for k, v in novo.items()):
                    item.update(novo, atualizado_em=agora)
            if posicao == ativo:
                item["usado_em"] = agora
            lista.append(item)
        lista.extend(extras)  # depois dos da janela: `ativo` continua valendo

        dados[LISTA_HOSTS] = lista
        dados["host_remoto_ativo"] = cl.NENHUM if ativo is None else lista[ativo]["id"]
        dados["tailscale_este_dispositivo"] = este
        _salvar_e_aplicar(dados)
    return estado()


def adicionar_chave(api_key: str, nome: str | None = None, usar: bool = True) -> dict:
    api_key = cl.validar_chave_openrouter(api_key)
    nome, automatico = _nome_da_chave(nome, api_key)
    with _lock:
        dados = _ler()
        if any(i["api_key"] == api_key for i in dados[LISTA_CHAVES]):
            raise cl.ValorInvalido("Essa chave já está na lista.")
        if len(dados[LISTA_CHAVES]) >= cl.MAX_ITENS:
            raise cl.ValorInvalido(f"A lista já tem {cl.MAX_ITENS} chaves; apague alguma antes.")
        agora = cl.agora_iso()
        item = {"id": cl.novo_id("k"), "nome": nome, "nome_automatico": automatico,
                "api_key": api_key, "criado_em": agora, "atualizado_em": agora,
                "usado_em": agora if usar else ""}
        dados[LISTA_CHAVES].append(item)
        if usar:
            dados["chave_openrouter_ativa"] = item["id"]
        _salvar_e_aplicar(dados)
    return estado()


def editar_chave(item_id: str, api_key: str | None = None, nome: str | None = None) -> dict:
    """Troca o nome e/ou a chave. Chave vazia ou ausente mantém a atual."""
    with _lock:
        dados = _ler()
        item = _item(dados, LISTA_CHAVES, item_id)
        if api_key is not None and api_key.strip():
            nova = cl.validar_chave_openrouter(api_key)
            if nova != item["api_key"] and any(i["api_key"] == nova for i in dados[LISTA_CHAVES]):
                raise cl.ValorInvalido("Essa chave já está na lista.")
            item["api_key"] = nova
            if item["nome_automatico"] and nome is None:
                item["nome"] = cl.nome_automatico_chave(nova)
        if nome is not None:
            item["nome"], item["nome_automatico"] = _nome_da_chave(nome, item["api_key"])
        item["atualizado_em"] = cl.agora_iso()
        _salvar_e_aplicar(dados)
    return estado()


def apagar_chave(item_id: str) -> dict:
    with _lock:
        dados = _ler()
        item = _item(dados, LISTA_CHAVES, item_id)
        dados[LISTA_CHAVES].remove(item)
        if dados["chave_openrouter_ativa"] == item_id:
            dados["chave_openrouter_ativa"] = None
        _salvar_e_aplicar(dados)
    return estado()


def usar_chave(item_id: str) -> dict:
    """Escolhe a chave em uso: um id da lista, "env" ou "nenhum"."""
    with _lock:
        dados = _ler()
        if item_id == ID_DO_ENV:
            dados["chave_openrouter_ativa"] = None
        elif item_id == cl.NENHUM:
            dados["chave_openrouter_ativa"] = cl.NENHUM
        else:
            item = _item(dados, LISTA_CHAVES, item_id)
            item["usado_em"] = cl.agora_iso()
            dados["chave_openrouter_ativa"] = item_id
        _salvar_e_aplicar(dados)
    return estado()


def definir_host_local(url: str | None = None, nome: str | None = None,
                       restaurar: bool = False) -> dict:
    """Endereço e nome do host local. `restaurar`, ou o endereço vazio, volta
    ao .env ou ao padrão.

    O endereço digitado precisa ser este computador
    (cl.normalizar_url_host_local). O resultado não pode deixar o host local
    igual ao host remoto em uso: vale para o endereço digitado, para o
    `restaurar` e para o endereço vazio, quando o host local do .env é o
    dispositivo em uso. O endereço novo também não pode ser o de um
    dispositivo remoto salvo, que ficaria impossível de usar (a análise não
    teria reserva); reenviar o endereço que já estava salvo, para trocar só o
    nome, não esbarra num dispositivo salvo antes desta regra.

    Um endereço salvo antes, que não seja deste computador, já não estava em
    uso (cl.host_local_em_uso) e sai do arquivo nesta gravação. O nome salvo
    com ele era o da outra máquina e sai junto, a não ser que a chamada traga
    um nome novo.

    Um host remoto escolhido que já estava fora de uso, por ser o próprio host
    local (cl.host_remoto_em_uso), não trava esta gravação: a situação não
    nasceu aqui. A escolha passa a "nenhum" no arquivo, que é o que já valia, e
    o aviso do host remoto sai junto com o do endereço ignorado.
    """
    with _lock:
        dados = _ler()
        sel = cl.selecao(dados)
        remoto = _host_remoto(sel, _host_local(dados, sel)["url"])
        anterior = dados.get("host_local") or {}
        local = {} if restaurar else dict(anterior)
        if local.get("url") and cl.url_do_host_local(local["url"]) is None:
            del local["url"]
            if nome is None:
                local.pop("nome", None)
        if not restaurar and url is not None:
            local["url"] = cl.normalizar_url_host_local(url) if url.strip() else ""
        if not restaurar and nome is not None:
            local["nome"] = cl.validar_nome(nome)
        local = {k: v for k, v in local.items() if v}
        novo = _host_local({**dados, "host_local": local})["url"]
        if _mesmo_host(novo, remoto["url"]):
            raise cl.ValorInvalido(_MSG_E_O_REMOTO_EM_USO if local.get("url")
                                   else _MSG_VOLTA_AO_REMOTO_EM_USO)
        if (local.get("url") and local["url"] != anterior.get("url", "")
                and any(_mesmo_host(local["url"], i["url"]) for i in dados[LISTA_HOSTS])):
            raise cl.ValorInvalido(_MSG_E_UM_DISPOSITIVO_SALVO)
        dados["host_local"] = local
        if remoto["avisos"]:
            dados["host_remoto_ativo"] = cl.NENHUM
        _salvar_e_aplicar(dados)
    return estado()


def definir_nuvem(permitida: bool | None) -> dict:
    """Permite ou não os provedores de nuvem. None volta ao LLM_LOCAL_ONLY do .env."""
    with _lock:
        dados = _ler()
        dados["nuvem_permitida"] = permitida
        _salvar_e_aplicar(dados)
    return estado()


_LIMITE_DNS_S = 2.0


def _resolver(host: str) -> list | None:
    """IPs do nome, ou None se o resolvedor não respondeu em _LIMITE_DNS_S."""
    resultado: dict = {}

    def _rodar():
        ips = []
        try:
            infos = socket.getaddrinfo(host, None)
        except (OSError, UnicodeError):
            infos = []
        for info in infos:
            try:
                ip = ipaddress.ip_address(str(info[4][0]).split("%")[0])
            except ValueError:
                continue
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            ips.append(ip)
        resultado["ips"] = ips

    tarefa = threading.Thread(target=_rodar, name="testar-host-dns", daemon=True)
    tarefa.start()
    tarefa.join(_LIMITE_DNS_S)
    return resultado.get("ips")


def _endereco_proibido(ips: list) -> bool:
    """O nome aponta para link-local IPv4 (metadados de nuvem), 0.0.0.0 ou multicast?

    normalizar_url_host só barra o IP digitado; aqui o nome resolvido também
    conta, para que algo como 169.254.169.254.nip.io seja recusado no teste.
    IPv6 link-local (fe80::) é comum em nomes .local da rede de casa junto com
    o IPv4 de verdade, então só recusa quando o nome não tem outro endereço.
    """
    def _ruim(ip):
        return ip.is_link_local or ip.is_unspecified or ip.is_multicast

    if any(ip.version == 4 and _ruim(ip) for ip in ips):
        return True
    return bool(ips) and all(_ruim(ip) for ip in ips)


def _na_tailscale(ips: list | None) -> bool | None:
    """Todos os IPs do nome estão nas faixas da Tailscale? None: o nome não foi
    resolvido (DNS lento ou nome desconhecido)."""
    if not ips:
        return None
    return all(cl.ip_da_tailscale(ip) for ip in ips)


def testar_host(url: str) -> dict:
    """Consulta /api/version do host. Não grava nada e não segue redirecionamento.

    `na_tailscale` diz se o endereço é da Tailscale, pelos IPs para os quais o
    nome aponta: True se todos estão nas faixas dela, False se algum não está,
    None se o nome não foi resolvido.
    """
    url = cl.normalizar_url_host(url)
    ips = _resolver((urlparse(url).hostname or "").rstrip("."))
    if ips is None:
        return {"ok": False, "url": url, "erro": "O nome do host não foi resolvido a tempo (DNS lento).",
                "nome_sugerido": cl.nome_automatico_host(url, "host_remoto"), "na_tailscale": None}
    na_tailscale = _na_tailscale(ips)
    if _endereco_proibido(ips):
        raise cl.ValorInvalido("Esse nome aponta para um endereço que não serve para um host "
                               "Ollama (link-local, 0.0.0.0 ou multicast).")
    try:
        # 3 s para conectar: no Windows a recusa de uma porta fechada do loopback
        # leva cerca de 2 s. Com 2 s, um Ollama local fechado aparecia como
        # "tempo esgotado", que é a mensagem de host fora do alcance.
        r = requests.get(f"{url}/api/version", timeout=(3, 3), allow_redirects=False)
    except requests.RequestException as e:
        tipo = "não respondeu (tempo esgotado)" if isinstance(
            e, requests.exceptions.Timeout) else "recusou ou não foi encontrado"
        return {"ok": False, "url": url, "erro": f"O host {tipo}.",
                "nome_sugerido": cl.nome_automatico_host(url, "host_remoto"),
                "na_tailscale": na_tailscale}
    versao = None
    if r.ok:
        try:
            corpo = r.json()
        except ValueError:
            corpo = None
        if isinstance(corpo, dict) and isinstance(corpo.get("version"), str):
            versao = corpo["version"]
    if r.ok and versao:
        from backend import hosts_sem_resposta
        hosts_sem_resposta.registrar_resposta(url)
    return {"ok": bool(r.ok and versao), "url": url, "versao": versao,
            "erro": None if (r.ok and versao) else f"Respondeu HTTP {r.status_code}, mas não parece um Ollama.",
            "nome_sugerido": cl.nome_automatico_host(url, "host_remoto"), "na_tailscale": na_tailscale}
