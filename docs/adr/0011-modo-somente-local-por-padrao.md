# 0011 — Modo somente local por padrão e interface sem dependências externas

* Status: Aceita (refina a [ADR 0001](0001-llm-local-first-com-fallback-em-nuvem.md) e substitui a parte sobre CDN da [ADR 0003](0003-frontend-vanilla-js-sem-build.md))
* Data: 2026-10-05

## Contexto

A ADR 0001 deixou o OpenRouter na allowlist padrão (`ollama,lmstudio,openrouter`) e na frente da ordem padrão (`openrouter,ollama,lmstudio`). Na prática, cadastrar a chave do OpenRouter no `.env` bastava para o código analisado ir para a nuvem antes do modelo local, sem nenhuma outra confirmação. O relatório técnico da disciplina apontou isso como um risco ético.

A proposta de Edge AI exige inferência 100% local e uma demonstração sem conexão com a internet. A interface, porém, carregava Mermaid, marked, Feather Icons e a fonte Inter de CDNs públicos, e as notificações buscavam ícones em sites de terceiros. Sem internet, ela perdia ícones, diagramas e a renderização de Markdown.

## Decisão

Criar a flag `LLM_LOCAL_ONLY`, ligada por padrão. Com ela ligada, a allowlist efetiva (`QUARANTINE_ALLOWED_PROVIDERS`) é a interseção da allowlist declarada com os provedores locais (`ollama` e `lmstudio`). A restrição vale para o registro de provedores, para `is_configured()`, para a cadeia, para o PIN e para o `force_provider`, porque todos já leem essa mesma constante. Usar nuvem passa a exigir `LLM_LOCAL_ONLY=false`.

No modo somente local, o assistente de tamanho do repositório não recomenda a nuvem e não consulta o catálogo do OpenRouter nem a cotação do dólar.

Servir as bibliotecas e a fonte da interface a partir de `frontend/vendor/`, nas mesmas versões e com os mesmos arquivos publicados no npm, e retirar da CSP todos os hosts externos.

## Consequências

* A afirmação "nenhum dado sai da máquina" passa a valer por padrão, inclusive para quem tem chave de nuvem no `.env`. O modo aparece no terminal ao subir o servidor e em `GET /api/llm/providers`, e `scripts/verificar_modo_local.py` confere tudo antes de uma demonstração.
* Mudança incompatível: quem usava o OpenRouter precisa definir `LLM_LOCAL_ONLY=false`. Está registrada no CHANGELOG.
* A suíte de testes roda com `LLM_LOCAL_ONLY=false` (em `hermetic_test_env.py`), porque muitos testes exercitam o fallback para a nuvem. O modo tem testes próprios, que sobem um processo novo sem a variável.
* Os hosts do Ollama podem continuar apontando para outra máquina da rede (`OLLAMA_REMOTO_URL`). Isso não envia dados a terceiros, mas também não é inferência no dispositivo; o script de verificação sinaliza esse caso.
* O repositório passa a carregar cerca de 3,6 MB de bibliotecas de terceiros, e atualizá-las vira uma tarefa manual, descrita em `frontend/vendor/README.md`.
