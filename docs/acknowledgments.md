# Créditos e Agradecimentos

O NeuralRepo Scanner é construído em cima de bibliotecas de código aberto e, em alguns dos seus recursos de Engenharia Reversa, absorveu conceitos e técnicas de outros projetos open-source (não o código deles). Esta página credita ambos.

## Ideias e técnicas absorvidas de outros projetos

### sandeco/reversa

O `sandeco/reversa` é um framework Node.js de "skills CLI" para agentes de programação com IA. Como o NeuralRepo Scanner é um serviço Python autônomo via FastAPI, arquiteturas incompatíveis entre si, a absorção foi de **conceitos e prompts**, não de código:

- **ExtractSoulAgent** — extração do "DNA estratégico" de um repositório (propósito, padrões, trade-offs, filosofia) como seção dedicada do Blueprint gerado.
- **ClarifyAgent** — detecção heurística de lacunas de especificação (regras, estados, papéis, domínio, topologia) sem depender de LLM.
- **Refatoração do ArchitectAgent em duas fases** (topologia primeiro, depois C4/ERD usando a topologia como guia) para melhorar a taxa de sucesso em modelos menores.
- **TracerAgent** — cruzamento de requisitos extraídos com a localização real no código (`arquivo:linha`).
- **ChroniclerAgent** — leitura do histórico de commits para gerar uma linha do tempo temática do projeto (features, correções, refatorações, mudanças de ruptura).

### Vercel/GitReverse

O `gitreverse` (Next.js, da Vercel) tem dependência de Supabase/Stripe e stack incompatível com o backend Python do NeuralRepo Scanner. O conceito absorvido foi o de **saída condensada**: sintetizar o conhecimento estruturado de um repositório em um único prompt curto, pronto para colar em um assistente de programação com IA — hoje implementado como a geração de "AI Prompt" a partir de qualquer repositório com Engenharia Reversa concluída.

### Avaliado e não absorvido

O projeto `hound` (Etsy, em Go) foi avaliado pela técnica de indexação trigram para busca por regex em larga escala. Como o NeuralRepo Scanner já tinha uma implementação própria do mesmo algoritmo (baseada no mesmo artigo de referência de Russ Cox, aplicada aos Blueprints gerados em vez de código-fonte de terceiros), nenhum código ou lógica foi absorvido dessa fonte.

## Bibliotecas e ferramentas de terceiros

### Dependências Python (runtime)

| Biblioteca | Uso | Licença |
|---|---|---|
| FastAPI | Framework web / API HTTP | MIT |
| Uvicorn | Servidor ASGI | BSD-3-Clause |
| Requests | Cliente HTTP (GitHub, Hugging Face, Ollama) | Apache License 2.0 |
| python-dotenv | Carregamento do `.env` | BSD-3-Clause |
| Pydantic | Validação de dados / schemas | MIT |
| SQLAlchemy | ORM / acesso ao SQLite | MIT |
| PyPDF2 | Extração de texto de PDF | BSD-3-Clause |
| python-docx | Extração de texto de `.docx` | MIT |
| python-multipart | Parsing de upload multipart | Apache License 2.0 |

### Dependências Python (desenvolvimento e testes)

| Biblioteca | Uso | Licença |
|---|---|---|
| pytest | Framework de testes | MIT |
| pytest-asyncio | Suporte a testes `async` | Apache License 2.0 |
| pytest-mock | Mocking em testes | MIT |
| pytest-randomly | Ordem aleatória de testes | MIT |
| httpx | Cliente HTTP usado pelo `TestClient` do FastAPI | BSD-3-Clause |
| playwright | Testes E2E de UI | Apache License 2.0 |
| pyflakes | Lint estático | MIT |
| bandit | Análise estática de segurança | Apache License 2.0 |
| pip-audit | Auditoria de CVEs em dependências | Apache License 2.0 |
| behave | Testes de aceitação BDD | BSD License |
| syrupy | Snapshot testing | Apache License 2.0 |

### Ferramentas de engenharia reversa

| Ferramenta | Uso no projeto | Licença |
|---|---|---|
| Ghidra | Descompilação de binários nativos (C/C++/Rust/Go) em pseudo-C | Apache License 2.0 |
| ILSpy / ilspycmd | Descompilação de bytecode .NET (IL) de volta para C# | MIT License |
| CFR | Descompilação de bytecode Java (`.class`/`.jar`) de volta para Java | MIT License |
| Eclipse Temurin (JDK 17 e JDK 21) | Runtime Java usado pelo CFR e pelo Ghidra | GPLv2 com Classpath Exception |
| .NET SDK | Suporte à descompilação/recompilação de projetos .NET | MIT License |
| wakaru | Unminify determinístico de JavaScript | MIT License |
| webcrack | De-bundling determinístico de bundles JavaScript (webpack/browserify) | MIT License |
| humanify | Desminificação de JavaScript assistida por LLM local | MIT License |

Licenças informadas conforme a documentação pública de cada projeto; em caso de dúvida, prevalece a licença publicada no repositório oficial da respectiva ferramenta/biblioteca.
