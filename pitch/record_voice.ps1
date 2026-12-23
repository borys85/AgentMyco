<# .SYNOPSIS
   Запись закадрового голоса по абзацам с микрофона.

   .DESCRIPTION
   Скрипт идёт по абзацам сценария (те же тексты, что в build_srt.py):
   показывает текст абзаца, ждёт Enter, пишет WAV через ffmpeg (dshow,
   44100 Гц, моно, 16 бит), останавливает запись по Enter и даёт прослушать.
   Каждый абзац сохраняется отдельным файлом pitch/_voice/<lang>/p_NN.wav.

   После записи всех абзацев: python pitch/build_voice.py --lang <lang>
   (соберёт дорожку по таймлайну видео, SRT и подмешает голос в video-<lang>.mp4).

   .EXAMPLE
   powershell -ExecutionPolicy Bypass -File pitch/record_voice.ps1 -Lang ru
   powershell -ExecutionPolicy Bypass -File pitch/record_voice.ps1 -Lang en -Paragraph 4
#>
param(
    [ValidateSet("ru", "en")][string]$Lang = "ru",
    # Имя dshow-устройства; пусто — выбрать микрофон автоматически.
    [string]$Device = "",
    # Номер абзаца (1..8); 0 — все абзацы подряд.
    [int]$Paragraph = 0,
    # Перезаписать уже существующие файлы абзацев.
    [switch]$Force,
    # Только показать абзацы и найденное устройство, ничего не записывать.
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

try { chcp 65001 | Out-Null } catch { }
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"

$voiceDir = Join-Path $PSScriptRoot "_voice\$Lang"

function Find-Ffmpeg {
    $cmd = Get-Command ffmpeg -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $cand = Join-Path $env:LOCALAPPDATA (
        "Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\" +
        "ffmpeg-9.1-full_build\bin\ffmpeg.exe"
    )
    if (Test-Path $cand) { return $cand }
    throw "ffmpeg не найден: установите (winget install Gyan.FFmpeg) или добавьте в PATH"
}

function Get-AudioDevices {
    param([string]$Ffmpeg)
    # ffmpeg печатает список устройств в stderr — для PowerShell это не ошибка.
    $ErrorActionPreference = "Continue"
    $text = (& $Ffmpeg -hide_banner -list_devices true -f dshow -i dummy 2>&1 | Out-String)
    $devices = @()
    foreach ($m in [regex]::Matches($text, '"([^"]+)"\s*\(audio\)')) {
        $devices += $m.Groups[1].Value
    }
    return $devices
}

function Get-Paragraphs {
    param([string]$Language)
    $code = "import sys, json; sys.path.insert(0, sys.argv[1]); " +
        "from build_srt import PARAGRAPHS_RU, PARAGRAPHS_EN; " +
        "print(json.dumps(PARAGRAPHS_RU if sys.argv[2] == 'ru' else PARAGRAPHS_EN, ensure_ascii=False))"
    $json = & python -c $code $PSScriptRoot $Language | Out-String
    return ($json | ConvertFrom-Json)
}

function Get-WavDuration {
    param([string]$Path)
    $code = "import sys, wave; w = wave.open(sys.argv[1]); " +
        "print(round(w.getnframes() / w.getframerate(), 1))"
    return (& python -c $code $Path | Out-String).Trim()
}

function Start-Recording {
    param([string]$Ffmpeg, [string]$AudioDevice, [string]$OutPath)
    $arguments = "-y -hide_banner -loglevel error -f dshow -i audio=`"$AudioDevice`" " +
        "-ac 1 -ar 44100 -c:a pcm_s16le `"$OutPath`""
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $Ffmpeg
    $psi.Arguments = $arguments
    $psi.UseShellExecute = $false
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    $proc = [System.Diagnostics.Process]::Start($psi)
    return $proc
}

function Stop-Recording {
    param([System.Diagnostics.Process]$Process)
    # "q" в stdin — штатное завершение ffmpeg: WAV закрывается с корректным заголовком.
    $Process.StandardInput.WriteLine("q")
    if (-not $Process.WaitForExit(10000)) {
        $Process.Kill()
        $Process.WaitForExit(3000)
    }
}

$ffmpeg = Find-Ffmpeg
$devices = Get-AudioDevices -Ffmpeg $ffmpeg
if ($devices.Count -eq 0) { throw "Не найдено ни одного аудиоустройства dshow (микрофона)" }

if (-not $Device) {
    $Device = $devices | Where-Object { $_ -match "Microphone|Микрофон" } | Select-Object -First 1
    if (-not $Device) { $Device = $devices[0] }
}

$paragraphs = Get-Paragraphs -Language $Lang
$total = $paragraphs.Count

Write-Host ""
Write-Host "=== Запись голоса ($Lang): абзацев $total ===" -ForegroundColor Cyan
Write-Host "Микрофон: $Device"
Write-Host "Каталог : $voiceDir"
Write-Host ""

if ($DryRun) {
    for ($i = 0; $i -lt $total; $i++) {
        Write-Host ("--- Абзац {0} ---" -f ($i + 1)) -ForegroundColor Yellow
        Write-Host $paragraphs[$i]
        Write-Host ""
    }
    exit 0
}

New-Item -ItemType Directory -Force -Path $voiceDir | Out-Null

for ($i = 0; $i -lt $total; $i++) {
    $n = $i + 1
    if ($Paragraph -gt 0 -and $n -ne $Paragraph) { continue }
    $file = Join-Path $voiceDir ("p_{0:d2}.wav" -f $n)

    if ((Test-Path $file) -and -not $Force) {
        Write-Host ("Абзац {0}: уже записан ({1}) — пропуск (перезаписать: -Force)" -f $n, $file) -ForegroundColor DarkGray
        continue
    }

    while ($true) {
        Write-Host ("=" * 74) -ForegroundColor DarkGray
        Write-Host ("  Абзац {0} из {1}" -f $n, $total) -ForegroundColor Cyan
        Write-Host ("=" * 74) -ForegroundColor DarkGray
        Write-Host ""
        Write-Host $paragraphs[$i] -ForegroundColor White
        Write-Host ""

        $answer = Read-Host "Enter — начать запись | s — пропустить | q — выход"
        if ($answer -eq "q") { Write-Host "Остановлено."; exit 0 }
        if ($answer -eq "s") { break }

        for ($c = 3; $c -ge 1; $c--) {
            Write-Host ("  {0}..." -f $c) -ForegroundColor Yellow
            Start-Sleep -Seconds 1
        }

        Write-Host "  ● Запись идёт. Enter — остановить." -ForegroundColor Red
        $proc = Start-Recording -Ffmpeg $ffmpeg -AudioDevice $Device -OutPath $file
        [void](Read-Host)
        Stop-Recording -Process $proc
        if ($proc.ExitCode -ne 0) {
            $err = $proc.StandardError.ReadToEnd()
            Write-Host ("  Ошибка записи (код {0}): {1}" -f $proc.ExitCode, $err) -ForegroundColor Red
            continue
        }

        $duration = Get-WavDuration -Path $file
        Write-Host ("  Записано: {0} ({1} с)" -f $file, $duration) -ForegroundColor Green

        $action = Read-Host "Enter — принять | p — прослушать | r — перезаписать | q — выход"
        if ($action -eq "q") { Write-Host "Остановлено."; exit 0 }
        if ($action -eq "p") {
            Start-Process $file
            $action = Read-Host "Enter — принять | r — перезаписать | q — выход"
            if ($action -eq "q") { Write-Host "Остановлено."; exit 0 }
        }
        if ($action -eq "r") { continue }
        break
    }
}

Write-Host ""
Write-Host "Запись завершена. Сборка дорожки и подмешивание:" -ForegroundColor Cyan
Write-Host ("  python pitch/build_voice.py --lang {0}" -f $Lang)
