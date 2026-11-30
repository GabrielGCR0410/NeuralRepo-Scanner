"""Etapa 4 (brokers_arquivos) — file_parser (upload de documentos / varredura).

Achados cobertos:

  * vcs-sources#18 — .txt era decodificado como UTF-8 com errors='ignore':
    um .txt 'Unicode' do Bloco de Notas (UTF-16 com BOM) virava texto
    intercalado de NUL (nenhuma URL achada -> 404) e ANSI/cp1252 perdia os
    acentos.
  * vcs-sources#17 — .doc (Word 97-2003, arquivo OLE) era mandado ao
    python-docx, que só lê OOXML (zip): todo .doc falhava com 'Erro ao ler
    DOCX: File is not a zip file'. Agora o erro diz o que fazer (salvar como
    .docx); um '.doc' que na verdade é OOXML continua sendo lido. A retirada
    do .doc das listas de extensões aceitas (index.html, script_v4.js,
    routers/analyze.py) é pedido cruzado.
  * vcs-sources#19 — skill em YAML frontmatter só era detectada com 'name:'
    logo após o '---' e 'description:' logo em seguida; outra ordem ou outra
    chave antes (version, license...) fazia a skill sumir.
"""
from __future__ import annotations

import codecs

import pytest

from backend import file_parser as fp

_URL = "https://github.com/psf/requests"
_TEXTO = f"Olá, ação e coração — veja: {_URL}"


# ---------------------------------------------------------------------
# vcs-sources#18 — codificação do .txt
# ---------------------------------------------------------------------
@pytest.mark.parametrize("dados", [
    _TEXTO.encode("utf-16"),                              # BOM do SO (LE no Windows)
    codecs.BOM_UTF16_LE + _TEXTO.encode("utf-16-le"),
    codecs.BOM_UTF16_BE + _TEXTO.encode("utf-16-be"),
    codecs.BOM_UTF8 + _TEXTO.encode("utf-8"),
    _TEXTO.encode("utf-8"),
], ids=["utf16", "utf16le-bom", "utf16be-bom", "utf8-bom", "utf8"])
def test_txt_unicode_decodifica_pelo_bom(dados):
    texto = fp.extract_text("notas.txt", dados)
    assert texto == _TEXTO
    assert fp.find_repo_urls(texto) == [_URL]


def test_txt_ansi_cp1252_preserva_acentos():
    # '—' (0x97) só existe no cp1252 — não é latin-1 nem UTF-8 válido.
    texto = fp.extract_text("notas.txt", _TEXTO.encode("cp1252"))
    assert texto == _TEXTO


def test_txt_com_byte_fora_do_cp1252_nao_quebra():
    # 0x81 é indefinido no cp1252: cai no latin-1 (nunca levanta).
    texto = fp.extract_text("notas.txt", b"abc \x81 " + _URL.encode())
    assert _URL in texto


# ---------------------------------------------------------------------
# vcs-sources#17 — .doc legado (OLE) x python-docx
# ---------------------------------------------------------------------
_OLE = bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 504


def test_doc_legado_ole_da_erro_claro():
    with pytest.raises(ValueError) as exc:
        fp.extract_text("relatorio.doc", _OLE)
    msg = str(exc.value)
    assert ".docx" in msg and "97-2003" in msg
    assert "zip" not in msg.lower()


def _docx_bytes(texto: str) -> bytes:
    import io

    from docx import Document
    doc = Document()
    doc.add_paragraph(texto)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_doc_que_e_ooxml_continua_lido():
    assert _URL in fp.extract_text("renomeado.doc", _docx_bytes(f"Repo: {_URL}"))


# ---------------------------------------------------------------------
# vcs-sources#19 — frontmatter YAML em qualquer ordem de chaves
# ---------------------------------------------------------------------
_CORPO = "Esta skill revisa contratos e aponta cláusulas abusivas. " * 4


def _skill(campos: str, corpo: str = _CORPO) -> str:
    return f"---\n{campos}\n---\n{corpo}\n"


@pytest.mark.parametrize("campos", [
    "name: revisor\ndescription: revisa contratos",
    "description: revisa contratos\nname: revisor",
    "version: 1\nname: revisor\ndescription: revisa contratos",
    "name: revisor\nlicense: MIT\ndescription: revisa contratos\nallowed-tools: Read",
], ids=["ordem-normal", "invertida", "chave-antes", "chaves-entre"])
def test_frontmatter_em_qualquer_ordem(campos):
    skills = fp.find_skill_blocks(_skill(campos))
    assert [s["nome"] for s in skills] == ["revisor"]
    assert skills[0]["conteudo"].startswith("---\n")
    assert "cláusulas abusivas" in skills[0]["conteudo"]


def test_varias_skills_no_mesmo_texto():
    texto = (_skill("name: a-skill\ndescription: x")
             + _skill("description: y\nversion: 2\nname: b-skill"))
    assert [s["nome"] for s in fp.find_skill_blocks(texto)] == ["a-skill", "b-skill"]


@pytest.mark.parametrize("campos", [
    "name: so-nome\nversion: 1",
    "description: so descricao",
    "title: nada",
])
def test_frontmatter_sem_name_e_description_nao_e_skill(campos):
    assert fp.find_skill_blocks(_skill(campos)) == []


def test_frontmatter_curto_demais_nao_e_skill():
    assert fp.find_skill_blocks(_skill("description: x\nname: curta", corpo="oi")) == []


def test_frontmatter_crlf_de_txt_do_windows():
    texto = _skill("description: revisa contratos\nname: revisor").replace("\n", "\r\n")
    assert [s["nome"] for s in fp.find_skill_blocks(texto)] == ["revisor"]


def test_regua_horizontal_antes_do_frontmatter_nao_esconde_a_skill():
    texto = "Notas\n---\nsó uma régua\n" + _skill("description: y\nname: depois-da-regua")
    assert [s["nome"] for s in fp.find_skill_blocks(texto)] == ["depois-da-regua"]
