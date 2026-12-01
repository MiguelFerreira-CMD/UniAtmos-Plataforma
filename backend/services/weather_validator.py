"""
Módulo de Validação Meteorológica — UniAtmos
Valida rigorosamente os dados da API Open-Meteo antes do armazenamento no SQLite
e avalia a temporalidade (staleness) das informações antes da disponibilização ao Groq e ao frontend.
"""

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

TIMEZONE = ZoneInfo("America/Sao_Paulo")

# Limites físicos plausíveis para validação de integridade
MIN_TEMPERATURE_C = -50.0
MAX_TEMPERATURE_C = 60.0
MIN_HUMIDITY_PCT = 0.0
MAX_HUMIDITY_PCT = 100.0
MIN_WIND_SPEED_KMH = 0.0
MAX_WIND_SPEED_KMH = 250.0
MIN_PRESSURE_HPA = 800.0
MAX_PRESSURE_HPA = 1100.0

# Coordenadas de referência para Sorocaba-SP
EXPECTED_LAT = -23.5015
EXPECTED_LON = -47.4526
COORDINATE_TOLERANCE = 0.5


def validate_open_meteo_payload(data: Any) -> tuple[bool, str]:
    """
    Verifica se a resposta recebida da API Open-Meteo é válida, completa e consistente.
    Retorna (True, "") se válida, ou (False, "motivo do erro") caso contrário.
    """
    if not isinstance(data, dict):
        return False, "O payload da API não é um objeto JSON válido."

    # 1. Validação de localização geográfica
    lat = data.get("latitude")
    lon = data.get("longitude")
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return False, "Coordenadas geográficas ausentes ou em formato inválido."

    if (
        abs(lat - EXPECTED_LAT) > COORDINATE_TOLERANCE
        or abs(lon - EXPECTED_LON) > COORDINATE_TOLERANCE
    ):
        return False, f"Coordenadas recebidas ({lat}, {lon}) não correspondem à região de Sorocaba."

    # 2. Validação da seção 'current'
    current = data.get("current")
    if not isinstance(current, dict) or not current:
        return False, "A seção 'current' está ausente ou vazia."

    ref_time = current.get("time")
    if not isinstance(ref_time, str) or not ref_time.strip():
        return False, "Horário de referência 'current.time' ausente."

    # Validação dos valores numéricos essenciais
    temp = current.get("temperature_2m")
    if not isinstance(temp, (int, float)) or not (MIN_TEMPERATURE_C <= temp <= MAX_TEMPERATURE_C):
        return False, f"Temperatura atual fora dos limites físicos plausíveis: {temp}°C."

    humidity = current.get("relative_humidity_2m")
    if not isinstance(humidity, (int, float)) or not (MIN_HUMIDITY_PCT <= humidity <= MAX_HUMIDITY_PCT):
        return False, f"Umidade relativa atual inválida: {humidity}%."

    app_temp = current.get("apparent_temperature")
    if not isinstance(app_temp, (int, float)) or not (MIN_TEMPERATURE_C <= app_temp <= MAX_TEMPERATURE_C + 10):
        return False, f"Sensação térmica atual inválida: {app_temp}°C."

    wind_speed = current.get("wind_speed_10m")
    if not isinstance(wind_speed, (int, float)) or not (MIN_WIND_SPEED_KMH <= wind_speed <= MAX_WIND_SPEED_KMH):
        return False, f"Velocidade do vento atual inválida: {wind_speed} km/h."

    weather_code = current.get("weather_code")
    if not isinstance(weather_code, int) or weather_code < 0:
        return False, f"Código meteorológico atual inválido: {weather_code}."

    # 3. Validação da seção 'daily'
    daily = data.get("daily")
    if not isinstance(daily, dict) or not daily:
        return False, "A seção 'daily' está ausente ou vazia."

    daily_times = daily.get("time")
    daily_codes = daily.get("weather_code")
    daily_max_t = daily.get("temperature_2m_max")
    daily_min_t = daily.get("temperature_2m_min")
    daily_rain_p = daily.get("precipitation_probability_max")

    if (
        not isinstance(daily_times, list)
        or not isinstance(daily_codes, list)
        or not isinstance(daily_max_t, list)
        or not isinstance(daily_min_t, list)
        or not isinstance(daily_rain_p, list)
        or len(daily_times) == 0
    ):
        return False, "A previsão diária possui listas incompletas ou ausentes."

    n_days = len(daily_times)
    if not (len(daily_codes) >= n_days and len(daily_max_t) >= n_days and len(daily_min_t) >= n_days):
        return False, "Inconsistência no comprimento das listas de previsão diária."

    # 4. Validação da seção 'hourly'
    hourly = data.get("hourly")
    if not isinstance(hourly, dict) or not hourly:
        return False, "A seção 'hourly' está ausente ou vazia."

    h_times = hourly.get("time")
    h_temps = hourly.get("temperature_2m")
    if not isinstance(h_times, list) or not isinstance(h_temps, list) or len(h_times) == 0:
        return False, "A previsão horária possui registros ausentes ou vazios."

    return True, ""


def check_data_staleness(
    collected_at_iso: str | None,
    max_freshness_minutes: int = 45,
) -> dict[str, Any]:
    """
    Avalia a defasagem temporal das informações armazenadas no SQLite.
    Se a última coleta ocorreu há mais de max_freshness_minutes (padrão: 45 min),
    sinaliza que os dados estão desatualizados para evitar alucinações de tempo real.
    """
    now = datetime.now(TIMEZONE)

    if not collected_at_iso:
        return {
            "isStale": True,
            "ageMinutes": 999999,
            "statusLabel": "DESATUALIZADO (sem registro de coleta anterior)",
            "warning": (
                "Não existem registros meteorológicos recentes no banco de dados. "
                "Informe ao usuário que os dados em tempo real estão temporariamente indisponíveis."
            ),
        }

    try:
        col_dt = datetime.fromisoformat(collected_at_iso)
        if col_dt.tzinfo is None:
            col_dt = col_dt.replace(tzinfo=TIMEZONE)

        delta = now - col_dt
        age_minutes = max(0, int(delta.total_seconds() // 60))
        is_stale = age_minutes > max_freshness_minutes

        if is_stale:
            status_label = f"DESATUALIZADO (coletado há {age_minutes} minutos)"
            warning = (
                f"Atenção: A última coleta válida ocorreu às {col_dt.strftime('%H:%M de %d/%m/%Y')} "
                f"(há cerca de {age_minutes} minutos). Os dados refletem essa medição e NÃO representam "
                "o minuto exato atual. Informe a data e o horário do último registro ao usuário."
            )
        else:
            status_label = f"ATUALIZADO (coletado há {age_minutes} minutos)"
            warning = ""

        return {
            "isStale": is_stale,
            "ageMinutes": age_minutes,
            "statusLabel": status_label,
            "warning": warning,
            "collectedAtFormatted": col_dt.strftime("%H:%M de %d/%m/%Y"),
        }

    except Exception as exc:
        return {
            "isStale": True,
            "ageMinutes": 999999,
            "statusLabel": "DESATUALIZADO (erro ao interpretar data)",
            "warning": f"Não foi possível calcular a idade dos dados ({exc}).",
        }
