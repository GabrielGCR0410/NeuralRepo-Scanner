"""Testes TDD — Pendência 3: layout Electron não-canônico.

Estende classificacao + roteamento para dois layouts adicionais alem do canonico
`resources/app.asar`:

  1. `resources/electron.asar` — tratado como app.asar (extrai + pipeline).
  2. `resources/app/` desempacotado (sem asar) — usa o dir direto como fonte.

Gates por-teste (auto-ativaveis), pois as mudancas sao em DOIS modulos existentes:
  - Classificacao: `hasattr(classifier, "_ELECTRON_ASAR_NAMES")`.
  - Roteamento:   `hasattr(router, "_localizar_fonte_electron")`.

>>> ESTADO: implementacao NAO existe ainda. Enquanto os simbolos-sentinela nao
nascem, os testes sao SKIPADOS (suite verde). A codificacao edita
`unpackers/classifier.py` e `unpackers/router.py` (modulos sensiveis) — so sob
autorizacao explicita do usuario.

Determinismo: asar real montado por `build_asar`; orch FALSO (mock); sem LLM.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend.unpackers.asar_reader import build_asar
from backend.unpackers.classifier import classify_program_kind, ProgramKind


# ---------------------------------------------------------------------
# Gates auto-ativaveis
# ---------------------------------------------------------------------

def _classifier_pronto():
    import backend.unpackers.classifier as c
    if not hasattr(c, "_ELECTRON_ASAR_NAMES"):
        pytest.skip("Pendência 3 — classifier não-canônico ainda nao implementado")
    return c


def _router_pronto():
    import backend.unpackers.router as r
    if not hasattr(r, "_localizar_fonte_electron"):
        pytest.skip("Pendência 3 — _localizar_fonte_electron ainda nao implementado")
    return r


# ---------------------------------------------------------------------
# Helpers de fixture
# ---------------------------------------------------------------------

def _asar_com_js() -> bytes:
    tree = {
        "files": {
            "main.js": {"__content__": b"function main(){return 1;}\nmodule.exports=main;\n"},
            "package.json": {"__content__": b'{"name":"demo","main":"main.js"}'},
        }
    }
    return build_asar(tree)


def _survey_app_instalado() -> dict:
    return {
        "project_type": "", "total_files": 2, "binary_count": 1,
        "binaries_detected": [{"name": "App.exe", "path": "App.exe"}],
        "code_files_by_lang": {},
    }


def _survey_source_js() -> dict:
    return {
        "project_type": "javascript", "total_files": 8, "binary_count": 0,
        "binaries_detected": [], "code_files_by_lang": {"javascript": 8},
    }


def _fake_orch(tmp_path: Path, *, pipeline_result: dict) -> MagicMock:
    orch = MagicMock()
    orch.workspace_dir = tmp_path / "ws"
    orch.sdd_base = tmp_path / "sdd"
    orch.workspace_dir.mkdir(parents=True, exist_ok=True)
    orch.sdd_base.mkdir(parents=True, exist_ok=True)
    orch.execute_full_pipeline = MagicMock(return_value=pipeline_result)
    return orch


# =====================================================================
# Classificacao
# =====================================================================

def test_dado_resources_electron_asar_quando_classifica_entao_electron(tmp_path):
    _classifier_pronto()
    container = tmp_path / "AppX"
    (container / "resources").mkdir(parents=True)
    (container / "resources" / "electron.asar").write_bytes(_asar_com_js())
    (container / "App.exe").write_bytes(b"MZ\x00\x00launcher")

    kind = classify_program_kind(_survey_app_instalado(), container).kind
    assert kind == ProgramKind.ELECTRON


def test_dado_resources_app_desempacotado_quando_classifica_entao_electron(tmp_path):
    _classifier_pronto()
    container = tmp_path / "AppY"
    app = container / "resources" / "app"
    app.mkdir(parents=True)
    (app / "package.json").write_text('{"name":"y","main":"main.js"}', encoding="utf-8")
    (app / "main.js").write_text("module.exports=1;", encoding="utf-8")
    (container / "App.exe").write_bytes(b"MZ\x00\x00launcher")

    kind = classify_program_kind(_survey_app_instalado(), container).kind
    assert kind == ProgramKind.ELECTRON


def test_dado_repo_fonte_js_quando_classifica_entao_source_nao_electron(tmp_path):
    # Regressao: adicionar deteccao de electron.asar nao pode capturar repo-fonte.
    _classifier_pronto()
    repo = tmp_path / "MeuAppJS"
    repo.mkdir()
    (repo / "package.json").write_text('{"name":"js"}', encoding="utf-8")
    for i in range(6):
        (repo / f"mod_{i}.js").write_text(f"export const x{i}={i};", encoding="utf-8")

    kind = classify_program_kind(_survey_source_js(), repo).kind
    assert kind == ProgramKind.SOURCE


# =====================================================================
# Helper _localizar_fonte_electron — unidade
# =====================================================================

def test_dado_app_asar_quando_localiza_fonte_entao_tupla_asar(tmp_path):
    r = _router_pronto()
    container = tmp_path / "C"
    (container / "resources").mkdir(parents=True)
    asar = container / "resources" / "app.asar"
    asar.write_bytes(_asar_com_js())

    tipo, alvo = r._localizar_fonte_electron(container)
    assert tipo == "asar"
    assert Path(alvo) == asar


def test_dado_electron_asar_sem_app_asar_quando_localiza_fonte_entao_tupla_asar(tmp_path):
    r = _router_pronto()
    container = tmp_path / "C"
    (container / "resources").mkdir(parents=True)
    asar = container / "resources" / "electron.asar"
    asar.write_bytes(_asar_com_js())

    tipo, alvo = r._localizar_fonte_electron(container)
    assert tipo == "asar"
    assert Path(alvo) == asar


def test_dado_app_asar_e_electron_asar_quando_localiza_fonte_entao_prefere_app_asar(tmp_path):
    r = _router_pronto()
    container = tmp_path / "C"
    (container / "resources").mkdir(parents=True)
    app = container / "resources" / "app.asar"
    app.write_bytes(_asar_com_js())
    (container / "resources" / "electron.asar").write_bytes(_asar_com_js())

    tipo, alvo = r._localizar_fonte_electron(container)
    assert tipo == "asar"
    assert Path(alvo) == app, "deve preferir app.asar quando ambos existem"


def test_dado_resources_app_desempacotado_quando_localiza_fonte_entao_tupla_dir(tmp_path):
    r = _router_pronto()
    container = tmp_path / "C"
    app = container / "resources" / "app"
    app.mkdir(parents=True)
    (app / "package.json").write_text('{"name":"z"}', encoding="utf-8")
    (app / "main.js").write_text("module.exports=1;", encoding="utf-8")

    tipo, alvo = r._localizar_fonte_electron(container)
    assert tipo == "dir"
    assert Path(alvo) == app


def test_dado_container_sem_fonte_quando_localiza_fonte_entao_none(tmp_path):
    r = _router_pronto()
    container = tmp_path / "Vazio"
    (container / "resources").mkdir(parents=True)

    assert r._localizar_fonte_electron(container) is None


def test_dado_asar_em_profundidade_que_escapa_da_raiz_quando_localiza_fonte_entao_rejeita(tmp_path, monkeypatch):
    """Achado #5 (containment T3): o glob de fallback no Windows desce em junctions.
    Um asar cujo realpath escapa da raiz deve ser REJEITADO (path_within_root).
    Simulamos forçando path_within_root=False e exigindo que o resultado seja None
    mesmo havendo um app.asar casável em profundidade."""
    r = _router_pronto()
    container = tmp_path / "AppJunction"
    sub = container / "sub"
    sub.mkdir(parents=True)
    (sub / "app.asar").write_bytes(_asar_com_js())  # casável pelo glob em profundidade

    # Sem guard, o glob retornaria ("asar", .../sub/app.asar). Com o guard
    # negando contenção (proxy de junction escapando), deve devolver None.
    monkeypatch.setattr(r, "path_within_root", lambda *a, **k: False)
    assert r._localizar_fonte_electron(container) is None


def test_dado_asar_em_profundidade_contido_quando_localiza_fonte_entao_aceita(tmp_path):
    """Contrapartida: asar legítimo em profundidade (contido na raiz) é aceito."""
    r = _router_pronto()
    container = tmp_path / "AppDepth"
    sub = container / "sub"
    sub.mkdir(parents=True)
    asar = sub / "app.asar"
    asar.write_bytes(_asar_com_js())

    tipo, alvo = r._localizar_fonte_electron(container)
    assert tipo == "asar"
    assert Path(alvo) == asar


# =====================================================================
# Roteamento — integracao via route_local_target
# =====================================================================

def test_dado_electron_asar_quando_roteia_entao_pipeline_no_dir_extraido(tmp_path):
    r = _router_pronto()
    container = tmp_path / "AppZ"
    (container / "resources").mkdir(parents=True)
    (container / "resources" / "electron.asar").write_bytes(_asar_com_js())
    (container / "App.exe").write_bytes(b"MZ\x00\x00launcher")
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = r.route_local_target(str(container), _survey_app_instalado(), orch, "completo")

    orch.execute_full_pipeline.assert_called_once()
    _, kwargs = orch.execute_full_pipeline.call_args
    # Sprint 54: extração vive em `sdd_base/<programa>/_work/src` (pasta única).
    assert Path(kwargs["local_path"]) == orch.sdd_base / token / "_work" / "src"
    assert kwargs["repo_name_override"] == token
    assert result["program_kind"] == "electron"


def test_dado_resources_app_desempacotado_quando_roteia_entao_pipeline_no_dir_sem_extrair(tmp_path):
    r = _router_pronto()
    container = tmp_path / "AppW"
    app = container / "resources" / "app"
    app.mkdir(parents=True)
    (app / "package.json").write_text('{"name":"w","main":"main.js"}', encoding="utf-8")
    (app / "main.js").write_text("module.exports=1;", encoding="utf-8")
    (container / "App.exe").write_bytes(b"MZ\x00\x00launcher")
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = r.route_local_target(str(container), _survey_app_instalado(), orch, "completo")

    orch.execute_full_pipeline.assert_called_once()
    _, kwargs = orch.execute_full_pipeline.call_args
    # Desempacotado: usa o dir direto, SEM extrair para asar_<token>.
    assert Path(kwargs["local_path"]) == app
    assert kwargs["repo_name_override"] == token
    assert result["program_kind"] == "electron"


def test_dado_desempacotado_com_blueprint_vazio_quando_roteia_entao_inventario(tmp_path):
    r = _router_pronto()
    container = tmp_path / "AppV"
    app = container / "resources" / "app"
    app.mkdir(parents=True)
    (app / "package.json").write_text('{"name":"v"}', encoding="utf-8")
    (app / "main.js").write_text("module.exports=1;", encoding="utf-8")
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Falha", "blueprint_ok": False})

    result, token = r.route_local_target(str(container), _survey_app_instalado(), orch, "completo")

    assert result["status"] == "Inventario"
    assert result.get("blueprint_ok") is False
