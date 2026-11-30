# 0008 — Scores de confiança calculados em Python, nunca pelo LLM

* Status: Aceita
* Data: 2026-09-27

## Contexto

O pipeline de engenharia reversa usa um LLM para extrair módulos, regras de
negócio e entidades de domínio a partir de código-fonte. LLMs alucinam:
podem propor entidades ou requisitos que não existem no código real. Se o
próprio LLM fosse responsável por atribuir um "score de confiança" ao
Blueprint que ele mesmo gerou, esse score refletiria a confiança do modelo em
si mesmo, não a qualidade objetiva do resultado — e cresceria com o volume de
conteúdo gerado, inclusive conteúdo alucinado.

## Decisão

Calcular dois scores de confiança inteiramente em Python, a partir de
contagens objetivas, e proibir explicitamente o LLM de escrever ou alterar
esse número nos prompts dos agentes envolvidos.

Score do Reviewer (`NeuralRepoScanner/backend/agents/reviewer_agent.py`, autoridade do relatório
de confiança final):
`score_base = min(100, modulos*7 + regras*4 + entidades_ancoradas*6 + (10 se há máquinas de estado) + (8 se há permissões))`,
com penalidade `min(30, requisitos_orfaos_do_tracer*3) + min(20, claims_refutados_pelo_verifier*5)`
subtraída do score base.

Score da seção 19 do Blueprint gerado (`NeuralRepoScanner/backend/agents/writer_agent.py`):
mesma base de cálculo, mais `+5` se há ERD real (com entidade ancorada) e `+5`
se há diagrama de contexto C4, usando apenas entidades ancoradas pelo grafo de
conhecimento (`entity_grounding.py`) — não as entidades brutas propostas pelo
LLM — com penalidade apenas dos órfãos do Tracer (sem a parcela do Verifier).

As duas fórmulas são propositalmente distintas e coexistem; nenhuma delas
aceita entrada do LLM.

## Consequências

* Entidades que não ancoram em símbolos reais do código ("entidades-fantasma")
  não contam para nenhum dos dois scores, o que reduz o incentivo estrutural
  para o modelo inflar a extração.
* O usuário lê um número reprodutível e auditável, calculável de novo a partir
  dos mesmos artefatos, sem depender de uma nova chamada de LLM.
* Ter duas fórmulas distintas para o mesmo conceito é uma inconsistência
  conhecida e deliberadamente não resolvida nesta versão; unificá-las é uma
  decisão de produto em aberto, não uma correção trivial de bug.
* Qualquer novo agente ou prompt que precise expor um "score" deve seguir o
  mesmo princípio — cálculo em Python sobre contagens verificáveis — em vez de
  pedir ao LLM que julgue a própria saída.
