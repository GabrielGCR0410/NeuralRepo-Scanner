"""Regressão ETAPA 3 (unpackers) — unpackers-core#5 (asar_reader + router).

Contrato do `asar_reader` (docstring do módulo): erro ESTRUTURAL -> `AsarError`;
entrada INDIVIDUAL perigosa -> pula + registra em `skipped` (NÃO levanta). Antes
da correção, uma única entrada ruim abortava a extração inteira com exceção CRUA:

  - nome inválido no Windows ('what?.md', 'a*b.js', 'a|b', 'x<y>', aspas) -> OSError;
  - NUL no nome -> ValueError; entrada '.' -> PermissionError;
  - colisão de caixa arquivo x diretório ('a' e 'A/b') -> FileExistsError;
  - offset com mais de 4300 dígitos -> ValueError (int());
  - árvore aninhada ~1000+ níveis -> RecursionError (no json.loads ou no walk).

`read_asar_package_name` ("qualquer erro -> None") levantava os mesmos erros, e o
`_rotear_electron` só capturava `AsarError` -> a task de scan_local terminava em
erro cru em vez de cair no Inventário.
"""
from __future__ import annotations

import json
import struct
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend.unpackers.asar_reader import (
    AsarError,
    build_asar,
    extract_asar,
    read_asar_package_name,
)
from backend.unpackers.router import route_local_target


def _f(conteudo: bytes) -> dict:
    return {"__content__": conteudo}


def _raw_asar(json_text: str, content: bytes = b"") -> bytes:
    """Monta um asar a partir do TEXTO do header (json.dumps não serializa 2000
    níveis de aninhamento nem ofsets absurdos de forma controlada)."""
    jb = json_text.encode("utf-8")
    pad = (-len(jb)) % 4
    header_object_size = 4 + len(jb) + pad
    header_size = 4 + header_object_size
    return struct.pack("<IIII", 4, header_size, header_object_size, len(jb)) + jb + b"\0" * pad + content


def _aninhado(niveis: int) -> str:
    """Header com `niveis` diretórios aninhados + um package.json no fundo e um
    arquivo raso no topo (que DEVE continuar extraível)."""
    fundo = '{"files":{"package.json":{"size":2,"offset":"0"}}}'
    return (
        '{"files":{"raso.js":{"size":2,"offset":"0"},"d":'
        + '{"files":{"d":' * niveis + fundo + "}}" * niveis
        + "}}"
    )


def _nomes_pulados(rel: dict) -> set[str]:
    return {s["name"] for s in rel["skipped"]}


# ---------------------------------------------------------------------
# Entradas individuais ruins são PULADAS (não levantam) e a extração segue
# ---------------------------------------------------------------------

@pytest.mark.parametrize(
    "nome", ["docs/what?.md", "a*b.js", "a|b.js", "x<y>.js", 'q"uote.js'],
    ids=["interrogacao", "asterisco", "pipe", "menor_maior", "aspas"],
)
def test_nome_invalido_no_windows_e_pulado_e_extracao_continua(tmp_path: Path, nome: str):
    # Arrange — árvore com a entrada problemática NO MEIO de entradas normais.
    arvore = {"files": {"package.json": _f(b'{"name":"x"}'), "z.js": _f(b"1")}}
    alvo = arvore["files"]
    partes = nome.split("/")
    for p in partes[:-1]:
        alvo = alvo.setdefault(p, {"files": {}})["files"]
    alvo[partes[-1]] = _f(b"q")
    asar = tmp_path / "app.asar"
    asar.write_bytes(build_asar(arvore))

    # Act — não pode levantar.
    rel = extract_asar(asar, tmp_path / "out")

    # Assert — as entradas válidas foram extraídas.
    assert (tmp_path / "out" / "z.js").read_bytes() == b"1"
    assert (tmp_path / "out" / "package.json").is_file()
    if sys.platform == "win32":
        assert nome in _nomes_pulados(rel)


def test_nomes_com_espacos_e_acentos_continuam_extraidos(tmp_path: Path):
    asar = tmp_path / "app.asar"
    asar.write_bytes(build_asar({"files": {
        "Relatório Final": {"files": {"ação é.js": _f(b"ok")}},
        "sub pasta": {"files": {"índice.md": _f(b"# t")}},
    }}))

    rel = extract_asar(asar, tmp_path / "out")

    assert rel["skipped"] == []
    assert (tmp_path / "out" / "Relatório Final" / "ação é.js").read_bytes() == b"ok"
    assert (tmp_path / "out" / "sub pasta" / "índice.md").read_bytes() == b"# t"


def test_nome_com_nul_e_pulado(tmp_path: Path):
    asar = tmp_path / "app.asar"
    asar.write_bytes(build_asar({"files": {"a\u0000b": _f(b"q"), "ok.js": _f(b"1")}}))

    rel = extract_asar(asar, tmp_path / "out")

    assert "a\u0000b" in _nomes_pulados(rel)
    assert (tmp_path / "out" / "ok.js").read_bytes() == b"1"


def test_entrada_ponto_e_pulada_sem_tocar_a_raiz_de_destino(tmp_path: Path):
    asar = tmp_path / "app.asar"
    asar.write_bytes(build_asar({"files": {".": _f(b"q"), "ok.js": _f(b"1")}}))
    dest = tmp_path / "out"

    rel = extract_asar(asar, dest)

    assert "." in _nomes_pulados(rel)
    assert dest.is_dir()
    assert (dest / "ok.js").read_bytes() == b"1"


def test_colisao_de_caixa_arquivo_x_diretorio_nao_aborta(tmp_path: Path):
    asar = tmp_path / "app.asar"
    asar.write_bytes(build_asar({"files": {
        "a": _f(b"arquivo"),
        "A": {"files": {"b": _f(b"q")}},
        "ok.js": _f(b"1"),
    }}))

    rel = extract_asar(asar, tmp_path / "out")

    assert (tmp_path / "out" / "ok.js").read_bytes() == b"1"
    # Cada entrada termina extraída OU pulada — nunca uma exceção crua.
    assert len(rel["extracted"]) + len(rel["skipped"]) == 3
    if sys.platform == "win32":  # FS case-insensitive: 'A/b' colide com o arquivo 'a'
        assert "A/b" in _nomes_pulados(rel)


def test_offset_com_milhares_de_digitos_e_pulado_e_package_name_vira_none(tmp_path: Path):
    header = json.dumps({"files": {
        "package.json": {"size": 2, "offset": "9" * 5000},
        "ok.js": {"size": 1, "offset": "2"},
    }}, separators=(",", ":"))
    asar = tmp_path / "app.asar"
    asar.write_bytes(_raw_asar(header, b"{}1"))

    rel = extract_asar(asar, tmp_path / "out")
    nome = read_asar_package_name(asar)

    assert "package.json" in _nomes_pulados(rel)
    assert (tmp_path / "out" / "ok.js").read_bytes() == b"1"
    assert nome is None


def test_arvore_profunda_que_o_json_aceita_nao_estoura_recursao(tmp_path: Path):
    # 1100 níveis: o json.loads aceita, mas um walk recursivo estourava a pilha.
    asar = tmp_path / "app.asar"
    asar.write_bytes(_raw_asar(_aninhado(1100), b"{}"))

    rel = extract_asar(asar, tmp_path / "out")

    assert (tmp_path / "out" / "raso.js").read_bytes() == b"{}"
    assert any("profundidade" in s["reason"] for s in rel["skipped"])
    assert read_asar_package_name(asar) is None


def test_arvore_profunda_demais_para_o_json_vira_asar_error(tmp_path: Path):
    # 2000 níveis: o próprio json.loads estoura -> erro ESTRUTURAL (AsarError).
    asar = tmp_path / "app.asar"
    asar.write_bytes(_raw_asar(_aninhado(2000), b"{}"))

    with pytest.raises(AsarError):
        extract_asar(asar, tmp_path / "out")
    assert read_asar_package_name(asar) is None


def test_inteiro_gigante_no_json_do_header_vira_asar_error(tmp_path: Path):
    # `size` com 5000 dígitos: o json.loads levanta ValueError -> estrutural.
    header = '{"files":{"package.json":{"size":' + "9" * 5000 + ',"offset":"0"}}}'
    asar = tmp_path / "app.asar"
    asar.write_bytes(_raw_asar(header, b"{}"))

    with pytest.raises(AsarError):
        extract_asar(asar, tmp_path / "out")
    assert read_asar_package_name(asar) is None


# ---------------------------------------------------------------------
# Router: o scan_local de um Electron com asar "ruim" não termina em erro cru
# ---------------------------------------------------------------------

def _orch(tmp_path: Path) -> MagicMock:
    orch = MagicMock()
    orch.sdd_base = tmp_path / "sdd"
    orch.sdd_base.mkdir(parents=True, exist_ok=True)
    orch.execute_full_pipeline = MagicMock(
        return_value={"status": "Sucesso", "blueprint_ok": True}
    )
    return orch


def _container(tmp_path: Path, asar_bytes: bytes) -> Path:
    cont = tmp_path / "Meu App Ç"
    (cont / "resources").mkdir(parents=True)
    (cont / "resources" / "app.asar").write_bytes(asar_bytes)
    (cont / "MeuApp.exe").write_bytes(b"MZ\x00\x00lancador")
    return cont


_SURVEY_ELECTRON = {
    "project_type": "",
    "total_files": 2,
    "binary_count": 1,
    "binaries_detected": [{"name": "MeuApp.exe", "path": "MeuApp.exe"}],
    "code_files_by_lang": {},
}


def test_router_electron_com_entrada_de_nome_invalido_roda_o_pipeline(tmp_path: Path):
    asar = build_asar({"files": {
        "package.json": _f(b'{"name":"demo"}'),
        "docs": {"files": {"what?.md": _f(b"q")}},
        "main.js": _f(b"function main() { return 1; }\n"),
    }})
    cont = _container(tmp_path, asar)
    orch = _orch(tmp_path)

    result, _token = route_local_target(str(cont), dict(_SURVEY_ELECTRON), orch, "completo")

    assert result["program_kind"] == "electron"
    assert result["status"] == "Sucesso"
    orch.execute_full_pipeline.assert_called_once()


@pytest.mark.parametrize("asar_bytes", [
    _raw_asar(_aninhado(2000), b"{}"),
    _raw_asar('{"files":{"package.json":{"size":2,"offset":"' + "9" * 5000 + '"}}}', b"{}"),
], ids=["aninhado_2000", "offset_gigante"])
def test_router_electron_com_asar_estruturalmente_ruim_cai_no_inventario(tmp_path: Path, asar_bytes: bytes):
    cont = _container(tmp_path, asar_bytes)
    orch = _orch(tmp_path)

    result, _token = route_local_target(str(cont), dict(_SURVEY_ELECTRON), orch, "completo")

    assert result["status"] == "Inventario"
    assert result["program_kind"] == "electron"
    orch.execute_full_pipeline.assert_not_called()
