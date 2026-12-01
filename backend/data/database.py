"""
Módulo de Banco de Dados SQLite — UniAtmos
Armazena e gerencia o histórico e as previsões meteorológicas coletadas da Open-Meteo.
Localização do banco: data/weather.db (backend/data/weather.db)
"""

import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

TIMEZONE = ZoneInfo("America/Sao_Paulo")

# Cache em memória do último registro válido para evitar consultas repetidas ao disco
_cached_latest_record: dict[str, Any] | None = None
_cached_latest_time: float = 0.0
RECORD_CACHE_TTL_SECONDS: float = 30.0


def invalidate_record_cache() -> None:
    """Invalida o cache em memória para forçar nova leitura do SQLite."""
    global _cached_latest_record, _cached_latest_time
    _cached_latest_record = None
    _cached_latest_time = 0.0


def get_db_path() -> Path:
    """
    Retorna o caminho canônico do arquivo SQLite 'data/weather.db'.
    Permite sobrescrever via variável de ambiente WEATHER_DB_PATH.
    Garante compatibilidade caso executado a partir da raiz ou da pasta backend.
    """
    if env_path := os.getenv("WEATHER_DB_PATH"):
        target = Path(env_path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    # Localização canônica relativa a este arquivo (backend/data/weather.db)
    this_dir = Path(__file__).resolve().parent
    db_file = this_dir / "weather.db"
    this_dir.mkdir(parents=True, exist_ok=True)
    return db_file


@contextmanager
def get_connection():
    """
    Gerenciador de contexto para conexão com o SQLite.
    Garante abertura com WAL, chaves estrangeiras, gerenciamento de transação (commit/rollback)
    e fechamento obrigatório no finally, evitando vazamento de conexões e locks no Windows.
    """
    db_path = get_db_path()
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db() -> None:
    """
    Cria as tabelas e índices do banco SQLite caso ainda não existam.
    Executado automaticamente na inicialização do backend.
    """
    with get_connection() as conn:
        conn.executescript("""
        -- 1. Metadados e auditoria de cada coleta realizada
        CREATE TABLE IF NOT EXISTS weather_collections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            collected_at TEXT NOT NULL,
            reference_time TEXT,
            campus_id TEXT NOT NULL DEFAULT 'sorocaba',
            city TEXT NOT NULL DEFAULT 'Sorocaba',
            latitude REAL NOT NULL,
            longitude REAL NOT NULL,
            source TEXT NOT NULL DEFAULT 'open-meteo.com',
            status TEXT NOT NULL,
            error_message TEXT,
            response_time_ms REAL,
            is_valid INTEGER NOT NULL DEFAULT 1
        );

        CREATE INDEX IF NOT EXISTS idx_collections_collected_at
            ON weather_collections(collected_at DESC);
        CREATE INDEX IF NOT EXISTS idx_collections_status
            ON weather_collections(status, collected_at DESC);

        -- 2. Histórico de condições meteorológicas atuais observadas
        CREATE TABLE IF NOT EXISTS current_weather (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            collection_id INTEGER NOT NULL REFERENCES weather_collections(id) ON DELETE CASCADE,
            reference_time TEXT NOT NULL,
            temperature REAL NOT NULL,
            apparent_temperature REAL,
            relative_humidity REAL,
            wind_speed REAL,
            wind_direction REAL,
            wind_gusts REAL,
            surface_pressure REAL,
            precipitation REAL,
            rain_probability REAL,
            weather_code INTEGER,
            condition TEXT,
            condition_icon TEXT,
            is_day INTEGER,
            created_at TEXT NOT NULL,
            CONSTRAINT unq_current_collection UNIQUE (collection_id)
        );

        CREATE INDEX IF NOT EXISTS idx_current_ref_time
            ON current_weather(reference_time DESC);
        CREATE INDEX IF NOT EXISTS idx_current_collection
            ON current_weather(collection_id);

        -- 3. Previsão meteorológica diária (próximos dias)
        CREATE TABLE IF NOT EXISTS daily_forecast (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            collection_id INTEGER NOT NULL REFERENCES weather_collections(id) ON DELETE CASCADE,
            forecast_date TEXT NOT NULL,
            day_label TEXT NOT NULL,
            temp_max REAL NOT NULL,
            temp_min REAL NOT NULL,
            temp_mean REAL,
            rain_probability REAL,
            precipitation_sum REAL,
            wind_speed_max REAL,
            weather_code INTEGER,
            condition TEXT,
            CONSTRAINT unq_daily_collection_date UNIQUE (collection_id, forecast_date)
        );

        CREATE INDEX IF NOT EXISTS idx_daily_date
            ON daily_forecast(forecast_date);
        CREATE INDEX IF NOT EXISTS idx_daily_collection
            ON daily_forecast(collection_id);

        -- 4. Previsão meteorológica horária detalhada
        CREATE TABLE IF NOT EXISTS hourly_forecast (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            collection_id INTEGER NOT NULL REFERENCES weather_collections(id) ON DELETE CASCADE,
            forecast_time TEXT NOT NULL,
            forecast_date TEXT NOT NULL,
            hour INTEGER NOT NULL,
            period TEXT NOT NULL,
            temperature REAL,
            apparent_temperature REAL,
            relative_humidity REAL,
            rain_probability REAL,
            precipitation_mm REAL,
            wind_speed REAL,
            wind_gusts REAL,
            wind_direction REAL,
            weather_code INTEGER,
            condition TEXT,
            CONSTRAINT unq_hourly_collection_time UNIQUE (collection_id, forecast_time)
        );

        CREATE INDEX IF NOT EXISTS idx_hourly_time
            ON hourly_forecast(forecast_time);
        CREATE INDEX IF NOT EXISTS idx_hourly_date
            ON hourly_forecast(forecast_date, hour);
        CREATE INDEX IF NOT EXISTS idx_hourly_collection
            ON hourly_forecast(collection_id);

        -- 5. Tabela de estado global do sistema meteorológico (chave-valor)
        CREATE TABLE IF NOT EXISTS weather_system_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """)


def set_system_state(key: str, value: str) -> None:
    """Atualiza ou insere uma chave no estado global do sistema."""
    now_iso = datetime.now(TIMEZONE).isoformat()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO weather_system_state (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, str(value), now_iso),
        )


def get_system_state(key: str, default: str | None = None) -> str | None:
    """Lê um valor do estado global do sistema."""
    with get_connection() as conn:
        cursor = conn.execute(
            "SELECT value FROM weather_system_state WHERE key = ?",
            (key,),
        )
        row = cursor.fetchone()
        return row["value"] if row else default


def save_weather_collection(
    campus: dict[str, Any],
    raw_current: dict[str, Any],
    daily_records: list[dict[str, Any]],
    hourly_records: list[dict[str, Any]],
    current_mapped: dict[str, Any],
    response_time_ms: float = 0.0,
    collected_at: datetime | None = None,
) -> int:
    """
    Armazena atomicamente uma coleta meteorológica bem-sucedida e validada no SQLite.
    Garante a integridade por transação ACID.
    """
    if collected_at is None:
        collected_at = datetime.now(TIMEZONE)

    collected_at_iso = collected_at.isoformat()
    ref_time = raw_current.get("time") or collected_at.strftime("%Y-%m-%dT%H:%M")

    with get_connection() as conn:
        cursor = conn.cursor()

        # 1. Inserir metadados da coleta
        cursor.execute(
            """
            INSERT INTO weather_collections (
                collected_at, reference_time, campus_id, city,
                latitude, longitude, source, status, error_message,
                response_time_ms, is_valid
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'SUCCESS', NULL, ?, 1)
            """,
            (
                collected_at_iso,
                ref_time,
                campus.get("id", "sorocaba"),
                campus.get("city", "Sorocaba"),
                float(campus.get("lat", -23.5015)),
                float(campus.get("lon", -47.4526)),
                "open-meteo.com",
                round(response_time_ms, 2),
            ),
        )
        collection_id = cursor.lastrowid
        if not collection_id:
            raise RuntimeError("Falha ao registrar ID da coleta.")

        # 2. Inserir medição atual observada
        cursor.execute(
            """
            INSERT INTO current_weather (
                collection_id, reference_time, temperature, apparent_temperature,
                relative_humidity, wind_speed, wind_direction, wind_gusts,
                surface_pressure, precipitation, rain_probability, weather_code,
                condition, condition_icon, is_day, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                collection_id,
                ref_time,
                current_mapped.get("temperature"),
                current_mapped.get("apparentTemperature"),
                current_mapped.get("humidity"),
                current_mapped.get("windSpeed"),
                raw_current.get("wind_direction_10m"),
                raw_current.get("wind_gusts_10m"),
                raw_current.get("surface_pressure"),
                raw_current.get("precipitation", 0.0),
                current_mapped.get("rainProbability", 0),
                raw_current.get("weather_code"),
                current_mapped.get("condition"),
                current_mapped.get("conditionIcon"),
                1 if current_mapped.get("isDay") else 0,
                collected_at_iso,
            ),
        )

        # 3. Inserir previsões diárias
        for d in daily_records:
            cursor.execute(
                """
                INSERT INTO daily_forecast (
                    collection_id, forecast_date, day_label, temp_max,
                    temp_min, temp_mean, rain_probability, precipitation_sum,
                    wind_speed_max, weather_code, condition
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    collection_id,
                    d["date"],
                    d.get("day", ""),
                    d["maxTemp"],
                    d["minTemp"],
                    d.get("meanTemp"),
                    d.get("rainProbability", 0),
                    d.get("precipitationSum", 0.0),
                    d.get("windSpeedMax"),
                    d.get("weatherCode"),
                    d.get("condition", ""),
                ),
            )

        # 4. Inserir previsões horárias
        for h in hourly_records:
            cursor.execute(
                """
                INSERT INTO hourly_forecast (
                    collection_id, forecast_time, forecast_date, hour,
                    period, temperature, apparent_temperature, relative_humidity,
                    rain_probability, precipitation_mm, wind_speed, wind_gusts,
                    wind_direction, weather_code, condition
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    collection_id,
                    h["time"],
                    h["date"],
                    h["hour"],
                    h["period"],
                    h.get("temp"),
                    h.get("apparentTemp"),
                    h.get("humidity"),
                    h.get("rainProb", 0),
                    h.get("rainMm", 0.0),
                    h.get("windSpeed", 0.0),
                    h.get("windGust", 0.0),
                    h.get("windDirection"),
                    h.get("weatherCode", 0),
                    h.get("condition", ""),
                ),
            )

        # 5. Atualizar estado do sistema
        cursor.execute(
            """
            INSERT INTO weather_system_state (key, value, updated_at)
            VALUES ('last_successful_collection_id', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (str(collection_id), collected_at_iso),
        )
        cursor.execute(
            """
            INSERT INTO weather_system_state (key, value, updated_at)
            VALUES ('last_successful_at', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (collected_at_iso, collected_at_iso),
        )
        cursor.execute(
            """
            INSERT INTO weather_system_state (key, value, updated_at)
            VALUES ('last_attempt_status', 'SUCCESS', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (collected_at_iso,),
        )
        cursor.execute(
            """
            INSERT INTO weather_system_state (key, value, updated_at)
            VALUES ('last_attempt_at', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (collected_at_iso, collected_at_iso),
        )

        invalidate_record_cache()
        return collection_id


def record_collection_failure(
    campus: dict[str, Any],
    error_message: str,
    response_time_ms: float = 0.0,
) -> int:
    """
    Registra uma tentativa de coleta que falhou, preservando integralmente
    todos os dados anteriores do SQLite.
    """
    now = datetime.now(TIMEZONE)
    now_iso = now.isoformat()

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO weather_collections (
                collected_at, campus_id, city, latitude, longitude,
                source, status, error_message, response_time_ms, is_valid
            ) VALUES (?, ?, ?, ?, ?, 'open-meteo.com', 'FAILED', ?, ?, 0)
            """,
            (
                now_iso,
                campus.get("id", "sorocaba"),
                campus.get("city", "Sorocaba"),
                float(campus.get("lat", -23.5015)),
                float(campus.get("lon", -47.4526)),
                str(error_message)[:500],
                round(response_time_ms, 2),
            ),
        )
        col_id = cursor.lastrowid or 0

        cursor.execute(
            """
            INSERT INTO weather_system_state (key, value, updated_at)
            VALUES ('last_attempt_status', 'FAILED', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (now_iso,),
        )
        cursor.execute(
            """
            INSERT INTO weather_system_state (key, value, updated_at)
            VALUES ('last_attempt_at', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (now_iso, now_iso),
        )
        cursor.execute(
            """
            INSERT INTO weather_system_state (key, value, updated_at)
            VALUES ('last_error_message', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (str(error_message)[:500], now_iso),
        )

        return col_id


def get_latest_weather_record(force_refresh: bool = False) -> dict[str, Any] | None:
    """
    Recupera a última coleta meteorológica bem-sucedida e validada do SQLite,
    com todas as medições atuais, previsões diárias e previsões horárias associadas.
    Utiliza cache em memória de curta duração para eliminar I/O repetitivo no disco.
    """
    global _cached_latest_record, _cached_latest_time
    now_ts = time.time()
    if (
        not force_refresh
        and _cached_latest_record is not None
        and (now_ts - _cached_latest_time) < RECORD_CACHE_TTL_SECONDS
    ):
        return _cached_latest_record

    with get_connection() as conn:
        cursor = conn.cursor()

        # Busca a coleta válida mais recente
        cursor.execute(
            """
            SELECT id, collected_at, reference_time, campus_id, city,
                   latitude, longitude, status, response_time_ms
            FROM weather_collections
            WHERE status = 'SUCCESS' AND is_valid = 1
            ORDER BY id DESC
            LIMIT 1
            """
        )
        col = cursor.fetchone()
        if not col:
            return None

        col_id = col["id"]

        # Busca dados atuais
        cursor.execute(
            """
            SELECT * FROM current_weather WHERE collection_id = ? LIMIT 1
            """,
            (col_id,),
        )
        cur = cursor.fetchone()
        if not cur:
            return None

        # Busca previsões diárias
        cursor.execute(
            """
            SELECT * FROM daily_forecast
            WHERE collection_id = ?
            ORDER BY forecast_date ASC
            """,
            (col_id,),
        )
        daily_rows = cursor.fetchall()
        forecast = [
            {
                "date": r["forecast_date"],
                "day": r["day_label"],
                "maxTemp": round(r["temp_max"]),
                "minTemp": round(r["temp_min"]),
                "meanTemp": r["temp_mean"],
                "rainProbability": round(r["rain_probability"] or 0),
                "precipitationSum": r["precipitation_sum"] or 0.0,
                "windSpeedMax": round(r["wind_speed_max"] or 0),
                "weatherCode": r["weather_code"],
                "condition": r["condition"] or "",
            }
            for r in daily_rows
        ]

        # Busca previsões horárias
        cursor.execute(
            """
            SELECT * FROM hourly_forecast
            WHERE collection_id = ?
            ORDER BY forecast_time ASC
            """,
            (col_id,),
        )
        hourly_rows = cursor.fetchall()
        hourly = [
            {
                "time": r["forecast_time"],
                "date": r["forecast_date"],
                "hour": r["hour"],
                "period": r["period"],
                "temp": r["temperature"],
                "apparentTemp": r["apparent_temperature"],
                "humidity": r["relative_humidity"],
                "rainProb": round(r["rain_probability"] or 0),
                "rainMm": r["precipitation_mm"] or 0.0,
                "windSpeed": r["wind_speed"] or 0.0,
                "windGust": r["wind_gusts"] or 0.0,
                "windDirection": r["wind_direction"],
                "weatherCode": r["weather_code"] or 0,
                "condition": r["condition"] or "",
            }
            for r in hourly_rows
        ]

        # Converte collected_at para horário legível
        collected_at_str = col["collected_at"]
        try:
            col_dt = datetime.fromisoformat(collected_at_str)
            fetched_at = col_dt.strftime("%H:%M")
            fetched_date = col_dt.strftime("%Y-%m-%d")
        except Exception:
            fetched_at = "12:00"
            fetched_date = datetime.now(TIMEZONE).strftime("%Y-%m-%d")

        result = {
            "collectionId": col_id,
            "collectedAt": collected_at_str,
            "referenceTime": col["reference_time"],
            "city": col["city"],
            "temperature": round(cur["temperature"]),
            "apparentTemperature": round(cur["apparent_temperature"]) if cur["apparent_temperature"] is not None else round(cur["temperature"]),
            "condition": cur["condition"] or "Tempo estável",
            "conditionIcon": cur["condition_icon"] or "☀️",
            "humidity": round(cur["relative_humidity"]) if cur["relative_humidity"] is not None else 60,
            "windSpeed": round(cur["wind_speed"]) if cur["wind_speed"] is not None else 10,
            "windDirection": cur["wind_direction"],
            "windGusts": cur["wind_gusts"],
            "surfacePressure": cur["surface_pressure"],
            "precipitation": cur["precipitation"],
            "rainProbability": round(cur["rain_probability"] or (forecast[0]["rainProbability"] if forecast else 0)),
            "weatherCode": cur["weather_code"],
            "isDay": bool(cur["is_day"]),
            "forecast": forecast,
            "hourly": hourly,
            "fetchedAt": fetched_at,
            "fetchedDate": fetched_date,
        }

        _cached_latest_record = result
        _cached_latest_time = time.time()
        return result


def get_collections_audit(limit: int = 50) -> list[dict[str, Any]]:
    """Retorna o histórico das últimas coletas registradas no SQLite para auditoria."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id, collected_at, reference_time, campus_id, city,
                   source, status, error_message, response_time_ms, is_valid
            FROM weather_collections
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        )
        return [dict(row) for row in cursor.fetchall()]


def get_system_health() -> dict[str, Any]:
    """Retorna um diagnóstico completo do estado do banco e da rotina de atualização."""
    with get_connection() as conn:
        cursor = conn.cursor()

        cursor.execute("SELECT COUNT(*) AS total FROM weather_collections")
        total_collections = cursor.fetchone()["total"]

        cursor.execute(
            "SELECT COUNT(*) AS success_total FROM weather_collections WHERE status = 'SUCCESS'"
        )
        total_success = cursor.fetchone()["success_total"]

        cursor.execute(
            "SELECT COUNT(*) AS failed_total FROM weather_collections WHERE status = 'FAILED'"
        )
        total_failed = cursor.fetchone()["failed_total"]

        last_succ_at = get_system_state("last_successful_at")
        last_att_at = get_system_state("last_attempt_at")
        last_att_status = get_system_state("last_attempt_status", "UNKNOWN")
        last_err = get_system_state("last_error_message")

        return {
            "databasePath": str(get_db_path()),
            "totalCollections": total_collections,
            "totalSuccess": total_success,
            "totalFailed": total_failed,
            "lastSuccessfulAt": last_succ_at,
            "lastAttemptAt": last_att_at,
            "lastAttemptStatus": last_att_status,
            "lastErrorMessage": last_err,
        }


def prune_old_collections(days_to_keep: int = 45) -> int:
    """
    Remove coletas antigas do SQLite com mais de 'days_to_keep' dias (padrão: 45 dias)
    para evitar crescimento indefinido do banco, preservando o histórico recente para auditoria.
    O ON DELETE CASCADE configurado remove automaticamente as previsões vinculadas às coletas excluídas.
    Garante que a última coleta bem-sucedida (atual) e as previsões futuras ativas NUNCA sejam removidas.
    """
    now = datetime.now(TIMEZONE)
    cutoff = now - timedelta(days=days_to_keep)
    cutoff_iso = cutoff.isoformat()

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id FROM weather_collections WHERE status = 'SUCCESS' AND is_valid = 1 ORDER BY id DESC LIMIT 1"
        )
        row = cursor.fetchone()
        latest_valid_id = row["id"] if row else -1

        cursor.execute(
            """
            DELETE FROM weather_collections
            WHERE collected_at < ? AND id != ?
            """,
            (cutoff_iso, latest_valid_id),
        )
        deleted_count = cursor.rowcount

    if deleted_count > 0:
        set_system_state("last_pruned_at", now.isoformat())
        set_system_state("last_pruned_count", str(deleted_count))

    return deleted_count
