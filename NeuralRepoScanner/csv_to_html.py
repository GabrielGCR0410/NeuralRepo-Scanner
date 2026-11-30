# Importa módulo nativo do Python para manipulação de arquivos .csv
import csv
# Escape de HTML: os campos do CSV carregam texto de análise sobre repositórios
# externos (inclusive observações geradas por LLM), que NÃO é confiável.
import html
# Importa módulo para interagir com o sistema operacional (caminhos, arquivos)
import os
# Valida o esquema das URLs antes de colocá-las num href (anti javascript:)
from urllib.parse import urlsplit


# Só estes esquemas podem ir para um href. Qualquer outro (javascript:, data:,
# vbscript:, file:) vira '#': o mesmo critério do `safeUrl` do frontend
# (frontend/script_v4.js), aplicado aqui para o HTML gerado por este script.
_ESQUEMAS_PERMITIDOS = ("http", "https")


def _url_segura(bruta: str) -> str:
    """URL pronta para um href, ou '#' quando o esquema não é http(s).

    Sem esta checagem, uma linha do CSV com `javascript:...` na coluna de URL
    virava um link executável no relatório gerado.
    """
    try:
        esquema = urlsplit((bruta or "").strip()).scheme.lower()
    except ValueError:  # URL malformada: trata como não confiável
        return "#"
    return bruta.strip() if esquema in _ESQUEMAS_PERMITIDOS else "#"


def _esc(valor) -> str:
    """Texto do CSV pronto para ir ao HTML (escapa &, <, >, aspas)."""
    return html.escape(str(valor if valor is not None else ""), quote=True)

# Pasta do CSV de entrada e do HTML de saída: PROJECTS_PATH, se definido, ou a
# pasta de onde o script é executado.
_PASTA_SAIDA = os.getenv("PROJECTS_PATH") or os.getcwd()
csv_file = os.path.join(_PASTA_SAIDA, 'analise_seguranca_repositorios.csv')
html_file = os.path.join(_PASTA_SAIDA, 'analise_seguranca_repositorios.html')

# Cria uma variável contendo um template HTML base que será o topo da nossa página
html_template = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Análise Completa de Segurança de Repositórios</title>
    <style>
        /* Estilos CSS embutidos para estruturar a página e a tabela */
        body { font-family: 'Segoe UI', sans-serif; background-color: #f4f6f9; padding: 20px; }
        h1 { text-align: center; color: #333; }
        table { width: 100%; border-collapse: collapse; background: #fff; box-shadow: 0 4px 6px rgba(0,0,0,0.1); margin-top: 20px; }
        th, td { padding: 12px 15px; text-align: left; border-bottom: 1px solid #ddd; }
        th { background-color: #2c3e50; color: #fff; position: sticky; top: 0; cursor: pointer; }
        th:hover { background-color: #1a252f; }
        tr:hover { background-color: #f1f5f9; }
        .risco-baixo { background-color: #d4edda; color: #155724; padding: 5px; border-radius: 4px; font-weight: bold; display: inline-block; width: 100%; text-align: center; box-sizing: border-box;}
        .risco-medio { background-color: #fff3cd; color: #856404; padding: 5px; border-radius: 4px; font-weight: bold; display: inline-block; width: 100%; text-align: center; box-sizing: border-box;}
        .risco-alto { background-color: #f8d7da; color: #721c24; padding: 5px; border-radius: 4px; font-weight: bold; display: inline-block; width: 100%; text-align: center; box-sizing: border-box;}
        .risco-critico { background-color: #dc3545; color: #fff; padding: 5px; border-radius: 4px; font-weight: bold; display: inline-block; width: 100%; text-align: center; box-sizing: border-box;}
        a { color: #3498db; text-decoration: none; word-break: break-all; }
        a:hover { text-decoration: underline; }
    </style>
</head>
<body>
    <h1>Análise Completa Individual de Segurança</h1>
    <p style="text-align: center; color: #666; font-style: italic;">Clique nos cabeçalhos da tabela para ordenar as colunas</p>
    <table id="repoTable">
        <thead>
            <tr>
                <!-- Cabeçalhos da tabela mapeados com evento onclick do Javascript interno -->
                <th onclick="sortTable(0)">Repositório / URL ↕</th>
                <th onclick="sortTable(1)">O Que Faz (Descrição) ↕</th>
                <th onclick="sortTable(2)">Seguro? ↕</th>
                <th onclick="sortTable(3)">Nível de Risco ↕</th>
                <th onclick="sortTable(4)">Observações de Segurança ↕</th>
            </tr>
        </thead>
        <tbody>
"""

# Abre o arquivo CSV mapeado no modo de leitura ('r') utilizando codificação UTF-8
with open(csv_file, 'r', encoding='utf-8') as f:
    # Cria o leitor de dicionário do CSV, que usa a primeira linha para mapear o nome das colunas
    reader = csv.DictReader(f)
    # Roda um loop para cada linha preenchida do arquivo CSV
    for row in reader:
        # Puxa o valor da coluna 'Repositório / URL' e guarda na variável
        url = row['Repositório / URL']
        # Puxa o valor da descrição
        desc = row['O Que Faz (Descrição)']
        # Puxa a classificação booleana textual
        seguro = row['Seguro para Implementação?']
        # Puxa a força do risco
        risco = row['Nível de Risco']
        # Puxa o texto de observações e dicas do modelo
        obs = row['Observações de Segurança']

        # Limpa URLs do GitHub retirando params inúteis para mostrar a tag de maneira resumida na interface
        link_text = url.split('/')[-1].replace('?tab=readme-ov-file', '') if 'github' in url else url

        # Inicia uma variável padronizada de classe CSS de risco como baixo
        risco_class = "risco-baixo"
        # Muta a cor caso detecte a palavra "Médio" na string do nível de risco
        if "Médio" in risco: risco_class = "risco-medio"
        # Muta para vermelho claro e "alto" se encontrar a palavra "Alto"
        if "Alto" in risco: risco_class = "risco-alto"
        # Muta para vermelho letal caso identifique o grau "Crítico"
        if "Crítico" in risco: risco_class = "risco-critico"

        # Concatena os códigos Python preenchidos em uma tag HTML <tr> formando nova linha na Tabela.
        # ANTI-XSS: todo campo do CSV passa por `_esc` antes de entrar no HTML, e a
        # URL do href passa antes por `_url_segura` (só http/https). Estes valores vêm
        # da análise de repositórios externos: sem escape, um `<script>` numa
        # observação executava ao abrir o relatório gerado.
        # `rel="noopener"` acompanha o target="_blank" (o alvo não ganha window.opener).
        html_template += f"""
            <tr>
                <td><a href="{_esc(_url_segura(url))}" target="_blank" rel="noopener">{_esc(link_text)}</a></td>
                <td>{_esc(desc)}</td>
                <td>{_esc(seguro)}</td>
                <td><span class="{risco_class}">{_esc(risco)}</span></td>
                <td>{_esc(obs)}</td>
            </tr>
        """

# Anexa o encerramento do Body da Tabela HTML + todo Javascript
html_template += """
        </tbody>
    </table>

    <script>
        // Mapeia pesos numéricos no Javascript para ordenar a coluna de risco de maneira qualitativa
        const riskWeights = {
            "crítico": 6,
            "alto": 5,
            "médio/alto": 4,
            "médio": 3,
            "médio/baixo": 2,
            "baixo/médio": 2,
            "baixo": 1
        };

        // Função utilitária no Javascript para auxiliar na hora de reordenar dinamicamente os textos das células
        function getCellValue(td, colIndex) {
            // Capta no DOM JS o texto digitado
            let val = td.innerText || td.textContent;
            // Padroniza as letras e aplica lowercase para a string "médio/alto" alinhar corretamente sem case sensitividade
            val = val.trim().toLowerCase();

            // Verifica o índice (3 = quarta coluna = n° de risco) para injetar lógica numérica
            if (colIndex === 3) {
                // Devolve número do peso ou 0
                return riskWeights[val] || 0;
            }
            // Devolve valores texto normais nas demais
            return val;
        }

        // Função de swap/bubble de Sorteamento baseado em colunas que foi associada aos botões no Topo do Table JS
        function sortTable(n) {
            // Inicializa e declara bloco geral de variáveis vazias pra rodar as tratativas
            var table, rows, switching, i, x, y, shouldSwitch, dir, switchcount = 0;
            // Coleta Objeto da Element tree e binda no Node table
            table = document.getElementById("repoTable");
            // Seta true na chave ativadora primária
            switching = true;
            // Direção basica da reordenação asc (Ascending)
            dir = "asc";
            // Loop geral do script de Swap
            while (switching) {
                // Altera base lógica como falsa no início de cada pass loop
                switching = false;
                // Coleta arranjo do iterador via html child elements (.rows indexs dom html js array rules mem string struct parser loop os javascript dom list limit sys variables logic function)
                rows = table.rows;
                // Loopa todas Thead Rows exceto no cabeçalhos limit type memory arr
                for (i = 1; i < (rows.length - 1); i++) {
                    // Start da booleana que acusa qual linha tem que trocar var boolean logic func variables limits rules
                    shouldSwitch = false;

                    // Colhe X e y limits params OS logic string rule
                    let valX = getCellValue(rows[i].getElementsByTagName("TD")[n], n);
                    let valY = getCellValue(rows[i + 1].getElementsByTagName("TD")[n], n);

                    // Condição Test 1
                    if (dir == "asc") {
                        // param bool rule
                        if (valX > valY) {
                            // Marca switch string rules func params
                            shouldSwitch = true;
                            // cancel inner var loop array parameter Python rule javascript limits Memory config boolean func
                            break;
                        }
                    // Condição Test 2 sys arr rules memory logic
                    } else if (dir == "desc") {
                        // test limit logic type arrays python struct OS rules arr format Type parameters limits boolean config array types memory
                        if (valX < valY) {
                            // param obj boolean text limits memory
                            shouldSwitch = true;
                            // os bool Memory structure Array list limits func rules text Parameters OS
                            break;
                        }
                    }
                }
                // Switch var limits Text
                if (shouldSwitch) {
                    // Faz swap nodes limit array Python JS OS func rule limits variables func Type limit boolean text Python sys limit Text arrays sys limits logic array sys
                    rows[i].parentNode.insertBefore(rows[i + 1], rows[i]);
                    // mark var Memory obj func Array os structure formatting func parameters var variables limit limits Text rule Format
                    switching = true;
                    // Count loop
                    switchcount ++;
                // Error var
                } else {
                    // Logic memory config params
                    if (switchcount == 0 && dir == "asc") {
                        // Change func format params limit OS
                        dir = "desc";
                        // Limits arr
                        switching = true;
                    }
                }
            }
        }
    </script>
</body>
</html>
"""

# Inicializa operação final abrindo ou criando arquivo destino local no OS
with open(html_file, 'w', encoding='utf-8') as f:
    # Insere string concatenada montada
    f.write(html_template)

# Print para console acusar a completude das regras base
print("HTML Gerado!")
