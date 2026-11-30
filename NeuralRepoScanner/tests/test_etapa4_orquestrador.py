"""Etapa 4 (agente orquestrador) — achados de severidade BAIXA (TDD, RED→GREEN).

Em `backend/reversa_orchestrator.py` (+ `backend/progress_heartbeat.py`):

* reversa-orch#19 — `REVERSA_HEARTBEAT_S` era lido com `int()` cru no import ('20s'
  derrubava todo `from backend.reversa_orchestrator import ...`) e um intervalo <= 0
  virava busy loop (milhões de `on_progress`). Agora: leitura defensiva e <= 0 desliga
  o heartbeat (como o `REVERSA_PHASE_TIMEOUT_S`).
* xcut-contracts#15 — `_safe_repo_name` só remove o SUFIXO '.git' (já corrigido na
  Etapa 3, app-core#20 / reversa-orch#7; aqui só a regressão do caso relatado).
* reversa-orch#20 — `repo_name` '.' (ou 'a/..') resolvia para a PRÓPRIA base e passava
  na guarda de contenção: o uninstall apagava os arquivos da raiz de `_reversa_sdd`.
* reversa-orch#21 — plan.md marcava TODAS as fases como concluídas ([x]), mesmo numa
  corrida cancelada/parcial.
* reversa-orch#14 — depois do teto por fase, o heartbeat da fase abandonada seguia
  emitindo "<fase> em andamento — Ns" durante as fases seguintes e após o retorno.
* xcut-contracts#13 — LLM 100% fora do ar não é mais 'Sucesso' (já corrigido na Etapa
  3, reversa-orch#12; aqui a regressão no nível 'completo' do achado).
* reversa-orch#18 — uninstall deixava a pasta viva (subpastas `_work/`, `diagrams/`) e
  a entrada do Blueprint no índice trigram.
* reversa-orch#17 — `fmt` do export_diagrams entrava cru no caminho de saída do mmdc
  (`svg/../../x.svg` escrevia fora de `diagrams/`).

Herméticos: orquestrador com `workspace_dir`/`sdd_base`/`state_base` em `tmp_path`,
agentes substituídos por stubs (ou LLM pela cadeia falsa da Etapa 3), sem rede.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import backend.progress_heartbeat as hb
import backend.reversa_orchestrator as ro
from tests.test_etapa2_orquestrador import novo_orquestrador

V1 = Path(__file__).resolve().parents[1]


# =====================================================================
# reversa-orch#19 — REVERSA_HEARTBEAT_S defensivo; <= 0 desliga o heartbeat
# =====================================================================

@pytest.mark.parametrize("valor, esperado", [
    ("20", 20), ("5", 5), (" 7 ", 7), ("0.5", 0.5),
    ("0", 0), ("-3", -3),
    ("20s", 20), ("", 20), ("abc", 20), ("nan", 20), ("inf", 20),
])
def test_intervalo_do_heartbeat_e_lido_de_forma_defensiva(monkeypatch, valor, esperado):
    monkeypatch.setenv("REVERSA_HEARTBEAT_S", valor)
    assert ro._heartbeat_interval_s() == esperado


def test_heartbeat_s_nao_inteiro_nao_quebra_o_import_do_orquestrador():
    """Probe p19: com REVERSA_HEARTBEAT_S='20s' o import levantava ValueError — e todo
    endpoint que importa o orquestrador sob demanda respondia 500."""
    codigo = (
        "import hermetic_test_env; hermetic_test_env.ativar()\n"
        "import backend.reversa_orchestrator as ro\n"
        "print('INTERVALO', ro._HEARTBEAT_INTERVAL_S)\n"
    )
    env = dict(os.environ, REVERSA_HEARTBEAT_S="20s")
    r = subprocess.run([sys.executable, "-c", codigo], cwd=V1, env=env,
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stderr[-2000:]
    assert "INTERVALO 20" in r.stdout


@pytest.mark.parametrize("intervalo", [0, -1, 0.0, float("nan")])
def test_heartbeat_com_intervalo_nao_positivo_fica_desligado(intervalo):
    """Probe p19: `stop.wait(0)` volta na hora e o `_beat` chamava on_progress em laço
    apertado (~150 mil chamadas num alvo de 0,2 s). <= 0 agora = heartbeat desligado."""
    chamadas = []
    r = hb.run_with_heartbeat(lambda: (time.sleep(0.2), 42)[1], on_progress=chamadas.append,
                              label="x", interval_s=intervalo)
    assert r == 42
    assert chamadas == []


def test_heartbeat_com_intervalo_positivo_continua_emitindo():
    chamadas = []
    hb.run_with_heartbeat(lambda: time.sleep(0.25), on_progress=chamadas.append,
                          label="fase", interval_s=0.05)
    assert chamadas and all(m.startswith("fase — ") for m in chamadas)
    assert len(chamadas) < 20


# =====================================================================
# xcut-contracts#15 — '.git' só sai como SUFIXO (já corrigido na Etapa 3)
# =====================================================================

@pytest.mark.parametrize("url, nome", [
    ("https://github.com/flash-moe/flash-moe.github.io", "flash-moe.github.io"),
    ("https://github.com/a/x.gitignore-tool", "x.gitignore-tool"),
    ("https://github.com/a/b.git", "b"),
    ("https://github.com/a/b.git/", "b"),
])
def test_safe_repo_name_remove_so_o_sufixo_git_do_caso_relatado(url, nome):
    """Probe identity_db: 'flash-moe.github.io' virava 'flash-moehub.io'."""
    assert ro._safe_repo_name(url) == nome


# =====================================================================
# reversa-orch#20 — a PRÓPRIA base não é um repo ('.', 'a/..')
# =====================================================================

_TOKENS_DA_BASE = [".", "a/..", "./.", "x/../."]


@pytest.mark.parametrize("token", _TOKENS_DA_BASE)
def test_guarda_recusa_token_que_resolve_para_a_propria_base(tmp_path, token):
    """Probe p20: `is_within_root(base/'.', base)` é True (igualdade conta como
    contido), então '.' passava na guarda de contenção do orquestrador."""
    orch = novo_orquestrador(tmp_path)
    with pytest.raises(ValueError):
        orch._guard_sdd(token)
    with pytest.raises(ValueError):
        orch._guard_state(token)


def test_uninstall_de_ponto_nao_apaga_os_arquivos_da_raiz_de_artefatos(tmp_path):
    """Probe p20: DELETE /uninstall/%2E removia todo arquivo direto sob `_reversa_sdd`."""
    orch = novo_orquestrador(tmp_path)
    raiz = orch.sdd_base / "top_level_file.json"
    raiz.write_text("{}", encoding="utf-8")
    (orch.sdd_base / "loja").mkdir()
    (orch.sdd_base / "loja" / "Blueprint_Reversa_loja.md").write_text("# BP\n", encoding="utf-8")

    with pytest.raises(ValueError):
        orch.uninstall(".")

    assert raiz.exists()
    assert (orch.sdd_base / "loja" / "Blueprint_Reversa_loja.md").exists()


def test_export_diagrams_de_ponto_nao_cria_diagrams_na_raiz(tmp_path):
    orch = novo_orquestrador(tmp_path)
    (orch.sdd_base / "c4.md").write_text("```mermaid\ngraph TD; A-->B;\n```\n", encoding="utf-8")
    with pytest.raises(ValueError):
        orch.export_diagrams(".")
    assert not (orch.sdd_base / "diagrams").exists()


def test_nomes_legitimos_com_ponto_continuam_aceitos(tmp_path):
    orch = novo_orquestrador(tmp_path)
    for nome in ("meu-repo.v1", "flash-moe.github.io", ".hidden", "a.b.c"):
        assert orch._guard_sdd(nome) == nome


def test_router_ja_recusa_ponto_como_repo_name():
    """A 1ª camada (router) já recusa '.' desde a Etapa 3 (sem ponto/espaço no fim)."""
    from fastapi import HTTPException
    from backend.routers.reversa import _validate_repo_name_safe
    with pytest.raises(HTTPException) as ei:
        _validate_repo_name_safe(".")
    assert ei.value.status_code == 400


# =====================================================================
# reversa-orch#21 — plan.md reflete as fases que REALMENTE concluíram
# =====================================================================

_AGENTES = ("ScoutAgent", "ArchaeologistAgent", "DetectiveAgent", "ExplorerAgent", "ExtractSoulAgent",
            "ClarifyAgent", "TracerAgent", "ChroniclerAgent", "ArchitectAgent", "SecurityAuditorAgent",
            "PrivacyAuditorAgent", "SkillManifestAgent", "WriterAgent", "VerifierAgent", "ReviewerAgent",
            "ReconstructorAgent", "DataMasterAgent", "DesignSystemAgent", "VisorAgent")

_BLUEPRINT_STUB = "# Blueprint Reversa\n\n" + "conteudo gerado pelo stub. " * 20 + "\n"


def _stub_agentes(monkeypatch, execucoes: list | None = None, especiais: dict | None = None):
    """Troca TODOS os agentes do pipeline por stubs instantâneos (sem LLM). O Writer
    devolve um Blueprint válido; `especiais` sobrescreve o `run` de um agente."""
    especiais = especiais or {}
    execucoes = execucoes if execucoes is not None else []

    def _fabrica(nome):
        class _Stub:
            def __init__(self, *a, **k):
                pass

            def run(self):
                execucoes.append(nome)
                if nome in especiais:
                    return especiais[nome]()
                if nome == "WriterAgent":
                    return {"blueprint_md": _BLUEPRINT_STUB, "sdd_md": _BLUEPRINT_STUB}
                return {}
        _Stub.__name__ = f"_Stub{nome}"
        return _Stub

    for nome in _AGENTES:
        monkeypatch.setattr(ro, nome, _fabrica(nome))
    return execucoes


def _projeto(tmp_path) -> Path:
    raiz = tmp_path / "loja"
    (raiz / "app").mkdir(parents=True)
    (raiz / "README.md").write_text("# Loja\n", encoding="utf-8")
    (raiz / "app" / "main.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    return raiz


def _linhas_do_plano(pasta: Path) -> dict[str, str]:
    """{'Scout': '- [x] Scout — ...', ...} a partir do plan.md."""
    linhas = {}
    for linha in (pasta / "plan.md").read_text(encoding="utf-8").splitlines():
        if linha.startswith("- ["):
            nome = linha[6:].split(" — ", 1)[0].strip()
            linhas[nome] = linha
    return linhas


_ROTULOS = ("Scout", "Archaeologist", "Detective", "Architect", "Writer", "Reviewer",
            "Reconstructor", "Data Master", "Design System", "Visor")


def test_plan_md_de_corrida_cancelada_so_marca_as_fases_concluidas(tmp_path, monkeypatch):
    """Probe p21: cancelada após 3 fases, o plan.md dizia [x] Writer/Reviewer/Reconstructor
    e os 3 agentes independentes."""
    repo = _projeto(tmp_path)
    orch = novo_orquestrador(tmp_path / "orch")
    execucoes = _stub_agentes(monkeypatch)

    r = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="completo",
                                   should_cancel=lambda: len(execucoes) >= 3)

    assert r["status"] == "cancelled"
    assert r["completed_phases"] == ["scout", "archaeologist", "detective"]
    plano = _linhas_do_plano(orch.sdd_base / r["repo_name"])
    assert set(plano) == set(_ROTULOS)
    for rotulo in ("Scout", "Archaeologist", "Detective"):
        assert plano[rotulo].startswith("- [x] "), plano[rotulo]
    for rotulo in ("Architect", "Writer", "Reviewer", "Reconstructor", "Data Master", "Design System", "Visor"):
        assert plano[rotulo].startswith("- [ ] "), plano[rotulo]


def test_plan_md_sem_agentes_independentes_nao_os_marca(tmp_path, monkeypatch):
    repo = _projeto(tmp_path)
    orch = novo_orquestrador(tmp_path / "orch")
    _stub_agentes(monkeypatch)

    r = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only",
                                   skip_independent=True)

    assert r["status"] == "Sucesso", (r["status"], r["phase_errors"])
    plano = _linhas_do_plano(orch.sdd_base / r["repo_name"])
    for rotulo in ("Scout", "Archaeologist", "Detective", "Architect", "Writer", "Reviewer", "Reconstructor"):
        assert plano[rotulo].startswith("- [x] "), plano[rotulo]
    for rotulo in ("Data Master", "Design System", "Visor"):
        assert plano[rotulo].startswith("- [ ] "), plano[rotulo]


def test_plan_md_sinaliza_a_fase_que_falhou(tmp_path, monkeypatch):
    repo = _projeto(tmp_path)
    orch = novo_orquestrador(tmp_path / "orch")

    def _explode():
        raise RuntimeError("revisor caiu\nsegunda linha do traceback")

    _stub_agentes(monkeypatch, especiais={"ReviewerAgent": _explode})

    r = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="completo")

    assert r["status"] == "Parcial" and "reviewer" in r["phase_errors"]
    plano = _linhas_do_plano(orch.sdd_base / r["repo_name"])
    assert plano["Reviewer"].startswith("- [ ] ")
    assert "falhou" in plano["Reviewer"] and "revisor caiu" in plano["Reviewer"]
    assert "segunda linha" not in plano["Reviewer"]
    for rotulo in ("Scout", "Writer", "Reconstructor", "Visor"):
        assert plano[rotulo].startswith("- [x] ") and "falhou" not in plano[rotulo], plano[rotulo]


def test_plan_md_de_corrida_completa_marca_tudo(tmp_path, monkeypatch):
    """Regressão zero: corrida completa sem erros continua com todas as fases [x]."""
    repo = _projeto(tmp_path)
    orch = novo_orquestrador(tmp_path / "orch")
    _stub_agentes(monkeypatch)

    r = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="completo")

    assert r["status"] == "Sucesso", (r["status"], r["phase_errors"])
    plano = _linhas_do_plano(orch.sdd_base / r["repo_name"])
    assert set(plano) == set(_ROTULOS)
    assert all(linha.startswith("- [x] ") for linha in plano.values()), plano


# =====================================================================
# reversa-orch#14 — fase abandonada pelo teto não emite mais heartbeat
# =====================================================================

def test_fase_abandonada_pelo_teto_para_de_emitir_heartbeat(tmp_path, monkeypatch):
    """Probe p08/v14: o worker zumbi do `_run_com_timeout` seguia rodando o
    `run_with_heartbeat` e emitia 'archaeologist em andamento — Ns' durante as fases
    seguintes e DEPOIS do retorno do pipeline (a task concluída ficava com a mensagem
    velha; na fila, `current_id` voltava para o item abandonado)."""
    repo = _projeto(tmp_path)
    orch = novo_orquestrador(tmp_path / "orch")
    liberar = threading.Event()
    _stub_agentes(monkeypatch, especiais={"ArchaeologistAgent": lambda: (liberar.wait(6), {})[1]})
    monkeypatch.setenv("REVERSA_PHASE_TIMEOUT_S", "1")
    monkeypatch.setattr(ro, "_HEARTBEAT_INTERVAL_S", 0.1)

    mensagens: list[str] = []
    try:
        r = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only",
                                       on_progress=mensagens.append)
        no_retorno = len(mensagens)
        time.sleep(0.6)  # ~6 batimentos do zumbi, se ele continuasse emitindo
        depois_do_retorno = mensagens[no_retorno:]
    finally:
        liberar.set()

    assert "excedeu o teto" in r["phase_errors"].get("archaeologist", ""), r["phase_errors"]
    batidas = [i for i, m in enumerate(mensagens) if m.startswith("archaeologist em andamento")]
    assert batidas, "o heartbeat da fase deveria ter emitido antes do teto"
    inicio_fase3 = next(i for i, m in enumerate(mensagens) if m.startswith("Fase 3/7"))
    assert max(batidas) < inicio_fase3, [mensagens[i] for i in batidas if i > inicio_fase3]
    assert depois_do_retorno == []


def test_heartbeat_para_quando_o_evento_externo_e_setado():
    """`run_with_heartbeat(parar=...)`: setado o Event, nenhum batimento sai mais,
    mesmo com o alvo ainda rodando."""
    parar = threading.Event()
    msgs: list[str] = []

    def _alvo():
        time.sleep(0.25)
        parar.set()
        n = len(msgs)
        time.sleep(0.3)
        return n

    n_no_parar = hb.run_with_heartbeat(_alvo, on_progress=msgs.append, label="x",
                                       interval_s=0.05, parar=parar)
    assert n_no_parar > 0
    assert len(msgs) <= n_no_parar + 1  # no máximo o batimento já em curso


# =====================================================================
# xcut-contracts#13 — LLM 100% fora do ar não é 'Sucesso' (já corrigido na Etapa 3)
# =====================================================================

def test_llm_todo_fora_do_ar_no_nivel_completo_nao_e_sucesso(tmp_path, monkeypatch):
    """Probe pipeline_fuzz/p13: todo `_call_llm_with_fallback` com success=False dava
    status 'Sucesso' e blueprint_ok=True (Blueprint só de LACUNA). A contagem de
    chamadas por fase da Etapa 3 (reversa-orch#12) cobre o nível 'completo' também."""
    from tests.test_etapa3_orquestrador import _projeto_local, _provedores_llm, _todos_fora_do_ar

    repo = _projeto_local(tmp_path / "loja")
    orch = novo_orquestrador(tmp_path / "orch")
    cont = _provedores_llm(monkeypatch, _todos_fora_do_ar)

    r = orch.execute_full_pipeline(str(repo), local_path=str(repo))  # doc_level padrão 'completo'

    assert cont["chamadas"] > 0
    assert r["status"] != "Sucesso", (r["status"], r["phase_errors"])
    assert r["status"] in ("Parcial", "Falha")
    assert any("LLM indisponível" in e for e in r["phase_errors"].values()), r["phase_errors"]
    plano = _linhas_do_plano(orch.sdd_base / r["repo_name"])
    assert "falhou: LLM indisponível" in plano["Writer"]


# =====================================================================
# reversa-orch#18 — uninstall remove a pasta inteira e a entrada do índice
# =====================================================================

def _pasta_programa(orch, nome: str) -> Path:
    """Pasta de artefatos como a de um programa Electron (Sprint 54 `_work/`) com
    diagramas exportados (`diagrams/`)."""
    sdd = orch.sdd_base / nome
    (sdd / "_work" / "src").mkdir(parents=True)
    (sdd / "diagrams").mkdir()
    (sdd / f"Blueprint_Reversa_{nome}.md").write_text(
        f"# Blueprint {nome}\n\nSistema {nome} de pedidos e pagamentos.\n", encoding="utf-8")
    (sdd / "manifest.json").write_text("{}", encoding="utf-8")
    (sdd / "_work" / "src" / "main.js").write_text("console.log(1)\n", encoding="utf-8")
    (sdd / "diagrams" / "erd_1.mmd").write_text("erDiagram\n", encoding="utf-8")
    return sdd


def _repos_no_indice(orch) -> set[str]:
    from backend import trigram_index
    _, docs = trigram_index._load_index(orch.trigram_index_dir())
    return {meta.get("repo_name") for meta in docs.values()}


def test_uninstall_remove_a_pasta_com_subpastas_e_a_entrada_do_indice(tmp_path):
    """Probe p16/p18: só os arquivos do topo saíam; `_work/` e `diagrams/` mantinham a
    pasta viva (e o próximo scan do mesmo programa ganhava um token `<nome>_<hash>`),
    e o Blueprint apagado seguia no índice trigram."""
    from backend.trigram_index import update_index_for_repo
    orch = novo_orquestrador(tmp_path)
    sdd = _pasta_programa(orch, "loja")
    _pasta_programa(orch, "outro")
    for nome in ("loja", "outro"):
        update_index_for_repo(nome, sdd_base=orch.sdd_base, index_dir=orch.trigram_index_dir())
    (orch.state_base / "loja.json").write_text("{}", encoding="utf-8")
    assert _repos_no_indice(orch) == {"loja", "outro"}

    r = orch.uninstall("loja")

    assert not sdd.exists()
    assert r["state_removed"] is True
    assert set(r["files_removed"]) >= {"Blueprint_Reversa_loja.md", "manifest.json",
                                       "_work/src/main.js", "diagrams/erd_1.mmd"}
    assert _repos_no_indice(orch) == {"outro"}
    assert (orch.sdd_base / "outro" / "_work" / "src" / "main.js").exists()


def test_uninstall_de_repo_inexistente_segue_idempotente(tmp_path):
    orch = novo_orquestrador(tmp_path)
    r = orch.uninstall("nada")
    assert r == {"repo_name": "nada", "files_removed": [], "state_removed": False}


@pytest.mark.skipif(sys.platform != "win32", reason="junction é específica do Windows")
def test_uninstall_nao_segue_junction_dentro_da_pasta(tmp_path):
    orch = novo_orquestrador(tmp_path / "orch")
    sdd = _pasta_programa(orch, "loja")
    fora = tmp_path / "fora"
    fora.mkdir()
    (fora / "precioso.txt").write_text("x", encoding="utf-8")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(sdd / "_work" / "j"), str(fora)],
                   check=True, capture_output=True)

    orch.uninstall("loja")

    assert not sdd.exists()
    assert (fora / "precioso.txt").exists()


# =====================================================================
# reversa-orch#17 — `fmt` do export_diagrams só em {svg, png, pdf}
# =====================================================================

_BARRA_INVERTIDA = chr(92)


def _mmdc_falso(monkeypatch) -> list:
    """mmdc "instalado" que, como o real, escreve onde o `-o` apontar."""
    chamadas: list = []

    def _run(cmd, **kwargs):
        chamadas.append(cmd)
        saida = Path(cmd[cmd.index("-o") + 1])
        saida.parent.mkdir(parents=True, exist_ok=True)
        saida.write_text("<svg/>", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(ro.shutil, "which", lambda nome: "mmdc")
    monkeypatch.setattr(ro.subprocess, "run", _run)
    return chamadas


def _pasta_com_mermaid(orch, nome: str = "loja") -> Path:
    sdd = orch.sdd_base / nome
    sdd.mkdir(parents=True)
    (sdd / f"Blueprint_Reversa_{nome}.md").write_text(
        "# BP\n```mermaid\ngraph TD; A-->B;\n```\n", encoding="utf-8")
    return sdd


@pytest.mark.parametrize("fmt", [
    "svg/../../../../ESCAPED.svg",
    "svg" + _BARRA_INVERTIDA + ".." + _BARRA_INVERTIDA + ".." + _BARRA_INVERTIDA + "ESCAPED.svg",
    "../ESCAPED", "svg/x", "exe", "", "svg.", "md",
])
def test_export_diagrams_recusa_fmt_fora_da_lista(tmp_path, monkeypatch, fmt):
    """Probe p13/v15: `fmt` entrava cru em `diag_dir / f'{stem}_{i}.{fmt}'` (o `-o` do
    mmdc) e 'svg/../../../../ESCAPED.svg' escrevia fora de `_reversa_sdd/<repo>/diagrams`
    — num endpoint sem gate de admin."""
    chamadas = _mmdc_falso(monkeypatch)
    orch = novo_orquestrador(tmp_path / "orch")
    _pasta_com_mermaid(orch)

    r = orch.export_diagrams("loja", fmt=fmt)

    assert r["status"] == "Erro" and "fmt" in r["error"], r
    assert chamadas == []
    assert list(tmp_path.rglob("ESCAPED*")) == []


@pytest.mark.parametrize("fmt, ext", [("svg", ".svg"), ("png", ".png"), ("pdf", ".pdf"), ("SVG", ".svg")])
def test_export_diagrams_aceita_os_formatos_do_mmdc(tmp_path, monkeypatch, fmt, ext):
    chamadas = _mmdc_falso(monkeypatch)
    orch = novo_orquestrador(tmp_path / "orch")
    sdd = _pasta_com_mermaid(orch)

    r = orch.export_diagrams("loja", fmt=fmt)

    assert r["status"] == "Sucesso", r
    assert len(chamadas) == 1
    saida = Path(r["exported"][0])
    assert saida.suffix == ext and saida.parent == sdd / "diagrams"
    assert saida.exists()
