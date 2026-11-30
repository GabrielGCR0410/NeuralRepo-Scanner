"""Provedores LLM com interface unificada (Sprint 15).

Cada provider implementa três operações:
- `is_configured()`: tem chave de API / host alcançável?
- `call_json(prompt, model, num_predict)`: chamada esperando JSON estruturado
- `call_text(prompt, model, num_predict)`: chamada esperando texto livre
- `health()`: snapshot rápido para `/api/llm/providers`

Convenção de retorno:
- Sucesso JSON:  {"success": True, "data": <dict | list>, "provider": "<nome>"}
                 (objeto OU array JSON — há prompts que pedem array; escalar de
                 topo como "Sim"/42/true é JSON inválido. Quem pede OBJETO
                 normaliza em llm_analyzer, ver `_dados_objeto`.)
- Sucesso text:  {"success": True, "text": "<str>", "provider": "<nome>"}
- Erro:          {"success": False, "error": "<motivo>", "provider": "<nome>"}

Os providers NÃO fazem retry — quem orquestra é `_call_llm_with_fallback`.

Air-gapped por padrão: providers remotos só ficam `is_configured()=True` quando
a chave correspondente estiver preenchida no `.env`. Sem chaves, apenas
`OllamaProvider` está disponível e o comportamento é idêntico ao pré-Sprint 15.
"""
from __future__ import annotations

import json
import logging
import re
import time
from abc import ABC, abstractmethod
from typing import Any

import requests

from backend.config import (
    GOOGLE_GENERATIVE_AI_API_KEY,
    LM_STUDIO_API_KEY,
    LM_STUDIO_MODEL,
    LM_STUDIO_URL,
    NVIDIA_API_KEY,
    NVIDIA_MODEL,
    OLLAMA_GEN_DEADLINE_S,
    OLLAMA_KEEP_ALIVE,
    OLLAMA_REMOTO_URL,
    OLLAMA_LOCAL_URL,
    OLLAMA_NUM_CTX,
    OLLAMA_READ_TIMEOUT_S,
    OPENAI_API_KEY,
    OPENROUTER_API_KEY,
    OPENROUTER_DEFAULT_MODEL,
    QUARANTINE_ALLOWED_PROVIDERS,
    XAI_API_KEY,
)
from backend import hosts_sem_resposta
from backend.services import device_telemetry

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------
# Utilitário compartilhado: extração resiliente de JSON
# ---------------------------------------------------------------------

def _carregar_conteiner(texto: str) -> dict | list | None:
    """`json.loads` que só aceita CONTÊINER JSON (objeto ou array).

    Escalar de topo (`"Sim"`, `42`, `true`, `null`) não responde a nenhum prompt
    do sistema (todos pedem objeto ou array) e, aceito, virava
    {'success': True, 'data': <escalar>} — sem failover nem escalonamento, e
    quebrando quem indexa o `data`. Texto que não é JSON também devolve None.
    """
    try:
        valor = json.loads(texto)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    return valor if isinstance(valor, (dict, list)) else None


_RE_THINK_FECHADO = re.compile(r"<think>.*?</think>", re.DOTALL)
_RE_ABRE_JSON = re.compile(r"[{\[]")
_RE_PROX_NAO_ESPACO = re.compile(r"\s*(\S)")


def remover_think(texto: str) -> str:
    """Tira o raciocínio `<think>` (DeepSeek R1 e afins) da saída do modelo.

    - blocos fechados `<think>...</think>` em qualquer posição;
    - um `<think>` que ABRE a resposta e nunca fecha (geração truncada no meio do
      raciocínio, ex.: num_predict esgotado): tudo é rascunho, não resposta —
      devolve "" (sem isso um rascunho `{"seguro": "Sim"...}` virava o veredito e
      a "tradução" era o próprio raciocínio).
    Um `<think>` citado no MEIO do texto (ex.: dentro de um valor JSON) fica.
    """
    if not texto:
        return ""
    limpo = _RE_THINK_FECHADO.sub("", texto).strip()
    return "" if limpo.startswith("<think>") else limpo


def _pode_abrir_json(texto: str, pos: int) -> bool:
    """O `{`/`[` em `pos` pode iniciar um valor JSON? ('[demo]', '[todo]' e
    '{chave}' da prosa não podem: o que vem depois não é início de membro/valor JSON)."""
    m = _RE_PROX_NAO_ESPACO.match(texto, pos + 1)
    if not m:
        return False
    c = m.group(1)
    if texto[pos] == "{":
        return c in '"}'
    if c in "tfn":
        return texto.startswith(("true", "false", "null"), m.start(1))
    return c in '{["-0123456789]'


def extract_json(text: str) -> dict | list | None:
    """Tenta extrair um objeto/array JSON de uma string que pode conter
    texto extra, blocos markdown, tags <think> (DeepSeek R1), etc.

    Só devolve contêiner JSON (objeto ou array); escalar de topo é tratado como
    JSON inválido (None)."""
    if not text:
        return None

    # 1. JSON direto (texto cru: um JSON puro vence, mesmo citando '<think>' num valor)
    valor = _carregar_conteiner(text)
    if valor is not None:
        return valor

    # 2. DeepSeek R1: tira o <think> (blocos fechados e o <think> truncado que abre
    #    a resposta). Os passos seguintes olham SÓ o texto limpo — antes o recorte
    #    por chaves rodava no texto cru e pegava o rascunho de dentro do <think>.
    cleaned = remover_think(text)
    if not cleaned:
        return None
    valor = _carregar_conteiner(cleaned)
    if valor is not None:
        return valor

    # 3. Bloco markdown ```json {...} ```
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if m:
        valor = _carregar_conteiner(m.group(1))
        if valor is not None:
            return valor

    # 4. Recorte por { } ou [ ]: do PRIMEIRO delimitador que pode abrir JSON até o
    #    último fechamento do mesmo tipo. '[demo]'/'{chave}' da prosa são pulados;
    #    sem fechamento (resposta truncada) não há recorte — nunca um pedaço interno.
    for m in _RE_ABRE_JSON.finditer(cleaned):
        start = m.start()
        if not _pode_abrir_json(cleaned, start):
            continue
        end = cleaned.rfind("}" if cleaned[start] == "{" else "]")
        if end > start:
            return _carregar_conteiner(cleaned[start : end + 1])
        return None

    return None


def _uso_de_tokens(bruto, chave_prompt: str, chave_saida: str) -> dict | None:
    """Normaliza o uso de tokens informado pela API para o formato da telemetria
    ({'prompt_tokens', 'completion_tokens'}); None se ausente/ilegível."""
    if not isinstance(bruto, dict):
        return None
    uso = {}
    for destino, origem in (("prompt_tokens", chave_prompt), ("completion_tokens", chave_saida)):
        valor = bruto.get(origem)
        if isinstance(valor, (int, float)) and not isinstance(valor, bool) and valor >= 0:
            uso[destino] = int(valor)
    return uso or None


def _com_uso(resultado: dict, uso: dict | None) -> dict:
    """Anexa `usage` (tokens REAIS) ao resultado de sucesso, quando houver — a
    telemetria de custo de `_call_llm_with_fallback` lê `resp['usage']` e só cai
    na estimativa (len(prompt)//4, num_predict//2) sem ele."""
    if uso:
        resultado["usage"] = uso
    return resultado


# ---------------------------------------------------------------------
# Provider base
# ---------------------------------------------------------------------

class LLMProvider(ABC):
    """Interface comum para todos os provedores LLM."""

    name: str = "base"

    @abstractmethod
    def is_configured(self) -> bool:
        """True se este provider tem chave/host configurado e pronto para uso."""

    @abstractmethod
    def call_json(self, prompt: str, model: str | None = None, num_predict: int = 1536) -> dict:
        """Chamada esperando JSON estruturado de volta."""

    @abstractmethod
    def call_text(self, prompt: str, model: str | None = None, num_predict: int = 3000) -> dict:
        """Chamada esperando texto livre (Markdown, prosa, etc.)."""

    def health(self) -> dict:
        """Snapshot rápido: configurado, alcançável, latência aproximada. Default genérico.

        Sprint 31: anexa estado do circuit-breaker quando o provider o implementa
        (atualmente: OpenRouter, xAI, OpenAI via `_OpenAICompatibleProvider`).
        """
        if not self.is_configured():
            return {"name": self.name, "configured": False, "available": False, "latency_ms": None}
        start = time.time()
        info: dict = {"name": self.name, "configured": True}
        try:
            ok = self._ping()
            info["available"] = ok
            info["latency_ms"] = int((time.time() - start) * 1000)
        except Exception as e:
            info["available"] = False
            info["last_error"] = str(e)
        # Sprint 31: expõe circuit-breaker se disponível
        if hasattr(self, "circuit_state"):
            info["circuit"] = self.circuit_state()
        return info

    def _ping(self) -> bool:
        """Verifica se o provider responde. Default: chamada curta de texto."""
        res = self.call_text("ping", num_predict=5)
        return bool(res.get("success"))


# ---------------------------------------------------------------------
# Ollama (local, dual-host) — wrapper sobre o código já existente
# ---------------------------------------------------------------------

# Progresso da geração Ollama (time.monotonic): marcado a cada tentativa do plano
# e a cada linha recebida do stream. Quem ESPERA o lock do Ollama
# (llm_analyzer._acquire_llm_lock_or_fail) usa isto para distinguir uma chamada
# SAUDÁVEL (gerando devagar, trocando de host) de uma travada de verdade — o lock
# é segurado pelo plano inteiro, que pode passar de LLM_LOCK_TIMEOUT sem nada
# travado (Etapa 3, llm-analyzer#15).
_progresso_ollama = {"t": 0.0}


def marcar_progresso_ollama() -> None:
    """Registra que a geração Ollama progrediu agora (tentativa iniciada / chunk)."""
    _progresso_ollama["t"] = time.monotonic()


def ultimo_progresso_ollama() -> float:
    """Instante (time.monotonic) do último progresso de geração do Ollama; 0.0 = nunca."""
    return _progresso_ollama["t"]


# progress_callback do streaming do Ollama (Etapa 4, llm-analyzer#7): chamado com
# a contagem de tokens no 1º token, no máximo a cada _PROGRESSO_CALLBACK_S e ao
# concluir — os callbacks do app.py atualizam a task (espelhada no SQLite), então
# um por chunk seria uma escrita por token.
_PROGRESSO_CALLBACK_S = 2.0


def _avisar_progresso(progress_callback, tokens: int) -> None:
    """Chama o callback de progresso; falha nele nunca derruba a geração."""
    try:
        progress_callback(tokens)
    except Exception as e:
        logger.debug(f"progress_callback falhou ({e}); geração segue.")


def _detalhe_erro_http(response) -> str:
    """Motivo que o Ollama põe no corpo de um HTTP != 200 (`{"error": "..."}`, ex.:
    "model requires more system memory ...") ou o texto cru; '' se ilegível.

    Etapa 4 (llm-providers#12): antes só 'HTTP <code>' sobrevivia — os sinais de
    escalonamento de memória ('memory', 'cuda', 'vram') nunca eram vistos."""
    try:
        corpo = response.json()
        if isinstance(corpo, dict) and isinstance(corpo.get("error"), str):
            return corpo["error"].strip()[:300]
    except Exception:
        pass  # nosec B110 - corpo não-JSON: tenta o texto cru abaixo
    try:
        texto = response.text
        return texto.strip()[:300] if isinstance(texto, str) else ""
    except Exception:
        return ""


def _e_stall_no_stream(erro: Exception) -> bool:
    """ConnectionError que é, na verdade, read-timeout no MEIO do stream.

    Depois dos headers, o `requests` embrulha o ReadTimeoutError do urllib3 num
    ConnectionError (Etapa 4, llm-analyzer#18): é stall do modelo, não host fora."""
    if isinstance(erro, requests.exceptions.ConnectTimeout):
        return False
    try:
        from urllib3.exceptions import ReadTimeoutError
    except Exception:
        return False
    return any(isinstance(a, ReadTimeoutError) for a in getattr(erro, "args", ()))


def _task_corrente_cancelada() -> bool:
    """A task do runner corrente (contextvar `current_task_id`) foi cancelada?"""
    try:
        from backend.state import current_task_id, is_cancelled
        tid = current_task_id.get()
        return bool(tid) and is_cancelled(tid)
    except Exception:
        return False  # checagem de cancelamento nunca derruba a geração


class OllamaProvider(LLMProvider):
    name = "ollama"

    def is_configured(self) -> bool:
        # Sempre disponível enquanto os hosts estiverem definidos no config.
        # A disponibilidade real é checada pelo health-check em runtime.
        return bool(OLLAMA_REMOTO_URL or OLLAMA_LOCAL_URL)

    def _resolve(self, model: str | None) -> tuple[str, str]:
        # Delegação para evitar import circular: a função canônica vive em llm_analyzer
        from backend.llm_analyzer import _resolve_model_and_host, MODELO_ANALISE
        return _resolve_model_and_host(model or MODELO_ANALISE)

    def call_json(self, prompt: str, model: str | None = None, num_predict: int = 1536,
                  progress_callback=None) -> dict:
        return self._generate_with_failover(prompt, model, num_predict, json_mode=True,
                                            progress_callback=progress_callback)

    def call_text(self, prompt: str, model: str | None = None, num_predict: int = 3000,
                  progress_callback=None) -> dict:
        return self._generate_with_failover(prompt, model, num_predict, json_mode=False,
                                            progress_callback=progress_callback)

    def _generate_with_failover(self, prompt: str, model: str | None,
                                num_predict: int, json_mode: bool,
                                progress_callback=None) -> dict:
        """Percorre o PLANO (host, modelo) até a primeira geração que completa.

        `progress_callback(tokens)` (opcional) recebe a contagem de tokens gerados
        na tentativa em curso (ver _PROGRESSO_CALLBACK_S).

        Fix de produção: antes escolhia-se UM (modelo, host) e, se ele travasse
        (host remoto com size_vram=0 / 100% CPU), o read-timeout estourava e a
        chamada DESISTIA — o host local (que funciona) nunca era tentado. Agora o
        plano (build_ollama_attempt_plan) ordena tentativas em AMBOS os hosts,
        rebaixando os modelos em CPU; tentamos uma a uma com um read-timeout
        curto (OLLAMA_READ_TIMEOUT_S) que dispara só em STALL (host sem emitir
        token), nunca numa geração saudável (que emite chunks continuamente).
        """
        def _label(h: str) -> str:
            # Nome do dispositivo dado na aba Conexões; host desconhecido sai pela URL.
            rotulo = device_telemetry.rotulo_host(h)
            return h if rotulo in ("outro host", "?") else rotulo

        try:
            from backend.llm_analyzer import build_ollama_attempt_plan
            plan = build_ollama_attempt_plan(model)
        except Exception as e:
            logger.debug(f"build_ollama_attempt_plan falhou ({e}); usando _resolve legado.")
            plan = []
        if not plan:
            active_model, host = self._resolve(model)
            plan = [(host, active_model)]

        erros: list[str] = []
        for host, active_model in plan:
            # Cancelamento do usuário ENTRE as tentativas do plano: sem isto, depois
            # do Cancelar o provider ainda disparava cada (host, modelo) restante
            # (até OLLAMA_GEN_DEADLINE_S cada), prendendo a GPU e o lock do Ollama.
            # A geração em andamento não é interrompida (contrato do DELETE /status).
            if _task_corrente_cancelada():
                return {"success": False, "provider": self.name,
                        "error": "Task cancelada pelo usuário", "cancelled": True}
            # Uma tentativa anterior deste mesmo plano pode ter acabado de marcar
            # o host (connect que expirou): as entradas restantes dele não pagam
            # o timeout de novo.
            if hosts_sem_resposta.em_espera(host):
                erros.append(f"{active_model}@{_label(host)}: host sem resposta, pulado")
                continue
            marcar_progresso_ollama()
            extra = {"progress_callback": progress_callback} if progress_callback else {}
            ok, payload, _kind = self._ollama_generate_once(
                host, active_model, prompt, num_predict, json_mode, **extra)
            if ok:
                if erros:
                    logger.warning(
                        f"Ollama failover: servido por '{active_model}'@{_label(host)} "
                        f"apos {len(erros)} tentativa(s) falha(s). Se for um modelo menor "
                        f"que o pedido, a qualidade pode cair - verifique a GPU do host que falhou."
                    )
                out = {"success": True, "provider": self.name,
                       "model": active_model, "host": host}
                out.update(payload)  # 'data' (json) ou 'text'
                return out
            erros.append(f"{active_model}@{_label(host)}: {payload}")

        # Mensagem agregada — contém "Timeout" quando algum host travou, para o
        # escalonamento (_ESCALATION_SIGNALS) reconhecer o sinal.
        return {"success": False, "provider": self.name,
                "error": "Ollama falhou em todos os hosts/modelos -> " + " | ".join(erros[:5])}

    def _ollama_generate_once(self, host: str, model: str, prompt: str,
                              num_predict: int, json_mode: bool,
                              progress_callback=None) -> tuple:
        """Uma tentativa de geração em (host, modelo). Devolve (ok, payload, kind).

        - ok=True  -> payload = {'data': ...} (json) ou {'text': ...} (texto)
        - ok=False -> payload = string de erro; kind in
          {'notfound','http','badjson','empty','conn','timeout','exc'}.
        - progress_callback(tokens): contagem de chunks com texto (≈ tokens), no 1º
          token, no máximo a cada _PROGRESSO_CALLBACK_S e ao concluir.

        Toda tentativa, bem-sucedida ou não, entra na telemetria do dispositivo
        (painel da aba Nova Análise): tempo até o 1º token, tokens/s nativos do
        Ollama e o tempo gasto nas tentativas que falham.
        """
        medicao = device_telemetry.iniciar_geracao(self.name, model, host)
        resultado: tuple = (False, "excecao inesperada", "exc")
        try:
            resultado = self._gerar_uma_vez(host, model, prompt, num_predict, json_mode,
                                             medicao, progress_callback)
            return resultado
        finally:
            device_telemetry.concluir_geracao(medicao, ok=bool(resultado[0]), tipo=resultado[2])

    def _gerar_uma_vez(self, host: str, model: str, prompt: str, num_predict: int,
                       json_mode: bool, medicao: device_telemetry.Medicao,
                       progress_callback=None) -> tuple:
        """Corpo de `_ollama_generate_once`; alimenta `medicao` a cada chunk."""
        options = {"temperature": 0.1 if json_mode else 0.15,
                   "num_predict": num_predict, "num_ctx": OLLAMA_NUM_CTX}
        # Deadline de tempo TOTAL (wall-clock): o read-timeout abaixo só pega STALL
        # entre chunks; um 32B em CPU gerando devagar-mas-constante nunca o dispara.
        # Aqui marcamos o início e abortamos a geração se o TOTAL exceder o teto,
        # devolvendo sinal 'timeout' p/ o failover tentar o próximo host/modelo.
        _start = time.monotonic()
        try:
            response = requests.post(
                f"{host}/api/generate",
                json={"model": model, "prompt": prompt, "stream": True,
                      "options": options, "keep_alive": OLLAMA_KEEP_ALIVE},
                stream=True,
                # read-timeout = teto entre chunks (stall). Ver OLLAMA_READ_TIMEOUT_S.
                timeout=(10, OLLAMA_READ_TIMEOUT_S),
            )
            hosts_sem_resposta.registrar_resposta(host)
            if response.status_code == 404:
                return False, f"modelo '{model}' nao encontrado", "notfound"
            if response.status_code != 200:
                detalhe = _detalhe_erro_http(response)
                return (False,
                        f"HTTP {response.status_code}: {detalhe}" if detalhe
                        else f"HTTP {response.status_code}",
                        "http")
            raw = ""
            concluido = False
            tokens = avisado = 0
            ultimo_aviso = None  # instante (monotonic) do último progress_callback
            for line in response.iter_lines():
                # Deadline wall-clock: geração lenta-mas-constante (CPU) que o
                # read-timeout nunca pega. Aborta, fecha a conexão e sinaliza
                # 'timeout' (escalável) para o failover cair p/ host/modelo menor.
                if time.monotonic() - _start > OLLAMA_GEN_DEADLINE_S:
                    try:
                        response.close()
                    except Exception:
                        pass  # nosec B110 - fechamento best-effort; já estamos abortando
                    # 'Timeout' no texto: é o sinal que o escalonamento procura
                    # (Etapa 4, llm-analyzer#18 — antes a mensagem não o tinha).
                    return (False,
                            f"Timeout: deadline total de {OLLAMA_GEN_DEADLINE_S}s estourado em {host} "
                            f"(geracao lenta-mas-constante; modelo provavelmente em CPU)",
                            "timeout")
                if line:
                    marcar_progresso_ollama()
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    # Com os headers (200) já enviados, o Ollama reporta falha de
                    # runtime (runner caiu, CUDA OOM, contexto cancelado) como uma
                    # última linha {"error": ...}. A saída parcial NÃO é resposta:
                    # tentativa falha -> o plano tenta o próximo (host, modelo).
                    if chunk.get("error"):
                        try:
                            response.close()
                        except Exception:
                            pass  # nosec B110 - fechamento best-effort; já estamos abortando
                        return (False,
                                f"erro do Ollama em {host} no meio da geracao: {chunk['error']}",
                                "exc")
                    pedaco = chunk.get("response", "")
                    raw += pedaco
                    if pedaco:
                        tokens += 1
                        medicao.token(tokens)
                        if progress_callback and (
                                ultimo_aviso is None
                                or time.monotonic() - ultimo_aviso >= _PROGRESSO_CALLBACK_S):
                            ultimo_aviso = time.monotonic()
                            avisado = tokens
                            _avisar_progresso(progress_callback, tokens)
                    if chunk.get("done"):
                        concluido = True
                        # Contadores nativos (tokens e durações em ns) -> tokens/s reais.
                        medicao.contadores = {k: chunk.get(k)
                                              for k in device_telemetry.CONTADORES_OLLAMA}
                        if progress_callback and tokens and tokens != avisado:
                            _avisar_progresso(progress_callback, tokens)
            # Toda geração completa termina com um chunk `done: true`; sem ele a
            # conexão caiu no meio e o texto está truncado.
            if not concluido:
                return (False,
                        f"stream do Ollama em {host} terminou sem 'done' (geracao interrompida)",
                        "exc")
            if json_mode:
                data = extract_json(raw)
                if data is not None:
                    return True, {"data": data}, "ok"
                return False, f"JSON invalido (bruto: {raw[:200]})", "badjson"
            # <think> truncado (sem fechamento) é só raciocínio: vira "texto vazio"
            # e o plano tenta o próximo (host, modelo).
            cleaned = remover_think(raw)
            if cleaned:
                return True, {"text": cleaned}, "ok"
            return False, "texto vazio", "empty"
        except requests.exceptions.ConnectionError as e:
            if _e_stall_no_stream(e):
                return (False,
                        f"Timeout/stall apos {OLLAMA_READ_TIMEOUT_S}s em {host} (no meio do stream)",
                        "timeout")
            if isinstance(e, requests.exceptions.ConnectTimeout):
                # Nem chegou a conectar: as próximas chamadas pulam o host por
                # 30 s em vez de esperar o connect de novo. Stall e read-timeout
                # (modelo lento) não marcam.
                hosts_sem_resposta.registrar_falha(host, e, time.monotonic() - _start)
            return False, f"conexao recusada em {host}", "conn"
        except requests.exceptions.Timeout:
            # Stream ficou OLLAMA_READ_TIMEOUT_S sem emitir token (stall/CPU).
            # "Timeout" no texto = sinal escalável reconhecido a montante.
            return False, f"Timeout/stall apos {OLLAMA_READ_TIMEOUT_S}s em {host}", "timeout"
        except Exception as e:
            return False, f"excecao em {host}: {e}", "exc"

    def _ping(self) -> bool:
        # Ping específico: bate em /api/tags em vez de gerar texto (mais rápido e barato)
        for host in (OLLAMA_REMOTO_URL, OLLAMA_LOCAL_URL):
            if not host or hosts_sem_resposta.em_espera(host):
                continue
            inicio = hosts_sem_resposta.relogio()
            try:
                r = requests.get(f"{host}/api/tags", timeout=(1, 3))
            except Exception as e:
                hosts_sem_resposta.registrar_falha(host, e, hosts_sem_resposta.relogio() - inicio)
                continue  # nosec B112 - host offline pula para o proximo (dual-host failover)
            hosts_sem_resposta.registrar_resposta(host)
            if r.status_code == 200:
                return True
        return False


# ---------------------------------------------------------------------
# Providers OpenAI-compatible (OpenRouter, xAI, OpenAI direto)
# ---------------------------------------------------------------------

class _OpenAICompatibleProvider(LLMProvider):
    """Base para providers que falam o protocolo `POST /chat/completions` do OpenAI.

    Sprint 31: circuit breaker — quando o provider retorna 401/402/403/429
    duas vezes seguidas (indica "sem crédito", "chave inválida" ou
    "rate limit excedido"), o provider entra em estado `unavailable_until`
    por `CIRCUIT_COOLDOWN_SECONDS`. Durante esse período, chamadas retornam
    erro imediatamente sem sequer fazer HTTP request — evita ~200-500ms de
    overhead por chamada quando o usuário tá sem crédito no OpenRouter.

    O breaker reseta automaticamente quando o cooldown expira (provider
    tenta de novo na próxima chamada) ou quando uma chamada bem sucedida
    acontece (zera o contador).
    """

    base_url: str = ""
    default_model: str = ""
    api_key: str = ""
    extra_headers: dict[str, str] = {}

    # Configuração do circuit breaker
    CIRCUIT_FAILURE_THRESHOLD: int = 2     # Nº de falhas seguidas antes de abrir
    CIRCUIT_COOLDOWN_SECONDS: int = 300    # 5 minutos de pausa
    # Sprint 36: 404 incluído porque NVIDIA NIM retorna 404
    # quando o modelo configurado não existe na conta — falhar rápido em vez
    # de bater HTTP em cada uma das ~30 chamadas LLM do pipeline Reversa.
    CIRCUIT_FATAL_STATUS: tuple[int, ...] = (401, 402, 403, 404, 429)

    def __init__(self):
        # Estado por instância (cada provider mantém seu próprio breaker)
        self._consecutive_fatal: int = 0
        self._unavailable_until: float = 0.0
        self._last_circuit_reason: str = ""
        # Sprint 41.F: provider é singleton em _ALL_PROVIDERS e os semáforos
        # cloud (Semaphore(8)/(4) em llm_analyzer) deixam até 4-8 threads
        # chamarem _post() na MESMA instância. Sem lock, `_consecutive_fatal += 1`
        # sofre lost-update e a transição de estado do breaker fica intercalada.
        import threading
        self._circuit_lock = threading.Lock()

    def is_configured(self) -> bool:
        # Sprint 42.A (Quarentena de PI): defesa em profundidade — mesmo com
        # chave presente, um provider fora da allowlist nunca conta como
        # configurado. Redundante ao filtro do registry, mas protege chamadas
        # diretas que instanciem o provider sem passar por get_provider().
        if self.name not in QUARANTINE_ALLOWED_PROVIDERS:
            return False
        return bool(self.api_key)

    def _circuit_is_open(self) -> tuple[bool, float]:
        """Retorna (aberto, segundos_restantes). Quando aberto, pula a chamada."""
        with self._circuit_lock:
            if self._unavailable_until <= 0:
                return False, 0.0
            remaining = self._unavailable_until - time.time()
            if remaining <= 0:
                # Cooldown expirou — reseta para permitir nova tentativa
                self._unavailable_until = 0.0
                self._consecutive_fatal = 0
                return False, 0.0
            return True, remaining

    def _circuit_record_fatal(self, status_code: int, body_snippet: str):
        """Registra uma resposta 401/402/403/429 e potencialmente abre o circuito."""
        with self._circuit_lock:
            self._consecutive_fatal += 1
            self._last_circuit_reason = f"HTTP {status_code}: {body_snippet[:100]}"
            if self._consecutive_fatal >= self.CIRCUIT_FAILURE_THRESHOLD:
                self._unavailable_until = time.time() + self.CIRCUIT_COOLDOWN_SECONDS
                logger.warning(
                    f"[circuit-breaker] {self.name} aberto por {self.CIRCUIT_COOLDOWN_SECONDS}s "
                    f"após {self._consecutive_fatal} falhas seguidas ({self._last_circuit_reason}). "
                    f"Próximas chamadas serão puladas até {time.strftime('%H:%M:%S', time.localtime(self._unavailable_until))}."
                )

    def _circuit_record_success(self):
        """Sucesso reseta o contador (sai do quase-aberto)."""
        with self._circuit_lock:
            if self._consecutive_fatal > 0:
                self._consecutive_fatal = 0
                self._last_circuit_reason = ""

    def circuit_state(self) -> dict:
        """Snapshot do estado do circuit breaker (exposto em /api/llm/providers)."""
        is_open, remaining = self._circuit_is_open()
        return {
            "is_open": is_open,
            "cooldown_remaining_s": int(remaining) if is_open else 0,
            "consecutive_fatal": self._consecutive_fatal,
            "last_reason": self._last_circuit_reason or None,
        }

    def _looks_like_own_model(self, model: str) -> bool:
        """Heurística: o `model` parece um ID válido PARA ESTE provider remoto?

        Correção do bug HTTP 400 (Fix de roteamento de modelo): o escalonamento
        de MODELO em `_call_ollama_with_escalation` itera nomes OLLAMA
        (ex.: `llama3.1:8b`, `gemma4:latest`, `deepseek-r1:32b`). Esses nomes só
        fazem sentido no provider OLLAMA. Quando repassados a este provider
        OpenAI-compatible (OpenRouter), a API responde `400 not a valid model
        ID`, queimando o candidato e forçando fallback lento ao Ollama.

        Sinais de que um nome NÃO é deste provider (é um nome estilo Ollama):
          - contém ':' de tag (`:8b`, `:latest`, `:32b`) E não contém '/'.
        IDs remotos válidos costumam ser `vendor/modelo` (OpenRouter/NVIDIA) ou
        nomes simples sem ':' (OpenAI `gpt-4.1`, xAI `grok-3`). Na dúvida,
        consideramos válido (retorna True) para não bloquear modelos legítimos
        que o usuário escolha no advisor.
        """
        if not model:
            return True
        m = model.strip()
        # Nome estilo Ollama: tem ':tag' mas não é um caminho vendor/modelo.
        if ":" in m and "/" not in m:
            return False
        return True

    def _modelo_efetivo(self, model: str | None) -> str:
        """O modelo que `_post_com_uso` ENVIA de fato: `model`, ou o default_model
        quando vazio ou quando parece nome local (Ollama).

        Etapa 4 (llm-providers#9): call_json/call_text devolviam o nome PEDIDO — a
        UI ('Último modelo') e a telemetria de custo registravam e precificavam um
        modelo que nunca foi chamado (ex.: 'deepseek-r1:32b' à tarifa _default)."""
        if model and not self._looks_like_own_model(model):
            return self.default_model
        return model or self.default_model

    def _post(self, prompt: str, model: str | None, num_predict: int, json_mode: bool) -> tuple[bool, str, str]:
        """Retorna (ok, conteudo, erro). conteudo é a string da resposta."""
        ok, conteudo, erro, _uso = self._post_com_uso(prompt, model, num_predict, json_mode)
        return ok, conteudo, erro

    def _post_com_uso(self, prompt: str, model: str | None, num_predict: int,
                      json_mode: bool) -> tuple[bool, str, str, dict | None]:
        """Como `_post`, mais o `usage` REAL da resposta (prompt/completion tokens)
        para a telemetria de custo — None quando o provider não o informa."""
        if not self.is_configured():
            return False, "", f"{self.name}: chave não configurada", None

        # Sprint 31: circuit breaker — pula chamada quando circuito está aberto
        is_open, remaining = self._circuit_is_open()
        if is_open:
            return False, "", (
                f"{self.name}: circuit-breaker aberto ({int(remaining)}s restantes) — "
                f"motivo: {self._last_circuit_reason}"
            ), None

        # Fix de roteamento: se o modelo recebido parece um nome OLLAMA (ex.:
        # 'llama3.1:8b' vindo do escalonamento de MODELO_ANALISE), NÃO o mande
        # ao endpoint remoto — isso gerava HTTP 400 "not a valid model ID".
        # Caímos no default_model deste provider (que é um ID remoto válido).
        eff_model = self._modelo_efetivo(model)
        if model and eff_model != model:
            logger.debug(
                f"[roteamento] modelo '{model}' parece nome local (Ollama) — "
                f"usando default '{self.default_model}' no provider '{self.name}' "
                f"para evitar HTTP 400."
            )

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        headers.update(self.extra_headers)
        payload: dict[str, Any] = {
            "model": eff_model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": num_predict,
            "temperature": 0.1 if json_mode else 0.15,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        try:
            res = requests.post(f"{self.base_url}/chat/completions", headers=headers, json=payload, timeout=(10, 180))
            if res.status_code != 200:
                # Sprint 31: registra falhas fatais no breaker
                if res.status_code in self.CIRCUIT_FATAL_STATUS:
                    self._circuit_record_fatal(res.status_code, res.text)
                return False, "", f"{self.name} HTTP {res.status_code}: {res.text[:200]}", None
            body = res.json()
            content = (body.get("choices") or [{}])[0].get("message", {}).get("content", "") or ""
            # Sprint 31: sucesso reseta contador
            self._circuit_record_success()
            return True, content.strip(), "", _uso_de_tokens(
                body.get("usage"), "prompt_tokens", "completion_tokens")
        except requests.exceptions.Timeout:
            return False, "", f"{self.name}: timeout", None
        except Exception as e:
            return False, "", f"{self.name}: {e}", None

    def call_json(self, prompt: str, model: str | None = None, num_predict: int = 1536) -> dict:
        ok, content, err, uso = self._post_com_uso(prompt, model, num_predict, json_mode=True)
        if not ok:
            return {"success": False, "provider": self.name, "error": err}
        data = extract_json(content)
        if data is None:
            return {"success": False, "provider": self.name,
                    "error": f"{self.name} não retornou JSON válido: {content[:200]}"}
        return _com_uso({"success": True, "provider": self.name, "data": data,
                         "model": self._modelo_efetivo(model)}, uso)

    def call_text(self, prompt: str, model: str | None = None, num_predict: int = 3000) -> dict:
        ok, content, err, uso = self._post_com_uso(prompt, model, num_predict, json_mode=False)
        if not ok:
            return {"success": False, "provider": self.name, "error": err}
        if not content:
            return {"success": False, "provider": self.name, "error": f"{self.name} retornou texto vazio"}
        return _com_uso({"success": True, "provider": self.name, "text": content,
                         "model": self._modelo_efetivo(model)}, uso)

    def _ping(self) -> bool:
        # Ping bem curto pra não desperdiçar tokens.
        # Sprint 31: se o breaker estiver aberto, evita gastar essa chamada também.
        is_open, _ = self._circuit_is_open()
        if is_open:
            return False
        res = self.call_text("ping", num_predict=5)
        return bool(res.get("success"))


class OpenRouterProvider(_OpenAICompatibleProvider):
    name = "openrouter"
    base_url = "https://openrouter.ai/api/v1"
    # So usado quando o caller nao passa modelo (caminho degradado). O fluxo
    # normal escolhe via advisor dinamico. Configuravel — nao travado.
    default_model = OPENROUTER_DEFAULT_MODEL
    # Etapa 4 (llm-providers#10): no OpenRouter o 404 é POR MODELO ('No endpoints
    # found for X', modelo deslistado/barrado pela política de dados) — não conta
    # para o breaker, que é do provider inteiro (singleton) e bloquearia os modelos
    # válidos das outras tasks. O 404 fatal continua valendo no NVIDIA (Sprint 36).
    CIRCUIT_FATAL_STATUS: tuple[int, ...] = (401, 402, 403, 429)

    @property  # type: ignore[override]
    def api_key(self) -> str:  # type: ignore[override]
        return OPENROUTER_API_KEY

    extra_headers = {
        "HTTP-Referer": "https://neuralrepo.local",
        "X-Title": "NeuralRepo Scanner",
    }


class XAIProvider(_OpenAICompatibleProvider):
    name = "xai"
    base_url = "https://api.x.ai/v1"
    default_model = "grok-3"

    @property  # type: ignore[override]
    def api_key(self) -> str:  # type: ignore[override]
        return XAI_API_KEY


class OpenAIProvider(_OpenAICompatibleProvider):
    name = "openai"
    base_url = "https://api.openai.com/v1"
    default_model = "gpt-4.1"

    @property  # type: ignore[override]
    def api_key(self) -> str:  # type: ignore[override]
        return OPENAI_API_KEY


# ---------------------------------------------------------------------
# Sprint 36: NVIDIA NIM (build.nvidia.com)
# Acesso GRATUITO a vários modelos via API OpenAI-compatible.
# Modelos free disponíveis (rate-limited):
#   - meta/llama-3.1-405b-instruct
#   - deepseek-ai/deepseek-r1
#   - nvidia/llama-3.1-nemotron-70b-instruct
#   - qwen/qwen2.5-coder-32b-instruct
#   - mistralai/mixtral-8x22b-instruct-v0.1
# Configuração: NVIDIA_API_KEY no .env (obtenha em build.nvidia.com).
# ---------------------------------------------------------------------

class NvidiaProvider(_OpenAICompatibleProvider):
    name = "nvidia"
    base_url = "https://integrate.api.nvidia.com/v1"

    @property  # type: ignore[override]
    def default_model(self) -> str:  # type: ignore[override]
        # Sprint 42.A: sem fallback hardcoded (o modelo do bug 404). Se NVIDIA
        # for reativada via allowlist, o usuário define NVIDIA_MODEL no .env.
        return NVIDIA_MODEL

    @property  # type: ignore[override]
    def api_key(self) -> str:  # type: ignore[override]
        return NVIDIA_API_KEY


# ---------------------------------------------------------------------
# Sprint 36: LM Studio (servidor LLM local)
# Alternativa ao Ollama com interface gráfica para escolher modelos.
# API OpenAI-compatible em http://localhost:1234/v1 (default).
# Funciona offline. Chave de API é placeholder (LM Studio ignora).
# Quando LM_STUDIO_MODEL está vazio, usa o modelo atualmente carregado.
# ---------------------------------------------------------------------

class LMStudioProvider(_OpenAICompatibleProvider):
    name = "lmstudio"

    @property  # type: ignore[override]
    def base_url(self) -> str:  # type: ignore[override]
        return LM_STUDIO_URL.rstrip("/")

    @property  # type: ignore[override]
    def default_model(self) -> str:  # type: ignore[override]
        # Vazio = LM Studio usa o modelo atualmente carregado na UI
        return LM_STUDIO_MODEL or "local-model"

    @property  # type: ignore[override]
    def api_key(self) -> str:  # type: ignore[override]
        return LM_STUDIO_API_KEY

    def is_configured(self) -> bool:
        """LM Studio é local — `is_configured` valida que a URL responde rápido.

        Diferente dos providers remotos (chave OR vazio = não configurado),
        aqui consideramos configurado quando o servidor está up. Isso evita
        que o provider apareça sempre como "configurado=True" mesmo offline.
        """
        try:
            res = requests.get(f"{self.base_url}/models", timeout=(1, 2))
            return res.status_code == 200
        except Exception:
            return False

    def _ping(self) -> bool:
        # Ping específico para LM Studio: GET /models é mais barato que call_text
        try:
            res = requests.get(f"{self.base_url}/models", timeout=(1, 3))
            return res.status_code == 200
        except Exception:
            return False


# ---------------------------------------------------------------------
# Google AI Studio (Gemini) — protocolo próprio
# ---------------------------------------------------------------------

class GoogleAIStudioProvider(LLMProvider):
    name = "google"
    base_url = "https://generativelanguage.googleapis.com/v1beta"
    default_model = "gemini-2.5-pro"

    @property
    def api_key(self) -> str:
        return GOOGLE_GENERATIVE_AI_API_KEY

    def is_configured(self) -> bool:
        # Sprint 42.A (Quarentena de PI): gate de allowlist (defesa em profundidade).
        if self.name not in QUARANTINE_ALLOWED_PROVIDERS:
            return False
        return bool(self.api_key)

    def _sanitize(self, text: str) -> str:
        """Mascara a chave da API em qualquer texto antes de retornar/logar (M-3).

        Defesa em profundidade: ainda que a chave NÃO viaje mais na query string
        (agora vai no header `x-goog-api-key`), o SDK do `requests`, bibliotecas
        de terceiros ou um redirecionamento poderiam ecoar a chave em `str(e)`.
        Mascaramos (a) a chave literal e (b) qualquer padrão residual `key=<valor>`
        que tenha sobrado em URLs de exceções/logs legados.
        """
        if not text:
            return text
        key = self.api_key
        if key:
            text = text.replace(key, "***")
        # Remove qualquer `key=<valor>` que possa ter sobrado numa URL ecoada.
        text = re.sub(r"key=[^&\s]+", "key=***", text)
        return text

    def _generate(self, prompt: str, model: str | None, num_predict: int, json_mode: bool) -> tuple[bool, str, str]:
        ok, texto, erro, _uso = self._generate_com_uso(prompt, model, num_predict, json_mode)
        return ok, texto, erro

    def _generate_com_uso(self, prompt: str, model: str | None, num_predict: int,
                          json_mode: bool) -> tuple[bool, str, str, dict | None]:
        """Como `_generate`, mais o `usageMetadata` normalizado (tokens reais)."""
        if not self.is_configured():
            return False, "", "google: chave não configurada", None
        m = model or self.default_model
        # M-3: a chave vai no header `x-goog-api-key`, NUNCA na query string.
        # Antes era `...:generateContent?key=<api_key>`, que vazava em str(e)
        # (timeout/connection error costumam embutir a URL completa na mensagem).
        url = f"{self.base_url}/models/{m}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.api_key,
        }
        body: dict[str, Any] = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.1 if json_mode else 0.15,
                "maxOutputTokens": num_predict,
            },
        }
        if json_mode:
            body["generationConfig"]["responseMimeType"] = "application/json"
        try:
            res = requests.post(url, headers=headers, json=body, timeout=(10, 180))
            if res.status_code != 200:
                return False, "", self._sanitize(f"google HTTP {res.status_code}: {res.text[:200]}"), None
            data = res.json()
            candidates = data.get("candidates") or []
            if not candidates:
                return False, "", "google: zero candidates", None
            parts = candidates[0].get("content", {}).get("parts", [])
            text = "".join(p.get("text", "") for p in parts)
            return True, text.strip(), "", _uso_de_tokens(
                data.get("usageMetadata"), "promptTokenCount", "candidatesTokenCount")
        except requests.exceptions.Timeout:
            return False, "", "google: timeout", None
        except Exception as e:
            return False, "", self._sanitize(f"google: {e}"), None

    def call_json(self, prompt: str, model: str | None = None, num_predict: int = 1536) -> dict:
        ok, content, err, uso = self._generate_com_uso(prompt, model, num_predict, json_mode=True)
        if not ok:
            return {"success": False, "provider": self.name, "error": err}
        data = extract_json(content)
        if data is None:
            return {"success": False, "provider": self.name,
                    "error": f"google não retornou JSON válido: {content[:200]}"}
        return _com_uso({"success": True, "provider": self.name, "data": data,
                         "model": model or self.default_model}, uso)

    def call_text(self, prompt: str, model: str | None = None, num_predict: int = 3000) -> dict:
        ok, content, err, uso = self._generate_com_uso(prompt, model, num_predict, json_mode=False)
        if not ok:
            return {"success": False, "provider": self.name, "error": err}
        if not content:
            return {"success": False, "provider": self.name, "error": "google retornou texto vazio"}
        return _com_uso({"success": True, "provider": self.name, "text": content,
                         "model": model or self.default_model}, uso)


# ---------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------

# Registry completo de classes (todas conhecidas pelo código).
_ALL_PROVIDERS: dict[str, LLMProvider] = {
    "ollama": OllamaProvider(),
    "openrouter": OpenRouterProvider(),
    # Sprint 36: NVIDIA NIM (acesso gratuito a Llama 405B, DeepSeek-R1, etc.)
    "nvidia": NvidiaProvider(),
    # Sprint 36: LM Studio (servidor LLM local OpenAI-compatible)
    "lmstudio": LMStudioProvider(),
    "xai": XAIProvider(),
    "openai": OpenAIProvider(),
    "google": GoogleAIStudioProvider(),
}

# Sprint 42.A (Quarentena de PI): o registry ATIVO é filtrado pela allowlist
# QUARANTINE_ALLOWED_PROVIDERS. Providers fora da allowlist (NVIDIA/xAI/OpenAI/
# Google por default) NÃO são expostos por get_provider/all_providers, então
# não entram na chain de execução nem aparecem em diagnósticos — mesmo que a
# chave correspondente esteja no ambiente. Para reativar, edite
# LLM_ALLOWED_PROVIDERS no .env.
_PROVIDERS: dict[str, LLMProvider] = {
    name: prov
    for name, prov in _ALL_PROVIDERS.items()
    if name in QUARANTINE_ALLOWED_PROVIDERS
}


def get_provider(name: str) -> LLMProvider | None:
    """Retorna a instância singleton de um provider permitido pela quarentena.

    Providers fora de QUARANTINE_ALLOWED_PROVIDERS retornam None (como se não
    existissem), bloqueando seu uso na chain.
    """
    return _PROVIDERS.get(name.strip().lower())


def all_providers() -> dict[str, LLMProvider]:
    """Devolve o dict de providers PERMITIDOS pela quarentena (singleton por nome)."""
    return _PROVIDERS


def all_providers_unfiltered() -> dict[str, LLMProvider]:
    """Registry completo, ignorando a quarentena. Uso restrito a diagnóstico/testes."""
    return _ALL_PROVIDERS


def configured_providers() -> list[str]:
    """Lista os providers PERMITIDOS que estão prontos para uso (têm chave/host)."""
    return [name for name, p in _PROVIDERS.items() if p.is_configured()]
