<# .SYNOPSIS
   Съёмка дубля терминала: живой прогон scenario_incident.py на Ollama + запись экрана.

   .DESCRIPTION
   Порядок: открывается окно PowerShell с задержкой перед запуском (монтажная пауза),
   окно переносится на монитор 1920x1080, параллельно стартует ffmpeg. Задержка окна
   совпадает с паузой из раскадровки, поэтому в кадре видно чистый старт прогона.

   .EXAMPLE
   shoot_terminal.ps1 -Take 1 -Seconds 60
#>
param(
    [Parameter(Mandatory = $true)][int]$Take,
    [int]$Seconds = 60,
    [ValidateSet("ollama", "mock")][string]$Backend = "ollama",
    [int]$LeadIn = 8,
    # Имя кадра в раскадровке: 04 — живой прогон, 06 — деградация LLM.
    [string]$Name = "04-terminal",
    # Недоступный адрес Ollama превращает прогон в честную деградацию
    # (LLM=ollama+mock-fallback) — это кадр 06 по сценарию.
    [string]$OllamaBaseUrl = "",
    # Команда в окне: по умолчанию сценарий инцидента, для кадра тестов — pytest.
    [string]$PyCommand = "python scripts/scenario_incident.py",
    # Язык подписей окна: en — для английской версии ролика (ни одного русского слова).
    [ValidateSet("ru", "en")][string]$Lang = "ru"
)

$ErrorActionPreference = "Stop"

$title = "AgentMyco Scenario"
$repo = Split-Path -Parent $PSScriptRoot
$outFile = Join-Path $PSScriptRoot "takes\$Name-$Backend-take$Take.mp4"

# Закрываем окна предыдущих дублей: иначе place_window находит старое окно с тем же
# заголовком и пишет его (с паузой), пока новый прогон идёт в другом окне.
Get-Process -ErrorAction SilentlyContinue |
    Where-Object { $_.MainWindowTitle -like "*$title*" } |
    ForEach-Object { Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 2

# Подписи окна на выбранном языке: в EN-ролике не должно быть кириллицы.
if ($Lang -eq "en") {
    $lineHead = "AgentMyco — take $Take (backend=$Backend)"
    $lineWait = "Run starts in $LeadIn s..."
    $lineDone = "Take $Take finished."
} else {
    $lineHead = "AgentMyco — дубль $Take (backend=$Backend)"
    $lineWait = "Прогон начнётся через $LeadIn с..."
    $lineDone = "Дубль $Take завершён."
}

# Команда внутри окна: заголовок, кодировка, пауза, затем прогон на выбранном бэкенде.
$inner = @"
`$Host.UI.RawUI.WindowTitle = '$title'
chcp 65001 | Out-Null
Set-Location '$repo'
`$env:PYTHONIOENCODING = 'utf-8'
`$env:LLM_BACKEND = '$Backend'
$(if ($OllamaBaseUrl) { "`$env:OLLAMA_BASE_URL = '$OllamaBaseUrl'" })
Write-Host '$lineHead'
Write-Host '$lineWait'
Start-Sleep -Seconds $LeadIn
$PyCommand
Write-Host ''
Write-Host '$lineDone'
# Хвостовая пауза: итоговая строка (например «245 passed») должна успеть
# постоять в кадре — на монтаже из неё вырезается финальный акцент.
Start-Sleep -Seconds 12
"@

$psExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$null = Start-Process $psExe -ArgumentList "-NoLogo","-ExecutionPolicy","Bypass","-Command",$inner -PassThru

# Окно разворачиваем на основном мониторе и пишем его физические пиксели:
# gdigrab по заголовку для GPU-контента возвращает пустой кадр, а второй монитор
# в этой конфигурации не отрисовывает окна вовсе.
& (Join-Path $PSScriptRoot "place_window.ps1") -Title $title -Maximize -TopmostMode on

$env:PYTHONIOENCODING = "utf-8"
# Захват окна, а не региона экрана: кадр не зависит от z-порядка, и в него не
# попадают панель задач и рабочий стол за краями окна.
python (Join-Path $PSScriptRoot "record_window.py") --title $title --seconds $Seconds --out $outFile
$code = $LASTEXITCODE
# Снимаем topmost: иначе окно останется висеть над рабочим столом после записи.
# Только если окно ещё живо: place_window при отсутствии окна делает exit 1 и
# утащил бы за собой весь сценарий.
$stillOpen = Get-Process -ErrorAction SilentlyContinue |
    Where-Object { $_.MainWindowTitle -like "*$title*" } | Select-Object -First 1
if ($stillOpen) {
    & (Join-Path $PSScriptRoot "place_window.ps1") -Title $title -TopmostMode off -NoReposition -TimeoutSec 2 |
        Out-Null
}
if ($code -ne 0) { Write-Error "Запись не удалась"; exit 1 }
Write-Host "Дубль $Take записан: $outFile"
