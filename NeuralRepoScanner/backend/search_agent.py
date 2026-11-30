import logging
import os
import re
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed

from backend.config import MODELO_BUSCA, USE_GITHUB
from backend.llm_analyzer import _call_ollama
from backend.hf_scanner import search_huggingface

logger = logging.getLogger(__name__)

# Chaves em que um item-objeto da lista do LLM costuma trazer a query.
_CHAVES_QUERY = ("query", "q", "termo", "term", "busca", "search")


def _normalizar_queries(data) -> list:
    """Extrai as queries utilizáveis da resposta JSON do LLM (search#14).

    Modelos locais pequenos, em modo JSON, devolvem formatos variados: a lista de
    strings pedida, `{"queries": [...]}`, `{"queries": null}`, lista de objetos
    (`[{"query": "..."}]`), uma string com as queries separadas por vírgula/linha ou
    a lista sob outra chave. Antes o valor era repassado cru e derrubava a busca
    inteira (`queries[:2]` em None, `+=` em dict) ou buscava letra por letra (string).
    Devolve só strings não vazias, sem repetição; [] quando nada é aproveitável — o
    chamador cai no fallback.
    """
    if isinstance(data, dict):
        if "queries" in data:
            data = data["queries"]
        else:
            data = next((v for v in data.values() if isinstance(v, list)), None)
    if isinstance(data, str):
        data = re.split(r"[,;\n]", data)
    if not isinstance(data, list):
        return []
    queries: list = []
    for item in data:
        if isinstance(item, dict):
            item = next((item[k] for k in _CHAVES_QUERY if isinstance(item.get(k), str)), None)
        if isinstance(item, str):
            q = item.strip()
            if q and q not in queries:
                queries.append(q)
    return queries



def generate_search_queries(local_context: str, tema: str = None) -> list:
    """Analisa o contexto dos projetos locais e gera 5 termos de busca otimizados para encontrar repositórios úteis no GitHub."""
    tema_instrucao = f"\nFoco especial no tema: {tema}." if tema else ""
    prompt = f"""Com base nos projetos locais abaixo, gere uma lista de 5 termos de busca (queries) para o GitHub.
O objetivo é encontrar novos repositórios, bibliotecas ou ferramentas de IA que possam acelerar ou melhorar o desenvolvimento destes projetos.{tema_instrucao}

# Projetos Locais:
{local_context}

Forneça a resposta EXCLUSIVAMENTE como um array JSON de strings, exemplo: ["termo 1", "termo 2", ...]
Pense em termos técnicos, nomes de frameworks relacionados ou utilitários que resolvam problemas comuns nos tipos de projetos listados.
"""
    response = _call_ollama(prompt, model=MODELO_BUSCA)

    if response.get("success"):
        queries = _normalizar_queries(response.get("data"))
        if queries:
            return queries

    return ["AI project tools", "awesome-ai-repositories", "machine learning python", "python automation scripts"]


def search_github(query: str, limit: int = 5, language: str = None, min_stars: int = 0) -> list:
    """Realiza busca na API do GitHub para um termo específico com filtros opcionais de linguagem e stars mínimas."""
    if not USE_GITHUB:
        return []

    headers = {"Accept": "application/vnd.github.v3+json"}
    gh_token = os.getenv("GITHUB_TOKEN")
    if gh_token:
        headers["Authorization"] = f"token {gh_token}"

    # Monta query com filtros opcionais
    full_query = query
    if language:
        full_query += f" language:{language}"
    if min_stars > 0:
        full_query += f" stars:>{min_stars}"

    # search#21: a query vai em `params` para o requests codificá-la. Interpolada crua
    # na URL, '&' partia a query num parâmetro falso, '#' virava fragmento (nunca
    # enviado: o GitHub recebia `q=C` e perdia sort/per_page e os filtros) e '+' virava
    # espaço — e as queries vêm do LLM ('C# roslyn analyzer', 'R&D notebook').
    search_url = "https://api.github.com/search/repositories"
    params = {"q": full_query, "sort": "stars", "order": "desc", "per_page": limit}

    try:
        res = requests.get(search_url, params=params, headers=headers, timeout=15)
        if res.status_code == 200:
            items = res.json().get("items", [])
            results = []
            for item in items:
                results.append({
                    "name": item.get("name"),
                    "full_name": item.get("full_name"),
                    "url": item.get("html_url"),
                    "description": item.get("description"),
                    "stars": item.get("stargazers_count"),
                    "language": item.get("language"),
                    "query_used": query,
                    "source": "github",
                })
            return results

    except Exception as e:
        logger.warning(f"Erro ao buscar no GitHub para '{query}': {e}")

    return []


def directed_search(
    descricao: str,
    project_name: str,
    project_context: str,
    language: str = "",
    min_stars: int = 0,
) -> list:
    """Busca repositorios que complementam um projeto especifico com base na descricao do usuario."""
    context_section = ""
    if project_name and project_name.lower() not in ("geral", "todos", ""):
        context_section = f"O usuario esta desenvolvendo o projeto '{project_name}'. Utilize o seguinte contexto APENAS para deduzir o ecossistema (ex: linguagem, formato) e NADA MAIS:\n{project_context}\n\n"
    else:
        context_section = "Nenhum projeto especifico foi fornecido. Voce deve buscar solucoes agnosticas ou baseadas explicitamente na necessidade.\n\n"

    prompt = f"""Voce e um assistente especialista em analise estrutural e resolucao de problemas para desenvolvedores.
Sua UNICA missao e descobrir ferramentas, repositorios e bibliotecas no GitHub que atendam PERFEITAMENTE a 'Necessidade Central' descrita pelo usuario.

{context_section}Necessidade Central (FOCO ABSOLUTO): {descricao}

Gere 5 termos de busca eficientes e diretos para o motor de busca do GitHub.
REGRAS:
1. Ignore 100% dos desafios detalhados no contexto do projeto se eles divergirem da 'Necessidade Central'.
2. Foque EXCLUSIVAMENTE em traduzir a 'Necessidade Central' em nomenclaturas da comunidade (inglês ou termos técnicos).
3. Seja sucinto. Exemplo de retorno: ["llm low vram", "efficient large language models", "7b model quantization"]

Responda SOMENTE com um array JSON de strings validas:
["query1", "query2", "query3", "query4", "query5"]"""

    response = _call_ollama(prompt, model=MODELO_BUSCA)

    terms = [descricao]  # fallback: usa a descricao direta
    if response.get("success"):
        terms = _normalizar_queries(response.get("data")) or terms

    seen_urls: set = set()
    results: list = []
    with ThreadPoolExecutor(max_workers=5) as ex:
        futures = [ex.submit(search_github, str(q), limit=5,
                             language=language or None, min_stars=min_stars)
                   for q in terms[:5]]
        for f in as_completed(futures):
            for repo in f.result():
                if repo["url"] not in seen_urls:
                    seen_urls.add(repo["url"])
                    results.append(repo)
    return results[:10]


def discover_new_resources(local_context: str, language: str = None, min_stars: int = 0, tema: str = None) -> list:
    """Orquestra a descoberta proativa híbrida: GitHub + Hugging Face."""
    queries = generate_search_queries(local_context, tema=tema)

    all_results: list = []
    seen_urls: set = set()

    def _gh(q):
        return search_github(q, language=language, min_stars=min_stars)

    def _hf(q):
        return [
            {"name": it["name"], "full_name": it["full_name"], "url": it["html_url"],
             "description": it["description"], "stars": it["stars"],
             "source": "huggingface", "type": it.get("type", "model")}
            for it in search_huggingface(q, limit=5)
        ]

    with ThreadPoolExecutor(max_workers=4) as ex:
        futures = ([ex.submit(_gh, q) for q in queries[:2]] +
                   [ex.submit(_hf, q) for q in queries[:2]])
        for f in as_completed(futures):
            for item in f.result():
                uid = item.get("url") or item.get("html_url", "")
                if uid and uid not in seen_urls:
                    seen_urls.add(uid)
                    all_results.append(item)

    all_results.sort(key=lambda x: x.get("stars", 0), reverse=True)
    return all_results[:15]
