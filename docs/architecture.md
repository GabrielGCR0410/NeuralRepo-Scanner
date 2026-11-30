# Arquitetura

Este documento descreve a arquitetura do NeuralRepo Scanner no formato
resumido do [arc42](https://arc42.org/) combinado com diagramas
[C4](https://c4model.com/) em Mermaid (renderizados nativamente pelo GitHub).
Ver também: [Pipeline Reversa](reversa-pipeline.md), [Modelo de Ameaças](threat-model.md),
[Referência de API](api.md), [Configuração](configuration.md).

## 1. Objetivo e restrições

O NeuralRepo Scanner é um motor local de descoberta, auditoria e engenharia
reversa de repositórios (GitHub, GitLab, Bitbucket, Hugging Face, pastas
locais e programas instalados), que integra os achados a um portfólio pessoal
de projetos. As restrições que moldam a arquitetura:

- **Local-first / air-gapped por padrão.** Inferência de LLM via Ollama local;
  com `LLM_LOCAL_ONLY=true`, o padrão, nenhum provider de nuvem entra na cadeia,
  mesmo com chave preenchida. A nuvem exige `LLM_LOCAL_ONLY=false` e ainda passa
  pela allowlist de quarentena (ver [ADR 0001](adr/0001-llm-local-first-com-fallback-em-nuvem.md)
  e [ADR 0011](adr/0011-modo-somente-local-por-padrao.md)). A interface não
  depende de CDN: bibliotecas e fonte são servidas de `frontend/vendor/`.
- **Uso pessoal, um único usuário, sem SLA.** Não há autenticação
  multiusuário; o servidor escuta por padrão em `127.0.0.1`.
- **Zero infraestrutura externa.** Um único processo Python (FastAPI +
  Uvicorn), um arquivo SQLite, um frontend estático sem build.
- **Degradação graciosa sobre falha crua.** Ferramenta externa ausente vira
  inventário honesto; LLM fora do ar vira fallback determinístico ou lacuna
  documentada; árvore de repositório grande demais degrada em vez de estourar
  erro.

## 2. Contexto (C4 nível 1)

```mermaid
flowchart TB
    Usuario(["Usuário"])

    subgraph Sistema["NeuralRepo Scanner"]
        App["Aplicação web local\n(FastAPI + frontend estático)"]
    end

    Ollama[["Ollama\n(inferência local, obrigatório\npara o modo air-gapped)"]]
    Nuvem[["Providers LLM em nuvem\n(OpenRouter opt-in; xAI/OpenAI/\nGoogle/NVIDIA legados sob quarentena)"]]
    LMStudio[["LM Studio\n(alternativa local, OpenAI-compatible)"]]
    GitHub[["API GitHub / GitLab / Bitbucket"]]
    HF[["API Hugging Face\n(models, datasets, spaces)"]]
    VCS[["Hosts remotos Git / Mercurial /\nSVN / Bazaar (clonagem)"]]
    FS[["Portfólio local do usuário\n(PROJECTS_PATH: Roadmap/Radar .md)"]]

    Usuario -->|"navegador, HTTP local"| App
    App -->|"HTTP"| Ollama
    App -.->|"HTTP, opt-in"| Nuvem
    App -.->|"HTTP, opt-in"| LMStudio
    App -->|"REST, leitura"| GitHub
    App -->|"REST, leitura"| HF
    App -->|"clone/log"| VCS
    App -->|"lê/escreve .md"| FS
```

Atores e sistemas externos:

| Sistema | Papel | Obrigatório? |
|---|---|---|
| Usuário | Opera a UI local, decide quando disparar análises e engenharia reversa | — |
| Ollama | Motor de inferência local (análise rápida e pipeline de reversa) | Sim, no modo air-gapped padrão |
| OpenRouter | Provider de nuvem opt-in (`LLM_LOCAL_ONLY=false`), único caminho suportado para modelos não locais | Não |
| LM Studio | Alternativa local de inferência, compatível com a API da OpenAI | Não |
| xAI / OpenAI / Google AI Studio / NVIDIA | Providers legados, presentes no código mas desativados por quarentena | Não |
| API GitHub/GitLab/Bitbucket | Metadados, README, árvore de arquivos e commits dos repositórios; busca de repositórios (só GitHub) | Quando o alvo é uma URL desses hosts e nas buscas proativa, direcionada e de Roadmaps e Radars |
| API Hugging Face | Metadados e busca de models, datasets e spaces | Quando o alvo é do Hugging Face e nas buscas proativa e de Roadmaps e Radars |
| Hosts VCS remotos | Clonagem via Git, Mercurial, SVN ou Bazaar para a engenharia reversa | Só quando a reversa completa é disparada |
| Portfólio local (`PROJECTS_PATH`) | Projetos do usuário cujos arquivos de Roadmap/Radar recebem sugestões injetadas | Só para as funcionalidades proativas |

## 3. Containers (C4 nível 2)

```mermaid
flowchart TB
    Browser(["Navegador\n(frontend/index.html + script_v4.js)"])

    subgraph Backend["Servidor local (Python 3.12, porta configurável — default 9000)"]
        API["API FastAPI\nbackend/app.py\nrouters/*"]
        Runners["Runners em background\n(threading.Thread daemon)\nactive_tasks (memória)"]
        Orq["Orquestrador Reversa\nreversa_orchestrator.py\n+ 19 agentes (backend/agents/)"]
    end

    DB[("SQLite\nrepos.db\n(RepositorioAnalisado,\nSkillAnalisada, BackgroundTask)")]
    SDD[("_reversa_sdd/<repo>/\nBlueprints e artefatos\nde engenharia reversa")]
    WS[("_workspaces/\nclones temporários,\níndice trigram, embeddings,\ncheckpoints de reversa")]
    Portfolio[("PROJECTS_PATH\nprojetos do usuário\n(Roadmap/Radar .md)")]

    OllamaExt[["Ollama"]]
    CloudExt[["Providers de nuvem\n(opt-in)"]]

    Browser -->|"fetch + polling"| API
    API --> Runners
    Runners --> Orq
    API --> DB
    Runners --> DB
    Orq --> SDD
    Orq --> WS
    API --> WS
    Runners -->|"brokers de Roadmap/Radar"| Portfolio
    Runners --> OllamaExt
    Orq --> OllamaExt
    Runners -.-> CloudExt
    Orq -.-> CloudExt
```

| Container | Responsabilidade | Tecnologia |
|---|---|---|
| Frontend estático | UI de sete abas (Analyze, History, Skills, Search, Llm, Conexões, Capacidades), polling de progresso, renderização de Markdown/Mermaid | HTML + CSS + JavaScript puro, sem build |
| API FastAPI | Camada HTTP fina: middlewares, validação Pydantic, delega para services/domínio | FastAPI + Uvicorn |
| Runners em background | Executam análise rápida, varreduras e o disparo do pipeline de reversa fora do ciclo de requisição/resposta | `threading.Thread(daemon=True)` + singleton `active_tasks` |
| Orquestrador de Reversa | Executa as fases do pipeline de engenharia reversa e os agentes de LLM/heurísticos | `NeuralRepoScanner/backend/reversa_orchestrator.py` + `NeuralRepoScanner/backend/agents/` |
| SQLite (`repos.db`) | Estado consultável: histórico de repositórios, skills, tarefas em background | SQLAlchemy 2.x sobre SQLite |
| `_reversa_sdd/` | Artefatos ricos por repositório: Blueprint, grafo de conhecimento, matriz de rastreabilidade, timeline, manifest de integridade | Arquivos `.md`/`.json` em disco |
| `_workspaces/` | Clones temporários, índice trigram (`.trigram_index/`), índice de embeddings (`.embed_index/`), checkpoints de reversa (`.reversa_state/`) | Diretório de trabalho em disco |
| Portfólio (`PROJECTS_PATH`) | Projetos do usuário; alvo de leitura (DNA/contexto) e escrita (injeção proativa) dos brokers de Roadmap/Radar | Arquivos Markdown do usuário |

`_reversa_sdd/` e `_workspaces/` ficam fora da árvore versionada do código
(`NeuralRepoScanner/`), na raiz do projeto, junto com o portfólio de
demonstração (`Projetos_Demo/`, usado como `PROJECTS_PATH` por padrão nesta
instalação). Ver [ADR 0005](adr/0005-artefatos-de-reversa-em-disco.md).

## 4. Componentes principais do backend (C4 nível 3)

### Routers (`NeuralRepoScanner/backend/routers/`)

Treze routers temáticos, incluídos em `NeuralRepoScanner/backend/app.py`:

| Router | Domínio |
|---|---|
| `analyze.py` | Ciclo de vida da análise rápida: `POST /api/analyze`, status/cancelamento de task, `check_updates`, `update_all`, `analyze_file` |
| `history.py` | Histórico de repositórios analisados: listagem, remoção, tags, estatísticas |
| `projects.py` | Descoberta de projetos locais em `PROJECTS_PATH` |
| `skills.py` | Análise de skills de IA encontradas nos projetos locais |
| `search_index.py` | Busca cross-repo (trigram + embeddings) sobre os Blueprints gerados |
| `search_proactive.py` | Varredura proativa de Roadmaps/Radars e injeção de sugestões |
| `reversa.py` | Pipeline completo de engenharia reversa (o maior router, cerca de 25 rotas) — ver [Pipeline Reversa](reversa-pipeline.md) |
| `diagnose.py` | Saúde do sistema LLM: health-check, providers ativos, telemetria de custo |
| `device.py` | Custo computacional no dispositivo (RAM, CPU, VRAM dos modelos, tokens/s, impacto na experiência), servido por `services/device_telemetry.py` |
| `conexoes.py` | Aba Conexões: onde a inferência roda (host local, o padrão, ou host remoto pela Tailscale, uma VPN que liga os dispositivos do usuário), dispositivos da Tailscale e chaves do OpenRouter salvos pela interface, endereço do host local (só este computador), permissão de nuvem e teste de host — ver a [ADR 0012](adr/0012-conexoes-salvas-pela-interface.md) |
| `system.py` | Controle do processo: shutdown/restart, tarefas ativas |
| `validate.py` | Validação dinâmica de um repositório (execução controlada) |
| `benchmark.py` | Comparação A/B de skills/modelos |

Contrato campo a campo de cada rota: [Referência de API](api.md).

### Camada de coleta

- `github_scanner.py` — metadados, README, árvore recursiva e commits via API
  REST do GitHub (cobre também GitLab e Bitbucket); aplica caps de bytes e
  trata rate limit.
- `hf_scanner.py` — Hugging Face Hub (models, datasets, spaces) com busca
  paralela por `ThreadPoolExecutor`.
- `local_context.py` — lê o contexto do portfólio local para alimentar o LLM.
- `local_surveyor.py` — inventário determinístico de uma pasta local antes de
  qualquer LLM (árvore, VCS, assets, configs, schemas).
- `vcs/` — quatro providers de clonagem (`git.py`, `hg.py`, `svn.py`,
  `bzr.py`) mais `detector.py` e `url_guard.py` (validação anti-SSRF antes de
  qualquer clone).

### Camada de LLM

- `llm_analyzer.py` — orquestra a análise de segurança/aplicabilidade,
  incluindo o failover dual-host do Ollama (host remoto e host local) e a
  fusão do veredito do LLM com as regras determinísticas de segurança.
- `llm_providers.py` — implementação de cada provider (`OllamaProvider`,
  `_OpenAICompatibleProvider` e suas subclasses `OpenRouterProvider`,
  `LMStudioProvider`, `NvidiaProvider`, `XAIProvider`, `OpenAIProvider`,
  `GoogleAIStudioProvider`). O circuit-breaker (2 falhas fatais consecutivas
  em `401/402/403/404/429` → 5 minutos de pausa) existe apenas na família
  `_OpenAICompatibleProvider`; o `OllamaProvider` usa failover entre hosts em
  vez de circuit-breaker.
- `model_router.py` — resolve o modelo de cada fase da reversa por tier
  (`FAST`, `EXTRACT`, `SYNTHESIS`, `REVIEW`, `VERIFY`, `VISION`). Ver
  [ADR 0007](adr/0007-roteamento-de-modelo-por-agente.md).

### Brokers de integração proativa

- `roadmap_broker.py` — varre pedidos pendentes no Roadmap de cada projeto e
  injeta soluções encontradas (banco local, GitHub, Hugging Face).
- `radar_broker.py` / `radar_integrator.py` — mesma lógica para o Radar de
  funcionalidades procuradas.
- `update_broker.py` — decide o que fazer quando `check_updates` encontra
  commits novos em um repositório já analisado.
- `translate_broker.py` — tradução das respostas injetadas.
- `suggestion_engine.py` — motor de sugestões proativas (push model): lê o
  DNA dos projetos locais e casa com repositórios de baixo risco já
  auditados.

### Índice e busca

- `trigram_index.py` — índice trigram sobre os Blueprints gerados
  (`_workspaces/.trigram_index/`), com defesa anti-ReDoS (limite de 200
  caracteres de padrão e timeout de execução). Ver
  [ADR 0009](adr/0009-indice-trigram-para-busca-cross-repo.md).
- `embed_index.py` — índice de embeddings para busca semântica
  (`_workspaces/.embed_index/`), via endpoint de embeddings do Ollama.
- `search_agent.py` — geração de queries de busca proativa por LLM.

### Unpackers e engenharia reversa local

- `unpackers/classifier.py` — classifica um alvo local em um `ProgramKind`:
  `source`, `electron`, `dotnet`, `java`, `python_frozen` ou `native`.
- `unpackers/router.py` — roteia cada `ProgramKind` para o descompilador
  apropriado ou para o inventário de binário quando não há como recuperar
  fonte.
- `unpackers/decompilers/` — integrações com ferramentas externas (ILSpy para
  .NET, CFR para Java, Ghidra headless para binário nativo) mais um
  descompilador Python e um refinador opcional via LLM do pseudo-código do
  Ghidra.
- `unpackers/extractors/` — extrator in-house de bytecode Python (fallback
  quando `decompyle3` não está disponível), com o parsing de `.pyc` isolado em
  um subprocesso worker separado.
- `unpackers/asar_reader.py` — leitor puro-Python do formato ASAR (pacotes
  Electron).
- `code_graph.py` — grafo de conhecimento determinístico (Tree-sitter → `ast`
  nativo → regex), base de fatos para os agentes da reversa. Ver
  [ADR 0006](adr/0006-grafo-de-conhecimento-deterministico.md).

### Agentes do pipeline de reversa (`NeuralRepoScanner/backend/agents/`)

Dezoito agentes especializados mais o orquestrador. Descrição completa das
fases, ordem de execução, artefatos e como disparar o pipeline:
[Pipeline Reversa](reversa-pipeline.md).

## 5. Fluxos principais

### 5.1 Análise de uma URL (com engenharia reversa opcional)

```mermaid
sequenceDiagram
    participant U as Usuário (frontend)
    participant API as API (routers/analyze.py)
    participant R as Runner em background
    participant DB as SQLite
    participant LLM as Ollama / provider
    participant ORQ as Orquestrador Reversa

    U->>API: POST /api/analyze {url, with_reversa?}
    API->>R: cria BackgroundTask (status pending)
    API-->>U: {task_id}
    R->>R: coleta metadados (github_scanner/hf_scanner)
    R->>LLM: classifica segurança e aplicabilidade
    R->>DB: persiste RepositorioAnalisado
    opt with_reversa=true ou AUTO_REVERSA=true
        R->>ORQ: execute_full_pipeline(repo)
        ORQ->>LLM: chamadas por fase (roteadas por tier)
        ORQ-->>R: artefatos + status final
    end
    loop polling
        U->>API: GET /api/status/{task_id}
        API-->>U: status, progresso, resultado
    end
```

A análise rápida (sem reversa) leva tipicamente de um a dois minutos; a
reversa completa é opt-in porque pode levar de dezenas de minutos a mais de
uma hora, dependendo do tamanho do repositório e do modelo usado em cada tier.

### 5.2 Análise de arquivo enviado por upload

O usuário envia um `.txt/.pdf/.docx` (ou um arquivo compactado) por
`POST /api/analyze_file`; o `file_parser.py` extrai texto, URLs e blocos de
skill do conteúdo, e cada URL encontrada pode ser encaminhada para o mesmo
fluxo de análise de URL.

### 5.3 Pipeline Reversa

Descrito em detalhe em [Pipeline Reversa](reversa-pipeline.md): dezenove
fases/agentes executados pelo orquestrador, com checkpoint em disco,
cancelamento cooperativo e três tetos de tempo complementares
(`OLLAMA_GEN_DEADLINE_S` por chamada, `REVERSA_PHASE_TIMEOUT_S` por fase,
`REVERSA_PIPELINE_TIMEOUT_S` para o pipeline inteiro).

### 5.4 Varredura de inicialização

No boot (`lifespan` de `NeuralRepoScanner/backend/app.py`): `init_db()` roda migração
automática de colunas, recupera tasks interrompidas e limpa tasks antigas;
se `STARTUP_SCAN_ENABLED=true` (default `false`), uma varredura de
Roadmaps/Radars é disparada em thread separada; se
`LLM_WARMUP_ON_STARTUP=true` (default), o modelo Ollama é pré-carregado em
VRAM; e uma validação assíncrona confere se os modelos configurados
(`MODELO_ANALISE`, `MODELO_BUSCA`) respondem nos hosts Ollama configurados.

## 6. Modelo de dados

Banco único SQLite (`repos.db`), acessado via SQLAlchemy com
`check_same_thread=False`, com um adaptador de datetime ISO 8601 registrado
explicitamente para compatibilidade com Python 3.12. Três tabelas:

### `repositorios` (classe `RepositorioAnalisado`)

Mais de quarenta colunas, agrupadas por função:

- **Identidade**: `id`, `url` (único), `nome`, `descricao`, `fonte`
  (`github`/`huggingface`/`local`), `default_branch`, `focus_path`, `tags`.
- **Avaliação de segurança/aplicabilidade**: `seguro`, `nivel_risco`,
  `observacoes_seguranca`, `licenca_comercial`, `licenca_info_json`.
- **Monitoramento**: `analisado_em`, `atualizado_em`, `hash_ultimo_commit`,
  `ultima_verificacao`, `ultimas_atualizacoes`, `update_pendente`.
- **Artefatos de reversa**: `c4_mermaid_diagram`, `erd_mermaid_diagram`,
  `regras_negocio_json`, `reconstruction_plan_md`, `confidence_report_md`,
  `sdd_spec_md`, `domain_md`, `state_machines_md`, `permissions_md`,
  `data_master_md`, `design_system_md`, `visor_md`, `openapi_md`,
  `user_stories_md`, `soul_md`, `reversa_state_json`, `reversa_doc_level`,
  `reversa_status`, `reversa_artifacts_dir`.
- **Roteamento e telemetria**: `url_pattern`, `modelo_usado`,
  `provider_usado`.

Índices: `url` (único), `ix_repo_fonte` em `fonte`, `ix_repo_ultima_verif` em
`ultima_verificacao`.

### `skills` (classe `SkillAnalisada`)

`id`, `caminho` (único), `nome`, `projeto`, `descricao`, e os mesmos campos de
avaliação de segurança/aplicabilidade da tabela de repositórios, mais
`analisado_em`/`atualizado_em`. Índice em `projeto`.

### `background_tasks` (classe `BackgroundTask`)

`task_id` (chave primária), `status` (`pending`, `running`, `completed`,
`error`, `cancelled`, `interrupted`), `progress`, `message`, `result_json`,
`error`, `created_at`, `updated_at`. Existe para que tarefas sobrevivam a um
reinício do servidor: no boot, `recover_interrupted_tasks()` marca como
`interrupted` toda task que estava `running`/`pending`, e
`cleanup_old_background_tasks(days=7)` remove tasks terminais antigas.

Migração de schema é automática e aditiva: `_migrate_add_monitoring_columns()`
roda `ALTER TABLE ... ADD COLUMN` para cada coluna nova ausente, sem
framework de migração formal (ver [ADR 0002](adr/0002-sqlite-com-sqlalchemy.md)).

### Estado de tarefas em memória (`NeuralRepoScanner/backend/state.py`)

O singleton `active_tasks` é um dicionário em memória cujas mutações são
espelhadas automaticamente em `background_tasks` no SQLite, protegido por um
lock global. Uma task concluída permanece 60 segundos em memória
(`_COMPLETED_TTL_SECONDS`) para tolerar o polling do frontend, e depois
disso só é resolvida via SQLite. O cancelamento é uma flag lida por
`is_cancelled(task_id)`; uma vez cancelada, o estado é tratado como terminal
e um runner não pode sobrescrevê-lo para outro status. Ver
[ADR 0004](adr/0004-tasks-em-memoria-espelhadas-em-sqlite.md).

## 7. Preocupações transversais

- **Configuração.** Toda a configuração vem de variáveis de ambiente lidas
  centralmente em `NeuralRepoScanner/backend/config.py` (hosts Ollama, seleção de modelos por
  tier, providers e allowlist de quarentena, limites anti-DoS, caminhos de
  `PROJECTS_PATH`/`_reversa_sdd`/`_workspaces`). Detalhamento completo:
  [Configuração](configuration.md).
- **Logs e observabilidade.** Telemetria de uso de LLM por task e agregada,
  telemetria de custo em JSONL, telemetria do custo computacional no
  dispositivo (tokens/s nativos do Ollama, RAM/VRAM, em memória), heartbeat de progresso durante fases longas
  da reversa, e handler global de erro que devolve um `error_id`
  correlacionável ao log em vez de vazar detalhes internos na resposta HTTP.
- **Cancelamento e progresso.** Ver seção 5.3 e
  [Pipeline Reversa](reversa-pipeline.md): cancelamento cooperativo checado
  nas fronteiras de fase, com três tetos de tempo complementares.
- **Segurança.** Guard de duas camadas para endpoints administrativos
  (loopback + token opcional), CORS e `TrustedHost` restritos a loopback,
  cabeçalhos de segurança (CSP, `X-Frame-Options`, `nosniff`,
  `Referrer-Policy`), validação anti-SSRF antes de qualquer clonagem,
  extração de arquivos compactados com limites anti-zip-bomb/zip-slip, e
  quarentena de providers de LLM em nuvem. Detalhamento completo, com
  citações de código: [Modelo de Ameaças](threat-model.md).
- **Testes.** Ambiente hermético que isola banco, artefatos, índices e rede
  externa durante a suíte de testes. Ver
  [ADR 0010](adr/0010-ambiente-de-testes-hermetico.md).

## Decisões de arquitetura

As decisões arquiteturais relevantes estão documentadas como ADRs em
[docs/adr/](adr/README.md), incluindo a escolha de LLM local-first, SQLite,
frontend sem build, o modelo de tasks em background, o armazenamento de
artefatos em disco, o grafo de conhecimento determinístico, o roteamento de
modelo por agente, os scores de confiança determinísticos, o índice trigram e
o ambiente de testes hermético.
