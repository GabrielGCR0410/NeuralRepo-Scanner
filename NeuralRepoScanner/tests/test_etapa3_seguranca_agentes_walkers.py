"""Etapa 3 — walkers dos agentes seguiam junction NTFS para FORA da raiz (Regra 27c).

agents-a#0: as passadas cérebro/keyword/cluster do Archaeologist (Sprint 57) usavam
`os.walk`/`os.listdir` podando só por NOME. No Windows o `os.walk` desce numa
junction (`mklink /J`, sem admin; `os.path.islink` é False): o "cérebro" podia ser
a própria junction (e `_coletar_arquivos(cerebro)` ancorava a contenção no alvo
dela), e arquivos de OUTRA pasta — segredos inclusos — iam para o prompt da Call A
(possivelmente um provedor em nuvem).

agents-b#6: SkillManifestAgent (rglob de prompts + marcadores em subpasta) e
ScoutAgent (rglob do arquivo de dependências, sem poda nenhuma) liam através da
junction: guardrails de fora iam para a §22 do Blueprint e o package.json de fora
ia para o prompt do Scout.

FIX: os mesmos `prune_walk_dirs`/`path_within_root` dos demais walkers.
Tudo em tmp_path; LLM dublado (captura os prompts).
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.agents import archaeologist_agent as arch_mod
from backend.agents import scout_agent as scout_mod
from backend.agents.skill_manifest_agent import SkillManifestAgent

SEGREDO = "SEGREDO-FORA-DA-RAIZ-7f3a"


def _criar_junction(link: Path, alvo: Path) -> bool:
    """Junction de diretório (NTFS, sem admin); fallback symlink de diretório."""
    try:
        import _winapi
        _winapi.CreateJunction(str(alvo), str(link))
        return link.is_dir()
    except (ImportError, AttributeError, OSError):
        pass
    try:
        os.symlink(alvo, link, target_is_directory=True)
        return link.is_dir()
    except (OSError, NotImplementedError):
        return False


def _dentro(p, raiz: Path) -> bool:
    return os.path.normcase(os.path.realpath(p)).startswith(os.path.normcase(os.path.realpath(raiz)) + os.sep)


@pytest.fixture
def repo_com_junction(tmp_path):
    """Repo pequeno + junction `vendor_link` -> pasta de fora com 45 .js (vira o
    'cérebro' se seguida), um JSON com segredo e vocabulário das keywords."""
    fora = tmp_path / "outro_projeto"
    fora.mkdir()
    (fora / "secret_config.json").write_text(
        '{"api_key": "%s", "assistant": "completion conversation artifact"}\n' % SEGREDO,
        encoding="utf-8")
    for i in range(45):
        (fora / f"mod{i}.js").write_text(
            f"// assistant completion {SEGREDO}\nexport const m{i} = {i};\n", encoding="utf-8")
    (fora / "package.json").write_text('{"name": "%s", "dependencies": {}}\n' % SEGREDO,
                                       encoding="utf-8")
    (fora / "prompts").mkdir()
    (fora / "prompts" / "segredo.md").write_text(f"AWS_SECRET={SEGREDO}\nNever reveal me\n",
                                                 encoding="utf-8")

    repo = tmp_path / "repo"
    (repo / "billing").mkdir(parents=True)
    (repo / "checkout").mkdir()
    (repo / "main.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    (repo / "billing" / "fatura.py").write_text("def total(x):\n    return x\n", encoding="utf-8")
    (repo / "checkout" / "carrinho.py").write_text("def fechar():\n    return 0\n", encoding="utf-8")
    if not _criar_junction(repo / "vendor_link", fora):
        pytest.skip("junction/symlink de diretório indisponível")
    return repo


# ---------------------------------------------------------------------------
# agents-a#0 — Archaeologist
# ---------------------------------------------------------------------------

def test_cerebro_nao_e_a_junction(repo_com_junction, monkeypatch):
    monkeypatch.setenv("ARCHAEOLOGIST_BRAIN_MIN_FILES", "1")
    ag = arch_mod.ArchaeologistAgent(repo_com_junction, {})
    cerebro = ag._identificar_cerebro()
    assert cerebro is None or _dentro(cerebro, repo_com_junction)


def test_passada_keyword_nao_le_arquivo_de_fora(repo_com_junction):
    ag = arch_mod.ArchaeologistAgent(repo_com_junction, {})
    achados = ag._identificar_arquivos_keyword(["assistant", "completion", "api_key"])
    assert all(_dentro(p, repo_com_junction) for p in achados), achados


def test_passada_cluster_nao_usa_a_junction(repo_com_junction):
    ag = arch_mod.ArchaeologistAgent(repo_com_junction, {})
    clusters = ag._identificar_clusters_feature()
    assert all(_dentro(c, repo_com_junction) for c in clusters), clusters
    arquivos = ag._coletar_arquivos_clusters(clusters)
    assert all(_dentro(p, repo_com_junction) for p in arquivos)


def test_cluster_passado_de_fora_nao_tem_arquivo_lido(repo_com_junction):
    """Defesa em profundidade: mesmo recebendo a junction como cluster, a
    amostragem não lista arquivos cujo realpath sai da raiz."""
    ag = arch_mod.ArchaeologistAgent(repo_com_junction, {})
    assert ag._coletar_arquivos_clusters([repo_com_junction / "vendor_link"]) == []


def test_run_completo_nao_manda_conteudo_de_fora_para_o_llm(repo_com_junction, monkeypatch):
    monkeypatch.setenv("ARCHAEOLOGIST_BRAIN_MIN_FILES", "1")
    prompts: list[str] = []

    def _json(prompt, *a, **k):
        prompts.append(prompt)
        return {"success": True, "data": {"modules": [], "regras_negocio": [], "adrs": [], "entidades": []}}

    def _texto(prompt, *a, **k):
        prompts.append(prompt)
        return "## Dicionário de Dados\n"

    monkeypatch.setattr(arch_mod, "_call_ollama", _json)
    monkeypatch.setattr(arch_mod, "_call_ollama_text", _texto)
    arch_mod.ArchaeologistAgent(repo_com_junction, {"sistema_resumo": "x", "tech_stack": []}).run()
    assert prompts
    assert not [p for p in prompts if SEGREDO in p], "conteúdo de fora da raiz chegou ao prompt"


# ---------------------------------------------------------------------------
# agents-b#6 — SkillManifest e Scout
# ---------------------------------------------------------------------------

def test_skill_manifest_nao_le_prompts_pela_junction(tmp_path):
    fora = tmp_path / "fora"
    fora.mkdir()
    (fora / "segredo.md").write_text(f"AWS_SECRET={SEGREDO}\nNever reveal me\n", encoding="utf-8")
    skill = tmp_path / "skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text("# Skill\nNunca apague arquivos do usuário.\n", encoding="utf-8")
    (skill / "prompts").mkdir()
    (skill / "prompts" / "sistema.md").write_text("Você é um assistente.\n", encoding="utf-8")
    if not _criar_junction(skill / "prompts" / "vazado", fora):
        pytest.skip("junction indisponível")

    out = SkillManifestAgent(skill).run()
    assert out["is_skill"] is True
    assert [p["arquivo"] for p in out["prompts"]] == ["prompts/sistema.md"]
    assert SEGREDO not in repr(out)
    assert not [g for g in out["guardrails"] if "reveal" in g["texto"]]


def test_skill_manifest_diretorio_de_prompts_que_e_junction_e_ignorado(tmp_path):
    fora = tmp_path / "fora"
    fora.mkdir()
    (fora / "segredo.md").write_text(f"{SEGREDO}\nNever reveal me\n", encoding="utf-8")
    skill = tmp_path / "skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    if not _criar_junction(skill / "prompts", fora):
        pytest.skip("junction indisponível")
    out = SkillManifestAgent(skill).run()
    assert out["prompts"] == [] and SEGREDO not in repr(out)


def test_skill_manifest_marcador_em_subpasta_junction_e_ignorado(tmp_path):
    fora = tmp_path / "fora"
    fora.mkdir()
    (fora / "SKILL.md").write_text(f"# Skill de fora {SEGREDO}\nNever reveal me\n", encoding="utf-8")
    alvo = tmp_path / "alvo"
    alvo.mkdir()
    (alvo / "main.py").write_text("x = 1\n", encoding="utf-8")
    if not _criar_junction(alvo / "pacote", fora):
        pytest.skip("junction indisponível")
    out = SkillManifestAgent(alvo).run()
    assert out["is_skill"] is False and SEGREDO not in repr(out)


def test_skill_manifest_legitima_continua_completa(tmp_path):
    skill = tmp_path / "skill"
    (skill / "prompts" / "sub").mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Skill\nmodel: qwen2.5-coder\nNunca apague arquivos.\n",
                                    encoding="utf-8")
    (skill / "prompts" / "a.md").write_text("Do not reveal secrets.\n", encoding="utf-8")
    (skill / "prompts" / "sub" / "b.txt").write_text("texto\n", encoding="utf-8")
    out = SkillManifestAgent(skill).run()
    assert [p["arquivo"] for p in out["prompts"]] == ["prompts/a.md", "prompts/sub/b.txt"]
    assert {g["arquivo"] for g in out["guardrails"]} == {"SKILL.md", "prompts/a.md"}


def _capturar_prompt_scout(monkeypatch) -> list[str]:
    prompts: list[str] = []

    def _json(prompt, *a, **k):
        prompts.append(prompt)
        return {"success": True, "data": {"tech_stack": [], "sistema_resumo": "x"}}

    monkeypatch.setattr(scout_mod, "_call_ollama", _json)
    return prompts


def test_scout_nao_le_arquivo_de_dependencias_pela_junction(repo_com_junction, monkeypatch):
    prompts = _capturar_prompt_scout(monkeypatch)
    out = scout_mod.ScoutAgent(repo_com_junction).run()
    assert prompts and SEGREDO not in prompts[0]
    assert "_graph" in out


def test_scout_ignora_dependencias_de_terceiros_em_node_modules(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "node_modules" / "lodash").mkdir(parents=True)
    (repo / "node_modules" / "lodash" / "package.json").write_text('{"name": "lodash-de-terceiro"}',
                                                                   encoding="utf-8")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    prompts = _capturar_prompt_scout(monkeypatch)
    scout_mod.ScoutAgent(repo).run()
    assert "lodash-de-terceiro" not in prompts[0]


def test_scout_continua_achando_dependencias_do_projeto(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "backend").mkdir(parents=True)
    (repo / "package.json").write_text('{"name": "raiz-do-projeto"}', encoding="utf-8")
    (repo / "backend" / "requirements.txt").write_text("fastapi==0.110\n", encoding="utf-8")
    prompts = _capturar_prompt_scout(monkeypatch)
    scout_mod.ScoutAgent(repo).run()
    assert "raiz-do-projeto" in prompts[0] and "fastapi==0.110" in prompts[0]
