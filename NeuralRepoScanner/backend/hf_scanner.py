import logging
import requests
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from .config import HF_TOKEN
from .github_scanner import safe_get, MAX_BYTES_JSON, MAX_BYTES_RAW
from .license_detector import classify_metadata, licenca_info_json

logger = logging.getLogger(__name__)

HF_API_BASE = "https://huggingface.co/api"

def _get_headers():
    headers = {}
    if HF_TOKEN:
        headers["Authorization"] = f"Bearer {HF_TOKEN}"
    return headers

def search_huggingface(query: str, limit: int = 10) -> list[dict]:
    """Realiza busca híbrida no Hugging Face (Models, Datasets e Spaces) em paralelo.
    Retorna lista unificada ordenada por likes, deduplicada por URL."""
    headers = _get_headers()
    endpoints = [("models", "model"), ("datasets", "dataset"), ("spaces", "space")]

    def _fetch(endpoint: str, tipo: str) -> list:
        try:
            res = safe_get(
                f"{HF_API_BASE}/{endpoint}",
                max_bytes=MAX_BYTES_JSON,
                params={"search": query, "limit": limit, "full": "full", "sort": "likes", "direction": -1},
                headers=headers,
                timeout=30,
            )
            if res is not None and res.ok:
                return [_format_hf_item(item, tipo) for item in res.json()]
        except Exception as e:
            logger.warning(f"Erro ao buscar {endpoint} HF: {e}")
        return []

    raw: list = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        futures = [ex.submit(_fetch, ep, tp) for ep, tp in endpoints]
        for f in as_completed(futures):
            raw.extend(f.result())

    raw.sort(key=lambda x: x.get("stars", 0), reverse=True)
    seen: set = set()
    unique: list = []
    for item in raw:
        uid = item.get("html_url", "")
        if uid and uid not in seen:
            seen.add(uid)
            unique.append(item)
    return unique[:limit]

def _format_hf_item(item: dict, item_type: str) -> dict:
    """Padroniza o retorno do HF para o formato esperado pelo frontend do NeuralRepo."""
    hf_id = item.get("id", item.get("modelId", ""))
    author = item.get("author", "N/A")
    name = hf_id.split("/")[-1] if "/" in hf_id else hf_id

    # Tenta extrair licença das tags
    license = "Desconhecida"
    for tag in item.get("tags", []):
        if tag.startswith("license:"):
            license = tag.replace("license:", "")
            break

    return {
        "name": f"{author}/{name}" if author != "N/A" else name,
        "full_name": hf_id,
        "description": f"[{item_type.upper()}] {item.get('pipeline_tag', '')} - {item.get('lastModified', '')}",
        "html_url": f"https://huggingface.co/{hf_id if item_type != 'space' else 'spaces/' + hf_id}",
        "stars": item.get("likes", 0),
        "source": "huggingface",
        "type": item_type,
        "license": license,
        "last_updated": item.get("lastModified", "")
    }

def detect_skill_hf(hf_id: str, item_type: str = "models") -> dict:
    """Detecta se um recurso do Hugging Face contém arquivos que caracterizam
    uma Skill/Tool/Agent (Sprint 20).

    Marcadores reconhecidos:
    - `SKILL.md` na raiz
    - `tool.json` na raiz
    - `card.md` na raiz (cartão de modelo com metadados de skill)
    - `agent.json` ou `agent.yaml` na raiz

    Args:
        hf_id: "owner/repo" do Hugging Face
        item_type: "models", "datasets" ou "spaces"

    Returns:
        dict com `is_skill: bool`, `markers: [...]` e `kind: str | None`
        (`"skill" | "tool" | "agent" | None`). Falha de rede vira `is_skill=False`
        silenciosamente.
    """
    if not hf_id:
        return {"is_skill": False, "markers": [], "kind": None}

    # Lista de arquivos da raiz via endpoint `/api/<type>/<id>/tree/main`
    api_path = f"{HF_API_BASE}/{item_type}/{hf_id}/tree/main"
    try:
        res = safe_get(api_path, max_bytes=MAX_BYTES_JSON, headers=_get_headers(), timeout=15)
        if res is None:
            return {"is_skill": False, "markers": [], "kind": None,
                    "error": "HF API inacessível ou redirect inseguro"}
        if not res.ok:
            return {"is_skill": False, "markers": [], "kind": None,
                    "error": f"HF API {res.status_code}"}
        entries = res.json()
        if not isinstance(entries, list):
            return {"is_skill": False, "markers": [], "kind": None}

        root_files = {e.get("path", "").lower() for e in entries
                      if isinstance(e, dict) and e.get("type") == "file"}
    except Exception as e:
        logger.debug(f"detect_skill_hf falhou para {hf_id}: {e}")
        return {"is_skill": False, "markers": [], "kind": None, "error": str(e)}

    markers: list[str] = []
    kind: str | None = None
    if "skill.md" in root_files:
        markers.append("SKILL.md")
        kind = "skill"
    if "tool.json" in root_files:
        markers.append("tool.json")
        kind = kind or "tool"
    if "card.md" in root_files and not kind:
        markers.append("card.md")
        kind = "skill"
    if "agent.json" in root_files or "agent.yaml" in root_files:
        markers.append("agent.json" if "agent.json" in root_files else "agent.yaml")
        kind = kind or "agent"

    return {"is_skill": bool(markers), "markers": markers, "kind": kind}


def get_hf_metadata(url: str) -> dict:
    """Extrai IDs da URL e busca metadados detalhados de um item do Hugging Face.

    Suporta URLs com sufixos `/tree/main`, `/blob/...`, query strings e fragmentos.
    Retorna sempre as chaves: id, name, author, type, likes, downloads, tags,
    size_bytes, license, readme, url, last_modified — ou {error: ...} em caso de falha.
    """
    try:
        # Padrões com fim de match opcional (qualquer coisa após o id é ignorada).
        # \b no fim do segundo grupo evita capturar /tree/main, /blob/..., etc.
        # Segmentos reservados de subpágina que nunca compõem org/nome do recurso.
        _SUB = r'(?:tree|blob|resolve|commit|commits|discussions|settings|viewer|raw)'
        # Segundo segmento é opcional (datasets/spaces canônicos têm só o nome) e
        # não pode ser uma subpágina reservada, evitando capturar /viewer, /tree/main, etc.
        dataset_match = re.search(rf'huggingface\.co/datasets/([\w\-\.]+)(?:/(?!{_SUB}(?=$|[/?#]))([\w\-\.]+))?(?=$|[/?#])', url)
        space_match = re.search(rf'huggingface\.co/spaces/([\w\-\.]+)(?:/(?!{_SUB}(?=$|[/?#]))([\w\-\.]+))?(?=$|[/?#])', url)
        model_match = re.search(r'huggingface\.co/([\w\-\.]+)/([\w\-\.]+)(?=$|[/?#])', url)

        if dataset_match:
            _ds_owner, _ds_name = dataset_match.group(1), dataset_match.group(2)
            hf_id, item_type = (f"{_ds_owner}/{_ds_name}" if _ds_name else _ds_owner), "datasets"
        elif space_match:
            _sp_owner, _sp_name = space_match.group(1), space_match.group(2)
            hf_id, item_type = (f"{_sp_owner}/{_sp_name}" if _sp_name else _sp_owner), "spaces"
        elif model_match:
            # Evita confundir páginas institucionais (ex: huggingface.co/docs/transformers)
            owner_candidate = model_match.group(1)
            if owner_candidate in {"docs", "blog", "learn", "pricing", "tasks", "models", "datasets", "spaces"}:
                return {"error": "URL do Hugging Face inválida ou não suportada."}
            hf_id, item_type = f"{owner_candidate}/{model_match.group(2)}", "models"
        else:
            return {"error": "URL do Hugging Face inválida ou não suportada."}

        # cardData.text pode trazer o README inteiro → usa o cap maior (RAW).
        res = safe_get(f"{HF_API_BASE}/{item_type}/{hf_id}", max_bytes=MAX_BYTES_RAW,
                       headers=_get_headers(), timeout=20)

        if res is None:
            return {"error": "Erro na API HF: inacessível ou redirect inseguro."}
        if res.ok:
            data = res.json()
            # Tamanho: tenta safetensors (modelos), depois size (datasets), depois 0
            size = (
                data.get("safetensors", {}).get("total", 0)
                or data.get("size", 0)
                or sum(s.get("size", 0) for s in data.get("siblings", []) if isinstance(s, dict))
            )

            # Author: tenta o campo direto da API; se vier vazio, deriva do hf_id
            author = data.get("author") or (hf_id.split("/")[0] if "/" in hf_id else "N/A")
            name = hf_id.split("/")[-1] if "/" in hf_id else hf_id

            # Licença: tenta cardData; se não houver, varre as tags
            card_data = data.get("cardData") or {}
            license_value = card_data.get("license") or "N/A"
            if license_value == "N/A":
                for tag in data.get("tags", []):
                    if isinstance(tag, str) and tag.startswith("license:"):
                        license_value = tag.split("license:", 1)[1] or "N/A"
                        break

            return {
                "id": hf_id,
                "name": f"{author}/{name}" if author and author != "N/A" else name,
                "author": author,
                "type": item_type.rstrip("s"),  # 'model', 'dataset', 'space'
                "likes": data.get("likes", 0),
                "downloads": data.get("downloads", 0),
                "tags": data.get("tags", []),
                # security#0: listagem de arquivos do repo HF (siblings) para as
                # regras de PATH — antes a varredura recebia as TAGS no lugar.
                "files": [s["rfilename"] for s in data.get("siblings", [])
                          if isinstance(s, dict) and s.get("rfilename")][:5000],
                "size_bytes": size,
                "license": license_value,
                # vcs-sources#10: licença classificada (Sprint 33.C) para o
                # runner gravar em `licenca_info_json` (o card pode trazer lista).
                "licenca_info_json": licenca_info_json(classify_metadata(
                    ", ".join(map(str, license_value)) if isinstance(license_value, (list, tuple))
                    else ("" if license_value == "N/A" else str(license_value)))),
                "readme": card_data.get("text", ""),
                "last_modified": data.get("lastModified", ""),
                "url": url,
            }
        else:
            return {"error": f"Erro na API HF ({res.status_code}): {res.text}"}
    except Exception as e:
        return {"error": f"Erro ao processar metadados HF: {str(e)}"}
