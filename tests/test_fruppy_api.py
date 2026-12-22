from agent.fruppy_api import (
    FruppyPosClient,
    LoyaltyClient,
    formatear_catalogo_para_prompt,
    normalizar_items_extraidos,
    normalizar_telefono_co,
    resolver_items_catalogo,
)
from agent.pedidos import cotizar_pedido_en_pos, enviar_pedido_confirmado_al_pos


def test_normalizar_telefono_co():
    assert normalizar_telefono_co("300 111 2233") == "+573001112233"
    assert normalizar_telefono_co("573001112233") == "+573001112233"
    assert normalizar_telefono_co("+57 300-111-2233") == "+573001112233"
    assert normalizar_telefono_co("123") is None


def test_pos_client_desactivado_no_hace_llamadas():
    llamadas = []
    client = FruppyPosClient(
        base_url="https://example.supabase.co/functions/v1/bot-api",
        token="frp_test",
        enabled=False,
        transport=lambda *a, **k: llamadas.append((a, k)) or {},
    )
    assert client.obtener_catalogo() is None
    assert client.cotizar([{"sku": "HEL-DOBLE", "cantidad": 1}]) is None
    assert llamadas == []


def test_pos_client_cache_y_respaldo():
    llamadas = 0

    def fake_transport(url, **kwargs):
        nonlocal llamadas
        llamadas += 1
        assert kwargs["headers"]["X-Fruppy-Token"] == "frp_ok"
        if llamadas == 1:
            return {"productos": [{"sku": "HEL-DOBLE", "precio_base": 7000}]}
        raise RuntimeError("timeout")

    client = FruppyPosClient(
        base_url="https://example.supabase.co/functions/v1/bot-api",
        token="frp_ok",
        enabled=True,
        cache_ttl_s=60,
        transport=fake_transport,
    )
    c1 = client.obtener_catalogo()
    c2 = client.obtener_catalogo()
    assert c1 == c2
    assert llamadas == 1
    # Incluso forzando recarga y fallando la red, devuelve caché de respaldo
    assert client.obtener_catalogo(forzar=True) == c1
    assert llamadas == 2


def test_pos_client_crea_pedido_con_e164_e_idempotencia():
    capturado = {}

    def fake_transport(url, **kwargs):
        capturado["url"] = url
        capturado["payload"] = kwargs["payload"]
        return {"id": "ord-1", "numero": "WA-1"}

    client = FruppyPosClient(
        base_url="https://example.supabase.co/functions/v1/bot-api",
        token="frp_ok",
        enabled=True,
        transport=fake_transport,
    )
    res = client.crear_pedido(
        items=[{"sku": "HEL-DOBLE", "cantidad": 1}],
        cliente_nombre="Laura",
        cliente_telefono="300 555 6677",
        direccion="Cra 21 #50-08",
    )
    assert res["id"] == "ord-1"
    assert capturado["url"].endswith("/orders")
    assert capturado["payload"]["cliente_telefono"] == "+573005556677"
    assert capturado["payload"]["idempotency_key"].startswith("wa-")


def test_pos_client_estado_pedido_y_comprobante():
    llamadas = []

    def fake_transport(url, **kwargs):
        llamadas.append((url, kwargs))
        return {"id": "ord-1", "estado_pago": "verificando"}

    client = FruppyPosClient(
        base_url="https://example.supabase.co/functions/v1/bot-api",
        token="frp_ok",
        enabled=True,
        transport=fake_transport,
    )
    client.estado_pedido("ord-1", "300 555 6677")
    res = client.adjuntar_comprobante("ord-1", telefono="3005556677", comprobante_url="https://x.co/c.jpg")
    assert llamadas[0][0].endswith("/orders/ord-1?telefono=%2B573005556677")
    assert llamadas[0][1]["method"] == "GET"
    assert llamadas[1][0].endswith("/orders/ord-1/payment-proof")
    assert llamadas[1][1]["payload"] == {"telefono": "+573005556677", "comprobante_url": "https://x.co/c.jpg"}
    assert res["estado_pago"] == "verificando"


def test_pos_client_consentimiento_y_solicitud_de_datos():
    llamadas = []

    def fake_transport(url, **kwargs):
        llamadas.append((url, kwargs["payload"]))
        return {"ok": True}

    client = FruppyPosClient(
        base_url="https://example.supabase.co/functions/v1/bot-api",
        token="frp_ok",
        enabled=True,
        transport=fake_transport,
    )
    client.registrar_consentimiento(telefono="3005556677", consentimientos={"marketing_whatsapp": False})
    client.crear_solicitud_datos(tipo="supresion", telefono="300 555 6677", detalle="borrar mis datos")
    assert llamadas[0][0].endswith("/consents")
    assert llamadas[0][1]["telefono"] == "+573005556677"
    assert llamadas[1][0].endswith("/habeas")
    assert llamadas[1][1] == {"tipo": "supresion", "telefono": "+573005556677", "detalle": "borrar mis datos"}


def test_loyalty_client_envia_integration_key():
    capturado = {}

    def fake_transport(url, **kwargs):
        capturado["url"] = url
        capturado["headers"] = kwargs["headers"]
        capturado["payload"] = kwargs.get("payload")
        return {"ok": True, "points": 7}

    client = LoyaltyClient(
        base_url="https://loyalty.example.com/api/v1",
        api_key="plk_secret",
        transport=fake_transport,
    )
    res = client.acreditar(telefono="3005556677", monto_cop=7000, order_id="ord-1")
    assert res["points"] == 7
    assert capturado["headers"]["X-Integration-Key"] == "plk_secret"
    assert capturado["payload"]["phone"] == "+573005556677"


_CATALOGO_DEMO = {
    "productos": [
        {"id": "p-doble", "sku": "HEL-DOBLE", "nombre": "Helado Doble", "precio_base": 9000, "bolas": 2, "disponible": True},
        {"id": "p-malteada", "sku": "MAL-CLASICA", "nombre": "Malteada", "precio_base": 14000, "bolas": 0, "disponible": True},
    ],
    "sabores": [
        {"id": "s-fresa", "nombre": "Fresa"},
        {"id": "s-choco", "nombre": "Chocolate"},
        {"id": "s-vainilla", "nombre": "Vainilla"},
    ],
}


def test_resolver_items_catalogo_texto_libre_con_sabores():
    items = resolver_items_catalogo("2 helados dobles de fresa y chocolate, una malteada", _CATALOGO_DEMO)
    assert items == [
        {"product_id": "p-doble", "sku": "HEL-DOBLE", "cantidad": 2, "sabores": ["s-fresa", "s-choco"]},
        {"product_id": "p-malteada", "sku": "MAL-CLASICA", "cantidad": 1},
    ]

    # Sabor único en producto de 2 bolas se completa con el mismo sabor
    items_uno = resolver_items_catalogo("un helado doble de vainilla", _CATALOGO_DEMO)
    assert items_uno == [
        {"product_id": "p-doble", "sku": "HEL-DOBLE", "cantidad": 1, "sabores": ["s-vainilla", "s-vainilla"]},
    ]


def test_normalizar_items_extraidos_y_formateo_prompt():
    items = normalizar_items_extraidos(
        [{"sku": "hel-doble", "cantidad": 2, "sabores": ["fresa"]}],
        _CATALOGO_DEMO,
    )
    assert items == [{"product_id": "p-doble", "sku": "HEL-DOBLE", "cantidad": 2, "sabores": ["s-fresa", "s-fresa"]}]

    texto = formatear_catalogo_para_prompt(_CATALOGO_DEMO)
    assert "HEL-DOBLE" in texto
    assert "$9.000" in texto
    assert "Fresa, Chocolate, Vainilla" in texto


def test_cotizar_y_enviar_pedido_confirmado_al_pos():
    llamadas = []

    def fake_transport(url, **kwargs):
        llamadas.append((url, kwargs))
        if url.endswith("/catalog"):
            return _CATALOGO_DEMO
        if url.endswith("/quote"):
            return {"subtotal": 32000, "total": 32000}
        if url.endswith("/orders"):
            return {"id": "ord-99", "numero": "WA-0101-99"}
        raise AssertionError(f"URL inesperada: {url}")

    client = FruppyPosClient(
        base_url="https://example.supabase.co/functions/v1/bot-api",
        token="frp_ok",
        enabled=True,
        transport=fake_transport,
    )
    pedido = {
        "pedido": "2 helados dobles de fresa y chocolate, 1 malteada",
        "medio_pago": "efectivo",
        "nombre": "Carlos",
        "direccion": "Calle 84 #45-10",
        "telefono": "3001112233",
        "valor_producto": 99999,  # valor inventado por LLM que debe reemplazarse
    }

    items, subtotal = cotizar_pedido_en_pos(pedido, client=client)
    assert subtotal == 32000
    assert pedido["valor_producto"] == 32000
    assert len(items) == 2

    res = enviar_pedido_confirmado_al_pos(pedido, telefono_cliente="3001112233", client=client)
    assert res == {"id": "ord-99", "numero": "WA-0101-99"}
    assert pedido["pos_numero"] == "WA-0101-99"
    orden_payload = llamadas[-1][1]["payload"]
    assert orden_payload["items"][0]["product_id"] == "p-doble"
    assert orden_payload["items"][0]["sabores"] == ["s-fresa", "s-choco"]
    assert orden_payload["cliente_telefono"] == "+573001112233"


def test_no_acepta_pedidos_parciales_ni_sin_sabores_ni_cotizacion_rechazada():
    # Si un producto no existe en el catálogo, no se devuelve un pedido parcial
    assert resolver_items_catalogo("1 malteada, 1 topping secreto", _CATALOGO_DEMO) == []
    assert (
        normalizar_items_extraidos(
            [{"sku": "MAL-CLASICA", "cantidad": 1}, {"sku": "NO-EXISTE", "cantidad": 1}],
            _CATALOGO_DEMO,
        )
        == []
    )
    # Producto con bolas > 0 sin sabores requeridos se rechaza
    assert resolver_items_catalogo("1 helado doble", _CATALOGO_DEMO) == []
    assert normalizar_items_extraidos([{"sku": "HEL-DOBLE", "cantidad": 1, "sabores": []}], _CATALOGO_DEMO) == []

    # Si /quote falla, no debe dejar items_pos sembrado en el pedido
    def transport_quote_falla(url, **kwargs):
        if url.endswith("/catalog"):
            return _CATALOGO_DEMO
        if url.endswith("/quote"):
            raise RuntimeError("sabor_no_disponible")
        raise AssertionError(f"URL inesperada: {url}")

    client = FruppyPosClient(
        base_url="https://example.supabase.co/functions/v1/bot-api",
        token="frp_ok",
        enabled=True,
        transport=transport_quote_falla,
    )
    pedido = {
        "pedido": "1 helado doble de fresa y chocolate",
        "valor_producto": 9000,
    }
    items, subtotal = cotizar_pedido_en_pos(pedido, client=client)
    assert items is None
    assert subtotal is None
    assert "items_pos" not in pedido


def test_compras_repetidas_generan_idempotency_key_distinta():
    claves = []

    def fake_transport(url, **kwargs):
        if url.endswith("/catalog"):
            return _CATALOGO_DEMO
        if url.endswith("/orders"):
            claves.append(kwargs["payload"]["idempotency_key"])
            return {"id": f"ord-{len(claves)}", "numero": f"WA-000{len(claves)}"}
        raise AssertionError(f"URL inesperada: {url}")

    client = FruppyPosClient(
        base_url="https://example.supabase.co/functions/v1/bot-api",
        token="frp_ok",
        enabled=True,
        transport=fake_transport,
    )
    pedido = {
        "pedido": "1 malteada",
        "medio_pago": "efectivo",
        "nombre": "Ana",
        "direccion": "Calle 10 #5-20",
        "telefono": "3001112233",
    }
    enviar_pedido_confirmado_al_pos(dict(pedido), client=client, idempotency_key="wamid.1")
    enviar_pedido_confirmado_al_pos(dict(pedido), client=client, idempotency_key="wamid.2")
    enviar_pedido_confirmado_al_pos(dict(pedido), client=client, idempotency_key="wamid.1")
    assert claves[0] != claves[1]
    assert claves[0] == claves[2]


def test_url_http_remota_rechazada_para_proteger_token():
    client_inseguro = FruppyPosClient(
        base_url="http://example.supabase.co/functions/v1/bot-api",
        token="frp_ok",
        enabled=True,
    )
    assert client_inseguro.activo is False

    client_local = FruppyPosClient(
        base_url="http://localhost:54321/functions/v1/bot-api",
        token="frp_ok",
        enabled=True,
    )
    assert client_local.activo is True


def test_resolver_items_catalogo_rechaza_producto_desconocido_unido_con_y():
    assert resolver_items_catalogo("1 malteada y 1 brownie", _CATALOGO_DEMO) == []
    assert resolver_items_catalogo("1 helado doble de fresa y 1 brownie", _CATALOGO_DEMO) == []


def test_resolver_items_catalogo_no_confunde_bolas_ni_pierde_cantidad_final():
    items_bolas = resolver_items_catalogo("helado doble de 2 bolas de fresa y chocolate", _CATALOGO_DEMO)
    assert items_bolas == [{"product_id": "p-doble", "sku": "HEL-DOBLE", "cantidad": 1, "sabores": ["s-fresa", "s-choco"]}]

    items_sufijo = resolver_items_catalogo("Malteadas: 2", _CATALOGO_DEMO)
    assert items_sufijo == [{"product_id": "p-malteada", "sku": "MAL-CLASICA", "cantidad": 2}]


def test_normalizar_items_extraidos_rechaza_sabor_desconocido():
    items = normalizar_items_extraidos(
        [{"sku": "HEL-DOBLE", "cantidad": 1, "sabores": ["fresa", "pistacho"]}],
        _CATALOGO_DEMO,
    )
    assert items == []

