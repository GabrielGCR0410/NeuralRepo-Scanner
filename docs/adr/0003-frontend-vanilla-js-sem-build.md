# 0003 — Frontend em JavaScript puro sem toolchain de build

* Status: Aceita; a parte sobre CDN foi substituída pela [ADR 0011](0011-modo-somente-local-por-padrao.md)
* Data: 2026-09-27

> **Nota (2026-10-05):** as bibliotecas e a fonte deixaram de vir de CDN e passaram a ser servidas pelo próprio servidor (`frontend/vendor/`), e a CSP não libera mais nenhum host externo. O restante desta decisão continua valendo.

## Contexto

O frontend precisa apenas consumir a API HTTP do backend, fazer polling de
tarefas em background e renderizar Markdown/Mermaid dos artefatos gerados.
Não há necessidade de roteamento client-side complexo, gestão de estado
compartilhado entre muitas telas independentes, nem de um design system
componentizado que justifique um framework.

## Decisão

Manter o frontend como uma única página (`NeuralRepoScanner/frontend/index.html`) com um único
arquivo de lógica (`NeuralRepoScanner/frontend/script_v4.js`) e uma folha de estilos
(`NeuralRepoScanner/frontend/style.css`), sem framework (React, Vue etc.) e sem bundler
(Webpack, Vite etc.). As únicas dependências externas são carregadas por CDN
diretamente no HTML: `mermaid` e `marked` (via `cdn.jsdelivr.net`) para
renderizar diagramas e Markdown, `feather-icons` (via `unpkg.com`) para ícones,
e a fonte Inter (via `fonts.googleapis.com`). A interface é organizada em abas
(`Analyze`, `History`, `Skills`, `Search`, `Llm`, `Capacidades`) alternadas por
JavaScript simples, com fetch e polling contra o backend.

## Consequências

* Nenhum passo de build: editar e recarregar é o ciclo de desenvolvimento
  inteiro; não há `npm install` nem pipeline de transpilação para o frontend.
* O arquivo único de script cresce como um monólito à medida que features são
  adicionadas; a ausência de módulos formais exige disciplina de organização
  interna.
* A política de segurança de conteúdo (CSP) do backend precisa manter uma
  allowlist explícita dos hosts de CDN usados, em vez de permitir scripts
  arbitrários.
* Reintroduzir um framework no futuro é possível, mas exige decisão explícita
  e reescrita da camada de UI; esta ADR documenta por que isso não foi feito
  até agora.
