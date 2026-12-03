"""Envia leituras fictícias para testar a integração do Arduino sem a placa física."""
from __future__ import annotations

import argparse
import json
import os
import random
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
except ImportError:
    pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Simula o envio de leituras do ESP32 ao UniAtmos.")
    parser.add_argument("--url", default="http://127.0.0.1:3001/api/arduino/readings")
    parser.add_argument("--count", type=int, default=3, help="Quantidade de leituras (padrão: 3).")
    parser.add_argument("--interval", type=float, default=2.0, help="Intervalo entre envios em segundos.")
    args = parser.parse_args()
    api_key = os.getenv("ARDUINO_API_KEY", "").strip()

    for index in range(max(1, args.count)):
        payload = {
            "device_id": "uniatmos-simulador",
            "temperature_dht_c": round(random.uniform(22.0, 29.0), 1),
            "humidity_percent": round(random.uniform(45.0, 78.0), 1),
            "temperature_bmp_c": round(random.uniform(22.0, 29.0), 1),
            "pressure_hpa": round(random.uniform(930.0, 970.0), 1),
            "ldr_raw": random.randint(500, 3500),
            "ldr_percent": round(random.uniform(15.0, 90.0), 1),
            "mq135_raw": random.randint(400, 1800),
            "mq135_millivolts": random.randint(300, 1600),
            "mq135_ao_millivolts": random.randint(450, 2400),
            "mq135_warmed_up": True,
            "rain_tip_count": 12 + index,
            "rainfall_mm": round((12 + index) * 0.64, 2),
            "hx711_raw": None,
            "hx711_enabled": False,
            "dht_valid": True,
            "bmp_valid": True,
            "hx711_valid": False,
            "is_simulated": True,
        }
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["X-API-Key"] = api_key
        request = Request(args.url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        try:
            with urlopen(request, timeout=8) as response:
                body = response.read().decode("utf-8", errors="replace")
                print(f"[{index + 1}/{args.count}] HTTP {response.status}: {body}")
        except HTTPError as exc:
            print(f"[{index + 1}/{args.count}] HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')}")
            return 1
        except URLError as exc:
            print(f"Nao foi possivel acessar o backend: {exc}")
            return 1
        if index + 1 < args.count:
            time.sleep(max(0.1, args.interval))
    print("Simulacao concluida. Consulte /api/arduino/latest e /api/arduino/health.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
