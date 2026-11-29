<# .SYNOPSIS
   Захват видимого окна с экрана (CopyFromScreen) — работает для DirectX-окон
   (Windows Terminal), где PrintWindow отдаёт устаревший кадр.
   .EXAMPLE
   screenshot_screen.ps1 -Title "AgentMyco Scenario" -OutFile "pitch/screenshots/terminal.png"
#>
param(
    [Parameter(Mandatory = $true)][string]$Title,
    [Parameter(Mandatory = $true)][string]$OutFile
)

Add-Type -AssemblyName System.Drawing

$sig = @'
using System;
using System.Runtime.InteropServices;
public class Win32Scr {
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
}
'@
Add-Type -TypeDefinition $sig -ErrorAction Stop
[void][Win32Scr]::SetProcessDPIAware()

$out = [System.IO.Path]::GetFullPath($OutFile)
$dir = [System.IO.Path]::GetDirectoryName($out)
if ($dir) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }

$target = $null
foreach ($p in Get-Process -ErrorAction SilentlyContinue) {
    $h = $p.MainWindowHandle
    if ($h -eq [IntPtr]::Zero) { continue }
    if ($p.MainWindowTitle -match [regex]::Escape($Title)) { $target = $p; break }
}
if (-not $target) { Write-Error "Окно '$Title' не найдено"; exit 1 }

$hwnd = $target.MainWindowHandle
[void][Win32Scr]::ShowWindow($hwnd, 3)   # SW_MAXIMIZE
[void][Win32Scr]::SetForegroundWindow($hwnd)
Start-Sleep -Milliseconds 700

$rect = New-Object Win32Scr+RECT
[void][Win32Scr]::GetWindowRect($hwnd, [ref]$rect)
$w = $rect.Right - $rect.Left
$h = $rect.Bottom - $rect.Top

$bmp = New-Object System.Drawing.Bitmap($w, $h)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($rect.Left, $rect.Top, 0, 0, (New-Object System.Drawing.Size($w, $h)))
$g.Dispose()
$bmp.Save($out, [System.Drawing.Imaging.ImageFormat]::Png)
$bmp.Dispose()

Write-Host "OK pid=$($target.Id) ${w}x${h} -> $out"
