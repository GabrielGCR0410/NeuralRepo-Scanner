"""Router: pipeline de Engenharia Reversa (Sprint 23, Onda 9).

15 endpoints organizados em 4 grupos:
1. **Operações sobre artefatos**: open_folder, artifacts/{repo}, uninstall, reset, export_diagrams
2. **Disparo de análise**: analyze (URL), analyze_local (path), scan_local (path arbitrário),
   upload_archive (ZIP), analyze/{owner}/{repo}/{focus_path} (path-param), analyze_by_id/{id}, batch
3. **Consulta**: status/{repo}, agents_help, chat/{repo}
4. **(diagnose ficou em routers/diagnose.py — Sprint 22)**

Os runners pesados (`_reversa_url_runner`, `_reversa_local_runner`,
`_local_scan_runner`, `_reversa_batch_runner`, `_reversa_single_runner`)
continuam em `app.py` por dependerem do orquestrador completo. Late imports
evitam ciclo.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import re
import tempfile
import threading
import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from backend.database import RepositorioAnalisado, get_db
from backend.services.auth import require_admin  # M-1: gate de efeito pesado
from backend.state import active_tasks, campos_de_alvo, find_active_task_for

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/reversa", tags=["reversa"])

# Resposta para quem pede o Blueprint (ou o PDF dele) de um repositório que não
# passou pela Engenharia Reversa. Não cita o caminho da pasta no disco.
_MSG_SEM_BLUEPRINT = ("Blueprint não encontrado: este repositório ainda não passou pela Engenharia "
                      "Reversa. Rode a Engenharia Reversa para gerar o Blueprint e o PDF.")


# ---------------------------------------------------------------------
# Reversa Local UI — autorização de pasta em runtime (admin)
# ---------------------------------------------------------------------
# Roots autorizados em tempo de execução pelo endpoint `/authorize_path`.
# Cada entrada já vem lower+resolved (mesmo formato dos roots de
# `_validate_local_path`), pronta para a comparação `_sob_root`. Vazio no boot:
# nenhuma pasta extra é liberada até um admin autorizar explicitamente.
# IMPORTANTE: é um set MUTÁVEL e reatribuível-in-place (.clear()/.update()) — a
# fixture de teste faz snapshot/restore por cima dele; NÃO recrie em funções.
_RUNTIME_ALLOWED_ROOTS: set[str] = set()


def _sob_root(alvo: str, root: str) -> bool:
    """`alvo` é o próprio `root` ou está abaixo dele (ambos lower+resolved).

    Igualdade ou prefixo + UM separador. Etapa 4 (reversa-router#13): uma raiz de
    drive resolvida já termina no separador (`c:\\`); o antigo `root + os.sep`
    virava `c:\\\\` e nenhuma subpasta casava — autorizar `C:\\` (ou configurá-lo em
    REVERSA_ALLOWED_ROOTS/PROJECTS_PATH) respondia sucesso e não liberava nada.
    """
    return alvo == root or alvo.startswith(root.rstrip("\\/") + os.sep)


def _resolver_roots(candidatos: list[str]) -> list[str]:
    """Resolve uma lista de paths candidatos para lower+resolved.

    Roots que não resolvem são ignorados (falha fechada: uma pasta que nem
    existe no host não precisa entrar em nenhuma lista). Formato idêntico ao de
    `_RUNTIME_ALLOWED_ROOTS`, pronto para a comparação `_sob_root`.
    """
    resolvidos: list[str] = []
    for bruto in candidatos:
        try:
            resolvido = Path(bruto).expanduser().resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            # Falha fechada: um root que não resolve é simplesmente ignorado.
            continue
        resolvidos.append(str(resolvido).lower())
    return resolvidos


# Raízes de SISTEMA do POSIX (Linux/macOS) que nunca podem ser autorizadas: guardam
# configuração e segredos da máquina (`/etc`), a home do root, pseudo-filesystems e
# o boot. `/usr` e `/opt` FICAM DE FORA de propósito: é onde moram os programas
# instalados, que são justamente o caso de uso do seletor de reversa.
_RAIZES_POSIX_CRITICAS = ("/etc", "/root", "/proc", "/sys", "/dev", "/boot", "/var")

# Pastas de credenciais dentro da home do usuário, em qualquer sistema. Um scan
# aqui despejaria chaves SSH/GPG e tokens de nuvem dentro de um Blueprint.
_PASTAS_DE_CREDENCIAIS = (
    ".ssh", ".aws", ".gnupg", ".kube", ".docker", ".azure", ".gcloud",
    os.path.join(".config", "gcloud"), os.path.join(".config", "gh"),
)


def _contem(raiz: str, alvo: str) -> bool:
    """`raiz` é o próprio `alvo` ou um ancestral dele (ambos lower+resolved)."""
    return _sob_root(alvo, raiz)


def _build_authorize_denylist() -> list[str]:
    """Resolve as pastas críticas do SO que NUNCA podem ser autorizadas.

    Negação de SUBÁRVORE: a raiz E tudo abaixo dela ficam proibidos (ex.:
    `C:\\Windows` e qualquer subpasta, `/etc` e qualquer subpasta).

    Cobre os três grupos, em qualquer sistema operacional:
    1. Windows — `%SystemRoot%`, `System32` e a lixeira do drive de sistema.
    2. POSIX — `_RAIZES_POSIX_CRITICAS` (`/etc`, `/root`, `/proc`, ...).
    3. Credenciais na home do usuário — `_PASTAS_DE_CREDENCIAIS` (`~/.ssh`, ...).

    Antes esta lista era montada SÓ a partir de variáveis de ambiente do Windows
    (`SystemRoot`/`SystemDrive`). Em Linux, que é o alvo do Dockerfile, essas
    variáveis não existem e a lista saía VAZIA: nenhuma pasta era protegida e
    `authorize_path` liberava `/etc` ou `/root` para o `scan_local` ler.

    WindowsApps NÃO entra aqui — é uma raiz-CONTÊINER (ver
    `_build_authorize_container_roots`), porque o seletor de programas instalados
    precisa autorizar a subpasta de UM app.

    Exceção deliberada: uma raiz que CONTENHA o diretório temporário do sistema é
    descartada. No macOS o temp fica sob `/var/folders/...`, e negar `/var` inteiro
    bloquearia a análise de pastas temporárias legítimas (inclusive os workspaces
    de upload e as pastas da suíte de testes).
    """
    candidatos: list[str] = []

    # 1. Windows
    system_root = os.environ.get("SystemRoot")  # ex: C:\Windows
    if system_root:
        candidatos.append(system_root)
        candidatos.append(os.path.join(system_root, "System32"))
    system_drive = os.environ.get("SystemDrive")  # ex: C:
    if system_drive:
        # SystemDrive costuma vir sem barra final (ex: "C:"); normalizamos para
        # que o join produza "C:\$Recycle.Bin" em vez de "C:$Recycle.Bin".
        candidatos.append(os.path.join(system_drive + os.sep, "$Recycle.Bin"))

    # 2. POSIX (só faz sentido onde esses caminhos existem de fato)
    if os.name != "nt":
        candidatos.extend(_RAIZES_POSIX_CRITICAS)

    # 3. Credenciais na home do usuário (qualquer SO)
    try:
        home = Path.home()
    except (OSError, RuntimeError):
        home = None
    if home is not None:
        candidatos.extend(str(home / sub) for sub in _PASTAS_DE_CREDENCIAIS)

    resolvidos = _resolver_roots(candidatos)

    # Nunca negar uma raiz que contenha o diretório temporário do sistema.
    try:
        temp = str(Path(tempfile.gettempdir()).resolve()).lower()
    except (OSError, RuntimeError, ValueError):
        return resolvidos
    return [r for r in resolvidos if not _contem(r, temp)]


def _build_authorize_container_roots() -> list[str]:
    """Raízes-CONTÊINER: a pasta-raiz NÃO pode ser autorizada inteira, mas uma
    SUBPASTA específica dentro dela PODE.

    `C:\\Program Files\\WindowsApps` guarda TODOS os apps MSIX/Store (centenas de
    pacotes, incluindo componentes do sistema). Autorizar a raiz exporia a árvore
    inteira ao pipeline; autorizar a subpasta de UM app (ex.:
    `...\\WindowsApps\\<app>_1.x_x64__...`) é exatamente o caso de uso do seletor
    de programas instalados. Por isso a raiz é negada e as subpastas liberadas.

    Coerência de segurança: hoje já se alcança essa subpasta autorizando o pai
    `C:\\Program Files` (permitido de propósito para reversa de programas
    instalados), então liberar a subpasta específica não amplia a superfície já
    atingível — só destrava o fluxo do botão da UI sem exigir autorizar todo o
    `Program Files`.

    Mesma lógica vale para as raízes de topo em POSIX: autorizar `/` liberaria o
    disco inteiro de uma vez (e a denylist de subárvore não pode conter `/`, que
    é ancestral de tudo), enquanto `/opt/MeuApp` é um alvo legítimo. `/home` e
    `/Users` seguem a regra: a pasta de UM usuário pode ser autorizada, o
    diretório que guarda todos eles não.
    """
    candidatos: list[str] = []
    program_files = os.environ.get("ProgramFiles")  # ex: C:\Program Files
    if program_files:
        candidatos.append(os.path.join(program_files, "WindowsApps"))
    if os.name != "nt":
        candidatos.extend(("/", "/home", "/Users", "/mnt", "/media", "/opt", "/usr"))
    try:
        candidatos.append(str(Path.home()))  # a home em si, não o que há dentro
    except (OSError, RuntimeError):
        pass
    return _resolver_roots(candidatos)


# Denylist de SUBÁRVORE: pastas críticas do SO (raiz + descendentes). É uma list
# MUTÁVEL e reatribuível-in-place ([:]) — a fixture de teste e o monkeypatch a
# substituem; NÃO recrie em funções.
_AUTHORIZE_DENYLIST: list[str] = _build_authorize_denylist()

# Raízes-CONTÊINER: SÓ a raiz é negada; subpastas específicas são autorizáveis
# (ex.: um app da Store sob WindowsApps). Mesma disciplina de mutabilidade.
_AUTHORIZE_CONTAINER_ROOTS: list[str] = _build_authorize_container_roots()


# ---------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------

class OpenFolderRequest(BaseModel):
    url: str
    # Etapa 3 (frontend#3): pasta de artefatos já conhecida pelo card (basename de
    # `reversa_artifacts_dir`). Opcional — sem ela, a pasta sai da URL.
    repo_name: str | None = None


class ReversaLocalRequest(BaseModel):
    """Disparo do pipeline Reversa em um diretorio local sem clonagem."""
    path: str
    doc_level: str = "blueprint_only"  # Sprint 25.1: default = só 1 documento
    focus_path: str | None = None  # Sprint 18: subpasta dentro de `path`
    acknowledged_size_warning: bool = False  # Sprint 30
    force_provider: str | None = None  # Sprint 30
    force_model: str | None = None  # modelo escolhido pelo usuário (top-5 ou livre)


class ScanLocalRequest(BaseModel):
    """Sprint 19: análise profunda de pasta local arbitrária com LocalSurveyor.

    Diferentemente de `ReversaLocalRequest`:
    - Aceita qualquer pasta (não exige estar sob PROJECTS_PATH)
    - Roda o LocalSurveyor (determinístico) antes do pipeline Reversa
    - Salva artefatos em `_reversa_sdd/local_<safe_path>/`
    """
    path: str
    recursivo: bool = True
    doc_level: str = "blueprint_only"  # Sprint 25.1: default = só 1 documento
    incluir_assets: bool = True
    max_files: int = 5000


class ReversaAnalyzeRequest(BaseModel):
    """Disparo do pipeline Reversa por URL com nivel de documentacao configuravel.

    - Sprint 17: campos `vcs` ("auto" | "git" | "hg" | "svn" | "bzr")
      e `credentials` ({"username","password"}) para SVN/Hg privados.
    - Sprint 18: campo `focus_path` para análise de subpasta em monorepos.
    - Sprint 25.1: `doc_level` agora aceita "blueprint_only" (default) — gera
      APENAS o `Blueprint_Reversa_<repo>.md` consolidado + code_graph.json.
      Outros valores: "essencial", "completo", "detalhado" — geram 15+ arquivos.
    - Sprint 30: `acknowledged_size_warning` — quando True, pula o advisor
      de complexidade e dispara o pipeline direto. False (default) → backend
      avalia tamanho/complexidade e pode retornar um aviso recomendando cloud.
    """
    url: str
    doc_level: str = "blueprint_only"  # Sprint 25.1: default = só 1 documento
    vcs: str = "auto"
    credentials: dict[str, str] | None = None
    focus_path: str | None = None
    acknowledged_size_warning: bool = False  # Sprint 30
    force_provider: str | None = None  # Sprint 30: força provider específico
    force_model: str | None = None  # modelo escolhido pelo usuário (top-5 ou livre)


class ReversaBatchRequest(BaseModel):
    """Disparo em lote do pipeline Reversa para repositorios ja analisados."""
    doc_level: str = "completo"
    max_repos: int = 0
    only_pending: bool = True


class ReversaQueueRequest(BaseModel):
    """Fila de Engenharia Reversa para uma LISTA especifica de repositorios (por ID),
    tipicamente selecionados nos resultados da busca."""
    repo_ids: list[int] = []
    doc_level: str = "completo"


class ReversaChatRequest(BaseModel):
    """Pergunta livre sobre um repositorio analisado, respondida com base no
    knowledge graph + Blueprint.

    M-RT-2 (anti-DoS): o endpoint /api/reversa/chat nao exige auth e dispara
    inferencia no Ollama. Sem teto, um atacante podia enviar pergunta gigante
    e `max_tokens` enorme para esgotar GPU/CPU/contexto do modelo. Os limites
    abaixo (via Pydantic Field) sao validados ANTES de qualquer chamada LLM.
    """
    pergunta: str = Field(..., min_length=1, max_length=4000)
    max_tokens: int = Field(800, ge=1, le=2048)


# ---------------------------------------------------------------------
# Grupo 1: operações sobre artefatos
# ---------------------------------------------------------------------

def _basename_artefatos(caminho: str | None) -> str:
    """Nome da pasta (último componente) de um `reversa_artifacts_dir` gravado no
    banco. Aceita `\\` e `/` em qualquer SO: o banco guarda caminhos do Windows."""
    partes = [p for p in re.split(r"[\\/]+", (caminho or "").strip()) if p]
    return partes[-1] if partes else ""


def _resolver_pasta_artefatos(orch, url: str, repo_name: str | None = None):
    """Pasta de artefatos Reversa de um repositório → `(nome, pasta | None, parecidas)`.

    Ordem: `repo_name` informado pelo card (basename de `reversa_artifacts_dir`),
    se a pasta existir; senão a IDENTIDADE do pipeline para a URL
    (`resolver_identidade`: homônimos de owners diferentes têm pastas distintas,
    `<repo>__<owner>`). Variantes aceitas: a mesma pasta com outra caixa e a
    análise focada (`<repo>__<foco>`) cujos artefatos são da MESMA fonte.

    Etapa 3 (reversa-router#1): o antigo fuzzy por substring (`alvo in nome or
    nome in alvo`) abria a pasta de OUTRO repositório (`node` para `node-fetch`,
    `gitreverse` para `GIT`) e o endpoint respondia 200 — no banco real, 37 repos
    abriam a pasta errada. Pastas só PARECIDAS voltam como sugestão (`parecidas`),
    nunca são abertas. Só lê o disco.
    """
    from backend.reversa_orchestrator import _mesma_fonte

    if repo_name:
        pasta = orch.sdd_base / repo_name
        if pasta.is_dir():
            return repo_name, pasta, []
    nome = orch.resolver_identidade(url)
    pasta = orch.sdd_base / nome
    if pasta.is_dir():
        return nome, pasta, []
    alvo = nome.lower()
    exatas: list[Path] = []
    parecidas: list[str] = []
    if orch.sdd_base.is_dir():
        for p in sorted(orch.sdd_base.iterdir()):
            if not p.is_dir():
                continue
            atual = p.name.lower()
            if atual == alvo:
                exatas.append(p)  # mesma pasta, outra caixa (FS case-sensitive)
            elif atual.startswith(alvo + "__") and _mesma_fonte(orch._fonte_dos_artefatos(p.name), url):
                exatas.append(p)  # análise focada da MESMA fonte
            elif alvo in atual or atual in alvo:
                parecidas.append(p.name)
    if len(exatas) == 1:
        return exatas[0].name, exatas[0], []
    return nome, None, [p.name for p in exatas] + parecidas


@router.post("/open_folder")
def open_reversa_folder(request: OpenFolderRequest,
                        _admin: None = Depends(require_admin)):
    """Abre no Explorer do Windows a pasta de artefatos Reversa do repositorio.

    A pasta é resolvida por `_resolver_pasta_artefatos` (identidade do pipeline,
    sem fuzzy por substring). Sem pasta: 404 com a sugestão de gerar via
    /api/reversa/analyze — pastas parecidas só entram no texto, nunca são abertas.
    """
    from backend.reversa_orchestrator import get_default_orchestrator
    orch = get_default_orchestrator()
    if request.repo_name:
        _validate_repo_name_safe(request.repo_name)
    repo_name, folder, parecidas = _resolver_pasta_artefatos(orch, request.url, request.repo_name)
    if folder is None:
        sugestao = (
            f"Pasta Reversa nao encontrada para '{repo_name}'. "
            "Use POST /api/reversa/analyze (com a URL) ou /api/reversa/batch para gerar a documentacao."
        )
        if parecidas:
            sugestao += " Pastas similares: " + ", ".join(parecidas[:5])
        raise HTTPException(status_code=404, detail=sugestao)
    arquivos_validos = [p for p in folder.iterdir() if p.is_file() and p.stat().st_size > 200]
    try:
        # os.startfile e Windows-only, padrao do SO para abrir pasta no Explorer
        os.startfile(str(folder))  # nosec B606
    except AttributeError:
        pass  # nosec B110 - non-Windows OS sem startfile, segue retornando metadados via JSON
    return {
        "status": "ok",
        "path": str(folder),
        "arquivos": sorted(p.name for p in folder.iterdir() if p.is_file()),
        "arquivos_com_conteudo": len(arquivos_validos),
        "alerta": (
            "Pasta existe mas a maioria dos arquivos esta vazia ou foi gerada com placeholders. "
            "Considere disparar POST /api/reversa/analyze_by_id/<id> para gerar artefatos completos."
            if len(arquivos_validos) < 3 else None
        ),
    }


@router.post("/identity")
def reversa_identity(request: OpenFolderRequest):
    """Etapa 3 (frontend#3 / reversa-router#9): pasta de artefatos Reversa de um
    repositório, pela MESMA resolução do open_folder — só lê, não abre nada.

    O card do histórico endereça PDF / AI Prompt / esclarecimentos pelo nome da
    PASTA (basename de `reversa_artifacts_dir`): `repo.nome` é o nome de exibição
    escolhido pelo LLM ('node-rapids' para a pasta `node`) e dava 400/404. Linhas
    antigas, sem `reversa_artifacts_dir`, perguntam a pasta aqui.
    Devolve `{repo_name, existe, pastas_similares}`.
    """
    from backend.reversa_orchestrator import get_default_orchestrator
    if request.repo_name:
        _validate_repo_name_safe(request.repo_name)
    nome, pasta, parecidas = _resolver_pasta_artefatos(
        get_default_orchestrator(), request.url, request.repo_name)
    return {"repo_name": nome, "existe": pasta is not None, "pastas_similares": parecidas[:5]}


# Caracteres que o Windows proíbe em nome de pasta (a mesma lista de
# `_safe_repo_name`, no orquestrador) e controles. Inclui os separadores `/` e `\`:
# o token é UM componente de caminho, nunca um caminho.
_RE_REPO_NAME_PROIBIDO = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# Etapa 4 (reversa-router#14): nomes de DISPOSITIVO do Windows (`CON`, `nul`,
# `aux.txt`, `COM1`...) — em qualquer caixa; comparado com o nome ANTES do 1º ponto
# (o Windows ignora a extensão e os espaços antes dela). Não são pastas comuns: o
# Explorer e a maioria das ferramentas não os abre/apaga.
_RE_NOME_DE_DISPOSITIVO = re.compile(
    r"CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]", re.IGNORECASE)


def _validate_repo_name_safe(repo_name: str) -> str:
    """Valida o nome de uma pasta de artefatos usado em path param.

    Sprint 38 (DAST): sem validação, `../../../etc/passwd` fazia o
    `sdd_base / repo_name` montar qualquer path do filesystem (information
    disclosure via 404/200 + leak da mensagem de erro com path absoluto).

    Etapa 3 (reversa-router#10): a regra era uma ALLOWLIST de charset
    (`[A-Za-z0-9._-]`), mas o pipeline nomeia a pasta de uma análise LOCAL com o
    nome cru do diretório ('Projeto Secretária', 'IA Anticorrupção' — 16 dos 37
    projetos reais): esses artefatos ficavam inalcançáveis em todos os endpoints
    (400), inclusive no rename, o único jeito de consertar o nome. Agora a regra é
    estrutural: UM componente de caminho (sem separadores, `..`, `:`/drive nem os
    caracteres que o Windows proíbe), sem `.`/espaço no fim (o Windows os
    descarta — seria um apelido de outra pasta) e CONTIDO em `sdd_base` por
    realpath (`is_within_root`, pega junction/symlink que saia do sandbox).
    Espaço, acento e Unicode passam. Nomes NOVOS: `_validate_new_repo_name`.
    Etapa 4 (reversa-router#14): nomes de dispositivo do Windows também saem.
    """
    if not repo_name or not repo_name.strip():
        raise HTTPException(status_code=400, detail="repo_name não pode ser vazio.")
    if (len(repo_name) > 200 or _RE_REPO_NAME_PROIBIDO.search(repo_name)
            or repo_name != repo_name.rstrip(" .")
            or _RE_NOME_DE_DISPOSITIVO.fullmatch(repo_name.split(".", 1)[0].rstrip(" "))):
        raise HTTPException(status_code=400, detail="repo_name inválido.")
    # Defensivo extra: rejeita `..` em qualquer posição
    if ".." in repo_name:
        raise HTTPException(status_code=400, detail="repo_name não pode conter `..`.")
    from backend.reversa_orchestrator import get_default_orchestrator
    from backend.unpackers.safe_extract import is_within_root
    base = get_default_orchestrator().sdd_base
    if not is_within_root(base / repo_name, base):
        raise HTTPException(status_code=400, detail="repo_name fora do sandbox Reversa.")
    return repo_name


def _validate_new_repo_name(new_name: str) -> str:
    """Valida o nome NOVO de uma pasta de artefatos (rename / accept_update).

    Continua na allowlist estrita da Sprint 38 (`[A-Za-z0-9._-]{1,200}`, sem `..`):
    o rename existe para levar uma pasta a um token seguro — criar nomes com
    espaço/acento não é preciso. Aplica também as regras de `_validate_repo_name_safe`.
    """
    if not new_name or not new_name.strip():
        raise HTTPException(status_code=400, detail="repo_name não pode ser vazio.")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", new_name):
        raise HTTPException(status_code=400, detail="repo_name inválido (use apenas letras, dígitos, _, -, .).")
    return _validate_repo_name_safe(new_name)


@router.get("/artifacts/{repo_name}")
def reversa_artifacts(repo_name: str):
    """Lista os artefatos Reversa disponiveis para um repositorio, com tamanho e timestamp."""
    repo_name = _validate_repo_name_safe(repo_name)
    from backend.reversa_orchestrator import get_default_orchestrator
    orch = get_default_orchestrator()
    folder = orch.sdd_base / repo_name
    if not folder.exists():
        # Mensagem genérica: não vaza o path absoluto do sandbox (Sprint 38)
        raise HTTPException(status_code=404, detail="Pasta Reversa nao encontrada para este repositório.")
    arquivos = []
    for p in sorted(folder.iterdir()):
        if not p.is_file():
            continue
        st = p.stat()
        arquivos.append({
            "nome": p.name,
            "bytes": st.st_size,
            "modificado_em": datetime.datetime.fromtimestamp(st.st_mtime).isoformat(),
            "tem_conteudo": st.st_size > 200,
        })
    com_conteudo = sum(1 for a in arquivos if a["tem_conteudo"])
    return {
        "repo_name": repo_name,
        "path": str(folder),
        "total_arquivos": len(arquivos),
        "com_conteudo": com_conteudo,
        "completo": com_conteudo >= 10,
        "arquivos": arquivos,
    }


@router.get("/status/{repo_name}")
def reversa_status(repo_name: str):
    """Retorna o estado atual do pipeline para um repositorio."""
    repo_name = _validate_repo_name_safe(repo_name)  # H-RT-1: sanitiza path-param
    from backend.reversa_orchestrator import get_default_orchestrator
    return get_default_orchestrator().get_status(repo_name)


@router.get("/synthetic_prompt/{repo_name}")
def reversa_synthetic_prompt(repo_name: str, mode: str = "quick"):
    """Sprint 35: gera prompt sintético a partir do Blueprint para colar em IDEs com AI.

    Inspirado em `gitreverse` (Vercel). Lê o Blueprint que já existe em
    `_reversa_sdd/<repo>/Blueprint_Reversa_<repo>.md` e condensa em UM prompt
    curto e conversacional pronto para Cursor/Claude Code/Codex/Cursor.

    Modos:
      - `quick` (default, ~50ms): transformação determinística. Sem LLM.
      - `llm` (5-15s): pede ao LLM para reescrever o quick em tom conversacional.
        Se LLM falhar, devolve o quick como fallback (`fallback_reason` preenchido).
    """
    repo_name = _validate_repo_name_safe(repo_name)  # H-RT-1: sanitiza path-param
    from backend.reversa_orchestrator import get_default_orchestrator
    from backend.services.synthetic_prompt import generate

    if mode not in ("quick", "llm"):
        raise HTTPException(status_code=400, detail=f"mode inválido: {mode}. Use 'quick' ou 'llm'.")

    orch = get_default_orchestrator()
    sdd = orch.sdd_base / repo_name
    blueprint_path = sdd / f"Blueprint_Reversa_{repo_name}.md"
    if not blueprint_path.exists():
        raise HTTPException(status_code=404,
                              detail=_MSG_SEM_BLUEPRINT)

    result = generate(blueprint_path, repo_name, mode=mode)
    return result.to_dict()


@router.get("/blueprint/{repo_name}/pdf")
def reversa_blueprint_pdf(repo_name: str):
    """Sprint 33.D: exporta o Blueprint do repo em PDF.

    Procura `_reversa_sdd/<repo>/Blueprint_Reversa_<repo>.md`, converte via
    WeasyPrint (fallback reportlab) e devolve o PDF como anexo.

    Etapa 4 (services-misc#12): cada request renderiza num temporário PRÓPRIO na
    pasta e responde com os bytes que ele renderizou. Antes todos gravavam direto
    em `Blueprint_Reversa_<repo>.pdf` e o `FileResponse` servia esse arquivo
    enquanto outro export do mesmo Blueprint o truncava: 200 com PDF vazio ou
    cortado. A cópia ao lado do Blueprint é trocada por `os.replace` (nunca fica
    meio-escrita); se ela estiver bloqueada (aberta num leitor no Windows,
    somente-leitura), o download sai do render novo assim mesmo (services-misc#21).
    """
    repo_name = _validate_repo_name_safe(repo_name)  # H-RT-1: sanitiza path-param
    from urllib.parse import quote
    from fastapi.responses import Response
    from backend.reversa_orchestrator import get_default_orchestrator
    from backend.services.pdf_exporter import md_to_pdf, can_export

    orch = get_default_orchestrator()
    sdd = orch.sdd_base / repo_name
    md_file = sdd / f"Blueprint_Reversa_{repo_name}.md"
    if not md_file.exists():
        raise HTTPException(status_code=404,
                              detail=_MSG_SEM_BLUEPRINT)

    avail = can_export()
    if not avail.get("any"):
        raise HTTPException(status_code=501,
                              detail="Nenhum backend PDF instalado. Execute: pip install weasyprint")

    pdf_path = sdd / f"Blueprint_Reversa_{repo_name}.pdf"
    tmp_pdf = sdd / f".Blueprint_Reversa_{repo_name}.{uuid.uuid4().hex[:12]}.pdf.tmp"
    md_text = md_file.read_text(encoding="utf-8", errors="ignore")
    try:
        result = md_to_pdf(md_text, tmp_pdf, title=f"Blueprint Reversa — {repo_name}")
        if not result.get("success"):
            raise HTTPException(status_code=500, detail=result.get("error", "Falha desconhecida no export PDF"))
        conteudo = tmp_pdf.read_bytes()
        try:
            os.replace(tmp_pdf, pdf_path)
        except OSError as e:
            logger.warning("PDF do Blueprint '%s' gerado, mas a cópia na pasta não foi atualizada "
                           "(arquivo aberto/somente-leitura?): %s", repo_name, e)
    finally:
        try:
            tmp_pdf.unlink(missing_ok=True)
        except OSError:
            pass

    # Content-Disposition como o FileResponse monta (RFC 5987 para nomes não-ASCII).
    nome = f"Blueprint_Reversa_{repo_name}.pdf"
    nome_q = quote(nome)
    disposicao = (f'attachment; filename="{nome}"' if nome_q == nome
                  else f"attachment; filename*=utf-8''{nome_q}")
    return Response(content=conteudo, media_type="application/pdf",
                    headers={"Content-Disposition": disposicao})


# ---------------------------------------------------------------------
# Sprint 26 (Bloco 3): Clarificações interativas
# ---------------------------------------------------------------------

class ClarifyAnswersRequest(BaseModel):
    """Respostas do usuário às clarifications: {id_da_pergunta: texto_resposta}."""
    answers: dict[str, str]


@router.get("/clarify/{repo_name}")
def reversa_clarify_get(repo_name: str):
    """Retorna as clarifications (perguntas + respostas atuais) de um repo."""
    repo_name = _validate_repo_name_safe(repo_name)  # H-RT-1: sanitiza path-param
    from backend.reversa_orchestrator import get_default_orchestrator
    return get_default_orchestrator().get_clarifications(repo_name)


@router.post("/clarify/{repo_name}")
def reversa_clarify_post(repo_name: str, request: ClarifyAnswersRequest,
                         _admin: None = Depends(require_admin)):
    """Aplica respostas do usuário ao clarifications.json e persiste.

    Etapa 4 (reversa-router#18): arquivo ausente → 404; arquivo que EXISTE mas está
    corrompido ou com formato inesperado (lista no topo, itens que não são objetos)
    → 422 com o motivo, sem regravar nada. Antes: o corrompido virava 404 "não
    encontrado" e o formato inesperado, 500 (AttributeError no orquestrador).
    """
    repo_name = _validate_repo_name_safe(repo_name)  # H-RT-1: sanitiza path-param
    from backend.reversa_orchestrator import get_default_orchestrator
    orch = get_default_orchestrator()
    try:
        result = orch.apply_clarifications(repo_name, request.answers)
    except (AttributeError, TypeError):
        # O loop do orquestrador assume {"clarifications": [{...}, ...]}; a exceção
        # sai antes da gravação, então o arquivo fica intacto.
        raise HTTPException(
            status_code=422,
            detail="clarifications.json com formato inesperado: esperado um objeto com a "
                   "lista 'clarifications' de perguntas (objetos com 'id').",
        )
    if result.get("error"):
        existe = (orch.sdd_base / repo_name / "clarifications.json").is_file()
        raise HTTPException(status_code=422 if existe else 404, detail=result["error"])
    return result


@router.delete("/uninstall/{repo_name}")
def reversa_uninstall(repo_name: str, _admin: None = Depends(require_admin)):
    """Remove artefatos Reversa e checkpoint de um repositorio."""
    repo_name = _validate_repo_name_safe(repo_name)  # H-RT-1: sanitiza path-param
    from backend.reversa_orchestrator import get_default_orchestrator
    return get_default_orchestrator().uninstall(repo_name)


class RenameRequest(BaseModel):
    """Sprint 50 (Bloco A): corpo do POST /rename — o novo nome legível da pasta."""
    new_name: str


def _rename_db_identity(db, old_name: str, new_name: str, novo_dir: str | None = None) -> int:
    """Atualiza o `nome` (e `reversa_artifacts_dir`) das linhas do histórico que
    apontavam para a identidade antiga. Retorna quantas linhas mudaram.

    Repos de scan LOCAL não têm linha no banco (só artefatos) → retorna 0 sem erro.
    Repos de URL têm; mantemos `nome` coerente com a pasta renomeada para o card e
    o cruzamento `_fonte_por_repo` da busca não perderem a referência.

    Etapa 3 (xcut-contracts#10): a linha é da identidade quando a PASTA registrada
    (basename de `reversa_artifacts_dir`) é a renomeada; `nome` só decide nas linhas
    sem pasta registrada (legadas). Antes casava só por `nome` — o nome de exibição
    do LLM diverge da pasta em 48/542 linhas reais, que ficavam apontando para a
    pasta velha, enquanto uma linha de MESMO nome e outra pasta era renomeada — e
    trocava o nome no caminho INTEIRO por `str.replace`. O caminho novo é `novo_dir`
    (a pasta renomeada) quando informado.
    """
    candidatas = db.query(RepositorioAnalisado).filter(or_(
        RepositorioAnalisado.nome == old_name,
        RepositorioAnalisado.reversa_artifacts_dir.contains(old_name),  # pré-filtro
    )).all()
    rows = []
    for r in candidatas:
        pasta = _basename_artefatos(r.reversa_artifacts_dir)
        if pasta == old_name or (not pasta and r.nome == old_name):
            rows.append(r)
    for r in rows:
        r.nome = new_name
        if r.reversa_artifacts_dir:
            partes = re.split(r"([\\/]+)", r.reversa_artifacts_dir.rstrip("\\/"))
            r.reversa_artifacts_dir = novo_dir or "".join(partes[:-1] + [new_name])
    if rows:
        db.commit()
    return len(rows)


@router.post("/rename/{repo_name}")
def reversa_rename(repo_name: str, request: RenameRequest, _admin: None = Depends(require_admin)):
    """Sprint 50 (Bloco A): renomeia a IDENTIDADE de um repo para um nome legível.

    Move a pasta de artefatos + Blueprint + state (atômico, fail-secure via
    `rename_reversa_identity`), atualiza o `nome` no banco quando há linha (repos
    de URL) e reindexa a busca trigram para o novo nome. Gateado por
    `require_admin` (efeito pesado no disco). Ambos os nomes são sanitizados: a
    origem pode ter espaço/acento (pasta de análise local); o destino, não.
    """
    repo_name = _validate_repo_name_safe(repo_name)
    new_name = _validate_new_repo_name(request.new_name)
    from backend.reversa_orchestrator import get_default_orchestrator
    orch = get_default_orchestrator()

    try:
        res = orch.rename_reversa_identity(repo_name, new_name)
    except ValueError as e:
        # destino já existe / origem inexistente / token que escaparia do sandbox
        raise HTTPException(status_code=400, detail=str(e))

    # DB: atualiza o nome das linhas do histórico (se houver). Best-effort: uma
    # falha aqui não desfaz a renomeação física já concluída.
    db_updated = 0
    try:
        from backend.database import SessionLocal
        db = SessionLocal()
        try:
            db_updated = _rename_db_identity(db, repo_name, new_name, str(orch.sdd_base / new_name))
        finally:
            db.close()
    except Exception as e:
        logger.warning("rename: falha ao atualizar o DB (%s -> %s): %s", repo_name, new_name, e)

    # Trigram: re-indexa o Blueprint já renomeado sob o novo nome (best-effort).
    try:
        from backend.trigram_index import update_index_for_repo
        update_index_for_repo(
            new_name, sdd_base=orch.sdd_base,
            index_dir=orch.trigram_index_dir(),
        )
    except Exception as e:
        logger.warning("rename: falha ao reindexar trigram para '%s': %s", new_name, e)

    return {**res, "db_rows_updated": db_updated}


# Formatos de saída do mermaid-cli (a extensão do `-o` escolhe o formato).
_FORMATOS_DIAGRAMA = ("svg", "png", "pdf")


@router.post("/export_diagrams/{repo_name}")
def reversa_export_diagrams(repo_name: str, fmt: str = "svg", _admin: None = Depends(require_admin)):
    """Exporta diagramas Mermaid via mermaid-cli (mmdc).

    Etapa 4 (reversa-router#12): `fmt` vai para o nome do arquivo de saída do mmdc
    (`diagrams/<doc>_<i>.<fmt>`) — sem allowlist, `?fmt=/../../x.svg` gravava fora
    de `diagrams/`. Agora só svg/png/pdf (400 antes de tocar o disco) e, como os
    demais endpoints com efeito em disco, `require_admin` (loopback + anti-CSRF: um
    POST só-query de outra origem era uma "simple request").
    """
    repo_name = _validate_repo_name_safe(repo_name)  # H-RT-1: sanitiza path-param
    fmt = (fmt or "").strip().lower()
    if fmt not in _FORMATOS_DIAGRAMA:
        raise HTTPException(status_code=400,
                            detail=f"fmt inválido. Use: {', '.join(_FORMATOS_DIAGRAMA)}.")
    from backend.reversa_orchestrator import get_default_orchestrator
    return get_default_orchestrator().export_diagrams(repo_name, fmt=fmt)


@router.get("/agents_help")
def reversa_agents_help_endpoint():
    """Retorna o catalogo de agentes Reversa."""
    from backend.reversa_orchestrator import agents_help
    return agents_help()


@router.post("/reset/{repo_name}")
def reversa_reset(repo_name: str, _admin: None = Depends(require_admin)):
    """Apaga apenas o checkpoint de um repositorio, forcando nova execucao."""
    repo_name = _validate_repo_name_safe(repo_name)  # H-RT-1: sanitiza path-param
    from backend.reversa_orchestrator import get_default_orchestrator
    removed = get_default_orchestrator().reset_state(repo_name)
    return {"repo_name": repo_name, "state_removed": removed}


# ---------------------------------------------------------------------
# Grupo 2: disparo de análise
# ---------------------------------------------------------------------

@router.post("/analyze")
def reversa_analyze(request: ReversaAnalyzeRequest, background_tasks: BackgroundTasks,
                    _admin: None = Depends(require_admin)):
    """Dispara o pipeline Reversa por URL.

    - Sprint 17: aceita `vcs` e `credentials`.
    - Sprint 18: aceita `focus_path` para análise de subpasta em monorepos.
    - Sprint 25.1: detecta duplicatas — se já há task ativa para essa URL,
      devolve o task_id existente em vez de criar competição pelo _llm_lock.
    - Sprint 30: avalia tamanho via GitHub API ANTES de disparar; quando
      detecta projeto complexo, retorna `advisor` em vez de iniciar a task.
      O frontend mostra modal; ao re-enviar com `acknowledged_size_warning=True`,
      o pipeline dispara (com ou sem `force_provider` para forçar OpenRouter).
    """
    from backend.app import _reversa_url_runner
    from backend.vcs.url_guard import validate_clone_url

    # H-1 (anti-SSRF): valida a URL ANTES de criar a task (espelha o estilo de
    # _validate_local_path). Mensagem genérica para não vazar detalhe interno.
    try:
        validate_clone_url(request.url)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="URL de repositório inválida ou não permitida.",
        )

    # Dedup por alvo E tipo: uma análise rápida (/api/analyze) da mesma URL não é
    # um pipeline Reversa — sem `task_kind` ela bloquearia esta requisição
    # (reversa-router#6 / xcut-contracts#7).
    existing = find_active_task_for(request.url, task_kind="reversa")
    if existing:
        return {
            "task_id": existing,
            "vcs": request.vcs,
            "focus_path": request.focus_path,
            "dedup": True,
            "message": "Pipeline Reversa já em execução para esta URL.",
        }

    # Sprint 30: advisor de complexidade (só roda se usuário ainda não confirmou)
    if not request.acknowledged_size_warning:
        try:
            from backend.size_advisor import evaluate
            from backend.config import GITHUB_TOKEN
            advisor = evaluate(request.url, github_token=GITHUB_TOKEN or None)
            if advisor.recommend_cloud:
                return {
                    "task_id": None,
                    "advisor": advisor.to_dict(),
                    "message": "Repositório complexo — confirme a escolha de provider.",
                }
        except Exception:
            pass  # nosec B110 - advisor nunca deve bloquear o fluxo principal de analise

    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": f"Aguardando inicio do pipeline Reversa — {request.url}",
        "result": None, "error": None,
        # Alvo gravado JÁ na criação: fecha a janela 'pending' do dedup (antes de o
        # runner começar e registrar o alvo).
        **campos_de_alvo(request.url, "reversa"),
    }
    # Sprint 30: aplica force_provider via env temporariamente para esta task
    if request.force_provider:
        active_tasks[task_id]["force_provider"] = request.force_provider
    if request.force_model:
        active_tasks[task_id]["force_model"] = request.force_model
    background_tasks.add_task(
        _reversa_url_runner, task_id, request.url, request.doc_level,
        request.vcs, request.credentials, request.focus_path,
    )
    return {"task_id": task_id, "vcs": request.vcs, "focus_path": request.focus_path, "dedup": False}


def _validate_local_path(raw_path: str) -> Path:
    """Valida e normaliza um path local recebido em request body.

    Sprint 24 (Lote B3): básico — não vazio, existe, é diretório.
    Sprint 38 (DAST): adiciona sandbox check obrigatório.
    Path resolvido DEVE estar dentro de `PROJECTS_PATH` (D:\\Projetos) ou de
    `_workspaces` do próprio repo (para análise pós-upload-zip). Sem isso,
    atacante podia disparar análise contra `C:\\Windows\\System32` e usar o
    `size_advisor` para mapear o filesystem do servidor.

    Levanta `HTTPException(400)` com mensagem genérica (não vaza path real
    para evitar information disclosure).
    """
    from backend.config import PROJECTS_PATH, REVERSA_ALLOWED_ROOTS

    if not raw_path or not raw_path.strip():
        raise HTTPException(status_code=400, detail="Parâmetro `path` não pode ser vazio.")
    try:
        p = Path(raw_path).expanduser().resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        # M-14: não ecoa o path recebido nem o detalhe da exceção no corpo.
        # Etapa 4 (reversa-router#15): ValueError = byte NUL no caminho ("embedded
        # null character") — antes virava 500; o authorize_path já o tratava.
        raise HTTPException(status_code=400, detail="Path inválido.")
    if not p.exists():
        raise HTTPException(status_code=400, detail="Path não existe ou inacessível.")
    if not p.is_dir():
        raise HTTPException(status_code=400, detail="Path não é um diretório.")

    # Sandbox check (Sprint 38)
    try:
        projects_root = Path(PROJECTS_PATH).expanduser().resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        # Se PROJECTS_PATH é inválido, falhar fechado (não open)
        raise HTTPException(status_code=400, detail="Configuração de PROJECTS_PATH inválida no servidor.")

    # Workspace temp também é permitido (uploads ZIP descompactam lá). É o
    # workspace REAL do orquestrador (lido em tempo de chamada), não um caminho
    # derivado de PROJECTS_PATH — a instalação não precisa morar dentro do
    # portfólio (antes: PROJECTS_PATH/Verificador_de_Repositorios/_workspaces,
    # que após mover o projeto apontava para a cópia antiga e rejeitava o real).
    import backend.reversa_orchestrator as _ro
    try:
        workspace_root = Path(_ro._WORKSPACE_BASE).expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        workspace_root = Path(_ro._WORKSPACE_BASE)

    p_str = str(p).lower()
    # Roots internos (PROJECTS_PATH + _workspaces): acesso normal, sem auditoria.
    internal_roots = [str(projects_root).lower(), str(workspace_root).lower()]
    # D-9: mantemos os roots externos separados para auditar quando o path só é
    # aceito por causa de um REVERSA_ALLOWED_ROOTS fora de PROJECTS_PATH.
    external_roots: list[str] = []
    runtime_roots = list(_RUNTIME_ALLOWED_ROOTS)

    # Sprint 42.C — opt-in controlado: REVERSA_ALLOWED_ROOTS estende o sandbox
    # para diretórios que o usuário autorizou explicitamente no .env (ex:
    # C:\Program Files para reversa de programas instalados). Cada root é
    # resolvido e adicionado à allowlist. Roots inválidos são ignorados (falha
    # fechada — um root que não resolve nunca amplia a superfície permitida).
    for extra in REVERSA_ALLOWED_ROOTS:
        try:
            extra_resolved = Path(extra).expanduser().resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            # ValueError cobre null-char/path malformado. Falha fechada: um root
            # que não resolve é ignorado e nunca amplia a superfície permitida.
            logger.warning(f"REVERSA_ALLOWED_ROOTS: root inválido ignorado: {extra!r}")
            continue
        external_roots.append(str(extra_resolved).lower())  # D-9

    # Reversa Local UI: roots autorizados em runtime via `/authorize_path`. Já
    # vêm lower+resolved, então entram direto como roots externos — assim a
    # auditoria D-9 abaixo também os cobre (mesma rastreabilidade do .env).
    env_roots = list(external_roots)
    external_roots.extend(runtime_roots)

    allowed_roots = internal_roots + external_roots  # D-9

    fora_do_sandbox = HTTPException(
        # Mensagem genérica não revela qual é o root permitido
        status_code=400,
        detail="Path fora do sandbox permitido. Use uma pasta dentro de "
               "PROJECTS_PATH ou autorize o diretório em REVERSA_ALLOWED_ROOTS (.env).",
    )
    if not any(_sob_root(p_str, root) for root in allowed_roots):
        raise fora_do_sandbox

    # Etapa 4 (reversa-router#13): com a raiz de drive funcionando, autorizar `C:\`
    # em runtime passaria a cobrir `C:\Windows`, que o authorize_path nunca libera
    # direto. Aceito SÓ por um root de runtime → a denylist de pastas críticas do SO
    # continua valendo (como antes, quando nenhum root de runtime as continha).
    if (not any(_sob_root(p_str, root) for root in internal_roots + env_roots)
            and any(_sob_root(p_str, root) for root in _AUTHORIZE_DENYLIST)):
        raise fora_do_sandbox

    # D-9 (auditoria): o path foi ACEITO. Se ele não está sob nenhum root interno
    # (PROJECTS_PATH / _workspaces) e só passou por causa de um root externo
    # autorizado via REVERSA_ALLOWED_ROOTS, registramos um aviso de auditoria.
    # Isso dá rastreabilidade ao acesso a diretórios fora de PROJECTS_PATH sem
    # bloquear a feature opt-in. A validação acima continua liberando o path.
    if not any(_sob_root(p_str, root) for root in internal_roots):
        for root in external_roots:
            if _sob_root(p_str, root):
                logger.warning(
                    "AUDITORIA: acesso a diretório externo para reversa liberado "
                    "por REVERSA_ALLOWED_ROOTS root=%s path=%s",
                    root, p_str,
                )
                break

    return p


@router.post("/analyze_local")
def reversa_analyze_local(request: ReversaLocalRequest, background_tasks: BackgroundTasks,
                          _admin: None = Depends(require_admin)):
    """Dispara o pipeline Reversa em um sistema local (sem clonagem).

    - Sprint 18: aceita `focus_path`.
    - Sprint 30: advisor de complexidade ANTES de disparar — projetos grandes
      retornam `advisor` em vez de iniciar task. Frontend mostra modal com
      opções "OpenRouter (Recomendado)" e "Continuar local mesmo assim".
    """
    from backend.app import _reversa_local_runner

    # Sprint 24: valida path antes de agendar background task
    resolved = _validate_local_path(request.path)

    # Sprint 30: advisor de complexidade
    if not request.acknowledged_size_warning:
        try:
            from backend.size_advisor import evaluate_local_path
            advisor = evaluate_local_path(resolved)
            if advisor.recommend_cloud:
                return {
                    "task_id": None,
                    "advisor": advisor.to_dict(),
                    "message": "Projeto local complexo — confirme a escolha de provider.",
                }
        except Exception:
            pass  # nosec B110 - advisor local nunca deve bloquear o fluxo de analise

    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": "Aguardando inicio da analise local Reversa...",
        "result": None, "error": None,
    }
    if request.force_provider:
        active_tasks[task_id]["force_provider"] = request.force_provider
    if request.force_model:
        active_tasks[task_id]["force_model"] = request.force_model
    background_tasks.add_task(_reversa_local_runner, task_id, str(resolved), request.doc_level, request.focus_path)
    return {"task_id": task_id, "focus_path": request.focus_path}


class AuthorizePathRequest(BaseModel):
    """Reversa Local UI: corpo do POST /authorize_path — só o caminho a liberar."""
    path: str


@router.post("/authorize_path")
def reversa_authorize_path(request: AuthorizePathRequest, _admin: None = Depends(require_admin)):
    """Autoriza, em runtime, uma pasta fora do sandbox para análise local.

    Reversa Local UI: permite que um admin (loopback / X-Admin-Token) libere
    QUALQUER pasta do computador para `_validate_local_path`, sem editar o `.env`.
    O root liberado entra em `_RUNTIME_ALLOWED_ROOTS` (lower+resolved) e passa a
    ser aceito pelo sandbox até o servidor reiniciar.

    Camadas de defesa, nesta ordem (não inverter):
    1. `require_admin` (Depends) → 401 antes de qualquer lógica de corpo.
    2. Validação do path (existe, é diretório) → 400, mensagens genéricas (M-14:
       não vaza o path real no corpo).
    3. Denylist de pastas críticas do SO → 403.
    """
    # 1) Normaliza e valida o path (mensagens genéricas, padrão M-14).
    raw = (request.path or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="Parâmetro `path` não pode ser vazio.")
    try:
        p = Path(raw).expanduser().resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        # M-14: não ecoa o path recebido nem o detalhe da exceção no corpo.
        raise HTTPException(status_code=400, detail="Path inválido.")
    if not p.exists():
        raise HTTPException(status_code=400, detail="Path não existe ou inacessível.")
    if not p.is_dir():
        raise HTTPException(status_code=400, detail="Path não é um diretório.")

    # 2) Denylist: igualdade ou subpasta de uma raiz crítica do SO — o mesmo
    #    `_sob_root` do `_validate_local_path` (== ou prefixo+sep).
    alvo = str(p).lower()

    if any(_sob_root(alvo, root) for root in _AUTHORIZE_DENYLIST):
        raise HTTPException(
            status_code=403,
            detail="Pasta crítica do sistema operacional não pode ser autorizada.",
        )

    # 2b) Raízes-CONTÊINER (ex.: WindowsApps): a raiz inteira é negada, mas uma
    #     subpasta de app específico é permitida. Bloqueia SÓ a igualdade com a
    #     raiz (== ), nunca os descendentes — é o que destrava reverter um app da
    #     Store sem abrir toda a árvore de pacotes do sistema.
    if any(alvo == root for root in _AUTHORIZE_CONTAINER_ROOTS):
        raise HTTPException(
            status_code=403,
            detail="Esta raiz não pode ser autorizada inteira; selecione a pasta de um app específico.",
        )

    # 3) Sucesso: registra o root em runtime e audita (acesso fora do sandbox).
    _RUNTIME_ALLOWED_ROOTS.add(alvo)
    logger.warning("AUDITORIA: pasta autorizada em runtime para reversa local path=%s", alvo)
    return {"authorized": True, "path": str(p), "root": str(p)}


def _task_lendo_workspace(workspace: Path) -> str | None:
    """task_id pendente/em andamento cujo scan lê a pasta de upload `workspace`
    (campo `upload_dir` gravado por `reversa_upload_archive`), ou None."""
    chave = os.path.normcase(str(Path(workspace).resolve()))
    for tid, info in list(active_tasks.items()):
        if not isinstance(info, dict) or info.get("status") not in ("pending", "running"):
            continue
        pasta = info.get("upload_dir")
        if pasta and os.path.normcase(str(Path(pasta).resolve())) == chave:
            return tid
    return None


@router.post("/upload_archive")
async def reversa_upload_archive(
    file: UploadFile = File(...),
    doc_level: str = "completo",
    incluir_assets: bool = True,
    max_files: int = 5000,
    _admin: None = Depends(require_admin),
):
    """Sprint 20: upload de ZIP contendo pasta inteira para análise local."""
    from backend.app import _local_scan_runner
    from backend.archive_handler import (
        WorkspaceEmUsoError, _safe_archive_name, extract_zip, prepare_upload_workspace,
        reservar_workspace,
    )
    from backend.reversa_orchestrator import get_default_orchestrator

    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Apenas arquivos .zip são aceitos.")

    orch = get_default_orchestrator()
    tmp_zip = tempfile.NamedTemporaryFile(prefix="upload_", suffix=".zip", delete=False)
    try:
        # ANTI-DoS: NÃO ler o corpo inteiro em RAM (`await file.read()` sem teto
        # esgotava a memória com um POST de vários GB). Lemos em chunks direto
        # para o tmp e abortamos com HTTP 413 ao ultrapassar MAX_UPLOAD_BYTES.
        from backend.config import MAX_UPLOAD_BYTES
        from backend.archive_handler import _MAX_TOTAL_BYTES, _MAX_FILE_BYTES

        total = 0
        _CHUNK = 1024 * 1024  # 1 MB
        while True:
            chunk = await file.read(_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_UPLOAD_BYTES:
                tmp_zip.close()
                raise HTTPException(
                    status_code=413,
                    detail=(f"Upload excede o limite de {MAX_UPLOAD_BYTES // (1024*1024)} MB."),
                )
            tmp_zip.write(chunk)
        tmp_zip.close()

        # Etapa 3 (vcs-sources#11, pedido cruzado do brokers_arquivos): o mesmo nome
        # de ZIP cai na MESMA pasta `upload_<slug>`, que `prepare_upload_workspace`
        # apaga antes de extrair — inclusive enquanto o scan do upload anterior ainda
        # a lê. Recusa com 409 em vez de apagar a pasta em uso. Sem `await` daqui até
        # o registro da task abaixo: a checagem e a reserva são atômicas no loop.
        # Duas camadas: esta checagem por `active_tasks[...]["upload_dir"]` e a reserva
        # formal do archive_handler (`reservar_workspace` ao criar a task abaixo;
        # `prepare_upload_workspace` levanta `WorkspaceEmUsoError` → 409).
        alvo = Path(orch.workspace_dir) / f"upload_{_safe_archive_name(file.filename)}"
        em_uso = _task_lendo_workspace(alvo)
        if em_uso:
            raise HTTPException(
                status_code=409,
                detail=(f"O upload '{file.filename}' ainda está sendo analisado (task {em_uso}); "
                        "aguarde terminar ou envie o arquivo com outro nome."),
            )

        try:
            target_dir = prepare_upload_workspace(file.filename, orch.workspace_dir)
        except WorkspaceEmUsoError:
            raise HTTPException(
                status_code=409,
                detail=(f"O upload '{file.filename}' ainda está sendo analisado; "
                        "aguarde terminar ou envie o arquivo com outro nome."),
            )
        # Passa os tetos de extração EXPLICITAMENTE (antes só max_files era
        # passado; max_total_bytes/max_file_bytes caíam no default da função).
        result = extract_zip(
            tmp_zip.name, target_dir,
            max_total_bytes=_MAX_TOTAL_BYTES,
            max_files=max_files,
            max_file_bytes=_MAX_FILE_BYTES,
        )
    except HTTPException:
        # Já é um erro HTTP intencional (413/409); limpa o tmp e propaga sem mascarar.
        try:
            os.unlink(tmp_zip.name)
        except OSError:
            pass
        raise
    except Exception:
        try:
            os.unlink(tmp_zip.name)
        except OSError:
            pass
        # M-14: detalhe só no LOG; corpo genérico + error_id (sem vazar str(e)/path).
        error_id = str(uuid.uuid4())
        logger.exception(f"[{error_id}] Falha ao extrair ZIP em /api/reversa/upload_archive")
        raise HTTPException(status_code=400, detail=f"Falha ao extrair ZIP (error_id={error_id}).")
    finally:
        try:
            os.unlink(tmp_zip.name)
        except OSError:
            pass

    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": f"Upload extraído ({result['total_bytes']} bytes), iniciando survey...",
        "result": None, "error": None,
        # vcs-sources#11: a pasta que o scan desta task lê (ver _task_lendo_workspace)
        "upload_dir": str(result["dest_dir"]),
    }
    # vcs-sources#11: reserva formal — enquanto esta task estiver ativa, um novo
    # upload com o mesmo nome é recusado em vez de apagar a pasta em uso.
    reservar_workspace(result["dest_dir"], task_id)

    threading.Thread(
        target=_local_scan_runner,
        args=(task_id, result["dest_dir"], True, doc_level, incluir_assets, max_files),
        daemon=True,
    ).start()

    return {
        "task_id": task_id,
        "extracted_dir": result["dest_dir"],
        "extracted_files": len(result["extracted_files"]),
        "total_bytes": result["total_bytes"],
        "skipped": result["skipped"][:20],
    }


@router.post("/scan_local")
def reversa_scan_local(request: ScanLocalRequest, background_tasks: BackgroundTasks,
                       _admin: None = Depends(require_admin)):
    """Sprint 19: análise profunda de pasta local arbitrária."""
    from backend.app import _local_scan_runner

    # Sprint 24: valida path antes de agendar background task
    resolved = _validate_local_path(request.path)

    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": "Aguardando inicio do scan local...",
        "result": None, "error": None,
    }
    background_tasks.add_task(
        _local_scan_runner, task_id, str(resolved), request.recursivo,
        request.doc_level, request.incluir_assets, request.max_files,
    )
    return {"task_id": task_id, "path": str(resolved)}


@router.get("/installed_programs")
def reversa_installed_programs(kind: str | None = None,
                              _admin: None = Depends(require_admin)):
    """Lista os programas INSTALADOS na máquina para o seletor de Engenharia Reversa.

    Lê as chaves de desinstalação do registro do Windows (read-only) e pré-classifica
    o tipo provável (electron/dotnet/java/native/python_frozen). O usuário escolhe da
    lista e o frontend dispara `scan_local` na `install_location` (com o fluxo de
    `authorize_path` já existente para pastas fora do sandbox).

    `?kind=` filtra opcionalmente por tipo. Fora do Windows -> `supported=False` e
    lista vazia (degradação graciosa, nunca erro).

    Gateado por `require_admin` (igual ao `scan_local` que ele alimenta): loopback
    sempre liberado (frontend em 127.0.0.1 + TestClient) e `ADMIN_TOKEN` opcional —
    evita expor o inventário de software do host se a porta for publicada na rede
    (info-disclosure / fingerprinting). Impacto nulo no uso local single-user.
    """
    from backend.unpackers import installed_programs

    programas = installed_programs.list_installed_programs()
    if kind:
        programas = [p for p in programas if p.get("kind") == kind]
    return {
        "programs": programas,
        "count": len(programas),
        "supported": installed_programs.is_supported(),
    }


@router.post("/analyze/{owner}/{repo}/{focus_path:path}")
def reversa_analyze_path_param(
    owner: str, repo: str, focus_path: str,
    request: ReversaAnalyzeRequest, background_tasks: BackgroundTasks,
    _admin: None = Depends(require_admin),
):
    """Açúcar sintático para análise focada em subpasta via URL (Sprint 18).

    Permite invocação direta:
        POST /api/reversa/analyze/owner/repo/cli/src
        body: {"url": "https://github.com/owner/repo"}

    O `focus_path` da rota sobrescreve o do body.

    Etapa 4 (reversa-router#16): mesmas guardas do /analyze — a URL é validada
    ANTES de criar a task (H-1; antes `file://...` virava uma task que só falhava
    no clone) e um pipeline Reversa já ativo para a MESMA URL é reaproveitado (dois
    pipelines do mesmo repo apagam o clone um do outro no workspace).
    """
    from backend.app import _reversa_url_runner
    from backend.vcs.url_guard import validate_clone_url

    try:
        validate_clone_url(request.url)
    except ValueError:
        raise HTTPException(status_code=400, detail="URL de repositório inválida ou não permitida.")
    existing = find_active_task_for(request.url, task_kind="reversa")
    if existing:
        return {"task_id": existing, "owner": owner, "repo": repo, "focus_path": focus_path,
                "dedup": True, "message": "Pipeline Reversa já em execução para esta URL."}

    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": "Aguardando inicio do pipeline Reversa (focus)...",
        "result": None, "error": None,
        **campos_de_alvo(request.url, "reversa"),  # dedup já na criação (janela 'pending')
    }
    background_tasks.add_task(
        _reversa_url_runner, task_id, request.url, request.doc_level,
        request.vcs, request.credentials, focus_path,
    )
    return {"task_id": task_id, "owner": owner, "repo": repo, "focus_path": focus_path}


@router.post("/batch")
def reversa_batch(request: ReversaBatchRequest, background_tasks: BackgroundTasks,
                  _admin: None = Depends(require_admin)):
    """Aplica o pipeline Reversa a todos os repositorios ja no banco em background."""
    from backend.app import _reversa_batch_runner
    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": "Aguardando inicio do Reversa em lote...",
        "result": None, "error": None,
    }
    background_tasks.add_task(_reversa_batch_runner, task_id, request.doc_level, request.max_repos, request.only_pending)
    return {"task_id": task_id}


@router.post("/queue")
def reversa_queue(request: ReversaQueueRequest, background_tasks: BackgroundTasks,
                  _admin: None = Depends(require_admin)):
    """Enfileira o pipeline Reversa para uma LISTA especifica de repositorios (por ID),
    processados sequencialmente (um por vez) em uma unica task de background."""
    from backend.app import _reversa_queue_runner
    ids = list(dict.fromkeys(request.repo_ids or []))  # dedupe preservando ordem
    if not ids:
        raise HTTPException(status_code=400, detail="Nenhum repo_id valido informado.")
    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": f"Fila Reversa: {len(ids)} repositorio(s) aguardando...",
        "result": {"total": len(ids), "processados": 0, "done_ids": [], "current_id": None, "erros": []},
        "error": None,
    }
    background_tasks.add_task(_reversa_queue_runner, task_id, ids, request.doc_level)
    return {"task_id": task_id, "total": len(ids), "repo_ids": ids}


@router.post("/analyze_by_id/{repo_id}")
def reversa_analyze_by_id(repo_id: int, background_tasks: BackgroundTasks,
                          db: Session = Depends(get_db),
                          _admin: None = Depends(require_admin)):
    """Dispara o pipeline Reversa para um repositorio individual do historico.

    Etapa 4 (reversa-router#16): um pipeline Reversa já ativo para a MESMA URL (deste
    endpoint, do /analyze ou do accept_update) é reaproveitado (`dedup: true`), como
    no /analyze — antes cada clique criava outro pipeline sobre o mesmo clone,
    checkpoint e pasta de artefatos.
    """
    from backend.app import _reversa_single_runner
    repo = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.id == repo_id).first()
    if not repo:
        raise HTTPException(status_code=404, detail=f"Repositorio com ID {repo_id} nao encontrado.")
    existing = find_active_task_for(repo.url, task_kind="reversa") if repo.url else None
    if existing:
        return {"task_id": existing, "repo_id": repo_id, "url": repo.url, "dedup": True,
                "message": "Pipeline Reversa já em execução para este repositório."}
    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": f"Reversa enfileirado para {repo.nome or repo.url}",
        "result": None, "error": None,
        **campos_de_alvo(repo.url, "reversa"),  # dedup já na criação (janela 'pending')
    }
    background_tasks.add_task(_reversa_single_runner, task_id, repo.url, "completo", repo_id)
    return {"task_id": task_id, "repo_id": repo_id, "url": repo.url}


class AcceptUpdateRequest(BaseModel):
    """Sprint 50 (Bloco B): decisão do usuário sobre a RE de uma atualização."""
    accept: bool
    do_rename: bool = False
    new_name: str | None = None


@router.post("/accept_update/{repo_id}")
def reversa_accept_update(repo_id: int, request: AcceptUpdateRequest,
                          background_tasks: BackgroundTasks,
                          db: Session = Depends(get_db),
                          _admin: None = Depends(require_admin)):
    """Sprint 50 (Bloco B): aceitar/recusar a Engenharia Reversa completa de uma
    atualização detectada por `/check_updates`.

    `accept=true`  → limpa a pendência, renomeia a identidade se pedido
                     (`do_rename`+`new_name`, reusando `rename_reversa_identity`
                     do Bloco A) e DISPARA a RE completa em background.
    `accept=false` → limpa a pendência e carimba `ultima_verificacao`; como o
                     `check_updates` já atualizou `hash_ultimo_commit`, a mesma
                     atualização NÃO é reperguntada na próxima verificação.
    """
    repo = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.id == repo_id).first()
    if not repo:
        raise HTTPException(status_code=404, detail=f"Repositorio com ID {repo_id} nao encontrado.")

    if not request.accept:
        repo.update_pendente = False
        repo.ultima_verificacao = datetime.datetime.now(datetime.timezone.utc)
        db.commit()
        return {"repo_id": repo_id, "accepted": False, "update_pendente": False}

    # Etapa 4 (reversa-router#16): com um pipeline Reversa deste repo em andamento,
    # aceitar agora renomearia a pasta que ele está escrevendo e iniciaria um 2º
    # pipeline sobre o mesmo clone. 409 sem mexer em nada: a decisão segue pendente.
    existing = find_active_task_for(repo.url, task_kind="reversa") if repo.url else None
    if existing:
        raise HTTPException(
            status_code=409,
            detail=(f"Já há um pipeline Reversa em andamento para este repositório (task {existing}). "
                    "Aguarde terminar e aceite a atualização de novo."),
        )

    renamed = None
    if request.do_rename and request.new_name:
        new_name = _validate_new_repo_name(request.new_name)
        from backend.reversa_orchestrator import get_default_orchestrator
        orch = get_default_orchestrator()
        # Etapa 3 (reversa-router#9): a ORIGEM do rename é a PASTA de artefatos do
        # repo (basename de `reversa_artifacts_dir`; linha antiga, sem ele → a
        # pasta da URL, como no open_folder), não `repo.nome` — o nome de exibição
        # do LLM ('node-rapids' para a pasta `node`) dava 400 "origem inexistente"
        # e deixava update_pendente=True.
        origem = _basename_artefatos(repo.reversa_artifacts_dir)
        if not origem:
            origem, _pasta, _parecidas = _resolver_pasta_artefatos(orch, repo.url or "")
        try:
            orch.rename_reversa_identity(origem, new_name)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        # O caminho novo é a pasta renomeada (antes: `str.replace(nome, novo)` sobre
        # o caminho INTEIRO, que também trocava trechos do diretório-pai).
        repo.reversa_artifacts_dir = str(orch.sdd_base / new_name)
        renamed = new_name
        repo.nome = new_name

    repo.update_pendente = False
    db.commit()

    from backend.app import _reversa_single_runner
    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": f"Reversa aceita para {repo.nome or repo.url}",
        "result": None, "error": None,
        **campos_de_alvo(repo.url, "reversa"),  # dedup já na criação (janela 'pending')
    }
    # regenerar=True: a atualização foi ACEITA — a RE deve refletir o código novo,
    # nunca retomar um checkpoint do snapshot anterior (Etapa 2, orquestrador).
    background_tasks.add_task(_reversa_single_runner, task_id, repo.url, "completo", repo_id,
                              regenerar=True)
    return {"repo_id": repo_id, "accepted": True, "task_id": task_id, "renamed_to": renamed}


# ---------------------------------------------------------------------
# Grupo 3: chat contextual (Sprint 14 + 18 enrichment)
# ---------------------------------------------------------------------

def _linha_da_pasta_de_artefatos(db, repo_name: str):
    """Linha do histórico dona da pasta de artefatos `repo_name`, ou None.

    Etapa 4 (reversa-router#11): o chat pegava a PRIMEIRA linha cujo `nome` CONTINHA
    o nome da pasta — 'aider' casava 'aider-desk' (outro repositório) e todos os
    links das fontes apontavam para o GitHub errado. Agora: a linha cuja pasta
    registrada (basename de `reversa_artifacts_dir`) é `repo_name`; linhas legadas,
    sem pasta registrada, pelo `nome` IGUAL à pasta ou pela pasta derivada da URL
    (`_safe_repo_name`). Só uma URL candidata é aceita — ambíguo ou nenhum → None
    (fontes sem link, nunca o link de outro repositório).
    """
    from backend.reversa_orchestrator import _safe_repo_name

    # `.contains()` escapa `%` e `_` automaticamente (Sprint 24, Lote B1) — pré-filtro
    candidatas = db.query(RepositorioAnalisado).filter(or_(
        RepositorioAnalisado.reversa_artifacts_dir.contains(repo_name),
        RepositorioAnalisado.nome == repo_name,
        RepositorioAnalisado.url.contains(repo_name.split("__", 1)[0]),
    )).all()
    donas = [r for r in candidatas if _basename_artefatos(r.reversa_artifacts_dir) == repo_name]
    if not donas:
        donas = [r for r in candidatas
                 if not _basename_artefatos(r.reversa_artifacts_dir) and r.url
                 and (r.nome == repo_name or _safe_repo_name(r.url) == repo_name)]
    urls = {(r.url or "").rstrip("/").lower() for r in donas}
    return donas[0] if len(urls) == 1 else None


@router.post("/chat/{repo_name}")
def reversa_chat(repo_name: str, request: ReversaChatRequest,
                 _admin: None = Depends(require_admin)):
    """Chat contextual estilo Code Wiki: usa o knowledge graph persistido em
    _reversa_sdd/<repo>/code_graph.json + o Blueprint_Reversa_<repo>.md como base
    de fatos, e o Ollama para gerar a resposta. Resposta sempre acompanhada das
    fontes (arquivo:linha) consultadas."""
    repo_name = _validate_repo_name_safe(repo_name)  # H-RT-1: sanitiza path-param
    from backend.reversa_orchestrator import get_default_orchestrator
    from backend.llm_analyzer import _call_ollama_text

    orch = get_default_orchestrator()
    sdd_dir = orch.sdd_base / repo_name
    if not sdd_dir.exists():
        raise HTTPException(
            status_code=404,
            detail=f"Repositorio '{repo_name}' nao tem artefatos Reversa. Rode /api/reversa/analyze_by_id antes.",
        )

    pergunta = (request.pergunta or "").strip()
    if not pergunta:
        raise HTTPException(status_code=400, detail="Pergunta vazia.")

    # Carrega o grafo persistido
    grafo_path = sdd_dir / "code_graph.json"
    grafo: dict = {}
    if grafo_path.exists():
        try:
            grafo = json.loads(grafo_path.read_text(encoding="utf-8"))
        except Exception:
            grafo = {}
    # Etapa 4 (reversa-router#18): um JSON VÁLIDO com outro formato (lista no topo,
    # `nodes` como objeto, nós que não são objetos, campos não-texto) degrada para
    # "sem grafo" como o JSON corrompido — antes dava 500 (AttributeError/TypeError).
    if not isinstance(grafo, dict):
        grafo = {}
    nodes = grafo.get("nodes")
    nodes = [n for n in nodes if isinstance(n, dict)] if isinstance(nodes, list) else []

    def _txt(n: dict, campo: str) -> str:
        valor = n.get(campo)
        return valor if isinstance(valor, str) else ""

    # Carrega o Blueprint
    blueprint_path = sdd_dir / f"Blueprint_Reversa_{repo_name}.md"
    blueprint_md = blueprint_path.read_text(encoding="utf-8", errors="ignore")[:8000] if blueprint_path.exists() else ""

    # Filtra nós do grafo relevantes
    palavras = [p.lower() for p in pergunta.split() if len(p) > 3]
    nodes_relevantes = []
    for n in nodes:
        texto = " ".join(_txt(n, c) for c in ("nome", "arquivo", "assinatura", "docstring")).lower()
        if any(p in texto for p in palavras):
            nodes_relevantes.append(n)
        if len(nodes_relevantes) >= 12:
            break

    contexto_grafo = "\n".join(
        f"- [{n.get('tipo', '?')}] `{n.get('nome', '?')}` em `{n.get('arquivo', '?')}:{n.get('linha_inicio', '?')}`"
        + (f" — {_txt(n, 'assinatura')[:80]}" if _txt(n, 'assinatura') else "")
        for n in nodes_relevantes[:12]
    ) or "(nenhum no relevante encontrado no grafo)"

    prompt = f"""Voce e um assistente especializado neste repositorio. Responda em portugues, de forma direta e fundamentada APENAS no contexto fornecido. Cite arquivos e linhas (formato `arquivo:linha`) quando relevante.

# Repositorio
{repo_name}

# Pergunta do usuario
{pergunta}

# Nos do knowledge graph relevantes para a pergunta
{contexto_grafo}

# Blueprint Reversa (trecho)
{blueprint_md[:3000]}

Responda em ate 6 paragrafos. Quando nao houver evidencia no contexto, diga 🔴 LACUNA explicitamente — nao invente."""

    try:
        resposta = _call_ollama_text(prompt, num_predict=request.max_tokens)
    except Exception:
        # M-14: detalhe só no LOG; corpo genérico + error_id (sem vazar str(e)).
        error_id = str(uuid.uuid4())
        logger.exception(f"[{error_id}] Falha ao consultar Ollama em /api/reversa/chat")
        raise HTTPException(status_code=502, detail=f"Falha ao consultar Ollama (error_id={error_id}).")

    fontes = [
        {
            "tipo": n.get("tipo", "?"),
            "nome": n.get("nome", "?"),
            "arquivo": n.get("arquivo", "?"),
            "linha": n.get("linha_inicio", 0),
        }
        for n in nodes_relevantes[:8]
    ]

    # Sprint 18: enriquece cada fonte com `link` clicável arquivo:linha
    try:
        from backend.database import SessionLocal
        from backend.url_patterns import enrich_fontes

        repo_url = ""
        url_pattern = ""
        default_branch = "main"
        db = SessionLocal()
        try:
            row = _linha_da_pasta_de_artefatos(db, repo_name)
            if row:
                repo_url = row.url or ""
                url_pattern = getattr(row, "url_pattern", "") or ""
                default_branch = getattr(row, "default_branch", "main") or "main"
        finally:
            db.close()
        fontes = enrich_fontes(repo_url, fontes, pattern=url_pattern or None, branch=default_branch)
    except Exception as e:
        logger.debug(f"Falha ao enriquecer fontes com link: {e}")

    return {
        "repo_name": repo_name,
        "pergunta": pergunta,
        "resposta": resposta or "🔴 LACUNA — Ollama nao retornou resposta.",
        "fontes": fontes,
        "tem_grafo": bool(nodes),
        "tem_blueprint": bool(blueprint_md),
    }
