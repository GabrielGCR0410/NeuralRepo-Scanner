# Projetos_Demo — portfólio de demonstração

Esta pasta é o `PROJECTS_PATH` padrão do NeuralRepo Scanner nesta instalação.
Ela simula um portfólio pessoal de projetos para que TODAS as funções que
cruzam repositórios externos com "os seus projetos" possam ser demonstradas sem
tocar em nenhum projeto real:

| Função do sistema | O que ela usa aqui |
|---|---|
| Processar Roadmaps (`POST /api/process_roadmaps`) | `Roadmap_de_Necessidades_*.md` com blocos `### Pedido do ...` |
| Processar Radars (`POST /api/process_radars`) | `Radar_de_Reaproveitamento_*.md` com itens `- [ ]` pendentes |
| Busca direcionada / proativa | Os nomes e o contexto (README, stack) de cada projeto |
| Skills (`POST /api/skills/scan`) | Arquivos `.md` em `<projeto>/skills/` |
| Reversa local (`/api/reversa/analyze_local`) | Qualquer pasta daqui (ex.: `Sistema_Biblioteca/`) |

Os brokers GRAVAM respostas/sugestões nos arquivos desta pasta — é o
comportamento esperado. Os testes de ponta a ponta dos brokers partem do estado
versionado destes arquivos: depois de usar a aplicação, volte a ele com
`git restore Projetos_Demo` na raiz do repositório antes de rodar a suíte.
Para usar um portfólio real, defina `PROJECTS_PATH` no `.env` da v1.
