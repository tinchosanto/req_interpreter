import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "parsing"))

import parse_chat as pc  # noqa: E402

CHAT = """# Exportación de chat de WhatsApp: REQUERIMIENTOS Santa Cruz
Fecha de exportación: 3 de diciembre de 2026 a las 20:34

---

## 2 de octubre de 2026

[10:12] **+591 69147575:** 🔴 REQUERIMIENTO
🏡 Dpto 2D en venta
💵 PRESUPUESTO: $ 100.000
📲 CONTACTO: PAMELA MORENO

[9:05] __Alguien añadió a +591 61345517__

[10:34] **Juan Perez Remax:** [Reenviado] Busco terreno en alquiler
Presupuesto Bs 5.000 +59174614688 Juan Perez Remax Norte

---

## 3 de octubre de 2026

[17:11] **+591 62060404:**
> _+591 62956016: REQUERIMIENTO DE DEPARTAMENTO
- 2 habitaciones_
Te paso opciones
"""


def _parsear(tmp_path):
    ruta = tmp_path / "chat.md"
    ruta.write_text(CHAT, encoding="utf-8")
    mensajes, stats = pc.parsear_archivo(ruta)
    return mensajes, stats, pc.a_filas(mensajes, sal="test")


def test_cuenta_mensajes_y_descarta_sistema(tmp_path):
    mensajes, stats, _ = _parsear(tmp_path)
    assert len(mensajes) == 3
    assert stats["sistema"] == 1


def test_fecha_hora_y_ciudad(tmp_path):
    _, _, filas = _parsear(tmp_path)
    assert filas[0]["fecha"] == "2026-10-02"
    assert filas[0]["hora"] == "10:12"
    assert filas[0]["ciudad"] == "santa_cruz"
    assert filas[2]["fecha"] == "2026-10-03"


def test_anonimiza_telefonos_y_nombres(tmp_path):
    _, _, filas = _parsear(tmp_path)
    todo = " ".join(f["texto"] + f["texto_citado"] for f in filas)
    for dato in ["69147575", "74614688", "PAMELA", "Juan Perez", "+591"]:
        assert dato not in todo
    # La información del requerimiento se conserva
    assert "100.000" in filas[0]["texto"]
    assert "Bs 5.000" in filas[1]["texto"]


def test_remitente_hasheado_y_estable(tmp_path):
    _, _, filas = _parsear(tmp_path)
    assert "69147575" not in filas[0]["remitente_hash"]
    assert filas[0]["remitente_hash"] == pc.hash_remitente("+591 69147575", "test")


def test_reenviado_y_cita(tmp_path):
    _, _, filas = _parsear(tmp_path)
    assert filas[1]["es_reenviado"] == 1
    assert not filas[1]["texto"].startswith("[Reenviado]")
    assert filas[2]["es_respuesta"] == 1
    assert filas[2]["texto"] == "Te paso opciones"
    assert filas[2]["texto_citado"].startswith("REQUERIMIENTO DE DEPARTAMENTO")


def test_no_confunde_montos_con_telefonos():
    texto = "Presupuesto $us 75.000\nBs 4.000.000\n3 dormitorios"
    assert pc.anonimizar(texto, []) == texto
