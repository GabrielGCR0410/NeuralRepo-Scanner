"""Diagnóstico manual do motor de sugestões proativas (`python backend/debug_traceback.py`).

Não é executado pelo servidor. Roda `generate_proactive_suggestions` uma vez e mostra o
que aconteceu: o log do backend (nível DEBUG), o estado final da task e — se falhou — o
traceback da exceção. Os `print`s são intencionais (saída CLI).

O motor trata TODAS as exceções sozinho: grava só `str(e)` em
`active_tasks[task_id]['error']`, sem log nem traceback. Antes o script embrulhava a
chamada num try/except que nunca disparava e não imprimia nada (achado
services-misc#27). Agora o dict da task captura o traceback no momento em que o
`except` do motor marca o erro (`_EstadoDaTask`).

Atenção: usa o `.env` e o PROJECTS_PATH configurados — se o LLM achar sugestões, elas
são gravadas nos Roadmaps do portfólio, como no fluxo real.
"""
import logging
import os
import sys
import traceback

# Adicionar o diretório pai ao path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.suggestion_engine import generate_proactive_suggestions


class _EstadoDaTask(dict):
    """Estado da task que guarda o traceback quando o motor marca `status: error`.

    O `update` com o erro é chamado DENTRO do `except` do motor, então `sys.exc_info()`
    ainda tem a exceção sendo tratada — e o traceback que o motor descarta."""

    traceback_capturado = ""

    def update(self, *args, **kwargs):
        novos = dict(*args, **kwargs)
        if novos.get("status") == "error" and sys.exc_info()[0] is not None:
            self.traceback_capturado = "".join(traceback.format_exception(*sys.exc_info()))
        super().update(novos)


def debug_push() -> int:
    """Roda o motor e imprime o estado final (+ traceback). Devolve 1 se a task falhou."""
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.WARNING, stream=sys.stdout,
                            format="%(levelname)s %(name)s: %(message)s")
    log_backend = logging.getLogger("backend")
    nivel_antes = log_backend.level
    log_backend.setLevel(logging.DEBUG)  # o motor explica o que fez em logger.debug

    task_id = "debug-task"
    estado = _EstadoDaTask(status="pending")
    active_tasks = {task_id: estado}
    try:
        generate_proactive_suggestions(task_id, active_tasks)
    except Exception:  # noqa: BLE001 — o motor trata as próprias exceções; isto é só rede de segurança
        print("--- TRACEBACK ENCONTRADO ---")
        traceback.print_exc(file=sys.stdout)
        return 1
    finally:
        log_backend.setLevel(nivel_antes)

    final = active_tasks.get(task_id) or {}
    print("--- Status final da task ---")
    for chave in ("status", "progress", "message", "error", "result"):
        if final.get(chave) not in (None, ""):
            print(f"{chave}: {final[chave]}")
    if final.get("status") == "error":
        tb = getattr(final, "traceback_capturado", "")
        print("--- TRACEBACK ENCONTRADO ---")
        print(tb.rstrip() if tb else "(o motor não expôs o traceback; veja o erro acima)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(debug_push())
