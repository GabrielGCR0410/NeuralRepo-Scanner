"""Extrator in-house de Python congelado — `.pyc` -> esqueleto `.py` (puro stdlib).

Recupera a ESTRUTURA real de bytecode Python (funcoes/classes/docstrings/strings
+ disassembly) em PYTHON PURO (`marshal` + `dis`), SEM `decompyle3` nem qualquer
ferramenta externa. E o unico formato onde construir in-house vale a pena: a
stdlib ja entrega marshal+dis, e o externo (`decompyle3`) e semi-abandonado e
falha no Python 3.12+. Para .NET/Java/nativo o caminho primario e instalar a
ferramenta madura (ilspycmd/CFR/Ghidra).

Principio "skeleton source": emitimos
arquivos `.py` com a estrutura recuperada (nomes reais de funcoes/classes,
docstrings, constantes string) e o corpo como disassembly em comentario. Sao
reconhecidos por `survey_local_directory` (extensao de codigo) -> entram no
code_graph e no prompt dos agentes, dando material REAL ao Blueprint. O cabecalho
de cada arquivo declara que corpos sao disassembly, nao a fonte original.

Contrato (identico ao dos descompiladores, para o router despachar igual):
  is_available() -> bool        # pure-Python -> SEMPRE True (sem dependencia)
  extract(target_dir, out_dir, *, max_files=None, max_total_bytes=None)
      -> DecompileResult        # ok := files_recovered > 0; fail-secure: NUNCA levanta

SEGURANCA (T3 — bytecode e entrada NAO confiavel):
  - NUNCA executa o alvo: `marshal.loads` DESSERIALIZA o code object mas nao o
    roda; `dis` e ESTATICO. Proibido exec/eval/import/compile-and-run do alvo. Um
    teste prova que um efeito-colateral de import do `.pyc` NAO dispara.
  - ISOLAMENTO DE CRASH (unpackers-core#0): `marshal.loads` sobre um `.pyc` HOSTIL
    pode SEGFAULTAR (access violation 0xC0000005) — e um segfault NAO e capturavel
    por try/except, derrubando o processo INTEIRO do servidor. Por isso o parse
    (`marshal.loads` + `dis`) roda num SUBPROCESS descartavel (`pyc_skeleton_worker`,
    via `run_external_tool`): um crash mata SO o worker, o servidor conta 1 falha e
    segue. JAMAIS chamamos `marshal.loads` no processo do servidor.
  - Containment de escrita: skeletons gravados sob `out_dir` via `safe_join`/
    `is_within_root`; nomes sanitizados; o worker so escreve no caminho que o pai
    (ja validado) lhe passa e o pai revalida a contencao apos a escrita.
  - Sem rede. O UNICO subprocess e o worker de parse local (air-gapped).
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from ..decompilers.external_tool import (
    DecompileResult,
    force_clean_dir,
    output_within_caps,
    run_external_tool,
)
from ..decompilers import python_decompiler
from ..safe_extract import (
    PathEscapeError,
    is_within_root,
    path_within_root,
    prune_walk_dirs,
    safe_join,
)

logger = logging.getLogger(__name__)

# Identificador da ferramenta, gravado no DecompileResult.tool.
_TOOL_NAME = "inhouse-python-bytecode"

# Limites (anti-DoS). Defaults via .env.
_MAX_FILES = int(os.environ.get("EXTRACTOR_MAX_FILES", "20000"))
_MAX_TOTAL_BYTES = int(os.environ.get("EXTRACTOR_MAX_TOTAL_BYTES", str(500 * 1024 * 1024)))

# Teto de .pyc soltos varridos na arvore (a saida ainda e capeada por max_files).
_MAX_LOOSE_SCAN = 50_000

# (unpackers-core#0) Worker ISOLADO que roda o parse `.pyc` -> esqueleto num
# subprocess descartavel. Referenciado por CAMINHO absoluto: e invocado com env
# minimo (sem PYTHONPATH) e so importa stdlib, entao nao depende do pacote no
# sys.path. Timeout por `.pyc` (fail-secure: mata um dis patologico que enrosque).
_WORKER_PATH = Path(__file__).with_name("pyc_skeleton_worker.py")
_WORKER_TIMEOUT_S = int(os.environ.get("EXTRACTOR_SKELETON_TIMEOUT_S", "60"))


def is_available() -> bool:
    """Pure-Python (`marshal`+`dis` num worker isolado): sem dependencia externa
    -> SEMPRE disponivel.

    E exatamente o que muda o jogo para o Python congelado: o ramo deixa de
    depender de `decompyle3` instalado.
    """
    return True


def _pyc_para_skeleton_isolado(pyc: Path, dest: Path, out_resolved: Path, *, timeout: int) -> bool:
    """Converte UM `.pyc` em esqueleto `.py` num SUBPROCESS isolado (crash-safe).

    O parse (`marshal.loads`) de bytecode NAO confiavel pode SEGFAULTAR — o que
    derrubaria o servidor se rodasse in-process. Delegamos ao `pyc_skeleton_worker`
    via `run_external_tool` (timeout obrigatorio, env minimo, fail-secure): se o
    worker crashar/expirar/sair != 0, `res.ok` e False e contamos 1 falha, sem
    derrubar nada. `dest` e o caminho JA validado (`safe_join`) pelo chamador; o
    worker so escreve la. Revalidamos a contencao sob `out_resolved` apos a escrita
    (defesa pos-escrita contra symlink de parent) e removemos qualquer saida
    parcial de um worker que falhou.

    Retorna `True` se o esqueleto foi escrito e contido; `False` caso contrario.
    """
    res = run_external_tool(
        [sys.executable, str(_WORKER_PATH), str(pyc), str(dest)],
        cwd=str(dest.parent),
        timeout=timeout,
    )
    if res.ok and dest.is_file() and is_within_root(dest, out_resolved):
        return True
    # Worker falhou/crashou/expirou (ou escreveu fora da raiz): remove saida parcial.
    if dest.exists():
        try:
            dest.unlink()
        except OSError:
            pass
    return False


# ---------------------------------------------------------------------------
# Coleta de fontes .pyc (soltas + extraidas de PyInstaller)
# ---------------------------------------------------------------------------
def _iter_loose_pyc(root: Path):
    """Itera `.pyc` soltos sob `root` (walk limitado, sem seguir symlink/junction).

    unpackers-core#8 (Regra 27c): no Windows o `os.walk(followlinks=False)` DESCE
    em junction (que nao acusa `islink`). Sem a poda por realpath, um `.pyc` FORA
    da pasta analisada virava esqueleto — com suas constantes string (segredos) —
    e ia para o pipeline. Mesma defesa dos walkers endurecidos: `prune_walk_dirs`
    por realpath + `path_within_root` por arquivo.
    """
    if root.is_file() and root.suffix.lower() == ".pyc":
        yield root
        return
    if not root.is_dir():
        return
    vistos = 0
    try:
        root_real = os.path.realpath(root)
        for raiz, dirs, arquivos in os.walk(root, followlinks=False):
            prune_walk_dirs(dirs, raiz, root_real, ())
            # Ordem deterministica; em `__pycache__`, `mod.cpython-312.pyc` (menos
            # pontos) antes de `mod.cpython-312.opt-N.pyc` (opt-2 perde docstrings).
            for nome in sorted(arquivos, key=lambda n: (n.count("."), n)):
                if nome.lower().endswith(".pyc"):
                    caminho = Path(raiz) / nome
                    if not path_within_root(caminho, root_real):
                        continue  # symlink de ARQUIVO para fora da raiz
                    yield caminho
                    vistos += 1
                    if vistos >= _MAX_LOOSE_SCAN:
                        return
    except OSError:
        return


def _rel_destino(origem: Path, base: Path) -> str:
    """Caminho relativo `.py` (posix) de `origem` sob `base`, para o `safe_join`.

    unpackers-core#4: um `.pyc` de `__pycache__` (`pkg/__pycache__/mod.cpython-312.pyc`)
    vira `pkg/mod.py` — o survey e o code_graph IGNORAM `__pycache__`, entao manter
    esse componente escondia o esqueleto do pipeline. Dentro de `__pycache__` o nome
    do modulo e o trecho antes do 1o ponto (mesma regra de `source_from_cache`), o
    que descarta a tag `.cpython-312[.opt-N]`.
    """
    try:
        rel = origem.relative_to(base)
    except ValueError:
        rel = Path(origem.name)
    partes = list(rel.parts)
    if len(partes) >= 2 and partes[-2] == "__pycache__":
        nome = partes[-1].partition(".")[0] or Path(partes[-1]).stem
        partes = [p for p in partes[:-1] if p != "__pycache__"] + [nome + ".py"]
        return Path(*partes).as_posix()
    return rel.with_suffix(".py").as_posix()


# ---------------------------------------------------------------------------
# API publica
# ---------------------------------------------------------------------------
def extract(
    target_dir: str | os.PathLike,
    out_dir: str | os.PathLike,
    *,
    max_files: int | None = None,
    max_total_bytes: int | None = None,
    timeout: int | None = None,
) -> DecompileResult:
    """Extrai esqueletos `.py` dos `.pyc` em `target_dir` para `out_dir`.

    Fontes: (1) `.pyc` soltos sob `target_dir`; (2) `.pyc` extraidos de executaveis
    PyInstaller (reuso de `python_decompiler._extract_all_pyinstaller`, puro
    struct/zlib, com containment e caps proprios). Cada `.pyc` vira UM `.py`
    esqueleto — o parse roda num SUBPROCESS isolado (crash-safe, unpackers-core#0),
    entao um `.pyc` hostil que faca `marshal.loads` segfaultar conta como 1 falha
    em vez de derrubar o servidor. `ok := files_recovered > 0`. Fail-secure: NUNCA
    levanta. `timeout` (por `.pyc`) cai num default seguro quando None.
    """
    out_path = Path(out_dir)
    target_path = Path(target_dir)

    if max_files is None:
        max_files = _MAX_FILES
    if max_total_bytes is None:
        max_total_bytes = _MAX_TOTAL_BYTES
    if timeout is None:
        timeout = _WORKER_TIMEOUT_S

    # (M-13) Limpa residuo anterior ANTES do mkdir: files_recovered conta SO o que
    # esta corrida emitiu.
    force_clean_dir(out_path)
    out_path.mkdir(parents=True, exist_ok=True)
    out_resolved = out_path.resolve()

    # --- Coleta as fontes .pyc (origem, base p/ caminho relativo) ---
    fontes: list[tuple[Path, Path]] = []  # (pyc_path, base_dir)
    for pyc in _iter_loose_pyc(target_path):
        fontes.append((pyc, target_path if target_path.is_dir() else target_path.parent))

    # Estagio PyInstaller: extrai .pyc embutidos para um staging temporario, fora
    # da arvore de saida final para nao surveyar .pyc cru como "fonte".
    staging = out_path / "_pyc_stage"
    try:
        staged = python_decompiler._extract_all_pyinstaller(
            target_path, staging, max_files=max_files, max_total_bytes=max_total_bytes
        )
    except Exception as exc:  # fail-secure: extracao jamais derruba o servidor
        logger.debug("python_bytecode: extracao PyInstaller falhou: %s", exc)
        staged = []
    for pyc in staged:
        fontes.append((pyc, staging))

    # --- Converte cada .pyc em skeleton .py (parse em SUBPROCESS isolado) ---
    # O parse de bytecode NAO confiavel (marshal.loads) roda no worker isolado, um
    # subprocess por `.pyc`: um crash (segfault) mata SO o worker e vira 1 falha
    # aqui, jamais derruba o servidor (unpackers-core#0).
    recovered = 0
    falhas = 0
    bytes_emit = 0
    destinos: set[str] = set()
    for pyc, base in fontes:
        if recovered >= max_files:
            break
        rel_dest = _rel_destino(pyc, base)
        # O mesmo modulo em varias tags (`mod.cpython-312.pyc`, `.opt-1`, `mod.pyc`
        # legado) mapeia para o MESMO `mod.py`: o primeiro esqueleto emitido vence
        # (sem sobrescrever nem contar duas vezes).
        chave = os.path.normcase(rel_dest)
        if chave in destinos:
            continue
        try:
            dest = safe_join(out_resolved, rel_dest)
        except PathEscapeError:
            falhas += 1
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            falhas += 1
            continue

        # Parse isolado: worker escreve o esqueleto em `dest` (ou falha sem escrever).
        if not _pyc_para_skeleton_isolado(pyc, dest, out_resolved, timeout=timeout):
            falhas += 1
            continue

        # Orcamento de bytes medido pela SAIDA real (o parse rodou fora do processo).
        try:
            tamanho = dest.stat().st_size
        except OSError:
            falhas += 1
            continue
        if bytes_emit + tamanho > max_total_bytes:
            # Estourou o teto -> desfaz esta ultima escrita e para.
            try:
                dest.unlink()
            except OSError:
                pass
            break
        recovered += 1
        bytes_emit += tamanho
        destinos.add(chave)

    # Remove o staging de .pyc cru (so os .py esqueleto permanecem em out_dir).
    try:
        force_clean_dir(staging)
        staging.rmdir()
    except OSError:
        pass

    # (M-8) Cap de volume da saida util (`*.py`). Estourou -> apaga e falha.
    dentro, motivo = output_within_caps(
        out_path, max_total_bytes=max_total_bytes, max_files=max_files, pattern="*.py"
    )
    if not dentro:
        force_clean_dir(out_path)
        return DecompileResult(
            ok=False, out_dir=out_path, files_recovered=0, tool=_TOOL_NAME,
            tool_version="", partial=False, error=motivo,
        )

    partial = recovered > 0 and falhas > 0
    return DecompileResult(
        ok=recovered > 0,
        out_dir=out_path,
        files_recovered=recovered,
        tool=_TOOL_NAME,
        tool_version="",
        partial=partial,
        error="" if recovered > 0 else "nenhum .pyc valido recuperado",
    )
