import logging
import os
from pathlib import Path
from backend.config import PROJECTS_PATH
from backend.file_parser import ler_texto_do_usuario
from backend.unpackers.safe_extract import path_within_root

logger = logging.getLogger(__name__)

SCAN_EXTENSIONS = {'.md', '.txt', '.py', '.js', '.ts', '.html', '.css', '.json', '.yml', '.yaml'}
IGNORE_DIRS = {'.git', '.claude', '__pycache__', 'node_modules', '.cache', 'Versões antigas'}


def list_local_projects(base_path: str = None) -> list[str]:
    """Retorna uma lista de nomes de projetos na pasta raiz de projetos.

    brokers#17 (M-11): pasta cujo realpath sai da raiz (junction/symlink para
    fora) não é projeto — esta lista é a allowlist do /api/scan_projects.
    """
    if base_path is None:
        base_path = PROJECTS_PATH

    if not os.path.exists(base_path):
        return []

    root_real = os.path.realpath(base_path)
    return sorted(
        entry for entry in os.listdir(base_path)
        if os.path.isdir(os.path.join(base_path, entry))
        and entry not in IGNORE_DIRS
        and not entry.startswith('.')
        and path_within_root(os.path.join(base_path, entry), root_real)
    )


def read_project_files(project_path: str, max_depth: int = 4) -> list[dict]:
    """
    Escaneia os arquivos de um projeto até a profundidade definida.
    Retorna lista de dicts com {'caminho': str, 'texto': str}.

    brokers#17 (M-11, como local_context): entrada cujo realpath sai do projeto
    (junction — que não acusa `islink` — ou symlink para fora) não é descida nem
    lida; antes arquivos de fora eram minerados e os blocos de skill iam ao LLM.
    """
    if not os.path.exists(project_path) or not os.path.isdir(project_path):
        return []

    results = []
    root_real = os.path.realpath(project_path)

    def _scan(current_path: str, current_depth: int):
        if current_depth > max_depth:
            return
        try:
            entries = os.listdir(current_path)
        except PermissionError:
            return

        for entry in entries:
            full_path = os.path.join(current_path, entry)
            if not path_within_root(full_path, root_real):
                continue
            if os.path.isdir(full_path):
                if entry not in IGNORE_DIRS and not entry.startswith('.'):
                    _scan(full_path, current_depth + 1)
            elif os.path.isfile(full_path):
                if Path(full_path).suffix.lower() in SCAN_EXTENSIONS:
                    try:
                        if os.path.getsize(full_path) < 500 * 1024:
                            # brokers#22: UTF-16 com BOM (Out-File do PowerShell
                            # 5.1) era lido como lixo intercalado de NUL e as
                            # URLs dele nunca eram achadas.
                            texto = ler_texto_do_usuario(full_path, errors="ignore")
                            if texto.strip():
                                results.append({"caminho": full_path, "texto": texto})
                    except Exception as e:
                        logger.warning(f"Erro ao ler {full_path}: {e}")


    _scan(project_path, 0)
    return results
