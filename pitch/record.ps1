<# .SYNOPSIS
   Запись фрагмента экрана в MP4 через ffmpeg gdigrab (для демо-видео).

   .DESCRIPTION
   Снимает фиксированный регион экрана (монитор 1920x1080) с заданной длительностью.
   Кадров 30 fps, кодек H.264, yuv420p — совместимо с VLC и браузерами жюри.
   Путь к ffmpeg берётся из imageio-ffmpeg, чтобы не требовать системный ffmpeg.

   .EXAMPLE
   record.ps1 -Seconds 55 -OutFile "pitch/takes/04-terminal-live-take1.mp4"
#>
param(
    [Parameter(Mandatory = $true)][int]$Seconds,
    [Parameter(Mandatory = $true)][string]$OutFile,
    [string]$Title = "",
    [int]$OffsetX = 2560,
    [int]$OffsetY = 0,
    [int]$Width = 1920,
    [int]$Height = 1080,
    [int]$Fps = 30
)

$ErrorActionPreference = "Stop"

$ffmpegbin = (python -c "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())").Trim()
if (-not (Test-Path $ffmpegbin)) { Write-Error "ffmpeg не найден: $ffmpegbin"; exit 1 }

$out = [System.IO.Path]::GetFullPath($OutFile)
$dir = [System.IO.Path]::GetDirectoryName($out)
if ($dir) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }

# Два режима: по заголовку окна (точный захват, не зависит от монитора) или регион рабочего стола.
# pad выравнивает размеры окна до чётных (требование H.264/yuv420p).
if ($Title) {
    & $ffmpegbin -hide_banner -loglevel error -y `
        -f gdigrab -framerate $Fps -draw_mouse 1 `
        -i "title=$Title" -t $Seconds `
        -vf "pad=ceil(iw/2)*2:ceil(ih/2)*2" `
        -c:v libx264 -preset veryfast -crf 20 -pix_fmt yuv420p `
        $out
} else {
    & $ffmpegbin -hide_banner -loglevel error -y `
        -f gdigrab -framerate $Fps -video_size "$Width`x$Height" `
        -offset_x $OffsetX -offset_y $OffsetY -draw_mouse 1 `
        -i desktop -t $Seconds -c:v libx264 -preset veryfast -crf 20 -pix_fmt yuv420p `
        $out
}

if ($LASTEXITCODE -ne 0) { Write-Error "ffmpeg завершился с кодом $LASTEXITCODE"; exit 1 }
if (-not (Test-Path $out)) { Write-Error "Файл не создан: $out"; exit 1 }

$info = Get-Item $out
Write-Host "OK $($info.Length) bytes -> $out"
