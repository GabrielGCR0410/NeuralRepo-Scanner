"""Etapa 4 (validator_sistema) — regressões do ciclo de vida do servidor
(`backend/routers/system.py`).

- services-misc#16: POST /api/system/restart agendava o encerramento do processo MESMO
  quando `_spawn_restart_script()` falhava (reiniciar_servidor.bat ausente numa cópia
  parcial, ou o Popen do cmd.exe dando erro) e ainda respondia status "ok" / "Servidor
  reiniciando": o servidor caía e nada o trazia de volta.
- services-misc#17: no Windows o encerramento "gracioso" era `os.kill(pid, SIGINT)`, que
  lá é um `TerminateProcess(pid, 2)` imediato: o shutdown do uvicorn (e atexit) nunca
  rodava, e o fallback `os._exit` era código morto (`os.kill` não levanta).
"""
from __future__ import annotations

import signal
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import backend.routers.system as sysmod

_V1 = Path(__file__).resolve().parents[1]


@pytest.fixture
def client():
    from backend.app import app
    return TestClient(app)


# ----------------------------- services-misc#16 -----------------------------

@pytest.mark.parametrize("erro", [
    "reiniciar_servidor.bat não encontrado em C:/x/reiniciar_servidor.bat",
    "falha ao disparar bat: [WinError 2] O sistema não pode encontrar o arquivo especificado",
])
def test_restart_com_spawn_falho_nao_derruba_o_servidor(client, erro):
    """Gatilho do achado: antes 200 'ok' + exit agendado → servidor fora e sem volta."""
    with patch.object(sysmod, "_count_active_tasks", return_value=0), \
         patch.object(sysmod, "_unload_ollama_model", return_value={"skipped": True}), \
         patch.object(sysmod, "_spawn_restart_script",
                      return_value={"platform": "win32", "script": None, "pid": None, "error": erro}), \
         patch.object(sysmod, "_schedule_exit") as sair:
        r = client.post("/api/system/restart?force=true")

    assert r.status_code == 500, r.text
    sair.assert_not_called()                                  # o servidor continua no ar
    detalhe = r.json()["detail"]
    assert "continua no ar" in detalhe["message"]             # a UI mostra detail.message
    assert detalhe["spawn"]["error"] == erro


def test_restart_com_popen_real_falhando_nao_derruba_o_servidor(client):
    """Pelo `_spawn_restart_script` de verdade: o Popen (cmd.exe/uvicorn) levanta."""
    with patch.object(sysmod, "_count_active_tasks", return_value=0), \
         patch.object(sysmod, "_unload_ollama_model", return_value={"skipped": True}), \
         patch.object(sysmod.subprocess, "Popen", side_effect=OSError("sem cmd.exe")), \
         patch.object(sysmod, "_schedule_exit") as sair:
        r = client.post("/api/system/restart")

    assert r.status_code == 500
    assert "sem cmd.exe" in r.json()["detail"]["spawn"]["error"]
    sair.assert_not_called()


def test_restart_com_spawn_ok_continua_agendando_o_exit(client):
    """Controle: com o script disparado, o restart segue como antes."""
    with patch.object(sysmod, "_count_active_tasks", return_value=0), \
         patch.object(sysmod, "_unload_ollama_model", return_value={"skipped": True}), \
         patch.object(sysmod, "_spawn_restart_script",
                      return_value={"platform": "win32", "script": "x.bat", "pid": 42}), \
         patch.object(sysmod, "_schedule_exit") as sair:
        r = client.post("/api/system/restart")

    assert r.status_code == 200 and r.json()["status"] == "ok"
    sair.assert_called_once()


# ----------------------------- services-misc#17 -----------------------------

# Processo filho que se comporta como o uvicorn: registra um handler de SIGINT na thread
# principal (Server.capture_signals) e espera o pedido de encerramento de _schedule_exit.
_FILHO = textwrap.dedent("""
    import signal, sys, time
    sys.path.insert(0, sys.argv[1])
    import backend.routers.system as sysmod

    recebido = []
    signal.signal(signal.SIGINT, lambda sig, frame: recebido.append(sig))
    sysmod._schedule_exit(delay_s=0.1)
    limite = time.time() + 15
    while not recebido and time.time() < limite:
        time.sleep(0.05)
    print("HANDLER_RODOU" if recebido else "HANDLER_NAO_RODOU", flush=True)
    sys.exit(0 if recebido else 1)
""")


def test_schedule_exit_entrega_o_sigint_ao_handler_do_servidor():
    """Gatilho do achado: antes, no Windows, o filho morria com exit code 2 SEM rodar o
    handler (TerminateProcess) — o shutdown do uvicorn nunca acontecia."""
    r = subprocess.run([sys.executable, "-c", _FILHO, str(_V1)], capture_output=True,
                       text=True, timeout=60, cwd=str(_V1))

    assert "HANDLER_RODOU" in r.stdout, (r.returncode, r.stdout, r.stderr[-800:])
    assert r.returncode == 0


def test_no_windows_usa_raise_signal_e_nao_os_kill():
    with patch.object(sysmod, "sys", SimpleNamespace(platform="win32")), \
         patch.object(sysmod.signal, "raise_signal") as levantar, \
         patch.object(sysmod.os, "kill") as matar:
        sysmod._pedir_sigint()
    levantar.assert_called_once_with(signal.SIGINT)
    matar.assert_not_called()


def test_no_posix_continua_com_os_kill():
    with patch.object(sysmod, "sys", SimpleNamespace(platform="linux")), \
         patch.object(sysmod.signal, "raise_signal") as levantar, \
         patch.object(sysmod.os, "kill") as matar:
        sysmod._pedir_sigint()
    matar.assert_called_once_with(sysmod.os.getpid(), signal.SIGINT)
    levantar.assert_not_called()


def test_fallback_os_exit_roda_se_o_shutdown_gracioso_nao_encerrar():
    """O fallback documentado agora é alcançável: sinal ignorado/shutdown travado →
    `os._exit` depois da carência."""
    with patch.object(sysmod, "_pedir_sigint") as pedir, \
         patch.object(sysmod.os, "_exit") as sair:
        sysmod._encerrar_processo(0, exit_code=7, grace_s=0)
    pedir.assert_called_once()
    sair.assert_called_once_with(7)


def test_fallback_os_exit_roda_se_o_sinal_falhar():
    with patch.object(sysmod, "_pedir_sigint", side_effect=OSError("sem sinal")), \
         patch.object(sysmod.os, "_exit") as sair:
        sysmod._encerrar_processo(0, exit_code=3, grace_s=0)
    sair.assert_called_once_with(3)
