"""Testes TDD — Pendência 4: hardening (cap de token + repo_name padronizado).

Dois debitos pequenos da lista "Pendente v3/v1.1":
  1. `safe_local_path` ganha cap deterministico e INJETIVO (<= 200 chars).
  2. `route_local_target` garante `result["repo_name"]` nao-vazio em TODOS os ramos.

Gates por-teste (auto-ativaveis), mudancas em modulos existentes:
  - Token:     `hasattr(local_surveyor, "SAFE_LOCAL_PATH_MAX_LEN")`.
  - repo_name: `hasattr(router, "_padronizar_repo_name")`.

>>> ESTADO: implementacao NAO existe ainda; gates mantem a suite verde. A parte do
`router.py` (modulo sensivel) so e codificada sob autorizacao explicita.

Determinismo: funcoes puras + orch FALSO (mock). Estilo AAA, PT-BR.
"""
from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend.local_surveyor import safe_local_path


# ---------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------

def _token_cap_pronto():
    import backend.local_surveyor as ls
    if not hasattr(ls, "SAFE_LOCAL_PATH_MAX_LEN"):
        pytest.skip("Pendência 4 — cap de token ainda nao implementado")
    return ls


def _repo_name_pronto():
    import backend.unpackers.router as r
    if not hasattr(r, "_padronizar_repo_name"):
        pytest.skip("Pendência 4 — _padronizar_repo_name ainda nao implementado")
    return r


def _fake_orch(tmp_path: Path, *, pipeline_result: dict) -> MagicMock:
    orch = MagicMock()
    orch.workspace_dir = tmp_path / "ws"
    orch.sdd_base = tmp_path / "sdd"
    orch.workspace_dir.mkdir(parents=True, exist_ok=True)
    orch.sdd_base.mkdir(parents=True, exist_ok=True)
    orch.execute_full_pipeline = MagicMock(return_value=pipeline_result)
    return orch


def _survey_source() -> dict:
    return {"project_type": "python", "total_files": 6, "binary_count": 0,
            "binaries_detected": [], "code_files_by_lang": {"python": 6}}


def _survey_native() -> dict:
    return {"project_type": "", "total_files": 2, "binary_count": 2,
            "binaries_detected": [{"name": "a.exe", "path": "a.exe", "is_pe": True},
                                  {"name": "b.dll", "path": "b.dll", "is_pe": True}],
            "configs": [], "assets": {}, "code_files_by_lang": {}}


def _make_source(tmp_path: Path) -> Path:
    d = tmp_path / "Proj"
    d.mkdir()
    for i in range(6):
        (d / f"m_{i}.py").write_text(f"x={i}\n", encoding="utf-8")
    return d


def _make_native(tmp_path: Path) -> Path:
    d = tmp_path / "Nat"
    d.mkdir()
    (d / "a.exe").write_bytes(b"MZ\x00\x00")
    (d / "b.dll").write_bytes(b"MZ\x00\x00")
    return d


# =====================================================================
# Token — cap deterministico e injetivo
# =====================================================================

def test_dado_caminho_curto_quando_safe_local_path_entao_token_inalterado():
    # Regressao zero: tokens curtos permanecem byte-identicos ao comportamento atual.
    # (etapa 4, brokers#20: 'D:/foo/bar baz' saia 'D_foo_bar_baz', o MESMO token
    # de 'D:/foo/bar_baz' e 'D:/foo/bar/baz'; caminho com espaco agora ganha o
    # sufixo de hash, e o exemplo sem ambiguidade continua identico.)
    _token_cap_pronto()
    assert safe_local_path("D:/foo/bar") == "D_foo_bar"
    assert safe_local_path("") == "anonymous"


def test_dado_caminho_muito_longo_quando_safe_local_path_entao_token_capado_em_200():
    ls = _token_cap_pronto()
    longo = "D:/" + ("a" * 300)
    token = safe_local_path(longo)
    assert len(token) <= ls.SAFE_LOCAL_PATH_MAX_LEN == 200


def test_dado_dois_caminhos_longos_distintos_quando_capa_entao_tokens_distintos():
    # Injetividade: o cap nao pode colidir caminhos longos diferentes.
    _token_cap_pronto()
    t1 = safe_local_path("D:/" + ("a" * 300))
    t2 = safe_local_path("D:/" + ("a" * 299) + "b")
    assert t1 != t2


def test_dado_qualquer_caminho_quando_safe_local_path_entao_token_casa_charset_seguro():
    _token_cap_pronto()
    token = safe_local_path("D:/" + ("a" * 300) + "/x y:z")
    assert re.fullmatch(r"[A-Za-z0-9_.-]+", token), f"token fora do charset seguro: {token!r}"


# =====================================================================
# repo_name — presente e nao-vazio em TODOS os ramos
# =====================================================================

def test_dado_ramo_source_quando_roteia_entao_result_tem_repo_name(tmp_path):
    r = _repo_name_pronto()
    fonte = _make_source(tmp_path)
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = r.route_local_target(str(fonte), _survey_source(), orch, "completo")

    assert result.get("repo_name"), "ramo SOURCE deve expor repo_name nao-vazio"


def test_dado_ramo_inventario_quando_roteia_entao_repo_name_igual_token(tmp_path):
    r = _repo_name_pronto()
    nat = _make_native(tmp_path)
    orch = _fake_orch(tmp_path, pipeline_result={"status": "Sucesso", "blueprint_ok": True})

    result, token = r.route_local_target(str(nat), _survey_native(), orch, "completo")

    assert result["status"] == "Inventario"
    assert result["repo_name"] == token


def test_dado_pipeline_com_repo_name_proprio_quando_roteia_entao_nao_sobrescreve(tmp_path):
    # _padronizar_repo_name so preenche quando AUSENTE/vazio; nunca sobrescreve
    # um repo_name legitimo que o pipeline ja devolveu.
    r = _repo_name_pronto()
    fonte = _make_source(tmp_path)
    orch = _fake_orch(tmp_path, pipeline_result={
        "status": "Sucesso", "blueprint_ok": True, "repo_name": "nome_proprio_do_pipeline",
    })

    result, token = r.route_local_target(str(fonte), _survey_source(), orch, "completo")

    assert result["repo_name"] == "nome_proprio_do_pipeline"


def test_dado_padronizar_repo_name_isolado_quando_result_sem_chave_entao_usa_token():
    r = _repo_name_pronto()
    out = r._padronizar_repo_name({"status": "Sucesso"}, "tok_abc")
    assert out["repo_name"] == "tok_abc"


def test_dado_padronizar_repo_name_isolado_quando_result_ja_tem_chave_entao_preserva():
    r = _repo_name_pronto()
    out = r._padronizar_repo_name({"repo_name": "ja_existe"}, "tok_abc")
    assert out["repo_name"] == "ja_existe"
