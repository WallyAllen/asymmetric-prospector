# Empaqueta la app de escritorio en app\Prospector.exe y crea el acceso directo
# en el menú Inicio. Volver a correrlo solo hace falta si cambia
# scripts\prospector_app.py: el resto de la app se lee de prospector\ al abrirla.
#   powershell -ExecutionPolicy Bypass -File scripts\armar_app.ps1
$ErrorActionPreference = "Stop"
$raiz = Split-Path $PSScriptRoot -Parent
$tmp = Join-Path $env:TEMP "prospector-build"
python -m PyInstaller --noconfirm --windowed --onedir --name Prospector `
  --icon "$raiz\prospector\panel\icono.ico" `
  --distpath "$raiz\app-dist" --workpath $tmp --specpath $tmp `
  "$raiz\scripts\prospector_app.py"
# onedir deja app-dist\Prospector\; se sube un nivel a app\ para que el .exe
# quede en Prospector\app\ y encuentre la raíz del proyecto un nivel arriba.
if (Test-Path "$raiz\app") { Remove-Item "$raiz\app" -Recurse -Force }
Move-Item "$raiz\app-dist\Prospector" "$raiz\app"
Remove-Item "$raiz\app-dist" -Recurse -Force
$lnk = Join-Path ([Environment]::GetFolderPath("Programs")) "Prospector.lnk"
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$s.TargetPath = "$raiz\app\Prospector.exe"
$s.Arguments = ""
$s.WorkingDirectory = "$raiz\app"
$s.IconLocation = "$raiz\app\Prospector.exe,0"
$s.Description = "Buscar y contactar prospectos"
$s.Save()
Write-Host "Listo: $raiz\app\Prospector.exe"
