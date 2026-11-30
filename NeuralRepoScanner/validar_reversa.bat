@echo off
REM Script de validacao automatica do pipeline Reversa Code Wiki.
REM Uso: duplo-clique neste arquivo OU execute pelo cmd.
REM Pre-requisito: python e curl instalados no Windows (curl ja vem no Win10+).
REM Usa a porta APP_PORT do .env desta instalacao (padrao 9000).
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

REM Python em UTF-8: o JSON do /api/history e UTF-8 cru; sem isto o open() usava
REM cp1252, quebrava num caractere como U+201D e o REPO_ID ficava vazio.
set PYTHONUTF8=1

set "APP_PORT=9000"
if exist ".env" (
    for /f "usebackq tokens=1,* delims==" %%A in (`findstr /b /c:"APP_PORT=" ".env"`) do (
        if not "%%B"=="" set "APP_PORT=%%B"
    )
)
set BASE=http://127.0.0.1:%APP_PORT%
set REPO=paperclip
set REPO_ID=

echo.
echo ============================================================
echo  Validacao automatica do pipeline Reversa (Code Wiki)
echo ============================================================
echo.

echo [1/6] Encerrando uvicorn em execucao na porta %APP_PORT%...
for /f "tokens=5" %%a in ('netstat -ano ^| findstr /r /c:":%APP_PORT% .*LISTENING"') do (
    echo   matando PID %%a
    taskkill /F /PID %%a >nul 2>&1
)
timeout /t 2 /nobreak >nul

echo [2/6] Subindo uvicorn em background na porta %APP_PORT%...
start "Reversa Server" /MIN cmd /c "python -m uvicorn backend.app:app --host 127.0.0.1 --port %APP_PORT% > server_log_validacao.txt 2>&1"
echo   aguardando o servidor iniciar (15s)...
timeout /t 15 /nobreak >nul

echo [3/6] Verificando saude do pipeline em %BASE%/api/reversa/diagnose ...
curl -s %BASE%/api/reversa/diagnose > diagnose_result.json
if errorlevel 1 (
    echo   ERRO: curl falhou. O uvicorn pode nao ter subido.
    echo   Verifique server_log_validacao.txt
    pause
    exit /b 1
)
echo   resposta gravada em diagnose_result.json
type diagnose_result.json | python -c "import json,sys; d=json.load(sys.stdin); print('  status:', d.get('status')); print('  falhas:', d.get('falhas'))"

REM O ID e buscado ANTES de apagar qualquer coisa: se o repo nao estiver no
REM historico, nada e apagado (antes o Blueprint era apagado e a reanalise pulada).
echo.
echo [4/6] Buscando ID do %REPO% no historico ...
curl -s %BASE%/api/history > history_result.json
for /f "delims=" %%a in ('python -c "import json; h=json.load(open('history_result.json', encoding='utf-8')); m=[r for r in h if r['nome'].lower()=='%REPO%' or '/%REPO%' in r.get('url','').lower()]; print(m[0]['id'] if m else '')"') do set REPO_ID=%%a
if "!REPO_ID!"=="" (
    echo   ATENCAO: %REPO% nao encontrado no historico. NADA foi apagado.
    echo   Voce pode disparar manualmente via UI ou /api/reversa/analyze
    goto fim
)
echo   ID encontrado: !REPO_ID!

echo.
echo [5/6] Apagando checkpoint e pasta antigos do %REPO% ...
del /Q "..\_workspaces\.reversa_state\%REPO%.json" 2>nul
rmdir /S /Q "..\_reversa_sdd\%REPO%" 2>nul
echo   feito.

echo.
echo [6/6] Disparando reanalise via /api/reversa/analyze_by_id/!REPO_ID! ...
curl -s -X POST %BASE%/api/reversa/analyze_by_id/!REPO_ID! > task_result.json
type task_result.json
echo.
echo   A reanalise roda em background. Acompanhe via:
echo   curl %BASE%/api/status/^<task_id^>
echo.
echo   Quando concluir, o Blueprint estara em:
echo   ..\_reversa_sdd\%REPO%\Blueprint_Reversa_%REPO%.md

:fim
echo.
echo ============================================================
echo  Validacao concluida.
echo  Servidor ainda rodando em %BASE%
echo  Janela do servidor: "Reversa Server" (minimizada)
echo ============================================================
pause
