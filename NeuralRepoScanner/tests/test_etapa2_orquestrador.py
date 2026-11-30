"""Etapa 2 (agente orquestrador) — identidade Reversa e checkpoint (TDD, RED→GREEN).

Achados cobertos (todos em `backend/reversa_orchestrator.py`):

* xcut-contracts#0 / reversa-router#3 / reversa-orch#1 — a identidade Reversa (pasta
  de artefatos, checkpoint e diretório de clone) era só o ÚLTIMO segmento da URL:
  `alice/widgets` e `bob/widgets` dividiam `_reversa_sdd/widgets`,
  `.reversa_state/widgets.json` e `_workspaces/widgets`, e o segundo repo "herdava"
  a análise do primeiro (0 chamadas LLM). Correção: `resolver_identidade` mantém o
  nome LEGADO quando não há colisão (pasta inexistente, da MESMA fonte ou sem
  evidência de dono) e só desambigua (`<repo>__<owner>`; local: `<nome>_<hash6>`)
  quando a pasta existente pertence a OUTRA fonte.
* reversa-orch#0 / xcut-contracts#1 — o checkpoint nunca era invalidado: após um
  commit novo (accept_update → "RE completa"), todas as fases eram puladas e o
  manifest re-ancorava docs antigas no commit novo. Correção: o checkpoint guarda a
  âncora da fonte (commit_hash/source_digest da Sprint 49) e é descartado quando a
  fonte muda; `regenerar=True` força a re-execução.
* reversa-orch#3 — a retomada perdia `scout['_graph']` (omitido do state.json pela
  M-20) e as fases seguintes rodavam sem knowledge graph. Correção: o grafo é
  reconstruído do código ao retomar o Scout do checkpoint.

Herméticos: LLM substituído por um ECO determinístico (só devolve símbolos vistos no
próprio prompt, então a saída DEPENDE da fonte analisada), "clone" feito por um
provider falso que roda `git clone` de um upstream LOCAL (sem rede) e orquestrador
com `workspace_dir`/`sdd_base`/`state_base` em `tmp_path`.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest

import backend.reversa_agents as ra
import backend.reversa_orchestrator as ro
from backend.reversa_orchestrator import ReversaOrchestrator

_GIT_DISPONIVEL = shutil.which("git") is not None
precisa_git = pytest.mark.skipif(not _GIT_DISPONIVEL, reason="git não disponível no PATH")


# =====================================================================
# Infra compartilhada (também importada por test_etapa2_orquestrador_http.py)
# =====================================================================

_RE_CLASSE = re.compile(r"\bclass\s+([A-Z][A-Za-z0-9_]*)")

# Classes EXCLUSIVAS das fixtures deste módulo: só prompts que as citam são contados
# (uma thread de pipeline "vazada" de outro teste que chame o LLM enquanto o eco
# está ativo não pode mexer nas contagens deste módulo).
_MARCADORES = ("UsuarioLoja", "PedidoLoja", "PagamentoLoja", "PartituraMusical", "AcordeMusical")


class EcoLLM:
    """Eco determinístico das duas portas de LLM dos agentes.

    Devolve apenas as classes citadas no PRÓPRIO prompt (prova de que a saída
    depende da fonte analisada) e conta as chamadas que analisam as fixtures deste
    módulo (prova de re-execução das fases). `marca` identifica a "versão" do texto
    gerado; `repeticoes` controla o tamanho das seções textuais (para simular um
    Blueprint mais longo/curto).
    """

    def __init__(self, marca: str = "V1", repeticoes: int = 1):
        self.marca = marca
        self.repeticoes = repeticoes
        self.chamadas = 0
        self._lock = threading.Lock()

    def _contar(self, prompt) -> None:
        if any(m in str(prompt) for m in _MARCADORES):
            with self._lock:
                self.chamadas += 1

    @staticmethod
    def _classes(prompt) -> list[str]:
        return sorted(set(_RE_CLASSE.findall(str(prompt))))

    def call_json(self, prompt, *args, **kwargs) -> dict:
        self._contar(prompt)
        classes = self._classes(prompt)
        data = {
            "inventory_md": "\n".join(f"- `{c}`" for c in classes) or "- (vazio)",
            "dependencies_md": "- (nenhuma dependência)",
            "tech_stack": ["Python"],
            "sistema_resumo": f"Sistema {self.marca} com {', '.join(classes) or 'nenhum componente'}.",
            "modules": [
                {"nome": c, "responsabilidade": f"Responsavel por {c}", "arquivo": "",
                 "funcoes_principais": []}
                for c in classes
            ] or [{"nome": "modulo", "responsabilidade": "generico", "arquivo": "",
                   "funcoes_principais": []}],
            "regras_negocio": [f"{c} valida os dados ({self.marca})" for c in classes]
                              or [f"Regra generica {self.marca}"],
            "entidades": [{"nome": c, "atributos": ["id"], "relacionamentos": []} for c in classes],
            "adrs": [],
            "topology_md": f"## Topologia {self.marca}",
            "c4_context": "graph TD\n    A[Ator] --> B[Sistema]",
            "c4_containers": "graph LR\n    API --> DB",
            "c4_components": "graph TD\n    A --> B",
            "erd_mermaid": "erDiagram",
            "spec_impact_matrix_md": "",
            "state_machines_md": "",
            "permissions_md": "",
            "domain_md": f"Dominio {self.marca}.",
            "vereditos": [],
            "achados": [],
            "inconsistencias": [],
        }
        return {"success": True, "data": data}

    def call_text(self, prompt, *args, **kwargs) -> str:
        self._contar(prompt)
        classes = self._classes(prompt)
        linha = (f"Secao {self.marca}: componentes {', '.join(classes) or 'nenhum'}. "
                 f"🟢 CONFIRMADO\n")
        return linha * max(1, int(self.repeticoes))

    @contextmanager
    def ativo(self):
        with mock.patch.object(ra, "_call_ollama", self.call_json), \
             mock.patch.object(ra, "_call_ollama_text", self.call_text):
            yield self


def git(repo: Path, *args: str) -> str:
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t.local",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t.local")
    out = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-C", str(repo), *args],
        capture_output=True, text=True, env=env, timeout=60, check=True,
    )
    return out.stdout.strip()


def repo_git(path: Path, arquivos: dict[str, str]) -> str:
    """Cria/atualiza um repositório git LOCAL (o 'upstream') e devolve o HEAD."""
    path.mkdir(parents=True, exist_ok=True)
    for rel, conteudo in arquivos.items():
        p = path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(conteudo, encoding="utf-8")
    if not (path / ".git").exists():
        git(path, "init", "-q")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "commit")
    return git(path, "rev-parse", "HEAD")


LOJA = {
    "README.md": "# Loja\nSistema de loja com usuarios e pedidos.\n",
    "app/models.py": (
        "class UsuarioLoja:\n    def __init__(self, nome):\n        self.nome = nome\n\n\n"
        "class PedidoLoja:\n    def __init__(self, usuario):\n        self.usuario = usuario\n"
    ),
    "app/main.py": (
        "from app.models import UsuarioLoja, PedidoLoja\n\n\n"
        "def criar_pedido(nome):\n    return PedidoLoja(UsuarioLoja(nome))\n"
    ),
}

MUSICA = {
    "README.md": "# Musica\nColecao de partituras.\n",
    "skills/musica.py": (
        "class PartituraMusical:\n    def tocar(self):\n        return 'la'\n\n\n"
        "class AcordeMusical:\n    def soar(self):\n        return 'do'\n"
    ),
}


class ProvedorGitLocal:
    """Provider VCS falso: 'clona' de um upstream LOCAL com `git clone` (sem rede),
    exatamente no `target_path` que o orquestrador escolheu (como o GitProvider)."""

    binary = "git"

    def __init__(self, upstreams: dict[str, Path]):
        self.upstreams = upstreams
        self.clones: list[tuple[str, Path]] = []

    def is_installed(self) -> bool:
        return True

    def clone(self, url, target_path, depth=200, credentials=None, timeout=180):
        from backend.vcs.base import force_remove_dir
        target = Path(target_path)
        if target.exists():
            force_remove_dir(target)
        subprocess.run(["git", "clone", "-q", str(self.upstreams[url]), str(target)],
                       capture_output=True, timeout=120, check=True)
        self.clones.append((url, target))
        return str(target)


@pytest.fixture
def clone_local(monkeypatch):
    """Liga o provider falso no ponto em que `clone_target_repository` o busca.

    Devolve o dict `url -> upstream local` (o teste o preenche)."""
    import backend.vcs as vcs_mod
    import backend.vcs.url_guard as guard

    upstreams: dict[str, Path] = {}
    prov = ProvedorGitLocal(upstreams)
    monkeypatch.setattr(guard, "validate_clone_url", lambda url, **kw: None)
    monkeypatch.setattr(vcs_mod, "get_provider", lambda nome: prov)
    monkeypatch.setattr(vcs_mod, "detect_from_url", lambda url: "git")
    upstreams["_provider"] = prov  # type: ignore[assignment]  # acesso aos clones feitos
    return upstreams


def novo_orquestrador(base: Path) -> ReversaOrchestrator:
    return ReversaOrchestrator(
        workspace_dir=base / "ws", sdd_base=base / "sdd", state_base=base / "st",
    )


def blueprint(resultado: dict) -> str:
    sdd = Path(resultado["artifacts_dir"])
    return (sdd / f"Blueprint_Reversa_{resultado['repo_name']}.md").read_text(encoding="utf-8")


def espiar_scout(monkeypatch) -> dict:
    """Troca o ScoutAgent por um espião (mesmo comportamento) que conta execuções.

    Com `estado['armado'] = True`, pede o cancelamento assim que o Scout termina:
    passe `should_cancel=lambda: estado['cancelar']` e o pipeline para na fronteira
    da fase SEGUINTE (simula cancelamento/queda logo após o Scout)."""
    estado = {"execucoes": 0, "armado": False, "cancelar": False}
    original = ro.ScoutAgent

    class _ScoutEspiao(original):
        def run(self):
            r = super().run()
            estado["execucoes"] += 1
            if estado["armado"]:
                estado["cancelar"] = True
            return r

    monkeypatch.setattr(ro, "ScoutAgent", _ScoutEspiao)
    return estado


URL_A = "https://github.com/alice/widgets"
URL_B = "https://github.com/bob/widgets"


# =====================================================================
# 1) Identidade — xcut-contracts#0 / reversa-router#3 / reversa-orch#1
# =====================================================================

@precisa_git
def test_repos_homonimos_de_owners_diferentes_tem_identidades_distintas(tmp_path, clone_local):
    """alice/widgets e bob/widgets: pastas, checkpoints e clones distintos; bob
    re-executa as fases sobre o PRÓPRIO código e alice fica intocada."""
    clone_local[URL_A] = tmp_path / "up" / "alice" / "widgets"
    clone_local[URL_B] = tmp_path / "up" / "bob" / "widgets"
    repo_git(clone_local[URL_A], LOJA)
    repo_git(clone_local[URL_B], MUSICA)
    orch = novo_orquestrador(tmp_path)
    eco = EcoLLM()

    with eco.ativo():
        ra_ = orch.execute_full_pipeline(URL_A, doc_level="completo")
        bp_a = blueprint(ra_)
        eco.chamadas = 0
        rb = orch.execute_full_pipeline(URL_B, doc_level="completo")

    assert ra_["status"] in ("Sucesso", "Parcial") and ra_["blueprint_ok"], ra_.get("phase_errors")
    assert rb["status"] in ("Sucesso", "Parcial") and rb["blueprint_ok"], rb.get("phase_errors")
    # Compatibilidade: sem colisão, o primeiro mantém o nome legado (último segmento).
    assert ra_["repo_name"] == "widgets"
    # O homônimo de OUTRO owner ganha identidade própria.
    assert rb["repo_name"] == "widgets__bob"
    assert ra_["artifacts_dir"] != rb["artifacts_dir"]
    assert eco.chamadas > 0, "bob herdou o checkpoint de alice (0 chamadas LLM)"

    bp_b = blueprint(rb)
    assert "PartituraMusical" in bp_b
    assert "UsuarioLoja" not in bp_b and "PedidoLoja" not in bp_b, "Blueprint de bob descreve alice"
    assert blueprint(ra_) == bp_a, "a análise de bob sobrescreveu os artefatos de alice"

    st_a = json.loads((orch.state_base / "widgets.json").read_text(encoding="utf-8"))
    st_b = json.loads((orch.state_base / "widgets__bob.json").read_text(encoding="utf-8"))
    assert st_a["source_url"] == URL_A
    assert st_b["source_url"] == URL_B
    # Clone de cada fonte no seu diretório (o de bob não apaga o de alice).
    alvos = [alvo.name for _url, alvo in clone_local["_provider"].clones]
    assert alvos == ["widgets", "widgets__bob"]


@precisa_git
def test_reanalise_da_mesma_url_reusa_a_pasta_legada(tmp_path, clone_local):
    """A mesma URL (com variações de forma: caixa, barra final, .git) continua
    caindo na pasta legada — nenhuma pasta nova é criada."""
    clone_local[URL_A] = tmp_path / "up" / "alice" / "widgets"
    repo_git(clone_local[URL_A], LOJA)
    variante = "https://GitHub.com/Alice/widgets.git/"
    clone_local[variante] = clone_local[URL_A]
    orch = novo_orquestrador(tmp_path)

    with EcoLLM().ativo():
        r1 = orch.execute_full_pipeline(URL_A, doc_level="completo")
        r2 = orch.execute_full_pipeline(variante, doc_level="completo")

    assert r1["repo_name"] == r2["repo_name"] == "widgets"
    assert sorted(p.name for p in orch.sdd_base.iterdir() if p.is_dir()) == ["widgets"]


@precisa_git
def test_manifest_registra_a_url_da_fonte(tmp_path, clone_local):
    """O manifest.json passa a registrar QUAL fonte (URL) os artefatos descrevem —
    é a evidência de dono usada para decidir colisões."""
    clone_local[URL_A] = tmp_path / "up" / "alice" / "widgets"
    repo_git(clone_local[URL_A], LOJA)
    orch = novo_orquestrador(tmp_path)

    with EcoLLM().ativo():
        r = orch.execute_full_pipeline(URL_A, doc_level="completo")

    manifest = json.loads((Path(r["artifacts_dir"]) / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["source"]["source_url"] == URL_A


def _pasta_legada(orch: ReversaOrchestrator, nome: str, *, manifest_url=None,
                  blueprint_url=None, regras_url=None) -> Path:
    """Cria uma pasta de artefatos no formato LEGADO (sem source_url no manifest,
    como as ~120 pastas reais), com a evidência de dono pedida."""
    d = orch.sdd_base / nome
    d.mkdir(parents=True, exist_ok=True)
    manifest = {"generated_at": "2026-05-09T06:13:00", "files": {}}
    if manifest_url:
        manifest["source"] = {"commit_hash": None, "source_digest": "x", "source_url": manifest_url}
    (d / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    if blueprint_url:
        (d / f"Blueprint_Reversa_{nome}.md").write_text(
            f"# Blueprint Reversa — {nome}\n\n| Campo | Valor |\n|---|---|\n"
            f"| Repositorio / Localização | {blueprint_url} |\n", encoding="utf-8")
    if regras_url:
        (d / "regras_negocio.json").write_text(
            json.dumps({"repository": regras_url, "regras_negocio": []}), encoding="utf-8")
    return d


def test_resolver_identidade_mantem_nome_legado_sem_colisao(tmp_path):
    orch = novo_orquestrador(tmp_path)
    # pasta inexistente -> legado
    assert orch.resolver_identidade(URL_A) == "widgets"
    # pasta da MESMA fonte (evidência legada: regras_negocio.json / Blueprint), com
    # variações de forma da URL -> legado
    _pasta_legada(orch, "widgets", regras_url="https://github.com/Alice/widgets/")
    assert orch.resolver_identidade(URL_A) == "widgets"
    assert orch.resolver_identidade("https://github.com/alice/widgets.git") == "widgets"
    assert orch.resolver_identidade("git@github.com:alice/widgets.git") == "widgets"
    _pasta_legada(orch, "gadgets", blueprint_url="https://github.com/alice/gadgets")
    assert orch.resolver_identidade("https://github.com/alice/gadgets") == "gadgets"
    # uma tabela do LLM com "| Repositório | <texto> |" ANTES da identificação não
    # mascara a linha real
    bp = orch.sdd_base / "gadgets" / "Blueprint_Reversa_gadgets.md"
    bp.write_text("| Repositório | Padrão Repository |\n" + bp.read_text(encoding="utf-8"), encoding="utf-8")
    assert orch.resolver_identidade("https://github.com/alice/gadgets") == "gadgets"
    assert orch.resolver_identidade("https://github.com/bob/gadgets") == "gadgets__bob"
    # pasta legada SEM evidência de dono -> mantém o legado (compatibilidade)
    _pasta_legada(orch, "orfa")
    assert orch.resolver_identidade("https://github.com/qualquer/orfa") == "orfa"


def test_resolver_identidade_desambigua_pasta_de_outra_fonte(tmp_path):
    orch = novo_orquestrador(tmp_path)
    _pasta_legada(orch, "widgets", blueprint_url=URL_A, regras_url=URL_A)
    assert orch.resolver_identidade(URL_B) == "widgets__bob"
    assert orch.resolver_identidade("git@github.com:bob/widgets.git") == "widgets__bob"
    # o dono da pasta legada continua com ela
    assert orch.resolver_identidade(URL_A) == "widgets"
    # `<repo>__<owner>` também ocupado por OUTRA fonte -> sufixo de hash da URL
    outra = "https://gitlab.com/bob/widgets"
    _pasta_legada(orch, "widgets__bob", manifest_url=URL_B)
    nome = orch.resolver_identidade(outra)
    assert nome.startswith("widgets__bob_") and nome != "widgets__bob"
    assert re.fullmatch(r"[A-Za-z0-9._-]{1,200}", nome), "nome fora do charset aceito pelo router"
    # determinístico
    assert orch.resolver_identidade(outra) == nome


def test_resolver_identidade_prefere_evidencia_dos_artefatos_ao_checkpoint(tmp_path):
    """Dados já colididos pelo bug: a pasta descreve alice (Blueprint/regras), mas o
    checkpoint foi reescrito pela corrida de bob. Os ARTEFATOS decidem o dono."""
    orch = novo_orquestrador(tmp_path)
    _pasta_legada(orch, "widgets", blueprint_url=URL_A)
    orch.state_base.mkdir(parents=True, exist_ok=True)
    (orch.state_base / "widgets.json").write_text(
        json.dumps({"source_url": URL_B, "completed_phases": ["scout"]}), encoding="utf-8")
    assert orch.resolver_identidade(URL_A) == "widgets"
    assert orch.resolver_identidade(URL_B) == "widgets__bob"


def test_resolver_identidade_local_desambigua_por_hash(tmp_path):
    orch = novo_orquestrador(tmp_path)
    primeiro = tmp_path / "a" / "utils"
    segundo = tmp_path / "b" / "utils"
    _pasta_legada(orch, "utils", regras_url=str(primeiro))
    assert orch.resolver_identidade(str(primeiro), nome_legado="utils") == "utils"
    nome = orch.resolver_identidade(str(segundo), nome_legado="utils")
    assert re.fullmatch(r"utils_[0-9a-f]{6}", nome), nome


@precisa_git
def test_clone_de_homonimo_nao_apaga_o_clone_do_outro(tmp_path, clone_local):
    """O diretório de clone segue a MESMA identidade: clonar bob não remove o
    clone (possivelmente em uso) de alice."""
    clone_local[URL_B] = tmp_path / "up" / "bob" / "widgets"
    repo_git(clone_local[URL_B], MUSICA)
    orch = novo_orquestrador(tmp_path)
    _pasta_legada(orch, "widgets", manifest_url=URL_A)
    clone_alice = orch.workspace_dir / "widgets"
    clone_alice.mkdir(parents=True)
    (clone_alice / "em_uso.txt").write_text("alice", encoding="utf-8")

    destino = Path(orch.clone_target_repository(URL_B))

    assert destino.name == "widgets__bob"
    assert (destino / "skills" / "musica.py").exists()
    assert (clone_alice / "em_uso.txt").exists(), "o clone de bob apagou o de alice"


def test_renomear_identidade_preserva_a_url_da_fonte_no_manifest(tmp_path):
    """A renomeação da pasta (Sprint 50) troca o nome no texto do manifest; a URL da
    fonte (`source.source_url`, evidência de dono) não pode ser reescrita — senão
    `acme/widgets` renomeado para `widgets-acme` passaria a "pertencer" a
    `acme/widgets-acme` (outro repo), que então reusaria a pasta."""
    orch = novo_orquestrador(tmp_path)
    url = "https://github.com/acme/widgets"
    pasta = _pasta_legada(orch, "widgets", manifest_url=url)
    (pasta / "Blueprint_Reversa_widgets.md").write_text("# Blueprint Reversa — widgets\n", encoding="utf-8")

    orch.rename_reversa_identity("widgets", "widgets-acme")

    manifest = json.loads((orch.sdd_base / "widgets-acme" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["source"]["source_url"] == url
    assert orch.resolver_identidade("https://github.com/acme/widgets-acme") != "widgets-acme"


@precisa_git
def test_checkpoint_legado_de_outra_fonte_nao_e_retomado(tmp_path, clone_local):
    """Cenário real (OpenManus): `.reversa_state/OpenManus.json` concluído por
    FoundationAgents; henryalps/OpenManus NÃO pode retomar as fases dele."""
    url_a = "https://github.com/FoundationAgents/OpenManus"
    url_b = "https://github.com/henryalps/OpenManus"
    clone_local[url_b] = tmp_path / "up" / "henryalps" / "OpenManus"
    repo_git(clone_local[url_b], MUSICA)
    orch = novo_orquestrador(tmp_path)
    fases = ["scout", "archaeologist", "detective", "explorer", "extract_soul", "clarify",
             "tracer", "chronicler", "architect", "security_audit", "privacy_audit",
             "skill_manifest", "writer", "verifier", "reviewer", "reconstructor",
             "data_master", "design_system", "visor"]
    legado = {
        "version": "1.3.0", "repo_name": "OpenManus", "doc_level": "completo",
        "source": "git", "source_url": url_a, "completed_phases": fases,
        "artifacts": {"writer": {"blueprint_md": "# Blueprint of FoundationAgents/OpenManus (repo A)\n" + "x" * 400}},
    }
    orch.state_base.mkdir(parents=True, exist_ok=True)
    ckpt_a = orch.state_base / "OpenManus.json"
    ckpt_a.write_text(json.dumps(legado), encoding="utf-8")
    progresso: list[str] = []
    eco = EcoLLM()

    with eco.ativo():
        r = orch.execute_full_pipeline(url_b, doc_level="completo", on_progress=progresso.append)

    assert not [m for m in progresso if "retomando do checkpoint" in m], progresso
    assert eco.chamadas > 0
    bp = blueprint(r)
    assert "repo A" not in bp and "PartituraMusical" in bp
    # o checkpoint de A continua intacto (A ainda pode retomar a sua corrida)
    assert json.loads(ckpt_a.read_text(encoding="utf-8"))["source_url"] == url_a


def test_pastas_locais_homonimas_tem_identidades_distintas(tmp_path):
    """Duas pastas LOCAIS com o mesmo basename (probe checkpoint_stale.py, run3)."""
    primeiro = tmp_path / "src" / "utils"
    segundo = tmp_path / "other" / "utils"
    for raiz, arquivos in ((primeiro, LOJA), (segundo, MUSICA)):
        for rel, conteudo in arquivos.items():
            p = raiz / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(conteudo, encoding="utf-8")
    orch = novo_orquestrador(tmp_path / "orch")
    eco = EcoLLM()

    with eco.ativo():
        r1 = orch.execute_full_pipeline(str(primeiro), local_path=str(primeiro), doc_level="completo")
        bp1 = blueprint(r1)
        eco.chamadas = 0
        r2 = orch.execute_full_pipeline(str(segundo), local_path=str(segundo), doc_level="completo")

    assert r1["repo_name"] == "utils"
    assert r2["repo_name"] != "utils" and r2["repo_name"].startswith("utils_")
    assert eco.chamadas > 0
    assert "PartituraMusical" in blueprint(r2) and "UsuarioLoja" not in blueprint(r2)
    assert blueprint(r1) == bp1


# =====================================================================
# 2) Checkpoint × fonte — reversa-orch#0 / xcut-contracts#1
# =====================================================================

@precisa_git
def test_commit_novo_invalida_o_checkpoint_e_reanalisa(tmp_path, clone_local):
    """Upstream ganha um módulo novo: a re-análise re-executa as fases sobre o
    commit novo e o manifest ancora docs que de fato descrevem esse commit."""
    upstream = tmp_path / "up" / "acme" / "loja"
    url = "https://github.com/acme/loja"
    clone_local[url] = upstream
    c1 = repo_git(upstream, LOJA)
    orch = novo_orquestrador(tmp_path)
    eco = EcoLLM("V1")

    with eco.ativo():
        r1 = orch.execute_full_pipeline(url, doc_level="completo")
        c2 = repo_git(upstream, {"app/pagamento.py": "class PagamentoLoja:\n    def estornar(self):\n        return True\n"})
        eco.marca, eco.chamadas = "V2", 0
        progresso: list[str] = []
        r2 = orch.execute_full_pipeline(url, doc_level="completo", on_progress=progresso.append)

    assert c1 != c2
    assert r1["repo_name"] == r2["repo_name"] == "loja"
    assert eco.chamadas > 0, "nenhum agente re-executou após o commit novo"
    assert not [m for m in progresso if "retomando do checkpoint" in m]
    sdd = Path(r2["artifacts_dir"])
    bp = blueprint(r2)
    assert "PagamentoLoja" in bp and "Secao V2" in bp
    assert "pagamento" in (sdd / "code_graph.json").read_text(encoding="utf-8").lower()
    manifest = json.loads((sdd / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["source"]["commit_hash"] == c2
    st = json.loads((orch.state_base / "loja.json").read_text(encoding="utf-8"))
    assert st["source_anchor"]["commit_hash"] == c2


@precisa_git
def test_mesmo_commit_retoma_o_checkpoint(tmp_path, clone_local, monkeypatch):
    """Regressão zero da retomada: interrompido após o Scout e re-disparado sem
    mudança na fonte, o Scout NÃO re-executa; sem mudança nenhuma, uma corrida
    completa repetida não chama o LLM."""
    upstream = tmp_path / "up" / "acme" / "loja"
    url = "https://github.com/acme/loja"
    clone_local[url] = upstream
    repo_git(upstream, LOJA)
    orch = novo_orquestrador(tmp_path)
    scout = espiar_scout(monkeypatch)
    eco = EcoLLM()

    with eco.ativo():
        # a corrida 1 é interrompida na fronteira da fase seguinte ao Scout
        scout["armado"] = True
        r0 = orch.execute_full_pipeline(url, doc_level="completo",
                                        should_cancel=lambda: scout["cancelar"])
        assert r0["status"] == "cancelled" and r0["completed_phases"] == ["scout"]
        scout["armado"] = scout["cancelar"] = False
        progresso: list[str] = []
        r1 = orch.execute_full_pipeline(url, doc_level="completo", on_progress=progresso.append)
        eco.chamadas = 0
        r2 = orch.execute_full_pipeline(url, doc_level="completo")

    assert scout["execucoes"] == 1, "Scout re-executou apesar do checkpoint válido"
    assert any("Scout" in m and "retomando do checkpoint" in m for m in progresso)
    assert r1["status"] in ("Sucesso", "Parcial") and r1["blueprint_ok"]
    assert eco.chamadas == 0, "corrida repetida sem mudança na fonte re-executou fases"
    assert r2["completed_phases"] == r1["completed_phases"]


def test_pasta_local_editada_invalida_o_checkpoint(tmp_path):
    """Scan local (sem git): editar a fonte invalida o checkpoint (digest)."""
    repo = tmp_path / "projeto"
    for rel, conteudo in LOJA.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(conteudo, encoding="utf-8")
    orch = novo_orquestrador(tmp_path / "orch")
    eco = EcoLLM("V1")

    with eco.ativo():
        orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="completo")
        (repo / "app" / "pagamento.py").write_text("class PagamentoLoja:\n    pass\n", encoding="utf-8")
        eco.marca, eco.chamadas = "V2", 0
        r2 = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="completo")

    assert eco.chamadas > 0
    assert "PagamentoLoja" in blueprint(r2)


def test_regenerar_forca_reexecucao_sem_mudanca_na_fonte(tmp_path):
    """Modo explícito de regenerar (kwarg opcional; default preserva a retomada)."""
    repo = tmp_path / "projeto"
    for rel, conteudo in LOJA.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(conteudo, encoding="utf-8")
    orch = novo_orquestrador(tmp_path / "orch")
    eco = EcoLLM("V1")

    with eco.ativo():
        orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="completo")
        eco.marca, eco.chamadas = "V2", 0
        r_default = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="completo")
        chamadas_default, bp_default = eco.chamadas, blueprint(r_default)
        eco.chamadas = 0
        r_regen = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="completo",
                                             regenerar=True)

    assert chamadas_default == 0, "sem mudança e sem regenerar, o checkpoint deve ser retomado"
    assert "Secao V2" not in bp_default
    assert eco.chamadas > 0
    assert "Secao V2" in blueprint(r_regen)


@precisa_git
def test_checkpoint_legado_sem_ancora_usa_a_ancora_do_manifest(tmp_path, clone_local):
    """Checkpoints anteriores a esta correção não têm `source_anchor`: a âncora da
    Sprint 49 gravada no manifest.json decide (commit diferente → descarta)."""
    upstream = tmp_path / "up" / "acme" / "loja"
    url = "https://github.com/acme/loja"
    clone_local[url] = upstream
    repo_git(upstream, LOJA)
    orch = novo_orquestrador(tmp_path)
    eco = EcoLLM("V1")

    with eco.ativo():
        orch.execute_full_pipeline(url, doc_level="completo")
        # rebaixa o checkpoint para o formato legado (sem âncora)
        f = orch.state_base / "loja.json"
        st = json.loads(f.read_text(encoding="utf-8"))
        st.pop("source_anchor", None)
        f.write_text(json.dumps(st), encoding="utf-8")
        repo_git(upstream, {"app/pagamento.py": "class PagamentoLoja:\n    pass\n"})
        eco.marca, eco.chamadas = "V2", 0
        r2 = orch.execute_full_pipeline(url, doc_level="completo")

    assert eco.chamadas > 0
    assert "PagamentoLoja" in blueprint(r2)


@precisa_git
def test_blueprint_de_snapshot_antigo_nao_e_preservado_apos_mudanca_da_fonte(tmp_path, clone_local):
    """"Manter o doc mais completo" vale para a MESMA fonte. Após um commit novo, o
    Blueprint antigo (mais longo, mas de outro snapshot) não pode continuar como o
    principal enquanto o manifest ancora a pasta no commit novo."""
    upstream = tmp_path / "up" / "acme" / "loja"
    url = "https://github.com/acme/loja"
    clone_local[url] = upstream
    repo_git(upstream, LOJA)
    orch = novo_orquestrador(tmp_path)
    eco = EcoLLM("V1", repeticoes=12)

    with eco.ativo():
        r1 = orch.execute_full_pipeline(url, doc_level="completo")
        c2 = repo_git(upstream, {"app/pagamento.py": "class PagamentoLoja:\n    pass\n"})
        eco.marca, eco.repeticoes, eco.chamadas = "V2", 1, 0
        r2 = orch.execute_full_pipeline(url, doc_level="completo")

    assert len(blueprint(r1)) > 0 and r1["fonte_mudou"] is False
    sdd = Path(r2["artifacts_dir"])
    bp = blueprint(r2)
    assert "Secao V2" in bp and "Secao V1" not in bp
    assert not (sdd / "Blueprint_Reversa_loja.candidate.md").exists()
    manifest = json.loads((sdd / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["source"]["commit_hash"] == c2
    # sinal para a persistência (keep-most-complete no banco) — pedido cruzado
    assert r2["fonte_mudou"] is True


@precisa_git
def test_blueprint_antigo_segue_substituivel_apos_corrida_interrompida(tmp_path, clone_local, monkeypatch):
    """A 1ª corrida após o commit novo é interrompida logo após o Scout (o manifest
    já é re-ancorado no commit novo pelo `finally`); na RETOMADA, o Blueprint antigo
    continua sendo de outro snapshot e não pode ser "preservado por ser mais longo"."""
    upstream = tmp_path / "up" / "acme" / "loja"
    url = "https://github.com/acme/loja"
    clone_local[url] = upstream
    repo_git(upstream, LOJA)
    orch = novo_orquestrador(tmp_path)
    scout = espiar_scout(monkeypatch)
    eco = EcoLLM("V1", repeticoes=12)

    with eco.ativo():
        orch.execute_full_pipeline(url, doc_level="completo")
        repo_git(upstream, {"app/pagamento.py": "class PagamentoLoja:\n    pass\n"})
        eco.marca, eco.repeticoes = "V2", 1
        scout["armado"] = True
        r_int = orch.execute_full_pipeline(url, doc_level="completo",
                                           should_cancel=lambda: scout["cancelar"])
        assert r_int["status"] == "cancelled"
        scout["armado"] = scout["cancelar"] = False
        r = orch.execute_full_pipeline(url, doc_level="completo")

    bp = blueprint(r)
    assert "Secao V2" in bp and "Secao V1" not in bp and "PagamentoLoja" in bp
    assert not (Path(r["artifacts_dir"]) / "Blueprint_Reversa_loja.candidate.md").exists()
    assert r["fonte_mudou"] is True


# =====================================================================
# 3) Retomada × knowledge graph — reversa-orch#3
# =====================================================================

def test_retomada_reconstroi_o_knowledge_graph_do_scout(tmp_path, monkeypatch):
    """Interrompido após o Scout e retomado: Tracer/Writer recebem o grafo e os
    artefatos dependentes dele saem iguais aos de uma corrida sem interrupção."""
    visto: dict[str, list[int]] = {"tracer": [], "writer": []}

    class _TracerEspiao(ro.TracerAgent):
        def __init__(self, scout, *a, **k):
            visto["tracer"].append(len(((scout or {}).get("_graph") or {}).get("nodes") or []))
            super().__init__(scout, *a, **k)

    class _WriterEspiao(ro.WriterAgent):
        def __init__(self, scout, *a, **k):
            visto["writer"].append(len(((scout or {}).get("_graph") or {}).get("nodes") or []))
            super().__init__(scout, *a, **k)

    monkeypatch.setattr(ro, "TracerAgent", _TracerEspiao)
    monkeypatch.setattr(ro, "WriterAgent", _WriterEspiao)
    scout = espiar_scout(monkeypatch)

    # MESMA fonte (mesmo caminho) nas duas corridas; só o orquestrador muda — assim
    # os artefatos são comparáveis byte a byte.
    repo = tmp_path / "loja"
    for rel, conteudo in LOJA.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(conteudo, encoding="utf-8")

    saidas = {}
    for modo in ("fresco", "retomado"):
        orch = novo_orquestrador(tmp_path / f"orch_{modo}")
        with EcoLLM().ativo():
            if modo == "retomado":
                scout["armado"] = True
                r0 = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="completo",
                                                should_cancel=lambda: scout["cancelar"])
                assert r0["status"] == "cancelled" and r0["completed_phases"] == ["scout"]
                scout["armado"] = scout["cancelar"] = False
            visto["tracer"].clear()
            visto["writer"].clear()
            r = orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="completo")
        assert visto["tracer"] and visto["tracer"][-1] > 0, f"{modo}: Tracer sem grafo"
        assert visto["writer"] and visto["writer"][-1] > 0, f"{modo}: Writer sem grafo"
        sdd = Path(r["artifacts_dir"])
        saidas[modo] = {p.name: p.read_text(encoding="utf-8", errors="replace")
                        for p in sdd.iterdir() if p.is_file()}

    bp = saidas["retomado"]["Blueprint_Reversa_loja.md"]
    assert "Knowledge graph nao construido" not in bp
    assert saidas["retomado"]["traceability_matrix.md"] == saidas["fresco"]["traceability_matrix.md"]
    assert scout["execucoes"] == 2, "a retomada re-executou o Scout (deveria só reconstruir o grafo)"


def test_reidratacao_do_grafo_nao_toca_scout_fresco(tmp_path, monkeypatch):
    """Só a RETOMADA reconstrói o grafo: um Scout que acabou de rodar (mesmo sem
    `_graph`, ex. stub) não é alterado — regressão zero para o fluxo normal."""
    class _ScoutSemGrafo:
        def __init__(self, *a, **k):
            pass

        def run(self):
            return {"sistema_resumo": "stub"}

    capturado = {}

    class _ArcheoEspiao:
        def __init__(self, repo_dir, scout, *a, **k):
            capturado["scout"] = dict(scout or {})

        def run(self):
            return {}

    monkeypatch.setattr(ro, "ScoutAgent", _ScoutSemGrafo)
    monkeypatch.setattr(ro, "ArchaeologistAgent", _ArcheoEspiao)
    repo = tmp_path / "projeto"
    repo.mkdir()
    (repo / "main.py").write_text("class Algo:\n    pass\n", encoding="utf-8")
    orch = novo_orquestrador(tmp_path / "orch")

    with EcoLLM().ativo():
        orch.execute_full_pipeline(str(repo), local_path=str(repo), doc_level="blueprint_only",
                                   skip_independent=True)

    assert "_graph" not in capturado["scout"]
