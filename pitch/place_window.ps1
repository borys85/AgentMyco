<# .SYNOPSIS
   Переносит окно на монитор съёмки и задаёт ему размер 1920x1080.

   .DESCRIPTION
   Снимать будем регион рабочего стола: захват конкретного окна через
   gdigrab `title=` для Chrome возвращает пустой кадр (содержимое рисуется на
   GPU, GDI его не видит), а регион экрана фиксирует уже собранный DWM кадр.
   Поэтому окно нужно явно поставить в регион съёмки.

   Монитор съёмки по умолчанию — 2560,0 1920x1080 (второй дисплей; основной
   имеет логическое разрешение 1707x960 и для 1080p не годится).

   .EXAMPLE
   place_window.ps1 -Title "AgentMyco Scenario"
   place_window.ps1 -Title "AgentMyco Dashboard" -Partial 0.62
#>
param(
    [Parameter(Mandatory = $true)][string]$Title,
    # Координаты и размер — ФИЗИЧЕСКИЕ пиксели: процесс объявляет себя
    # per-monitor DPI-aware, поэтому MoveWindow ждёт реальные 2560x1440, а не
    # виртуализованные 1707x960.
    [int]$X = 0,
    [int]$Y = 0,
    [int]$Width = 2560,
    [int]$Height = 1440,
    # Доля высоты окна, занимаемая контентом: для Chrome отнимает панель вкладок
    # и адресную строку, чтобы страница была во весь кадр, а не со служебной полосой.
    [double]$Partial = 1.0,
    # Развернуть на весь монитор (SW_MAXIMIZE): надёжнее ручного размера, когда
    # логические размеры монитора и окна не совпадают из-за масштабирования.
    [switch]$Maximize,
    # cycle — поднять и отпустить (обычный случай); on — держать поверх остальных
    # на всё время записи (иначе редактор перекрывает кадр); off — снять флаг.
    [ValidateSet("cycle", "on", "off")][string]$TopmostMode = "cycle",
    # Только переключить topmost, не трогая позицию: снятие флага после записи
    # не должно разворачивать окно обратно в оконный режим.
    [switch]$NoReposition,
    [int]$TimeoutSec = 30
)

$ErrorActionPreference = "Stop"

# DPI-awareness до любых вызовов user32: иначе координаты и размеры окна
# виртуализуются (физические пиксели делятся на 1.5) и окно встаёт не туда.
Add-Type @"
namespace NativeWin {
  public class Dpi {
    [System.Runtime.InteropServices.DllImport("user32.dll")]
    public static extern bool SetProcessDpiAwarenessContext(System.IntPtr value);
  }
}
"@
try { [void][NativeWin.Dpi]::SetProcessDpiAwarenessContext([IntPtr]::new(-4)) } catch { }

# P/Invoke в отдельном namespace: без него Add-Type подставляет исходник внутрь
# собственного класса, и объявление типа становится невалидным.
Add-Type @"
namespace NativeWin {
  public class Win32 {
    [System.Runtime.InteropServices.DllImport("user32.dll")]
    public static extern bool MoveWindow(System.IntPtr h, int x, int y, int w, int ht, bool repaint);
    [System.Runtime.InteropServices.DllImport("user32.dll")]
    public static extern bool SetForegroundWindow(System.IntPtr h);
    [System.Runtime.InteropServices.DllImport("user32.dll")]
    public static extern bool ShowWindow(System.IntPtr h, int n);
    [System.Runtime.InteropServices.DllImport("user32.dll")]
    public static extern bool SetWindowPos(System.IntPtr h, System.IntPtr after, int x, int y, int cx, int cy, uint flags);
    [System.Runtime.InteropServices.DllImport("user32.dll")]
    public static extern bool IsIconic(System.IntPtr h);
  }
}
"@

# HWND_TOPMOST = -1, HWND_NOTOPMOST = -2; SWP_NOMOVE|SWP_NOSIZE|SWP_SHOWWINDOW
$HWND_TOPMOST = [IntPtr]::new(-1)
$HWND_NOTOPMOST = [IntPtr]::new(-2)
$SWP_FLAGS = 0x0001 -bor 0x0002 -bor 0x0040

# Окно консоли принадлежит не powershell.exe, а хосту терминала, поэтому ищем
# по заголовку среди всех процессов, а не по MainWindowHandle запущенного PID.
$deadline = (Get-Date).AddSeconds($TimeoutSec)
$target = $null
while ((Get-Date) -lt $deadline) {
    $target = Get-Process -ErrorAction SilentlyContinue |
        Where-Object { $_.MainWindowTitle -like "*$Title*" -and $_.MainWindowHandle -ne [IntPtr]::Zero } |
        Select-Object -First 1
    if ($target) { break }
    Start-Sleep -Milliseconds 300
}
if (-not $target) { Write-Error "Окно '$Title' не найдено за $TimeoutSec с"; exit 1 }

$hwnd = $target.MainWindowHandle
# SW_RESTORE только для свёрнутого окна: для развёрнутого он вернул бы оконный
# размер, и кадр снялся бы не с того, что мы настроили.
if ([NativeWin.Win32]::IsIconic($hwnd)) {
    [void][NativeWin.Win32]::ShowWindow($hwnd, 9)
    Start-Sleep -Milliseconds 400
}
if ($NoReposition) {
    # Позицию не трогаем: режим только для переключения topmost.
} else {
    # Сначала переносим окно на монитор съёмки, и только потом разворачиваем:
    # SW_MAXIMIZE разворачивает окно на ТОМ мониторе, где оно сейчас, а второй
    # дисплей в этой конфигурации не отрисовывает окна — кадр остаётся пустым.
    [void][NativeWin.Win32]::MoveWindow($hwnd, $X, $Y, $Width, [int]($Height * $Partial), $true)
    Start-Sleep -Milliseconds 300
    if ($Maximize) {
        [void][NativeWin.Win32]::ShowWindow($hwnd, 3)      # SW_MAXIMIZE — на весь монитор
    }
}
[void][NativeWin.Win32]::SetForegroundWindow($hwnd)
# Windows не даёт чужому процессу поднять окно наверх (foreground lock), поэтому
# поднимаем через topmost и сразу снимаем флаг — иначе окно висело бы над всеми.
# При TopmostMode=on флаг держим до конца записи: редактор иначе возвращает себя
# поверх уже во время прогона (проверено на дубле pytest).
if ($TopmostMode -eq "off") {
    [void][NativeWin.Win32]::SetWindowPos($hwnd, $HWND_NOTOPMOST, 0, 0, 0, 0, $SWP_FLAGS)
} elseif ($TopmostMode -eq "on") {
    [void][NativeWin.Win32]::SetWindowPos($hwnd, $HWND_TOPMOST, 0, 0, 0, 0, $SWP_FLAGS)
} else {
    [void][NativeWin.Win32]::SetWindowPos($hwnd, $HWND_TOPMOST, 0, 0, 0, 0, $SWP_FLAGS)
    Start-Sleep -Milliseconds 300
    [void][NativeWin.Win32]::SetWindowPos($hwnd, $HWND_NOTOPMOST, 0, 0, 0, 0, $SWP_FLAGS)
}
Start-Sleep -Milliseconds 700

if ($Maximize) {
    Write-Host "OK pid=$($target.Id) '$($target.MainWindowTitle)' -> maximized"
} elseif ($NoReposition) {
    Write-Host "OK pid=$($target.Id) '$($target.MainWindowTitle)' -> topmost=$TopmostMode"
} else {
    Write-Host "OK pid=$($target.Id) '$($target.MainWindowTitle)' -> ${X},${Y} ${Width}x$([int]($Height * $Partial))"
}
