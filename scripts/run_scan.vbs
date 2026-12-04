Set WshShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptsDir = fso.GetParentFolderName(WScript.ScriptFullName)
batPath = fso.BuildPath(scriptsDir, "run_scan.bat")
exitCode = WshShell.Run("cmd.exe /c """ & batPath & """", 0, True)
WScript.Quit exitCode
