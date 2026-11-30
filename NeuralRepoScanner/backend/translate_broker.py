import os
import re
from backend.config import PROJECTS_PATH
from backend.llm_analyzer import _translate_text_to_ptbr
# M-21: escrita atômica + lock por-path compartilhados (ver radar_broker).
# Crítico aqui: o open(path, "w") original truncava o .md ANTES de escrever —
# uma falha no meio (ou processo morto) deixaria o arquivo vazio/corrompido.
from backend.radar_broker import escrita_atomica, ler_md, lock_para_path, podar_dirs_ignorados

_PREFIXOS_TRADUZIDOS = (
    "Nome: ",
    "Descrição: ",
    "Descrição do Repositório (ou Skill): ",
)

# brokers#11 — linha que abre cada repositório nos blocos que o Verificador grava
# (radar_broker e roadmap_broker); os campos traduzíveis vêm logo abaixo dela.
_RE_REPOSITORIO = re.compile(r'^Repositório "\d+"\s*$')
# Preâmbulos/cercas que um modelo pequeno põe em volta da tradução.
_RE_SO_PREAMBULO = re.compile(
    r"(?:aqui\s+est[áa]\s+a\s+tradu[çc][ãa]o|segue\s+a\s+tradu[çc][ãa]o|tradu[çc][ãa]o|"
    r"texto\s+traduzido|here\s+is\s+the\s+translation|here'?s\s+the\s+translation|"
    r"translation|translated\s+text)[^:\n]{0,40}:",
    re.IGNORECASE,
)
_RE_PREAMBULO_INICIAL = re.compile(
    r"^(?:aqui\s+est[áa]\s+a\s+tradu[çc][ãa]o|segue\s+a\s+tradu[çc][ãa]o|"
    r"here\s+is\s+the\s+translation|here'?s\s+the\s+translation)[^:\n]{0,40}:\s*",
    re.IGNORECASE,
)
_RE_SEPARADOR = re.compile(r"^(?:[-*_=]\s*){3,}$|^(?:```|~~~)")


def _limpar_traducao(texto) -> str:
    """Tradução do LLM numa linha só, sem preâmbulo nem separadores (brokers#11).

    'Aqui está a tradução:\\n\\nX\\n\\n---' virava 'Aqui está a tradução: X ---'
    no arquivo do usuário. Linhas vazias, réguas/cercas ('---', '```') e uma
    linha que é SÓ preâmbulo saem; 'Aqui está a tradução: X' vira 'X'. Vazio =
    nada aproveitável (a linha original fica como está).
    """
    partes = []
    for linha in str(texto or "").splitlines():
        linha = _RE_PREAMBULO_INICIAL.sub("", linha.strip(), count=1) if not partes else linha.strip()
        if not linha or _RE_SEPARADOR.match(linha):
            continue
        if not partes and _RE_SO_PREAMBULO.fullmatch(linha):
            continue
        partes.append(linha)
    return " ".join(partes)


def _indices_do_verificador(linhas: list) -> set:
    """Índices das linhas 'Nome:'/'Descrição...:' dentro de um bloco do Verificador.

    brokers#11: só os campos logo abaixo de 'Repositório "N"' são do Verificador;
    uma linha 'Descrição: ...' escrita pelo usuário fora desses blocos não é
    mandada ao LLM nem reescrita.
    """
    indices, em_bloco = set(), False
    for i, line in enumerate(linhas):
        corpo = line[:-1] if line.endswith("\r") else line
        if _RE_REPOSITORIO.match(corpo):
            em_bloco = True
        elif em_bloco and corpo.startswith(_PREFIXOS_TRADUZIDOS):
            indices.add(i)
        else:
            em_bloco = False
    return indices


def translate_existing_responses(task_id: str = None, progress_callback=None) -> dict:
    """
    Varre todos os Roadmap_de_Necessidades.md e Radar_de_Reaproveitamento.md em PROJECTS_PATH.
    Traduz para pt-BR os campos Nome e Descrição escritos pelo Verificador.
    Modifica os arquivos in-place preservando o restante do conteúdo intacto.
    """
    if not os.path.exists(PROJECTS_PATH):
        return {"error": f"Caminho {PROJECTS_PATH} não encontrado."}

    results: dict = {"processados": [], "ignorados": [], "erros": []}

    target_files = []
    for root, dirs, files in os.walk(PROJECTS_PATH):
        podar_dirs_ignorados(dirs)  # brokers#21: nada de 'Versões Antigas'/node_modules
        for fname in files:
            if (
                fname.startswith("Roadmap_de_Necessidades")
                or fname.startswith("Radar_de_Reaproveitamento")
            ) and fname.endswith(".md"):
                target_files.append(os.path.join(root, fname))

    total = len(target_files)
    if total == 0:
        return {"message": "Nenhum arquivo encontrado para tradução."}

    for idx, path in enumerate(target_files):
        if progress_callback:
            progress_callback(
                int((idx / total) * 90),
                f"Traduzindo: {os.path.basename(path)} ({os.path.basename(os.path.dirname(path))})...",
            )

        try:
            # brokers#5: o lock do path cobre só a LEITURA e a GRAVAÇÃO — antes
            # ele (e um snapshot do arquivo) ficava preso durante todas as
            # chamadas ao LLM, e o que o radar_integrator/suggestion_engine
            # gravassem nesse intervalo era sobrescrito pelo snapshot velho.
            with lock_para_path(path):
                content, _codificacao = ler_md(path)

            traducoes = _traduzir_linhas(content)

            changed = False
            if traducoes:
                # Relê o arquivo ATUAL sob o lock e troca só as linhas que ainda
                # estão iguais às traduzidas (o resto — inclusive o que outro
                # broker gravou enquanto o LLM traduzia — fica como está). Lê e
                # grava sem traduzir fins de linha e na codificação do arquivo
                # (brokers#23 / brokers#22): LF continua LF, UTF-16 continua UTF-16.
                with lock_para_path(path):
                    atual, codificacao = ler_md(path)
                    linhas = atual.split("\n")
                    do_verificador = _indices_do_verificador(linhas)  # brokers#11
                    novas = []
                    for i, line in enumerate(linhas):
                        cr = "\r" if line.endswith("\r") else ""
                        corpo = line[:-1] if cr else line
                        if i in do_verificador:
                            corpo = traducoes.get(corpo, corpo)
                        novas.append(corpo + cr)
                    novo = "\n".join(novas)
                    if novo != atual:
                        # Escrita atômica: nunca trunca o original (substitui o
                        # antigo open(path, "w") que zerava o arquivo antes de gravar).
                        escrita_atomica(path, novo, newline="", encoding=codificacao)
                        changed = True

            if changed:
                results["processados"].append({"path": path, "status": "traduzido"})
            else:
                results["ignorados"].append({"path": path, "motivo": "Conteúdo já em pt-BR"})

        except Exception as e:
            results["erros"].append({"path": path, "error": str(e)})

    return results


def _traduzir_linhas(content: str) -> dict:
    """Linha original (sem '\\r') -> linha traduzida, para os campos do Verificador.

    Cada linha distinta é traduzida uma vez; a tradução fica numa linha só
    (os campos 'Nome:'/'Descrição:' são de uma linha). brokers#11: só as linhas
    dentro dos blocos 'Repositório "N"' do Verificador, e a resposta do LLM passa
    por `_limpar_traducao` (sem preâmbulo, régua ou quebra de linha).
    """
    traducoes: dict = {}
    vistas: set = set()
    linhas = content.split("\n")
    for i in sorted(_indices_do_verificador(linhas)):
        line = linhas[i]
        corpo = line[:-1] if line.endswith("\r") else line
        if corpo in vistas:
            continue
        vistas.add(corpo)
        for prefix in _PREFIXOS_TRADUZIDOS:
            if corpo.startswith(prefix):
                value = corpo[len(prefix):]
                if value.strip():
                    translated = _translate_text_to_ptbr(value)
                    if translated:
                        translated = _limpar_traducao(translated)
                    if translated and translated != value:
                        traducoes[corpo] = f"{prefix}{translated}"
                break
    return traducoes
