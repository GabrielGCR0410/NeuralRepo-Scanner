"""Sprint 50 Bloco A — nome amigável das pastas locais (TDD, escrito ANTES do código).

Cobre:
  - `derive_friendly_name` (unidade): ordem de fallback + sanitização + hash em nome genérico.
  - `_resolve_friendly_token` (componente): token amigável, reuso na mesma fonte,
    sufixo de hash quando fontes distintas colidem no mesmo nome.
"""
import hashlib
import json
import types

import pytest

from backend.local_surveyor import derive_friendly_name


# --------------------------------------------------------------------------
# derive_friendly_name — unidade
# --------------------------------------------------------------------------

def test_derive_friendly_name_prefere_displayname_registro():
    nome = derive_friendly_name(
        r"C:\Program Files\WindowsApps\Claude_1.0_x64__abc",
        registry_display="Claude",
        package_name="claude-desktop",
    )
    assert nome == "Claude"


def test_derive_friendly_name_le_productname_electron():
    # Sem registry_display, cai no package_name (productName do package.json).
    nome = derive_friendly_name(
        r"C:\Program Files\WindowsApps\Foo_1.0",
        package_name="Visual Studio Code",
    )
    assert nome == "Visual_Studio_Code"


def test_derive_friendly_name_fallback_basename_depois_token(tmp_path):
    d = tmp_path / "MeuProjeto"
    d.mkdir()
    # Sem registry nem package → basename do caminho.
    assert derive_friendly_name(str(d)) == "MeuProjeto"


def test_derive_friendly_name_sanitiza_acentos_e_espacos():
    # Acentos viram ASCII; espaços viram '_'.
    assert derive_friendly_name(r"C:\x", registry_display="Configuração Ágil") == "Configuracao_Agil"


def test_derive_friendly_name_anexa_hash_em_nome_generico_app():
    path = r"C:\Program Files\SomeVendor\app"
    nome = derive_friendly_name(path, package_name="app")
    h = hashlib.sha1(path.encode("utf-8")).hexdigest()[:8]  # noqa: S324 - só unicidade
    assert nome == f"app_{h}"
    assert nome != "app"


def test_derive_friendly_name_nunca_vazio():
    # Caminho que sanitiza para vazio cai no token de caminho (safe_local_path),
    # que nunca é vazio.
    nome = derive_friendly_name(r"C:\x", registry_display="!!!@@@")
    assert nome and isinstance(nome, str)


# --------------------------------------------------------------------------
# _resolve_friendly_token — componente (token + unicidade)
# --------------------------------------------------------------------------

def _mk_orch(tmp_path):
    sdd = tmp_path / "sdd"
    sdd.mkdir(parents=True, exist_ok=True)
    return types.SimpleNamespace(sdd_base=sdd)


def _seed_manifest(sdd, token, original_path):
    d = sdd / token
    d.mkdir(parents=True, exist_ok=True)
    (d / "manifest.json").write_text(
        json.dumps({"source": {"original_path": original_path}}), encoding="utf-8"
    )


def test_scan_local_grava_em_pasta_com_nome_amigavel(tmp_path):
    from backend.unpackers.router import _resolve_friendly_token

    orch = _mk_orch(tmp_path)
    token = _resolve_friendly_token(
        r"C:\Program Files\WindowsApps\Claude_1.12603_x64", orch, package_name="Claude"
    )
    assert token == "Claude"


def test_scan_local_rescan_mesma_fonte_reusa_pasta(tmp_path):
    from backend.unpackers.router import _resolve_friendly_token

    orch = _mk_orch(tmp_path)
    path = r"C:\Apps\Claude_1.0"
    _seed_manifest(orch.sdd_base, "Claude", path)  # scan anterior da MESMA fonte
    token = _resolve_friendly_token(path, orch, package_name="Claude")
    assert token == "Claude"  # reusa a pasta, não duplica


def test_scan_local_fontes_distintas_mesmo_nome_nao_colidem(tmp_path):
    from backend.unpackers.router import _resolve_friendly_token

    orch = _mk_orch(tmp_path)
    _seed_manifest(orch.sdd_base, "Claude", r"C:\OUTRO\Claude_2.0")  # OUTRA fonte
    path = r"C:\Apps\Claude_1.0"
    token = _resolve_friendly_token(path, orch, package_name="Claude")
    h = hashlib.sha1(path.encode("utf-8")).hexdigest()[:6]  # noqa: S324 - só unicidade
    assert token == f"Claude_{h}"
    assert token != "Claude"


# --------------------------------------------------------------------------
# _read_electron_product_name — peça específica do Electron
# --------------------------------------------------------------------------

def test_read_electron_product_name_prefere_productname(tmp_path):
    from backend.unpackers.router import _read_electron_product_name

    (tmp_path / "package.json").write_text(
        json.dumps({"productName": "Claude", "name": "claude-desktop"}), encoding="utf-8"
    )
    assert _read_electron_product_name(tmp_path) == "Claude"


def test_read_electron_product_name_cai_no_name(tmp_path):
    from backend.unpackers.router import _read_electron_product_name

    (tmp_path / "package.json").write_text(json.dumps({"name": "claude-desktop"}), encoding="utf-8")
    assert _read_electron_product_name(tmp_path) == "claude-desktop"


def test_read_electron_product_name_sem_package_json_retorna_none(tmp_path):
    from backend.unpackers.router import _read_electron_product_name

    assert _read_electron_product_name(tmp_path) is None


def test_read_electron_product_name_busca_um_nivel_abaixo(tmp_path):
    from backend.unpackers.router import _read_electron_product_name

    sub = tmp_path / "app"
    sub.mkdir()
    (sub / "package.json").write_text(json.dumps({"productName": "Aninhado"}), encoding="utf-8")
    assert _read_electron_product_name(tmp_path) == "Aninhado"


# --------------------------------------------------------------------------
# manifest.source.original_path — ancoragem da fonte ORIGINAL (Sprint 50)
# --------------------------------------------------------------------------

def test_manifest_grava_original_path(tmp_path):
    from backend.reversa_orchestrator import ReversaOrchestrator

    orch = ReversaOrchestrator(
        workspace_dir=tmp_path / "ws", sdd_base=tmp_path / "sdd", state_base=tmp_path / "st"
    )
    sdd_dir = orch.sdd_base / "Claude"
    sdd_dir.mkdir(parents=True, exist_ok=True)
    (sdd_dir / "Blueprint_Reversa_Claude.md").write_text("# x", encoding="utf-8")

    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text("x=1\n", encoding="utf-8")

    orch._write_manifest(sdd_dir, repo_path=str(src), original_path=r"C:\Apps\Claude_1.0")

    mf = json.loads((sdd_dir / "manifest.json").read_text(encoding="utf-8"))
    assert mf["source"]["original_path"] == r"C:\Apps\Claude_1.0"
