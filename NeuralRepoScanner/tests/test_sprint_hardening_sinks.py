"""Testes TDD para Sprint 1b — retrofit de seguranca nos sinks.

Cobre tres pontos de I/O nao confiavel:
  1. ESCRITA — `archive_handler.extract_zip` (porta de entrada ZIP): rejeita
     entradas symlink (arquivo e diretorio) e usa `safe_join` antes de cada
     `open('wb')`, registrando o pulo em `skipped` (nunca levanta).
  2. LEITURA — `code_graph._coletar_arquivos_codigo` e
     `local_surveyor.survey_local_directory`: o `os.walk` nao desce em
     junction/symlink-de-diretorio que aponta para fora da raiz, e arquivos
     cujo realpath escapa sao ignorados.
  3. INTEGRIDADE — `local_surveyor.safe_local_path`: dois caminhos distintos
     nao podem colidir no mesmo basename de disco (token deve matar '..').

Comportamento verificado nesta maquina (Win11/Py3.12): `mklink /J` cria
junction SEM admin; `os.path.islink(junction) == False`; e
`os.walk(followlinks=False)` DESCE na junction. Logo a defesa correta poda
`dirs[:]` por `os.path.realpath` durante o walk — nao confia em `islink`.

Estilo: AAA (Arrange-Act-Assert), nomes comportamentais em PT-BR.
"""
from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest

from backend.archive_handler import extract_zip
from backend.code_graph import build_graph
from backend.local_surveyor import safe_local_path, survey_local_directory


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------

# Bits de modo de um symlink em atributo externo de ZIP (S_IFLNK).
_SYMLINK_MODE = 0o120000


def _zip_member_symlink(zf: zipfile.ZipFile, name: str, target: str) -> None:
    """Grava no ZIP uma entrada `name` marcada como symlink apontando para `target`.

    O conteudo de um symlink em formato Unix dentro do ZIP e o proprio path
    de destino; o que o identifica como link e o modo S_IFLNK nos 16 bits
    altos de `external_attr`.
    """
    info = zipfile.ZipInfo(name)
    info.external_attr = (_SYMLINK_MODE | 0o777) << 16
    zf.writestr(info, target)


def _criar_junction(link: Path, target: Path) -> bool:
    """Tenta criar uma junction de diretorio `link` -> `target` no Windows.

    Usa `os.symlink(target_is_directory=True)`; se faltar privilegio
    (Windows exige admin/Developer Mode para symlink), cai para `mklink /J`
    (junction nao exige privilegio). Retorna True se algum metodo funcionou.
    """
    try:
        os.symlink(target, link, target_is_directory=True)
        return link.exists()
    except (OSError, NotImplementedError, AttributeError):
        pass
    # Fallback Windows: junction via mklink (nao precisa de admin).
    if os.name == "nt":
        rc = os.system(f'mklink /J "{link}" "{target}" >nul 2>&1')
        return rc == 0 and link.exists()
    return False


def _criar_symlink_arquivo(link: Path, target: Path) -> bool:
    """Tenta criar um symlink de arquivo `link` -> `target`. Retorna sucesso."""
    try:
        os.symlink(target, link)
        return link.exists() or os.path.islink(link)
    except (OSError, NotImplementedError, AttributeError):
        return False


# ---------------------------------------------------------------------
# Alteracao 1 — ESCRITA (extract_zip)
# ---------------------------------------------------------------------

def test_dado_zip_com_symlink_de_arquivo_quando_extrai_entao_pula_a_entrada(tmp_path: Path):
    # Arrange — ZIP com um arquivo normal + uma entrada symlink de arquivo.
    zip_path = tmp_path / "com_symlink.zip"
    dest = tmp_path / "dest"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("ok.txt", "conteudo legitimo")
        _zip_member_symlink(zf, "evil_link.txt", "../../etc/passwd")

    # Act
    res = extract_zip(zip_path, dest)

    # Assert — o arquivo bom entra, o symlink e pulado e registrado.
    assert "ok.txt" in res["extracted_files"]
    assert not (dest / "evil_link.txt").exists()
    nomes_pulados = {s["name"] for s in res["skipped"]}
    assert "evil_link.txt" in nomes_pulados


def test_dado_zip_com_diretorio_symlink_seguido_de_arquivo_quando_extrai_entao_arquivo_nao_escapa(tmp_path: Path):
    # Arrange — diretorio symlink apontando para fora + arquivo "dentro" dele.
    # O alvo do escape e uma pasta irma fora do dest.
    fora = tmp_path / "fora_do_dest"
    fora.mkdir()
    zip_path = tmp_path / "dir_symlink.zip"
    dest = tmp_path / "dest"
    with zipfile.ZipFile(zip_path, "w") as zf:
        _zip_member_symlink(zf, "linkdir", str(fora).replace("\\", "/"))
        zf.writestr("linkdir/pwned.txt", "deveria escapar via symlink dir")

    # Act
    res = extract_zip(zip_path, dest)

    # Assert — nada foi escrito para fora do dest.
    assert not (fora / "pwned.txt").exists()
    # A entrada symlink de diretorio foi pulada.
    nomes_pulados = {s["name"] for s in res["skipped"]}
    assert "linkdir" in nomes_pulados


# ---------------------------------------------------------------------
# Alteracao 2 — LEITURA (code_graph.build_graph)
# ---------------------------------------------------------------------

def test_dado_dir_com_arquivo_symlink_para_fora_quando_build_graph_entao_ignora_o_arquivo(tmp_path: Path):
    # Arrange — alvo .py fora da raiz; symlink .py dentro da raiz apontando pra ele.
    fora = tmp_path / "fora"
    fora.mkdir()
    alvo = fora / "secreto.py"
    alvo.write_text("def funcao_secreta():\n    return 42\n", encoding="utf-8")

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "modulo_local.py").write_text("def local():\n    pass\n", encoding="utf-8")
    link = repo / "vazado.py"
    if not _criar_symlink_arquivo(link, alvo):
        pytest.skip("symlink de arquivo indisponivel (privilegio)")

    # Act
    graph = build_graph(repo)

    # Assert — modulo local coletado; o arquivo symlink que escapa, nao.
    arquivos = {n.arquivo for n in graph.nodes if n.tipo == "module"}
    assert "modulo_local.py" in arquivos
    assert "vazado.py" not in arquivos
    funcoes = {n.nome for n in graph.nodes if n.tipo == "function"}
    assert "funcao_secreta" not in funcoes


def test_dado_dir_com_junction_de_diretorio_para_fora_quando_build_graph_entao_nao_desce_nem_coleta(tmp_path: Path):
    # Arrange — pasta externa com .py; junction dentro da raiz apontando pra ela.
    fora = tmp_path / "externo"
    fora.mkdir()
    (fora / "intruso.py").write_text("def intruso():\n    return 'x'\n", encoding="utf-8")

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "bom.py").write_text("def bom():\n    pass\n", encoding="utf-8")
    junction = repo / "atalho"
    if not _criar_junction(junction, fora):
        pytest.skip("junction/symlink de diretorio indisponivel (privilegio)")

    # Act
    graph = build_graph(repo)

    # Assert — o walk nao desceu na junction; intruso.py nunca foi coletado.
    funcoes = {n.nome for n in graph.nodes if n.tipo == "function"}
    assert "bom" in funcoes
    assert "intruso" not in funcoes


# ---------------------------------------------------------------------
# Alteracao 3 — LEITURA (local_surveyor.survey_local_directory)
# ---------------------------------------------------------------------

def test_dado_survey_sobre_dir_com_junction_externa_quando_walk_entao_arquivo_nao_entra(tmp_path: Path):
    # Arrange — pasta externa com um .py; junction interna apontando pra fora.
    fora = tmp_path / "externo_survey"
    fora.mkdir()
    (fora / "fora_de_escopo.py").write_text("x = 1\n", encoding="utf-8")

    root = tmp_path / "projeto"
    root.mkdir()
    (root / "interno.py").write_text("y = 2\n", encoding="utf-8")
    junction = root / "link_externo"
    if not _criar_junction(junction, fora):
        pytest.skip("junction/symlink de diretorio indisponivel (privilegio)")

    # Act
    survey = survey_local_directory(root)

    # Assert — apenas o arquivo interno foi contado (1), nada de fora.
    assert "error" not in survey
    assert survey["total_files"] == 1
    assert survey["code_files_by_lang"].get("python", 0) == 1


# ---------------------------------------------------------------------
# REGRESSAO ZERO — symlinks/arquivos que apontam para DENTRO continuam coletados
# ---------------------------------------------------------------------

def test_dado_dir_so_com_arquivos_internos_quando_build_graph_entao_coleta_todos(tmp_path: Path):
    # Arrange — arvore normal com subpasta; sem nada apontando pra fora.
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "a.py").write_text("def a():\n    pass\n", encoding="utf-8")
    (repo / "pkg" / "b.py").write_text("def b():\n    pass\n", encoding="utf-8")

    # Opcional: symlink interno (pra DENTRO) deve continuar sendo coletado.
    alvo_interno = repo / "pkg" / "b.py"
    link_interno = repo / "c.py"
    tem_symlink_interno = _criar_symlink_arquivo(link_interno, alvo_interno)

    # Act
    graph = build_graph(repo)

    # Assert — ambos os modulos reais aparecem (regressao zero).
    arquivos = {n.arquivo for n in graph.nodes if n.tipo == "module"}
    assert "a.py" in arquivos
    assert "pkg/b.py" in arquivos
    if tem_symlink_interno:
        # symlink que aponta para DENTRO da raiz NAO deve ser podado.
        assert "c.py" in arquivos


# ---------------------------------------------------------------------
# Alteracao 4 — INTEGRIDADE (safe_local_path nao colide via '..')
# ---------------------------------------------------------------------

def test_dado_dois_paths_distintos_quando_derivam_token_entao_nao_colidem():
    # Arrange — dois caminhos que so diferem por um componente '..'.
    # Sem normalizacao, ambos colapsariam para o mesmo token (o '..' vira
    # parte do slug e nao distingue), permitindo que dois projetos diferentes
    # gravem em `_reversa_sdd/<mesmo_token>/`.
    p1 = "D:/Projetos/app"
    p2 = "D:/Projetos/sub/../app"

    # Act
    t1 = safe_local_path(p1)
    t2 = safe_local_path(p2)

    # Assert — '..' nao pode sobreviver no token de nenhum dos dois.
    assert ".." not in t1
    assert ".." not in t2
    # E os dois paths, sendo equivalentes apos normalizar '..', podem colidir
    # (mesmo destino real); o que NAO pode e o '..' literal poluir o token.
    # Caso mais forte: paths REALMENTE distintos nao colidem.
    distinto_a = safe_local_path("D:/Projetos/foo/../bar")
    distinto_b = safe_local_path("D:/Projetos/foo/bar")
    assert distinto_a != distinto_b
