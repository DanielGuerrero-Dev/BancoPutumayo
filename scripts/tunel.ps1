$ErrorActionPreference = "Stop"
Push-Location (Join-Path $PSScriptRoot "..")
$proc = $null
try {
    $cf = (Get-Command cloudflared -ErrorAction SilentlyContinue).Source
    if (-not $cf) { $cf = "C:\Program Files (x86)\cloudflared\cloudflared.exe" }
    if (-not (Test-Path $cf)) { throw "No se encontro cloudflared.exe" }

    Write-Host "[1/4] Verificando los 5 microservicios en Docker..."
    docker compose up -d --wait
    if ($LASTEXITCODE -ne 0) { throw "Error al iniciar Docker Compose" }

    Write-Host "[2/4] Iniciando proxy Caddy en Docker (puerto 8080)..."
    $caddyFile = (Resolve-Path "deploy\vercel\Caddyfile.local").Path
    $existing = docker ps -aq --filter "name=^bput-caddy$"
    if ($existing) { docker rm -f $existing | Out-Null }
    docker run -d --rm --name bput-caddy --network proyectofinal_default -p 127.0.0.1:8080:8080 -v "${caddyFile}:/etc/caddy/Caddyfile:ro" caddy:2-alpine | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Error al iniciar bput-caddy" }

    Write-Host "[3/4] Abriendo tunel HTTPS con Cloudflare..."
    $log = Join-Path $env:TEMP "bput-cloudflared.log"
    Remove-Item $log -ErrorAction SilentlyContinue
    $proc = Start-Process -FilePath $cf -ArgumentList "tunnel","--url","http://127.0.0.1:8080","--logfile",$log -NoNewWindow -PassThru

    $tunnelUrl = $null
    for ($i = 0; $i -lt 60; $i++) {
        if ($proc.HasExited) { throw "cloudflared termino inesperadamente (codigo $($proc.ExitCode))" }
        if (Test-Path $log) {
            $fs = [System.IO.File]::Open($log, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
            try {
                $sr = New-Object System.IO.StreamReader($fs)
                $text = $sr.ReadToEnd()
            } finally {
                $fs.Dispose()
            }
            if ($text -match 'https://[a-z0-9-]+\.trycloudflare\.com') {
                $tunnelUrl = $Matches[0]
                break
            }
        }
        Start-Sleep -Milliseconds 500
    }
    if (-not $tunnelUrl) { throw "No se obtuvo la URL de trycloudflare.com a tiempo. Revisa $log" }

    Write-Host "[4/4] Actualizando deploy/vercel/vercel.json y subiendo a GitHub..."
    $vercelJson = @"
{
  "`$schema": "https://openapi.vercel.sh/vercel.json",
  "framework": null,
  "outputDirectory": "public",
  "rewrites": [
    {
      "source": "/",
      "destination": "$tunnelUrl/"
    },
    {
      "source": "/:path*",
      "destination": "$tunnelUrl/:path*"
    }
  ]
}
"@
    $vercelPath = Join-Path (Get-Location) "deploy\vercel\vercel.json"
    [System.IO.File]::WriteAllText($vercelPath, $vercelJson + "`n", (New-Object System.Text.UTF8Encoding $false))
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        git add deploy/vercel/vercel.json
        git diff --cached --quiet -- deploy/vercel/vercel.json
        if ($LASTEXITCODE -ne 0) {
            git commit -m "Update Cloudflare tunnel URL for Vercel"
            if ($LASTEXITCODE -ne 0) { throw "Error en git commit" }
            git push origin main
            if ($LASTEXITCODE -ne 0) { throw "Error en git push" }
        }
    } finally {
        $ErrorActionPreference = $prevPref
    }

    Write-Host ""
    Write-Host "========================================================"
    Write-Host "LISTO! No cierres esta ventana mientras sustentas."
    Write-Host "Tunel activo : $tunnelUrl"
    Write-Host "Billetera    : https://bancoputumayo.vercel.app/"
    Write-Host "Panel ATAM   : https://bancoputumayo.vercel.app/operaciones/"
    Write-Host "Presiona Ctrl+C para detener el tunel."
    Write-Host "========================================================"
    Wait-Process -Id $proc.Id
} finally {
    if ($proc -and -not $proc.HasExited) {
        Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
    }
    Pop-Location
}
