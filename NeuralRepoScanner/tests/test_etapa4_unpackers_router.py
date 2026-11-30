"""Regressão ETAPA 4 (unpackers) — `router` (roteamento do alvo local Electron).

unpackers-core#12: no layout Squirrel.Windows (Discord, Slack, GitHub Desktop) o
instalador mantém a `app-<versão>` ANTERIOR ao lado da nova após um update. O
passo 3 de `_localizar_fonte_electron` devolvia o 1º match de `sorted(glob(...))`
— ordem LEXICOGRÁFICA: `app-1.0.9187` vencia `app-1.0.9188` e a versão velha era
extraída, nomeada e documentada. Entre pastas `app-<versão>` vence a mais NOVA.

unpackers-core#6: `_read_electron_product_name` promete "qualquer erro → None",
mas o `try` só cobria o `json.loads`: um `package.json` que é um ARRAY (`[]`) ou
um `productName`/`name` não-string (número, objeto, bool) levantava
AttributeError, que escapava de `route_local_target` e derrubava o scan. O
esperado é cair no `name` (quando `productName` não serve) ou em None → token de
caminho, como `read_asar_package_name` já faz com seus `isinstance`.

unpackers-core#13: `_program_work_base` cria `sdd_base/<Nome>/_work` ANTES do
pipeline, mas o `manifest.json` (com `source.original_path`) só é gravado no fim.
Uma 1ª corrida que morre antes (timeout de parede, restart, extração falha ->
Inventário) deixava `<Nome>/` sem manifest; o re-scan da MESMA fonte o tomava por
"outra fonte" e ia para `<Nome>_<hash>`, orfanando a 1ª pasta (e o checkpoint).
A pasta agora é ancorada à fonte antes da extração (`_work/origem.json`).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend.local_surveyor import safe_local_path, survey_local_directory
from backend.unpackers.asar_reader import build_asar
from backend.unpackers.router import (
    _localizar_fonte_electron,
    _read_electron_product_name,
    route_local_target,
)


def _orch(tmp_path: Path) -> MagicMock:
    orch = MagicMock()
    orch.sdd_base = tmp_path / "sdd"
    orch.sdd_base.mkdir(parents=True, exist_ok=True)
    orch.execute_full_pipeline = MagicMock(return_value={"status": "Sucesso", "blueprint_ok": True})
    return orch


def _asar(produto: str, marcador: str) -> bytes:
    pkg = json.dumps({"name": produto.lower().replace(" ", "-"), "productName": produto,
                      "main": "index.js"}).encode()
    return build_asar({"files": {
        "package.json": {"__content__": pkg},
        "index.js": {"__content__": f"module.exports = '{marcador}';\n".encode()},
    }})


def _squirrel(tmp_path: Path, versoes: list[str], nome: str = "Discord") -> Path:
    """Raiz Squirrel.Windows: Update.exe + packages/ + app-<ver>/resources/app.asar."""
    raiz = tmp_path / nome
    (raiz / "packages").mkdir(parents=True)
    (raiz / "Update.exe").write_bytes(b"MZ\x00\x00squirrel-update")
    for v in versoes:
        res = raiz / f"app-{v}" / "resources"
        res.mkdir(parents=True)
        (res / "app.asar").write_bytes(_asar(nome, v))
    return raiz


# ---------------------------------------------------------------------
# unpackers-core#12 — Squirrel com várias app-<versão>: a mais nova vence
# ---------------------------------------------------------------------

def test_squirrel_com_duas_versoes_escolhe_a_mais_nova(tmp_path):
    raiz = _squirrel(tmp_path, ["1.0.9187", "1.0.9188"])

    tipo, alvo = _localizar_fonte_electron(raiz)

    assert tipo == "asar"
    assert alvo == raiz / "app-1.0.9188" / "resources" / "app.asar"


def test_squirrel_ordem_numerica_e_nao_lexicografica(tmp_path):
    raiz = _squirrel(tmp_path, ["0.0.309", "0.0.311", "0.0.310", "0.0.99"])

    _tipo, alvo = _localizar_fonte_electron(raiz)

    assert alvo == raiz / "app-0.0.311" / "resources" / "app.asar"


def test_squirrel_release_vence_pre_release_da_mesma_versao(tmp_path):
    raiz = _squirrel(tmp_path, ["2.0.0", "2.0.0-beta1", "1.9.9"])

    _tipo, alvo = _localizar_fonte_electron(raiz)

    assert alvo == raiz / "app-2.0.0" / "resources" / "app.asar"


def test_squirrel_scan_local_extrai_e_documenta_a_versao_nova(tmp_path):
    raiz = _squirrel(tmp_path, ["1.0.9187", "1.0.9188"])
    orch = _orch(tmp_path)

    result, token = route_local_target(
        str(raiz), survey_local_directory(str(raiz)), orch, "completo")

    assert result["program_kind"] == "electron"
    orch.execute_full_pipeline.assert_called_once()
    extraido = orch.sdd_base / token / "_work" / "src" / "index.js"
    assert "1.0.9188" in extraido.read_text(encoding="utf-8")


# ---------------------------------------------------------------------
# unpackers-core#6 — package.json malformado no app desempacotado
# ---------------------------------------------------------------------

def _app_desempacotado(tmp_path: Path, package_json: str, nome: str = "Notas Dir") -> Path:
    """Container Electron com `resources/app/` DESEMPACOTADO (sem asar)."""
    cont = tmp_path / nome
    app = cont / "resources" / "app"
    app.mkdir(parents=True)
    (app / "package.json").write_text(package_json, encoding="utf-8")
    (app / "index.js").write_text("module.exports = function main() { return 1; };\n",
                                  encoding="utf-8")
    (cont / "Notas.exe").write_bytes(b"MZ\x00\x00launcher")
    return cont


@pytest.mark.parametrize("conteudo, esperado", [
    ("[]", None),
    ('"so uma string"', None),
    ("42", None),
    ("null", None),
    ('{"productName": 5, "name": "ok"}', "ok"),
    ('{"productName": {"x": 1}, "name": ["lista"]}', None),
    ('{"productName": true}', None),
    ('{"productName": "   ", "name": "  Nome Real  "}', "Nome Real"),
    ('{"productName": "Good App", "name": "good-app"}', "Good App"),
])
def test_read_electron_product_name_nunca_levanta(tmp_path, conteudo, esperado):
    (tmp_path / "package.json").write_text(conteudo, encoding="utf-8")

    assert _read_electron_product_name(tmp_path) == esperado


def test_package_json_invalido_na_raiz_nao_impede_o_de_um_nivel_abaixo(tmp_path):
    (tmp_path / "package.json").write_text("[]", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "package.json").write_text('{"productName": "Aninhado"}', encoding="utf-8")

    assert _read_electron_product_name(tmp_path) == "Aninhado"


@pytest.mark.parametrize("conteudo", ["[]", '{"productName": 5, "name": 7}'])
def test_scan_local_com_package_json_malformado_cai_no_token_de_caminho(tmp_path, conteudo):
    cont = _app_desempacotado(tmp_path, conteudo)
    orch = _orch(tmp_path)

    result, token = route_local_target(
        str(cont), survey_local_directory(str(cont)), orch, "completo")

    assert token == safe_local_path(str(cont))
    assert result["program_kind"] == "electron"
    _, kwargs = orch.execute_full_pipeline.call_args
    assert Path(kwargs["local_path"]) == cont / "resources" / "app"


def test_scan_local_com_product_name_numerico_usa_o_name(tmp_path):
    cont = _app_desempacotado(tmp_path, '{"productName": 5, "name": "ok"}')
    orch = _orch(tmp_path)

    _result, token = route_local_target(
        str(cont), survey_local_directory(str(cont)), orch, "completo")

    assert token == "ok"


# ---------------------------------------------------------------------
# unpackers-core#13 — re-scan após 1ª corrida sem manifest.json
# ---------------------------------------------------------------------

def _container_asar(tmp_path: Path, nome: str = "Notas Pro Portable") -> Path:
    """Container Electron canônico (resources/app.asar) com productName 'Notas Pro'."""
    cont = tmp_path / nome
    (cont / "resources").mkdir(parents=True)
    (cont / "resources" / "app.asar").write_bytes(_asar("Notas Pro", "v1"))
    (cont / "Notas Pro.exe").write_bytes(b"MZ\x00\x00launcher")
    return cont


def _pastas(orch) -> list[str]:
    return sorted(p.name for p in orch.sdd_base.iterdir() if p.is_dir())


def test_rescan_apos_pipeline_interrompido_reusa_a_mesma_pasta(tmp_path):
    cont = _container_asar(tmp_path)
    orch = _orch(tmp_path)
    survey = survey_local_directory(str(cont))

    # Scan 1: o pipeline morre no meio (timeout de parede / restart) -> sem manifest.
    orch.execute_full_pipeline.side_effect = TimeoutError("wall-clock")
    with pytest.raises(TimeoutError):
        route_local_target(str(cont), survey, orch, "completo")
    assert _pastas(orch) == ["Notas_Pro"]
    assert not (orch.sdd_base / "Notas_Pro" / "manifest.json").exists()

    # Scan 2 da MESMA fonte: re-scan in-place, sem pasta '<Nome>_<hash>' órfã.
    orch.execute_full_pipeline.side_effect = None
    result, token = route_local_target(str(cont), survey, orch, "completo")

    assert token == "Notas_Pro"
    assert result["blueprint_ok"] is True
    assert _pastas(orch) == ["Notas_Pro"]
    _, kwargs = orch.execute_full_pipeline.call_args
    assert kwargs["repo_name_override"] == "Notas_Pro"


def test_rescan_apos_extracao_falha_no_inventario_reusa_a_mesma_pasta(tmp_path, monkeypatch):
    import backend.unpackers.router as r
    from backend.unpackers.asar_reader import AsarError

    def _falha(*_a, **_k):
        raise AsarError("asar corrompido")

    monkeypatch.setattr(r, "extract_asar", _falha)
    cont = _container_asar(tmp_path)
    orch = _orch(tmp_path)
    survey = survey_local_directory(str(cont))

    res1, tok1 = route_local_target(str(cont), survey, orch, "completo")
    res2, tok2 = route_local_target(str(cont), survey, orch, "completo")

    assert res1["status"] == res2["status"] == "Inventario"
    assert tok1 == tok2 == "Notas_Pro"
    assert _pastas(orch) == ["Notas_Pro"]
    orch.execute_full_pipeline.assert_not_called()


def test_fonte_diferente_com_mesmo_nome_continua_desambiguada(tmp_path):
    # A âncora NÃO pode fazer outra fonte (mesmo productName) reusar a pasta.
    cont_a = _container_asar(tmp_path, "Notas A")
    cont_b = _container_asar(tmp_path, "Notas B")
    orch = _orch(tmp_path)

    orch.execute_full_pipeline.side_effect = TimeoutError("wall-clock")
    with pytest.raises(TimeoutError):
        route_local_target(str(cont_a), survey_local_directory(str(cont_a)), orch, "completo")
    orch.execute_full_pipeline.side_effect = None

    _res, tok_b = route_local_target(
        str(cont_b), survey_local_directory(str(cont_b)), orch, "completo")

    h = hashlib.sha1(str(cont_b).encode("utf-8")).hexdigest()[:6]
    assert tok_b == f"Notas_Pro_{h}"
    assert _pastas(orch) == ["Notas_Pro", f"Notas_Pro_{h}"]


def test_pasta_sem_manifest_nem_ancora_continua_desambiguada(tmp_path):
    # Pasta pré-existente de dono DESCONHECIDO (sem manifest e sem âncora):
    # comportamento conservador mantido -> sufixo de hash.
    cont = _container_asar(tmp_path)
    orch = _orch(tmp_path)
    (orch.sdd_base / "Notas_Pro").mkdir()

    _res, token = route_local_target(
        str(cont), survey_local_directory(str(cont)), orch, "completo")

    h = hashlib.sha1(str(cont).encode("utf-8")).hexdigest()[:6]
    assert token == f"Notas_Pro_{h}"


def test_manifest_de_outra_fonte_prevalece_sobre_a_ancora(tmp_path):
    from backend.unpackers.router import _resolve_friendly_token

    orch = _orch(tmp_path)
    pasta = orch.sdd_base / "Notas_Pro"
    (pasta / "_work").mkdir(parents=True)
    fonte = str(tmp_path / "Notas Pro Portable")
    (pasta / "manifest.json").write_text(
        json.dumps({"source": {"original_path": str(tmp_path / "OUTRA")}}), encoding="utf-8")
    (pasta / "_work" / "origem.json").write_text(
        json.dumps({"original_path": fonte}), encoding="utf-8")

    token = _resolve_friendly_token(fonte, orch, package_name="Notas Pro")

    assert token.startswith("Notas_Pro_")
