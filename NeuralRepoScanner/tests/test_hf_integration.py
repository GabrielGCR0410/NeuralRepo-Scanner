import unittest
from unittest.mock import patch, MagicMock
import os
import sys

# Adiciona o diretório base ao sys.path para importações
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

try:
    from backend.hf_scanner import get_hf_metadata, search_huggingface
    from backend.search_agent import discover_new_resources
    print("Importações de Retorno OK")
except Exception as e:
    import traceback
    print(f"ERRO DE IMPORTAÇÃO: {e}")
    traceback.print_exc()
    sys.exit(1)


class TestHFIntegration(unittest.TestCase):

    @patch('requests.get')
    def test_get_hf_metadata_model(self, mock_get):
        """Testa a extração de metadados de um modelo do Hugging Face."""
        # Mock da resposta da API de Modelos
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "modelId": "google/gemma-2b",
            "author": "google",
            "lastModified": "2024-03-24T10:00:00Z",
            "likes": 1500,
            "downloads": 50000,
            "library_name": "transformers",
            "tags": ["text-generation", "gemma", "license:apache-2.0"],
            "cardData": {
                "license": "apache-2.0"
            }
        }
        mock_get.return_value = mock_response

        url = "https://huggingface.co/google/gemma-2b"
        details = get_hf_metadata(url)

        self.assertEqual(details["name"], "google/gemma-2b")
        self.assertEqual(details["type"], "model")
        self.assertEqual(details["author"], "google")
        self.assertEqual(details["likes"], 1500)
        self.assertIn("apache-2.0", details["license"])

    @patch('backend.search_agent.generate_search_queries')
    @patch('backend.search_agent.search_huggingface')
    @patch('backend.search_agent.search_github')
    def test_hybrid_search(self, mock_gh, mock_hf, mock_queries):
        """Testa a orquestração de busca híbrida no search_agent.

        Mocka:
        - generate_search_queries (evita chamada a Ollama)
        - search_github (em search_agent — é onde discover_new_resources chama)
        - search_huggingface (importada em search_agent)
        """
        mock_queries.return_value = ["nlp python"]
        mock_gh.return_value = [
            {"name": "github-repo", "url": "https://github.com/user/repo",
             "html_url": "https://github.com/user/repo", "stars": 100, "source": "github"}
        ]
        mock_hf.return_value = [
            {"name": "hf-model", "full_name": "owner/hf-model",
             "html_url": "https://huggingface.co/owner/model",
             "description": "modelo de teste", "stars": 200,
             "source": "huggingface", "type": "model"}
        ]

        context = "Estou trabalhando em um projeto de NLP com Python."
        results = discover_new_resources(context, min_stars=50)

        # Resultados mesclados e ordenados por stars (descending)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["source"], "huggingface")  # 200 stars
        self.assertEqual(results[1]["source"], "github")       # 100 stars

if __name__ == "__main__":
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(unittest.TestLoader().loadTestsFromTestCase(TestHFIntegration))
    sys.exit(0 if result.wasSuccessful() else 1)
