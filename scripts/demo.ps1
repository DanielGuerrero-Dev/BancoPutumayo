param([ValidateSet("all","load","failover","degradation","workers-down","state-unavailable","recovery","restart","stop-worker")][string]$Scenario="all")
$ErrorActionPreference="Stop"
Push-Location (Join-Path $PSScriptRoot "..")
try {
    $serviceKey = docker compose exec -T gateway cat /run/marea/service.key
    $PSDefaultParameterValues = @{"Invoke-RestMethod:Headers"=@{"X-Marea-Service"=$serviceKey.Trim()}}
    function Get-Balances {
        (1..5 | ForEach-Object { (Invoke-RestMethod "http://127.0.0.1:8003/accounts/A$_").balance_cents }) -join ","
    }
    function Wait-Service([string]$Url) {
        foreach ($attempt in 1..40) {
            try { Invoke-RestMethod $Url -TimeoutSec 2 | Out-Null; return } catch { Start-Sleep -Seconds 1 }
        }
        throw "Servicio indisponible: $Url"
    }
    function Deposit {
        $body=@{operation="deposit";account="A4";amount_cents=1;idempotency_key=[guid]::NewGuid().ToString()} | ConvertTo-Json
        Invoke-RestMethod http://127.0.0.1:8000/transactions -Method Post -ContentType application/json -Body $body
    }
    if ($Scenario -in "stop-worker","all") {
        Deposit
        try {
            docker stop worker-node-a | Out-Host
            if ($LASTEXITCODE) { throw "Fallo al detener A" }
            $r=Deposit
            if ($r.node -ne "worker-node-b" -or $r.status -ne "CONFIRMED") { throw "B no proceso la solicitud" }
            $r
            Start-Sleep -Seconds 3
            $status=Invoke-RestMethod http://127.0.0.1:8000/nodes/status
            if ($status.healthy.'worker-node-a') { throw "El gateway no detecto la caida" }
            docker compose logs --tail 12 gateway
        } finally {
            docker start worker-node-a | Out-Host
            Wait-Service http://127.0.0.1:8001/health
        }
        Start-Sleep -Seconds 3
        if (!(Invoke-RestMethod http://127.0.0.1:8000/nodes/status).healthy.'worker-node-a') { throw "A no se reincorporo" }
    }
    if ($Scenario -in "restart","all") {
        Deposit
        $before=Get-Balances
        Invoke-RestMethod http://127.0.0.1:8003/backup -Method Post
        docker compose restart state-backup-service
        if ($LASTEXITCODE) { throw "Fallo al reiniciar el estado" }
        Wait-Service http://127.0.0.1:8003/health
        if ($before -ne (Get-Balances) -or !(Invoke-RestMethod http://127.0.0.1:8003/integrity).ok) { throw "Fallo de persistencia" }
        Write-Output "PASS restart: $before"
    }
    foreach ($name in "load","failover","degradation","workers-down","state-unavailable","recovery") {
        if ($Scenario -in $name,"all") {
            $r=Invoke-RestMethod "http://127.0.0.1:8000/atam/run/$name" -Method Post -TimeoutSec 120
            $r | ConvertTo-Json -Depth 8
            if ($r.verdict -ne "PASS") { throw "FAIL $name" }
        }
    }
} finally { Pop-Location }

