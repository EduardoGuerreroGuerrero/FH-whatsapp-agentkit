# agent/datos_personales.py — Solicitudes de habeas data por WhatsApp (Ley 1581 de 2012)

"""
Respuestas fijas (sin LLM) para que el cliente ejerza sus derechos desde el chat:

- "BAJA" / "no quiero promociones"      -> revocatoria de publicidad (se aplica de inmediato)
- "borrar mis datos" / "eliminar mis datos" -> supresion (15 dias habiles)
- "que datos tienen de mi"               -> consulta (10 dias habiles)
- "politica de datos" / "privacidad"     -> solo el enlace a la politica

Las solicitudes quedan registradas en Fruppy POS (Clientes y datos) con su fecha limite.
"""

import re
import unicodedata

URL_POLITICA = "pos.fruppyhelados.com/privacidad"


def _normalizar(texto: str) -> str:
    sin_tildes = unicodedata.normalize("NFKD", texto or "")
    sin_tildes = "".join(c for c in sin_tildes if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", sin_tildes.lower())).strip()


_REVOCATORIA = re.compile(
    r"^(baja|stop|darme de baja|dar de baja)$"
    r"|no (quiero|deseo) (recibir )?(mas )?(promociones|publicidad|mensajes promocionales|ofertas)"
)
_SUPRESION = re.compile(r"(borr|elimin|suprim)\w* (todos )?(mis|los) datos")
_CONSULTA = re.compile(r"que datos (personales )?(tienen|guardan|tiene) (de mi|mios|sobre mi)")
_POLITICA = re.compile(r"politica de (datos|privacidad|tratamiento)|habeas data|tratamiento de datos|^privacidad$")


def detectar_solicitud(texto: str) -> str | None:
    """Devuelve 'revocatoria', 'supresion', 'consulta', 'politica' o None."""
    t = _normalizar(texto)
    if not t or len(t) > 160:
        return None
    if _REVOCATORIA.search(t):
        return "revocatoria"
    if _SUPRESION.search(t):
        return "supresion"
    if _CONSULTA.search(t):
        return "consulta"
    if _POLITICA.search(t):
        return "politica"
    return None


def respuesta_para(tipo: str, registrada: bool) -> str:
    """Texto que recibe el cliente. `registrada` indica si quedo guardada en el POS."""
    if tipo == "revocatoria":
        return (
            "Listo ✅ No te enviaremos más promociones por WhatsApp. "
            "Seguiremos respondiendo cuando tú nos escribas o sobre tus pedidos. "
            f"Política de datos: {URL_POLITICA}"
        )
    if tipo == "politica":
        return (
            f"Puedes leer nuestra política de tratamiento de datos aquí: {URL_POLITICA} 🔒\n"
            "Si quieres saber qué datos tenemos de ti escribe *qué datos tienen de mí*; "
            "para borrarlos, *borrar mis datos*; para no recibir promociones, *BAJA*."
        )
    plazo = "10 días hábiles" if tipo == "consulta" else "15 días hábiles"
    accion = "consultar tus datos" if tipo == "consulta" else "borrar tus datos"
    if not registrada:
        return (
            f"Recibimos tu solicitud para {accion} 🙏 En este momento no pude registrarla en el sistema; "
            "por favor escríbenos al 3045686743 o a fruppyhelados@outlook.com y la atendemos. "
            f"Política: {URL_POLITICA}"
        )
    return (
        f"Recibimos tu solicitud para {accion} ✅ Te responderemos por este medio en máximo {plazo}. "
        "Puede que te pidamos confirmar tu identidad antes. "
        f"Política: {URL_POLITICA}"
    )
