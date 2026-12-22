import pytest

from agent.datos_personales import detectar_solicitud, respuesta_para


@pytest.mark.parametrize(
    "texto,tipo",
    [
        ("BAJA", "revocatoria"),
        ("baja", "revocatoria"),
        ("No quiero recibir más promociones", "revocatoria"),
        ("Por favor borren mis datos", "supresion"),
        ("quiero eliminar mis datos", "supresion"),
        ("¿Qué datos tienen de mí?", "consulta"),
        ("cual es su politica de datos", "politica"),
        ("quiero un cono doble de mora", None),
        ("me baja el precio?", None),
        ("", None),
    ],
)
def test_detectar_solicitud(texto, tipo):
    assert detectar_solicitud(texto) == tipo


def test_respuestas_incluyen_plazo_y_politica():
    assert "15 días hábiles" in respuesta_para("supresion", True)
    assert "10 días hábiles" in respuesta_para("consulta", True)
    assert "pos.fruppyhelados.com/privacidad" in respuesta_para("revocatoria", True)
    assert "3045686743" in respuesta_para("supresion", False)
