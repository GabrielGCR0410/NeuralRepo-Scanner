# 0002 — SQLite com SQLAlchemy como persistência única

* Status: Aceita
* Data: 2026-09-27

## Contexto

O NeuralRepo Scanner é uma aplicação de uso pessoal, de um único processo e sem
concorrência real de escrita: um usuário, uma máquina, um servidor local. Os
dados a persistir são o histórico de repositórios analisados, as skills
detectadas e o estado das tarefas em background. Não há requisito de acesso
concorrente por múltiplos clientes nem de administração remota de banco.

## Decisão

Usar SQLite como único banco de dados (`repos.db`), acessado via SQLAlchemy
com `create_engine("sqlite:///...", connect_args={"check_same_thread": False})`
(`NeuralRepoScanner/backend/database.py`). O schema tem três tabelas — `RepositorioAnalisado`,
`SkillAnalisada` e `BackgroundTask` — sem migrações formais: uma função de
migração automática (`_migrate_add_monitoring_columns`, adaptada ao longo do
tempo) adiciona colunas novas em bancos já existentes no startup, em vez de um
framework de migração como Alembic. Um adaptador de datetime ISO 8601 é
registrado explicitamente via `sqlite3.register_adapter` /
`register_converter`, porque o Python 3.12 deixou de fornecer esse adaptador
por padrão.

## Consequências

* Zero configuração de infraestrutura: o banco é um arquivo, sem servidor de
  banco de dados separado para instalar ou operar.
* `check_same_thread=False` é necessário porque o servidor roda tarefas de
  análise em threads de background que acessam o mesmo engine.
* Migração automática por adição de coluna funciona bem para evolução aditiva
  de schema, mas não cobre renomeação ou remoção de coluna nem rollback; uma
  mudança incompatível exigiria script de migração dedicado.
* SQLite não é adequado se o projeto evoluir para múltiplos usuários
  simultâneos ou hospedagem multi-processo; essa decisão é reversível caso o
  escopo do projeto mude de uso pessoal para serviço compartilhado.
