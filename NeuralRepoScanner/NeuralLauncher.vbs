' ============================================================================
' NeuralLauncher.vbs - atalho para o NeuralRepo Scanner (esta instalacao)
' Sprint 41: launcher idempotente.
'
' Logica:
'   1. Le a porta APP_PORT do .env desta pasta (padrao 9000).
'   2. Se o NeuralRepo Scanner ja responde nessa porta -> abre o browser direto,
'      NAO sobe outra instancia. A checagem confirma que quem responde e o
'      NeuralRepo (campo "app" do /api/system/ping), nao qualquer servidor.
'   3. Se NAO esta respondendo -> dispara iniciar_servidor.bat e aguarda o
'      servidor subir antes de abrir o browser.
'   4. Se algo der errado (timeout, porta presa por outro programa) -> MsgBox
'      visivel em vez de janela escondida silenciosa.
'
' A instalacao e autocontida: usa a propria pasta, o proprio .env e o proprio banco.
' Textos em ASCII puro de proposito: o WSH le .vbs no codepage ANSI e acentos
' em UTF-8 viravam lixo (mojibake) nas mensagens de erro.
' ============================================================================

Option Explicit

Dim WshShell, FSO, ScriptDir, BatPath, Url, Porta
Dim attempts, maxAttempts, estado

Set WshShell = CreateObject("WScript.Shell")
Set FSO = CreateObject("Scripting.FileSystemObject")

' Pasta deste script (`.vbs` mora junto do `.bat` e do `.env`)
ScriptDir = FSO.GetParentFolderName(WScript.ScriptFullName)
BatPath = ScriptDir & "\iniciar_servidor.bat"
Porta = LerPorta(ScriptDir & "\.env")
Url = "http://127.0.0.1:" & Porta

' ----------------------------------------------------------------------------
' Le APP_PORT=NNNN do .env; padrao 9000.
' ----------------------------------------------------------------------------
Function LerPorta(envPath)
    LerPorta = "9000"
    On Error Resume Next
    If FSO.FileExists(envPath) Then
        Dim f, linha, valor
        Set f = FSO.OpenTextFile(envPath, 1)
        Do While Not f.AtEndOfStream
            linha = Trim(f.ReadLine)
            If Left(linha, 9) = "APP_PORT=" Then
                valor = Trim(Mid(linha, 10))
                If IsNumeric(valor) And Len(valor) > 0 Then LerPorta = valor
            End If
        Loop
        f.Close
    End If
    On Error GoTo 0
End Function

' ----------------------------------------------------------------------------
' Estado do servidor na porta:
'   2 = NeuralRepo Scanner respondendo
'   1 = OUTRO programa respondendo na porta
'   0 = ninguem respondendo
' ----------------------------------------------------------------------------
Function EstadoServidor()
    On Error Resume Next
    Dim req
    Set req = CreateObject("MSXML2.XMLHTTP.6.0")
    req.open "GET", Url & "/api/system/ping", False
    req.setRequestHeader "Cache-Control", "no-store"
    req.send
    If Err.Number <> 0 Then
        EstadoServidor = 0
    ElseIf req.status = 200 And InStr(req.responseText, "NeuralRepo Scanner") > 0 Then
        EstadoServidor = 2
    Else
        EstadoServidor = 1
    End If
    On Error GoTo 0
End Function

' ----------------------------------------------------------------------------
' Fluxo principal
' ----------------------------------------------------------------------------

' 1) Servidor ja vivo? So abre o browser.
estado = EstadoServidor()
If estado = 2 Then
    WshShell.Run Url, 1, False
    WScript.Quit 0
ElseIf estado = 1 Then
    MsgBox "A porta " & Porta & " esta ocupada por outro programa (nao e o NeuralRepo Scanner)." & vbCrLf & vbCrLf & _
           "Feche esse programa ou mude APP_PORT no arquivo .env desta pasta.", _
           vbExclamation, "NeuralRepo Scanner"
    WScript.Quit 1
End If

' 2) Servidor offline - dispara o .bat (minimizado, sem foco).
If Not FSO.FileExists(BatPath) Then
    MsgBox "iniciar_servidor.bat nao encontrado em:" & vbCrLf & BatPath, _
           vbCritical, "NeuralRepo Scanner"
    WScript.Quit 1
End If

WshShell.CurrentDirectory = ScriptDir
' Passa NOBROWSER: o VBS e o dono de abrir o browser (passo 3 abaixo).
' Sem isso, o .bat tambem abriria uma aba (cold start = 2 abas duplicadas).
WshShell.Run Chr(34) & BatPath & Chr(34) & " NOBROWSER", 7, False

' 3) Aguarda o servidor subir antes de abrir o browser (ate 60s: o 1o boot
'    importa o backend e pode validar varios interpretadores Python).
maxAttempts = 120   ' 120 x 500ms = 60s
attempts = 0
Do While attempts < maxAttempts
    WScript.Sleep 500
    If EstadoServidor() = 2 Then
        WshShell.Run Url, 1, False
        WScript.Quit 0
    End If
    attempts = attempts + 1
Loop

' 4) Timeout - algo deu errado. Mostra mensagem visivel.
MsgBox "O servidor NeuralRepo nao respondeu em 60 segundos." & vbCrLf & vbCrLf & _
       "Verifique a janela do CMD (minimizada) para ver mensagens de erro." & vbCrLf & _
       "Causas comuns:" & vbCrLf & _
       "  - Porta " & Porta & " ocupada por outro processo" & vbCrLf & _
       "  - Python ou dependencias nao encontrados" & vbCrLf & _
       "  - Erro de import no backend (rode 'python -m uvicorn backend.app:app' direto para ver)", _
       vbExclamation, "NeuralRepo Scanner"

WScript.Quit 1
