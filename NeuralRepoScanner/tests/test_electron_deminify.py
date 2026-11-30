"""Testes TDD — Sprint 52 estágio 2: ramo Electron usa o desminificador (gated).

Quando NÃO há source map e `ENABLE_JS_DEMINIFY` está ligado + humanify disponível,
`_rotear_electron` roda o pipeline sobre o JS des-minificado (`deminified_<token>`).
Gate OFF ou ferramenta ausente → fluxo de extração normal (regressão zero).

Determinismo: asar real via `build_asar`; orch FALSO; `js_deminifier` mockado.
"""
from __future__ import annotations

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
        "project_type": "", "total_files": 2, "binary_count": 1,
        "binaries_detected": [{"name": "App.exe", "path": "App.exe"}],
        "code_files_by_lang": {},
    }


def _asar_minificado_sem_map() -> bytes:
    tree = {"files": {
        "bundle.js": {"__content__": b"!function(){var a=1,b=2;return a+b}();"},
        "package.json": {"__content__": b'{"name":"demo","main":"bundle.js"}'},
    }}
    return build_asar(tree)


def test_electron_gate_on_usa_deminificador(tmp_path, monkeypatch):
    import backend.unpackers.router as r
    import backend.unpackers.js_deminifier as jsd

    container = tmp_path / "AppDem"
    (container / "resources").mkdir(parents=True)
    (container / "resources" / "app.asar").write_bytes(_asar_minificado_sem_map())
    (container / "App.exe").write_bytes(b"MZ\x00\x00launcher")

    monkeypatch.setenv("ENABLE_JS_DEMINIFY", "true")
    monkeypatch.setattr(jsd, "is_available", lambda: True)

    def _fake_deminify(src, out, **kwargs):
        out = Path(out)
        (out).mkdir(parents=True, exist_ok=True)
        (out / "bundle.js").write_text("function sum(){var first=1,second=2;return first+second}", encoding="utf-8")
        return jsd.DeminifyResult(ok=True, files_processed=1, files_copied=0, out_dir=out)

    monkeypatch.setattr(jsd, "deminify", _fake_deminify)

    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})
    result, token = r.route_local_target(str(container), _survey_app_instalado(), orch, "completo")

    orch.execute_full_pipeline.assert_called_once()
    _, kwargs = orch.execute_full_pipeline.call_args
    # Sprint 54: des-minificado vive em `<programa>/_work/deminified`.
    assert Path(kwargs["local_path"]) == orch.sdd_base / token / "_work" / "deminified"
    assert result.get("source_recovery") == "humanify"
    assert result["program_kind"] == "electron"


def test_electron_gate_off_nao_chama_deminificador(tmp_path, monkeypatch):
    """Regressão zero: gate desligado -> nem consulta o desminificador, segue extração."""
    import backend.unpackers.router as r
    import backend.unpackers.js_deminifier as jsd

    container = tmp_path / "AppOff"
    (container / "resources").mkdir(parents=True)
    (container / "resources" / "app.asar").write_bytes(_asar_minificado_sem_map())
    (container / "App.exe").write_bytes(b"MZ\x00\x00launcher")

    monkeypatch.delenv("ENABLE_JS_DEMINIFY", raising=False)
    chamou = {"deminify": False}
    monkeypatch.setattr(jsd, "is_available", lambda: True)
    monkeypatch.setattr(jsd, "deminify", lambda *a, **k: chamou.__setitem__("deminify", True))

    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})
    result, token = r.route_local_target(str(container), _survey_app_instalado(), orch, "completo")

    assert chamou["deminify"] is False
    _, kwargs = orch.execute_full_pipeline.call_args
    # Sprint 54: gate off -> roda sobre o dir extraído `<programa>/_work/src`.
    assert Path(kwargs["local_path"]) == orch.sdd_base / token / "_work" / "src"
    assert "source_recovery" not in result
