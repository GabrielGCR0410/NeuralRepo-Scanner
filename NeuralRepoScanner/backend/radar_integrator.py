import logging
import os
import re
import tempfile
from backend.config import PROJECTS_PATH

logger = logging.getLogger(__name__)

# Marcador de fim de entrada (HTML-comment difícil de forjar pelo LLM). Toda
# entrada NOVA termina com ele, permitindo localizar/substituir o bloco-alvo
# com precisão. Entradas LEGADAS (terminadas em '---') continuam suportadas
# via fallback de regex ancorado no próximo '## [' ou EOF (H-4).
ENTRY_END_MARKER = "<!-- /verificador-entry -->"

# Linhas que, sozinhas, forjam separadores horizontais Markdown (thematic
# break). Se um campo do LLM contiver uma destas, ela quebraria a estrutura
# do Radar e enganaria o regex de substituição (truncava no primeiro '---').
_HR_LINE_RE = re.compile(r"^[ \t]{0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")

# Prefixo de heading ATX ('#', '##', ... até 6) no início de uma linha. Um
# campo do LLM com '## Falso' injetaria um falso cabeçalho de entrada.
_HEADING_PREFIX_RE = re.compile(r"^[ \t]*#{1,6}[ \t]+")

# Delimitadores de comentário HTML. Se um campo do LLM contiver
# ``<!-- /verificador-entry -->`` (o próprio ENTRY_END_MARKER) ou qualquer
# ``<!-- ... -->``, esse marcador FORJADO sobreviveria à interpolação e, na
# re-atualização da MESMA entrada, ``content.find(ENTRY_END_MARKER)`` casaria o
# marcador inline em vez do fim real do bloco — deixando conteúdo órfão (H-4).
# Removemos as DUAS sequências antes do processamento por-linha, de forma que
# nenhum comentário HTML (e portanto nenhum marcador) sobreviva.
_HTML_COMMENT_DELIM_RE = re.compile(r"<!--|-->")


def _sanitize(s) -> str:
    r"""Neutraliza conteúdo do LLM antes de escrevê-lo no Radar (H-4).

    O conteúdo gerado por LLM (description/applicability/warnings/item_name)
    é INTERPOLADO cru no Markdown do Radar. Sem tratamento, um campo contendo
    uma linha ``---`` (separador), ``## Algo`` (heading) ou o literal do
    marcador de fim de entrada (``<!-- /verificador-entry -->``) forja a
    estrutura do arquivo: o regex/``find`` de substituição truncava no primeiro
    ``---``/marcador injetado e podia apagar/corromper a entrada vizinha ou
    deixar conteúdo órfão.

    Esta função:
      (z) PRIMEIRO remove os delimitadores de comentário HTML (``<!--`` e
          ``-->``) de TODO o texto, de modo que o ENTRY_END_MARKER (e qualquer
          ``<!-- ... -->``) não possa ser forjado e sobreviver à interpolação;
    e então, por linha:
      (a) neutraliza linhas que sejam SÓ um separador horizontal Markdown
          (``---`` / ``***`` / ``___`` e variações com espaços) prefixando-as
          de modo que deixem de ser interpretadas como ``<hr>``/fim de bloco;
      (b) remove o prefixo de heading ATX (``#``..``######`` seguido de
          espaço) no início da linha, para que ``## Falso`` não vire cabeçalho;
      (c) colapsa quebras de linha problemáticas — converte CR/CRLF em LF e
          não deixa o texto introduzir marcadores que forjem a estrutura.
    """
    if s is None:
        return ""
    text = str(s)
    # Normaliza fins de linha (CRLF/CR -> LF) para um tratamento por-linha
    # estável e para não reintroduzir CR no arquivo final.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # (z) Neutraliza delimitadores de comentário HTML ANTES do tratamento
    # por-linha — assim o ENTRY_END_MARKER e qualquer '<!-- ... -->' forjado
    # pelo LLM deixam de existir como comentário (H-4).
    text = _HTML_COMMENT_DELIM_RE.sub("", text)

    linhas_saneadas = []
    for linha in text.split("\n"):
        # (a) Linha que é só um separador horizontal: neutraliza prefixando
        # com aspas de citação + zero-width, de forma que deixe de ser <hr>
        # e não corresponda mais ao padrão de fim de bloco.
        if _HR_LINE_RE.match(linha):
            linha = "​" + linha.replace("-", "‑")  # hífen não-quebrável
            linhas_saneadas.append(linha)
            continue
        # (b) Remove prefixo de heading ('#'/'##'/...) no início da linha.
        linha = _HEADING_PREFIX_RE.sub("", linha)
        linhas_saneadas.append(linha)

    # (c) Colapsa para uma única linha lógica nos campos de uma linha do Radar
    # (description/applicability/warnings/item_name são renderizados em '- **X:**
    # valor'); juntamos com espaço para não quebrar a lista nem o cabeçalho.
    saneado = " ".join(parte.strip() for parte in linhas_saneadas if parte.strip() != "")
    return saneado.strip()


def _sanitize_url(u) -> str:
    r"""Neutraliza a URL antes de interpolá-la no cabeçalho do Radar (H-4).

    ``item_url`` é interpolado cru em ``## [nome](url)``. Sem tratamento, uma
    URL com ``)`` FECHARIA o link markdown e injetaria conteúdo após ele
    (forjando estrutura/cabeçalho); uma quebra de linha quebraria a linha do
    cabeçalho; e ``<!--``/``-->`` permitiria forjar o marcador de fim de
    entrada dentro do próprio cabeçalho.

    Removemos, portanto: quebras de linha (CR/LF), os delimitadores de
    comentário HTML (``<!--``/``-->``) e o caractere ``)`` — garantindo que o
    header da entrada não possa ser forjado por ``item_url``.
    """
    if u is None:
        return ""
    url = str(u)
    # Remove quebras de linha (e tabs/whitespace de borda) que quebrariam a
    # linha única do cabeçalho.
    url = url.replace("\r", "").replace("\n", "")
    # Remove delimitadores de comentário HTML (não podem forjar o marcador).
    url = _HTML_COMMENT_DELIM_RE.sub("", url)
    # Remove ')' — fecharia o link markdown e injetaria conteúdo no cabeçalho.
    url = url.replace(")", "")
    return url.strip()


_PREFIXO_RADAR = "Radar_de_Reaproveitamento"


def _nomes_do_radar(project_name: str) -> list:
    """Nomes de arquivo aceitos para o Radar do projeto, em ordem de preferência.

    A convenção do portfólio (igual à dos Roadmaps) troca espaço por '_'
    (``Radar_de_Reaproveitamento_IA_Jurídica.md``); a grafia com o nome cru da
    pasta é a que versões antigas deste integrador criavam por engano.
    """
    nomes = [f"{_PREFIXO_RADAR}_{project_name.replace(' ', '_')}.md"]
    cru = f"{_PREFIXO_RADAR}_{project_name}.md"
    if cru not in nomes:
        nomes.append(cru)
    return nomes


def _localizar_radar(project_dir: str, project_name: str):
    """Caminho do Radar JÁ EXISTENTE do projeto, ou ``None`` (brokers#2).

    Montar o nome com o nome cru da pasta ('Projeto Delta') nunca achava o
    Radar do usuário ('..._Projeto_Delta.md') e criava um SEGUNDO arquivo, que
    passava a receber todas as injeções. Ordem de busca:
      1. cada grafia de ``_nomes_do_radar`` na raiz e depois um nível abaixo
         (Versão Ativa em subpasta) — a grafia com '_' vence um par duplicado;
      2. qualquer ``Radar_de_Reaproveitamento*.md`` na raiz do projeto (o mesmo
         critério que o radar_broker usa para reconhecer um Radar).
    """
    if not os.path.isdir(project_dir):
        return None
    subpastas = sorted(
        os.path.join(project_dir, e) for e in os.listdir(project_dir)
        if os.path.isdir(os.path.join(project_dir, e))
    )
    for nome in _nomes_do_radar(project_name):
        for pasta in [project_dir] + subpastas:
            candidato = os.path.join(pasta, nome)
            if os.path.isfile(candidato):
                return candidato
    for entry in sorted(os.listdir(project_dir)):
        candidato = os.path.join(project_dir, entry)
        if entry.startswith(_PREFIXO_RADAR) and entry.endswith(".md") and os.path.isfile(candidato):
            return candidato
    return None


def _na_quebra(texto: str, nl: str) -> str:
    """Normaliza os fins de linha de ``texto`` para ``nl`` (o do arquivo do usuário)."""
    return texto.replace("\r\n", "\n").replace("\n", nl)


def update_project_radar(project_name: str, item_name: str, item_url: str, analysis_data: dict):
    """
    Injeta a análise de um repositório ou skill diretamente no arquivo Radar de Reaproveitamento do projeto.
    Segue a nomenclatura obrigatória: Radar_de_Reaproveitamento_[Nome_do_Projeto].md
    """
    # 1. Tentar localizar a pasta do projeto
    project_dir = os.path.join(PROJECTS_PATH, project_name)
    if not os.path.exists(project_dir):
        # Tentar busca case-insensitive ou parcial se falhar
        for entry in os.listdir(PROJECTS_PATH):
            if entry.lower() == project_name.lower():
                project_dir = os.path.join(PROJECTS_PATH, entry)
                project_name = entry # Normaliza o nome
                break
        else:
            logger.warning(f"Projeto {project_name} não encontrado para injeção de Radar.")
            return False

    # 2. Localizar o arquivo Radar EXISTENTE (brokers#2: pelas duas grafias do
    # nome e, por fim, qualquer Radar na raiz). Só cria um novo — sempre com a
    # grafia com '_' — quando o projeto não tem nenhum (a criação acontece na
    # gravação abaixo, sob o lock do arquivo).
    radar_path = _localizar_radar(project_dir, project_name)
    if radar_path is None:
        radar_path = os.path.join(project_dir, _nomes_do_radar(project_name)[0])

    # 3. Formatar a entrada do Radar — SANITIZA cada campo do LLM antes de
    # interpolar (H-4): item_name, description, applicability e warnings podem
    # conter '---'/'## ' que forjariam a estrutura do Radar. nivel_risco,
    # seguro e atualizado_em vêm do MESMO JSON do LLM e também passam pelo
    # saneamento (brokers#7: '\n<!-- /verificador-entry -->\n## [X](url)'
    # neles fechava a entrada antes da hora e forjava um cabeçalho).
    risk_level = _sanitize(analysis_data.get("nivel_risco")) or "Desconhecido"
    is_safe = _sanitize(analysis_data.get("seguro")) or "Indeterminado"
    data_analise = _sanitize(analysis_data.get("atualizado_em")) or "N/A"
    description = _sanitize(analysis_data.get("descricao_simplificada", ""))
    applicability = _sanitize(analysis_data.get("aplicabilidade", ""))
    warnings = _sanitize(analysis_data.get("cuidados_implementacao", ""))
    safe_item_name = _sanitize(item_name)
    # item_url também é interpolado cru no cabeçalho '## [nome](url)'; sanea
    # para que ')'/quebras de linha/'<!--' não forjem o header (H-4).
    safe_item_url = _sanitize_url(item_url)

    new_entry = f"""
## [{safe_item_name}]({safe_item_url})
- **Status de Segurança:** {is_safe} (Risco: {risk_level})
- **Descrição:** {description}
- **Aplicabilidade:** {applicability}
- **Cuidados na Implementação:** {warnings}
- **Data de Análise:** {data_analise}

{ENTRY_END_MARKER}
"""

    # 4. Ler o conteúdo atual e verificar se o item já existe (evitar duplicata no arquivo)
    # Import tardio: radar_broker (dono do lock compartilhado M-21) puxa os
    # módulos de LLM/busca, que este integrador não precisa carregar no import.
    from backend.radar_broker import ler_md, lock_para_path
    try:
        # brokers#5: o ciclo ler -> localizar -> gravar inteiro sob o MESMO lock
        # dos brokers (radar/roadmap/translate): antes esta escrita não usava o
        # lock e se perdia quando outro broker regravava um snapshot antigo.
        with lock_para_path(radar_path):
            if os.path.exists(radar_path):
                # Leitura/escrita SEM traduzir fins de linha e na codificação do
                # arquivo (brokers#22: UTF-16 com BOM estourava o 'utf-8' fixo):
                # o conteúdo do usuário volta com os mesmos bytes. A entrada nova
                # usa o fim de linha que o arquivo já usa.
                content, codificacao = ler_md(radar_path)
            else:
                # Radar novo: cabeçalho com o fim de linha do SO, como antes.
                content = _na_quebra(
                    f"# Radar de Reaproveitamento — {project_name}\n\nEste arquivo contém repositórios e soluções validadas pelo Verificador de Repositórios.\n\n",
                    os.linesep,
                )
                codificacao = "utf-8"
            nl = "\r\n" if "\r\n" in content else "\n"

            # Localiza/substitui a entrada existente (pela URL; ver
            # _localizar_bloco_existente). O nome usado no heading é o JÁ
            # SANITIZADO (foi assim que entradas novas foram gravadas); para
            # entradas legadas usamos também o nome cru, pois podem ter sido
            # escritas antes do saneamento.
            existing_block = _localizar_bloco_existente(content, safe_item_name, item_name, safe_item_url)
            nova_str = _na_quebra(new_entry.strip() + "\n", nl)
            if existing_block is not None:
                ini, fim = existing_block
                content = content[:ini] + nova_str + content[fim:]
            else:
                # Garante separação visual ao anexar (sem colar no conteúdo prévio).
                if content and not content.endswith("\n"):
                    content += nl
                content += _na_quebra(new_entry, nl)

            _escrita_atomica(radar_path, content, newline="", encoding=codificacao)
        return True
    except Exception as e:
        logger.warning(f"Erro ao atualizar radar: {e}")
        return False


# Cabeçalho de uma entrada: '## [<nome>](<url>)'. O nome vai (preguiçoso) até
# o primeiro '](' — nome com ']' continua legível.
_CABECALHO_ENTRADA_RE = re.compile(
    r"^[ \t]*##[ \t]+\[(?P<nome>[^\r\n]*?)\][ \t]*\((?P<url>[^)\r\n]*)\)?",
    re.MULTILINE,
)
# Início do cabeçalho de QUALQUER entrada ('## [').
_PROX_ENTRADA_RE = re.compile(r"^[ \t]*##[ \t]+\[", re.MULTILINE)
# Heading ATX de qualquer nível ('# ', '## Soluções...', '## Notas do usuário').
_HEADING_LINHA_RE = re.compile(r"^[ \t]{0,3}#{1,6}(?:[ \t]|\r?$)", re.MULTILINE)
# Linha que é só um separador horizontal ('---', '***', '___' e variações).
_SEPARADOR_LINHA_RE = re.compile(r"^[ \t]{0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*\r?$", re.MULTILINE)
# Último campo do formato LEGADO: '---'/'## ' que aparecem ANTES dele são
# conteúdo cru do LLM (escrito antes do saneamento), não o fim da entrada.
_ULTIMO_CAMPO_LEGADO_RE = re.compile(r"^[ \t]*- \*\*Data de Análise:\*\*", re.MULTILINE)
# Nome que os runners usam quando o LLM não devolve nome: não identifica nada.
_NOME_GENERICO = "Repositório"


def _eh_url_remota(url: str) -> bool:
    return bool(re.match(r"(?i)https?://", url or ""))


def _normalizar_url(url: str) -> str:
    """Forma comparável da URL/chave de uma entrada (brokers#6).

    URL remota: esquema/`www.`/caixa do host, barra final e sufixo `.git` não
    importam (no GitHub o path também não diferencia maiúsculas). Chave de
    skill (caminho local) fica como está, só sem espaços nas bordas.
    """
    u = (url or "").strip()
    m = re.match(r"(?i)https?://(?:www\.)?([^/]+)(.*)", u)
    if not m:
        return u
    host, caminho = m.group(1).lower(), m.group(2).rstrip("/")
    caminho = re.sub(r"\.git$", "", caminho)
    if host == "github.com":
        caminho = caminho.lower()
    return f"https://{host}{caminho}"


def _nome_identifica(nome: str, url_cabecalho: str, url_item: str) -> bool:
    """O NOME basta para dizer que a entrada existente é deste item? (brokers#6)

    Repositório remoto é identificado pela URL (já comparada antes): outro repo
    com o mesmo nome curto ('sam') é OUTRA entrada. O fallback genérico
    'Repositório' nunca identifica. Skill (chave local) mantém o casamento por
    nome para migrar entradas com a chave no formato antigo (sem '#'); duas
    chaves no formato atual e diferentes são skills diferentes.
    """
    if nome == _NOME_GENERICO:
        return False
    if not url_cabecalho or not url_item:
        return True
    if _eh_url_remota(url_cabecalho) or _eh_url_remota(url_item):
        return False
    return not ("#" in url_cabecalho and "#" in url_item)


def _localizar_bloco_existente(content: str, safe_item_name: str, raw_item_name: str, item_url: str):
    r"""Encontra o intervalo (início, fim) da entrada existente a substituir.

    Retrocompatível (H-4):
      1) Localiza o cabeçalho ``## [<nome>](<url>)`` da entrada PELA URL
         (normalizada) — brokers#6: antes o nome vinha primeiro, e outro
         repositório com o mesmo nome curto (ou o fallback 'Repositório')
         substituía a entrada de um repo diferente. O nome (SANITIZADO ou CRU,
         de entradas escritas antes do saneamento) só é usado quando nenhum
         cabeçalho tem a URL e ``_nome_identifica`` aceita.
      2) Determina o FIM do bloco de forma robusta (``_fim_do_bloco``), NUNCA
         truncando no primeiro ``---`` de conteúdo do LLM.

    Retorna ``(ini, fim)`` em índices de caractere de ``content`` ou ``None``.
    """
    alvo = _normalizar_url(item_url)
    nomes = {n for n in (safe_item_name, raw_item_name) if n}
    por_nome = None
    for m in _CABECALHO_ENTRADA_RE.finditer(content):
        url_cabecalho = _normalizar_url(m.group("url"))
        if alvo and url_cabecalho == alvo:
            return _fim_do_bloco(content, m)
        if por_nome is None and m.group("nome") in nomes and _nome_identifica(m.group("nome"), url_cabecalho, alvo):
            por_nome = m
    return _fim_do_bloco(content, por_nome) if por_nome is not None else None


def _fim_do_bloco(content: str, m) -> tuple:
    r"""(início, fim) do bloco cuja linha de cabeçalho é o match ``m``.

    - Se houver o marcador HTML-comment de fim de entrada antes do próximo
      ``## [``, o bloco vai até logo depois do marcador (e da sua quebra).
    - Entrada LEGADA (sem marcador) termina no PRIMEIRO de: a linha separadora
      ``---`` dela (inclusive) ou o próximo heading de QUALQUER nível
      (exclusive, sem engolir as linhas em branco antes dele) — brokers#1:
      antes ia até o próximo ``## [`` ou o EOF e apagava blocos
      ``## Soluções do Verificador`` e seções do usuário. Separadores/headings
      antes do último campo (``- **Data de Análise:**``) são conteúdo cru do
      LLM e não encerram a entrada (H-4).
    """
    ini = m.start()
    busca_a_partir = m.end()

    idx_marker = content.find(ENTRY_END_MARKER, busca_a_partir)
    m_next = _PROX_ENTRADA_RE.search(content, busca_a_partir)
    idx_next = m_next.start() if m_next else None

    if idx_marker != -1 and (idx_next is None or idx_marker < idx_next):
        # Marcador pertence a ESTA entrada (vem antes do próximo cabeçalho).
        return (ini, _depois_da_quebra(content, idx_marker + len(ENTRY_END_MARKER)))

    limite = idx_next if idx_next is not None else len(content)
    inicio = busca_a_partir
    m_ultimo = _ULTIMO_CAMPO_LEGADO_RE.search(content, busca_a_partir, limite)
    if m_ultimo:
        inicio = m_ultimo.end()
    m_sep = _SEPARADOR_LINHA_RE.search(content, inicio, limite)
    m_head = _HEADING_LINHA_RE.search(content, inicio, limite)
    if m_sep and (m_head is None or m_sep.start() < m_head.start()):
        return (ini, _depois_da_quebra(content, m_sep.end()))

    fim = m_head.start() if m_head else limite
    # Não engole as linhas em branco que separam a entrada do que vem depois.
    while fim > busca_a_partir and content[fim - 1] == "\n":
        ini_linha = content.rfind("\n", busca_a_partir, fim - 1) + 1
        if ini_linha <= busca_a_partir or content[ini_linha:fim].strip():
            break
        fim = ini_linha
    return (ini, fim)


def _depois_da_quebra(content: str, pos: int) -> int:
    """Posição logo após a quebra de linha (LF ou CRLF) que começa em ``pos``."""
    if content.startswith("\r\n", pos):
        return pos + 2
    if pos < len(content) and content[pos] == "\n":
        return pos + 1
    return pos


def _escrita_atomica(radar_path: str, content: str, newline: str | None = None,
                     encoding: str = "utf-8") -> None:
    r"""Grava ``content`` de forma atômica (H-4).

    Escreve em arquivo temporário no MESMO diretório do radar e faz
    ``os.replace()`` sobre ``radar_path`` — em caso de falha no meio da escrita,
    o radar original permanece íntegro (nunca trunca/corrompe o arquivo real).
    O mesmo-diretório garante que ``os.replace`` seja atômico (mesma partição).
    ``newline`` segue ``open()``: ``""`` grava o texto sem traduzir fins de linha.
    ``encoding``: a codificação do arquivo original (brokers#22).
    """
    radar_dir = os.path.dirname(os.path.abspath(radar_path))
    fd, tmp_path = tempfile.mkstemp(
        prefix=".radar_", suffix=".tmp", dir=radar_dir
    )
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline=newline) as f:
            f.write(content)
        os.replace(tmp_path, radar_path)
    except Exception:
        # Limpa o temporário se o replace não chegou a acontecer.
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise

# Aspas/ênfase que tornam EXPLÍCITA a referência a um projeto: 'X', "X", “X”,
# ‘X’, `X`, **X**.
_ASPAS = "['\"“”‘’`*]"


def extract_projects_from_text(text: str):
    r"""
    Extrai nomes de projetos mencionados em um texto, cruzando com os projetos reais em PROJECTS_PATH.

    brokers#8: só conta referência EXPLÍCITA — o nome da pasta com a MESMA
    grafia (maiúsculas inclusive) como palavra inteira, ou entre aspas/ênfase
    em qualquer caixa. Antes o casamento ignorava maiúsculas, e pastas cujo
    nome é palavra comum ('Reversa', 'Escriba', 'Previsor', 'IA') recebiam
    análises por 'engenharia reversa', 'escriba'... Nomes mais longos primeiro,
    e o trecho casado sai do texto: 'IA Jurídica' não conta também como 'IA'.
    Devolve os nomes em ordem alfabética (determinística).
    """
    if not text:
        return []

    available_projects = []
    if os.path.exists(PROJECTS_PATH):
        available_projects = [d for d in os.listdir(PROJECTS_PATH) if os.path.isdir(os.path.join(PROJECTS_PATH, d))]

    restante = text
    mentions = []
    for proj in sorted(available_projects, key=len, reverse=True):
        nome = re.escape(proj)
        padrao = re.compile(
            rf"(?<!\w){nome}(?!\w)"                             # mesma grafia, palavra inteira
            rf"|(?i:{_ASPAS}[ \t]*{nome}[ \t]*{_ASPAS})"         # entre aspas, qualquer caixa
        )
        if padrao.search(restante):
            mentions.append(proj)
            # Tira o trecho casado: um nome mais curto não casa dentro dele.
            restante = padrao.sub(lambda m: " " * len(m.group(0)), restante)

    return sorted(mentions)
