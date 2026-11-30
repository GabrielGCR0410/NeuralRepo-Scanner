"""Helper de persistência de RepositorioAnalisado (Sprint 23).

Centraliza o mapeamento entre o dict de análise produzido pelos runners
(`data`) e os atributos do modelo SQLAlchemy `RepositorioAnalisado`.
Compartilhado por todos os 4 runners + chat enrichment.

Extraído de `backend/app.py` na Sprint 23 (Onda 4).
"""
from __future__ import annotations

import json


def _coerce_para_texto(field: str, v):
    """Converte `v` para um valor seguro de persistir numa coluna TEXT.

    Causa raiz (bug de produção): o LLM às vezes devolve `aplicabilidade` como
    LISTA de objetos (`[{'projeto':..,'razao':..}]`) e `cuidados` como lista de
    strings, em vez de texto. Como as colunas são TEXT, o SQLite recusa o bind
    (`type 'list' is not supported`) e a análise inteira falha — e, no lote, a
    sessão fica suja e derruba TODOS os repos seguintes. Aqui normalizamos:

    - str/None: inalterado;
    - números/bool: str();
    - campos `*_json` e `tags`: preservam o JSON (json.dumps);
    - demais (aplicabilidade, cuidados, ...): viram TEXTO LEGÍVEL.
    """
    if v is None or isinstance(v, str):
        return v
    if isinstance(v, bool) or isinstance(v, (int, float)):
        return str(v)
    if field.endswith("_json") or field == "tags":
        try:
            return json.dumps(v, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(v)
    if isinstance(v, list):
        partes = []
        for item in v:
            if isinstance(item, dict):
                partes.append("; ".join(f"{k}: {val}" for k, val in item.items()))
            else:
                partes.append(str(item))
        return " | ".join(p for p in partes if p)
    if isinstance(v, dict):
        return "; ".join(f"{k}: {val}" for k, val in v.items())
    return str(v)


# Lista canônica dos campos persistidos em RepositorioAnalisado a partir
# do dict de análise (data). Centralizar aqui evita a duplicação manual
# do bloco gigante de atribuições nos quatro runners (M4 da Sprint 21).
# Para cada (target_field, list_of_data_keys, preserve_if_empty):
#   - target_field: nome do atributo no modelo SQLAlchemy
#   - list_of_data_keys: chaves do dict de análise testadas em ordem (first-wins)
#   - preserve_if_empty: se True, mantém o valor existente quando o novo
#     vier vazio (para campos Reversa que podem ser regenerados parcialmente)
_REPO_FIELD_MAP: list[tuple[str, list[str], bool]] = [
    ("descricao", ["descricao_simplificada", "analise_tecnica", "resumo"], False),
    ("seguro", ["seguro"], False),
    ("nivel_risco", ["nivel_risco"], False),
    ("observacoes_seguranca", ["observacoes_seguranca"], False),
    ("aplicabilidade", ["aplicabilidade"], False),
    ("cuidados", ["cuidados_implementacao"], False),
    ("licenca_comercial", ["licenca_comercial"], False),
    ("vram_estimada", ["vram_estimada"], False),
    ("c4_mermaid_diagram", ["c4_mermaid_diagram"], True),
    ("erd_mermaid_diagram", ["erd_mermaid_diagram"], True),
    ("regras_negocio_json", ["regras_negocio_json"], True),
    ("reconstruction_plan_md", ["reconstruction_plan_md"], True),
    ("confidence_report_md", ["confidence_report_md"], True),
    ("sdd_spec_md", ["sdd_spec_md"], True),
    ("reversa_state_json", ["reversa_state_json"], True),
    ("domain_md", ["domain_md"], True),
    ("state_machines_md", ["state_machines_md"], True),
    ("permissions_md", ["permissions_md"], True),
    ("data_master_md", ["data_master_md"], True),
    ("design_system_md", ["design_system_md"], True),
    ("visor_md", ["visor_md"], True),
    ("openapi_md", ["openapi_md"], True),
    ("user_stories_md", ["user_stories_md"], True),
    ("reversa_doc_level", ["reversa_doc_level"], True),
    ("reversa_status", ["reversa_status"], True),
    ("reversa_artifacts_dir", ["reversa_artifacts_dir"], True),
    # Sprint 18
    ("url_pattern", ["url_pattern"], True),
    ("default_branch", ["default_branch"], True),
    ("focus_path", ["focus_path"], True),
    # Sprint 26 (Bloco 1)
    ("soul_md", ["soul_md"], True),
    # Sprint 29: telemetria do LLM usado na análise
    ("modelo_usado", ["modelo_usado"], True),
    ("provider_usado", ["provider_usado"], True),
    # Sprint 33.B: tags manuais — sempre preservadas (analise não as toca)
    ("tags", ["tags"], True),
    # Sprint 33.C: análise de licença
    ("licenca_info_json", ["licenca_info_json"], True),
]


# Artefatos Reversa que são DOCUMENTOS substanciais (markdown/mermaid/json
# grandes). Para estes, uma regeneração nunca deve REBAIXAR um documento já
# existente mais completo (pedido do usuário: "a documentação mais completa é
# que deve permanecer"). Comparamos por tamanho do conteúdo (proxy de
# completude). NÃO inclui metadados curtos (default_branch, reversa_status,
# reversa_artifacts_dir, url_pattern, tags...), que devem refletir o valor novo.
_REVERSA_DOC_FIELDS: frozenset[str] = frozenset({
    "c4_mermaid_diagram", "erd_mermaid_diagram", "regras_negocio_json",
    "reconstruction_plan_md", "confidence_report_md", "sdd_spec_md",
    "reversa_state_json", "domain_md", "state_machines_md", "permissions_md",
    "data_master_md", "design_system_md", "visor_md", "openapi_md",
    "user_stories_md", "soul_md",
})


# Campos que um veredito SÓ determinístico (LLM falhou, `deterministic_only`) pode
# escrever num registro existente — os demais preservam a análise anterior.
_CAMPOS_VEREDITO_SEGURANCA: frozenset[str] = frozenset({"seguro", "nivel_risco", "observacoes_seguranca"})


def _nome_pela_url(url) -> str:
    """Nome do repo/recurso derivado da URL (último segmento, sem `.git`).

    Fallback do `nome` (coluna NOT NULL): o LLM às vezes omite, renomeia ('nome')
    ou devolve null/vazio em 'repositorio' — num repo NOVO o commit quebrava com
    IntegrityError e a análise inteira virava 'Erro interno' (data-routers#10).
    """
    s = str(url or "").strip().replace("\\", "/").rstrip("/")
    if s.endswith(".git"):
        s = s[:-len(".git")]
    return s.rsplit("/", 1)[-1].strip() or "Repositório"


def normalizar_resultado_analise(resultado):
    """Garante que `resultado["data"]` seja um dict ANTES de os runners o usarem.

    `extract_json` devolve o JSON do modelo como veio: modelos pequenos às vezes
    respondem `[ {...} ]` (lista) ou texto, e o runner quebrava em `data.get(...)`
    com 'Erro interno' (app-core#13). Lista cujo 1º item é objeto é normalizada
    para esse objeto; qualquer outro formato vira um ERRO claro no próprio
    resultado (chave 'error'), tratado pelos ramos de erro já existentes.
    Resultados de erro (sem 'data') passam intactos. Retorna o próprio `resultado`.
    """
    if not isinstance(resultado, dict) or "error" in resultado or "data" not in resultado:
        return resultado
    data = resultado.get("data")
    if isinstance(data, list) and data and isinstance(data[0], dict):
        resultado["data"] = data[0]
    elif not isinstance(data, dict):
        resultado.pop("data", None)
        resultado["success"] = False
        resultado["error"] = (f"Resposta do LLM em formato inesperado: esperado um objeto JSON, "
                              f"veio {type(data).__name__}. Tente novamente ou use outro modelo.")
    return resultado


def _apply_repo_fields(target, data: dict, fonte: str | None = None) -> None:
    """Aplica os campos do dict `data` ao modelo `RepositorioAnalisado` (target).

    Funciona tanto para registros novos quanto para updates. Quando o campo
    tem flag `preserve_if_empty=True` e o valor novo é vazio/None, mantém o
    valor que já está no target (útil para artefatos Reversa que podem
    falhar parcialmente).

    Args:
        target: instância SQLAlchemy de RepositorioAnalisado (já no session)
        data: dict de análise produzido pelo runner
        fonte: "github" ou "huggingface" — se None, mantém o que estiver no target
    """
    # Veredito só determinístico (o LLM falhou; fail-closed em llm_analyzer): o
    # `data` traz apenas os campos de segurança. Num registro existente, os demais
    # campos (descrição, aplicabilidade, cuidados, nome...) NÃO são zerados.
    somente_seguranca = bool(data.get("deterministic_only"))

    # Nome — testa múltiplas chaves para compatibilidade com diferentes runners
    novo_nome = data.get("repositorio") or data.get("recurso") or data.get("name")
    if novo_nome and not isinstance(novo_nome, str):
        novo_nome = _coerce_para_texto("nome", novo_nome)  # lista/dict quebrava o bind
    if novo_nome and not (somente_seguranca and getattr(target, "nome", None)):
        target.nome = novo_nome
    if not getattr(target, "nome", None):
        # Registro NOVO sem nome utilizável do LLM: último segmento da URL.
        target.nome = _nome_pela_url(getattr(target, "url", None))

    if fonte:
        target.fonte = fonte

    for field, keys, preserve in _REPO_FIELD_MAP:
        if somente_seguranca and field not in _CAMPOS_VEREDITO_SEGURANCA and getattr(target, field, None):
            continue
        novo = None
        for k in keys:
            v = data.get(k)
            if v is not None and v != "":
                novo = v
                break
        if novo is None or novo == "":
            if preserve:
                # mantém o que está no target (não sobrescreve com vazio)
                if getattr(target, field, None) is None:
                    setattr(target, field, "")
                continue
            else:
                # Defaults sensatos para campos críticos
                if field == "seguro":
                    novo = "Indeterminado"
                elif field == "nivel_risco":
                    novo = "Desconhecido"
                else:
                    novo = ""
        novo_coerced = _coerce_para_texto(field, novo)
        # "Manter a documentação mais completa": para os artefatos Reversa
        # (documentos), uma regeneração NÃO sobrescreve um doc existente que seja
        # mais completo (mais longo). Evita perder qualidade quando o modelo
        # gerar um artefato mais pobre que o anterior (ex.: 3B no failover).
        if field in _REVERSA_DOC_FIELDS:
            atual = getattr(target, field, None)
            if (isinstance(atual, str) and atual.strip()
                    and len(atual.strip()) > len(str(novo_coerced).strip())):
                continue  # preserva o documento existente, mais completo
        setattr(target, field, novo_coerced)


# Campos de TEXTO do dict de análise (data) que o LLM pode devolver como
# lista/dict em vez de string. Normalizados na origem para não quebrar o bind
# SQLite nem o parsing de texto do radar.
_DATA_TEXT_KEYS: tuple[str, ...] = (
    "descricao_simplificada", "analise_tecnica", "resumo",
    "observacoes_seguranca", "aplicabilidade", "cuidados_implementacao",
)


def coerce_data_text_fields(data: dict) -> dict:
    """Normaliza in-place os campos de TEXTO do dict de análise do LLM.

    Defesa contra o modelo devolver `aplicabilidade` como lista de objetos e
    `cuidados_implementacao` como lista de strings: sem isto, o bind no SQLite
    quebra (`type 'list' is not supported`) e o radar (parsing de texto) também
    pode falhar. Mantém o texto legível para o frontend.
    """
    if not isinstance(data, dict):
        return data
    for k in _DATA_TEXT_KEYS:
        if k in data:
            data[k] = _coerce_para_texto(k, data[k])
    return data


def aplicar_doc_reversa(target, attr: str, novo, substituir: bool = False) -> None:
    """Seta um artefato Reversa (documento) com 'keep-most-complete': preserva o
    valor atual se for mais completo (mais longo) que `novo`; mantém o atual se
    `novo` vier vazio. Pedido do usuário: a documentação mais completa permanece,
    nunca é rebaixada por uma regeneração mais pobre (ex.: modelo 3B no failover).

    `substituir=True` (a FONTE mudou — outro commit/snapshot): o documento atual
    descreve um código que não existe mais, então o novo (não vazio) o substitui
    mesmo sendo mais curto. Novo vazio continua não apagando nada."""
    novo_coerced = _coerce_para_texto(attr, novo)
    if isinstance(novo_coerced, str):
        novo_str = novo_coerced
    else:
        novo_str = "" if novo_coerced is None else str(novo_coerced)
    atual = getattr(target, attr, None)
    if (not substituir and isinstance(atual, str) and atual.strip()
            and len(atual.strip()) > len(novo_str.strip())):
        return  # preserva o documento existente, mais completo
    if novo_str.strip():
        setattr(target, attr, novo_str)


# Mapa (atributo do modelo -> chave no rev_data do pipeline Reversa). As chaves do
# pipeline diferem dos nomes das colunas (c4_context->c4_mermaid_diagram, sdd_md->
# sdd_spec_md, erd->erd_mermaid_diagram).
_REV_DATA_DOC_MAP: list[tuple[str, str]] = [
    ("c4_mermaid_diagram", "c4_context"),
    ("erd_mermaid_diagram", "erd"),
    ("reconstruction_plan_md", "reconstruction_plan_md"),
    ("confidence_report_md", "confidence_report_md"),
    ("sdd_spec_md", "sdd_md"),
    ("domain_md", "domain_md"),
    ("state_machines_md", "state_machines_md"),
    ("permissions_md", "permissions_md"),
    ("data_master_md", "data_master_md"),
    ("design_system_md", "design_system_md"),
    ("visor_md", "visor_md"),
    ("openapi_md", "openapi_md"),
    ("user_stories_md", "user_stories_md"),
    ("soul_md", "soul_md"),
]


def aplicar_rev_data(target, rev_data: dict, doc_level: str) -> None:
    """Persiste o resultado do pipeline Reversa em RepositorioAnalisado.

    DOCUMENTOS recebem keep-most-complete (nunca rebaixam — `aplicar_doc_reversa`);
    metadados curtos (status, doc_level, artifacts_dir) refletem o valor novo.
    Compartilhado pelos runners batch e single (corrige o rebaixamento de docs).

    Exceção (Etapa 2, reversa-orch#0): quando o pipeline reporta `fonte_mudou`
    (o checkpoint/artefatos eram de OUTRO snapshot da fonte), os documentos novos
    SUBSTITUEM os antigos — senão o banco manteria a doc (mais longa) do código
    anterior, que é justamente o que a invalidação do checkpoint quer evitar.
    """
    substituir = bool(rev_data.get("fonte_mudou"))
    for attr, key in _REV_DATA_DOC_MAP:
        aplicar_doc_reversa(target, attr, rev_data.get(key, ""), substituir=substituir)
    regras = rev_data.get("regras_negocio")
    if regras:
        aplicar_doc_reversa(target, "regras_negocio_json", json.dumps(regras, ensure_ascii=False),
                            substituir=substituir)
    if rev_data.get("reversa_state_json"):
        target.reversa_state_json = rev_data.get("reversa_state_json")
    target.reversa_doc_level = rev_data.get("doc_level", doc_level)
    if rev_data.get("status"):
        target.reversa_status = rev_data.get("status")
    if rev_data.get("artifacts_dir"):
        target.reversa_artifacts_dir = rev_data.get("artifacts_dir")


# Aliases públicos (nomes sem underscore para uso por novos módulos)
REPO_FIELD_MAP = _REPO_FIELD_MAP
apply_repo_fields = _apply_repo_fields
