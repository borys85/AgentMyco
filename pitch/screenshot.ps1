<# .SYNOPSIS
   Захват окна по заголовку в PNG (PrintWindow + PW_RENDERFULLCONTENT).
   .EXAMPLE
   screenshot.ps1 -Title "AgentMyco" -OutFile "pitch/screenshots/incident.png"
   screenshot.ps1 -Process powershell -Title "AgentMyco Scenario" -OutFile "pitch/screenshots/terminal.png"
#>
param(
    [Parameter(Mandatory = $true)][string]$Title,
    [Parameter(Mandatory = $true)][string]$OutFile,
    [string]$Process = "chrome"
)

Add-Type -AssemblyName System.Drawing

$sig = @'
using System;
using System.Runtime.InteropServices;
public class Win32Cap {
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr hWnd, IntPtr hdcBlt, uint nFlags);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
}
'@
Add-Type -TypeDefinition $sig -ErrorAction Stop

$out = [System.IO.Path]::GetFullPath($OutFile)
$dir = [System.IO.Path]::GetDirectoryName($out)
if ($dir) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }

$target = $null
foreach ($p in Get-Process -Name $Process -ErrorAction SilentlyContinue) {
    $h = $p.MainWindowHandle
    if ($h -eq [IntPtr]::Zero) { continue }
    if ($p.MainWindowTitle -match [regex]::Escape($Title)) { $target = $p; break }
}
if (-not $target) { Write-Error "Окно '$Title' не найдено"; exit 1 }

$rect = New-Object Win32Cap+RECT
[void][Win32Cap]::GetWindowRect($target.MainWindowHandle, [ref]$rect)
$w = $rect.Right - $rect.Left
$h = $rect.Bottom - $rect.Top

$bmp = New-Object System.Drawing.Bitmap($w, $h)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$hdc = $g.GetHdc()
[void][Win32Cap]::PrintWindow($target.MainWindowHandle, $hdc, 2)
$g.ReleaseHdc($hdc)
$g.Dispose()
$bmp.Save($out, [System.Drawing.Imaging.ImageFormat]::Png)
$bmp.Dispose()

Write-Host "OK pid=$($target.Id) ${w}x${h} -> $out"
