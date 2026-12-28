import os
import math
import json
import time
import requests
import datetime
import pandas as pd
import streamlit as st

st.set_page_config(
    page_title="YZ Quant NBA — Platform (+EV v3.0)",
    page_icon="🤖",
    layout="wide",
    initial_sidebar_state="expanded"
)

st.markdown("""
    <style>
    .main { background-color: #0E1117; }
    h1, h2, h3 { color: #F1C40F !important; font-family: 'Helvetica Neue', sans-serif; }
    .stMetric { background-color: #1E222D; padding: 15px; border-radius: 10px; border: 1px solid #2E3440; }
    </style>
""", unsafe_allow_html=True)

PROB_MAX_CAP = 0.92      # Techo anti-sobreconfianza calibrado
CUOTA_MIN_REGLA = 1.16   # Piso duro: < @1.16 con EV negativo histórico
MINUTOS_MIN_REGLA = 28.0 # Piso duro: < 28 min tiene alto riesgo de rotación

# Pisos mínimos de sobredispersión (var/mean) empíricos para evitar caer prematuramente a Poisson
FANO_MIN_3PT = 1.25
FANO_MIN_REB = 1.25
FANO_MIN_AST = 1.00


def calcular_negbin_over(promedio: float, std: float, linea: float, fano_min: float = 1.0) -> float:
    """
    Calcula P(X > linea) usando Binomial Negativa con piso de dispersión (var/mean >= fano_min).
    Solo cae a Poisson si la varianza ajustada no supera la media * 1.05.
    """
    mu = max(float(promedio), 0.1)
    var = max(float(std) ** 2, mu * fano_min, mu)
    k_max = math.floor(linea)

    if var <= mu * 1.05:
        prob_acumulada = 0.0
        for i in range(k_max + 1):
            prob_acumulada += (math.pow(mu, i) * math.exp(-mu)) / math.factorial(i)
        return max(0.0, min(PROB_MAX_CAP, 1.0 - prob_acumulada))

    r = (mu * mu) / (var - mu)
    p = r / (r + mu)
    prob_acumulada = 0.0
    for k in range(k_max + 1):
        log_pmf = (
            math.lgamma(k + r)
            - math.lgamma(k + 1)
            - math.lgamma(r)
            + r * math.log(p)
            + k * math.log(1.0 - p)
        )
        prob_acumulada += math.exp(log_pmf)
    return max(0.0, min(PROB_MAX_CAP, 1.0 - prob_acumulada))


def calcular_normal_over(promedio: float, std: float, linea: float) -> float:
    std_safe = max(float(std), 2.5)
    z = (linea - promedio) / (std_safe * math.sqrt(2.0))
    prob_acumulada = 0.5 * (1.0 + math.erf(z))
    return max(0.0, min(PROB_MAX_CAP, 1.0 - prob_acumulada))


@st.cache_data(ttl=300, show_spinner=False)
def obtener_ultima_actualizacion_github():
    try:
        if os.path.exists("datos_nba_hoy.json"):
            mtime = os.path.getmtime("datos_nba_hoy.json")
            dt_utc = datetime.datetime.fromtimestamp(mtime, tz=datetime.timezone.utc)
            dt_cot = dt_utc.astimezone(datetime.timezone(datetime.timedelta(hours=-5)))
            return dt_cot.strftime("%Y-%m-%d"), dt_cot.strftime("%Y-%m-%d %I:%M %p COT")
    except Exception:
        pass

    url_commits = "[https://api.github.com/repos/yamidbadran0528-cpu/yz-quant-nba/commits?path=datos_nba_hoy.json&page=1&per_page=1](https://api.github.com/repos/yamidbadran0528-cpu/yz-quant-nba/commits?path=datos_nba_hoy.json&page=1&per_page=1)"
    try:
        r = requests.get(url_commits, timeout=4)
        if r.status_code == 200 and r.json():
            fecha_iso = r.json()[0]["commit"]["committer"]["date"]
            dt_utc = datetime.datetime.fromisoformat(fecha_iso.replace("Z", "+00:00"))
            dt_cot = dt_utc.astimezone(datetime.timezone(datetime.timedelta(hours=-5)))
            return dt_cot.strftime("%Y-%m-%d"), dt_cot.strftime("%Y-%m-%d %I:%M %p COT")
    except Exception:
        pass

    return None, "Desconocida"


@st.cache_data(ttl=300, show_spinner=False)
def cargar_datos_automatizados():
    # Prioriza CDN Raw (sin límite de 60 req/h) -> local -> GitHub API como respaldo
    try:
        ts = int(time.time())
        url_raw = f"[https://raw.githubusercontent.com/yamidbadran0528-cpu/yz-quant-nba/main/datos_nba_hoy.json?t=](https://raw.githubusercontent.com/yamidbadran0528-cpu/yz-quant-nba/main/datos_nba_hoy.json?t=){ts}"
        res = requests.get(url_raw, headers={"Cache-Control": "no-cache"}, timeout=6)
        if res.status_code == 200:
            datos = res.json()
            if isinstance(datos, list) and len(datos) > 0:
                return pd.DataFrame(datos), "🟢 Sincronizado desde GitHub Raw"
    except Exception:
        pass

    try:
        with open("datos_nba_hoy.json", "r", encoding="utf-8") as f:
            datos = json.load(f)
            if isinstance(datos, list) and len(datos) > 0:
                return pd.DataFrame(datos), "🟢 Sincronizado desde repositorio local"
    except Exception:
        pass

    url_api = "[https://api.github.com/repos/yamidbadran0528-cpu/yz-quant-nba/contents/datos_nba_hoy.json?ref=main](https://api.github.com/repos/yamidbadran0528-cpu/yz-quant-nba/contents/datos_nba_hoy.json?ref=main)"
    headers_api = {
        "Accept": "application/vnd.github.raw+json",
        "Cache-Control": "no-cache"
    }
    try:
        res = requests.get(url_api, headers=headers_api, timeout=5)
        if res.status_code == 200:
            datos = res.json()
            if isinstance(datos, list) and len(datos) > 0:
                return pd.DataFrame(datos), "🟡 Sincronizado desde respaldo GitHub API"
    except Exception:
        pass

    return pd.DataFrame(), "⚠️ Esperando sincronización del Workflow"


# --- BARRA LATERAL ---
st.sidebar.header("🎛️ Panel de Control (v3.0)")

if st.sidebar.button("🔄 Recargar Datos de Hoy", use_container_width=True):
    st.cache_data.clear()
    st.rerun()

linea_evaluada_pts = st.sidebar.selectbox(
    "Línea Puntos (Pisos Rushbet 2 en 2)",
    [15.5, 17.5, 19.5, 21.5, 23.5, 25.5],
    index=2,
    format_func=lambda x: f">{x} PTS ({int(x + 0.5)}+)"
)

linea_evaluada_pra = st.sidebar.selectbox(
    "Línea PRA (Pisos Rushbet 5 en 5)",
    [24.5, 29.5, 34.5, 39.5],
    index=2,
    format_func=lambda x: f">{x} PRA ({int(x + 0.5)}+)"
)

linea_evaluada_reb = st.sidebar.selectbox(
    "Línea Rebotes (Pisos Rushbet 2 en 2)",
    [5.5, 7.5, 9.5, 11.5],
    index=1,
    format_func=lambda x: f">{x} REB ({int(x + 0.5)}+)"
)

linea_evaluada_ast = st.sidebar.selectbox(
    "Línea Asistencias (Pisos Rushbet 2 en 2)",
    [3.5, 5.5, 7.5, 9.5],
    index=1,
    format_func=lambda x: f">{x} AST ({int(x + 0.5)}+)"
)

min_minutos = st.sidebar.slider("Minutos Mínimos Promedio (Regla >=28)", 15, 36, 28)
solo_alta_estabilidad = st.sidebar.checkbox("Mostrar solo estabilidad ⭐ ALTA", False)
ocultar_gtd = st.sidebar.checkbox("Ocultar jugadores en duda (🟡 GTD)", True)
ocultar_blowouts = st.sidebar.checkbox("Ocultar partidos con riesgo de paliza (⚠️)", False)
ocultar_b2b = st.sidebar.checkbox("Ocultar equipos en B2B", False)
filtro_volumen_3pt = st.sidebar.checkbox("Filtrar tiradores con al menos 5.5 intentos (3PA)", False)

# --- CABECERA PRINCIPAL ---
st.title("🤖 YZ Quant NBA — Platform (+EV v3.0)")

now_utc = datetime.datetime.now(datetime.timezone.utc)
now_cot = now_utc.astimezone(datetime.timezone(datetime.timedelta(hours=-5)))
fecha_hoy_str = now_cot.strftime('%Y-%m-%d')

df_raw, estado_conexion = cargar_datos_automatizados()
fecha_commit_dia, fecha_commit_full = obtener_ultima_actualizacion_github()

fecha_json = None
version_json = "v2.0"
if not df_raw.empty:
    if 'Fecha_Actualizacion' in df_raw.columns:
        fecha_json = str(df_raw['Fecha_Actualizacion'].iloc[0])
    if 'Version_Modelo' in df_raw.columns:
        version_json = str(df_raw['Version_Modelo'].iloc[0])

fecha_archivo = fecha_json if fecha_json else (fecha_commit_dia if fecha_commit_dia else fecha_hoy_str)

st.caption(
    f"{estado_conexion} | Modelo: {version_json} | Datos: {fecha_archivo} | "
    f"Sync: {fecha_commit_full} | Hoy: {fecha_hoy_str} | Techo Prob: 92.0%"
)

if fecha_archivo != fecha_hoy_str:
    st.warning(
        f"⚠️ Atención: Los datos cargados corresponden al **{fecha_archivo}** "
        f"(el Workflow automático de hoy **{fecha_hoy_str}** aún no ha corrido o sigue en cola en GitHub Actions)."
    )

if df_raw.empty:
    st.warning("⚠️ El Workflow de GitHub Actions está extrayendo la cartelera oficial de hoy. Ejecuta 'Run workflow' en Actions.")
    st.stop()

st.sidebar.markdown("---")
st.sidebar.header("🚑 Reporte de Bajas de Última Hora")
bajas_confirmadas = st.sidebar.multiselect(
    "Selecciona bajas adicionales (OUT):",
    options=df_raw['Jugador'].tolist() if 'Jugador' in df_raw.columns else []
)

equipos_con_baja_manual = set()
equipos_baja_reb_manual = set()
equipos_baja_ast_manual = set()

for b in bajas_confirmadas:
    fila_b = df_raw[df_raw['Jugador'] == b]
    if not fila_b.empty:
        eq_b = fila_b['Equipo'].values[0]
        equipos_con_baja_manual.add(eq_b)
        reb_ref = float(fila_b['REB Raw'].values[0]) if 'REB Raw' in fila_b.columns else float(fila_b.get('REB Base', pd.Series([0.0])).values[0])
        ast_ref = float(fila_b['AST Raw'].values[0]) if 'AST Raw' in fila_b.columns else float(fila_b.get('AST Base', pd.Series([0.0])).values[0])
        if reb_ref >= 6.5:
            equipos_baja_reb_manual.add(eq_b)
        if ast_ref >= 5.0:
            equipos_baja_ast_manual.add(eq_b)

procesados = []
for _, fila in df_raw.iterrows():
    j_nombre = fila['Jugador']
    if j_nombre in bajas_confirmadas:
        continue

    estado_espn_raw = str(fila.get('Estado ESPN', 'ACTIVO')).upper()
    estado_espn_label = "🟡 GTD (En Duda)" if estado_espn_raw == "GTD" else "🟢 ACTIVO"

    usage_auto_raw = str(fila.get('Usage Auto', '🟢 NORMAL'))
    ya_tiene_boost_auto = "USAGE" in usage_auto_raw

    boost_pts_pct = float(fila.get('Boost_PTS_Pct', 4.5 if ya_tiene_boost_auto else 0.0))
    boost_3pt_pct = float(fila.get('Boost_3PT_Pct', 3.0 if ya_tiene_boost_auto else 0.0))
    boost_reb_pct = float(fila.get('Boost_REB_Pct', 0.0))
    boost_ast_pct = float(fila.get('Boost_AST_Pct', 0.0))

    reb_base_val = float(fila.get('REB Base', 0.0))
    ast_base_val = float(fila.get('AST Base', 0.0))
    reb_raw_val = float(fila.get('REB Raw', reb_base_val))
    ast_raw_val = float(fila.get('AST Raw', ast_base_val))

    f_usage_pts = 1.00
    f_usage_3pt = 1.00
    f_usage_reb = 1.00
    f_usage_ast = 1.00
    eq_act = fila['Equipo']
    etiquetas_manual = []

    if not ya_tiene_boost_auto and eq_act in equipos_con_baja_manual and eq_act != "NBA Team":
        f_usage_pts = 1.045
        f_usage_3pt = 1.030
        boost_pts_pct = 4.5
        boost_3pt_pct = 3.0
        etiquetas_manual.append("+4.5% PTS/PRA")

    # Permite boost manual de REB/AST si no venía activo automáticamente por ese rol
    if eq_act in equipos_baja_reb_manual and boost_reb_pct == 0.0 and reb_raw_val >= 5.0:
        f_usage_reb = 1.040
        boost_reb_pct = 4.0
        etiquetas_manual.append("+4% REB")
    if eq_act in equipos_baja_ast_manual and boost_ast_pct == 0.0 and ast_raw_val >= 3.5:
        f_usage_ast = 1.040
        boost_ast_pct = 4.0
        etiquetas_manual.append("+4% AST")

    if etiquetas_manual and ya_tiene_boost_auto:
        descanso_str = f"{usage_auto_raw} + Manual ({', '.join(etiquetas_manual)})"
    elif etiquetas_manual:
        descanso_str = f"🚀 USAGE MANUAL ({', '.join(etiquetas_manual)})"
    else:
        descanso_str = usage_auto_raw if ya_tiene_boost_auto else "🟢 NORMAL"

    pts_proj = float(fila['PTS Base']) * f_usage_pts
    triples_proj = float(fila['3PT Base']) * f_usage_3pt
    pra_proj = float(fila['PRA Base']) * f_usage_pts
    reb_proj = reb_base_val * f_usage_reb
    ast_proj = ast_base_val * f_usage_ast

    std_pts = float(fila['Varianza (std)'])
    std_pra = float(fila.get('Varianza PRA (std)', round(std_pts * 1.30, 2)))
    std_reb = float(fila.get('Varianza REB (std)', 2.5))
    std_ast = float(fila.get('Varianza AST (std)', 2.3))
    std_3pt = float(fila.get('Varianza 3PT (std)', 1.45))

    prob_pts = calcular_normal_over(pts_proj, std_pts, linea_evaluada_pts)
    prob_3pt = calcular_negbin_over(triples_proj, std_3pt, 1.5, fano_min=FANO_MIN_3PT)
    prob_pra = calcular_normal_over(pra_proj, std_pra, linea_evaluada_pra)
    prob_reb = calcular_negbin_over(reb_proj, std_reb, linea_evaluada_reb, fano_min=FANO_MIN_REB)
    prob_ast = calcular_negbin_over(ast_proj, std_ast, linea_evaluada_ast, fano_min=FANO_MIN_AST)

    colchon_pts = pts_proj - linea_evaluada_pts
    es_b2b_val = int(fila.get('Es_B2B', 0))
    dias_desc_val = fila.get('Dias_Descanso', -1)
    f_3pt_rival = float(fila.get('Factor 3PT Rival', fila.get('Factor Defensivo', 1.0)))

    procesados.append({
        'Jugador': j_nombre,
        'Equipo': eq_act,
        'Rival (Hoy)': fila.get('Rival', 'N/A'),
        'Contexto Vegas': fila.get('Contexto_Vegas', 'N/D'),
        'Estado ESPN': estado_espn_label,
        'Es B2B': es_b2b_val,
        'Dias Descanso': dias_desc_val if dias_desc_val != -1 else 'N/D',
        'Factor Defensivo': f"{float(fila.get('Factor Defensivo', 1.0)):.2f}x",
        'Factor 3PT Rival': f"{f_3pt_rival:.2f}x",
        'Minutos L10': fila['Minutos L10'],
        'PTS Proyectados': round(pts_proj, 1),
        f'Colchón PTS (>{linea_evaluada_pts})': round(colchon_pts, 1),
        'Estado Carga': descanso_str,
        'Boost PTS (%)': boost_pts_pct,
        'Boost 3PT (%)': boost_3pt_pct,
        'Boost REB (%)': boost_reb_pct,
        'Boost AST (%)': boost_ast_pct,
        'Estabilidad': fila['Estabilidad'],
        f'Prob >{linea_evaluada_pts} PTS (%)': round(prob_pts * 100, 1),
        'Triples Prom': round(triples_proj, 1),
        '3PA (Intentos)': fila['3PA (Intentos)'],
        '3P% Raw (%)': fila.get('3P% Raw', 'N/D'),
        '3P% Shrunk (%)': fila.get('3P% Shrunk', 'N/D'),
        'Prob >1.5 Triples (%)': round(prob_3pt * 100, 1),
        'PRA Promedios': round(pra_proj, 1),
        f'Prob >{linea_evaluada_pra} PRA (%)': round(prob_pra * 100, 1),
        'REB Prom': round(reb_proj, 1),
        f'Prob >{linea_evaluada_reb} REB (%)': round(prob_reb * 100, 1),
        'AST Prom': round(ast_proj, 1),
        f'Prob >{linea_evaluada_ast} AST (%)': round(prob_ast * 100, 1),
        'PTS Raw': fila.get('PTS Raw', 'N/D'),
        '3PT Raw': fila.get('3PT Raw', 'N/D'),
        '3PT Shrunk Raw': fila.get('3PT Shrunk Raw', 'N/D'),
        'REB Raw': fila.get('REB Raw', 'N/D'),
        'AST Raw': fila.get('AST Raw', 'N/D'),
        'Varianza (std)': std_pts,
        'Varianza PRA (std)': std_pra,
        'Varianza REB (std)': std_reb,
        'Varianza AST (std)': std_ast,
        'Varianza 3PT (std)': std_3pt,
    })

df_data = pd.DataFrame(procesados)

df_filtrado = df_data[df_data['Minutos L10'] >= min_minutos]
if solo_alta_estabilidad:
    df_filtrado = df_filtrado[df_filtrado['Estabilidad'] == "⭐ ALTA"]
if ocultar_gtd:
    df_filtrado = df_filtrado[df_filtrado['Estado ESPN'] == "🟢 ACTIVO"]
if ocultar_blowouts:
    df_filtrado = df_filtrado[~df_filtrado['Contexto Vegas'].str.contains("PALIZA", na=False)]
if ocultar_b2b:
    df_filtrado = df_filtrado[df_filtrado['Es B2B'] == 0]
if filtro_volumen_3pt:
    df_filtrado = df_filtrado[df_filtrado['3PA (Intentos)'] >= 5.5]

if df_filtrado.empty:
    st.warning("⚠️ Ningún jugador cumple los filtros actuales. Reduce el mínimo de minutos o ajusta filtros en la barra lateral.")
    st.stop()

col1, col2, col3 = st.columns(3)
col1.metric("Jugadores Filtrados", f"{len(df_filtrado)} / {len(df_data)}")
top_pick = df_filtrado.sort_values(by=f'Prob >{linea_evaluada_pts} PTS (%)', ascending=False).iloc[0]
col2.metric(f"Top Anotación (>{linea_evaluada_pts})", f"{top_pick['Jugador']}", f"{top_pick[f'Prob >{linea_evaluada_pts} PTS (%)']}% Prob (Calibrada)")
top_3pt = df_filtrado.sort_values(by='Prob >1.5 Triples (%)', ascending=False).iloc[0]
col3.metric("Top Triples (>1.5 3PT)", f"{top_3pt['Jugador']}", f"{top_3pt['Prob >1.5 Triples (%)']}% Prob (NegBin)")

st.markdown("---")

st.subheader("📊 Ranking de Valor Esperado Calibrado (+EV)")
criterio_orden = st.radio(
    "Ordenar por:",
    [
        f"Puntos (>{linea_evaluada_pts} PTS)",
        f"PRA (>{linea_evaluada_pra} PRA)",
        "Triples (>1.5 3PT)",
        f"Rebotes (>{linea_evaluada_reb} REB)",
        f"Asistencias (>{linea_evaluada_ast} AST)"
    ],
    horizontal=True
)

if criterio_orden == f"Puntos (>{linea_evaluada_pts} PTS)":
    df_mostrar = df_filtrado.sort_values(by=f'Prob >{linea_evaluada_pts} PTS (%)', ascending=False)
elif criterio_orden == f"PRA (>{linea_evaluada_pra} PRA)":
    df_mostrar = df_filtrado.sort_values(by=f'Prob >{linea_evaluada_pra} PRA (%)', ascending=False)
elif criterio_orden == "Triples (>1.5 3PT)":
    df_mostrar = df_filtrado.sort_values(by='Prob >1.5 Triples (%)', ascending=False)
elif criterio_orden == f"Rebotes (>{linea_evaluada_reb} REB)":
    df_mostrar = df_filtrado.sort_values(by=f'Prob >{linea_evaluada_reb} REB (%)', ascending=False)
else:
    df_mostrar = df_filtrado.sort_values(by=f'Prob >{linea_evaluada_ast} AST (%)', ascending=False)

st.dataframe(
    df_mostrar,
    column_config={
        f"Prob >{linea_evaluada_pts} PTS (%)": st.column_config.ProgressColumn(f"Prob >{linea_evaluada_pts} PTS", format="%.1f%%", min_value=0, max_value=100),
        f"Prob >{linea_evaluada_pra} PRA (%)": st.column_config.ProgressColumn(f"Prob >{linea_evaluada_pra} PRA", format="%.1f%%", min_value=0, max_value=100),
        "Prob >1.5 Triples (%)": st.column_config.ProgressColumn("Prob >1.5 Triples", format="%.1f%%", min_value=0, max_value=100),
        f"Prob >{linea_evaluada_reb} REB (%)": st.column_config.ProgressColumn(f"Prob >{linea_evaluada_reb} REB", format="%.1f%%", min_value=0, max_value=100),
        f"Prob >{linea_evaluada_ast} AST (%)": st.column_config.ProgressColumn(f"Prob >{linea_evaluada_ast} AST", format="%.1f%%", min_value=0, max_value=100),
    },
    use_container_width=True,
    hide_index=True
)

# --- SIMULADOR MANUAL INTERACTIVO CON REGLAS DURAS ---
st.markdown("---")
st.subheader("🧮 Simulador de Combinada Calibrada (+EV)")
st.caption("Por defecto arma combinada de 2 piernas (mayor tasa de acierto neto). Valida cuota >= @1.16, minutos, B2B, riesgo de paliza y correlación SGP.")

opciones_mercado = [
    f"Puntos (>{linea_evaluada_pts})",
    f"PRA (>{linea_evaluada_pra})",
    "Triples (>1.5)",
    f"Rebotes (>{linea_evaluada_reb})",
    f"Asistencias (>{linea_evaluada_ast})"
]


def obtener_prob_seleccion(df_ref, jugador, mercado):
    fila_j = df_ref[df_ref['Jugador'] == jugador].iloc[0]
    if mercado.startswith("Puntos"):
        return fila_j[f'Prob >{linea_evaluada_pts} PTS (%)'] / 100.0
    elif mercado.startswith("PRA"):
        return fila_j[f'Prob >{linea_evaluada_pra} PRA (%)'] / 100.0
    elif mercado.startswith("Triples"):
        return fila_j['Prob >1.5 Triples (%)'] / 100.0
    elif mercado.startswith("Rebotes"):
        return fila_j[f'Prob >{linea_evaluada_reb} REB (%)'] / 100.0
    else:
        return fila_j[f'Prob >{linea_evaluada_ast} AST (%)'] / 100.0


jugadores_lista = df_mostrar['Jugador'].tolist()

col_c1, col_c2, col_c3 = st.columns(3)
with col_c1:
    j1 = st.selectbox("Selección 1 (Jugador)", jugadores_lista, index=0)
    m1 = st.selectbox("Mercado 1", opciones_mercado, index=0)
    c1 = st.number_input(f"Cuota Rushbet ({j1[:12]})", min_value=1.01, value=1.40, step=0.01)
with col_c2:
    j2 = st.selectbox("Selección 2 (Jugador)", jugadores_lista, index=min(1, len(jugadores_lista) - 1))
    m2 = st.selectbox("Mercado 2", opciones_mercado, index=0)
    c2 = st.number_input(f"Cuota Rushbet ({j2[:12]})", min_value=1.01, value=1.43, step=0.01)
with col_c3:
    j3 = st.selectbox("Selección 3 (Opcional — 3+ partidos)", ["-- Ninguno --"] + jugadores_lista, index=0)
    m3 = st.selectbox("Mercado 3", opciones_mercado, index=0) if j3 != "-- Ninguno --" else ""
    c3 = st.number_input("Cuota Rushbet (Tercer Logro)", min_value=1.01, value=1.25, step=0.01) if j3 != "-- Ninguno --" else 1.0

p1 = obtener_prob_seleccion(df_mostrar, j1, m1)
p2 = obtener_prob_seleccion(df_mostrar, j2, m2)
p3 = obtener_prob_seleccion(df_mostrar, j3, m3) if j3 != "-- Ninguno --" else 1.0

cuota_total = c1 * c2 * c3
prob_real = p1 * p2 * p3
cuota_min_ev = (1.0 / prob_real) if prob_real > 0 else 99.0
ev_real_pct = (prob_real * cuota_total - 1.0) * 100.0

# Alertas automáticas de Guardrails
alertas = []
selecciones_activas = [(j1, c1), (j2, c2)] + ([(j3, c3)] if j3 != "-- Ninguno --" else [])
partidos_vistos = []
jugadores_vistos = set()

for jug_sel, cuota_sel in selecciones_activas:
    if jug_sel in jugadores_vistos:
        alertas.append(f"⚠️ **Jugador repetido ({jug_sel})**: revisa la correlación si combinas dos props del mismo jugador.")
    jugadores_vistos.add(jug_sel)

    row_sel = df_mostrar[df_mostrar['Jugador'] == jug_sel].iloc[0]
    if cuota_sel < CUOTA_MIN_REGLA:
        alertas.append(f"⚠️ **{jug_sel} (@{cuota_sel:.2f})**: cuota inferior a `@1.16` (históricamente EV negativo).")
    if float(row_sel['Minutos L10']) < MINUTOS_MIN_REGLA:
        alertas.append(f"⚠️ **{jug_sel} ({row_sel['Minutos L10']} min)**: por debajo del piso seguro de `28.0 min`.")
    if int(row_sel['Es B2B']) == 1:
        alertas.append(f"ℹ️ **{jug_sel} ({row_sel['Equipo']})**: juega en **Back-to-Back (B2B)** — valida minutos/descanso.")
    if "PALIZA" in str(row_sel['Contexto Vegas']):
        alertas.append(f"⚠️ **{jug_sel}**: partido con alerta de paliza (`{row_sel['Contexto Vegas']}`).")

    eq_a = str(row_sel['Equipo']).strip()
    eq_b = str(row_sel['Rival (Hoy)']).replace("@", "").replace("vs", "").strip()
    game_key = "-".join(sorted([eq_a, eq_b]))
    if game_key in partidos_vistos:
        alertas.append(f"⚠️ **Correlación SGP ({game_key})**: dos piernas en el mismo partido sufren recorte de multiplicador (~8-10%) en Rushbet.")
    partidos_vistos.append(game_key)

for al in alertas:
    st.warning(al)

col_res1, col_res2, col_res3 = st.columns(3)
col_res1.metric("Cuota Combinada", f"@{cuota_total:.2f}", f"Mínima +EV: @{cuota_min_ev:.2f}")
col_res2.metric("Probabilidad Calibrada Conjunta", f"{prob_real*100:.1f}%")
col_res3.metric("Valor Esperado REAL (EV)", f"{ev_real_pct:+.1f}%", delta_color="normal" if ev_real_pct > 0 else "inverse")

# --- BOTÓN DE DESCARGA CSV NATIVO AL FINAL ---
st.markdown("---")
st.subheader("📥 Exportar Datos de la Jornada")
st.caption("Descarga la tabla procesada en CSV compatible con Excel (incluye varianzas y métricas Raw para auditoría v3.0).")

csv_datos = df_mostrar.to_csv(index=False).encode('utf-8')

st.download_button(
    label="🟢 Descargar Archivo CSV para Excel",
    data=csv_datos,
    file_name=f"YZ_Quant_NBA_{fecha_archivo}.csv",
    mime="text/csv",
    use_container_width=True
)
