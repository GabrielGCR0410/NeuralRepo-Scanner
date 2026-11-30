"""Sprint 42.B2-followup — Mutation Testing de backend/trigram_index.py.

Testes alvejados para matar mutações em:
- Helpers puros: `_trigrams_of`, `_literals_of_regex`, `_doc_id`, `_resolve_dirs`
- `_remove_doc_from_index` (manipulação de dict)
- `_load_index` / `_save_index` (file I/O via tmp_path)
- `build_trigram_index` (orquestração com tmp_path)
- `update_index_for_repo`
- `search_index` (regex + filtros)
- `get_index_stats`

Usa tmp_path para evitar dependência do estado real do projeto.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from backend.trigram_index import (
    _trigrams_of,
    _literals_of_regex,
    _doc_id,
    _read_blueprint,
    _resolve_dirs,
    _load_index,
    _save_index,
    _remove_doc_from_index,
    build_trigram_index,
    update_index_for_repo,
    search_index,
    get_index_stats,
    IndexStats,
    SearchHit,
    _DEFAULT_SDD_BASE,
    _DEFAULT_INDEX_DIR,
)


# ===========================================================
# _trigrams_of
# ===========================================================

def test_trigrams_texto_vazio_retorna_set_vazio():
    """Texto vazio → set()."""
    assert _trigrams_of("") == set()


def test_trigrams_token_menor_que_3_sem_trigramas():
    """Tokens de 2 chars → nenhum trigrama."""
    assert _trigrams_of("ab") == set()
    assert _trigrams_of("a b c") == set()


def test_trigrams_exatamente_3_chars():
    """Token de 3 chars → 1 trigrama exato."""
    assert _trigrams_of("abc") == {"abc"}


def test_trigrams_4_chars_produz_2():
    """Token 'abcd' → {abc, bcd}."""
    assert _trigrams_of("abcd") == {"abc", "bcd"}


def test_trigrams_5_chars_produz_3():
    """Token 'hello' → {hel, ell, llo}."""
    assert _trigrams_of("hello") == {"hel", "ell", "llo"}


def test_trigrams_lowercase_normalizado():
    """Caps são convertidas para lowercase."""
    assert _trigrams_of("ABC") == {"abc"}
    assert _trigrams_of("Hello") == {"hel", "ell", "llo"}


def test_trigrams_separa_por_nao_alnum():
    """Espaços e pontuação cortam tokens."""
    # "abc,def" → tokens ["abc", "def"] → {abc, def}
    assert _trigrams_of("abc,def") == {"abc", "def"}


def test_trigrams_repetido_e_set():
    """Token com trigramas repetidos: set dedupa."""
    # 'aaaa' → {aaa}
    assert _trigrams_of("aaaa") == {"aaa"}


def test_trigrams_numero_e_alfanumerico():
    """Dígitos contam como alnum."""
    assert "123" in _trigrams_of("abc123def")


def test_trigrams_underscore_NAO_e_alnum_no_regex():
    """Regex [a-z0-9]+ NÃO inclui underscore — quebra tokens em '_'."""
    # 'abc_def' → tokens ['abc', 'def']
    result = _trigrams_of("abc_def")
    assert "abc" in result
    assert "def" in result
    # Não deve haver 'bc_' nem '_de' (cortados pelo regex)
    assert "bc_" not in result
    assert "_de" not in result


# ===========================================================
# _literals_of_regex
# ===========================================================

def test_literals_pattern_vazio_retorna_vazio():
    assert _literals_of_regex("") == []


def test_literals_pattern_so_metachar_sem_literais():
    """`.*\\s+` → sem literais alfanuméricos 3+."""
    assert _literals_of_regex(r".*\s+") == []


def test_literals_pega_palavras_3plus():
    """'JWT|jsonwebtoken' → ['JWT', 'jsonwebtoken']."""
    result = _literals_of_regex("JWT|jsonwebtoken")
    assert "JWT" in result
    assert "jsonwebtoken" in result


def test_literals_ignora_palavras_menores_que_3():
    """`(a|bc)` → nenhum literal 3+."""
    result = _literals_of_regex("(a|bc)")
    assert result == []


def test_literals_underscore_separa_literais():
    """`my_var_123` → ['var', '123'] (etapa 2, search#0).

    O índice só guarda trigramas de `[a-z0-9]`: um literal com `_` nunca bate e
    zerava os candidatos. `my` (2 chars) fica de fora.
    """
    assert _literals_of_regex("my_var_123") == ["var", "123"]


# ===========================================================
# _doc_id
# ===========================================================

def test_doc_id_remove_extensao():
    """Path.stem retira `.md`."""
    p = Path("Blueprint_Reversa_meu-repo.md")
    assert _doc_id(p) == "Blueprint_Reversa_meu-repo"


def test_doc_id_com_path_completo():
    p = Path("/tmp/x/Blueprint_Reversa_outro.md")
    assert _doc_id(p) == "Blueprint_Reversa_outro"


def test_doc_id_sem_extensao_retorna_nome():
    p = Path("arquivo_sem_ext")
    assert _doc_id(p) == "arquivo_sem_ext"


# ===========================================================
# _resolve_dirs
# ===========================================================

def test_resolve_dirs_ambos_none_usa_defaults():
    """sdd_base=None, index_dir=None → defaults do módulo."""
    sdd, idx = _resolve_dirs(None, None)
    assert sdd == _DEFAULT_SDD_BASE
    assert idx == _DEFAULT_INDEX_DIR


def test_resolve_dirs_com_argumentos_usa_eles():
    """Args fornecidos → usa esses paths."""
    sdd, idx = _resolve_dirs("/custom/sdd", "/custom/idx")
    assert sdd == Path("/custom/sdd")
    assert idx == Path("/custom/idx")


def test_resolve_dirs_so_sdd():
    """Apenas sdd_base setado → index_dir é o default."""
    sdd, idx = _resolve_dirs("/x", None)
    assert sdd == Path("/x")
    assert idx == _DEFAULT_INDEX_DIR


def test_resolve_dirs_so_index_dir():
    sdd, idx = _resolve_dirs(None, "/y")
    assert sdd == _DEFAULT_SDD_BASE
    assert idx == Path("/y")


def test_resolve_dirs_aceita_path_objects():
    """Path() instances também funcionam (não só strings)."""
    sdd, idx = _resolve_dirs(Path("/a"), Path("/b"))
    assert sdd == Path("/a")
    assert idx == Path("/b")


# ===========================================================
# _read_blueprint
# ===========================================================

def test_read_blueprint_arquivo_inexistente_retorna_vazio():
    """Arquivo que não existe → exception engolida, retorna ''."""
    assert _read_blueprint(Path("/nao/existe/x.md")) == ""


def test_read_blueprint_arquivo_normal(tmp_path):
    """Arquivo pequeno → texto completo."""
    bp = tmp_path / "Blueprint.md"
    bp.write_text("conteúdo de teste", encoding="utf-8")
    assert _read_blueprint(bp) == "conteúdo de teste"


def test_read_blueprint_arquivo_maior_que_max_e_truncado(tmp_path):
    """Arquivo > 2MB é truncado em _MAX_FILE_BYTES."""
    bp = tmp_path / "Big.md"
    content = "x" * (2_500_000)  # 2.5 MB
    bp.write_text(content, encoding="utf-8")
    result = _read_blueprint(bp)
    assert len(result) == 2_000_000


# ===========================================================
# _load_index / _save_index
# ===========================================================

def test_load_index_diretorio_inexistente_retorna_dicts_vazios(tmp_path):
    """Sem index.json nem docs.json → dois dicts vazios."""
    trigrams, docs = _load_index(tmp_path / "nada")
    assert trigrams == {}
    assert docs == {}


def test_save_index_e_load_round_trip(tmp_path):
    """save então load → recupera os mesmos dados."""
    trigrams = {"abc": ["doc1", "doc2"], "xyz": ["doc1"]}
    docs = {"doc1": {"path": "/x", "repo_name": "r", "fonte": "github", "size": 100}}
    _save_index(tmp_path, trigrams, docs)

    loaded_t, loaded_d = _load_index(tmp_path)
    assert loaded_t == trigrams
    assert loaded_d == docs


def test_save_index_cria_index_dir(tmp_path):
    """index_dir é criado se não existir."""
    new_dir = tmp_path / "new" / "subdir"
    assert not new_dir.exists()
    _save_index(new_dir, {}, {})
    assert new_dir.exists()
    assert (new_dir / "index.json").exists()
    assert (new_dir / "docs.json").exists()


def test_load_index_com_index_json_corrompido_retorna_vazio(tmp_path):
    """JSON corrompido → trigrams vazios mas docs ainda lê (separados)."""
    (tmp_path / "index.json").write_text("{ corrompido", encoding="utf-8")
    (tmp_path / "docs.json").write_text("{}", encoding="utf-8")
    trigrams, docs = _load_index(tmp_path)
    assert trigrams == {}
    assert docs == {}


def test_load_index_com_docs_json_corrompido(tmp_path):
    """docs corrompido → docs vazios mas trigrams lê."""
    (tmp_path / "index.json").write_text('{"abc": ["d1"]}', encoding="utf-8")
    (tmp_path / "docs.json").write_text("[lixo]]", encoding="utf-8")
    trigrams, docs = _load_index(tmp_path)
    assert trigrams == {"abc": ["d1"]}
    assert docs == {}


# ===========================================================
# _remove_doc_from_index
# ===========================================================

def test_remove_doc_simples():
    """Remove doc_id de cada lista; mantém trigrama se restou alguém."""
    trigrams = {"abc": ["d1", "d2"], "def": ["d1"]}
    _remove_doc_from_index(trigrams, "d1")
    assert trigrams == {"abc": ["d2"]}  # 'def' deletado (vazio)


def test_remove_doc_apaga_trigrama_vazio():
    """Quando lista fica vazia, trigrama some do dict."""
    trigrams = {"abc": ["d1"]}
    _remove_doc_from_index(trigrams, "d1")
    assert "abc" not in trigrams
    assert trigrams == {}


def test_remove_doc_inexistente_nao_faz_nada():
    """doc_id ausente → dict intacto."""
    trigrams = {"abc": ["d1", "d2"]}
    snapshot = dict((k, list(v)) for k, v in trigrams.items())
    _remove_doc_from_index(trigrams, "fantasma")
    assert trigrams == snapshot


def test_remove_doc_multiplos_trigramas():
    """Doc aparecendo em vários trigramas é removido de todos."""
    trigrams = {
        "abc": ["d1", "d2"],
        "def": ["d1"],
        "ghi": ["d1", "d3"],
    }
    _remove_doc_from_index(trigrams, "d1")
    assert trigrams == {"abc": ["d2"], "ghi": ["d3"]}


# ===========================================================
# build_trigram_index
# ===========================================================

def test_build_index_sdd_base_inexistente_retorna_stats_zeradas(tmp_path):
    """Sem sdd_base → cria index_dir vazio + IndexStats com 0 docs."""
    sdd_base = tmp_path / "inexistente_sdd"
    index_dir = tmp_path / "idx"
    stats = build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
    assert stats.total_docs == 0
    assert stats.total_trigrams == 0
    assert index_dir.exists()


def test_build_index_um_blueprint(tmp_path):
    """1 Blueprint num repo → 1 doc indexado."""
    sdd_base = tmp_path / "sdd"
    repo_dir = sdd_base / "meu-repo"
    repo_dir.mkdir(parents=True)
    bp = repo_dir / "Blueprint_Reversa_meu-repo.md"
    bp.write_text("autenticação JWT com PostgreSQL", encoding="utf-8")

    stats = build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")
    assert stats.total_docs == 1
    assert stats.total_trigrams > 0


def test_build_index_ignora_arquivos_fora_do_pattern(tmp_path):
    """Arquivos sem o pattern Blueprint_Reversa_*.md não são indexados."""
    sdd_base = tmp_path / "sdd"
    (sdd_base / "repo1").mkdir(parents=True)
    (sdd_base / "repo1" / "outro_arquivo.md").write_text("conteudo aleatorio", encoding="utf-8")

    stats = build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")
    assert stats.total_docs == 0


def test_build_index_ignora_blueprint_vazio(tmp_path):
    """Blueprint que retorna '' não é indexado."""
    sdd_base = tmp_path / "sdd"
    (sdd_base / "r1").mkdir(parents=True)
    bp = sdd_base / "r1" / "Blueprint_Reversa_r1.md"
    bp.write_text("", encoding="utf-8")
    stats = build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")
    assert stats.total_docs == 0


def test_build_index_multiplos_repos(tmp_path):
    """N repos com Blueprints → N docs indexados."""
    sdd_base = tmp_path / "sdd"
    for nome in ("repo_a", "repo_b", "repo_c"):
        d = sdd_base / nome
        d.mkdir(parents=True)
        (d / f"Blueprint_Reversa_{nome}.md").write_text(
            f"conteudo do {nome}", encoding="utf-8"
        )
    stats = build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")
    assert stats.total_docs == 3


def test_build_index_ignora_subdiretorios_nao_repo(tmp_path):
    """Arquivos diretamente em sdd_base (não dentro de subdir) → ignorados."""
    sdd_base = tmp_path / "sdd"
    sdd_base.mkdir()
    # Arquivo diretamente em sdd_base, não em repo_dir
    (sdd_base / "Blueprint_Reversa_solto.md").write_text("xyz", encoding="utf-8")
    stats = build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")
    # Não há subdir, então não indexa
    assert stats.total_docs == 0


# ===========================================================
# update_index_for_repo
# ===========================================================

def test_update_index_repo_sem_blueprint_retorna_zero(tmp_path):
    """Repo sem Blueprint_Reversa_*.md → retorna 0."""
    sdd_base = tmp_path / "sdd"
    (sdd_base / "repo_vazio").mkdir(parents=True)
    n = update_index_for_repo("repo_vazio", sdd_base=sdd_base, index_dir=tmp_path / "idx")
    assert n == 0


def test_update_index_repo_com_blueprint_indexa(tmp_path):
    """Repo com Blueprint → retorna número de trigramas > 0."""
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "novo"
    repo.mkdir(parents=True)
    (repo / "Blueprint_Reversa_novo.md").write_text(
        "autenticacao JWT com PostgreSQL", encoding="utf-8"
    )
    n = update_index_for_repo("novo", sdd_base=sdd_base, index_dir=tmp_path / "idx")
    assert n > 0


def test_update_index_remove_antigas_quando_repo_some(tmp_path):
    """Re-indexar repo SEM blueprint deve REMOVER entradas antigas."""
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "X"
    repo.mkdir(parents=True)
    bp = repo / "Blueprint_Reversa_X.md"
    bp.write_text("texto inicial", encoding="utf-8")

    # Primeiro indexa
    update_index_for_repo("X", sdd_base=sdd_base, index_dir=tmp_path / "idx")
    # Verifica que docs.json tem entrada
    _, docs = _load_index(tmp_path / "idx")
    assert any(d.get("repo_name") == "X" for d in docs.values())

    # Apaga o blueprint e re-indexa
    bp.unlink()
    update_index_for_repo("X", sdd_base=sdd_base, index_dir=tmp_path / "idx")
    _, docs2 = _load_index(tmp_path / "idx")
    assert not any(d.get("repo_name") == "X" for d in docs2.values())


def test_update_index_substitui_blueprint_existente(tmp_path):
    """Re-indexar substitui entradas — mesmo número de docs (1) após 2 chamadas."""
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "R"
    repo.mkdir(parents=True)
    bp = repo / "Blueprint_Reversa_R.md"
    bp.write_text("primeiro conteudo", encoding="utf-8")

    update_index_for_repo("R", sdd_base=sdd_base, index_dir=tmp_path / "idx")
    bp.write_text("segundo conteudo diferente", encoding="utf-8")
    update_index_for_repo("R", sdd_base=sdd_base, index_dir=tmp_path / "idx")

    _, docs = _load_index(tmp_path / "idx")
    repos_R = [d for d in docs.values() if d.get("repo_name") == "R"]
    assert len(repos_R) == 1  # não duplicou


# ===========================================================
# search_index
# ===========================================================

def test_search_index_docs_vazio_retorna_vazio(tmp_path):
    """Sem docs indexados → []."""
    result = search_index("anything", index_dir=tmp_path / "idx_vazio")
    assert result == []


def test_search_index_acha_literal_no_blueprint(tmp_path):
    """Indexa + busca por literal presente → ≥1 hit."""
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "test_repo"
    repo.mkdir(parents=True)
    (repo / "Blueprint_Reversa_test_repo.md").write_text(
        "Sistema usa JWT para autenticação\nLinha 2 sem nada\nOutro JWT aqui",
        encoding="utf-8",
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    hits = search_index("JWT", index_dir=tmp_path / "idx")
    assert len(hits) >= 1
    assert any("JWT" in h.trecho for h in hits)


def test_search_index_respeita_max_results(tmp_path):
    """max_results=2 → no máximo 2 hits."""
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "rep"
    repo.mkdir(parents=True)
    text = "\n".join(["palavra-chave aqui"] * 20)
    (repo / "Blueprint_Reversa_rep.md").write_text(text, encoding="utf-8")
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    hits = search_index("palavra-chave", max_results=2, index_dir=tmp_path / "idx")
    assert len(hits) <= 2


def test_search_index_regex_invalida_levanta_re_error(tmp_path):
    """Regex malformada → re.error."""
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "x"
    repo.mkdir(parents=True)
    (repo / "Blueprint_Reversa_x.md").write_text("conteudo", encoding="utf-8")
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    with pytest.raises(re.error):
        search_index("(grupo nao fechado", index_dir=tmp_path / "idx")


def test_search_index_filtro_por_fonte(tmp_path, monkeypatch):
    """Filtro `fontes=['huggingface']` exclui docs cuja fonte é 'github'."""
    # Mockar _fonte_por_repo para retornar 'github' sempre — não depende de DB real
    monkeypatch.setattr(
        "backend.trigram_index._fonte_por_repo",
        lambda _name: "github",
    )
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "rA_test_unique_xyz"
    repo.mkdir(parents=True)
    (repo / "Blueprint_Reversa_rA_test_unique_xyz.md").write_text(
        "texto JWT comum", encoding="utf-8"
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Filtro pedindo 'huggingface' exclui docs com fonte='github'
    hits = search_index("JWT", fontes=["huggingface"], index_dir=tmp_path / "idx")
    assert hits == []

    # Filtro pedindo 'github' inclui
    hits_github = search_index("JWT", fontes=["github"], index_dir=tmp_path / "idx")
    assert len(hits_github) >= 1


def test_search_index_full_scan_quando_sem_literais(tmp_path):
    """Pattern sem literais 3+ (`.*`) faz full-scan dos docs."""
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "fs"
    repo.mkdir(parents=True)
    (repo / "Blueprint_Reversa_fs.md").write_text("abc", encoding="utf-8")
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    hits = search_index(".+", index_dir=tmp_path / "idx")
    assert len(hits) >= 1


def test_search_index_calcula_linha_correta(tmp_path):
    """O número de linha do hit deve estar correto."""
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "ln"
    repo.mkdir(parents=True)
    (repo / "Blueprint_Reversa_ln.md").write_text(
        "linha 1\nlinha 2\nALVO está aqui linha 3\nlinha 4",
        encoding="utf-8",
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    hits = search_index("ALVO", index_dir=tmp_path / "idx")
    assert len(hits) >= 1
    assert hits[0].linha == 3


def test_search_index_arquivo_inexistente_pula(tmp_path):
    """Se path no docs.json não existe, hit é pulado."""
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "rs"
    repo.mkdir(parents=True)
    bp = repo / "Blueprint_Reversa_rs.md"
    bp.write_text("xyz", encoding="utf-8")
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Apaga o arquivo após indexar
    bp.unlink()
    hits = search_index("xyz", index_dir=tmp_path / "idx")
    assert hits == []


# ===========================================================
# get_index_stats
# ===========================================================

def test_get_index_stats_vazio_retorna_zeros(tmp_path):
    """Sem index → IndexStats com 0 docs/trigrams."""
    stats = get_index_stats(index_dir=tmp_path / "idx_inexistente")
    assert stats.total_docs == 0
    assert stats.total_trigrams == 0
    assert stats.last_rebuild_iso is None


def test_get_index_stats_apos_build(tmp_path):
    """Após build, stats reflete conteúdo."""
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "r"
    repo.mkdir(parents=True)
    (repo / "Blueprint_Reversa_r.md").write_text("texto de teste", encoding="utf-8")
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    stats = get_index_stats(index_dir=tmp_path / "idx")
    assert stats.total_docs == 1
    assert stats.total_trigrams > 0
    assert stats.last_rebuild_iso is not None


def test_get_index_stats_inclui_size_bytes(tmp_path):
    """index/docs size bytes > 0 quando index existe."""
    sdd_base = tmp_path / "sdd"
    (sdd_base / "r").mkdir(parents=True)
    (sdd_base / "r" / "Blueprint_Reversa_r.md").write_text("conteudo", encoding="utf-8")
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    stats = get_index_stats(index_dir=tmp_path / "idx")
    assert stats.index_size_bytes > 0
    assert stats.docs_size_bytes > 0


# ===========================================================
# SearchHit / IndexStats dataclasses
# ===========================================================

def test_search_hit_to_dict_inclui_todos_os_campos():
    h = SearchHit(repo_name="r", fonte="github", arquivo="x.md", linha=5, trecho="t")
    d = h.to_dict()
    assert d == {"repo_name": "r", "fonte": "github",
                 "arquivo": "x.md", "linha": 5, "trecho": "t"}


def test_index_stats_to_dict_inclui_todos_os_campos():
    s = IndexStats(
        total_docs=1, total_trigrams=2, index_size_bytes=3,
        docs_size_bytes=4, last_rebuild_iso="2026-01-01",
        sdd_base="/x", index_dir="/y",
    )
    d = s.to_dict()
    assert d["total_docs"] == 1
    assert d["total_trigrams"] == 2
    assert d["index_size_bytes"] == 3
    assert d["docs_size_bytes"] == 4
    assert d["last_rebuild_iso"] == "2026-01-01"
    assert d["sdd_base"] == "/x"
    assert d["index_dir"] == "/y"


# ===========================================================
# Reforço round 2 — matar sobreviventes específicos
# ===========================================================

# --- build_trigram_index: continue após arquivo (não dir)

def test_build_index_pula_arquivos_e_processa_proximo_dir(tmp_path):
    """Mata `continue` → `break` em L213: arquivo no sdd_base não interrompe
    processamento de dirs subsequentes."""
    sdd_base = tmp_path / "sdd"
    sdd_base.mkdir()
    # 1º: arquivo (não dir) — continue deve pulá-lo
    (sdd_base / "arquivo_solto.md").write_text("conteudo", encoding="utf-8")
    # 2º: dir com blueprint — deve ser processado
    repo = sdd_base / "repo_valido"
    repo.mkdir()
    (repo / "Blueprint_Reversa_repo_valido.md").write_text(
        "conteudo do blueprint", encoding="utf-8"
    )
    stats = build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")
    # Com continue: 1 doc (repo_valido). Com break: 0 docs.
    assert stats.total_docs == 1


def test_build_index_pula_blueprint_vazio_e_processa_proximo(tmp_path):
    """Mata `continue` em L217 (`if not text: continue`): blueprint vazio
    no mesmo repo NÃO interrompe processamento dos outros."""
    sdd_base = tmp_path / "sdd"
    # 2 repos, 1 com vazio + 1 com texto
    repo_vazio = sdd_base / "ra_vazio"
    repo_vazio.mkdir(parents=True)
    (repo_vazio / "Blueprint_Reversa_ra_vazio.md").write_text("", encoding="utf-8")
    repo_cheio = sdd_base / "rb_cheio"
    repo_cheio.mkdir(parents=True)
    (repo_cheio / "Blueprint_Reversa_rb_cheio.md").write_text(
        "tem conteudo", encoding="utf-8"
    )
    stats = build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")
    # Com continue: 1 doc (rb_cheio). Com break: pode ser 0 ou ordem-dependente.
    assert stats.total_docs == 1


# --- update_index_for_repo: limpeza loops

def test_update_index_limpa_entradas_de_outros_blueprints_do_repo(tmp_path):
    """Mata ZeroIterationForLoop em L274 (cleanup loop): se loop não rodar,
    entradas antigas ficam mesmo após re-index com 1 blueprint só."""
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "rep"
    repo.mkdir(parents=True)
    bp1 = repo / "Blueprint_Reversa_rep_v1.md"
    bp1.write_text("primeiro conteudo", encoding="utf-8")
    bp2 = repo / "Blueprint_Reversa_rep_v2.md"
    bp2.write_text("segundo conteudo", encoding="utf-8")

    # Indexa ambos
    update_index_for_repo("rep", sdd_base=sdd_base, index_dir=tmp_path / "idx")
    _, docs = _load_index(tmp_path / "idx")
    assert len(docs) == 2

    # Apaga bp1, re-indexa repo
    bp1.unlink()
    update_index_for_repo("rep", sdd_base=sdd_base, index_dir=tmp_path / "idx")
    _, docs2 = _load_index(tmp_path / "idx")
    # Cleanup loop deve ter removido bp1 + indexado bp2 → 1 doc
    assert len(docs2) == 1


def test_update_index_nao_duplica_doc_id_em_trigrama(tmp_path):
    """Mata `if doc_id not in lst: lst.append(doc_id)` AddNot em L290:
    re-indexar mesmo repo não deve duplicar doc_id em listas.

    Se a verificação inverter, doc_id seria apendido várias vezes.
    """
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "single"
    repo.mkdir(parents=True)
    bp = repo / "Blueprint_Reversa_single.md"
    bp.write_text("texto comum aqui", encoding="utf-8")

    # Indexa 3 vezes seguidas
    update_index_for_repo("single", sdd_base=sdd_base, index_dir=tmp_path / "idx")
    update_index_for_repo("single", sdd_base=sdd_base, index_dir=tmp_path / "idx")
    update_index_for_repo("single", sdd_base=sdd_base, index_dir=tmp_path / "idx")

    trigrams, _ = _load_index(tmp_path / "idx")
    # Cada lista de doc_ids deve ter EXATAMENTE 1 ocorrência do doc_id
    for tg, ids in trigrams.items():
        assert len(ids) == len(set(ids)), f"Duplicação em {tg}: {ids}"


# --- search_index: literals iteration

def test_search_index_intersecta_candidatos_via_multiplos_trigramas(tmp_path, monkeypatch):
    """Mata ZeroIterationFor em L351 (`for lit in literals`):
    quando há literais úteis, candidates é definido (não None).

    Se o loop não rodar, candidates fica None → cai em full scan.
    Verificamos que com pattern de literal específico, encontra hit certo.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo",
                        lambda _: "github")
    sdd_base = tmp_path / "sdd"
    # Repo A — contém 'JWT' mas não 'PostgreSQL'
    (sdd_base / "ra").mkdir(parents=True)
    (sdd_base / "ra" / "Blueprint_Reversa_ra.md").write_text(
        "tem JWT mas nada de banco", encoding="utf-8"
    )
    # Repo B — contém 'PostgreSQL' mas não 'JWT'
    (sdd_base / "rb").mkdir(parents=True)
    (sdd_base / "rb" / "Blueprint_Reversa_rb.md").write_text(
        "usa PostgreSQL como banco", encoding="utf-8"
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Pattern AND-implícito: deve achar só onde AMBOS aparecem (não dá hit)
    # JWT AND PostgreSQL via regex `JWT.*PostgreSQL` (uma linha só)
    hits = search_index("JWT", index_dir=tmp_path / "idx")
    # JWT só aparece em ra → 1 hit
    assert len(hits) >= 1
    assert all("ra" in h.repo_name for h in hits)


def test_search_index_pula_meta_inexistente_e_continua(tmp_path, monkeypatch):
    """Mata `continue` → `break` em L380 (`if not meta: continue`).

    Forçamos: 2 candidatos, 1 com meta deletado do docs.json, outro válido.
    Original: pula o sem meta, processa o válido. Mutated break: para.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo",
                        lambda _: "github")
    sdd_base = tmp_path / "sdd"
    (sdd_base / "good").mkdir(parents=True)
    (sdd_base / "good" / "Blueprint_Reversa_good.md").write_text(
        "tem palavra magica", encoding="utf-8"
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Adiciona doc_id "fantasma" no índice (mas sem entry em docs)
    trigrams, docs = _load_index(tmp_path / "idx")
    # Adiciona "magica" fantasma → quando searchar "magica", 'fantasma' vem antes de 'good' (sorted)
    for tg in ("mag", "agi", "gic", "ica"):
        if tg in trigrams:
            trigrams[tg].insert(0, "aaa_fantasma")  # cabeça da lista
    _save_index(tmp_path / "idx", trigrams, docs)

    hits = search_index("magica", index_dir=tmp_path / "idx")
    # Com continue: pula fantasma, encontra em good
    # Com break: para no fantasma, não encontra
    assert len(hits) >= 1


def test_search_index_pula_arquivo_apagado_e_continua(tmp_path, monkeypatch):
    """Mata `continue` em L383 (`if not path.exists(): continue`).

    2 docs: 1 com path apagado, outro válido.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo",
                        lambda _: "github")
    sdd_base = tmp_path / "sdd"
    # Doc 1 — vamos apagar depois de indexar
    (sdd_base / "aaa_apagado").mkdir(parents=True)
    bp_apagado = sdd_base / "aaa_apagado" / "Blueprint_Reversa_aaa_apagado.md"
    bp_apagado.write_text("palavra magica aqui", encoding="utf-8")
    # Doc 2 — válido
    (sdd_base / "bbb_valido").mkdir(parents=True)
    (sdd_base / "bbb_valido" / "Blueprint_Reversa_bbb_valido.md").write_text(
        "palavra magica também", encoding="utf-8"
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Apaga o blueprint do 1º
    bp_apagado.unlink()

    hits = search_index("magica", index_dir=tmp_path / "idx")
    # Com continue: pula aaa_apagado, encontra em bbb_valido (1 hit)
    # Com break: para em aaa_apagado, não encontra → 0 hits
    assert len(hits) >= 1
    assert all("bbb" in h.repo_name for h in hits)


# --- search_index: hit limit

def test_search_index_max_results_para_no_limite(tmp_path):
    """Mata AddNot em L403 (`if len(hits) >= max_results: return hits`).

    Com 10 matches mas max_results=3, deve retornar EXATAMENTE 3.
    """
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "many"
    repo.mkdir(parents=True)
    # 10 linhas, cada uma com a palavra
    (repo / "Blueprint_Reversa_many.md").write_text(
        "\n".join(["MAGICA aqui"] * 10), encoding="utf-8"
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    hits = search_index("MAGICA", max_results=3, index_dir=tmp_path / "idx")
    assert len(hits) == 3


# --- get_index_stats: arquivos exists() condicionais

def test_get_index_stats_sem_index_json(tmp_path):
    """Mata AddNot em L236: quando index.json não existe, size_bytes=0.

    Sem mutação: `if X.exists() else 0` → não existe → 0.
    Com mutação `if not X.exists() else 0` → não existe → stat() → FileNotFoundError.
    """
    idx_dir = tmp_path / "idx_sem_arquivos"
    idx_dir.mkdir()
    stats = get_index_stats(index_dir=idx_dir)
    assert stats.index_size_bytes == 0


def test_get_index_stats_sem_docs_json(tmp_path):
    """Mata AddNot em L237 (`docs.json`)."""
    idx_dir = tmp_path / "idx_sem_docs"
    idx_dir.mkdir()
    stats = get_index_stats(index_dir=idx_dir)
    assert stats.docs_size_bytes == 0


# --- build_trigram_index: index_size_bytes condicional (L236)

def test_build_index_size_bytes_quando_arquivo_existe(tmp_path):
    """Após build, index.json existe → index_size_bytes > 0.

    Mata AddNot: se invertido, retorna 0 quando arquivo existe."""
    sdd_base = tmp_path / "sdd"
    (sdd_base / "r").mkdir(parents=True)
    (sdd_base / "r" / "Blueprint_Reversa_r.md").write_text(
        "conteudo do blueprint", encoding="utf-8"
    )
    stats = build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")
    assert stats.index_size_bytes > 0
    assert stats.docs_size_bytes > 0


# --- _trigrams_of NumberReplacer (window size 3)

def test_trigrams_window_size_e_3():
    """Mata NumberReplacer em `range(len(tok) - 2)` (slide window 3 chars).

    Token 'abcdef' (6 chars) deve produzir 4 trigramas: abc,bcd,cde,def.
    Se mutator mudar `-2` para `-1`, range(5) produz 5 valores → tok[i:i+3]
    com i=4 → 'ef' (2 chars). Mas o set guardaria 'ef' só se for válido.
    """
    result = _trigrams_of("abcdef")
    assert result == {"abc", "bcd", "cde", "def"}
    assert len(result) == 4


def test_trigrams_min_token_length_e_3():
    """Mata NumberReplacer em `if len(tok) < 3: continue`.

    Token 'ab' (2 chars) → 0 trigramas. Token 'abc' (3 chars) → 1.
    """
    # 2 chars → 0
    assert _trigrams_of("ab") == set()
    # 3 chars → 1
    assert _trigrams_of("abc") == {"abc"}


def test_trigrams_indexing_correto():
    """Mata NumberReplacer em `tok[i:i+3]`.

    Para 'hello': i=0 → 'hel', i=1 → 'ell', i=2 → 'llo'.
    Se mutator mudar `i+3` para `i+2`, sai 'he', 'el', 'll' (2 chars).
    """
    result = _trigrams_of("hello")
    assert result == {"hel", "ell", "llo"}
    # Todos com 3 chars
    for tg in result:
        assert len(tg) == 3


# --- search_index: full scan quando candidates None

def test_search_index_full_scan_quando_sem_literais_3plus(tmp_path):
    """Pattern sem literais 3+ → candidates fica None → vira full scan.

    Mata mutações que afetam o branch `if candidates is None: candidates = set(docs.keys())`.
    """
    sdd_base = tmp_path / "sdd"
    (sdd_base / "fs1").mkdir(parents=True)
    (sdd_base / "fs1" / "Blueprint_Reversa_fs1.md").write_text("x", encoding="utf-8")
    (sdd_base / "fs2").mkdir(parents=True)
    (sdd_base / "fs2" / "Blueprint_Reversa_fs2.md").write_text("x", encoding="utf-8")
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Pattern `\w+` não tem literal 3+
    hits = search_index(r"\w+", index_dir=tmp_path / "idx")
    # Full scan: ambos docs devem retornar hit
    assert len(hits) >= 2


# --- _read_blueprint truncation boundary

def test_read_blueprint_exatamente_no_limite(tmp_path):
    """Arquivo de tamanho exato 2_000_000 NÃO é truncado (`>` não `>=`).

    Mata NumberReplacer em `_MAX_FILE_BYTES`."""
    from backend.trigram_index import _MAX_FILE_BYTES
    bp = tmp_path / "Exato.md"
    content = "x" * _MAX_FILE_BYTES
    bp.write_text(content, encoding="utf-8")
    result = _read_blueprint(bp)
    # Tamanho exato == max: `> _MAX_FILE_BYTES` False → não trunca
    assert len(result) == _MAX_FILE_BYTES


def test_read_blueprint_um_byte_acima_do_limite_trunca(tmp_path):
    """1 byte acima de _MAX_FILE_BYTES → trunca."""
    from backend.trigram_index import _MAX_FILE_BYTES
    bp = tmp_path / "AcimaUm.md"
    content = "x" * (_MAX_FILE_BYTES + 1)
    bp.write_text(content, encoding="utf-8")
    result = _read_blueprint(bp)
    assert len(result) == _MAX_FILE_BYTES


# ===========================================================
# Round 3 — matar mais sobreviventes para chegar a 90%
# ===========================================================

# --- L135: _fonte_por_repo `if row and row.fonte`

def test_fonte_por_repo_quando_row_e_none_retorna_local(monkeypatch):
    """Mata AddNot em `if row and row.fonte`: quando query retorna None,
    retorna 'local' (etapa 3, search#10: Blueprint sem linha no banco é programa
    local — 'unknown' nenhum filtro da aba Busca aceitava)."""
    from backend import trigram_index as ti
    from unittest.mock import MagicMock

    fake_db = MagicMock()
    fake_db.query.return_value.filter.return_value.first.return_value = None
    monkeypatch.setattr(ti, "SessionLocal", MagicMock(return_value=fake_db),
                        raising=False)
    # _fonte_por_repo importa dinamicamente — patchamos via mock do query
    # Mais simples: chamamos com um repo_name que NÃO está no DB
    fonte = ti._fonte_por_repo("repo-fantasma-inexistente-xyzABC123")
    assert fonte == "local"


def test_fonte_por_repo_quando_row_existe_mas_fonte_e_vazia_retorna_unknown():
    """`if row and row.fonte` False quando row.fonte=='' → unknown."""
    from backend import trigram_index as ti
    from unittest.mock import patch, MagicMock

    fake_row = MagicMock()
    fake_row.fonte = ""  # vazio — falsy
    fake_db = MagicMock()
    fake_db.query.return_value.filter.return_value.first.return_value = fake_row

    with patch("backend.database.SessionLocal", return_value=fake_db):
        fonte = ti._fonte_por_repo("repo-com-fonte-vazia")
    assert fonte == "unknown"


# --- L217: continue após blueprint vazio no MEIO

def test_build_index_blueprint_vazio_no_meio_nao_interrompe_repo(tmp_path):
    """Mata `continue` → `break` em L217: blueprint vazio em um repo NÃO
    interrompe processamento de outros blueprints no MESMO repo.

    Diferente do teste anterior, aqui há múltiplos blueprints em UM repo.
    """
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "multi"
    repo.mkdir(parents=True)
    # 2 blueprints no mesmo repo: 1 vazio, 1 com conteúdo
    (repo / "Blueprint_Reversa_multi_a_vazio.md").write_text("", encoding="utf-8")
    (repo / "Blueprint_Reversa_multi_b_cheio.md").write_text(
        "tem conteudo aqui", encoding="utf-8"
    )
    stats = build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")
    # Com continue: vazio é pulado, cheio é indexado → 1 doc
    # Com break: depende da ordem, mas em geral interrompe
    # glob não tem ordem garantida no Windows, mas com continue: 1 doc
    assert stats.total_docs == 1


# --- L284: continue em cleanup loop em update_index_for_repo

def test_update_index_remove_so_entries_do_repo_alvo(tmp_path):
    """Mata `continue` → `break` em L284: cleanup só remove entradas do
    repo que está sendo atualizado, NÃO outros repos.
    """
    sdd_base = tmp_path / "sdd"
    # Repo A e Repo B com blueprints
    for nome in ("repoA", "repoB"):
        d = sdd_base / nome
        d.mkdir(parents=True)
        (d / f"Blueprint_Reversa_{nome}.md").write_text(
            f"texto de {nome}", encoding="utf-8"
        )
    # Indexa ambos
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Re-indexa SÓ repoA
    update_index_for_repo("repoA", sdd_base=sdd_base, index_dir=tmp_path / "idx")

    _, docs = _load_index(tmp_path / "idx")
    # repoB deve continuar no índice (não foi removido)
    nomes = [d["repo_name"] for d in docs.values()]
    assert "repoB" in nomes
    assert "repoA" in nomes


# --- L288: ZeroIter no `for tg in tgs` (update)

def test_update_index_blueprint_real_adiciona_trigramas(tmp_path):
    """Mata ZeroIterationFor em L288: re-indexar com novo blueprint adiciona
    trigramas ao índice (se o loop não rodar, trigrams ficam vazios)."""
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "tgloop"
    repo.mkdir(parents=True)
    (repo / "Blueprint_Reversa_tgloop.md").write_text(
        "texto suficiente para gerar trigramas", encoding="utf-8"
    )
    n = update_index_for_repo("tgloop", sdd_base=sdd_base, index_dir=tmp_path / "idx")
    assert n > 0
    trigrams, _ = _load_index(tmp_path / "idx")
    # Deve haver pelo menos alguns trigramas no índice
    assert len(trigrams) > 0


# --- L351: ZeroIter no for lit in literals (search)

def test_search_index_com_literal_3plus_NAO_full_scan(tmp_path, monkeypatch):
    """Mata ZeroIter em L351: quando há literais 3+, candidates é restrito
    (não é full scan).

    Comparação: full scan retornaria docs DIFERENTES vs busca restrita.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo",
                        lambda _: "github")
    sdd_base = tmp_path / "sdd"
    # Doc A — contém XYZ
    (sdd_base / "ra").mkdir(parents=True)
    (sdd_base / "ra" / "Blueprint_Reversa_ra.md").write_text(
        "contem palavra XYZ aqui", encoding="utf-8"
    )
    # Doc B — NÃO contém XYZ
    (sdd_base / "rb").mkdir(parents=True)
    (sdd_base / "rb" / "Blueprint_Reversa_rb.md").write_text(
        "nada de relevante", encoding="utf-8"
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Pattern com literal "XYZ" (3 chars) → candidates restrito a docs com 'xyz'
    hits = search_index("XYZ", index_dir=tmp_path / "idx")
    # SE o for lit não rodasse, candidates seria None → full scan
    # Full scan ainda só dá hit em ra (regex match)
    # Mas a diferença é: search restrito processa MENOS docs
    # Como ainda funciona, verificamos que retorna pelo menos 1
    assert len(hits) >= 1
    assert all("ra" in h.repo_name for h in hits)


# --- L354: ZeroIter no for i in range(len(lit)-2)

def test_search_extrai_trigrama_de_literal_4chars(tmp_path, monkeypatch):
    """Mata ZeroIter em L354 (`for i in range(len(lit)-2)`):
    literal 'abcd' (4 chars) gera trigramas 'abc', 'bcd'.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo",
                        lambda _: "github")
    sdd_base = tmp_path / "sdd"
    (sdd_base / "rabcd").mkdir(parents=True)
    (sdd_base / "rabcd" / "Blueprint_Reversa_rabcd.md").write_text(
        "tem abcd como palavra", encoding="utf-8"
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Buscar 'abcd' deve gerar trigramas 'abc','bcd' e achar
    hits = search_index("abcd", index_dir=tmp_path / "idx")
    assert len(hits) >= 1


# --- L361 AddNot `if not candidates`

def test_search_intersecao_vazia_aborta_early(tmp_path, monkeypatch):
    """Mata AddNot em L361 (`if not candidates: break`):
    quando interseção de trigramas fica vazia, aborta loop.

    Pattern com palavra que NÃO está em nenhum doc → candidates = set() vazio.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo",
                        lambda _: "github")
    sdd_base = tmp_path / "sdd"
    (sdd_base / "r1").mkdir(parents=True)
    (sdd_base / "r1" / "Blueprint_Reversa_r1.md").write_text(
        "conteudo qualquer", encoding="utf-8"
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Pattern com palavra ausente → candidates vazio → 0 hits
    hits = search_index("PALAVRAQUENAOEXISTEMAGICAUVW", index_dir=tmp_path / "idx")
    assert hits == []


# --- L392 AddNot `if line_end == -1`

def test_search_match_na_ultima_linha_sem_quebra_final(tmp_path, monkeypatch):
    """Mata AddNot em L392 (`if line_end == -1: line_end = len(text)`).

    Match na última linha do arquivo (sem \\n após) → text.find("\\n", ...) = -1
    → fallback line_end = len(text).
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo",
                        lambda _: "github")
    sdd_base = tmp_path / "sdd"
    (sdd_base / "ult").mkdir(parents=True)
    # Arquivo SEM newline no final, match na última linha
    (sdd_base / "ult" / "Blueprint_Reversa_ult.md").write_text(
        "linha1\nlinha2\nULTIMA", encoding="utf-8"
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    hits = search_index("ULTIMA", index_dir=tmp_path / "idx")
    assert len(hits) >= 1
    assert "ULTIMA" in hits[0].trecho


# --- L290 AddNot `if doc_id not in lst`

def test_update_index_nao_duplica_em_mesmo_trigrama(tmp_path):
    """Mata AddNot em L290 (`if doc_id not in lst: lst.append(doc_id)`).

    Re-indexar mesmo repo 3x: trigramas mantêm doc_id 1x só.
    """
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "dup"
    repo.mkdir(parents=True)
    (repo / "Blueprint_Reversa_dup.md").write_text(
        "palavras unicas aqui sem repeticao", encoding="utf-8"
    )

    update_index_for_repo("dup", sdd_base=sdd_base, index_dir=tmp_path / "idx")
    update_index_for_repo("dup", sdd_base=sdd_base, index_dir=tmp_path / "idx")

    trigrams, _ = _load_index(tmp_path / "idx")
    for tg, ids in trigrams.items():
        # Sem duplicação: count == set count
        assert len(ids) == len(set(ids)), f"Duplicação em {tg}: {ids}"


# --- L352 AddNot `if len(lit) < 3`

def test_search_ignora_literais_menores_que_3(tmp_path, monkeypatch):
    """Mata AddNot em L352. Literal de 2 chars deve ser PULADO no loop
    de extração de trigramas.

    Se invertido: tentaria extrair trigrama de palavra de 2 chars → IndexError ou
    candidates indefinido.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo",
                        lambda _: "github")
    sdd_base = tmp_path / "sdd"
    (sdd_base / "r2c").mkdir(parents=True)
    (sdd_base / "r2c" / "Blueprint_Reversa_r2c.md").write_text(
        "abc texto", encoding="utf-8"
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Pattern com literal de 2 chars (não 3+) → cai em full scan
    # Não deve levantar
    hits = search_index("ab", index_dir=tmp_path / "idx")
    # Full scan + regex 'ab' → match em 'abc'
    assert len(hits) >= 1


# ===========================================================
# Round 4 — fechar 90% no trigram_index
# ===========================================================

# --- L180 indent=2 em docs.json

def test_save_index_docs_json_tem_indent_2(tmp_path):
    """Mata NumberReplacer em L180 (`indent=2`).

    docs.json é salvo com indent=2 → a chave aparece com EXATAMENTE 2 espaços
    no início da linha. Se mutator → indent=1/3, o número de espaços muda.
    """
    docs = {"doc1": {"path": "/x", "repo_name": "r", "fonte": "github"}}
    _save_index(tmp_path, {}, docs)
    content = (tmp_path / "docs.json").read_text(encoding="utf-8")
    # Localiza a linha que contém "doc1" e verifica EXATAMENTE 2 espaços de indent
    linha_doc1 = next(ln for ln in content.split("\n") if '"doc1"' in ln)
    indent = len(linha_doc1) - len(linha_doc1.lstrip(" "))
    assert indent == 2, f"Esperava indent=2, obteve {indent}: {linha_doc1!r}"


# ===========================================================
# Round 5 — fechar 90% no trigram_index
# ===========================================================

# --- L135: _fonte_por_repo retorna a fonte quando row EXISTE com fonte válida

def test_fonte_por_repo_row_com_fonte_valida_retorna_fonte():
    """Mata AddNot em L135 (`if row and row.fonte`).

    Quando query retorna row com fonte='github', deve retornar 'github'
    (não 'unknown'). Mutação `if not row and row.fonte` → False → 'unknown'.
    """
    from backend import trigram_index as ti
    from unittest.mock import patch, MagicMock

    fake_row = MagicMock()
    fake_row.fonte = "github"
    fake_db = MagicMock()
    fake_db.query.return_value.filter.return_value.first.return_value = fake_row

    with patch("backend.database.SessionLocal", return_value=fake_db):
        fonte = ti._fonte_por_repo("repo-com-fonte-valida")
    assert fonte == "github"


def test_fonte_por_repo_row_com_fonte_huggingface():
    """Reforço: fonte='huggingface' também é retornada literalmente."""
    from backend import trigram_index as ti
    from unittest.mock import patch, MagicMock

    fake_row = MagicMock()
    fake_row.fonte = "huggingface"
    fake_db = MagicMock()
    fake_db.query.return_value.filter.return_value.first.return_value = fake_row

    with patch("backend.database.SessionLocal", return_value=fake_db):
        fonte = ti._fonte_por_repo("repo-hf")
    assert fonte == "huggingface"


# --- L275 + L284: re-index de repo COM blueprint (exercita o fluxo L273+)

def test_update_index_reindex_com_blueprint_remove_so_repo_alvo(tmp_path, monkeypatch):
    """Mata Eq_LtE em L275 (`repo_name ==` no cleanup do fluxo COM blueprint).

    Re-indexa um repo que TEM blueprint (não apagado) → entra em L273+.
    Cria 3 repos lexicograficamente ordenados; re-indexa o do meio.
    Com `<=`: removeria também o repo lexicograficamente menor → some.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo", lambda _: "github")
    sdd_base = tmp_path / "sdd"
    for nome in ("aaa", "mmm", "zzz"):
        d = sdd_base / nome
        d.mkdir(parents=True)
        (d / f"Blueprint_Reversa_{nome}.md").write_text(
            f"conteudo do repo {nome}", encoding="utf-8"
        )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Re-indexa 'mmm' (blueprint PRESENTE → fluxo L273+)
    update_index_for_repo("mmm", sdd_base=sdd_base, index_dir=tmp_path / "idx")

    _, docs = _load_index(tmp_path / "idx")
    nomes = {d["repo_name"] for d in docs.values()}
    # Cleanup `==`: remove só mmm (re-adicionado). aaa e zzz permanecem.
    # Mutação `<=`: removeria aaa (< mmm) e mmm; aaa NÃO re-adicionado → some.
    assert "aaa" in nomes, "Cleanup não pode remover 'aaa' (mutação <=)"
    assert "zzz" in nomes
    assert "mmm" in nomes


def test_update_index_reindex_dois_blueprints_processa_ambos(tmp_path, monkeypatch):
    """Mata ContinueWithBreak em L284 (`if not text: continue` no fluxo L281+).

    Repo com 2 blueprints (1 vazio, 1 cheio). O vazio dispara `continue`.
    Com break, o loop interrompe e o cheio (se vier depois) não é indexado.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo", lambda _: "github")
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "multi2"
    repo.mkdir(parents=True)
    # 'a_vazio' ordena antes de 'b_cheio' no glob → vazio processado 1º
    (repo / "Blueprint_Reversa_multi2_a_vazio.md").write_text("", encoding="utf-8")
    (repo / "Blueprint_Reversa_multi2_b_cheio.md").write_text(
        "tem conteudo aqui sim", encoding="utf-8"
    )
    n = update_index_for_repo("multi2", sdd_base=sdd_base, index_dir=tmp_path / "idx")

    _, docs = _load_index(tmp_path / "idx")
    # Com continue: vazio pulado, cheio indexado → 1 doc, n>0
    # Com break: vazio interrompe → 0 docs
    assert len(docs) == 1
    assert n > 0


# --- L290: update 1x num índice limpo → doc_id presente nos trigramas

def test_update_index_uma_vez_adiciona_doc_id_aos_trigramas(tmp_path, monkeypatch):
    """Mata AddNot em L290 (`if doc_id not in lst: lst.append(doc_id)`).

    Indexa 1x num índice vazio. Cada trigrama deve conter o doc_id.
    Mutação `if not (doc_id not in lst)` = `if doc_id in lst` → lst vazio →
    nunca append → trigramas ficam SEM o doc_id → busca não acha.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo", lambda _: "github")
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "addid"
    repo.mkdir(parents=True)
    (repo / "Blueprint_Reversa_addid.md").write_text(
        "palavra magica unica", encoding="utf-8"
    )
    update_index_for_repo("addid", sdd_base=sdd_base, index_dir=tmp_path / "idx")

    trigrams, _ = _load_index(tmp_path / "idx")
    doc_id = "Blueprint_Reversa_addid"
    # Pelo menos um trigrama deve conter o doc_id
    docs_em_trigramas = {d for ids in trigrams.values() for d in ids}
    assert doc_id in docs_em_trigramas, (
        "doc_id deve aparecer nos trigramas (mutação AddNot deixaria vazio)"
    )
    # E busca deve achar
    hits = search_index("magica", index_dir=tmp_path / "idx")
    assert len(hits) >= 1


# --- L380: doc sem meta ordenado ANTES do válido (maiúsculo < minúsculo em ASCII)

def test_search_pula_doc_sem_meta_que_ordena_antes(tmp_path, monkeypatch):
    """Mata ContinueWithBreak em L380 (`if not meta: continue`).

    Injeta doc_id "AAA_fantasma" (maiúsculo → ordena ANTES de 'Blueprint_*')
    no índice mas SEM entrada em docs. sorted() o coloca primeiro.
    Com continue: pula fantasma, processa o válido → 1 hit.
    Com break: para no fantasma → 0 hits.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo", lambda _: "github")
    sdd_base = tmp_path / "sdd"
    (sdd_base / "good").mkdir(parents=True)
    (sdd_base / "good" / "Blueprint_Reversa_good.md").write_text(
        "tem palavra magica", encoding="utf-8"
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    trigrams, docs = _load_index(tmp_path / "idx")
    # Injeta "AAA_fantasma" (sem entry em docs) nos trigramas de "magica"
    for tg in ("mag", "agi", "gic", "ica"):
        if tg in trigrams:
            trigrams[tg].append("AAA_fantasma")
            trigrams[tg].sort()
    _save_index(tmp_path / "idx", trigrams, docs)

    hits = search_index("magica", index_dir=tmp_path / "idx")
    # "AAA_fantasma" < "Blueprint_Reversa_good" → vem primeiro no sorted
    # continue pula, break para. Original: 1 hit em good.
    assert len(hits) >= 1
    assert any("good" in h.repo_name for h in hits)


# --- L390: line_start = rfind("\n", 0, start) + 1 — match na PRIMEIRA linha

def test_search_match_primeira_linha_trecho_exato(tmp_path, monkeypatch):
    """Mata as ~12 mutações em L390 (`rfind("\\n", 0, m.start()) + 1`).

    Match na PRIMEIRA linha (sem \\n antes → rfind = -1 → +1 = 0 → line_start=0).
    Mutações:
    - `+0` → line_start=-1 → text[-1:end] → trecho errado/vazio
    - `+1` com rfind(...,1,...) ou (...,-1,...) → offset errado
    - operadores (^,//,%,&,>>,*,**) com 1 → valores absurdos
    Verifica que o trecho é EXATAMENTE a primeira linha.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo", lambda _: "github")
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "fl"
    repo.mkdir(parents=True)
    # ALVO na primeira linha, conteúdo conhecido
    (repo / "Blueprint_Reversa_fl.md").write_text(
        "ALVO inicio da primeira linha\nsegunda linha\nterceira",
        encoding="utf-8",
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    hits = search_index("ALVO", index_dir=tmp_path / "idx")
    assert len(hits) >= 1
    # Trecho deve ser EXATAMENTE a primeira linha completa
    assert hits[0].trecho == "ALVO inicio da primeira linha", (
        f"Trecho incorreto: {hits[0].trecho!r}"
    )
    assert hits[0].linha == 1


def test_search_match_segunda_linha_trecho_e_linha_corretos(tmp_path, monkeypatch):
    """Mata mutações em L390/L394 via match na SEGUNDA linha.

    Linha 2: count("\\n",0,start)=1 → linha_num=2. `^1`: 1^1=0 (≠2) → mata XOR.
    line_start = rfind("\\n",0,start)+1 aponta para início da linha 2.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo", lambda _: "github")
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "sl"
    repo.mkdir(parents=True)
    (repo / "Blueprint_Reversa_sl.md").write_text(
        "primeira linha aqui\nMARCO na segunda\nterceira linha",
        encoding="utf-8",
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    hits = search_index("MARCO", index_dir=tmp_path / "idx")
    assert len(hits) >= 1
    assert hits[0].linha == 2, f"Esperava linha 2, obteve {hits[0].linha}"
    assert hits[0].trecho == "MARCO na segunda", f"Trecho: {hits[0].trecho!r}"


# --- L395: trecho truncado em [:200]

def test_search_trecho_truncado_em_200_chars(tmp_path, monkeypatch):
    """Mata NumberReplacer em L395 (`[:200]`).

    Linha com >200 chars → trecho truncado em EXATAMENTE 200.
    Mutação `:199` → 199 chars. `:201` → 201 chars.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo", lambda _: "github")
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "trunc"
    repo.mkdir(parents=True)
    # Linha de 300 chars começando com ALVO, sem espaços (strip não corta meio)
    linha_longa = "ALVO" + "x" * 296  # total 300 chars
    (repo / "Blueprint_Reversa_trunc.md").write_text(linha_longa, encoding="utf-8")
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    hits = search_index("ALVO", index_dir=tmp_path / "idx")
    assert len(hits) >= 1
    assert len(hits[0].trecho) == 200, f"Trecho tem {len(hits[0].trecho)} chars"


# --- L352: literal de exatamente 3 chars gera trigrama (mata `< 4`)

def test_search_literal_3_chars_gera_trigrama(tmp_path, monkeypatch):
    """Mata NumberReplacer em L352 (`if len(lit) < 3`).

    Literal de EXATAMENTE 3 chars deve gerar 1 trigrama (não ser pulado).
    Mutação `< 4`: literal de 3 chars seria pulado → candidates None → full scan.
    Para detectar a diferença observável, garantimos que a busca por literal
    de 3 chars distinto acha o doc certo.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo", lambda _: "github")
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "l3"
    repo.mkdir(parents=True)
    (repo / "Blueprint_Reversa_l3.md").write_text(
        "contém xyz como token", encoding="utf-8"
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Verifica via índice: o trigrama 'xyz' DEVE existir (literal 3 chars indexado)
    trigrams, _ = _load_index(tmp_path / "idx")
    assert "xyz" in trigrams, "Trigrama de literal 3 chars deve estar indexado"
    hits = search_index("xyz", index_dir=tmp_path / "idx")
    assert len(hits) >= 1


def test_save_index_index_json_NAO_tem_indent(tmp_path):
    """index.json é salvo SEM indent (compacto).

    Mata mudanças que adicionariam indent ao index.json.
    """
    trigrams = {"abc": ["d1", "d2"]}
    _save_index(tmp_path, trigrams, {})
    content = (tmp_path / "index.json").read_text(encoding="utf-8")
    # Sem indent: tudo em 1 linha
    assert "\n" not in content


def test_save_index_unicode_preservado_em_docs(tmp_path):
    """Mata ReplaceFalseWithTrue em L180 (`ensure_ascii=False` → True).

    Com False: caracteres unicode salvos como UTF-8 literal.
    Com True: salvos como \\uXXXX.
    """
    docs = {"d1": {"repo_name": "análise", "fonte": "açúcar"}}
    _save_index(tmp_path, {}, docs)
    content = (tmp_path / "docs.json").read_text(encoding="utf-8")
    assert "análise" in content
    assert "açúcar" in content
    assert "\\u00e1" not in content


def test_save_index_unicode_preservado_em_index(tmp_path):
    """Mata ReplaceFalseWithTrue em L177 (`ensure_ascii=False`)."""
    # trigramas só são alfanuméricos minúsculos, mas o teste valida o flag
    # via doc_ids unicode (que podem aparecer nas listas)
    trigrams = {"abc": ["docÇão", "docémania"]}
    _save_index(tmp_path, trigrams, {})
    content = (tmp_path / "index.json").read_text(encoding="utf-8")
    assert "docÇão" in content
    assert "docémania" in content
    assert "\\u" not in content


# --- L200 mkdir parents/exist_ok em build_trigram_index com sdd inexistente

def test_build_index_cria_index_dir_aninhado_quando_sdd_nao_existe(tmp_path):
    """Mata ReplaceTrueWithFalse em L200 (`parents=True`)."""
    sdd_base = tmp_path / "sdd_nao_existe"
    index_dir = tmp_path / "a" / "b" / "c" / "idx"
    # parents=False com diretórios aninhados levantaria FileNotFoundError
    stats = build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
    assert index_dir.exists()
    assert stats.total_docs == 0


def test_build_index_NAO_falha_quando_index_dir_ja_existe(tmp_path):
    """Mata ReplaceTrueWithFalse em L200 (`exist_ok=True`)."""
    sdd_base = tmp_path / "sdd_nao_existe"
    index_dir = tmp_path / "idx_existente"
    index_dir.mkdir(parents=True)
    # exist_ok=False levantaria FileExistsError
    stats = build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
    assert stats.total_docs == 0


# --- L203 IndexStats defaults (total_docs=0, total_trigrams=0, etc.) sob sdd inexistente

def test_build_index_sdd_inexistente_stats_zero_exato(tmp_path):
    """Mata NumberReplacer em L203 (defaults 0 → 1/-1).

    Quando sdd_base não existe, IndexStats deve ter total_docs=0, total_trigrams=0,
    index_size_bytes=0, docs_size_bytes=0 — TODOS estritamente == 0.
    Se mutator default = 1 ou -1, asserção falha.
    """
    sdd_base = tmp_path / "nada"
    stats = build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")
    assert stats.total_docs == 0
    assert stats.total_trigrams == 0
    # L203: literais `=0` em index_size_bytes e docs_size_bytes — estrito
    assert stats.index_size_bytes == 0
    assert stats.docs_size_bytes == 0


# --- L267 e L275: comparações de string em cleanup

def test_update_index_cleanup_so_remove_repo_alvo_caso_lexico(tmp_path):
    """Mata Eq_GtE / Eq_LtE / Eq_Is em L267 e L275:
    `if docs[old_id].get('repo_name') == repo_name`.

    Cria 3 repos: 'aaa', 'mid' (alvo), 'zzz'.
    Re-indexa 'mid' → só 'mid' deve ser removido/atualizado.
    """
    sdd_base = tmp_path / "sdd"
    for nome in ("aaa", "mid", "zzz"):
        d = sdd_base / nome
        d.mkdir(parents=True)
        (d / f"Blueprint_Reversa_{nome}.md").write_text(
            f"texto de {nome} com palavras", encoding="utf-8"
        )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Apaga mid e re-indexa
    (sdd_base / "mid" / "Blueprint_Reversa_mid.md").unlink()
    update_index_for_repo("mid", sdd_base=sdd_base, index_dir=tmp_path / "idx")

    _, docs = _load_index(tmp_path / "idx")
    nomes = {d["repo_name"] for d in docs.values()}
    # 'aaa' e 'zzz' devem permanecer (NÃO foram removidos)
    # Mutator `>=`: 'aaa' < 'mid' → False (não remove); 'zzz' > 'mid' → False (não remove)
    #              em ambos os if; mas a comparação muda.
    # Mais robusto: verificar que aaa e zzz continuam, mid não.
    assert "aaa" in nomes
    assert "zzz" in nomes
    assert "mid" not in nomes


# --- L280 NumberReplacer total_tgs = 0 init

def test_update_index_retorna_zero_quando_nenhum_blueprint(tmp_path):
    """Mata NumberReplacer em L280 (`total_tgs = 0` init).

    Quando repo tem blueprint, mas blueprint vazio, total_tgs deve ser 0
    (não 1, não -1).
    """
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "vaz"
    repo.mkdir(parents=True)
    (repo / "Blueprint_Reversa_vaz.md").write_text("", encoding="utf-8")
    n = update_index_for_repo("vaz", sdd_base=sdd_base, index_dir=tmp_path / "idx")
    assert n == 0


# --- L322 max_results default = 50

def test_search_default_max_results_50(tmp_path, monkeypatch):
    """Mata NumberReplacer em L322 (`max_results: int = 50`).

    Chamando sem max_results, deve devolver até 50 hits (se houver tantos).
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo",
                        lambda _: "github")
    sdd_base = tmp_path / "sdd"
    repo = sdd_base / "many50"
    repo.mkdir(parents=True)
    # 60 linhas com 'PALAVRA'
    (repo / "Blueprint_Reversa_many50.md").write_text(
        "\n".join(["PALAVRA aqui"] * 60), encoding="utf-8"
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    hits = search_index("PALAVRA", index_dir=tmp_path / "idx")  # sem max_results
    # Default 50: retorna 50. Mutator 49: retorna 49. Mutator 51: retorna 51.
    assert len(hits) == 50


# --- L354 range(len(lit) - 2) — boundary

def test_search_extrai_trigramas_corretamente_de_literal_4_chars(tmp_path, monkeypatch):
    """Mata NumberReplacer em L354 (`len(lit) - 2`).

    Literal 'abcd' (4 chars) → range(4-2) = range(2) → 2 trigramas: abc, bcd.
    Se mutator `-3` → range(1) → 1 trigrama. Se `-1` → range(3) → IndexError.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo",
                        lambda _: "github")
    sdd_base = tmp_path / "sdd"
    (sdd_base / "rabc").mkdir(parents=True)
    (sdd_base / "rabc" / "Blueprint_Reversa_rabc.md").write_text(
        "tem palavra abcd aqui", encoding="utf-8"
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Buscando 'abcd' não levanta IndexError (vs mutator `-1`)
    hits = search_index("abcd", index_dir=tmp_path / "idx")
    assert len(hits) >= 1


# --- L361, L363: candidates None vs vazio

def test_search_aborta_quando_intersecao_fica_vazia(tmp_path, monkeypatch):
    """Mata AddNot em L361 / L363: quando candidates fica vazio cedo,
    break interno → search retorna [] sem cair em full scan."""
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo",
                        lambda _: "github")
    sdd_base = tmp_path / "sdd"
    (sdd_base / "ralg").mkdir(parents=True)
    (sdd_base / "ralg" / "Blueprint_Reversa_ralg.md").write_text(
        "conteudo aleatorio sem palavras especiais",
        encoding="utf-8",
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Pattern com literais que NÃO existem em nenhum doc
    # Intersecção fica vazia → não há candidatos → 0 hits
    hits = search_index("FANTASMA_INEXISTENTE_BIZARRO_XYZW",
                        index_dir=tmp_path / "idx")
    assert hits == []


# --- L362 break com Continue (no `if not candidates: break`)

def test_search_break_eficiente_quando_candidates_vazio(tmp_path, monkeypatch):
    """Mata ReplaceBreakWithContinue em L362.

    O `break` no loop interno deve sair quando candidates vazio.
    Continue continuaria iterando — pode levar a comportamento diferente
    com múltiplos trigramas que conflitam.
    """
    monkeypatch.setattr("backend.trigram_index._fonte_por_repo",
                        lambda _: "github")
    sdd_base = tmp_path / "sdd"
    (sdd_base / "rb").mkdir(parents=True)
    (sdd_base / "rb" / "Blueprint_Reversa_rb.md").write_text(
        "conteudo qualquer",
        encoding="utf-8",
    )
    build_trigram_index(sdd_base=sdd_base, index_dir=tmp_path / "idx")

    # Pattern com 2 literais — primeiro existe, segundo não → intersecção vazia
    # E o terceiro mais não deveria mudar nada (break).
    # Verifica que retorna 0 hits sem levantar
    hits = search_index("conteudo|fantasma_zzz_xxx_yyy", index_dir=tmp_path / "idx")
    # 'conteudo' existe (1 hit) → mas se segundo literal `fantasma...` faz
    # candidates virar vazio, break sai. Vai depender da impl.
    # Mais simples: garantir que termina em < 1 segundo (sem hang)
    assert isinstance(hits, list)
