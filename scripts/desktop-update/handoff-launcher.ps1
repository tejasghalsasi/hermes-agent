# Update hand-off launcher for the Windows Desktop updater (#181445).
#
# Started by wrapHandoffForDetachedConsole (apps/desktop/electron/updater-process.ts)
# inside the hidden cmd.exe console:
#   powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File handoff-launcher.ps1
# The hand-off values (script, parameters, cwd) arrive in the HERMES_UPDATE_HANDOFF
# JSON environment variable, so no hand-off value crosses the cmd.exe command line
# (CodeQL #2450). This script file replaces the inline -EncodedCommand launcher,
# which behaviour-based antivirus flags as a malware pattern.
$handoff = ConvertFrom-Json -InputObject $env:HERMES_UPDATE_HANDOFF -ErrorAction Stop
Remove-Item Env:HERMES_UPDATE_HANDOFF
Set-Location -LiteralPath $handoff.cwd -ErrorAction Stop
[Environment]::CurrentDirectory = $handoff.cwd
$scriptArgs = @{}
foreach ($entry in $handoff.parameters.PSObject.Properties) { $scriptArgs[$entry.Name] = $entry.Value }
& $handoff.script @scriptArgs
exit $LASTEXITCODE
