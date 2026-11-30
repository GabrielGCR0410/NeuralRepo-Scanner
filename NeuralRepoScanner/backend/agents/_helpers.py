import datetime
import json
import os
import re
import logging
import unicodedata
import subprocess  # nosec B404 - chamadas restritas a git/python sem shell=True, scope dev local
from pathlib import Path
# Os agentes de Engenharia Reversa devem usar o modelo POTENTE (MODELO_REVERSA),
# não o modelo rápido de análise do Histórico. Os 12 agentes importam o nome
# `MODELO_ANALISE` DESTE módulo; aqui esse nome aponta para MODELO_REVERSA, de
# modo que toda a reversa use o modelo profundo sem precisar editar 12 arquivos.
# (O MODELO_ANALISE rápido/8B vive em llm_analyzer e é usado por analyze_repository
# para o card do Histórico.) Ambos são CSV "primário,fallbacks" — _resolve_model_
# and_host faz o split e escolhe o 1º disponível, então passá-lo como model= é OK.
from backend.config import MODELO_REVERSA as MODELO_ANALISE
from backend.code_graph import (
    build_graph,
    graph_summary_md,
    extract_node_source,
    imports_from_module,
    members_of_module,
    build_order_bottom_up,
    Node as GraphNode,
    CodeGraph,
)
from backend.unpackers.safe_extract import (
    filtrar_ignore_para_modo,
    path_within_root,
    prune_walk_dirs,
)

logger = logging.getLogger(__name__)


def _pii_tokens(texto: str) -> set[str]:
    """Tokeniza texto para detecção de PII por TOKEN (não substring).

    Remove acentos, quebra camelCase e separadores (snake_case etc.) e devolve o
    conjunto de tokens minúsculos. Assim 'quantidade' não casa 'idade', e
    'userEmail'/'data_nascimento' produzem os tokens corretos ('email',
    'nascimento'). Compartilhado por PrivacyAuditorAgent e WriterAgent (§21)."""
    s = unicodedata.normalize("NFD", texto or "")
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")  # remove acentos
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", s)  # camelCase -> camel Case
    s = re.sub(r"[^A-Za-z0-9]+", " ", s).lower()
    return set(s.split())


def _atributos_do_dicionario(data_dictionary_md: str) -> str:
    """Só os NOMES de atributo do dicionário de dados (agents-b#16): a 1ª coluna
    das linhas de tabela, sem o cabeçalho (linha seguida do separador |---|) nem
    o separador. O dicionário é prosa livre do LLM — tokenizá-lo inteiro fazia o
    cabeçalho '| Nome | Tipo |' e descrições ('Endereço do breakpoint') virarem
    categorias de dado pessoal na §21. Compartilhado por PrivacyAuditor e Writer."""
    def _separador(s: str) -> bool:
        return "-" in s and set(s) <= set("|:- \t")

    linhas = [ln.strip() for ln in (data_dictionary_md or "").splitlines()]
    nomes = []
    for i, s in enumerate(linhas):
        if not s.startswith("|") or _separador(s):
            continue
        if i + 1 < len(linhas) and _separador(linhas[i + 1]):
            continue  # cabeçalho da tabela
        nomes.append(s.strip("|").split("|", 1)[0].strip())
    return " ".join(nomes)


# Sprint 40.3.A — wrappers de LLM com lookup tardio através do shim
# `backend.reversa_agents`. Isso permite que testes legacy patcheiem
# `backend.reversa_agents._call_ollama_text` (e _call_ollama) e a mudança
# seja vista por todos os agentes deste pacote.
#
# Sprint 48 — roteamento de modelo por agente: ANTES de delegar, aplicamos o
# override de modelo da fase atual (model_router). Sem override setado, kwargs
# seguem intactos (regressão zero). Este é o ÚNICO ponto de interceptação — os
# 15 arquivos de agente continuam passando `model=MODELO_ANALISE` sem mudança.
def _call_ollama(*args, **kwargs):
    from backend import reversa_agents as _ra
    from backend.model_router import aplicar_override_modelo
    return _ra._call_ollama(*args, **aplicar_override_modelo(kwargs))


def _call_ollama_text(*args, **kwargs):
    from backend import reversa_agents as _ra
    from backend.model_router import aplicar_override_modelo
    return _ra._call_ollama_text(*args, **aplicar_override_modelo(kwargs))

_EXTS_CODIGO = (
    '.py', '.js', '.ts', '.jsx', '.tsx', '.go', '.rs', '.java',
    '.cpp', '.c', '.h', '.cs', '.rb', '.php', '.swift', '.kt',
    '.sh', '.bash', '.yml', '.yaml', '.json', '.toml', '.html',
    '.css', '.scss', '.md', '.sql', '.prisma', '.graphql',
)
_MAX_FILE_SIZE = 250_000
_MAX_CHARS_POR_ARQUIVO = 5000
_MAX_CHARS_CONTEXTO = 60000

# Arquivo de código citado no TEXTO de uma regra/claim — o prompt do Archaeologist
# pede "Cite o arquivo:linha": '(arquivo: loja/cupom.py, linha 3)',
# 'src/pages/Login.tsx:linha 42', 'api.pyi:3'. Grupo 1 = caminho, grupo 2 = linha.
# Compartilhado por Verifier e Tracer. Etapa 3 (agents-b#1): o `(?![\w])` depois
# da extensão impede o motor de aceitar a alternativa CURTA ('Login.tsx' virava
# 'Login.ts', 'config.json' virava 'config.js', 'api.pyi' virava 'api.py') e perder
# a linha citada; ', linha N' também é aceito.
_RE_ARQUIVO_CITADO = re.compile(
    r"([A-Za-z0-9_$.\-/\\]+\.(?:js|jsx|ts|tsx|mjs|cjs|py|pyi|java|cs|go|rs))(?![\w])"
    r"(?:(?:\s*:\s*(?:(?:linha|line)\s*)?|\s*,\s*(?:linha|line)\s*)(\d+))?",
    re.IGNORECASE,
)


def _max_file_size() -> int:
    """Sprint 56: cap de tamanho de arquivo env-configurável (`RE_MAX_FILE_SIZE`),
    espelhando `code_graph._max_file_size`. Default 250 KB; elevar inclui os bundles
    JS grandes (de-minificados) na coleta de contexto dos agentes."""
    try:
        return int(os.environ.get("RE_MAX_FILE_SIZE", "") or _MAX_FILE_SIZE)
    except (ValueError, TypeError):
        return _MAX_FILE_SIZE


def _ler_arquivo_seguro(path: Path) -> str:
    try:
        if path.stat().st_size > _max_file_size():
            return ""
        return path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""


def _ler_prefixo_seguro(path: Path, max_chars: int) -> str:
    """Os primeiros `max_chars` caracteres de `path`, QUALQUER que seja o tamanho.

    Para quem só usa um trecho curto do arquivo (ex.: DataMaster, 3000 chars):
    `_ler_arquivo_seguro` devolve "" acima do teto de 250 KB e um dump SQL grande
    (DDL + INSERTs) sumia inteiro (agents-a#8). Lê só o prefixo — o custo não
    depende do tamanho do arquivo."""
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            return fh.read(max(0, int(max_chars)))
    except Exception:
        return ""


def _coletar_arquivos(repo_dir: Path) -> list[Path]:
    """Coleta arquivos de codigo do repositorio. Prioriza entry points e arquivos
    centrais antes de varrer o resto, de modo que repositorios grandes ainda
    consigam apresentar contexto util ao LLM dentro do _MAX_CHARS_CONTEXTO."""
    arquivos = []
    ignorar = {
        '.git', 'node_modules', '__pycache__', '.reversa', 'venv', '.venv',
        'dist', 'build', '.next', '.nuxt', 'coverage', '.pytest_cache',
        '__tests__', 'test', 'tests', 'docs', 'examples', 'benchmarks',
        'target', 'out', '.idea', '.vscode',
    }
    # xcut-contracts#16: em modo "código recuperado" (app debundlado) o código
    # vive sob build/dist/out (.vite/build/) — mesma regra de code_graph e
    # local_surveyor, senão ele está no grafo mas some do contexto do LLM.
    ignorar = filtrar_ignore_para_modo(ignorar)
    nomes_centrais = {
        'main.py', 'app.py', 'server.py', 'manage.py', 'wsgi.py', 'asgi.py',
        '__main__.py', 'main.go', 'main.rs', 'main.ts', 'main.js',
        'index.ts', 'index.js', 'index.tsx', 'index.jsx',
        'app.ts', 'app.js', 'server.ts', 'server.js',
        'package.json', 'requirements.txt', 'pyproject.toml', 'setup.py',
        'go.mod', 'Cargo.toml', 'pom.xml', 'build.gradle',
        'README.md', 'README.rst', 'README.txt',
        'Dockerfile', 'docker-compose.yml',
    }
    prioridade = ('.py', '.go', '.rs', '.java', '.ts', '.js', '.cs', '.rb')
    resto = tuple(e for e in _EXTS_CODIGO if e not in prioridade)

    # Raiz real (symlinks resolvidos) para conter o walk: no Windows uma
    # junction (mklink /J) nao acusa os.path.islink e o os.walk DESCE nela —
    # podamos dirs[:] por realpath durante o walk (defesa-em-profundidade
    # uniforme com code_graph/local_surveyor, Regra 27c).
    root_real = os.path.realpath(repo_dir)

    def _walk(filtro):
        for root, dirs, files in os.walk(repo_dir):
            prune_walk_dirs(dirs, root, root_real, ignorar)
            for f in files:
                p = Path(root) / f
                if not path_within_root(p, root_real):
                    continue
                if filtro(p, f):
                    arquivos.append(p)

    # Camada 1: arquivos centrais (entry points, configs, READMEs)
    _walk(lambda p, f: f in nomes_centrais)
    # Camada 2: codigo de prioridade alta
    _walk(lambda p, f: p.suffix.lower() in prioridade)
    # Camada 3: resto das extensoes de codigo
    _walk(lambda p, f: p.suffix.lower() in resto)

    # deduplica mantendo ordem
    seen = set()
    result = []
    for p in arquivos:
        if p not in seen:
            seen.add(p)
            result.append(p)
    return result


def _montar_contexto(repo_dir: Path, arquivos: list[Path], max_chars: int = _MAX_CHARS_CONTEXTO) -> str:
    conteudo = ""
    for p in arquivos:
        texto = _ler_arquivo_seguro(p)
        if not texto.strip():
            continue
        rel = p.relative_to(repo_dir)
        trecho = f"\n--- {rel} ---\n{texto[:_MAX_CHARS_POR_ARQUIVO]}\n"
        if len(conteudo) + len(trecho) > max_chars:
            break
        conteudo += trecho
    return conteudo


def _get_readme(repo_dir: Path) -> str:
    root_real = os.path.realpath(repo_dir)
    for nome in ('README.md', 'readme.md', 'README.rst', 'README.txt', 'README'):
        f = repo_dir / nome
        # Regra 27c: README que é symlink para fora da raiz não é lido.
        if f.exists() and path_within_root(f, root_real):
            return _ler_arquivo_seguro(f)[:3000]
    return ""


# Pastas de dependências vendidas/artefatos de build: um manifesto de dependências
# (package.json, requirements.txt...) que mora nelas é de TERCEIRO, não do projeto.
_DIRS_DE_TERCEIROS = {
    '.git', 'node_modules', '__pycache__', '.reversa', 'venv', '.venv',
    'site-packages', 'vendor', 'bower_components', 'dist', 'build', 'target',
    '.next', '.nuxt',
}


def _achar_arquivos_por_nome(repo_dir: Path, nomes, ignorar=_DIRS_DE_TERCEIROS) -> dict[str, Path]:
    """Primeira ocorrência (walk top-down, mesma ordem do antigo `rglob`) de cada
    nome de `nomes` sob `repo_dir` → {nome: Path}.

    Etapa 3 (agents-b#6): substitui `repo_dir.rglob(nome)`, que descia em junction
    NTFS apontando para FORA da raiz (e em node_modules). Poda por realpath
    (`prune_walk_dirs`) + guarda por arquivo (`path_within_root`), Regra 27c.
    """
    alvos = {os.path.normcase(n): n for n in nomes}
    achados: dict[str, Path] = {}
    root_real = os.path.realpath(repo_dir)
    for root, dirs, files in os.walk(repo_dir):
        prune_walk_dirs(dirs, root, root_real, ignorar)
        for f in files:
            nome = alvos.get(os.path.normcase(f))
            if nome and nome not in achados:
                p = Path(root) / f
                if path_within_root(p, root_real):
                    achados[nome] = p
        if len(achados) == len(alvos):
            break
    return achados


def _fmt_json(obj, indent: int = 0) -> str:
    """Formata objetos Python como JSON legível para incluir em prompts."""
    try:
        return json.dumps(obj, ensure_ascii=False, indent=indent)
    except Exception:
        return str(obj)


# ---------------------------------------------------------------------------
# Normalização do JSON do LLM na FRONTEIRA dos agentes (xcut-contracts#3)
# ---------------------------------------------------------------------------
# O JSON que o LLM devolve é VÁLIDO, mas nem sempre tem os tipos documentados no
# prompt: modelos pequenos emitem `null`, um objeto ({"RN01": "..."}) ou uma
# string solta num campo que deveria ser lista, ou um objeto num campo Markdown/
# Mermaid — e às vezes nem devolvem um objeto no topo (lista/escalar). Os
# produtores (Scout, Archaeologist, Architect, Verifier) repassavam esses valores
# crus em `arts[...]` e os consumidores (`regras[:5]`, `len(adrs)`,
# `tech_stack[:12]`, `c4_context.strip()`, `m.get(...)`) quebravam: até 8 fases
# caíam e, sem o Writer, o pipeline virava 'Falha' (D-4). Cada produtor passa o
# JSON por estes coersores ANTES de devolver seus artefatos.


def _json_do_llm(res) -> dict:
    """`data` de uma resposta JSON do LLM (`_call_ollama`) como dict.

    `{}` quando a chamada falhou ou o JSON não é um objeto (lista/escalar) — o
    produtor cai no mesmo fallback de "JSON inválido". Uma lista com UM objeto
    (o modelo embrulhou a resposta em `[...]`) é desembrulhada.
    """
    if not isinstance(res, dict) or not res.get("success"):
        return {}
    data = res.get("data")
    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
        data = data[0]
    return data if isinstance(data, dict) else {}


def _texto_inline(valor) -> str:
    """Valor JSON qualquer como UMA linha de texto (item de lista, campo curto)."""
    if valor is None:
        return ""
    if isinstance(valor, str):
        return valor
    if isinstance(valor, dict):
        pares = ((str(k), _texto_inline(v)) for k, v in valor.items())
        return "; ".join(f"{k}: {v}" if v else k for k, v in pares)
    if isinstance(valor, (list, tuple)):
        return ", ".join(t for t in (_texto_inline(v) for v in valor) if t)
    return str(valor)


def _como_texto(valor, *, mermaid: bool = False) -> str:
    """Campo documentado como TEXTO (Markdown, resumo, diagrama Mermaid).

    None → ""; lista → um item por linha; objeto → "chave: valor" por linha. Com
    `mermaid=True` só str/lista valem: objeto ou escalar não é diagrama e vira ""
    — o consumidor usa o fallback determinístico em vez de gravar um bloco
    Mermaid inválido no Blueprint.
    """
    if isinstance(valor, str):
        return valor
    if isinstance(valor, (list, tuple)):
        return "\n".join(t for t in (_texto_inline(v) for v in valor) if t)
    if valor is None or mermaid:
        return ""
    if isinstance(valor, dict):
        pares = ((str(k), _texto_inline(v)) for k, v in valor.items())
        return "\n".join(f"{k}: {v}" if v else k for k, v in pares)
    return str(valor)


def _como_lista(valor) -> list:
    """Campo documentado como LISTA: None/""/{} → []; lista → a própria; objeto
    ou escalar → embrulhado numa lista de um item."""
    if isinstance(valor, list):
        return valor
    if isinstance(valor, tuple):
        return list(valor)
    if valor is None or valor == {} or (isinstance(valor, str) and not valor.strip()):
        return []
    return [valor]


def _lista_de_textos(valor) -> list[str]:
    """Campo documentado como LISTA DE STRINGS (regras_negocio, adrs, tech_stack...).

    Objeto no lugar da lista ({"RN01": "total > 0"}, {"backend": "fastapi"}) vira
    um item "chave: valor" por par; itens não-string viram texto de uma linha;
    nulos somem. Strings já válidas passam intactas.
    """
    if isinstance(valor, dict):
        pares = ((str(k), _texto_inline(v)) for k, v in valor.items())
        return [f"{k}: {v}" if v else k for k, v in pares]
    itens = []
    for item in _como_lista(valor):
        if isinstance(item, str):
            itens.append(item)
        elif (texto := _texto_inline(item)):
            itens.append(texto)
    return itens


def _lista_de_objetos(valor, *, textos: tuple = ("nome",), listas: tuple = (),
                      campo_valor: str | None = None) -> list[dict]:
    """Campo documentado como LISTA DE OBJETOS com "nome" (modules, entidades).

    - None/vazio → []; um objeto com "nome" → [objeto];
    - objeto SEM "nome" é um mapa nome → dados ({"Pedido": {...}} ou
      {"Pedido": ["id", ...]}): vira um objeto por par, e o valor que não é
      objeto vai para `campo_valor`;
    - item string/escalar → {"nome": texto}; item nulo some;
    - em cada objeto, as chaves de `textos` viram str e as de `listas` viram
      lista de strings (só quando presentes — ausentes seguem ausentes).
    """
    if isinstance(valor, dict) and valor and "nome" not in valor:
        brutos = []
        for chave, dado in valor.items():
            if isinstance(dado, dict):
                obj = dict(dado)
            else:
                obj = {campo_valor: dado} if campo_valor and dado is not None else {}
            if not obj.get("nome"):
                obj["nome"] = str(chave)
            brutos.append(obj)
    else:
        brutos = _como_lista(valor)
    objetos = []
    for item in brutos:
        if isinstance(item, dict):
            obj = dict(item)
        else:
            nome = _texto_inline(item)
            if not nome:
                continue
            obj = {"nome": nome}
        for chave in textos:
            if chave in obj and not isinstance(obj[chave], str):
                obj[chave] = _texto_inline(obj[chave])
        for chave in listas:
            if chave in obj:
                obj[chave] = _lista_de_textos(obj[chave])
        objetos.append(obj)
    return objetos


def _modulos(valor) -> list[dict]:
    return _lista_de_objetos(valor, textos=("nome", "arquivo", "responsabilidade"),
                             listas=("funcoes_principais",), campo_valor="responsabilidade")


def _entidades(valor) -> list[dict]:
    return _lista_de_objetos(valor, listas=("atributos", "relacionamentos"),
                             campo_valor="atributos")


def _mermaid(valor) -> str:
    return _como_texto(valor, mermaid=True)


# Tipos documentados das saídas de cada produtor (o que as fases seguintes esperam).
_ESQUEMA_SCOUT = {
    "inventory_md": _como_texto, "dependencies_md": _como_texto,
    "sistema_resumo": _como_texto, "tech_stack": _lista_de_textos,
}
_ESQUEMA_DOMINIO = {
    "modules": _modulos, "regras_negocio": _lista_de_textos, "adrs": _lista_de_textos,
    "entidades": _entidades, "flowchart_mermaid": _mermaid, "data_dictionary_md": _como_texto,
}
_ESQUEMA_ARQUITETURA = {
    "c4_context": _mermaid, "c4_containers": _mermaid, "c4_components": _mermaid,
    "erd_mermaid": _mermaid, "spec_impact_matrix_md": _como_texto, "topology_md": _como_texto,
}


def _normalizar_campos(dados, esquema: dict) -> dict:
    """Cópia de `dados` com cada campo de `esquema` PRESENTE coagido ao tipo
    documentado; as demais chaves passam intactas e as ausentes seguem ausentes.
    Idempotente: pode ser reaplicado a um artefato já normalizado."""
    if not isinstance(dados, dict):
        return {}
    saida = dict(dados)
    for chave, coagir in esquema.items():
        if chave in saida:
            saida[chave] = coagir(saida[chave])
    return saida
