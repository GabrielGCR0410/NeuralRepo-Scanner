"""M-21 — Atomicidade + lock compartilhado dos brokers de .md de projeto.

Cobre os três brokers que fazem read-modify-write nos arquivos .md em
``PROJECTS_PATH`` (``radar_broker``, ``roadmap_broker``, ``translate_broker``):

1. A gravação é ATÔMICA (temp + ``os.replace``) — uma falha no meio da escrita
   preserva o arquivo original intacto (nunca trunca/corrompe).
2. O ``threading.Lock`` por-caminho é COMPARTILHADO entre os três brokers
   (importam a mesma função ``lock_para_path`` de ``radar_broker``), de modo que
   gravações concorrentes no mesmo arquivo sejam serializadas (sem lost update).

Tudo offline/determinístico: nenhuma chamada de rede real. As dependências de
LLM/busca são substituídas por ``monkeypatch`` e os arquivos vivem em
``tmp_path`` — coerente com a regra air-gapped da suíte.
"""
from __future__ import annotations

import os
import threading
import time

import pytest

from backend import radar_broker, roadmap_broker, translate_broker
from backend.radar_broker import escrita_atomica, lock_para_path


# ---------------------------------------------------------------------------
# Bloco 1 — escrita_atomica
# ---------------------------------------------------------------------------
def test_escrita_atomica_grava_conteudo(tmp_path):
    """O caminho feliz grava o conteúdo exatamente como passado."""
    alvo = tmp_path / "arquivo.md"
    alvo.write_text("original", encoding="utf-8")

    escrita_atomica(str(alvo), "novo conteúdo")

    assert alvo.read_text(encoding="utf-8") == "novo conteúdo"


def test_escrita_atomica_usa_temp_e_replace(tmp_path, monkeypatch):
    """A escrita passa por um temp no MESMO diretório e finaliza com os.replace.

    Garante a propriedade que torna a gravação atômica: o conteúdo final só
    aparece no arquivo-alvo via ``os.replace`` (rename atômico na mesma
    partição), nunca por escrita direta sobre o alvo.
    """
    alvo = tmp_path / "arquivo.md"
    alvo.write_text("antigo", encoding="utf-8")

    chamadas = {}
    real_replace = os.replace

    def _spy_replace(src, dst):
        chamadas["src"] = src
        chamadas["dst"] = dst
        # O temp precisa estar no mesmo diretório do alvo (atomicidade real).
        assert os.path.dirname(os.path.abspath(src)) == os.path.dirname(os.path.abspath(dst))
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _spy_replace)

    escrita_atomica(str(alvo), "conteúdo final")

    assert chamadas["dst"] == str(alvo)
    assert chamadas["src"] != str(alvo)  # passou por um temporário distinto
    assert alvo.read_text(encoding="utf-8") == "conteúdo final"


def test_escrita_atomica_falha_no_meio_preserva_original(tmp_path, monkeypatch):
    """Se o os.replace falhar, o arquivo original permanece ÍNTEGRO.

    Simula uma queda no momento da troca (disco cheio, processo morto, etc.):
    o conteúdo antigo NÃO pode ser perdido nem truncado, e o temporário não
    pode vazar.
    """
    alvo = tmp_path / "arquivo.md"
    alvo.write_text("CONTEUDO ORIGINAL IMPORTANTE", encoding="utf-8")

    def _replace_explode(src, dst):
        raise OSError("falha simulada no replace")

    monkeypatch.setattr(os, "replace", _replace_explode)

    with pytest.raises(OSError):
        escrita_atomica(str(alvo), "conteúdo que nunca deveria persistir")

    # Original intacto.
    assert alvo.read_text(encoding="utf-8") == "CONTEUDO ORIGINAL IMPORTANTE"
    # Nenhum temporário vazado no diretório.
    restos = [p for p in os.listdir(tmp_path) if p.startswith(".broker_")]
    assert restos == []


# ---------------------------------------------------------------------------
# Bloco 2 — lock_para_path
# ---------------------------------------------------------------------------
def test_lock_mesmo_path_mesmo_objeto(tmp_path):
    """Dois pedidos para o mesmo arquivo devolvem o MESMO lock."""
    alvo = tmp_path / "x.md"
    assert lock_para_path(str(alvo)) is lock_para_path(str(alvo))


def test_lock_normaliza_path(tmp_path):
    """Variações do mesmo caminho físico mapeiam no mesmo lock.

    Garante que barra/maiúsculas/relativo não criem locks distintos para o
    mesmo arquivo (que derrotaria a serialização).
    """
    alvo = tmp_path / "y.md"
    l1 = lock_para_path(str(alvo))
    # Caminho com '.' redundante no meio — abspath/normcase devem colapsar.
    variante = os.path.join(str(tmp_path), ".", "y.md")
    l2 = lock_para_path(variante)
    assert l1 is l2


def test_lock_compartilhado_entre_os_tres_brokers(tmp_path):
    """Os três brokers usam o MESMO objeto de lock para o mesmo arquivo.

    A serialização cross-broker depende disso: como roadmap_broker e
    translate_broker importam ``lock_para_path`` de radar_broker, o lock é
    único por arquivo independente de qual broker o solicita.
    """
    alvo = str(tmp_path / "z.md")
    l_radar = radar_broker.lock_para_path(alvo)
    l_roadmap = roadmap_broker.lock_para_path(alvo)
    l_translate = translate_broker.lock_para_path(alvo)
    assert l_radar is l_roadmap is l_translate


def test_lock_serializa_read_modify_write(tmp_path):
    """Sob o lock do path, dois appends concorrentes não se perdem.

    Reproduz o cenário de lost update: cada thread faz read+concat+write. Sem
    o lock, ambas leem o mesmo estado inicial e a segunda sobrescreve a
    primeira (resultado teria só um append). Com o lock compartilhado, o
    arquivo final contém AS DUAS contribuições.
    """
    alvo = tmp_path / "concorrente.md"
    alvo.write_text("BASE\n", encoding="utf-8")
    caminho = str(alvo)

    barreira = threading.Barrier(2)

    def _append(marca: str):
        # Sincroniza o início para maximizar a janela de corrida.
        barreira.wait()
        with lock_para_path(caminho):
            with open(caminho, "r", encoding="utf-8") as f:
                atual = f.read()
            # Pausa dentro da seção crítica: sem lock, a outra thread leria o
            # estado antigo aqui e perderíamos um append.
            time.sleep(0.02)
            escrita_atomica(caminho, atual + marca + "\n")

    t1 = threading.Thread(target=_append, args=("APPEND-1",))
    t2 = threading.Thread(target=_append, args=("APPEND-2",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    final = alvo.read_text(encoding="utf-8")
    assert "BASE" in final
    assert "APPEND-1" in final
    assert "APPEND-2" in final


# ---------------------------------------------------------------------------
# Bloco 3 — integração: cada broker grava de forma atômica e segura
# ---------------------------------------------------------------------------
def _isola_projects_path(monkeypatch, modulo, novo_path):
    """Aponta o PROJECTS_PATH efetivo de um broker para um diretório de teste."""
    monkeypatch.setattr(modulo, "PROJECTS_PATH", novo_path)


def test_translate_broker_nao_trunca_em_falha(tmp_path, monkeypatch):
    """translate_broker: falha no replace preserva o .md original (era o ponto crítico).

    Antes do M-21, o broker usava ``open(path, "w")`` que truncava o arquivo
    ANTES de escrever — uma queda deixava o .md vazio. Agora a gravação é
    atômica; este teste prova que uma falha no momento da troca mantém o
    conteúdo original.
    """
    proj = tmp_path / "ProjetoX"
    proj.mkdir()
    md = proj / "Radar_de_Reaproveitamento.md"
    # Etapa 4 (brokers#11): só campos dentro de um bloco 'Repositório "N"' do
    # Verificador são traduzidos — o fixture passou a usar esse formato.
    md.write_text('Repositório "1"\nNome: Old Name\nOutra linha\n', encoding="utf-8")

    _isola_projects_path(monkeypatch, translate_broker, str(tmp_path))
    # Tradução determinística (sem rede): só prefixa "PT-".
    monkeypatch.setattr(
        translate_broker, "_translate_text_to_ptbr", lambda v: "PT-" + v
    )

    # Faz o os.replace explodir — simula falha no meio da gravação.
    def _boom(src, dst):
        raise OSError("falha simulada")

    monkeypatch.setattr(os, "replace", _boom)

    res = translate_broker.translate_existing_responses()

    # O erro foi capturado e reportado, sem propagar.
    assert any(e["path"] == str(md) for e in res.get("erros", []))
    # E o arquivo original NÃO foi truncado/corrompido.
    assert md.read_text(encoding="utf-8") == 'Repositório "1"\nNome: Old Name\nOutra linha\n'


def test_radar_broker_append_atomico(tmp_path, monkeypatch):
    """radar_broker: o append usa escrita atômica preservando o conteúdo prévio."""
    proj = tmp_path / "ProjetoY"
    proj.mkdir()
    md = proj / "Radar_de_Reaproveitamento.md"
    md.write_text("# Radar\n- [ ] busca-semantica\n", encoding="utf-8")

    _isola_projects_path(monkeypatch, radar_broker, str(tmp_path))
    # Soluções determinísticas (sem rede).
    monkeypatch.setattr(
        radar_broker,
        "_find_solutions",
        lambda feature, cb, idx, total: [
            {"nome": "RepoFake", "descricao": "desc", "url": "http://x", "stars": 1}
        ],
    )

    replaces = {"n": 0}
    real_replace = os.replace

    def _conta_replace(src, dst):
        replaces["n"] += 1
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _conta_replace)

    res = radar_broker.scan_and_process_radars()

    assert any(p["path"] == str(md) for p in res.get("processados", []))
    conteudo = md.read_text(encoding="utf-8")
    # Conteúdo original preservado + nova seção anexada.
    assert "- [ ] busca-semantica" in conteudo
    assert "Soluções do Verificador" in conteudo
    assert "RepoFake" in conteudo
    # A gravação passou por os.replace (atômica), não por append direto.
    assert replaces["n"] >= 1


def test_roadmap_broker_importa_helpers_compartilhados():
    """roadmap_broker reusa os helpers de radar_broker (mesmo lock/escrita).

    Guard de regressão: garante que o roadmap_broker continue importando
    ``escrita_atomica``/``lock_para_path`` de radar_broker (e não reimplemente
    um lock próprio que quebraria a serialização cross-broker).
    """
    assert roadmap_broker.escrita_atomica is radar_broker.escrita_atomica
    assert roadmap_broker.lock_para_path is radar_broker.lock_para_path
    assert translate_broker.escrita_atomica is radar_broker.escrita_atomica
    assert translate_broker.lock_para_path is radar_broker.lock_para_path
