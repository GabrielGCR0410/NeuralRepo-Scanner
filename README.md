# NeuralRepo Scanner

Motor local de descoberta, análise e integração de repositórios open-source a um portfólio de projetos.

![Python](https://img.shields.io/badge/python-3.12-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-0.136-009688)
![Licença](https://img.shields.io/badge/licen%C3%A7a-MIT-green)

> **Trabalho acadêmico** da graduação em Inteligência Artificial (Curso de Tecnologia em Inteligência Artificial) da **Faculdade SENAI Fatesg**, feito para a Avaliação N2 da disciplina Tecnologias Emergentes. Integrantes e entregáveis em [Trabalho acadêmico](#trabalho-acadêmico).
>
> **Relatório Técnico de Engenharia (PDF):** [`docs/relatorio-tecnico/relatorio-tecnico-neuralrepo-scanner.pdf`](docs/relatorio-tecnico/relatorio-tecnico-neuralrepo-scanner.pdf).

## Sumário

- [Trabalho acadêmico](#trabalho-acadêmico)
- [Sobre](#sobre)
- [Funcionalidades](#funcionalidades)
- [Arquitetura](#arquitetura)
- [Decisões de projeto](#decisões-de-projeto)
- [Stack](#stack)
- [Primeiros passos](#primeiros-passos)
- [Uso](#uso)
- [Conexões: onde a inferência roda e chaves](#conexões-onde-a-inferência-roda-e-chaves)
- [Inferência 100% local e demonstração offline](#inferência-100-local-e-demonstração-offline)
- [Benchmark de quantização](#benchmark-de-quantização)
- [Testes](#testes)
- [Estrutura do repositório](#estrutura-do-repositório)
- [Documentação](#documentação)
- [Contribuição, segurança e licença](#contribuição-segurança-e-licença)

## Trabalho acadêmico

| Item | Informação |
|---|---|
| Instituição | Faculdade SENAI Fatesg (Faculdade de Tecnologia SENAI), Goiânia |
| Curso | Graduação em Inteligência Artificial (Curso de Tecnologia em Inteligência Artificial) |
| Disciplina | Tecnologias Emergentes |
| Docente | Prof. Allan da Silva Braga |
| Avaliação | N2: Projeto Prático de Tecnologias Emergentes no Desenvolvimento de Software |
| Proposta | 3: Aplicações Inteligentes com Modelos Locais na Borda (Edge AI & WebGPU/Wasm). Caminho escolhido: modelos abertos quantizados (GGUF) no Ollama |

Integrantes do grupo:

- Gabriel Gonzaga Correa Reis
- Maria Clara Fernandes
- Daniela Ferreira dos Santos
- Eduardo Lucena Alves
- Pedro Henrique Vieira

Entregáveis da N2 neste repositório:

- relatório técnico de engenharia (PDF): [docs/relatorio-tecnico/relatorio-tecnico-neuralrepo-scanner.pdf](docs/relatorio-tecnico/relatorio-tecnico-neuralrepo-scanner.pdf), descrito abaixo;
- comparação de modelos quantizados (Q8_0 × Q4_K_M), com os registros brutos: [docs/benchmark-quantizacao/](docs/benchmark-quantizacao/);
- demonstração em vídeo (2 min 32 s, sem voz, com legendas): [docs/demo/demonstracao-neuralrepo-scanner.webm](docs/demo/demonstracao-neuralrepo-scanner.webm), descrita em [Inferência 100% local e demonstração offline](#inferência-100-local-e-demonstração-offline);
- roteiro para repetir a demonstração ao vivo, sem internet: [docs/demo-offline.md](docs/demo-offline.md);
- instruções de configuração e execução: [Primeiros passos](#primeiros-passos) e [Docker](#docker).

Vídeo da demonstração (2 min 32 s, sem voz, com legendas):

https://github.com/user-attachments/assets/c3734df4-af53-4d08-a9e9-90163c44c90b

### Relatório técnico

O Relatório Técnico de Engenharia está salvo em [`docs/relatorio-tecnico/relatorio-tecnico-neuralrepo-scanner.pdf`](docs/relatorio-tecnico/relatorio-tecnico-neuralrepo-scanner.pdf). Ele é gerado por `docs/relatorio-tecnico/gerar_relatorio.py` (a Figura 1 vem de `diagramas.py`), que lê os resultados do benchmark em `docs/benchmark-quantizacao/` e a análise do grupo em `docs/relatorio-tecnico/analise_do_benchmark.md`. Para gerá-lo de novo, siga as instruções no topo de `gerar_relatorio.py` (é preciso o pacote `reportlab`). Gere o PDF por último, no repositório que será entregue e depois do commit das demais mudanças, porque a referência ao repositório cita o commit atual (HEAD). Em seguida, faça um commit só com o PDF e envie os dois ao GitHub sem squash, para que o commit citado exista lá.

## Sobre

Antes de adotar um repositório externo, é preciso saber três coisas:
- o que ele é;
- o que ele faz;
- o que ele oferece de útil para os seus próprios projetos.

O NeuralRepo Scanner automatiza essa avaliação para uma URL do GitHub, GitLab, Bitbucket ou Hugging Face, ou para uma pasta local:

1. Coleta os metadados: linguagens, dependências, histórico de commits, README e licença.
2. Avalia a segurança, a aplicabilidade e a licença (permissiva, copyleft ou restritiva).
3. Opcionalmente, roda o **Pipeline Reversa**, em que agentes especializados geram:
   - Blueprint;
   - diagramas C4;
   - ERD;
   - grafo de conhecimento;
   - matriz de rastreabilidade requisito × arquivo:linha;
   - linha do tempo do histórico.
4. Grava o resultado num SQLite local e injeta sugestões no Roadmap e no Radar de cada projeto do portfólio (`PROJECTS_PATH`).

Por padrão, a inferência roda neste computador (o host local), com modelos abertos quantizados (GGUF) no Ollama ou no LM Studio, sem provedores de nuvem. O modo somente local (`LLM_LOCAL_ONLY=true`) garante a parte da nuvem: ela fica desligada mesmo que haja chave salva. Ele não bloqueia o host remoto, que é opcional: outro dispositivo seu, ligado pela Tailscale. A Tailscale é uma VPN (rede privada virtual) que conecta os seus dispositivos com o tráfego criptografado. Com o host remoto em uso, a inferência vai para ele primeiro. Para rodar **só nesta máquina**, mantenha "Host local (padrão)" na aba Conexões e confira com `scripts/verificar_modo_local.py`, que marca FALHA quando a inferência sai deste computador. A interface também não depende de internet, porque bibliotecas e fonte são servidas pelo próprio servidor.

A nuvem (OpenRouter e outros) continua disponível para quem a habilitar de forma explícita, na aba Conexões (com confirmação) ou com `LLM_LOCAL_ONLY=false`. Nesse caso há circuit-breaker: um provedor sem crédito ou fora do ar é pulado automaticamente.

## Funcionalidades

- **Análise por URL, arquivo ou pasta:** o arquivo pode ser `.txt`, `.pdf` ou `.docx` com uma lista de URLs. Também aceita ZIP de uma pasta inteira.
- **Pipeline Reversa:** documentação completa de um sistema a partir do código, com checkpoint e retomada. Também descompila binários .NET, Java e nativos e desminifica bundles JS, quando as [ferramentas de RE](#ferramentas-de-engenharia-reversa-opcionais) estão instaladas.
- **Busca cross-repo:** busca por regex em todos os Blueprints gerados, usando um índice de trigramas. Há também busca semântica por embeddings.
- **Integração com o portfólio:**
  - responde aos Roadmaps de necessidades dos projetos;
  - injeta soluções nos Radares de reaproveitamento;
  - traz sugestões proativas de repositórios.
- **Histórico:** tags, reavaliação em lote, verificação de novos commits e exportação do Blueprint em PDF.
- **Validador de repositórios e benchmark A/B de skills:** o validador executa o plano de testes somente depois de aprovação humana.
- **Auditável:** cada análise registra o modelo e o provedor que geraram cada artefato, com telemetria de custo.
- **Custo computacional no dispositivo:** um painel na aba Nova Análise mostra RAM e VRAM em uso, tokens/s do Ollama e o impacto da inferência local na experiência de uso.
- **Benchmark de quantização:** compara o mesmo modelo em Q4, Q8 ou FP16, na tarefa real da aplicação, quanto a memória, velocidade, energia e qualidade da resposta.
- **Aba Conexões:** escolhe onde a inferência roda, no host local (o padrão) ou num host remoto pela Tailscale, e guarda os dispositivos remotos e as chaves do OpenRouter, com nome, datas e escolha de qual usar. Tudo fica num arquivo local fora do Git.
- **Modo somente local verificável:** um script confere a configuração e roda uma análise com a rede externa bloqueada, registrando qualquer tentativa de conexão.

## Arquitetura

Um único processo Python (FastAPI + Uvicorn) serve a API e a interface em `127.0.0.1`. As operações longas rodam em threads, com o estado espelhado no SQLite. A inferência é feita por HTTP no Ollama da própria máquina.

```mermaid
flowchart LR
    U(["Navegador"]) -->|"HTTP local"| API["FastAPI<br/>routers + runners"]
    API --> SEG["Regras determinísticas<br/>(32 regex, Unicode invisível)"]
    API --> LLM["Camada de LLM<br/>cadeia de provedores"]
    LLM -->|"LLM_LOCAL_ONLY=true"| OLL[["Ollama local<br/>modelos GGUF quantizados"]]
    API --> REV["Pipeline Reversa<br/>grafo determinístico + agentes"]
    REV --> LLM
    API --> DB[("SQLite<br/>repos.db")]
    REV --> SDD[("_reversa_sdd/<br/>artefatos em disco")]
    API --> TEL["Telemetria do dispositivo<br/>RAM, VRAM, tokens/s"]
    TEL --> OLL
```

Na análise rápida, o sistema coleta metadados do alvo, monta um prompt com o conteúdo externo isolado entre delimitadores, chama o modelo local e funde a resposta com as regras determinísticas. A fusão é fail-closed: um achado alto ou crítico das regras nunca é rebaixado pelo modelo. O resultado vai para o SQLite com o modelo e o provedor que o produziram.

A descrição completa, com diagramas C4, fluxos e modelo de dados, está em [docs/architecture.md](docs/architecture.md). O Pipeline Reversa está em [docs/reversa-pipeline.md](docs/reversa-pipeline.md).

## Decisões de projeto

As decisões estão registradas como ADRs em [docs/adr/](docs/adr/). As principais:

| Decisão | Motivo | ADR |
|---|---|---|
| Inferência local com Ollama; nuvem só com permissão explícita (aba Conexões, com confirmação, ou `LLM_LOCAL_ONLY=false`) | O código analisado pode ser sensível; a privacidade não pode depender de o usuário não preencher uma chave | [0001](docs/adr/0001-llm-local-first-com-fallback-em-nuvem.md), [0011](docs/adr/0011-modo-somente-local-por-padrao.md) |
| Hosts e chaves cadastrados pela interface, num arquivo fora do Git; pela interface, host local só neste computador e host remoto só pela Tailscale | Nenhum endereço de rede ou chave do usuário fica no código; trocar de host não exige editar o `.env` nem reiniciar; "Host local (padrão)" é inferência neste computador, e o código enviado ao host remoto vai criptografado | [0012](docs/adr/0012-conexoes-salvas-pela-interface.md) |
| Interface sem CDN, bibliotecas em `frontend/vendor/` | Funcionar sem internet e não vazar acessos a terceiros | [0011](docs/adr/0011-modo-somente-local-por-padrao.md) |
| Monólito local: FastAPI, SQLite e frontend sem build | Zero infraestrutura para instalar; um usuário por máquina | [0002](docs/adr/0002-sqlite-com-sqlalchemy.md), [0003](docs/adr/0003-frontend-vanilla-js-sem-build.md) |
| Tarefas em threads com estado espelhado no banco | Operações de minutos não podem prender a requisição HTTP | [0004](docs/adr/0004-tasks-em-memoria-espelhadas-em-sqlite.md) |
| Grafo de conhecimento sem LLM e scores calculados em Python | Dar aos agentes fatos verificáveis e impedir que o modelo invente a própria nota | [0006](docs/adr/0006-grafo-de-conhecimento-deterministico.md), [0008](docs/adr/0008-scores-deterministicos-em-python.md) |
| Modelo escolhido por agente (tiers) | Usar modelo grande só onde ele faz diferença e economizar tempo de GPU | [0007](docs/adr/0007-roteamento-de-modelo-por-agente.md) |
| Testes herméticos | Rodar os testes nunca altera dados reais nem acessa a rede | [0010](docs/adr/0010-ambiente-de-testes-hermetico.md) |

## Stack

| Camada | Tecnologia |
|---|---|
| Backend | Python 3.12, FastAPI, SQLAlchemy, SQLite |
| Frontend | HTML, CSS e JavaScript puros (sem build) |
| LLM local | Ollama (host local, o padrão, e host remoto opcional pela Tailscale) ou LM Studio, com modelos GGUF quantizados |
| LLM na nuvem (desligado por padrão) | OpenRouter, NVIDIA NIM, xAI, OpenAI, Google AI Studio |
| Controle de versão suportado | Git, Mercurial, SVN, Bazaar (detecção automática) |
| Testes | pytest, hypothesis, pytest-randomly, behave (BDD), Playwright |

## Primeiros passos

### Pré-requisitos

- **Obrigatórios:** Python 3.12, Git e [Ollama](https://ollama.com).
- **Hardware:** um modelo de 8B em Q4_K_M ocupa cerca de 5 GB em disco e cerca de 9 GB carregado com a janela padrão de 32768 tokens. Numa GPU de 8 GB, parte dele roda na CPU, e a análise rápida levou cerca de 15 s no benchmark do grupo; só com CPU, pode levar minutos. Para medir na sua máquina, use o [benchmark de quantização](#benchmark-de-quantização).
- **Opcional:** ferramentas de engenharia reversa (veja abaixo).

### Instalação

Faça esta parte com internet. Depois dela, a aplicação roda offline.

1. Clone o repositório e crie o ambiente virtual.

   Windows (PowerShell):

   ```powershell
   git clone https://github.com/GabrielGCR0410/NeuralRepo-Scanner.git
   cd NeuralRepo-Scanner
   py -3.12 -m venv venv   # ou python -m venv venv, se python --version mostrar 3.12
   .\venv\Scripts\activate
   pip install -r NeuralRepoScanner\requirements.txt
   pip install -r NeuralRepoScanner\requirements-dev.txt   # só para desenvolvimento e testes
   copy NeuralRepoScanner\.env.example NeuralRepoScanner\.env
   ```

   Se o PowerShell bloquear o `activate` ("a execução de scripts foi desabilitada"), rode `Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned`, que vale só para esse terminal, e repita o `activate`.

   Linux ou macOS:

   ```bash
   git clone https://github.com/GabrielGCR0410/NeuralRepo-Scanner.git
   cd NeuralRepo-Scanner
   python3.12 -m venv venv
   source venv/bin/activate
   pip install -r NeuralRepoScanner/requirements.txt
   pip install -r NeuralRepoScanner/requirements-dev.txt   # só para desenvolvimento e testes
   cp NeuralRepoScanner/.env.example NeuralRepoScanner/.env
   ```

2. Baixe os modelos da análise rápida. O `.env.example` já aponta para o Llama 3.1 8B Instruct em Q4_K_M, a quantização escolhida no [benchmark](#benchmark-de-quantização):

   ```bash
   ollama pull llama3.1:8b-instruct-q4_K_M
   ollama pull llama3.2:latest        # modelo menor, usado como fallback
   ollama pull bge-m3                 # opcional: embeddings da busca semântica
   ```

   A cadeia fica em `MODELO_ANALISE`, no `NeuralRepoScanner/.env`. Para usar um arquivo `.gguf` seu no lugar, troque o `FROM` de `NeuralRepoScanner/Modelfile.llama3` (ou `Modelfile.deepseek`) pelo caminho do arquivo, registre o modelo dentro de `NeuralRepoScanner/` com `ollama create llama3-instruct-8b -f Modelfile.llama3` e ponha esse nome em `MODELO_ANALISE`.

   Outras cadeias de modelos:
   - `MODELO_REVERSA` é usada pelo Pipeline Reversa e, se `MODELO_BENCHMARK` estiver vazio (o padrão do `.env.example`), pelo benchmark A/B de skills.
   - `MODELO_BUSCA` atende a busca direcionada e a proativa, a integração com o portfólio (Roadmap e Radar) e as traduções. O padrão (`qwen2.5-coder:32b,qwen2.5-coder:3b`) precisa ser baixado ou trocado por um modelo já instalado.
   - O padrão de `MODELO_REVERSA` é a mesma cadeia de `MODELO_ANALISE` (`llama3.1:8b-instruct-q4_K_M,llama3.2:latest`), então a Engenharia Reversa funciona com os modelos do passo acima. Num computador com mais memória, um modelo maior dá mais profundidade: baixe-o (por exemplo, `ollama pull qwen3-coder:30b`, cerca de 17 GB) e ponha-o em primeiro lugar em `MODELO_REVERSA`.
   - A busca semântica usa `EMBED_MODEL` (padrão `bge-m3`). Sem esse modelo, a busca continua funcionando no modo léxico.

   Os detalhes estão em [docs/configuration.md](docs/configuration.md).

3. Confira se está tudo local:

   ```bash
   cd NeuralRepoScanner
   python scripts/verificar_modo_local.py --analisar
   ```

   O script lista a configuração efetiva e roda uma análise real com a rede externa bloqueada. O esperado é tudo `[OK]` e "Conexões externas tentadas: 0".

### Configuração

Edite `NeuralRepoScanner\.env`. Com `LLM_LOCAL_ONLY=true`, o padrão, nenhum provedor de nuvem é usado, mesmo que haja chave preenchida. A permissão de nuvem salva na aba Conexões vale por cima dessa variável. As principais variáveis são:

| Variável | Função |
|---|---|
| `APP_PORT` | Porta HTTP (padrão `9000`) |
| `LLM_LOCAL_ONLY` | `true` (padrão): só Ollama e LM Studio, sem nuvem. Não bloqueia o host remoto em uso. `false` libera os provedores de nuvem configurados. A aba Conexões pode decidir por cima |
| `MODELO_ANALISE` | Cadeia de modelos da análise rápida, do preferido ao fallback |
| `PROJECTS_PATH` | Portfólio de projetos: caminho absoluto ou relativo à raiz. O padrão é `Projetos_Demo/`. |
| `OLLAMA_REMOTO_URL` / `OLLAMA_LOCAL_URL` | Host remoto (opcional: outro dispositivo seu pela Tailscale, tentado primeiro) e host local (o padrão e a reserva). O host local é sempre este computador: um `OLLAMA_LOCAL_URL` de outra máquina é ignorado, com aviso no terminal. Para o host remoto, prefira a aba Conexões: o valor do `.env` não passa pelas conferências dela |
| `OPENROUTER_API_KEY`, `NVIDIA_API_KEY`, ... | Chaves dos provedores de nuvem. A do OpenRouter também pode ser salva na aba Conexões |
| `LLM_PROVIDER_ORDER` | Ordem de tentativa da cadeia de provedores |
| `ADMIN_TOKEN` | Token exigido nas rotas administrativas quando definido. Obrigatório, com pelo menos 16 caracteres, se `ADMIN_ALLOW_REMOTE=true` |

A referência completa está em [docs/configuration.md](docs/configuration.md).

### Ferramentas de engenharia reversa (opcionais)

A pasta `Ferramentas_RE/` (~3 GB) **não é versionada**, porque tem arquivos acima do limite de 100 MB do GitHub. Sem ela, a análise de repositórios e o Pipeline Reversa sobre código-fonte funcionam normalmente. Ficam indisponíveis só as etapas que dependem dessas ferramentas, e elas aparecem como "ferramenta ausente".

Para habilitá-las, baixe cada ferramenta para a subpasta indicada e confira os caminhos no `.env`:

| Subpasta | Ferramenta | Origem |
|---|---|---|
| `ilspy\`, `dotnet-sdk\` | ILSpy (`ilspycmd`) + .NET SDK 8 | `dotnet tool install ilspycmd --version 9.1.0.7988 --tool-path Ferramentas_RE\ilspy` (na raiz do repositório; a 9.1 é a última para o .NET 8, as versões 10 e 11 exigem o .NET 10); dotnet.microsoft.com |
| `cfr\` | CFR (`cfr.jar`) | github.com/leibnitz27/cfr/releases |
| `jdk17\`, `jdk21\` | JDK 17 e 21 (Eclipse Temurin) | adoptium.net |
| `ghidra\` | Ghidra 12.1.2 | github.com/NationalSecurityAgency/ghidra/releases |
| `wakaru\`, `webcrack\`, `humanify\` | Desminificadores de JS | npm (`@wakaru/cli`, `webcrack`); github.com/jehna/humanify/releases |

## Uso

Windows:

```powershell
cd NeuralRepoScanner
.\iniciar_servidor.bat
```

Linux ou macOS:

```bash
cd NeuralRepoScanner
./iniciar_servidor.sh
```

A interface fica em `http://127.0.0.1:9000`. Ao subir, o terminal mostra se a nuvem está liberada, por exemplo `Inferência: somente local | provedores permitidos: lmstudio, ollama`; o host Ollama remoto é conferido pelo `scripts/verificar_modo_local.py`. Se o `OLLAMA_LOCAL_URL` do `.env` apontar para outra máquina, o terminal também avisa que o valor foi ignorado e que o host local em uso é `http://127.0.0.1:11434`. No Windows, o `NeuralRepoScanner\NeuralLauncher.vbs` faz três coisas:
1. lê a porta do `.env`;
2. sobe o servidor, se ele ainda não estiver rodando;
3. abre a interface no navegador.

Para ter um atalho desse launcher na raiz do repositório, rode `powershell -ExecutionPolicy Bypass -File .\criar_atalho.ps1`. O `.lnk` gerado fica fora do Git, porque cada instalação cria o seu.

O guia completo da interface está em [docs/user-guide.md](docs/user-guide.md).

Pela API, as operações longas devolvem um `task_id`, que você acompanha por polling:

```bash
curl -X POST http://127.0.0.1:9000/api/analyze -H "Content-Type: application/json" -d "{\"url\": \"https://github.com/owner/repo\"}"
curl http://127.0.0.1:9000/api/status/<task_id>
```

No PowerShell:

```powershell
$r = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:9000/api/analyze -ContentType 'application/json' -Body '{"url": "https://github.com/owner/repo"}'
Invoke-RestMethod "http://127.0.0.1:9000/api/status/$($r.task_id)"
```

A documentação interativa fica em `http://127.0.0.1:9000/docs` e funciona sem internet, porque o Swagger UI é servido pela própria aplicação. O índice de rotas está em [docs/api.md](docs/api.md).

### Docker

Na raiz do repositório (no PowerShell, troque a barra invertida do fim de cada linha por uma crase):

```bash
docker build -t neuralrepo-scanner NeuralRepoScanner
docker run --rm -p 127.0.0.1:9000:9000 \
  --env-file NeuralRepoScanner/.env \
  -e APP_HOST=0.0.0.0 -e ADMIN_ALLOW_REMOTE=true -e ADMIN_TOKEN=<token de 16+ caracteres> \
  -e OLLAMA_LOCAL_URL=http://host.docker.internal:11434 \
  -e PROJECTS_PATH=/app/Projetos_Demo -v "$(pwd)/Projetos_Demo:/app/Projetos_Demo" \
  -v "$(pwd)/NeuralRepoScanner/repos.db:/app/repos.db" \
  -v "$(pwd)/_reversa_sdd:/app/_reversa_sdd" -v "$(pwd)/_workspaces:/app/_workspaces" \
  -e NEURALREPO_CONFIG_LOCAL_PATH=/app/conexoes/configuracao_local.json \
  -v "$(pwd)/NeuralRepoScanner/conexoes_docker:/app/conexoes" \
  neuralrepo-scanner
```

O que cada parte resolve:
- **`APP_HOST=0.0.0.0`:** a imagem escuta só no loopback do contêiner, que a porta publicada não alcança. A porta fica publicada só no loopback do host (`127.0.0.1:9000`).
- **`ADMIN_ALLOW_REMOTE=true` e `ADMIN_TOKEN`:** dentro do contêiner, as requisições não chegam por loopback. Com `ADMIN_ALLOW_REMOTE=true`, o servidor só sobe se o `ADMIN_TOKEN` tiver pelo menos 16 caracteres e não for um valor de exemplo. Gere um com `python -c "import secrets; print(secrets.token_urlsafe(32))"`. A interface precisa receber o mesmo token, uma vez, pelo console do navegador: `neuralRepoSetAdminToken('<token>')`. Sem isso, toda ação que grava ou dispara trabalho responde 401 (Nova Análise, Engenharia Reversa, busca proativa, reconstrução de índices, Conexões, apagar histórico); só as consultas de leitura funcionam.
- **`OLLAMA_LOCAL_URL`:** o `127.0.0.1` do `.env` é, dentro do contêiner, o próprio contêiner. O valor passado no comando aponta para o Ollama do host e vale por cima do `--env-file`. O `host.docker.internal` é o nome que o Docker dá ao computador que roda o contêiner, e por isso conta como este computador, aqui e na aba Conexões. Outro endereço nessa variável seria ignorado (veja [Conexões](#conexões-onde-a-inferência-roda-e-chaves)).
- **`PROJECTS_PATH` e o volume do portfólio:** um `PROJECTS_PATH` relativo vindo do `.env` aponta, dentro do contêiner, para `/Projetos_Demo`, que não existe, e o portfólio não entra na imagem.
- **Volumes do banco e dos artefatos:** guardam o histórico e os artefatos entre execuções. O arquivo `NeuralRepoScanner/repos.db` precisa existir antes do primeiro `docker run`. Se ainda não existe, crie-o vazio: `touch NeuralRepoScanner/repos.db` no bash ou `New-Item -ItemType File NeuralRepoScanner\repos.db` no PowerShell. Sem ele, o Docker cria uma pasta com esse nome, e o banco deixa de abrir também fora do contêiner; nesse caso, apague a pasta e crie o arquivo.
- **`NEURALREPO_CONFIG_LOCAL_PATH` e o volume `conexoes_docker`:** sem eles, o que for salvo na aba Conexões fica dentro do contêiner e some quando ele para. O volume é de uma pasta, e não do arquivo, porque a gravação troca o arquivo inteiro de forma atômica. A pasta `conexoes_docker/` está no `.gitignore`.

O Ollama roda fora do contêiner, no host, e a inferência continua nesta máquina. No Linux, há dois passos a mais:
1. Acrescente `--add-host=host.docker.internal:host-gateway` ao `docker run`.
2. Faça o Ollama escutar fora do loopback, porque por padrão ele só aceita conexões de `127.0.0.1` e o contêiner chega pela rede do Docker. Com o serviço do systemd: `sudo systemctl edit ollama`, acrescente `Environment="OLLAMA_HOST=0.0.0.0"` na seção `[Service]` e reinicie com `sudo systemctl daemon-reload && sudo systemctl restart ollama`. Isso expõe o Ollama, que não tem autenticação, nas redes da máquina: sem um firewall (o filtro de conexões do sistema) que proteja a porta 11434, a rede de casa também o alcança.

## Conexões: onde a inferência roda e chaves

A aba **Conexões** decide onde a inferência roda e guarda as chaves do OpenRouter. No painel "Onde a inferência roda", há duas opções:

- **"Host local (padrão)":** o Ollama deste computador, o que roda a aplicação. O código analisado não sai da máquina, porque o host local é sempre este computador (`127.0.0.1`, `localhost` ou, no Docker, `host.docker.internal`): a aba recusa outro endereço, e um `OLLAMA_LOCAL_URL` do `.env` que aponte para outra máquina é ignorado (veja [Segurança e privacidade](#segurança-e-privacidade)). Sem outra escolha, na aba ou no `.env`, é ele que atende.
- **"Host remoto pela Tailscale":** outro dispositivo seu, na mesma rede Tailscale (a tailnet). A análise tenta esse dispositivo primeiro e, se ele não responder, usa o host local.

Para usar o host remoto, prepare os dois dispositivos (abaixo) e escolha "Host remoto pela Tailscale". Na janela que abre, preencha o ID deste dispositivo e o do dispositivo remoto, clique em "Testar" e depois em "Salvar e usar o selecionado". O ID é o IP que a Tailscale mostra para o dispositivo (`100.x.y.z`) ou o nome completo dele no MagicDNS, o serviço de nomes da Tailscale, terminado em `.ts.net` (como `mini-pc.tail1234.ts.net`). O nome curto (`mini-pc`) é recusado, porque com a Tailscale desligada ele pode ser achado na rede de casa. O IP aparece no aplicativo da Tailscale e no comando `tailscale status`, que lista os dispositivos com o IP e o nome curto de cada um; `tailscale ip -4` mostra o IP deste dispositivo, e `tailscale ip -4 <nome>`, o de outro. O nome completo é o nome curto seguido do sufixo da tailnet, que `tailscale dns status` mostra em `suffix = ...`. A janela guarda vários dispositivos, um em uso por vez, e o botão "Usar" do painel troca de um para outro, com as mesmas regras da janela, inclusive a que recusa o ID de "Este dispositivo". Para voltar a rodar só neste computador, escolha "Host local (padrão)": os dispositivos continuam salvos. Cada campo da janela está descrito no [guia do usuário](docs/user-guide.md#aba-conexões).

### Preparar o host remoto

1. Instale a Tailscale nos dois dispositivos e ligue os dois na mesma tailnet.
2. No dispositivo remoto, faça o Ollama aceitar conexões pela Tailscale. Por padrão, ele só atende o próprio dispositivo (`127.0.0.1`), e quem muda isso é a variável `OLLAMA_HOST`, no ambiente do Ollama de lá. Há dois jeitos:
   - **Só pela Tailscale, o mais fechado:** `OLLAMA_HOST` com o IP da Tailscale do próprio dispositivo remoto (`100.x.y.z:11434`; nele, `tailscale ip -4` mostra o IP). O Ollama não escuta nas outras redes, então a rede de casa não o alcança, com ou sem firewall. Em troca, a Tailscale precisa estar ligada antes de o Ollama abrir: sem o IP dela, ele não consegue escutar.
   - **Em todas as redes:** `OLLAMA_HOST=0.0.0.0:11434`, com o firewall liberando a porta 11434 só para a Tailscale (comandos abaixo). Sem firewall ativo, o `0.0.0.0` deixa o Ollama, que não tem autenticação, aberto para toda a rede de casa, também pelo IPv6; com um IPv6 público, o alcance pode ir além dela.

   Com o IP da Tailscale, o Ollama escuta só nesse IPv4, e o IPv6 da Tailscale não responde: use como ID o IP `100.x.y.z` ou o nome completo. Com o `0.0.0.0`, ele escuta em todos os endereços da máquina, IPv4 e IPv6, e o firewall precisa barrar os dois; as regras abaixo fazem isso.

   **No Windows**, defina a variável num terminal comum (com o IP do dispositivo remoto no lugar de `100.x.y.z`) e depois feche e reabra o aplicativo do Ollama:

   ```powershell
   setx OLLAMA_HOST 100.x.y.z:11434    # só pela Tailscale; para todas as redes: setx OLLAMA_HOST 0.0.0.0:11434
   ```

   O firewall do Windows bloqueia por padrão o que chega de outros aparelhos, e a Tailscale libera nele o que chega pelo IP dela (com as regras `Tailscale-In`, que ela mesma cria). Com o `0.0.0.0`, o risco é outra regra liberar o Ollama para qualquer endereço: o Windows cria uma, com o nome `ollama.exe`, quando alguém clica em "Permitir acesso" no aviso do firewall. Num PowerShell aberto como administrador, crie a regra que libera a porta só pelo adaptador da Tailscale e só para a faixa dela, e desligue as que o aviso criou. O `-InterfaceAlias Tailscale` prende a regra ao adaptador da Tailscale: sem ele, ela valeria também no Wi-Fi e no cabo, e numa rede que entrega aos aparelhos endereços da faixa `100.64.0.0/10`, que também é a do CGNAT (o compartilhamento de IPs entre clientes da operadora), os vizinhos alcançariam o Ollama. Confira antes o nome do adaptador com `Get-NetAdapter`: é o da linha com a descrição "Tailscale Tunnel", em geral `Tailscale`.

   ```powershell
   Get-NetAdapter                                    # o nome do adaptador "Tailscale Tunnel"
   New-NetFirewallRule -DisplayName "Ollama pela Tailscale" -Direction Inbound -Protocol TCP -LocalPort 11434 -RemoteAddress 100.64.0.0/10 -InterfaceAlias Tailscale -Action Allow
   Get-NetFirewallRule -DisplayName ollama.exe       # lista as regras que o aviso criou, se houver
   Disable-NetFirewallRule -DisplayName ollama.exe   # desliga essas regras
   ```

   **No Linux**, com o serviço do systemd, rode `sudo systemctl edit ollama`, acrescente `Environment="OLLAMA_HOST=100.x.y.z:11434"` (ou `0.0.0.0:11434`) na seção `[Service]` e reinicie com `sudo systemctl daemon-reload && sudo systemctl restart ollama`. Com o ufw (o firewall que vem com o Ubuntu) ligado, libere a porta só pela interface da Tailscale. Com o `0.0.0.0`, confira também se ele está ligado: o Ubuntu o instala desligado, e desligado ele não aplica regra nenhuma. Antes de ligá-lo (`sudo ufw enable`), libere também o que mais o dispositivo atende, como o SSH (o acesso remoto pelo terminal).

   ```bash
   sudo ufw allow in on tailscale0 to any port 11434 proto tcp
   sudo ufw status
   ```
3. Baixe nele os modelos de `MODELO_ANALISE` e os das outras cadeias que for usar, como `MODELO_REVERSA`.

### Segurança e privacidade

- Com o host remoto em uso, o código analisado vai para esse dispositivo. O tráfego entre os dois é criptografado pela Tailscale.
- A aba só põe em uso um ID da Tailscale: um IP das faixas dela (`100.64.0.0/10` e `fd7a:115c:a1e0::/48`) ou o nome completo do dispositivo no MagicDNS, terminado em `.ts.net`. Um IP ou um nome da rede de casa é recusado, porque por ela o código iria sem criptografia. O nome curto (`mini-pc`) também é recusado: o sistema o resolve de novo a cada análise, e com a Tailscale desligada ele pode ser achado na rede de casa.
- Ao salvar e ao clicar em "Usar", o sistema consulta no DNS (o serviço que traduz nomes em IPs) os IPs do nome e recusa o que aponta para fora da Tailscale. Na análise, o nome é resolvido de novo, sem essa conferência, e um nome que não resolvia ao salvar (com a Tailscale desligada, por exemplo) é aceito. O IP `100.x.y.z` não depende do DNS.
- O host local é sempre este computador, por qualquer caminho. A aba recusa outro endereço. Um `OLLAMA_LOCAL_URL` do `.env` que aponte para outra máquina, ou um host local salvo antes desta regra fora deste computador, é ignorado: a aplicação usa o próximo da ordem (o endereço salvo na aba, o do `.env` e, por fim, `http://127.0.0.1:11434`) e avisa no terminal, ao iniciar, e no painel "Host local" da aba, que mostra o endereço em uso. O valor do `.env` e o do arquivo passam pela mesma validação da aba, e o nome salvo junto com um endereço ignorado também é ignorado. Se, com isso, o host remoto escolhido ficar no mesmo endereço do host local, ele sai de uso, com o mesmo tipo de aviso, e a análise roda só no host local. Para usar o Ollama de outro dispositivo, o caminho é "Host remoto pela Tailscale".
- Ficam fora das conferências do host remoto o `OLLAMA_REMOTO_URL` do `.env` e as rotas antigas por URL (`POST` e `PUT /api/conexoes/hosts`), que a interface não usa. Um host remoto salvo antes destas regras, com o nome curto ou com um endereço da rede de casa, continua na lista, mas a aba não o põe em uso; se ele já estava em uso, continua até você escolher outro dispositivo ou "Host local (padrão)", porque nada é migrado. Sempre que a inferência sai deste computador por um desses caminhos, `scripts/verificar_modo_local.py` marca FALHA.
- O Ollama não tem autenticação: qualquer dispositivo da tailnet que alcance a porta 11434 consegue usá-lo. Restrinja esse acesso com as regras de acesso da Tailscale (as ACLs) e, com o `0.0.0.0`, com o firewall do dispositivo remoto (acima).
- O modo somente local não bloqueia o host remoto, porque ele é um dispositivo seu. `python scripts/verificar_modo_local.py --analisar` marca FALHA quando a inferência sai deste computador.
- Na demonstração da atividade, o padrão é o host local.

### O que fica salvo

- **Onde fica:** em `NeuralRepoScanner/configuracao_local.json`, que está no `.gitignore` e no `.dockerignore`. O arquivo guarda o ID deste dispositivo, a lista de dispositivos remotos, as chaves, o host local, a permissão de nuvem e o que está em uso. A variável `NEURALREPO_CONFIG_LOCAL_PATH` muda o lugar (no Docker, veja acima). A chave do OpenRouter nunca volta inteira do servidor; a interface só mostra o começo e os 4 últimos caracteres.
- **Nome do dispositivo:** é opcional. Se ficar vazio, o sistema preenche com o nome da máquina na rede (a Tailscale informa o nome do dispositivo), o nome deste computador ou "Host remoto". Esse nome aparece no painel de custo, nas mensagens de erro e no indicador do modelo em uso.
- **Precedência:** o que é escolhido na aba vale por cima do `.env`. Um host remoto ou uma chave definidos no `.env` aparecem na lista com o selo `.env`: podem ser usados, mas só se editam no próprio arquivo. Apagar o dispositivo em uso não põe em uso o host remoto do `.env`: a análise fica no host local até você escolher outro. Para usar o do `.env`, clique em "Usar" no item com esse selo.
- **Arquivo com defeito:** se `configuracao_local.json` for editado à mão e ficar ilegível, o sistema não o trata como vazio. Assim que percebe o defeito (no boot ou ao abrir a aba), ele passa a usar só o host local e sem nuvem, a aba mostra o motivo e nenhuma alteração é gravada até você corrigir ou apagar o arquivo e reiniciar o servidor.
- **Sem reiniciar:** a troca vale na hora. Os módulos que guardam o endereço ou a chave recebem o valor novo, e os caches ligados a eles são limpos.
- **Proteção:** as rotas `/api/conexoes/*` só aceitam acesso local, a menos que `ADMIN_ALLOW_REMOTE=true`; nesse caso o servidor só sobe com um `ADMIN_TOKEN` de pelo menos 16 caracteres. Elas também recusam requisições de outra origem e, com `ADMIN_TOKEN` definido, exigem o token no cabeçalho `X-Admin-Token`.

## Inferência 100% local e demonstração offline

Três mecanismos sustentam a operação sem internet:

1. **Modo somente local (padrão).** A cadeia de provedores só aceita `ollama` e `lmstudio`. Chave de nuvem salva, nome na allowlist ou PIN não mudam isso; a nuvem só entra se o usuário a permitir na aba Conexões, com confirmação, ou definir `LLM_LOCAL_ONLY=false`. O estado aparece no terminal ao subir e em `GET /api/llm/providers` (`local_only` e `allowed_providers`). O Ollama usado é o deste computador, a menos que um host remoto esteja em uso (aba Conexões ou `OLLAMA_REMOTO_URL`): o modo somente local não o bloqueia.
2. **Interface sem CDN.** Mermaid, marked, Feather Icons e a fonte Inter estão em `NeuralRepoScanner/frontend/vendor/`, e a CSP só libera a própria origem.
3. **Verificação antes da demo.** `python scripts/verificar_modo_local.py --analisar` confere a configuração e faz uma análise com a rede externa bloqueada, registrando qualquer tentativa de conexão. Com `--saida verificacao.json`, o resultado fica gravado.

Usam a rede, sem inferência: a coleta de metadados por URL (APIs do GitHub, GitLab, Bitbucket e Hugging Face), a verificação de novos commits, o clone da Engenharia Reversa por URL, as buscas proativa e direcionada e o Orquestrador de Roadmaps e Radars (APIs de busca do GitHub e do Hugging Face, com termos gerados pelo modelo local) e, se habilitado, o validador. Com a nuvem permitida, também o catálogo do OpenRouter e a cotação do dólar. Se o modelo local falhar, a busca direcionada e o Orquestrador buscam com as palavras do próprio pedido.

Sem internet, a análise por URL do GitHub ou do Hugging Face não consegue baixar os metadados. Os fluxos que usam só recursos locais são a análise das Skills do portfólio (aba Skills), a Engenharia Reversa de pastas locais e o chat sobre artefatos já gerados (pela API, em `/docs`).

Offline, não use Processar Roadmaps nem o processamento de Radars (`POST /api/process_radars`, ou `STARTUP_SCAN_ENABLED=true`, que roda os dois no boot). Sem o GitHub e o Hugging Face, a resposta a cada pedido em aberto traz só o que houver no banco local; num clone novo, "Nenhuma sugestão encontrada". Essa resposta é gravada nos arquivos versionados do `Projetos_Demo`, e o pedido passa a ser dado como respondido. Se isso acontecer num ensaio, restaure os arquivos com `git restore Projetos_Demo`, na raiz do repositório. As buscas proativa e direcionada não gravam nada: offline, só voltam sem resultado.

O vídeo da demonstração está em [docs/demo/demonstracao-neuralrepo-scanner.webm](docs/demo/demonstracao-neuralrepo-scanner.webm) (formato WebM, 4 MB) e aparece com player na seção [Trabalho acadêmico](#trabalho-acadêmico), no começo deste README. Ele mostra a aba Conexões no host local, uma análise real com o Llama 3.1 8B (Q4_K_M) neste computador, o painel de custo computacional e a saída do `scripts/verificar_modo_local.py --analisar`. Na análise por URL do vídeo, baixar os metadados do GitHub usa a internet e a inferência é local; o script de verificação roda a análise dele com a trava de rede ligada e registra zero conexões externas.

O roteiro para repetir a demonstração ao vivo, com a rede desligada, está em [docs/demo-offline.md](docs/demo-offline.md).

## Benchmark de quantização

`NeuralRepoScanner/scripts/benchmark_quantizacao.py` compara o mesmo modelo em níveis de precisão diferentes, no mesmo hardware e com as mesmas entradas, rodando o prompt real da análise rápida sobre 8 casos com gabarito. Mede RAM, VRAM, tokens/s, tempo até o 1º token, tempo total, energia da GPU (via `nvidia-smi`) e qualidade da resposta por uma rubrica explícita.

```bash
cd NeuralRepoScanner
python scripts/benchmark_quantizacao.py --modelos llama3.1:8b-instruct-q8_0 llama3.1:8b-instruct-q4_K_M
```

Protocolo, rubrica, arquivos gerados e limitações estão em [docs/benchmark-quantizacao/](docs/benchmark-quantizacao/). Cada execução grava os registros brutos numa pasta com data e hora; versione essa pasta como evidência. A execução usada no relatório técnico (Llama 3.1 8B Instruct, Q8_0 × Q4_K_M) está em [docs/benchmark-quantizacao/20261007-200722/](docs/benchmark-quantizacao/20261007-200722/).

## Testes

```powershell
cd NeuralRepoScanner
python -m pytest                 # mais de 4.600 testes da aplicação
python -m behave features/       # aceitação BDD
cd ..
python -m pytest                 # registro TDD da raiz (154 testes)
```

As suítes são **herméticas**:
- não carregam o `.env`;
- bloqueiam a rede externa;
- gravam banco, artefatos e logs num diretório temporário.

Rodar os testes nunca altera os dados reais. Os testes E2E contra o servidor vivo são opt-in, com `NEURALREPO_LIVE_TESTS=1`. Os detalhes estão em [docs/testing.md](docs/testing.md).

## Estrutura do repositório

```
.
├── NeuralRepoScanner/          # aplicação
│   ├── backend/                # FastAPI: routers, runners, scanners, agentes, LLM, índices
│   ├── frontend/               # interface web (index.html, script_v4.js, style.css)
│   │   └── vendor/             # Mermaid, marked, Feather, Swagger UI e fonte Inter servidos localmente
│   ├── tests/                  # suíte pytest
│   ├── features/               # cenários BDD (behave)
│   ├── skills/                 # skills empacotadas (repo-validator, skill-ab-benchmark)
│   ├── scripts/                # benchmark de quantização, verificação do modo local, hook de segredos
│   ├── iniciar_servidor.bat    # inicialização no Windows
│   ├── iniciar_servidor.sh     # inicialização no Linux e no macOS
│   ├── NeuralLauncher.vbs      # launcher: sobe o servidor e abre a interface
│   ├── Dockerfile
│   └── .env.example            # modelo de configuração
├── Projetos_Demo/              # portfólio de demonstração (PROJECTS_PATH padrão)
├── tests/                      # registro TDD da raiz
├── docs/                       # documentação, ADRs, benchmark, relatório técnico e vídeo da demonstração
├── Ferramentas_RE/             # ferramentas de RE (não versionada)
├── _reversa_sdd/, _workspaces/ # artefatos gerados e clones (não versionados)
├── criar_atalho.ps1            # cria o atalho do Windows para o NeuralLauncher.vbs
├── CHANGELOG.md
├── CONTRIBUTING.md
├── SECURITY.md
└── LICENSE
```

## Documentação

| Documento | Conteúdo |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Arquitetura (contexto, containers, componentes, fluxos, dados) |
| [docs/reversa-pipeline.md](docs/reversa-pipeline.md) | Fases, agentes e artefatos do Pipeline Reversa |
| [docs/api.md](docs/api.md) | Índice das rotas HTTP |
| [docs/configuration.md](docs/configuration.md) | Referência de variáveis de ambiente |
| [docs/user-guide.md](docs/user-guide.md) | Guia do usuário da interface |
| [docs/testing.md](docs/testing.md) | Estratégia e execução de testes |
| [docs/threat-model.md](docs/threat-model.md) | Modelo de ameaças e mitigações |
| [docs/adr/](docs/adr/) | Registros de decisões de arquitetura (ADRs) |
| [docs/benchmark-quantizacao/](docs/benchmark-quantizacao/) | Benchmark Q4 × Q8: como rodar, protocolo, rubrica e onde ficam os resultados |
| [docs/demo-offline.md](docs/demo-offline.md) | Roteiro da demonstração sem internet |
| [docs/relatorio-tecnico/](docs/relatorio-tecnico/) | Relatório técnico da disciplina: o PDF ([`relatorio-tecnico-neuralrepo-scanner.pdf`](docs/relatorio-tecnico/relatorio-tecnico-neuralrepo-scanner.pdf)) e o gerador |
| [docs/roadmap.md](docs/roadmap.md) | Próximos passos e débito técnico conhecido |
| [docs/acknowledgments.md](docs/acknowledgments.md) | Créditos a projetos e ferramentas de terceiros |

## Contribuição, segurança e licença

- Como preparar o ambiente, as convenções e o fluxo de pull request estão em [CONTRIBUTING.md](CONTRIBUTING.md).
- Para relatar uma vulnerabilidade, veja [SECURITY.md](SECURITY.md).
- O histórico de versões está em [CHANGELOG.md](CHANGELOG.md).
- O projeto está sob a licença MIT, com os direitos autorais em nome dos cinco integrantes do grupo. O texto está em [LICENSE](LICENSE); as bibliotecas e ferramentas de terceiros seguem as próprias licenças, listadas em [docs/acknowledgments.md](docs/acknowledgments.md).
