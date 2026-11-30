"""Testes TDD — Sprint 52: recuperação determinística de fonte JS via source maps.

`backend/unpackers/js_sourcemap.recover_from_sourcemaps` reconstrói a árvore de
fonte ORIGINAL a partir de arquivos `.map` que embarcam `sourcesContent`. Puro
stdlib (json), sem LLM, sem rede, sem executar o alvo. Fail-secure: `.map`
malformado é pulado; caminhos de `sources` são contidos sob o diretório de saída.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest


def _escreve_map(diretorio: Path, nome: str, sources, sources_content):
    """Cria um <nome>.js minificado + <nome>.js.map com sources/sourcesContent."""
    (diretorio / f"{nome}.js").write_text("!function(){}();", encoding="utf-8")
    mapa = {
        "version": 3,
        "file": f"{nome}.js",
        "sources": sources,
        "sourcesContent": sources_content,
        "mappings": "AAAA",
    }
    (diretorio / f"{nome}.js.map").write_text(json.dumps(mapa), encoding="utf-8")


def test_recupera_fonte_de_sourcescontent(tmp_path):
    from backend.unpackers.js_sourcemap import recover_from_sourcemaps

    src = tmp_path / "app"
    src.mkdir()
    _escreve_map(
        src, "bundle",
        sources=["src/index.js", "src/util.js"],
        sources_content=["export const x = 1;\n", "export function soma(a,b){return a+b;}\n"],
    )
    out = tmp_path / "recovered"

    res = recover_from_sourcemaps(src, out)

    assert res.ok is True
    assert res.files_recovered == 2
    idx = (out / "src" / "index.js")
    assert idx.is_file()
    assert "export const x = 1" in idx.read_text(encoding="utf-8")
    assert (out / "src" / "util.js").is_file()


def test_map_sem_sourcescontent_nao_recupera(tmp_path):
    from backend.unpackers.js_sourcemap import recover_from_sourcemaps

    src = tmp_path / "app"
    src.mkdir()
    (src / "b.js").write_text("x", encoding="utf-8")
    (src / "b.js.map").write_text(
        json.dumps({"version": 3, "sources": ["src/a.js"], "mappings": "AAAA"}),
        encoding="utf-8",
    )
    out = tmp_path / "recovered"

    res = recover_from_sourcemaps(src, out)
    assert res.ok is True
    assert res.files_recovered == 0


def test_sem_map_retorna_zero(tmp_path):
    from backend.unpackers.js_sourcemap import recover_from_sourcemaps

    src = tmp_path / "app"
    src.mkdir()
    (src / "plain.js").write_text("console.log(1)", encoding="utf-8")
    out = tmp_path / "recovered"

    res = recover_from_sourcemaps(src, out)
    assert res.ok is True
    assert res.files_recovered == 0


def test_path_traversal_em_source_nao_escapa(tmp_path):
    """Source path malicioso (../../) NÃO pode escrever fora do out_dir."""
    from backend.unpackers.js_sourcemap import recover_from_sourcemaps

    src = tmp_path / "app"
    src.mkdir()
    _escreve_map(
        src, "evil",
        sources=["../../../escapou.js", "src/ok.js"],
        sources_content=["PWNED", "const ok = true;"],
    )
    out = tmp_path / "recovered"

    res = recover_from_sourcemaps(src, out)

    # O arquivo legítimo é recuperado; o malicioso não escapa o out_dir.
    assert (out / "src" / "ok.js").is_file()
    assert not (tmp_path / "escapou.js").exists()
    assert not (tmp_path.parent / "escapou.js").exists()


def test_pula_node_modules(tmp_path):
    from backend.unpackers.js_sourcemap import recover_from_sourcemaps

    src = tmp_path / "app"
    src.mkdir()
    _escreve_map(
        src, "vendor",
        sources=["node_modules/react/index.js", "src/app.js"],
        sources_content=["// react", "const app = 1;"],
    )
    out = tmp_path / "recovered"

    res = recover_from_sourcemaps(src, out)
    assert res.files_recovered == 1
    assert (out / "src" / "app.js").is_file()
    # Fonte de dependência de terceiro não é recuperada (ruído).
    assert not any("react" in str(p) for p in out.rglob("*.js"))


def test_webpack_scheme_e_sanitizado(tmp_path):
    from backend.unpackers.js_sourcemap import recover_from_sourcemaps

    src = tmp_path / "app"
    src.mkdir()
    _escreve_map(
        src, "wp",
        sources=["webpack://meu-app/./src/main.js"],
        sources_content=["const main = 42;"],
    )
    out = tmp_path / "recovered"

    res = recover_from_sourcemaps(src, out)
    assert res.files_recovered == 1
    recuperados = list(out.rglob("main.js"))
    assert recuperados, "main.js deveria ter sido recuperado"
    assert "const main = 42" in recuperados[0].read_text(encoding="utf-8")


def test_map_malformado_e_pulado(tmp_path):
    """JSON inválido em um .map não derruba a recuperação (fail-secure)."""
    from backend.unpackers.js_sourcemap import recover_from_sourcemaps

    src = tmp_path / "app"
    src.mkdir()
    (src / "ruim.js.map").write_text("{isso não é json", encoding="utf-8")
    _escreve_map(src, "bom", sources=["src/x.js"], sources_content=["const x=1;"])
    out = tmp_path / "recovered"

    res = recover_from_sourcemaps(src, out)
    assert res.ok is True
    assert res.files_recovered == 1


def test_cap_de_arquivos_anti_dos(tmp_path):
    from backend.unpackers.js_sourcemap import recover_from_sourcemaps

    src = tmp_path / "app"
    src.mkdir()
    _escreve_map(
        src, "big",
        sources=[f"src/f{i}.js" for i in range(5)],
        sources_content=[f"const f{i}=1;" for i in range(5)],
    )
    out = tmp_path / "recovered"

    res = recover_from_sourcemaps(src, out, max_files=2)
    assert res.files_recovered <= 2
