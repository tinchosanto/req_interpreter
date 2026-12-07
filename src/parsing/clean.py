"""Limpieza de mensajes: se queda solo con requerimientos inmobiliarios únicos.

Entrada:  data/processed/mensajes.csv       (salida de parse_chat.py)
Salidas:  data/processed/requerimientos.csv (mensajes que pasan todos los filtros)
          data/processed/descartados.csv    (mensajes eliminados + motivo, para revisión)
          evidencias/01_datos/resumen_limpieza.md (cuántos mensajes elimina cada regla)

Reglas, en orden (cada mensaje queda con el PRIMER motivo que lo descarta):
  1. eliminado      -> "Se eliminó este mensaje"
  2. respuesta      -> responde/cita a otro mensaje (no es un requerimiento nuevo)
  3. corto          -> menos de MIN_PALABRAS palabras útiles ("Gracias", "Que zona?")
  4. sin_inmueble   -> no menciona tipo de propiedad, operación ni "requerimiento"
  5. oferta         -> anuncia una propiedad ("Tengo casa en venta", "EN VENTA | US$ 262.500")
  6. sin_senal      -> no tiene ninguna señal de que alguien busca algo
  7. duplicado      -> mismo texto (exacto) que un mensaje anterior
  8. casi_duplicado -> similitud de Jaccard >= UMBRAL_SIMILITUD con un mensaje anterior

Uso:
    python src/parsing/clean.py
    python src/parsing/clean.py --input data/processed/mensajes.csv --umbral-similitud 0.85
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

MIN_PALABRAS = 4
UMBRAL_SIMILITUD = 0.85
TAM_SHINGLE = 3  # palabras por shingle para la similitud

# ---------------------------------------------------------------------------
# Vocabulario (se compara contra el texto normalizado: minúsculas y sin tildes)
# ---------------------------------------------------------------------------
RE_ELIMINADO = re.compile(
    r"se elimino este mensaje|mensaje eliminado|este mensaje fue eliminado|"
    r"esperando el mensaje|mensaje de album"
)
# Palabra explícita "requerimiento" y sus variantes/errores de tipeo
# (req, req., requiero, requiriemiento, requeiro...). Basta para considerarlo búsqueda
# aunque el tipo de inmueble venga mal escrito ("REQUERIMIENTO TERERNO URUBO").
RE_REQ_EXPLICITO = re.compile(r"\breq\w*")

RE_INMUEBLE = re.compile(
    r"\b(casa|casita|depto|dpto|depa|departamento|monoambiente|mono ambiente|terreno|lote|"
    r"local|tienda|oficina|consultorio|galpon|deposito|edificio|quinta|cabana|propiedad|"
    r"inmueble|ambiente|cuarto|habitacion|duplex|penthouse|showroom|hotel|hectarea|"
    r"alquiler|alquilar|renta|anticretico|venta|compra|comprar)\w*"
)

# Alguien BUSCA algo -> requerimiento.
RE_BUSQUEDA = re.compile(
    r"\breq\w*|\bbusc|busqueda|necesit|precis[ao]|\bcliente\b|interesad|solicit|"
    r"\balguien\b|tendran?\b|\btienen\b|si tienes?\b|\bquiero\b|\bdeseo\b"
)

# Alguien OFRECE algo -> oferta / publicidad.
RE_OFERTA = re.compile(
    r"\b(tengo|tenemos|tendre|vendo|alquilo|ofrezco|ofrecemos|se vende|se alquila|"
    r"a estrenar|precio|open house|invitacion|invitamos|invitar|exclusiv[oa]|hermos[oa]|"
    r"listo para|oportunidad|disponibles?|preventa|pre venta|financiamiento|"
    r"captacion|nueva captacion)\b"
    r"|\|\s*(us\$|\$us|usd|bs)"  # titular tipo "CASA EN VENTA | US$ 245.000"
)

# Señales débiles de búsqueda: solo cuentan si el mensaje NO parece una oferta.
RE_SENAL_DEBIL = re.compile(
    r"presupuesto|ppto|\bhasta\b|\bmax\w*\b|\bideal\b|preferen|\balgun\w*"
)
RE_MARCADOR = re.compile(r"<(TEL|EMAIL|URL|MENCION|CONTACTO|AGENTE)>")


def normalizar(texto: str) -> str:
    """Minúsculas, sin tildes, sin marcadores de anonimización ni emojis/símbolos.

    Convierte también las letras "decorativas" (𝗨𝗯𝗶𝗰𝗮𝗰𝗶𝗼́𝗻 -> ubicacion) con NFKD.
    """
    texto = RE_MARCADOR.sub(" ", texto)
    texto = unicodedata.normalize("NFKD", texto)
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = texto.lower()
    texto = re.sub(r"[^\w\s$|?.,/-]", " ", texto)
    return re.sub(r"\s+", " ", texto).strip()


def palabras(texto_norm: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", texto_norm)


def motivo_descarte(fila: dict) -> str | None:
    """Devuelve el motivo por el que el mensaje NO es un requerimiento, o None si lo es."""
    norm = normalizar(fila["texto"])
    if RE_ELIMINADO.search(norm):
        return "eliminado"
    if fila.get("es_respuesta") == "1":
        return "respuesta"
    if len(palabras(norm)) < MIN_PALABRAS:
        return "corto"
    if not RE_INMUEBLE.search(norm) and not RE_REQ_EXPLICITO.search(norm):
        return "sin_inmueble"
    # Una pregunta también es búsqueda: "¿tenemos casas en anticrético de 5 hab.?"
    busca = bool(RE_BUSQUEDA.search(norm)) or norm.endswith("?")
    if busca:
        return None  # "Tenemos un cliente que busca..." -> la búsqueda manda
    if RE_OFERTA.search(norm):
        return "oferta"
    if RE_SENAL_DEBIL.search(norm):
        return None  # "DEPARTAMENTO EN ALQUILER, 1 dormitorio, presupuesto 2.100bs"
    return "sin_senal"


# ---------------------------------------------------------------------------
# Deduplicación
# ---------------------------------------------------------------------------
def shingles(texto_norm: str, k: int = TAM_SHINGLE) -> frozenset[int]:
    p = palabras(texto_norm)
    if len(p) < k:
        return frozenset({hash(" ".join(p))})
    return frozenset(hash(" ".join(p[i : i + k])) for i in range(len(p) - k + 1))


def deduplicar(filas: list[dict], umbral: float) -> tuple[list[dict], list[dict]]:
    """Conserva la PRIMERA aparición (más antigua) de cada requerimiento.

    - Exacto: mismo texto normalizado.
    - Casi duplicado: Jaccard(shingles) >= umbral. Para no comparar todos contra
      todos se usa el filtro por tamaño: si |A|/|B| < umbral, Jaccard(A,B) < umbral.
    Agrega la columna n_repeticiones al mensaje que se conserva.
    """
    filas = sorted(filas, key=lambda f: (f["timestamp"], f["msg_id"]))
    conservadas: list[dict] = []
    descartadas: list[dict] = []
    vistos_exactos: dict[str, dict] = {}
    # (tamaño, shingles, fila) de los conservados, para el casi-duplicado
    indice: list[tuple[int, frozenset[int], dict]] = []

    for f in filas:
        norm = normalizar(f["texto"])
        if norm in vistos_exactos:
            original = vistos_exactos[norm]
            original["n_repeticiones"] += 1
            descartadas.append({**f, "motivo": "duplicado", "duplicado_de": original["msg_id"]})
            continue

        sh = shingles(norm)
        n = len(sh)
        original = None
        for n2, sh2, f2 in indice:
            if min(n, n2) / max(n, n2) < umbral:
                continue
            inter = len(sh & sh2)
            if inter / (n + n2 - inter) >= umbral:
                original = f2
                break
        if original is not None:
            original["n_repeticiones"] += 1
            descartadas.append({**f, "motivo": "casi_duplicado", "duplicado_de": original["msg_id"]})
            continue

        nueva = {**f, "n_repeticiones": 1}
        vistos_exactos[norm] = nueva
        indice.append((n, sh, nueva))
        conservadas.append(nueva)

    return conservadas, descartadas


# ---------------------------------------------------------------------------
# Resumen para evidencias
# ---------------------------------------------------------------------------
ORDEN_MOTIVOS = [
    "eliminado", "respuesta", "corto", "sin_inmueble", "oferta", "sin_senal",
    "duplicado", "casi_duplicado",
]


def resumen_markdown(entrada: list[dict], finales: list[dict], descartadas: list[dict],
                     umbral: float) -> str:
    ciudades = sorted({f["ciudad"] for f in entrada})
    por_motivo = Counter((d["ciudad"], d["motivo"]) for d in descartadas)
    total_ciudad = Counter(f["ciudad"] for f in entrada)
    final_ciudad = Counter(f["ciudad"] for f in finales)

    cab = "| Paso | " + " | ".join(ciudades) + " | Total |"
    sep = "|---" * (len(ciudades) + 2) + "|"
    lineas = [
        "# Resumen de limpieza",
        "",
        f"Parámetros: `MIN_PALABRAS={MIN_PALABRAS}`, `UMBRAL_SIMILITUD={umbral}`, "
        f"`TAM_SHINGLE={TAM_SHINGLE}`",
        "",
        cab,
        sep,
        "| Mensajes de entrada | " + " | ".join(str(total_ciudad[c]) for c in ciudades)
        + f" | {len(entrada)} |",
    ]
    for m in ORDEN_MOTIVOS:
        vals = [por_motivo[(c, m)] for c in ciudades]
        lineas.append(f"| − {m} | " + " | ".join(str(v) for v in vals) + f" | {sum(vals)} |")
    lineas.append(
        "| **Requerimientos únicos** | "
        + " | ".join(f"**{final_ciudad[c]}**" for c in ciudades)
        + f" | **{len(finales)}** |"
    )
    return "\n".join(lineas) + "\n"


# ---------------------------------------------------------------------------
def leer_csv(ruta: Path) -> list[dict]:
    with ruta.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def escribir_csv(ruta: Path, filas: list[dict], columnas: list[str]) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with ruta.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columnas, extrasaction="ignore")
        w.writeheader()
        w.writerows(filas)


def limpiar(filas: list[dict], umbral: float = UMBRAL_SIMILITUD) -> tuple[list[dict], list[dict]]:
    """Aplica todas las reglas. Devuelve (requerimientos, descartados)."""
    candidatas, descartadas = [], []
    for f in filas:
        motivo = motivo_descarte(f)
        if motivo:
            descartadas.append({**f, "motivo": motivo, "duplicado_de": ""})
        else:
            candidatas.append(f)
    finales, duplicadas = deduplicar(candidatas, umbral)
    return finales, descartadas + duplicadas


def main(argv: list[str] | None = None) -> int:
    raiz = Path(__file__).resolve().parents[2]
    proc = raiz / "data" / "processed"
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--input", type=Path, default=proc / "mensajes.csv")
    parser.add_argument("--output", type=Path, default=proc / "requerimientos.csv")
    parser.add_argument("--descartados", type=Path, default=proc / "descartados.csv")
    parser.add_argument(
        "--resumen", type=Path, default=raiz / "evidencias" / "01_datos" / "resumen_limpieza.md"
    )
    parser.add_argument("--umbral-similitud", type=float, default=UMBRAL_SIMILITUD)
    args = parser.parse_args(argv)

    if not args.input.exists():
        print(f"No existe {args.input}. Corre primero parse_chat.py", file=sys.stderr)
        return 1

    entrada = leer_csv(args.input)
    finales, descartadas = limpiar(entrada, args.umbral_similitud)

    columnas = list(entrada[0].keys()) if entrada else []
    escribir_csv(args.output, finales, columnas + ["n_repeticiones"])
    escribir_csv(args.descartados, descartadas, columnas + ["motivo", "duplicado_de"])

    resumen = resumen_markdown(entrada, finales, descartadas, args.umbral_similitud)
    args.resumen.parent.mkdir(parents=True, exist_ok=True)
    args.resumen.write_text(resumen, encoding="utf-8")

    print(resumen)
    print(f"-> {args.output}\n-> {args.descartados}\n-> {args.resumen}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
