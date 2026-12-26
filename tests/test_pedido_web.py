# tests/test_pedido_web.py — Pedido armado en la web -> resumen -> POS

import pytest

PEDIDO_WEB = """Hola Fruppy Helados, quiero hacer este pedido:

2 x Cono doble sabor (sabores: Fresa, Mora / Mora, Mora) — $\u00a014.000
1 x Jugo en agua (sabores: Maracuyá) — $\u00a05.400

Subtotal: $\u00a019.400
Entrega: domicilio (valor por cotizar)

Nombre: Ana Pérez
Teléfono: 300 123 4567
Dirección: Calle 72 # 46-20, apto 3
Barrio: Centro
Medio de pago: Efectivo contraentrega
Notas: tocar el timbre"""

RECOGER = """Hola Fruppy Helados, quiero hacer este pedido:

1 x Mega Parfait — $\u00a020.000

Subtotal: $\u00a020.000
Entrega: recojo en el local (Carrera 21 No. 47D-131)

Nombre: Ana Pérez
Teléfono: 300 123 4567
Medio de pago: Transferencia a la llave"""

CATALOGO = {
    "productos": [
        {"id": "p-doble", "sku": "HEL-DOBLE", "nombre": "Cono doble sabor", "precio_base": 7000, "bolas": 2},
        {"id": "p-agua", "sku": "JUG-AGUA", "nombre": "Jugo en agua", "precio_base": 5400, "bolas": 0},
        {"id": "p-litro", "sku": "HEL-LIBRA", "nombre": "Litro de helado", "precio_base": 18500, "bolas": 5},
        {"id": "p-mega", "sku": "PAR-MEGA", "nombre": "Mega Parfait", "precio_base": 20000, "bolas": 0},
    ],
    "sabores": [{"id": "s-fresa", "nombre": "Fresa"}, {"id": "s-mora", "nombre": "Mora"}],
    "settings": [{"clave": "negocio.jugos_sabores", "valor": {"JUG-AGUA": ["Mango", "Maracuyá"]}}],
}


class FakePos:
    activo = True

    def __init__(self):
        self.pedidos, self.tipos_cotizados = [], []

    def obtener_catalogo(self):
        return CATALOGO

    def cotizar(self, items, *, canal, tipo):
        self.tipos_cotizados.append(tipo)
        return {"subtotal": 19400}

    def crear_pedido(self, **kw):
        self.pedidos.append(kw)
        return {"id": "o1", "numero": "WH-1"}


@pytest.fixture
def brain(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "key-de-prueba")
    import agent.brain as brain
    import agent.fruppy_api as api

    async def _no_llamar(*_a, **_k):
        raise AssertionError("un pedido de la web no debe usar el modelo")

    monkeypatch.setattr(brain, "_llamar_modelo", _no_llamar)
    monkeypatch.setattr(brain, "esta_abierto", lambda: True)
    monkeypatch.setattr(api, "obtener_pos_client", lambda: FakePos())
    return brain


async def _confirmar(brain, mensaje):
    resumen, real, pedido = await brain.generar_respuesta_completa(mensaje, [])
    assert real and pedido is None
    historial = [{"role": "user", "content": mensaje}, {"role": "assistant", "content": resumen}]
    texto, _, pedido = await brain.generar_respuesta_completa("si", historial)
    return resumen, texto, pedido


async def test_pedido_web_no_recibe_el_saludo_y_llega_completo_al_pos(brain):
    resumen, texto, pedido = await _confirmar(brain, PEDIDO_WEB)
    assert resumen.startswith("📋") and "Calle 72 # 46-20" in resumen
    assert "$19.400" in texto and "domicilio" in texto

    from agent.pedidos import enviar_pedido_confirmado_al_pos

    pos = FakePos()
    enviar_pedido_confirmado_al_pos(pedido, client=pos)
    kw = pos.pedidos[0]
    assert kw["tipo"] == "domicilio" and kw["direccion"] == "Calle 72 # 46-20, apto 3"
    assert [i.get("sabores") for i in kw["items"]] == [["s-fresa", "s-mora"], ["s-mora", "s-mora"], None]
    assert kw["items"][2]["notas"] == "Sabor: Maracuyá"
    assert "tocar el timbre" in kw["notas"]


async def test_recoger_en_el_local_no_pide_direccion_ni_cobra_domicilio(brain):
    resumen, texto, pedido = await _confirmar(brain, RECOGER)
    assert "Recoge en el local" in resumen
    assert "domicilio" not in texto and "47D-131" in texto
    assert brain._se_espera_confirmacion_transferencia([{"role": "assistant", "content": texto}])

    from agent.pedidos import enviar_pedido_confirmado_al_pos

    pos = FakePos()
    enviar_pedido_confirmado_al_pos(pedido, client=pos)
    assert pos.pedidos[0]["tipo"] == "recoger" and pos.pedidos[0]["direccion"] is None


@pytest.mark.parametrize(
    "sabores, esperado",
    [("Fresa", ["s-fresa"] * 5), ("Fresa, Mora", ["s-fresa", "s-mora", "s-fresa", "s-mora", "s-fresa"])],
)
async def test_litro_con_menos_sabores_que_bolas(brain, sabores, esperado):
    mensaje = RECOGER.replace("1 x Mega Parfait", f"1 x Litro de helado (sabores: {sabores})")
    _, _, pedido = await _confirmar(brain, mensaje)
    assert pedido["items_pos"][0]["sabores"] == esperado


async def test_fuera_de_horario_no_toma_el_pedido(brain, monkeypatch):
    monkeypatch.setattr(brain, "esta_abierto", lambda: False)
    texto, _, pedido = await brain.generar_respuesta_completa(PEDIDO_WEB, [])
    assert texto == brain.obtener_mensaje_fuera_de_horario() and pedido is None


def test_el_bot_solo_ofrece_efectivo_y_llave(brain):
    config = brain.cargar_config_prompts()
    assert not [clave for clave, texto in config.items() if "nequi" in str(texto).lower()]
    assert brain.obtener_mensaje_numero_pago().startswith("Llave: 0093316659")
    assert "47D-131" in brain.cargar_system_prompt()


def test_otros_mensajes_no_son_pedidos_web():
    from agent.pedido_web import interpretar_pedido_web

    assert interpretar_pedido_web("Hola Fruppy Helados, quiero hacer un pedido") is None
    assert interpretar_pedido_web("") is None


def test_el_catalogo_del_modelo_incluye_los_sabores_de_jugo():
    from agent.fruppy_api import formatear_catalogo_para_prompt

    assert "Sabores para JUG-AGUA: Mango, Maracuyá" in formatear_catalogo_para_prompt(CATALOGO)
