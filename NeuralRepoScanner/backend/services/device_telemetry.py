"""Telemetria do custo computacional NO DISPOSITIVO (painel da aba Nova Análise).

Responde a três perguntas sobre a inferência local:

1. **Quanta memória ela ocupa?** RAM do sistema e do processo do servidor; RAM e
   VRAM de cada modelo carregado nos hosts Ollama (`GET /api/ps`: `size` e
   `size_vram`); VRAM total/usada da GPU NVIDIA local via `nvidia-smi`, quando
   ele existir.
2. **Quão rápido ela gera?** Tokens/s de decodificação e de leitura do prompt
   (prefill), tempo até o 1º token e tempo de carga do modelo. Os números vêm dos
   contadores NATIVOS que o Ollama devolve no chunk final (`eval_count`,
   `eval_duration`, ...), não de estimativa; o tempo até o 1º token é medido aqui.
3. **Quanto isso pesa para quem usa?** Classificação determinística (ADR 0008:
   nada de LLM) em baixo/moderado/alto, sempre com os motivos.

Sem dependências novas (o projeto é air-gapped): `/proc` no Linux e
`kernel32`/`psapi` via ctypes no Windows; em outros sistemas as leituras de
memória/CPU voltam `None`. Tudo é best-effort: leitura que falha vira `None` e o
painel mostra "indisponível". Nada aqui derruba o endpoint nem a geração.

Limitações conhecidas:
- Em contêiner, `/proc/meminfo` mostra a RAM do HOST, não o limite do cgroup.
- VRAM total só aparece para GPU NVIDIA local; para AMD/Intel, e para hosts
  Ollama remotos, o painel mostra só a VRAM ocupada pelos modelos (`/api/ps`).
- Só o Ollama tem tokens/s medidos: LM Studio e provedores de nuvem não passam
  por aqui (os de nuvem não custam nada ao dispositivo).

Durações usam `time.perf_counter` de propósito: os testes do deadline de geração
mockam `time.monotonic` com um contador de chamadas, e uma leitura extra dele
aqui deslocaria esse contador.
"""
from __future__ import annotations

import itertools
import logging
import os
import shutil
import statistics
import subprocess  # nosec B404 - só nvidia-smi, args fixos, sem shell
import sys
import threading
import time
from collections import Counter, deque
from typing import Any

import requests

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Limiares da classificação de impacto (heurísticos — ver `avaliar_impacto`)
# ---------------------------------------------------------------------------
# Decodificação: a 15 tok/s uma resposta de 1.000 tokens leva ~67 s; a 5 tok/s,
# mais de 3 minutos.
TOKENS_S_MODERADO = 15.0
TOKENS_S_ALTO = 5.0
# Tempo até o 1º token (inclui carga do modelo e leitura do prompt).
TTFT_S_MODERADO = 10.0
TTFT_S_ALTO = 30.0
# RAM disponível do sistema, em % do total.
RAM_LIVRE_PCT_MODERADO = 20.0
RAM_LIVRE_PCT_ALTO = 10.0
# CPU do sistema inteiro: acima disso a interface e o navegador disputam processador.
CPU_PCT_MODERADO = 90.0
# VRAM da GPU local: acima disso o próximo modelo tende a transbordar para a RAM.
VRAM_PCT_MODERADO = 95.0
# Processamento jogado fora em tentativas que falharam (timeout/erro sempre contam).
FALHAS_S_MODERADO = 5.0
# Tipos de falha que gastaram processamento (ou revelam falta de memória). 'conn' e
# 'notfound' falham na hora — são problema de configuração, não custo computacional.
_FALHAS_COM_CUSTO = ("timeout", "http", "badjson", "empty", "exc")

_NIVEIS = ("baixo", "moderado", "alto")

# Campos do chunk final (`done: true`) do /api/generate do Ollama; durações em ns.
CONTADORES_OLLAMA = ("eval_count", "eval_duration", "prompt_eval_count",
                     "prompt_eval_duration", "load_duration", "total_duration")

_MAX_GERACOES = 500        # ring buffer em memória (zera no restart do servidor)
_HISTORICO_PONTOS = 12     # pontos do sparkline / linhas da tabela do painel
_PS_TTL_S = 5.0            # cache do /api/ps por host online
_PS_BACKOFF_S = 30.0       # host que não respondeu só é consultado de novo depois disto
_NVSMI_TTL_S = 10.0
_NVSMI_TIMEOUT_S = 3.0
_CPU_JANELA_MIN_S = 0.5    # leituras mais próximas que isto reaproveitam o último valor


# ---------------------------------------------------------------------------
# Hosts Ollama
# ---------------------------------------------------------------------------

def _hosts_ollama() -> list[str]:
    from backend import config
    hosts: list[str] = []
    for h in (config.OLLAMA_REMOTO_URL, config.OLLAMA_LOCAL_URL):
        if h and h not in hosts:
            hosts.append(h)
    return hosts


def nomes_dos_hosts() -> tuple[str, str]:
    """Nomes do host remoto e do local, como o usuário os chamou na aba Conexões.

    Sem nome dado, o sistema escolhe (nome da máquina na rede, nome deste
    computador ou rótulo genérico). Nunca é a URL.
    """
    from backend import config
    from backend import configuracao_local as cl
    return cl.nomes_dos_hosts(config.OLLAMA_REMOTO_URL, config.NOME_HOST_REMOTO,
                              config.OLLAMA_LOCAL_URL, config.NOME_HOST_LOCAL)


def rotulo_host(host: str | None) -> str:
    """Nome exibível do host, sem expor a URL."""
    from backend import config
    if host and host == config.OLLAMA_REMOTO_URL:
        return nomes_dos_hosts()[0]
    if host and host == config.OLLAMA_LOCAL_URL:
        return nomes_dos_hosts()[1]
    return "outro host" if host else "?"


# ---------------------------------------------------------------------------
# Gerações (tokens/s, tempo até o 1º token)
# ---------------------------------------------------------------------------

class Medicao:
    """Uma tentativa de geração em andamento (criada por `iniciar_geracao`).

    O provider chama `token(n)` a cada chunk com texto e guarda em `contadores`
    os campos do chunk final do Ollama; `concluir_geracao` fecha o registro.
    Só a thread que gera escreve aqui; o painel apenas lê (atribuições simples,
    atômicas no CPython — no máximo lê um valor de um chunk atrás)."""

    __slots__ = ("id", "provider", "modelo", "host", "ts", "inicio",
                 "primeiro_token", "tokens", "contadores")

    def __init__(self, gid: int, provider: str, modelo: str, host: str):
        self.id = gid
        self.provider = provider
        self.modelo = modelo
        self.host = host
        self.ts = time.time()
        self.inicio = time.perf_counter()
        self.primeiro_token: float | None = None
        self.tokens = 0
        self.contadores: dict = {}

    def token(self, tokens: int) -> None:
        """Registra que a geração já emitiu `tokens` chunks com texto (≈ tokens)."""
        if self.primeiro_token is None:
            self.primeiro_token = time.perf_counter()
        self.tokens = tokens


_lock = threading.Lock()
_geracoes: deque = deque(maxlen=_MAX_GERACOES)
_em_andamento: dict[int, Medicao] = {}
_ids = itertools.count(1)


def iniciar_geracao(provider: str, modelo: str, host: str) -> Medicao:
    """Abre a medição de uma tentativa de geração (aparece "ao vivo" no painel)."""
    medicao = Medicao(next(_ids), provider, modelo or "", host or "")
    with _lock:
        _em_andamento[medicao.id] = medicao
    return medicao


def _numero(valor) -> float | None:
    """Número não-negativo (int/float, não bool) ou None."""
    if isinstance(valor, (int, float)) and not isinstance(valor, bool) and valor >= 0:
        return float(valor)
    return None


def _segundos(ns) -> float | None:
    n = _numero(ns)
    return n / 1e9 if n else None


def _taxa(quantidade, segundos: float | None) -> float | None:
    q = _numero(quantidade)
    if q and segundos:
        return q / segundos
    return None


def _arred(valor: float | None, casas: int) -> float | None:
    return round(valor, casas) if valor is not None else None


def concluir_geracao(medicao: Medicao, ok: bool, tipo: str = "ok") -> dict | None:
    """Fecha a medição e guarda o registro no histórico. Nunca levanta."""
    try:
        fim = time.perf_counter()
        c = medicao.contadores or {}
        eval_s = _segundos(c.get("eval_duration"))
        tokens_nativos = _numero(c.get("eval_count"))
        tokens_s = _taxa(tokens_nativos, eval_s)
        fonte = "ollama" if tokens_s is not None else None
        if tokens_s is None and ok and medicao.primeiro_token is not None and medicao.tokens >= 2:
            # Sem os contadores nativos: estimativa pelo relógio, a partir do 1º token.
            decorrido = fim - medicao.primeiro_token
            if decorrido > 0:
                tokens_s = (medicao.tokens - 1) / decorrido
                fonte = "estimada"
        ttft = (medicao.primeiro_token - medicao.inicio
                if medicao.primeiro_token is not None else None)
        registro = {
            "ts": medicao.ts,
            "provider": medicao.provider,
            "modelo": medicao.modelo,
            "host": rotulo_host(medicao.host),
            "ok": bool(ok),
            "tipo": tipo or ("ok" if ok else "exc"),
            "duracao_s": round(fim - medicao.inicio, 3),
            "ttft_s": _arred(ttft, 3),
            "tokens": int(tokens_nativos) if tokens_nativos is not None else medicao.tokens,
            "tokens_prompt": (int(c["prompt_eval_count"])
                              if _numero(c.get("prompt_eval_count")) is not None else None),
            "tokens_s": _arred(tokens_s, 2),
            "prefill_tokens_s": _arred(_taxa(c.get("prompt_eval_count"),
                                             _segundos(c.get("prompt_eval_duration"))), 1),
            "carga_s": _arred(_segundos(c.get("load_duration")), 3),
            "fonte": fonte,
        }
        with _lock:
            _em_andamento.pop(medicao.id, None)
            _geracoes.append(registro)
        return registro
    except Exception as e:  # telemetria nunca derruba a geração
        logger.debug(f"concluir_geracao falhou: {e}")
        with _lock:
            _em_andamento.pop(getattr(medicao, "id", None), None)
        return None


def _mediana(valores: list[float]) -> float | None:
    return statistics.median(valores) if valores else None


def _ao_vivo() -> list[dict]:
    agora = time.perf_counter()
    with _lock:
        ativas = list(_em_andamento.values())
    saida = []
    for m in ativas:
        primeiro, tokens = m.primeiro_token, m.tokens
        taxa = None
        if primeiro is not None and tokens >= 2 and agora > primeiro:
            taxa = (tokens - 1) / (agora - primeiro)
        saida.append({
            "provider": m.provider,
            "modelo": m.modelo,
            "host": rotulo_host(m.host),
            "decorrido_s": round(agora - m.inicio, 1),
            "tokens": tokens,
            "tokens_s": _arred(taxa, 1),
            "ttft_s": _arred(primeiro - m.inicio if primeiro is not None else None, 2),
        })
    return saida


def resumo_geracoes(janela_min: int = 30) -> dict:
    """Agrega as tentativas de geração dos últimos `janela_min` minutos."""
    limite = time.time() - max(1, int(janela_min)) * 60
    with _lock:
        recentes = [r for r in _geracoes if r["ts"] >= limite]
    ok = [r for r in recentes if r["ok"]]
    falhas = [r for r in recentes if not r["ok"]]
    falhas_custo = [r for r in falhas if r["tipo"] in _FALHAS_COM_CUSTO]
    taxas = [r["tokens_s"] for r in ok if r["tokens_s"]]
    ultimo_com_taxa = next((r for r in reversed(ok) if r["tokens_s"]), None)
    ultima_carga = next((r["carga_s"] for r in reversed(ok) if r["carga_s"] is not None), None)
    return {
        "janela_min": int(janela_min),
        "amostras": len(ok),
        "falhas": len(falhas),
        "falhas_com_custo": len(falhas_custo),
        "falhas_por_tipo": dict(Counter(r["tipo"] for r in falhas)),
        "segundos_em_falhas": round(sum(r["duracao_s"] for r in falhas_custo), 1),
        "tokens_gerados": sum(r["tokens"] for r in ok),
        "tokens_s_mediana": _arred(_mediana(taxas), 1),
        "tokens_s_ultimo": ultimo_com_taxa["tokens_s"] if ultimo_com_taxa else None,
        "prefill_tokens_s_mediana": _arred(
            _mediana([r["prefill_tokens_s"] for r in ok if r["prefill_tokens_s"]]), 1),
        "ttft_s_mediana": _arred(
            _mediana([r["ttft_s"] for r in ok if r["ttft_s"] is not None]), 2),
        "duracao_s_mediana": _arred(_mediana([r["duracao_s"] for r in ok]), 1),
        "carga_s_ultima": ultima_carga,
        "historico": recentes[-_HISTORICO_PONTOS:],
        "em_andamento": _ao_vivo(),
    }


# ---------------------------------------------------------------------------
# Memória (sistema e processo do servidor)
# ---------------------------------------------------------------------------

def _meminfo_linux(caminho: str = "/proc/meminfo") -> tuple[int, int] | None:
    """(total, disponível) em bytes a partir de /proc/meminfo."""
    valores: dict[str, int] = {}
    with open(caminho, encoding="ascii", errors="replace") as f:
        for linha in f:
            nome, _, resto = linha.partition(":")
            partes = resto.split()
            if partes and partes[0].isdigit():
                valores[nome.strip()] = int(partes[0]) * 1024  # valores em kB
    total = valores.get("MemTotal")
    if not total:
        return None
    disponivel = valores.get("MemAvailable")
    if disponivel is None:  # kernels < 3.14 não têm MemAvailable
        disponivel = sum(valores.get(k, 0) for k in ("MemFree", "Buffers", "Cached"))
    return total, min(disponivel, total)


def _rss_linux(caminho: str = "/proc/self/status") -> int | None:
    with open(caminho, encoding="ascii", errors="replace") as f:
        for linha in f:
            if linha.startswith("VmRSS:"):
                partes = linha.split()
                if len(partes) >= 2 and partes[1].isdigit():
                    return int(partes[1]) * 1024
    return None


_win: dict[str, Any] = {}


def _win_api() -> dict[str, Any]:
    """Estruturas e funções do kernel32/psapi, preparadas uma vez (só Windows).

    Instâncias PRÓPRIAS de WinDLL: definir argtypes/restype no `ctypes.windll`
    compartilhado mudaria as assinaturas para qualquer outra biblioteca."""
    if _win:
        return _win
    import ctypes
    from ctypes import wintypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32")
    psapi = ctypes.WinDLL("psapi")
    kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MEMORYSTATUSEX)]
    kernel32.GlobalMemoryStatusEx.restype = wintypes.BOOL
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetSystemTimes.argtypes = [ctypes.POINTER(wintypes.FILETIME)] * 3
    kernel32.GetSystemTimes.restype = wintypes.BOOL
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wintypes.DWORD]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
    _win.update(ctypes=ctypes, wintypes=wintypes, kernel32=kernel32, psapi=psapi,
                MEMORYSTATUSEX=MEMORYSTATUSEX,
                PROCESS_MEMORY_COUNTERS=PROCESS_MEMORY_COUNTERS)
    return _win


def _memoria_windows() -> tuple[int, int] | None:
    w = _win_api()
    st = w["MEMORYSTATUSEX"]()
    st.dwLength = w["ctypes"].sizeof(st)
    if not w["kernel32"].GlobalMemoryStatusEx(w["ctypes"].byref(st)):
        return None
    return int(st.ullTotalPhys), int(st.ullAvailPhys)


def _rss_windows() -> int | None:
    w = _win_api()
    c = w["PROCESS_MEMORY_COUNTERS"]()
    c.cb = w["ctypes"].sizeof(c)
    if not w["psapi"].GetProcessMemoryInfo(w["kernel32"].GetCurrentProcess(),
                                           w["ctypes"].byref(c), c.cb):
        return None
    return int(c.WorkingSetSize)


def _memoria_sistema() -> tuple[int, int] | None:
    try:
        if sys.platform == "win32":
            return _memoria_windows()
        if sys.platform.startswith("linux"):
            return _meminfo_linux()
    except Exception as e:
        logger.debug(f"_memoria_sistema falhou: {e}")
    return None


def _memoria_processo() -> int | None:
    try:
        if sys.platform == "win32":
            return _rss_windows()
        if sys.platform.startswith("linux"):
            return _rss_linux()
    except Exception as e:
        logger.debug(f"_memoria_processo falhou: {e}")
    return None


def memoria() -> dict:
    """RAM do sistema (total/disponível/usada) e do processo do servidor, em bytes."""
    sistema = _memoria_sistema()
    total, disponivel = sistema if sistema else (None, None)
    usada = total - disponivel if total is not None else None
    return {
        "total_bytes": total,
        "disponivel_bytes": disponivel,
        "usada_bytes": usada,
        "uso_pct": round(100 * usada / total, 1) if total else None,
        "processo_bytes": _memoria_processo(),
    }


# ---------------------------------------------------------------------------
# CPU (sistema e processo do servidor) — diferença entre duas leituras
# ---------------------------------------------------------------------------

def _tempos_cpu_linux(caminho: str = "/proc/stat") -> tuple[float, float] | None:
    """(ocupado, total) acumulados desde o boot, em jiffies."""
    with open(caminho, encoding="ascii", errors="replace") as f:
        linha = f.readline()
    partes = linha.split()
    if not partes or partes[0] != "cpu":
        return None
    # user nice system idle iowait irq softirq steal (guest já está em user)
    campos = [float(x) for x in partes[1:9]]
    total = sum(campos)
    ocioso = campos[3] + (campos[4] if len(campos) > 4 else 0.0)
    return total - ocioso, total


def _tempos_cpu_windows() -> tuple[float, float] | None:
    w = _win_api()
    ft = w["wintypes"].FILETIME
    ocioso, kernel, usuario = ft(), ft(), ft()
    byref = w["ctypes"].byref
    if not w["kernel32"].GetSystemTimes(byref(ocioso), byref(kernel), byref(usuario)):
        return None

    def _valor(f) -> float:
        return float((f.dwHighDateTime << 32) | f.dwLowDateTime)

    total = _valor(kernel) + _valor(usuario)  # o tempo de kernel inclui o ocioso
    return total - _valor(ocioso), total


def _tempos_cpu_sistema() -> tuple[float, float] | None:
    try:
        if sys.platform == "win32":
            return _tempos_cpu_windows()
        if sys.platform.startswith("linux"):
            return _tempos_cpu_linux()
    except Exception as e:
        logger.debug(f"_tempos_cpu_sistema falhou: {e}")
    return None


_cpu_lock = threading.Lock()
_cpu_estado: dict[str, Any] = {"amostra": None,
                               "valor": {"sistema_pct": None, "processo_pct": None}}


def _pct(valor: float) -> float:
    return round(min(100.0, max(0.0, valor)), 1)


def uso_cpu() -> dict:
    """% de CPU do sistema e do processo do servidor desde a leitura anterior.

    A 1ª chamada só guarda a amostra e devolve `None` (o painel mostra "medindo").
    O % do processo é relativo à máquina inteira (todos os núcleos = 100%)."""
    agora = time.perf_counter()
    sistema = _tempos_cpu_sistema()
    t = os.times()
    processo = t.user + t.system
    with _cpu_lock:
        anterior = _cpu_estado["amostra"]
        if anterior and agora - anterior["t"] < _CPU_JANELA_MIN_S:
            return dict(_cpu_estado["valor"])
        valor: dict[str, float | None] = {"sistema_pct": None, "processo_pct": None}
        if anterior:
            dt = agora - anterior["t"]
            valor["processo_pct"] = _pct(100 * (processo - anterior["processo"])
                                         / (dt * (os.cpu_count() or 1)))
            if sistema and anterior["sistema"]:
                d_ocupado = sistema[0] - anterior["sistema"][0]
                d_total = sistema[1] - anterior["sistema"][1]
                if d_total > 0:
                    valor["sistema_pct"] = _pct(100 * d_ocupado / d_total)
        _cpu_estado["amostra"] = {"t": agora, "processo": processo, "sistema": sistema}
        _cpu_estado["valor"] = valor
        return dict(valor)


# ---------------------------------------------------------------------------
# Modelos carregados no Ollama (RAM x VRAM de cada um)
# ---------------------------------------------------------------------------

_ps_lock = threading.Lock()
_ps_cache: dict[str, dict] = {}


def _inteiro(valor) -> int:
    n = _numero(valor)
    return int(n) if n is not None else 0


def _texto(valor, limite: int = 80) -> str | None:
    return str(valor)[:limite] if valor not in (None, "") else None


def _normalizar_modelo(host: str, bruto: dict) -> dict:
    tamanho = _inteiro(bruto.get("size"))
    vram = _inteiro(bruto.get("size_vram"))
    if tamanho:
        vram = min(vram, tamanho)
    detalhes = bruto.get("details") if isinstance(bruto.get("details"), dict) else {}
    return {
        "host": rotulo_host(host),
        "nome": _texto(bruto.get("name") or bruto.get("model")) or "?",
        "tamanho_bytes": tamanho,
        "vram_bytes": vram,
        "ram_bytes": max(tamanho - vram, 0),
        "gpu_pct": round(100 * vram / tamanho, 1) if tamanho else None,
        "parametros": _texto(detalhes.get("parameter_size"), 20),
        "quantizacao": _texto(detalhes.get("quantization_level"), 20),
        "contexto": _inteiro(bruto.get("context_length")) or None,
        "expira_em": _texto(bruto.get("expires_at"), 40),
    }


def _ps_do_host(host: str) -> dict:
    agora = time.perf_counter()
    with _ps_lock:
        cache = _ps_cache.get(host)
        if cache and agora - cache["t"] < (_PS_TTL_S if cache["online"] else _PS_BACKOFF_S):
            return cache
    from backend import hosts_sem_resposta
    if hosts_sem_resposta.em_espera(host):
        # Não grava no cache: gravar aqui somaria mais 30 s de backoff à espera
        # e o painel demoraria até 1 min para ver o host que voltou.
        return {"t": agora, "online": False, "modelos": []}
    inicio = hosts_sem_resposta.relogio()
    try:
        resp = requests.get(f"{host}/api/ps", timeout=(1, 2))
        hosts_sem_resposta.registrar_resposta(host)
        if resp.status_code != 200:
            raise ValueError(f"HTTP {resp.status_code}")
        corpo = resp.json()
        brutos = corpo.get("models") if isinstance(corpo, dict) else None
        modelos = [_normalizar_modelo(host, m) for m in (brutos or []) if isinstance(m, dict)]
        estado = {"t": agora, "online": True, "modelos": modelos}
    except Exception as e:
        hosts_sem_resposta.registrar_falha(host, e, hosts_sem_resposta.relogio() - inicio)
        logger.debug(f"device_telemetry: /api/ps falhou em {rotulo_host(host)}: {e}")
        estado = {"t": agora, "online": False, "modelos": []}
    with _ps_lock:
        _ps_cache[host] = estado
    return estado


def modelos_carregados() -> tuple[list[dict], list[dict]]:
    """(modelos carregados em todos os hosts, status de cada host)."""
    modelos: list[dict] = []
    hosts: list[dict] = []
    for host in _hosts_ollama():
        estado = _ps_do_host(host)
        hosts.append({"host": rotulo_host(host), "online": estado["online"]})
        modelos.extend(estado["modelos"])
    return modelos, hosts


# ---------------------------------------------------------------------------
# GPU NVIDIA local (nvidia-smi, se existir)
# ---------------------------------------------------------------------------

_nv_lock = threading.Lock()
_nv_cache: dict[str, Any] = {"t": None, "gpus": []}


def _parse_nvidia_smi(saida: str) -> list[dict]:
    """Linhas `nome, total MiB, usada MiB, uso %` (csv,noheader,nounits)."""
    gpus = []
    for linha in (saida or "").splitlines():
        partes = [p.strip() for p in linha.rsplit(",", 3)]
        if len(partes) != 4:
            continue
        nome, total, usada, uso = partes
        try:
            total_b = int(float(total) * 1024 * 1024)
            usada_b = int(float(usada) * 1024 * 1024)
        except ValueError:
            continue
        try:
            uso_pct = float(uso)
        except ValueError:  # "[N/A]" em algumas GPUs
            uso_pct = None
        gpus.append({
            "nome": nome[:80],
            "vram_total_bytes": total_b,
            "vram_usada_bytes": usada_b,
            "vram_pct": round(100 * usada_b / total_b, 1) if total_b else None,
            "uso_pct": uso_pct,
        })
    return gpus


def gpus_nvidia() -> list[dict]:
    """GPUs NVIDIA desta máquina (VRAM total/usada, % de uso); [] sem nvidia-smi."""
    agora = time.perf_counter()
    with _nv_lock:
        if _nv_cache["t"] is not None and agora - _nv_cache["t"] < _NVSMI_TTL_S:
            return list(_nv_cache["gpus"])
    gpus: list[dict] = []
    exe = shutil.which("nvidia-smi")
    if exe:
        extra: dict[str, Any] = {}
        if sys.platform == "win32":
            # Sem isto, com o servidor sem console (NeuralLauncher.vbs), cada leitura
            # piscaria uma janela de console na tela.
            extra["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(  # nosec B603 - executável resolvido no PATH, args fixos, sem shell
                [exe, "--query-gpu=name,memory.total,memory.used,utilization.gpu",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=_NVSMI_TIMEOUT_S, shell=False, **extra,
            )
            if proc.returncode == 0:
                gpus = _parse_nvidia_smi(proc.stdout)
        except Exception as e:
            logger.debug(f"device_telemetry: nvidia-smi falhou: {e}")
    with _nv_lock:
        _nv_cache["t"] = agora
        _nv_cache["gpus"] = gpus
    return list(gpus)


# ---------------------------------------------------------------------------
# Impacto na experiência do usuário (determinístico)
# ---------------------------------------------------------------------------

def _duracao_legivel(segundos: float) -> str:
    if segundos < 1:
        return "menos de 1 s"
    if segundos < 90:
        return f"{segundos:.0f} s"
    return f"{segundos / 60:.1f} min".replace(".", ",")


def _num(valor: float, casas: int = 1) -> str:
    return f"{valor:.{casas}f}".replace(".", ",")


def avaliar_impacto(mem: dict, cpu: dict, modelos: list[dict], gpus: list[dict],
                    geracao: dict) -> dict:
    """Classifica o impacto da inferência local em baixo/moderado/alto, com motivos.

    Cada regra olha um sinal medido e diz, em linguagem de quem usa, o que ele
    significa; o nível final é o pior entre as regras. Os limiares estão no topo
    do módulo e são heurísticos (não há um padrão da indústria para eles)."""
    motivos: list[dict] = []

    def _add(nivel: str, texto: str) -> None:
        motivos.append({"nivel": nivel, "texto": texto})

    total, disponivel = mem.get("total_bytes"), mem.get("disponivel_bytes")
    if total and disponivel is not None:
        livre = 100 * disponivel / total
        if livre < RAM_LIVRE_PCT_ALTO:
            _add("alto", f"RAM quase esgotada ({livre:.0f}% livre): o sistema passa a usar "
                         f"o disco como memória e tudo fica lento.")
        elif livre < RAM_LIVRE_PCT_MODERADO:
            _add("moderado", f"RAM com pouca folga ({livre:.0f}% livre): abrir outro "
                             f"programa ou carregar um modelo maior pode travar a máquina.")

    for m in modelos:
        if not m.get("tamanho_bytes"):
            continue
        if not m.get("vram_bytes"):
            _add("alto", f"{m['nome']} ({m['host']}) roda 100% na CPU, sem GPU: a geração "
                         f"fica muito lenta e a máquina, carregada.")
        elif m.get("ram_bytes"):
            fora = 100 - (m.get("gpu_pct") or 0)
            _add("moderado", f"{m['nome']} ({m['host']}) tem {fora:.0f}% do modelo fora da "
                             f"GPU (offload parcial): cada token passa pela CPU.")

    tps = geracao.get("tokens_s_mediana")
    if tps:
        estimativa = _duracao_legivel(1000 / tps)
        if tps < TOKENS_S_ALTO:
            _add("alto", f"Geração lenta ({_num(tps)} tokens/s): uma resposta de 1.000 "
                         f"tokens leva cerca de {estimativa}.")
        elif tps < TOKENS_S_MODERADO:
            _add("moderado", f"Geração moderada ({_num(tps)} tokens/s): uma resposta de "
                             f"1.000 tokens leva cerca de {estimativa}.")

    ttft = geracao.get("ttft_s_mediana")
    if ttft is not None:
        if ttft >= TTFT_S_ALTO:
            _add("alto", f"Espera longa até o 1º token ({_num(ttft)} s, mediana): carga do "
                         f"modelo ou prompt muito grande.")
        elif ttft >= TTFT_S_MODERADO:
            _add("moderado", f"Espera perceptível até o 1º token ({_num(ttft)} s, mediana).")

    n_falhas = geracao.get("falhas_com_custo") or 0
    perdidos = geracao.get("segundos_em_falhas") or 0
    tipos_custo = {t: n for t, n in (geracao.get("falhas_por_tipo") or {}).items()
                   if t in _FALHAS_COM_CUSTO}
    if n_falhas and (perdidos >= FALHAS_S_MODERADO or "timeout" in tipos_custo
                     or "http" in tipos_custo):
        tipos = ", ".join(f"{t}: {n}" for t, n in sorted(tipos_custo.items()))
        quantas = ("1 tentativa de geração falhou" if n_falhas == 1
                   else f"{n_falhas} tentativas de geração falharam")
        _add("moderado", f"{quantas} ({tipos}), com {_duracao_legivel(perdidos)} de "
                         f"processamento perdido.")

    cpu_sis = cpu.get("sistema_pct")
    if cpu_sis is not None and cpu_sis >= CPU_PCT_MODERADO:
        _add("moderado", f"CPU do sistema em {cpu_sis:.0f}%: a interface e o navegador "
                         f"disputam processador com a inferência.")

    for g in gpus:
        if g.get("vram_pct") is not None and g["vram_pct"] >= VRAM_PCT_MODERADO:
            _add("moderado", f"VRAM da {g['nome']} em {g['vram_pct']:.0f}%: um modelo maior "
                             f"tende a transbordar para a RAM.")

    motivos.sort(key=lambda m: -_NIVEIS.index(m["nivel"]))
    nivel = motivos[0]["nivel"] if motivos else "baixo"
    return {
        "nivel": nivel,
        "motivos": motivos,
        "segundos_por_1000_tokens": round(1000 / tps, 1) if tps else None,
        "com_dados_de_geracao": bool(geracao.get("amostras")),
    }


# ---------------------------------------------------------------------------
# Coleta completa (GET /api/device/metrics)
# ---------------------------------------------------------------------------

def coletar(janela_min: int = 30) -> dict:
    """Snapshot completo para o painel. `coleta_ms` é o tempo gasto aqui dentro —
    o frontend o desconta da latência medida para isolar a fila do servidor."""
    t0 = time.perf_counter()
    mem = memoria()
    cpu = uso_cpu()
    modelos, hosts = modelos_carregados()
    gpus = gpus_nvidia()
    geracao = resumo_geracoes(janela_min)
    return {
        "timestamp": time.time(),
        "plataforma": sys.platform,
        "nucleos": os.cpu_count(),
        "memoria": mem,
        "cpu": cpu,
        "gpus": gpus,
        "modelos": modelos,
        "hosts": hosts,
        "geracao": geracao,
        "impacto": avaliar_impacto(mem, cpu, modelos, gpus, geracao),
        "coleta_ms": round((time.perf_counter() - t0) * 1000, 1),
    }


def reset_for_tests() -> None:
    """Helper de teste — limpa histórico, medições em andamento e caches."""
    with _lock:
        _geracoes.clear()
        _em_andamento.clear()
    with _ps_lock:
        _ps_cache.clear()
    with _nv_lock:
        _nv_cache["t"] = None
        _nv_cache["gpus"] = []
    with _cpu_lock:
        _cpu_estado["amostra"] = None
        _cpu_estado["valor"] = {"sistema_pct": None, "processo_pct": None}
