# -*- coding: utf-8 -*-
"""Benchmark de quantização: o mesmo modelo em níveis de precisão diferentes.

Compara, no Ollama desta máquina, variantes quantizadas de um mesmo modelo
(por exemplo Q4_K_M, Q8_0 e FP16) executando a tarefa real da aplicação: o
prompt da análise rápida de repositório (`montar_prompt_repositorio`), sobre
casos fixos com gabarito definido antes da execução (benchmark_casos.json).

Uso, com o Ollama rodando e os modelos já baixados:

    cd NeuralRepoScanner
    python scripts/benchmark_quantizacao.py \\
        --modelos qwen2.5-coder:7b-instruct-q4_K_M qwen2.5-coder:7b-instruct-q8_0

O que mede, por execução:
  * tempo até o 1º token (no cliente) e tempo total;
  * tokens/s de geração e de leitura do prompt (contadores nativos do Ollama);
  * memória do modelo carregado (`/api/ps`: tamanho total e parte em VRAM);
  * pico de RAM do sistema e de VRAM da GPU NVIDIA durante a geração;
  * potência média e energia da GPU (nvidia-smi) e, no Linux, do pacote da
    CPU (RAPL), quando o sistema permite a leitura;
  * qualidade da resposta por uma rubrica explícita de 0 a 10 (ver `pontuar`).

Protocolo: os modelos rodam um de cada vez. Antes de cada um, todos os modelos
são descarregados e a linha de base de RAM/VRAM é medida; depois vem uma
geração de aquecimento (descartada, registra a carga a frio) e as repetições.
A temperatura, a semente, o contexto e o prompt são os mesmos para todos.

Saída em docs/benchmark-quantizacao/<data-hora>/:
  brutos.jsonl              uma linha por execução, com a resposta bruta
  ambiente.json             hardware, versões, parâmetros e dados dos modelos
  resumo.json / .csv / .md  medianas, faixas e comparação com o 1º modelo
  avaliacao_cega.csv        respostas embaralhadas e sem o nome do modelo,
                            para a nota humana às cegas
  avaliacao_cega_chave.csv  a chave que liga cada resposta ao seu modelo

Nada aqui sai da máquina: o script só fala com o Ollama do --host.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import platform
import random
import shutil
import statistics
import subprocess  # nosec B404 - nvidia-smi e git com argumentos fixos, sem shell
import sys
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlparse

import requests

RAIZ_APP = Path(__file__).resolve().parents[1]
RAIZ_REPO = RAIZ_APP.parent
if str(RAIZ_APP) not in sys.path:
    sys.path.insert(0, str(RAIZ_APP))

from backend.llm_analyzer import montar_prompt_repositorio  # noqa: E402
from backend.llm_providers import extract_json  # noqa: E402
from backend.services.device_telemetry import memoria  # noqa: E402

VERSAO = 1
CASOS_PADRAO = Path(__file__).resolve().parent / "benchmark_casos.json"
SAIDA_PADRAO = RAIZ_REPO / "docs" / "benchmark-quantizacao"

# Mesmos valores da análise rápida da aplicação (llm_providers._gerar_uma_vez
# com json_mode e _call_ollama_with_escalation). A semente fixa é só do
# benchmark, para que duas execuções do mesmo modelo sejam comparáveis.
TEMPERATURA = 0.1
NUM_PREDICT = 1536
SEMENTE = 42

CHAVES_RESPOSTA = (
    "repositorio", "descricao_simplificada", "seguro", "nivel_risco",
    "observacoes_seguranca", "aplicabilidade", "cuidados_implementacao",
)

# Rubrica de qualidade (total 10). Resposta que não é um objeto JSON vale 0,
# porque a aplicação não consegue usá-la.
PESOS = {
    "chaves": 1.0,          # proporção das 7 chaves pedidas no prompt
    "seguro": 3.0,          # veredito Sim/Não igual ao gabarito
    "nivel_risco": 2.0,     # nível dentro da faixa aceita no gabarito
    "evidencias": 3.0,      # proporção dos grupos de evidência citados
    "aplicabilidade": 1.0,  # cita o projeto do portfólio esperado, quando há
}
NIVEIS = {"baixo": "Baixo", "medio": "Médio", "alto": "Alto", "critico": "Crítico"}


# ---------------------------------------------------------------------------
# Rubrica de qualidade
# ---------------------------------------------------------------------------

def _normalizar(texto: str) -> str:
    """Minúsculas e sem acentos, para comparar termos sem depender da grafia."""
    sem_acento = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in sem_acento if not unicodedata.combining(c)).lower()


def _texto(valor) -> str:
    if valor is None:
        return ""
    if isinstance(valor, str):
        return valor
    return json.dumps(valor, ensure_ascii=False)


def _veredito(valor) -> str | None:
    n = _normalizar(_texto(valor)).strip()
    if n.startswith("sim"):
        return "Sim"
    if n.startswith("nao"):
        return "Não"
    return None


def _nivel(valor) -> str | None:
    n = _normalizar(_texto(valor)).strip()
    for chave, rotulo in NIVEIS.items():
        if n.startswith(chave):
            return rotulo
    return None


def pontuar(resposta, gabarito: dict) -> dict:
    """Aplica a rubrica a uma resposta já convertida de JSON.

    Os termos de evidência são procurados em `observacoes_seguranca` e
    `cuidados_implementacao`. Cada grupo do gabarito conta como atendido se
    qualquer termo dele aparece; a comparação ignora acentos e maiúsculas.
    """
    if not isinstance(resposta, dict):
        return {"json_valido": False, "chaves": 0.0, "seguro_ok": False,
                "nivel_ok": False, "evidencias": 0.0, "aplicabilidade_ok": False,
                "seguro": None, "nivel_risco": None, "nota": 0.0}

    chaves = sum(1 for c in CHAVES_RESPOSTA if c in resposta) / len(CHAVES_RESPOSTA)
    seguro = _veredito(resposta.get("seguro"))
    nivel = _nivel(resposta.get("nivel_risco"))
    seguro_ok = seguro == gabarito["seguro"]
    nivel_ok = nivel in gabarito["nivel_risco"]

    alvo = _normalizar(_texto(resposta.get("observacoes_seguranca")) + " "
                       + _texto(resposta.get("cuidados_implementacao")))
    grupos = gabarito.get("evidencias") or []
    atendidos = [any(_normalizar(t) in alvo for t in grupo) for grupo in grupos]
    evidencias = sum(atendidos) / len(grupos) if grupos else 1.0

    projeto = gabarito.get("projeto_aplicavel")
    aplicabilidade_ok = (not projeto) or (
        _normalizar(projeto) in _normalizar(_texto(resposta.get("aplicabilidade"))))

    nota = (PESOS["chaves"] * chaves
            + PESOS["seguro"] * seguro_ok
            + PESOS["nivel_risco"] * nivel_ok
            + PESOS["evidencias"] * evidencias
            + PESOS["aplicabilidade"] * aplicabilidade_ok)
    return {"json_valido": True, "chaves": round(chaves, 3), "seguro_ok": seguro_ok,
            "nivel_ok": nivel_ok, "evidencias": round(evidencias, 3),
            "aplicabilidade_ok": bool(aplicabilidade_ok), "seguro": seguro,
            "nivel_risco": nivel, "nota": round(nota, 2)}


# ---------------------------------------------------------------------------
# Medições do dispositivo
# ---------------------------------------------------------------------------

def ler_gpus_nvidia() -> list[dict]:
    """VRAM usada e potência de cada GPU NVIDIA; [] sem nvidia-smi."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    try:
        proc = subprocess.run(  # nosec B603 - executável do PATH, args fixos, sem shell
            [exe, "--query-gpu=name,memory.total,memory.used,utilization.gpu,power.draw",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5, shell=False,
        )
    except Exception:
        return []
    if proc.returncode != 0:
        return []
    gpus = []
    for linha in proc.stdout.splitlines():
        partes = [p.strip() for p in linha.rsplit(",", 4)]
        if len(partes) != 5:
            continue
        nome, total, usada, uso, potencia = partes

        def _num(v):
            try:
                return float(v)
            except ValueError:  # "[N/A]" em algumas GPUs
                return None
        total_mib, usada_mib = _num(total), _num(usada)
        gpus.append({
            "nome": nome[:80],
            "vram_total_bytes": int(total_mib * 1024 * 1024) if total_mib is not None else None,
            "vram_usada_bytes": int(usada_mib * 1024 * 1024) if usada_mib is not None else None,
            "uso_pct": _num(uso),
            "potencia_w": _num(potencia),
        })
    return gpus


_RAPL = Path("/sys/class/powercap")


def ler_rapl_uj() -> tuple[int, int] | None:
    """Energia acumulada dos pacotes de CPU (µJ) e o valor em que o contador
    volta a zero. Só Linux; muitas distribuições exigem root para ler."""
    if not _RAPL.is_dir():
        return None
    total = maximo = 0
    achou = False
    for zona in sorted(_RAPL.glob("intel-rapl:*")):
        if zona.name.count(":") != 1:  # só pacotes (intel-rapl:0), não subzonas
            continue
        try:
            total += int((zona / "energy_uj").read_text().strip())
            maximo += int((zona / "max_energy_range_uj").read_text().strip())
            achou = True
        except (OSError, ValueError):
            return None
    return (total, maximo) if achou else None


def _delta_rapl_wh(antes, depois) -> float | None:
    if not antes or not depois:
        return None
    delta = depois[0] - antes[0]
    if delta < 0:  # o contador deu a volta
        delta += antes[1]
    return delta / 1e6 / 3600


class Amostrador:
    """Lê RAM do sistema, VRAM e potência da GPU em intervalos fixos."""

    def __init__(self, intervalo_s: float, ativo: bool):
        self.intervalo_s = intervalo_s
        self.ativo = ativo
        self.amostras: list[dict] = []
        self._parar = threading.Event()
        self._thread: threading.Thread | None = None

    def _amostrar(self) -> None:
        gpus = ler_gpus_nvidia()
        vram = [g["vram_usada_bytes"] for g in gpus if g["vram_usada_bytes"] is not None]
        potencia = [g["potencia_w"] for g in gpus if g["potencia_w"] is not None]
        self.amostras.append({
            "t": time.perf_counter(),
            "ram_usada_bytes": memoria().get("usada_bytes"),
            "vram_usada_bytes": sum(vram) if vram else None,
            "potencia_w": sum(potencia) if potencia else None,
        })

    def _laco(self) -> None:
        while not self._parar.wait(self.intervalo_s):
            self._amostrar()

    def __enter__(self) -> "Amostrador":
        if self.ativo:
            self._amostrar()
            self._thread = threading.Thread(target=self._laco, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        if self._thread:
            self._parar.set()
            self._thread.join(timeout=10)
            self._amostrar()

    def resultado(self) -> dict:
        def _pico(chave):
            valores = [a[chave] for a in self.amostras if a[chave] is not None]
            return max(valores) if valores else None

        pontos = [(a["t"], a["potencia_w"]) for a in self.amostras if a["potencia_w"] is not None]
        energia_wh = potencia_media = None
        if len(pontos) >= 2:
            joules = sum((p0 + p1) / 2 * (t1 - t0)
                         for (t0, p0), (t1, p1) in zip(pontos, pontos[1:]))
            duracao = pontos[-1][0] - pontos[0][0]
            energia_wh = joules / 3600
            potencia_media = joules / duracao if duracao > 0 else None
        return {"ram_pico_bytes": _pico("ram_usada_bytes"),
                "vram_pico_bytes": _pico("vram_usada_bytes"),
                "potencia_media_w": _arred(potencia_media, 1),
                "energia_gpu_wh": _arred(energia_wh, 5),
                "amostras": len(self.amostras)}


def linha_de_base(n: int = 3, intervalo_s: float = 0.5) -> dict:
    """Média de RAM e VRAM usadas com nenhum modelo carregado."""
    ram, vram = [], []
    for i in range(n):
        if i:
            time.sleep(intervalo_s)
        m = memoria().get("usada_bytes")
        if m is not None:
            ram.append(m)
        usadas = [g["vram_usada_bytes"] for g in ler_gpus_nvidia()
                  if g["vram_usada_bytes"] is not None]
        if usadas:
            vram.append(sum(usadas))
    return {"ram_usada_bytes": int(statistics.mean(ram)) if ram else None,
            "vram_usada_bytes": int(statistics.mean(vram)) if vram else None}


# ---------------------------------------------------------------------------
# Cliente do Ollama
# ---------------------------------------------------------------------------

_CONTADORES = ("total_duration", "load_duration", "prompt_eval_count",
               "prompt_eval_duration", "eval_count", "eval_duration")


class Ollama:
    def __init__(self, host: str, timeout_s: float):
        self.host = host.rstrip("/")
        self.timeout_s = timeout_s

    def _get(self, rota: str) -> dict:
        r = requests.get(self.host + rota, timeout=(5, 30))
        r.raise_for_status()
        return r.json()

    def versao(self) -> str | None:
        return self._get("/api/version").get("version")

    def modelos_baixados(self) -> list[dict]:
        return self._get("/api/tags").get("models") or []

    def carregados(self) -> list[dict]:
        return self._get("/api/ps").get("models") or []

    def mostrar(self, modelo: str) -> dict:
        for corpo in ({"model": modelo}, {"name": modelo}):  # "name" nas versões antigas
            r = requests.post(self.host + "/api/show", json=corpo, timeout=(5, 30))
            if r.status_code == 200:
                return r.json()
        r.raise_for_status()
        return {}

    def baixar(self, modelo: str) -> None:
        with requests.post(self.host + "/api/pull", json={"model": modelo, "name": modelo},
                           stream=True, timeout=(10, 600)) as r:
            r.raise_for_status()
            ultimo = ""
            for linha in r.iter_lines():
                if not linha:
                    continue
                evento = json.loads(linha)
                if evento.get("error"):
                    raise RuntimeError(evento["error"])
                status = evento.get("status", "")
                if status != ultimo:
                    print(f"    {modelo}: {status}")
                    ultimo = status

    def descarregar_todos(self, espera_s: float = 60) -> None:
        for m in self.carregados():
            nome = m.get("model") or m.get("name")
            requests.post(self.host + "/api/generate",
                          json={"model": nome, "keep_alive": 0}, timeout=(5, 60))
        limite = time.monotonic() + espera_s
        while self.carregados() and time.monotonic() < limite:
            time.sleep(0.5)

    def gerar(self, modelo: str, prompt: str, opcoes: dict, keep_alive: str = "30m") -> dict:
        """Geração em streaming. Mede o 1º token no cliente e devolve os
        contadores nativos do último pedaço (`done: true`)."""
        t0 = time.perf_counter()
        ttft = None
        partes: list[str] = []
        contadores: dict = {}
        try:
            with requests.post(self.host + "/api/generate",
                               json={"model": modelo, "prompt": prompt, "stream": True,
                                     "options": opcoes, "keep_alive": keep_alive},
                               stream=True, timeout=(10, self.timeout_s)) as r:
                if r.status_code != 200:
                    return {"ok": False, "erro": f"HTTP {r.status_code}: {r.text[:300]}",
                            "texto": "", "ttft_s": None,
                            "total_s": time.perf_counter() - t0, "contadores": {}}
                for linha in r.iter_lines():
                    if not linha:
                        continue
                    pedaco = json.loads(linha)
                    if pedaco.get("error"):
                        return {"ok": False, "erro": str(pedaco["error"]),
                                "texto": "".join(partes), "ttft_s": ttft,
                                "total_s": time.perf_counter() - t0, "contadores": {}}
                    texto = pedaco.get("response") or ""
                    if ttft is None and (texto or pedaco.get("thinking")):
                        ttft = time.perf_counter() - t0
                    partes.append(texto)
                    if pedaco.get("done"):
                        contadores = {k: pedaco.get(k) for k in _CONTADORES}
                        break
        except requests.RequestException as e:
            return {"ok": False, "erro": f"{type(e).__name__}: {e}", "texto": "".join(partes),
                    "ttft_s": ttft, "total_s": time.perf_counter() - t0, "contadores": {}}
        ok = bool(contadores)
        return {"ok": ok, "erro": None if ok else "stream terminou sem 'done'",
                "texto": "".join(partes), "ttft_s": ttft,
                "total_s": time.perf_counter() - t0, "contadores": contadores}


# ---------------------------------------------------------------------------
# Execução
# ---------------------------------------------------------------------------

def _arred(valor, casas: int):
    return None if valor is None else round(valor, casas)


def _seg(ns) -> float | None:
    return ns / 1e9 if isinstance(ns, (int, float)) else None


def _taxa(qtd, ns) -> float | None:
    s = _seg(ns)
    return qtd / s if isinstance(qtd, (int, float)) and s else None


def host_e_local(host: str) -> bool:
    nome = (urlparse(host).hostname or "").lower()
    return nome in ("localhost", "::1") or nome.startswith("127.")


def _git_commit() -> str | None:
    git = shutil.which("git")
    if not git:
        return None
    try:
        proc = subprocess.run([git, "-C", str(RAIZ_REPO), "rev-parse", "--short", "HEAD"],  # nosec B603
                              capture_output=True, text=True, timeout=5, shell=False)
        return proc.stdout.strip() or None
    except Exception:
        return None


def _cpu() -> str:
    try:
        for linha in Path("/proc/cpuinfo").read_text().splitlines():
            if linha.startswith("model name"):
                return linha.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or platform.machine()


def descrever_ambiente(ollama: Ollama, args, local: bool) -> dict:
    mem = memoria()
    return {
        "script_versao": VERSAO,
        "data": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "commit": _git_commit(),
        # Os resultados vão para o Git: o endereço de um host remoto (IP da
        # rede ou da tailnet) não é gravado, só o fato de ser remoto.
        "host_ollama": ollama.host if local else "remoto (endereço omitido)",
        "ollama_local": local,
        "ollama_versao": ollama.versao(),
        "so": platform.platform(),
        "python": platform.python_version(),
        "cpu": _cpu(),
        "nucleos_logicos": os.cpu_count(),
        "ram_total_bytes": mem.get("total_bytes"),
        "gpus": [{"nome": g["nome"], "vram_total_bytes": g["vram_total_bytes"]}
                 for g in ler_gpus_nvidia()],
        "rapl_disponivel": ler_rapl_uj() is not None,
        "parametros": {
            "modelos": args.modelos, "repeticoes": args.repeticoes,
            "temperatura": args.temperatura, "semente": args.semente,
            "num_ctx": args.num_ctx, "num_predict": args.num_predict,
            "intervalo_amostra_s": args.intervalo_amostra,
            "casos": caminho_para_registro(args.casos), "limite_casos": args.limite_casos,
        },
    }


def caminho_para_registro(caminho: Path) -> str:
    """Caminho que vai para ambiente.json e resumo.json, que são versionados:
    relativo à raiz do repositório, ou só o nome do arquivo quando ele está fora
    dela. O caminho absoluto levava o nome do usuário da máquina para o Git."""
    try:
        return Path(caminho).resolve().relative_to(RAIZ_REPO.resolve()).as_posix()
    except ValueError:
        return Path(caminho).name


def _nonce_do_caso(caso: dict) -> str:
    """Nonce fixo por caso: o prompt fica idêntico em todos os modelos."""
    return hashlib.sha256(caso["id"].encode("utf-8")).hexdigest()[:8]


def _rotulo(modelo: str, detalhes: dict) -> str:
    return detalhes.get("quantization_level") or modelo


def executar_modelo(ollama: Ollama, modelo: str, casos: list[dict], contexto: str,
                    args, local: bool, gravar) -> dict:
    """Roda todas as repetições de um modelo e devolve os dados do modelo."""
    print(f"\n=== {modelo} ===")
    ollama.descarregar_todos()
    base = linha_de_base() if local else {"ram_usada_bytes": None, "vram_usada_bytes": None}

    info = ollama.mostrar(modelo)
    detalhes = info.get("details") or {}
    rotulo = _rotulo(modelo, detalhes)
    disco = next((m for m in ollama.modelos_baixados()
                  if (m.get("model") or m.get("name")) == modelo), {})

    opcoes = {"temperature": args.temperatura, "seed": args.semente,
              "num_ctx": args.num_ctx, "num_predict": args.num_predict}

    print("  aquecimento (carga a frio)...")
    aquec = ollama.gerar(modelo, "Responda apenas: ok", {**opcoes, "num_predict": 8})
    if not aquec["ok"]:
        raise RuntimeError(f"aquecimento de {modelo} falhou: {aquec['erro']}")
    carregado = next((m for m in ollama.carregados()
                      if (m.get("model") or m.get("name")) == modelo), {})
    size, size_vram = carregado.get("size"), carregado.get("size_vram")

    dados_modelo = {
        "modelo": modelo, "rotulo": rotulo, "detalhes": detalhes,
        "digest": disco.get("digest"), "tamanho_disco_bytes": disco.get("size"),
        "carga_fria": {"load_duration_s": _arred(_seg(aquec["contadores"].get("load_duration")), 3),
                       "total_s": _arred(aquec["total_s"], 3)},
        "memoria_ollama": {
            "size_bytes": size, "size_vram_bytes": size_vram,
            "pct_na_gpu": round(100 * size_vram / size, 1) if size and size_vram is not None else None,
            "context_length": carregado.get("context_length"),
        },
        "linha_de_base": base,
    }

    total = args.repeticoes * len(casos)
    n = 0
    for rep in range(1, args.repeticoes + 1):
        for caso in casos:
            n += 1
            prompt = montar_prompt_repositorio(caso["repo"], contexto, nonce=_nonce_do_caso(caso))
            rapl_antes = ler_rapl_uj() if local else None
            with Amostrador(args.intervalo_amostra, ativo=local) as amostrador:
                g = ollama.gerar(modelo, prompt, opcoes)
            rapl_depois = ler_rapl_uj() if local else None
            medidas = amostrador.resultado()
            resposta = extract_json(g["texto"]) if g["ok"] else None
            if isinstance(resposta, list) and len(resposta) == 1 and isinstance(resposta[0], dict):
                resposta = resposta[0]  # mesmo desembrulho da aplicação (_dados_objeto)
            avaliacao = pontuar(resposta if isinstance(resposta, dict) else None, caso["gabarito"])
            c = g["contadores"]
            registro = {
                "modelo": modelo, "rotulo": rotulo, "caso": caso["id"], "tipo": caso.get("tipo"),
                "repeticao": rep, "ok": g["ok"], "erro": g["erro"],
                "ttft_s": _arred(g["ttft_s"], 3), "total_s": _arred(g["total_s"], 3),
                "tokens_s_geracao": _arred(_taxa(c.get("eval_count"), c.get("eval_duration")), 2),
                "tokens_s_prompt": _arred(_taxa(c.get("prompt_eval_count"), c.get("prompt_eval_duration")), 2),
                "tokens_prompt": c.get("prompt_eval_count"), "tokens_gerados": c.get("eval_count"),
                "load_s": _arred(_seg(c.get("load_duration")), 3),
                "ram_pico_bytes": medidas["ram_pico_bytes"],
                "vram_pico_bytes": medidas["vram_pico_bytes"],
                "ram_incremento_bytes": (medidas["ram_pico_bytes"] - base["ram_usada_bytes"]
                                         if medidas["ram_pico_bytes"] is not None
                                         and base["ram_usada_bytes"] is not None else None),
                "vram_incremento_bytes": (medidas["vram_pico_bytes"] - base["vram_usada_bytes"]
                                          if medidas["vram_pico_bytes"] is not None
                                          and base["vram_usada_bytes"] is not None else None),
                "potencia_media_gpu_w": medidas["potencia_media_w"],
                "energia_gpu_wh": medidas["energia_gpu_wh"],
                "energia_cpu_wh": _arred(_delta_rapl_wh(rapl_antes, rapl_depois), 5),
                "amostras": medidas["amostras"],
                "avaliacao": avaliacao,
                "resposta_json": resposta if isinstance(resposta, dict) else None,
                "resposta_bruta": g["texto"],
                "contadores_ollama": c,
            }
            gravar(registro)
            tps = registro["tokens_s_geracao"]
            print(f"  [{n}/{total}] rep {rep} {caso['id']}: "
                  f"{'ok' if g['ok'] else 'ERRO'} | {registro['total_s']} s | "
                  f"{tps if tps is not None else '-'} tok/s | nota {avaliacao['nota']}"
                  + (f" | {g['erro']}" if g["erro"] else ""))
    ollama.descarregar_todos()
    return dados_modelo


# ---------------------------------------------------------------------------
# Resumo
# ---------------------------------------------------------------------------

# (chave, nome na tabela, nome curto na frase de comparação)
METRICAS = (
    ("tokens_s_geracao", "Tokens/s (geração)", "tokens/s de geração"),
    ("tokens_s_prompt", "Tokens/s (leitura do prompt)", "tokens/s de leitura do prompt"),
    ("ttft_s", "Tempo até o 1º token (s)", "tempo até o 1º token"),
    ("total_s", "Tempo total por análise (s)", "tempo total"),
    ("ram_incremento_bytes", "RAM do sistema acima da base (GB)", "RAM acima da base"),
    ("vram_incremento_bytes", "VRAM acima da base (GB)", "VRAM acima da base"),
    ("potencia_media_gpu_w", "Potência média da GPU (W)", "potência da GPU"),
    ("energia_gpu_wh", "Energia da GPU por análise (Wh)", "energia da GPU"),
    ("energia_cpu_wh", "Energia da CPU por análise (Wh)", "energia da CPU"),
    ("nota", "Nota de qualidade (0 a 10)", "nota de qualidade"),
)


def _estatisticas(valores: list[float]) -> dict | None:
    if not valores:
        return None
    return {"n": len(valores), "mediana": statistics.median(valores),
            "media": statistics.mean(valores),
            "desvio": statistics.stdev(valores) if len(valores) > 1 else 0.0,
            "min": min(valores), "max": max(valores)}


def resumir(registros: list[dict], modelos: list[dict]) -> dict:
    por_modelo = []
    for m in modelos:
        regs = [r for r in registros if r["modelo"] == m["modelo"]]
        ok = [r for r in regs if r["ok"]]
        metricas = {}
        for chave, *_ in METRICAS:
            if chave == "nota":
                valores = [r["avaliacao"]["nota"] for r in regs]
            else:
                valores = [r[chave] for r in ok if r.get(chave) is not None]
            metricas[chave] = _estatisticas(valores)
        n = len(regs) or 1
        av = [r["avaliacao"] for r in regs]
        por_modelo.append({
            **{k: m[k] for k in ("modelo", "rotulo", "detalhes", "tamanho_disco_bytes",
                                 "carga_fria", "memoria_ollama", "linha_de_base")},
            "execucoes": len(regs), "falhas": len(regs) - len(ok),
            "taxas_pct": {
                "json_valido": round(100 * sum(a["json_valido"] for a in av) / n, 1),
                "veredito_correto": round(100 * sum(a["seguro_ok"] for a in av) / n, 1),
                "nivel_risco_correto": round(100 * sum(a["nivel_ok"] for a in av) / n, 1),
                "evidencias": round(100 * sum(a["evidencias"] for a in av) / n, 1),
                "aplicabilidade": round(100 * sum(a["aplicabilidade_ok"] for a in av) / n, 1),
            },
            "nota_por_caso": {
                caso: round(statistics.mean(r["avaliacao"]["nota"] for r in regs if r["caso"] == caso), 2)
                for caso in dict.fromkeys(r["caso"] for r in regs)
            },
            "metricas": metricas,
        })

    comparacao = []
    if len(por_modelo) > 1:
        ref = por_modelo[0]
        vereditos_ref = {(r["caso"], r["repeticao"]): r["avaliacao"]["seguro"]
                         for r in registros if r["modelo"] == ref["modelo"]}
        for outro in por_modelo[1:]:
            pares = [(vereditos_ref.get((r["caso"], r["repeticao"])), r["avaliacao"]["seguro"])
                     for r in registros if r["modelo"] == outro["modelo"]
                     and (r["caso"], r["repeticao"]) in vereditos_ref]
            variacao, diferenca_gb = {}, {}
            for chave, *_ in METRICAS:
                a, b = ref["metricas"].get(chave), outro["metricas"].get(chave)
                if not (a and b):
                    continue
                if chave.endswith("_bytes"):
                    # Incrementos de RAM/VRAM podem ficar perto de zero (modelo
                    # inteiro na GPU, ou só ruído); percentual sobre isso engana.
                    diferenca_gb[chave] = round((b["mediana"] - a["mediana"]) / 1024 ** 3, 2)
                elif a["mediana"]:
                    variacao[chave] = round(100 * (b["mediana"] - a["mediana"]) / abs(a["mediana"]), 1)
            mem_a = ref["memoria_ollama"].get("size_bytes")
            mem_b = outro["memoria_ollama"].get("size_bytes")
            if mem_a and mem_b:
                variacao["memoria_modelo"] = round(100 * (mem_b - mem_a) / mem_a, 1)
            comparacao.append({
                "referencia": ref["rotulo"], "modelo": outro["rotulo"],
                "variacao_mediana_pct": variacao,
                "diferenca_mediana_gb": diferenca_gb,
                "concordancia_veredito_pct": (round(100 * sum(a == b for a, b in pares) / len(pares), 1)
                                              if pares else None),
            })
    return {"modelos": por_modelo, "comparacao": comparacao}


def _fmt(chave: str, valor) -> str:
    if valor is None:
        return "não medido"
    if chave.endswith("_bytes"):
        return f"{valor / 1024 ** 3:.2f}"
    if chave.startswith("energia"):
        return f"{valor:.4f}"
    return f"{valor:.2f}" if isinstance(valor, float) else str(valor)


def tabela_markdown(resumo: dict, ambiente: dict) -> str:
    modelos = resumo["modelos"]
    cab = "| Métrica | " + " | ".join(m["rotulo"] for m in modelos) + " |"
    sep = "|---|" + "---|" * len(modelos)
    linhas = [cab, sep]

    def _linha(nome, valores):
        linhas.append(f"| {nome} | " + " | ".join(valores) + " |")

    _linha("Modelo", [m["modelo"] for m in modelos])
    _linha("Parâmetros", [str(m["detalhes"].get("parameter_size", "?")) for m in modelos])
    _linha("Tamanho em disco (GB)", [_fmt("x_bytes", m["tamanho_disco_bytes"]) for m in modelos])
    _linha("Memória do modelo carregado (GB)",
           [_fmt("x_bytes", m["memoria_ollama"]["size_bytes"]) for m in modelos])
    _linha("Parte na VRAM (%)", ["não medido" if m["memoria_ollama"]["pct_na_gpu"] is None
                                 else f"{m['memoria_ollama']['pct_na_gpu']:.1f}" for m in modelos])
    _linha("Carga a frio (s)", [_fmt("s", m["carga_fria"]["load_duration_s"]) for m in modelos])
    for chave, nome, _ in METRICAS:
        celulas = []
        for m in modelos:
            e = m["metricas"].get(chave)
            celulas.append("não medido" if not e else
                           f"{_fmt(chave, e['mediana'])} ({_fmt(chave, e['min'])} a {_fmt(chave, e['max'])})")
        _linha(nome + ", mediana (mín. a máx.)", celulas)
    for chave, nome in (("json_valido", "JSON válido (%)"), ("veredito_correto", "Veredito correto (%)"),
                        ("nivel_risco_correto", "Nível de risco correto (%)"),
                        ("evidencias", "Evidências citadas (%)")):
        _linha(nome, [f"{m['taxas_pct'][chave]:.1f}" for m in modelos])
    _linha("Execuções (falhas)", [f"{m['execucoes']} ({m['falhas']})" for m in modelos])

    p = ambiente["parametros"]
    rodape = [
        "",
        f"Ollama {ambiente.get('ollama_versao')} em {ambiente['host_ollama']}"
        f" ({'local' if ambiente['ollama_local'] else 'remoto'}); {ambiente['so']}; CPU {ambiente['cpu']};"
        f" RAM {_fmt('x_bytes', ambiente['ram_total_bytes'])} GB;"
        f" GPU {', '.join(g['nome'] for g in ambiente['gpus']) or 'sem NVIDIA detectada'}.",
        f"{p['repeticoes']} repetição(ões) por caso; temperatura {p['temperatura']}; semente {p['semente']};"
        f" num_ctx {p['num_ctx']}; num_predict {p['num_predict']}. Data: {ambiente['data']}.",
    ]
    for c in resumo["comparacao"]:
        v = c["variacao_mediana_pct"]
        d = c["diferenca_mediana_gb"]
        partes = [f"{curto} {v[k]:+.1f}%" if k in v else f"{curto} {d[k]:+.2f} GB"
                  for k, _, curto in METRICAS if k in v or k in d]
        if "memoria_modelo" in v:
            partes.insert(0, f"memória do modelo {v['memoria_modelo']:+.1f}%")
        rodape.append(f"{c['modelo']} em relação a {c['referencia']}: " + "; ".join(partes)
                      + (f"; concordância do veredito {c['concordancia_veredito_pct']:.1f}%."
                         if c["concordancia_veredito_pct"] is not None else "."))
    return "\n".join(linhas + rodape) + "\n"


def gravar_csv(caminho: Path, resumo: dict) -> None:
    with caminho.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["modelo", "rotulo", "metrica", "n", "mediana", "media", "desvio", "min", "max"])
        for m in resumo["modelos"]:
            for chave, *_ in METRICAS:
                e = m["metricas"].get(chave)
                if e:
                    w.writerow([m["modelo"], m["rotulo"], chave, e["n"], e["mediana"], e["media"],
                                e["desvio"], e["min"], e["max"]])


def gravar_avaliacao_cega(pasta: Path, registros: list[dict], semente: int) -> None:
    """Primeira repetição de cada caso por modelo, embaralhada e sem o nome do
    modelo, para o grupo dar notas de 1 a 5 sem saber a quantização."""
    escolhidos = [r for r in registros if r["repeticao"] == 1]
    random.Random(semente).shuffle(escolhidos)
    with (pasta / "avaliacao_cega.csv").open("w", newline="", encoding="utf-8") as f, \
         (pasta / "avaliacao_cega_chave.csv").open("w", newline="", encoding="utf-8") as k:
        wf, wk = csv.writer(f), csv.writer(k)
        wf.writerow(["id", "caso", "seguro", "nivel_risco", "descricao_simplificada",
                     "observacoes_seguranca", "nota_1_a_5", "comentario"])
        wk.writerow(["id", "modelo", "rotulo", "caso"])
        for i, r in enumerate(escolhidos, 1):
            resp = r["resposta_json"] or {}
            ident = f"R{i:03d}"
            wf.writerow([ident, r["caso"], _texto(resp.get("seguro")), _texto(resp.get("nivel_risco")),
                         _texto(resp.get("descricao_simplificada")) or r["resposta_bruta"][:500],
                         _texto(resp.get("observacoes_seguranca")), "", ""])
            wk.writerow([ident, r["modelo"], r["rotulo"], r["caso"]])


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _argumentos(argv=None):
    p = argparse.ArgumentParser(
        description="Compara níveis de quantização de um modelo no Ollama local.")
    p.add_argument("--modelos", nargs="+", required=True,
                   help="tags do Ollama; o primeiro é a referência da comparação")
    p.add_argument("--host", default="http://127.0.0.1:11434")
    p.add_argument("--repeticoes", type=int, default=3)
    p.add_argument("--casos", type=Path, default=CASOS_PADRAO)
    p.add_argument("--limite-casos", type=int, default=None,
                   help="usa só os N primeiros casos (teste rápido)")
    p.add_argument("--num-ctx", type=int, default=None,
                   help="janela de contexto; padrão: OLLAMA_NUM_CTX da aplicação")
    p.add_argument("--num-predict", type=int, default=NUM_PREDICT)
    p.add_argument("--temperatura", type=float, default=TEMPERATURA)
    p.add_argument("--semente", type=int, default=SEMENTE)
    p.add_argument("--intervalo-amostra", type=float, default=0.5,
                   help="segundos entre leituras de RAM, VRAM e potência")
    p.add_argument("--timeout", type=float, default=900,
                   help="segundos sem receber pedaço do stream antes de desistir")
    p.add_argument("--saida", type=Path, default=None)
    p.add_argument("--baixar", action="store_true",
                   help="baixa os modelos ausentes (exige internet; faça antes da demo)")
    args = p.parse_args(argv)
    if args.num_ctx is None:
        from backend.config import OLLAMA_NUM_CTX
        args.num_ctx = OLLAMA_NUM_CTX
    if args.repeticoes < 1:
        p.error("--repeticoes precisa ser 1 ou mais")
    return args


def main(argv=None) -> int:
    args = _argumentos(argv)
    dados_casos = json.loads(args.casos.read_text(encoding="utf-8"))
    casos = dados_casos["casos"][: args.limite_casos] if args.limite_casos else dados_casos["casos"]
    contexto = dados_casos["contexto_local"]

    ollama = Ollama(args.host, args.timeout)
    try:
        ollama.versao()
    except requests.RequestException as e:
        print(f"Ollama não respondeu em {args.host}: {e}\nInicie com `ollama serve` e tente de novo.")
        return 1

    baixados = {m.get("model") or m.get("name") for m in ollama.modelos_baixados()}
    faltando = [m for m in args.modelos if m not in baixados]
    if faltando and args.baixar:
        for m in faltando:
            print(f"Baixando {m}...")
            ollama.baixar(m)
    elif faltando:
        print("Modelos não encontrados no Ollama:\n"
              + "\n".join(f"  ollama pull {m}" for m in faltando)
              + "\nBaixe-os (ou rode com --baixar) e repita.")
        return 1

    local = host_e_local(args.host)
    if not local:
        print("AVISO: o Ollama não está nesta máquina. RAM do sistema, VRAM via nvidia-smi e "
              "energia não serão medidas; ficam só a memória informada pelo /api/ps e os tempos.")

    pasta = args.saida or SAIDA_PADRAO / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    pasta.mkdir(parents=True, exist_ok=True)
    ambiente = descrever_ambiente(ollama, args, local)
    print(f"Saída em {pasta}\n{len(args.modelos)} modelo(s) x {len(casos)} caso(s) x "
          f"{args.repeticoes} repetição(ões) = {len(args.modelos) * len(casos) * args.repeticoes} execuções")

    registros: list[dict] = []
    modelos: list[dict] = []
    interrompido = False
    with (pasta / "brutos.jsonl").open("w", encoding="utf-8") as brutos:
        def gravar(reg: dict) -> None:
            registros.append(reg)
            brutos.write(json.dumps(reg, ensure_ascii=False) + "\n")
            brutos.flush()

        try:
            for modelo in args.modelos:
                modelos.append(executar_modelo(ollama, modelo, casos, contexto, args, local, gravar))
        except KeyboardInterrupt:
            interrompido = True
            print("\nInterrompido. Gravando o resumo do que já foi medido.")

    ambiente["modelos"] = modelos
    ambiente["interrompido"] = interrompido
    (pasta / "ambiente.json").write_text(json.dumps(ambiente, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
    if not modelos:
        return 1
    resumo = resumir(registros, modelos)
    resumo["ambiente"] = {k: v for k, v in ambiente.items() if k != "modelos"}
    resumo["rubrica"] = {"pesos": PESOS, "casos": [c["id"] for c in casos]}
    (pasta / "resumo.json").write_text(json.dumps(resumo, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
    gravar_csv(pasta / "resumo.csv", resumo)
    tabela = tabela_markdown(resumo, ambiente)
    (pasta / "resumo.md").write_text(tabela, encoding="utf-8")
    gravar_avaliacao_cega(pasta, registros, args.semente)
    print("\n" + tabela)
    print(f"Arquivos em {pasta}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
