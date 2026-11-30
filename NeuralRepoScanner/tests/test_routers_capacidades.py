"""Sprint 58 — registro dos routers das capacidades portadas.

Smoke test leve (sem subir o app inteiro): confirma que os endpoints existem nos
routers de validate/benchmark. A lógica dos serviços é coberta em
test_repo_validator.py / test_skill_ab_benchmark.py.
"""
from __future__ import annotations


def test_router_validate_registra_endpoints():
    from backend.routers import validate as vr
    paths = {r.path for r in vr.router.routes}
    assert "/api/validate/plan" in paths
    assert "/api/validate/run" in paths
    assert "/api/validate/history" in paths
    assert "/api/validate/cleanup" in paths


def test_router_benchmark_registra_endpoint():
    from backend.routers import benchmark as br
    paths = {r.path for r in br.router.routes}
    assert "/api/benchmark/run" in paths
    assert "/api/benchmark/history" in paths
