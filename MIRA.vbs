' MIRA silent launcher.
' Starts the assistant with pythonw so no console window appears, and works
' regardless of the current directory (the desktop shortcut has none).

Option Explicit

Dim shell, fso, base, python, args
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

base = fso.GetParentFolderName(WScript.ScriptFullName)

' Prefer the project venv, then a 3.12 launcher, then whatever is on PATH.
python = ""
If fso.FileExists(base & "\venv\Scripts\pythonw.exe") Then
    python = base & "\venv\Scripts\pythonw.exe"
ElseIf fso.FileExists(shell.ExpandEnvironmentStrings("%LOCALAPPDATA%") & _
        "\Programs\Python\Python312\pythonw.exe") Then
    python = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%") & _
        "\Programs\Python\Python312\pythonw.exe"
End If

shell.CurrentDirectory = base

If python = "" Then
    ' py.exe picks the right interpreter; pyw.exe is its windowed twin.
    args = "pyw.exe -3.12 """ & base & "\main.py"""
Else
    args = """" & python & """ """ & base & "\main.py"""
End If

On Error Resume Next
shell.Run args, 0, False
If Err.Number <> 0 Then
    MsgBox "MIRA baslatila bilmedi." & vbCrLf & vbCrLf & _
           "Python 3.12 qurulu oldugundan emin olun ve setup.bat faylini isledin." & _
           vbCrLf & vbCrLf & "Xeta: " & Err.Description, 16, "MIRA"
End If
