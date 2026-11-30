import logging
import os
import time
from backend.config import PROJECTS_PATH
# brokers#22: .md/.txt do usuário em UTF-8 OU UTF-16 com BOM (antes, 'utf-8'
# fixo pulava o arquivo UTF-16 em silêncio ou o lia como lixo intercalado de NUL).
from backend.file_parser import ler_texto_do_usuario
from backend.unpackers.safe_extract import path_within_root

logger = logging.getLogger(__name__)

IGNORE_DIRS = {'.git', '.claude', '__pycache__', 'node_modules', '.cache', 'Versões antigas', 'Verificador_de_Repositorios'}

_context_cache: dict = {}
_CACHE_TTL_SECS: int = 300


def read_local_context(base_path: str = None, max_chars: int = 10000) -> str:
    """Lê informações simplificadas da pasta local de Projetos para servir de contexto para o LLM.
    Resultado cacheado por 300 segundos para evitar varreduras repetidas de filesystem."""
    if base_path is None:
        base_path = PROJECTS_PATH

    cache_key = f"{base_path}:{max_chars}"
    agora = time.time()
    cached = _context_cache.get(cache_key)
    if cached and agora - cached["ts"] < _CACHE_TTL_SECS:
        return cached["data"]

    if not os.path.exists(base_path):
        return f"Pasta {base_path} não encontrada."

    # M-11: raiz real (symlinks/junctions resolvidos) para conter a descida.
    # No Windows uma junction (mklink /J) NAO acusa os.path.islink, então a
    # única defesa é validar o realpath de cada dir/arquivo contra root_real
    # antes de recursar ou abrir. Calculado UMA vez aqui.
    root_real = os.path.realpath(base_path)

    context_str = "CONTEXTO DOS PROJETOS LOCAIS DO USUÁRIO:\n\n"

    portas_file = os.path.join(base_path, "Portas_Registradas_dos_Projetos.md")
    if os.path.exists(portas_file) and path_within_root(portas_file, root_real):
        try:
            texto_portas = ler_texto_do_usuario(portas_file, 5000)
            context_str += f"### {os.path.basename(portas_file)}\n"
            context_str += texto_portas + "\n\n"
        except Exception as e:
            logger.debug(f"read_local_context: falha ao ler {portas_file}: {e}")

    # Prioriza arquivos críticos de cada projeto primeiro
    for project_dir in os.listdir(base_path):
        p_path = os.path.join(base_path, project_dir)
        if not os.path.isdir(p_path) or project_dir in IGNORE_DIRS or project_dir.startswith('.'):
            continue
        # M-11: descarta projeto cujo realpath escape da raiz (junction/symlink
        # de diretório apontando pra fora de PROJECTS_PATH).
        if not path_within_root(p_path, root_real):
            continue

        if len(context_str) > max_chars:
            break

        context_str += f"### Projeto: {project_dir}\n"

        # Tenta ler Blueprint e Roadmap primeiro (Suporte a v3 e legado)
        priority_prefixes = ["Blueprint", "Roadmap_de_Necessidades", "Sprints"]

        # Coleta arquivos que começam com os prefixos de governança
        for entry in os.listdir(p_path):
            if any(entry.startswith(p) and entry.endswith(".md") for p in priority_prefixes):
                pf_path = os.path.join(p_path, entry)
                # M-11: arquivo cujo realpath sai da raiz (ex.: symlink de
                # arquivo) não é lido nem injetado no contexto.
                if not path_within_root(pf_path, root_real):
                    continue
                try:
                    text = ler_texto_do_usuario(pf_path, 8000)
                    context_str += f"--- {entry} ---\n{text}\n"
                except Exception as e:
                    logger.debug(f"read_local_context: falha ao ler {pf_path}: {e}")

        # Adiciona árvore de arquivos resumida
        parts: list = []
        _scan_project(p_path, parts, depth=0, max_depth=1, root_real=root_real) # Reduzido para depth 1 para economizar tokens
        tree_text = "\n".join(parts)
        if len(tree_text) > 4000:
            tree_text = tree_text[:4000] + "...(truncado)"
        context_str += f"Estrutura:\n{tree_text}\n\n"

    if len(context_str) > max_chars:
        context_str = context_str[:max_chars] + "\n\n... (Contexto truncado para caber na janela da IA)"

    _context_cache[cache_key] = {"data": context_str, "ts": agora}
    return context_str


def _scan_project(path: str, parts: list, depth: int, max_depth: int, root_real: str):
    """Escaneia recursivamente um projeto até max_depth, listando arquivos e lendo textos relevantes.

    M-11: `root_real` é `os.path.realpath` da raiz (PROJECTS_PATH), calculado
    UMA vez em `read_local_context`. Antes de recursar num dir ou abrir um
    arquivo, validamos o realpath da entrada contra `root_real` via
    `path_within_root` — assim uma junction/symlink que aponte para fora da
    raiz não é descida nem lida (no Windows `os.path.islink` não acusa
    junction, então a guarda por realpath é a única defesa)."""
    ignore = {'.git', '.claude', '__pycache__', 'node_modules', '.cache', 'Versões antigas'}

    try:
        entries = sorted(os.listdir(path))
    except PermissionError:
        return

    for entry in entries:
        full = os.path.join(path, entry)
        # M-11: descarta qualquer entrada cujo realpath escape da raiz antes
        # de recursar ou abrir (junction/symlink apontando pra fora).
        if not path_within_root(full, root_real):
            continue
        if os.path.isdir(full):
            if entry not in ignore and depth < max_depth:
                parts.append(f"{'  ' * depth}📁 {entry}/")
                _scan_project(full, parts, depth + 1, max_depth, root_real)
        elif entry.endswith(('.txt', '.md')):
            try:
                size = os.path.getsize(full)
                if size < 80 * 1024:
                    content = ler_texto_do_usuario(full, 4000, errors="ignore")
                    parts.append(f"--- {entry} ---\n{content}")
            except Exception as e:
                logger.warning(f"Erro ao extrair texto de {full}: {e}")

        elif entry.endswith(('.py', '.js', '.ts')):
            parts.append(f"{'  ' * depth}📄 {entry}")
