<# .SYNOPSIS
   Запись страницы дашборда: Chrome в режиме приложения + захват окна PrintWindow.

   .DESCRIPTION
   Раздел открывается прямой ссылкой (?page=agents), поэтому клики по навигации
   не нужны. Захват идёт через PrintWindow, а не через регион экрана: кадр не
   зависит от того, какое окно оказалось сверху, и в него не попадают терминал
   и редактор.

   .EXAMPLE
   shoot_page.ps1 -Page agents -Seconds 20 -Out pitch/takes/02-agents-take2.mp4
   shoot_page.ps1 -Page context -Query "q=задержка" -Seconds 20 -Out x.mp4
#>
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("incident", "agents", "context", "tasks", "audit")]
    [string]$Page,
    [int]$Seconds = 20,
    [Parameter(Mandatory = $true)][string]$Out,
    [int]$LeadIn = 5,
    # Дополнительные параметры адреса в percent-encoding, например
    # "q=%D0%B7%D0%B0%D0%B4%D0%B5%D1%80%D0%B6%D0%BA%D0%B0". Кириллицу в аргументе
    # Chrome принимает только в закодированном виде.
    [string]$Query = ""
)

$ErrorActionPreference = "Stop"

$title = "AgentMyco Dashboard"
$repo = Split-Path -Parent $PSScriptRoot
$outPath = if ([System.IO.Path]::IsPathRooted($Out)) { $Out } else { Join-Path $repo $Out }

# Окно прошлой съёмки закрываем: иначе PrintWindow найдёт его и запишет не тот раздел.
Get-Process -ErrorAction SilentlyContinue |
    Where-Object { $_.MainWindowTitle -like "*$title*" } |
    ForEach-Object { Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 2

$url = "http://localhost:8501/?page=$Page"
if ($Query) { $url = "$url&$Query" }

$chrome = Join-Path $env:ProgramFiles "Google\Chrome\Application\chrome.exe"
# Профиль уникален для каждого запуска: Chrome с уже существующим каталогом
# переиспользует прошлый процесс и открывает не тот адрес (проверено — экран
# открывался без параметра запроса).
$profileDir = Join-Path $env:TEMP ("am-chrome-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$chromeArgs = @(
    "--app=$url",
    "--user-data-dir=$profileDir",
    "--window-position=0,0",
    "--window-size=2560,1400",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-features=Translate",
    "--hide-crash-restore-bubble"
)
Start-Process $chrome -ArgumentList $chromeArgs | Out-Null

& (Join-Path $PSScriptRoot "place_window.ps1") -Title $title -Maximize -TopmostMode cycle
Start-Sleep -Seconds $LeadIn

# Streamlit после программной отправки формы оставляет страницу прокрученной
# вниз — в кадр попадает хвост таблицы вместо блока поиска. Возвращаем начало
# дважды: первый Ctrl+Home приходит, пока страница ещё дорисовывается.
Add-Type -AssemblyName System.Windows.Forms
[void][System.Windows.Forms.SendKeys]::SendWait("^{HOME}")
Start-Sleep -Seconds 2
[void][System.Windows.Forms.SendKeys]::SendWait("^{HOME}")
Start-Sleep -Milliseconds 800

python (Join-Path $PSScriptRoot "record_window.py") --title $title --seconds $Seconds --out $outPath
if ($LASTEXITCODE -ne 0) { Write-Error "Запись не удалась"; exit 1 }
Write-Host "Записано: $outPath"
