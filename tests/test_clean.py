import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "parsing"))

import clean  # noqa: E402

_contador = iter(range(10_000))


def fila(texto, es_respuesta="0", ts="2026-10-02T10:00:00", ciudad="santa_cruz"):
    n = next(_contador)
    return {
        "msg_id": f"{ciudad}_{n:05d}", "ciudad": ciudad, "timestamp": ts,
        "texto": texto, "es_respuesta": es_respuesta,
    }


# --- Mensajes que SÍ son requerimientos -------------------------------------
@pytest.mark.parametrize("texto", [
    "🔴 REQUERIMIENTO\n🏡 Dpto 2D en venta Sup. 80m2\n💵 PRESUPUESTO: $ 100.000",
    "Requiriemiento\nDepartamento A ESTRENAR +PARQUEO\n2 a 3 dormitorios",  # error de tipeo
    "REQUERIMIENTO TERERNO URUBO\n\nEn condominio\nContado",  # inmueble mal escrito
    "Tenemos un cliente que busca casa en alquiler zona norte",  # búsqueda gana a "tenemos"
    "Buenos días, tenemos casas en anticretico de 5 a 6 habitaciones ?",  # pregunta
    "DEPARTAMENTO EN ALQUILER\n1 dormitorio\npresupuesto: 2.100bs",
    "alguien tiene depto amoblado de 1D en alquiler",
])
def test_requerimientos_se_conservan(texto):
    assert clean.motivo_descarte(fila(texto)) is None


# --- Mensajes que NO son requerimientos -------------------------------------
@pytest.mark.parametrize("texto,motivo", [
    ("_Se eliminó este mensaje_", "eliminado"),
    ("Gracias 🙏", "corto"),
    ("<CONTACTO>", "corto"),
    ("Me gustaría que me confirmen por favor", "sin_inmueble"),
    ("🏡 CASA EN VENTA | US$ 245.000\n📍 Cond. Hamburgo Norte, 8vo anillo", "oferta"),
    ("Yo tengo 2 departamentos en alquiler", "oferta"),
    ("DPTO. A ESTRENAR EN ALQUILER – EQUIPETROL\n42 m² amoblado", "oferta"),
    ("1 departamento en alquiler con garage y baulera", "sin_senal"),
])
def test_no_requerimientos_se_descartan(texto, motivo):
    assert clean.motivo_descarte(fila(texto)) == motivo


def test_respuestas_se_descartan():
    f = fila("Busco casa en alquiler zona norte 3 dormitorios", es_respuesta="1")
    assert clean.motivo_descarte(f) == "respuesta"


def test_normalizar_quita_tildes_marcadores_y_letras_decorativas():
    assert clean.normalizar("𝗨𝗯𝗶𝗰𝗮𝗰𝗶𝗼́𝗻 <TEL> Anticrético") == "ubicacion anticretico"


# --- Deduplicación -----------------------------------------------------------
def test_duplicado_exacto_conserva_el_mas_antiguo():
    texto = "REQUERIMIENTO casa en alquiler zona norte 3 dormitorios presupuesto 5000 bs"
    nuevo = fila(texto, ts="2026-10-05T10:00:00")
    viejo = fila(texto.upper() + " 🏡", ts="2026-10-01T10:00:00")  # igual tras normalizar
    finales, descartes = clean.deduplicar([nuevo, viejo], umbral=0.85)
    assert [f["msg_id"] for f in finales] == [viejo["msg_id"]]
    assert finales[0]["n_repeticiones"] == 2
    assert descartes[0]["motivo"] == "duplicado"
    assert descartes[0]["duplicado_de"] == viejo["msg_id"]


def test_casi_duplicado():
    base = ("REQUERIMIENTO DE CASA EN ALQUILER zona norte hasta el 5to anillo "
            "3 dormitorios 2 baños parqueo para 2 autos presupuesto 7000 bs acorde")
    a = fila(base, ts="2026-10-01T10:00:00")
    b = fila(base + " urgente", ts="2026-10-02T10:00:00")
    finales, descartes = clean.deduplicar([a, b], umbral=0.85)
    assert len(finales) == 1
    assert descartes[0]["motivo"] == "casi_duplicado"


def test_mensajes_distintos_no_se_deduplican():
    a = fila("REQUERIMIENTO casa en alquiler zona norte 3 dormitorios presupuesto 5000 bs")
    b = fila("REQUERIMIENTO terreno en venta zona este 500 m2 presupuesto 80.000 $us")
    finales, _ = clean.deduplicar([a, b], umbral=0.85)
    assert len(finales) == 2


def test_limpiar_completo_y_resumen():
    filas = [
        fila("REQUERIMIENTO casa en alquiler zona norte presupuesto 5000 bs"),
        fila("REQUERIMIENTO casa en alquiler zona norte presupuesto 5000 bs"),
        fila("Gracias"),
        fila("Busco departamento en venta 2 dormitorios", ciudad="sucre"),
    ]
    finales, descartes = clean.limpiar(filas)
    assert len(finales) == 2
    assert sorted(d["motivo"] for d in descartes) == ["corto", "duplicado"]
    md = clean.resumen_markdown(filas, finales, descartes, 0.85)
    assert "| **Requerimientos únicos** | **1** | **1** | **2** |" in md
