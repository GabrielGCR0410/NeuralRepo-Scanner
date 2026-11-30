"""Testes TDD para o plumbing `repo_name_override` (Sprint 3, Peça B).

Corrige o split-brain de identidade do orquestrador: `_write_artifacts`
recomputava `repo_name = Path(repo_path).name`, ignorando a variável local já
resolvida em `execute_full_pipeline` (override > focus_slug > repo_dir.name).
Resultado: os artefatos podiam cair numa pasta diferente do `artifacts_dir`
reportado e do `_save_state`.

A correção adiciona um kwarg opcional `repo_name_override` em
`execute_full_pipeline` e em `_write_artifacts`, mais uma GUARDA de contenção
(`is_within_root`) antes do mkdir, fechando a borda do token `..`.

Estes testes chamam `_write_artifacts` DIRETAMENTE com um state sintético —
SEM rodar o pipeline, SEM Ollama, 100% determinístico.

Estilo: AAA, nomes comportamentais em PT-BR.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.reversa_orchestrator import ReversaOrchestrator


# Blueprint mínimo porém VÁLIDO (passa em `_conteudo_blueprint_valido`:
# não-vazio, não-stub, comprimento suficiente).
_BLUEPRINT_MD = (
    "# Blueprint Reversa de Teste\n\n"
    "Conteúdo sintético suficientemente longo para passar na validação de "
    "Blueprint principal do orquestrador (mais de quarenta caracteres).\n"
)


def _orch(tmp_path: Path) -> ReversaOrchestrator:
    """Instancia o orquestrador com TODAS as bases dentro de tmp_path."""
    return ReversaOrchestrator(
        workspace_dir=str(tmp_path / "ws"),
        sdd_base=str(tmp_path / "sdd"),
        state_base=str(tmp_path / "state"),
    )


def _state_minimo() -> dict:
    """State sintético com um writer mínimo válido (modo blueprint_only)."""
    return {
        "doc_level": "blueprint_only",
        "completed_phases": [],
        "artifacts": {"writer": {"blueprint_md": _BLUEPRINT_MD}},
        "phase_errors": {},
    }


def test_dado_write_artifacts_com_override_quando_grava_entao_blueprint_em_sdd_base_barra_token(
    tmp_path: Path,
):
    # Arrange — repo_path com um basename DIFERENTE do token de override.
    orch = _orch(tmp_path)
    repo_path = tmp_path / "clone_dir_qualquer"
    repo_path.mkdir()
    token = "meu_repo__cli_src"  # identidade canônica resolvida pela pipeline
    state = _state_minimo()

    # Act — chama _write_artifacts DIRETO com o override (sem pipeline/Ollama).
    orch._write_artifacts(str(repo_path), state, "https://example.com/x", repo_name_override=token)

    # Assert — o Blueprint caiu em sdd_base/<token>/, NÃO em sdd_base/clone_dir_qualquer/
    destino = orch.sdd_base / token / f"Blueprint_Reversa_{token}.md"
    assert destino.exists(), f"esperava Blueprint em {destino}"
    assert destino.read_text(encoding="utf-8").strip().startswith("# Blueprint Reversa de Teste")

    # Assert — a pasta com o basename do repo_path NÃO foi usada
    pasta_errada = orch.sdd_base / "clone_dir_qualquer"
    assert not pasta_errada.exists(), "não deveria gravar na pasta do basename do repo_path"

    # Assert — state['blueprint_ok'] sinaliza sucesso
    assert state.get("blueprint_ok") is True


def test_dado_write_artifacts_sem_override_quando_grava_entao_usa_basename_do_repo_path(
    tmp_path: Path,
):
    # Arrange — regressão: override=None deve manter o comportamento atual.
    orch = _orch(tmp_path)
    repo_path = tmp_path / "projeto_real"
    repo_path.mkdir()
    state = _state_minimo()

    # Act — sem override (default None): idêntico ao comportamento histórico.
    orch._write_artifacts(str(repo_path), state, "https://example.com/y")

    # Assert — usou Path(repo_path).name como repo_name
    destino = orch.sdd_base / "projeto_real" / "Blueprint_Reversa_projeto_real.md"
    assert destino.exists(), f"esperava Blueprint em {destino}"
    assert state.get("blueprint_ok") is True


def test_dado_override_com_token_traversal_quando_grava_entao_recusa_por_containment(
    tmp_path: Path,
):
    # Arrange — um override malicioso com '..' tentaria escapar de sdd_base.
    orch = _orch(tmp_path)
    repo_path = tmp_path / "clone_dir"
    repo_path.mkdir()
    state = _state_minimo()
    token_malicioso = ".." + "/" + "fora_da_base"

    # Act + Assert — a guarda de contenção recusa com ValueError.
    with pytest.raises(ValueError):
        orch._write_artifacts(
            str(repo_path), state, "https://example.com/z",
            repo_name_override=token_malicioso,
        )

    # Assert — nada foi gravado fora da base.
    escapado = (orch.sdd_base / token_malicioso).resolve()
    assert not (escapado / "Blueprint_Reversa_..__fora_da_base.md").exists()
