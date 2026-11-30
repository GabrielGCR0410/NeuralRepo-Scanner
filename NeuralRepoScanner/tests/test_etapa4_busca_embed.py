"""Etapa 4 (busca) — índice de embeddings (`backend/embed_index.py`).

search#19: o cache do host (`_host_cache`) guardava UM host, qualquer que fosse o
modelo. Com o índice construído com o modelo A e o EMBED_MODEL trocado para B (em
outro host), o `model_disponivel()` do `search_repos` cacheava o host de B e a query
(embedada com o modelo DO ÍNDICE, A) ia para ele → 404 → busca semântica virava
léxica em silêncio.

Tudo mockado: hosts Ollama (requests), banco e índice trigram.
"""
from __future__ import annotations

import copy
import json
import types

import pytest

from backend import embed_index as EI
from backend.services import repo_search as RS

H_BGE = "http://host-bge:11434"      # host remoto (1º da ordem): só bge-m3 (EMBED_MODEL)
H_NOMIC = "http://host-nomic:11434"  # host local: só nomic-embed-text (modelo do índice)
_MODELOS = {H_BGE: ["bge-m3:latest"], H_NOMIC: ["nomic-embed-text:latest"]}
U1 = "https://github.com/x/vscode"


class _Resp:
    def __init__(self, status: int, payload: dict):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


@pytest.fixture
def dois_hosts(monkeypatch):
    """Dois hosts Ollama falsos, cada um com UM modelo de embedding."""
    posts: list[tuple[str, str]] = []

    def _get(url, timeout=None, **_k):
        host = url.rsplit("/api/tags", 1)[0]
        return _Resp(200, {"models": [{"name": n} for n in _MODELOS.get(host, [])]})

    def _post(url, json=None, timeout=None, **_k):
        host = url.rsplit("/api/embeddings", 1)[0]
        posts.append((host, json["model"]))
        if not any(EI._modelo_bate(n, json["model"]) for n in _MODELOS.get(host, [])):
            return _Resp(404, {"error": f"model '{json['model']}' not found"})
        return _Resp(200, {"embedding": [1.0, 0.0, 0.0]})

    monkeypatch.setattr(EI.requests, "get", _get)
    monkeypatch.setattr(EI.requests, "post", _post)
    monkeypatch.setattr(EI, "OLLAMA_REMOTO_URL", H_BGE)
    monkeypatch.setattr(EI, "OLLAMA_LOCAL_URL", H_NOMIC)
    monkeypatch.setattr(EI, "EMBED_MODEL", "bge-m3")
    # Cache isolado e relógio próprio (entradas de outros testes ficam expiradas).
    monkeypatch.setattr(EI, "_host_cache", copy.deepcopy(EI._host_cache))
    monkeypatch.setattr(EI, "time", types.SimpleNamespace(time=lambda: 1e12))
    return posts


def _indice_nomic(tmp_path, monkeypatch):
    idx = tmp_path / "embeddings.json"
    idx.write_text(json.dumps({"model": "nomic-embed-text", "dim": 3, "built_at": None, "items": [
        {"url": U1, "nome": "vscode", "fonte": "github", "vec": [1.0, 0.0, 0.0]}]}), encoding="utf-8")
    monkeypatch.setattr(EI, "_INDEX_PATH", idx)
    monkeypatch.setattr(EI, "_INDEX_DIR", tmp_path)


def test_cache_do_host_e_por_modelo(dois_hosts):
    assert EI.host_com_modelo() == H_BGE                       # EMBED_MODEL -> cacheia H_BGE
    assert EI.host_com_modelo("nomic-embed-text") == H_NOMIC   # antes: H_BGE (cache cego)
    assert EI.host_com_modelo("bge-m3") == H_BGE
    assert EI.host_com_modelo("modelo-inexistente") is None


def test_busca_semantica_com_indice_de_outro_modelo_vai_ao_host_certo(tmp_path, monkeypatch, dois_hosts):
    _indice_nomic(tmp_path, monkeypatch)

    assert EI.model_disponivel()          # como o search_repos faz ANTES da busca
    res = EI.search_semantic("editor de codigo")

    assert res == [(U1, 1.0)]
    assert dois_hosts[-1] == (H_NOMIC, "nomic-embed-text")


def test_search_repos_semantico_com_indice_de_outro_modelo(tmp_path, monkeypatch, dois_hosts):
    _indice_nomic(tmp_path, monkeypatch)
    row = types.SimpleNamespace(
        id=1, url=U1, nome="vscode", descricao="editor", observacoes_seguranca="", aplicabilidade="",
        cuidados="", tags="", fonte="github", seguro="Sim", nivel_risco="Baixo", sdd_spec_md="",
        c4_mermaid_diagram="", reversa_artifacts_dir="", domain_md="", reconstruction_plan_md="")

    class _S:
        def query(self, _m):
            return types.SimpleNamespace(all=lambda: [row])

        def close(self):
            pass

    monkeypatch.setattr("backend.database.SessionLocal", _S)
    monkeypatch.setattr("backend.trigram_index.search_index", lambda **kw: [])

    out = RS.search_repos("ferramenta para programar", semantic=True, refine=False, expand=False)

    assert out["modo"] == "semantico"      # antes: 'lexico' com total 0
    assert [r["url"] for r in out["results"]] == [U1]


# ---------------------------------------------------------------------------
# search#20 — embeddings.json regravado NO LUGAR (write_text): uma busca durante o
# rebuild lia arquivo vazio/truncado e virava léxica em silêncio
# ---------------------------------------------------------------------------

def _indice(n_itens: int, dim: int, marca: float) -> dict:
    return {"model": "bge-m3", "dim": dim, "built_at": None,
            "items": [{"url": f"https://github.com/x/r{i}", "nome": f"r{i}", "fonte": "github",
                       "vec": [marca] * dim} for i in range(n_itens)]}


def test_leitura_durante_a_gravacao_ve_o_indice_antigo_ou_o_novo(tmp_path, monkeypatch):
    import logging
    import threading

    idx = tmp_path / "embeddings.json"
    monkeypatch.setattr(EI, "_INDEX_PATH", idx)
    monkeypatch.setattr(EI, "_INDEX_DIR", tmp_path)
    grande = [_indice(1000, 1024, 0.25), _indice(1000, 1024, 0.5)]   # ~7 MB cada (o real: 11 MB)
    EI._save_index(grande[0])

    avisos: list[str] = []

    class _Coletor(logging.Handler):
        def emit(self, record):
            avisos.append(record.getMessage())

    coletor = _Coletor(level=logging.WARNING)
    EI.logger.addHandler(coletor)
    leituras: list[int] = []
    parar = threading.Event()

    def _leitor():
        while not parar.is_set():
            leituras.append(len(EI._load_index().get("items") or []))

    t = threading.Thread(target=_leitor, daemon=True)
    try:
        t.start()
        for i in range(8):
            EI._save_index(grande[(i + 1) % 2])
    finally:
        parar.set()
        t.join(timeout=60)
        EI.logger.removeHandler(coletor)

    assert leituras and set(leituras) == {1000}, f"{leituras.count(0)} leitura(s) vazia(s) de {len(leituras)}"
    assert not [a for a in avisos if "_load_index" in a]
    assert EI._load_index() == grande[0]      # 8 gravações: a última é grande[0]
    assert [p.name for p in tmp_path.iterdir()] == ["embeddings.json"]   # sem temporário largado


def test_gravacao_que_falha_no_meio_preserva_o_indice_anterior(tmp_path, monkeypatch):
    """Falha no meio da escrita (disco cheio, processo morto): o índice anterior fica
    íntegro — antes o arquivo já estava truncado e a busca semântica morria até o
    próximo rebuild."""
    import io

    idx = tmp_path / "embeddings.json"
    monkeypatch.setattr(EI, "_INDEX_PATH", idx)
    monkeypatch.setattr(EI, "_INDEX_DIR", tmp_path)
    antigo = _indice(3, 4, 0.25)
    EI._save_index(antigo)

    abrir = io.open

    class _MeiaEscrita:
        """Arquivo que grava metade do texto e falha (disco cheio)."""
        def __init__(self, f):
            self._f = f

        def write(self, texto):
            self._f.write(texto[: len(texto) // 2])
            self._f.flush()
            raise OSError(28, "No space left on device")

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            self._f.close()
            return False

        def __getattr__(self, nome):
            return getattr(self._f, nome)

    def _open(file, mode="r", *a, **k):
        f = abrir(file, mode, *a, **k)
        return _MeiaEscrita(f) if "w" in mode else f

    monkeypatch.setattr(io, "open", _open)
    with pytest.raises(OSError):
        EI._save_index(_indice(5, 4, 0.5))
    monkeypatch.setattr(io, "open", abrir)

    assert EI._load_index() == antigo
    assert [p.name for p in tmp_path.iterdir()] == ["embeddings.json"]


def test_update_nao_perde_gravacao_feita_durante_o_embed(tmp_path, monkeypatch):
    """update_embed_for_repo é read-modify-write com um embed (rede, lento) no meio:
    o que outro update/rebuild gravou nesse intervalo não pode ser sobrescrito."""
    idx = tmp_path / "embeddings.json"
    monkeypatch.setattr(EI, "_INDEX_PATH", idx)
    monkeypatch.setattr(EI, "_INDEX_DIR", tmp_path)
    EI._save_index(_indice(2, 3, 0.25))
    row = types.SimpleNamespace(url="https://github.com/x/novo", nome="novo", descricao="", tags="",
                                observacoes_seguranca="", fonte="github")

    class _S:
        def query(self, _m):
            return types.SimpleNamespace(filter=lambda *_a: types.SimpleNamespace(first=lambda: row))

        def close(self):
            pass

    monkeypatch.setattr("backend.database.SessionLocal", _S)
    monkeypatch.setattr(EI, "host_com_modelo", lambda model=None, use_cache=True: "http://mock")

    def _embed_lento(text, model=None, host=None):
        # Enquanto este repo é embedado, outro update grava o repo 'r9'.
        concorrente = EI._load_index()
        concorrente["items"].append({"url": "https://github.com/x/r9", "nome": "r9",
                                     "fonte": "github", "vec": [0.5, 0.5, 0.5]})
        EI._save_index(concorrente)
        return [0.0, 1.0, 0.0]

    monkeypatch.setattr(EI, "embed_text", _embed_lento)

    assert EI.update_embed_for_repo("https://github.com/x/novo") is True
    urls = {it["url"] for it in EI._load_index()["items"]}
    assert urls == {"https://github.com/x/r0", "https://github.com/x/r1",
                    "https://github.com/x/r9", "https://github.com/x/novo"}


def test_agendar_update_embed_atualiza_em_segundo_plano(tmp_path, monkeypatch):
    """Gancho para depois do commit de um repo escaneado (pedido cruzado app.py /
    roadmap_broker.py): best-effort, em thread daemon, só se o índice já existe."""
    idx = tmp_path / "embeddings.json"
    monkeypatch.setattr(EI, "_INDEX_PATH", idx)
    monkeypatch.setattr(EI, "_INDEX_DIR", tmp_path)
    row = types.SimpleNamespace(url="https://github.com/x/novo", nome="novo", descricao="", tags="",
                                observacoes_seguranca="", fonte="github")

    class _S:
        def query(self, _m):
            return types.SimpleNamespace(filter=lambda *_a: types.SimpleNamespace(first=lambda: row))

        def close(self):
            pass

    monkeypatch.setattr("backend.database.SessionLocal", _S)
    monkeypatch.setattr(EI, "host_com_modelo", lambda model=None, use_cache=True: "http://mock")
    monkeypatch.setattr(EI, "embed_text", lambda text, model=None, host=None: [0.0, 1.0, 0.0])

    assert EI.agendar_update_embed(row.url) is None       # sem índice: não cria um de 1 repo
    assert not idx.exists()

    EI._save_index(_indice(2, 3, 0.25))
    t = EI.agendar_update_embed(row.url)
    assert t is not None and t.daemon
    t.join(timeout=30)
    assert row.url in {it["url"] for it in EI._load_index()["items"]}

    monkeypatch.setattr(EI, "embed_text", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("ollama caiu")))
    t = EI.agendar_update_embed(row.url)                 # erro fica no log, não propaga
    t.join(timeout=30)
    assert not t.is_alive()
