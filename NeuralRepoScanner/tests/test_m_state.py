"""Testes de regressão do Grupo STATE (M-15 parte state.py, M-20, M-22).

Cobre, de forma determinística e air-gapped (sem rede, sem SQLite real):

M-15 (`backend.state._PersistentTaskDict._persist`):
  - `result` não-serializável NÃO grava mais `str(result_val)` cru; grava um
    envelope JSON VÁLIDO `{"_serialization_error": ..., "repr": ...}`.
  - `json.dumps` principal usa `allow_nan=False`, então `float('nan')` no result
    também cai no envelope (NaN é JSON inválido para parsers estritos).

M-20 (`backend.reversa_orchestrator._dumpable_state` + `_save_state`):
  - `_save_state` grava um state.json SEM `artifacts.scout._graph` /
    `_graph_resumo_md`, mas mantém o state EM MEMÓRIA intacto (os agentes e
    `_write_artifacts` ainda leem `scout["_graph"]`).

M-22 (`backend.vcs.base.force_remove_dir`):
  - `confine_under` recusa (levanta PathEscapeError) um `path` fora da raiz
    confinada e NÃO apaga nada;
  - dentro da raiz, remove normalmente;
  - sem `confine_under` (default None), comportamento histórico preservado.
"""
from __future__ import annotations

import json
import math

import pytest


# ===========================================================
# M-15 — _persist: result não-serializável vira envelope JSON válido
# ===========================================================

class _FakeQuery:
    def filter(self, *a, **k):
        return self

    def first(self):
        return None  # força o ramo "insert" (db.add)


class _FakeSession:
    """Session falsa que captura o BackgroundTask inserido, sem tocar SQLite."""

    def __init__(self, sink: dict):
        self._sink = sink

    def query(self, *a, **k):
        return _FakeQuery()

    def add(self, obj):
        self._sink["added"] = obj

    def commit(self):
        self._sink["committed"] = True

    def close(self):
        self._sink["closed"] = True


def _persist_capturando(task: dict) -> dict:
    """Roda `_persist` com SessionLocal/BackgroundTask mockados e devolve o sink
    com o objeto BackgroundTask "inserido" (ou exceção registrada)."""
    import backend.database as database
    from backend.state import _PersistentTaskDict

    sink: dict = {}

    class _FakeBackgroundTask:
        # `_persist` avalia `BackgroundTask.task_id == task_id` (acesso de
        # atributo de CLASSE) antes de chamar o filter; precisa existir.
        task_id = None

        def __init__(self, **kwargs):
            for k, v in kwargs.items():
                setattr(self, k, v)

    orig_session = database.SessionLocal
    orig_model = database.BackgroundTask
    database.SessionLocal = lambda: _FakeSession(sink)
    database.BackgroundTask = _FakeBackgroundTask
    try:
        _PersistentTaskDict._persist("task-m15", task)
    finally:
        database.SessionLocal = orig_session
        database.BackgroundTask = orig_model
    return sink


def test_persist_result_nao_serializavel_vira_envelope_json_valido():
    """M-15: antes, result não-serializável gravava `str(result_val)` cru — texto
    que NÃO era JSON, quebrando quem fizesse `json.loads(result_json)`. Agora deve
    gravar um envelope JSON válido com `_serialization_error` + `repr` truncado.

    Caso genuinamente não-serializável: um dict com CHAVE de objeto custom.
    `json.dumps(..., default=str)` resolve VALORES desconhecidos via `str`, mas
    NÃO converte chaves — `keys must be str, int, float, bool or None` levanta
    `TypeError`. O `repr` do dict, porém, é limpo (vai para a amostra do envelope)."""

    class _ChaveExotica:
        def __repr__(self):
            return "CHAVE_" + "X" * 5000  # repr longo, p/ testar o truncamento

    obj = {_ChaveExotica(): "valor"}
    sink = _persist_capturando({"status": "completed", "result": obj})

    added = sink.get("added")
    assert added is not None, "deveria ter inserido um BackgroundTask"
    rj = added.result_json
    # Precisa ser JSON estritamente válido (o ponto da regressão).
    parsed = json.loads(rj)
    assert isinstance(parsed, dict)
    assert "_serialization_error" in parsed
    assert "repr" in parsed
    # repr é truncado em 2000 chars (não despeja o objeto inteiro).
    assert len(parsed["repr"]) <= 2000
    # E NUNCA é o repr cru não-encapsulado (regressão: antes gravava `str(result)`).
    assert not rj.lstrip().startswith("{CHAVE_")


def test_persist_result_com_nan_cai_no_envelope_por_allow_nan_false():
    """M-15: `allow_nan=False` faz `float('nan')` (JSON inválido) cair no envelope
    em vez de gerar `NaN` literal no JSON, que parsers estritos rejeitam."""
    sink = _persist_capturando(
        {"status": "completed", "result": {"valor": math.nan}}
    )
    added = sink.get("added")
    assert added is not None
    parsed = json.loads(added.result_json)  # json.loads padrão rejeita NaN literal
    assert "_serialization_error" in parsed
    # O repr do dict original deve aparecer na amostra.
    assert "nan" in parsed["repr"].lower()


def test_persist_result_serializavel_continua_json_normal():
    """Regressão inversa: result serializável normal NÃO vira envelope — segue
    sendo o JSON do próprio result (comportamento legítimo intacto)."""
    sink = _persist_capturando(
        {"status": "completed", "result": {"ok": True, "n": 3}}
    )
    parsed = json.loads(sink["added"].result_json)
    assert parsed == {"ok": True, "n": 3}
    assert "_serialization_error" not in parsed


# ===========================================================
# M-20 — _save_state NÃO grava o knowledge graph do Scout
# ===========================================================

def _state_com_graph() -> dict:
    return {
        "version": "1.3.0",
        "repo_name": "demo",
        "completed_phases": ["scout"],
        "artifacts": {
            "scout": {
                "sistema_resumo": "um sistema",
                "tech_stack": ["Python"],
                "_graph": {"nodes": [{"id": "a"}], "edges": [], "totais": {"x": 1}},
                "_graph_resumo_md": "# Grafo\n" + "linha\n" * 100,
            },
            "writer": {"sdd_md": "blueprint"},
        },
        "doc_level": "completo",
    }


def test_dumpable_state_omite_graph_mas_preserva_resto():
    """`_dumpable_state` remove só `_graph`/`_graph_resumo_md` do scout, mantendo
    todo o resto (e o state original intacto — cópia rasa)."""
    from backend.reversa_orchestrator import _dumpable_state

    state = _state_com_graph()
    slim = _dumpable_state(state)

    slim_scout = slim["artifacts"]["scout"]
    assert "_graph" not in slim_scout
    assert "_graph_resumo_md" not in slim_scout
    # Demais chaves do scout preservadas.
    assert slim_scout["sistema_resumo"] == "um sistema"
    assert slim_scout["tech_stack"] == ["Python"]
    # Outros artefatos intactos.
    assert slim["artifacts"]["writer"] == {"sdd_md": "blueprint"}
    # State EM MEMÓRIA permanece com o grafo (não foi mutado).
    assert "_graph" in state["artifacts"]["scout"]
    assert "_graph_resumo_md" in state["artifacts"]["scout"]


def test_save_state_nao_grava_graph_mas_state_memoria_fica_intacto(tmp_path):
    """M-20: `_save_state` serializa state.json SEM o knowledge graph (já coberto
    por code_graph.json), mas o dict em memória passado por referência continua
    com `_graph`/`_graph_resumo_md` para os agentes que o leem."""
    from backend.reversa_orchestrator import ReversaOrchestrator

    orch = ReversaOrchestrator(
        workspace_dir=tmp_path / "ws",
        sdd_base=tmp_path / "sdd",
        state_base=tmp_path / "state",
    )

    state = _state_com_graph()
    orch._save_state("demo", state)

    # Arquivo gravado NÃO contém o grafo.
    gravado = json.loads((orch.state_base / "demo.json").read_text(encoding="utf-8"))
    scout_disco = gravado["artifacts"]["scout"]
    assert "_graph" not in scout_disco
    assert "_graph_resumo_md" not in scout_disco
    assert scout_disco["sistema_resumo"] == "um sistema"

    # State em memória CONTINUA com o grafo (agentes/_write_artifacts dependem disso).
    assert "_graph" in state["artifacts"]["scout"]
    assert state["artifacts"]["scout"]["_graph"]["nodes"] == [{"id": "a"}]


# ===========================================================
# M-22 — force_remove_dir(confine_under=...) recusa path fora da raiz
# ===========================================================

def test_force_remove_dir_confine_under_recusa_path_fora_da_raiz(tmp_path):
    """M-22: com `confine_under`, um alvo fora da raiz levanta PathEscapeError e
    NÃO é apagado."""
    from backend.vcs.base import force_remove_dir
    from backend.unpackers.safe_extract import PathEscapeError

    raiz = tmp_path / "workspace"
    raiz.mkdir()
    fora = tmp_path / "vitima"
    fora.mkdir()
    (fora / "importante.txt").write_text("não me apague", encoding="utf-8")

    with pytest.raises(PathEscapeError):
        force_remove_dir(fora, confine_under=raiz)

    # Nada foi removido.
    assert fora.exists()
    assert (fora / "importante.txt").exists()


def test_force_remove_dir_confine_under_recusa_traversal(tmp_path):
    """M-22: alvo com `..` que escapa da raiz também é recusado."""
    from backend.vcs.base import force_remove_dir
    from backend.unpackers.safe_extract import PathEscapeError

    raiz = tmp_path / "workspace"
    raiz.mkdir()
    fora = tmp_path / "outra"
    fora.mkdir()

    alvo = raiz / ".." / "outra"  # resolve para tmp_path/outra, fora da raiz
    with pytest.raises(PathEscapeError):
        force_remove_dir(alvo, confine_under=raiz)
    assert fora.exists()


def test_force_remove_dir_confine_under_permite_dentro_da_raiz(tmp_path):
    """M-22: alvo CONTIDO na raiz é removido normalmente (fluxo legítimo)."""
    from backend.vcs.base import force_remove_dir

    raiz = tmp_path / "workspace"
    clone = raiz / "repo_clonado"
    clone.mkdir(parents=True)
    (clone / "arquivo.txt").write_text("conteúdo", encoding="utf-8")

    force_remove_dir(clone, confine_under=raiz)
    assert not clone.exists()
    assert raiz.exists()  # a raiz em si fica


def test_force_remove_dir_sem_confine_eh_retrocompativel(tmp_path):
    """M-22: default `confine_under=None` mantém o comportamento histórico —
    remove qualquer diretório sem checagem de contenção."""
    from backend.vcs.base import force_remove_dir

    alvo = tmp_path / "qualquer"
    alvo.mkdir()
    (alvo / "x.txt").write_text("x", encoding="utf-8")

    force_remove_dir(alvo)  # sem confine_under
    assert not alvo.exists()
