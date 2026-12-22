"""
Cliente del bot de WhatsApp hacia Fruppy POS (Edge Function `bot-api`).
- Variables de entorno:
  - FRUPPY_POS_API_ENABLED=1 (apagado por defecto)
  - FRUPPY_POS_API_URL=https://<proyecto>.supabase.co/functions/v1/bot-api
  - FRUPPY_POS_API_TOKEN=frp_...  (token scope "bot", enviado en X-Fruppy-Token)
- Caché en memoria con TTL para /catalog y respaldo silencioso ante caídas.
- Los puntos Fruppy Club viven en el POS; el bot no los acredita.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable


def normalizar_telefono_co(raw: str | None) -> str | None:
    """Normaliza un celular colombiano a formato E.164 (+573XXXXXXXXX)."""
    if not raw:
        return None
    digitos = re.sub(r"\D+", "", str(raw))
    if len(digitos) == 10 and digitos.startswith("3"):
        return f"+57{digitos}"
    if len(digitos) == 12 and digitos.startswith("573"):
        return f"+{digitos}"
    if str(raw).strip().startswith("+") and 10 <= len(digitos) <= 15:
        return f"+{digitos}"
    return None


def _es_url_segura(url: str) -> bool:
    u = url.strip().lower()
    if u.startswith("https://"):
        return True
    return u.startswith(("http://localhost", "http://127.0.0.1"))


def _http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    if not _es_url_segura(url):
        raise ValueError("FRUPPY_POS_API_URL debe usar HTTPS")
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=body,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detalle = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {detalle}") from exc


@dataclass
class FruppyPosClient:
    base_url: str = field(default_factory=lambda: os.getenv("FRUPPY_POS_API_URL", "").rstrip("/"))
    token: str = field(default_factory=lambda: os.getenv("FRUPPY_POS_API_TOKEN", "").strip())
    enabled: bool = field(default_factory=lambda: os.getenv("FRUPPY_POS_API_ENABLED", "").lower() in {"1", "true", "si"})
    cache_ttl_s: int = 60
    transport: Callable[..., dict[str, Any]] = _http_json
    _catalog_cache: dict[str, Any] | None = field(default=None, init=False, repr=False)
    _catalog_ts: float = field(default=0.0, init=False, repr=False)

    @property
    def activo(self) -> bool:
        return bool(self.enabled and self.base_url and _es_url_segura(self.base_url) and self.token)

    def _headers(self) -> dict[str, str]:
        return {"X-Fruppy-Token": self.token}

    def obtener_catalogo(self, *, forzar: bool = False) -> dict[str, Any] | None:
        if not self.activo:
            return None
        ahora = time.monotonic()
        if not forzar and self._catalog_cache is not None and (ahora - self._catalog_ts) < self.cache_ttl_s:
            return self._catalog_cache
        try:
            data = self.transport(f"{self.base_url}/catalog", method="GET", headers=self._headers())
            self._catalog_cache = data
            self._catalog_ts = ahora
            return data
        except Exception:
            return self._catalog_cache

    def estado_tienda(self) -> dict[str, Any] | None:
        if not self.activo:
            return None
        try:
            return self.transport(f"{self.base_url}/status", method="GET", headers=self._headers())
        except Exception:
            return None

    def cotizar(
        self,
        items: list[dict[str, Any]],
        *,
        canal: str = "whatsapp",
        tipo: str = "domicilio",
    ) -> dict[str, Any] | None:
        if not self.activo:
            return None
        return self.transport(
            f"{self.base_url}/quote",
            method="POST",
            headers=self._headers(),
            payload={"items": items, "canal": canal, "tipo": tipo},
        )

    def crear_pedido(
        self,
        *,
        items: list[dict[str, Any]],
        tipo: str = "domicilio",
        cliente_nombre: str | None = None,
        cliente_telefono: str | None = None,
        direccion: str | None = None,
        barrio: str | None = None,
        notas: str | None = None,
        idempotency_key: str | None = None,
        consentimiento: dict[str, Any] | bool | None = None,
    ) -> dict[str, Any] | None:
        if not self.activo:
            return None
        tel = normalizar_telefono_co(cliente_telefono) or cliente_telefono
        if not idempotency_key:
            semilla = json.dumps({"tel": tel, "items": items, "dir": direccion, "m": int(time.time() // 60)}, sort_keys=True)
            idempotency_key = f"wa-{hashlib.sha256(semilla.encode()).hexdigest()[:16]}"
        return self.transport(
            f"{self.base_url}/orders",
            method="POST",
            headers=self._headers(),
            payload={
                "tipo": tipo,
                "cliente_nombre": cliente_nombre,
                "cliente_telefono": tel,
                "direccion": direccion,
                "barrio": barrio,
                "notas": notas,
                "items": items,
                "idempotency_key": idempotency_key,
                "consentimiento": consentimiento,
            },
        )

    def estado_pedido(self, order_id: str, telefono: str) -> dict[str, Any] | None:
        if not self.activo:
            return None
        tel = normalizar_telefono_co(telefono) or telefono
        try:
            return self.transport(
                f"{self.base_url}/orders/{urllib.parse.quote(order_id)}?telefono={urllib.parse.quote(tel)}",
                method="GET",
                headers=self._headers(),
            )
        except Exception:
            return None

    def adjuntar_comprobante(self, order_id: str, *, telefono: str, comprobante_url: str) -> dict[str, Any] | None:
        if not self.activo:
            return None
        return self.transport(
            f"{self.base_url}/orders/{urllib.parse.quote(order_id)}/payment-proof",
            method="POST",
            headers=self._headers(),
            payload={"telefono": normalizar_telefono_co(telefono) or telefono, "comprobante_url": comprobante_url},
        )

    def registrar_consentimiento(
        self, *, telefono: str, consentimientos: dict[str, bool], evidencia: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """Registra autorizaciones Ley 1581 (pedidos, fidelizacion, marketing_whatsapp)."""
        if not self.activo:
            return None
        return self.transport(
            f"{self.base_url}/consents",
            method="POST",
            headers=self._headers(),
            payload={
                "telefono": normalizar_telefono_co(telefono) or telefono,
                "consentimientos": consentimientos,
                "evidencia": evidencia or {},
            },
        )

    def crear_solicitud_datos(
        self, *, tipo: str, telefono: str | None = None, detalle: str | None = None
    ) -> dict[str, Any] | None:
        """Registra una consulta, reclamo, supresion o revocatoria (habeas data)."""
        if not self.activo:
            return None
        return self.transport(
            f"{self.base_url}/habeas",
            method="POST",
            headers=self._headers(),
            payload={
                "tipo": tipo,
                "telefono": normalizar_telefono_co(telefono) if telefono else None,
                "detalle": detalle,
            },
        )

    def crear_incidencia(
        self,
        *,
        descripcion: str,
        canal: str = "whatsapp",
        plataforma: str | None = None,
        external_order_id: str | None = None,
        cliente_nombre: str | None = None,
        cliente_telefono: str | None = None,
    ) -> dict[str, Any] | None:
        if not self.activo:
            return None
        return self.transport(
            f"{self.base_url}/incidents",
            method="POST",
            headers=self._headers(),
            payload={
                "canal": canal,
                "plataforma": plataforma,
                "external_order_id": external_order_id,
                "cliente_nombre": cliente_nombre,
                "cliente_telefono": normalizar_telefono_co(cliente_telefono) or cliente_telefono,
                "descripcion": descripcion,
            },
        )


@dataclass
class LoyaltyClient:
    base_url: str = field(default_factory=lambda: os.getenv("FRUPPY_LOYALTY_API_URL", "").rstrip("/"))
    api_key: str = field(default_factory=lambda: os.getenv("FRUPPY_LOYALTY_API_KEY", "").strip())
    transport: Callable[..., dict[str, Any]] = _http_json

    @property
    def activo(self) -> bool:
        return bool(self.base_url and self.api_key)

    def _headers(self) -> dict[str, str]:
        return {"X-Integration-Key": self.api_key}

    def consultar_cliente(self, telefono: str) -> dict[str, Any] | None:
        if not self.activo:
            return None
        tel = normalizar_telefono_co(telefono)
        if not tel:
            return None
        try:
            return self.transport(
                f"{self.base_url}/customers?phone={urllib.parse.quote(tel)}",
                method="GET",
                headers=self._headers(),
            )
        except Exception:
            return None

    def acreditar(self, *, telefono: str, monto_cop: int, order_id: str) -> dict[str, Any] | None:
        if not self.activo:
            return None
        tel = normalizar_telefono_co(telefono)
        if not tel or monto_cop <= 0:
            return None
        return self.transport(
            f"{self.base_url}/earn",
            method="POST",
            headers=self._headers(),
            payload={"phone": tel, "amount_cop": int(monto_cop), "reference_id": order_id},
        )


_PALABRAS_CANTIDAD: dict[str, int] = {
    "un": 1,
    "una": 1,
    "uno": 1,
    "dos": 2,
    "tres": 3,
    "cuatro": 4,
    "cinco": 5,
    "seis": 6,
    "siete": 7,
    "ocho": 8,
    "nueve": 9,
    "diez": 10,
}

_POS_CLIENT_SINGLETON: FruppyPosClient | None = None


def obtener_pos_client() -> FruppyPosClient:
    """Devuelve un cliente compartido para reutilizar la caché de `/catalog`."""
    global _POS_CLIENT_SINGLETON
    if _POS_CLIENT_SINGLETON is None:
        _POS_CLIENT_SINGLETON = FruppyPosClient()
    return _POS_CLIENT_SINGLETON


def _normalizar_texto(texto: str) -> str:
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFKD", str(texto or "").lower()) if not unicodedata.combining(c)
    )
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s-]", " ", sin_tildes)).strip()


def _variantes_nombre(nombre: str) -> list[str]:
    base = _normalizar_texto(nombre)
    if not base:
        return []
    variantes = [base]
    palabras = base.split()
    if len(palabras) == 1 and not base.endswith("s"):
        variantes.append(f"{base}s")
    elif len(palabras) >= 2:
        plural_primera = f"{palabras[0]}s {' '.join(palabras[1:])}"
        plural_todas = " ".join(p if p.endswith("s") else f"{p}s" for p in palabras)
        variantes.extend([plural_primera, plural_todas])
    return variantes


def _extraer_cantidad(prefijo: str, sufijo: str = "") -> int:
    m_num = re.search(r"(?:^|\s)(\d{1,2})\s*x?(?:\s|$)", prefijo)
    if m_num:
        return max(1, int(m_num.group(1)))
    for palabra, valor in _PALABRAS_CANTIDAD.items():
        if re.search(rf"(?:^|\s){palabra}(?:\s|$)", prefijo):
            return valor
    m_suf = re.search(r"(?:^|\s)x\s*(\d{1,2})(?:\s|$)", sufijo) or re.match(r"^[:\-\s]*(\d{1,2})\s*$", sufijo)
    if m_suf:
        return max(1, int(m_suf.group(1)))
    return 1


def _extraer_sabores(segmento: str, sabores: list[dict[str, Any]], bolas: int) -> list[str]:
    if bolas <= 0 or not sabores:
        return []
    encontrados: list[tuple[int, str]] = []
    for sabor in sabores:
        sid = sabor.get("id")
        nombre = _normalizar_texto(str(sabor.get("nombre") or ""))
        if not sid or not nombre:
            continue
        pos = segmento.find(nombre)
        if pos != -1:
            encontrados.append((pos, str(sid)))
    encontrados.sort(key=lambda par: par[0])
    ids = [sid for _, sid in encontrados]
    if not ids:
        return []
    if len(ids) < bolas:
        ids.extend([ids[-1]] * (bolas - len(ids)))
    return ids[:bolas]


def normalizar_items_extraidos(
    items_raw: list[dict[str, Any]] | None,
    catalogo: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """
    Convierte ítems estructurados (por SKU o nombre) al formato exacto esperado por
    `bot-api` (`/quote` y `/orders` → `pedido_crear`), resolviendo `product_id` y UUIDs de sabores.
    """
    if not items_raw or not catalogo:
        return []
    productos = catalogo.get("productos") or []
    sabores_cat = catalogo.get("sabores") or []
    por_sku = {str(p.get("sku") or "").strip().upper(): p for p in productos if p.get("sku")}
    por_id = {str(p.get("id") or "").strip(): p for p in productos if p.get("id")}
    por_nombre = {_normalizar_texto(str(p.get("nombre") or "")): p for p in productos if p.get("nombre")}
    sabor_por_nombre = {_normalizar_texto(str(s.get("nombre") or "")): str(s["id"]) for s in sabores_cat if s.get("id") and s.get("nombre")}
    sabor_ids_validos = {str(s["id"]) for s in sabores_cat if s.get("id")}

    resueltos: list[dict[str, Any]] = []
    for item in items_raw:
        if not isinstance(item, dict):
            return []
        prod = None
        if item.get("product_id"):
            prod = por_id.get(str(item["product_id"]).strip())
        if not prod and item.get("sku"):
            prod = por_sku.get(str(item["sku"]).strip().upper())
        if not prod and item.get("nombre"):
            prod = por_nombre.get(_normalizar_texto(str(item["nombre"])))
        if not prod or not prod.get("id"):
            return []

        try:
            cantidad = max(1, int(item.get("cantidad") or 1))
        except (TypeError, ValueError):
            cantidad = 1

        bolas = int(prod.get("bolas") or 0)
        sabores_ids: list[str] = []
        for s in item.get("sabores") or []:
            s_str = str(s).strip()
            if not s_str:
                continue
            if s_str in sabor_ids_validos:
                sabores_ids.append(s_str)
            else:
                sid = sabor_por_nombre.get(_normalizar_texto(s_str))
                if not sid:
                    return []
                sabores_ids.append(sid)
        if bolas > 0 and sabores_ids and len(sabores_ids) < bolas:
            sabores_ids.extend([sabores_ids[-1]] * (bolas - len(sabores_ids)))
        if bolas > 0:
            sabores_ids = sabores_ids[:bolas]
            if len(sabores_ids) != bolas:
                return []

        entrada: dict[str, Any] = {
            "product_id": str(prod["id"]),
            "sku": str(prod.get("sku") or ""),
            "cantidad": cantidad,
        }
        if sabores_ids:
            entrada["sabores"] = sabores_ids
        resueltos.append(entrada)
    return resueltos


def resolver_items_catalogo(texto_pedido: str, catalogo: dict[str, Any] | None) -> list[dict[str, Any]]:
    """
    Traduce el texto libre del pedido del cliente a ítems del catálogo del POS
    (`product_id`, `sku`, `cantidad` y `sabores` como UUIDs).
    """
    if not texto_pedido or not catalogo:
        return []
    productos = [p for p in (catalogo.get("productos") or []) if p.get("id") and p.get("disponible", True)]
    sabores = catalogo.get("sabores") or []
    if not productos:
        return []

    # Ordenar del nombre más largo al más corto para evitar que "helado" gane sobre "helado doble".
    candidatos: list[tuple[str, dict[str, Any]]] = []
    for p in productos:
        sku = _normalizar_texto(str(p.get("sku") or ""))
        if sku:
            candidatos.append((sku, p))
        for var in _variantes_nombre(str(p.get("nombre") or "")):
            candidatos.append((var, p))
    candidatos.sort(key=lambda par: len(par[0]), reverse=True)

    # Dividir en cláusulas: separa por "y" y solo vuelve a unir la subparte siguiente cuando
    # corresponde únicamente a sabores (p. ej. "fresa y chocolate"), nunca un producto no reconocido.
    nombres_sabores = {_normalizar_texto(str(s.get("nombre") or "")) for s in sabores if s.get("nombre")}
    palabras_inicio_item = set(_PALABRAS_CANTIDAD.keys()) | {"un", "una"}

    def _tiene_producto(texto: str) -> bool:
        norm = _normalizar_texto(texto)
        return any(re.search(rf"(?:^|\s){re.escape(pat)}(?:\s|$)", norm) for pat, _ in candidatos)

    def _es_solo_continuacion_sabor(texto: str) -> bool:
        norm = _normalizar_texto(texto)
        if not norm or re.match(r"^\d", norm):
            return False
        primera = norm.split()[0]
        if primera in palabras_inicio_item:
            return False
        return any(s and s in norm for s in nombres_sabores)

    partes_brutas = [p.strip() for p in re.split(r"[,;\n+]+", texto_pedido) if p.strip()]
    segmentos: list[str] = []
    for parte in partes_brutas:
        subpartes = [sp.strip() for sp in re.split(r"\s+y\s+", parte, flags=re.IGNORECASE) if sp.strip()]
        if len(subpartes) <= 1:
            segmentos.append(parte)
            continue
        agrupadas: list[str] = []
        for sp in subpartes:
            if agrupadas and not _tiene_producto(sp) and _es_solo_continuacion_sabor(sp):
                agrupadas[-1] = f"{agrupadas[-1]} y {sp}"
            else:
                agrupadas.append(sp)
        segmentos.extend(agrupadas)

    resueltos: list[dict[str, Any]] = []
    for seg_raw in segmentos:
        seg = _normalizar_texto(seg_raw)
        if not seg:
            continue
        prod_match = None
        match_obj = None
        for pat, prod in candidatos:
            m = re.search(rf"(?:^|\s){re.escape(pat)}(?:\s|$)", seg)
            if m:
                prod_match = prod
                match_obj = m
                break
        if not prod_match or not match_obj:
            return []

        prefijo = seg[: match_obj.start()].strip()
        sufijo = seg[match_obj.end() :].strip()
        cantidad = _extraer_cantidad(prefijo, sufijo)
        bolas = int(prod_match.get("bolas") or 0)
        sabores_ids = _extraer_sabores(seg, sabores, bolas)
        if bolas > 0 and len(sabores_ids) != bolas:
            return []
        entrada: dict[str, Any] = {
            "product_id": str(prod_match["id"]),
            "sku": str(prod_match.get("sku") or ""),
            "cantidad": cantidad,
        }
        if sabores_ids:
            entrada["sabores"] = sabores_ids
        resueltos.append(entrada)

    return resueltos


def formatear_catalogo_para_prompt(catalogo: dict[str, Any] | None) -> str:
    """Convierte la respuesta de `GET /bot-api/catalog` en texto compacto para el prompt."""
    if not catalogo:
        return ""
    productos = catalogo.get("productos") or []
    sabores = catalogo.get("sabores") or []
    lineas: list[str] = []
    if productos:
        lineas.append("Productos disponibles hoy (SKU | Nombre | Precio COP | Bolas):")
        for p in productos:
            precio = int(p.get("precio_base") or 0)
            bolas = int(p.get("bolas") or 0)
            extra = f" | {bolas} bola(s)" if bolas > 0 else ""
            lineas.append(f"- {p.get('sku', '?')} | {p.get('nombre', '?')} | ${precio:,}".replace(",", ".") + extra)
    if sabores:
        nombres = ", ".join(str(s.get("nombre")) for s in sabores if s.get("nombre"))
        if nombres:
            lineas.append(f"Sabores disponibles hoy: {nombres}")
    return "\n".join(lineas)
