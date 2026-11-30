@echo off
REM ====================================================================
REM reiniciar_servidor.bat - Sprint 41
REM Aguarda o processo atual liberar a porta APP_PORT (do .env; padrao 9000)
REM e relanca o servidor. Disparado pelo endpoint POST /api/system/restart em
REM processo detached. So mexe na porta DESTA instalacao.
REM ====================================================================

setlocal
cd /d "%~dp0"

set "APP_PORT=9000"
if exist ".env" (
    for /f "usebackq tokens=1,* delims==" %%A in (`findstr /b /c:"APP_PORT=" ".env"`) do (
        if not "%%B"=="" set "APP_PORT=%%B"
    )
)

echo.
echo [reiniciar] Aguardando porta %APP_PORT% liberar...

REM Tenta por ate 20 segundos (40 iteracoes x 0.5s)
set RETRY=0
:waitloop
netstat -ano | findstr /r /c:":%APP_PORT% .*LISTENING" > nul
if %errorlevel% NEQ 0 goto liberou
set /a RETRY+=1
if %RETRY% GEQ 40 goto timeout
REM Sleep 500ms via ping (timeout precisa de tty; ping nao precisa)
ping -n 1 -w 500 127.0.0.1 > nul
goto waitloop

:timeout
echo [reiniciar] AVISO: porta %APP_PORT% ainda em uso apos 20s. Forcando matar processos...
for /f "tokens=5" %%a in ('netstat -ano ^| findstr /r /c:":%APP_PORT% .*LISTENING"') do (
    taskkill /F /PID %%a > nul 2>&1
)
ping -n 1 -w 1000 127.0.0.1 > nul

:liberou
echo [reiniciar] Porta livre. Relancando servidor...
REM Caminho EXPLICITO: com NoDefaultCurrentDirectoryInExePath no ambiente, o cmd
REM nao procura "iniciar_servidor.bat" no diretorio atual e o relancamento falhava
REM depois que o servidor antigo ja tinha caido.
call "%~dp0iniciar_servidor.bat"
