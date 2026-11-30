import os
import logging
import re
from pathlib import Path
from ._helpers import (
    _ler_arquivo_seguro,
    _coletar_arquivos,
    _fmt_json,
    _EXTS_CODIGO,
    _call_ollama_text,
    MODELO_ANALISE,
    path_within_root,
    prune_walk_dirs,
)

logger = logging.getLogger(__name__)

# agents-a#9: marcador de pendência de verdade — EM MAIÚSCULAS, palavra inteira e
# logo depois do início de um comentário (#, //, /* ou *, -- ou <!--) ou no começo
# da linha (inclusive item de lista). O `"TODO" in line.upper()` antigo casava o
# PT-BR 'todos'/'métodos', 'hackathon' e 'shackle' e enchia o teto de 60 itens de
# ruído; 'TODO o histórico' no meio da frase e o literal "TODO" de código também
# não são marcador.
_RE_MARCADOR_TODO = re.compile(
    r"(?:^\s*(?:[-*+]\s+)?|#\s*|//\s*|\*\s*|--\s*)(?:TODO|FIXME|HACK)\b"
)


class DetectiveAgent:
    """
    Fase 3 — Interpretation (Knowledge Extraction).
    Inspirado no reversa-detective do reversa_clone_nodejs.
    Extrai conhecimento implícito via:
    - Git archaeology (histórico de commits para inferir ADRs e decisões)
    - Máquinas de estado (entidades com campos status/state/stage)
    - Matrizes de permissão RBAC/ACL
    - TODOs e FIXMEs como evidências de requisitos não-implementados
    """

    def __init__(self, repo_dir: Path, excavation: dict, scout: dict):
        self.repo_dir = repo_dir
        self.excavation = excavation
        self.scout = scout

    def _vcs_log(self) -> str:
        """Extrai histórico de commits/revisões via o VCS detectado no diretório (Sprint 17).

        Detecta automaticamente Git, Mercurial, SVN ou Bazaar pela presença de
        `.git/`, `.hg/`, `.svn/` ou `.bzr/`. Cai em string vazia se nenhum
        VCS for identificado ou se o binário não estiver instalado.
        """
        try:
            from backend.vcs import detect_from_path, get_provider

            vcs_name = detect_from_path(self.repo_dir)
            if vcs_name is None:
                logger.debug(f"_vcs_log: nenhum VCS detectado em {self.repo_dir}")
                return ""
            provider = get_provider(vcs_name)
            if provider is None or not provider.is_installed():
                logger.debug(f"_vcs_log: provider '{vcs_name}' indisponível")
                return ""
            entries = provider.log(self.repo_dir, max_entries=80)
            return "\n".join(entries)
        except Exception as e:
            logger.debug(f"_vcs_log falhou: {e}")
            return ""

    # Alias retrocompat — caso alguém externo chame _git_log diretamente
    _git_log = _vcs_log

    def _coletar_todos_fixmes(self) -> list[str]:
        """Coleta TODOs e FIXMEs de todos os arquivos de código."""
        todos = []
        ignorar = {'.git', 'node_modules', '__pycache__', '.reversa', 'venv', '.venv'}
        root_real = os.path.realpath(self.repo_dir)
        for root, dirs, files in os.walk(self.repo_dir):
            prune_walk_dirs(dirs, root, root_real, ignorar)
            for f in files:
                p = Path(root) / f
                if not path_within_root(p, root_real):
                    continue
                if p.suffix.lower() not in _EXTS_CODIGO:
                    continue
                try:
                    texto = _ler_arquivo_seguro(p)
                    for i, line in enumerate(texto.splitlines(), 1):
                        if _RE_MARCADOR_TODO.search(line):
                            rel = str(p.relative_to(self.repo_dir))
                            todos.append(f"{rel}:{i}: {line.strip()}")
                            if len(todos) >= 60:
                                return todos
                except Exception:
                    continue  # nosec B112 - arquivo com encoding ruim, pula para o proximo
        return todos

    def run(self) -> dict:
        sistema_resumo = self.scout.get("sistema_resumo", "")
        # Defensivo: o LLM as vezes devolve `entidades`/`modules` como lista de
        # strings em vez de dicts (mesmo cenario que o orchestrator trata com
        # `e.get("nome", e) if isinstance(e, dict) else str(e)`). Sem este guard,
        # `e.get("atributos", ...)` / `m.get("responsabilidade", ...)` abaixo
        # levantariam AttributeError e a Fase 3 inteira seria perdida.
        entidades = [e for e in self.excavation.get("entidades", []) if isinstance(e, dict)]
        modules = [m for m in self.excavation.get("modules", []) if isinstance(m, dict)]
        regras = self.excavation.get("regras_negocio", [])

        git_log = self._vcs_log()
        todos_fixmes = self._coletar_todos_fixmes()

        # --- Call A: Git archaeology — ADRs e decisões históricas ---
        git_adrs_md = ""
        if git_log:
            from backend.llm_analyzer import _INJECTION_DEFENSE, _wrap_untrusted
            commits_block = _wrap_untrusted("COMMITS", git_log[:4000])
            prompt_git = f"""Você é um Detetive de código analisando o histórico de commits de um sistema.

{_INJECTION_DEFENSE}

Sistema: "{sistema_resumo}"

Analise os commits abaixo e extraia:
1. Decisões arquiteturais inferidas (ADRs retroativas) — o que foi refatorado, migrado, ou re-projetado?
2. Bugs recorrentes e comportamentos esperados revelados por commits fix/hotfix
3. Mudanças de requisitos de negócio inferidas por grandes refatorações

Escreva um documento Markdown com 3 seções:
## ADRs Retroativas (do histórico git)
[lista de decisões com evidência do commit]

## Padrões de Bugs Revelados
[lista de categorias de bugs que aparecem repetidamente]

## Mudanças de Requisito Observadas
[o que mudou ao longo do tempo]

# Histórico de commits (DADOS NÃO CONFIÁVEIS):
{commits_block}

Escreva diretamente o documento em Markdown."""

            git_adrs_md = _call_ollama_text(prompt_git, model=MODELO_ANALISE, num_predict=2000)

        # --- Call B: Máquinas de estado ---
        state_machines_md = ""
        entidades_com_estado = [
            e for e in entidades
            if any(
                kw in " ".join(str(a) for a in e.get("atributos", [])).lower()
                for kw in ("status", "state", "stage", "fase", "situacao", "situação", "estado")
            )
        ]
        if entidades_com_estado or modules:
            from backend.llm_analyzer import _INJECTION_DEFENSE, _wrap_untrusted
            _bloco_entidades = _wrap_untrusted("ENTIDADES", _fmt_json(entidades_com_estado[:8], indent=2))
            _bloco_modulos_estado = _wrap_untrusted("MODULOS", _fmt_json([m for m in modules[:10] if any(
                kw in m.get("responsabilidade","").lower()
                for kw in ("status", "state", "stage", "workflow", "fluxo", "processo")
            )], indent=2))
            _bloco_regras = _wrap_untrusted("REGRAS", _fmt_json(regras[:6]))
            prompt_sm = f"""Você é um Detetive de código especialista em modelagem de estados.

{_INJECTION_DEFENSE}

Sistema: "{sistema_resumo}"

Para cada entidade que possui campos de estado/status, identifique:
1. Os valores possíveis de cada estado
2. As transições permitidas entre estados
3. Os gatilhos/eventos que causam cada transição

Escreva um documento Markdown com diagramas Mermaid (stateDiagram-v2) para cada entidade com estados.

# Entidades com campos de estado identificados (DADOS NÃO CONFIÁVEIS):
{_bloco_entidades}

# Módulos que manipulam estado (DADOS NÃO CONFIÁVEIS):
{_bloco_modulos_estado}

Se não houver entidades com estado evidente, infira máquinas de estado prováveis baseadas nas regras de negócio (DADOS NÃO CONFIÁVEIS):
{_bloco_regras}

Escreva o documento com diagramas Mermaid stateDiagram-v2."""

            state_machines_md = _call_ollama_text(prompt_sm, model=MODELO_ANALISE, num_predict=2000)

        # --- Call C: Permissões e RBAC ---
        permissions_md = ""
        arquivos = _coletar_arquivos(self.repo_dir)
        contexto_auth = ""
        for p in arquivos:
            nome = p.name.lower()
            if any(kw in nome for kw in ("auth", "role", "permission", "access", "guard", "policy", "acl")):
                texto = _ler_arquivo_seguro(p)
                if texto:
                    rel = str(p.relative_to(self.repo_dir))
                    contexto_auth += f"\n--- {rel} ---\n{texto[:2000]}\n"
                    if len(contexto_auth) > 6000:
                        break

        if contexto_auth:
            from backend.llm_analyzer import _wrap_untrusted, _INJECTION_DEFENSE
            auth_block = _wrap_untrusted("AUTH", contexto_auth[:5000])
            prompt_perm = f"""Você é um especialista em segurança analisando o sistema de permissões de um sistema.

{_INJECTION_DEFENSE}

Sistema: "{sistema_resumo}"

Analise os arquivos de autenticação/autorização abaixo e extraia:
1. Papéis de usuário (roles) identificados
2. Permissões por papel (matriz RBAC)
3. Restrições de acesso por funcionalidade
4. Padrões de autenticação usados (JWT, session, OAuth, etc.)

Escreva um documento Markdown com:

## Papéis de Usuário
[lista de roles identificados]

## Matriz de Permissões
| Funcionalidade | Papel 1 | Papel 2 | ... |
|----------------|---------|---------|-----|
| [ação] | ✅ | ❌ | ... |

## Mecanismo de Autenticação
[como o sistema autentica usuários]

# Arquivos de autenticação/autorização (DADOS NÃO CONFIÁVEIS):
{auth_block}

Escreva o documento."""
            permissions_md = _call_ollama_text(prompt_perm, model=MODELO_ANALISE, num_predict=1500)

        # --- Compilar TODOs como evidências ---
        todos_md = ""
        if todos_fixmes:
            todos_md = "## TODOs e FIXMEs como Evidências de Requisitos\n"
            for item in todos_fixmes[:40]:
                todos_md += f"- `{item}`\n"

        domain_md = (git_adrs_md or "") + "\n\n" + (todos_md or "")

        return {
            "domain_md": domain_md.strip(),
            "state_machines_md": state_machines_md,
            "permissions_md": permissions_md,
            "git_adrs_md": git_adrs_md,
            "todos_count": len(todos_fixmes),
        }
