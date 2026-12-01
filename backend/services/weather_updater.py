"""
Serviço de Atualização Meteorológica Automática — UniAtmos
Executa coletas periódicas na API Open-Meteo a cada 30 minutos em segundo plano,
valida os dados no Python e armazena o histórico completo no SQLite.
"""

import asyncio
import os
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo
import httpx

try:
    from backend.data.database import (
        init_db,
        save_weather_collection,
        record_collection_failure,
        get_latest_weather_record,
        set_system_state,
        get_system_state,
        prune_old_collections,
    )
    from backend.data.unip_campuses import UNIP_CAMPUSES
    from backend.services.weather_validator import (
        validate_open_meteo_payload,
        check_data_staleness,
    )
    from backend.services.weather import (
        map_wmo_code,
        format_pt_weekday_date,
        compute_clothing_recommendations,
        detect_meteorological_events,
    )
except ModuleNotFoundError:
    from data.database import (
        init_db,
        save_weather_collection,
        record_collection_failure,
        get_latest_weather_record,
        set_system_state,
        get_system_state,
        prune_old_collections,
    )
    from data.unip_campuses import UNIP_CAMPUSES
    from services.weather_validator import (
        validate_open_meteo_payload,
        check_data_staleness,
    )
    from services.weather import (
        map_wmo_code,
        format_pt_weekday_date,
        compute_clothing_recommendations,
        detect_meteorological_events,
    )

TIMEZONE = ZoneInfo("America/Sao_Paulo")

# Intervalo padrão de atualização: 30 minutos (1800 segundos)
DEFAULT_INTERVAL_SECONDS = 1800

# Permite configurar via variável de ambiente para testes rápidos em desenvolvimento
def get_update_interval_seconds() -> int:
    val = os.getenv("WEATHER_UPDATE_INTERVAL_SECONDS")
    if val:
        try:
            return max(5, int(val))
        except ValueError:
            pass
    return DEFAULT_INTERVAL_SECONDS


# Lock de concorrência para garantir que apenas um worker/tarefa atualize por vez
_update_lock = asyncio.Lock()
_scheduler_task: asyncio.Task | None = None
_is_running = False


def get_default_campus() -> dict[str, Any]:
    """Retorna o campus padrão configurado (UNIP Sorocaba)."""
    for c in UNIP_CAMPUSES:
        if c.get("id") == "sorocaba":
            return c
    return UNIP_CAMPUSES[0]


async def fetch_open_meteo_raw(campus: dict[str, Any]) -> tuple[dict[str, Any], float]:
    """
    Realiza a requisição HTTP direta à API Open-Meteo com todos os parâmetros
    solicitados (atuais, horários e diários). Retorna (dados_json, tempo_ms).
    """
    url = "https://api.open-meteo.com/v1/forecast"
    params = {
        "latitude": campus.get("lat", -23.5015),
        "longitude": campus.get("lon", -47.4526),
        "current": (
            "temperature_2m,relative_humidity_2m,apparent_temperature,"
            "weather_code,wind_speed_10m,wind_direction_10m,wind_gusts_10m,"
            "surface_pressure,precipitation,is_day"
        ),
        "daily": (
            "weather_code,temperature_2m_max,temperature_2m_min,temperature_2m_mean,"
            "precipitation_probability_max,precipitation_sum,wind_speed_10m_max"
        ),
        "hourly": (
            "temperature_2m,apparent_temperature,relative_humidity_2m,"
            "precipitation_probability,precipitation,weather_code,"
            "wind_speed_10m,wind_gusts_10m,wind_direction_10m"
        ),
        "timezone": "America/Sao_Paulo",
        "forecast_days": 8,
    }

    start_time = time.perf_counter()
    async with httpx.AsyncClient(timeout=12.0) as client:
        response = await client.get(url, params=params)
        duration_ms = (time.perf_counter() - start_time) * 1000.0

        if response.is_error:
            raise RuntimeError(f"Open-Meteo retornou HTTP {response.status_code}")

        return response.json(), duration_ms


def process_and_persist_payload(
    campus: dict[str, Any],
    raw_data: dict[str, Any],
    response_time_ms: float = 0.0,
) -> int:
    """
    Processa o payload validado da Open-Meteo e persiste no banco SQLite.
    Garante integridade e calcula eventos e diagnósticos derivados.
    """
    current = raw_data["current"]
    daily = raw_data["daily"]
    hourly = raw_data.get("hourly") or {}

    now = datetime.now(TIMEZONE)
    today_str = now.strftime("%Y-%m-%d")

    times = daily["time"]
    codes = daily["weather_code"]
    max_temps = daily["temperature_2m_max"]
    min_temps = daily["temperature_2m_min"]
    mean_temps = daily.get("temperature_2m_mean") or []
    rain_probs = daily.get("precipitation_probability_max") or []
    precip_sums = daily.get("precipitation_sum") or []
    wind_maxs = daily.get("wind_speed_10m_max") or []

    today_idx = times.index(today_str) if today_str in times else 0

    # 1. Processamento diário (Hoje + 7 dias futuros)
    daily_records = []
    forecast_idx = 0
    for idx in range(today_idx, len(times)):
        dt_str = times[idx]
        cd = int(codes[idx]) if codes[idx] is not None else 0
        mx = float(max_temps[idx]) if max_temps[idx] is not None else 25.0
        mn = float(min_temps[idx]) if min_temps[idx] is not None else 16.0
        me = float(mean_temps[idx]) if idx < len(mean_temps) and mean_temps[idx] is not None else (mx + mn) / 2
        rp = float(rain_probs[idx]) if idx < len(rain_probs) and rain_probs[idx] is not None else 0.0
        ps = float(precip_sums[idx]) if idx < len(precip_sums) and precip_sums[idx] is not None else 0.0
        wm = float(wind_maxs[idx]) if idx < len(wind_maxs) and wind_maxs[idx] is not None else 15.0

        day_label = "Hoje" if forecast_idx == 0 else format_pt_weekday_date(dt_str)
        cond_info = map_wmo_code(cd)

        daily_records.append({
            "date": dt_str,
            "day": day_label,
            "maxTemp": round(mx),
            "minTemp": round(mn),
            "meanTemp": round(me, 1),
            "rainProbability": round(max(0.0, min(100.0, rp))),
            "precipitationSum": round(ps, 1),
            "windSpeedMax": round(wm),
            "weatherCode": cd,
            "condition": cond_info["condition"],
        })
        forecast_idx += 1

    # 2. Processamento horário (hoje + 7 dias)
    cutoff_time = f"{today_str}T00:00"
    h_times = hourly.get("time") or []
    h_temps = hourly.get("temperature_2m") or []
    h_apps = hourly.get("apparent_temperature") or []
    h_hums = hourly.get("relative_humidity_2m") or []
    h_probs = hourly.get("precipitation_probability") or []
    h_precs = hourly.get("precipitation") or []
    h_codes = hourly.get("weather_code") or []
    h_winds = hourly.get("wind_speed_10m") or []
    h_gusts = hourly.get("wind_gusts_10m") or []
    h_dirs = hourly.get("wind_direction_10m") or []

    hourly_records = []
    for h_idx, t_str in enumerate(h_times):
        if t_str < cutoff_time:
            continue

        dt_part, tm_part = t_str.split("T")
        h_val = int(tm_part.split(":")[0])

        if 0 <= h_val <= 5:
            period_name = "madrugada"
        elif 6 <= h_val <= 11:
            period_name = "manhã"
        elif 12 <= h_val <= 17:
            period_name = "tarde"
        else:
            period_name = "noite"

        tmp = h_temps[h_idx] if h_idx < len(h_temps) else None
        app = h_apps[h_idx] if h_idx < len(h_apps) else None
        hum = h_hums[h_idx] if h_idx < len(h_hums) else None
        prb = h_probs[h_idx] if h_idx < len(h_probs) else 0.0
        prc = h_precs[h_idx] if h_idx < len(h_precs) else 0.0
        wcd = h_codes[h_idx] if h_idx < len(h_codes) else 0
        wsp = h_winds[h_idx] if h_idx < len(h_winds) else 0.0
        gst = h_gusts[h_idx] if h_idx < len(h_gusts) else wsp
        wdir = h_dirs[h_idx] if h_idx < len(h_dirs) else None

        hourly_records.append({
            "time": t_str,
            "date": dt_part,
            "hour": h_val,
            "period": period_name,
            "temp": round(float(tmp), 1) if tmp is not None else None,
            "apparentTemp": round(float(app), 1) if app is not None else None,
            "humidity": round(float(hum)) if hum is not None else None,
            "rainProb": round(float(prb)) if prb is not None else 0,
            "rainMm": round(float(prc), 1) if prc is not None else 0.0,
            "windSpeed": round(float(wsp), 1) if wsp is not None else 0.0,
            "windGust": round(float(gst), 1) if gst is not None else 0.0,
            "windDirection": float(wdir) if wdir is not None else None,
            "weatherCode": int(wcd) if wcd is not None else 0,
            "condition": map_wmo_code(int(wcd) if wcd is not None else 0)["condition"],
        })

    # 3. Mapeamento de condições atuais
    current_code = int(current.get("weather_code", 0))
    current_cond = map_wmo_code(current_code)
    current_temp = float(current.get("temperature_2m", 22.0))
    current_app = float(current.get("apparent_temperature", current_temp))
    current_hum = float(current.get("relative_humidity_2m", 60.0))
    current_wind = float(current.get("wind_speed_10m", 10.0))
    today_rain_prob = daily_records[0]["rainProbability"] if daily_records else 0

    current_mapped = {
        "temperature": round(current_temp),
        "apparentTemperature": round(current_app),
        "humidity": round(current_hum),
        "windSpeed": round(current_wind),
        "condition": current_cond["condition"],
        "conditionIcon": current_cond["icon"],
        "rainProbability": today_rain_prob,
        "isDay": current.get("is_day") == 1,
    }

    # Salva no banco SQLite atomicamente
    col_id = save_weather_collection(
        campus=campus,
        raw_current=current,
        daily_records=daily_records,
        hourly_records=hourly_records,
        current_mapped=current_mapped,
        response_time_ms=response_time_ms,
        collected_at=now,
    )
    return col_id


async def execute_weather_update(campus: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    Executa uma rodada completa de atualização meteorológica:
    1. Consulta a Open-Meteo.
    2. Valida os dados no Python.
    3. Persiste no SQLite.
    4. Se houver falha, registra o erro no SQLite sem apagar dados anteriores.
    """
    if campus is None:
        campus = get_default_campus()

    async with _update_lock:
        try:
            raw_payload, response_time = await fetch_open_meteo_raw(campus)

            # Validação rigorosa dos dados da API
            is_valid, validation_error = validate_open_meteo_payload(raw_payload)
            if not is_valid:
                record_collection_failure(
                    campus=campus,
                    error_message=f"Falha na validação: {validation_error}",
                    response_time_ms=response_time,
                )
                print(f"[Aviso WeatherUpdater] Dados recebidos inválidos: {validation_error}")
                return {
                    "success": False,
                    "error": validation_error,
                    "updatedAt": datetime.now(TIMEZONE).isoformat(),
                }

            # Armazena os dados validados no SQLite
            collection_id = process_and_persist_payload(
                campus=campus,
                raw_data=raw_payload,
                response_time_ms=response_time,
            )

            print(
                f"[WeatherUpdater] Atualização bem-sucedida! "
                f"Coleta #{collection_id} registrada no SQLite às {datetime.now(TIMEZONE).strftime('%H:%M:%S')}."
            )
            return {
                "success": True,
                "collectionId": collection_id,
                "updatedAt": datetime.now(TIMEZONE).isoformat(),
            }

        except Exception as exc:
            error_msg = f"Falha ao consultar Open-Meteo: {exc}"
            record_collection_failure(
                campus=campus,
                error_message=error_msg,
            )
            print(f"[Aviso WeatherUpdater] {error_msg}")
            return {
                "success": False,
                "error": error_msg,
                "updatedAt": datetime.now(TIMEZONE).isoformat(),
            }


async def weather_update_loop() -> None:
    """
    Loop assíncrono em segundo plano executado continuamente a cada 30 minutos.
    Não bloqueia as requisições do FastAPI.
    """
    global _is_running
    interval = get_update_interval_seconds()
    print(f"[WeatherUpdater] Iniciando serviço de atualização automática (intervalo: {interval}s / {interval // 60}min)...")

    # 1. Verifica se já existem dados válidos no SQLite
    latest = get_latest_weather_record()
    should_fetch_immediately = True

    if latest:
        freshness = check_data_staleness(latest.get("collectedAt"), max_freshness_minutes=30)
        if not freshness.get("isStale"):
            should_fetch_immediately = False
            print(f"[WeatherUpdater] Dados recentes encontrados no SQLite (#{latest.get('collectionId')}, coletados há {freshness.get('ageMinutes')} min).")

    if should_fetch_immediately:
        print("[WeatherUpdater] Banco vazio ou dados com mais de 30 minutos. Realizando coleta inicial...")
        await execute_weather_update()

    # 2. Loop de repetição a cada 30 minutos com limpeza diária de retenção
    last_prune_date = None
    while _is_running:
        try:
            await asyncio.sleep(interval)
            if not _is_running:
                break

            # Executa a limpeza diária de retenção do SQLite (mantendo coletas recentes de 45 dias)
            # Executa no máximo uma vez ao dia, nunca a cada 30 minutos.
            current_date = datetime.now(TIMEZONE).date()
            if last_prune_date != current_date:
                try:
                    pruned = prune_old_collections(days_to_keep=45)
                    if pruned > 0:
                        print(f"[WeatherUpdater] Retenção do SQLite: {pruned} coletas antigas (>45 dias) removidas.")
                    last_prune_date = current_date
                except Exception as prune_err:
                    print(f"[WeatherUpdater] Erro ao executar limpeza do SQLite: {prune_err}")

            print(f"[WeatherUpdater] Executando atualização periódica programada (ciclo de {interval // 60} min)...")
            await execute_weather_update()
        except asyncio.CancelledError:
            print("[WeatherUpdater] Tarefa de atualização cancelada.")
            break
        except Exception as err:
            print(f"[WeatherUpdater] Erro inesperado no loop de atualização: {err}")
            await asyncio.sleep(60)  # Aguarda 1 minuto antes de retentar em caso de crash do loop


def start_weather_updater_task() -> None:
    """Inicia o agendador em segundo plano no ciclo de vida do FastAPI."""
    global _scheduler_task, _is_running
    init_db()  # Garante criação prévia das tabelas SQLite
    set_system_state("update_interval_minutes", str(get_update_interval_seconds() // 60))

    if _scheduler_task is None or _scheduler_task.done():
        _is_running = True
        _scheduler_task = asyncio.create_task(weather_update_loop())


def stop_weather_updater_task() -> None:
    """Para o agendador de forma limpa no encerramento da aplicação."""
    global _scheduler_task, _is_running
    _is_running = False
    if _scheduler_task and not _scheduler_task.done():
        _scheduler_task.cancel()
