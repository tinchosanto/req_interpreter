"""Parser de exportaciones de chats de WhatsApp (formato Markdown) a CSV anonimizado.

Convierte cada archivo `.md` de `data/raw/` en filas de mensajes con fecha, hora,
ciudad, remitente anonimizado y texto anonimizado. No filtra por contenido (eso es
tarea del paso de limpieza): solo descarta mensajes de sistema de WhatsApp.

Uso:
    python src/parsing/parse_chat.py
    python src/parsing/parse_chat.py --input data/raw/chatSCZ.md --output data/processed/mensajes.csv

Formato de entrada esperado:
    ## 2 de octubre de 2026
    [10:12] **+591 69147575:** primera línea del mensaje
    continuación del mensaje...
    [10:34] **Nombre del remitente:** [Reenviado] texto
    [13:57] __mensaje de sistema__
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import os
import re
import secrets
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# Patrones del formato de exportación
# ---------------------------------------------------------------------------
MESES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6,
    "julio": 7, "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10,
    "noviembre": 11, "diciembre": 12,
}
RE_FECHA = re.compile(r"^## (\d{1,2}) de ([a-záéíóú]+) de (\d{4})\s*$", re.IGNORECASE)
RE_INICIO = re.compile(r"^\[(\d{1,2}):(\d{2})\] (.*)$")
RE_USUARIO = re.compile(r"^\*\*(.+?):\*\*\s?(.*)$")
RE_SISTEMA = re.compile(r"^__.*__\s*$")
RE_CITA_INICIO = re.compile(r"^> _(.*)$")
RE_TITULO_CHAT = re.compile(r"^# Exportación de chat de WhatsApp:\s*(.*)$")
RE_ETIQUETAS = re.compile(r"\[(Reenviado|Imagen|Video|Audio|Documento|Sticker|GIF)\]\s*", re.IGNORECASE)

# ---------------------------------------------------------------------------
# Patrones de anonimización
# ---------------------------------------------------------------------------
# Teléfonos bolivianos:
#  - cualquier número con prefijo +591 (con o sin espacio: "+59174614688", "+591 574 03 670")
#  - celulares de 8 dígitos que empiezan en 5, 6 o 7, con separadores opcionales.
# No toca montos con punto de miles (75.000) porque el punto no es separador válido.
RE_TELEFONO = re.compile(
    r"\+?591[\s-]?\d[\d\s-]{6,10}\d"
    r"|(?<!\d)[567]\d{2}[\s-]?\d{2}[\s-]?\d{3}(?!\d)"
)
RE_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
RE_URL = re.compile(r"(?:https?://|www\.)\S+|wa\.me/\S+", re.IGNORECASE)
RE_MENCION = re.compile(r"@~?[^\s@]+")
RE_ES_TELEFONO = re.compile(r"^\+?[\d\s-]+$")

# Líneas que identifican al agente / contacto.
RE_LINEA_CONTACTO = re.compile(
    r"\b(contacto|cont\.|ref\.?|referencia|cel\.?|celular|whatsapp|wsp|llamar|"
    r"comunicarse|escribir al|enviar|remax\w*|re/max|century\s?21|agente|asesor[a]?|"
    r"br[oó]ker|inmobiliaria|coldwell|keller)\b",
    re.IGNORECASE,
)
# Si una línea con contacto trae también información del requerimiento, no se borra
# entera: solo se reemplazan los teléfonos.
RE_LINEA_DOMINIO = re.compile(
    r"(presupuesto|ppto|\$|\bbs\b|bs\.|d[oó]lares|m2|m²|mts|dormitorio|habitaci|"
    r"\bzona\b|anillo|\bav\b|av\.|avenida|barrio|venta|alquiler|anticr|compra|"
    r"\bcasa\b|depto|dpto|departamento|terreno|\blocal\b|oficina|galp[oó]n|edificio)",
    re.IGNORECASE,
)
# Palabras que, si aparecen, indican que una línea corta en mayúsculas NO es un nombre.
VOCAB_NO_NOMBRE = {
    "zona", "norte", "sur", "este", "oeste", "centro", "equipetrol", "urubo", "sirari",
    "anillo", "avenida", "av", "barrio", "condominio", "urbanizacion", "urbanización",
    "casa", "departamento", "depto", "dpto", "terreno", "lote", "local", "oficina",
    "galpon", "galpón", "edificio", "monoambiente", "quinta", "showroom", "alquiler",
    "venta", "compra", "anticretico", "anticrético", "requerimiento", "urgente",
    "presupuesto", "acorde", "contado", "pago", "credito", "crédito", "bancario",
    "gracias", "saludos", "cliente", "inversion", "inversión", "inversionista",
    "amoblado", "amueblado", "parqueo", "garaje", "piscina", "estrenar", "nuevo",
    "comercial", "esquina", "busco", "busca", "requiero", "necesito",
}


@dataclass
class Mensaje:
    ciudad: str
    fecha: date
    hora: str
    remitente: str
    lineas: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Anonimización
# ---------------------------------------------------------------------------
def cargar_sal(ruta_sal: Path) -> str:
    """Sal para el hash de remitentes.

    Prioridad: variable de entorno ANON_SALT -> archivo local (en data/raw/, ignorado
    por git) -> se genera una nueva y se guarda. Así los hashes son estables entre
    ejecuciones pero no se pueden revertir con la sal pública del repositorio
    (8 dígitos de un celular se prueban por fuerza bruta en segundos).
    """
    sal = os.environ.get("ANON_SALT")
    if sal:
        return sal
    if ruta_sal.exists():
        return ruta_sal.read_text(encoding="utf-8").strip()
    sal = secrets.token_hex(16)
    ruta_sal.parent.mkdir(parents=True, exist_ok=True)
    ruta_sal.write_text(sal, encoding="utf-8")
    print(f"[info] Sal nueva generada en {ruta_sal} (no la subas al repositorio)", file=sys.stderr)
    return sal


def hash_remitente(remitente: str, sal: str) -> str:
    normalizado = re.sub(r"\s+", "", remitente).lower()
    return hashlib.sha256((sal + normalizado).encode("utf-8")).hexdigest()[:12]


def _es_linea_firma(linea: str) -> bool:
    """Línea corta tipo firma: 'Elizabeth Belaunde', 'LUIS TOLEDO'."""
    if any(c.isdigit() for c in linea):
        return False
    palabras = re.findall(r"[^\W\d_]+", linea)
    if not 2 <= len(palabras) <= 5:
        return False
    if not all(p[0].isupper() for p in palabras):
        return False
    return not any(p.lower() in VOCAB_NO_NOMBRE for p in palabras)


def anonimizar(texto: str, nombres_conocidos: list[str]) -> str:
    """Reemplaza datos personales por marcadores: <TEL>, <EMAIL>, <URL>, <MENCION>,
    <CONTACTO> (línea de contacto completa) y <AGENTE> (nombres)."""
    texto = RE_EMAIL.sub("<EMAIL>", texto)
    texto = RE_URL.sub("<URL>", texto)
    texto = RE_MENCION.sub("<MENCION>", texto)
    for nombre in nombres_conocidos:
        texto = re.sub(re.escape(nombre), "<AGENTE>", texto, flags=re.IGNORECASE)

    lineas = texto.split("\n")
    no_vacias = [i for i, l in enumerate(lineas) if l.strip()]
    ultimas = set(no_vacias[-3:]) if len(no_vacias) >= 3 else set()

    resultado: list[str] = []
    for i, linea in enumerate(lineas):
        tiene_tel = bool(RE_TELEFONO.search(linea))
        tiene_contacto = bool(RE_LINEA_CONTACTO.search(linea)) or "<MENCION>" in linea
        if (tiene_tel or tiene_contacto) and not RE_LINEA_DOMINIO.search(linea):
            linea = "<CONTACTO>"
        else:
            linea = RE_TELEFONO.sub("<TEL>", linea)
            # "Ppto Bs 4.000 <TEL> Nombre Apellido Remax X": lo que sigue al teléfono
            # es la firma si no trae información del requerimiento.
            if "<TEL>" in linea:
                antes, _, despues = linea.partition("<TEL>")
                if not RE_LINEA_DOMINIO.search(despues):
                    linea = (antes.rstrip() + " <CONTACTO>").strip()
            if i in ultimas and _es_linea_firma(linea):
                linea = "<AGENTE>"
        # Evita repetir <CONTACTO> en líneas consecutivas.
        if linea == "<CONTACTO>" and resultado and resultado[-1] == "<CONTACTO>":
            continue
        resultado.append(linea)
    return "\n".join(resultado)


# ---------------------------------------------------------------------------
# Parseo
# ---------------------------------------------------------------------------
def detectar_ciudad(titulo: str | None, ruta: Path) -> str:
    fuente = (titulo or ruta.stem).lower()
    if "santa cruz" in fuente or "scz" in fuente:
        return "santa_cruz"
    if "sucre" in fuente:
        return "sucre"
    return re.sub(r"\W+", "_", fuente).strip("_")


def parsear_archivo(ruta: Path) -> tuple[list[Mensaje], dict[str, int]]:
    """Lee un .md exportado y devuelve los mensajes de usuarios (sin los de sistema)."""
    mensajes: list[Mensaje] = []
    stats = {"sistema": 0, "usuario": 0, "sin_fecha": 0}
    fecha_actual: date | None = None
    titulo: str | None = None
    actual: Mensaje | None = None
    ciudad = ""

    with ruta.open(encoding="utf-8") as f:
        for n_linea, cruda in enumerate(f, start=1):
            linea = cruda.rstrip("\r\n")

            if titulo is None and (m := RE_TITULO_CHAT.match(linea)):
                titulo = m.group(1)
                ciudad = detectar_ciudad(titulo, ruta)
                continue
            if m := RE_FECHA.match(linea):
                dia, mes, anio = m.groups()
                if mes.lower() not in MESES:
                    raise ValueError(f"{ruta}:{n_linea}: mes desconocido '{mes}'")
                fecha_actual = date(int(anio), MESES[mes.lower()], int(dia))
                actual = None
                continue
            if m := RE_INICIO.match(linea):
                hh, mm, resto = m.groups()
                actual = None
                if fecha_actual is None:
                    stats["sin_fecha"] += 1
                    continue
                if RE_SISTEMA.match(resto):
                    stats["sistema"] += 1
                    continue
                if mu := RE_USUARIO.match(resto):
                    remitente, primera = mu.groups()
                    actual = Mensaje(
                        ciudad=ciudad or detectar_ciudad(None, ruta),
                        fecha=fecha_actual,
                        hora=f"{int(hh):02d}:{mm}",
                        remitente=remitente.strip(),
                        lineas=[primera] if primera else [],
                    )
                    mensajes.append(actual)
                    stats["usuario"] += 1
                else:
                    stats["sistema"] += 1
                continue
            # Separador de días que agrega la exportación.
            if linea.strip() == "---":
                continue
            if actual is not None:
                actual.lineas.append(linea)

    return mensajes, stats


def separar_cita(lineas: list[str]) -> tuple[str, str]:
    """Separa la cita ('> _remitente: texto_') de la respuesta.

    La cita empieza con '> _' y termina en la primera línea que acaba en '_'.
    Devuelve (texto_citado, texto_propio).
    """
    # Saltar líneas vacías iniciales
    i = 0
    while i < len(lineas) and not lineas[i].strip():
        i += 1
    if i >= len(lineas) or not (m := RE_CITA_INICIO.match(lineas[i])):
        return "", "\n".join(lineas)

    citadas = [m.group(1)]
    j = i
    while not citadas[-1].rstrip().endswith("_") and j + 1 < len(lineas):
        j += 1
        citadas.append(lineas[j])
    citadas[-1] = citadas[-1].rstrip().removesuffix("_")
    citado = "\n".join(citadas)
    # Quitar "remitente: " del comienzo de la cita
    citado = re.sub(r"^[^:\n]{1,60}:\s*", "", citado, count=1)
    return citado, "\n".join(lineas[j + 1 :])


def limpiar_espacios(texto: str) -> str:
    texto = "\n".join(l.rstrip() for l in texto.split("\n"))
    texto = re.sub(r"\n{3,}", "\n\n", texto)
    return texto.strip()


def a_filas(mensajes: list[Mensaje], sal: str) -> list[dict]:
    # Nombres visibles (no números) de remitentes: se borran también si aparecen en el texto.
    nombres = sorted(
        {m.remitente for m in mensajes if not RE_ES_TELEFONO.match(m.remitente)},
        key=len,
        reverse=True,
    )
    filas = []
    contador: dict[str, int] = {}
    for m in mensajes:
        citado, propio = separar_cita(m.lineas)
        etiquetas = {e.lower() for e in RE_ETIQUETAS.findall(propio)}
        propio = RE_ETIQUETAS.sub("", propio)

        contador[m.ciudad] = contador.get(m.ciudad, 0) + 1
        filas.append(
            {
                "msg_id": f"{m.ciudad}_{contador[m.ciudad]:05d}",
                "ciudad": m.ciudad,
                "fecha": m.fecha.isoformat(),
                "hora": m.hora,
                "timestamp": datetime.combine(
                    m.fecha, datetime.strptime(m.hora, "%H:%M").time()
                ).isoformat(),
                "remitente_hash": hash_remitente(m.remitente, sal),
                "texto": limpiar_espacios(anonimizar(propio, nombres)),
                "texto_citado": limpiar_espacios(anonimizar(citado, nombres)),
                "es_respuesta": int(bool(citado)),
                "es_reenviado": int("reenviado" in etiquetas),
                "tiene_multimedia": int(bool(etiquetas - {"reenviado"})),
            }
        )
    return filas


COLUMNAS = [
    "msg_id", "ciudad", "fecha", "hora", "timestamp", "remitente_hash", "texto",
    "texto_citado", "es_respuesta", "es_reenviado", "tiene_multimedia",
]


def main(argv: list[str] | None = None) -> int:
    raiz = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--input", nargs="+", type=Path,
        help="Archivos .md exportados (por defecto: data/raw/*.md)",
    )
    parser.add_argument(
        "--output", type=Path, default=raiz / "data" / "processed" / "mensajes.csv",
    )
    parser.add_argument(
        "--salt-file", type=Path, default=raiz / "data" / "raw" / ".anon_salt",
        help="Archivo con la sal del hash (debe quedar fuera de git)",
    )
    args = parser.parse_args(argv)

    entradas = args.input or sorted((raiz / "data" / "raw").glob("*.md"))
    if not entradas:
        print("No se encontraron archivos .md de entrada", file=sys.stderr)
        return 1

    sal = cargar_sal(args.salt_file)
    todas: list[Mensaje] = []
    for ruta in entradas:
        mensajes, stats = parsear_archivo(ruta)
        todas.extend(mensajes)
        print(
            f"{ruta.name}: {stats['usuario']} mensajes de usuario, "
            f"{stats['sistema']} de sistema descartados"
            + (f", {stats['sin_fecha']} sin fecha" if stats["sin_fecha"] else "")
        )

    filas = [f for f in a_filas(todas, sal) if f["texto"] or f["texto_citado"]]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNAS)
        writer.writeheader()
        writer.writerows(filas)

    print(f"Total: {len(filas)} filas -> {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
