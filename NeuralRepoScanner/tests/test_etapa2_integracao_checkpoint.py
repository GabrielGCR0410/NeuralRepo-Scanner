"""Etapa 2 — pedido cruzado do agente llm_seguranca_agentes (xcut-contracts#3).

Os produtores (Scout, Archaeologist, Architect) passaram a normalizar o JSON do LLM
na saída, mas um checkpoint (state.json) gravado ANTES da correção ainda guarda os
artefatos mal tipados. Na retomada, esses produtores são PULADOS (fase concluída) e
as fases seguintes consumiam o artefato envenenado direto do checkpoint — voltando
a cair. O orquestrador agora reaplica a normalização ao retomar.
"""
from __future__ import annotations

import copy
import json
from unittest import mock

import backend.reversa_agents as ra
from backend.reversa_orchestrator import ReversaOrchestrator

from tests.test_etapa2_llm_seguranca_agentes_contratos import JSON_BOM, TEXTO, mini_repo  # noqa: F401

PRODUTORES = ("scout", "archaeologist", "architect")


def _rodar(orch, repo):
    def _json(prompt, *a, **k):
        return {"success": True, "data": copy.deepcopy(JSON_BOM)}

    with mock.patch.object(ra, "_call_ollama", _json), \
            mock.patch.object(ra, "_call_ollama_text", lambda *a, **k: TEXTO):
        return orch.execute_full_pipeline(repo_url="", local_path=str(repo), doc_level="completo",
                                          skip_independent=True)


def test_retomada_de_checkpoint_antigo_mal_tipado_nao_derruba_fases(tmp_path, mini_repo):  # noqa: F811
    orch = ReversaOrchestrator(workspace_dir=tmp_path / "ws", sdd_base=tmp_path / "sdd",
                               state_base=tmp_path / "st")
    primeira = _rodar(orch, mini_repo)
    assert primeira.get("blueprint_ok") is True

    estado_path = orch._state_file(primeira["repo_name"])
    estado = json.loads(estado_path.read_text(encoding="utf-8"))
    arts = estado["artifacts"]
    assert all(f in estado["completed_phases"] for f in PRODUTORES), estado["completed_phases"]

    # Envenena o checkpoint como uma versão anterior à correção o teria gravado.
    arts["scout"]["tech_stack"] = {"backend": "fastapi"}
    arts["archaeologist"]["regras_negocio"] = {"RN01": "total > 0"}
    arts["archaeologist"]["modules"] = None
    arts["architect"]["c4_context"] = {"a": 1}
    # Só os produtores ficam concluídos: todas as fases consumidoras re-executam.
    estado["completed_phases"] = [f for f in estado["completed_phases"] if f in PRODUTORES]
    estado_path.write_text(json.dumps(estado), encoding="utf-8")

    segunda = _rodar(orch, mini_repo)
    assert segunda.get("phase_errors") in (None, {}), segunda.get("phase_errors")
    assert segunda.get("blueprint_ok") is True
    assert segunda["status"] != "Falha"


def test_fases_paralelas_herdam_a_task_do_pipeline(tmp_path, mini_repo, monkeypatch):  # noqa: F811
    """Pedido cruzado do agente `runners`: as fases do batch paralelo (ExtractSoul,
    Clarify, Tracer...) rodam em threads de um ThreadPoolExecutor, que nascem SEM o
    `current_task_id` do pipeline — e é por ele que a camada LLM acha a escolha de
    provider/modelo do usuário. O ExtractSoul (que chama o LLM) a ignorava."""
    import backend.reversa_orchestrator as ro
    from backend.state import current_task_id

    vistos: list = []
    ExtractSoulReal = ro.ExtractSoulAgent

    class _ExtractSoulEspiao(ExtractSoulReal):
        def run(self):
            vistos.append(current_task_id.get())
            return super().run()

    monkeypatch.setattr(ro, "ExtractSoulAgent", _ExtractSoulEspiao)
    orch = ReversaOrchestrator(workspace_dir=tmp_path / "ws", sdd_base=tmp_path / "sdd",
                               state_base=tmp_path / "st")
    token = current_task_id.set("task-escolha-do-usuario")
    try:
        res = _rodar(orch, mini_repo)
    finally:
        current_task_id.reset(token)
    assert res.get("blueprint_ok") is True
    assert vistos == ["task-escolha-do-usuario"]
