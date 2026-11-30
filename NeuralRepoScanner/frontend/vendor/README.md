# Bibliotecas de terceiros servidas localmente

A interface carregava estas bibliotecas de CDNs públicos (unpkg, jsdelivr e Google Fonts). Sem internet, ela perdia os ícones, os diagramas, a renderização de Markdown e a fonte. Agora os arquivos ficam aqui, e a página não faz nenhuma requisição para fora da máquina.

| Arquivo | Pacote npm | Licença | SHA-256 |
|---|---|---|---|
| `feather-icons-4.29.2/feather.min.js` | feather-icons@4.29.2 (`dist/feather.min.js`) | MIT | `ea465ac6b69a037dc49fda6ab1c585f95725091eff4515df61db91d9d3c5e54e` |
| `mermaid-10.9.1/mermaid.min.js` | mermaid@10.9.1 (`dist/mermaid.min.js`) | MIT | `61b335a46df05a7ce1c98378f60e5f3e77a7fb608a1056997e8a649304a936d6` |
| `marked-9.1.6/marked.min.js` | marked@9.1.6 (`marked.min.js`) | MIT | `6002af63485b043fa60ddaba1b34363b98d2a8b2c63b607004f3a2405a8a053a` |
| `swagger-ui-dist-5.33.1/swagger-ui-bundle.js` | swagger-ui-dist@5.33.1 (`swagger-ui-bundle.js`) | Apache 2.0 | `050bc415ee7048dcd881682678f720264e7da5e373f7461d7c58c755305255f7` |
| `swagger-ui-dist-5.33.1/swagger-ui.css` | swagger-ui-dist@5.33.1 (`swagger-ui.css`) | Apache 2.0 | `1ac324f7dcd27e4b9386b4bd6421271ec147e922a22c05ba24b11515e9aa6321` |
| `swagger-ui-dist-5.33.1/favicon-32x32.png` | swagger-ui-dist@5.33.1 (`favicon-32x32.png`) | Apache 2.0 | `3ed612f41e050ca5e7000cad6f1cbe7e7da39f65fca99c02e99e6591056e5837` |
| `fonts/inter-latin-*-normal.woff2` | @fontsource/inter@5.3.0 (pesos 300 a 700, subconjunto latino) | SIL OFL 1.1 | ver `sha256sum fonts/*` |

As versões são as mesmas que o `index.html` já fixava nos CDNs, e os arquivos são os publicados no registro do npm, sem alteração. Os textos das licenças estão em `licencas/`.

O Swagger UI atende a página `/docs` da API (rota em `backend/app.py`). O FastAPI o buscava no jsdelivr, sem versão fixa (`swagger-ui-dist@5`), e a CSP bloqueava; a versão 5.33.1 era a mais recente da série 5 quando foi copiada.

Para atualizar uma biblioteca, baixe o pacote com `npm pack <pacote>@<versão>`, copie o arquivo indicado na tabela para uma pasta com o nome e a versão do pacote, e atualize o `index.html` e o hash acima.
