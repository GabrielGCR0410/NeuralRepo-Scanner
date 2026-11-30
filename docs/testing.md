# Estratégia de Testes

## Visão geral

A suíte de testes do NeuralRepo Scanner é organizada em pirâmide, com a base em testes unitários rápidos e deterministicos e o topo em testes de ponta a ponta, opt-in e mais lentos:

1. **Testes unitários e de integração** (pytest) — a grande maioria da suíte. Cobrem módulos isolados (parsers, detectores, brokers) e a integração entre eles (rotas FastAPI, orquestrador de Engenharia Reversa, pipeline completo com LLM mockado).
2. **Aceitação BDD** (Behave) — cenários em português, escritos em linguagem de negócio, mapeados a critérios de aceite do projeto.
3. **Snapshot / Golden Files** (syrupy e testes golden dedicados) — comparam a saída de um artefato gerado (ex.: o Blueprint de uma fixture conhecida) contra uma baseline persistida, para pegar regressões de conteúdo que testes de estrutura não veem.
4. **Testes baseados em propriedade** (Hypothesis) — geram entradas aleatórias dentro de uma estratégia para achar casos-limite que exemplos fixos não cobririam (parsing de URLs, construção de árvores de arquivo, etc.).
5. **E2E opt-in** (`NEURALREPO_LIVE_TESTS=1`) e **E2E de UI** (Playwright) — exercitam o servidor real rodando, incluindo o frontend renderizado num navegador headless. Não rodam por padrão.

Isso reflete o número atual de testes: **mais de 4.600 testes na suíte da aplicação** (`NeuralRepoScanner/`; parte deles é pulada por padrão, em geral testes `live_server`, testes que só valem no Windows ou que dependem de ferramentas externas ausentes), **154 testes no registro TDD da raiz** (`tests/test_tdd_registro_completo.py`) e **3 cenários de aceitação BDD**.

## Princípio de Cobertura — Três Fontes Sempre

Toda feature de Consulta e Engenharia Reversa precisa ser validada nas três fontes suportadas pelo sistema:

- **GitHub** (URL pública).
- **Hugging Face** (URL pública para modelos, datasets, spaces e skills).
- **Sistemas locais** (link `local://`, upload de arquivo ou varredura recursiva de pasta).

Onde a feature for naturalmente independente de fonte (ex.: cálculo de score, persistência de checkpoint), um teste basta. Onde houver bifurcação por fonte (ex.: parsing da URL, leitura do conteúdo), o padrão é ter um teste dedicado para cada uma das três fontes — evita o caso comum de uma feature funcionar em GitHub e falhar silenciosamente em Hugging Face ou local.

## Ambiente hermético

Nenhuma suíte deste projeto pode tocar em dados de produção, no Ollama real ou na rede externa. Isso é garantido por `NeuralRepoScanner/hermetic_test_env.py`, ativado como a **primeira linha** de todo conftest (`NeuralRepoScanner/conftest.py`, `tests/conftest.py` na raiz e `features/environment.py`), antes de qualquer `import backend...`:

- **Sem `.env` real**: define `NEURALREPO_SKIP_DOTENV=1`, então nenhuma chave real de provedor de nuvem, warmup do Ollama ou varredura de startup entra em ação.
- **Dados isolados em diretório temporário**: banco SQLite, artefatos de Reversa (`_reversa_sdd`), workspaces (`_workspaces`), portfólio (`PROJECTS_PATH`) e o log de custo de LLM apontam para uma pasta `tempfile.mkdtemp()` própria da execução, removida ao final (`atexit`).
- **Hosts Ollama redirecionados para portas mortas de loopback** (`127.0.0.1:9`, `:19`, `:39`), de forma que qualquer chamada real ao Ollama falhe rápido com "conexão recusada" (na hora no Linux; em cerca de 2 s no Windows) em vez de tentar gerar de verdade e prender o teardown do pytest por minutos.
- **Rede externa bloqueada**: `socket.getaddrinfo`/`socket.socket.connect` são interceptados para recusar qualquer host que não seja loopback, desligável apenas com `NEURALREPO_TEST_ALLOW_NETWORK=1`.

Antes dessa trava existir, rodar a suíte na árvore real chegou a inserir tasks falsas no `repos.db` de produção e Blueprints falsos em `_reversa_sdd/`. Qualquer novo ponto de entrada de teste (novo conftest, novo `environment.py` de BDD, novo script de smoke test) deve chamar `hermetic_test_env.ativar()` antes de importar `backend`.

## Como rodar cada suíte

```powershell
# Suíte principal da aplicação (a partir de NeuralRepoScanner/)
cd NeuralRepoScanner
python -m pytest

# Registro TDD do projeto, a partir da raiz do repositório
python -m pytest

# Aceitação BDD (a partir de NeuralRepoScanner/)
python -m behave features/
```

O `pytest.ini` da raiz do repositório restringe a coleta a `tests/` (`testpaths = tests`) e ignora explicitamente `NeuralRepoScanner`, `_workspaces`, `_reversa_sdd`, `Ferramentas_RE` e pastas de backup — sem isso, um `pytest` na raiz tentaria coletar toda a árvore, incluindo artefatos gerados e ferramentas de terceiros. O `pytest.ini` de `NeuralRepoScanner/` cobre `. tests` e define o marcador `live_server`.

### E2E opt-in

Testes marcados como exigindo servidor ao vivo só rodam com:

```powershell
$env:NEURALREPO_LIVE_TESTS = "1"
python -m pytest -m live_server
```

Por padrão (`NEURALREPO_LIVE_TESTS` não definida), esses testes são pulados via um health-check HTTP rápido contra `http://127.0.0.1:9000` (ou o host/porta de `NEURALREPO_TEST_HOST`/`NEURALREPO_TEST_PORT`) executado antes de cada teste — se o servidor não responder a tempo, o teste vira `skip` em vez de falhar, evitando ruído quando não há servidor rodando.

O teste de UI via Playwright (`test_e2e_search.py`, na raiz de `NeuralRepoScanner/`) segue o mesmo princípio: precisa de `playwright install chromium` e de um servidor real na porta configurada, senão é pulado (`pytest.skip`). Rode com:

```powershell
pip install -r requirements-dev.txt
playwright install chromium
# em outro terminal: iniciar_servidor.bat
python test_e2e_search.py
```

## Ordem aleatória e testes de propriedade

- **`pytest-randomly`**: embaralha a ordem de execução dos testes a cada rodada para detectar acoplamento oculto entre eles (estado global vazando de um teste para o próximo). A seed usada é reportada no cabeçalho da execução — reutilize-a (`-p randomly --randomly-seed=<n>`) para reproduzir uma falha intermitente.
- **Hypothesis**: usado nos módulos com maior superfície de entradas adversariais — parsing de URLs e de segmentos de caminho (`test_sprint42_property_based.py`), o índice trigram de busca (`test_etapa2_busca_trigram.py`, `test_etapa4_busca_trigram_desempenho.py`) e o leitor de arquivos `.asar` do Electron (`test_asar_reader.py`). Cada `@given` define uma estratégia de geração; falhas encontradas pelo Hypothesis vêm com o caso mínimo reproduzível (shrinking automático).

## Snapshot / Golden Files

`tests/snapshots/` guarda as baselines de `tests/test_sprint39_golden_files.py`: só o formato das respostas da API (chaves e tipos), sem valores. Elas são versionadas, porque sem elas o teste grava um gabarito novo e passa sem comparar nada; `UPDATE_SNAPSHOTS=1` as regrava quando a API muda de propósito. Separadamente, `tests/test_blueprint_golden.py` é um teste golden dedicado à **fidelidade de conteúdo** do Blueprint gerado pela Engenharia Reversa: o LLM é substituído por um eco determinístico que só devolve nomes de classes/módulos presentes no próprio prompt, então o teste só passa se a cadeia real de grounding (fixture → knowledge graph/contexto de código → prompt → Blueprint) estiver intacta — inclusive validando que uma entidade "alucinada" injetada no eco é corretamente marcada como lacuna (🔴) pelo mecanismo de verificação, em vez de aceita como fato.

## Mutation testing (opcional)

Além da pirâmide acima, módulos críticos de alta testabilidade (parsers e algoritmos puros como `url_patterns.py` e `trigram_index.py`) têm configuração de mutation testing via **Cosmic Ray** (`cosmic_ray_*.toml`, multiplataforma) — o `mutmut` também está configurado (`mutmut_config.py`) mas não roda nativamente no Windows. Não faz parte do `pytest` regular; é executado manualmente para auditar a força real dos testes desses módulos (`cosmic-ray init/baseline/exec` seguido de `cr-report`/`cr-rate`).

## Marcadores e configuração

- `live_server`: testes que exigem o servidor uvicorn rodando (ver seção de E2E acima).
- `filterwarnings` ignora `DeprecationWarning` vindos de `pydantic` e `sqlalchemy` em ambos os `pytest.ini` (da raiz e de `NeuralRepoScanner/`).
- `asyncio_mode = auto` no `pytest.ini` de `NeuralRepoScanner/` — testes `async def` não precisam do decorator `@pytest.mark.asyncio`.

## Nomes dos arquivos de teste

O nome de boa parte dos arquivos de teste começa pela etapa ou pelo ciclo em que ele foi escrito, ou pelo identificador do achado que ele trava. `test_etapaN_<domínio>_<assunto>.py` traz a etapa e o domínio (por exemplo, `test_etapa2_busca_trigram.py`); `test_sprintNN_<assunto>.py`, o ciclo (`test_sprint31_circuit_breaker.py`); `test_m10_…` e `test_h_rt1_…`, o código do achado (M-10, H-RT-1), repetido na docstring. O assunto vem depois do prefixo. Os demais levam só o assunto (por exemplo, `test_verificar_modo_local.py`).

## Convenções para testes novos

- **Regressão primeiro**: ao corrigir um bug, escreva o teste que reproduz a falha antes da correção — ele deve falhar no código antigo e passar depois.
- **Isole estado global**: nada de gravar em `PROJECTS_PATH`, `_reversa_sdd`, `_workspaces` ou `repos.db` de produção a partir de um teste; use as fixtures do ambiente hermético (`tmp_path`, os overrides de `sdd_base`/`workspace_dir`/`state_base` do orquestrador) em vez de caminhos fixos.
- **Nunca dependa do Ollama real**: chamadas de LLM devem ser mockadas (eco determinístico ou `unittest.mock`); um teste que depende de um modelo real rodando é, por definição, um teste `live_server`/opt-in, não parte da suíte padrão.
- **AAA**: estruture o teste em Arrange-Act-Assert, com nomes de função descritivos do comportamento validado, não da implementação.
- **Três fontes quando aplicável**: ver "Princípio de Cobertura" acima — ao adicionar uma feature de Consulta/Reversa, cheque se ela bifurca por fonte antes de considerar a cobertura completa com um único teste.
