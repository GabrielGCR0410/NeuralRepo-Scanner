"""Testes TDD para `route_local_target` (Sprint 4, Peça C/F).

`route_local_target(path, survey, orch, doc_level, on_progress=None)` classifica
o alvo local (via `classify_program_kind`) e o ROTEIA:

  - SOURCE  -> pipeline normal (idêntico ao runner histórico) + program_kind.
  - ELECTRON -> extrai o `app.asar`, re-survey do JS extraído, pipeline com
    `repo_name_override=token` e `local_path=<dir extraído>`; se o Blueprint
    sair vazio (`not blueprint_ok`), converte para Inventário.
  - NATIVE/DOTNET/JAVA/PYTHON_FROZEN -> short-circuit: NÃO chama o pipeline,
    grava `Inventario_Binario.md` e devolve status "Inventario".

Contrato testável: o `orch` chega por PARÂMETRO. Isso permite injetar um mock
(sem rede, sem Ollama) e inspecionar EXATAMENTE como `execute_full_pipeline` foi
chamado. Todos os testes são determinísticos — nenhum depende de Ollama.

Estilo: AAA, nomes comportamentais em PT-BR.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

import backend.code_graph as code_graph
from backend.unpackers.asar_reader import build_asar
from backend.unpackers.router import route_local_target


# ---------------------------------------------------------------------
# Helpers de fixture
# ---------------------------------------------------------------------

def _asar_com_js_no_topo() -> bytes:
    """Monta um ASAR com 2 módulos .js no TOPO da árvore (não sob
    node_modules/dist/build — que `code_graph` e o surveyor podariam).

    `build_asar` é o inverso de `parse_asar`: nós de arquivo carregam
    `__content__` (bytes) e diretórios têm `files`.
    """
    main_js = b"const helper = require('./helper');\nfunction main() { return helper(); }\nmodule.exports = main;\n"
    helper_js = b"function helper() { return 42; }\nmodule.exports = helper;\n"
    tree = {
        "files": {
            "main.js": {"__content__": main_js},
            "helper.js": {"__content__": helper_js},
            # package.json no topo só para realismo (não é .js, ignorado pelo graph).
            "package.json": {"__content__": b'{"name":"demo","main":"main.js"}'},
        }
    }
    return build_asar(tree)


def _criar_container_electron(tmp_path: Path) -> Path:
    """Cria uma pasta-container de app Electron com `resources/app.asar` real.

    `classify_program_kind` checa marcadores em DISCO (resources/app.asar),
    então o container precisa do .asar físico para ser roteado como ELECTRON.
    """
    container = tmp_path / "MeuAppInstalado"
    resources = container / "resources"
    resources.mkdir(parents=True)
    (resources / "app.asar").write_bytes(_asar_com_js_no_topo())
    # Um .exe lançador junto (típico de instalador) — não muda a classificação.
    (container / "MeuApp.exe").write_bytes(b"MZ\x00\x00binario lancador")
    return container


def _survey_electron() -> dict:
    """Survey mínimo de um container Electron (o classifier decide por disco)."""
    return {
        "project_type": "",
        "total_files": 2,
        "binary_count": 1,
        "binaries_detected": [{"name": "MeuApp.exe", "path": "MeuApp.exe"}],
        "code_files_by_lang": {},
    }


def _survey_source() -> dict:
    """Survey de um repo de código-fonte puro (sem binários)."""
    return {
        "project_type": "python",
        "total_files": 8,
        "binary_count": 0,
        "binaries_detected": [],
        "code_files_by_lang": {"python": 8},
    }


def _survey_native() -> dict:
    """Survey de um programa nativo (binários, sem fonte dominante)."""
    return {
        "project_type": "",
        "total_files": 3,
        "binary_count": 2,
        "binaries_detected": [
            {"name": "app.exe", "path": "app.exe", "size": 1024, "is_pe": True},
            {"name": "lib.dll", "path": "lib.dll", "size": 2048, "is_pe": True},
        ],
        "configs": [],
        "assets": {},
        "code_files_by_lang": {},
    }


def _fake_orch(tmp_path: Path, *, pipeline_result: dict) -> MagicMock:
    """Orquestrador FALSO: `execute_full_pipeline` é um Mock que devolve
    `pipeline_result`. `workspace_dir`/`sdd_base` apontam para tmp_path.

    Como o router recebe `orch` por parâmetro, basta passar este mock — NÃO é
    preciso patchar `get_default_orchestrator` (evita import circular/rede).
    """
    orch = MagicMock()
    orch.workspace_dir = tmp_path / "ws"
    orch.sdd_base = tmp_path / "sdd"
    orch.workspace_dir.mkdir(parents=True, exist_ok=True)
    orch.sdd_base.mkdir(parents=True, exist_ok=True)
    orch.execute_full_pipeline = MagicMock(return_value=pipeline_result)
    return orch


# ---------------------------------------------------------------------
# 1) ELECTRON: extração real + code_graph enxerga os .js
# ---------------------------------------------------------------------

def test_dado_pasta_com_app_asar_quando_extrai_entao_code_graph_enxerga_os_js(
    tmp_path: Path,
):
    # Arrange — extrai o asar DIRETO (sem router) para um dir de destino.
    from backend.unpackers.asar_reader import extract_asar

    asar_bytes = _asar_com_js_no_topo()
    asar_file = tmp_path / "app.asar"
    asar_file.write_bytes(asar_bytes)
    dest = tmp_path / "extraido"

    # Act — extrai e roda o build_graph (AST/regex puro, SEM LLM) no resultado.
    rel = extract_asar(asar_file, dest)
    graph = code_graph.build_graph(dest)

    # Assert — extração produziu os .js no topo.
    assert any(r.endswith("main.js") for r in rel["extracted"])
    assert any(r.endswith("helper.js") for r in rel["extracted"])

    # Assert — o code_graph viu os módulos .js (parser determinístico).
    modulos = {Path(n.arquivo).name for n in graph.nodes_by_type("module")}
    assert "main.js" in modulos, f"esperava main.js nos módulos, achei {modulos}"
    assert "helper.js" in modulos, f"esperava helper.js nos módulos, achei {modulos}"


# ---------------------------------------------------------------------
# 2) ELECTRON: pipeline recebe local_path EXTRAÍDO e repo_name_override
# ---------------------------------------------------------------------

def test_dado_kind_electron_quando_roteia_entao_pipeline_recebe_local_path_extraido_e_override(
    tmp_path: Path,
):
    # Arrange — container com app.asar real; orch FALSO devolve Blueprint OK.
    container = _criar_container_electron(tmp_path)
    survey = _survey_electron()
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})
    token = "MeuAppInstalado"  # não confiamos no valor literal; recomputamos abaixo

    # Act
    result, ret_token = route_local_target(str(container), survey, orch, "completo")

    # Assert — o pipeline foi chamado UMA vez.
    orch.execute_full_pipeline.assert_called_once()
    _, kwargs = orch.execute_full_pipeline.call_args

    # Assert — local_path aponta para o DIR EXTRAÍDO, NÃO o container.
    local_path = Path(kwargs["local_path"])
    assert local_path != container, "local_path deveria ser o dir extraído, não o container"
    assert local_path.exists() and local_path.is_dir()

    # Assert — os .js extraídos estão no dir passado ao pipeline.
    js_extraidos = {p.name for p in local_path.rglob("*.js")}
    assert {"main.js", "helper.js"} <= js_extraidos

    # Assert — repo_name_override == token devolvido (a IDENTIDADE dos artefatos).
    assert kwargs["repo_name_override"] == ret_token

    # Sprint 50: a identidade dos artefatos é o NOME AMIGÁVEL derivado do package.json
    # (productName/name = "demo" no fixture). Sprint 54: o trabalho transitório passou
    # a viver DENTRO da pasta do programa (`sdd_base/<programa>/_work/src`) — não mais
    # num `_workspaces` separado. Tudo de um programa fica num único local.
    assert ret_token == "demo", f"esperava nome amigável do package.json, achei {ret_token}"
    assert local_path == orch.sdd_base / ret_token / "_work" / "src"

    # Assert — resultado carimbado como electron.
    assert result["program_kind"] == "electron"
    assert result["status"] == "Sucesso"


# ---------------------------------------------------------------------
# 3) ELECTRON com Blueprint vazio -> converte para Inventário
# ---------------------------------------------------------------------

def test_dado_kind_electron_com_blueprint_vazio_quando_roteia_entao_devolve_Inventario(
    tmp_path: Path,
):
    # Arrange — app minificado: pipeline roda mas blueprint_ok=False.
    container = _criar_container_electron(tmp_path)
    survey = _survey_electron()
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Falha", "blueprint_ok": False})

    # Act
    result, token = route_local_target(str(container), survey, orch, "completo")

    # Assert — pipeline foi tentado (extração ok), mas resultado vira Inventário.
    orch.execute_full_pipeline.assert_called_once()
    assert result["status"] == "Inventario", (
        "Blueprint vazio de app extraído com sucesso deve virar Inventário, "
        "nunca 'Falha' crua."
    )
    assert result["program_kind"] == "electron"
    assert result.get("blueprint_ok") is False


# ---------------------------------------------------------------------
# 4) NATIVE: short-circuit — pipeline NÃO é chamado + Inventario_Binario.md
# ---------------------------------------------------------------------

def test_dado_kind_native_quando_roteia_entao_status_Inventario_e_pipeline_nao_chamado(
    tmp_path: Path,
):
    # Arrange — pasta nativa (só binários); orch FALSO (não deveria ser usado).
    nativo = tmp_path / "ProgramaNativo"
    nativo.mkdir()
    (nativo / "app.exe").write_bytes(b"MZ\x00\x00app nativo")
    (nativo / "lib.dll").write_bytes(b"MZ\x00\x00lib nativa")
    survey = _survey_native()
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    # Act
    result, token = route_local_target(str(nativo), survey, orch, "completo")

    # Assert — pipeline NUNCA foi chamado (short-circuit).
    orch.execute_full_pipeline.assert_not_called()

    # Assert — status Inventario + kind native.
    assert result["status"] == "Inventario"
    assert result["program_kind"] == "native"
    assert result.get("blueprint_ok") is False

    # Assert — Inventario_Binario.md gravado em sdd_base/<token>/.
    inv = orch.sdd_base / token / "Inventario_Binario.md"
    assert inv.exists(), f"esperava Inventario_Binario.md em {inv}"
    conteudo = inv.read_text(encoding="utf-8")
    assert "Inventário de Binário" in conteudo
    assert result["inventory_md"] == conteudo


# ---------------------------------------------------------------------
# 5) SOURCE: pipeline recebe local_path ORIGINAL + program_kind=source
# ---------------------------------------------------------------------

def test_dado_kind_source_quando_roteia_entao_pipeline_recebe_local_path_original_e_program_kind(
    tmp_path: Path,
):
    # Arrange — repo de fonte real (arquivos .py no topo) + survey de fonte.
    fonte = tmp_path / "MeuProjeto"
    fonte.mkdir()
    for i in range(6):
        (fonte / f"modulo_{i}.py").write_text(f"def f{i}():\n    return {i}\n", encoding="utf-8")
    survey = _survey_source()
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    # Act
    result, token = route_local_target(str(fonte), survey, orch, "completo")

    # Assert — pipeline chamado UMA vez com local_path == path ORIGINAL.
    orch.execute_full_pipeline.assert_called_once()
    _, kwargs = orch.execute_full_pipeline.call_args
    assert Path(kwargs["local_path"]) == fonte, "SOURCE deve usar o path original"
    assert kwargs["repo_url"] == str(fonte)
    assert kwargs["local_survey"] is survey, "deve repassar o survey original (mesmo objeto)"
    # SOURCE não usa override (deixa o orquestrador derivar o repo_name).
    assert kwargs.get("repo_name_override") is None

    # Assert — program_kind anexado ao resultado, status preservado.
    assert result["program_kind"] == "source"
    assert result["status"] == "Sucesso"


# ---------------------------------------------------------------------
# 6) ELECTRON sem asar extraível -> cai para Inventário (fail-safe)
# ---------------------------------------------------------------------

def test_dado_electron_com_asar_corrompido_quando_roteia_entao_cai_para_inventario(
    tmp_path: Path,
):
    # Arrange — marcador app.asar presente (classifica ELECTRON) mas conteúdo
    # corrompido: extract_asar levanta AsarError -> router cai para Inventário.
    container = tmp_path / "AppQuebrado"
    resources = container / "resources"
    resources.mkdir(parents=True)
    (resources / "app.asar").write_bytes(b"nao sou um asar valido")
    survey = _survey_electron()
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    # Act
    result, token = route_local_target(str(container), survey, orch, "completo")

    # Assert — extração falhou: pipeline NÃO chamado, vira Inventário.
    orch.execute_full_pipeline.assert_not_called()
    assert result["status"] == "Inventario"
    inv = orch.sdd_base / token / "Inventario_Binario.md"
    assert inv.exists()


# ---------------------------------------------------------------------
# 7) Token consistente com safe_local_path do path original
# ---------------------------------------------------------------------

def test_dado_qualquer_alvo_quando_roteia_entao_token_igual_safe_local_path_do_path(
    tmp_path: Path,
):
    # Arrange
    from backend.local_surveyor import safe_local_path

    fonte = tmp_path / "Proj"
    fonte.mkdir()
    (fonte / "a.py").write_text("x = 1\n", encoding="utf-8")
    survey = _survey_source()
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    # Act
    _, token = route_local_target(str(fonte), survey, orch, "completo")

    # Assert — o token devolvido é exatamente safe_local_path(path).
    assert token == safe_local_path(str(fonte))


# ---------------------------------------------------------------------
# 8) Defesa-em-profundidade: token que escaparia de sdd_base é recusado
# ---------------------------------------------------------------------

def test_dado_token_que_escapa_de_sdd_base_quando_inventaria_entao_recusa(
    tmp_path: Path,
):
    # Arrange — chama _resultado_inventario direto com um token adversarial '..'.
    # (Inalcançável pelos endpoints reais — path sempre absoluto resolvido — mas
    # a guarda is_within_root deve recusar por simetria com _write_artifacts.)
    from backend.unpackers.router import _resultado_inventario
    from backend.unpackers.classifier import ProgramKind

    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})
    survey = _survey_native()

    # Act / Assert — token '..' levaria sdd_base/.. para fora da base -> ValueError.
    with pytest.raises(ValueError):
        _resultado_inventario(survey, ProgramKind.NATIVE, orch, "..")

    # Assert — nenhum Inventario_Binario.md foi gravado fora da base.
    assert not (orch.sdd_base.parent / "Inventario_Binario.md").exists()
