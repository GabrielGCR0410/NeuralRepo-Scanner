"""Camada de serviços extraída de `backend/app.py` (Sprint 23).

Hospeda runners de background e helpers de persistência reutilizados por
múltiplos routers. Routers importam destes módulos para evitar imports
circulares com `app.py`.
"""
