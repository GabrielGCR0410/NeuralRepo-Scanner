"""Routers FastAPI extraídos de `backend/app.py` (Sprint 22).

Cada router é um módulo independente que reúne endpoints por domínio:
- `diagnose` — health checks e diagnóstico (LLM, providers, pipeline Reversa)
- `search_index` — busca trigram cross-repo (Sprint 16)
- (mais routers serão extraídos progressivamente em sprints futuras)

`app.py` faz `app.include_router(router_module.router)` para ativar cada um.
"""
