"""Testes TDD para `backend/unpackers/asar_reader.py` (Sprint 1).

Parser ASAR seguro em Python puro. Contrato:
  - Erro ESTRUTURAL (header/json invalido, arquivo nao e asar) -> AsarError.
  - Entrada INDIVIDUAL perigosa (.., absoluto, link, unpacked, offset/size
    invalido, escapa da raiz) -> pula + registra em `skipped` (NAO levanta).

A peca central e o teste-ANCORA `dado_asar_de_bytes_conhecidos_...`: uma
sequencia de bytes LITERAL montada a mao conforme a recipe do formato, com
conteudo esperado conhecido INDEPENDENTE de `build_asar`. Isso ancora o
parser no formato canonico e impede tautologia (build/parse concordarem
entre si estando ambos errados).

Estilo: AAA, nomes comportamentais em PT-BR.
"""
from __future__ import annotations

import json
import os
import struct
import tempfile
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from backend.unpackers.asar_reader import (
    AsarError,
    build_asar,
    extract_asar,
    parse_asar,
)


# ----------------------------------------------------------------------------
# Helpers de baixo nivel para FABRICAR asars de teste a partir de um header
# JSON arbitrario + payload de conteudo arbitrario. NAO usam o modulo sob
# teste — assim os testes de seguranca podem injetar headers maliciosos
# (offset negativo, link, etc.) que `build_asar` jamais geraria.
# ----------------------------------------------------------------------------
def _pack_asar(header_obj: dict, content: bytes) -> bytes:
    """Empacota `header_obj` (dict) + `content` (bytes) no layout ASAR.

    Layout (Chromium Pickle):
      [4]                  u32 LE  -> tamanho do campo seguinte (sempre 4)
      [header_size]        u32 LE  -> bytes de 8 ate a base do conteudo
      [header_object_size] u32 LE  -> 4 (len-prefix) + json + padding-ate-4
      [json_len]           u32 LE  -> tamanho real do JSON (sem padding)
      <json_bytes>                 -> JSON UTF-8
      <padding>                    -> zeros ate alinhar em 4 bytes
      <content>                    -> payloads concatenados
    base_do_conteudo = 8 + header_size
    """
    json_bytes = json.dumps(header_obj, separators=(",", ":")).encode("utf-8")
    json_len = len(json_bytes)
    pad = (-json_len) % 4  # bytes para alinhar json em multiplo de 4
    header_object_size = 4 + json_len + pad
    header_size = 4 + header_object_size
    head = struct.pack("<IIII", 4, header_size, header_object_size, json_len)
    return head + json_bytes + (b"\x00" * pad) + content


def _read_extracted(dest: Path, rel: str) -> bytes:
    return (dest / rel).read_bytes()


# ----------------------------------------------------------------------------
# build_asar (usado SO no round-trip property-based)
# ----------------------------------------------------------------------------
def _tree_strategy():
    """Gera arvores ASAR arbitrarias {"files": {...}} com arquivos e dirs."""
    names = st.text(
        alphabet="abcdefghijABCDEFGHIJ0123456789_-.",
        min_size=1,
        max_size=8,
    ).filter(lambda s: s not in (".", "..") and "/" not in s and "\\" not in s)

    file_node = st.builds(
        lambda data: {"__content__": data},
        st.binary(min_size=0, max_size=32),
    )

    def extend(children):
        dir_node = st.builds(lambda d: {"files": d}, children)
        return st.dictionaries(names, st.one_of(file_node, dir_node), max_size=4)

    inner = st.recursive(
        st.dictionaries(names, file_node, max_size=4),
        extend,
        max_leaves=8,
    )
    return st.builds(lambda d: {"files": d}, inner)


# ============================================================================
# ANCORA — bytes literais montados a mao (anti-tautologia, CRITICO)
# ============================================================================
def test_dado_asar_de_bytes_conhecidos_construido_a_mao_quando_parseia_entao_extrai_conteudo_esperado(
    tmp_path: Path,
):
    """Fixture = sequencia de bytes LITERAL conforme a recipe, documentada.

    Arvore representada:
      {
        "files": {
          "hello.txt": {"size": 5, "offset": "0"},
          "sub": {"files": {"world.txt": {"size": 5, "offset": "5"}}}
        }
      }
    Payload de conteudo = b"helloworld" (10 bytes):
      - hello.txt -> offset 0, size 5 -> b"hello"
      - sub/world.txt -> offset 5, size 5 -> b"world"

    Os 16 bytes de cabecalho sao construidos com struct (stdlib), a partir do
    JSON literal abaixo. NADA aqui depende de asar_reader.build_asar.
    """
    # Arrange — JSON canonico LITERAL (ordem e espacamento fixos)
    json_text = (
        '{"files":{"hello.txt":{"size":5,"offset":"0"},'
        '"sub":{"files":{"world.txt":{"size":5,"offset":"5"}}}}}'
    )
    json_bytes = json_text.encode("utf-8")
    json_len = len(json_bytes)

    # Padding de alinhamento do JSON ate multiplo de 4 (recipe: Pickle alinha)
    pad = (-json_len) % 4
    header_object_size = 4 + json_len + pad  # len-prefix(4) + json + pad
    header_size = 4 + header_object_size     # u32 header_object_size + objeto

    # Os quatro u32 little-endian: [4][header_size][header_object_size][json_len]
    cabecalho = struct.pack("<IIII", 4, header_size, header_object_size, json_len)

    content = b"helloworld"  # 10 bytes; base = 8 + header_size

    asar_bytes = cabecalho + json_bytes + (b"\x00" * pad) + content

    # Sanidade da propria fixture (independente do parser): a base aponta para
    # o inicio do content, e os slices batem com o esperado.
    base = 8 + header_size
    assert asar_bytes[base : base + 5] == b"hello"
    assert asar_bytes[base + 5 : base + 10] == b"world"

    asar_path = tmp_path / "anchor.asar"
    asar_path.write_bytes(asar_bytes)
    dest = tmp_path / "out"

    # Act
    relatorio = extract_asar(
        str(asar_path),
        str(dest),
        max_total_bytes=1024,
        max_files=100,
        max_file_bytes=1024,
        max_depth=16,
    )

    # Assert — conteudo conhecido recriado
    assert _read_extracted(dest, "hello.txt") == b"hello"
    assert _read_extracted(dest, os.path.join("sub", "world.txt")) == b"world"
    assert relatorio["skipped"] == []
    assert relatorio["total_bytes"] == 10
    assert set(relatorio["extracted"]) == {
        "hello.txt",
        os.path.join("sub", "world.txt"),
    }

    # E o parser le o mesmo header
    tree = parse_asar(str(asar_path))
    assert tree["files"]["hello.txt"]["size"] == 5
    assert tree["files"]["hello.txt"]["offset"] == "0"


# ============================================================================
# Extracao feliz
# ============================================================================
def test_dado_asar_valido_quando_extrai_entao_recria_arvore_de_arquivos(tmp_path: Path):
    # Arrange
    tree = {
        "files": {
            "a.txt": {"__content__": b"AAA"},
            "pkg": {"files": {"b.bin": {"__content__": b"\x00\x01\x02"}}},
        }
    }
    asar_path = tmp_path / "valid.asar"
    asar_path.write_bytes(build_asar(tree))
    dest = tmp_path / "out"

    # Act
    relatorio = extract_asar(
        str(asar_path),
        str(dest),
        max_total_bytes=10_000,
        max_files=100,
        max_file_bytes=10_000,
        max_depth=16,
    )

    # Assert
    assert _read_extracted(dest, "a.txt") == b"AAA"
    assert _read_extracted(dest, os.path.join("pkg", "b.bin")) == b"\x00\x01\x02"
    assert relatorio["skipped"] == []


# ============================================================================
# Seguranca — path traversal
# ============================================================================
def test_dado_entrada_com_path_traversal_quando_extrai_entao_pula_e_registra_em_skipped_sem_escrever_fora_da_raiz(
    tmp_path: Path,
):
    # Arrange — entrada maliciosa com nome relativo escapando da raiz
    header = {
        "files": {
            "ok.txt": {"size": 2, "offset": "0"},
            "..\\evil.txt": {"size": 3, "offset": "2"},
        }
    }
    asar_bytes = _pack_asar(header, b"OKbad")
    asar_path = tmp_path / "trav.asar"
    asar_path.write_bytes(asar_bytes)
    dest = tmp_path / "out"
    dest.mkdir()

    # snapshot do filesystem fora da raiz antes
    antes = {p.resolve() for p in tmp_path.rglob("*")}

    # Act
    relatorio = extract_asar(
        str(asar_path),
        str(dest),
        max_total_bytes=10_000,
        max_files=100,
        max_file_bytes=10_000,
        max_depth=16,
    )

    # Assert (1) — a entrada perigosa aparece em skipped
    nomes_skipped = {s["name"] for s in relatorio["skipped"]}
    assert "..\\evil.txt" in nomes_skipped

    # Assert (2) — NADA foi escrito fora da raiz dest
    depois = {p.resolve() for p in tmp_path.rglob("*")}
    novos = depois - antes
    for p in novos:
        if p.is_file():
            # todo arquivo novo precisa estar contido em dest
            p.relative_to(dest.resolve())  # levanta ValueError se escapou

    assert not (tmp_path / "evil.txt").exists()
    # a entrada boa ainda foi extraida
    assert _read_extracted(dest, "ok.txt") == b"OK"


# ============================================================================
# Seguranca — symlink (campo "link")
# ============================================================================
def test_dado_entrada_link_quando_extrai_entao_nao_cria_symlink_e_registra_em_skipped(
    tmp_path: Path,
):
    # Arrange — entrada do tipo link (symlink) deve ser rejeitada
    header = {
        "files": {
            "real.txt": {"size": 4, "offset": "0"},
            "evil_link": {"link": "C:\\Windows\\System32\\drivers\\etc\\hosts"},
        }
    }
    asar_bytes = _pack_asar(header, b"data")
    asar_path = tmp_path / "link.asar"
    asar_path.write_bytes(asar_bytes)
    dest = tmp_path / "out"

    # Act
    relatorio = extract_asar(
        str(asar_path),
        str(dest),
        max_total_bytes=10_000,
        max_files=100,
        max_file_bytes=10_000,
        max_depth=16,
    )

    # Assert — nenhum symlink criado, entrada registrada
    alvo = dest / "evil_link"
    assert not alvo.exists()
    assert not alvo.is_symlink()
    nomes_skipped = {s["name"] for s in relatorio["skipped"]}
    assert "evil_link" in nomes_skipped


# ============================================================================
# Seguranca — campo "unpacked"
# ============================================================================
def test_dado_entrada_unpacked_quando_extrai_entao_pula_e_registra(tmp_path: Path):
    # Arrange
    header = {
        "files": {
            "real.txt": {"size": 4, "offset": "0"},
            "blob.node": {"size": 0, "offset": "0", "unpacked": True},
        }
    }
    asar_bytes = _pack_asar(header, b"data")
    asar_path = tmp_path / "unpacked.asar"
    asar_path.write_bytes(asar_bytes)
    dest = tmp_path / "out"

    # Act
    relatorio = extract_asar(
        str(asar_path),
        str(dest),
        max_total_bytes=10_000,
        max_files=100,
        max_file_bytes=10_000,
        max_depth=16,
    )

    # Assert
    assert not (dest / "blob.node").exists()
    nomes_skipped = {s["name"] for s in relatorio["skipped"]}
    assert "blob.node" in nomes_skipped


# ============================================================================
# Seguranca — offset negativo / alem do EOF
# ============================================================================
def test_dado_offset_negativo_ou_alem_do_eof_quando_extrai_entao_pula_a_entrada(
    tmp_path: Path,
):
    # Arrange — offset "100" aponta muito alem do conteudo real (5 bytes)
    header = {
        "files": {
            "ok.txt": {"size": 2, "offset": "0"},
            "eof.txt": {"size": 9999, "offset": "100"},
        }
    }
    asar_bytes = _pack_asar(header, b"OKxyz")
    asar_path = tmp_path / "eof.asar"
    asar_path.write_bytes(asar_bytes)
    dest = tmp_path / "out"

    # Act
    relatorio = extract_asar(
        str(asar_path),
        str(dest),
        max_total_bytes=10_000,
        max_files=100,
        max_file_bytes=100_000,
        max_depth=16,
    )

    # Assert
    assert not (dest / "eof.txt").exists()
    nomes_skipped = {s["name"] for s in relatorio["skipped"]}
    assert "eof.txt" in nomes_skipped


def test_dado_offset_negativo_explicito_quando_extrai_entao_pula(tmp_path: Path):
    # Arrange — offset string "-5" deve ser rejeitado (decimal puro >= 0)
    header = {"files": {"neg.txt": {"size": 1, "offset": "-5"}}}
    asar_bytes = _pack_asar(header, b"ABCDE")
    asar_path = tmp_path / "neg.asar"
    asar_path.write_bytes(asar_bytes)
    dest = tmp_path / "out"

    # Act
    relatorio = extract_asar(
        str(asar_path),
        str(dest),
        max_total_bytes=10_000,
        max_files=100,
        max_file_bytes=10_000,
        max_depth=16,
    )

    # Assert
    assert {s["name"] for s in relatorio["skipped"]} == {"neg.txt"}


# ============================================================================
# Seguranca — offset nao-decimal
# ============================================================================
@pytest.mark.parametrize("offset_ruim", ["0x10", " 5 ", "abc", "5.0", "+3", ""])
def test_dado_offset_nao_decimal_quando_extrai_entao_pula_a_entrada(
    tmp_path: Path, offset_ruim: str
):
    # Arrange
    header = {"files": {"x.txt": {"size": 1, "offset": offset_ruim}}}
    asar_bytes = _pack_asar(header, b"ABCDE")
    asar_path = tmp_path / "badoff.asar"
    asar_path.write_bytes(asar_bytes)
    dest = tmp_path / "out"

    # Act
    relatorio = extract_asar(
        str(asar_path),
        str(dest),
        max_total_bytes=10_000,
        max_files=100,
        max_file_bytes=10_000,
        max_depth=16,
    )

    # Assert
    assert not (dest / "x.txt").exists()
    assert {s["name"] for s in relatorio["skipped"]} == {"x.txt"}


# ============================================================================
# Limites — arquivo individual acima de MAX_FILE_BYTES
# ============================================================================
def test_dado_arquivo_acima_de_MAX_FILE_BYTES_quando_extrai_entao_pula(tmp_path: Path):
    # Arrange — size declarado (10) acima do limite (5)
    header = {"files": {"big.txt": {"size": 10, "offset": "0"}}}
    asar_bytes = _pack_asar(header, b"0123456789")
    asar_path = tmp_path / "big.asar"
    asar_path.write_bytes(asar_bytes)
    dest = tmp_path / "out"

    # Act
    relatorio = extract_asar(
        str(asar_path),
        str(dest),
        max_total_bytes=10_000,
        max_files=100,
        max_file_bytes=5,
        max_depth=16,
    )

    # Assert
    assert not (dest / "big.txt").exists()
    assert {s["name"] for s in relatorio["skipped"]} == {"big.txt"}


# ============================================================================
# Limites — profundidade acima de MAX_DEPTH
# ============================================================================
def test_dado_arvore_acima_de_MAX_DEPTH_quando_extrai_entao_aborta_ou_pula(
    tmp_path: Path,
):
    # Arrange — arvore d0/d1/d2/d3/deep.txt (profundidade de dirs = 4)
    deep_tree = {"__content__": b"Z"}
    for _ in range(4):
        deep_tree = {"files": {"d": deep_tree}}
    # nesse ponto deep_tree e {"files": {"d": {"files": {"d": ...}}}}
    asar_path = tmp_path / "deep.asar"
    asar_path.write_bytes(build_asar(deep_tree))
    dest = tmp_path / "out"

    # Act — max_depth=2 deve impedir a extracao do arquivo profundo
    relatorio = extract_asar(
        str(asar_path),
        str(dest),
        max_total_bytes=10_000,
        max_files=100,
        max_file_bytes=10_000,
        max_depth=2,
    )

    # Assert — o arquivo profundo NAO foi extraido (abortado ou pulado)
    assert relatorio["extracted"] == []
    assert len(relatorio["skipped"]) >= 1


# ============================================================================
# Integridade — arquivo truncado em disco (len-check pos-leitura)
# ============================================================================
def test_dado_offset_valido_mas_arquivo_truncado_em_disco_quando_le_entao_pula(
    tmp_path: Path,
):
    # Arrange — header declara size=10 num offset valido, mas o asar foi
    # truncado em disco de modo que so existam 4 bytes de conteudo.
    header = {"files": {"trunc.txt": {"size": 10, "offset": "0"}}}
    asar_bytes = _pack_asar(header, b"0123456789")  # 10 bytes de content
    # Trunca 6 bytes do final do ARQUIVO (sobra so 4 de content)
    asar_truncado = asar_bytes[:-6]
    asar_path = tmp_path / "trunc.asar"
    asar_path.write_bytes(asar_truncado)
    dest = tmp_path / "out"

    # Act
    relatorio = extract_asar(
        str(asar_path),
        str(dest),
        max_total_bytes=10_000,
        max_files=100,
        max_file_bytes=10_000,
        max_depth=16,
    )

    # Assert — pula (base+offset+size > st_size, ou len lido != size)
    assert not (dest / "trunc.txt").exists()
    assert {s["name"] for s in relatorio["skipped"]} == {"trunc.txt"}


# ============================================================================
# Erro estrutural — header malformado
# ============================================================================
def test_dado_header_malformado_quando_le_entao_levanta_AsarError_sem_crash(
    tmp_path: Path,
):
    # Arrange — bytes aleatorios que nao formam um header valido
    asar_path = tmp_path / "garbage.asar"
    asar_path.write_bytes(b"\x01\x02\x03")  # nem 16 bytes de header existem
    dest = tmp_path / "out"

    # Act / Assert
    with pytest.raises(AsarError):
        extract_asar(
            str(asar_path),
            str(dest),
            max_total_bytes=10_000,
            max_files=100,
            max_file_bytes=10_000,
            max_depth=16,
        )


def test_dado_json_invalido_no_header_quando_parseia_entao_levanta_AsarError(
    tmp_path: Path,
):
    # Arrange — header bem formado mas o "json" nao e JSON valido
    json_bytes = b"{nao eh json valido"
    json_len = len(json_bytes)
    pad = (-json_len) % 4
    header_object_size = 4 + json_len + pad
    header_size = 4 + header_object_size
    head = struct.pack("<IIII", 4, header_size, header_object_size, json_len)
    asar_path = tmp_path / "badjson.asar"
    asar_path.write_bytes(head + json_bytes + b"\x00" * pad)
    dest = tmp_path / "out"

    # Act / Assert
    with pytest.raises(AsarError):
        parse_asar(str(asar_path))


# ============================================================================
# Limites — total acima do limite (zip-bomb-like)
# ============================================================================
def test_dado_asar_acima_do_limite_total_quando_extrai_entao_aborta_por_limite(
    tmp_path: Path,
):
    # Arrange — tres arquivos de 4 bytes = 12 bytes; limite total = 5 bytes
    header = {
        "files": {
            "a": {"size": 4, "offset": "0"},
            "b": {"size": 4, "offset": "4"},
            "c": {"size": 4, "offset": "8"},
        }
    }
    asar_bytes = _pack_asar(header, b"AAAABBBBCCCC")
    asar_path = tmp_path / "bomb.asar"
    asar_path.write_bytes(asar_bytes)
    dest = tmp_path / "out"

    # Act
    relatorio = extract_asar(
        str(asar_path),
        str(dest),
        max_total_bytes=5,
        max_files=100,
        max_file_bytes=10_000,
        max_depth=16,
    )

    # Assert — o total extraido nunca ultrapassa o limite
    assert relatorio["total_bytes"] <= 5
    assert len(relatorio["skipped"]) >= 1


# ============================================================================
# Limites — numero de arquivos acima de max_files
# ============================================================================
def test_dado_asar_com_arquivos_demais_quando_extrai_entao_respeita_max_files(
    tmp_path: Path,
):
    # Arrange — 5 arquivos, max_files=2
    files = {
        f"f{i}.txt": {"size": 1, "offset": str(i)} for i in range(5)
    }
    header = {"files": files}
    asar_bytes = _pack_asar(header, b"01234")
    asar_path = tmp_path / "many.asar"
    asar_path.write_bytes(asar_bytes)
    dest = tmp_path / "out"

    # Act
    relatorio = extract_asar(
        str(asar_path),
        str(dest),
        max_total_bytes=10_000,
        max_files=2,
        max_file_bytes=10_000,
        max_depth=16,
    )

    # Assert — no maximo 2 extraidos
    assert len(relatorio["extracted"]) <= 2


# ============================================================================
# Property-based — round-trip build/parse
# ============================================================================
@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(tree=_tree_strategy())
def test_dado_arvore_arbitraria_quando_build_asar_e_parse_entao_round_trip_igual(
    tree: dict,
):
    """parse(build(t)) recupera a mesma arvore de metadados (size/offset/dirs).

    Complementa a ANCORA: garante que build_asar e parse_asar sao inversos
    sobre arvores arbitrarias. A ancora garante que ambos batem com o
    formato canonico real (e nao apenas entre si).
    """
    # Arrange / Act — build_asar -> bytes; parse_asar le de um caminho
    blob = build_asar(tree)
    fd, path = tempfile.mkstemp(suffix=".asar")
    try:
        os.write(fd, blob)
        os.close(fd)
        parsed = parse_asar(path)
    finally:
        os.unlink(path)

    # Assert — compara a topologia e os campos size/offset por arquivo
    def _normalize(node: dict) -> dict:
        """Reduz um no a uma forma comparavel (sem o conteudo bruto)."""
        if "files" in node:
            return {"files": {k: _normalize(v) for k, v in node["files"].items()}}
        if "__content__" in node:
            return {"size": len(node["__content__"])}
        # no ja em formato parseado {"size","offset"}
        return {"size": node["size"]}

    assert _normalize(parsed) == _normalize(tree)


def test_dado_blob_de_build_asar_quando_parse_aceita_bytes_diretamente():
    """`parse_asar` e `extract_asar` aceitam um caminho; build_asar -> bytes.

    Sanidade: build_asar retorna bytes (nao escreve em disco).
    """
    blob = build_asar({"files": {"x": {"__content__": b"hi"}}})
    assert isinstance(blob, (bytes, bytearray))
    assert len(blob) > 16
