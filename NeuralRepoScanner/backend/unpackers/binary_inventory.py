"""Relatorio "Inventario de Binario" — funcao PURA (Sprint 3, Peca A).

Quando o `classifier` decide que uma pasta NAO e codigo-fonte (ELECTRON,
DOTNET, JAVA, PYTHON_FROZEN ou NATIVE), o pipeline normal da Reversa nao se
aplica: nao ha fonte para ler. Em vez de gerar um Blueprint pobre, montamos
um INVENTARIO determinístico a partir do que ja foi coletado pelo
`survey_local_directory` (binarios, configs, assets) e do `kind` ja decidido.

Contrato (espelha os outros unpackers — sem surpresas):
  - Funcao PURA: SEM I/O, SEM rede. So formata o `survey` (dict) + `kind`.
  - Determinismo total: mesma entrada -> mesmo Markdown.
  - Tolerante a campos ausentes: um `survey` incompleto nunca derruba a
    geracao (cada acesso e defensivo, com defaults vazios).

Secoes NOMEADAS do relatorio (titulos fixos, consumidos por testes/roteador):
  1. "Tipo Detectado"     — o `kind` + evidencias herdadas do survey.
  2. "Binarios"           — de `survey["binaries_detected"]`.
  3. "Configs e Assets"   — de `survey["configs"]` e `survey["assets"]`.
  4. "Desempacotamento"   — nota explicita: o unpack real de .NET/Java/Python
                            congelado fica para a v2 (aqui so se inventaria).

Notas registradas no relatorio (transparencia da coleta):
  - Degradacao: se a lib opcional `pefile` esta ausente, `version`/`signed` de
    binarios PE vem vazios — o relatorio avisa isso explicitamente. Com pefile
    presente, PE sem `version` so ganha nota de "sem recurso de versao".
  - `notable_strings` vem do HEAD de 64KB de cada binario (nao o arquivo
    inteiro) — limite de protecao contra binarios gigantes.
"""
from __future__ import annotations

from typing import Any

# Constante de transparencia: o surveyor le apenas os primeiros 64KB de cada
# binario para extrair strings notaveis (espelha local_surveyor._BINARY_SCAN_BYTES).
_HEAD_SCAN_LABEL = "64KB"


# ---------------------------------------------------------------------
# Helpers de leitura tolerante do survey (nunca levantam)
# ---------------------------------------------------------------------

def _kind_label(kind: Any) -> str:
    """Normaliza o `kind` para string curta (aceita Enum, str ou None)."""
    if kind is None:
        return "desconhecido"
    # ProgramKind herda de str -> str(kind) viraria 'ProgramKind.NATIVE'.
    valor = getattr(kind, "value", None)
    if isinstance(valor, str):
        return valor
    return str(kind)


def _binaries(survey: dict[str, Any]) -> list[dict[str, Any]]:
    bins = survey.get("binaries_detected")
    return [b for b in bins if isinstance(b, dict)] if isinstance(bins, list) else []


def _configs(survey: dict[str, Any]) -> list[dict[str, Any]]:
    cfgs = survey.get("configs")
    return [c for c in cfgs if isinstance(c, dict)] if isinstance(cfgs, list) else []


def _assets(survey: dict[str, Any]) -> dict[str, list[str]]:
    assets = survey.get("assets")
    if not isinstance(assets, dict):
        return {}
    saida: dict[str, list[str]] = {}
    for tipo, itens in assets.items():
        if isinstance(itens, list):
            saida[str(tipo)] = [str(i) for i in itens]
    return saida


def _pefile_disponivel() -> bool:
    """True se a lib opcional `pefile` esta disponivel no surveyor.

    Leitura de uma flag de modulo (atributo em memoria), NAO I/O nem rede —
    mantem a funcao pura. Tolerante a qualquer falha de import -> assume False
    (cenario air-gapped, o mais conservador para a nota de degradacao).
    """
    try:
        from backend import local_surveyor
        return bool(getattr(local_surveyor, "_HAS_PEFILE", False))
    except Exception:  # pragma: no cover - import defensivo
        return False


def _tem_pe_sem_metadados(bins: list[dict[str, Any]]) -> bool:
    """True se algum binario PE veio sem version (sem pefile OU sem VERSIONINFO)."""
    for b in bins:
        if b.get("is_pe") and not b.get("version"):
            return True
    return False


# ---------------------------------------------------------------------
# Renderizadores de cada secao (todos retornam blocos Markdown)
# ---------------------------------------------------------------------

def _secao_tipo_detectado(survey: dict[str, Any], kind: Any) -> str:
    """(1) "Tipo Detectado": o kind decidido + sinais herdados do survey."""
    label = _kind_label(kind)
    root = survey.get("root_path") or "(desconhecido)"
    project_type = survey.get("project_type") or "(n/d)"
    total = survey.get("binary_count")
    if not isinstance(total, int):
        total = len(_binaries(survey))

    linhas = [
        "## Tipo Detectado",
        "",
        f"- **Kind:** `{label}`",
        f"- **Raiz analisada:** `{root}`",
        f"- **project_type (survey):** `{project_type}`",
        f"- **Binários detectados:** {total}",
        "",
        "> Este alvo foi roteado para o Inventário de Binário porque o "
        "classificador determinístico não identificou código-fonte dominante.",
    ]
    return "\n".join(linhas)


def _secao_binarios(survey: dict[str, Any], pefile_ok: bool) -> str:
    """(2) "Binarios": tabela por binario com version/signed/notable_strings."""
    bins = _binaries(survey)
    linhas = ["## Binários", ""]

    if not bins:
        linhas.append("_Nenhum binário detectado no survey._")
        return "\n".join(linhas)

    for b in bins:
        nome = b.get("name") or b.get("path") or "(sem nome)"
        linhas.append(f"### {nome}")
        path = b.get("path")
        if path:
            linhas.append(f"- **Caminho:** `{path}`")
        size_human = b.get("size_human")
        if size_human:
            linhas.append(f"- **Tamanho:** {size_human}")
        elif isinstance(b.get("size"), int):
            linhas.append(f"- **Tamanho:** {b['size']} bytes")

        # version: vazio quando pefile ausente OU binario nao-PE/sem recurso.
        version = b.get("version")
        linhas.append(f"- **Versão:** {version if version else '_(vazio)_'}")

        # signed: idem version — depende de pefile para PE.
        signed = b.get("signed")
        if signed is None:
            signed_txt = "_(vazio)_"
        else:
            signed_txt = "sim" if signed else "não"
        linhas.append(f"- **Assinado:** {signed_txt}")

        # notable_strings (head de 64KB) quando houver.
        notable = b.get("notable_strings")
        if isinstance(notable, list) and notable:
            linhas.append(
                f"- **Strings notáveis (head de {_HEAD_SCAN_LABEL}):**"
            )
            for s in notable:
                linhas.append(f"  - `{s}`")
        linhas.append("")

    # NOTA sobre origem das strings (transparencia da coleta).
    linhas.append(
        f"> **Nota:** `notable_strings` vem apenas do HEAD de {_HEAD_SCAN_LABEL} "
        "de cada binário (não o arquivo inteiro) — proteção contra binários "
        "gigantes."
    )

    # NOTA de degradacao SO quando pefile esta de fato ausente (version/signed
    # vazios). Com pefile presente, PE sem version e caracteristica do PROPRIO
    # binario (sem recurso VERSIONINFO — comum em DLLs/.pyd), nao do ambiente
    # (unpackers-core#15): a nota diz isso, sem alegar lib indisponivel.
    if not pefile_ok:
        linhas.append("")
        linhas.append(
            "> **Degradação:** a lib opcional `pefile` está indisponível neste "
            "ambiente (air-gapped) — `version` e `signed` de binários PE ficam "
            "vazios; o tipo PE foi confirmado apenas pelo header MZ/PE."
        )
    elif _tem_pe_sem_metadados(bins):
        linhas.append("")
        linhas.append(
            "> **Nota:** binário(s) PE sem recurso de versão (VERSIONINFO) "
            "legível — `version` fica vazio para eles. É característica do "
            "próprio binário (muitas DLLs/.pyd não têm), não degradação do "
            "ambiente: a lib `pefile` está disponível."
        )
    return "\n".join(linhas)


def _secao_configs_e_assets(survey: dict[str, Any]) -> str:
    """(3) "Configs e Assets": arquivos de configuracao e assets do survey."""
    linhas = ["## Configs e Assets", ""]

    cfgs = _configs(survey)
    linhas.append("### Configs")
    if cfgs:
        for c in cfgs:
            path = c.get("path") or "(sem path)"
            tipo = c.get("type") or "?"
            linhas.append(f"- `{path}` ({tipo})")
    else:
        linhas.append("_Nenhuma configuração detectada._")
    linhas.append("")

    assets = _assets(survey)
    linhas.append("### Assets")
    # Soma so os tipos com conteudo, em ordem estavel (determinismo).
    algum_asset = False
    for tipo in sorted(assets.keys()):
        itens = assets[tipo]
        if not itens:
            continue
        algum_asset = True
        linhas.append(f"- **{tipo}** ({len(itens)}):")
        for item in itens:
            linhas.append(f"  - `{item}`")
    if not algum_asset:
        linhas.append("_Nenhum asset detectado._")
    return "\n".join(linhas)


def _secao_desempacotamento() -> str:
    """(4) "Desempacotamento": nota explicita de escopo (v2)."""
    return "\n".join([
        "## Desempacotamento",
        "",
        "Nesta versão o alvo binário é apenas **inventariado** (metadados, "
        "configs e assets). O desempacotamento real do bytecode/recursos de "
        "**.NET**, **Java** (`.jar`) e **Python congelado** (PyInstaller/"
        "cx_Freeze) **fica para a v2**.",
        "",
        "> **Nota (v2):** descompilação/extração de runtimes gerenciados "
        "(.NET/Java/Python congelado) será adicionada futuramente; por ora, "
        "apenas o inventário determinístico acima está disponível.",
    ])


# ---------------------------------------------------------------------
# API publica
# ---------------------------------------------------------------------

def build_binary_inventory(survey: dict[str, Any], kind: Any) -> str:
    """Monta o Markdown "Inventario de Binario" a partir do survey + kind.

    Funcao PURA: SEM I/O e SEM rede. Apenas le o dict `survey` (produzido por
    `survey_local_directory`) e o `kind` (de `classify_program_kind`) e devolve
    o relatorio em Markdown. Tolerante a `survey` incompleto.

    Args:
        survey: dict de `survey_local_directory` (pode estar incompleto).
        kind: `ProgramKind` (ou string equivalente) ja decidido pelo classifier.

    Returns:
        String Markdown com 4 secoes nomeadas: "Tipo Detectado", "Binarios",
        "Configs e Assets" e "Desempacotamento" (+ notas de degradacao e v2).
    """
    if not isinstance(survey, dict):
        survey = {}

    pefile_ok = _pefile_disponivel()

    partes = [
        f"# Inventário de Binário — {_kind_label(kind)}",
        "",
        _secao_tipo_detectado(survey, kind),
        "",
        _secao_binarios(survey, pefile_ok),
        "",
        _secao_configs_e_assets(survey),
        "",
        _secao_desempacotamento(),
        "",
    ]
    return "\n".join(partes)
