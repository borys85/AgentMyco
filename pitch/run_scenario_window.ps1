# Запуск сценария инцидента в видимом окне — для скриншота терминала.
# Использование: powershell -NoExit -File pitch/run_scenario_window.ps1

$Host.UI.RawUI.WindowTitle = 'AgentMyco Scenario'
chcp 65001 | Out-Null
Set-Location (Split-Path -Parent $PSScriptRoot)
$env:PYTHONIOENCODING = 'utf-8'
$log = 'tmp_check\scenario_incident.log'
python scripts/scenario_incident.py *>&1 | Tee-Object -FilePath $log
Write-Host ''
Write-Host "Лог: $log"
