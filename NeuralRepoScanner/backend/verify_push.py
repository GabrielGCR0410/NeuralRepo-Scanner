"""Script standalone de validação manual do motor de sugestões proativas.

Não é executado pelo servidor — invocado via `python -m backend.verify_push`
para sanity-check do pipeline `generate_proactive_suggestions`. Os `print`s
aqui são intencionais (saída CLI) e não devem virar logger.
"""
import glob
import os
import sys
import tempfile
from unittest import mock

# Adicionar o diretório pai ao path para importar pacotes locais
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend import suggestion_engine
from backend.suggestion_engine import generate_proactive_suggestions

# Etapa 4 (security#7): a validação roda num PROJECTS_PATH TEMPORÁRIO com um
# projeto-fixture. Antes ela rodava sobre o portfólio real (o motor anexava
# sugestões ao Roadmap de TODOS os projetos e criava Roadmap_de_Necessidades.md
# onde não havia) e depois conferia um caminho fixo (Projeto_Audio/
# Roadmap_de_Necessidades.md) que não existe no portfólio nem é o nome v3 em que
# o motor grava — FALHA sempre, com as pastas reais já alteradas.
_PROJETO_FIXTURE = "Projeto_Audio"
_README_FIXTURE = (
    "# Projeto_Audio\n\n"
    "Aplicação Python de processamento de áudio: captura do microfone, filtros "
    "DSP, transcrição de fala e exportação em WAV/MP3.\n"
)


def _roadmaps_com_sugestoes(pasta_projeto: str) -> list:
    """Roadmap_de_Necessidades*.md do projeto (legado ou v3) com o bloco de sugestões."""
    achados = []
    for caminho in sorted(glob.glob(os.path.join(pasta_projeto, "Roadmap_de_Necessidades*.md"))):
        with open(caminho, "r", encoding="utf-8", errors="replace") as f:
            if suggestion_engine._TITULO_BLOCO in f.read():
                achados.append(os.path.basename(caminho))
    return achados


def test_push_model():
    print("--- Iniciando Validação Dinâmica da Etapa 8 ---")
    task_id = "test-task-123"
    active_tasks = {task_id: {"status": "pending", "progress": 0, "message": "Iniciando..."}}

    with tempfile.TemporaryDirectory(prefix="verify_push_") as projects_path:
        pasta_projeto = os.path.join(projects_path, _PROJETO_FIXTURE)
        os.makedirs(pasta_projeto)
        with open(os.path.join(pasta_projeto, "README.md"), "w", encoding="utf-8") as f:
            f.write(_README_FIXTURE)
        # Roadmap com o nome v3 (Roadmap_de_Necessidades_<Projeto>.md), como no portfólio.
        with open(os.path.join(pasta_projeto, f"Roadmap_de_Necessidades_{_PROJETO_FIXTURE}.md"),
                  "w", encoding="utf-8") as f:
            f.write(f"# Roadmap de Necessidades — {_PROJETO_FIXTURE}\n")

        print(f"[1/3] Executando generate_proactive_suggestions (PROJECTS_PATH temporário: {projects_path})...")
        with mock.patch.object(suggestion_engine, "PROJECTS_PATH", projects_path):
            generate_proactive_suggestions(task_id, active_tasks)

        status = active_tasks[task_id].get("status")
        message = active_tasks[task_id].get("message")

        print(f"[2/3] Status Final: {status}")
        print(f"      Mensagem: {message}")

        if status == "completed":
            print(f"[3/3] Verificando injeção no Roadmap do {_PROJETO_FIXTURE} (Roadmap_de_Necessidades*.md)...")
            roadmaps = _roadmaps_com_sugestoes(pasta_projeto)
            if roadmaps:
                print(f"SUCESSO: Sugestões injetadas corretamente em {', '.join(roadmaps)}!")
                return True
            print("FALHA: Cabeçalho de sugestão proativa não encontrado em nenhum "
                  f"Roadmap_de_Necessidades*.md do {_PROJETO_FIXTURE}.")
        else:
            print(f"FALHA: Motor de sugestões terminou com erro: {active_tasks[task_id].get('error')}")

    return False

if __name__ == "__main__":
    success = test_push_model()
    sys.exit(0 if success else 1)
