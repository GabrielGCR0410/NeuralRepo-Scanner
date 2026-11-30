"""Router: custo computacional no dispositivo (painel da aba Nova Análise).

- GET /api/device/metrics

Somente leitura e barato (o frontend consulta a cada poucos segundos): a coleta
vive em `backend/services/device_telemetry.py`, com cache no /api/ps do Ollama e
no nvidia-smi. Sem `require_admin`, como /api/health/llm e /api/tasks/active; os
hosts aparecem só pelo nome do dispositivo (o da aba Conexões), nunca pela URL.
"""
from __future__ import annotations

from fastapi import APIRouter, Query

router = APIRouter(tags=["device"])


@router.get("/api/device/metrics")
def device_metrics(janela_min: int = Query(30, ge=1, le=1440)) -> dict:
    """Memória (RAM/VRAM), CPU, velocidade de geração e impacto na experiência.

    - `memoria`: RAM do sistema e do processo do servidor (bytes);
    - `cpu`: % do sistema e do processo desde a leitura anterior (`None` na 1ª);
    - `modelos`: modelos carregados em cada host Ollama, com a parte em VRAM e em RAM;
    - `gpus`: GPUs NVIDIA locais (vazio sem `nvidia-smi`);
    - `geracao`: tokens/s, tempo até o 1º token e falhas dos últimos `janela_min`
      minutos, mais o histórico recente e as gerações em andamento;
    - `impacto`: `nivel` (baixo/moderado/alto) e os `motivos`;
    - `coleta_ms`: tempo gasto na coleta (o painel desconta da latência medida).
    """
    from backend.services.device_telemetry import coletar
    return coletar(janela_min=janela_min)
