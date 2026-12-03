"""
Base de conhecimento técnico da estação meteorológica UniAtmos (ESP32).
Todas as informações aqui contidas refletem estritamente o firmware real
(arduino/estacao_meteorologica_integrada.ino), o platformio.ini, o README da pasta arduino
e a integração real implementada no backend FastAPI + SQLite.
"""

from __future__ import annotations

import re
import unicodedata


def _norm(text: str) -> str:
    value = unicodedata.normalize("NFD", (text or "").lower())
    return "".join(ch for ch in value if unicodedata.category(ch) != "Mn")


# ============================================================
# BLOCOS DE CONHECIMENTO MODULARES
# ============================================================

KNOWLEDGE_OVERVIEW = """[ESTAÇÃO METEOROLÓGICA UNIATMOS — VISÃO GERAL E FINALIDADE]
- O que é: Estação meteorológica acadêmica do projeto UniAtmos (UNIP Sorocaba), construída sobre uma placa ESP32 (ESP32 Dev Module, framework Arduino via PlatformIO, Monitor Serial a 115200 baud).
- Finalidade: Medir condições ambientais locais em tempo real (temperatura, umidade, pressão atmosférica, luminosidade relativa, variação analógica de qualidade do ar e chuva/precipitação) e disponibilizar esses dados na rede Wi-Fi para visualização no painel local e consulta pelo backend e chatbot Atmos.
- Componentes reais instalados no firmware atual: ESP32, DHT22, BMP280, LDR, MQ-135 e Reed Switch (no pluviômetro de báscula).
- IMPORTANTE: O módulo HX711 NÃO está implementado nem instalado no firmware atual (não afirme que ele existe ou funciona na estação).
- Separação de fontes no UniAtmos:
  1) Estação Física (ESP32): fornece medições locais reais dos sensores físicos, salvas na tabela exclusiva `arduino_station_readings` do SQLite.
  2) Open-Meteo: fornece dados meteorológicos externos e previsões futuras de Sorocaba (próximos 7 dias e por hora).
  Regra absoluta: Nunca misturar dados da Open-Meteo com dados da estação física."""

KNOWLEDGE_COMPONENTS = {
    "esp32": """[COMPONENTE: ESP32 (ESP32 Dev Module)]
- O que é e função: Microcontrolador central da estação com Wi-Fi integrado (2,4 GHz, modo Station/STA) e conversor ADC de 12 bits.
- Como funciona (arquitetura Dual-Core):
  * Núcleo 1 (loop): Lê todos os sensores de forma não bloqueante usando millis(), calcula médias móveis e classificações e publica um snapshot protegido por mutex (gDataMutex). Nunca trava esperando a rede.
  * Núcleo 0 (webTask): Mantém o Wi-Fi conectado, sincroniza o relógio e responde ao servidor HTTP na porta 80 apenas copiando o snapshot pronto.
- Conectividade e hora: Usa mDNS (http://estacao-meteo.local), reconecta automaticamente a cada 15s se o Wi-Fi cair (reinicia o rádio após 6 falhas) e sincroniza o horário via NTP (a.st1.ntp.br, pool.ntp.org, time.google.com) no fuso de Brasília UTC-3 (<-03>3).
- Importância: Coordena leituras, tolera falhas individuais de sensores e mantém o histórico recente de 24h na memória RAM mesmo se o Wi-Fi cair.""",

    "dht22": """[SENSOR: DHT22 — Temperatura e Umidade do Ar]
- O que é e para que serve: Sensor digital responsável por medir a temperatura do ar (°C) e a umidade relativa do ar (%). É a fonte principal de temperatura da estação (`temp_src = "dht22"`).
- Conexão no ESP32: Pino digital GPIO 4.
- Bibliotecas: `DHT sensor library` e `Adafruit Unified Sensor`.
- Como funciona no firmware: Lido a cada 2,5 segundos (respeitando o mínimo de 2s do sensor), com média móvel de 6 amostras (janela de 15s). Valida faixas físicas (umidade 0% a 100%, temperatura -40°C a 80°C). Se ficar mais de 30s sem leitura válida, o dado é invalidado (`dht_ok = false`) e o BMP280 assume como temperatura reserva.
- Limitações: A precisão depende do local de instalação (exposição direta ao sol, chuva ou falta de ventilação pode distorcer a leitura). Umidade alta sozinha não confirma chuva.""",

    "bmp280": """[SENSOR: BMP280 — Pressão Atmosférica e Temperatura Reserva]
- O que é e para que serve: Sensor digital barométrico que mede pressão atmosférica (em hPa) e temperatura (°C). Serve também como sensor reserva de temperatura caso o DHT22 falhe (`temp_src = "bmp280"`).
- Conexão no ESP32: Barramento I2C nos pinos SDA = GPIO 21 e SCL = GPIO 22, endereço I2C 0x76, Chip ID esperado 0x58.
- Bibliotecas: `Adafruit BMP280 Library` e `Adafruit BusIO` (via `Wire` a 100 kHz).
- Como funciona no firmware: Lido a cada 2 segundos com média móvel de 10 amostras (janela de 20s). Faixa válida de pressão: 300 a 1100 hPa. Calcula a tendência da pressão por regressão linear nas últimas 3 horas (mínimo 1h e 6 amostras; variação >= +1,0 hPa indica subindo, <= -1,0 hPa indica caindo). Se DHT22 e BMP280 divergirem em mais de 3,0°C, emite alerta de divergência (`temp_div`). Após 5 falhas seguidas, é marcado como ausente e o ESP32 tenta reinicializá-lo a cada 30s.
- Limitações: Mede a pressão na altitude real da estação (sem redução ao nível do mar). A tendência de pressão é apenas um indício auxiliar e não confirma chuva ou frente fria isoladamente.""",

    "ldr": """[SENSOR: LDR — Luminosidade]
- O que é e para que serve: Resistor dependente de luz (fotoresistor) usado para estimar a claridade do ambiente e classificar se está claro ou escuro (estimativa de dia/noite).
- Conexão no ESP32: Pino analógico GPIO 34 (ADC1, somente entrada — funciona junto com o Wi-Fi), resolução de 12 bits e atenuação de 11 dB (~0 a 3,1 V).
- Como funciona no firmware: Lido a cada 500 ms com 8 sobreamostragens por leitura e média móvel de 16 amostras (8s). No circuito montado, o valor ADC diminui quando há mais luz (referência escuro = 3368 ADC, referência claro = 2884 ADC, limiar = 3126 com histerese de 100). Leituras <= 3 ou >= 4092 indicam suspeita de falha física (fio solto ou curto).
- Limitações: Fornece apenas uma leitura relativa de luminosidade (ADC e percentual estimado), NÃO uma medição profissional em lux. Além disso, indica claridade do ambiente, não confirma se há sol direto ou céu limpo.""",

    "mq135": """[SENSOR: MQ-135 — Indicador Analógico de Qualidade do Ar]
- O que é e para que serve: Sensor químico semicondutor usado como indicador analógico de variações na qualidade do ar (gases/vapores/fumaça em relação a uma linha de base).
- Conexão no ESP32: Pino analógico GPIO 35 (ADC1, somente entrada), 12 bits, atenuação 11 dB.
- Como funciona no firmware: Lido a cada 500 ms com 8 sobreamostragens e média móvel de 16 amostras. Exige um período de aquecimento inicial (`MQ_WARMUP_MS`) de 3 minutos (180 segundos) antes de classificar (`ar = "aquecendo"`). Compara a leitura média com a referência (`MQ_BASELINE_ADC = 20` ADC) e classifica a variação com histerese em referência, leve (+100), moderada (+300), elevada (+600) ou saturado (>= 3900 ADC).
- Limitações importantes: O MQ-135 NÃO mede concentração oficial de gases em ppm nem gera um índice oficial de qualidade do ar (IQAr) — ele mostra apenas variação relativa na leitura analógica e exige calibração laboratorial específica para medições quantitativas.""",

    "pluviometro": """[SENSOR: Pluviômetro de Báscula + Reed Switch — Chuva e Precipitação]
- O que é e para que serve: Mede a ocorrência de chuva, volume acumulado (mm) e intensidade da chuva (mm/h). Utiliza um pluviômetro de báscula (gangorra interna que tomba ao encher) com um interruptor magnético Reed Switch.
- Conexão no ESP32: Pino digital GPIO 16 configurado como `INPUT_PULLUP` (aberto = HIGH, fechado = LOW quando o ímã passa pelo Reed Switch).
- Como funciona no firmware:
  * Usa interrupção por hardware (`attachInterrupt` no modo `CHANGE`) com debounce por tempo de silêncio de 50 ms para nunca perder pulsos nem contar ricochetes mecânicos.
  * Cada basculada (pulso) corresponde a 0,64 mm de chuva (`RAIN_MM_PER_PULSE = 0.64`, onde 1 L/m² = 1 mm). Volume acumulado = pulsos x 0,64 mm.
  * "Chuva recente": considera se houve algum pulso nos últimos 10 minutos (600 s).
  * Intensidade (mm/h): calculada pelo intervalo entre até os 4 pulsos mais recentes (janela de 30 min): `0,64 * 3600 / intervalo_medio_segundos` (fraca < 2,5; moderada 2,5-10; forte 10-50; muito forte >= 50 mm/h).
  * Acumulados: o ESP32 registra desde o boot (`mm`), última hora (`chuva_1h`) e hoje (`chuva_hoje`, após sincronia NTP), enquanto o backend calcula o acumulado oficial na janela móvel das últimas 5 horas no SQLite (`pulsos * 0,64 mm`).
- Limitações: Os contadores em RAM do ESP32 zeram se a placa reiniciar. O fator 0,64 mm/pulso precisa de calibração física/experimental periódica com o equipamento real.""",
}

KNOWLEDGE_COMMUNICATION_AND_DATA = """[COMUNICAÇÃO, ARMAZENAMENTO, STATUS E INTERPRETAÇÃO DOS DADOS]
- Endpoints do ESP32 (servidor HTTP local, porta 80):
  * `GET /`: Painel web local servido pelo próprio ESP32 (atualiza a cada 3s).
  * `GET /dados`: JSON com o snapshot atual (temperatura, umidade, pressão, tendência, LDR, MQ-135, pulsos e acumulados de chuva, saúde dos sensores `dht_ok`/`bmp_ok`, status Wi-Fi/IP/RSSI, `hora_ok` e resumo do dia `dia_ok`).
  * `GET /historico`: JSON com até 288 amostras em anel na memória RAM (1 amostra a cada 5 minutos = 24 horas de pressão e temperatura).
- Como os dados chegam ao backend e ao Atmos:
  * O backend Python/FastAPI consulta `GET /dados` do ESP32 periodicamente (via `ARDUINO_STATION_URL`), ou recebe leituras via `POST /api/arduino/readings` (protegido por `X-API-Key` / `ARDUINO_API_KEY`).
  * Os dados recebidos são validados e gravados no banco SQLite (`backend/data/weather.db`) na tabela exclusiva `arduino_station_readings`.
  * Rotas do backend para a estação: `/api/arduino/latest`, `/api/arduino/history`, `/api/arduino/health` e `/api/arduino/sync`.
  * Quando o usuário pergunta sobre medições da estação, o Atmos consulta essa tabela isolada (ou faz leitura ao vivo) via `build_arduino_context`, sem nunca misturar com a Open-Meteo.
- Como identificar status online, falhas, dados desatualizados e simulação:
  * Estação online: `/api/arduino/health` considera `online` quando a última leitura foi recebida há no máximo 30 segundos (`ageSeconds <= 30`); acima disso marca como `offline` (ou `waiting` se não houver registros). O ESP32 também informa `idade` em ms do snapshot.
  * Falhas de sensores: Se `dht_ok` for `false`, o BMP280 pode assumir a temperatura como reserva; se um sensor falhar, a estação continua operando com os demais.
  * Dados simulados vs físicos: O script de teste `simulate_arduino.py` envia leituras marcadas com `is_simulated = true` (`device_id = "uniatmos-simulador"`). O Atmos sempre identifica claramente quando um dado é simulado e nunca o apresenta como medição física real.
  * Dados desatualizados: Se a leitura tiver mais de 30 segundos (ou se o relógio NTP não sincronizou `hora_ok = false`), o Atmos informa o horário real da última leitura e não a trata como medição ao vivo."""


def is_station_knowledge_query(message: str) -> bool:
    """
    Detecta perguntas conceituais, técnicas ou explicativas sobre a estação meteorológica
    UniAtmos, seus componentes, sensores, funcionamento, comunicação, armazenamento ou limitações.
    """
    text = _norm(message)
    if not text:
        return False

    # Pergunta direta sobre onde as medições ficam armazenadas no projeto
    if ("medicoes" in text or "medicao" in text or "dados" in text) and any(
        w in text for w in ("armazenad", "ficam salv", "banco de dados", "sqlite")
    ):
        return True

    station_patterns = (
        r"\bestacao\b", r"\besp32\b", r"\barduino\b", r"\bdht22\b", r"\bdht\b",
        r"\bbmp280\b", r"\bbmp\b", r"\bldr\b", r"\bmq-135\b", r"\bmq135\b",
        r"\breed switch\b", r"\breed\b", r"\bpluviometro\b", r"\bbascula\b",
        r"\bhx711\b", r"\bopen-meteo\b", r"\bopen meteo\b", r"\bopenmeteo\b",
        r"/dados\b", r"/historico\b", r"\bsqlite\b", r"\bchatbot\b", r"\batmos\b",
        r"\buniatmos\b", r"\bo sistema\b", r"\bnosso sistema\b", r"\bsensor\b", r"\bsensores\b",
    )
    has_station_term = any(re.search(pat, text) for pat in station_patterns)
    if not has_station_term:
        return False

    # Se perguntar explicitamente pela diferença entre fontes
    if ("open-meteo" in text or "open meteo" in text or "openmeteo" in text) and any(
        w in text for w in ("estacao", "esp32", "arduino", "fisica", "diferenca", "compar")
    ):
        return True

    # Perguntas técnicas/conceituais/explicativas sobre a estação e seus componentes
    tech_markers = (
        "o que e", "o que sao", "o que o", "o que a", "quais sensores", "quais componentes",
        "como funciona", "como funcionam", "como mede", "como medem", "como o", "como a", "como os",
        "como calcula", "como identific", "como chega", "como chegam", "como e conectad",
        "qual pino", "quais pinos", "gpio", "para que serve", "qual a funcao", "qual e a funcao",
        "qual funcao", "finalidade", "consegue detectar", "detecta", "limita", "precisao",
        "calibra", "armazenad", "onde ficam", "banco de dados", "sqlite",
        "endpoint", "/dados", "/historico", "wifi", "wi-fi", "ntp",
        "falha", "offline", "online", "hx711", "simulado", "simulacao",
        "aquecimento", "warmup", "i2c", "adc", "interrupcao", "debounce",
        "nossa estacao", "estacao meteorologica uniatmos", "estacao fisica",
        "diferenca", "mede", "calcula",
    )
    if any(marker in text for marker in tech_markers):
        return True

    return False


def build_station_knowledge_context(message: str) -> str:
    """
    Monta um contexto técnico enxuto e preciso sobre a estação UniAtmos,
    incluindo apenas as seções relevantes para a pergunta do usuário.
    """
    text = _norm(message)
    sections: list[str] = [KNOWLEDGE_OVERVIEW]

    include_all_components = any(
        k in text for k in (
            "quais sensores", "quais componentes", "componentes", "sensores utiliz",
            "nossa estacao", "como funciona a estacao", "como funciona nossa estacao",
            "o que e a estacao", "limitacoes da estacao", "tudo sobre a estacao",
        )
    )

    component_triggers = {
        "esp32": ("esp32", "microcontrolador", "arduino", "nucleo", "core", "wifi", "wi-fi", "ntp", "pino", "gpio", "hx711"),
        "dht22": ("dht22", "dht", "umidade", "temperatura", "pino 4", "gpio 4", "gpio4"),
        "bmp280": ("bmp280", "bmp", "pressao", "i2c", "0x76", "sda", "scl", "tendencia"),
        "ldr": ("ldr", "luminosidade", "luz", "claridade", "escuro", "claro", "lux", "gpio 34", "gpio34"),
        "mq135": ("mq-135", "mq135", "qualidade do ar", "gas", "gases", "aquecimento", "ppm", "gpio 35", "gpio35"),
        "pluviometro": ("pluviometro", "reed", "bascula", "chuva", "precipitacao", "pulso", "mm", "calibra", "gpio 16", "gpio16"),
    }

    matched_components = []
    for comp_key, triggers in component_triggers.items():
        if include_all_components or any(t in text for t in triggers):
            matched_components.append(comp_key)

    for comp_key in matched_components:
        sections.append(KNOWLEDGE_COMPONENTS[comp_key])

    comm_triggers = (
        "dados", "chegam", "chega", "backend", "fastapi", "sqlite", "banco",
        "armazen", "endpoint", "/dados", "/historico", "online", "offline",
        "falha", "simula", "desatualiz", "open-meteo", "open meteo", "diferenca",
        "historico", "painel", "wifi", "wi-fi", "ntp", "horario", "comunica",
    )
    if include_all_components or any(t in text for t in comm_triggers):
        sections.append(KNOWLEDGE_COMMUNICATION_AND_DATA)

    sections.append(
        "[INSTRUÇÃO DE RESPOSTA — CONHECIMENTO DA ESTAÇÃO]: "
        "Responda usando EXCLUSIVAMENTE os fatos técnicos reais acima sobre a estação UniAtmos. "
        "Não invente componentes (o HX711 não está instalado), não invente medições e nunca misture medições da Open-Meteo com a estação física. "
        "Mantenha a resposta simples, clara, amigável e fácil de entender, explicando termos técnicos de forma acessível."
    )

    return "\n\n".join(sections)
