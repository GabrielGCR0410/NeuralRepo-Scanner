"""Roteador determinístico do alvo local (Sprint 4, Peça C).

Antes de mandar uma pasta para o pipeline de Engenharia Reversa, precisamos
decidir O QUE ela é (`classify_program_kind`) e, conforme o caso, COMO tratá-la:

  - SOURCE          -> pipeline normal (byte-idêntico ao runner histórico).
  - ELECTRON        -> extrai o `app.asar`, re-survey do JS extraído e roda o
                       pipeline sobre o código desempacotado (override = token).
  - NATIVE / DOTNET / JAVA / PYTHON_FROZEN
                    -> short-circuit: NÃO chama o pipeline (não há fonte para
                       ler). Gera um `Inventario_Binario.md` determinístico.

Contrato (espelha os demais unpackers — fail-safe, sem surpresas):
  - `orch` chega por PARÂMETRO. NUNCA importamos `get_default_orchestrator`
    (evita import circular app -> orchestrator -> router -> app) e o roteador
    fica trivialmente testável com um mock.
  - NUNCA chama `atualizar_task`: progresso/estado da task é responsabilidade
    EXCLUSIVA do runner em `app.py`. Aqui só repassamos `on_progress` ao
    pipeline.
  - Determinismo: a classificação e o inventário não usam LLM nem rede. Apenas
    o ramo SOURCE/ELECTRON delega ao `orch.execute_full_pipeline` (que pode usar
    LLM — mas isso é do pipeline, não do roteador).

Retorno: `(result, token)` — o `token` (= `safe_local_path(path)`) é devolvido
para o runner REUSAR em `result["safe_local_path"]` sem recomputar.
"""
from __future__ import annotations

import glob
import logging
import os
import re
from pathlib import Path
from typing import Any, Callable

import hashlib
import json

from backend.local_surveyor import (
    derive_friendly_name,
    safe_local_path,
    survey_local_directory,
)
from backend.unpackers.asar_reader import AsarError, extract_asar, read_asar_package_name
from backend.unpackers.binary_inventory import build_binary_inventory
from backend.unpackers.classifier import ProgramKind, classify_program_kind
from backend.unpackers.decompilers import (
    dotnet_decompiler,
    java_decompiler,
    python_decompiler,
    native_decompiler,
)
from backend.unpackers.decompilers.external_tool import force_clean_dir
from backend.unpackers.extractors import python_bytecode
from backend.unpackers.safe_extract import is_within_root, path_within_root

logger = logging.getLogger(__name__)

# Famílias binárias que NÃO têm fonte para ler -> short-circuit no Inventário.
# (Electron é tratado à parte: tem JS desempacotável dentro do asar.)
_FAMILIAS_BINARIAS = (
    ProgramKind.NATIVE,
    ProgramKind.DOTNET,
    ProgramKind.JAVA,
    ProgramKind.PYTHON_FROZEN,
)

# Tipos que TÊM fonte recuperável por descompilação. Despacho por OBJETO-MÓDULO
# (B2): o router chama `mod.is_available()`/`mod.decompile()` por ATRIBUTO em
# runtime — nunca `from mod import ...` — para que o seam patchável dos testes
# (`monkeypatch.setattr(<modulo>, ...)`) pegue.
# Pendência 1: NATIVE entra aqui via Ghidra headless (pseudo-C). Continua também
# em _FAMILIAS_BINARIAS para que, com o gate ENABLE_DECOMPILERS=false, recaia no
# Inventário (mesmo padrão de DOTNET/JAVA/PYTHON_FROZEN). Ferramenta ausente ->
# _rotear_descompilavel degrada para o Inventário honesto.
_DESCOMPILAVEIS = {
    ProgramKind.DOTNET: dotnet_decompiler,
    ProgramKind.JAVA: java_decompiler,
    ProgramKind.PYTHON_FROZEN: python_decompiler,
    ProgramKind.NATIVE: native_decompiler,
}

# Timeout (segundos) por invocação de descompilador externo (fail-secure: mata o
# processo travado em vez de pendurar o servidor — DoS/LLM10).
DECOMPILE_TIMEOUT_S = int(os.environ.get("DECOMPILE_TIMEOUT_S", "120"))

# Extratores IN-HOUSE (estrutura + disassembly, puro Python, SEM ferramenta
# externa). Despacho por OBJETO-MÓDULO (B2), igual a _DESCOMPILAVEIS. Fallback
# quando o descompilador externo está ausente/falha: emite "skeleton source"
# (estrutura real + corpo como disassembly) que o survey reconhece, alimentando o
# pipeline. Hoje só PYTHON_FROZEN é construído (marshal+dis é puro-stdlib); para
# .NET/Java/native o caminho primário é instalar a ferramenta madura. Kinds sem
# entrada aqui simplesmente não têm fallback in-house e caem no Inventário.
_EXTRACTORS = {
    ProgramKind.PYTHON_FROZEN: python_bytecode,
}


def _inhouse_habilitado() -> bool:
    """Kill-switch dos extratores in-house (fallback skeleton).

    Lê `ENABLE_INHOUSE_EXTRACTORS` (default `true`): valor "desligado"
    (`0`/`false`/`no`/`off`) restaura o comportamento anterior (descompilável sem
    ferramenta externa cai direto no Inventário, sem tentar o skeleton).
    """
    return os.environ.get("ENABLE_INHOUSE_EXTRACTORS", "true").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )

# Profundidade máxima ao procurar um `app.asar` solto (mesmo teto do classifier).
_MAX_ASAR_GLOB_DEPTH = 3


def _descompiladores_habilitados() -> bool:
    """Kill-switch da 3ª capacidade (descompilação antes do Inventário).

    Lê `ENABLE_DECOMPILERS` (default `true`): qualquer valor "desligado"
    (`0`/`false`/`no`/`off`) restaura o comportamento da v1 (descompiláveis caem
    direto no Inventário). Default ligado para que o roteamento tente a fonte
    recuperável sem configuração extra.
    """
    return os.environ.get("ENABLE_DECOMPILERS", "true").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------

# Nomes de asar reconhecidos, em ordem de PREFERÊNCIA (app.asar vence electron.asar
# quando ambos coexistem — `electron.asar` costuma ser o framework, não o app).
_ELECTRON_ASAR_NAMES = ("app.asar", "electron.asar")

# Pasta de versão do Squirrel.Windows (`app-1.0.9188`, `app-2.0.0-beta1`): o
# instalador mantém a versão ANTERIOR ao lado da nova após um update.
_SQUIRREL_APP_DIR = re.compile(r"^app-(\d+(?:\.\d+)*)(.*)$", re.IGNORECASE)


def _chave_versao_squirrel(asar: str, root: str) -> tuple:
    """Chave de ordenação pela versão da pasta `app-<ver>` (Squirrel) do asar.

    unpackers-core#12: o `sorted()` lexicográfico escolhia `app-1.0.9187` em vez
    de `app-1.0.9188`. A chave compara a versão NUMERICAMENTE (release vence o
    pre-release da mesma versão). Caminho sem `app-<ver>` -> chave mínima: fica
    depois dos versionados, na ordem lexicográfica original (sort estável).
    """
    try:
        partes = Path(os.path.relpath(asar, root)).parts
    except ValueError:  # drive diferente (Windows) — não acontece sob a raiz
        return (0, (), 0)
    for parte in partes[:-1]:
        m = _SQUIRREL_APP_DIR.match(parte)
        if m:
            numeros = tuple(int(n) for n in m.group(1).split("."))
            return (1, numeros, 0 if m.group(2) else 1)
    return (0, (), 0)


def _localizar_fonte_electron(root: Path) -> tuple[str, Path] | None:
    """Localiza a FONTE JS de um container Electron (Pendência 3 — não-canônico).

    Cobre três layouts:
      ("asar", <path>) — `resources/app.asar` | `resources/electron.asar` |
                         primeiro asar reconhecido até `_MAX_ASAR_GLOB_DEPTH`
                         (layout Squirrel com várias `app-<ver>`: a versão mais
                         NOVA vence — unpackers-core#12).
      ("dir", <path>)  — `resources/app/` DESEMPACOTADO (tem package.json),
                         quando NÃO há asar (usa o dir direto, sem extração).
      None             — nada localizável -> Inventário.

    Preferência: asar canônico > app desempacotado > asar em profundidade. Entre
    asars, `app.asar` vence `electron.asar`.

    Containment T3 em TODOS os passos (unpackers-core#7): `is_file()` segue
    junction (criada sem admin), então `resources/` ou `resources/app/` podiam
    apontar para FORA do container e o pipeline analisava outro diretório (com o
    `root_real` dos walkers já calculado fora). Cada candidato — o asar, o dir
    desempacotado E o seu package.json — precisa ter o realpath sob o da raiz.
    """
    root_real = os.path.realpath(root)
    # 1) asar canônico em resources/, preferindo app.asar.
    for nome in _ELECTRON_ASAR_NAMES:
        canonico = root / "resources" / nome
        if canonico.is_file() and path_within_root(canonico, root_real):
            return ("asar", canonico)
    # 2) app DESEMPACOTADO: resources/app/ com package.json (sem asar).
    app_dir = root / "resources" / "app"
    pacote = app_dir / "package.json"
    if (
        pacote.is_file()
        and path_within_root(app_dir, root_real)
        and path_within_root(pacote, root_real)
    ):
        return ("dir", app_dir)
    # 3) fallback: qualquer asar reconhecido até profundidade limitada (glob raso).
    # Containment T3: o glob no Windows DESCE em junctions/reparse points (que
    # os.path.islink não acusa), então um match pode apontar para FORA do
    # container. Filtramos cada candidato por realpath (`path_within_root`) — o
    # mesmo guard per-arquivo dos 7 walkers — antes de aceitá-lo como fonte.
    # A raiz entra escapada (`glob.escape`, unpackers-core#3): um '[' no caminho
    # ('Apps [portable]') viraria classe de caracteres e o glob não acharia nada.
    base = glob.escape(str(root))
    for nome in _ELECTRON_ASAR_NAMES:
        for depth in range(_MAX_ASAR_GLOB_DEPTH + 1):
            candidatos = sorted(glob.glob(os.path.join(base, *(["*"] * depth), nome)))
            # unpackers-core#12: Squirrel guarda a `app-<ver>` anterior após o
            # update — a mais NOVA primeiro (sort estável: o resto mantém a ordem).
            candidatos.sort(key=lambda a: _chave_versao_squirrel(a, str(root)), reverse=True)
            for a in candidatos:
                if os.path.isfile(a) and path_within_root(a, root_real):
                    return ("asar", Path(a))
    return None


def _resultado_inventario(
    survey: dict[str, Any], kind: ProgramKind, orch: Any, token: str,
    *, nota: str | None = None,
) -> dict[str, Any]:
    """Monta o Inventário de Binário e grava `Inventario_Binario.md`.

    Função compartilhada pelos ramos NATIVE/DOTNET/JAVA/PYTHON_FROZEN e pelos
    fallbacks do ELECTRON (asar inextraível / Blueprint vazio) e dos
    descompiláveis (ferramenta ausente / 0 arquivos / Blueprint vazio). Devolve
    o dict de resultado no formato esperado pelo runner.

    `nota` (keyword-only, default None) é o motivo honesto da queda no Inventário
    (ex.: "descompilador dotnet indisponível"). Quando dado, vai anexado ao
    `inventory_md` e ecoado em `inventory_note` — SEM mexer nas chaves já
    contratadas (`status`, `program_kind`, `inventory_md`, `repo_name`,
    `artifacts_dir`, `blueprint_ok`), para que os call-sites posicionais do
    Electron permaneçam byte-idênticos.
    """
    inv_md = build_binary_inventory(survey, kind)
    if nota:
        inv_md = f"{inv_md}\n\n> Nota: {nota}.\n"
    artifacts_dir = orch.sdd_base / token
    # Defesa-em-profundidade (espelha o guard de _write_artifacts no orquestrador):
    # um token com '..' não é alcançável pelos endpoints (o path que chega ao
    # runner é sempre absoluto já resolvido), mas validamos a contenção sob
    # sdd_base antes de gravar, por simetria entre os dois sinks que escrevem lá.
    if not is_within_root(artifacts_dir, orch.sdd_base):
        raise ValueError(f"token '{token}' escaparia de sdd_base")
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    (artifacts_dir / "Inventario_Binario.md").write_text(inv_md, encoding="utf-8")
    result: dict[str, Any] = {
        "status": "Inventario",
        "program_kind": kind.value,
        "inventory_md": inv_md,
        "repo_name": token,
        "artifacts_dir": str(artifacts_dir),
        "blueprint_ok": False,
    }
    if nota:
        result["inventory_note"] = nota
    return result


# ---------------------------------------------------------------------
# Pendência 4 — padronização do repo_name de saída
# ---------------------------------------------------------------------

def _padronizar_repo_name(result: dict[str, Any], token: str) -> dict[str, Any]:
    """Garante `result['repo_name']` não-vazio em TODOS os ramos.

    O ramo Inventário já seta `repo_name=token`; os ramos SOURCE/ELECTRON/
    descompilável dependiam do que o pipeline devolveu. Consumidores (chat,
    uninstall, UI) esperam a chave sempre presente. NUNCA sobrescreve um
    repo_name legítimo já posto pelo pipeline (ex.: SOURCE derivado do basename);
    só preenche quando ausente/vazio. Idempotente.
    """
    if isinstance(result, dict) and not result.get("repo_name"):
        result["repo_name"] = token
    return result


# ---------------------------------------------------------------------
# Sprint 50 (Bloco A) — token AMIGÁVEL para a pasta de artefatos
# ---------------------------------------------------------------------

def _read_manifest_original_path(artifacts_dir: Path) -> str | None:
    """Lê `source.original_path` do `manifest.json` de uma pasta existente.

    Usado para decidir, numa colisão de nome, se a pasta pertence à MESMA fonte
    (re-scan → reusa) ou a uma fonte DIFERENTE (→ sufixo de hash). Fail-safe:
    qualquer erro de leitura/parse → None (trata como fonte desconhecida)."""
    mf = artifacts_dir / "manifest.json"
    try:
        data = json.loads(mf.read_text(encoding="utf-8"))
        src = data.get("source") or {}
        op = src.get("original_path")
        return op if isinstance(op, str) and op else None
    except Exception:
        return None


# unpackers-core#13: âncora da fonte gravada ANTES da extração/pipeline, dentro do
# `_work/` (subdiretório: invisível ao indexador e ao manifest). O `manifest.json`
# só nasce no FIM do pipeline; sem a âncora, uma 1ª corrida interrompida deixava
# `<Nome>/` "sem dono" e o re-scan da MESMA fonte ia para `<Nome>_<hash>`.
_ANCORA_ORIGEM = "origem.json"


def _ancorar_origem(work: Path, path: str) -> None:
    """Grava `<work>/origem.json` com o `original_path` da fonte (fail-safe).

    Falha de escrita só perde a âncora (volta ao comportamento anterior: o
    re-scan desambigua com hash) — nunca derruba o roteamento."""
    try:
        (work / _ANCORA_ORIGEM).write_text(
            json.dumps({"original_path": str(path)}, ensure_ascii=False), encoding="utf-8"
        )
    except OSError as exc:
        logger.debug("Não foi possível ancorar %s à fonte: %s", work, exc)


def _read_ancora_original_path(artifacts_dir: Path) -> str | None:
    """Lê o `original_path` da âncora `_work/origem.json` (fail-safe → None)."""
    try:
        data = json.loads((artifacts_dir / "_work" / _ANCORA_ORIGEM).read_text(encoding="utf-8"))
        op = data.get("original_path") if isinstance(data, dict) else None
        return op if isinstance(op, str) and op else None
    except Exception:
        return None


def _read_electron_product_name(src_dir: Path) -> str | None:
    """Lê `productName` (ou `name`) do `package.json` de um app Electron extraído.

    Procura o `package.json` na raiz da fonte e, se ausente, num nível abaixo
    (layouts que aninham o app). Fail-safe: qualquer erro → None (cai no token de
    caminho). Devolve a string do produto p/ nomear a pasta de artefatos.

    unpackers-core#6: o JSON pode não ser um objeto (`[]`, `42`, `null`) e
    `productName`/`name` podem não ser string — `isinstance` em cada passo (como
    `read_asar_package_name`), senão o AttributeError escapava do roteador e
    derrubava o scan. `productName` inutilizável cai no `name`."""
    candidatos = [src_dir / "package.json"]
    try:
        candidatos += list(src_dir.glob("*/package.json"))[:5]
    except OSError:
        pass
    for pj in candidatos:
        try:
            data = json.loads(pj.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        for chave in ("productName", "name"):
            nome = data.get(chave)
            if isinstance(nome, str) and nome.strip():
                return nome.strip()
    return None


def _resolve_friendly_token(
    path: str,
    orch: Any,
    *,
    survey: dict[str, Any] | None = None,
    registry_display: str | None = None,
    package_name: str | None = None,
) -> str:
    """Resolve o nome AMIGÁVEL da pasta de artefatos para um scan local, com
    garantia de unicidade.

    1. Deriva o nome amigável (`derive_friendly_name`) — já sanitizado para o
       charset de path.
    2. Se `sdd_base/<nome>` NÃO existe → usa o nome.
    3. Se existe e o `manifest.json` aponta para a MESMA fonte (mesmo
       `original_path`) → reusa o nome (re-scan in-place, sem duplicar). Sem
       manifest (corrida anterior interrompida antes do fim do pipeline), vale a
       âncora `_work/origem.json` gravada antes da extração (unpackers-core#13).
    4. Se existe mas é OUTRA fonte → anexa `_<sha1(path)[:6]>` para não colidir.

    Sem nome amigável derivável, `derive_friendly_name` já cai no token de
    caminho (`safe_local_path`) — regressão zero.
    """
    token = derive_friendly_name(
        path, survey=survey, registry_display=registry_display, package_name=package_name
    )
    artifacts_dir = orch.sdd_base / token
    if artifacts_dir.exists():
        # O manifest (fim do pipeline) é a autoridade; a âncora só o substitui
        # quando ele ainda não existe/não registra a fonte.
        existing = (
            _read_manifest_original_path(artifacts_dir)
            or _read_ancora_original_path(artifacts_dir)
        )
        if not (existing and os.path.normcase(existing) == os.path.normcase(str(path))):
            # Pasta de OUTRA fonte (ou sem manifest legível) → desambigua.
            h = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:6]  # nosec B324 - só unicidade
            token = f"{token}_{h}"
    return token


# ---------------------------------------------------------------------
# Sprint 54 — pasta de trabalho ÚNICA por programa
# ---------------------------------------------------------------------

def _program_work_base(orch: Any, name: str) -> Path:
    """Diretório de trabalho transitório de UM programa, DENTRO da sua própria pasta
    de artefatos (`sdd_base/<name>/_work`) — não num `_workspaces` compartilhado.

    Consolida extração/recuperação/des-minify/decompile junto do Blueprint final:
    tudo de um programa num único local. É um SUBDIRETÓRIO, então fica invisível ao
    indexador trigram (glob não-recursivo de `Blueprint_*.md`) e ao manifest
    (`iterdir` só de arquivos). Contenção sob `sdd_base` antes de criar.
    """
    base = orch.sdd_base / name / "_work"
    if not is_within_root(base, orch.sdd_base):
        raise ValueError(f"work dir de '{name}' escaparia de sdd_base")
    base.mkdir(parents=True, exist_ok=True)
    return base


# ---------------------------------------------------------------------
# Ramos por tipo
# ---------------------------------------------------------------------

def _rotear_source(
    path: str, survey: dict[str, Any], orch: Any, doc_level: str,
    on_progress: Callable[[str], None] | None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """SOURCE: pipeline normal — IDÊNTICO ao que o runner fazia antes (regressão
    zero), apenas carimbando `program_kind` no resultado."""
    result = orch.execute_full_pipeline(
        repo_url=path,
        local_path=path,
        local_survey=survey,
        doc_level=doc_level,
        on_progress=on_progress,
        should_cancel=should_cancel,
    )
    if isinstance(result, dict):
        result["program_kind"] = ProgramKind.SOURCE.value
    return result


def _rotear_electron(
    path: str, survey: dict[str, Any], orch: Any, doc_level: str,
    on_progress: Callable[[str], None] | None, token: str,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """ELECTRON: roda o pipeline sobre o JS do app, com TUDO num único lugar.

    Sprint 54: o nome amigável do programa é resolvido ANTES de qualquer extração
    (lendo o `package.json` do asar pelo header — sem extrair tudo), e todo o
    trabalho transitório (extração, source-map, des-minify) vive em
    `sdd_base/<programa>/_work/`, ao lado do Blueprint final — não num `_workspaces`
    compartilhado. Sem temporários espalhados.

    Layouts cobertos por `_localizar_fonte_electron`:
      - `app.asar`/`electron.asar` -> extrai p/ `<prog>/_work/src`.
      - `resources/app/` DESEMPACOTADO -> usa o dir direto (SEM extração).
    Sem fonte / extração vazia / Blueprint vazio -> Inventário honesto.
    """
    root = Path(path)
    fonte = _localizar_fonte_electron(root)
    if fonte is None:
        logger.info("Electron sem fonte localizável (asar/app) em %s -> Inventário.", path)
        return _resultado_inventario(survey, ProgramKind.ELECTRON, orch, token), token

    tipo, alvo = fonte

    # Sprint 50/54: nome AMIGÁVEL resolvido ANTES de extrair (header do asar ou
    # package.json do dir desempacotado). Define a pasta ÚNICA do programa, sem o
    # vai-e-volta de pasta-token. Sem productName legível, cai no token de CAMINHO
    # (regressão zero).
    product = (
        read_asar_package_name(alvo) if tipo == "asar"
        else _read_electron_product_name(alvo)
    )
    art_token = (
        _resolve_friendly_token(path, orch, survey=survey, package_name=product)
        if product else token
    )

    # Sprint 54: pasta de trabalho ÚNICA do programa (sob a própria pasta de
    # artefatos). Extração/recuperação/des-minify vivem aqui, junto do Blueprint.
    work = _program_work_base(orch, art_token)
    # unpackers-core#13: ancora a pasta à fonte JÁ AGORA — se esta corrida morrer
    # antes do manifest.json, o re-scan da mesma fonte reusa `<Nome>/`.
    _ancorar_origem(work, path)

    if tipo == "asar":
        local_src = work / "src"
        # (M-13) Limpa resíduo de uma corrida anterior antes de re-extrair, para que
        # o re-survey enxergue só o JS desta corrida.
        force_clean_dir(local_src)
        try:
            rel = extract_asar(alvo, local_src)
        except AsarError as e:
            logger.info("Falha ao extrair %s (%s) -> Inventário.", alvo, e)
            return _resultado_inventario(survey, ProgramKind.ELECTRON, orch, art_token), art_token
        except Exception as e:  # noqa: BLE001 - asar NÃO confiável (unpackers-core#5)
            # Defesa-em-profundidade: qualquer falha inesperada da extração (I/O do
            # próprio asar/destino) degrada para o Inventário honesto, nunca para
            # um erro cru da task de scan_local.
            logger.warning("Erro inesperado ao extrair %s (%s) -> Inventário.", alvo, type(e).__name__)
            return _resultado_inventario(survey, ProgramKind.ELECTRON, orch, art_token), art_token
        if not rel.get("extracted"):
            logger.info("Extração de %s vazia -> Inventário.", alvo)
            return _resultado_inventario(survey, ProgramKind.ELECTRON, orch, art_token), art_token
    else:
        # ("dir") app DESEMPACOTADO: o JS já está em disco em resources/app/ —
        # roda o pipeline direto sobre ele, sem extração (não passa pelo asar_reader,
        # mas os 7 walkers hardened mantêm a contenção contra junction/reparse).
        local_src = alvo

    # Sprint 52 (estágio 1 — determinístico, zero-LLM, melhor caso): se o app
    # embarca source maps (.map com sourcesContent), recupera a fonte ORIGINAL
    # não-minificada e roda o pipeline sobre ELA. Sem maps úteis, segue com o
    # bundle (regressão zero). Fail-secure: a recuperação jamais derruba o ramo.
    fonte_pipeline = local_src
    source_recovery = ""
    try:
        from backend.unpackers.js_sourcemap import recover_from_sourcemaps
        rec_dir = work / "recovered"
        force_clean_dir(rec_dir)
        rec = recover_from_sourcemaps(local_src, rec_dir)
        if rec.ok and rec.files_recovered > 0:
            logger.info(
                "Electron: %d fonte(s) recuperada(s) de source maps -> usando fonte original.",
                rec.files_recovered,
            )
            fonte_pipeline = rec_dir
            source_recovery = "source-map"
    except Exception as exc:  # fail-secure: recuperação opcional nunca quebra o ramo.
        logger.debug("Recuperação via source map falhou (ignorada): %s", exc)

    # Sprint 57 (estágio 2a — wakaru, PREFERIDO): debundler esbuild-aware (superset do
    # webcrack). Racha o main process esbuild de 14 MB que o webcrack não lê. Barato
    # (zero-LLM) → default ON (só roda se a ferramenta existir). Fail-secure.
    if not source_recovery:
        try:
            import backend.unpackers.js_wakaru as js_wakaru
            if js_wakaru.wakaru_enabled() and js_wakaru.is_available():
                wak_dir = work / "wakaru"
                force_clean_dir(wak_dir)
                wak = js_wakaru.debundle(local_src, wak_dir)
                if wak.ok and wak.files_processed > 0:
                    logger.info(
                        "Electron: %d bundle(s) JS desempacotado(s) via wakaru (esbuild-aware).",
                        wak.files_processed,
                    )
                    fonte_pipeline = wak_dir
                    source_recovery = "wakaru"
        except Exception as exc:  # fail-secure: estágio opcional nunca quebra o ramo.
            logger.debug("De-bundle via wakaru falhou (ignorada): %s", exc)

        # Sprint 55 (estágio 2a-fallback — webcrack): se o wakaru não estiver
        # disponível/falhar, usa o webcrack (webpack/rollup). Fail-secure.
        if not source_recovery:
            try:
                import backend.unpackers.js_debundler as js_debundler
                if js_debundler.debundle_enabled() and js_debundler.is_available():
                    deb_dir = work / "debundled"
                    force_clean_dir(deb_dir)
                    deb = js_debundler.debundle(local_src, deb_dir)
                    if deb.ok and deb.files_processed > 0:
                        logger.info(
                            "Electron: %d bundle(s) JS desempacotado(s)/unminificado(s) via webcrack.",
                            deb.files_processed,
                        )
                        fonte_pipeline = deb_dir
                        source_recovery = "webcrack"
            except Exception as exc:  # fail-secure: estágio opcional nunca quebra o ramo.
                logger.debug("De-bundle via webcrack falhou (ignorada): %s", exc)

        # Sprint 52 (estágio 2b — desminificador LLM, GATED): renomeia identificadores
        # via humanify + Ollama LOCAL (air-gapped) sobre o resultado ATUAL (saída do
        # webcrack OU bundle cru). Caro (≈1 chamada LLM por identificador) → default OFF.
        try:
            import backend.unpackers.js_deminifier as js_deminifier
            if js_deminifier.deminify_enabled() and js_deminifier.is_available():
                dem_dir = work / "deminified"
                force_clean_dir(dem_dir)
                dem = js_deminifier.deminify(fonte_pipeline, dem_dir)
                if dem.ok and dem.files_processed > 0:
                    logger.info(
                        "Electron: %d arquivo(s) JS des-minificado(s) via humanify -> usando fonte legível.",
                        dem.files_processed,
                    )
                    fonte_pipeline = dem_dir
                    source_recovery = (source_recovery + "+humanify") if source_recovery else "humanify"
        except Exception as exc:  # fail-secure: estágio opcional nunca quebra o ramo.
            logger.debug("Desminificação via humanify falhou (ignorada): %s", exc)

    # Re-survey da FONTE (recuperada > extraída/desempacotada) — não do container —
    # para que binários do instalador (.exe/.dll soltos) não vazem para o Scout.
    # Sprint 57: em modo "código recuperado" (houve debundle/recovery), o grafo e o
    # survey NÃO podam build/dist — o código desempacotado vive sob `.vite/build/...`.
    from backend.unpackers.safe_extract import (
        set_recovered_code_mode,
        reset_recovered_code_mode,
    )
    _rec_token = set_recovered_code_mode(bool(source_recovery))
    try:
        re_survey = survey_local_directory(str(fonte_pipeline))

        result = orch.execute_full_pipeline(
            repo_url=path,
            local_path=str(fonte_pipeline),
            local_survey=re_survey,
            repo_name_override=art_token,
            doc_level=doc_level,
            on_progress=on_progress,
            should_cancel=should_cancel,
            original_path=path,  # Sprint 50: ancora a pasta à fonte ORIGINAL (container)
        )
    finally:
        reset_recovered_code_mode(_rec_token)
    if not isinstance(result, dict):
        result = {"status": "Falha", "blueprint_ok": False}

    # unpackers-core#9: cancelamento do usuário é desfecho HONESTO — propaga o
    # "cancelled" do orquestrador (carimbado) em vez de tratá-lo como "Blueprint
    # vazio": nada de Inventário gravado nem status "Inventario" (que o runner
    # contaria como sucesso).
    if result.get("status") == "cancelled":
        result["program_kind"] = ProgramKind.ELECTRON.value
        if source_recovery:
            result["source_recovery"] = source_recovery
        return result, art_token

    # App minificado SEM source map: pipeline rodou mas o Blueprint saiu vazio -> Inventário.
    if not result.get("blueprint_ok"):
        logger.info("Electron %s gerou Blueprint vazio -> Inventário.", art_token)
        inv = _resultado_inventario(survey, ProgramKind.ELECTRON, orch, art_token)
        inv["blueprint_ok"] = False
        return inv, art_token

    result["program_kind"] = ProgramKind.ELECTRON.value
    if source_recovery:
        result["source_recovery"] = source_recovery
    return result, art_token


def _rotear_descompilavel(
    path: str, survey: dict[str, Any], orch: Any, doc_level: str,
    on_progress: Callable[[str], None] | None, token: str, kind: ProgramKind,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """DOTNET/JAVA/PYTHON_FROZEN: tenta descompilar para fonte e, se recuperar
    código legível, roda o pipeline sobre ela — exatamente como o ramo Electron
    faz com o `.asar`.

    Degradação graciosa air-gapped (A10): se o descompilador estiver indisponível
    (ferramenta externa ausente), falhar ou não emitir arquivo, cai para o
    Inventário honesto com uma `nota` do motivo — NUNCA uma "Falha" crua. Se o
    pipeline rodar mas o Blueprint sair vazio (código gerado ilegível), também
    converte para Inventário, igual ao Electron minificado.
    """
    mod = _DESCOMPILAVEIS[kind]  # objeto-módulo (B2): chamadas por atributo.

    # 1) Descompilador EXTERNO (fonte fiel: ilspycmd/CFR/decompyle3/Ghidra), se
    #    disponível e bem-sucedido. Comportamento byte-idêntico ao anterior.
    if mod.is_available():
        out = _program_work_base(orch, token) / "decomp"  # Sprint 54: sob a pasta do programa
        # Não passamos max_files/max_total_bytes: cada descompilador aplica seus
        # PRÓPRIOS defaults seguros. Passar None aqui desligaria o cap de zip-bomb
        # E estouraria TypeError no extrator PyInstaller (Fase 3 pegou esse seam).
        res = mod.decompile(Path(path), out, timeout=DECOMPILE_TIMEOUT_S)
        if res.ok and res.files_recovered > 0 and res.out_dir is not None:
            # (B1) FONTE DA VERDADE = `res.out_dir` (onde a ferramenta REALMENTE
            # escreveu), não o `out` que passamos — pode subdiretorizar a saída.
            return _pipeline_sobre_fonte_recuperada(
                res.out_dir, path, survey, orch, doc_level, on_progress, token,
                kind, should_cancel, fidelity=None, nota_vazio="blueprint vazio",
            )
        logger.info(
            "Descompilação %s sem fonte recuperável (%s); tentando skeleton in-house.",
            kind.value, res.error or "0 arquivos",
        )
    else:
        logger.info(
            "Descompilador %s indisponível; tentando skeleton in-house.", kind.value
        )

    # 2) EXTRATOR IN-HOUSE (skeleton: estrutura + disassembly, puro Python). Só
    #    quando há extrator para o kind E o gate está ligado. Melhor que o
    #    Inventário quando a ferramenta externa não está instalada.
    ext = _EXTRACTORS.get(kind)
    if ext is not None and _inhouse_habilitado():
        out2 = _program_work_base(orch, token) / "skeleton"  # Sprint 54: sob a pasta do programa
        try:
            eres = ext.extract(Path(path), out2)
        except Exception as exc:  # fail-secure: extrator jamais derruba o router
            logger.debug("Extrator in-house %s levantou: %s", kind.value, exc)
            eres = None
        if eres is not None and eres.ok and eres.files_recovered > 0 and eres.out_dir is not None:
            logger.info(
                "Skeleton in-house %s recuperou %d arquivo(s) -> pipeline.",
                kind.value, eres.files_recovered,
            )
            return _pipeline_sobre_fonte_recuperada(
                eres.out_dir, path, survey, orch, doc_level, on_progress, token,
                kind, should_cancel, fidelity="skeleton",
                nota_vazio="blueprint vazio (skeleton)",
            )

    # 3) Nada recuperável (externo ausente/falho E sem skeleton) -> Inventário.
    logger.info("Sem fonte recuperável para %s -> Inventário.", kind.value)
    return _resultado_inventario(
        survey, kind, orch, token,
        nota=f"sem fonte recuperável para {kind.value} (externo e in-house indisponíveis/sem saída)",
    )


def _pipeline_sobre_fonte_recuperada(
    fonte_dir: Any, path: str, survey: dict[str, Any], orch: Any, doc_level: str,
    on_progress: Callable[[str], None] | None, token: str, kind: ProgramKind,
    should_cancel: Callable[[], bool] | None, *, fidelity: str | None, nota_vazio: str,
) -> dict[str, Any]:
    """Re-survey + pipeline sobre a fonte recuperada (descompilada OU skeleton).

    Compartilhado pelos ramos externo e in-house de `_rotear_descompilavel`.
    Blueprint vazio (código ilegível/minificado) -> Inventário, igual ao Electron
    minificado, nunca "Falha" crua. `fidelity` (quando não-nulo) carimba
    `source_fidelity` no resultado (ex.: `"skeleton"` deixa explícito que os
    corpos são disassembly, não fonte fiel).
    """
    re_survey = survey_local_directory(str(fonte_dir))
    result = orch.execute_full_pipeline(
        repo_url=path,
        local_path=str(fonte_dir),
        local_survey=re_survey,
        repo_name_override=token,
        doc_level=doc_level,
        on_progress=on_progress,
        should_cancel=should_cancel,
    )
    if not isinstance(result, dict):
        result = {"status": "Falha", "blueprint_ok": False}

    # unpackers-core#9: cancelamento do usuário propaga como "cancelled" (carimbado),
    # nunca como Inventário de "Blueprint vazio".
    if result.get("status") == "cancelled":
        result["program_kind"] = kind.value
        if fidelity:
            result["source_fidelity"] = fidelity
        return result

    if not result.get("blueprint_ok"):
        logger.info("Descompilável %s gerou Blueprint vazio -> Inventário.", token)
        inv = _resultado_inventario(survey, kind, orch, token, nota=nota_vazio)
        inv["blueprint_ok"] = False
        return inv

    result["program_kind"] = kind.value
    if fidelity:
        result["source_fidelity"] = fidelity
    return result


# ---------------------------------------------------------------------
# API pública
# ---------------------------------------------------------------------

def route_local_target(
    path: str,
    survey: dict[str, Any],
    orch: Any,
    doc_level: str,
    on_progress: Callable[[str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> tuple[dict[str, Any], str]:
    """Classifica o alvo local e o roteia para o tratamento adequado.

    Args:
        path: pasta local já validada/surveyada pelo runner.
        survey: dict de `survey_local_directory(path)`.
        orch: orquestrador Reversa (passado por parâmetro — testável com mock).
        doc_level: nível de documentação repassado ao pipeline.
        on_progress: callback opcional de progresso, repassado ao pipeline. O
            roteador NUNCA chama `atualizar_task` (isso é do runner).

    Returns:
        `(result, token)` onde `token = safe_local_path(path)` e `result` é o
        dict do pipeline (SOURCE/ELECTRON) ou do Inventário (binários), sempre
        com `program_kind` carimbado.
    """
    token = safe_local_path(path)
    kind = classify_program_kind(survey, Path(path)).kind
    logger.info("route_local_target | path=%s | kind=%s | token=%s", path, kind.value, token)

    if kind == ProgramKind.SOURCE:
        r = _rotear_source(path, survey, orch, doc_level, on_progress, should_cancel)
        return _padronizar_repo_name(r, token), token

    if kind == ProgramKind.ELECTRON:
        r, art_token = _rotear_electron(path, survey, orch, doc_level, on_progress, token, should_cancel)
        return _padronizar_repo_name(r, art_token), art_token

    # 3ª capacidade (v2/v3): .NET/Java/Python congelado E nativo (Ghidra, v3
    # Pendência 1) têm fonte/pseudo-fonte recuperável por descompilação. Tenta
    # ANTES do short-circuit de Inventário. NATIVE entra em _DESCOMPILAVEIS, mas
    # permanece em _FAMILIAS_BINARIAS para que, com ENABLE_DECOMPILERS=false,
    # recaia no Inventário (igual a dotnet/java). O gate restaura o comportamento v1.
    if kind in _DESCOMPILAVEIS and _descompiladores_habilitados():
        r = _rotear_descompilavel(
            path, survey, orch, doc_level, on_progress, token, kind, should_cancel
        )
        return _padronizar_repo_name(r, token), token

    if kind in _FAMILIAS_BINARIAS:
        # Short-circuit: sem fonte para ler -> Inventário (pipeline NÃO é chamado).
        return _padronizar_repo_name(_resultado_inventario(survey, kind, orch, token), token), token

    # Defesa: kind inesperado cai no Inventário (mais conservador que pipeline).
    logger.warning("Kind inesperado %s -> Inventário (fail-safe).", kind)
    return _padronizar_repo_name(_resultado_inventario(survey, kind, orch, token), token), token
