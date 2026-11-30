"""Memória curta dos hosts Ollama que não responderam.

Com um host configurado fora do alcance (por exemplo, o host remoto sem rede),
cada consulta pagava o timeout de conexão dele antes de cair para o próximo:
cerca de 1 s a mais em cada chamada ao modelo, medido com o host mudo. Aqui, um
host que não respondeu fica marcado por ESPERA_S segundos e é pulado sem nova
tentativa; depois disso volta a ser consultado normalmente.

Só conta a falha de rede que custou tempo (timeout de conexão ou de leitura,
DNS lento). Conexão recusada não entra: pode significar que o usuário acabou de
abrir o Ollama. Um host que responde, mesmo com erro HTTP, nunca é marcado.

O host local configurado (OLLAMA_LOCAL_URL, qualquer que seja o endereço
deste computador: 127.0.0.1, localhost, host.docker.internal) também nunca é
marcado. Ele é o último recurso da cadeia, e no Windows a recusa de uma porta
fechada leva 1 s ou mais e chega como timeout de conexão: marcá-lo faria o
Ollama local, aberto logo depois, ser pulado por 30 s, sem nenhum host para
tentar. Um host remoto em loopback (túnel SSH, outra porta) é marcado
normalmente.

Uma falha só vale se a tentativa começou depois da última resposta do host:
uma sonda antiga que expira tarde não marca um host que acabou de responder.

Os chamadores continuam usando `requests` diretamente (os testes fazem patch
dele); este módulo só decide se vale tentar e registra o resultado:

    if hosts_sem_resposta.em_espera(host):
        return []                       # mesmo tratamento de host offline
    inicio = hosts_sem_resposta.relogio()
    try:
        resp = requests.get(...)
    except Exception as e:
        hosts_sem_resposta.registrar_falha(host, e, hosts_sem_resposta.relogio() - inicio)
        ...

O relógio é o deste módulo, e não o `time` de quem chama: vários testes trocam
o `time` do módulo testado por um objeto falso sem `monotonic()`.
"""
from __future__ import annotations

import logging
import threading
import time

import requests

logger = logging.getLogger(__name__)

ESPERA_S = 30.0
# Falha mais rápida que isto não é marcada: recusa imediata não custa nada.
FALHA_LENTA_S = 0.5

_lock = threading.Lock()
_ate: dict[str, float] = {}  # host -> instante (monotonic) em que volta a ser testado
_ultima_resposta: dict[str, float] = {}  # host -> instante (monotonic) da última resposta


def relogio() -> float:
    """Relógio monotônico usado para medir quanto a falha custou."""
    return time.monotonic()


def em_espera(host: str | None) -> bool:
    """True se o host não respondeu há menos de ESPERA_S segundos."""
    if not host:
        return False
    with _lock:
        fim = _ate.get(host)
        if fim is None:
            return False
        if time.monotonic() >= fim:
            del _ate[host]
            return False
        return True


def _normal(url: str) -> str:
    return (url or "").strip().rstrip("/").lower()


def _nunca_marcar(host: str) -> bool:
    """É o host local configurado agora? Ver a explicação no topo do módulo.

    Lido de backend.config na hora: a aba Conexões pode trocá-lo em execução.
    """
    from backend import config

    local = getattr(config, "OLLAMA_LOCAL_URL", "")
    return bool(local) and _normal(host) == _normal(local)


def _foi_recusada(erro: BaseException) -> bool:
    """A cadeia de exceções (requests -> urllib3 -> socket) tem uma recusa?"""
    pendentes, vistos = [erro], set()
    while pendentes and len(vistos) < 12:
        e = pendentes.pop()
        if id(e) in vistos:
            continue
        vistos.add(id(e))
        if isinstance(e, ConnectionRefusedError):
            return True
        for prox in (e.__cause__, e.__context__, getattr(e, "reason", None),
                     *(a for a in getattr(e, "args", ()) if isinstance(a, BaseException))):
            if isinstance(prox, BaseException):
                pendentes.append(prox)
    return False


def registrar_falha(host: str | None, erro: BaseException, duracao_s: float) -> bool:
    """Marca o host se a falha foi de rede e demorou. Devolve True se marcou."""
    if not host or _nunca_marcar(host):
        return False
    de_rede = isinstance(erro, (requests.exceptions.ConnectionError,
                                requests.exceptions.Timeout))
    if not (de_rede and duracao_s >= FALHA_LENTA_S) or _foi_recusada(erro):
        return False
    agora = time.monotonic()
    with _lock:
        if agora - duracao_s < _ultima_resposta.get(host, float("-inf")):
            return False  # o host respondeu depois que esta tentativa começou
        ja_estava = host in _ate
        _ate[host] = agora + ESPERA_S
    if not ja_estava:
        logger.info(f"Host Ollama {host} não respondeu em {duracao_s:.1f}s; "
                    f"pulando-o por {ESPERA_S:.0f}s.")
    return True


def registrar_resposta(host: str | None) -> None:
    """O host respondeu: sai da espera, se estava nela."""
    if not host:
        return
    with _lock:
        _ate.pop(host, None)
        _ultima_resposta[host] = time.monotonic()


def hosts_em_espera() -> dict[str, float]:
    """Hosts marcados e quantos segundos faltam para voltarem a ser testados."""
    agora = time.monotonic()
    with _lock:
        return {h: round(fim - agora, 1) for h, fim in _ate.items() if fim > agora}


def limpar() -> None:
    """Esquece todos os hosts marcados (ex.: o usuário trocou a configuração)."""
    with _lock:
        _ate.clear()
        _ultima_resposta.clear()


def reset_for_tests() -> None:
    limpar()
