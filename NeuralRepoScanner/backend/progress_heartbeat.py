"""Heartbeat de progresso para chamadas bloqueantes longas (Pendência 2).

Uma fase do pipeline Reversa pode rodar minutos numa única chamada LLM. O
`on_progress` do orquestrador dispara UMA vez ao entrar na fase; durante a
inferência, nenhuma atualização chega e a UI parece travada. `run_with_heartbeat`
roda o `target` bloqueante e, em paralelo, emite `on_progress` periódico com o
tempo decorrido, dando sinal de vida sem alterar a lógica do alvo.

Contrato (testável e determinístico):
  - `on_progress=None` -> roda `target()` direto (no-op, regressão zero).
  - `interval_s <= 0` (ou NaN) -> heartbeat DESLIGADO: roda `target()` direto.
    Etapa 4 (reversa-orch#19): `stop.wait(0)` volta na hora e o `_beat` chamava
    `on_progress` em laço apertado (milhões de chamadas numa fase longa).
  - thread-timer DAEMON nomeada "progress-heartbeat"; sinalizada para parar via
    Event no finally + `join` LIMITADO (5s). No caso normal (target retorna ou
    levanta) o `_beat` está em `stop.wait` e encerra de imediato. Se `on_progress`
    do caller travar, o join pode expirar e a thread seguir viva — logamos um
    warning; por ser daemon, não impede o processo de encerrar.
  - re-levanta a exceção do target verbatim.
  - `clock` injetável para teste sem sleep real.
  - `parar` (Event externo, opcional): setado, o batimento encerra mesmo com o
    target ainda rodando. Etapa 4 (reversa-orch#14): a fase ABANDONADA pelo teto
    (`_run_com_timeout`) seguia emitindo "<fase> em andamento — Ns" até o alvo
    travado voltar — durante as fases seguintes e depois do fim do pipeline.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)

_THREAD_NAME = "progress-heartbeat"


def run_with_heartbeat(
    target: Callable[[], Any],
    *,
    on_progress: Callable[[str], None] | None,
    label: str = "processando",
    interval_s: float = 15.0,
    clock: Callable[[], float] = time.monotonic,
    parar: threading.Event | None = None,
) -> Any:
    """Roda `target()` emitindo `on_progress(f"{label} — {N}s")` a cada `interval_s`.

    Devolve o resultado de `target()`; re-levanta sua exceção. A thread-timer é
    sempre encerrada (Event + join) antes do retorno, então nunca sobrevive.
    """
    # Etapa 4 (reversa-orch#19): intervalo <= 0 (ou NaN — `not x > 0`) desliga o
    # heartbeat, como `REVERSA_PHASE_TIMEOUT_S<=0` desliga o teto; o teto do
    # `Event.wait` evita OverflowError num intervalo gigante (inf).
    if on_progress is None or interval_s is None or not interval_s > 0:
        return target()
    interval_s = min(interval_s, threading.TIMEOUT_MAX)

    stop = threading.Event()
    t0 = clock()

    def _beat() -> None:
        # stop.wait(interval) retorna True assim que o Event é setado (fim do
        # target) e False a cada timeout — emitimos um batimento por timeout.
        while not stop.wait(interval_s):
            if parar is not None and parar.is_set():
                return  # Etapa 4 (reversa-orch#14): o dono abandonou o alvo
            try:
                elapsed = int(clock() - t0)
                on_progress(f"{label} — {elapsed}s")
            except Exception:
                pass  # nosec B110 - telemetria de progresso nunca derruba o alvo

    th = threading.Thread(target=_beat, name=_THREAD_NAME, daemon=True)
    th.start()
    try:
        return target()
    finally:
        stop.set()
        th.join(timeout=5)
        if th.is_alive():
            # Contrato honesto: o join é limitado. Só chega aqui se on_progress
            # do caller travou (raro). Thread é daemon -> não segura o processo.
            logger.warning("progress-heartbeat nao encerrou em 5s (on_progress lento?); thread daemon segue ate o fim do processo.")
