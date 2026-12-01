import sys
import os
sys.path.insert(0, r"c:\Users\User\Downloads\UniAtmos-Plataforma-main")

from datetime import datetime
from zoneinfo import ZoneInfo
from backend.data.database import init_db, get_latest_weather_record
from backend.services.weather import build_weather_response_from_db
from backend.main import (
    weather_context,
    detect_temporal_scope,
    is_weather_data_or_forecast_query,
    detect_chart_topics,
    TIMEZONE,
)

init_db()
latest = get_latest_weather_record()
weather = build_weather_response_from_db(latest) if latest else None

assert weather is not None, "Weather data must be available in SQLite"

test_questions = [
    (1, "Vai chover hoje?", "today", True),
    (2, "Está chovendo agora?", "now", True),
    (3, "Vai chover nas próximas horas?", "next_hours", True),
    (4, "Vai chover amanhã?", "tomorrow", True),
    (5, "Como estará o tempo hoje à noite?", "next_hours", True),
    (6, "Qual a temperatura atual?", "now", True),
    (7, "Vai fazer frio amanhã?", "tomorrow", True),
    (8, "Preciso levar guarda-chuva hoje?", "today", True),
    (9, "Vai chover daqui a 30 minutos?", "now", True),
    (10, "Como estará o tempo nos próximos três dias?", "future_days", True),
]

now = datetime.now(TIMEZONE)
now_hour = now.hour

print("=" * 80)
print(f"VERIFICAÇÃO DOS 10 TESTES OBRIGATÓRIOS (Horário de teste: {now.strftime('%H:%M:%S %d/%m/%Y')})")
print("=" * 80)

all_passed = True

for idx, q, expected_scope, expect_weather_query in test_questions:
    scope = detect_temporal_scope(q)
    is_data_q = is_weather_data_or_forecast_query(q)
    chart_topics = detect_chart_topics(q)
    ctx = weather_context(weather, message=q)
    ctx_len = len(ctx)

    # Verificação de vazamento de horas passadas de hoje
    has_past_hour_leak = False
    if scope in ("today", "now", "next_hours") and now_hour > 1:
        # Verifica se alguma hora anterior à atual (ex: 01:00, 02:00 até now_hour - 1) aparece no diagnóstico de horas
        for past_h in range(0, now_hour):
            leak_token = f"*{past_h:02d}:00"
            if leak_token in ctx.replace(" ", ""):
                has_past_hour_leak = True
                break

    scope_ok = (scope == expected_scope)
    data_q_ok = (is_data_q == expect_weather_query)
    no_leak_ok = not has_past_hour_leak
    compact_ok = (ctx_len < 2500)

    test_passed = scope_ok and data_q_ok and no_leak_ok and compact_ok
    if not test_passed:
        all_passed = False

    status = "APROVADO" if test_passed else "REPROVADO"
    print(f"\nTeste {idx:02d}: \"{q}\" -> [{status}]")
    print(f"  - Escopo detectado: '{scope}' (Esperado: '{expected_scope}') -> {'OK' if scope_ok else 'ERRO'}")
    print(f"  - Consulta meteorológica ativa: {is_data_q} -> {'OK' if data_q_ok else 'ERRO'}")
    print(f"  - Gráficos oferecidos: {chart_topics}")
    print(f"  - Tamanho do prompt contextual: {ctx_len} caracteres (Otimização latência < 2500) -> {'OK' if compact_ok else 'ALERTA'}")
    print(f"  - Filtro rigoroso de horas passadas: {'SEM VAZAMENTO' if no_leak_ok else 'FALHA: HORA PASSADA DETECTADA'}")

print("\n" + "=" * 80)
print(f"RESULTADO FINAL: {'TODOS OS 10 TESTES APROVADOS COM SUCESSO!' if all_passed else 'FALHA EM UM OU MAIS TESTES'}")
print("=" * 80)
