import math
import os
import re
import time
import unicodedata
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

# ==============================================================================
# AUDITORÍA Y LIQUIDACIÓN AUTOMÁTICA — YZ QUANT NBA (v3.0)
# ==============================================================================
ZONA_HORARIA = ZoneInfo("America/Bogota")
BASE_ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}
ARCHIVO_BITACORA = "bitacora_yz_quant.csv"
ARCHIVO_WARNINGS = "audit_warnings.log"

PRIORS_STD_MERCADO = {
    "PTS": 6.20,
    "PRA": 8.50,
    "REB": 2.50,
    "AST": 2.30,
    "3PT": 1.45,
}


def normalizar_nombre(texto: str) -> str:
    if not isinstance(texto, str):
        return ""
    norm = unicodedata.normalize("NFKD", texto).encode("ASCII", "ignore").decode("utf-8")
    norm = norm.lower().replace(".", "").replace("-", " ").strip()
    return " ".join(norm.split())


def parse_num(valor, default: float = 0.0) -> float:
    """Convierte valores de ESPN a float exacto (maneja 'MM:SS', '--', vacíos, etc.)."""
    if valor is None:
        return default
    s = str(valor).strip()
    if s in ("", "--", "-", "DNP", "N/A", "nan", "None"):
        return default
    if ":" in s:
        partes = s.split(":")
        try:
            mins = float(partes[0].strip())
            segs = float(partes[1].strip()) if len(partes) > 1 else 0.0
            return mins + (segs / 60.0)
        except ValueError:
            return default
    try:
        return float(s)
    except ValueError:
        return default


def parse_split_part(valor, idx: int, default: float = 0.0) -> float:
    """Extrae aciertos (idx=0) o intentos (idx=-1) en cadenas 'aciertos-intentos' o '--'."""
    if valor is None:
        return default
    s = str(valor).strip()
    if s in ("", "--", "-", "N/A", "nan", "None"):
        return default
    partes = s.split("-")
    if len(partes) < 2:
        return parse_num(s, default)
    return parse_num(partes[idx], default)


def obtener_json(url: str, params: dict = None, reintentos: int = 3) -> dict:
    for intento in range(reintentos):
        try:
            resp = requests.get(url, params=params, headers=HEADERS, timeout=15)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            if intento == reintentos - 1:
                print(f"[ERROR] Fallo consultando {url}: {e}")
                return {}
            time.sleep(1.2 * (intento + 1))
    return {}


def registrar_warning(mensaje: str):
    """Deja trazabilidad persistente de picks omitidos (DNP, voids o fallos de cruce)."""
    ts = datetime.now(ZONA_HORARIA).strftime("%Y-%m-%d %H:%M:%S COT")
    linea = f"[{ts}] {mensaje}"
    print(f"[AVISO] {mensaje}")
    try:
        with open(ARCHIVO_WARNINGS, "a", encoding="utf-8") as f:
            f.write(linea + "\n")
    except Exception as e:
        print(f"[ERROR] No se pudo escribir en {ARCHIVO_WARNINGS}: {e}")


def prueba_binomial_exacta(aciertos: int, total: int, prob_h0: float) -> float:
    """
    Calcula el Valor p exacto unilateral (cola superior) bajo la hipótesis nula H0:
    el modelo no supera la probabilidad implícita de la casa (1 / Cuota).
    """
    if total <= 0:
        return 1.0
    prob_h0 = min(max(prob_h0, 1e-6), 1.0 - 1e-6)
    return sum(
        math.comb(total, i) * (prob_h0 ** i) * ((1.0 - prob_h0) ** (total - i))
        for i in range(aciertos, total + 1)
    )


def obtener_boxscores_fecha(fecha_yyyymmdd: str) -> tuple[dict, dict, set]:
    """Descarga resultados reales, márgenes de partido y jugadores marcados DNP desde ESPN."""
    data = obtener_json(f"{BASE_ESPN}/scoreboard", params={"dates": fecha_yyyymmdd})
    if not data:
        return {}, {}, set()

    stats_jugadores = {}
    margen_equipo = {}
    dnp_jugadores = set()

    for ev in data.get("events", []):
        comp = ev.get("competitions", [{}])[0]
        if not comp.get("status", {}).get("type", {}).get("completed", False):
            continue

        competitors = comp.get("competitors", [])
        if len(competitors) == 2:
            c0, c1 = competitors[0], competitors[1]
            s0, s1 = int(parse_num(c0.get("score", 0))), int(parse_num(c1.get("score", 0)))
            margen_equipo[c0["team"]["abbreviation"]] = s0 - s1
            margen_equipo[c1["team"]["abbreviation"]] = s1 - s0

        ev_id = ev.get("id")
        box = obtener_json(f"{BASE_ESPN}/summary", params={"event": ev_id})
        if not box:
            registrar_warning(f"Sin boxscore /summary para event_id={ev_id} ({fecha_yyyymmdd}).")
            continue

        for grp in box.get("boxscore", {}).get("players", []):
            eq = grp.get("team", {}).get("abbreviation", "")
            blocks = grp.get("statistics", [])
            if not blocks:
                continue
            labels = [l.upper() for l in blocks[0].get("labels", [])]
            for ath in blocks[0].get("athletes", []):
                nombre = ath.get("athlete", {}).get("displayName", "")
                if not nombre:
                    continue
                norm = normalizar_nombre(nombre)

                if ath.get("didNotPlay", False):
                    dnp_jugadores.add(norm)
                    continue

                vals = ath.get("stats", [])
                if len(vals) != len(labels):
                    continue
                m = dict(zip(labels, vals))
                mins = parse_num(m.get("MIN", "0"))
                if mins <= 0:
                    dnp_jugadores.add(norm)
                    continue

                pts = parse_num(m.get("PTS", 0))
                reb = parse_num(m.get("REB", 0))
                ast = parse_num(m.get("AST", 0))
                tpt = parse_split_part(m.get("3PT", "0-0"), 0)
                tpa = parse_split_part(m.get("3PT", "0-0"), -1)
                fga = parse_split_part(m.get("FG", "0-0"), -1)
                fta = parse_split_part(m.get("FT", "0-0"), -1)

                stats_jugadores[norm] = {
                    "Equipo": eq,
                    "MIN_Obs": round(mins, 2),
                    "PTS_Obs": pts,
                    "REB_Obs": reb,
                    "AST_Obs": ast,
                    "3PT_Obs": tpt,
                    "PRA_Obs": pts + reb + ast,
                    "FGA_Obs": fga,
                    "3PA_Obs": tpa,
                    "FTA_Obs": fta,
                }

    return stats_jugadores, margen_equipo, dnp_jugadores


def obtener_primer_valor(row, columnas: list, default=np.nan):
    """Lee la primera columna existente y no nula de una lista de alias."""
    for col in columnas:
        if col in row.index and pd.notna(row[col]):
            return row[col]
    return default


def auditar_picks(archivo_picks_dia: str, fecha_objetivo: str):
    """
    Cruza los picks de una jornada contra los boxscores reales de ESPN,
    actualiza bitacora_yz_quant.csv y ejecuta el diagnóstico acumulado (v3.0).
    """
    df_picks = pd.read_csv(archivo_picks_dia)
    df_picks.columns = [c.strip() for c in df_picks.columns]

    fecha_espn = fecha_objetivo.replace("-", "")
    stats_obs, margenes, dnp_set = obtener_boxscores_fecha(fecha_espn)

    if not stats_obs:
        print(f"[INFO] Sin boxscores finalizados en ESPN para {fecha_objetivo}.")
        return

    registros = []
    for _, row in df_picks.iterrows():
        jugador_txt = str(row["Jugador"])
        key = normalizar_nombre(jugador_txt)

        if key not in stats_obs:
            if key in dnp_set:
                registrar_warning(f"DNP/VOID | {fecha_objetivo} | {jugador_txt} ({row.get('Equipo', 'N/D')}) {row.get('Mercado', '')} >{row.get('Linea', '')}")
            else:
                registrar_warning(f"NO_ENCONTRADO | {fecha_objetivo} | {jugador_txt} ({row.get('Equipo', 'N/D')}) {row.get('Mercado', '')} >{row.get('Linea', '')}")
            continue

        obs = stats_obs[key]
        mkt = str(row["Mercado"]).upper().strip()
        linea = float(row["Linea"])
        proy = float(row["Proy_Modelo"]) if pd.notna(row.get("Proy_Modelo")) else np.nan
        prob_est = float(row["Prob_Estimada"]) if pd.notna(row.get("Prob_Estimada")) else np.nan

        # Desviación estándar real por pick o prior estructural del mercado (corrige piso fijo 5.0)
        std_raw = obtener_primer_valor(row, ["Varianza_std", "Varianza (std)", "Std", "Varianza"])
        if pd.notna(std_raw):
            piso = 0.8 if mkt == "3PT" else 1.2
            std = max(float(std_raw), piso)
            std_fuente = "CSV"
        else:
            std = PRIORS_STD_MERCADO.get(mkt, 5.0)
            std_fuente = "PRIOR"

        # Corrige lectura de Min_L10 vs alias antiguo Minutos_L10
        min_l10_raw = obtener_primer_valor(row, ["Min_L10", "Minutos_L10", "Minutos L10"])
        min_l10_val = float(min_l10_raw) if pd.notna(min_l10_raw) else np.nan

        if mkt == "PTS":
            val_obs = obs["PTS_Obs"]
        elif mkt == "PRA":
            val_obs = obs["PRA_Obs"]
        elif mkt == "3PT":
            val_obs = obs["3PT_Obs"]
        elif mkt == "REB":
            val_obs = obs["REB_Obs"]
        else:
            val_obs = obs["AST_Obs"]

        acierto = 1 if val_obs > linea else 0
        margen = margenes.get(obs["Equipo"], 0)
        blowout = 1 if abs(margen) >= 15 else 0
        residuo_z = round((val_obs - proy) / std, 2) if pd.notna(proy) else np.nan
        brier = round((prob_est - acierto) ** 2, 4) if pd.notna(prob_est) else np.nan

        registros.append({
            "Fecha": fecha_objetivo,
            "Boleto": row.get("Boleto", "N/D"),
            "Jugador": jugador_txt,
            "Equipo": obs["Equipo"],
            "Mercado": mkt,
            "Linea": linea,
            "Cuota": row.get("Cuota", np.nan),
            "Stake": row.get("Stake", np.nan),
            "Proy_Modelo": proy,
            "Val_Obs": val_obs,
            "Acierto": acierto,
            "Prob_Estimada": prob_est,
            "Brier_Score": brier,
            "Min_L10": min_l10_val,
            "Min_Obs": obs["MIN_Obs"],
            "Diff_Min": round(obs["MIN_Obs"] - min_l10_val, 1) if pd.notna(min_l10_val) else np.nan,
            "Margen_Partido": margen,
            "Blowout_15plus": blowout,
            "FGA_Obs": obs["FGA_Obs"],
            "3PA_Obs": obs["3PA_Obs"],
            "FTA_Obs": obs["FTA_Obs"],
            "Estado_Carga": row.get("Estado_Carga", "NORMAL"),
            "Estabilidad": row.get("Estabilidad", "ESTANDAR"),
            "Residuo_Z": residuo_z,
            "Std_Usada": round(std, 2),
            "Std_Fuente": std_fuente,
            "Es_B2B": obtener_primer_valor(row, ["Es_B2B", "Es B2B"]),
            "Dias_Descanso": obtener_primer_valor(row, ["Dias_Descanso", "Dias Descanso"]),
            "Proy_Raw": obtener_primer_valor(row, ["Proy_Raw"]),
        })

    if not registros:
        registrar_warning(f"SIN_CRUCES | {fecha_objetivo} | Ningún jugador de {archivo_picks_dia} se cruzó con ESPN.")
        return

    df_nuevo = pd.DataFrame(registros)
    if os.path.exists(ARCHIVO_BITACORA):
        df_hist = pd.read_csv(ARCHIVO_BITACORA)
        df_total = pd.concat([df_hist, df_nuevo], ignore_index=True)
    else:
        df_total = df_nuevo

    df_total.drop_duplicates(subset=["Fecha", "Jugador", "Mercado", "Linea"], keep="last", inplace=True)
    df_total.to_csv(ARCHIVO_BITACORA, index=False)
    print(f"[OK] {len(df_nuevo)} selecciones de {fecha_objetivo} auditadas en {ARCHIVO_BITACORA} (Total acumulado: {len(df_total)}).")

    # --- DIAGNÓSTICO ESTADÍSTICO Y DE CALIBRACIÓN ACUMULADO ---
    n_total = len(df_total)
    if n_total >= 5:
        aciertos = int(df_total["Acierto"].sum())
        tasa_real = aciertos / n_total

        df_eval = df_total.copy()
        df_eval["Cuota_num"] = pd.to_numeric(df_eval["Cuota"], errors="coerce")
        df_valid_q = df_eval[df_eval["Cuota_num"] > 1.0].copy()

        prob_casa = float((1.0 / df_valid_q["Cuota_num"]).mean()) if not df_valid_q.empty else (1.0 / 1.27)
        brier_modelo = float(df_total["Brier_Score"].mean())
        brier_mercado = float(((1.0 / df_valid_q["Cuota_num"]) - df_valid_q["Acierto"]).pow(2).mean()) if not df_valid_q.empty else np.nan
        delta_brier = (brier_modelo - brier_mercado) if pd.notna(brier_mercado) else np.nan

        p_val = prueba_binomial_exacta(aciertos, n_total, prob_casa)
        veredicto_h0 = (
            "✅ H0 REFUTADA (p < 0.05): Ventaja estadísticamente significativa sobre la casa."
            if p_val < 0.05
            else f"⏳ Muestra en construcción (necesitas p < 0.05; actual p = {p_val:.4f})."
        )

        print("\n--- RESUMEN DIAGNÓSTICO ACUMULADO (YZ QUANT NBA v3.0) ---")
        print(f"Aciertos Acumulados:   {aciertos}/{n_total} ({tasa_real*100:.1f}%)")
        print(f"Prob. Implícita Casa:  {prob_casa*100:.1f}% (Cuota media @{1/prob_casa:.2f})")
        print(
            f"Prob. Media Modelo:    {df_total['Prob_Estimada'].mean()*100:.1f}% | "
            f"Brier Modelo: {brier_modelo:.4f} vs Mercado: {brier_mercado:.4f} (Δ = {delta_brier:+.4f})"
        )
        print(f"Prueba Binomial Exacta: Valor p = {p_val:.4f} -> {veredicto_h0}")

        df_cal = df_total.dropna(subset=["Prob_Estimada"]).copy()
        if not df_cal.empty:
            df_cal["Tramo_Prob"] = pd.cut(df_cal["Prob_Estimada"], bins=[0.0, 0.70, 0.80, 0.85, 0.90, 1.0])
            print("\n[Curva de Calibración por Tramo de Probabilidad]:")
            cal_tbl = df_cal.groupby("Tramo_Prob", observed=False).agg(
                N=("Acierto", "count"),
                Acierto_Real=("Acierto", "mean"),
                Prob_Predicha=("Prob_Estimada", "mean"),
                Residuo_Z=("Residuo_Z", "mean"),
            )
            print(cal_tbl.round(3))

        df_reglas = df_total.dropna(subset=["Cuota", "Min_L10"]).copy()
        if not df_reglas.empty:
            cumple = df_reglas[(df_reglas["Cuota"] >= 1.16) & (df_reglas["Min_L10"] >= 28.0)]
            if len(cumple) > 0:
                print(
                    f"\n[Cumplimiento Reglas Duras (Cuota >= @1.16 & Min >= 28)]: "
                    f"{int(cumple['Acierto'].sum())}/{len(cumple)} ({cumple['Acierto'].mean()*100:.1f}%)"
                )

        print("\n[Rendimiento por Mercado]:")
        print(df_total.groupby("Mercado")[["Acierto", "Prob_Estimada", "Brier_Score", "Residuo_Z"]].mean().round(3))

        print("\n[Impacto de Blowouts (|Margen| >= 15 pts)]:")
        print(df_total.groupby("Blowout_15plus")[["Acierto", "Diff_Min", "Residuo_Z"]].mean().round(3))


def obtener_fechas_auditadas() -> set[str]:
    if not os.path.exists(ARCHIVO_BITACORA):
        return set()
    df_hist = pd.read_csv(ARCHIVO_BITACORA)
    if "Fecha" not in df_hist.columns:
        return set()
    return set(df_hist["Fecha"].astype(str).str.strip())


if __name__ == "__main__":
    hoy = datetime.now(ZONA_HORARIA).strftime("%Y-%m-%d")
    fechas_auditadas = obtener_fechas_auditadas()
    pendientes = []

    for nombre in sorted(os.listdir(".")):
        m = re.match(r"^picks_(\d{4}-\d{2}-\d{2})\.csv$", nombre)
        if not m:
            continue
        fecha_archivo = m.group(1)
        if fecha_archivo < hoy and fecha_archivo not in fechas_auditadas:
            pendientes.append((fecha_archivo, nombre))

    if pendientes:
        for fecha_archivo, nombre in pendientes:
            print(f"[INFO] Auditando jornada pendiente: {nombre}...")
            auditar_picks(nombre, fecha_archivo)
    else:
        print("[INFO] Sin jornadas pendientes por auditar.")
