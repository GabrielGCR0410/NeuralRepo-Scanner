"""
Teste de regressao D-6 - analyze_hf_resource deve incluir observacoes_seguranca.

Problema original: o prompt de analyze_hf_resource so pedia ao LLM as chaves
'seguro' e 'nivel_risco', sem 'observacoes_seguranca'. Por isso o card de
recursos Hugging Face ficava com o campo "Observacoes de Seguranca" vazio,
enquanto analyze_repository (mesma coluna/campo) ja solicitava esse texto.

Correcao: alinhar o prompt de analyze_hf_resource com analyze_repository,
adicionando a chave observacoes_seguranca ao JSON solicitado ao LLM.

ATUALIZACAO (refactor de escalonamento de modelo): analyze_repository e
analyze_hf_resource passaram a rotear por `_call_ollama_with_escalation`, que
faz pre-cheque de contexto (`check_context_size`), chama `_call_llm_with_fallback`
por modelo candidato e devolve o resultado EMBRULHADO em
{"success": True, "data": {...}, "_model_used": ...}.

Por isso estes testes agora:
- mockam `_call_llm_with_fallback` (ponto real de chamada ao LLM, sem rede);
- mockam `check_context_size` para o pre-cheque nao pular o modelo;
- verificam o conteudo sob a chave "data".
"""
import pytest
from unittest.mock import patch
from backend import llm_analyzer


_CTX_OK = {"limit": 128000, "estimated_input_tokens": 10, "reserved_output_tokens": 1536}


class TestD6HfObservacoesSeguranca:
    """Garante que analyze_hf_resource solicita e propaga observacoes_seguranca."""

    def test_prompt_pede_observacoes_seguranca(self):
        """O prompt enviado ao LLM deve solicitar a chave observacoes_seguranca.

        Esta e a assercao que falha SEM a correcao: pre-fix o prompt nao
        continha a string 'observacoes_seguranca'.
        """
        captured = {}

        def _fake_fallback(prompt, mode="json", model=None,
                           num_predict=1536, progress_callback=None):
            captured["prompt"] = prompt
            return {"success": True, "data": {"recurso": "X"}, "provider": "ollama"}

        with patch.object(llm_analyzer, "_call_llm_with_fallback", side_effect=_fake_fallback), \
             patch.object(llm_analyzer, "check_context_size", return_value=_CTX_OK):
            llm_analyzer.analyze_hf_resource(
                {"id": "autor/modelo-z", "type": "dataset"},
                "contexto local de teste",
            )

        assert "observacoes_seguranca" in captured["prompt"]

    def test_observacoes_seguranca_propagada_no_resultado(self):
        """Quando o LLM retorna observacoes_seguranca, o resultado (em data) deve mante-la."""
        retorno_llm = {
            "recurso": "Modelo X",
            "tipo": "MODEL",
            "analise_tecnica": "Modelo de teste",
            "seguro": "Sim",
            "nivel_risco": "Baixo",
            "observacoes_seguranca": (
                "Usa safetensors; sem arquivos pickle executaveis."
            ),
            "aplicabilidade": "Util para NLP.",
        }

        def _fake_fallback(prompt, mode="json", model=None,
                           num_predict=1536, progress_callback=None):
            return {"success": True, "data": retorno_llm, "provider": "ollama"}

        with patch.object(llm_analyzer, "_call_llm_with_fallback", side_effect=_fake_fallback), \
             patch.object(llm_analyzer, "check_context_size", return_value=_CTX_OK):
            result = llm_analyzer.analyze_hf_resource(
                {"id": "autor/modelo-x", "type": "model"},
                "contexto local de teste",
            )

        # Novo contrato: o escalonamento embrulha o JSON do LLM em result["data"].
        assert "data" in result
        assert "observacoes_seguranca" in result["data"]
        assert result["data"]["observacoes_seguranca"] == (
            "Usa safetensors; sem arquivos pickle executaveis."
        )

    def test_chave_alinhada_com_analyze_repository(self):
        """O nome da chave deve ser identico ao usado por analyze_repository.

        Captura os dois prompts e confirma que a mesma string
        'observacoes_seguranca' aparece em ambos (mesmo campo/coluna).
        """
        capturas = []

        def _fake_fallback(prompt, mode="json", model=None,
                           num_predict=1536, progress_callback=None):
            capturas.append(prompt)
            return {"success": True, "data": {"recurso": "X"}, "provider": "ollama"}

        with patch.object(llm_analyzer, "_call_llm_with_fallback", side_effect=_fake_fallback), \
             patch.object(llm_analyzer, "check_context_size", return_value=_CTX_OK):
            llm_analyzer.analyze_repository(
                {"name": "repo", "stars": 1, "description": "d",
                 "file_tree": [], "readme": ""},
                "contexto",
            )
            llm_analyzer.analyze_hf_resource(
                {"id": "autor/modelo-x", "type": "model"},
                "contexto",
            )

        assert len(capturas) == 2
        assert all("observacoes_seguranca" in p for p in capturas)


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
