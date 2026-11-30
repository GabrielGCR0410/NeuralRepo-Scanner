"""Reconhecimento determinístico de uma pasta local arbitrária (Sprint 19).

Antes do ScoutAgent (que usa LLM), o LocalSurveyor faz a varredura "barata":
- Árvore de diretórios (com filtros)
- Detecção de tipo (`web | cli | mobile | pipeline | library | skill | documents | mixed`)
- Inventário de assets, configs, docs soltos, schemas de banco, API specs
- Detecção de VCS (Git/Hg/SVN/Bazaar — reusa Sprint 17)

O resultado é um dict `local_survey` que enriquece o prompt do Scout e dos
agentes seguintes, permitindo Blueprint pertinente mesmo quando a pasta
não tem `README.md` nem estrutura padrão de projeto.
"""
from __future__ import annotations

import hashlib
import logging
import os
import posixpath
import re
import unicodedata
from pathlib import Path
from typing import Any

from backend.unpackers.safe_extract import (
    path_within_root,
    prune_walk_dirs,
    filtrar_ignore_para_modo,
)

logger = logging.getLogger(__name__)

# Pendência 4 — teto de tamanho do token de path (`safe_local_path`). O token
# nomeia `_reversa_sdd/<token>/` e os dirs `asar_<token>`/`decomp_<token>`; um
# caminho profundíssimo gerava token enorme e aproximava o limite de path do
# Windows ao compor `sdd_base/<token>/Inventario_Binario.md`. Cap determinístico
# e INJETIVO (sufixo de hash quando trunca). Tokens curtos (a maioria) não mudam.
SAFE_LOCAL_PATH_MAX_LEN = 200

# D-1: dependência OPCIONAL para enriquecer metadados de executáveis PE
# (.exe/.dll). O sistema é air-gapped; se 'pefile' não estiver instalado,
# caímos no parsing básico do header PE (apenas confirmação MZ/PE) sem
# quebrar nada — version e signed ficam None nesse fallback.
try:  # pragma: no cover - caminho depende do ambiente
    import pefile  # type: ignore
    _HAS_PEFILE = True
except ImportError:  # pragma: no cover - ambiente air-gapped sem a lib
    pefile = None  # type: ignore
    _HAS_PEFILE = False


# ---------------------------------------------------------------------
# Constantes
# ---------------------------------------------------------------------

_IGNORE_DIRS = {
    ".git", ".hg", ".svn", ".bzr",
    "node_modules", "__pycache__", ".reversa", "venv", ".venv", "env",
    "dist", "build", ".next", ".nuxt", "out", "target", "bin", "obj",
    "coverage", ".pytest_cache", ".mypy_cache", ".cache",
    ".idea", ".vscode", ".gradle",
}

_CODE_EXTS_BY_LANG = {
    "python": (".py",),
    "javascript": (".js", ".jsx", ".mjs", ".cjs"),
    "typescript": (".ts", ".tsx"),
    "go": (".go",),
    "rust": (".rs",),
    "java": (".java",),
    "csharp": (".cs",),
    "cpp": (".cpp", ".cc", ".cxx", ".hpp", ".hh"),
    "c": (".c", ".h"),
    "ruby": (".rb",),
    "php": (".php",),
    "kotlin": (".kt",),
    "swift": (".swift",),
    "sql": (".sql",),
    "shell": (".sh", ".bash"),
    "powershell": (".ps1",),
    "html": (".html", ".htm"),
    "css": (".css", ".scss", ".sass", ".less"),
    "vue": (".vue",),
    "svelte": (".svelte",),
}

_ASSET_EXTS = {
    "images": (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico", ".tiff"),
    "videos": (".mp4", ".webm", ".mov", ".avi", ".mkv"),
    "audios": (".mp3", ".wav", ".ogg", ".flac", ".m4a"),
    "fonts":  (".ttf", ".otf", ".woff", ".woff2", ".eot"),
}

# D-1: extensões de artefatos binários / compilados reconhecidas pelo MODO
# BINÁRIO. Arquivos com essas extensões NÃO são lidos como texto; recebem
# extração de metadados dedicada (tamanho, versão PE, assinatura, strings).
_BINARY_EXTS = {
    ".exe", ".dll", ".so", ".dylib", ".bin", ".msi", ".pdb", ".lib",
    ".pyd", ".sys", ".ocx", ".drv", ".node", ".wasm", ".class", ".jar",
    ".a", ".o",
}

# D-1: subconjunto de extensões que são candidatas a formato PE (Windows).
_PE_CANDIDATE_EXTS = {".exe", ".dll", ".sys", ".ocx", ".drv", ".pyd"}

# D-2: quantos bytes iniciais ler para extrair strings notáveis de um binário
# (proteção contra binários gigantes — só as primeiras dezenas de KB).
_BINARY_SCAN_BYTES = 64 * 1024
# D-2: limite de strings notáveis retornadas por binário.
_NOTABLE_STRINGS_LIMIT = 10
# D-2: regex de strings ASCII imprimíveis com ao menos 6 caracteres.
_PRINTABLE_RE = re.compile(rb"[\x20-\x7e]{6,}")
# D-2: padrões úteis para filtrar as strings (versões, URLs http, libs/exes).
_NOTABLE_RE = re.compile(
    r"(https?://|\bv?\d+\.\d+(?:\.\d+)+\b|[\w\-]+\.(?:dll|exe|so|dylib))",
    re.IGNORECASE,
)

_DOC_EXTS = (".md", ".rst", ".adoc", ".txt", ".docx", ".pdf", ".odt")
_CONFIG_PATTERNS = (
    re.compile(r"^\.env(\..+)?$", re.IGNORECASE),
    re.compile(r"^config(\.|$)", re.IGNORECASE),
    re.compile(r"^settings(\.|$)", re.IGNORECASE),
    re.compile(r"^appsettings(\..+)?\.json$", re.IGNORECASE),
    re.compile(r"\.toml$", re.IGNORECASE),
    re.compile(r"\.ini$", re.IGNORECASE),
    re.compile(r"\.cfg$", re.IGNORECASE),
    re.compile(r"^pyproject\.toml$", re.IGNORECASE),
    # Sprint 60 (lacuna #4): família Spring Boot. `application.yml` era o único
    # arquivo de config citado no doc da Sprint 19 que nenhum padrão pegava —
    # projeto Java/Kotlin ficava com `configs: []` mesmo tendo configuração
    # explícita, e o Blueprint saía sem a Seção 12 (Configuração e Variáveis).
    # Cobre também `.yaml`/`.properties` e os perfis (`application-prod.yml`),
    # que são o mesmo arquivo em outra convenção. Âncora `^application` evita
    # falso positivo com qualquer `*.yml` do repo (workflows, docker-compose...).
    re.compile(r"^application(-[\w.]+)?\.(ya?ml|properties)$", re.IGNORECASE),
)

_DB_SCHEMA_PATTERNS = (
    (re.compile(r"\.sql$", re.IGNORECASE), "sql"),
    (re.compile(r"\.prisma$", re.IGNORECASE), "prisma"),
    (re.compile(r"\.dbml$", re.IGNORECASE), "dbml"),
    (re.compile(r"(^|/)models?\.py$", re.IGNORECASE), "orm-python"),
    (re.compile(r"(^|/)migrations?/", re.IGNORECASE), "migrations"),
    (re.compile(r"(^|/)schema(\.|$)", re.IGNORECASE), "schema-generic"),
)

# ---------------------------------------------------------------------
# Sprint 60 (lacuna #6) — detecção de Skill FORA da raiz
# ---------------------------------------------------------------------
# Até aqui só marcador na RAIZ classificava. Isso deixava de fora os dois casos
# reais mais comuns: (a) a Skill descrita por `prompts/agent.md`, sem manifesto
# na raiz; (b) o ZIP/pasta que é um PACOTE de skills (`skills/<nome>/SKILL.md`).
# Nos dois, o alvo era analisado como aplicação comum e o Blueprint saía sem a
# seção de Skill.
#
# Marcador FORTE: nome específico o bastante para valer em qualquer subpasta.
_SKILL_MARKERS_FORTES = ("skill.md", "skill.json", "tool.json", "agent.json",
                         "agent.yaml", "agent.yml")
# Marcador FRACO: nome genérico — só conta DENTRO de uma pasta de prompts, senão
# qualquer repositório com um `agent.md` viraria "Skill".
_SKILL_MARKERS_PROMPT = ("agent.md", "skill.md", "system.md", "instructions.md")
_DIRS_PROMPTISH = ("prompts", "prompt", "instructions", "agents", "skills")
# Profundidade máxima do marcador (0 = raiz). 2 cobre `skills/<nome>/SKILL.md`
# sem varrer a árvore inteira atrás de falso positivo.
_SKILL_MAX_DEPTH = 2

_API_SPEC_PATTERNS = (
    (re.compile(r"(^|/)openapi(\..+)?$", re.IGNORECASE), "openapi"),
    (re.compile(r"(^|/)swagger(\..+)?$", re.IGNORECASE), "swagger"),
    (re.compile(r"\.proto$", re.IGNORECASE), "protobuf"),
    (re.compile(r"\.graphql$", re.IGNORECASE), "graphql"),
    (re.compile(r"\.gql$", re.IGNORECASE), "graphql"),
)


# ---------------------------------------------------------------------
# Auto-detecção de tipo
# ---------------------------------------------------------------------

def _detect_project_type(root: Path, files: list[Path], lang_counts: dict[str, int]) -> str:
    """Retorna 'web' | 'cli' | 'mobile' | 'pipeline' | 'library' | 'skill' | 'documents' | 'mixed'."""
    names_root = {f.name.lower() for f in files if f.parent == root}
    all_names_set = set()
    for f in files:
        try:
            rel = f.relative_to(root)
            all_names_set.add(str(rel).lower().replace("\\", "/"))
        except ValueError:
            continue

    has = lambda name: name in names_root
    contains = lambda needle: any(needle in n for n in all_names_set)

    # Skill (mais específico)
    if has("skill.md") or has("skill.json") or has("tool.json") or has("agent.json"):
        return "skill"

    # Mobile
    if (has("androidmanifest.xml") or has("info.plist") or has("pubspec.yaml")
            or has("package.swift") or contains("ios/info.plist")):
        return "mobile"

    # Pipeline (de dados). brokers#19: `.github/workflows/` é CI — quase toda
    # lib/app tem — e a substring 'dags/' casava 'mydags/'; só marcadores de
    # orquestrador na raiz e a pasta `dags/` da raiz (convenção do Airflow).
    if (has("airflow.cfg") or any(n.startswith("dags/") for n in all_names_set)
            or has("dagster.yaml") or has("prefect.yaml")):
        return "pipeline"

    # Web
    if (has("index.html") and (has("package.json") or contains("src/"))) \
            or has("next.config.js") or has("next.config.ts") \
            or has("vite.config.js") or has("vite.config.ts") \
            or has("nuxt.config.js") or has("nuxt.config.ts"):
        return "web"

    # CLI (entry point scripts)
    def _root_file_contains(fname: str, marker: str) -> bool:
        try:
            return marker in (root / fname).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return False

    if has("main.go") or has("main.rs") \
            or (has("pyproject.toml") and _root_file_contains("pyproject.toml", "[project.scripts]")) \
            or (has("cargo.toml") and _root_file_contains("cargo.toml", "[[bin]]")):
        return "cli"

    # Library / projetos com build-manifest. Inclui Java Maven/Gradle
    # (pom.xml, build.gradle[.kts], settings.gradle[.kts]): sem reconhecer esse
    # layout, um repo FONTE Java com um .jar vendorizado teria project_type
    # "mixed" e o classifier (source-dominance) o rotearia como JAVA → Inventário
    # em vez do pipeline de fonte. Mapeá-lo para "library" dá um project_type
    # reconhecido e preserva a regressão zero do fluxo source.
    if has("pyproject.toml") or has("setup.py") or has("cargo.toml") \
            or has("pom.xml") or has("build.gradle") or has("build.gradle.kts") \
            or has("settings.gradle") or has("settings.gradle.kts") \
            or (has("package.json") and not has("index.html")):
        return "library"

    # Documents — 80%+ docs, <20% código
    total_code = sum(lang_counts.values())
    total_files = len(files)
    if total_files > 0:
        ratio_code = total_code / total_files
        if ratio_code < 0.1 and total_files >= 3:
            return "documents"

    return "mixed"


# ---------------------------------------------------------------------
# Árvore Markdown
# ---------------------------------------------------------------------

def _build_tree_md(root: Path, max_depth: int = 3, max_entries_per_dir: int = 40) -> str:
    """Constrói representação Markdown da árvore (3 níveis, top-N por dir).

    brokers#18: como o walk do inventário (M-11), descarta entradas cujo
    realpath sai da raiz — antes uma junction (que não acusa `islink`) era
    seguida e nomes de arquivos de FORA da pasta apareciam no `tree_summary_md`.
    """
    lines: list[str] = []
    root_real = os.path.realpath(root)

    def _walk(d: Path, depth: int, prefix: str = ""):
        if depth > max_depth:
            return
        try:
            entries = sorted(d.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except (PermissionError, OSError):
            return
        entries = [e for e in entries
                   if e.name not in _IGNORE_DIRS and path_within_root(e, root_real)]
        shown = entries[:max_entries_per_dir]
        for e in shown:
            indent = "  " * depth
            if e.is_dir():
                lines.append(f"{indent}- 📁 **{e.name}/**")
                _walk(e, depth + 1, prefix=indent + "  ")
            else:
                lines.append(f"{indent}- 📄 {e.name}")
        if len(entries) > max_entries_per_dir:
            lines.append(f"{'  '*depth}- … (+{len(entries)-max_entries_per_dir} itens)")

    lines.append(f"- 📁 **{root.name}/**")
    _walk(root, 1)
    return "\n".join(lines)


# ---------------------------------------------------------------------
# Helpers de classificação
# ---------------------------------------------------------------------

def _lang_de(arquivo: Path) -> str | None:
    ext = arquivo.suffix.lower()
    for lang, exts in _CODE_EXTS_BY_LANG.items():
        if ext in exts:
            return lang
    return None


def _is_loose_doc(arquivo: Path, root: Path) -> bool:
    """True se for documentação solta na raiz ou em `docs/`."""
    if arquivo.suffix.lower() not in _DOC_EXTS:
        return False
    try:
        rel = arquivo.relative_to(root).as_posix().lower()
    except ValueError:
        return False
    return rel.count("/") == 0 or rel.startswith("docs/") or rel.startswith("doc/")


def detectar_skills(root: Path, files: list[Path]) -> tuple[list[str], list[dict]]:
    """Acha Skills na raiz e em subpastas (Sprint 60, lacuna #6).

    Reaproveita a lista de arquivos JÁ coletada pelo walk — nenhuma varredura
    extra. Devolve `(skill_markers_da_raiz, skills_detectadas)`, onde
    `skills_detectadas` é `[{"path": "<dir relativo>", "markers": [...]}]` com
    `"."` representando a própria raiz. `skill_markers` continua sendo só os
    marcadores de RAIZ (nomes puros), preservando o contrato anterior.
    """
    markers_raiz: list[str] = []
    por_dir: dict[str, list[str]] = {}

    for f in files:
        try:
            rel = f.relative_to(root).as_posix()
        except ValueError:
            continue
        profundidade = rel.count("/")
        if profundidade > _SKILL_MAX_DEPTH:
            continue

        nome = f.name.lower()
        dir_rel = rel.rsplit("/", 1)[0] if profundidade else "."
        dir_pai = dir_rel.rsplit("/", 1)[-1].lower() if dir_rel != "." else ""

        eh_marcador = nome in _SKILL_MARKERS_FORTES or (
            nome in _SKILL_MARKERS_PROMPT and dir_pai in _DIRS_PROMPTISH
        )
        if not eh_marcador:
            continue

        # Marcador dentro de `prompts/` descreve a Skill que MORA no diretório
        # acima — é a pasta do projeto que é a Skill, não a pasta de prompts.
        if dir_pai in _DIRS_PROMPTISH and dir_rel != ".":
            dono = dir_rel.rsplit("/", 1)[0] if "/" in dir_rel else "."
        else:
            dono = dir_rel

        por_dir.setdefault(dono, [])
        if f.name not in por_dir[dono]:
            por_dir[dono].append(f.name)
        if dir_rel == "." and f.name not in markers_raiz:
            markers_raiz.append(f.name)

    skills = [{"path": d, "markers": sorted(m)} for d, m in sorted(por_dir.items())]
    return markers_raiz, skills


def _classify_asset(arquivo: Path) -> str | None:
    ext = arquivo.suffix.lower()
    for tipo, exts in _ASSET_EXTS.items():
        if ext in exts:
            return tipo
    return None


def _is_config(arquivo: Path) -> bool:
    nome = arquivo.name
    return any(p.search(nome) for p in _CONFIG_PATTERNS)


def _classify_db_schema(arquivo: Path, root: Path) -> str | None:
    try:
        rel = "/" + arquivo.relative_to(root).as_posix()
    except ValueError:
        rel = "/" + arquivo.name
    for pattern, kind in _DB_SCHEMA_PATTERNS:
        if pattern.search(rel):
            return kind
    return None


def _classify_api_spec(arquivo: Path, root: Path) -> str | None:
    try:
        rel = "/" + arquivo.relative_to(root).as_posix()
    except ValueError:
        rel = "/" + arquivo.name
    for pattern, kind in _API_SPEC_PATTERNS:
        if pattern.search(rel):
            return kind
    return None


# ---------------------------------------------------------------------
# MODO BINÁRIO (D-1, D-2): metadados de .exe/.dll/.bin/... sem ler como texto
# ---------------------------------------------------------------------

def _is_binary(arquivo: Path) -> bool:
    """D-1: True se a extensão pertence ao conjunto de artefatos binários."""
    return arquivo.suffix.lower() in _BINARY_EXTS


def _is_pe_header(head: bytes) -> bool:
    """D-1: confirma assinatura PE via header (MZ + offset e_lfanew → 'PE\\0\\0').

    Usado como fallback quando a lib opcional `pefile` não está disponível.
    Apenas CONFIRMA que o arquivo é um executável PE; não extrai versão.
    """
    # Todo executável Windows começa com 'MZ' (DOS stub).
    if len(head) < 0x40 or head[:2] != b"MZ":
        return False
    # e_lfanew (offset do header PE) fica em 0x3C, little-endian (4 bytes).
    pe_offset = int.from_bytes(head[0x3C:0x40], "little")
    if pe_offset <= 0 or pe_offset + 4 > len(head):
        return False
    return head[pe_offset:pe_offset + 4] == b"PE\x00\x00"


def _extract_notable_strings(blob: bytes) -> list[str]:
    """D-2: extrai strings ASCII imprimíveis úteis (versões, URLs, libs).

    Filtra por padrões informativos (`_NOTABLE_RE`), deduplica preservando
    ordem e limita a `_NOTABLE_STRINGS_LIMIT`. Nunca propaga exceção.
    """
    notable: list[str] = []
    seen: set[str] = set()
    for match in _PRINTABLE_RE.finditer(blob):
        try:
            text = match.group().decode("ascii", "ignore").strip()
        except Exception:  # pragma: no cover - decode defensivo
            continue
        if not text or text in seen:
            continue
        # Mantém apenas strings com padrões realmente informativos.
        if _NOTABLE_RE.search(text):
            seen.add(text)
            notable.append(text)
            if len(notable) >= _NOTABLE_STRINGS_LIMIT:
                break
    return notable


def _pe_version_via_pefile(arquivo: Path) -> dict[str, Any]:
    """D-1: lê versão e presença de assinatura digital via `pefile` (se houver).

    Retorna sempre um dict válido. Qualquer falha (binário inválido, lib
    ausente) é absorvida — `is_pe`/`version`/`signed` ficam com defaults.
    """
    info: dict[str, Any] = {"is_pe": False, "version": None, "signed": None}
    if not _HAS_PEFILE:  # pragma: no cover - depende do ambiente
        return info
    pe = None
    try:
        pe = pefile.PE(str(arquivo), fast_load=True)
        info["is_pe"] = True
        # Versão a partir do VS_FIXEDFILEINFO (quando presente no recurso).
        pe.parse_data_directories()
        ffi = getattr(pe, "VS_FIXEDFILEINFO", None)
        if ffi:
            fixed = ffi[0] if isinstance(ffi, list) else ffi
            ms, ls = fixed.FileVersionMS, fixed.FileVersionLS
            info["version"] = (
                f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
            )
        # Assinatura digital: Security Directory (cert table) preenchido.
        sec = pe.OPTIONAL_HEADER.DATA_DIRECTORY[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_SECURITY"]
        ]
        info["signed"] = bool(sec.VirtualAddress and sec.Size)
    except Exception:  # pefile lança em binários inválidos/truncados.
        # Nunca derruba o survey: metadados são best-effort.
        pass
    finally:
        if pe is not None:
            try:
                pe.close()
            except Exception:  # pragma: no cover - close defensivo
                pass
    return info


def _extract_binary_metadata(arquivo: Path, root: Path | None = None) -> dict[str, Any]:
    """D-1/D-2: extrai metadados de um arquivo binário SEM crashar.

    Coleta tamanho, confirmação/versão PE (via `pefile` quando disponível, ou
    parsing básico do header como fallback), presença de assinatura digital e
    algumas strings imprimíveis notáveis. Binários NUNCA são lidos como texto.
    Qualquer falha de I/O ou parsing é absorvida — o retorno é sempre um dict.

    Args:
        arquivo: caminho do binário.
        root: raiz do survey (opcional); se informada, adiciona `path` relativo.
    """
    ext = arquivo.suffix.lower()
    meta: dict[str, Any] = {
        "name": arquivo.name,
        "extension": ext,
        "size": 0,
        "size_human": "0B",
        "is_pe": False,
        "version": None,
        "signed": None,
        "notable_strings": [],
    }
    if root is not None:
        try:
            meta["path"] = arquivo.relative_to(root).as_posix()
        except ValueError:
            meta["path"] = arquivo.name

    # Tamanho em bytes (proteção contra arquivo removido/sem permissão).
    try:
        meta["size"] = arquivo.stat().st_size
    except OSError:  # D-1: arquivo sumiu/sem acesso → mantém size 0.
        return meta
    meta["size_human"] = _human_size(meta["size"])

    # Lê apenas o início do arquivo (proteção contra binários gigantes).
    head = b""
    try:
        with arquivo.open("rb") as fh:
            head = fh.read(_BINARY_SCAN_BYTES)
    except OSError:  # D-1: falha de leitura não derruba o survey.
        return meta

    # Estratégia preferencial: pefile (metadados ricos). Fallback: header MZ/PE.
    if ext in _PE_CANDIDATE_EXTS and _HAS_PEFILE:
        pe_info = _pe_version_via_pefile(arquivo)
        meta["is_pe"] = pe_info["is_pe"]
        meta["version"] = pe_info["version"]
        meta["signed"] = pe_info["signed"]
    # Fallback/complemento: confirma PE pelo header; versão permanece None.
    if not meta["is_pe"] and _is_pe_header(head):
        meta["is_pe"] = True  # D-1: PE confirmado por header, sem versão.

    meta["notable_strings"] = _extract_notable_strings(head)
    return meta


def _human_size(num_bytes: int | float) -> str:
    """D-2: converte bytes em string legível (B, KB, MB, GB, TB)."""
    valor = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if valor < 1024:
            return f"{valor:.0f}{unit}" if unit == "B" else f"{valor:.1f}{unit}"
        valor /= 1024
    return f"{valor:.1f}TB"


# ---------------------------------------------------------------------
# Função principal
# ---------------------------------------------------------------------

def survey_local_directory(
    path: str | Path,
    recursivo: bool = True,
    incluir_assets: bool = True,
    max_files: int = 5000,
) -> dict[str, Any]:
    """Faz reconhecimento determinístico de uma pasta local arbitrária.

    Args:
        path: pasta a analisar (qualquer path acessível ao processo)
        recursivo: True (default) percorre toda a árvore; False só a raiz
        incluir_assets: True (default) inventaria imagens/vídeos/áudios/fontes
        max_files: corte de proteção para pastas gigantes (default 5000)

    Returns:
        dict `local_survey` consumido pelo Scout e pelos agentes seguintes.
        Em caso de path inválido, retorna `{"error": "..."}`.
    """
    root = Path(path).expanduser().resolve()
    if not root.exists():
        return {"error": f"Caminho não existe: {root}"}
    if not root.is_dir():
        return {"error": f"Caminho não é diretório: {root}"}

    # Coleta arquivos
    files: list[Path] = []
    truncated = False
    total_size = 0
    # Raiz real para conter o walk: no Windows uma junction (mklink /J) nao
    # acusa os.path.islink e o os.walk DESCE nela, lendo arquivos de fora da
    # raiz. Por isso podamos dirs[:] por realpath durante o walk.
    root_real = os.path.realpath(root)
    for r, dirs, fns in os.walk(root):
        # Poda: ignora pastas conhecidas E qualquer dir cujo realpath escape
        # da raiz (junction/symlink-de-diretorio apontando pra fora).
        prune_walk_dirs(dirs, r, root_real, filtrar_ignore_para_modo(_IGNORE_DIRS))
        for fn in fns:
            p = Path(r) / fn
            # Guarda per-arquivo: arquivo cujo realpath sai da raiz (ex.:
            # symlink de arquivo) nao entra no inventario.
            if not path_within_root(p, root_real):
                continue
            try:
                total_size += p.stat().st_size
            except OSError:
                pass
            files.append(p)
            if len(files) >= max_files:
                truncated = True
                break
        if truncated or not recursivo:
            break

    # Classificações
    lang_counts: dict[str, int] = {}
    loose_docs: list[dict] = []
    configs: list[dict] = []
    db_schemas: list[dict] = []
    api_specs: list[dict] = []
    assets: dict[str, list[str]] = {k: [] for k in _ASSET_EXTS}
    icons: list[str] = []
    binaries_detected: list[dict] = []  # D-1: metadados do MODO BINÁRIO.

    for f in files:
        # Linguagens
        lang = _lang_de(f)
        if lang:
            lang_counts[lang] = lang_counts.get(lang, 0) + 1

        # Binários (D-1/D-2): extrai metadados sem ler o arquivo como texto.
        if _is_binary(f):
            binaries_detected.append(_extract_binary_metadata(f, root))

        # Loose docs (incluem README.* na raiz e qualquer coisa em docs/)
        if _is_loose_doc(f, root):
            try:
                loose_docs.append({
                    "path": str(f.relative_to(root).as_posix()),
                    "type": f.suffix.lower().lstrip("."),
                    "size": f.stat().st_size if f.exists() else 0,
                })
            except (ValueError, OSError):
                pass

        # Configs
        if _is_config(f):
            try:
                configs.append({
                    "path": str(f.relative_to(root).as_posix()),
                    "type": f.suffix.lower().lstrip(".") or f.name.lower(),
                })
            except ValueError:
                pass

        # Schemas de banco
        kind = _classify_db_schema(f, root)
        if kind:
            try:
                db_schemas.append({"path": str(f.relative_to(root).as_posix()), "kind": kind})
            except ValueError:
                pass

        # API specs
        kind_api = _classify_api_spec(f, root)
        if kind_api:
            try:
                api_specs.append({"path": str(f.relative_to(root).as_posix()), "kind": kind_api})
            except ValueError:
                pass

        # Assets
        if incluir_assets:
            tipo = _classify_asset(f)
            if tipo:
                try:
                    rel = str(f.relative_to(root).as_posix())
                except ValueError:
                    rel = f.name
                if tipo == "images" and ("icon" in rel.lower() or "favicon" in rel.lower()):
                    icons.append(rel)
                else:
                    assets[tipo].append(rel)

    assets["icons"] = icons

    # Detecção de VCS (reusa Sprint 17)
    vcs_detected = None
    try:
        from backend.vcs import detect_from_path
        vcs_detected = detect_from_path(root)
    except Exception as e:
        logger.debug(f"detect_from_path falhou: {e}")

    project_type = _detect_project_type(root, files, lang_counts)
    tree_summary_md = _build_tree_md(root, max_depth=3)

    # Sprint 20: marcadores específicos de Skill (independente do project_type heurístico)
    # Sprint 60 (lacuna #6): a detecção passou a alcançar subpastas — `skill_markers`
    # continua sendo só a raiz (contrato antigo) e `skills_detectadas` lista TODAS.
    skill_markers, skills_detectadas = detectar_skills(root, files)
    is_skill = bool(skill_markers or skills_detectadas) or project_type == "skill"

    # Coluna `fonte` (Sprint 20): valor sugerido para gravar em RepositorioAnalisado.
    # Quando o caller já souber que é HF, ele sobrescreve.
    fonte_sugerida = "local_skill" if is_skill else "local"

    return {
        "root_path": str(root),
        "project_type": project_type,
        "is_skill": is_skill,
        "skill_markers": skill_markers,
        # Sprint 60 (lacuna #6): cada Skill achada na árvore, com o diretório dono
        # ("." = raiz). É o que permite ao Blueprint documentar um PACOTE de skills.
        "skills_detectadas": skills_detectadas,
        "fonte_sugerida": fonte_sugerida,
        "tree_summary_md": tree_summary_md,
        "total_files": len(files),
        "total_size_bytes": total_size,
        "truncated": truncated,
        "vcs_detected": vcs_detected,
        "code_files_by_lang": lang_counts,
        "loose_docs": loose_docs[:60],
        "configs": configs[:30],
        "db_schemas": db_schemas[:40],
        "api_specs": api_specs[:20],
        "assets": {k: v[:50] for k, v in assets.items()},  # corta listas longas
        "binaries_detected": binaries_detected[:100],  # D-1: metadados PE/bin.
        "binary_count": len(binaries_detected),  # D-1: total de binários.
    }


def safe_local_path(path: str | Path) -> str:
    """Slug seguro para o caminho local — usado em `_reversa_sdd/local_<safe>/`.

    Colapsa componentes `..` antes de gerar o slug: sem isso, o token nao e
    injetivo — `D:/foo/../bar` e `D:/foo/bar` derivariam basenames distintos
    enquanto `..` literal poluiria o slug, e dois caminhos REALMENTE distintos
    poderiam colidir no mesmo `_reversa_sdd/<token>/`. So normalizamos quando
    `..` aparece como componente, preservando o comportamento historico de
    `./relative` -> `._relative` e de string vazia -> `anonymous`.

    brokers#20: ' ' e '/' viram '_' e ':'/acentos/símbolos somem, então
    'Tool X'/'Tool_X', 'a/b'/'a_b' e 'Ação'/'Ao' davam o MESMO token — e o
    `Inventario_Binario.md` de um programa sobrescrevia o do outro. Quando o
    caminho tem algo que o slug não distingue (espaço, '_' literal, caractere
    removido ou ':' fora do drive), o token ganha `_<sha1 do caminho>[:8]`;
    caminho só com [A-Za-z0-9.-], separadores e o 'X:' do drive não muda.

    Exemplos:
        D:/foo/bar           -> 'D_foo_bar'
        D:/foo/bar baz       -> 'D_foo_bar_baz_<hash>'
        /home/user/proj      -> 'home_user_proj'
        ./relative           -> '._relative'
        D:/foo/../bar        -> 'D_bar'
    """
    raw = str(path).strip()
    norm = raw.replace("\\", "/")
    # Colapsa '..' apenas quando presente (posixpath e determinístico cross-OS).
    if ".." in norm.split("/"):
        norm = posixpath.normpath(norm)
    s = norm.strip("/").strip("\\")
    s = s.replace("\\", "/").replace("/", "_").replace(":", "").replace(" ", "_")
    s = re.sub(r"[^A-Za-z0-9_.-]", "", s) or "anonymous"
    if re.search(r"[^A-Za-z0-9./-]", re.sub(r"^/?[A-Za-z]:(?=/|$)", "", norm)):
        h = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:8]  # nosec B324 - só unicidade do token
        s = f"{s}_{h}"
    # Pendência 4 — cap injetivo: trunca e anexa hash curto do slug COMPLETO, de
    # modo que dois caminhos longos distintos não colidam no mesmo token. Tokens
    # já dentro do teto (a esmagadora maioria) ficam byte-idênticos (regressão zero).
    if len(s) > SAFE_LOCAL_PATH_MAX_LEN:
        h = hashlib.sha1(s.encode("utf-8")).hexdigest()[:10]  # nosec B324 - não-cripto, só unicidade do token
        keep = SAFE_LOCAL_PATH_MAX_LEN - 1 - len(h)  # "_" + hash
        s = f"{s[:keep]}_{h}"
    return s


# Sprint 50 (Bloco A): nomes genéricos demais para identificar um programa —
# quando o nome amigável cai num destes, anexamos um hash curto do caminho para
# que dois programas distintos ("app", "setup"...) não colidam na mesma pasta.
_GENERIC_FRIENDLY_NAMES = {
    "app", "setup", "service", "installer", "install", "test", "tests",
    "src", "main", "index", "dist", "build", "bin", "out", "release",
    "program", "application", "client", "server",
}


def derive_friendly_name(
    path: str | Path,
    *,
    survey: dict | None = None,
    registry_display: str | None = None,
    package_name: str | None = None,
) -> str:
    """Deriva um nome AMIGÁVEL e legível para a pasta de artefatos de um scan local.

    Motivação (Sprint 50): scans locais nomeavam a pasta com o CAMINHO codificado
    (`safe_local_path`), gerando tokens ilegíveis no Explorer (ex.: um app Electron
    instalado virava `C_Program_Files_WindowsApps_<app>_1.12603..._x64__<id>`).
    Aqui derivamos um nome legível, mantendo a sanitização para o MESMO charset
    de path que `safe_local_path` produz — então o resultado continua seguro para
    compor `_reversa_sdd/<nome>/` e passa nos guards (`is_within_root`).

    Ordem de fallback (mais legível → menos):
      1. `registry_display` — DisplayName do registro (programas instalados)
      2. `package_name` — productName/name do package.json (Electron)
      3. basename do `path`
      4. `safe_local_path(path)` — token de caminho, NUNCA vazio

    Sanitiza acentos (NFD→ASCII) e troca qualquer caractere fora de
    `[A-Za-z0-9_.-]` por `_`. Nomes genéricos (`app`/`setup`/...) ganham sufixo
    `_<sha1(path)[:8]>` para unicidade entre programas distintos. Nunca vazio.
    """
    candidatos = [registry_display, package_name, Path(str(path)).name]
    base = ""
    for c in candidatos:
        c = (c or "").strip()
        if c:
            base = c
            break
    if not base:
        return safe_local_path(path)

    # Acentos → ASCII (legibilidade: "Configuração" → "Configuracao").
    base = unicodedata.normalize("NFD", base)
    base = "".join(ch for ch in base if unicodedata.category(ch) != "Mn")
    # Charset de path: tudo que não for [A-Za-z0-9_.-] vira '_'; colapsa repetições.
    base = re.sub(r"[^A-Za-z0-9_.-]+", "_", base).strip("_.")
    if not base:
        return safe_local_path(path)

    if base.lower() in _GENERIC_FRIENDLY_NAMES:
        h = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:8]  # nosec B324 - só unicidade
        base = f"{base}_{h}"

    if len(base) > SAFE_LOCAL_PATH_MAX_LEN:
        h = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:10]  # nosec B324 - só unicidade
        keep = SAFE_LOCAL_PATH_MAX_LEN - 1 - len(h)
        base = f"{base[:keep]}_{h}"
    return base
