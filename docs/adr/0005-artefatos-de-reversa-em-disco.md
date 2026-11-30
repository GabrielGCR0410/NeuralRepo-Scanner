# 0005 — Artefatos da engenharia reversa persistidos em disco, fora do banco

* Status: Aceita
* Data: 2026-09-27

## Contexto

O pipeline de engenharia reversa produz documentos extensos por alvo
analisado: o Blueprint consolidado, o grafo de conhecimento (`code_graph.json`),
a matriz de rastreabilidade, a timeline histórica, relatórios de verificação e
de confiança, e (para binários não recuperáveis) um inventário. Esses
documentos são grandes, multi-seção, e alguns (o grafo) precisam ser lidos de
volta por outras funcionalidades — como o chat contextual — sem reconstrução.

## Decisão

Gravar os artefatos de reversa como arquivos no filesystem, em
`_reversa_sdd/<nome_repo>/`, fora da árvore versionada e acima da raiz do
código (`NeuralRepoScanner/`). O banco de dados (tabela `RepositorioAnalisado`)
guarda o resultado consultável — os campos de texto usados pela UI e pela
API — enquanto o disco guarda os arquivos navegáveis e o grafo bruto que
alimenta funcionalidades posteriores. Um `manifest.json` por repositório
registra o hash SHA-256 de cada artefato mais um bloco `source` com o hash do
commit e um digest da árvore de arquivos analisada, ancorando qual snapshot do
código cada Blueprint descreve. Da mesma forma, clones temporários e índices
de apoio (trigram, embeddings) vivem em `_workspaces/`, também fora da árvore
versionada.

## Consequências

* Documentos grandes não inflam linhas de banco nem exigem um tipo BLOB; podem
  ser abertos diretamente por um editor, exportados ou versionados à parte se
  o usuário desejar.
* O duplo armazenamento (banco + disco) exige manter os dois sincronizados: um
  runner que grava no banco sem gravar o artefato correspondente, ou
  vice-versa, cria inconsistência. O manifest com hashes é o mecanismo de
  auditoria dessa consistência.
* Mover ou fazer backup do projeto precisa incluir `_reversa_sdd/` e
  `_workspaces/`, não apenas o banco `repos.db`; isso é documentado
  explicitamente para quem opera a aplicação.
* Como esses diretórios ficam fora da árvore git, o ambiente de testes
  hermético (ADR 0010) precisa redirecioná-los para um diretório temporário,
  para que a suíte de testes não grave nos artefatos de produção.
