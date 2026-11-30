"""Identidad y metadatos públicos de Banco Putumayo."""

BANK_NAME = "Banco Putumayo"
BANK_CODE = "BPUT"
BANK_SLOGAN = "Impulsando el sur, construyendo futuro"
BANK_DOMAIN = "bancoputumayo.com.co"
BANK_CONTACT_EMAIL = "contacto@bancoputumayo.com.co"
BANK_SUPPORT_EMAIL = "soporte@bancoputumayo.com.co"

# Cuentas precargadas para el entorno local.
DEMO_CLIENT_PASSWORD = "BPUT.Demo9"
DEMO_ENGINEER_PASSWORD = "1"


def api_branding(service: str) -> dict:
    return {
        "title": f"{BANK_NAME} · {service}",
        "description": f"{BANK_SLOGAN}. Correo de contacto de prueba {BANK_CONTACT_EMAIL}.",
        "contact": {
            "name": f"Soporte de {BANK_NAME}",
            "email": BANK_SUPPORT_EMAIL,
            "url": f"https://{BANK_DOMAIN}",
        },
    }


def report_branding() -> dict:
    return {
        "organizacion": BANK_NAME,
        "codigo": BANK_CODE,
    }
