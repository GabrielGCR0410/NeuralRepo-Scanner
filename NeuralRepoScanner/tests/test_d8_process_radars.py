"""Teste de regressão do débito D-8.

Garante que existe um endpoint dedicado ``POST /api/process_radars`` análogo
a ``POST /api/process_roadmaps``: ele dispara um BackgroundTask que aciona
``radar_broker.scan_and_process_radars`` e registra a task em ``active_tasks``.

Antes do fix o endpoint não existia (o POST retornava 404/405) — o teste
falha. Depois do fix, retorna 200 com ``task_id`` e o runner em background
chama o broker (mockado aqui para não varrer ``D:\\Projetos`` de verdade).
"""
from __future__ import annotations

from unittest import mock

from fastapi.testclient import TestClient

from backend.app import app
from backend.state import active_tasks


def test_process_radars_dispara_runner() -> None:
    """POST /api/process_radars deve retornar 200/task_id e acionar o broker."""
    # Limpa tasks anteriores para isolar a idempotência por runner_kind
    active_tasks.clear()

    # Mocka o broker para no-op determinístico (não toca o filesystem real).
    # O patch é no símbolo do módulo de origem, pois o runner faz import
    # tardio `from backend import radar_broker` e chama o atributo.
    fake_resultado = {"processados": [], "ignorados": [], "erros": []}
    with mock.patch(
        "backend.radar_broker.scan_and_process_radars",
        return_value=fake_resultado,
    ) as mock_scan:
        # O context manager do TestClient garante a execução dos
        # BackgroundTasks após a resposta HTTP.
        with TestClient(app) as client:
            resposta = client.post("/api/process_radars")

    assert resposta.status_code == 200
    corpo = resposta.json()
    assert "task_id" in corpo and corpo["task_id"]

    # O runner em background deve ter acionado o broker exatamente uma vez,
    # repassando um progress_callback (assinatura de radar_broker.py:11).
    mock_scan.assert_called_once()
    _, kwargs = mock_scan.call_args
    assert "progress_callback" in kwargs
    assert callable(kwargs["progress_callback"])

    # A task deve estar registrada em active_tasks e ter concluído com o
    # resultado retornado pelo broker mockado.
    task_info = active_tasks.get(corpo["task_id"])
    assert task_info is not None
    assert task_info.get("status") == "completed"
    assert task_info.get("result") == fake_resultado

    active_tasks.clear()


def test_process_radars_idempotente() -> None:
    """Chamada com task ativa do mesmo tipo não força novo trabalho.

    Não fixa o nome interno do campo de dedup do decorator: apenas garante
    que, havendo task ativa de Radares, a resposta continua 200 e o broker
    não é disparado novamente (idempotência preservada).
    """
    active_tasks.clear()

    # Simula uma task já em andamento do mesmo tipo (campos usados pelo
    # endpoint e pelo decorator de idempotência).
    active_tasks["radar-em-andamento"] = {
        "status": "running",
        "progress": 50,
        "message": "Varrendo Radares...",
        "result": None,
        "error": None,
        "kind": "process_radars",
        "runner_kind": "process_radars",
    }

    with mock.patch(
        "backend.radar_broker.scan_and_process_radars",
        return_value={"processados": []},
    ) as mock_scan:
        with TestClient(app) as client:
            resposta = client.post("/api/process_radars")

    assert resposta.status_code == 200
    corpo = resposta.json()
    assert "task_id" in corpo and corpo["task_id"]
    # Idempotência: a task ativa pré-existente impede uma nova varredura.
    mock_scan.assert_not_called()

    active_tasks.clear()
