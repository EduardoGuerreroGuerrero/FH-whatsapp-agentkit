# agent/tools.py — Herramientas del agente
# Generado por AgentKit

"""
Herramientas especificas del negocio.

OJO: estas funciones NO se ejecutan solas todavia. La informacion del negocio le llega
al agente por el system prompt (config/prompts.yaml), asi que para CONTESTAR preguntas
no hace falta nada de aca. Este archivo es el lugar para las ACCIONES futuras.
"""

import logging
from pathlib import Path

import yaml

logger = logging.getLogger("agentkit")

CARPETA_KNOWLEDGE = Path("knowledge")


def cargar_info_negocio() -> dict:
    """Carga la informacion del negocio desde config/business.yaml."""
    try:
        with open("config/business.yaml", "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except FileNotFoundError:
        logger.error("config/business.yaml no encontrado")
        return {}


def obtener_horario() -> dict:
    """Retorna el horario de atencion del negocio."""
    # Import local: agent.horario lee la config de aca y un import arriba seria circular.
    from agent.horario import esta_abierto

    info = cargar_info_negocio()
    return {
        "horario": info.get("negocio", {}).get("horario", "No disponible"),
        "esta_abierto": esta_abierto(),
    }


def buscar_en_knowledge(consulta: str) -> str:
    """Busca informacion en los archivos de /knowledge."""
    if not CARPETA_KNOWLEDGE.is_dir():
        return "No hay archivos de conocimiento disponibles."

    resultados = []
    for ruta in sorted(CARPETA_KNOWLEDGE.iterdir()):
        if ruta.name.startswith(".") or not ruta.is_file():
            continue
        try:
            contenido = ruta.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if consulta.lower() in contenido.lower():
            resultados.append(f"[{ruta.name}]: {contenido[:500]}")

    if resultados:
        return "\n---\n".join(resultados)
    return "No encontre informacion especifica sobre eso en mis archivos."


def consultar_catalogo_pos() -> dict | None:
    """Consulta el catalogo en vivo de Fruppy POS si FRUPPY_POS_API_ENABLED=1."""
    from agent.fruppy_api import FruppyPosClient

    return FruppyPosClient().obtener_catalogo()


def cotizar_con_pos(items: list[dict], tipo: str = "domicilio") -> dict | None:
    """Cotiza deterministamente por SKU usando `bot-api` del POS."""
    from agent.fruppy_api import FruppyPosClient

    return FruppyPosClient().cotizar(items, canal="whatsapp", tipo=tipo)


def enviar_pedido_al_pos(**kwargs) -> dict | None:
    """Registra un pedido de WhatsApp en el POS en estado `por_confirmar`."""
    from agent.fruppy_api import FruppyPosClient

    return FruppyPosClient().crear_pedido(**kwargs)


def reportar_incidencia_al_pos(**kwargs) -> dict | None:
    """Registra un reclamo o incidencia (WhatsApp, Rappi o DiDi) en el POS."""
    from agent.fruppy_api import FruppyPosClient

    return FruppyPosClient().crear_incidencia(**kwargs)

