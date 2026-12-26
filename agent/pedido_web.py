# agent/pedido_web.py — Pedidos armados en www.fruppyhelados.com

"""
La web abre WhatsApp con el pedido ya escrito en un formato fijo (assets/js/tienda.js del
repo DOMINIO). Como el formato es conocido se lee con reglas, sin modelo: asi ni el saludo
automatico ni una mala extraccion cambian lo que el cliente armo. Si cambia el texto de la
web hay que cambiar tambien este archivo.
"""

import re

INICIO = "hola fruppy helados, quiero hacer este pedido:"

_ITEM = re.compile(r"^(\d{1,2}) x (.+?)(?: \(sabores: (.+)\))? — \$\s*[\d.]+$")
_CAMPOS = {
    "nombre": "nombre",
    "teléfono": "telefono",
    "dirección": "direccion",
    "barrio": "barrio",
    "medio de pago": "medio_pago",
    "notas": "notas_cliente",
}


def interpretar_pedido_web(mensaje: str) -> dict | None:
    """Datos del pedido si el mensaje viene de la web, o None si es otro mensaje."""
    lineas = [re.sub(r"[\s\u00a0]+", " ", linea).strip() for linea in (mensaje or "").strip().splitlines()]
    if not lineas or lineas[0].lower() != INICIO:
        return None

    pedido: dict = {"tipo": "domicilio", "items": []}
    detalle: list[str] = []
    for linea in lineas[1:]:
        if item := _ITEM.match(linea):
            cantidad, nombre, sabores = int(item[1]), item[2], item[3]
            detalle.append(f"{cantidad} x {nombre}" + (f" ({sabores})" if sabores else ""))
            if not sabores:
                pedido["items"].append({"nombre": nombre, "cantidad": cantidad})
                continue
            # "Fresa, Mora / Vainilla, Mora": un grupo de sabores por unidad.
            for unidad in sabores.split(" / "):
                pedido["items"].append(
                    {"nombre": nombre, "cantidad": 1, "sabores": [s.strip() for s in unidad.split(",") if s.strip()]}
                )
            continue
        clave, separador, valor = linea.partition(":")
        if not separador:
            continue
        clave, valor = clave.strip().lower(), valor.strip()
        if clave == "entrega" and valor.lower().startswith("recojo"):
            pedido["tipo"] = "recoger"
        elif clave in _CAMPOS and valor:
            pedido.setdefault(_CAMPOS[clave], valor)

    if not pedido["items"]:
        return None
    pedido["pedido"] = "; ".join(detalle)
    if notas := pedido.pop("notas_cliente", None):
        pedido["pedido"] += f" | Nota: {notas}"
    return pedido


def pedido_web_del_historial(historial: list[dict]) -> dict | None:
    """El pedido de la web si es lo ultimo que escribio el cliente (falta su confirmacion)."""
    ultimo = next((m["content"] for m in reversed(historial) if m["role"] == "user"), None)
    return interpretar_pedido_web(ultimo) if ultimo else None
