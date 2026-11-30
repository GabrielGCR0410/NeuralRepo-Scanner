import logging
import os
import re
import datetime
from sqlalchemy.orm import Session
from .database import SessionLocal, RepositorioAnalisado
from .config import PROJECTS_PATH, MODELO_ANALISE
from .file_parser import ler_texto_do_usuario
from .llm_analyzer import _call_ollama
from .local_context import read_local_context

logger = logging.getLogger(__name__)

_TITULO_BLOCO = "## Sugestões de Melhoria Proativas"
# Um bloco de sugestões já gravado: do título até o próximo heading ou EOF.
_BLOCO_SUGESTOES_RE = re.compile(
    r"^" + re.escape(_TITULO_BLOCO) + r"[^\n]*\n(.*?)(?=^#{1,6}[ \t]|\Z)",
    re.MULTILINE | re.DOTALL,
)
_ITEM_SUGESTAO_RE = re.compile(r"^- \*\*(.+?)\*\*:", re.MULTILINE)


def _uma_linha(valor) -> str:
    """Texto do LLM numa linha só: nada de '\\n### Pedido...' forjando estrutura no Roadmap."""
    return " ".join(str(valor or "").split())


def _sugestoes_validas(matches: list) -> list:
    """brokers#10: só itens-dicionário com 'nome' não vazio, normalizados.

    Antes só se checava que `data` era lista: um item string estourava no meio
    da escrita (m.get) e deixava o bloco pela metade no Roadmap do usuário.
    """
    validas = []
    for m in matches:
        if not isinstance(m, dict):
            continue
        nome = _uma_linha(m.get("nome")) if isinstance(m.get("nome"), str) else ""
        if nome:
            validas.append({"nome": nome, "justificativa": _uma_linha(m.get("justificativa"))})
    return validas


def _ja_sugeridos(conteudo: str) -> set:
    """Nomes (casefold) já presentes nos blocos de sugestões do Roadmap."""
    texto = conteudo.replace("\r\n", "\n")
    return {
        nome.strip().casefold()
        for bloco in _BLOCO_SUGESTOES_RE.findall(texto)
        for nome in _ITEM_SUGESTAO_RE.findall(bloco)
    }


def _gravar_sugestoes(roadmap_path: str, sugestoes: list, data_str: str) -> int:
    """Anexa o bloco de sugestões ao Roadmap de uma vez só; devolve quantas gravou.

    - brokers#5: sob o MESMO lock dos brokers (radar_broker.lock_para_path) e
      por escrita atômica — o append direto se perdia quando o translate_broker
      regravava um snapshot antigo do arquivo;
    - brokers#10: o bloco inteiro é montado em memória antes de tocar no arquivo;
    - brokers#22: lê/grava na codificação e nos fins de linha do arquivo (o
      append UTF-8 num Roadmap UTF-16 gerava arquivo com codificação misturada);
    - idempotente: sugestão já feita num bloco anterior não é repetida — sem
      novidade, nada é gravado.
    """
    # Import tardio: radar_broker puxa os módulos de busca/LLM.
    from .radar_broker import escrita_atomica, ler_md, lock_para_path, na_quebra_do_arquivo

    with lock_para_path(roadmap_path):
        if os.path.exists(roadmap_path):
            atual, codificacao = ler_md(roadmap_path)
        else:
            atual, codificacao = "", "utf-8"
        ja_feitas = _ja_sugeridos(atual)
        novas = []
        for s in sugestoes:
            chave = s["nome"].casefold()
            if chave not in ja_feitas:
                ja_feitas.add(chave)
                novas.append(s)
        if not novas:
            return 0
        bloco = f"\n\n{_TITULO_BLOCO} [{data_str}]\n"
        bloco += "Com base na análise do seu Blueprint e código, o Verificador recomenda estas tecnologias auditadas:\n\n"
        for s in novas:
            bloco += f"- **{s['nome']}**: {s['justificativa']}\n"
        bloco += "\n*O projeto pode decidir autonomamente pela implementação destas sugestões.*\n"
        # Fim de linha do arquivo (ou do SO, se ele ainda não existe — como o
        # antigo open(..., 'a') em modo texto).
        referencia = atual or os.linesep
        escrita_atomica(roadmap_path, atual + na_quebra_do_arquivo(bloco, referencia),
                        newline="", encoding=codificacao)
        return len(novas)


def generate_proactive_suggestions(task_id, active_tasks):
    """
    Motor que lê a alma dos projetos e sugere melhorias baseadas nas análises já feitas.
    """
    db: Session = SessionLocal()
    # Garantir que a task existe no dicionário para evitar KeyError
    if task_id not in active_tasks:
        active_tasks[task_id] = {"status": "starting", "progress": 0, "message": "Iniciando varredura proativa..."}

    try:
        # 1. Obter repositórios auditados de alta qualidade
        analisados = db.query(RepositorioAnalisado).filter(
            RepositorioAnalisado.nivel_risco.ilike('%baixo%')
        ).order_by(RepositorioAnalisado.analisado_em.desc()).limit(20).all()

        if not analisados:
            active_tasks[task_id] = {
                "status": "completed",
                "progress": 100,
                "message": "Nenhum repositório seguro no histórico para sugerir.",
                "result": {"sugestoes_geradas": 0},
                "error": None
            }
            return

        repos_context = "\n".join([f"- {r.nome}: {r.descricao_funcional if hasattr(r, 'descricao_funcional') else r.descricao[:200]}" for r in analisados])

        # 2. Listar projetos em PROJECTS_PATH
        projetos = [d for d in os.listdir(PROJECTS_PATH) if os.path.isdir(os.path.join(PROJECTS_PATH, d))]
        if "Verificador_de_Repositorios" in projetos:
            projetos.remove("Verificador_de_Repositorios")

        total_projetos = len(projetos)
        if total_projetos == 0:
            active_tasks[task_id] = {
                "status": "completed",
                "progress": 100,
                "message": "Nenhum projeto encontrado para analisar.",
                "result": {"sugestoes_geradas": 0},
                "error": None
            }
            return

        sugestoes_totais = 0
        erros = []

        for i, proj_name in enumerate(projetos):
            proj_path = os.path.join(PROJECTS_PATH, proj_name)
            active_tasks[task_id].update({
                "status": "running",
                "progress": int((i / total_projetos) * 100),
                "message": f"Analisando DNA do projeto: {proj_name}..."
            })

            # Tenta ler o Blueprint (Prioridade v3, legado ou README)
            contexto_dna = ""
            # Lista arquivos no diretório do projeto e busca pelo melhor match de DNA
            try:
                proj_files = os.listdir(proj_path)
            except OSError as e:
                logger.warning(f"Não foi possível listar {proj_path}: {e}. Pulando projeto.")
                continue
            blueprint_candidates = [f for f in proj_files if f.startswith("Blueprint") and f.endswith(".md")]

            # Ordem de preferência: Blueprint_Projeto.md > Blueprint.md > README.md
            pref_order = blueprint_candidates + ["Blueprint.md", "README.md", "blueprint.md", "readme.md"]

            for doc_name in pref_order:
                doc_path = os.path.join(proj_path, doc_name)
                if os.path.exists(doc_path):
                    try:
                        # brokers#22: Blueprint/README em UTF-16 (BOM) também é DNA.
                        contexto_dna = ler_texto_do_usuario(doc_path, 3000, errors='ignore')
                        break
                    except: continue  # nosec B112 E722 - arquivo bloqueado, tenta proximo candidato

            if not contexto_dna:
                contexto_dna = read_local_context(proj_path)

            if not contexto_dna:
                logger.debug(f"Nenhum DNA (Blueprint/README) encontrado para {proj_name}")
                continue

            logger.debug(f"DNA de {proj_name} lido ({len(contexto_dna)} chars). Solicitando matching ao LLM...")

            # 3. Chamar LLM para o Matching.
            # Bandit B608 ignorado: contexto LLM (vai para `_call_ollama` como texto natural),
            # nao envolve banco de dados. Inputs vem de filesystem local e SQLite do proprio sistema.
            prompt = f"""You are a Software Architect. Based on the following project context (DNA), select up to 3 repositories from the provided list that would most benefit this project.

PROJECT CONTEXT:
{contexto_dna}

CANDIDATE REPOSITORIES (Already audited and safe):
{repos_context}

Respond ONLY with a JSON list of matches, each with 'nome' and 'justificativa' (short, in Portuguese).
Example: [{{"nome": "RepoA", "justificativa": "Melhoria na performance de X"}}]"""  # nosec B608

            res = _call_ollama(prompt, model=MODELO_ANALISE)

            matches = []
            if res.get("success") and isinstance(res.get("data"), list):
                matches = res["data"]

            # brokers#10: valida ANTES de escrever qualquer coisa no Roadmap.
            validas = _sugestoes_validas(matches)
            if len(validas) < len(matches):
                logger.warning(f"{len(matches) - len(validas)} sugestão(ões) do LLM em formato inválido descartada(s) para {proj_name}")
            if matches and not validas:
                logger.warning(f"LLM devolveu sugestões em formato inválido para {proj_name}: {matches!r:.300}")
                erros.append({"projeto": proj_name,
                              "error": "Sugestões do LLM em formato inválido (esperado objetos com 'nome'); nada foi gravado."})

            if validas:
                logger.info(f"LLM encontrou {len(validas)} matches para {proj_name}")
                # 4. Injetar no Roadmap_de_Necessidades_[Projeto].md
                # Localiza o Roadmap correto (v3 ou legado)
                roadmap_candidates = [f for f in proj_files if f.startswith("Roadmap_de_Necessidades") and f.endswith(".md")]
                roadmap_name = roadmap_candidates[0] if roadmap_candidates else "Roadmap_de_Necessidades.md"
                roadmap_path = os.path.join(proj_path, roadmap_name)

                logger.debug(f"Injetando sugestões em {roadmap_path}")
                data_str = datetime.datetime.now().strftime("%d/%m/%Y %H:%M")

                try:
                    sugestoes_totais += _gravar_sugestoes(roadmap_path, validas, data_str)
                except Exception as e:
                    logger.warning(f"Erro ao gravar em {roadmap_path}: {e}")
                    erros.append({"projeto": proj_name, "error": f"Falha ao gravar no Roadmap: {e}"})
            elif not matches:
                logger.debug(f"LLM não retornou matches para {proj_name}. Resposta: {res.get('error') or 'JSON vazio'}")

        mensagem = f"Análise concluída. {sugestoes_totais} sugestões integradas aos projetos."
        if erros:
            mensagem += f" {len(erros)} projeto(s) com erro — veja o resultado."
        active_tasks[task_id].update({
            "status": "completed",
            "progress": 100,
            "message": mensagem,
            "result": {"sugestoes_geradas": sugestoes_totais, "erros": erros}
        })

    except Exception as e:
        active_tasks[task_id].update({"status": "error", "error": str(e)})
    finally:
        db.close()
