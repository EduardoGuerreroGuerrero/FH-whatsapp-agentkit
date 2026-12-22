# tests/test_pedidos_pos.py — Pedido confirmado en WhatsApp -> Fruppy POS (bot-api)

import pytest

CATALOGO = {
    "productos": [
        {"id": "p-doble", "sku": "HEL-DOBLE", "nombre": "Cono doble", "precio_base": 7000, "bolas": 2, "disponible": True},
        {"id": "p-agua", "sku": "JUG-AGUA", "nombre": "Jugo en agua", "precio_base": 5400, "bolas": 0, "disponible": True},
    ],
    "sabores": [{"id": "s-mora", "nombre": "Mora"}, {"id": "s-pina", "nombre": "Piña"}],
}

PEDIDO = {
    "pedido": "2 conos dobles de mora y piña, un jugo en agua",
    "medio_pago": "efectivo",
    "nombre": "Laura",
    "direccion": "Cra 21 #50-08",
    "telefono": "3005556677",
}


@pytest.fixture
def pedidos(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "key-de-prueba")
    import agent.pedidos

    return agent.pedidos


class FakeClient:
    def __init__(self, activo=True):
        self.activo = activo
        self.llamadas = []

    def obtener_catalogo(self):
        return CATALOGO

    def crear_pedido(self, **kw):
        self.llamadas.append(("pedido", kw))
        return {"id": "ord-1", "numero": "WA-1"}

    def crear_incidencia(self, **kw):
        self.llamadas.append(("incidencia", kw))
        return {"id": "inc-1"}


def test_enviar_pedido_crea_orden_con_consentimiento(pedidos):
    fake = FakeClient()
    pedido = dict(PEDIDO)
    res = pedidos.enviar_pedido_confirmado_al_pos(pedido, client=fake, idempotency_key="wamid.1")
    assert res == {"id": "ord-1", "numero": "WA-1"}
    assert pedido["pos_numero"] == "WA-1"
    tipo, kw = fake.llamadas[0]
    assert tipo == "pedido"
    assert kw["cliente_telefono"] == "3005556677"
    assert kw["consentimiento"] == {"version_aviso": pedidos.VERSION_AVISO_DATOS}
    assert kw["items"][0]["product_id"] == "p-doble"
    assert kw["items"][0]["sabores"] == ["s-mora", "s-pina"]
    assert "efectivo" in kw["notas"]
    # Misma clave para el mismo mensaje (reintento), distinta para otro mensaje (compra repetida).
    otra = FakeClient()
    pedidos.enviar_pedido_confirmado_al_pos(dict(PEDIDO), client=otra, idempotency_key="wamid.1")
    assert otra.llamadas[0][1]["idempotency_key"] == kw["idempotency_key"]


def test_enviar_pedido_sin_telefono_no_envia_consentimiento(pedidos):
    fake = FakeClient()
    pedido = {k: v for k, v in PEDIDO.items() if k != "telefono"}
    pedidos.enviar_pedido_confirmado_al_pos(pedido, client=fake)
    assert fake.llamadas[0][1]["consentimiento"] is None


def test_enviar_pedido_sin_productos_crea_incidencia(pedidos):
    fake = FakeClient()
    res = pedidos.enviar_pedido_confirmado_al_pos({**PEDIDO, "pedido": "algo que no esta en el menu"}, client=fake)
    # Sin orden real: devuelve None para que se mantenga el aviso por WhatsApp al preparador.
    assert res is None
    assert fake.llamadas[0][0] == "incidencia"
    assert "sin convertir" in fake.llamadas[0][1]["descripcion"]


def test_enviar_pedido_pos_apagado_no_hace_nada(pedidos):
    fake = FakeClient(activo=False)
    assert pedidos.enviar_pedido_confirmado_al_pos(dict(PEDIDO), client=fake) is None
    assert fake.llamadas == []


def test_enviar_pedido_nunca_lanza(pedidos):
    class Roto(FakeClient):
        def obtener_catalogo(self):
            raise RuntimeError("caido")

    assert pedidos.enviar_pedido_confirmado_al_pos(dict(PEDIDO), client=Roto()) is None
