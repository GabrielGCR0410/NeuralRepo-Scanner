"""Extração segura de arquivos ZIP para análise local via upload (Sprint 20).

Aceita upload via multipart/form-data, valida o conteúdo (limites de tamanho e
contagem) e extrai em diretório isolado dentro de `_workspaces/`. Resistente a:
- Zip-slip (entradas com `..` ou paths absolutos)
- Zip bombs (limite de tamanho extraído)
- Arquivos individuais gigantes
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import threading
import zipfile
from pathlib import Path

from backend.unpackers.safe_extract import PathEscapeError, safe_join

logger = logging.getLogger(__name__)


_MAX_TOTAL_BYTES = 500 * 1024 * 1024  # 500 MB extraído máximo
_MAX_FILES_IN_ZIP = 10_000              # 10k arquivos máximo
_MAX_FILE_BYTES = 100 * 1024 * 1024     # 100 MB por arquivo

_COPY_CHUNK = 64 * 1024                  # 64 KiB por leitura ao copiar (M-9)

# Bits S_IFLNK nos 16 bits altos de `external_attr`: identifica uma entrada
# symlink no ZIP (em formato Unix). Aceitar um symlink reintroduz o zip-slip
# por outra via — o link pode apontar para fora do dest e arquivos seguintes
# escreveriam atravessando-o. Por isso pulamos toda entrada symlink.
_S_IFLNK = 0o120000


def _is_symlink_entry(info: zipfile.ZipInfo) -> bool:
    """True se a entrada ZIP esta marcada como symlink (arquivo OU diretorio)."""
    return (info.external_attr >> 16) & 0o170000 == _S_IFLNK


def _safe_archive_name(filename: str) -> str:
    """Slug seguro — e ÚNICO por nome — para a pasta de upload (vcs-sources#11).

    Mantém só [A-Za-z0-9_.-] (legível e seguro para as ferramentas de RE). Quando
    o saneamento PERDE informação (caractere trocado por '_', bordas '._-'
    cortadas, corte em 80, nome sem nada aproveitável), o slug ganha o sufixo
    `_<hash do nome original>`: antes 'a b.zip' e 'a_b.zip' — ou qualquer par de
    nomes não latinos, que viravam 'anonymous' — caíam na MESMA pasta e um
    upload apagava o outro. Nome já seguro não muda (as pastas upload_<nome>
    existentes continuam valendo) e o mesmo nome dá sempre o mesmo slug.
    """
    if not filename:
        return "anonymous"
    base = Path(filename).stem.strip()  # remove extensão
    s = re.sub(r"[^A-Za-z0-9_.-]", "_", base)
    s = s.strip("._-")[:80]
    if s and s == base:
        return s
    sufixo = hashlib.sha1(base.encode("utf-8")).hexdigest()[:8]  # nosec B324 - só unicidade
    return f"{s or 'anonymous'}_{sufixo}"


# ---------------------------------------------------------------------
# Reserva do workspace de upload pela task que o analisa (vcs-sources#11)
# ---------------------------------------------------------------------
_RESERVAS: dict = {}               # workspace normalizado -> task_id
_RESERVAS_LOCK = threading.Lock()


class WorkspaceEmUsoError(RuntimeError):
    """O workspace de upload ainda é lido por uma análise em andamento."""


def _chave_workspace(workspace) -> str:
    return os.path.normcase(str(Path(workspace).resolve()))


def reservar_workspace(workspace, task_id: str) -> None:
    """Liga o workspace de upload à task que vai analisá-lo.

    Enquanto essa task estiver pendente/rodando em `active_tasks`, um novo
    upload com o mesmo nome é recusado por `prepare_upload_workspace` em vez de
    apagar a pasta que a análise ainda lê. A reserva expira sozinha quando a task
    termina (ou some): não há liberação manual a esquecer.
    """
    with _RESERVAS_LOCK:
        _RESERVAS[_chave_workspace(workspace)] = task_id


def _task_que_reservou(workspace) -> str | None:
    """task_id ainda ativa que reservou o workspace, ou None (reserva vencida sai)."""
    chave = _chave_workspace(workspace)
    with _RESERVAS_LOCK:
        task_id = _RESERVAS.get(chave)
    if not task_id:
        return None
    from backend.state import active_tasks
    info = active_tasks.get(task_id)
    if isinstance(info, dict) and info.get("status") in ("pending", "running"):
        return task_id
    with _RESERVAS_LOCK:
        if _RESERVAS.get(chave) == task_id:
            _RESERVAS.pop(chave, None)
    return None


def _remove_partial(target: Path) -> None:
    """Remove um arquivo de destino parcial após abortar a cópia (M-9).

    Best-effort: se a remoção falhar (lock no Windows, permissão), apenas
    registra — o importante é nao deixar bytes escritos contarem como sucesso.
    """
    try:
        if target.exists():
            target.unlink()
    except OSError as e:
        logger.warning(f"Nao foi possivel remover target parcial {target}: {e}")


_EM_WINDOWS = os.name == "nt"

# Nomes de dispositivo reservados do Windows (mesma lista do `os.path.isreserved`
# do Python 3.13): valem com QUALQUER extensão ('nul', 'nul.py', 'CON.txt').
_NOMES_RESERVADOS_WINDOWS = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{p}{n}" for p in ("COM", "LPT") for n in "123456789\xb9\xb2\xb3"}
)


def _componente_invalido_no_windows(part: str) -> bool:
    """True se o componente não vira um arquivo comum no Windows (vcs-sources#20).

    'x:stream' grava num ALTERNATE DATA STREAM do NTFS (o scanner via um 'x'
    de 0 byte e o conteúdo ficava escondido da análise) e 'nul'/'CON.txt' vão
    para o dispositivo — e ambos eram contados como extraídos.
    """
    if ":" in part:
        return True
    return part.partition(".")[0].rstrip(" ").upper() in _NOMES_RESERVADOS_WINDOWS


def _is_zip_safe_path(member_name: str, *, checar_windows: bool = True) -> bool:
    """True se o path de uma entrada ZIP é seguro (sem zip-slip).

    Rejeita:
    - Paths absolutos (`/foo`, `C:/foo`)
    - Componentes `..` em qualquer lugar
    - Drive letter no Windows
    - No Windows (`checar_windows`): componente com ':' (ADS do NTFS) ou nome
      de dispositivo reservado (`nul`, `CON.txt`, `COM1`...) — vcs-sources#20
    """
    if not member_name:
        return False
    # Normaliza separadores
    p = member_name.replace("\\", "/")
    # Rejeita absolute paths e backslash absolute paths
    if p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        return False
    # Rejeita ..
    parts = p.split("/")
    if any(part == ".." for part in parts):
        return False
    if checar_windows and _EM_WINDOWS and any(_componente_invalido_no_windows(part) for part in parts):
        return False
    return True


def extract_zip(
    zip_path: str | Path,
    dest_dir: str | Path,
    max_total_bytes: int = _MAX_TOTAL_BYTES,
    max_files: int = _MAX_FILES_IN_ZIP,
    max_file_bytes: int = _MAX_FILE_BYTES,
) -> dict:
    """Extrai um ZIP em `dest_dir` aplicando proteções contra zip-slip e zip-bomb.

    Returns:
        dict com `extracted_files`, `total_bytes`, `dest_dir`, `skipped` (lista de
        entradas rejeitadas com motivo). Em caso de falha grave, levanta exceção.
    """
    zip_path = Path(zip_path)
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    if not zip_path.exists():
        raise FileNotFoundError(f"ZIP não encontrado: {zip_path}")
    if not zipfile.is_zipfile(zip_path):
        raise ValueError(f"Arquivo não é um ZIP válido: {zip_path}")

    extracted_files: list[str] = []
    skipped: list[dict] = []
    total_bytes = 0

    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if len(infos) > max_files:
            raise ValueError(f"ZIP excede max_files={max_files} ({len(infos)} entradas)")

        for info in infos:
            name = info.filename
            # Rejeita symlinks (arquivo E diretorio) ANTES do is_dir(): um link
            # de diretorio nao acusa is_dir() mas materializaria um caminho que
            # arquivos seguintes usariam para escapar do dest.
            if _is_symlink_entry(info):
                skipped.append({"name": name, "reason": "entrada symlink rejeitada"})
                continue
            if info.is_dir():
                continue
            if not _is_zip_safe_path(name, checar_windows=False):
                skipped.append({"name": name, "reason": "zip-slip ou path absoluto"})
                continue
            if not _is_zip_safe_path(name):
                skipped.append({"name": name,
                                "reason": "nome inválido no Windows (':' de ADS ou dispositivo reservado)"})
                continue
            # Pre-checagem barata pelo tamanho DECLARADO: rejeita cedo o que
            # ja se anuncia grande demais. NAO e a defesa real (um zip-bomb
            # subdeclara file_size); a contagem autoritativa e por bytes reais
            # escritos, mais abaixo.
            if info.file_size > max_file_bytes:
                skipped.append({"name": name, "reason": f"arquivo excede {max_file_bytes} bytes"})
                continue
            if total_bytes + info.file_size > max_total_bytes:
                skipped.append({"name": name, "reason": "extração total excederia limite"})
                continue

            # Resolve o caminho FINAL (parents ja materializados sao seguidos) e
            # exige que fique contido no dest — defesa real contra symlink dir e
            # qualquer escape que a checagem de string deixe passar.
            try:
                target = safe_join(dest_dir, name)
            except PathEscapeError:
                skipped.append({"name": name, "reason": "membro escaparia do destino"})
                continue

            target.parent.mkdir(parents=True, exist_ok=True)
            # M-9 — Copia contando os bytes REAIS descomprimidos em chunks de
            # 64 KiB. Aborta se o arquivo ultrapassar max_file_bytes (por
            # arquivo) ou se o acumulado ultrapassar max_total_bytes (global),
            # remove o target parcial e registra em skipped. NUNCA confia em
            # info.file_size para contabilidade — um zip-bomb declara um valor
            # pequeno e descomprime para muito mais.
            written = 0
            aborted_reason: str | None = None
            try:
                with zf.open(info) as src, target.open("wb") as dst:
                    while True:
                        chunk = src.read(_COPY_CHUNK)
                        if not chunk:
                            break
                        if written + len(chunk) > max_file_bytes:
                            aborted_reason = (
                                f"bytes reais excedem {max_file_bytes} por arquivo "
                                "(file_size subdeclarado)"
                            )
                            break
                        if total_bytes + written + len(chunk) > max_total_bytes:
                            aborted_reason = "bytes reais excederiam o limite total"
                            break
                        dst.write(chunk)
                        written += len(chunk)
            except Exception as e:
                logger.warning(f"Falha ao extrair {name}: {e}")
                _remove_partial(target)
                skipped.append({"name": name, "reason": str(e)})
                continue

            if aborted_reason is not None:
                _remove_partial(target)
                skipped.append({"name": name, "reason": aborted_reason})
                continue

            # Acumula pelos bytes REALMENTE escritos, nao por info.file_size.
            total_bytes += written
            extracted_files.append(name)

    return {
        "dest_dir": str(dest_dir),
        "extracted_files": extracted_files,
        "total_bytes": total_bytes,
        "skipped": skipped,
    }


def prepare_upload_workspace(filename: str, workspaces_base: str | Path) -> Path:
    """Cria pasta isolada dentro de `_workspaces/upload_<safe>/` para a extração.

    O mesmo nome reusa (e reseta) a mesma pasta — é a mesma identidade Reversa.
    Se essa pasta está reservada por uma análise ainda em andamento
    (`reservar_workspace`), levanta `WorkspaceEmUsoError` sem apagar nada.
    """
    # Defesa-em-profundidade: rebinda `shutil` no escopo LOCAL a partir de
    # sys.modules['shutil'] (sempre integro), imune a qualquer remocao do nome
    # `shutil` do __dict__ deste modulo (poluicao cross-test sob ordenacao
    # aleatoria). NAO substitui o `import shutil` do topo — apenas o blinda.
    import shutil
    safe = _safe_archive_name(filename)
    base = Path(workspaces_base)
    # Defesa-em-profundidade: resolve() o alvo ANTES do rmtree para que, se o
    # path passar por um symlink/junction, a remocao atue no destino real e
    # nunca apague uma arvore fora de `_workspaces/`.
    target = (base / f"upload_{safe}").resolve()
    em_uso = _task_que_reservou(target)
    if em_uso:
        raise WorkspaceEmUsoError(
            f"O upload '{filename}' ainda está sendo analisado (task {em_uso}); "
            "aguarde terminar ou envie o arquivo com outro nome."
        )
    if target.exists():
        # Reset incremental — apaga o anterior
        try:
            shutil.rmtree(target, ignore_errors=False)
        except PermissionError:
            # Windows: tenta com onerror
            from backend.vcs.base import force_remove_dir
            force_remove_dir(target)
    target.mkdir(parents=True, exist_ok=True)
    return target
