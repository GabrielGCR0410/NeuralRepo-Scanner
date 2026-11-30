@echo off
REM Inicia o servidor NeuralRepo Scanner (porta APP_PORT do .env; padrao 9000).
REM A instalacao e autocontida: usa a propria pasta, o proprio .env e o proprio banco.
REM Resolucao robusta do Python: venv (se existir) -> instalacoes do usuario em
REM LOCALAPPDATA\Programs\Python -> py launcher -> python do PATH. Cada candidato
REM so e aceito se importar uvicorn + backend.app (o 1o que falha nao aborta mais).
REM Air-gapped: NAO instala nada; usa o Python que ja tem as dependencias.
REM ARQUIVO ASCII PURO + CRLF de proposito (cmd.exe le .bat no codepage OEM).

setlocal EnableDelayedExpansion
cd /d "%~dp0"

REM Porta: APP_PORT do .env (linha "APP_PORT=NNNN"), senao 9000.
set "APP_PORT=9000"
if exist ".env" (
    for /f "usebackq tokens=1,* delims==" %%A in (`findstr /b /c:"APP_PORT=" ".env"`) do (
        if not "%%B"=="" set "APP_PORT=%%B"
    )
)
echo Iniciando NeuralRepo Scanner na porta %APP_PORT%...

REM Lancado pelo NeuralLauncher.vbs com 1o arg NOBROWSER: o VBS abre o browser.
if /i "%~1"=="NOBROWSER" set NOBROWSER=1

REM Aborta se a porta ja estiver em uso (outra instancia rodando).
netstat -ano | findstr /r /c:":%APP_PORT% .*LISTENING" > nul
if %errorlevel% == 0 (
    echo.
    echo [ERRO] A porta %APP_PORT% ja esta em uso. Provavelmente outra instancia
    echo do NeuralRepo Scanner esta rodando.
    echo Encerre com: taskkill /F /PID ^<pid^>   ^(veja: netstat -ano ^| findstr :%APP_PORT%^)
    echo.
    pause
    exit /b 1
)

REM Resolucao do Python (PYEXE): testa cada candidato em ordem e fica com o
REM PRIMEIRO que importa uvicorn + backend.app.
set "PYEXE="
call :tentar "..\venv\Scripts\python.exe"
if not defined PYEXE call :tentar "venv\Scripts\python.exe"
if not defined PYEXE call :tentar "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PYEXE (
    for /f "delims=" %%P in ('dir /b /ad "%LOCALAPPDATA%\Programs\Python\Python3*" 2^>nul') do (
        if not defined PYEXE call :tentar "%LOCALAPPDATA%\Programs\Python\%%P\python.exe"
    )
)
if not defined PYEXE (
    for /f "delims=" %%P in ('py -3.12 -c "import sys; print(sys.executable)" 2^>nul') do (
        if not defined PYEXE call :tentar "%%P"
    )
)
if not defined PYEXE call :tentar "python"
if not defined PYEXE (
    echo.
    echo [ERRO] Nenhum Python encontrado importa 'uvicorn'/'backend.app'.
    echo Instale as dependencias: python -m pip install -r requirements.txt
    echo.
    pause
    exit /b 1
)
echo Interpretador Python: %PYEXE%

if not defined NOBROWSER ( start "" http://127.0.0.1:%APP_PORT% )
"%PYEXE%" -m uvicorn backend.app:app --host 127.0.0.1 --port %APP_PORT%
pause
exit /b 0

:tentar
REM Aceita o interpretador %1 apenas se existir e importar uvicorn + backend.app.
if /i not "%~1"=="python" if not exist "%~1" exit /b 0
"%~1" -c "import uvicorn, backend.app" >nul 2>&1
if not errorlevel 1 set "PYEXE=%~1"
exit /b 0
