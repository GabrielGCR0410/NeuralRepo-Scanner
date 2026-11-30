# Como contribuir

Este guia descreve como preparar o ambiente, as convenções do projeto e o fluxo de pull request.

## Ambiente de desenvolvimento

```powershell
python -m venv venv
.\venv\Scripts\activate
pip install -r NeuralRepoScanner\requirements.txt
pip install -r NeuralRepoScanner\requirements-dev.txt
python -m playwright install chromium   # testes de UI
pip install pre-commit
pre-commit install                      # na raiz do repositório
copy NeuralRepoScanner\.env.example NeuralRepoScanner\.env
```

O hook de pre-commit roda três verificações:
- o `detect-secrets`;
- um verificador próprio de segredos críticos (`NeuralRepoScanner/scripts/check_critical_secrets.py`);
- checagens básicas: espaços no fim de linha, YAML, arquivos grandes e conflitos de merge.

**Nunca** faça commit do `.env`, de backups dele ou do banco (`*.db`). Todos já estão no `.gitignore`.

## Fluxo de trabalho

1. Crie um branch a partir de `main` com um prefixo que indique o tipo: `feat/…`, `fix/…`, `docs/…`, `refactor/…` ou `test/…`.
2. Escreva as mensagens de commit no padrão [Conventional Commits](https://www.conventionalcommits.org/pt-br/), por exemplo:
   - `feat(reversa): exporta diagramas em PNG`;
   - `fix(history): preserva tags ao reavaliar`.
3. Antes de abrir o PR, rode as três suítes (veja [Testes](#testes)).
4. Abra o pull request contra `main` e preencha o modelo. Um PR trata de um assunto só.
5. Registre as mudanças visíveis na seção `[Não publicado]` do [CHANGELOG.md](CHANGELOG.md).

## Convenções de código

- **Python 3.12.** Comentários, docstrings e mensagens ao usuário ficam em português do Brasil.
- **Organização do backend:**
  - as rotas HTTP ficam em `NeuralRepoScanner/backend/routers/<domínio>.py`;
  - a lógica fica nos módulos de domínio e em `backend/services/`, não no router;
  - as operações longas rodam como tarefas em segundo plano, com `task_id`, progresso e cancelamento.
- **Rotas com efeito pesado ou destrutivo** devem depender de `require_admin`, de `backend/services/auth.py`.
- **LLM só para análise semântica:** o que dá para resolver com código determinístico (scores, parsing, grafo de conhecimento) não passa pelo LLM. Veja os ADRs [0006](docs/adr/0006-grafo-de-conhecimento-deterministico.md) e [0008](docs/adr/0008-scores-deterministicos-em-python.md).
- **Sem nomes de projeto fixos no código:** o portfólio vem sempre de `PROJECTS_PATH`.
- **Configuração:**
  - variáveis novas entram em `backend/config.py` e são documentadas em `NeuralRepoScanner/.env.example` e em [docs/configuration.md](docs/configuration.md);
  - caminhos são relativos à raiz da instalação, nunca absolutos;
  - números lidos do ambiente usam `_int_env` e `_float_env`.
- **Finais de linha:** preserve os de cada arquivo. Há arquivos com CRLF e arquivos com LF.
- **Frontend:** JavaScript puro, sem etapa de build. Ao mudar `script_v4.js` ou `style.css`, atualize o parâmetro de versão (`?v=`) no `index.html`.

## Testes

```powershell
cd NeuralRepoScanner
python -m pytest              # aplicação
python -m behave features/    # aceitação BDD
cd ..
python -m pytest              # registro TDD da raiz
```

- **Correção de bug:** escreva primeiro o teste de regressão e confirme que ele falha antes da correção.
- **Isolamento:** os testes são herméticos (`NeuralRepoScanner/hermetic_test_env.py`). Nenhum teste pode:
  - ler o `.env` real;
  - acessar a rede externa;
  - gravar fora do diretório temporário.

  Um ponto de entrada de testes novo deve ativar `hermetic_test_env`.
- **Estado global:** a suíte roda em ordem aleatória (pytest-randomly), então não dependa de estado de outro teste. Encerre as tarefas e limpe os caches que criar.
- **Mais detalhes:** veja [docs/testing.md](docs/testing.md).

## Documentação

- **Mudou comportamento, rota ou configuração?** Atualize o documento correspondente em [docs/](docs/).
- **Tomou uma decisão de arquitetura?** Registre um ADR em [docs/adr/](docs/adr/), no formato MADR.
