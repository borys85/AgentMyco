<# .SYNOPSIS
   Синтез одной реплики закадрового голоса через Windows SAPI (System.Speech).

   .DESCRIPTION
   Текст читается из UTF-8 файла (чтобы не ломать кавычки/кириллицу в аргументах),
   сохраняется в WAV единого формата: 44100 Гц, 16 бит, моно. Формат фиксирован,
   потому что дорожка потом склеивается по таймлайну в build_voice.py.

   .EXAMPLE
   tts.ps1 -TextFile pitch/_voice/p_01.txt -Voice "Microsoft Irina Desktop" -Rate 0 -Out pitch/_voice/p_01.wav
#>
param(
    [Parameter(Mandatory = $true)][string]$TextFile,
    [Parameter(Mandatory = $true)][string]$Voice,
    [int]$Rate = 0,
    [Parameter(Mandatory = $true)][string]$Out
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Speech

$text = [System.IO.File]::ReadAllText($TextFile, [System.Text.Encoding]::UTF8)
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$synth.SelectVoice($Voice)
$synth.Rate = $Rate
$synth.Volume = 100

$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
    44100,
    [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
    [System.Speech.AudioFormat.AudioChannel]::Mono
)
$outPath = [System.IO.Path]::GetFullPath($Out)
$synth.SetOutputToWaveFile($outPath, $format)
$synth.Speak($text)
$synth.SetOutputToNull()
$synth.Dispose()
Write-Host "OK -> $outPath"
