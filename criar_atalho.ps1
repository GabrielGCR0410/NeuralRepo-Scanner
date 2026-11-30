# ============================================================================
# criar_atalho.ps1 - cria o atalho "NeuralRepo Scanner (Academico).lnk"
#
# Uso (no PowerShell, a partir da raiz do repositorio):
#     powershell -ExecutionPolicy Bypass -File .\criar_atalho.ps1
#
# O atalho abre o NeuralLauncher.vbs, que sobe o servidor (se preciso) e abre
# a interface no navegador. Os caminhos sao calculados a partir da pasta deste
# script, entao funciona em qualquer maquina e em qualquer pasta de clone.
#
# O .lnk gerado grava o caminho ABSOLUTO desta maquina e por isso fica fora do
# Git (regra *.lnk no .gitignore). Rode este script de novo se mover a pasta.
#
# Textos em ASCII puro de proposito: o Windows PowerShell 5.1 le .ps1 sem BOM
# no codepage ANSI, e acentos em UTF-8 virariam lixo.
# ============================================================================

$ErrorActionPreference = 'Stop'

$raiz     = $PSScriptRoot
$pastaApp = Join-Path $raiz 'NeuralRepoScanner'
$launcher = Join-Path $pastaApp 'NeuralLauncher.vbs'
$icone    = Join-Path $pastaApp 'neuralrepo_icon_v1_1774351394066.ico'
$destino  = Join-Path $raiz 'NeuralRepo Scanner (Academico).lnk'

if (-not (Test-Path -LiteralPath $launcher)) {
    Write-Error "NeuralLauncher.vbs nao encontrado em: $launcher"
}

$shell = New-Object -ComObject WScript.Shell
$atalho = $shell.CreateShortcut($destino)

# wscript.exe explicito: nao depende da associacao de .vbs no Windows, que em
# algumas maquinas abre o arquivo num editor em vez de executa-lo.
$atalho.TargetPath       = Join-Path $env:WINDIR 'System32\wscript.exe'
$atalho.Arguments        = '"' + $launcher + '"'
$atalho.WorkingDirectory = $pastaApp
$atalho.Description      = 'NeuralRepo Scanner'
if (Test-Path -LiteralPath $icone) {
    $atalho.IconLocation = "$icone,0"
}
$atalho.Save()

Write-Host "Atalho criado: $destino"
