import os
import re
import datetime
import tempfile
import threading
import unicodedata
from sqlalchemy import or_
from backend.config import PROJECTS_PATH, MODELO_BUSCA
from backend.file_parser import codificacao_do_texto
from backend.llm_analyzer import _call_ollama, _rerankar_solucoes, traduzir_solucoes_para_ptbr
from backend.search_agent import search_github
from backend.hf_scanner import search_huggingface
from backend.database import SessionLocal, RepositorioAnalisado, SkillAnalisada

# ---------------------------------------------------------------------------
# M-21 — Atomicidade + lock compartilhado entre os três brokers
# (radar_broker, roadmap_broker, translate_broker).
#
# Os três brokers fazem read-modify-write nos mesmos arquivos .md de projeto.
# Sem serialização, dois brokers concorrentes podem ler o mesmo conteúdo,
# concatenar em cima do estado antigo e gravar — perdendo a escrita do outro
# (lost update). E sem atomicidade, uma falha no meio de open(path, "w")/"a"
# deixaria o .md truncado/corrompido.
#
# Solução KISS, sem módulo novo (escopo restrito a estes 3 arquivos):
#   - escrita_atomica(): grava em temp no MESMO diretório + os.replace().
#   - lock_para_path(): devolve um threading.Lock por-caminho (normalizado),
#     compartilhado entre os três brokers via import deste módulo.
# brokers#5: os OUTROS dois escritores desses arquivos — radar_integrator
# (injeção de análises no Radar) e suggestion_engine (sugestões no Roadmap) —
# também usam este lock; e o translate_broker só o segura para ler e gravar
# (não durante as chamadas ao LLM).
# ---------------------------------------------------------------------------

# Guarda o dicionário de locks por-path (criação preguiçosa thread-safe).
_LOCKS_REGISTRY_GUARD = threading.Lock()
_PATH_LOCKS: dict = {}


def _normalizar_path(path: str) -> str:
    """Normaliza o caminho para que o mesmo arquivo mapeie sempre no mesmo lock.

    Usa ``os.path.normcase(os.path.abspath(...))`` para que variações de barra,
    capitalização (Windows) e caminhos relativos não gerem locks distintos para
    o mesmo arquivo físico.
    """
    return os.path.normcase(os.path.abspath(path))


def lock_para_path(path: str) -> threading.Lock:
    """Devolve o ``threading.Lock`` associado a ``path`` (um por arquivo).

    Compartilhado entre os três brokers: como ``roadmap_broker`` e
    ``translate_broker`` importam esta função, dois brokers que gravem no MESMO
    .md adquirem o MESMO lock, serializando o ciclo read-modify-write e
    eliminando lost updates.
    """
    chave = _normalizar_path(path)
    with _LOCKS_REGISTRY_GUARD:
        lock = _PATH_LOCKS.get(chave)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[chave] = lock
        return lock


def escrita_atomica(path: str, content: str, newline: str | None = None, encoding: str = "utf-8") -> None:
    r"""Grava ``content`` em ``path`` de forma atômica (M-21).

    Escreve num temporário no MESMO diretório do alvo e faz ``os.replace()``
    sobre ele. Se a escrita falhar no meio, o arquivo original permanece íntegro
    (nunca trunca/corrompe o .md real). Mesmo-diretório garante que o
    ``os.replace`` seja atômico (mesma partição/volume).

    ``newline`` segue a semântica de ``open()``: o default (``None``) traduz
    ``\n`` para o fim de linha do SO; ``""`` grava o texto como está — usado
    por quem leu com :func:`ler_md` e quer devolver o arquivo do usuário com
    os MESMOS bytes fora do trecho que acrescentou. ``encoding`` é o codec
    devolvido por :func:`ler_md` (brokers#22: um arquivo UTF-16 volta UTF-16).
    """
    alvo_dir = os.path.dirname(os.path.abspath(path))
    fd, tmp_path = tempfile.mkstemp(prefix=".broker_", suffix=".tmp", dir=alvo_dir)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline=newline) as f:
            f.write(content)
        os.replace(tmp_path, path)
    except Exception:
        # Limpa o temporário se o replace não chegou a acontecer.
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def ler_md(path: str) -> tuple:
    r"""Lê o .md SEM traduzir fins de linha e devolve ``(texto, codificação)``.

    O modo texto padrão converte CRLF->LF na leitura e LF->fim de linha do SO
    na escrita: regravar o arquivo assim trocava os fins de linha de TODO o
    conteúdo do usuário (LF virava CRLF no Windows e vice-versa no Docker).
    A codificação sai do BOM (brokers#22: UTF-16 com BOM, padrão do Windows
    PowerShell 5.1, estourava o 'utf-8' fixo); o BOM fica como '\ufeff' no
    texto. Com esta leitura + ``escrita_atomica(..., newline="",
    encoding=codificação)`` os bytes do usuário ficam intactos e só o trecho
    do broker é acrescentado.
    """
    with open(path, "rb") as f:
        dados = f.read()
    codificacao = codificacao_do_texto(dados)
    return dados.decode(codificacao), codificacao


def ler_preservando_quebras(path: str) -> str:
    r"""Texto do .md como em :func:`ler_md` (sem traduzir fins de linha)."""
    return ler_md(path)[0]


def _so_quebras_lf(texto: str) -> str:
    r"""CRLF/CR -> LF, como a leitura em modo texto (para ANALISAR o conteúdo)."""
    return texto.replace("\r\n", "\n").replace("\r", "\n")


def na_quebra_do_arquivo(texto: str, conteudo: str) -> str:
    r"""Converte os ``\n`` de ``texto`` para o fim de linha já usado em ``conteudo``.

    Arquivo com CRLF recebe o trecho novo em CRLF; os demais, em LF — o trecho
    do broker não mistura fins de linha com o resto do arquivo.
    """
    texto = texto.replace("\r\n", "\n")
    return texto.replace("\n", "\r\n") if "\r\n" in conteudo else texto


# brokers#21 — pastas que os três brokers NÃO percorrem: cópias arquivadas de
# versões antigas (os Radars/Roadmaps delas não são mais do projeto) e árvores
# vendorizadas/geradas. Nome EXATO da pasta, sem diferenciar caixa.
_DIRS_IGNORADOS_BROKERS = frozenset({
    "versões antigas", "versoes antigas", "versões_antigas", "versoes_antigas",
    "node_modules", ".git", "venv", ".venv", "_workspaces", "__pycache__",
})


def podar_dirs_ignorados(dirs: list) -> None:
    """Poda ``dirs[:]`` de um ``os.walk`` (in-place) com ``_DIRS_IGNORADOS_BROKERS``."""
    dirs[:] = [d for d in dirs
               if unicodedata.normalize("NFC", d).casefold() not in _DIRS_IGNORADOS_BROKERS]


def scan_and_process_radars(_task_id: str = None, progress_callback=None):
    """Varre PROJECTS_PATH em busca de Radar_de_Reaproveitamento.md.
    Para cada funcionalidade sem resposta, busca repositórios e injeta soluções."""
    if not os.path.exists(PROJECTS_PATH):
        return {"error": f"Caminho {PROJECTS_PATH} não encontrado."}

    results = {"processados": [], "ignorados": [], "erros": []}

    radars = []
    for root, dirs, files in os.walk(PROJECTS_PATH):
        podar_dirs_ignorados(dirs)  # brokers#21
        for f in files:
            if f.startswith("Radar_de_Reaproveitamento") and f.endswith(".md"):
                radars.append(os.path.join(root, f))

    total = len(radars)
    if total == 0:
        return {"message": "Nenhum arquivo Radar_de_Reaproveitamento.md encontrado."}

    for idx, path in enumerate(radars):
        project_name = os.path.basename(os.path.dirname(path))
        if progress_callback:
            progress_callback(
                int((idx / total) * 100),
                f"Radar: analisando {project_name}..."
            )

        try:
            # brokers#22: UTF-8 ou UTF-16 (pelo BOM); fins de linha em LF só
            # para a análise — a gravação abaixo relê o arquivo como está.
            content = _so_quebras_lf(ler_md(path)[0])

            pending_features = _get_pending_features(content)
            if not pending_features:
                results["ignorados"].append({"path": path, "motivo": "Sem funcionalidades pendentes"})
                continue

            response_lines = []
            any_new = False

            for feature in pending_features:
                if f'Para a funcionalidade "{feature}"' in content:
                    continue

                any_new = True
                solutions = _find_solutions(feature, progress_callback, idx, total)

                response_lines.append(f'\nPara a funcionalidade "{feature}":')
                for i, s in enumerate(solutions):
                    response_lines.append(f'\nRepositório "{i + 1}"')
                    response_lines.append(f"Nome: {s['nome']}")
                    response_lines.append(f"Descrição: {s['descricao']}")
                    response_lines.append(f"Link: {s['url']}")

            if not any_new:
                results["ignorados"].append({"path": path, "motivo": "Todas funcionalidades já respondidas"})
                continue

            date_str = datetime.datetime.now().strftime("%d/%m/%Y %H:%M")
            header = f"\n\n## Soluções do Verificador [{date_str}]"
            append_text = header + "\n" + "\n".join(response_lines) + "\n"

            # M-21: append serializado + atômico. Sob o lock do path, relê o
            # conteúdo atual (não o snapshot do início do loop) e regrava o
            # arquivo inteiro via temp+replace — append seguro contra lost
            # update e contra truncamento por falha no meio da escrita. A
            # releitura/escrita preserva os fins de linha e a codificação do
            # usuário (brokers#22).
            with lock_para_path(path):
                atual, codificacao = ler_md(path)
                escrita_atomica(path, atual + na_quebra_do_arquivo(append_text, atual),
                                newline="", encoding=codificacao)

            results["processados"].append({"path": path, "projeto": project_name})

        except Exception as e:
            results["erros"].append({"path": path, "error": str(e)})

    return results


def _get_pending_features(content: str) -> list:
    """Retorna lista de funcionalidades marcadas como - [ ] (não resolvidas).

    brokers#16: só o checkbox no INÍCIO da linha (item de lista) — o regex solto
    pegava '- [ ]' no meio de uma frase ou da 'Descrição:' de um repositório que
    o próprio broker gravou (nova busca e novo bloco na rodada seguinte) — e cada
    funcionalidade uma vez só: repetida, ganhava dois blocos na mesma rodada.
    """
    return list(dict.fromkeys(re.findall(r"^[ \t]*- \[ \] (.+)$", content, re.MULTILINE)))


# brokers#4 — palavras que não identificam a funcionalidade: artigos,
# preposições, conjunções e as aberturas genéricas dos Radars reais ("Preciso
# de ...", "Implementar ...", "Interface ...", "Motor 6: ...", "Sistema de ...").
# Antes SÓ a primeira palavra da funcionalidade ia para a busca — quase sempre
# uma destas —, e os candidatos não tinham relação com o pedido.
_PALAVRAS_VAZIAS = frozenset({
    "a", "o", "as", "os", "um", "uma", "uns", "umas", "de", "do", "da", "dos",
    "das", "em", "no", "na", "nos", "nas", "por", "pelo", "pela", "pelos",
    "pelas", "para", "pra", "com", "sem", "sob", "sobre", "entre", "e", "ou",
    "que", "se", "ao", "aos", "à", "às", "como", "mais", "cada", "seu", "sua",
    "seus", "suas", "via", "até", "após",
    "preciso", "precisamos", "quero", "queremos", "gostaria", "implementar",
    "implementação", "criar", "criação", "desenvolver", "adicionar", "fazer",
    "ter", "usar", "utilizar", "permitir", "sistema", "motor", "interface",
    "integração", "módulo", "funcionalidade", "ferramenta", "recurso",
    "solução", "suporte",
    "the", "an", "of", "for", "to", "in", "on", "with", "and", "or", "by",
    "from", "into", "using",
})

# Palavra: letras/dígitos unidos por '-', '+', '.' ou '#' (full-text, SM-2,
# node.js, c++, c#). Acentos contam como letra (\w é Unicode).
_RE_PALAVRA = re.compile(r"\w+(?:[-+.#]\w+)*\+*")


def _termos_da_funcionalidade(feature: str) -> list:
    """Termos significativos da funcionalidade INTEIRA, em minúsculas e na ordem.

    Descarta palavras vazias (``_PALAVRAS_VAZIAS``), números soltos e termos de
    1 caractere; remove repetidos.
    """
    termos = []
    for palavra in _RE_PALAVRA.findall((feature or "").lower()):
        if len(palavra) < 2 or palavra.isdigit() or palavra in _PALAVRAS_VAZIAS:
            continue
        if palavra not in termos:
            termos.append(palavra)
    return termos


def _gerar_consultas(feature: str, termos: list) -> list:
    """Consultas de busca (GitHub/HF) geradas a partir da funcionalidade INTEIRA.

    Mesmo recurso do roadmap_broker: o LLM traduz o pedido em consultas curtas
    e técnicas em inglês. Se o LLM falhar, a consulta são os termos
    significativos da frase — nunca só a primeira palavra (brokers#4).
    """
    if not (feature or "").strip():
        return []
    prompt = f"""You are a technical assistant. Translate the following software feature request into a JSON array of 3 highly effective GitHub search queries (short, technical, in English).
Example: ["audio-denoising", "deep-learning-noise-reduction", "low-latency-audio-processing"]
Feature: {feature}
Respond ONLY with the JSON array. Do not include any other text."""
    resposta = _call_ollama(prompt, model=MODELO_BUSCA)
    dados = resposta.get("data") if resposta.get("success") else None
    if isinstance(dados, dict):
        dados = dados.get("queries")
    consultas = []
    if isinstance(dados, list):
        consultas = [q.strip() for q in dados if isinstance(q, str) and q.strip()]
    if consultas:
        return consultas
    return [" ".join(termos[:5])] if termos else [feature.strip()]


def _melhores_por_termos(db, colunas: tuple, termos: list, limite: int) -> list:
    """Linhas do banco cuja descrição tem MAIS termos distintos da funcionalidade.

    ``colunas`` = (nome, descricao, url|caminho) do modelo. O SQL só pré-filtra
    (descrição com algum termo); o ranking conta os termos casados como
    palavra e exige pelo menos 2 (ou todos, se a funcionalidade tiver só 1):
    um termo genérico isolado não basta para virar candidato.
    """
    if not termos:
        return []
    coluna_descricao = colunas[1]
    linhas = (
        db.query(*colunas)
        .filter(or_(*[coluna_descricao.contains(t, autoescape=True) for t in termos]))
        .all()
    )
    minimo = min(2, len(termos))
    pontuadas = []
    for linha in linhas:
        texto = (linha.descricao or "").lower()
        pontos = sum(
            1 for t in termos
            if re.search(r"(?<!\w)" + re.escape(t) + r"(?!\w)", texto)
        )
        if pontos >= minimo:
            pontuadas.append((pontos, linha))
    pontuadas.sort(key=lambda par: par[0], reverse=True)
    return [linha for _, linha in pontuadas[:limite]]


def _find_solutions(feature: str, progress_callback, idx: int, total: int) -> list:
    """Busca soluções no banco local, GitHub e Hugging Face para uma funcionalidade.

    brokers#4: tudo parte da funcionalidade INTEIRA — o banco é filtrado pelos
    termos significativos (ranqueados por quantos casam) e GitHub/HF recebem
    as consultas de ``_gerar_consultas``.
    """
    termos = _termos_da_funcionalidade(feature)
    solutions = []
    seen_urls = set()

    db = SessionLocal()
    try:
        local_repos = _melhores_por_termos(
            db,
            (RepositorioAnalisado.nome, RepositorioAnalisado.descricao, RepositorioAnalisado.url),
            termos,
            limite=3,
        )
        for r in local_repos:
            if r.url not in seen_urls:
                solutions.append({
                    "nome": r.nome,
                    "descricao": f"[LOCAL] {r.descricao}",
                    "url": r.url,
                    "stars": 9999,
                })
                seen_urls.add(r.url)

        local_skills = _melhores_por_termos(
            db,
            (SkillAnalisada.nome, SkillAnalisada.descricao, SkillAnalisada.caminho),
            termos,
            limite=2,
        )
        for s in local_skills:
            solutions.append({
                "nome": s.nome,
                "descricao": f"[SKILL LOCAL] {s.descricao}",
                "url": f"Local: {s.caminho}",
                "stars": 9999,
            })
    finally:
        db.close()

    if progress_callback:
        progress_callback(
            int((idx / total) * 100),
            f"Radar: buscando soluções para '{feature[:40]}'..."
        )

    consultas = _gerar_consultas(feature, termos)

    for q in consultas[:2]:
        for item in search_github(q, limit=4):
            url = item["url"]
            if url not in seen_urls:
                solutions.append({
                    "nome": item["name"],
                    "descricao": item.get("description") or "",
                    "url": url,
                    "stars": item.get("stars", 0),
                })
                seen_urls.add(url)

    for q in consultas[:2]:
        for item in search_huggingface(q, limit=3):
            url = item.get("html_url", "")
            if url and url not in seen_urls:
                solutions.append({
                    "nome": item.get("name", ""),
                    "descricao": f"[HF] {item.get('description') or ''}",
                    "url": url,
                    "stars": item.get("stars", 0),
                })
                seen_urls.add(url)

    solutions = _rerankar_solucoes(solutions, feature)

    if not solutions:
        solutions = [{
            "nome": "Nenhuma sugestão encontrada",
            "descricao": "Tente reformular a funcionalidade com termos técnicos mais específicos.",
            "url": "-",
            "stars": 0,
        }]

    return traduzir_solucoes_para_ptbr(solutions)
