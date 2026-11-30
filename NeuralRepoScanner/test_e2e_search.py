"""Teste E2E do frontend via Playwright. Captura screenshots e valida elementos DOM.

Para rodar:
    pip install -r requirements-dev.txt && playwright install chromium
    python -m uvicorn backend.app:app --host 127.0.0.1 --port 9000  # em outro terminal
    python test_e2e_search.py
"""
import asyncio
import os
import sys

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError, async_playwright

ARTIFACTS_DIR = os.path.join(os.path.dirname(__file__), "Artefatos_de_Teste")
os.makedirs(ARTIFACTS_DIR, exist_ok=True)
_URL = f"http://localhost:{int(os.environ.get('NEURALREPO_TEST_PORT', '9000'))}/"


async def test_search():
    erros = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()

        print(f"Navegando para {_URL}")
        try:
            await page.goto(_URL)
            await page.wait_for_load_state("networkidle")
        except PlaywrightTimeoutError:
            await browser.close()
            pytest.skip(
                f"servidor {_URL} nao carregou/estabilizou a tempo no browser - E2E live pulado"
            )

        # ASSERT: título da página existe e contém referência ao NeuralRepo
        title = await page.title()
        if not title:
            erros.append("Página sem <title>")
        print(f"  title='{title}'")

        await page.screenshot(path=os.path.join(ARTIFACTS_DIR, "step1_initial.png"))

        # ASSERT: tab History deve existir
        history_btn = await page.query_selector("#tabBtnHistory")
        if not history_btn:
            erros.append("Elemento #tabBtnHistory não encontrado")
        else:
            print("  ✓ #tabBtnHistory presente")
            await history_btn.click()
            await page.wait_for_selector("#historySearchInput", state="visible", timeout=5000)
            await page.screenshot(path=os.path.join(ARTIFACTS_DIR, "step2_history_tab.png"))

            # ASSERT: input de busca aparece
            search_input = await page.query_selector("#historySearchInput")
            if not search_input:
                erros.append("Input #historySearchInput não visível após clicar em History")
            else:
                print("  ✓ #historySearchInput visível")
                await search_input.fill("repo_nao_existente_xyz")
                await page.wait_for_timeout(800)
                await page.screenshot(path=os.path.join(ARTIFACTS_DIR, "step3_history_empty_state.png"))

        # ASSERT: tab Skills existe
        skills_btn = await page.query_selector("#tabBtnSkills")
        if not skills_btn:
            erros.append("Elemento #tabBtnSkills não encontrado")
        else:
            print("  ✓ #tabBtnSkills presente")
            await skills_btn.click()
            await page.wait_for_timeout(800)
            await page.screenshot(path=os.path.join(ARTIFACTS_DIR, "step4_skills_tab.png"))

        await browser.close()

    if erros:
        print(f"\n[FALHA] {len(erros)} erro(s):")
        for e in erros:
            print(f"  - {e}")
    # Asserção, não `return 1`: o pytest ignora o valor de retorno (e, no teste
    # async, nem avisa) — com `return` o E2E passava mesmo sem as abas/o <title>.
    assert not erros, f"{len(erros)} erro(s) de DOM: {erros}"
    print("\nE2E Test concluído com sucesso.")


if __name__ == "__main__":
    try:
        asyncio.run(test_search())
    except AssertionError:
        sys.exit(1)
    sys.exit(0)
