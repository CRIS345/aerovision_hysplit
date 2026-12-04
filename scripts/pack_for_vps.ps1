# Script para empaquetar AeroVision IDEAM para despliegue en VPS
$tarFile = "aerovision_deploy.tar.gz"

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "   Empaquetando AeroVision IDEAM para despliegue en VPS   " -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan

if (Test-Path $tarFile) {
    Remove-Item $tarFile -Force
}

$startTime = Get-Date
Write-Host "Iniciando compresion (esto puede tardar 1-2 minutos)..." -ForegroundColor Yellow

# Ejecutar compresión con tar nativo de Windows
tar -czf $tarFile `
  --exclude='.venv' `
  --exclude='tpi' `
  --exclude='__pycache__' `
  --exclude='*.pyc' `
  --exclude='.pytest_cache' `
  --exclude='experience-builder/client/node_modules' `
  --exclude='experience-builder/server/node_modules' `
  --exclude='scratch' `
  --exclude='page_results' `
  --exclude='aerovision_results' `
  --exclude='data/outputs/*' `
  --exclude='data/meteo/*.tmp' `
  --exclude='*.tar.gz' `
  .

$elapsed = [math]::Round(((Get-Date) - $startTime).TotalSeconds, 1)

Write-Host "Verificando integridad del archivo generado..." -ForegroundColor Yellow
tar -tf $tarFile > $null 2>&1
if ($LASTEXITCODE -eq 0) {
    $sizeMB = [math]::Round(((Get-Item $tarFile).Length / 1MB), 2)
    Write-Host "`n[OK] Paquete COMPLETADO Y VERIFICADO: $tarFile ($sizeMB MB en $elapsed seg)" -ForegroundColor Green
    Write-Host "`nPuedes subirlo con tranquilidad:" -ForegroundColor Cyan
    Write-Host "scp $tarFile usuario@IP_DEL_VPS:~/"
} else {
    Write-Host "`n[ERROR] El archivo tar se genero con errores o incompleto." -ForegroundColor Red
}
