"""Testes TDD — Sprint 55: ramo Electron usa webcrack (de-bundle) e encadeia humanify.

Pipeline JS: source-map → webcrack (determinístico) → humanify (LLM). Quando NÃO há
source map e webcrack está disponível, `_rotear_electron` roda o pipeline sobre o JS
desempacotado (`<programa>/_work/debundled`); se o humanify também estiver ligado, ele
renomeia SOBRE a saída do webcrack. Gate off / ferramenta ausente → fluxo de extração.

Determinismo: asar real via `build_asar`; orch FALSO; wrappers mockados.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend.unpackers.asar_reader import build_asar


def _fake_orch(tmp_path: Path) -> MagicMock:
    orch = MagicMock()
    orch.workspace_dir = tmp_path / "ws"
    orch.sdd_base = tmp_path / "sdd"
    orch.workspace_dir.mkdir(parents=True, exist_ok=True)
    orch.sdd_base.mkdir(parents=True, exist_ok=True)
    orch.execute_full_pipeline = MagicMock(return_value={"status": "Sucesso", "blueprint_ok": True})
    return orch


def _survey() -> dict:
    return {"project_type": "", "total_files": 2, "binary_count": 1,
            "binaries_detected": [{"name": "App.exe", "path": "App.exe"}], "code_files_by_lang": {}}


def _asar_min() -> bytes:
    tree = {"files": {
        "bundle.js": {"__content__": b"!function(){var a=1}();"},
        "package.json": {"__content__": b'{"name":"demo","main":"bundle.js"}'},
    }}
    return build_asar(tree)


def _container(tmp_path: Path, nome: str) -> Path:
    c = tmp_path / nome
    (c / "resources").mkdir(parents=True)
    (c / "resources" / "app.asar").write_bytes(_asar_min())
    (c / "App.exe").write_bytes(b"MZ\x00\x00")
    return c


def test_electron_usa_webcrack_quando_disponivel(tmp_path, monkeypatch):
    import backend.unpackers.router as r
    import backend.unpackers.js_debundler as jdb
    import backend.unpackers.js_deminifier as jsd

    monkeypatch.setattr(jdb, "is_available", lambda: True)
    monkeypatch.setattr(jsd, "is_available", lambda: False)  # humanify off neste teste

    def _fake_debundle(src, out, **kwargs):
        out = Path(out); out.mkdir(parents=True, exist_ok=True)
        (out / "bundle" ).mkdir(exist_ok=True)
        (out / "bundle" / "deobfuscated.js").write_text("const readable = 1;", encoding="utf-8")
        return jdb.DebundleResult(ok=True, files_processed=1, out_dir=out)

    monkeypatch.setattr(jdb, "debundle", _fake_debundle)

    orch = _fake_orch(tmp_path)
    result, token = r.route_local_target(str(_container(tmp_path, "AppWC")), _survey(), orch, "completo")

    _, kwargs = orch.execute_full_pipeline.call_args
    assert Path(kwargs["local_path"]) == orch.sdd_base / token / "_work" / "debundled"
    assert result.get("source_recovery") == "webcrack"


def test_electron_encadeia_webcrack_e_humanify(tmp_path, monkeypatch):
    """webcrack desempacota, humanify renomeia SOBRE a saída do webcrack."""
    import backend.unpackers.router as r
    import backend.unpackers.js_debundler as jdb
    import backend.unpackers.js_deminifier as jsd

    monkeypatch.setattr(jdb, "is_available", lambda: True)
    monkeypatch.setattr(jsd, "is_available", lambda: True)
    monkeypatch.setenv("ENABLE_JS_DEMINIFY", "true")

    def _fake_debundle(src, out, **kwargs):
        out = Path(out); out.mkdir(parents=True, exist_ok=True)
        (out / "deobfuscated.js").write_text("const a = 1;", encoding="utf-8")
        return jdb.DebundleResult(ok=True, files_processed=1, out_dir=out)

    capt = {}

    def _fake_deminify(src, out, **kwargs):
        capt["input"] = str(src)
        out = Path(out); out.mkdir(parents=True, exist_ok=True)
        (out / "renamed.js").write_text("const readable = 1;", encoding="utf-8")
        return jsd.DeminifyResult(ok=True, files_processed=1, out_dir=out)

    monkeypatch.setattr(jdb, "debundle", _fake_debundle)
    monkeypatch.setattr(jsd, "deminify", _fake_deminify)

    orch = _fake_orch(tmp_path)
    result, token = r.route_local_target(str(_container(tmp_path, "AppChain")), _survey(), orch, "completo")

    _, kwargs = orch.execute_full_pipeline.call_args
    # Pipeline roda sobre a saída do humanify, que recebeu a saída do webcrack.
    assert Path(kwargs["local_path"]) == orch.sdd_base / token / "_work" / "deminified"
    assert capt["input"] == str(orch.sdd_base / token / "_work" / "debundled")
    assert result.get("source_recovery") == "webcrack+humanify"


def test_electron_webcrack_gate_off_nao_chama(tmp_path, monkeypatch):
    import backend.unpackers.router as r
    import backend.unpackers.js_debundler as jdb
    import backend.unpackers.js_deminifier as jsd

    monkeypatch.setenv("ENABLE_JS_DEBUNDLE", "false")
    monkeypatch.setattr(jsd, "is_available", lambda: False)
    chamou = {"debundle": False}
    monkeypatch.setattr(jdb, "is_available", lambda: True)
    monkeypatch.setattr(jdb, "debundle", lambda *a, **k: chamou.__setitem__("debundle", True))

    orch = _fake_orch(tmp_path)
    result, token = r.route_local_target(str(_container(tmp_path, "AppOff")), _survey(), orch, "completo")

    assert chamou["debundle"] is False
    _, kwargs = orch.execute_full_pipeline.call_args
    assert Path(kwargs["local_path"]) == orch.sdd_base / token / "_work" / "src"
    assert "source_recovery" not in result


def test_electron_usa_wakaru_quando_disponivel(tmp_path, monkeypatch):
    """Sprint 57: wakaru é o debundler PREFERIDO (esbuild-aware). Disponível → o
    pipeline roda sobre `_work/wakaru` e source_recovery == 'wakaru'."""
    import backend.unpackers.router as r
    import backend.unpackers.js_wakaru as jw
    import backend.unpackers.js_debundler as jdb
    import backend.unpackers.js_deminifier as jsd

    monkeypatch.setattr(jw, "is_available", lambda: True)
    monkeypatch.setattr(jdb, "is_available", lambda: False)
    monkeypatch.setattr(jsd, "is_available", lambda: False)  # humanify off

    def _fake_wakaru(src, out, **kwargs):
        out = Path(out); out.mkdir(parents=True, exist_ok=True)
        (out / "index").mkdir(exist_ok=True)
        (out / "index" / "JYn.js").write_text("export const x = 1;", encoding="utf-8")
        return jw.WakaruResult(ok=True, files_processed=1, out_dir=out)

    monkeypatch.setattr(jw, "debundle", _fake_wakaru)

    orch = _fake_orch(tmp_path)
    result, token = r.route_local_target(str(_container(tmp_path, "AppWak")), _survey(), orch, "completo")

    _, kwargs = orch.execute_full_pipeline.call_args
    assert Path(kwargs["local_path"]) == orch.sdd_base / token / "_work" / "wakaru"
    assert result.get("source_recovery") == "wakaru"


def test_electron_wakaru_tem_precedencia_sobre_webcrack(tmp_path, monkeypatch):
    """Ambos disponíveis → wakaru vence; webcrack nem é tentado."""
    import backend.unpackers.router as r
    import backend.unpackers.js_wakaru as jw
    import backend.unpackers.js_debundler as jdb
    import backend.unpackers.js_deminifier as jsd

    monkeypatch.setattr(jw, "is_available", lambda: True)
    monkeypatch.setattr(jdb, "is_available", lambda: True)
    monkeypatch.setattr(jsd, "is_available", lambda: False)
    chamou_wc = {"v": False}
    monkeypatch.setattr(jdb, "debundle", lambda *a, **k: chamou_wc.__setitem__("v", True))

    def _fake_wakaru(src, out, **kwargs):
        out = Path(out); out.mkdir(parents=True, exist_ok=True)
        (out / "m.js").write_text("const x=1;", encoding="utf-8")
        return jw.WakaruResult(ok=True, files_processed=1, out_dir=out)

    monkeypatch.setattr(jw, "debundle", _fake_wakaru)

    orch = _fake_orch(tmp_path)
    result, token = r.route_local_target(str(_container(tmp_path, "AppPrec")), _survey(), orch, "completo")

    assert chamou_wc["v"] is False  # webcrack não foi tentado (wakaru venceu)
    assert result.get("source_recovery") == "wakaru"
