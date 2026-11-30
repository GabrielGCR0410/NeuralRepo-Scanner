# 0007 — Roteamento de modelo LLM por agente (tiers)

* Status: Aceita
* Data: 2026-09-27

## Contexto

O pipeline de engenharia reversa chamava um único modelo (`MODELO_REVERSA`,
um modelo de raciocínio denso) para todas as fases, inclusive as puramente
mecânicas de extração e mapeamento. Isso empurrava o tempo total do pipeline
para 55-60 minutos, quando a maioria das fases não precisa de um modelo tão
caro — só as fases de síntese e revisão se beneficiam de mais raciocínio.

## Decisão

Introduzir `NeuralRepoScanner/backend/model_router.py`, que resolve o modelo de cada fase por
**tier** em vez de usar sempre o mesmo modelo:

| Tier | Env | Fases |
|------|-----|-------|
| FAST | `MODELO_REVERSA_FAST` | scout, explorer, tracer, chronicler, design_system, clarify |
| EXTRACT | `MODELO_REVERSA_EXTRACT` | archaeologist |
| SYNTHESIS | `MODELO_REVERSA` (base) | detective, extract_soul, architect, writer, privacy_audit, data_master, e qualquer fase fora do mapa |
| REVIEW | `MODELO_REVERSA_REVIEW` | reviewer, reconstructor, security_audit |
| VERIFY | `MODELO_REVERSA_VERIFY` | verifier |
| VISION | `MODELO_REVERSA_VISION` | visor |

O override de modelo por fase é propagado por uma `contextvars.ContextVar`
(`_modelo_fase_atual`), setada pelo orquestrador em torno de cada fase e lida
pelos shims `_call_ollama`/`_call_ollama_text` em `NeuralRepoScanner/backend/agents/_helpers.py`,
onde o override vence o parâmetro `model=` que o agente passou. Regra de ouro:
se um tier não tiver env definida, cai para `MODELO_REVERSA` — comportamento
idêntico ao anterior à introdução dos tiers (regressão zero). Uma fase
desconhecida cai em SYNTHESIS, o tier mais conservador.

## Consequências

* O usuário pode optar por acelerar o pipeline configurando modelos menores
  nos tiers mecânicos (FAST, EXTRACT) sem tocar nos agentes de síntese e
  revisão, que continuam usando o modelo mais capaz.
* Nenhum dos 18+ arquivos de agente precisou ser editado para ganhar o
  roteamento: a interceptação acontece nos dois shims compartilhados de
  `_helpers.py`, o que manteve a mudança de baixo risco.
* Adicionar um novo tier ou mover uma fase de tier exige atualizar a tabela em
  `model_router.py` e, se relevante, o `.env.example`; a ausência de env para
  o novo tier deve continuar caindo em `MODELO_REVERSA` para preservar a
  regra de regressão zero.
