import os
import math
import json
import time
import requests
import datetime
import pandas as pd
import streamlit as st

st.set_page_config(
    page_title="YZ Quant NBA — Platform (+EV)",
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

PROB_MAX_CAP = 0.92      # Techo anti-sobreconfianza calibrado (N=102)
CUOTA_MIN_REGLA = 1.16   # Piso duro: < @1.16 tiene -16.3 pp de EV negativo histórico
MINUTOS_MIN_REGLA = 28.0 # Piso duro: < 28 min tiene alto riesgo de rotación

def calcular_negbin_over(promedio: float, std: float, linea: float) -> float:
    """
    Calcula P(X > linea) usando Binomial Negativa (absorbe sobredispersión en REB/AST/3PT).
    Si la varianza no supera la media (var <= mu * 1.05), cae limpiamente a Poisson.
    """
    mu = max(float(promedio), 0.1)
    var = max(float(std) ** 2, mu)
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

def obtener_ultima_actualizacion_github():
    url_commits = "https://api.github.com/repos/yamidbadran0528-cpu/yz-quant-nba/commits?path=datos_nba_hoy.json&page=1&per_page=1"
    try:
        r = requests.get(url_commits, timeout=4)
        if r.status_code == 200 and r.json():
            fecha_iso = r.json()[0]["commit"]["committer"]["date"]
            dt_utc = datetime.datetime.fromisoformat(fecha_iso.replace("Z", "+00:00"))
            dt_cot = dt_utc.astimezone(datetime.timezone(datetime.timedelta(hours=-5)))
            return dt_cot.strftime("%Y-%m-%d"), dt_cot.strftime("%Y-%m-%d %I:%M %p COT")
    except Exception:
        pass

    try:
        if os.path.exists("datos_nba_hoy.json"):
            mtime = os.path.getmtime("datos_nba_hoy.json")
            dt_utc = datetime.datetime.fromtimestamp(mtime, tz=datetime.timezone.utc)
            dt_cot = dt_utc.astimezone(datetime.timezone(datetime.timedelta(hours=-5)))
            return dt_cot.strftime("%Y-%m-%d"), dt_cot.strftime("%Y-%m-%d %I:%M %p COT")
    except Exception:
        pass

    return None, "Desconocida"

def cargar_datos_automatizados():
    url_api = "https://api.github.com/repos/yamidbadran0528-cpu/yz-quant-nba/contents/datos_nba_hoy.json?ref=main"
    headers_api = {
        "Accept": "application/vnd.github.raw+json",
        "Cache-Control": "no-cache"
    }
    try:
        res = requests.get(url_api, headers=headers_api, timeout=5)
        if res.status_code == 200:
            datos = res.json()
            if isinstance(datos, list) and len(datos) > 0:
                return pd.DataFrame(datos), "🟢 Sincronizado en vivo desde GitHub API"
    except Exception:
        pass

    try:
        with open("datos_nba_hoy.json", "r", encoding="utf-8") as f:
            datos = json.load(f)
            if isinstance(datos, list) and len(datos) > 0:
                return pd.DataFrame(datos), "🟢 Sincronizado desde repositorio local"
    except Exception:
        pass

    try:
        ts = int(time.time())
        url_raw = f"https://raw.githubusercontent.com/yamidbadran0528-cpu/yz-quant-nba/main/datos_nba_hoy.json?t={ts}"
        res = requests.get(url_raw, timeout=5)
        if res.status_code == 200:
            datos = res.json()
            if isinstance(datos, list) and len(datos) > 0:
                return pd.DataFrame(datos), "🟡 Cargado desde CDN respaldo"
    except Exception:
        pass

    return pd.DataFrame(), "⚠️ Esperando sincronización del Workflow"

# --- BARRA LATERAL ---
st.sidebar.header("🎛️ Panel de Control (v2.0)")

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
filtro_volumen_3pt = st.sidebar.checkbox("Filtrar tiradores con al menos 5.5 intentos (3PA)", False)

# --- CABECERA PRINCIPAL ---
st.title("🤖 YZ Quant NBA — Platform (+EV v2.0)")

now_utc = datetime.datetime.now(datetime.timezone.utc)
now_cot = now_utc.astimezone(datetime.timezone(datetime.timedelta(hours=-5)))
fecha_hoy_str = now_cot.strftime('%Y-%m-%d')

df_raw, estado_conexion = cargar_datos_automatizados()
fecha_commit_dia, fecha_commit_full = obtener_ultima_actualizacion_github()
fecha_archivo = fecha_commit_dia if fecha_commit_dia else fecha_hoy_str

st.caption(f"{estado_conexion} | Última actualización: {fecha_commit_full} | Hoy: {fecha_hoy_str} | Techo Prob: 92.0%")

if fecha_commit_dia and fecha_commit_dia != fecha_hoy_str:
    st.warning(
        f"⚠️ Atención: Los datos cargados corresponden al **{fecha_commit_dia}** "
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
        if 'REB Base' in fila_b.columns and float(fila_b['REB Base'].values[0]) >= 6.5:
            equipos_baja_reb_manual.add(eq_b)
        if 'AST Base' in fila_b.columns and float(fila_b['AST Base'].values[0]) >= 5.0:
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

    reb_base_val = float(fila.get('REB Base', 0.0))
    ast_base_val = float(fila.get('AST Base', 0.0))

    if ya_tiene_boost_auto:
        f_usage_pts = 1.00
        f_usage_3pt = 1.00
        f_usage_reb = 1.00
        f_usage_ast = 1.00
        descanso_str = usage_auto_raw
    elif fila['Equipo'] in equipos_con_baja_manual and fila['Equipo'] != "NBA Team":
        f_usage_pts = 1.045
        f_usage_3pt = 1.030
        f_usage_reb = 1.040 if (fila['Equipo'] in equipos_baja_reb_manual and reb_base_val >= 5.0) else 1.00
        f_usage_ast = 1.040 if (fila['Equipo'] in equipos_baja_ast_manual and ast_base_val >= 3.5) else 1.00
        descanso_str = "🚀 USAGE MANUAL (+4.5%)"
    else:
        f_usage_pts = 1.00
        f_usage_3pt = 1.00
        f_usage_reb = 1.00
        f_usage_ast = 1.00
        descanso_str = "🟢 NORMAL"

    pts_proj = fila['PTS Base'] * f_usage_pts
    triples_proj = fila['3PT Base'] * f_usage_3pt
    pra_proj = fila['PRA Base'] * f_usage_pts
    reb_proj = reb_base_val * f_usage_reb
    ast_proj = ast_base_val * f_usage_ast

    std_pts = float(fila['Varianza (std)'])
    std_pra = float(fila.get('Varianza PRA (std)', round(std_pts * 1.30, 2)))
    std_reb = float(fila.get('Varianza REB (std)', 2.5))
    std_ast = float(fila.get('Varianza AST (std)', 2.3))
    std_3pt = float(fila.get('Varianza 3PT (std)', 1.45))

    prob_pts = calcular_normal_over(pts_proj, std_pts, linea_evaluada_pts)
    prob_3pt = calcular_negbin_over(triples_proj, std_3pt, 1.5)
    prob_pra = calcular_normal_over(pra_proj, std_pra, linea_evaluada_pra)
    prob_reb = calcular_negbin_over(reb_proj, std_reb, linea_evaluada_reb)
    prob_ast = calcular_negbin_over(ast_proj, std_ast, linea_evaluada_ast)

    colchon_pts = pts_proj - linea_evaluada_pts

    procesados.append({
        'Jugador': j_nombre,
        'Equipo': fila['Equipo'],
        'Rival (Hoy)': fila.get('Rival', 'N/A'),
        'Contexto Vegas': fila.get('Contexto_Vegas', 'N/D'),
        'Estado ESPN': estado_espn_label,
        'Factor Defensivo': f"{fila.get('Factor Defensivo', 1.0):.2f}x",
        'Minutos L10': fila['Minutos L10'],
        'PTS Proyectados': round(pts_proj, 1),
        f'Colchón PTS (>{linea_evaluada_pts})': round(colchon_pts, 1),
        'Estado Carga': descanso_str,
        'Estabilidad': fila['Estabilidad'],
        f'Prob >{linea_evaluada_pts} PTS (%)': round(prob_pts * 100, 1),
        'Triples Prom': round(triples_proj, 1),
        '3PA (Intentos)': fila['3PA (Intentos)'],
        'Prob >1.5 Triples (%)': round(prob_3pt * 100, 1),
        'PRA Promedios': round(pra_proj, 1),
        f'Prob >{linea_evaluada_pra} PRA (%)': round(prob_pra * 100, 1),
        'REB Prom': round(reb_proj, 1),
        f'Prob >{linea_evaluada_reb} REB (%)': round(prob_reb * 100, 1),
        'AST Prom': round(ast_proj, 1),
        f'Prob >{linea_evaluada_ast} AST (%)': round(prob_ast * 100, 1),
        'Varianza (std)': std_pts,
        'Varianza PRA (std)': std_pra,
        'Varianza REB (std)': std_reb,
        'Varianza AST (std)': std_ast,
    })

df_data = pd.DataFrame(procesados)

df_filtrado = df_data[df_data['Minutos L10'] >= min_minutos]
if solo_alta_estabilidad:
    df_filtrado = df_filtrado[df_filtrado['Estabilidad'] == "⭐ ALTA"]
if ocultar_gtd:
    df_filtrado = df_filtrado[df_filtrado['Estado ESPN'] == "🟢 ACTIVO"]
if ocultar_blowouts:
    df_filtrado = df_filtrado[~df_filtrado['Contexto Vegas'].str.contains("PALIZA", na=False)]
if filtro_volumen_3pt:
    df_filtrado = df_filtrado[df_filtrado['3PA (Intentos)'] >= 5.5]

if df_filtrado.empty:
    st.warning("⚠️ Ningún jugador cumple los filtros actuales. Reduce el mínimo de minutos en la barra lateral.")
    st.stop()

col1, col2, col3 = st.columns(3)
col1.metric("Jugadores Filtrados", f"{len(df_filtrado)} / {len(df_data)}")
top_pick = df_filtrado.sort_values(by=f'Prob >{linea_evaluada_pts} PTS (%)', ascending=False).iloc[0]
col2.metric(f"Top Anotación (>{linea_evaluada_pts})", f"{top_pick['Jugador']}", f"{top_pick[f'Prob >{linea_evaluada_pts} PTS (%)']}% Prob (Calibrada)")
top_pra = df_filtrado.sort_values(by=f'Prob >{linea_evaluada_pra} PRA (%)', ascending=False).iloc[0]
col3.metric(f"Top PRA (>{linea_evaluada_pra})", f"{top_pra['Jugador']}", f"{top_pra[f'Prob >{linea_evaluada_pra} PRA (%)']}% Prob (Calibrada)")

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
st.caption("Por defecto arma combinada de 2 piernas (mayor tasa de acierto neto). Valida automáticamente reglas de cuota >= @1.16 y riesgo de paliza.")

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
    j2 = st.selectbox("Selección 2 (Jugador)", jugadores_lista, index=min(1, len(jugadores_lista)-1))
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

for jug_sel, cuota_sel in selecciones_activas:
    row_sel = df_mostrar[df_mostrar['Jugador'] == jug_sel].iloc[0]
    if cuota_sel < CUOTA_MIN_REGLA:
        alertas.append(f"⚠️ **{jug_sel} (@{cuota_sel:.2f})**: cuota inferior a `@1.16` (históricamente `-16.3 pp` de EV negativo).")
    if float(row_sel['Minutos L10']) < MINUTOS_MIN_REGLA:
        alertas.append(f"⚠️ **{jug_sel} ({row_sel['Minutos L10']} min)**: por debajo del piso seguro de `28.0 min`.")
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
st.caption("Descarga toda la tabla procesada en archivo CSV compatible con Excel para auditar o enviar las selecciones.")

csv_datos = df_mostrar.to_csv(index=False).encode('utf-8')

st.download_button(
    label="🟢 Descargar Archivo CSV para Excel",
    data=csv_datos,
    file_name=f"YZ_Quant_NBA_{fecha_archivo}.csv",
    mime="text/csv",
    use_container_width=True
)
