from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Any
import re
import unicodedata

import httpx

TIMEZONE = ZoneInfo("America/Sao_Paulo")

# Cache em memória para consultas históricas (archive-api.open-meteo.com)
archive_cache: dict[str, dict[str, Any]] = {}
archive_cache_time: dict[str, float] = {}
ARCHIVE_CACHE_TTL = 3600  # 1 hora


def map_wmo_code(code: int) -> dict[str, str]:
    if code == 0:
        return {"condition": "Céu limpo", "icon": "☀️"}
    if code == 1:
        return {"condition": "Predominantemente ensolarado", "icon": "🌤️"}
    if code == 2:
        return {"condition": "Parcialmente nublado", "icon": "⛅"}
    if code == 3:
        return {"condition": "Nublado", "icon": "☁️"}
    if code in [45, 48]:
        return {"condition": "Nevoeiro", "icon": "🌫️"}
    if code in [51, 53, 55, 56, 57]:
        return {"condition": "Garoa", "icon": "🌦️"}
    if code in [61, 63, 65, 66, 67]:
        return {"condition": "Chuva", "icon": "🌧️"}
    if code in [71, 73, 75, 77]:
        return {"condition": "Neve", "icon": "🌨️"}
    if code in [80, 81, 82, 85, 86]:
        return {"condition": "Pancadas de precipitação", "icon": "🌦️"}
    if code in [95, 96, 99]:
        return {"condition": "Tempestade com trovoadas", "icon": "⛈️"}

    return {
        "condition": "Condição meteorológica não identificada",
        "icon": "🌡️",
    }


def require_number(value: Any, field: str, default: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        if default is not None:
            return float(default)
        raise ValueError(f"Dado meteorológico ausente ou inválido: {field}")
    return float(value)


def format_pt_weekday_date(date_str: str) -> str:
    """Retorna o dia da semana em português abreviado com a data (ex: 'Sáb (14/11)')."""
    weekdays = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        wd = weekdays[dt.weekday()]
        return f"{wd} ({dt.strftime('%d/%m')})"
    except Exception:
        return date_str


def compute_clothing_recommendations(
    temperature: float,
    apparent_temperature: float,
    rain_probability: float,
    wind_speed: float,
    condition: str,
) -> dict[str, Any]:
    """
    Gera dicas dinâmicas e contextualizadas de vestimenta e preparação
    baseadas estritamente nas condições climáticas do momento em Sorocaba.
    """
    effective_temp = min(temperature, apparent_temperature) if apparent_temperature < temperature else temperature

    if effective_temp <= 17.0:
        thermal_category = "Frio"
        clothing_tip = (
            "Tempo frio em Sorocaba! Recomenda-se usar casaco mais pesado, blusa de frio, "
            "calça e roupas quentes para se proteger das baixas temperaturas."
        )
    elif effective_temp >= 25.0:
        thermal_category = "Calor"
        clothing_tip = (
            "Calor em Sorocaba! O ideal são roupas leves, frescas e confortáveis "
            "(como camiseta, bermuda ou saia). Mantenha-se bem hidratado."
        )
    else:
        thermal_category = "Ameno/Morno"
        clothing_tip = (
            "Clima ameno e agradável em Sorocaba. Roupas intermediárias e confortáveis "
            "(calça leve e camiseta) são ideais. Se for voltar tarde, vale levar uma jaqueta leve ou suéter caso esfrie."
        )

    cond_lower = condition.lower()
    has_rain_keywords = any(k in cond_lower for k in ["chuva", "garoa", "tempestade", "pancada", "precipitação"])
    if rain_probability >= 40 or has_rain_keywords:
        rain_tip = "Atenção: probabilidade de chuva considerável. Leve guarda-chuva ou capa de chuva e redobre o cuidado ao sair."
    else:
        rain_tip = "Baixa chance de chuva no momento; guarda-chuva dispensável para a maioria das atividades."

    if wind_speed >= 20.0:
        wind_tip = f"Vento intenso registrado ({round(wind_speed)} km/h). Um casaco corta-vento pode ser útil, e tenha atenção com objetos soltos na rua."
    else:
        wind_tip = "Ventos calmos e amenos."

    summary = f"{clothing_tip} {rain_tip} {wind_tip}"

    return {
        "thermalCategory": thermal_category,
        "clothingTip": clothing_tip,
        "rainTip": rain_tip,
        "windTip": wind_tip,
        "summary": summary,
    }


def compute_weather_analytics(
    past_days: list[dict[str, Any]],
    forecast_days: list[dict[str, Any]],
    today_str: str,
) -> dict[str, Any]:
    """
    Calcula métricas analíticas e comparativas precisas entre diferentes períodos:
    - Semana passada vs esta semana
    - Recorde do mês atual (dia mais quente e dia mais frio)
    - Tendência de temperatura para os próximos dias
    """
    current_month_prefix = today_str[:7]  # ex: '2026-11'

    last_week_days = past_days[-7:] if len(past_days) >= 7 else past_days
    this_week_days = forecast_days[:7]

    last_week_max_temps = [d["maxTemp"] for d in last_week_days if d.get("maxTemp") is not None]
    last_week_min_temps = [d["minTemp"] for d in last_week_days if d.get("minTemp") is not None]
    last_week_means = [d.get("meanTemp", (d["maxTemp"] + d["minTemp"]) / 2) for d in last_week_days if d.get("maxTemp") is not None]

    this_week_max_temps = [d["maxTemp"] for d in this_week_days if d.get("maxTemp") is not None]
    this_week_min_temps = [d["minTemp"] for d in this_week_days if d.get("minTemp") is not None]
    this_week_means = [d.get("meanTemp", (d["maxTemp"] + d["minTemp"]) / 2) for d in this_week_days if d.get("maxTemp") is not None]

    last_week_avg_max = round(sum(last_week_max_temps) / len(last_week_max_temps), 1) if last_week_max_temps else None
    last_week_avg_min = round(sum(last_week_min_temps) / len(last_week_min_temps), 1) if last_week_min_temps else None
    last_week_avg_mean = round(sum(last_week_means) / len(last_week_means), 1) if last_week_means else None

    this_week_avg_max = round(sum(this_week_max_temps) / len(this_week_max_temps), 1) if this_week_max_temps else None
    this_week_avg_min = round(sum(this_week_min_temps) / len(this_week_min_temps), 1) if this_week_min_temps else None
    this_week_avg_mean = round(sum(this_week_means) / len(this_week_means), 1) if this_week_means else None

    week_comparison_text = "Sem dados suficientes para comparação semanal completa."
    if this_week_avg_max is not None and last_week_avg_max is not None:
        diff_max = round(this_week_avg_max - last_week_avg_max, 1)
        if diff_max >= 1.5:
            week_comparison_text = (
                f"Esta semana vai ser mais quente que a semana passada: a média prevista de máxima para esta semana "
                f"é de {this_week_avg_max}°C, contra {last_week_avg_max}°C observados na semana passada (alta de {abs(diff_max)}°C)."
            )
        elif diff_max <= -1.5:
            week_comparison_text = (
                f"Esta semana vai ser mais fria que a semana passada: a média de máxima para esta semana "
                f"é de {this_week_avg_max}°C, enquanto a semana passada teve média de máxima de {last_week_avg_max}°C (queda de {abs(diff_max)}°C)."
            )
        else:
            week_comparison_text = (
                f"As temperaturas desta semana serão semelhantes às da semana passada: máxima média prevista de {this_week_avg_max}°C, "
                f"em comparação aos {last_week_avg_max}°C da semana passada."
            )

    current_month_days = [d for d in past_days + forecast_days if str(d.get("date", "")).startswith(current_month_prefix)]
    hottest_day_this_month = None
    coldest_day_this_month = None

    if current_month_days:
        hottest = max(current_month_days, key=lambda d: d.get("maxTemp", -999))
        coldest = min(current_month_days, key=lambda d: d.get("minTemp", 999))

        hottest_day_this_month = {
            "date": hottest.get("date"),
            "day": hottest.get("day"),
            "maxTemp": hottest.get("maxTemp"),
        }
        coldest_day_this_month = {
            "date": coldest.get("date"),
            "day": coldest.get("day"),
            "minTemp": coldest.get("minTemp"),
        }

    trend_text = "A temperatura deve permanecer relativamente estável nos próximos dias."
    if len(forecast_days) >= 4:
        early_max = sum(d["maxTemp"] for d in forecast_days[:2]) / 2
        late_max = sum(d["maxTemp"] for d in forecast_days[2:5]) / len(forecast_days[2:5])
        diff_trend = round(late_max - early_max, 1)

        if diff_trend >= 2.0:
            trend_text = (
                f"A temperatura vai aumentar nos próximos dias. As máximas sobem de cerca de {round(early_max)}°C "
                f"no início para aproximadamente {round(late_max)}°C ao longo da semana."
            )
        elif diff_trend <= -2.0:
            trend_text = (
                f"A temperatura vai diminuir nos próximos dias. As máximas caem de cerca de {round(early_max)}°C "
                f"para em torno de {round(late_max)}°C ao longo dos próximos dias."
            )

    return {
        "lastWeek": {
            "avgMax": last_week_avg_max,
            "avgMin": last_week_avg_min,
            "avgMean": last_week_avg_mean,
            "daysCount": len(last_week_days),
        },
        "thisWeek": {
            "avgMax": this_week_avg_max,
            "avgMin": this_week_avg_min,
            "avgMean": this_week_avg_mean,
            "daysCount": len(this_week_days),
        },
        "weekComparisonSummary": week_comparison_text,
        "hottestDayThisMonth": hottest_day_this_month,
        "coldestDayThisMonth": coldest_day_this_month,
        "temperatureTrendNextDays": trend_text,
    }


def detect_meteorological_events(
    forecast_days: list[dict[str, Any]],
    hourly_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    Identifica eventos meteorológicos relevantes para os próximos 7 dias em Sorocaba:
    - Ventos: rajadas fortes, ventania, aumentos bruscos de velocidade
    - Chuvas: tempestades, temporais, chuvas persistentes, acumulados elevados
    - Temperatura: ondas de calor, frentes frias / queda brusca de temperatura
    """
    events: list[dict[str, Any]] = []

    # Agrupa registros horários por data
    hourly_by_date: dict[str, list[dict[str, Any]]] = {}
    for h in hourly_records:
        d = h.get("date", "")
        if d:
            hourly_by_date.setdefault(d, []).append(h)

    # 1. Análise de Ventos e Fenômenos Relacionados
    for f in forecast_days[:7]:
        date_str = f.get("date", "")
        day_label = f.get("day", "")
        day_hours = hourly_by_date.get(date_str, [])

        if not day_hours:
            continue

        max_gust = max((h.get("windGust", 0) for h in day_hours), default=0)
        max_speed = max((h.get("windSpeed", 0) for h in day_hours), default=0)

        # Horário(s) de pico do vento
        peak_hours = [h.get("hour") for h in day_hours if h.get("windGust", 0) >= max_gust - 3]
        peak_str = f"entre {min(peak_hours)}h e {max(peak_hours) + 1}h" if peak_hours else "ao longo do dia"

        if max_gust >= 55:
            events.append({
                "category": "Vento",
                "title": "Alerta de ventania e rajadas severas",
                "date": date_str,
                "day": day_label,
                "peakPeriod": peak_str,
                "intensity": f"Rajadas de até {max_gust} km/h (vento médio de {max_speed} km/h)",
                "description": (
                    f"Previsão de rajadas muito fortes atingindo até {max_gust} km/h em Sorocaba. "
                    "Condição que pode comprometer deslocamentos ao ar livre, dificultar caminhadas e causar queda de galhos."
                ),
            })
        elif max_gust >= 40:
            events.append({
                "category": "Vento",
                "title": "Previsão de rajadas de vento fortes",
                "date": date_str,
                "day": day_label,
                "peakPeriod": peak_str,
                "intensity": f"Rajadas de até {max_gust} km/h (vento médio de {max_speed} km/h)",
                "description": (
                    f"Aumento significativo na velocidade do vento ({peak_str}), com rajadas de até {max_gust} km/h. "
                    "Recomenda-se atenção durante caminhadas e deslocamentos no entorno do campus."
                ),
            })

    # 2. Análise de Chuvas e Tempestades
    for f in forecast_days[:7]:
        date_str = f.get("date", "")
        day_label = f.get("day", "")
        day_hours = hourly_by_date.get(date_str, [])

        if not day_hours:
            continue

        # Verifica códigos WMO de tempestade (95, 96, 99)
        storm_hours = [h for h in day_hours if h.get("weatherCode") in [95, 96, 99]]
        if storm_hours:
            h_times = [h.get("hour") for h in storm_hours]
            p_str = f"por volta das {min(h_times)}h às {max(h_times) + 1}h" if h_times else "no período da tarde/noite"
            events.append({
                "category": "Chuva",
                "title": "Possibilidade de tempestades e trovoadas",
                "date": date_str,
                "day": day_label,
                "peakPeriod": p_str,
                "intensity": "Instabilidade atmosférica moderada a forte",
                "description": (
                    f"Condições favoráveis para ocorrência de temporais com raios e trovoadas ({p_str}). "
                    "Risco de pancadas fortes repentinas e rajadas de vento associadas."
                ),
            })

        # Chuva forte e acumulado elevado
        max_rain_hour = max((h.get("rainMm", 0.0) for h in day_hours), default=0.0)
        daily_rain_sum = f.get("precipitationSum", 0.0)
        if max_rain_hour >= 8.0 or (isinstance(daily_rain_sum, (int, float)) and daily_rain_sum >= 20.0):
            events.append({
                "category": "Chuva",
                "title": "Previsão de chuva forte e acumulado elevado",
                "date": date_str,
                "day": day_label,
                "intensity": f"Volume previsto de até {max_rain_hour} mm/h (acumulado diário estimado em {daily_rain_sum} mm)",
                "description": (
                    "Previsão de precipitação intensa em Sorocaba. Pode causar pontos de alagamento transitórios "
                    "e tráfego lento na saída da faculdade e principais avenidas."
                ),
            })

        # Chuvas persistentes (várias horas seguidas)
        rainy_consecutive = 0
        max_consecutive = 0
        for h in day_hours:
            if h.get("rainMm", 0.0) >= 0.4 or h.get("rainProb", 0) >= 60:
                rainy_consecutive += 1
                max_consecutive = max(max_consecutive, rainy_consecutive)
            else:
                rainy_consecutive = 0

        if max_consecutive >= 5:
            events.append({
                "category": "Chuva",
                "title": "Chuva persistente e contínua",
                "date": date_str,
                "day": day_label,
                "intensity": f"Cerca de {max_consecutive} horas consecutivas com chuva ativa",
                "description": "Período prolongado de tempo chuvoso contínuo ao longo do dia, exigindo guarda-chuva permanente.",
            })

    # 3. Análise de Temperatura e Fenômenos Relacionados
    for idx, f in enumerate(forecast_days[:7]):
        date_str = f.get("date", "")
        day_label = f.get("day", "")
        max_t = f.get("maxTemp")
        min_t = f.get("minTemp")

        # Queda brusca de temperatura (Frente fria)
        if idx > 0:
            prev_max = forecast_days[idx - 1].get("maxTemp")
            if max_t is not None and prev_max is not None:
                drop = round(prev_max - max_t, 1)
                if drop >= 5.0:
                    events.append({
                        "category": "Temperatura",
                        "title": "Queda brusca de temperatura (frente fria)",
                        "date": date_str,
                        "day": day_label,
                        "intensity": f"Declínio de {drop}°C na máxima (de {prev_max}°C para {max_t}°C)",
                        "description": (
                            f"Entrada de massa de ar frio provocando declínio térmico acentuado em relação ao dia anterior. "
                            "Recomenda-se separar agasalhos mais quentes para a mudança repentina de clima."
                        ),
                    })

        # Calor intenso / Onda de calor
        if max_t is not None and max_t >= 32:
            events.append({
                "category": "Temperatura",
                "title": "Calor intenso / Temperaturas muito elevadas",
                "date": date_str,
                "day": day_label,
                "intensity": f"Máxima prevista de {max_t}°C",
                "description": (
                    f"Temperaturas significativamente altas para Sorocaba ({max_t}°C) com sensação térmica elevada. "
                    "Recomenda-se hidratação abundante, proteção solar e vestimentas bem leves."
                ),
            })

    return events


def resolve_requested_time_window(
    message: str,
    now: datetime,
    forecast_days: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """
    Identifica na pergunta do usuário a data e o período horário solicitados
    (ex: 'amanhã à noite', 'terça-feira à noite', 'hoje de tarde', 'em qual horário vai parar de chover').
    Retorna a data correspondente, período do dia e intervalo de horas.
    """
    text = message.lower()
    norm = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")

    # Mapeamento dos dias da semana em português
    weekdays_map = {
        "segunda": 0, "seg": 0,
        "terca": 1, "ter": 1,
        "quarta": 2, "qua": 2,
        "quinta": 3, "qui": 3,
        "sexta": 4, "sex": 4,
        "sabado": 5, "sab": 5,
        "domingo": 6, "dom": 6,
    }

    target_date: str | None = None
    target_day_label: str = "Hoje"

    # 1. Identificação da data solicitada
    if re.search(r"\bdepois de amanha\b", norm):
        target_dt = now + timedelta(days=2)
        target_date = target_dt.strftime("%Y-%m-%d")
        target_day_label = f"Depois de amanhã ({target_dt.strftime('%d/%m')})"
    elif re.search(r"\bamanha\b", norm):
        target_dt = now + timedelta(days=1)
        target_date = target_dt.strftime("%Y-%m-%d")
        target_day_label = f"Amanhã ({target_dt.strftime('%d/%m')})"
    elif re.search(r"\banteontem\b", norm):
        target_dt = now - timedelta(days=2)
        target_date = target_dt.strftime("%Y-%m-%d")
        target_day_label = f"Anteontem ({target_dt.strftime('%d/%m')})"
    elif re.search(r"\bontem\b", norm):
        target_dt = now - timedelta(days=1)
        target_date = target_dt.strftime("%Y-%m-%d")
        target_day_label = f"Ontem ({target_dt.strftime('%d/%m')})"
    elif re.search(r"\bhoje\b", norm) or re.search(r"\bagora\b", norm):
        target_date = now.strftime("%Y-%m-%d")
        target_day_label = f"Hoje ({now.strftime('%d/%m')})"
    else:
        # Verifica se mencionou um dia da semana específico (ex: 'terça-feira', 'próxima terça')
        for wd_name, wd_idx in weekdays_map.items():
            if re.search(rf"\b{wd_name}(?:-feira)?\b", norm):
                days_ahead = (wd_idx - now.weekday()) % 7
                if days_ahead == 0 and "proxim" in norm:
                    days_ahead = 7
                elif days_ahead == 0 and now.hour >= 20:
                    days_ahead = 7
                target_dt = now + timedelta(days=days_ahead)
                target_date = target_dt.strftime("%Y-%m-%d")
                wd_cap = ["Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo"][target_dt.weekday()]
                target_day_label = f"{wd_cap} ({target_dt.strftime('%d/%m')})"
                break

    if not target_date:
        # Se não especificou dia, assume hoje ou amanhã dependendo do contexto da pergunta
        if any(k in norm for k in ["sair", "ir embora", "faculdade", "unip", "deslocamento", "noite"]):
            if now.hour >= 21:
                target_dt = now + timedelta(days=1)
                target_date = target_dt.strftime("%Y-%m-%d")
                target_day_label = f"Amanhã ({target_dt.strftime('%d/%m')})"
            else:
                target_date = now.strftime("%Y-%m-%d")
                target_day_label = f"Hoje ({now.strftime('%d/%m')})"
        else:
            return None

    # 2. Identificação do período do dia solicitado
    period_name = "dia todo"
    hours_range = list(range(0, 24))

    if re.search(r"\b(?:noite|a noite|noturno|sair da faculdade|ir embora)\b", norm):
        period_name = "noite"
        hours_range = list(range(18, 24))
    elif re.search(r"\b(?:tarde|a tarde|vespertino)\b", norm):
        period_name = "tarde"
        hours_range = list(range(12, 18))
    elif re.search(r"\b(?:manha|de manha|matutino)\b", norm):
        period_name = "manhã"
        hours_range = list(range(6, 12))
    elif re.search(r"\b(?:madrugada|de madrugada)\b", norm):
        period_name = "madrugada"
        hours_range = list(range(0, 6))

    return {
        "date": target_date,
        "dayLabel": target_day_label,
        "periodName": period_name,
        "hoursRange": hours_range,
    }


def build_hourly_displacement_diagnostic(
    hourly_records: list[dict[str, Any]],
    time_window: dict[str, Any],
) -> str:
    """
    Gera um diagnóstico analítico e detalhado por hora para deslocamento e segurança
    no entorno do campus da UNIP Sorocaba (Lat: -23.5015, Lon: -47.4526).
    """
    date_str = time_window["date"]
    day_label = time_window["dayLabel"]
    period_name = time_window["periodName"]
    hours_range = time_window["hoursRange"]

    # Filtra os registros que correspondem à data e ao período selecionado
    matching_hours = [
        h for h in hourly_records
        if h.get("date") == date_str and h.get("hour") in hours_range
    ]

    if not matching_hours:
        return f"Não há dados horários suficientes arquivados para {day_label} no período da {period_name}."

    # Tabela descritiva hora a hora
    hour_lines = []
    dry_hours = []
    rainy_hours = []

    for h in matching_hours:
        hr = h.get("hour")
        temp = h.get("temp")
        app_t = h.get("apparentTemp")
        r_prob = h.get("rainProb", 0)
        r_mm = round(float(h.get("rainMm", 0.0)), 1)
        w_spd = round(float(h.get("windSpeed", 0)), 1)
        w_gst = round(float(h.get("windGust", w_spd)), 1)
        cond = h.get("condition", "")

        is_dry = r_prob < 30 and r_mm < 0.2
        if is_dry:
            dry_hours.append(hr)
        else:
            rainy_hours.append(hr)

        hour_lines.append(
            f"  * {hr:02d}:00 — {temp}°C (sensação {app_t}°C) | Chuva: {r_prob}% ({r_mm} mm) | "
            f"Vento: {w_spd} km/h (rajadas de {w_gst} km/h) | {cond}"
        )

    hour_table = "\n".join(hour_lines)

    # Análise de chuva e melhor janela para ir embora sem se molhar
    rain_diagnostic = ""
    if not rainy_hours:
        rain_diagnostic = (
            f"Tempo firme sem previsão de chuva significativa durante o período da {period_name} "
            f"em {day_label}. Deslocamento seguro e favorável para sair em qualquer horário."
        )
    elif not dry_hours:
        rain_diagnostic = (
            f"Previsão de chuva frequente ou contínua ao longo de todo o período da {period_name}. "
            "Recomenda-se uso indispensável de guarda-chuva ou capa e atenção no trânsito."
        )
    else:
        dry_str = ", ".join(f"{hr:02d}h" for hr in dry_hours)
        rain_diagnostic = (
            f"Intervalo mais favorável para deslocamento sem chuva: por volta de {dry_str}, "
            "quando a probabilidade e o volume de chuva caem significativamente."
        )

    # Análise de ventos e rajadas
    max_gust = round(float(max((h.get("windGust", 0) for h in matching_hours), default=0)), 1)
    max_speed = round(float(max((h.get("windSpeed", 0) for h in matching_hours), default=0)), 1)
    peak_wind_hours = [h.get("hour") for h in matching_hours if round(float(h.get("windGust", 0)), 1) == max_gust]
    peak_hour_str = f"{peak_wind_hours[0]:02d}h" if peak_wind_hours else "ao longo do período"

    if max_gust >= 45:
        wind_diagnostic = (
            f"Atenção para rajadas de vento intensas de até {max_gust} km/h por volta das {peak_hour_str} "
            f"(vento médio de {max_speed} km/h). Condição desfavorável que pode dificultar o uso de guarda-chuva e caminhadas."
        )
    elif max_gust >= 30:
        wind_diagnostic = (
            f"Ventos moderados com rajadas alcançando até {max_gust} km/h por volta das {peak_hour_str}. "
            "Deslocamento a pé seguro, porém pode virar sombrinhas ou causar desconforto temporário."
        )
    else:
        wind_diagnostic = f"Ventos calmos e seguros para deslocamento (velocidade máxima de {max_speed} km/h, rajadas de {max_gust} km/h)."

    return (
        f"• DETALHAMENTO HORÁRIO LOCAL — CAMPUS UNIP SOROCABA ({day_label} [{date_str}] - Período: {period_name.upper()}):\n"
        f"{hour_table}\n\n"
        f"• Diagnóstico de Deslocamento e Chuva: {rain_diagnostic}\n"
        f"• Diagnóstico de Vento e Segurança: {wind_diagnostic}\n"
    )


async def fetch_campus_weather(campus: dict) -> dict:
    url = "https://api.open-meteo.com/v1/forecast"

    # Coordenadas do campus UNIP Sorocaba (lat: -23.5015, lon: -47.4526)
    # Inclui 'hourly' com rajadas, precipitação horária e códigos WMO
    params = {
        "latitude": campus["lat"],
        "longitude": campus["lon"],
        "current": (
            "temperature_2m,relative_humidity_2m,apparent_temperature,"
            "weather_code,wind_speed_10m,is_day"
        ),
        "daily": (
            "weather_code,temperature_2m_max,temperature_2m_min,temperature_2m_mean,"
            "precipitation_probability_max,precipitation_sum,wind_speed_10m_max"
        ),
        "hourly": (
            "temperature_2m,apparent_temperature,precipitation_probability,"
            "precipitation,weather_code,wind_speed_10m,wind_gusts_10m"
        ),
        "timezone": "America/Sao_Paulo",
        "past_days": 31,
        "forecast_days": 8,
    }

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            response = await client.get(url, params=params)

            if response.is_error:
                raise RuntimeError(
                    f"A Open-Meteo retornou o status {response.status_code}."
                )

            data = response.json()

        current = data.get("current")
        daily = data.get("daily")

        if not current or not daily:
            raise ValueError("A resposta da Open-Meteo está incompleta.")

        temperature = require_number(
            current.get("temperature_2m"),
            "temperatura atual",
        )
        apparent_temperature = require_number(
            current.get("apparent_temperature"),
            "sensação térmica",
        )
        humidity = require_number(
            current.get("relative_humidity_2m"),
            "umidade relativa",
        )
        wind_speed = require_number(
            current.get("wind_speed_10m"),
            "velocidade do vento",
        )
        weather_code = require_number(
            current.get("weather_code"),
            "código meteorológico atual",
        )
        is_day_value = require_number(
            current.get("is_day"),
            "indicador de dia",
        )

        times = daily.get("time")
        codes = daily.get("weather_code")
        max_temps = daily.get("temperature_2m_max")
        min_temps = daily.get("temperature_2m_min")
        mean_temps = daily.get("temperature_2m_mean") or []
        rain_probabilities = daily.get("precipitation_probability_max")
        precipitation_sums = daily.get("precipitation_sum") or []
        wind_speeds_max = daily.get("wind_speed_10m_max") or []

        if (
            not times
            or codes is None
            or max_temps is None
            or min_temps is None
            or rain_probabilities is None
            or len(codes) < len(times)
            or len(max_temps) < len(times)
            or len(min_temps) < len(times)
            or len(rain_probabilities) < len(times)
        ):
            raise ValueError("A previsão diária está incompleta.")

        now = datetime.now(TIMEZONE)
        today_str = now.strftime("%Y-%m-%d")

        today_idx = times.index(today_str) if today_str in times else max(0, len(times) - 8)

        # Monta o histórico dos últimos 31 dias passados
        past_days_records = []
        for idx in range(today_idx):
            dt_str = times[idx]
            cd = require_number(codes[idx], f"código de {dt_str}", 0)
            mx = require_number(max_temps[idx], f"máxima de {dt_str}", 20)
            mn = require_number(min_temps[idx], f"mínima de {dt_str}", 15)
            me = float(mean_temps[idx]) if idx < len(mean_temps) and mean_temps[idx] is not None else (mx + mn) / 2
            pr = float(precipitation_sums[idx]) if idx < len(precipitation_sums) and precipitation_sums[idx] is not None else 0.0

            past_days_records.append({
                "date": dt_str,
                "day": format_pt_weekday_date(dt_str),
                "maxTemp": round(mx),
                "minTemp": round(mn),
                "meanTemp": round(me, 1),
                "rainSum": round(pr, 1),
                "condition": map_wmo_code(int(cd))["condition"],
            })

        # Monta a previsão diária estritamente a partir de HOJE (índice 0 = Hoje)
        forecast = []
        forecast_idx = 0
        for idx in range(today_idx, len(times)):
            dt_str = times[idx]
            daily_code = require_number(codes[idx], f"código de {dt_str}", 0)
            max_temp = require_number(max_temps[idx], f"máxima de {dt_str}", 20)
            min_temp = require_number(min_temps[idx], f"mínima de {dt_str}", 15)
            rain_prob = require_number(rain_probabilities[idx], f"chuva de {dt_str}", 0)
            mean_temp = float(mean_temps[idx]) if idx < len(mean_temps) and mean_temps[idx] is not None else (max_temp + min_temp) / 2
            precip_sum = float(precipitation_sums[idx]) if idx < len(precipitation_sums) and precipitation_sums[idx] is not None else 0.0
            wind_max = float(wind_speeds_max[idx]) if idx < len(wind_speeds_max) and wind_speeds_max[idx] is not None else wind_speed

            day_label = "Hoje" if forecast_idx == 0 else format_pt_weekday_date(dt_str)

            forecast.append({
                "date": dt_str,
                "day": day_label,
                "maxTemp": round(max_temp),
                "minTemp": round(min_temp),
                "meanTemp": round(mean_temp, 1),
                "condition": map_wmo_code(int(daily_code))["condition"],
                "rainProbability": round(max(0, min(100, rain_prob))),
                "precipitationSum": round(precip_sum, 1),
                "windSpeedMax": round(wind_max),
            })
            forecast_idx += 1

        if not forecast:
            raise ValueError("Não foi possível obter a previsão para hoje.")

        # Processa dados horários para os próximos 8 dias (hoje + 7 dias de previsão)
        hourly_records = []
        hourly_data = data.get("hourly") or {}
        h_times = hourly_data.get("time", [])
        h_temps = hourly_data.get("temperature_2m", [])
        h_apps = hourly_data.get("apparent_temperature", [])
        h_probs = hourly_data.get("precipitation_probability", [])
        h_precips = hourly_data.get("precipitation", [])
        h_codes = hourly_data.get("weather_code", [])
        h_winds = hourly_data.get("wind_speed_10m", [])
        h_gusts = hourly_data.get("wind_gusts_10m", [])

        cutoff_time = f"{today_str}T00:00"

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
            app_t = h_apps[h_idx] if h_idx < len(h_apps) else None
            pr_prob = h_probs[h_idx] if h_idx < len(h_probs) else 0
            pr_mm = h_precips[h_idx] if h_idx < len(h_precips) else 0.0
            cd = h_codes[h_idx] if h_idx < len(h_codes) else 0
            ws = h_winds[h_idx] if h_idx < len(h_winds) else 0.0
            wg = h_gusts[h_idx] if h_idx < len(h_gusts) else ws

            hourly_records.append({
                "time": t_str,
                "date": dt_part,
                "hour": h_val,
                "period": period_name,
                "temp": round(float(tmp), 1) if tmp is not None else None,
                "apparentTemp": round(float(app_t), 1) if app_t is not None else None,
                "rainProb": round(float(pr_prob)) if pr_prob is not None else 0,
                "rainMm": round(float(pr_mm), 1) if pr_mm is not None else 0.0,
                "windSpeed": round(float(ws)) if ws is not None else 0,
                "windGust": round(float(wg)) if wg is not None else 0,
                "weatherCode": int(cd) if cd is not None else 0,
                "condition": map_wmo_code(int(cd))["condition"] if cd is not None else "",
            })

        current_condition = map_wmo_code(int(weather_code))

        # Analítica comparativa de períodos
        analytics = compute_weather_analytics(
            past_days=past_days_records,
            forecast_days=forecast,
            today_str=today_str,
        )

        # Identificação de eventos meteorológicos para os próximos 7 dias
        detected_events = detect_meteorological_events(
            forecast_days=forecast,
            hourly_records=hourly_records,
        )

        # Recomendações de vestimenta
        clothing_recommendation = compute_clothing_recommendations(
            temperature=temperature,
            apparent_temperature=apparent_temperature,
            rain_probability=forecast[0]["rainProbability"],
            wind_speed=wind_speed,
            condition=current_condition["condition"],
        )

        return {
            "temperature": round(temperature),
            "apparentTemperature": round(apparent_temperature),
            "condition": current_condition["condition"],
            "conditionIcon": current_condition["icon"],
            "humidity": round(humidity),
            "windSpeed": round(wind_speed),
            "rainProbability": forecast[0]["rainProbability"],
            "isDay": is_day_value == 1,
            "forecast": forecast,
            "hourly": hourly_records,
            "events": detected_events,
            "history_30d": past_days_records,
            "analytics": analytics,
            "clothingRecommendation": clothing_recommendation,
            "fetchedAt": now.strftime("%H:%M"),
            "fetchedDate": today_str,
        }

    except Exception as error:
        print(
            f"Falha ao consultar a Open-Meteo para "
            f"{campus.get('city', 'campus')}: {error}"
        )

        raise RuntimeError(
            "Não foi possível obter os dados meteorológicos neste momento."
        ) from error
