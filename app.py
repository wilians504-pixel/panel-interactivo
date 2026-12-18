import mimetypes
import os
import tempfile
import time
from datetime import datetime

import numpy as np
import pandas as pd
import streamlit as st

# ------------------------------------------------------------
# Configuración de la página
# ------------------------------------------------------------
st.set_page_config(page_title="Panel interactivo", layout="wide")
st.title("Panel interactivo")


def revisar_acceso():
    """Si en los secretos hay PANEL_PASSWORD, pide esa contraseña antes de mostrar el panel."""
    import hmac

    try:
        clave = str(st.secrets.get("PANEL_PASSWORD", ""))
    except Exception:
        clave = ""
    if not clave or st.session_state.get("acceso_ok"):
        return
    intento = st.text_input("🔒 Contraseña del panel", type="password")
    if intento:
                if hmac.compare_digest(intento.encode("utf-8"), clave.encode("utf-8")):
            st.session_state["acceso_ok"] = True
            st.rerun()
        st.error("Contraseña incorrecta.")
    st.stop()


revisar_acceso()

# Carpeta donde se guardan las imágenes y videos generados (junto a app.py)
CARPETA_SALIDA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "generados")

# ------------------------------------------------------------
# Instrucciones para la IA: qué debe sacar de cada video
# ------------------------------------------------------------
PROMPT_ANALISIS = """
Eres un guionista y editor experto en videos virales verticales (TikTok, Reels, Shorts),
sobre todo micronovelas y dramas cortos. Analiza el video completo (imagen y audio)
y responde en español, en Markdown, con estas secciones:

## 1. Resumen
2 o 3 líneas sobre de qué trata el video.

## 2. Gancho (primeros 3 segundos)
Qué pasa exactamente, qué se ve y se escucha, y por qué atrapa al espectador.

## 3. Estructura escena por escena
Una tabla con columnas: Tiempo | Qué pasa | Tipo de toma / cámara | Diálogo o texto en pantalla | Función (gancho, conflicto, giro, clímax, cierre).

## 4. Personajes
Cada personaje: rol en la historia, apariencia, vestuario y actitud.

## 5. Arco emocional y retención
Momentos donde sube la tensión, giros y qué hace que la gente siga viendo.

## 6. Recursos técnicos
Tipos de planos, ritmo de cortes, música y efectos de sonido, subtítulos, escenarios e iluminación.

## 7. Cierre
Cómo termina y por qué deja intriga o provoca comentarios.

## 8. Plantilla para replicar
La estructura convertida en una plantilla paso a paso (con duración aproximada por bloque),
con espacios en blanco tipo [PERSONAJE PRINCIPAL], [CONFLICTO], [GIRO] para llenarla con una historia propia.

## 9. Tres ideas originales
Tres ideas nuevas que usen la misma estructura pero con personajes y situaciones diferentes,
sin copiar la historia original.
"""


# ------------------------------------------------------------
# Funciones de apoyo
# ------------------------------------------------------------
def obtener_cliente(api_key):
    from google import genai

    return genai.Client(api_key=api_key)


@st.cache_data(show_spinner=False, ttl=3600)
def listar_modelos(api_key):
    """Clasifica los modelos de tu clave en: análisis, imagen y video."""
    cliente = obtener_cliente(api_key)
    analisis, imagen, video = set(), set(), set()
    for modelo in cliente.models.list():
        nombre = (modelo.name or "").replace("models/", "")
        acciones = modelo.supported_actions or []
        n = nombre.lower()
        if n.startswith("veo"):
            video.add(nombre)
        elif n.startswith("imagen") or "image" in n or "nano-banana" in n:
            imagen.add(nombre)
        elif "gemini" in n and "generateContent" in acciones:
            if not any(x in n for x in ("tts", "embedding", "live", "audio")):
                analisis.add(nombre)
    orden = lambda n: ("flash" not in n, n)  # primero los "flash"
    return {
        "analisis": sorted(analisis, key=orden),
        "imagen": sorted(imagen, key=orden),
        "video": sorted(video, key=lambda n: ("fast" not in n, n), reverse=False),
    }


def explicar_error(e):
    """Convierte los errores más comunes de la API en un mensaje claro."""
    texto = str(e)
    t = texto.lower()
    if "429" in t or "resource_exhausted" in t or "quota" in t:
        return ("Se acabó tu cuota de uso. En el plan gratis hay límite por minuto y por día; "
                "espera un rato. Si el modelo no tiene plan gratis, necesitas activar la facturación "
                "en Google AI Studio (Set up billing).")
    if "billing" in t or "paid" in t or "permission_denied" in t or "403" in t:
        return ("Este modelo necesita la facturación activada en tu clave (plan de pago). "
                "Actívala en Google AI Studio → API keys → Set up billing.")
    if "not found" in t or "404" in t:
        return "Ese modelo no está disponible para tu clave. Elige otro en la barra izquierda."
    return f"Algo falló: {texto}"


def guardar_archivo(datos, extension):
    """Guarda lo generado en la carpeta 'generados' y devuelve la ruta."""
    try:
        os.makedirs(CARPETA_SALIDA, exist_ok=True)
        nombre = datetime.now().strftime("%Y-%m-%d_%H-%M-%S") + extension
        ruta = os.path.join(CARPETA_SALIDA, nombre)
        with open(ruta, "wb") as f:
            f.write(datos)
        return ruta
    except OSError:
        return "(no se pudo guardar aquí; usa el botón Descargar)"


def descargar_video(url, carpeta):
    """Descarga el video del link (TikTok, YouTube, Facebook, Instagram...)."""
    import yt_dlp

    opciones = {
        "format": "best[ext=mp4]/best",  # un solo archivo, no necesita ffmpeg
        "outtmpl": os.path.join(carpeta, "video.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
    }
    with yt_dlp.YoutubeDL(opciones) as ydl:
        info = ydl.extract_info(url, download=True)
        return ydl.prepare_filename(info)


def analizar_video(ruta_video, api_key, modelo):
    """Sube el video a Gemini, espera a que lo procese y pide el análisis."""
    cliente = obtener_cliente(api_key)
    tipo = mimetypes.guess_type(ruta_video)[0] or "video/mp4"
    archivo = cliente.files.upload(file=ruta_video, config={"mime_type": tipo})

    try:
        while archivo.state == "PROCESSING":
            time.sleep(3)
            archivo = cliente.files.get(name=archivo.name)
        if archivo.state == "FAILED":
            raise RuntimeError("Gemini no pudo procesar el video.")

        respuesta = cliente.models.generate_content(
            model=modelo,
            contents=[archivo, PROMPT_ANALISIS],
        )
        return respuesta.text
    finally:
        try:
            cliente.files.delete(name=archivo.name)
        except Exception:
            pass


def generar_imagen(api_key, modelo, prompt, formato, referencias):
    """Genera una imagen. 'referencias' = lista de (bytes, mime) de fotos de referencia."""
    from google.genai import types

    cliente = obtener_cliente(api_key)

    # Modelos Imagen (solo texto -> imagen)
    if modelo.lower().startswith("imagen"):
        resp = cliente.models.generate_images(
            model=modelo,
            prompt=prompt,
            config=types.GenerateImagesConfig(number_of_images=1, aspect_ratio=formato),
        )
        if not resp.generated_images:
            raise RuntimeError("El modelo no devolvió imagen (puede que el prompt se haya bloqueado).")
        return resp.generated_images[0].image.image_bytes

    # Modelos Gemini de imagen ("nano banana"): aceptan fotos de referencia
    contenido = [types.Part.from_bytes(data=d, mime_type=m) for d, m in referencias]
    contenido.append(prompt)
    resp = cliente.models.generate_content(
        model=modelo,
        contents=contenido,
        config=types.GenerateContentConfig(
            response_modalities=["TEXT", "IMAGE"],
            image_config=types.ImageConfig(aspect_ratio=formato),
        ),
    )
    for candidato in resp.candidates or []:
        for parte in (candidato.content.parts if candidato.content else []) or []:
            if parte.inline_data and parte.inline_data.data:
                return parte.inline_data.data
    raise RuntimeError("El modelo no devolvió imagen. Prueba describiéndola con más detalle.")


def generar_video(api_key, modelo, prompt, formato, imagen_inicial=None):
    """Genera un video con Veo. 'imagen_inicial' = (bytes, mime) para usarla como primer frame."""
    from google.genai import types

    cliente = obtener_cliente(api_key)
    imagen = None
    if imagen_inicial:
        imagen = types.Image(image_bytes=imagen_inicial[0], mime_type=imagen_inicial[1])

    operacion = cliente.models.generate_videos(
        model=modelo,
        prompt=prompt,
        image=imagen,
        config=types.GenerateVideosConfig(aspect_ratio=formato, number_of_videos=1),
    )
    while not operacion.done:
        time.sleep(10)
        operacion = cliente.operations.get(operacion)

    if operacion.error:
        raise RuntimeError(str(operacion.error))
    videos = operacion.response.generated_videos if operacion.response else None
    if not videos:
        raise RuntimeError("El modelo no devolvió video (puede que el prompt se haya bloqueado).")

    datos = cliente.files.download(file=videos[0].video)
    return datos or videos[0].video.video_bytes


def elegir_modelo(etiqueta, opciones, clave, ayuda=None):
    """Lista de modelos; si la lista viene vacía, deja escribir el nombre a mano."""
    if opciones:
        return st.selectbox(etiqueta, opciones, key=clave, help=ayuda)
    return st.text_input(etiqueta, key=clave, help="Escribe el nombre del modelo.")


# ------------------------------------------------------------
# Barra lateral: configuración
# ------------------------------------------------------------
with st.sidebar:
    st.header("Configuración")

    clave_guardada = ""
    try:
        clave_guardada = st.secrets.get("GEMINI_API_KEY", "")
    except Exception:
        pass

    api_key = st.text_input(
        "Clave de Gemini (API key)",
        value=clave_guardada,
        type="password",
        help="Créala gratis en https://aistudio.google.com/apikey",
    )

    modelo_analisis = modelo_imagen = modelo_video = None
    if api_key:
        try:
            modelos = listar_modelos(api_key)
            modelo_analisis = elegir_modelo("Modelo para analizar", modelos["analisis"], "m_analisis",
                                            "Recomendado: gemini-2.5-flash")
            modelo_imagen = elegir_modelo("Modelo para imágenes", modelos["imagen"], "m_imagen",
                                          "Los 'nano-banana' / 'image' aceptan fotos de referencia")
            modelo_video = elegir_modelo("Modelo para videos", modelos["video"], "m_video",
                                         "Modelos Veo. Necesitan facturación activada.")
        except Exception as e:
            st.error(explicar_error(e))
    else:
        st.info("Pega tu clave de Gemini para usar las herramientas de IA.")

    st.caption(f"Lo que generes se guarda en: {CARPETA_SALIDA}")


def falta_clave(modelo):
    if not api_key or not modelo:
        st.error("Primero pega tu clave de Gemini y elige un modelo en la barra de la izquierda.")
        return True
    return False


# ------------------------------------------------------------
# Pestañas del panel
# ------------------------------------------------------------
tab_video, tab_img, tab_gen_video, tab_grafico = st.tabs(
    ["🎬 Analizar video", "🖼️ Generar imagen", "🎥 Generar video", "📊 Gráfico"]
)

# ---------- Pestaña: Analizar video ----------
with tab_video:
    st.subheader("Analiza un video y saca su estructura")

    link = st.text_input(
        "Pega el link del video",
        placeholder="https://www.tiktok.com/@usuario/video/...",
    )
    archivo_subido = st.file_uploader(
        "...o sube el video desde tu computadora",
        type=["mp4", "mov", "webm", "mkv", "avi"],
    )

    col1, col2 = st.columns(2)
    analizar = col1.button("🔍 Analizar video", type="primary", use_container_width=True)
    limpiar = col2.button("🧹 Limpiar", use_container_width=True)

    if limpiar:
        st.session_state.pop("analisis", None)
        st.rerun()

    if analizar and not falta_clave(modelo_analisis):
        if not link and archivo_subido is None:
            st.error("Pega un link o sube un video.")
        else:
            with tempfile.TemporaryDirectory() as carpeta:
                try:
                    if archivo_subido is not None:
                        ruta = os.path.join(carpeta, archivo_subido.name)
                        with open(ruta, "wb") as f:
                            f.write(archivo_subido.getbuffer())
                    else:
                        with st.spinner("Descargando el video..."):
                            ruta = descargar_video(link.strip(), carpeta)

                    st.video(ruta)

                    with st.spinner("Analizando el video con IA (puede tardar 1-2 minutos)..."):
                        st.session_state["analisis"] = analizar_video(ruta, api_key, modelo_analisis)

                except Exception as e:
                    st.error(explicar_error(e))
                    st.info(
                        "Si el link no se pudo descargar, actualiza el descargador con "
                        "`pip install -U yt-dlp`, o descarga el video y súbelo con el botón de arriba."
                    )

    if st.session_state.get("analisis"):
        st.divider()
        st.markdown(st.session_state["analisis"])
        st.download_button(
            "⬇️ Descargar análisis (.md)",
            data=st.session_state["analisis"],
            file_name="analisis_video.md",
            mime="text/markdown",
        )

# ---------- Pestaña: Generar imagen ----------
with tab_img:
    st.subheader("Genera una imagen a partir de un prompt")

    prompt_img = st.text_area(
        "Describe la imagen (mejor en inglés)",
        height=150,
        placeholder="Full body shot of a humble Mexican grandmother in a poor neighborhood house...",
    )
    c1, c2 = st.columns(2)
    formato_img = c1.selectbox("Formato", ["9:16", "16:9", "1:1", "4:3", "3:4"], key="formato_img")
    fotos_ref = c2.file_uploader(
        "Fotos de referencia (opcional, para mantener personajes)",
        type=["png", "jpg", "jpeg", "webp"],
        accept_multiple_files=True,
    )

    if st.button("🖼️ Generar imagen", type="primary") and not falta_clave(modelo_imagen):
        if not prompt_img.strip():
            st.error("Escribe qué imagen quieres.")
        else:
            referencias = [(f.getvalue(), f.type or "image/png") for f in (fotos_ref or [])]
            try:
                with st.spinner("Generando imagen..."):
                    datos = generar_imagen(api_key, modelo_imagen, prompt_img, formato_img, referencias)
                st.session_state["ultima_imagen"] = datos
                st.session_state["ruta_imagen"] = guardar_archivo(datos, ".png")
            except Exception as e:
                st.error(explicar_error(e))

    if st.session_state.get("ultima_imagen"):
        st.image(st.session_state["ultima_imagen"], width=360)
        st.caption(f"Guardada en: {st.session_state.get('ruta_imagen', '')}")
        st.download_button(
            "⬇️ Descargar imagen",
            data=st.session_state["ultima_imagen"],
            file_name="imagen_generada.png",
            mime="image/png",
        )

# ---------- Pestaña: Generar video ----------
with tab_gen_video:
    st.subheader("Genera un video a partir de un prompt")
    st.caption("Los modelos de video (Veo) solo funcionan con la facturación activada en tu clave.")

    prompt_vid = st.text_area(
        "Describe el video: acción, cámara, diálogo y sonido (mejor en inglés)",
        height=170,
        placeholder="Fictional scene, all characters are not real. Slow push-in, full body shot...",
    )
    c1, c2 = st.columns(2)
    formato_vid = c1.selectbox("Formato", ["9:16", "16:9"], key="formato_vid")

    opciones_inicio = ["Sin imagen (solo texto)", "Subir una imagen"]
    if st.session_state.get("ultima_imagen"):
        opciones_inicio.append("Usar la última imagen generada")
    inicio = c2.radio("Primer frame del video", opciones_inicio)

    imagen_inicial = None
    if inicio == "Subir una imagen":
        foto = st.file_uploader("Imagen para el primer frame", type=["png", "jpg", "jpeg", "webp"])
        if foto:
            imagen_inicial = (foto.getvalue(), foto.type or "image/png")
            st.image(foto, width=200)
    elif inicio == "Usar la última imagen generada":
        imagen_inicial = (st.session_state["ultima_imagen"], "image/png")
        st.image(st.session_state["ultima_imagen"], width=200)

    if st.button("🎥 Generar video", type="primary") and not falta_clave(modelo_video):
        if not prompt_vid.strip():
            st.error("Escribe qué video quieres.")
        else:
            try:
                with st.spinner("Generando video (suele tardar entre 1 y 5 minutos)..."):
                    datos = generar_video(api_key, modelo_video, prompt_vid, formato_vid, imagen_inicial)
                st.session_state["ultimo_video"] = datos
                st.session_state["ruta_video"] = guardar_archivo(datos, ".mp4")
            except Exception as e:
                st.error(explicar_error(e))

    if st.session_state.get("ultimo_video"):
        st.video(st.session_state["ultimo_video"])
        st.caption(f"Guardado en: {st.session_state.get('ruta_video', '')}")
        st.download_button(
            "⬇️ Descargar video",
            data=st.session_state["ultimo_video"],
            file_name="video_generado.mp4",
            mime="video/mp4",
        )

# ---------- Pestaña: Gráfico ----------
with tab_grafico:
    st.subheader("Evolución diaria")
    fechas = pd.date_range(start="2026-01-01", periods=30, freq="D")
    datos_graf = pd.DataFrame(
        {
            "Ventas": np.random.randint(100, 500, size=30),
            "Visitas": np.random.randint(200, 800, size=30),
        },
        index=fechas,
    )
    st.line_chart(datos_graf)
