import json
import os
import time
import unicodedata
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

# ==============================================================================
# CONFIGURACIÓN GENERAL DEL SISTEMA YZ QUANT NBA (v3.0)
# ==============================================================================
VERSION_MODELO = "v3.0"
ZONA_HORARIA = ZoneInfo("America/Bogota")
HOY = datetime.now(ZONA_HORARIA).strftime("%Y-%m-%d")
FECHA_ESPN = datetime.now(ZONA_HORARIA).strftime("%Y%m%d")

BASE_ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

MIN_JUEGOS_L10_PARA_BOOST = 2
MIN_MINUTOS_L10_PARA_BOOST = 18.0
VENTANA_L10 = 10

# Boosts por bajas de rotación en L10 (se mantienen calibrados de v2.0 hasta nueva auditoría v3.0)
BOOST_PTS_PRA = 1.045
BOOST_3PT = 1.030
BOOST_REB = 1.040
BOOST_AST = 1.040

# Factores empíricos de corrección de sesgo por mercado (sin cambios hasta acumular muestra v3.0 con *_Raw)
FACTOR_SESGO_PTS = 0.96
FACTOR_SESGO_PRA = 0.96
FACTOR_SESGO_REB = 0.91
FACTOR_SESGO_AST = 0.90
FACTOR_SESGO_3PT = 0.92

# Penalización preventiva por riesgo de paliza (Blowout) según Spread de Vegas
UMBRAL_SPREAD_BLOWOUT = 11.5
FACTOR_DESCUENTO_BLOWOUT = 0.94  # -6% en volumen esperado si |Spread| >= 11.5

# Shrinkage Beta-Binomial para eficiencia en triples (evita sobreproyectar rachas L10 >40% 3P%)
PRIOR_3P_PCT = 0.360
K_PRIOR_3PA = 100.0  # Fuerza del prior (equivalente a 100 intentos de 3PT)

# Benchmarks de estabilización de promedios de liga en carteleras cortas
BENCHMARK_LIGA_PTS = 113.5
BENCHMARK_LIGA_REB = 43.5
BENCHMARK_LIGA_AST = 26.0
BENCHMARK_LIGA_3PT = 13.0
MIN_OBS_LIGA_PLENO = 160  # ~16 equipos * 10 juegos = dato diario con peso 100%

# Priors estructurales para contracción bayesiana 50/50 de desviación estándar
PRIOR_STD_PTS = 6.20
PRIOR_STD_PRA = 8.50
PRIOR_STD_REB = 2.50
PRIOR_STD_AST = 2.30
PRIOR_STD_3PT = 1.45


def normalizar_texto(texto: str) -> str:
    if not isinstance(texto, str):
        return ""
    texto_norm = unicodedata.normalize("NFKD", texto).encode("ASCII", "ignore").decode("utf-8")
    texto_norm = texto_norm.lower().replace(".", "").replace("-", " ").strip()
    return " ".join(texto_norm.split())


def parse_minutos(valor) -> float:
    """Convierte 'MM:SS' o número a minutos decimales exactos (evita sesgo por truncamiento)."""
    if valor is None:
        return 0.0
    s = str(valor).strip()
    if s in ("", "--", "-", "DNP", "N/A", "nan", "None"):
        return 0.0
    if ":" in s:
        partes = s.split(":")
        try:
            mins = float(partes[0].strip())
            segs = float(partes[1].strip()) if len(partes) > 1 else 0.0
            return mins + (segs / 60.0)
        except ValueError:
            return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def parse_float_seguro(valor, default: float = 0.0) -> float:
    if valor is None:
        return default
    s = str(valor).strip()
    if s in ("", "--", "-", "DNP", "N/A", "nan", "None"):
        return default
    try:
        return float(s)
    except ValueError:
        return default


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


def extraer_spread_abs(spread_detalle: str) -> float:
    if not spread_detalle or spread_detalle in ("N/D", "EVEN", "PK"):
        return 0.0
    try:
        return abs(float(spread_detalle.split()[-1]))
    except (ValueError, IndexError):
        return 0.0


def clasificar_contexto_vegas(total_ou, spread_detalle: str) -> str:
    """Clasifica ritmo esperado (Over/Under) y riesgo de paliza (|Spread| >= 11.5)."""
    etiquetas = []

    if isinstance(total_ou, (int, float)):
        if total_ou >= 235.0:
            etiquetas.append(f"🔥 ALTO ({total_ou})")
        elif total_ou <= 218.0:
            etiquetas.append(f"🐢 LENTO ({total_ou})")
        else:
            etiquetas.append(f"⚖️ MEDIO ({total_ou})")

    margen = extraer_spread_abs(spread_detalle)
    if margen >= UMBRAL_SPREAD_BLOWOUT:
        etiquetas.append(f"⚠️ PALIZA ({spread_detalle})")
    elif spread_detalle and spread_detalle != "N/D":
        etiquetas.append(f"🎯 {spread_detalle}")

    return " | ".join(etiquetas) if etiquetas else "N/D"


def calcular_dias_descanso(ultima_fecha_iso: str, hoy_str: str) -> tuple[int, int]:
    """Calcula días calendario desde el último juego completado y bandera B2B (1 si descansó 1 día)."""
    if not ultima_fecha_iso:
        return -1, 0
    try:
        dt_juego = datetime.fromisoformat(ultima_fecha_iso.replace("Z", "+00:00")).astimezone(ZONA_HORARIA).date()
        dt_hoy = datetime.strptime(hoy_str, "%Y-%m-%d").date()
        dias = (dt_hoy - dt_juego).days
        if dias < 0:
            return -1, 0
        return dias, (1 if dias == 1 else 0)
    except ValueError:
        return -1, 0


def promedio_liga_estable(valores: list, benchmark: float, min_n_pleno: int = MIN_OBS_LIGA_PLENO) -> float:
    """Evita que una cartelera corta (ej. 4 partidos) distorsione la media de la liga."""
    if not valores:
        return benchmark
    peso = min(1.0, len(valores) / float(min_n_pleno))
    return peso * float(np.mean(valores)) + (1.0 - peso) * benchmark


def obtener_cartelera_hoy(fecha_yyyymmdd: str) -> list:
    data = obtener_json(f"{BASE_ESPN}/scoreboard", params={"dates": fecha_yyyymmdd})
    if not data:
        raise RuntimeError(f"No se pudo obtener la cartelera desde ESPN para {fecha_yyyymmdd}.")

    partidos = []
    for event in data.get("events", []):
        comp = event.get("competitions", [{}])[0]
        competitors = comp.get("competitors", [])
        if len(competitors) != 2:
            continue

        home = next((c for c in competitors if c.get("homeAway") == "home"), competitors[0])
        away = next((c for c in competitors if c.get("homeAway") == "away"), competitors[1])

        odds_list = comp.get("odds", [])
        total_ou = "N/D"
        spread_detalle = "N/D"
        if odds_list and isinstance(odds_list[0], dict):
            ou_raw = odds_list[0].get("overUnder")
            if ou_raw is not None:
                try:
                    total_ou = round(float(ou_raw), 1)
                except (ValueError, TypeError):
                    total_ou = "N/D"
            det_raw = odds_list[0].get("details")
            if det_raw:
                spread_detalle = str(det_raw)

        spread_abs = extraer_spread_abs(spread_detalle)
        contexto_vegas = clasificar_contexto_vegas(total_ou, spread_detalle)

        partidos.append({
            "event_id": event.get("id"),
            "partido": f"{away['team']['displayName']} vs {home['team']['displayName']}",
            "home_id": home["team"]["id"],
            "home_abbr": home["team"]["abbreviation"],
            "home_name": home["team"]["displayName"],
            "away_id": away["team"]["id"],
            "away_abbr": away["team"]["abbreviation"],
            "away_name": away["team"]["displayName"],
            "total_ou": total_ou,
            "spread": spread_detalle,
            "spread_abs": spread_abs,
            "contexto_vegas": contexto_vegas,
        })
    return partidos


def obtener_reporte_lesiones_roster(equipos_hoy: dict) -> dict:
    """Lee lesiones directamente desde /teams/{team_id}/roster ('injuries')."""
    reporte = {}
    for abbr, team_id in equipos_hoy.items():
        reporte[abbr] = {"OUT": [], "GTD": []}
        data = obtener_json(f"{BASE_ESPN}/teams/{team_id}/roster")
        for ath in data.get("athletes", []):
            nombre = ath.get("displayName", "")
            injuries = ath.get("injuries", [])
            if not nombre or not injuries:
                continue

            status_raw = str(injuries[0].get("status", "")).lower()
            if any(k in status_raw for k in ["out", "susp", "inj"]):
                reporte[abbr]["OUT"].append(nombre)
            elif any(k in status_raw for k in ["questionable", "doubtful", "day-to-day", "gtd"]):
                reporte[abbr]["GTD"].append(nombre)

    return reporte


def obtener_ultimos_eventos_equipo(team_id: str, limite: int = VENTANA_L10) -> tuple[list, str]:
    """Retorna los IDs de los últimos juegos finalizados y la fecha ISO del más reciente."""
    data = obtener_json(f"{BASE_ESPN}/teams/{team_id}/schedule")
    eventos_finalizados = []

    for ev in data.get("events", []):
        comp = ev.get("competitions", [{}])[0]
        status = comp.get("status", {}).get("type", {}).get("completed", False)
        if status:
            fecha_ev = ev.get("date", "")
            eventos_finalizados.append((fecha_ev, ev.get("id")))

    eventos_finalizados.sort(key=lambda x: x[0])
    ultimos = eventos_finalizados[-limite:]
    ultima_fecha = ultimos[-1][0] if ultimos else ""
    return [ev_id for _, ev_id in ultimos], ultima_fecha


def extraer_boxscore_evento(event_id: str, cache_boxscores: dict) -> dict:
    if event_id in cache_boxscores:
        return cache_boxscores[event_id]

    data = obtener_json(f"{BASE_ESPN}/summary", params={"event": event_id})
    boxscore = data.get("boxscore", {})
    players_groups = boxscore.get("players", [])

    registros_jugadores = []
    puntos_por_equipo = {}
    rebotes_por_equipo = {}
    asistencias_por_equipo = {}
    triples_por_equipo = {}

    for group in players_groups:
        team_abbr = group.get("team", {}).get("abbreviation", "")
        stats_blocks = group.get("statistics", [])
        if not stats_blocks:
            continue

        labels = [lbl.upper() for lbl in stats_blocks[0].get("labels", [])]
        athletes = stats_blocks[0].get("athletes", [])
        total_pts_equipo = 0.0
        total_reb_equipo = 0.0
        total_ast_equipo = 0.0
        total_3pt_equipo = 0.0

        for ath in athletes:
            if ath.get("didNotPlay", False):
                continue
            nombre = ath.get("athlete", {}).get("displayName", "")
            vals = ath.get("stats", [])
            if not nombre or not vals or len(vals) != len(labels):
                continue

            stat_map = dict(zip(labels, vals))
            minutos = parse_minutos(stat_map.get("MIN", "0"))
            if minutos <= 0:
                continue

            pts = parse_float_seguro(stat_map.get("PTS", 0))
            reb = parse_float_seguro(stat_map.get("REB", 0))
            ast = parse_float_seguro(stat_map.get("AST", 0))

            tpt_raw = str(stat_map.get("3PT", "0-0")).strip()
            if "-" in tpt_raw and tpt_raw not in ("--", "-"):
                partes_3 = tpt_raw.split("-")
                tpt_made = parse_float_seguro(partes_3[0])
                tpt_att = parse_float_seguro(partes_3[1])
            else:
                tpt_made = parse_float_seguro(tpt_raw)
                tpt_att = tpt_made

            total_pts_equipo += pts
            total_reb_equipo += reb
            total_ast_equipo += ast
            total_3pt_equipo += tpt_made

            registros_jugadores.append({
                "event_id": event_id,
                "Equipo": team_abbr,
                "Jugador": nombre,
                "Jugador_Norm": normalizar_texto(nombre),
                "MIN": minutos,
                "PTS": pts,
                "REB": reb,
                "AST": ast,
                "3PT": tpt_made,
                "3PA": tpt_att,
                "PRA": pts + reb + ast,
            })

        puntos_por_equipo[team_abbr] = total_pts_equipo
        rebotes_por_equipo[team_abbr] = total_reb_equipo
        asistencias_por_equipo[team_abbr] = total_ast_equipo
        triples_por_equipo[team_abbr] = total_3pt_equipo

    equipos_en_juego = list(puntos_por_equipo.keys())
    puntos_permitidos = {}
    rebotes_permitidos = {}
    asistencias_permitidas = {}
    triples_permitidos = {}
    if len(equipos_en_juego) == 2:
        eq1, eq2 = equipos_en_juego
        puntos_permitidos[eq1] = puntos_por_equipo[eq2]
        puntos_permitidos[eq2] = puntos_por_equipo[eq1]
        rebotes_permitidos[eq1] = rebotes_por_equipo[eq2]
        rebotes_permitidos[eq2] = rebotes_por_equipo[eq1]
        asistencias_permitidas[eq1] = asistencias_por_equipo[eq2]
        asistencias_permitidas[eq2] = asistencias_por_equipo[eq1]
        triples_permitidos[eq1] = triples_por_equipo[eq2]
        triples_permitidos[eq2] = triples_por_equipo[eq1]

    resultado = {
        "jugadores": registros_jugadores,
        "puntos_permitidos": puntos_permitidos,
        "rebotes_permitidos": rebotes_permitidos,
        "asistencias_permitidas": asistencias_permitidas,
        "triples_permitidos": triples_permitidos,
    }
    cache_boxscores[event_id] = resultado
    return resultado


def evaluar_bajas_rotacion_l10(
    lista_out: list,
    df_logs_equipo: pd.DataFrame,
    min_juegos: int = MIN_JUEGOS_L10_PARA_BOOST,
    min_minutos: float = MIN_MINUTOS_L10_PARA_BOOST,
) -> dict:
    if not lista_out or df_logs_equipo.empty:
        return {
            "aplica_boost_general": False,
            "bajas_reales": [],
            "boost_reb_rol": False,
            "boost_ast_rol": False,
            "min_bajas_out": 0.0,
        }

    bajas_reales = []
    boost_reb_rol = False
    boost_ast_rol = False
    min_bajas_out = 0.0

    for nombre_out in lista_out:
        norm_out = normalizar_texto(nombre_out)
        hist = df_logs_equipo[df_logs_equipo["Jugador_Norm"] == norm_out]
        juegos_recientes = hist["event_id"].nunique()
        minutos_prom = float(hist["MIN"].mean()) if juegos_recientes > 0 else 0.0

        if juegos_recientes >= min_juegos and minutos_prom >= min_minutos:
            reb_out = float(hist["REB"].mean())
            ast_out = float(hist["AST"].mean())
            bajas_reales.append(f"{nombre_out} ({minutos_prom:.1f} min L10)")
            min_bajas_out += minutos_prom
            if reb_out >= 6.5:
                boost_reb_rol = True
            if ast_out >= 5.0:
                boost_ast_rol = True

    return {
        "aplica_boost_general": len(bajas_reales) > 0,
        "bajas_reales": bajas_reales,
        "boost_reb_rol": boost_reb_rol,
        "boost_ast_rol": boost_ast_rol,
        "min_bajas_out": round(min_bajas_out, 1),
    }


def contraer_varianza_bayesiana(serie: pd.Series, prior_std: float, piso_min: float) -> float:
    """Combina 50% varianza empírica L10 + 50% prior estructural para evitar sobreconfianza."""
    emp_raw = float(serie.std(ddof=1)) if len(serie) > 1 else prior_std
    if np.isnan(emp_raw):
        emp_raw = prior_std
    emp_safe = max(emp_raw, piso_min)
    return round(0.50 * emp_safe + 0.50 * prior_std, 2)


def clasificar_estabilidad(std_pts_calibrada: float) -> str:
    """Clasificación calibrada sobre dispersión contraída."""
    if std_pts_calibrada <= 6.25:
        return "⭐ ALTA"
    return "ESTÁNDAR"


def ejecutar_pipeline():
    print(f"=== INICIANDO ACTUALIZACIÓN YZ QUANT NBA {VERSION_MODELO} ({HOY}) ===")
    partidos = obtener_cartelera_hoy(FECHA_ESPN)
    if not partidos:
        print(f"[AVISO] No se encontraron partidos NBA programados para {HOY}.")
        return

    print(f"[INFO] Partidos detectados hoy: {len(partidos)}")
    for p in partidos:
        print(f"  - {p['partido']} | O/U: {p['total_ou']} | Spread: {p['spread']} | {p['contexto_vegas']}")

    cache_boxscores = {}

    equipos_hoy = {}
    for p in partidos:
        equipos_hoy[p["home_abbr"]] = p["home_id"]
        equipos_hoy[p["away_abbr"]] = p["away_id"]

    lesiones = obtener_reporte_lesiones_roster(equipos_hoy)

    logs_por_equipo = {}
    descanso_por_equipo = {}
    def_rating_relativo = {}
    reb_rating_relativo = {}
    ast_rating_relativo = {}
    tpt_rating_relativo = {}
    todos_pts_permitidos = []
    todos_reb_permitidos = []
    todos_ast_permitidos = []
    todos_3pt_permitidos = []

    for abbr, team_id in equipos_hoy.items():
        ev_ids, ultima_fecha_iso = obtener_ultimos_eventos_equipo(team_id, limite=VENTANA_L10)
        descanso_por_equipo[abbr] = calcular_dias_descanso(ultima_fecha_iso, HOY)

        filas_eq = []
        pts_perm_eq = []
        reb_perm_eq = []
        ast_perm_eq = []
        tpt_perm_eq = []

        for eid in ev_ids:
            box = extraer_boxscore_evento(eid, cache_boxscores)
            for reg in box["jugadores"]:
                if reg["Equipo"] == abbr:
                    filas_eq.append(reg)
            if abbr in box["puntos_permitidos"] and box["puntos_permitidos"][abbr] > 0:
                pts_perm_eq.append(box["puntos_permitidos"][abbr])
                todos_pts_permitidos.append(box["puntos_permitidos"][abbr])
            if abbr in box["rebotes_permitidos"] and box["rebotes_permitidos"][abbr] > 0:
                reb_perm_eq.append(box["rebotes_permitidos"][abbr])
                todos_reb_permitidos.append(box["rebotes_permitidos"][abbr])
            if abbr in box["asistencias_permitidas"] and box["asistencias_permitidas"][abbr] > 0:
                ast_perm_eq.append(box["asistencias_permitidas"][abbr])
                todos_ast_permitidos.append(box["asistencias_permitidas"][abbr])
            if abbr in box["triples_permitidos"] and box["triples_permitidos"][abbr] >= 0:
                tpt_perm_eq.append(box["triples_permitidos"][abbr])
                todos_3pt_permitidos.append(box["triples_permitidos"][abbr])

        logs_por_equipo[abbr] = pd.DataFrame(filas_eq)
        def_rating_relativo[abbr] = float(np.mean(pts_perm_eq)) if pts_perm_eq else BENCHMARK_LIGA_PTS
        reb_rating_relativo[abbr] = float(np.mean(reb_perm_eq)) if reb_perm_eq else BENCHMARK_LIGA_REB
        ast_rating_relativo[abbr] = float(np.mean(ast_perm_eq)) if ast_perm_eq else BENCHMARK_LIGA_AST
        tpt_rating_relativo[abbr] = float(np.mean(tpt_perm_eq)) if tpt_perm_eq else BENCHMARK_LIGA_3PT

    # Promedios de liga estabilizados (contrae al benchmark cuando juegan pocos equipos)
    promedio_liga_pts = promedio_liga_estable(todos_pts_permitidos, BENCHMARK_LIGA_PTS)
    promedio_liga_reb = promedio_liga_estable(todos_reb_permitidos, BENCHMARK_LIGA_REB)
    promedio_liga_ast = promedio_liga_estable(todos_ast_permitidos, BENCHMARK_LIGA_AST)
    promedio_liga_3pt = promedio_liga_estable(todos_3pt_permitidos, BENCHMARK_LIGA_3PT)

    print(
        f"[INFO] Referencia liga (n={len(todos_pts_permitidos)} obs): "
        f"PTS={promedio_liga_pts:.1f} | REB={promedio_liga_reb:.1f} | "
        f"AST={promedio_liga_ast:.1f} | 3PT={promedio_liga_3pt:.1f}"
    )

    factor_def_equipo = {
        abbr: round(float(def_rating_relativo[abbr] / promedio_liga_pts), 2)
        for abbr in equipos_hoy
    }
    factor_reb_equipo = {
        abbr: round(float(reb_rating_relativo[abbr] / promedio_liga_reb), 2)
        for abbr in equipos_hoy
    }
    factor_ast_equipo = {
        abbr: round(float(ast_rating_relativo[abbr] / promedio_liga_ast), 2)
        for abbr in equipos_hoy
    }
    factor_3pt_equipo = {
        abbr: round(float(tpt_rating_relativo[abbr] / promedio_liga_3pt), 2)
        for abbr in equipos_hoy
    }

    registros_json = []

    for p in partidos:
        spread_abs = float(p.get("spread_abs", 0.0))
        es_blowout_riesgo = spread_abs >= UMBRAL_SPREAD_BLOWOUT
        mult_blowout = FACTOR_DESCUENTO_BLOWOUT if es_blowout_riesgo else 1.00

        if es_blowout_riesgo:
            print(f"[FILTRO BLOWOUT] {p['partido']} (Spread {p['spread']}): aplicando descuento preventivo -6% en volumen.")

        enfrentamientos = [
            (p["away_abbr"], f"@ {p['home_abbr']}", p["home_abbr"]),
            (p["home_abbr"], f"vs {p['away_abbr']}", p["away_abbr"]),
        ]

        for eq_abbr, rival_label, rival_abbr in enfrentamientos:
            df_eq = logs_por_equipo.get(eq_abbr, pd.DataFrame())
            if df_eq.empty:
                continue

            dias_descanso, es_b2b = descanso_por_equipo.get(eq_abbr, (-1, 0))
            if es_b2b:
                print(f"[B2B DETECTADO] {eq_abbr}: jugó ayer (descanso={dias_descanso} día).")

            info_les = lesiones.get(eq_abbr, {"OUT": [], "GTD": []})
            out_norms = {normalizar_texto(n) for n in info_les["OUT"]}
            gtd_norms = {normalizar_texto(n) for n in info_les["GTD"]}

            eval_bajas = evaluar_bajas_rotacion_l10(info_les["OUT"], df_eq)
            aplica_boost = eval_bajas["aplica_boost_general"]
            bajas_confirmadas = eval_bajas["bajas_reales"]
            boost_reb_rol = eval_bajas["boost_reb_rol"]
            boost_ast_rol = eval_bajas["boost_ast_rol"]
            min_bajas_out = eval_bajas["min_bajas_out"]

            if info_les["OUT"] and not aplica_boost:
                print(
                    f"[FILTRO L10] {eq_abbr}: OUT en ESPN {info_les['OUT']} sin minutos recientes en L10 -> Boost DESACTIVADO."
                )
            elif aplica_boost:
                print(
                    f"[BOOST ACTIVO] {eq_abbr}: Baja real confirmada {bajas_confirmadas} "
                    f"(total {min_bajas_out} min L10) -> boosts calibrados aplicados."
                )

            f_def = factor_def_equipo.get(rival_abbr, 1.00)
            f_reb_rival = factor_reb_equipo.get(rival_abbr, 1.00)
            f_ast_rival = factor_ast_equipo.get(rival_abbr, 1.00)
            f_3pt_rival = factor_3pt_equipo.get(rival_abbr, 1.00)

            multiplicador_def = 1.0 + (f_def - 1.0) * 0.50
            multiplicador_reb_rival = 1.0 + (f_reb_rival - 1.0) * 0.50
            multiplicador_ast_rival = 1.0 + (f_ast_rival - 1.0) * 0.50
            multiplicador_3pt_rival = 1.0 + (f_3pt_rival - 1.0) * 0.50

            # Agrupar solo por Jugador_Norm evita duplicados si ESPN varía tildes/guiones
            for jug_norm, grp in df_eq.groupby("Jugador_Norm"):
                if jug_norm in out_norms:
                    continue

                if len(grp) < 4 or grp["MIN"].mean() < 18.0:
                    continue

                jug_nombre = str(grp["Jugador"].mode().iloc[0])
                estado_espn = "GTD" if jug_norm in gtd_norms else "ACTIVO"

                min_l10 = round(float(grp["MIN"].mean()), 1)
                es_rotacion_alta = float(grp["MIN"].mean()) >= 24.0
                tiene_boost = aplica_boost and es_rotacion_alta

                pts_raw = float(grp["PTS"].mean())
                pra_raw = float(grp["PRA"].mean())
                reb_raw = float(grp["REB"].mean())
                ast_raw = float(grp["AST"].mean())
                tpt_raw = float(grp["3PT"].mean())
                tpa_total = float(grp["3PA"].sum())
                tpt_total = float(grp["3PT"].sum())
                n_j = len(grp)
                tpa_prom = round(tpa_total / n_j, 1)

                # Shrinkage Beta-Binomial en eficiencia de triples (prior 36% con peso 100 3PA)
                if tpa_total > 0:
                    tpt_pct_raw = tpt_total / tpa_total
                    tpt_pct_shrunk = (tpt_total + PRIOR_3P_PCT * K_PRIOR_3PA) / (tpa_total + K_PRIOR_3PA)
                    tpt_raw_shrunk = tpt_pct_shrunk * (tpa_total / n_j)
                else:
                    tpt_pct_raw = 0.0
                    tpt_pct_shrunk = 0.0
                    tpt_raw_shrunk = 0.0

                tiene_boost_reb = es_rotacion_alta and boost_reb_rol and (reb_raw >= 5.0)
                tiene_boost_ast = es_rotacion_alta and boost_ast_rol and (ast_raw >= 3.5)

                # 1. Proyecciones calibradas con corrección de sesgo, rival específico y descuento blowout
                mult_pts_pra = (BOOST_PTS_PRA if tiene_boost else 1.0) * multiplicador_def * mult_blowout
                mult_3pt = (BOOST_3PT if tiene_boost else 1.0) * multiplicador_3pt_rival * mult_blowout

                pts_base = round(pts_raw * mult_pts_pra * FACTOR_SESGO_PTS, 2)
                pra_base = round(pra_raw * mult_pts_pra * FACTOR_SESGO_PRA, 2)
                tpt_base = round(tpt_raw_shrunk * mult_3pt * FACTOR_SESGO_3PT, 2)

                reb_base = round(
                    reb_raw * (BOOST_REB if tiene_boost_reb else 1.0) * multiplicador_reb_rival * mult_blowout * FACTOR_SESGO_REB,
                    2,
                )
                ast_base = round(
                    ast_raw * (BOOST_AST if tiene_boost_ast else 1.0) * multiplicador_ast_rival * mult_blowout * FACTOR_SESGO_AST,
                    2,
                )

                # 2. Varianzas reales con contracción bayesiana 50/50 por mercado
                std_pts = contraer_varianza_bayesiana(grp["PTS"], PRIOR_STD_PTS, 2.5)
                std_pra = contraer_varianza_bayesiana(grp["PRA"], PRIOR_STD_PRA, 3.5)
                std_reb = contraer_varianza_bayesiana(grp["REB"], PRIOR_STD_REB, 1.2)
                std_ast = contraer_varianza_bayesiana(grp["AST"], PRIOR_STD_AST, 1.2)
                std_3pt = contraer_varianza_bayesiana(grp["3PT"], PRIOR_STD_3PT, 0.8)

                usage_auto = "🚀 USAGE AUTO (+4.5%)" if tiene_boost else "🟢 NORMAL"
                estabilidad = clasificar_estabilidad(std_pts)

                registros_json.append({
                    "Version_Modelo": VERSION_MODELO,
                    "Jugador": jug_nombre,
                    "Equipo": eq_abbr,
                    "Rival": rival_label,
                    "Estado ESPN": estado_espn,
                    "Usage Auto": usage_auto,
                    "Boost_PTS_Pct": round((BOOST_PTS_PRA - 1.0) * 100, 1) if tiene_boost else 0.0,
                    "Boost_3PT_Pct": round((BOOST_3PT - 1.0) * 100, 1) if tiene_boost else 0.0,
                    "Boost_REB_Pct": round((BOOST_REB - 1.0) * 100, 1) if tiene_boost_reb else 0.0,
                    "Boost_AST_Pct": round((BOOST_AST - 1.0) * 100, 1) if tiene_boost_ast else 0.0,
                    "Min_Bajas_OUT": min_bajas_out if tiene_boost else 0.0,
                    "Dias_Descanso": dias_descanso,
                    "Es_B2B": es_b2b,
                    "Factor Defensivo": f_def,
                    "Factor 3PT Rival": f_3pt_rival,
                    "Factor Ritmo REB": f_reb_rival,
                    "Factor Ritmo AST": f_ast_rival,
                    "Total_Partido_OU": p["total_ou"],
                    "Spread": p["spread"],
                    "Spread_Abs": spread_abs,
                    "Contexto_Vegas": p["contexto_vegas"],
                    "Minutos L10": min_l10,
                    "PTS Base": pts_base,
                    "3PT Base": tpt_base,
                    "PRA Base": pra_base,
                    "REB Base": reb_base,
                    "AST Base": ast_base,
                    "PTS Raw": round(pts_raw, 2),
                    "3PT Raw": round(tpt_raw, 2),
                    "3PT Shrunk Raw": round(tpt_raw_shrunk, 2),
                    "3P% Raw": round(tpt_pct_raw * 100, 1),
                    "3P% Shrunk": round(tpt_pct_shrunk * 100, 1),
                    "PRA Raw": round(pra_raw, 2),
                    "REB Raw": round(reb_raw, 2),
                    "AST Raw": round(ast_raw, 2),
                    "Varianza (std)": std_pts,
                    "Varianza PRA (std)": std_pra,
                    "Varianza REB (std)": std_reb,
                    "Varianza AST (std)": std_ast,
                    "Varianza 3PT (std)": std_3pt,
                    "Estabilidad": estabilidad,
                    "3PA (Intentos)": tpa_prom,
                    "Fecha_Actualizacion": HOY,
                })

    if not registros_json:
        raise RuntimeError(f"No se generaron proyecciones válidas para hoy ({HOY}).")

    registros_json.sort(key=lambda x: (x["PTS Base"], x["PRA Base"]), reverse=True)

    with open("datos_nba_hoy.json", "w", encoding="utf-8") as f:
        json.dump(registros_json, f, ensure_ascii=False, indent=2)

    print(f"[OK] datos_nba_hoy.json actualizado exitosamente ({VERSION_MODELO}) para {HOY} ({len(registros_json)} jugadores).")


if __name__ == "__main__":
    ejecutar_pipeline()
