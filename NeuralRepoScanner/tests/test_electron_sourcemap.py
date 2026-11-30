"""Testes TDD — Sprint 52: ramo Electron usa fonte recuperada de source maps.

Quando o `.asar` embarca `.js.map` com `sourcesContent`, `_rotear_electron` roda
o pipeline sobre a fonte ORIGINAL recuperada (dir `recovered_<token>`), não sobre
o bundle minificado. Sem source map, segue extraindo para `asar_<token>` como
antes (regressão zero).

Determinismo: asar real via `build_asar`; orch FALSO (mock); sem LLM.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend.unpackers.asar_reader import build_asar


def _fake_orch(tmp_path: Path, *, pipeline_result: dict) -> MagicMock:
    orch = MagicMock()
    orch.workspace_dir = tmp_path / "ws"
    orch.sdd_base = tmp_path / "sdd"
    orch.workspace_dir.mkdir(parents=True, exist_ok=True)
    orch.sdd_base.mkdir(parents=True, exist_ok=True)
    orch.execute_full_pipeline = MagicMock(return_value=pipeline_result)
    return orch


def _survey_app_instalado() -> dict:
    return {
        "project_type": "", "total_files": 3, "binary_count": 1,
        "binaries_detected": [{"name": "App.exe", "path": "App.exe"}],
        "code_files_by_lang": {},
    }


def _asar_com_sourcemap() -> bytes:
    mapa = {
        "version": 3,
        "file": "bundle.js",
        "sources": ["src/index.js", "src/domain.js"],
        "sourcesContent": [
            "export const inicializa = () => 1;\n",
            "export class Pedido { constructor(){ this.total = 0; } }\n",
        ],
        "mappings": "AAAA",
    }
    tree = {"files": {
        "bundle.js": {"__content__": b"!function(){var a=1}();"},
        "bundle.js.map": {"__content__": json.dumps(mapa).encode("utf-8")},
        "package.json": {"__content__": b'{"name":"demo","productName":"DemoApp","main":"bundle.js"}'},
    }}
    return build_asar(tree)


def _asar_minificado_sem_map() -> bytes:
    tree = {"files": {
        "bundle.js": {"__content__": b"!function(){var a=1}();"},
        "package.json": {"__content__": b'{"name":"demo","main":"bundle.js"}'},
    }}
    return build_asar(tree)


def test_electron_com_sourcemap_roda_pipeline_na_fonte_recuperada(tmp_path):
    import backend.unpackers.router as r

    container = tmp_path / "AppSM"
    (container / "resources").mkdir(parents=True)
    (container / "resources" / "app.asar").write_bytes(_asar_com_sourcemap())
    (container / "App.exe").write_bytes(b"MZ\x00\x00launcher")

    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = r.route_local_target(str(container), _survey_app_instalado(), orch, "completo")

    orch.execute_full_pipeline.assert_called_once()
    _, kwargs = orch.execute_full_pipeline.call_args
    # Pipeline roda sobre a fonte RECUPERADA (Sprint 54: sob `<programa>/_work/recovered`).
    assert Path(kwargs["local_path"]) == orch.sdd_base / token / "_work" / "recovered"
    assert result.get("source_recovery") == "source-map"
    assert result["program_kind"] == "electron"
    # A fonte original recuperada existe em disco com nomes reais.
    recuperado = Path(kwargs["local_path"])
    assert (recuperado / "src" / "index.js").is_file()
    assert (recuperado / "src" / "domain.js").is_file()


def test_electron_sem_sourcemap_mantem_fluxo_de_extracao(tmp_path):
    """Regressão zero: sem .map, roda sobre o dir extraído (asar_<token>)."""
    import backend.unpackers.router as r

    container = tmp_path / "AppMin"
    (container / "resources").mkdir(parents=True)
    (container / "resources" / "app.asar").write_bytes(_asar_minificado_sem_map())
    (container / "App.exe").write_bytes(b"MZ\x00\x00launcher")

    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = r.route_local_target(str(container), _survey_app_instalado(), orch, "completo")

    orch.execute_full_pipeline.assert_called_once()
    _, kwargs = orch.execute_full_pipeline.call_args
    # Sprint 54: sem source map, roda sobre o dir extraído `<programa>/_work/src`.
    assert Path(kwargs["local_path"]) == orch.sdd_base / token / "_work" / "src"
    assert "source_recovery" not in result
    assert result["program_kind"] == "electron"
