# agent/pedidos.py — Extraccion y notificacion de pedidos confirmados
# Generado por AgentKit

"""
Cuando la conversacion con el cliente ya tiene todo lo necesario para armar y despachar
un pedido (nombre, direccion, telefono, producto/cantidad y medio de pago), se le avisa
por WhatsApp al numero encargado de prepararlo (ver config/business.yaml -> pedidos.numero_preparador).

Import local de agent.brain dentro de las funciones (no arriba del archivo): brain.py
importa cosas de este modulo, e importarse mutuamente arriba rompe con ImportError.
"""

import hashlib
import json
import logging
import re
import uuid

from agent.tools import cargar_info_negocio

VERSION_AVISO_DATOS = "2026-12-20"

logger = logging.getLogger("agentkit")

# Claves del pedido y como pedirlas cuando faltan.
CAMPOS_REQUERIDOS: dict[str, str] = {
    "pedido": "que producto(s) quieres y en que cantidad",
    "medio_pago": "como vas a pagar (efectivo contraentrega o transferencia a la llave)",
    "nombre": "tu nombre completo",
    "direccion": "la direccion de entrega",
    "telefono": "un numero de telefono de contacto",
}

_VALORES_VACIOS = {"", "null", "none", "no especificado", "no disponible", "n/a", "desconocido"}

_PROMPT_EXTRACCION = """Lee la conversacion entre un cliente y el negocio y extrae, si aparecen,
estos datos del pedido. Responde UNICAMENTE un JSON valido con estas claves,
sin texto adicional, sin markdown, sin explicaciones:

{{
  "pedido": "productos y cantidades que pidio el cliente, o null si no se sabe",
  "medio_pago": "efectivo contraentrega, o transferencia a la llave (tambien si nombra un banco o billetera), o null si no lo ha dicho",
  "nombre": "nombre completo del cliente, o null si no lo dio",
  "direccion": "direccion de entrega, o null si no la dio",
  "telefono": "numero de telefono de contacto, o null si no lo dio",
  "tipo": "recoger si el cliente dijo que recoge el pedido en el local, si no domicilio",
  "valor_producto": numero entero (pesos colombianos, sin puntos ni simbolo de pesos) con la
    suma del valor de los productos pedidos, calculado con el menu de abajo, o null si no se
    puede calcular,
  "items": lista opcional de objetos [{{"sku": "SKU_DEL_MENU", "cantidad": 1, "sabores": ["nombre sabor"]}}]
    cuando el menu incluya SKUs; si no hay SKUs, []. En los jugos, "sabores" lleva la fruta
}}

Menu y precios del negocio (usalo unicamente para calcular "valor_producto"):
{menu}

Conversacion:
{conversacion}

Ultimo mensaje del cliente:
{mensaje}

JSON:"""


def _obtener_menu_texto() -> str:
    """
    Si `FRUPPY_POS_API_ENABLED=1`, usa el catálogo en vivo del POS (`GET /bot-api/catalog`)
    para incluir SKUs, precios exactos y disponibilidad actual. Si está apagado o falla la red,
    usa la sección del menú en `config/prompts.yaml` como respaldo.
    """
    from agent.fruppy_api import formatear_catalogo_para_prompt, obtener_pos_client

    client = obtener_pos_client()
    if client.activo:
        catalogo = client.obtener_catalogo()
        texto_pos = formatear_catalogo_para_prompt(catalogo)
        if texto_pos:
            return texto_pos

    from agent.brain import cargar_system_prompt  # import local: ver docstring del modulo

    system_prompt = cargar_system_prompt()
    inicio = system_prompt.find("## Menu completo")
    fin = system_prompt.find("## Tus capacidades")
    if inicio == -1 or fin == -1 or fin <= inicio:
        return ""
    return system_prompt[inicio:fin].strip()


def formatear_pesos(valor: int) -> str:
    """Formatea un entero como pesos colombianos: 15000 -> '$15.000'."""
    return f"${valor:,}".replace(",", ".")


def texto_valor_producto(pedido: dict) -> str:
    """
    Texto con el valor de los productos del pedido (p. ej. "$36.500"), para mostrarselo al
    cliente en el mensaje de confirmacion final. Si no se pudo calcular, devuelve un texto
    generico en vez de un numero inventado.
    """
    try:
        return formatear_pesos(int(pedido.get("valor_producto")))
    except (TypeError, ValueError):
        return "el valor de tus productos"


def _formatear_conversacion(historial: list[dict]) -> str:
    lineas = []
    for m in historial[-20:]:
        quien = "Cliente" if m["role"] == "user" else "Negocio"
        lineas.append(f"{quien}: {m['content']}")
    return "\n".join(lineas) if lineas else "(sin mensajes previos)"


def _parsear_json(texto: str) -> dict:
    """Extrae el primer objeto JSON del texto, tolerando ```json fences o texto alrededor."""
    texto = texto.strip()
    texto = re.sub(r"^```(json)?", "", texto).strip()
    texto = re.sub(r"```$", "", texto).strip()
    try:
        return json.loads(texto)
    except json.JSONDecodeError:
        inicio, fin = texto.find("{"), texto.rfind("}")
        if inicio != -1 and fin != -1 and fin > inicio:
            try:
                return json.loads(texto[inicio : fin + 1])
            except json.JSONDecodeError:
                pass
    return {}


async def extraer_datos_pedido(mensaje: str, historial: list[dict]) -> dict:
    """
    Le pide a Gemini que lea la conversacion y devuelva los datos del pedido en JSON.
    Si algo falla (red, JSON invalido), devuelve {} y se trata como "todo falta" para no
    cerrar un pedido a medias por error.
    """
    from agent.brain import _extraer_texto, _llamar_modelo  # import local: ver docstring del modulo
    from google.genai import types

    prompt = _PROMPT_EXTRACCION.format(
        menu=_obtener_menu_texto() or "(no disponible)",
        conversacion=_formatear_conversacion(historial),
        mensaje=mensaje,
    )
    try:
        respuesta = await _llamar_modelo(
            [types.Content(role="user", parts=[types.Part.from_text(text=prompt)])],
            "Eres un extractor de datos. Respondes UNICAMENTE JSON valido, nada mas.",
            300,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"No se pudo extraer los datos del pedido: {e}")
        return {}

    datos = _parsear_json(_extraer_texto(respuesta))
    if not datos:
        logger.warning(f"La extraccion de pedido no devolvio JSON valido: {_extraer_texto(respuesta)!r}")
    return datos


def es_recoger(pedido: dict) -> bool:
    return str(pedido.get("tipo") or "").lower().startswith("recog")


def campos_faltantes(pedido: dict) -> list[str]:
    """Claves de CAMPOS_REQUERIDOS que no vinieron (o vinieron vacias) en el pedido."""
    faltantes = []
    for clave in CAMPOS_REQUERIDOS:
        if clave in {"direccion", "barrio"} and es_recoger(pedido):
            continue
        valor = pedido.get(clave)
        if valor is None or str(valor).strip().lower() in _VALORES_VACIOS:
            faltantes.append(clave)
    return faltantes


def mensaje_pidiendo_faltantes(faltantes: list[str]) -> str:
    """Arma el mensaje que le pide al cliente los datos que aun faltan."""
    from agent.brain import obtener_mensaje_faltantes_intro  # import local: ver docstring del modulo

    lista = ", ".join(CAMPOS_REQUERIDOS[c] for c in faltantes)
    return obtener_mensaje_faltantes_intro().format(campos=lista)


def texto_direccion(pedido: dict) -> str:
    """Direccion de entrega con el barrio, si lo dio."""
    if es_recoger(pedido):
        return "Recoge en el local"
    return ", ".join(str(p) for p in (pedido.get("direccion") or "?", pedido.get("barrio")) if p)


def construir_resumen_para_cliente(pedido: dict) -> str:
    """
    Arma el resumen que se le manda AL CLIENTE para que confirme sus datos antes de
    avisarle al preparador. No se notifica nada todavia en este paso.
    """
    from agent.brain import obtener_mensaje_resumen_intro  # import local: ver docstring del modulo

    detalle = (
        f"🛍️ Pedido: {pedido.get('pedido', '?')}\n"
        f"💳 Medio de pago: {pedido.get('medio_pago', '?')}\n"
        f"🙍 Nombre: {pedido.get('nombre', '?')}\n"
        f"📍 {'Recoge en el local' if es_recoger(pedido) else 'Direccion: ' + texto_direccion(pedido)}\n"
        f"📞 Telefono: {pedido.get('telefono', '?')}"
    )
    return obtener_mensaje_resumen_intro().format(detalle=detalle)


def _es_pago_por_transferencia(medio_pago: str | None) -> bool:
    medio_pago = (medio_pago or "").lower()
    return "transfer" in medio_pago or "nequi" in medio_pago or "llave" in medio_pago


def construir_texto_notificacion(pedido: dict, telefono_cliente: str | None) -> str:
    """Arma el mensaje que recibe el numero encargado de preparar el pedido."""
    telefono = pedido.get("telefono") or telefono_cliente or "no informado"
    texto = (
        "🛒 Nuevo pedido confirmado\n\n"
        f"Cliente: {pedido.get('nombre', '?')}\n"
        f"Telefono: {telefono}\n"
        f"Direccion: {texto_direccion(pedido)}\n"
        f"Pedido: {pedido.get('pedido', '?')}\n"
        f"Medio de pago: {pedido.get('medio_pago', '?')}"
    )
    if _es_pago_por_transferencia(pedido.get("medio_pago")):
        texto += (
            "\n\n⚠️ Pago por transferencia — confirmar que el pago a la llave fue recibido antes de despachar."
        )
    return texto


def obtener_numero_preparador() -> str | None:
    """Numero de WhatsApp (E.164 sin '+') al que se avisan los pedidos confirmados."""
    info = cargar_info_negocio()
    numero = (info.get("pedidos", {}) or {}).get("numero_preparador")
    return numero.strip() if numero else None


def resumen_para_dedup(pedido: dict) -> str:
    """Representacion estable del pedido, para no notificar el mismo pedido dos veces."""
    return json.dumps(pedido, sort_keys=True, ensure_ascii=False)


def cotizar_pedido_en_pos(pedido: dict, client=None) -> tuple[list[dict] | None, int | None]:
    """
    Resuelve los ítems del pedido contra el catálogo vivo del POS y consulta `POST /quote`
    para obtener una cotización determinista del servidor (reemplazando el cálculo del LLM).
    Si el flag está apagado o la red falla, retorna `(None, None)` sin romper el flujo.
    """
    from agent.fruppy_api import normalizar_items_extraidos, obtener_pos_client, resolver_items_catalogo

    pos = client or obtener_pos_client()
    if not pos.activo:
        return None, None
    catalogo = pos.obtener_catalogo()
    if not catalogo:
        return None, None

    items = normalizar_items_extraidos(pedido.get("items"), catalogo)
    if not items:
        items = resolver_items_catalogo(str(pedido.get("pedido") or ""), catalogo)
    if not items:
        return None, None

    try:
        cotizacion = pos.cotizar(items, canal="whatsapp", tipo="recoger" if es_recoger(pedido) else "domicilio")
        if isinstance(cotizacion, dict):
            subtotal = cotizacion.get("subtotal") or cotizacion.get("total")
            if subtotal is not None:
                valor = int(subtotal)
                pedido["items_pos"] = items
                pedido["valor_producto"] = valor
                return items, valor
    except Exception as exc:
        logger.warning("No se pudo cotizar en el POS (se mantiene estimacion local): %s", exc)
    pedido.pop("items_pos", None)
    return None, None


def enviar_pedido_confirmado_al_pos(
    pedido: dict,
    telefono_cliente: str | None = None,
    items_sku: list[dict] | None = None,
    client=None,
    idempotency_key: str | None = None,
) -> dict | None:
    """
    Si FRUPPY_POS_API_ENABLED=1, resuelve los ítems contra el catálogo del POS (usando
    `items_sku`, `pedido["items_pos"]`, `pedido["items"]` o el texto libre de `pedido["pedido"]`)
    y registra el pedido real en `orders` vía `bot-api` (`POST /orders` → `pedido_crear`).
    Si el flag está apagado, no hay ítems resolubles o falla la red, retorna None sin romper
    el respaldo de notificación por WhatsApp.
    """
    from agent.fruppy_api import normalizar_items_extraidos, obtener_pos_client, resolver_items_catalogo

    pos = client or obtener_pos_client()
    if not pos.activo:
        return None

    tel = pedido.get("telefono") or telefono_cliente
    notas = f"Medio de pago: {pedido.get('medio_pago', '?')} | Detalle: {pedido.get('pedido', '')}"[:500]
    items = items_sku or pedido.get("items_pos")
    try:
        if not items:
            catalogo = pos.obtener_catalogo()
            items = normalizar_items_extraidos(pedido.get("items"), catalogo) or resolver_items_catalogo(
                str(pedido.get("pedido") or ""),
                catalogo,
            )
        if not items:
            # El equipo lo ingresa a mano: el pedido no se pierde aunque no se pueda mapear.
            logger.warning("Pedido confirmado sin ítems mapeables al catálogo POS: %r", pedido.get("pedido"))
            pos.crear_incidencia(
                descripcion=f"Pedido de WhatsApp sin convertir a productos. {notas} | Direccion: {pedido.get('direccion', '?')}"[:1000],
                cliente_nombre=pedido.get("nombre"),
                cliente_telefono=tel,
            )
            return None  # sin orden real: se mantiene el aviso por WhatsApp al preparador

        if idempotency_key:
            idem_key = f"wa-{hashlib.sha256(str(idempotency_key).encode('utf-8')).hexdigest()[:16]}"
        else:
            idem_key = f"wa-{uuid.uuid4().hex[:16]}"

        res = pos.crear_pedido(
            items=items,
            tipo="recoger" if es_recoger(pedido) else "domicilio",
            cliente_nombre=pedido.get("nombre"),
            cliente_telefono=tel,
            direccion=None if es_recoger(pedido) else pedido.get("direccion"),
            barrio=pedido.get("barrio"),
            notas=notas,
            idempotency_key=idem_key,
            # Autorización de datos (Ley 1581) que el cliente dio al confirmar el resumen.
            consentimiento={"version_aviso": VERSION_AVISO_DATOS} if tel else None,
        )
        if isinstance(res, dict) and res.get("numero"):
            pedido["pos_numero"] = res["numero"]
        return res
    except Exception as exc:
        logger.warning("No se pudo enviar el pedido al POS (se mantiene respaldo WhatsApp): %s", exc)
        return None
