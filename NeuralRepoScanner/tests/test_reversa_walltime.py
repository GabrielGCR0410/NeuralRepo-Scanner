"""Bug-to-test (Regra 5a.7) — pipeline de reversa sem teto wall-clock prendia 3h.

BUG: os runners de reversa chamavam execute_full_pipeline DIRETO, sem o
ThreadPoolExecutor+result(timeout=) que o batch (analyze_file_runner) tem. Uma
geração lenta-mas-constante prendia a task indefinidamente (3h+ em 60%).

FIX: helper _run_pipeline_with_walltime aplica REVERSA_PIPELINE_TIMEOUT_S e
levanta TimeoutError ao estourar; os runners capturam e marcam erro honesto.

Determinístico: REVERSA_PIPELINE_TIMEOUT_S monkeypatchado p/ valor minúsculo;
a `fn` lenta AUTOTERMINA em ~0.4s (não bloqueia o __exit__ do executor).
"""
from __future__ import annotations

import os
import sys
import threading

import pytest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from backend import app as app_module
from backend import config as config_module


def test_dado_pipeline_lento_quando_excede_teto_entao_levanta_timeout(monkeypatch):
    # Arrange — teto minúsculo; a fn "demora" 0.4s (autotermina p/ não pendurar
    # o shutdown(wait=True) do ThreadPoolExecutor no __exit__ do helper).
    monkeypatch.setattr(config_module, "REVERSA_PIPELINE_TIMEOUT_S", 0.05)

    def _pipeline_lento():
        threading.Event().wait(0.4)  # nunca é setado; retorna sozinho em 0.4s
        return {"status": "Sucesso"}

    # Act / Assert — estoura o teto de 0.05s -> TimeoutError (py3.8+: alias de
    # concurrent.futures.TimeoutError, capturado pelos runners como TimeoutError).
    with pytest.raises(TimeoutError):
        app_module._run_pipeline_with_walltime(_pipeline_lento)


def test_dado_pipeline_rapido_quando_dentro_do_teto_entao_devolve_resultado(monkeypatch):
    # Regressão: pipeline que termina antes do teto devolve o resultado normalmente.
    monkeypatch.setattr(config_module, "REVERSA_PIPELINE_TIMEOUT_S", 5)

    out = app_module._run_pipeline_with_walltime(lambda: {"status": "Sucesso", "blueprint_ok": True})

    assert out == {"status": "Sucesso", "blueprint_ok": True}
