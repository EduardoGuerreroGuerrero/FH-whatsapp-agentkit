# agent/main.py — Servidor FastAPI + Webhook de WhatsApp
# Generado por AgentKit

"""
Servidor principal del agente.
Funciona con cualquier proveedor (Zernio, Meta) gracias a la capa de providers.
"""

import asyncio
import logging
import os
from collections import defaultdict
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

from agent.brain import (
    generar_respuesta_completa,
    obtener_mensaje_error,
    obtener_mensaje_tipo_no_soportado,
    revisar_pago_pendiente,
)
from agent.memory import (
    guardar_mensaje,
    inicializar_db,
    liberar_evento,
    limpiar_eventos_viejos,
    marcar_evento_procesado,
    marcar_pedido_notificado,
    obtener_historial,
    pedido_ya_notificado,
    registrar_pedido_pago_pendiente,
    vincular_identidad,
)
from agent.datos_personales import detectar_solicitud, respuesta_para
from agent.pedidos import (
    construir_texto_notificacion,
    enviar_pedido_confirmado_al_pos,
    obtener_numero_preparador,
    resumen_para_dedup,
)
from agent.providers import obtener_proveedor
from agent.providers.base import MensajeEntrante

load_dotenv()

ENVIRONMENT = os.getenv("ENVIRONMENT", "development")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("agentkit")
logger.setLevel(logging.DEBUG if ENVIRONMENT == "development" else logging.INFO)

PORT = int(os.getenv("PORT", "8000"))

_candados: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

proveedor = None
error_configuracion: str | None = None
try:
    proveedor = obtener_proveedor()
except Exception as e:  # noqa: BLE001
    error_configuracion = str(e)

estado_proveedor: dict = {"ok": None, "detalle": "sin verificar"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Prepara la base de datos y chequea el proveedor al arrancar."""
    await inicializar_db()
    await limpiar_eventos_viejos()
    logger.info("Base de datos lista")
    logger.info(f"Servidor AgentKit escuchando en el puerto {PORT}")

    global estado_proveedor
    if proveedor is not None:
        logger.info(f"Proveedor de WhatsApp: {proveedor.__class__.__name__}")
        ok, detalle = await proveedor.verificar_conexion()
        estado_proveedor = {"ok": ok, "detalle": detalle}
        logger.info(f"Conexion con el proveedor: {'OK' if ok else 'ERROR'} — {detalle}")
    else:
        logger.error(f"Proveedor de WhatsApp NO configurado: {error_configuracion}")

    yield


app = FastAPI(title="AgentKit — WhatsApp AI Agent", version="2.0.0", lifespan=lifespan)


@app.api_route("/", methods=["GET", "HEAD"])
async def health_check():
    """Endpoint de salud para monitoreo. UptimeRobot chequea con HEAD."""
    if error_configuracion:
        return {"status": "error", "service": "agentkit", "detalle": error_configuracion}

    return {
        "status": "ok" if estado_proveedor["ok"] else "degradado",
        "service": "agentkit",
        "version": os.getenv("RENDER_GIT_COMMIT", "")[:7] or None,
        "proveedor": proveedor.__class__.__name__ if proveedor else None,
        "conexion": estado_proveedor,
    }


@app.get("/webhook")
async def webhook_verificacion(request: Request):
    """Verificacion GET del webhook. La pide Meta; para Zernio no hace nada."""
    if proveedor is None:
        raise HTTPException(status_code=503, detail=error_configuracion or "Proveedor no configurado")

    respuesta = await proveedor.validar_webhook(request)
    if respuesta is not None:
        return PlainTextResponse(respuesta)

    if request.query_params.get("hub.mode") == "subscribe":
        raise HTTPException(status_code=403, detail="Verify token incorrecto")

    return {"status": "ok"}


@app.post("/webhook")
async def webhook_handler(request: Request, tareas: BackgroundTasks):
    """Recibe los mensajes de WhatsApp."""
    if proveedor is None:
        raise HTTPException(status_code=503, detail=error_configuracion or "Proveedor no configurado")

    if not await proveedor.verificar_firma(request):
        raise HTTPException(status_code=401, detail="Firma del webhook invalida")

    try:
        mensajes = await proveedor.parsear_webhook(request)
    except Exception as e:  # noqa: BLE001
        logger.error(f"No se pudo leer el webhook: {e}")
        return {"status": "ignorado"}

    encolados = 0
    for msg in mensajes:
        if msg.es_propio:
            continue

        # Un mensaje de texto vacio no tiene nada que responder; uno de otro tipo (audio,
        # imagen) llega sin texto a proposito y si merece respuesta.
        if msg.tipo == "text" and not msg.texto.strip():
            continue

        evento_id = msg.contexto.get("evento_id") or msg.mensaje_id
        if evento_id and not await marcar_evento_procesado(evento_id):
            logger.info(f"Evento repetido, se ignora: {evento_id}")
            continue

        await vincular_identidad(msg.bsuid, msg.telefono)

        logger.info(
            f"Mensaje de {msg.identidad} "
            f"(tel={msg.telefono or '-'} bsuid={msg.bsuid or '-'} tipo={msg.tipo}): "
            f"{msg.texto or '<sin texto>'}"
        )
        tareas.add_task(procesar_mensaje, msg)
        encolados += 1

    return {"status": "ok", "encolados": encolados}


async def procesar_mensaje(msg: MensajeEntrante):
    """Genera la respuesta y la manda de vuelta."""
    evento_id = msg.contexto.get("evento_id") or msg.mensaje_id

    async with _candados[msg.identidad]:
        try:
            pedido = None
            if msg.tipo == "image":
                # No se lee el contenido de la imagen (probablemente una captura del pago),
                # pero sirve como la misma senal que un "ya pague" en texto: se revisa el
                # correo de pagos Bre-B si hay un pedido por transferencia pendiente.
                respuesta_imagen = await revisar_pago_pendiente(msg.identidad) if msg.identidad else None
                if respuesta_imagen is not None:
                    respuesta, es_respuesta_real = respuesta_imagen, True
                else:
                    respuesta, es_respuesta_real = obtener_mensaje_tipo_no_soportado(), False
            elif msg.tipo != "text":
                # Audio, sticker, ubicacion: el modelo no los procesa, pero dejar al
                # cliente sin respuesta es peor que decirle que solo se lee texto.
                respuesta, es_respuesta_real = obtener_mensaje_tipo_no_soportado(), False
            elif tipo_solicitud := detectar_solicitud(msg.texto):
                # Derechos del titular (Ley 1581): respuesta fija y registro en el POS.
                registrada = await registrar_solicitud_datos(msg, tipo_solicitud)
                respuesta, es_respuesta_real = respuesta_para(tipo_solicitud, registrada), True
            else:
                historial = await obtener_historial(msg.identidad)
                respuesta, es_respuesta_real, pedido = await generar_respuesta_completa(
                    msg.texto, historial, msg.identidad
                )

            enviado = await proveedor.enviar_mensaje(msg.identidad, respuesta, msg.contexto)

            if not enviado:
                logger.error(
                    f"No se pudo enviar la respuesta a {msg.identidad}; se libera el evento"
                )
                await liberar_evento(evento_id)
                return

            if es_respuesta_real:
                await guardar_mensaje(msg.identidad, "user", msg.texto)
                await guardar_mensaje(msg.identidad, "assistant", respuesta)

            logger.info(f"Respuesta enviada a {msg.identidad}: {respuesta}")

            if pedido:
                await registrar_y_notificar_pedido(msg, pedido)

        except Exception as e:  # noqa: BLE001
            logger.exception(f"Error procesando el mensaje de {msg.identidad}: {e}")
            await liberar_evento(evento_id)
            try:
                await proveedor.enviar_mensaje(
                    msg.identidad, obtener_mensaje_error(), msg.contexto
                )
            except Exception:  # noqa: BLE001
                logger.error("Tampoco se pudo avisarle al cliente del error")


async def registrar_y_notificar_pedido(msg: MensajeEntrante, pedido: dict):
    """
    Flujo F5: intenta registrar el pedido real en Fruppy POS (`bot-api` -> `orders`).
    Si el POS lo recibe y el agente local de impresión está en línea, ahorra el mensaje
    de WhatsApp al preparador (C13). Si `FRUPPY_POS_API_ENABLED` está apagado, falla el
    envío al POS o el agente local está fuera de línea, mantiene el aviso por WhatsApp
    al preparador como respaldo.
    """
    from agent.fruppy_api import obtener_pos_client

    resumen = resumen_para_dedup(
        {k: v for k, v in pedido.items() if k not in {"items_pos", "pos_numero"}}
    )
    if await pedido_ya_notificado(msg.identidad, resumen):
        return

    res_pos = await asyncio.to_thread(
        enviar_pedido_confirmado_al_pos,
        pedido,
        msg.telefono,
        idempotency_key=msg.mensaje_id or None,
    )
    if res_pos:
        logger.info(
            "Pedido de %s registrado en Fruppy POS (numero=%s, id=%s)",
            msg.identidad,
            res_pos.get("numero"),
            res_pos.get("id"),
        )
        medio_pago = (pedido.get("medio_pago") or "").lower()
        es_transferencia = "transfer" in medio_pago or "nequi" in medio_pago or "llave" in medio_pago
        tel = pedido.get("telefono") or msg.telefono
        if es_transferencia and res_pos.get("id") and tel:
            await registrar_pedido_pago_pendiente(msg.identidad, str(res_pos["id"]), tel)
        estado = await asyncio.to_thread(obtener_pos_client().estado_tienda)
        if isinstance(estado, dict) and estado.get("agente_en_linea"):
            await marcar_pedido_notificado(msg.identidad, resumen)
            return

    await notificar_pedido_al_preparador(msg, pedido)


async def notificar_pedido_al_preparador(msg: MensajeEntrante, pedido: dict):
    """
    Le avisa por WhatsApp al numero que prepara los pedidos (config/business.yaml ->
    pedidos.numero_preparador) que hay un pedido completo y listo para despachar.

    Best-effort: si algo falla aca, no debe afectar la respuesta que ya recibio el cliente.
    """
    try:
        resumen = resumen_para_dedup(pedido)
        if await pedido_ya_notificado(msg.identidad, resumen):
            return


        numero_preparador = obtener_numero_preparador()
        if not numero_preparador:
            logger.error(
                "No se pudo notificar el pedido: falta pedidos.numero_preparador en "
                "config/business.yaml"
            )
            return

        texto_notificacion = construir_texto_notificacion(pedido, msg.telefono)
        enviado = await proveedor.enviar_mensaje(
            numero_preparador, texto_notificacion, {"telefono": numero_preparador}
        )
        if enviado:
            await marcar_pedido_notificado(msg.identidad, resumen)
            logger.info(f"Pedido de {msg.identidad} notificado a {numero_preparador}")
        else:
            logger.error(f"No se pudo notificar el pedido de {msg.identidad} al preparador")
    except Exception as e:  # noqa: BLE001
        logger.exception(f"Error notificando el pedido de {msg.identidad} al preparador: {e}")


async def registrar_solicitud_datos(msg: MensajeEntrante, tipo: str) -> bool:
    """
    Guarda en Fruppy POS la solicitud de habeas data. "politica" no se registra.
    Devuelve True si quedo registrada (o si no hacia falta registrarla).
    """
    if tipo == "politica":
        return True
    from agent.fruppy_api import FruppyPosClient

    client = FruppyPosClient()
    if not client.activo:
        logger.warning(f"Solicitud de datos ({tipo}) de {msg.identidad} sin POS configurado")
        return False
    detalle = f"WhatsApp: {msg.texto[:300]}" + ("" if msg.telefono else f" | BSUID {msg.bsuid}")
    try:
        await asyncio.to_thread(
            lambda: client.crear_solicitud_datos(tipo=tipo, telefono=msg.telefono, detalle=detalle)
        )
        logger.info(f"Solicitud de datos ({tipo}) de {msg.identidad} registrada en el POS")
        return True
    except Exception as e:  # noqa: BLE001
        logger.error(f"No se pudo registrar la solicitud de datos de {msg.identidad}: {e}")
        return False
