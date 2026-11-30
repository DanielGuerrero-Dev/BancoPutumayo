# Publicar Banco Putumayo (BPUT) con Vercel

Use `bancoputumayo.com.co` como referencia de dominio de prueba y configure los registros DNS del dominio que controle. Vercel da acceso por HTTPS a la billetera en / y al centro de control en /operaciones/. Los cinco servicios corren en un host con Docker Compose. SQLite y los respaldos se guardan en los volúmenes de ese host.

## 1. Servidor de Docker

Use un host encendido y un dominio o subdominio apuntando al host. En la raíz del repositorio cree un archivo .env privado con:

    MAREA_PUBLISHED=1
    MAREA_ENGINEER_PHONE=<celular colombiano del ingeniero>
    MAREA_ENGINEER_PASSWORD=<contraseña privada de al menos 16 caracteres>

Arranque con `docker compose up -d --build --wait`. Instale Caddy en el host y use el Caddyfile de esta carpeta. Defina MAREA_ORIGIN_HOST como el dominio del host en el entorno del servicio Caddy. Por ejemplo, para validar:

    MAREA_ORIGIN_HOST=origen.bancoputumayo.com.co caddy validate --config deploy/vercel/Caddyfile --adapter caddyfile

Permita los puertos HTTPS y HTTP de Caddy para servir HTTPS y obtener el certificado. Compose escucha los puertos 8000–8004 en loopback. Caddy publica las rutas web de la billetera y del monitor. Las operaciones internas de los workers y del servicio de estado se quedan en el host.

## 2. Proyecto de Vercel

Importe el repositorio, elija deploy/vercel como **Root Directory**, seleccione **Other** y deje los comandos de instalación y compilación predeterminados. Añada MAREA_ORIGIN con el origen HTTPS de Caddy, por ejemplo https://origen.bancoputumayo.com.co. Despliegue. El proyecto usa la configuración programática de Vercel para enviar las solicitudes al host por el mismo dominio que visita el navegador.

## 3. Verificación del enlace

1. Abra la URL de Vercel. Registre una cuenta con un celular de prueba colombiano y confirme que inicia con saldo cero.
2. Abra /operaciones/ y entre con el celular y la contraseña privada configurados. Durante una caída simulada, compruebe que la billetera sigue operando y que la referencia aparece en el panel.
3. Cierre la sesión de la billetera y confirme que el panel conserva su propia sesión.

La billetera opera con saldo simulado. El registro trata el celular como identificador y carece de verificación por SMS. El modo publicado exige contraseña privada para el ingeniero, deshabilita el acceso a cuentas precargadas y verifica la restauración ATAM en una copia aislada. Los escenarios ATAM se ejecutan con las cuentas internas. Las sesiones web duran una hora y piden reingreso después de reiniciar su servicio.

En modo local, el centro de control atiende en http://localhost:8004 y la billetera en http://localhost:8000.
