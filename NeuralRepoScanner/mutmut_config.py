"""Configuração do mutmut.

Critério T2: mutation score ≥80% nos módulos críticos.

Módulos cobertos (alvos prioritários do projeto):
- backend/url_patterns.py        (parser, alta testabilidade)
- backend/trigram_index.py       (algoritmo de busca, função pura)
- backend/services/idempotent.py (decorador de dedup)
- backend/services/cost_telemetry.py (telemetria de custo)
- backend/services/model_validator.py (validação de modelos no boot)

Como rodar:
    cd NeuralRepoScanner
    mutmut run --paths-to-mutate=backend/url_patterns.py,backend/trigram_index.py,backend/services/idempotent.py,backend/services/cost_telemetry.py,backend/services/model_validator.py \
               --tests-dir=tests \
               --runner='python -m pytest -x -q --tb=no --no-header -p no:randomly'
    mutmut results

Critério de aceite Sprint 42.B2:
- Score ≥ 80% nos arquivos listados (Regra 12.h, T2).
- Mutantes sobreviventes em logging/formatação de mensagem são aceitos (12.h).

Esta configuração não é executada no `pytest` regular — mutmut faz seu próprio scheduling.
"""
