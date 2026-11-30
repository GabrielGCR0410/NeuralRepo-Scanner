"""Extrai texto de arquivos (.txt, .docx, .pdf) e identifica URLs de repositórios e blocos de Skills de IA."""
import codecs
import re
import io
from pathlib import Path
from urllib.parse import urlsplit

# --- Limites de parsing (M-6) ---------------------------------------------
# Defesa contra documentos hostis/gigantes: um PDF ou DOCX cuidadosamente
# montado pode ter milhares de páginas/parágrafos e estourar CPU/memória ao
# ser parseado por inteiro. Validamos o tamanho dos bytes recebidos ANTES de
# entregar a biblioteca de parsing, e truncamos a quantidade de páginas/
# parágrafos efetivamente lidas. KISS: limites constantes, sem configuração.
_MAX_INPUT_BYTES = 50 * 1024 * 1024   # 50 MB de arquivo recebido (txt/pdf/docx)
_MAX_PDF_PAGES = 500                   # páginas de PDF efetivamente lidas
_MAX_DOCX_PARAGRAPHS = 50_000          # parágrafos de DOCX efetivamente lidos

# Assinatura de arquivo OLE/CFB — o formato do .doc do Word 97-2003.
_MAGIC_OLE = bytes.fromhex("D0CF11E0A1B11AE1")


def extract_text(filename: str, file_bytes: bytes) -> str:
    """Extrai texto puro de um arquivo baseado na extensão.

    Valida o tamanho dos bytes recebidos (`_MAX_INPUT_BYTES`) antes de
    qualquer parsing — um arquivo acima do limite é rejeitado com ValueError,
    evitando que a biblioteca de parsing processe um payload hostil.
    """
    if len(file_bytes) > _MAX_INPUT_BYTES:
        raise ValueError(
            f"Arquivo excede o tamanho máximo de {_MAX_INPUT_BYTES} bytes "
            f"({len(file_bytes)} bytes recebidos)."
        )
    ext = Path(filename).suffix.lower()
    if ext == ".txt":
        return _decodificar_txt(file_bytes)
    elif ext == ".pdf":
        return _extract_pdf(file_bytes)
    elif ext in (".docx", ".doc"):
        # vcs-sources#17: o .doc do Word 97-2003 é um arquivo OLE, não o zip
        # OOXML que o python-docx lê — antes caía em 'Erro ao ler DOCX: File is
        # not a zip file'. Um '.doc' que na verdade é OOXML continua sendo lido.
        if file_bytes.startswith(_MAGIC_OLE):
            raise ValueError(
                "Arquivo .doc do Word 97-2003 não é suportado: salve-o como .docx "
                "(Arquivo > Salvar como) e envie de novo."
            )
        return _extract_docx(file_bytes)
    else:
        raise ValueError(f"Formato de arquivo não suportado: {ext}. Use .txt, .pdf ou .docx")


# --- Codificação dos .md/.txt do usuário (brokers#22) -----------------------
_BOMS_UTF16 = ((codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"))


def codificacao_do_texto(inicio: bytes) -> str:
    r"""Codec de um arquivo de texto do usuário pelos seus primeiros bytes.

    UTF-16 com BOM (FF FE / FE FF — a saída padrão do `Out-File` do Windows
    PowerShell 5.1; há Radars/Roadmaps assim no portfólio) -> 'utf-16-le' /
    'utf-16-be'; o resto -> 'utf-8'. Com esses codecs EXPLÍCITOS o BOM (inclusive
    o do UTF-8) vira '\ufeff' no início do texto e volta idêntico ao regravar:
    decodificar e codificar de novo devolve os MESMOS bytes.
    """
    for bom, codec in _BOMS_UTF16:
        if inicio.startswith(bom):
            return codec
    return "utf-8"


def _decodificar_txt(file_bytes: bytes) -> str:
    """Texto de um .txt enviado: BOM primeiro, depois UTF-8, depois ANSI (vcs-sources#18).

    Antes era UTF-8 com errors='ignore': o .txt 'Unicode' do Bloco de Notas
    (UTF-16 com BOM) virava texto intercalado de NUL — nenhuma URL era achada —
    e o ANSI (cp1252) perdia os acentos. Sem BOM e sem UTF-8 válido, vale o
    cp1252 do Windows; o latin-1 final nunca falha (bytes indefinidos no cp1252).
    """
    codec = codificacao_do_texto(file_bytes)
    if codec != "utf-8":
        texto = file_bytes.decode(codec, errors="replace")
        return texto[1:] if texto.startswith("﻿") else texto
    for codec in ("utf-8-sig", "cp1252"):
        try:
            return file_bytes.decode(codec)
        except UnicodeDecodeError:
            continue
    return file_bytes.decode("latin-1")


def ler_texto_do_usuario(caminho, max_chars: int = -1, errors: str = "strict") -> str:
    r"""Lê (só leitura) um .md/.txt do usuário em UTF-8 ou UTF-16 com BOM.

    Fins de linha normalizados como no modo texto e sem o BOM. Antes os leitores
    usavam 'utf-8' fixo: um arquivo UTF-16 era pulado (estrito) ou virava texto
    intercalado de NUL (`errors='ignore'`), onde nenhuma URL era achada.
    `max_chars` segue `read()` (-1 = tudo).
    """
    with open(caminho, "rb") as f:
        codec = codificacao_do_texto(f.read(2))
    with open(caminho, "r", encoding=codec, errors=errors) as f:
        texto = f.read(max_chars)
    return texto[1:] if texto.startswith("\ufeff") else texto


_FILE_EXTS_SUSPEITAS = (
    ".md", ".py", ".js", ".ts", ".tsx", ".jsx", ".json", ".yaml", ".yml",
    ".html", ".css", ".scss", ".png", ".jpg", ".jpeg", ".gif", ".svg",
    ".webp", ".pdf", ".zip", ".tar", ".gz", ".txt", ".log", ".csv",
    ".xlsx", ".xls", ".docx", ".pptx", ".sh", ".bash", ".rb", ".go",
    ".rs", ".java", ".c", ".cpp", ".h", ".hpp", ".php", ".swift", ".kt",
    ".sql", ".env", ".lock", ".toml", ".cfg", ".ini",
)

_GH_PATHS_NAO_REPO = {
    "blob", "tree", "raw", "wiki", "issues", "pulls", "pull",
    "actions", "projects", "security", "pulse", "graphs",
    "network", "discussions", "releases", "tags", "commit",
    "commits", "compare", "milestones",
}

# Rotas de projeto RESERVADAS pelo GitLab (nenhum grupo/projeto pode ter esse
# nome): a partir do 3º segmento, marcam onde o caminho do projeto — namespace
# com subgrupos — acaba (`grupo/sub/proj/-/blob/...`, legado `grupo/proj/tree/x`).
_GITLAB_ROTAS_RESERVADAS = frozenset({
    "-", "badges", "blame", "blob", "builds", "commits", "create", "create_dir",
    "edit", "environments", "files", "find_file", "new", "preview", "raw",
    "refs", "tree", "update", "wikis",
})

# Sub-páginas de um recurso do Hugging Face (`.../<recurso>/tree/main`, etc.).
_HF_SUBPAGINAS = frozenset({
    "tree", "blob", "resolve", "raw", "commit", "commits", "discussions",
    "settings", "viewer", "edit",
})

# Segmento que, logo DEPOIS da raiz do repositório, indica uma sub-página.
_SUBPAGINAS_DE_REPO = frozenset(_GH_PATHS_NAO_REPO) | _HF_SUBPAGINAS | _GITLAB_ROTAS_RESERVADAS


def _profundidade_raiz_repo(host: str, segmentos: list[str]) -> int:
    """Quantos segmentos do path formam a RAIZ do repositório neste host.

    Padrão `host/<owner>/<repo>` (2). No Hugging Face, datasets e Spaces têm um
    segmento a mais (`/datasets/<owner>/<nome>`, `/spaces/<owner>/<nome>`). O
    GitLab aceita subgrupos (`grupo/sub/.../projeto`): a raiz vai até o
    separador `/-/` ou outra rota reservada (blob/raw/tree...) a partir do 3º
    segmento; sem nenhuma, o path inteiro é namespace + projeto.
    """
    if host.endswith("huggingface.co") and segmentos and segmentos[0].lower() in ("datasets", "spaces"):
        return 3
    if "gitlab" in host:
        for i, segmento in enumerate(segmentos):
            if i >= 2 and segmento.lower() in _GITLAB_ROTAS_RESERVADAS:
                return i
        return len(segmentos)
    return 2


def caminho_do_projeto_gitlab(url: str) -> str:
    """Caminho COMPLETO do projeto numa URL do GitLab (`grupo/sub/projeto`).

    Vai até o `/-/` ou outra rota reservada (vcs-sources#7: subgrupos são padrão
    no GitLab e só os 2 primeiros segmentos apontavam para um GRUPO); o sufixo
    `.git` do último segmento sai. Devolve "" se não houver pelo menos
    `<namespace>/<projeto>`.
    """
    try:
        partes = urlsplit((url or "").strip())
    except ValueError:
        return ""
    segmentos = [s for s in partes.path.split("/") if s]
    raiz = segmentos[:_profundidade_raiz_repo("gitlab.com", segmentos)]
    if len(raiz) < 2:
        return ""
    raiz[-1] = re.sub(r"\.git$", "", raiz[-1])
    return "/".join(raiz) if raiz[-1] else ""


def _eh_url_de_arquivo(url: str) -> bool:
    """Retorna True se a URL aponta para um ARQUIVO dentro de um repositório.

    Só conta quando a URL PASSA da raiz do repositório e o último segmento do
    path termina numa extensão conhecida — ex.: `.../repo/blob/main/README.md`,
    `raw.githubusercontent.com/owner/repo/main/setup.py`. A raiz em si NUNCA é
    arquivo: há repositórios legítimos cujo NOME termina em "extensão"
    (ggml-org/llama.cpp, vercel/next.js, mrdoob/three.js, google-labs-code/
    design.md). O antigo `endswith` sobre a URL inteira fazia `find_repo_urls`
    descartá-los em silêncio e `POST /api/history/cleanup` apagá-los do
    histórico (vcs-sources#0/#1).
    """
    try:
        partes = urlsplit((url or "").strip())
    except ValueError:
        return False
    segmentos = [s for s in partes.path.split("/") if s]
    host = (partes.hostname or "").lower()
    if len(segmentos) <= _profundidade_raiz_repo(host, segmentos):
        return False
    return segmentos[-1].lower().endswith(_FILE_EXTS_SUSPEITAS)


def _eh_url_de_navegacao(url: str) -> bool:
    """Detecta URLs que apontam para sub-paginas (blob/tree/issues/...) e nao para o repo raiz.

    Olha o segmento logo DEPOIS da raiz do repositório no host
    (`_profundidade_raiz_repo`), nunca uma posição fixa do path: com a posição
    fixa (o 3º segmento), dataset/Space do HF (`/datasets/<dono>/security`) e
    projeto de subgrupo do GitLab (`/grupo/sub/security`) eram tomados por
    sub-página e `POST /api/history/cleanup {"delete": true}` os APAGAVA
    (data-routers#2).
    """
    try:
        partes = urlsplit((url or "").strip())
    except ValueError:
        return False
    segmentos = [s for s in partes.path.split("/") if s]
    host = (partes.hostname or "").lower()
    raiz = _profundidade_raiz_repo(host, segmentos)
    if len(segmentos) <= raiz:
        return False
    return segmentos[raiz].lower() in _SUBPAGINAS_DE_REPO


# URL de repositório num texto: host suportado (qualquer caixa, com ou sem
# 'www.') + o path inteiro — a raiz é recortada por host em `find_repo_urls`.
_RE_URL_REPO = re.compile(
    r'https?://(?:www\.)?(github\.com|gitlab\.com|bitbucket\.org|huggingface\.co)'
    r'((?:/[\w\-\.]+){2,})',
    re.IGNORECASE,
)


def find_repo_urls(text: str) -> list[str]:
    """Encontra URLs de repositorios GitHub, GitLab, Bitbucket e Hugging Face no texto.
    Remove duplicatas, URLs apontando para arquivos individuais (.md, .py, etc) e
    URLs de sub-paginas como /blob, /tree, /issues, etc. Tambem desconta caracteres
    de pontuacao colados ao final.

    Devolve a RAIZ de cada repositório na forma canônica — `https://`, host em
    minúsculas e sem `www.` (vcs-sources#6: `get_repo_details` só roteia essa
    forma, e o mesmo repo escrito de dois jeitos virava duas análises):
      - GitHub/Bitbucket/modelos do HF: `host/<owner>/<repo>`;
      - datasets/Spaces do HF: `/datasets|spaces/<dono>/<nome>` — o item
        truncado `/datasets/<dono>` não sai mais (vcs-sources#4); dataset
        canônico de um nome só (`/datasets/squad`, também com sub-página como
        `/viewer`) continua `/datasets/<nome>`;
      - GitLab: namespace COMPLETO com subgrupos, até `/-/` ou rota reservada
        (vcs-sources#7).
    """
    special_paths = {
        "orgs", "settings", "features", "marketplace", "explore",
        "topics", "sponsors", "login", "join", "codespaces",
        "models", "datasets", "spaces", "docs", "blog", "pricing"
    }

    cleaned = set()
    for match in _RE_URL_REPO.finditer(text or ""):
        domain = match.group(1).lower()
        caminho = match.group(2).rstrip(".,;:!?)]}>")
        segmentos = [s for s in caminho.split("/") if s]
        if len(segmentos) < 2:
            continue
        first_segment = segmentos[0].lower()

        if domain == "huggingface.co":
            if first_segment in {"docs", "blog", "pricing", "login", "join"}:
                continue
        if domain == "github.com" and first_segment in special_paths:
            continue
        if domain in ["gitlab.com", "bitbucket.org"] and first_segment in {"explore", "dashboard", "projects", "users"}:
            continue

        if domain == "gitlab.com":
            raiz = caminho_do_projeto_gitlab(f"https://{domain}{caminho}").split("/")
        elif domain == "huggingface.co" and first_segment in ("datasets", "spaces"):
            # 3º segmento que é sub-página ('/viewer', '/tree') = dataset
            # canônico de um nome só; senão, é o <nome> de '<dono>/<nome>'.
            profundo = len(segmentos) >= 3 and segmentos[2].lower() not in _HF_SUBPAGINAS
            raiz = segmentos[:3] if profundo else segmentos[:2]
        else:
            raiz = segmentos[:2]
        raiz[-1] = re.sub(r"\.git$", "", raiz[-1])
        if len(raiz) < 2 or not all(raiz):
            continue
        clean_url = f"https://{domain}/" + "/".join(raiz)

        # `clean_url` já é a raiz: o filtro de arquivo só descarta o que passa
        # da raiz. Nome de repo com cara de extensão (llama.cpp, next.js,
        # design.md) é repositório, não arquivo.
        if _eh_url_de_arquivo(clean_url):
            continue
        if _eh_url_de_navegacao(clean_url):
            continue

        cleaned.add(clean_url)

    return sorted(cleaned)



def find_skill_blocks(text: str) -> list[dict]:
    """
    Detecta blocos de conteúdo que parecem ser Skills de IA no texto.
    Reconhece dois formatos:
    - Headers Markdown '# Skill:' ou '# Skill Jurídica:'
    - YAML frontmatter com campos 'name:' e 'description:'
    """
    skills = []

    skill_headers = re.finditer(
        r'^#\s+(?:Skill(?:\s+Jurídica)?:\s*)(.+)$',
        text,
        re.MULTILINE | re.IGNORECASE
    )
    for match in skill_headers:
        name = match.group(1).strip()
        next_header = re.search(r'^#\s+', text[match.end():], re.MULTILINE)
        end = match.end() + next_header.start() if next_header else len(text)
        content = text[match.start():end].strip()
        if len(content) > 100:
            skills.append({"nome": name, "conteudo": content})

    # vcs-sources#19: o bloco de frontmatter é achado inteiro e 'name:' /
    # 'description:' são lidos nele em QUALQUER ordem, com outras chaves antes ou
    # entre elas (version, license...). O regex antigo exigia 'name:' logo após o
    # '---' e 'description:' na linha seguinte. O conteúdo da skill continua sendo
    # o frontmatter + o corpo até o próximo '\n---' (ou o fim do texto).
    pos = 0
    while True:
        match = _FRONTMATTER_RE.search(text, pos)
        if not match:
            break
        name = _CAMPO_NAME_RE.search(match.group(1))
        if not (name and _CAMPO_DESCRIPTION_RE.search(match.group(1))):
            # Não é skill: o '---' de fechamento pode abrir o próximo bloco.
            pos = text.rfind("\n", 0, match.end()) + 1
            continue
        fim = text.find("\n---", match.end())
        fim = len(text) if fim == -1 else fim
        pos = fim
        name = name.group(1).strip()
        content = text[match.start():fim].strip()
        if not any(s["nome"].lower() == name.lower() for s in skills):
            if len(content) > 100:
                skills.append({"nome": name, "conteudo": content})

    return skills


_FRONTMATTER_RE = re.compile(r"^[ \t]*---[ \t]*\r?\n(.*?)\r?\n[ \t]*---", re.MULTILINE | re.DOTALL)
_CAMPO_NAME_RE = re.compile(r"^[ \t]*name:[ \t]*(\S.*?)\s*$", re.MULTILINE)
_CAMPO_DESCRIPTION_RE = re.compile(r"^[ \t]*description:[ \t]*\S", re.MULTILINE)


def _extract_pdf(file_bytes: bytes) -> str:
    """Extrai texto de um PDF usando PyPDF2.

    Lê no máximo `_MAX_PDF_PAGES` páginas (`reader.pages[:500]`) — um PDF com
    dezenas de milhares de páginas não consegue mais consumir CPU/memória sem
    limite no parsing.
    """
    try:
        from PyPDF2 import PdfReader
        reader = PdfReader(io.BytesIO(file_bytes))
        pages = reader.pages[:_MAX_PDF_PAGES]
        pages_text = [page.extract_text() for page in pages if page.extract_text()]
        return "\n\n".join(pages_text)
    except Exception as e:
        raise ValueError(f"Erro ao ler PDF: {str(e)}")


def _extract_docx(file_bytes: bytes) -> str:
    """Extrai texto de um DOCX usando python-docx.

    Lê o corpo NA ORDEM do documento — parágrafos E tabelas, inclusive tabelas
    aninhadas em células e blocos de controle de conteúdo — e, por fim, os
    cabeçalhos/rodapés próprios de cada seção (vcs-sources#5: `doc.paragraphs`
    não inclui o texto das células, e listas de repositórios no Word costumam
    ser tabelas). Percurso iterativo (sem recursão), cada célula lida uma vez.

    Lê no máximo `_MAX_DOCX_PARAGRAPHS` parágrafos, somando todas as fontes —
    limita o trabalho de parsing diante de um DOCX com contagem hostil de
    parágrafos.
    """
    try:
        from docx import Document
        from docx.oxml.ns import qn
        from docx.text.paragraph import Paragraph

        doc = Document(io.BytesIO(file_bytes))
        tag_p, tag_tbl, tag_tr, tag_tc = qn("w:p"), qn("w:tbl"), qn("w:tr"), qn("w:tc")
        tag_sdt, tag_sdt_content = qn("w:sdt"), qn("w:sdtContent")

        raizes = [doc.element.body]
        for section in doc.sections:
            for parte in (section.header, section.footer,
                          section.first_page_header, section.first_page_footer,
                          section.even_page_header, section.even_page_footer):
                if not parte.is_linked_to_previous:
                    raizes.append(parte._element)

        paragraphs = []
        lidos = 0
        for raiz in raizes:
            pilha = [iter(raiz)]
            while pilha and lidos < _MAX_DOCX_PARAGRAPHS:
                elemento = next(pilha[-1], None)
                if elemento is None:
                    pilha.pop()
                    continue
                if elemento.tag == tag_p:
                    lidos += 1
                    texto = Paragraph(elemento, doc).text
                    if texto.strip():
                        paragraphs.append(texto)
                elif elemento.tag == tag_tbl:
                    # Linha -> célula -> blocos da célula (parágrafos/tabelas).
                    celulas = (tc for tr in elemento.iterchildren(tag_tr)
                               for tc in tr.iterchildren(tag_tc))
                    pilha.append(bloco for tc in celulas for bloco in tc)
                elif elemento.tag == tag_sdt:
                    pilha.append(bloco for conteudo in elemento.iterchildren(tag_sdt_content)
                                 for bloco in conteudo)
        return "\n\n".join(paragraphs)
    except Exception as e:
        raise ValueError(f"Erro ao ler DOCX: {str(e)}")
