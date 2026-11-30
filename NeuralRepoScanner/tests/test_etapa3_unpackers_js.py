"""Regressão ETAPA 3 (unpackers) — pipeline JS (source map / debundlers).

unpackers-js-decomp#1: ver o bloco dos debundlers (wakaru/webcrack) no fim.

unpackers-js-decomp#5: `_rel_source_path` só tirava o drive quando a string
COMEÇAVA com ele; num `file:///C:/...` sobra '/C:/...' depois do split do
scheme, o drive ficava e o `safe_join` dava PathEscapeError -> a fonte ORIGINAL de
apps buildados no Windows era descartada em silêncio. E fontes com `?query`
(Vue SFC `Card.vue?vue&type=script&lang=ts`, Next `index.tsx?1234`) tinham '?',
inválido em nome de arquivo no Windows -> OSError -> descartadas.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import backend.unpackers.js_debundler as js_debundler
import backend.unpackers.js_wakaru as js_wakaru
from backend.unpackers.decompilers.external_tool import ToolResult
from backend.unpackers.js_sourcemap import _rel_source_path, recover_from_sourcemaps


def _mapa(pasta: Path, nome: str, sources: list[str], conteudos: list[str]) -> None:
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / f"{nome}.js").write_text("!function(){}();", encoding="utf-8")
    (pasta / f"{nome}.js.map").write_text(json.dumps({
        "version": 3, "file": f"{nome}.js", "sources": sources,
        "sourcesContent": conteudos, "mappings": "AAAA",
    }), encoding="utf-8")


@pytest.mark.parametrize("fonte,esperado", [
    ("file:///C:/Users/dev/proj/src/core/db.ts", "Users/dev/proj/src/core/db.ts"),
    ("file:///c:/Users/dev/Meu%20Projeto/src/a%C3%A7%C3%A3o.ts", "Users/dev/Meu Projeto/src/ação.ts"),
    ("file:///home/dev/proj/src/core/db.ts", "home/dev/proj/src/core/db.ts"),
    ("C:\\Users\\dev\\proj\\src\\x.ts", "Users/dev/proj/src/x.ts"),
    ("webpack:///./src/components/Card.vue?vue&type=script&lang=ts", "src/components/Card.vue"),
    ("webpack://_N_E/./pages/index.tsx?1234", "_N_E/pages/index.tsx"),
    ("webpack://meu-app/./src/main.js", "meu-app/src/main.js"),
], ids=["file_drive", "file_drive_percent", "file_posix", "backslash_drive",
        "vue_query", "next_query", "webpack_pkg"])
def test_rel_source_path_normaliza_uri_windows_e_query(fonte: str, esperado: str):
    assert _rel_source_path(fonte) == esperado


def test_recupera_fontes_windows_e_com_query(tmp_path: Path):
    src = tmp_path / "Meu App [x64]" / "resources" / "app"
    _mapa(src, "bundle", [
        "file:///C:/Users/dev/proj/src/core/db.ts",
        "webpack:///./src/components/Card.vue?vue&type=script&lang=ts",
        "webpack://_N_E/./pages/index.tsx?1234",
        "webpack:///./src/plain.js",
    ], [
        "export const db = 1;\n",
        "export default { name: 'Card' };\n",
        "export default function Home() { return null; }\n",
        "const plain = 2;\n",
    ])
    out = tmp_path / "recovered"

    res = recover_from_sourcemaps(src, out)

    assert res.ok and res.files_recovered == 4
    assert (out / "Users" / "dev" / "proj" / "src" / "core" / "db.ts").read_text(encoding="utf-8") \
        == "export const db = 1;\n"
    assert (out / "src" / "components" / "Card.vue").is_file()
    assert (out / "_N_E" / "pages" / "index.tsx").is_file()
    assert (out / "src" / "plain.js").is_file()


def test_variantes_query_do_mesmo_arquivo_nao_duplicam(tmp_path: Path):
    src = tmp_path / "app"
    _mapa(src, "sfc", [
        "webpack:///./src/Card.vue",
        "webpack:///./src/Card.vue?vue&type=script&lang=ts",
    ], ["<template/>\n<script>export default {}</script>\n", "export default {}\n"])
    out = tmp_path / "recovered"

    res = recover_from_sourcemaps(src, out)

    assert res.files_recovered == 1  # primeiro conteúdo vence (contrato do módulo)
    assert (out / "src" / "Card.vue").read_text(encoding="utf-8").startswith("<template/>")


# ---------------------------------------------------------------------
# unpackers-js-decomp#1 — colisão arquivo x subdir de saída no debundle
# ---------------------------------------------------------------------
# Cada `.js` vira o SUBDIR `out/<rel-sem-ext>/`; um arquivo sem extensão de mesmo
# nome (`bin/cli` ao lado de `bin/cli.js`, que ordena ANTES) é copiado cru para
# `out/bin/cli` como ARQUIVO -> o `sub.mkdir(exist_ok=True)` levantava
# FileExistsError fora do try, violando o "Nunca levanta" e abortando o lote.

_ARVORE_COLIDENTE = {
    "bin/cli": "#!/usr/bin/env node\nrequire('./cli.js');\n",
    "bin/cli.js": "(function(){console.log('cli')})();\n",
    "index": "launcher sem extensao\n",
    "index.js": "(function(){})();\n",
    "lib/other.js": "(function(){})();\n",
}


def _arvore(tmp_path: Path) -> Path:
    src = tmp_path / "App Ç [x64]" / "resources" / "app"
    for rel, conteudo in _ARVORE_COLIDENTE.items():
        alvo = src / rel
        alvo.parent.mkdir(parents=True, exist_ok=True)
        alvo.write_text(conteudo, encoding="utf-8")
    return src


def _fake_ferramenta(cmd, **kwargs):
    # Stand-in do wakaru/webcrack: emite 1 módulo no diretório de saída (-o).
    sub = Path(cmd[cmd.index("-o") + 1])
    sub.mkdir(parents=True, exist_ok=True)
    (sub / "mod.js").write_text("export const m = 1;\n", encoding="utf-8")
    return ToolResult(ok=True, returncode=0)


def _conferir_saida(res, out: Path) -> None:
    assert res.ok is True
    assert res.files_processed == 1                      # só lib/other.js
    assert (out / "lib" / "other" / "mod.js").is_file()
    for rel in ("bin/cli", "bin/cli.js", "index", "index.js"):
        assert (out / rel).is_file(), rel                # colisões caem p/ cópia crua


def test_wakaru_colisao_de_stem_cai_para_copia_crua_sem_levantar(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(js_wakaru, "which_tool", lambda *a, **k: "wakaru-stand-in")
    monkeypatch.setattr(js_wakaru, "run_external_tool", _fake_ferramenta)
    out = tmp_path / "wakaru"

    res = js_wakaru.debundle(_arvore(tmp_path), out)

    _conferir_saida(res, out)


def test_webcrack_colisao_de_stem_cai_para_copia_crua_sem_levantar(monkeypatch, tmp_path: Path):
    cli = tmp_path / "webcrack-cli.js"
    cli.write_text("// stand-in\n", encoding="utf-8")
    monkeypatch.setenv("WEBCRACK_CLI", str(cli))
    monkeypatch.setattr(js_debundler, "which_tool", lambda *a, **k: "node-stand-in")
    monkeypatch.setattr(js_debundler, "run_external_tool", _fake_ferramenta)
    out = tmp_path / "debundled"

    res = js_debundler.debundle(_arvore(tmp_path), out)

    _conferir_saida(res, out)
