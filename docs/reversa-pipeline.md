# Pipeline Reversa

O Pipeline Reversa é o motor de engenharia reversa automatizada do NeuralRepo
Scanner: um conjunto de agentes de LLM e heurísticos determinísticos,
orquestrados em fases sobre um grafo de conhecimento construído sem LLM, que
produz um Blueprint técnico completo do alvo analisado (repositório, pasta
local ou programa instalado). Ver também: [Arquitetura](architecture.md),
[Modelo de Ameaças](threat-model.md).

## Visão geral

O orquestrador (`NeuralRepoScanner/backend/reversa_orchestrator.py`) executa uma sequência
imperativa de fases via `_executar_fase`/`_executar_fases_paralelas`, sobre um
núcleo comum `_executar_fase_core`. Cada fase tem um nome interno estável
(usado no checkpoint) e um rótulo textual histórico do tipo `"Fase N/7"`. Esse
rótulo é herança do desenho original de sete fases macro (Scout, Archaeologist,
Detective, Architect, Writer, Reviewer, Reconstructor) e não foi renumerado à
medida que novas fases foram intercaladas entre elas ao longo do
desenvolvimento — hoje o pipeline principal executa dezesseis fases nomeadas
mais três agentes independentes, um total de dezenove unidades de execução.
O denominador "/7" permanece nos rótulos por motivo textual/histórico, não
porque o pipeline tenha sete etapas.

## Fases, em ordem real de execução

| Ordem | Nome interno | Rótulo no orquestrador | Agente | Papel |
|---|---|---|---|---|
| 1 | `scout` | Fase 1/7: Scout | ScoutAgent | Lê README, arquivos de dependência e lista de arquivos; constrói o grafo de conhecimento (`code_graph.py`) e devolve inventário, dependências, stack tecnológica e um resumo do sistema. |
| 2 | `archaeologist` | Fase 2/7: Archaeologist | ArchaeologistAgent | Lê código-fonte real do repositório e extrai módulos, entidades de domínio e regras de negócio, em passadas separadas para estrutura (JSON) e para texto (dicionário de dados/fluxograma). |
| 3 | `detective` | Fase 3/7: Detective | DetectiveAgent | Extrai conhecimento implícito: arqueologia do histórico Git (decisões de arquitetura), máquinas de estado, matrizes RBAC/ACL, e TODOs/FIXMEs como requisitos não implementados. |
| 4 | `explorer` | Fase 3.5/7: Explorer | ExplorerAgent | Navega o grafo de conhecimento nó a nó, com uma chamada curta de LLM por módulo/classe central (estilo Code Wiki), evitando que o modelo "adivinhe" a arquitetura de uma vez só. |
| 5–8 (paralelas) | `extract_soul` | Fase 3.6/7: ExtractSoul | ExtractSoulAgent | Sintetiza a "alma" estratégica do projeto (propósito, padrões macro, trade-offs, filosofia de design) em cerca de 500 palavras; único agente do bloco paralelo que chama LLM. |
| | `clarify` | Fase 3.7/7: Clarify | ClarifyAgent | Detecção heurística (sem LLM) de lacunas nos artefatos já produzidos, gerando perguntas estruturadas para o usuário; persiste em `clarifications.json`. |
| | `tracer` | Fase 3.8/7: Tracer | TracerAgent | Cruza requisitos extraídos (regras, entidades, RBAC) com evidência `arquivo:linha` no grafo de conhecimento; determinístico, sem LLM. |
| | `chronicler` | Fase 3.9/7: Chronicler | ChroniclerAgent | Lê até 2000 commits do histórico Git, classifica por tema (feature, correção, refatoração, breaking change, teste, doc, tarefa) e monta uma linha do tempo agrupada por mês; determinístico, sem LLM. |
| 9 | `architect` | Fase 4/7: Architect | ArchitectAgent | Duas sub-chamadas internas (não duas fases separadas do orquestrador): topologia primeiro, depois diagramas C4 (contexto/containers/componentes) e ERD, com o gate de grounding de entidades. |
| 10 | `security_audit` | Fase 4.5/7: Security Auditor | SecurityAuditorAgent | Checklist determinístico OWASP Top 10 (mais OWASP LLM Top 10 quando o alvo tem componente de IA), com prosa opcionalmente enriquecida por LLM; alimenta a seção de modelo de ameaças do Blueprint gerado. |
| 11 | `privacy_audit` | Fase 4.6/7: Privacy Auditor | PrivacyAuditorAgent | Detecção determinística de dados pessoais por token, montando uma tabela de inventário LGPD/GDPR; LLM opcional só sugere a finalidade provável do dado. |
| 12 | `skill_manifest` | Fase 4.7/7: Skill Manifest | SkillManifestAgent | Sem LLM. Detecta se o alvo é uma Skill de IA (por marcadores em disco como `SKILL.md`, `tool.json`, `agent.json`) e documenta manifesto, prompts e guardrails; se o alvo não é uma Skill, retorna `is_skill=False` em milissegundos. |
| 13 | `writer` | Fase 5/7: Writer | WriterAgent | Gera o Blueprint consolidado (`Blueprint_Reversa_<repo>.md`) com as 22 seções do template, uma chamada LLM curta por seção com fallback determinístico, incorporando as respostas já dadas ao Clarify. |
| 14 | `verifier` | Fase 5.5/7: Verifier | VerifierAgent | Amostra requisitos com evidência do Tracer, lê o trecho de código citado e pede ao LLM um veredito (confirma/refuta/incerto) contra o código real; gated por `REVERSA_VERIFIER` (default ligado); tamanho da amostra limitado por `REVERSA_VERIFIER_MAX_CLAIMS`. |
| 15 | `reviewer` | Fase 6/7: Reviewer | ReviewerAgent | Valida os artefatos produzidos, calcula o score de confiança determinístico (ver [ADR 0008](adr/0008-scores-deterministicos-em-python.md)) e gera perguntas críticas remanescentes. |
| 16 | `reconstructor` | Fase 7/7: Reconstructor | ReconstructorAgent | Gera `RECONSTRUCTION_PLAN.md`: stack, ordem de construção bottom-up (topological sort do grafo) e fases, incorporando máquinas de estado e permissões do Detective. |
| 17–19 (independentes) | `data_master`, `design_system`, `visor` | "Agente Independente: ..." | DataMasterAgent, DesignSystemAgent, VisorAgent | Executados sequencialmente após o pipeline principal, a menos que `skip_independent=True`. DataMaster documenta banco de dados (DDL, migrations, ORM, relacionamentos); DesignSystem extrai paleta, tipografia e tokens de CSS/Tailwind; Visor inventaria screenshots do projeto (sem modelo multimodal real por padrão). |

O bloco de fases 5 a 8 (`extract_soul`, `clarify`, `tracer`, `chronicler`)
roda em threads simultâneas via `_executar_fases_paralelas`, entre o Explorer
e o Architect.

### Skill Manifest é uma fase recente

`skill_manifest` (Fase 4.7/7) é uma adição posterior ao restante do pipeline
documentado historicamente: alimenta a seção 22 do Blueprint gerado e roda
entre o Privacy Auditor e o Writer. Qualquer documentação antiga que liste
apenas dezoito agentes está desatualizada nesse ponto — o código atual tem
dezenove.

## Artefatos gerados

Todos os artefatos de um repositório ficam em `_reversa_sdd/<nome_repo>/`
(ver seção "Onde ficam os artefatos" abaixo). Gerados sempre que há conteúdo
válido:

| Arquivo | Origem |
|---|---|
| `Blueprint_Reversa_<repo>.md` | Writer — Blueprint consolidado de 22 seções. Se uma regeneração produzir um resultado menos completo que o Blueprint já existente, o novo é gravado como `Blueprint_Reversa_<repo>.candidate.md` em vez de sobrescrever o principal (ver "Preservação do mais completo" abaixo). |
| `code_graph.json` | Scout — grafo de conhecimento (módulos, classes, funções, arestas de import/chamada/herança). |
| `traceability_matrix.md` | Tracer — matriz de rastreabilidade requisito → `arquivo:linha`. |
| `verification_report.md` | Verifier — vereditos de confirmação/refutação por claim amostrado. |
| `timeline.md` | Chronicler — linha do tempo histórica de commits. |
| `clarifications.json` | Clarify — perguntas geradas e respostas do usuário, mescladas a cada execução. |
| `manifest.json` | Ancoragem doc↔código: hash SHA-256 de cada artefato mais um bloco `source` com o hash do commit e um digest da árvore de arquivos analisada. |
| `plan.md` | Checklist de fases executadas. |
| `regras_negocio.json` | Regras de negócio extraídas, sempre gravado independente do nível de detalhe. |

Quando o `doc_level` pedido é mais profundo que o mínimo (`blueprint_only`),
um conjunto adicional de arquivos por agente também é gravado: `inventory.md`
e `dependencies.md` (Scout); `code_analysis.md` e `data_dictionary.md`
(Archaeologist); `domain.md` e, em níveis ainda mais detalhados,
`state_machines.md` e `permissions.md` (Detective); `c4_context.md` e, em
níveis mais detalhados, `c4_containers.md`, `c4_components.md`, `erd.md` e
`spec_impact_matrix.md` (Architect); `sdd.md`, `openapi.md` e
`user_stories.md` (Writer); `confidence_report.md` e `questions.md`
(Reviewer); `RECONSTRUCTION_PLAN.md` (Reconstructor); e, quando há conteúdo,
`data_master.md`, `design_system.md` e `visor.md` (agentes independentes).

### Inventário de Binário: um fluxo alternativo, não uma fase

`Inventario_Binario.md` **não** é produzido pelas dezenove fases acima. É
gerado por um caminho separado em `NeuralRepoScanner/backend/unpackers/router.py`, acionado
quando o alvo local é classificado como um binário compilado (`native`,
`dotnet`, `java` ou `python_frozen`) sem código-fonte recuperável. Esse fluxo
substitui o pipeline principal para esse alvo, em vez de ser uma de suas
fases — documentado aqui separadamente para não confundir os dois caminhos.

## Checkpoint e retomada

O estado de execução por repositório é salvo em
`_workspaces/.reversa_state/<repo_name>.json` e inclui: versão do formato,
nome do repositório, lista de fases concluídas (`completed_phases`),
artefatos por fase, `doc_level`, timestamps de criação/atualização, a âncora
de origem (URL, commit, digest da árvore), mensagens de erro por fase
(`phase_errors`) e a duração de cada fase (`phase_durations`).

O checkpoint é salvo após cada fase sequencial e após cada lote paralelo, de
forma best-effort (uma falha ao salvar é logada, mas não derruba o pipeline).
Ao retomar uma execução:

- uma fase já presente em `completed_phases` é pulada;
- uma fase que falhou na execução anterior entra em `phase_errors`, mas
  **nunca** em `completed_phases` — na retomada ela é executada de novo;
- o checkpoint inteiro é descartado (forçando execução total do zero) quando
  a regeneração é explicitamente pedida, ou quando a URL/âncora de origem
  diverge do que está salvo, ou quando o commit/digest da árvore mudou desde
  o checkpoint.

`POST /api/reversa/reset/{repo_name}` apaga apenas o arquivo de checkpoint,
forçando a próxima execução a rodar todas as fases do zero sem tocar nos
artefatos já gravados em `_reversa_sdd/`.

### Preservação do mais completo

Ao regenerar um Blueprint, se o já existente em disco é mais completo que o
recém-gerado (por tamanho de conteúdo), o sistema preserva o antigo e grava o
novo como `.candidate.md`, deixando a decisão de merge para o usuário. Um
`.candidate.md` que deixa de ser estritamente mais completo que o Blueprint
principal (por exemplo, depois que o principal foi atualizado por outra via)
é removido automaticamente por ser considerado obsoleto.

## Cancelamento

O cancelamento é cooperativo, checado em três fronteiras: no início de cada
fase sequencial, no início de cada worker de um lote paralelo, e no início de
cada lote paralelo como um todo. A checagem consulta a mesma flag de
cancelamento usada pelo restante do sistema (`is_cancelled(task_id)` em
`NeuralRepoScanner/backend/state.py`); ao detectar cancelamento, o pipeline levanta uma exceção
interna, os artefatos parciais já produzidos são gravados, e a task volta com
status `cancelled`.

Como o cancelamento só é checado nas fronteiras de fase, uma geração de LLM já
em andamento continua até seu próprio deadline (`OLLAMA_GEN_DEADLINE_S`) antes
de a fase efetivamente parar — uma latência de cancelamento conhecida, não uma
ausência de mitigação.

## Timeouts (três tetos complementares)

| Teto | Variável | Onde age | Efeito |
|---|---|---|---|
| Por chamada de LLM | `OLLAMA_GEN_DEADLINE_S` (default 600s) | Dentro de `llm_providers.py`, em cada chamada individual ao Ollama | É o mecanismo que de fato libera uma thread travada — nenhum timeout de nível superior consegue matar uma thread Python à força. |
| Por fase | `REVERSA_PHASE_TIMEOUT_S` (default 1800s) | No orquestrador, ao redor de cada fase | Roda a fase numa thread separada com `join(timeout)`; se ainda viva ao expirar, a fase é abandonada e tratada como erro, sem derrubar o pipeline. |
| Pipeline inteiro | `REVERSA_PIPELINE_TIMEOUT_S` (default 3600s) | Nos runners de `NeuralRepoScanner/backend/app.py`, ao redor da chamada ao pipeline completo | Rede de segurança final via `ThreadPoolExecutor` com timeout. |

## Onde ficam os artefatos

`_reversa_sdd/<nome_repo>/`, caminho controlado pela env `REVERSA_SDD_BASE`
(default `_reversa_sdd`, resolvido relativo à raiz do projeto, acima da pasta
de código versionada). O estado/checkpoint fica em local separado,
`_workspaces/.reversa_state/`, controlado por `REVERSA_WORKSPACE_BASE`
(default `_workspaces`). Ver [ADR 0005](adr/0005-artefatos-de-reversa-em-disco.md).

## Como disparar

Todos os endpoints abaixo vivem em `NeuralRepoScanner/backend/routers/reversa.py`, sob o
prefixo `/api/reversa`. A maioria exige o guard administrativo
`require_admin` (loopback + token opcional — ver [Modelo de Ameaças](threat-model.md)).
Contrato campo a campo em [Referência de API](api.md).

| Método | Rota | O que faz |
|---|---|---|
| `POST` | `/analyze` | Dispara o pipeline completo a partir de uma URL remota (clonagem via VCS, com validação anti-SSRF). |
| `POST` | `/analyze_local` | Dispara o pipeline completo sobre um caminho local, sem clonagem. |
| `POST` | `/analyze_by_id/{repo_id}` | Dispara o pipeline para um repositório já existente no histórico. |
| `POST` | `/analyze/{owner}/{repo}/{focus_path:path}` | Variante de análise por URL com foco em um subcaminho específico do repositório. |
| `POST` | `/scan_local` | Varredura/classificação de uma pasta local arbitrária (não necessariamente o pipeline completo). |
| `POST` | `/authorize_path` | Autoriza em runtime uma pasta fora do sandbox padrão para análise local. |
| `POST` | `/upload_archive` | Recebe um arquivo compactado como alvo de análise. |
| `GET` | `/installed_programs` | Lista programas instalados detectados no sistema, candidatos a engenharia reversa local. |
| `POST` | `/batch` | Roda o pipeline sobre todos os repositórios já existentes no histórico. |
| `POST` | `/queue` | Enfileira o pipeline para uma lista de repositórios, processados sequencialmente numa única task (fila de reversa). |
| `POST` | `/accept_update/{repo_id}` | Aceita ou recusa rodar a reversa completa depois que `check_updates` detecta commits novos. |
| `GET` | `/status/{repo_name}` | Estado atual do pipeline: fases concluídas, artefatos, timestamps. |
| `GET` | `/artifacts/{repo_name}` | Lista os artefatos gerados (nome, tamanho, timestamp). |
| `GET` | `/clarify/{repo_name}` | Retorna as perguntas geradas pelo Clarify e as respostas já dadas. |
| `POST` | `/clarify/{repo_name}` | Aplica respostas do usuário a `clarifications.json`. |
| `POST` | `/reset/{repo_name}` | Apaga somente o checkpoint, forçando reexecução completa das fases. |
| `DELETE` | `/uninstall/{repo_name}` | Remove artefatos e checkpoint do repositório. |
| `POST` | `/rename/{repo_name}` | Renomeia a identidade do repositório (pasta, Blueprint, checkpoint, banco, índice trigram). |
| `POST` | `/export_diagrams/{repo_name}` | Exporta os diagramas Mermaid do Blueprint via `mermaid-cli` (SVG/PNG/PDF). |
| `GET` | `/blueprint/{repo_name}/pdf` | Exporta o Blueprint em PDF. |
| `GET` | `/synthetic_prompt/{repo_name}` | Gera um prompt condensado a partir do Blueprint, para colar em outra ferramenta de IA (modo determinístico `quick` ou modo `llm`). |
| `GET` | `/agents_help` | Catálogo dos agentes do pipeline com suas descrições. |
| `POST` | `/open_folder` | Abre a pasta de artefatos do repositório no explorador de arquivos do sistema operacional. |
| `POST` | `/chat/{repo_name}` | Chat contextual sobre o repositório analisado, usando `code_graph.json` e o Blueprint como base de fatos, citando fontes por `arquivo:linha`. Implementado no backend; sem interface dedicada no frontend atual. |

Os únicos dois pontos de configuração que pulam fases fora do mecanismo de
checkpoint são o gate `REVERSA_VERIFIER` (desliga a fase `verifier`) e o
parâmetro `skip_independent` (pula DataMaster/DesignSystem/Visor).
