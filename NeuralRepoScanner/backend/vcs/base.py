"""Interface abstrata e utilitários para provedores VCS (Sprint 17).

Cada provider concreto (Git, Hg, Svn, Bzr) implementa as mesmas operações:
detecção, clone e leitura de log. O orquestrador Reversa chama essas
operações sem precisar saber qual VCS está sendo usado.
"""
from __future__ import annotations

import locale
import logging
import os
import stat
import subprocess  # nosec B404 - wrapper de VCS (git/hg/svn/bzr) com args lista, sem shell=True
from abc import ABC, abstractmethod
from pathlib import Path

# M-22: guarda de contenção opcional para force_remove_dir. Reusa a mesma
# lógica de realpath + comparação por componente dos unpackers (Regra 27c).
from backend.unpackers.safe_extract import PathEscapeError, is_within_root

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------
# Helpers compartilhados
# ---------------------------------------------------------------------

def _decodificar_saida(dados) -> str:
    r"""Decodifica stdout/stderr de um binário VCS (vcs-sources#2).

    `subprocess.run(text=True)` sem `encoding` usava a codificação do LOCALE
    (cp1252 no Windows sem modo UTF-8): o `git` escreve UTF-8, e um byte
    0x81/0x8D/0x8F/0x90/0x9D (de 'Á', 'Í', '🐛', '📝'...) estourava na thread
    leitora — stdout vazio com returncode 0 — ou virava mojibake. Tenta UTF-8
    estrito primeiro (git e a maioria das saídas); se não for UTF-8 válido,
    usa o codepage do sistema (hg/svn/bzr no Windows escrevem nele) e, em
    último caso, UTF-8 com substituição. Fins de linha como no modo texto
    (CRLF/CR -> LF). `str` (mock de teste) passa direto.
    """
    if dados is None:
        return ""
    if isinstance(dados, str):
        return dados
    try:
        texto = dados.decode("utf-8")
    except UnicodeDecodeError:
        try:
            # getencoding(): codepage REAL do sistema, mesmo em modo UTF-8.
            texto = dados.decode(locale.getencoding())
        except (UnicodeDecodeError, LookupError):
            texto = dados.decode("utf-8", errors="replace")
    return texto.replace("\r\n", "\n").replace("\r", "\n")


def run_cmd(
    cmd: list[str],
    timeout: int = 180,
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """Wrapper sobre `subprocess.run` com captura de stdout/stderr e tratamento
    de timeout + binário ausente. Não levanta — devolve um `CompletedProcess`
    para o caller interpretar `returncode` e mensagens.

    Args:
        cmd: comando como lista (sem `shell=True`).
        timeout: limite em segundos antes de abortar (returncode 124).
        cwd: diretório de trabalho opcional.
        env: ambiente opcional. `None` (default) herda o ambiente do processo
            atual — retrocompatível. Quando fornecido, é usado como `env=` no
            `subprocess.run` (defesa em profundidade: o caller pode endurecer
            variáveis como `GIT_ALLOW_PROTOCOL`/`GIT_TERMINAL_PROMPT`).

    Returncodes:
        - 0..n: o que o processo retornou
        - 124: timeout
        - 127: binário não encontrado no PATH (uniformiza Linux/Windows)

    stdout/stderr voltam como `str`, decodificados por `_decodificar_saida`
    (UTF-8, senão o codepage do sistema) — nunca pelo locale do processo.
    """
    try:
        # cmd e lista (sem shell=True); binarios git/hg/svn/bzr confiaveis em PATH local
        res = subprocess.run(  # nosec B603 B607
            cmd,
            capture_output=True,
            timeout=timeout,
            cwd=str(cwd) if cwd else None,
            env=env,
        )
        return subprocess.CompletedProcess(
            args=res.args, returncode=res.returncode,
            stdout=_decodificar_saida(res.stdout), stderr=_decodificar_saida(res.stderr),
        )
    except subprocess.TimeoutExpired as e:
        return subprocess.CompletedProcess(
            args=cmd, returncode=124, stdout=_decodificar_saida(e.stdout), stderr=f"Timeout após {timeout}s",
        )
    except (FileNotFoundError, OSError) as e:
        # Binário não está no PATH — comportamento esperado em air-gapped
        # para hg/svn/bzr quando não foram instalados.
        return subprocess.CompletedProcess(
            args=cmd, returncode=127, stdout="", stderr=f"Binário não encontrado: {e}",
        )


def force_remove_dir(path: Path, confine_under: "Path | None" = None) -> None:
    """Remove diretórios mesmo com arquivos read-only (.git/objects no Windows).

    Args:
        path: diretório a remover recursivamente.
        confine_under: M-22 — guarda opcional de contenção. Quando fornecido,
            `path` é resolvido (realpath) e validado contra essa raiz via
            `is_within_root` ANTES de qualquer remoção; se `path` escapar da
            raiz, a função aborta com `PathEscapeError` sem apagar nada. Isso
            blinda os call-sites que recebem `target_path` derivado de entrada
            externa (ex: nome de repo) contra um `rmtree` fora do workspace.
            `None` (default) preserva o comportamento histórico — sem checagem,
            byte-idêntico ao código anterior — para manter retrocompatibilidade.
            O wiring nos providers (git/hg/svn/bzr) fica como melhoria opt-in.
    """
    import shutil

    if confine_under is not None:
        # is_within_root resolve symlinks/junctions de ambos os lados via
        # realpath e compara por componente — barra `..`, paths absolutos e
        # junctions que apontem para fora da raiz.
        if not is_within_root(path, confine_under):
            raise PathEscapeError(
                f"force_remove_dir recusou remover {os.fspath(path)!r}: "
                f"fora da raiz confinada {os.fspath(confine_under)!r}."
            )

    def on_rm_error(func, p, exc_info):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception as e:
            logger.warning(f"force_remove_dir: falha em {p}: {e}")

    shutil.rmtree(path, onerror=on_rm_error)


# ---------------------------------------------------------------------
# Interface abstrata
# ---------------------------------------------------------------------

class VCSProvider(ABC):
    """Contrato comum para todos os provedores VCS.

    Subclasses devem definir:
    - `name`: identificador curto (`git`, `hg`, `svn`, `bzr`)
    - `binary`: nome do executável esperado no PATH
    - `dir_marker`: nome do diretório que sinaliza a presença do VCS num clone (`.git`, `.hg`, etc.)
    """

    name: str = ""
    binary: str = ""
    dir_marker: str = ""

    # -----------------------------------------------------------------
    # Detecção
    # -----------------------------------------------------------------

    def is_installed(self) -> bool:
        """True se o binário responde a `<binary> --version` em < 5s."""
        if not self.binary:
            return False
        res = run_cmd([self.binary, "--version"], timeout=5)
        return res.returncode == 0

    def version(self) -> str:
        """Devolve a string de versão (primeira linha de `<binary> --version`)."""
        if not self.binary:
            return ""
        res = run_cmd([self.binary, "--version"], timeout=5)
        if res.returncode != 0:
            return ""
        linhas = (res.stdout or res.stderr or "").splitlines()
        return linhas[0].strip() if linhas else ""

    def detect_in_path(self, repo_dir: str | Path) -> bool:
        """True se `<repo_dir>/<dir_marker>` existir."""
        if not self.dir_marker:
            return False
        return (Path(repo_dir) / self.dir_marker).exists()

    @abstractmethod
    def matches_url(self, url: str) -> bool:
        """Heurística por padrão de URL. Retorna True se o provider acha que
        consegue clonar essa URL. Pode haver overlap entre providers — quem
        decide é o detector pela ordem de prioridade."""

    # -----------------------------------------------------------------
    # Operações
    # -----------------------------------------------------------------

    @abstractmethod
    def clone(
        self,
        url: str,
        target_path: str | Path,
        depth: int = 200,
        credentials: dict[str, str] | None = None,
        timeout: int = 180,
    ) -> str:
        """Clona/checkout `url` em `target_path`. Devolve o path absoluto.

        Levanta `Exception` com mensagem clara se a operação falhar.
        Se `target_path` já existir, deve apagar antes (atomic clone).
        `credentials` opcional: {"username": "...", "password": "..."} para SVN privado.
        """

    @abstractmethod
    def log(self, repo_path: str | Path, max_entries: int = 80) -> list[str]:
        """Retorna lista de mensagens de commit/revisão (uma por entrada)."""
