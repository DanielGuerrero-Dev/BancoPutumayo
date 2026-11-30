# Evaluación ATAM · Banco Putumayo (BPUT)

## Árbol de utilidad

|Atributo|Escenario de calidad|Prioridad / dificultad|
|---|---|---|
|Disponibilidad|Detener A bajo 25 solicitudes/s. B atiende y se mide el tiempo hasta su primera respuesta confirmada posterior al fallo.|Alta / alta|
|Disponibilidad|Degradar el worker A por encima del tiempo límite. B confirma tras el reintento y el escritor aplica el efecto una vez.|Alta / media|
|Disponibilidad|Simular la caída simultánea de A y B. El gateway emite HTTP 503 y reanuda las confirmaciones tras recuperar la rotación.|Alta / media|
|Disponibilidad e integridad|Simular la indisponibilidad del servicio de estado con ambos workers sanos. Repetir la referencia tras recuperarlo y verificar el libro.|Alta / alta|
|Integridad|Repetir la misma clave concurrentemente, reiniciar el escritor y restaurar una copia. Comparar saldos y asientos.|Alta / alta|
|Rendimiento|Enviar 500 depósitos con 50 solicitudes en vuelo y medir percentiles, throughput y reparto.|Alta / media|

## Decisiones y sensibilidad

|Decisión|Beneficio y coste|Alternativa descartada para el laboratorio|
|---|---|---|
|Estado centralizado|Confirma saldos y asientos de forma coherente. Introduce un salto HTTP y una dependencia única.|Estado local por worker exige reconciliar operaciones concurrentes.|
|Workers activo-activo|Los dos procesan tráfico. Las repeticiones pueden llegar a distinto nodo, por lo que la clave se verifica dentro de la transacción del escritor.|Activo-pasivo desaprovecha el nodo de reserva durante la operación normal.|
|SQLite WAL con un escritor|Despliegue sencillo y commits atómicos. La serialización de escrituras limita el rendimiento.|Una base distribuida requiere coordinación y operación adicionales.|
|Un reintento con la misma clave|Limita la latencia acumulada y el número de envíos repetidos. Una segunda avería puede dejar al cliente sin respuesta concluyente.|Reintentos ilimitados multiplican la carga durante una caída. La protección contra efectos duplicados depende de la clave.|
|Dos muestras de salud a intervalos de un segundo|Reduce oscilaciones. La detección y reincorporación dependen de la fase de muestreo y la duración de los sondeos.|Una sola muestra reacciona antes pero retira nodos ante fallos transitorios.|

## Riesgos y mitigaciones

El gateway y el servicio de estado son puntos únicos de falla. La política restart: unless-stopped facilita el reinicio tras un fallo del proceso. El volumen persistente protege los commits al recrear un contenedor. Los respaldos cada 30 segundos conservan las cinco últimas copias y permiten restaurar un punto anterior. Un daño al disco del host puede afectar a la base y a todas sus copias. El monitor es una instancia única para observación y pruebas. Su caída no interrumpe el procesamiento.

Los controles administrativos y las APIs están pensados para una red de demostración de confianza. Aísle el laboratorio de redes públicas. La restauración requiere una ventana sin tráfico si se desea conservar operaciones posteriores. La latencia depende del disco, de Docker Desktop y de la carga simultánea. El RTO del runner corresponde al comienzo de la orden de caída hasta la terminación de la primera solicitud iniciada después y confirmada en B.

## No-riesgos bajo las condiciones probadas

Un reenvío idéntico a otro worker conserva el resultado gracias a la decisión persistida por UUID. Un rechazo de negocio no modifica saldos. Los asientos y el saldo se actualizan en un único commit. Las transacciones entre cuentas tienen una contrapartida del mismo monto. Los depósitos y retiros usan una cuenta de contrapartida interna.

## Mejoras futuras

Desplegar múltiples gateways tras VIP o DNS con chequeos de salud. Replicar el estado mediante Postgres con replicación y elección de primario, o evaluar un almacén con consenso Raft. Conservar respaldos fuera del host y proteger los controles con autenticación.

## Preguntas de sustentación

1. **¿Qué parte es activo-activo?** Los dos workers aceptan solicitudes al mismo tiempo.
2. **¿Cómo se evita un doble débito?** El escritor recupera la decisión por UUID dentro de BEGIN IMMEDIATE.
3. **¿Qué pasa si se pierde la respuesta después del commit?** Reenviar la misma solicitud recupera la decisión original.
4. **¿Cómo se evita un sobregiro concurrente?** El escritor comprueba el saldo dentro de la transacción que lo modifica.
5. **¿Qué mide p95?** El tiempo dentro del cual terminaron al menos 95 % de las solicitudes enviadas.
6. **¿Cómo regresa un worker?** El gateway exige dos sondeos de salud consecutivos exitosos.
7. **¿Qué demuestra el checksum?** Detecta cambios en los bytes de la copia respecto a su huella registrada. La verificación contable comprueba otra propiedad.
8. **¿Qué diferencia hay entre reinicio y restauración?** El reinicio abre la base del volumen actual. La restauración recupera el punto guardado en una copia.
9. **¿Cómo se mide la pérdida?** El runner busca en el estado durable las claves que el cliente vio confirmadas.
10. **¿Qué sucede si falla el escritor?** Los workers siguen vivos pero no pueden confirmar operaciones hasta que se recupere.
