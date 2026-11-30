"""Testes da fidelidade da Engenharia Reversa de um app Electron instalado.

#1 cap de tamanho de arquivo env-configurável (`RE_MAX_FILE_SIZE`) em code_graph e
   _helpers — bundles grandes (284 KB) deixam de ser excluídos quando o cap é elevado.
#3 nome do Blueprint: `repo_name_override` deve VENCER o basename do dir de trabalho
   (que com a consolidação virou "deminified"/"src"), corrigindo o split-brain.
"""
from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest


# =====================================================================
# #1 — cap de tamanho env-configurável
# =====================================================================

def test_max_file_size_default(monkeypatch):
    monkeypatch.delenv("RE_MAX_FILE_SIZE", raising=False)
    import backend.code_graph as cg
    from backend.agents import _helpers
    assert cg._max_file_size() == 250_000
    assert _helpers._max_file_size() == 250_000


def test_max_file_size_env_override(monkeypatch):
    monkeypatch.setenv("RE_MAX_FILE_SIZE", "2000000")
    import backend.code_graph as cg
    from backend.agents import _helpers
    assert cg._max_file_size() == 2_000_000
    assert _helpers._max_file_size() == 2_000_000


def test_ler_arquivo_seguro_respeita_cap_elevado(tmp_path, monkeypatch):
    from backend.agents import _helpers
    big = tmp_path / "big.js"
    big.write_text("x" * 300_000, encoding="utf-8")  # 300 KB > 250 KB default

    monkeypatch.delenv("RE_MAX_FILE_SIZE", raising=False)
    assert _helpers._ler_arquivo_seguro(big) == "", "no default, arquivo >250KB é excluído"

    monkeypatch.setenv("RE_MAX_FILE_SIZE", "1000000")
    assert len(_helpers._ler_arquivo_seguro(big)) == 300_000, "com cap elevado, é lido"


def test_code_graph_inclui_arquivo_grande_com_cap_elevado(tmp_path, monkeypatch):
    import backend.code_graph as cg
    # Arquivo JS com funções, >250 KB (padding em comentário p/ não criar 30k funções).
    corpo = "function alpha(){ return 1; }\nfunction beta(){ return 2; }\n"
    big = tmp_path / "big.js"
    big.write_text(corpo + "// " + ("p" * 300_000) + "\n", encoding="utf-8")
    assert big.stat().st_size > 250_000

    monkeypatch.setenv("RE_MAX_FILE_SIZE", "5000000")
    nodes2 = cg.build_graph(str(tmp_path)).to_dict().get("nodes", [])
    assert any(n.get("arquivo", "").endswith("big.js") for n in nodes2), \
        "com cap elevado, big.js deve entrar no grafo"

    monkeypatch.setenv("RE_MAX_FILE_SIZE", "250000")
    nodes1 = cg.build_graph(str(tmp_path)).to_dict().get("nodes", [])
    assert not any(n.get("arquivo", "").endswith("big.js") for n in nodes1), \
        "no default, big.js fica fora do grafo"


# =====================================================================
# #3 — nome do Blueprint via repo_name_override (não o basename do work dir)
# =====================================================================

def _eco_json(prompt, *a, **k):
    return {"success": True, "data": {
        "sistema_resumo": "Sistema eco.", "inventory_md": "- eco",
        "dependencies_md": "Sem deps.", "modules": [], "regras_negocio": [],
        "entidades": [], "adrs": [], "vereditos": [],
    }}


def _eco_text(prompt, *a, **k):
    return "Analise eco."


def test_scout_repo_name_usa_override(tmp_path):
    """Simula a consolidação: o pipeline roda sobre `.../<prog>/_work/deminified`
    (basename 'deminified'), mas o Blueprint deve se chamar pelo OVERRIDE."""
    import backend.reversa_agents as ra
    from backend.reversa_orchestrator import ReversaOrchestrator

    repo = tmp_path / "App_x" / "_work" / "deminified"
    repo.mkdir(parents=True)
    (repo / "app.js").write_text("function main(){ return 1; }\n", encoding="utf-8")

    orch = ReversaOrchestrator(
        workspace_dir=tmp_path / "ws", sdd_base=tmp_path / "sdd", state_base=tmp_path / "st",
    )
    with mock.patch.object(ra, "_call_ollama", _eco_json), \
         mock.patch.object(ra, "_call_ollama_text", _eco_text):
        result = orch.execute_full_pipeline(
            repo_url="", local_path=str(repo), doc_level="blueprint_only",
            skip_independent=True, repo_name_override="MeuApp",
        )

    assert result["repo_name"] == "MeuApp"
    bp = (orch.sdd_base / "MeuApp" / "Blueprint_Reversa_MeuApp.md").read_text(encoding="utf-8")
    titulo = bp.splitlines()[0]
    assert "MeuApp" in titulo, f"título do Blueprint deveria usar o override; achei: {titulo!r}"
    assert "deminified" not in titulo, "título NÃO deve usar o basename do dir de trabalho"
