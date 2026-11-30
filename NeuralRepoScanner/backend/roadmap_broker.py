import logging
import os
import re
from backend.config import PROJECTS_PATH, MODELO_BUSCA
from backend.llm_analyzer import _call_ollama, analyze_repository, _rerankar_solucoes, traduzir_solucoes_para_ptbr
from backend.search_agent import search_github
from backend.hf_scanner import search_huggingface
from backend.github_scanner import get_repo_details
from backend.local_context import read_local_context
from backend.database import SessionLocal, RepositorioAnalisado, SkillAnalisada
# M-21: helpers de atomicidade + lock por-path compartilhados entre os três
# brokers (definidos em radar_broker; importar daqui garante o MESMO lock para
# o mesmo arquivo .md, serializando os read-modify-write concorrentes).
from backend.radar_broker import (
    escrita_atomica, lock_para_path, ler_md, na_quebra_do_arquivo, _so_quebras_lf, podar_dirs_ignorados,
)

logger = logging.getLogger(__name__)


def _linhas_de_pedido(lines: list) -> list:
    """Índices das linhas que abrem um pedido: heading com 'Pedido d[aoe] X' ou
    heading cuja primeira linha não-vazia seguinte é '**Pedido d[aoe] X'."""
    request_line_nums = []

    for i, line in enumerate(lines):
        if not re.match(r'^#{2,4}\s', line):
            continue
        if re.search(r'[Pp]edido\s+d[aoe]\s+\S', line):
            request_line_nums.append(i)
            continue
        # Caso especial: heading sem "Pedido", mas a primeira linha não-vazia seguinte é "**Pedido"
        for j in range(i + 1, min(i + 4, len(lines))):
            if not lines[j].strip():
                continue
            if re.search(r'^\*\*[Pp]edido\s+d[aoe]\s+\S', lines[j]):
                request_line_nums.append(i)
            break

    return request_line_nums


def _split_into_request_blocks(content: str) -> list:
    """Divide o conteúdo em blocos, um por heading de 'Pedido'.
    Cada bloco vai do seu heading até o próximo heading de Pedido ou EOF.
    Headings de desafio (####) ficam DENTRO do bloco do pedido pai."""
    lines = content.split('\n')
    request_line_nums = _linhas_de_pedido(lines)

    if not request_line_nums:
        return []

    blocks = []
    for k, start in enumerate(request_line_nums):
        end = request_line_nums[k + 1] if k + 1 < len(request_line_nums) else len(lines)
        blocks.append('\n'.join(lines[start:end]))

    return blocks


def _extract_project_id(block: str) -> str:
    """Extrai o identificador do projeto do bloco de pedido."""
    first_line = block.split('\n')[0]
    m = re.search(r'[Pp]edido\s+d[aoe]\s+(.+?)(?:\s*\([^)]*\))?\s*$', first_line)
    if m:
        return m.group(1).strip().rstrip('.:,*')
    m = re.search(r'\[([^\]]{2,})\]', first_line)
    if m and not re.match(r'\d{4}[-/]\d{2}', m.group(1)):
        return m.group(1)
    m = re.search(r'[Pp]edido\s+d[aoe]\s+(.+?)(?:\s*\(|\s*$)', block)
    if m:
        return m.group(1).strip().rstrip('.:,*')
    return "Pedido"


def _extract_challenges(block: str) -> list:
    """Extrai desafios do bloco de pedido usando cascata de padrões.
    Retorna lista de (challenge_id, description)."""
    p1 = re.findall(
        r'#{3,4}\s+Descrição\s+do\s+problema/desafio\s+"([^"]+)"[^\n]*\n(.*?)(?=\n#{2,4}|\n---|\Z)',
        block, re.DOTALL
    )
    if p1:
        return [(c.strip(), d.strip()) for c, d in p1]

    p2 = re.findall(
        r'\*\*Descrição\s+do\s+desafio\s+([A-Z][^(*\n]*?)(?:\([^)]*\))?:\*\*\s*(.*?)(?=\n\*\*Descrição\s+do\s+desafio|\n#{2,4}|\n---|\Z)',
        block, re.DOTALL
    )
    if p2:
        return [(c.strip(), d.strip()) for c, d in p2]

    p3 = re.findall(
        r'\*+\s+\*\*Descrição\s+do\s+problema\s+"([^"]+)"\*\*:\s*(.*?)(?=\n\*+\s+\*\*Descrição|\n#{2,4}|\n---|\Z)',
        block, re.DOTALL
    )
    if p3:
        return [(c.strip(), d.strip()) for c, d in p3]

    p4 = re.findall(
        r'-\s+\*\*Desafio\s+([A-Z\w]+)\*\*:\s*(.+?)(?=\n-\s+\*\*Desafio|\n#{2,4}|\n---|\n\*\*Status|\Z)',
        block, re.DOTALL
    )
    if p4:
        return [(c.strip(), d.strip()) for c, d in p4]

    body = re.sub(r'^#{2,4}[^\n]*\n', '', block, flags=re.MULTILINE)
    body = re.sub(r'\*\*Status\*\*:.*', '', body, flags=re.DOTALL).strip()
    if body:
        return [("A", body[:2000])]
    return []


# Cabeçalho de toda resposta gravada pelo broker; o grupo é o id do pedido
# atendido (vazio numa resposta sem "Atendendo ao pedido de ...").
_RESPOSTA_RE = re.compile(
    r"Resposta do \[Verificador de Repositórios\]:?(?: Atendendo ao pedido de '(.*?)' encontrei)?"
)


def _ja_respondido(block: str, project_id: str, ids_do_arquivo: list, content: str) -> bool:
    """O pedido já tem resposta do Verificador? (brokers#0)

    Conta a resposta ATRIBUÍDA ao próprio pedido ("Atendendo ao pedido de
    '<id>'") dentro do bloco — é lá que ela passa a ser gravada. Uma resposta de
    OUTRO pedido dentro do bloco não conta mais: antes toda resposta ia para o
    fim do arquivo, e o último pedido era dado como respondido só por conter as
    respostas dos anteriores. Retrocompatível com os arquivos dessa época:
      - resposta sem id, ou com id que não é de NENHUM pedido do arquivo
        (formato antigo do id), pertence ao bloco em que está;
      - se o id do pedido é único no arquivo, uma resposta atribuída a ele em
        qualquer ponto conta (as antigas foram parar no último bloco) — senão
        cada execução voltaria a respondê-lo.
    """
    for atendido in _RESPOSTA_RE.findall(block):
        if not atendido or atendido == project_id or atendido not in ids_do_arquivo:
            return True
    if ids_do_arquivo.count(project_id) == 1:
        return f"Resposta do [Verificador de Repositórios]: Atendendo ao pedido de '{project_id}'" in content
    return False


_HEADING_RE = re.compile(r'^(#{1,6})\s')
# Heading de desafio ("### Descrição do problema/desafio ...") é parte do pedido.
_DESAFIO_RE = re.compile(r'^#{1,6}\s+Descrição\s+do\s+(?:problema|desafio)')
_SEPARADOR_RE = re.compile(r'^\s{0,3}([-*_])(?:\s*\1){2,}\s*$')
_CERCA_RE = re.compile(r'^\s{0,3}(```|~~~)')


def _inserir_no_pedido(content: str, cabecalho: str, ocorrencia: int, texto: str):
    """Insere ``texto`` no fim da SEÇÃO do próprio pedido (brokers#0).

    Antes a resposta era anexada no fim do arquivo — dentro do bloco do ÚLTIMO
    pedido —, e todo pedido anterior voltava a ser respondido a cada execução.

    O pedido é o ``ocorrencia``-ésimo (0-based) cuja linha de heading é
    ``cabecalho``. A seção vai do heading até o próximo pedido ou o próximo
    heading de nível igual ou maior (``#`` dentro de bloco de código e heading
    de desafio não contam); o texto entra logo após a última linha de conteúdo
    da seção, antes das linhas em branco e separadores ``---`` finais. Só
    insere: nenhum byte do conteúdo existente muda. Devolve ``None`` se o
    pedido não for achado.
    """
    lines = content.split('\n')
    pedidos = _linhas_de_pedido(lines)
    mesmos = [i for i in pedidos if lines[i].rstrip('\r') == cabecalho]
    if ocorrencia >= len(mesmos):
        return None
    inicio = mesmos[ocorrencia]
    nivel = len(_HEADING_RE.match(lines[inicio]).group(1))
    proximo_pedido = next((i for i in pedidos if i > inicio), len(lines))

    fim = proximo_pedido
    cerca = None
    for i in range(inicio + 1, proximo_pedido):
        m = _CERCA_RE.match(lines[i])
        if m:
            if cerca is None:
                cerca = m.group(1)
            elif m.group(1) == cerca:
                cerca = None
            continue
        h = None if cerca or _DESAFIO_RE.match(lines[i]) else _HEADING_RE.match(lines[i])
        if h and len(h.group(1)) <= nivel:
            fim = i
            break

    ultima = fim - 1
    while ultima > inicio and (not lines[ultima].strip() or _SEPARADOR_RE.match(lines[ultima])):
        ultima -= 1
    # Linha não-vazia logo depois (separador/heading colado): mantém uma linha
    # em branco entre a resposta e ela — '---' colado viraria heading setext.
    if ultima + 1 < len(lines) and lines[ultima + 1].strip():
        texto += "\r\n" if "\r\n" in content else "\n"
    pos = min(sum(len(linha) + 1 for linha in lines[:ultima + 1]), len(content))
    return content[:pos] + texto + content[pos:]


def scan_and_process_roadmaps(task_id: str = None, progress_callback=None):
    """
    Varre PROJECTS_PATH em busca de arquivos Roadmap_de_Necessidades.md.
    Identifica pedidos sem resposta e gera sugestões estruturadas.
    """
    if not os.path.exists(PROJECTS_PATH):
        return {"error": f"Caminho {PROJECTS_PATH} não encontrado."}

    results = {"processados": [], "ignorados": [], "erros": []}

    roadmaps = []
    for root, dirs, files in os.walk(PROJECTS_PATH):
        podar_dirs_ignorados(dirs)  # brokers#21: nada de 'Versões Antigas'/node_modules
        for f in files:
            if f.startswith("Roadmap_de_Necessidades") and f.endswith(".md"):
                roadmaps.append(os.path.join(root, f))

    total = len(roadmaps)
    if total == 0:
        return {"message": "Nenhum arquivo Roadmap_de_Necessidades.md encontrado."}

    for idx, path in enumerate(roadmaps):
        if progress_callback:
            progress_callback(int((idx / total) * 100), f"Analisando {os.path.basename(os.path.dirname(path))}...")

        try:
            # brokers#22: UTF-8 ou UTF-16 (pelo BOM); fins de linha em LF só
            # para a análise — a gravação relê o arquivo como está.
            content = _so_quebras_lf(ler_md(path)[0])

            request_blocks = _split_into_request_blocks(content)
            if not request_blocks:
                results["ignorados"].append({"path": path, "motivo": "Nenhum pedido no formato esperado"})
                continue

            local_context = read_local_context(PROJECTS_PATH)
            ids_do_arquivo = [_extract_project_id(b) for b in request_blocks]
            cabecalhos = [b.split('\n')[0] for b in request_blocks]

            for n, block in enumerate(request_blocks):
                first_line = cabecalhos[n]
                if any(m in first_line for m in ['[Resolvido]', '[resolvido]']):
                    results["ignorados"].append({"path": path, "motivo": "Pedido marcado como [Resolvido]"})
                    continue
                if re.search(r'-\s+\[x\].*[Pp]edido', block):
                    results["ignorados"].append({"path": path, "motivo": "Pedido concluído via checkbox [x]"})
                    continue
                project_id = ids_do_arquivo[n]
                if _ja_respondido(block, project_id, ids_do_arquivo, content):
                    results["ignorados"].append({"path": path, "motivo": "Pedido já respondido pelo Verificador"})
                    continue

                challenges = _extract_challenges(block)
                if not challenges:
                    results["ignorados"].append({"path": path, "motivo": f"Pedido '{project_id}' sem desafios reconhecíveis"})
                    continue

                # 4. Processar cada desafio
                all_solutions = {}
                for char_id, desc in challenges:
                    char_id = char_id.strip()
                    desc = desc.strip()

                    prompt = f"""You are a technical assistant. Translate the following software development challenge into a JSON array of 3 highly effective GitHub search queries (short, technical, in English).
Example: ["audio-denoising", "deep-learning-noise-reduction", "low-latency-audio-processing"]
Challenge: {desc}
Respond ONLY with the JSON array. Do not include any other text."""

                    llm_res = _call_ollama(prompt, model=MODELO_BUSCA)
                    queries = [desc]
                    if llm_res.get("success") and isinstance(llm_res.get("data"), list):
                        # brokers#25: só strings não vazias; lista vazia (ou sem
                        # nenhuma consulta usável) cai na descrição do desafio —
                        # antes nenhuma busca era feita e o pedido ficava marcado
                        # como respondido com 'Nenhuma sugestão encontrada'.
                        queries = [q.strip() for q in llm_res["data"]
                                   if isinstance(q, str) and q.strip()] or [desc]

                    solutions = []
                    seen_urls = set()

                    db = SessionLocal()
                    try:
                        _cand = next((q for q in (queries or []) if isinstance(q, str) and q.split()), desc)
                        _toks = _cand.split() if isinstance(_cand, str) else []
                        keyword = _toks[0] if _toks else "code"
                        local_repos = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.descricao.contains(keyword)).limit(3).all()
                        for r in local_repos:
                            if r.url not in seen_urls:
                                solutions.append({"nome": r.nome, "descricao": f"[LOCAL] {r.descricao}", "url": r.url, "stars": 9999})
                                seen_urls.add(r.url)

                        local_skills = db.query(SkillAnalisada).filter(SkillAnalisada.descricao.contains(keyword)).limit(3).all()
                        for s in local_skills:
                            solutions.append({"nome": s.nome, "descricao": f"[SKILL LOCAL] {s.descricao}", "url": f"Local: {s.caminho}", "stars": 9999})
                    finally:
                        db.close()

                    # Coleta todos os resultados do GitHub sem abrir o banco
                    all_gh_items = []
                    for q in queries[:2]:
                        for item in search_github(q, limit=5):
                            if item["url"] not in seen_urls:
                                all_gh_items.append(item)
                                seen_urls.add(item["url"])

                    # Bulk lookup: 1 query para todos os URLs coletados
                    known_repos: dict = {}
                    if all_gh_items:
                        gh_urls = [it["url"] for it in all_gh_items]
                        db = SessionLocal()
                        try:
                            known_repos = {
                                r.url: r for r in db.query(RepositorioAnalisado)
                                .filter(RepositorioAnalisado.url.in_(gh_urls)).all()
                            }
                        finally:
                            db.close()

                    # Processa usando o dict — sem queries adicionais para repos conhecidos
                    for item in all_gh_items:
                        url = item["url"]
                        if url in known_repos:
                            r = known_repos[url]
                            solutions.append({"nome": r.nome, "descricao": r.descricao, "url": r.url, "stars": item["stars"]})
                        else:
                            if progress_callback:
                                progress_callback(int((idx / total) * 100), f"Auditando neuralmente: {item['name']}...")
                            try:
                                repo_details = get_repo_details(url)
                                if "error" not in repo_details:
                                    analysis = analyze_repository(repo_details, local_context)
                                    if "success" in analysis:
                                        data = analysis["data"]
                                        new_repo = RepositorioAnalisado(
                                            url=url,
                                            nome=data.get("repositorio", item["name"]),
                                            descricao=data.get("descricao_simplificada", item["description"]),
                                            seguro=data.get("seguro", "Indeterminado"),
                                            nivel_risco=data.get("nivel_risco", "Desconhecido"),
                                            observacoes_seguranca=data.get("observacoes_seguranca", ""),
                                            aplicabilidade=data.get("aplicabilidade", ""),
                                            cuidados=data.get("cuidados_implementacao", ""),
                                            # vcs-sources#10: licença classificada pelo coletor.
                                            licenca_info_json=repo_details.get("licenca_info_json", ""),
                                        )
                                        nome_local = data.get("repositorio", item["name"])
                                        desc_local = data.get("descricao_simplificada", item["description"])
                                        db_save = SessionLocal()
                                        try:
                                            db_save.add(new_repo)
                                            db_save.commit()
                                        except Exception as commit_err:
                                            db_save.rollback()
                                            logger.warning(f"Falha ao salvar {url}: {commit_err}")
                                        finally:
                                            db_save.close()
                                        solutions.append({"nome": nome_local, "descricao": desc_local, "url": url, "stars": item["stars"]})
                                    else:
                                        solutions.append({"nome": item["name"], "descricao": f"[BRUTO] {item.get('description') or ''}", "url": url, "stars": item["stars"]})
                                else:
                                    solutions.append({"nome": item["name"], "descricao": item.get("description") or "", "url": url, "stars": item["stars"]})
                            except Exception as e:
                                logger.warning(f"Erro ao analisar {url}: {e}")

                    for q in queries[:2]:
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

                    solutions = _rerankar_solucoes(solutions, desc)
                    if not solutions:
                        solutions = [{"nome": "Nenhuma sugestão encontrada", "descricao": "Não foi possível localizar repositórios ou skills específicas para este desafio no momento. Tente descrever o pedido com outros termos.", "url": "-", "stars": 0}]

                    solutions = traduzir_solucoes_para_ptbr(solutions)
                    all_solutions[char_id] = solutions

                # 5. Formatar resposta
                flat_items = []
                for cid, sols in all_solutions.items():
                    flat_items.extend([f'"{s["nome"]}"' for s in sols[:2]])
                summary_line = ", ".join(flat_items[:5]) + " que alegam resolver esses desafios. Segue os dados:\n"

                response_text = f"\n\nResposta do [Verificador de Repositórios]: Atendendo ao pedido de '{project_id}' encontrei os repositórios (ou skills) {summary_line}"

                for char_id, sols in all_solutions.items():
                    response_text += f"\nPossíveis resoluções do problema/desafio \"{char_id}\":\n"
                    for i, s in enumerate(sols):
                        response_text += f"\nRepositório \"{i+1}\"\n"
                        response_text += f"Nome: {s['nome']}\n"
                        response_text += f"Descrição do Repositório (ou Skill): {s['descricao']}\n"
                        response_text += f"Link de acesso: {s['url']}\n"

                # 6. Gravar a resposta no fim da SEÇÃO do próprio pedido
                # (brokers#0) — M-21: serializado pelo lock do path + atômico
                # via temp+replace. Relê o conteúdo atual sob o lock (não o
                # snapshot do início) para não sobrescrever respostas que outro
                # broker tenha gravado no mesmo .md; lê/grava sem traduzir fins
                # de linha e na codificação do arquivo (brokers#22), então o
                # conteúdo do usuário mantém os mesmos bytes.
                with lock_para_path(path):
                    atual, codificacao = ler_md(path)
                    novo = _inserir_no_pedido(
                        atual, first_line, cabecalhos[:n].count(first_line),
                        na_quebra_do_arquivo(response_text, atual),
                    )
                    if novo is None:
                        results["erros"].append({
                            "path": path,
                            "error": f"Pedido '{project_id}' não encontrado no arquivo atual; resposta não gravada.",
                        })
                        continue
                    escrita_atomica(path, novo, newline="", encoding=codificacao)

                results["processados"].append({"path": path, "pedido": project_id})

        except Exception as e:
            results["erros"].append({"path": path, "error": str(e)})

    return results
