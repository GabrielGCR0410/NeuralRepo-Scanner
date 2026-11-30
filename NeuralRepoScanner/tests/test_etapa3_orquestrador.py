"""Etapa 3 (agente orquestrador) — achados de severidade MÉDIA (TDD, RED→GREEN).

Todos em `backend/reversa_orchestrator.py` (+ o shim `backend/reversa_agents.py`):

* app-core#20 / reversa-orch#7 — `_safe_repo_name` usava `.replace(".git", "")` e
  removia '.git' em QUALQUER posição: `octocat.github.io` virava `octocathub.io`, e a
  UI (que usa `repo.nome`) não achava os artefatos. Só o SUFIXO '.git' sai agora; as
  pastas LEGADAS criadas com o nome antigo continuam resolvendo para elas mesmas.
* reversa-orch#4 — a resposta do usuário no clarifications.json prevalece sobre a
  cópia em cache no state (uma correção não volta mais à resposta antiga).
* reversa-orch#8 — manifest.source.original_path também no nível 'completo' (re-scan
  do mesmo app Electron não duplica a pasta).
* reversa-orch#6 — identidade LOCAL no charset que o router aceita ('Meu Projeto' →
  'Meu_Projeto'), com as pastas legadas de nome cru ainda resolvendo.
* reversa-orch#11 — falha ao gravar o checkpoint não aborta as fases; um erro que
  interrompe a corrida vai no resultado ('error') e não vira 'Sucesso'.
* reversa-orch#2 — focus_path inválido não regrava a análise completa existente.
* reversa-orch#13 — blueprint_ok não é herdado do checkpoint quando a gravação falha.
* reversa-orch#12 — fase cujas chamadas ao LLM falharam TODAS não é dada por
  concluída: status 'Parcial' e re-execução quando o LLM volta.
* reversa-orch#15 — export_diagrams acha o mmdc.cmd instalado pelo npm (Windows).
* reversa-orch#9 — rename reescreve só os tokens de identidade (caminhos, URL da fonte
  e prosa intactos; manifest íntegro).
* reversa-orch#10 / xcut-contracts#10 — a identidade renomeada vale nas corridas
  seguintes da mesma fonte (inclusive a RE disparada pelo accept_update).

Herméticos: LLM substituído pelo eco determinístico da Etapa 2, "clone" feito por um
provider falso que roda `git clone` de um upstream LOCAL e orquestrador com
`workspace_dir`/`sdd_base`/`state_base` em `tmp_path`.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import backend.reversa_orchestrator as ro
from backend.reversa_orchestrator import _safe_repo_name
from tests.test_etapa2_orquestrador import (
    LOJA,
    EcoLLM,
    clone_local,  # noqa: F401 — fixture reexportada para este módulo
    novo_orquestrador,
    precisa_git,
    repo_git,
)


def _pasta(orch, nome: str, *, manifest_url: str | None = None) -> Path:
    """Pasta de artefatos mínima (formato das pastas reais), com evidência de dono
    opcional no manifest.json."""
    d = orch.sdd_base / nome
    d.mkdir(parents=True, exist_ok=True)
    manifest = {"generated_at": "2026-05-09T06:13:00", "files": {}}
    if manifest_url:
        manifest["source"] = {"commit_hash": None, "source_digest": "x", "source_url": manifest_url}
    (d / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return d


def _checkpoint(orch, nome: str, **campos) -> Path:
    orch.state_base.mkdir(parents=True, exist_ok=True)
    f = orch.state_base / f"{nome}.json"
    f.write_text(json.dumps({"repo_name": nome, "completed_phases": [], **campos}), encoding="utf-8")
    return f


# =====================================================================
# app-core#20 / reversa-orch#7 — '.git' só como SUFIXO
# =====================================================================

URL_PAGES = "https://github.com/octocat/octocat.github.io"


def test_safe_repo_name_remove_so_o_sufixo_git():
    assert _safe_repo_name("https://github.com/flash-moe/flash-moe.github.io") == "flash-moe.github.io"
    assert _safe_repo_name(URL_PAGES) == "octocat.github.io"
    assert _safe_repo_name("https://github.com/o/my.gitops-tool") == "my.gitops-tool"
    assert _safe_repo_name("https://github.com/x/my.gitops") == "my.gitops"
    # sufixo '.git' (com e sem barra final) continua saindo — inclusive depois de '.github.io'
    assert _safe_repo_name("https://github.com/foo/bar.github.io.git") == "bar.github.io"
    assert _safe_repo_name("https://github.com/foo/bar.github.io.git/") == "bar.github.io"
    assert _safe_repo_name("https://github.com/acme/paperclip.git") == "paperclip"
    assert _safe_repo_name("git@gitlab.com:acme/repo.git") == "repo"
    assert _safe_repo_name("repo.git") == "repo"


def test_resolver_identidade_de_repo_github_pages_usa_o_nome_real(tmp_path):
    orch = novo_orquestrador(tmp_path)
    assert orch.resolver_identidade(URL_PAGES) == "octocat.github.io"
    assert orch.resolver_identidade(URL_PAGES + ".git") == "octocat.github.io"


@precisa_git
def test_pipeline_de_repo_github_pages_grava_na_pasta_do_nome_real(tmp_path, clone_local):
    """A pasta de artefatos/Blueprint seguem `repo.nome` ('octocat.github.io'), que é
    o que a UI usa para PDF, prompt sintético e clarify."""
    clone_local[URL_PAGES] = tmp_path / "up" / "octocat" / "octocat.github.io"
    repo_git(clone_local[URL_PAGES], LOJA)
    orch = novo_orquestrador(tmp_path)

    with EcoLLM().ativo():
        r = orch.execute_full_pipeline(URL_PAGES, doc_level="blueprint_only")

    assert r["repo_name"] == "octocat.github.io"
    assert (orch.sdd_base / "octocat.github.io" / "Blueprint_Reversa_octocat.github.io.md").exists()
    assert not (orch.sdd_base / "octocathub.io").exists()
    assert [alvo.name for _u, alvo in clone_local["_provider"].clones] == ["octocat.github.io"]


def test_pasta_legada_com_nome_antigo_continua_resolvendo(tmp_path):
    """Compatibilidade: uma análise feita ANTES da correção vive em `octocathub.io`
    (com checkpoint). A mesma fonte continua caindo nela — nada fica órfão."""
    orch = novo_orquestrador(tmp_path)
    _pasta(orch, "octocathub.io", manifest_url=URL_PAGES)
    _checkpoint(orch, "octocathub.io", source_url=URL_PAGES)
    assert orch.resolver_identidade(URL_PAGES) == "octocathub.io"
    # pasta legada SEM evidência de dono também continua sendo desta fonte (antes da
    # correção ela era resolvida exatamente para este nome)
    orch2 = novo_orquestrador(tmp_path / "b")
    _pasta(orch2, "octocathub.io")
    assert orch2.resolver_identidade(URL_PAGES) == "octocathub.io"


def test_pasta_legada_de_outra_fonte_nao_e_herdada(tmp_path):
    orch = novo_orquestrador(tmp_path)
    _pasta(orch, "octocathub.io", manifest_url="https://github.com/outro/octocathub.io")
    assert orch.resolver_identidade(URL_PAGES) == "octocat.github.io"


def test_pasta_com_nome_correto_tem_precedencia_sobre_a_legada(tmp_path):
    orch = novo_orquestrador(tmp_path)
    _pasta(orch, "octocathub.io", manifest_url=URL_PAGES)
    _pasta(orch, "octocat.github.io", manifest_url=URL_PAGES)
    assert orch.resolver_identidade(URL_PAGES) == "octocat.github.io"


def _safe_repo_name_com_o_bug(repo_url_or_path: str) -> str:
    """O `_safe_repo_name` de ANTES da correção (removia '.git' em qualquer posição)."""
    cleaned = repo_url_or_path.rstrip("/").replace("\\", "/")
    return cleaned.split("/")[-1].replace(".git", "") or "repo_sem_nome"


@precisa_git
def test_reanalise_de_pasta_legada_retoma_o_checkpoint_antigo(tmp_path, clone_local):
    """Ponta a ponta: o checkpoint gravado sob o nome antigo é retomado (sem fases
    re-executadas nem pasta duplicada)."""
    clone_local[URL_PAGES] = tmp_path / "up" / "octocat" / "octocat.github.io"
    repo_git(clone_local[URL_PAGES], LOJA)
    orch = novo_orquestrador(tmp_path)
    eco = EcoLLM()

    with eco.ativo():
        # simula a corrida ANTIGA: o nome era derivado com o bug
        with mock.patch.object(ro, "_safe_repo_name", _safe_repo_name_com_o_bug):
            r1 = orch.execute_full_pipeline(URL_PAGES, doc_level="blueprint_only")
        assert r1["repo_name"] == "octocathub.io"
        eco.chamadas = 0
        r2 = orch.execute_full_pipeline(URL_PAGES, doc_level="blueprint_only")

    assert r2["repo_name"] == "octocathub.io"
    assert eco.chamadas == 0, "o checkpoint legado não foi retomado"
    assert sorted(p.name for p in orch.sdd_base.iterdir() if p.is_dir()) == ["octocathub.io"]


# =====================================================================
# reversa-orch#4 — a resposta do USUÁRIO (clarifications.json) prevalece
# =====================================================================

def _projeto_local(raiz: Path, arquivos: dict[str, str] = LOJA) -> Path:
    for rel, conteudo in arquivos.items():
        p = raiz / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(conteudo, encoding="utf-8")
    return raiz


def _respostas(orch, repo_name: str) -> dict:
    data = json.loads((orch.sdd_base / repo_name / "clarifications.json").read_text(encoding="utf-8"))
    return {c["id"]: c.get("answer", "") for c in data["clarifications"]}


def test_merge_de_clarifications_prefere_a_resposta_do_arquivo(tmp_path):
    """Unitário: o item em cache no state tem a resposta ANTIGA; o arquivo (do
    usuário) tem a correção. A correção vence — no disco e no state em memória."""
    orch = novo_orquestrador(tmp_path)
    repo = _projeto_local(tmp_path / "loja")
    sdd = orch.sdd_base / "loja"
    sdd.mkdir(parents=True)
    (sdd / "clarifications.json").write_text(json.dumps({"clarifications": [
        {"id": "rbac_ausente", "answer": "Resposta B (corrigida)", "answered_at": "2026-09-26T10:00:00+00:00"},
        {"id": "dominio_raso", "answer": "", "answered_at": None},
    ]}), encoding="utf-8")
    state = {"doc_level": "blueprint_only", "artifacts": {"clarify": {"clarifications": [
        {"id": "rbac_ausente", "question": "Q?", "answer": "Resposta A", "answered_at": "2026-09-25T10:00:00+00:00"},
        {"id": "dominio_raso", "question": "Q2?", "answer": "", "answered_at": None},
    ]}}}

    orch._write_artifacts(str(repo), state, str(repo), repo_name_override="loja")

    assert _respostas(orch, "loja") == {"rbac_ausente": "Resposta B (corrigida)", "dominio_raso": ""}
    item = state["artifacts"]["clarify"]["clarifications"][0]
    assert item["answer"] == "Resposta B (corrigida)"
    assert item["answered_at"] == "2026-09-26T10:00:00+00:00"


def test_resposta_corrigida_sobrevive_a_reexecucao_do_pipeline(tmp_path):
    """Ponta a ponta (probe p04_clarify): responde A, re-executa, corrige para B pelo
    endpoint e re-executa de novo — B não pode voltar a ser A."""
    repo = _projeto_local(tmp_path / "loja")
    orch = novo_orquestrador(tmp_path / "orch")

    with EcoLLM().ativo():
        r1 = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="completo")
        nome = r1["repo_name"]
        assert "rbac_ausente" in _respostas(orch, nome)
        orch.apply_clarifications(nome, {"rbac_ausente": "Resposta A"})
        orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="completo")
        assert _respostas(orch, nome)["rbac_ausente"] == "Resposta A"
        orch.apply_clarifications(nome, {"rbac_ausente": "Resposta B (corrigida)"})
        orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="completo")

    assert _respostas(orch, nome)["rbac_ausente"] == "Resposta B (corrigida)"
    st = json.loads((orch.state_base / f"{nome}.json").read_text(encoding="utf-8"))
    cache = {c["id"]: c["answer"] for c in st["artifacts"]["clarify"]["clarifications"]}
    assert cache["rbac_ausente"] == "Resposta B (corrigida)"


# =====================================================================
# reversa-orch#8 — manifest.source.original_path também fora do blueprint_only
# =====================================================================

def _app_electron_desempacotado(container: Path, produto: str = "Claude") -> Path:
    """Layout de app Electron INSTALADO com a fonte desempacotada (resources/app)."""
    app = container / "resources" / "app"
    app.mkdir(parents=True)
    (app / "package.json").write_text(
        json.dumps({"productName": produto, "name": produto.lower(), "main": "main.js"}), encoding="utf-8")
    (app / "main.js").write_text(
        "class UsuarioLoja {\n  constructor(nome) { this.nome = nome; }\n}\nmodule.exports = UsuarioLoja;\n",
        encoding="utf-8")
    (container / f"{produto}.exe").write_bytes(b"MZ\x00\x00launcher")
    return app


def _original_path(orch, nome: str):
    manifest = json.loads((orch.sdd_base / nome / "manifest.json").read_text(encoding="utf-8"))
    return manifest["source"]["original_path"]


def test_manifest_do_nivel_completo_registra_original_path(tmp_path):
    from backend.unpackers.router import _resolve_friendly_token

    container = tmp_path / "Apps" / "Claude_1.0"
    app = _app_electron_desempacotado(container)
    orch = novo_orquestrador(tmp_path / "orch")

    with EcoLLM().ativo():
        r = orch.execute_full_pipeline(repo_url=str(container), local_path=str(app),
                                       repo_name_override="Claude", original_path=str(container),
                                       doc_level="completo")

    assert r["repo_name"] == "Claude"
    assert _original_path(orch, "Claude") == str(container)
    # re-scan da MESMA fonte reusa a pasta (Sprint 50) em vez de criar `Claude_<hash>`
    assert _resolve_friendly_token(str(container), orch, package_name="Claude") == "Claude"


def test_manifest_do_nivel_completo_sem_original_path_usa_o_repo_path(tmp_path):
    """Mesmo contrato do ramo blueprint_only: `original_path or repo_path`."""
    repo = _projeto_local(tmp_path / "loja")
    orch = novo_orquestrador(tmp_path / "orch")

    with EcoLLM().ativo():
        r = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="completo")

    assert _original_path(orch, r["repo_name"]) == str(repo.resolve())


def test_rescan_de_app_electron_no_nivel_completo_nao_duplica_a_pasta(tmp_path):
    """Ponta a ponta pelo roteador real (o que a UI dispara: scan_local com doc_level
    'completo'): o 2º scan do mesmo app reusa a pasta `Claude`."""
    from backend.local_surveyor import survey_local_directory
    from backend.unpackers.router import route_local_target

    container = tmp_path / "Apps" / "Claude_1.0"
    _app_electron_desempacotado(container)
    orch = novo_orquestrador(tmp_path / "orch")

    with EcoLLM().ativo():
        r1, t1 = route_local_target(str(container), survey_local_directory(str(container)), orch,
                                    "completo", None)
        r2, t2 = route_local_target(str(container), survey_local_directory(str(container)), orch,
                                    "completo", None)

    assert r1.get("program_kind") == "electron", r1
    assert t1 == t2 == "Claude"
    assert sorted(p.name for p in orch.sdd_base.iterdir() if p.is_dir()) == ["Claude"]


# =====================================================================
# reversa-orch#6 — identidade LOCAL no charset que o router aceita
# =====================================================================

_RE_ROUTER = r"[A-Za-z0-9._-]{1,200}"  # routers/reversa._validate_repo_name_safe


def _cliente_com(orch, monkeypatch):
    from fastapi.testclient import TestClient
    import backend.app as app_module
    monkeypatch.setattr(ro, "get_default_orchestrator", lambda: orch)
    return TestClient(app_module.app)


def test_nome_local_seguro_saneia_so_o_que_o_router_recusa():
    import re
    from backend.reversa_orchestrator import _nome_local_seguro
    assert _nome_local_seguro("Meu Projeto") == "Meu_Projeto"
    assert _nome_local_seguro("Ação") == "Acao"
    assert _nome_local_seguro("NeuralRepo Scanner (Academico)") == "NeuralRepo_Scanner_Academico"
    assert _nome_local_seguro("a..b") == "a.b"
    # nomes que o router já aceita saem byte-idênticos (pastas legadas)
    for valido in ("loja", "Verificador_de_Repositorios", "my.app-1_x", "widgets__bob"):
        assert _nome_local_seguro(valido) == valido
    for estranho in ("项目", "   ", "...", "a" * 300, "x/../y"):
        nome = _nome_local_seguro(estranho)
        assert re.fullmatch(_RE_ROUTER, nome) and ".." not in nome, (estranho, nome)


def test_analise_local_de_pasta_com_espaco_e_acento_e_acessivel_pelo_router(tmp_path, monkeypatch):
    import re
    orch = novo_orquestrador(tmp_path / "orch")
    r_espaco = r_acento = None
    with EcoLLM().ativo():
        repo = _projeto_local(tmp_path / "Meu Projeto")
        r_espaco = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only")
        repo2 = _projeto_local(tmp_path / "Ação")
        r_acento = orch.execute_full_pipeline(str(repo2), local_path=str(repo2), doc_level="blueprint_only")

    assert r_espaco["repo_name"] == "Meu_Projeto"
    assert r_acento["repo_name"] == "Acao"
    cliente = _cliente_com(orch, monkeypatch)
    for r in (r_espaco, r_acento):
        nome = r["repo_name"]
        assert re.fullmatch(_RE_ROUTER, nome)
        assert Path(r["artifacts_dir"]).name == nome
        assert (Path(r["artifacts_dir"]) / f"Blueprint_Reversa_{nome}.md").exists()
        for rota in (f"/api/reversa/artifacts/{nome}", f"/api/reversa/status/{nome}",
                     f"/api/reversa/clarify/{nome}"):
            resp = cliente.get(rota)
            assert resp.status_code == 200, (rota, resp.text)


def test_analise_local_com_focus_em_pasta_com_espaco(tmp_path):
    repo = _projeto_local(tmp_path / "Meu Projeto")
    orch = novo_orquestrador(tmp_path / "orch")
    with EcoLLM().ativo():
        r = orch.execute_full_pipeline(str(repo), local_path=str(repo), focus_path="app",
                                       doc_level="blueprint_only")
    assert r["repo_name"] == "Meu_Projeto__app"


def test_analise_local_de_pasta_valida_mantem_o_nome_legado(tmp_path):
    repo = _projeto_local(tmp_path / "loja-2.0_v1")
    orch = novo_orquestrador(tmp_path / "orch")
    with EcoLLM().ativo():
        r = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only")
    assert r["repo_name"] == "loja-2.0_v1"


def test_pasta_local_legada_com_espaco_continua_resolvendo(tmp_path):
    """Compatibilidade: uma análise local ANTERIOR gravada como `Meu Projeto` (com
    checkpoint) continua sendo a identidade da MESMA pasta — sem duplicar nem
    re-analisar. Uma pasta homônima de OUTRA fonte não é herdada."""
    repo = _projeto_local(tmp_path / "src" / "Meu Projeto")
    orch = novo_orquestrador(tmp_path / "orch")
    eco = EcoLLM()
    with eco.ativo():
        with mock.patch.object(ro, "_nome_local_seguro", lambda nome: nome):
            r1 = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only")
        assert r1["repo_name"] == "Meu Projeto"
        eco.chamadas = 0
        r2 = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only")
        assert r2["repo_name"] == "Meu Projeto"
        assert eco.chamadas == 0

        outra = _projeto_local(tmp_path / "outra" / "Meu Projeto")
        r3 = orch.execute_full_pipeline(str(outra), local_path=str(outra), doc_level="blueprint_only")
    assert r3["repo_name"] == "Meu_Projeto"


# =====================================================================
# reversa-orch#11 — falha ao gravar o checkpoint não aborta as fases
# =====================================================================

_FASES_PRINCIPAIS = ("scout", "archaeologist", "detective", "writer", "reviewer", "reconstructor")


def _save_state_falhando(orch, *, a_partir_de: int, ate: int | None = None) -> dict:
    """Faz `_save_state` levantar PermissionError (lock do antivírus/OneDrive no
    state.json) da chamada `a_partir_de` até `ate` (inclusive; None = sempre)."""
    original = orch._save_state
    cont = {"n": 0, "falhas": 0}

    def _save(nome, state):
        cont["n"] += 1
        if cont["n"] >= a_partir_de and (ate is None or cont["n"] <= ate):
            cont["falhas"] += 1
            raise PermissionError("[WinError 32] O arquivo já está sendo usado por outro processo")
        return original(nome, state)

    orch._save_state = _save
    return cont


def test_falha_transitoria_ao_gravar_o_checkpoint_nao_aborta_as_fases(tmp_path):
    """Probe p14: a 3ª gravação do checkpoint (fim do Archaeologist) falha uma vez.
    Antes: clone_error → todas as fases seguintes puladas → 'Falha' sem mensagem."""
    repo = _projeto_local(tmp_path / "loja")
    orch = novo_orquestrador(tmp_path / "orch")
    cont = _save_state_falhando(orch, a_partir_de=3, ate=3)

    with EcoLLM().ativo():
        r = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only")

    assert cont["falhas"] == 1
    assert r["status"] in ("Sucesso", "Parcial") and r["blueprint_ok"], r
    for fase in _FASES_PRINCIPAIS:
        assert fase in r["completed_phases"], (fase, r["completed_phases"])
    # o checkpoint seguinte (gravado com sucesso) já cobre a fase cujo save falhou
    st = json.loads((orch.state_base / f"{r['repo_name']}.json").read_text(encoding="utf-8"))
    assert "archaeologist" in st["completed_phases"] and "writer" in st["completed_phases"]


def test_checkpoint_indisponivel_a_corrida_toda_ainda_conclui(tmp_path):
    """state.json travado do 3º save em diante (inclui o save do batch paralelo e o
    final): o pipeline conclui e grava os artefatos; só o checkpoint se perde."""
    repo = _projeto_local(tmp_path / "loja")
    orch = novo_orquestrador(tmp_path / "orch")
    _save_state_falhando(orch, a_partir_de=3)

    with EcoLLM().ativo():
        r = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only")

    assert r["status"] in ("Sucesso", "Parcial") and r["blueprint_ok"], r
    for fase in _FASES_PRINCIPAIS + ("extract_soul", "clarify", "tracer", "chronicler"):
        assert fase in r["completed_phases"], (fase, r["completed_phases"])
    assert (Path(r["artifacts_dir"]) / f"Blueprint_Reversa_{r['repo_name']}.md").exists()


def test_erro_que_aborta_o_pipeline_no_meio_vai_para_o_resultado(tmp_path):
    """Um erro fora das fases que interrompe a corrida (aqui: o callback de progresso
    do runner quebra ao anunciar a Fase 6/7) não pode sumir: o resultado traz 'error'
    e não é 'Sucesso' (Reviewer, Reconstructor e independentes nunca rodaram)."""
    repo = _projeto_local(tmp_path / "loja")
    orch = novo_orquestrador(tmp_path / "orch")

    def _progresso(msg: str) -> None:
        if msg.startswith("Fase 6/7"):
            raise RuntimeError("falha ao atualizar a task (banco travado)")

    with EcoLLM().ativo():
        r = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only",
                                       on_progress=_progresso)

    assert "writer" in r["completed_phases"] and "reviewer" not in r["completed_phases"]
    assert r["status"] != "Sucesso", r["status"]
    assert "banco travado" in (r.get("error") or ""), r.get("error")


# =====================================================================
# reversa-orch#2 — focus_path inválido não sobrescreve a análise existente
# =====================================================================

import pytest  # noqa: E402


def _foto(pasta: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(pasta.iterdir()) if p.is_file()}


@pytest.mark.parametrize("doc_level", ["completo", "blueprint_only"])
@pytest.mark.parametrize("foco", ["nao_existe/", "../fora", "app/../../fora"])
def test_focus_path_invalido_nao_toca_a_analise_completa(tmp_path, doc_level, foco):
    """Probe p05: com a análise completa de 'loja' em disco, um focus_path inválido
    devolve 'Erro' SEM regravar as ~20 docs com um state vazio ('[None](None)')."""
    repo = _projeto_local(tmp_path / "loja")
    (tmp_path / "fora").mkdir()
    orch = novo_orquestrador(tmp_path / "orch")
    with EcoLLM().ativo():
        r1 = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level=doc_level)
    pasta = Path(r1["artifacts_dir"])
    antes = _foto(pasta)
    ckpt = orch.state_base / f"{r1['repo_name']}.json"
    ckpt_antes = ckpt.read_bytes()
    assert len(antes) >= 3

    with EcoLLM().ativo():
        r = orch.execute_full_pipeline(str(repo), local_path=str(repo), focus_path=foco,
                                       doc_level=doc_level)

    assert r["status"] == "Erro" and "focus_path" in r["error"], r
    assert _foto(pasta) == antes, "a corrida com focus inválido regravou a análise completa"
    assert ckpt.read_bytes() == ckpt_antes
    assert sorted(p.name for p in orch.sdd_base.iterdir()) == [r1["repo_name"]]


# =====================================================================
# reversa-orch#13 — blueprint_ok não vem do checkpoint quando a gravação falha
# =====================================================================

def _blueprint_sem_espaco(monkeypatch) -> dict:
    """Toda gravação de `Blueprint_Reversa_*.md` levanta ENOSPC (disco cheio / arquivo
    travado por outro processo); o resto grava normalmente."""
    import errno
    original = Path.write_text
    cont = {"falhas": 0}

    def _write_text(self, *args, **kwargs):
        if self.name.startswith("Blueprint_Reversa_"):
            cont["falhas"] += 1
            raise OSError(errno.ENOSPC, "No space left on device", str(self))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", _write_text)
    return cont


def test_retomada_sem_conseguir_gravar_o_blueprint_nao_e_sucesso(tmp_path, monkeypatch):
    """Probe p17 (b): pasta de artefatos apagada (checkpoint mantido) e ENOSPC no
    Blueprint. Antes: 'Sucesso' + blueprint_ok True (valor da corrida ANTERIOR) com
    zero arquivos em disco."""
    import shutil
    repo = _projeto_local(tmp_path / "loja")
    orch = novo_orquestrador(tmp_path / "orch")
    with EcoLLM().ativo():
        r1 = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only")
    assert r1["status"] == "Sucesso" and r1["blueprint_ok"] is True
    shutil.rmtree(r1["artifacts_dir"])
    cont = _blueprint_sem_espaco(monkeypatch)

    with EcoLLM().ativo():
        r2 = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only")

    assert cont["falhas"] >= 1
    assert not (Path(r2["artifacts_dir"]) / f"Blueprint_Reversa_{r2['repo_name']}.md").exists()
    assert r2["blueprint_ok"] is False
    assert r2["status"] == "Falha"
    assert "No space left on device" in (r2.get("error") or ""), r2.get("error")


def test_writer_reexecutado_sem_conseguir_gravar_o_blueprint_nao_e_sucesso(tmp_path, monkeypatch):
    """Probe p17 (a): o Writer RE-EXECUTA (ficou pendente no checkpoint, que ainda
    guarda blueprint_ok=True da corrida anterior) com conteúdo novo e mais longo, mas
    o Blueprint não pode ser gravado. O disco segue com o Blueprint antigo — o status
    não pode dizer que o novo foi gravado (o runner persistiria no banco um sdd_md
    que não está em disco)."""
    repo = _projeto_local(tmp_path / "loja")
    orch = novo_orquestrador(tmp_path / "orch")
    with EcoLLM("V1").ativo():
        r1 = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only")
    bp = Path(r1["artifacts_dir"]) / f"Blueprint_Reversa_{r1['repo_name']}.md"
    antes = bp.read_bytes()
    ckpt = orch.state_base / f"{r1['repo_name']}.json"
    st = json.loads(ckpt.read_text(encoding="utf-8"))
    assert st["blueprint_ok"] is True
    st["completed_phases"].remove("writer")  # o Writer volta a rodar nesta corrida
    ckpt.write_text(json.dumps(st), encoding="utf-8")
    _blueprint_sem_espaco(monkeypatch)

    with EcoLLM("V2", repeticoes=6).ativo():
        r2 = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only")

    assert "writer" in r2["completed_phases"] and "Secao V2" in r2["sdd_md"]
    assert bp.read_bytes() == antes
    assert r2["blueprint_ok"] is False
    assert r2["status"] not in ("Sucesso", "Parcial")
    # o checkpoint também não guarda o blueprint_ok obsoleto
    assert json.loads(ckpt.read_text(encoding="utf-8")).get("blueprint_ok") is False


# =====================================================================
# reversa-orch#12 — LLM fora do ar não vira 'Sucesso' nem checkpoint "concluído"
# =====================================================================

def _provedores_llm(monkeypatch, responder) -> dict:
    """Liga a cadeia REAL de LLM dos agentes (`agents._helpers` → shim
    `backend.reversa_agents` → `llm_analyzer._call_ollama[_text]`) sobre um
    `_call_llm_with_fallback` falso: `responder(prompt, mode)` devolve o envelope da
    cadeia de providers. Sem os 3s+6s de espera entre retentativas do `_call_ollama`."""
    import time
    import types
    import backend.llm_analyzer as la

    cont = {"chamadas": 0}

    def _cadeia(prompt, model=None, num_predict=1536, mode="json", **kwargs):
        cont["chamadas"] += 1
        return responder(prompt, mode)

    relogio = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("_")})
    relogio.sleep = lambda s: None
    monkeypatch.setattr(la, "_call_llm_with_fallback", _cadeia)
    monkeypatch.setattr(la, "time", relogio)
    return cont


def _todos_fora_do_ar(prompt, mode):
    return {"success": False, "error": "all providers down", "providers_tried": []}


def _eco_como_provedor(eco: EcoLLM):
    def _responder(prompt, mode):
        if mode == "json":
            return {**eco.call_json(prompt), "provider": "eco", "model": "eco"}
        return {"success": True, "text": eco.call_text(prompt), "provider": "eco", "model": "eco"}
    return _responder


_FASES_COM_LLM = ("scout", "archaeologist", "detective", "extract_soul", "architect", "writer", "reviewer")
_FASES_SEM_LLM = ("clarify", "tracer", "chronicler", "skill_manifest")


def test_llm_fora_do_ar_nao_e_sucesso_e_as_fases_ficam_pendentes(tmp_path, monkeypatch):
    """Probe p06/v12: com 100% das chamadas ao LLM falhando, o pipeline dizia
    'Sucesso' (Blueprint quase todo LACUNA) e checkpointava tudo como concluído."""
    repo = _projeto_local(tmp_path / "loja")
    orch = novo_orquestrador(tmp_path / "orch")
    cont = _provedores_llm(monkeypatch, _todos_fora_do_ar)

    r = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only")

    assert cont["chamadas"] > 0
    assert r["status"] == "Parcial", (r["status"], r["phase_errors"])
    for fase in _FASES_COM_LLM:
        assert fase not in r["completed_phases"], fase
        assert "LLM" in r["phase_errors"].get(fase, ""), (fase, r["phase_errors"])
    for fase in _FASES_SEM_LLM:
        assert fase in r["completed_phases"], fase
        assert fase not in r["phase_errors"]
    st = json.loads((orch.state_base / f"{r['repo_name']}.json").read_text(encoding="utf-8"))
    assert "writer" not in st["completed_phases"] and "writer" in st["phase_errors"]


def test_fases_degradadas_sao_refeitas_quando_o_llm_volta(tmp_path, monkeypatch):
    """Depois da queda, a próxima corrida (LLM de volta) re-executa as fases que só
    tinham saída de fallback — antes elas eram retomadas do checkpoint para sempre."""
    repo = _projeto_local(tmp_path / "loja")
    orch = novo_orquestrador(tmp_path / "orch")
    _provedores_llm(monkeypatch, _todos_fora_do_ar)
    r1 = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only")
    assert r1["status"] == "Parcial"

    eco = EcoLLM("V2")
    cont = _provedores_llm(monkeypatch, _eco_como_provedor(eco))
    progresso: list[str] = []
    r2 = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only",
                                    on_progress=progresso.append)

    assert cont["chamadas"] > 0 and eco.chamadas > 0
    assert r2["status"] == "Sucesso", (r2["status"], r2["phase_errors"])
    assert r2["phase_errors"] == {}
    for fase in _FASES_COM_LLM:
        assert fase in r2["completed_phases"], fase
    retomadas = [m for m in progresso if "retomando do checkpoint" in m]
    assert not [m for m in retomadas if m.startswith(("Fase 1/7", "Fase 2/7", "Fase 5/7"))], retomadas
    # as fases determinísticas (concluídas na 1ª corrida) seguem retomadas do checkpoint:
    # do lote paralelo 3.6-3.9 só o ExtractSoul (LLM) volta a rodar
    lote = [m for m in progresso if "em paralelo" in m]
    assert len(lote) == 1 and "extract_soul" in lote[0], lote
    assert not any(f in lote[0] for f in ("clarify", "tracer", "chronicler")), lote
    assert any(m.startswith("Fase 4.7/7") and "retomando do checkpoint" in m for m in progresso)
    assert "Secao V2" in r2["sdd_md"]


def test_llm_saudavel_mantem_sucesso_pela_cadeia_real(tmp_path, monkeypatch):
    """Regressão zero: com o LLM respondendo (pela cadeia real, com a contagem ativa)
    o desfecho segue 'Sucesso' sem phase_errors."""
    repo = _projeto_local(tmp_path / "loja")
    orch = novo_orquestrador(tmp_path / "orch")
    _provedores_llm(monkeypatch, _eco_como_provedor(EcoLLM()))

    r = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only")

    assert r["status"] == "Sucesso", (r["status"], r["phase_errors"])
    assert r["phase_errors"] == {}


class _AgenteSemLLM:
    def __init__(self, *a, **k):
        pass

    def run(self):
        return {}


def test_fase_com_falha_parcial_do_llm_nao_e_marcada_degradada(tmp_path, monkeypatch):
    """Só a fase cujas chamadas ao LLM falharam TODAS é degradada: uma fase com
    alguma resposta útil (ou sem LLM) segue concluída."""
    import backend.reversa_agents as ra_mod
    repo = _projeto_local(tmp_path / "loja")
    orch = novo_orquestrador(tmp_path / "orch")
    respostas = iter([{"success": False, "error": "timeout"},
                      {"success": True, "text": "ok", "provider": "x", "model": "x"}])
    _provedores_llm(monkeypatch, lambda prompt, mode: next(respostas, {"success": False, "error": "down"}))

    class _Parcial(_AgenteSemLLM):
        def run(self):
            primeira = ra_mod._call_ollama_text("p1")
            segunda = ra_mod._call_ollama_text("p2")
            return {"blueprint_md": f"# Blueprint\n\n{primeira or 'LACUNA'} / {segunda}\n" + "conteudo " * 20}

    class _SoFalha(_AgenteSemLLM):
        def run(self):
            return {"resposta": ra_mod._call_ollama("p3")}

    for nome in ("ScoutAgent", "ArchaeologistAgent", "DetectiveAgent", "ExplorerAgent", "ExtractSoulAgent",
                 "ClarifyAgent", "TracerAgent", "ChroniclerAgent", "ArchitectAgent", "SecurityAuditorAgent",
                 "PrivacyAuditorAgent", "SkillManifestAgent", "VerifierAgent", "ReconstructorAgent",
                 "DataMasterAgent", "DesignSystemAgent", "VisorAgent"):
        monkeypatch.setattr(ro, nome, _AgenteSemLLM)
    monkeypatch.setattr(ro, "WriterAgent", _Parcial)
    monkeypatch.setattr(ro, "ReviewerAgent", _SoFalha)

    r = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only")

    assert "writer" in r["completed_phases"] and "writer" not in r["phase_errors"]
    assert "reviewer" in r["phase_errors"] and "reviewer" not in r["completed_phases"]
    assert "scout" in r["completed_phases"]
    assert r["status"] == "Parcial" and r["blueprint_ok"] is True


def test_contagem_do_shim_so_age_dentro_de_uma_fase(monkeypatch):
    """O shim `backend.reversa_agents` mantém o contrato das duas portas de LLM e só
    contabiliza quando há uma contagem de fase ativa (fora do pipeline: no-op)."""
    import backend.reversa_agents as ra_mod
    _provedores_llm(monkeypatch, lambda prompt, mode: (
        {"success": True, "data": {"x": 1}} if mode == "json" else {"success": False, "error": "down"}))

    assert ra_mod._call_ollama("p") == {"success": True, "data": {"x": 1}}
    assert ra_mod._call_ollama_text("p") == ""

    cont = {"chamadas": 0, "falhas": 0}
    token = ra_mod._chamadas_llm_fase.set(cont)
    try:
        ra_mod._call_ollama("p")
        ra_mod._call_ollama_text("p")
        ra_mod._call_ollama_text("p")
    finally:
        ra_mod._chamadas_llm_fase.reset(token)
    assert cont == {"chamadas": 3, "falhas": 2}


# =====================================================================
# reversa-orch#15 — export_diagrams acha o mmdc instalado pelo npm (Windows)
# =====================================================================

import os  # noqa: E402
import sys  # noqa: E402

precisa_windows = pytest.mark.skipif(sys.platform != "win32",
                                     reason="os shims .cmd do npm são específicos do Windows")


def _pasta_com_diagrama(orch, nome: str = "loja") -> Path:
    sdd = orch.sdd_base / nome
    sdd.mkdir(parents=True)
    (sdd / "c4_context.md").write_text("# C4 — Contexto\n```mermaid\ngraph TD; A-->B;\n```\n",
                                       encoding="utf-8")
    return sdd


@precisa_windows
def test_export_diagrams_executa_o_mmdc_cmd_instalado_pelo_npm(tmp_path, monkeypatch):
    """Probe p13/v15: `npm install -g @mermaid-js/mermaid-cli` instala só shims
    (mmdc sem extensão, mmdc.cmd, mmdc.ps1). `subprocess.run(["mmdc", ...])` sem shell
    só acha '.exe' no Windows → o endpoint dizia 'não está instalado'."""
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    (fakebin / "mmdc").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (fakebin / "mmdc.ps1").write_text("exit 1\n", encoding="utf-8")
    # o shim "renderiza" copiando a entrada (-i %2) para a saída (-o %4)
    (fakebin / "mmdc.cmd").write_bytes(b'@echo off\r\ncopy /y "%~2" "%~4" >nul\r\nexit /b 0\r\n')
    monkeypatch.setenv("PATH", f"{fakebin}{os.pathsep}{os.environ.get('PATH', '')}")
    orch = novo_orquestrador(tmp_path / "orch")
    _pasta_com_diagrama(orch)

    r = orch.export_diagrams("loja")

    assert r["status"] == "Sucesso", r
    assert len(r["exported"]) == 1
    saida = Path(r["exported"][0])
    assert saida.exists() and "A-->B" in saida.read_text(encoding="utf-8")


def test_export_diagrams_sem_mmdc_continua_avisando_que_nao_esta_instalado(tmp_path, monkeypatch):
    vazio = tmp_path / "sem_nada"
    vazio.mkdir()
    monkeypatch.setenv("PATH", str(vazio))
    orch = novo_orquestrador(tmp_path / "orch")
    _pasta_com_diagrama(orch)

    r = orch.export_diagrams("loja")

    assert r["status"] == "Erro" and "não está instalado" in r["error"]


def test_export_diagrams_sem_diagramas_nao_exige_o_mmdc(tmp_path, monkeypatch):
    vazio = tmp_path / "sem_nada"
    vazio.mkdir()
    monkeypatch.setenv("PATH", str(vazio))
    orch = novo_orquestrador(tmp_path / "orch")
    (orch.sdd_base / "loja").mkdir(parents=True)
    (orch.sdd_base / "loja" / "sdd.md").write_text("# SDD\nsem diagramas\n", encoding="utf-8")

    r = orch.export_diagrams("loja")

    assert r["status"] == "Parcial" and r["exported"] == [] and r["errors"] == []


# =====================================================================
# reversa-orch#9 — rename reescreve só os tokens de IDENTIDADE
# =====================================================================

import hashlib  # noqa: E402


def _manifest_divergente(pasta: Path) -> list:
    """Entradas do manifest.json cujo sha256/bytes não batem com o disco."""
    manifest = json.loads((pasta / "manifest.json").read_text(encoding="utf-8"))
    ruins = []
    for nome, meta in manifest["files"].items():
        p = pasta / nome
        if not p.exists():
            ruins.append((nome, "ausente"))
        elif (hashlib.sha256(p.read_bytes()).hexdigest() != meta["sha256"]
              or p.stat().st_size != meta["bytes"]):
            ruins.append((nome, "hash/size mismatch"))
    return ruins


def test_rename_de_pasta_app_nao_reescreve_caminhos_nem_prosa(tmp_path):
    """Probe p11/v09: pasta local 'app' (com `app/main.py`) renomeada para
    'Loja_Online'. Antes: todo 'app/main.py' virava 'Loja_Online/main.py' (arquivo
    inexistente) e o sha256 do Blueprint no manifest deixava de bater."""
    repo = _projeto_local(tmp_path / "app")
    orch = novo_orquestrador(tmp_path / "orch")
    with EcoLLM().ativo():
        r = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="completo")
    assert r["repo_name"] == "app"
    antigo = (Path(r["artifacts_dir"]) / "Blueprint_Reversa_app.md").read_text(encoding="utf-8")
    manifest_antes = json.loads((Path(r["artifacts_dir"]) / "manifest.json").read_text(encoding="utf-8"))
    assert antigo.count("app/main.py") > 0

    orch.rename_reversa_identity("app", "Loja_Online")

    pasta = orch.sdd_base / "Loja_Online"
    novo = (pasta / "Blueprint_Reversa_Loja_Online.md").read_text(encoding="utf-8")
    # identidade reescrita: título, nomenclatura e a linha "Nome" da identificação
    assert novo.splitlines()[0] == "# Blueprint Reversa — Loja_Online"
    assert "`Blueprint_Reversa_Loja_Online.md`" in novo and "Blueprint_Reversa_app" not in novo
    assert "| Nome | Loja_Online |" in novo
    # nada além da identidade muda: caminhos de arquivo, a fonte e a prosa
    assert novo.count("app/main.py") == antigo.count("app/main.py")
    assert "Loja_Online/main.py" not in novo
    assert f"| Repositorio / Localização | {repo.resolve()} |" in novo
    assert len(novo.splitlines()) == len(antigo.splitlines())
    # manifest íntegro, com a fonte preservada
    assert _manifest_divergente(pasta) == []
    manifest = json.loads((pasta / "manifest.json").read_text(encoding="utf-8"))
    assert "Blueprint_Reversa_Loja_Online.md" in manifest["files"]
    assert "Blueprint_Reversa_app.md" not in manifest["files"]
    assert manifest["source"] == manifest_antes["source"]


def test_rename_de_substring_nao_toca_palavras_que_a_contem(tmp_path):
    """'app' dentro de 'whatsapp', 'application' ou 'app.services' não é identidade."""
    orch = novo_orquestrador(tmp_path)
    pasta = orch.sdd_base / "app"
    pasta.mkdir(parents=True)
    bp = (
        "# Blueprint Reversa — app\n"
        "**Versão:** 2.1  |  **Data:** 2026-09-26  |  **Status:** Gerado pelo Reversa\n\n"
        "> Documento técnico de referência.\n"
        "> **Nomenclatura:** este arquivo se chama `Blueprint_Reversa_app.md`.\n\n"
        "---\n\n## 1. Identidade do Sistema\n\n| Campo | Valor |\n|-------|-------|\n"
        "| Nome | app |\n| Repositorio / Localização | https://github.com/acme/app |\n\n"
        "## 3. Arquitetura\n\n- integra com whatsapp via `app.services` (application layer)\n"
        "- o app sobe em `app/main.py`\n"
    )
    (pasta / "Blueprint_Reversa_app.md").write_text(bp, encoding="utf-8")
    orch._write_manifest(pasta)

    orch.rename_reversa_identity("app", "Loja")

    novo = (orch.sdd_base / "Loja" / "Blueprint_Reversa_Loja.md").read_text(encoding="utf-8")
    assert novo == (bp.replace("# Blueprint Reversa — app", "# Blueprint Reversa — Loja")
                      .replace("Blueprint_Reversa_app.md", "Blueprint_Reversa_Loja.md")
                      .replace("| Nome | app |", "| Nome | Loja |"))
    assert _manifest_divergente(orch.sdd_base / "Loja") == []


@precisa_git
def test_rename_de_repo_por_url_preserva_o_link_da_fonte(tmp_path, clone_local):
    """Probe v09 (B): 'fabric' → 'Fabric_AI' reescrevia o link da fonte no Blueprint
    para github.com/danielmiessler/Fabric_AI (link quebrado)."""
    url = "https://github.com/danielmiessler/fabric"
    clone_local[url] = tmp_path / "up" / "danielmiessler" / "fabric"
    repo_git(clone_local[url], LOJA)
    orch = novo_orquestrador(tmp_path)
    with EcoLLM().ativo():
        orch.execute_full_pipeline(url, doc_level="blueprint_only")

    orch.rename_reversa_identity("fabric", "Fabric_AI")

    pasta = orch.sdd_base / "Fabric_AI"
    novo = (pasta / "Blueprint_Reversa_Fabric_AI.md").read_text(encoding="utf-8")
    assert f"| Repositorio / Localização | {url} |" in novo
    assert "danielmiessler/Fabric_AI" not in novo
    assert novo.splitlines()[0] == "# Blueprint Reversa — Fabric_AI"
    assert _manifest_divergente(pasta) == []
    # o checkpoint movido também passa a descrever a identidade nova
    st = json.loads((orch.state_base / "Fabric_AI.json").read_text(encoding="utf-8"))
    assert st["repo_name"] == "Fabric_AI"
    assert st["artifacts"]["writer"]["blueprint_md"].splitlines()[0] == "# Blueprint Reversa — Fabric_AI"
    assert f"| Repositorio / Localização | {url} |" in st["artifacts"]["writer"]["blueprint_md"]


# =====================================================================
# reversa-orch#10 / xcut-contracts#10 — a identidade RENOMEADA vale nas corridas seguintes
# =====================================================================

URL_FABRIC = "https://github.com/danielmiessler/fabric"


def _fabric_analisado(tmp_path, clone_local, eco: EcoLLM):
    clone_local[URL_FABRIC] = tmp_path / "up" / "danielmiessler" / "fabric"
    repo_git(clone_local[URL_FABRIC], LOJA)
    orch = novo_orquestrador(tmp_path)
    with eco.ativo():
        r = orch.execute_full_pipeline(URL_FABRIC, doc_level="blueprint_only")
    assert r["repo_name"] == "fabric"
    return orch


def _pastas(orch) -> list[str]:
    return sorted(p.name for p in orch.sdd_base.iterdir() if p.is_dir())


@precisa_git
def test_corrida_por_url_depois_do_rename_usa_a_identidade_nova(tmp_path, clone_local):
    """Probe p21: depois de renomear 'fabric' → 'Fabric_AI', a re-análise da mesma URL
    recomputava 'fabric' da URL: corrida completa do zero numa pasta duplicada e a
    pasta renomeada (a que o banco/UI usam) ficava obsoleta."""
    eco = EcoLLM()
    orch = _fabric_analisado(tmp_path, clone_local, eco)
    orch.rename_reversa_identity("fabric", "Fabric_AI")

    assert orch.resolver_identidade(URL_FABRIC) == "Fabric_AI"
    eco.chamadas = 0
    with eco.ativo():
        r = orch.execute_full_pipeline(URL_FABRIC, doc_level="blueprint_only")

    assert r["repo_name"] == "Fabric_AI" and Path(r["artifacts_dir"]).name == "Fabric_AI"
    assert eco.chamadas == 0, "o checkpoint movido pelo rename não foi retomado"
    assert _pastas(orch) == ["Fabric_AI"]
    assert sorted(p.name for p in orch.state_base.glob("*.json")) == ["Fabric_AI.json"]
    pasta = orch.sdd_base / "Fabric_AI"
    bp = (pasta / "Blueprint_Reversa_Fabric_AI.md").read_text(encoding="utf-8")
    assert bp.splitlines()[0] == "# Blueprint Reversa — Fabric_AI"
    assert not list(pasta.glob("*.candidate.md"))
    # o clone também segue a identidade renomeada
    assert clone_local["_provider"].clones[-1][1].name == "Fabric_AI"


@precisa_git
def test_regenerar_depois_do_rename_regrava_a_pasta_renomeada(tmp_path, clone_local):
    """O que o accept_update(do_rename) dispara: RE completa (regenerar=True) — ela vai
    para a pasta renomeada, não para uma pasta nova com o nome da URL."""
    eco = EcoLLM("V1")
    orch = _fabric_analisado(tmp_path, clone_local, eco)
    orch.rename_reversa_identity("fabric", "Fabric_AI")

    eco.marca, eco.chamadas = "V2", 0
    with eco.ativo():
        r = orch.execute_full_pipeline(URL_FABRIC, doc_level="blueprint_only", regenerar=True)

    assert eco.chamadas > 0
    assert r["repo_name"] == "Fabric_AI" and _pastas(orch) == ["Fabric_AI"]
    bp = (orch.sdd_base / "Fabric_AI" / "Blueprint_Reversa_Fabric_AI.md").read_text(encoding="utf-8")
    assert "Secao V2" in bp and bp.splitlines()[0] == "# Blueprint Reversa — Fabric_AI"


@precisa_git
def test_rename_nao_sequestra_homonimo_de_outra_fonte(tmp_path, clone_local):
    """A renomeação é da FONTE: outro repo com o mesmo último segmento fica com o nome
    liberado ('fabric'), e o renomeado segue no seu, mesmo com 'fabric' ocupado."""
    eco = EcoLLM()
    orch = _fabric_analisado(tmp_path, clone_local, eco)
    orch.rename_reversa_identity("fabric", "Fabric_AI")
    outra = "https://github.com/outro/fabric"
    clone_local[outra] = tmp_path / "up" / "outro" / "fabric"
    repo_git(clone_local[outra], LOJA)

    with eco.ativo():
        r_outra = orch.execute_full_pipeline(outra, doc_level="blueprint_only")

    assert r_outra["repo_name"] == "fabric"
    assert orch.resolver_identidade(URL_FABRIC) == "Fabric_AI"
    assert orch.resolver_identidade(outra) == "fabric"


def test_renomear_de_volta_restaura_a_identidade_original(tmp_path):
    orch = novo_orquestrador(tmp_path)
    _pasta(orch, "fabric", manifest_url=URL_FABRIC)
    orch.rename_reversa_identity("fabric", "Fabric_AI")
    assert orch.resolver_identidade(URL_FABRIC) == "Fabric_AI"
    orch.rename_reversa_identity("Fabric_AI", "Fabric2")
    assert orch.resolver_identidade(URL_FABRIC) == "Fabric2"
    orch.rename_reversa_identity("Fabric2", "fabric")
    assert orch.resolver_identidade(URL_FABRIC) == "fabric"
    # o registro das renomeações não é confundido com um checkpoint
    assert sorted(p.name for p in orch.state_base.glob("*.json")) == []


def test_rename_de_pasta_sem_evidencia_de_dono_tambem_e_seguido(tmp_path):
    """Pasta LEGADA sem evidência de dono: antes do rename a URL caía nela; depois,
    cai na renomeada (enquanto o nome antigo estiver livre)."""
    orch = novo_orquestrador(tmp_path)
    _pasta(orch, "fabric")
    orch.rename_reversa_identity("fabric", "Fabric_AI")
    assert orch.resolver_identidade(URL_FABRIC) == "Fabric_AI"


@precisa_git
def test_accept_update_com_rename_pelos_endpoints_reais(tmp_path, monkeypatch, clone_local):
    """xcut-contracts#10, ponta a ponta: POST /accept_update {do_rename} move a pasta
    e o banco para o nome novo e a RE disparada (runner real) grava NELE — antes ia
    para a pasta antiga (duplicada), com o banco apontando artifacts_dir para ela."""
    from fastapi.testclient import TestClient
    from backend.app import app
    from tests.test_etapa2_orquestrador_http import _add_repo, _db_isolado, _linha

    db_module, sessao = _db_isolado(tmp_path, monkeypatch)
    url = "https://github.com/acme/widgets"
    clone_local[url] = tmp_path / "up" / "acme" / "widgets"
    repo_git(clone_local[url], LOJA)
    orch = novo_orquestrador(tmp_path / "orch")
    monkeypatch.setattr(ro, "_DEFAULT_ORCHESTRATOR", orch)
    rid = _add_repo(sessao, db_module, url=url, nome="widgets", fonte="github")
    cliente = TestClient(app)
    eco = EcoLLM("V1")

    with eco.ativo():
        assert cliente.post(f"/api/reversa/analyze_by_id/{rid}").status_code == 200
        repo_git(clone_local[url], {"app/pagamento.py": "class PagamentoLoja:\n    pass\n"})
        eco.marca, eco.chamadas = "V2", 0
        resp = cliente.post(f"/api/reversa/accept_update/{rid}",
                            json={"accept": True, "do_rename": True, "new_name": "widgets-acme"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["renamed_to"] == "widgets-acme"
    assert eco.chamadas > 0
    assert _pastas(orch) == ["widgets-acme"]
    linha = _linha(sessao, db_module, rid)
    assert linha.nome == "widgets-acme"
    assert Path(linha.reversa_artifacts_dir).name == "widgets-acme"
    bp = (orch.sdd_base / "widgets-acme" / "Blueprint_Reversa_widgets-acme.md").read_text(encoding="utf-8")
    assert "PagamentoLoja" in bp and "Secao V2" in bp
