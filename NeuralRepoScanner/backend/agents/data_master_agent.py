import os
from pathlib import Path
from ._helpers import (
    _ler_prefixo_seguro, _fmt_json, _call_ollama_text, MODELO_ANALISE,
    filtrar_ignore_para_modo, path_within_root, prune_walk_dirs,
)

# Trecho de cada artefato de dados que vai ao prompt.
_MAX_CHARS_POR_ARTEFATO = 3000


# --- Agentes independentes Reversa (Sprint 13) ---


class DataMasterAgent:
    """
    Agente independente do Reversa — Data Master.
    Documenta o banco de dados do projeto: DDL, migrations, modelos ORM,
    relacionamentos, triggers e procedures. Sempre somente leitura.
    """

    def __init__(self, repo_dir: Path, scout: dict, excavation: dict):
        self.repo_dir = repo_dir
        self.scout = scout
        self.excavation = excavation

    def _coletar_artefatos_de_dados(self) -> str:
        padroes = (
            ".sql", ".prisma", ".graphql",
        )
        nomes_orm = (
            "models.py", "model.py", "schema.py", "schemas.py",
            "models.js", "schema.js", "schema.ts", "models.ts",
            "entity.ts", "entities.ts", "Models.cs",
            "schema.rb",  # agents-a#15: esquema consolidado do Rails
        )
        # xcut-contracts#16: em modo recuperado dist/build guardam o código real.
        ignorar = filtrar_ignore_para_modo(
            {'.git', 'node_modules', '__pycache__', '.reversa', 'venv', '.venv', 'dist', 'build'})
        contexto = ""
        root_real = os.path.realpath(self.repo_dir)
        for root, dirs, files in os.walk(self.repo_dir):
            prune_walk_dirs(dirs, root, root_real, ignorar)
            for f in files:
                p = Path(root) / f
                if not path_within_root(p, root_real):
                    continue
                rel = str(p.relative_to(self.repo_dir))
                lower = f.lower()
                # agents-a#15: Rails (db/migrate/*.rb, app/models/*.rb) e Django
                # (<app>/migrations/0001_*.py) põem o sinal na PASTA, não no nome.
                pastas = [d.lower() for d in p.relative_to(self.repo_dir).parts[:-1]]
                hit = (
                    p.suffix.lower() in padroes
                    or f in nomes_orm
                    or "migration" in lower
                    or "migrate" in lower
                    or "alembic" in rel.lower()
                    or any(d in ("migrations", "migrate") for d in pastas)
                    or (p.suffix.lower() == ".rb" and "models" in pastas)
                )
                if not hit:
                    continue
                # agents-a#8: só o prefixo é usado — lê-lo mesmo de arquivo acima do
                # teto de 250 KB (o dump SQL com DDL + INSERTs era descartado e o
                # agente afirmava "sem DDL, sem migrations").
                texto = _ler_prefixo_seguro(p, _MAX_CHARS_POR_ARTEFATO)
                if not texto.strip():
                    continue
                bloco = f"\n--- {rel} ---\n{texto}\n"
                if len(contexto) + len(bloco) > 18000:
                    break
                contexto += bloco
            if len(contexto) > 18000:
                break
        return contexto

    def run(self) -> dict:
        sistema_resumo = self.scout.get("sistema_resumo", "")
        entidades = self.excavation.get("entidades", [])
        contexto = self._coletar_artefatos_de_dados()

        if not contexto:
            return {
                "data_master_md": "## Data Master\n\nNenhum artefato direto de banco de dados foi localizado neste repositório (sem DDL, sem migrations e sem modelos ORM evidentes).",
                "tem_dados": False,
            }

        # Sprint 51 (grounding): só passa como hint ao LLM as entidades ANCORADAS
        # no knowledge graph. Entidade órfã (sem símbolo real) seria uma alucinação
        # do Archaeologist — não deve enviesar o Data Master. O contexto real (DDL/
        # ORM lido dos arquivos) continua sendo a fonte de verdade das colunas.
        from .entity_grounding import ground_entidades
        entidades_ancoradas = ground_entidades(entidades, self.scout.get("_graph") or {})["ancoradas"]
        entidades_para_dm = [
            {
                "nome": e.get("nome", "") if isinstance(e, dict) else str(e),
                "atributos": (e.get("atributos", [])[:6] if isinstance(e, dict) else []),
            }
            for e in entidades_ancoradas[:12]
        ]
        from backend.llm_analyzer import _wrap_untrusted, _INJECTION_DEFENSE
        _bloco_sistema = _wrap_untrusted("SISTEMA", sistema_resumo)
        _bloco_entidades = _wrap_untrusted("ENTIDADES", _fmt_json(entidades_para_dm, indent=2))
        _bloco_artefatos = _wrap_untrusted("ARTEFATOS_DADOS", contexto[:15000])
        prompt = f"""Você é o Data Master, um especialista em modelagem de banco de dados em engenharia reversa.

{_INJECTION_DEFENSE}

Sistema: {_bloco_sistema}

Entidades já identificadas pelo Archaeologist:
{_bloco_entidades}

Analise os artefatos de dados abaixo (DDL, migrations, modelos ORM) e produza um documento Markdown completo com:

## Inventário de Tabelas
| Tabela | Propósito Inferido | Domínio |
|--------|--------------------|---------|

## Estrutura Detalhada
Para cada tabela, liste colunas (nome, tipo, nullable, default), PKs e FKs.

## Relacionamentos
Descreva os relacionamentos com cardinalidade.

## Regras de Negócio no Banco
Triggers, stored procedures, views e check constraints relevantes.

## ERD Completo
Bloco Mermaid `erDiagram` cobrindo todas as tabelas identificadas.

Use a escala de confiança 🟢 CONFIRMADO / 🟡 INFERIDO / 🔴 LACUNA em cada seção.

# Artefatos de dados:
{_bloco_artefatos}

Escreva o documento em Markdown. Seja específico e nunca invente colunas que não estão nos arquivos."""

        data_master_md = _call_ollama_text(prompt, model=MODELO_ANALISE, num_predict=3000)
        return {
            "data_master_md": data_master_md.strip() or "## Data Master\n\nGeração não retornou conteúdo.",
            "tem_dados": True,
        }
