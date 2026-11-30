# Banco Putumayo (BPUT)

*Impulsando el sur, construyendo futuro*

Dominio de prueba: `bancoputumayo.com.co`. Contacto: `contacto@bancoputumayo.com.co`. Soporte: `soporte@bancoputumayo.com.co`.

Dos workers idénticos procesan depósitos, retiros y transferencias. El gateway alterna las solicitudes y el servicio de estado confirma cada decisión en SQLite. El monitor observa los servicios por HTTP y conserva la evidencia ATAM en un volumen.

    Cliente --> gateway:8000 --> worker-node-a:8001 --+
                         +-----> worker-node-b:8002 --+--> state-backup-service:8003 --> state_data
    Navegador --> monitor-atam-service:8004 --> HTTP a los servicios
                              +--> atam_results

## Accesos de demostración

En http://localhost:8000 ingrese con el celular 3000000001 (Ana) o 3000000002 (Luis) y BPUT.Demo9. Para crear otra cuenta use Crear mi billetera, indique nombre, celular colombiano y contraseña. Después de crearla, inicie sesión con su celular y contraseña. La cuenta comienza con saldo cero. Para transferir ingrese el celular del destinatario. Cada sesión solo opera su cuenta. La billetera permite consultar el historial y exportar CSV. Los registros anteriores a la actualización carecen de fecha histórica.

En http://localhost:8004 ingrese con usuario `1` y contraseña `1`. Las sesiones del panel y la billetera funcionan simultáneamente en dos pestañas. Las contraseñas compartidas corresponden al laboratorio local.

Para la demo manual por PowerShell, abra una consola en la raíz del proyecto y ejecute después del arranque:

    $serviceKey = docker compose exec -T gateway cat /run/marea/service.key
    $PSDefaultParameterValues = @{"Invoke-RestMethod:Headers"=@{"X-Marea-Service"=$serviceKey.Trim()}}

El script demo.ps1 configura su acceso de servicio automáticamente. El flujo de GitHub Actions se encuentra en .github/workflows/ci.yml.

Para llevar la billetera y el centro de control a un enlace HTTPS, consulte [Publicar con Vercel](deploy/vercel/README.md).

El archivo `.env.example` contiene las variables de configuración del servidor.

## Arranque

Requiere Docker Desktop con contenedores Linux, Docker Compose v2 y puertos 8000–8004 disponibles. Para la demo automatizada se usa PowerShell. Desde la carpeta del proyecto ejecute:

    docker compose up --build

Para ejecución en segundo plano use `docker compose up -d --build --wait`. Consulte el [gateway](http://localhost:8000), el [panel](http://localhost:8004) y la documentación interactiva en /docs de cada servicio.

|Puerto|Servicio|Operaciones principales|
|---|---|---|
|8000|Gateway|POST /transactions, GET /accounts/{id}, GET /nodes/status, POST /atam/run/{scenario}, GET /atam/results|
|8001 y 8002|Worker A y B|POST /process, GET /health, GET /metrics, POST /admin/fail, /admin/degrade?delay_ms=2500 y /admin/recover|
|8003|Estado|POST /transactions/commit, /audit, /backup y /restore/{backup_id}. GET /accounts/{id}, /backups, /integrity, /metrics y /health|
|8004|Monitor|GET /, /status, /health, /metrics y /atam/results. POST /atam/run/{scenario} y /control/{node}/{action}|

## Demostración en Windows

1. Desde PowerShell en la raíz del proyecto, consulte el estado y registre una transferencia.

       docker compose ps
       $tx = @{operation="transfer";account="A1";destination="A2";amount_cents=1;idempotency_key=[guid]::NewGuid().ToString()} | ConvertTo-Json
       Invoke-RestMethod http://localhost:8000/transactions -Method Post -ContentType application/json -Body $tx

   Repita la última línea para comprobar idempotencia. El nodo que atiende puede cambiar. Las cuentas A1–A5 comienzan con 100000 centavos cada una en un volumen nuevo. Use deposit, withdraw o transfer. Los montos son enteros en centavos. Un monto superior a 1000000 excede el límite y uno superior a 500000 dentro del límite activa la regla de fraude.

2. Simule una caída real desde el host.

       docker stop worker-node-a

3. Repita la solicitud del paso 1, observe el nodo B en la respuesta, el panel y los logs.

       docker compose logs --tail 20 gateway
       Invoke-RestMethod http://localhost:8000/nodes/status

4. Reincorpore A. Tras dos sondeos sanos vuelve al reparto.

       docker start worker-node-a
       Start-Sleep -Seconds 4
       Invoke-RestMethod http://localhost:8000/nodes/status

5. Cree y restaure un respaldo en una ventana sin otras escrituras. Restaurar sustituye la base actual por el estado del respaldo.

       $b = Invoke-RestMethod http://localhost:8003/backup -Method Post
       Invoke-RestMethod "http://localhost:8003/restore/$($b.backup_id)" -Method Post
       Invoke-RestMethod http://localhost:8003/integrity

6. Ejecute los escenarios con los dos workers disponibles. Cada prueba de carga deposita 500 centavos en A5, la de failover hasta 150 y la de recuperación 10. Las tres pruebas adicionales acreditan hasta seis centavos en total en A5.

       .\scripts\demo.ps1 load
       .\scripts\demo.ps1 failover
       .\scripts\demo.ps1 degradation
       .\scripts\demo.ps1 workers-down
       .\scripts\demo.ps1 state-unavailable
       .\scripts\demo.ps1 recovery
       .\scripts\demo.ps1 restart
       Invoke-RestMethod http://localhost:8000/atam/results | ConvertTo-Json -Depth 8

Para toda la secuencia use `.\scripts\demo.ps1 all`. La opción stop-worker comprueba una parada real desde el host. El escenario failover mide el RTO con una caída HTTP simulada a mitad del tráfico. El monitor carece de acceso al socket Docker. Los resultados JSON de los escenarios sobreviven al reinicio en atam_results. Para detener el proyecto conservando los datos use `docker compose down`.

## Verificación de aceptación

|Prueba|Criterio|
|---|---|
|load|500 decisiones con concurrencia 50, p95 inferior a 500 ms y reparto 40–60 %. Los depósitos de la prueba deben confirmarse todos.|
|failover|Al menos 20 solicitudes/s, éxito ≥99 %, RTO ≤3 s. Contrasta las claves confirmadas con decisiones persistidas y los dos asientos por operación.|
|degradation|A demora 3 s, B confirma tras un reintento y cada referencia tiene dos asientos en total.|
|workers-down|Los dos workers dejan de atender. El gateway responde HTTP 503. Tras restaurarlos, la misma referencia confirma una sola vez.|
|state-unavailable|Los workers siguen sanos pero el estado responde HTTP 503. Tras recuperarlo, la misma referencia confirma una sola vez y SQLite conserva su integridad.|
|recovery|Compara los cinco saldos exactos con los esperados después de restaurar y verifica integridad y checksums.|
|restart|Comprueba los cinco saldos y la integridad tras reiniciar el contenedor de estado.|
|stop-worker|Comprueba que B responde durante una caída real y A se reincorpora.|

