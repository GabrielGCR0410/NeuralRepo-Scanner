"""Contencao de path compartilhada entre os unpackers (Sprint 1).

Espelha o sandbox de `_validate_local_path` (comparacao case-insensitive no
Windows via `os.path.normcase`, equivalente ao `.lower()` original) e o
padrao `skipped` de `archive_handler.py`: estas funcoes NAO decidem pular —
levantam `PathEscapeError` e o caller registra/pula.

Conter = o caminho resolvido e IGUAL a raiz OU comeca com `raiz + os.sep`.
A comparacao por componente (separador explicito) evita o falso-positivo de
`startswith` puro, em que `C:\\root_evil` "comecaria com" `C:\\root`.
"""
from __future__ import annotations

import contextvars
import os
from pathlib import Path


# --- Sprint 57: modo "código recuperado" (debundle/decompile) ---
# Repos de FONTE normal têm o código em src/ e build/dist/out são saída gerada
# (ruído) — por isso os walkers os podam. Mas ao analisar código RECUPERADO (saída
# do wakaru/webcrack/humanify de um app empacotado), o código real VIVE sob esses
# nomes (ex.: `.vite/build/...`). Este contextvar liga um modo em que os dirs de
# build-output deixam de ser podados — setado pelo router de ingestão local em torno
# do pipeline de RE, consultado por code_graph/local_surveyor.
_modo_codigo_recuperado: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_modo_codigo_recuperado", default=False
)

# Dirs que são SAÍDA DE BUILD: podados em repo de fonte normal, MANTIDOS em modo
# recuperado. Não inclui node_modules/.git/etc. (sempre ruído, mesmo recuperado).
_BUILD_OUTPUT_DIRS = frozenset({"dist", "build", "out", "bin", "obj", ".next", ".nuxt"})


def set_recovered_code_mode(ativo: bool):
    """Liga/desliga o modo 'código recuperado'. Devolve token p/ reset_recovered_code_mode()."""
    return _modo_codigo_recuperado.set(bool(ativo))


def reset_recovered_code_mode(token) -> None:
    try:
        _modo_codigo_recuperado.reset(token)
    except (ValueError, LookupError):
        pass


def is_recovered_code_mode() -> bool:
    return _modo_codigo_recuperado.get()


def filtrar_ignore_para_modo(ignore):
    """Em modo recuperado, remove os dirs de build-output de `ignore` (o código
    recuperado vive sob eles). Fora do modo → devolve `ignore` intacto (no-op,
    regressão zero p/ repo de fonte normal). Aceita set/frozenset/list."""
    if not is_recovered_code_mode():
        return ignore
    return {d for d in ignore if d not in _BUILD_OUTPUT_DIRS}


class PathEscapeError(Exception):
    """Um membro tentaria escrever FORA da raiz de destino (path escape)."""


def is_within_root(child: str | os.PathLike, root: str | os.PathLike) -> bool:
    """True se `child` esta contido na raiz `root` (ambos via realpath).

    Resolve symlinks com `os.path.realpath` e compara de forma
    case-insensitive no Windows (`os.path.normcase`). Conter inclui ser
    igual a propria raiz.
    """
    child_real = os.path.normcase(os.path.realpath(child))
    root_real = os.path.normcase(os.path.realpath(root))

    if child_real == root_real:
        return True
    # Garante separador no final da raiz para comparar por componente:
    # "<root><sep>..." e nunca "<root>_evil".
    prefixo = root_real if root_real.endswith(os.sep) else root_real + os.sep
    return child_real.startswith(prefixo)


def safe_join(dest_root: str | os.PathLike, member_name: str | os.PathLike) -> Path:
    """Junta `member_name` a `dest_root` exigindo que o resultado fique contido.

    Resolve o caminho FINAL com `.resolve()` (parents symlink ja
    materializados sao seguidos), entao valida via `is_within_root`. Se o
    membro escapar (`..`, caminho absoluto, symlink que sai da raiz),
    levanta `PathEscapeError`. O caller decide pular e registrar.
    """
    root_resolved = Path(dest_root).resolve()
    candidate = (root_resolved / member_name).resolve()

    if not is_within_root(candidate, root_resolved):
        raise PathEscapeError(
            f"Membro escaparia da raiz de destino: {member_name!r}"
        )
    return candidate


def prune_walk_dirs(
    dirs: list[str], walk_root: str | os.PathLike, root_real: str, ignore
) -> None:
    """Poda `dirs[:]` IN-PLACE durante um `os.walk`: descarta pastas em `ignore`,
    qualquer diretorio cujo realpath escape de `root_real` E qualquer diretorio
    que seja um REDIRECIONAMENTO (junction/symlink) mesmo apontando para dentro.

    No Windows uma junction (`mklink /J`) NAO acusa `os.path.islink` e o
    `os.walk` DESCE nela mesmo com `followlinks=False`; podar por realpath
    durante o walk e a unica defesa que barra a recursao para fora da raiz.
    `root_real` deve ser `os.path.realpath(raiz)`, calculado UMA vez antes do
    walk. Compartilhado por code_graph, local_surveyor e os walkers dos agentes
    (defesa-em-profundidade uniforme, Regra 27c).

    agents-b#20: uma junction de volta para a raiz (ou para um ancestral/irmao
    DENTRO dela) passava no teste de contencao e o walk recursava ate o limite de
    reparse points — o mesmo arquivo coletado dezenas de vezes (com duas, a arvore
    dobrava a cada nivel e o walk travava). Diretorio cujo realpath NAO e a sua
    posicao logica sob o realpath do `walk_root` e um redirecionamento: nao e
    seguido — o equivalente do `followlinks=False` do POSIX. O conteudo real
    continua sendo percorrido pelo caminho de verdade (quando esta na raiz).
    """
    walk_real = os.path.normcase(os.path.realpath(str(walk_root)))
    mantidos = []
    for d in dirs:
        if d in ignore:
            continue
        d_real = os.path.realpath(os.path.join(str(walk_root), d))
        if not is_within_root(d_real, root_real):
            continue  # escapa da raiz (junction/symlink para fora)
        if os.path.normcase(d_real) != os.path.join(walk_real, os.path.normcase(d)):
            continue  # redirecionamento DENTRO da raiz: laco/duplicata
        mantidos.append(d)
    dirs[:] = mantidos


def path_within_root(path: str | os.PathLike, root_real: str) -> bool:
    """Guarda per-arquivo: True se o realpath de `path` esta contido em
    `root_real`. Barra symlink-DE-ARQUIVO que aponta para fora da raiz — o
    complemento da poda de diretorios em `prune_walk_dirs`."""
    return is_within_root(os.path.realpath(path), root_real)
