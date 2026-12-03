/*
 ===============================================================================
  ESTAÇÃO METEOROLÓGICA ESP32 — sensores + interpretação + painel web local
 ===============================================================================
  Sensores (ligações físicas mantidas exatamente como no documento):
    DHT22 ........ GPIO4   (temperatura e umidade)
    BMP280 ....... I2C SDA=21 / SCL=22, endereço 0x76, chip ID 0x58
    LDR .......... GPIO34  (ADC1, somente entrada)
    MQ-135 ....... GPIO35  (ADC1, somente entrada)
    Reed Switch .. GPIO16  (pluviômetro de báscula, INPUT_PULLUP)

  BIBLIOTECAS (Arduino IDE > Gerenciador de Bibliotecas):
    - "DHT sensor library"       (Adafruit)
    - "Adafruit Unified Sensor"  (Adafruit)  <- dependência do DHT
    - "Adafruit BMP280 Library"  (Adafruit)
    - "Adafruit BusIO"           (Adafruit)  <- dependência do BMP280
  Já vêm no pacote de placas "esp32" (Espressif): WiFi, WebServer, ESPmDNS, Wire.

  PLACA: "ESP32 Dev Module" | Monitor Serial: 115200 baud
  IMPORTANTE: a pasta do sketch deve se chamar "estacao_meteorologica_esp32".

  ARQUITETURA:
    - loop() (núcleo 1): lê os sensores com millis(), calcula as classificações
      e publica um "snapshot" das leituras. Nunca espera pela rede.
    - Tarefa "web" (núcleo 0): mantém o Wi-Fi e o servidor HTTP. Ela só copia o
      snapshot pronto: acessar o painel NÃO dispara leitura de sensores e um
      cliente lento não atrasa a estação.
    - Reed Switch: interrupção + debounce por tempo de silêncio (nenhum pulso
      se perde mesmo que o loop esteja ocupado). Cada pulso também grava seu
      horário, usado para calcular a intensidade da chuva (mm/h).
 ===============================================================================
*/

#include <Arduino.h>
#include <Wire.h>
#include <WiFi.h>
#include <WebServer.h>
#include <ESPmDNS.h>
#include <time.h>
#include <DHT.h>
#include <Adafruit_BMP280.h>
#include <math.h>
#include <stdarg.h>
#include "esp_timer.h"

// =============================================================================
//  1) PINAGEM E ENDEREÇOS  (conforme o documento — NÃO ALTERAR)
// =============================================================================
constexpr uint8_t PIN_SDA  = 21;
constexpr uint8_t PIN_SCL  = 22;

constexpr uint8_t PIN_DHT  = 4;
constexpr uint8_t PIN_LDR  = 34;
constexpr uint8_t PIN_GAS  = 35;
constexpr uint8_t PIN_REED = 16;

constexpr uint8_t BMP280_I2C_ADDRESS      = 0x76;
constexpr uint8_t BMP280_EXPECTED_CHIP_ID = 0x58;
constexpr uint8_t BMP280_REG_CHIP_ID      = 0xD0;   // registrador de identificação

// =============================================================================
//  2) WI-FI E SERVIDOR WEB
// =============================================================================
const char* WIFI_SSID     = "ANGIE";
const char* WIFI_PASSWORD = "34490755864";

constexpr const char* STATION_HOSTNAME = "estacao-meteo";  // http://estacao-meteo.local
constexpr uint16_t HTTP_PORT = 80;
constexpr uint32_t WIFI_RETRY_INTERVAL_MS = 15000;          // intervalo entre tentativas
constexpr uint8_t  WIFI_ATTEMPTS_BEFORE_RADIO_RESET = 6;    // reinicia o rádio após N falhas
constexpr bool     WIFI_DISABLE_POWER_SAVE = true;          // painel mais responsivo
constexpr uint32_t WEB_TASK_STACK_BYTES = 10240;
constexpr uint32_t WEB_TASK_PERIOD_MS = 5;

// =============================================================================
//  2b) HORA REAL (NTP) — sincroniza pela internet assim que o Wi-Fi conectar
// =============================================================================
constexpr const char* TIMEZONE_POSIX = "<-03>3";        // Brasília: UTC-3, sem horário de verão
constexpr const char* NTP_SERVER_1 = "a.st1.ntp.br";    // NTP.br
constexpr const char* NTP_SERVER_2 = "pool.ntp.org";
constexpr const char* NTP_SERVER_3 = "time.google.com";
constexpr time_t MIN_VALID_EPOCH = 1700000000;          // antes disso (nov/2023) a hora NÃO foi sincronizada

// =============================================================================
//  3) INTERVALOS DE LEITURA E JANELAS DE MÉDIA
// =============================================================================
constexpr uint32_t LDR_READ_INTERVAL_MS = 500;
constexpr uint32_t MQ_READ_INTERVAL_MS  = 500;
constexpr uint32_t DHT_READ_INTERVAL_MS = 2500;   // DHT22: mínimo de 2 s entre leituras
constexpr uint32_t BMP_READ_INTERVAL_MS = 2000;
constexpr uint32_t SNAPSHOT_INTERVAL_MS = 1000;   // atualização do que o painel enxerga
constexpr uint32_t SERIAL_REPORT_INTERVAL_MS = 10000;

constexpr size_t LDR_AVG_SAMPLES = 16;   // 16 x 500 ms = 8 s de média
constexpr size_t MQ_AVG_SAMPLES  = 16;
constexpr size_t DHT_AVG_SAMPLES = 6;    // 6 x 2,5 s = 15 s
constexpr size_t BMP_AVG_SAMPLES = 10;   // 10 x 2 s  = 20 s

constexpr uint8_t ADC_OVERSAMPLES = 8;   // leituras rápidas promediadas a cada amostra

// =============================================================================
//  4) LDR — LUMINOSIDADE (valores ADC brutos, 12 bits)
//     ADC maior = ambiente mais escuro.
// =============================================================================
constexpr float LDR_ADC_DARK_REFERENCE   = 2920.0f;
constexpr float LDR_ADC_BRIGHT_REFERENCE = 2659.0f;

constexpr float LDR_THRESHOLD_ADC =
    (LDR_ADC_DARK_REFERENCE + LDR_ADC_BRIGHT_REFERENCE) / 2.0f;

constexpr float LDR_HYSTERESIS_ADC = 20.0f;

constexpr bool LDR_DARK_IS_HIGHER_ADC =
    LDR_ADC_DARK_REFERENCE > LDR_ADC_BRIGHT_REFERENCE;

constexpr float LDR_ADC_FAULT_LOW  = 3.0f;
constexpr float LDR_ADC_FAULT_HIGH = 4092.0f;
// =============================================================================
//  5) REED SWITCH — PLUVIÔMETRO DE BÁSCULA
// =============================================================================
constexpr uint32_t REED_DEBOUNCE_MS = 50;            // tempo de silêncio exigido antes de um pulso
constexpr int64_t  REED_DEBOUNCE_US = (int64_t)REED_DEBOUNCE_MS * 1000;
constexpr uint32_t RAIN_RECENT_WINDOW_S = 600;       // "chuva recente" = pulso nos últimos 10 min
// Volume por basculada (pulso) do pluviômetro: 0,64 L/m² = 0,64 mm de chuva.
// (1 L/m² equivale a 1 mm de altura de chuva.)
// Chuva acumulada (mm) = pulsos x RAIN_MM_PER_PULSE.
// 0.0 = NÃO CALIBRADO -> o código mostra somente a contagem de pulsos.
constexpr float RAIN_MM_PER_PULSE = 0.64f;

// Intensidade da chuva (mm/h), estimada pelo intervalo entre basculadas:
//   mm/h = RAIN_MM_PER_PULSE x 3600 / (segundos entre pulsos)
// Classificação (referência meteorológica usual):
constexpr float RAIN_RATE_LIGHT_MAX_MMH    = 2.5f;    // abaixo = FRACA
constexpr float RAIN_RATE_MODERATE_MAX_MMH = 10.0f;   // 2,5 a 10 = MODERADA
constexpr float RAIN_RATE_HEAVY_MAX_MMH    = 50.0f;   // 10 a 50 = FORTE, acima = MUITO FORTE
// Só pulsos dentro desta janela (antes do último) entram na média: isola chuvas diferentes.
constexpr uint32_t RAIN_RATE_GROUP_WINDOW_S = 1800;
constexpr uint8_t  RAIN_RATE_MAX_PULSES = 4;          // até 4 pulsos = média de até 3 intervalos
constexpr float    RAIN_MIN_INTERVAL_S = 2.0f;        // limite físico: evita taxas absurdas
constexpr size_t   RAIN_PULSE_LOG_SIZE = 512;         // horário dos últimos pulsos (p/ a "última hora")

// =============================================================================
//  6) MQ-135 — VARIAÇÃO NA LEITURA (indicador, não concentração de gases)
// =============================================================================
constexpr float    MQ_BASELINE_ADC = 20.0f;          // referência de ar normal (observado: 12 a 29)
constexpr bool     MQ_AUTO_BASELINE_AFTER_WARMUP = false;  // true = captura a referência ao fim do aquecimento
constexpr uint32_t MQ_WARMUP_MS = 180000UL;          // aquecimento antes de classificar (3 min)
// Limiares de desvio em relação à referência (em contagens ADC). PROVISÓRIOS.
constexpr float MQ_DELTA_SLIGHT   = 100.0f;
constexpr float MQ_DELTA_MODERATE = 300.0f;
constexpr float MQ_DELTA_HIGH     = 600.0f;
constexpr float MQ_HYSTERESIS_ADC = 30.0f;           // evita oscilar entre níveis
constexpr float MQ_ADC_SATURATION = 3900.0f;         // perto do fundo de escala: verificar circuito

// =============================================================================
//  7) TEMPERATURA E UMIDADE (limites das classificações)
// =============================================================================
constexpr float TEMP_COLD_MAX_C = 15.0f;   // < 15 FRIO
constexpr float TEMP_MILD_MAX_C = 25.0f;   // 15..25 AMENO
constexpr float TEMP_WARM_MAX_C = 30.0f;   // 25..30 MORNO
constexpr float TEMP_HOT_MAX_C  = 35.0f;   // 30..35 QUENTE, acima MUITO QUENTE
constexpr float HUM_DRY_MAX_PCT     = 30.0f;
constexpr float HUM_COMFORT_MAX_PCT = 60.0f;
constexpr float HUM_HUMID_MAX_PCT   = 80.0f;
constexpr float TEMP_SENSORS_DIVERGENCE_C = 3.0f;   // aviso se DHT22 e BMP280 divergirem
constexpr float BMP_PRESSURE_MIN_HPA = 300.0f;      // faixa física válida do BMP280
constexpr float BMP_PRESSURE_MAX_HPA = 1100.0f;

// =============================================================================
//  8) TENDÊNCIA DA PRESSÃO E HISTÓRICO EM MEMÓRIA
// =============================================================================
constexpr size_t   HISTORY_SIZE = 288;                  // 288 x 5 min = 24 h
constexpr uint32_t HISTORY_INTERVAL_MS = 300000UL;
constexpr uint32_t HISTORY_FIRST_SAMPLE_MS = 30000UL;   // 1ª amostra 30 s após ligar
constexpr uint32_t PRESSURE_TREND_WINDOW_S = 3UL * 3600UL;   // janela de análise: 3 h
constexpr uint32_t PRESSURE_TREND_MIN_SPAN_S = 3600UL;       // mínimo de 1 h de dados
constexpr size_t   PRESSURE_TREND_MIN_SAMPLES = 6;
constexpr float    PRESSURE_TREND_THRESHOLD_HPA_3H = 1.0f;   // |variação em 3 h| abaixo disso = estável

// =============================================================================
//  9) TOLERÂNCIA A FALHAS
// =============================================================================
constexpr uint8_t  SENSOR_FAILURE_LIMIT = 5;            // falhas seguidas até considerar o sensor ausente
constexpr uint32_t DHT_STALE_MS = 30000UL;              // sem leitura válida por 30 s = dado inválido
constexpr uint32_t BMP_STALE_MS = 20000UL;
constexpr uint32_t BMP_REINIT_INTERVAL_MS = 30000UL;    // tentativa periódica de reiniciar o BMP280

constexpr size_t JSON_BUFFER_SIZE = 3072;
constexpr size_t HISTORY_JSON_SIZE = 4608;

// =============================================================================
//  TIPOS
// =============================================================================
enum class LightState   : uint8_t { Unknown, Dark, Bright };
enum class TempClass    : uint8_t { NoData, Cold, Mild, Warm, Hot, VeryHot };
enum class HumClass     : uint8_t { NoData, Dry, Comfortable, Humid, VeryHumid };
enum class TrendState   : uint8_t { Collecting, Rising, Steady, Falling };
enum class RainState    : uint8_t { None, Recent };
enum class AirState     : uint8_t { Reference, Slight, Moderate, High, WarmingUp, Saturated, NoData };
enum class GeneralState : uint8_t { Insufficient, BrightDry, DarkDry, BrightRain, DarkRain };
enum class RainIntensity : uint8_t { None, Collecting, Light, Moderate, Heavy, VeryHeavy, NotCalibrated };
enum class TempSource   : uint8_t { None, Dht22, Bmp280 };

// Rótulos: "code" é usado pelo painel web; "text" aparece no Monitor Serial.
// A ORDEM segue exatamente a dos enums acima.
struct Label { const char* code; const char* text; };

const Label LBL_LIGHT[]  = {{"indef", "INDEFINIDO"}, {"escuro", "AMBIENTE ESCURO"}, {"claro", "AMBIENTE CLARO"}};
const Label LBL_PERIOD[] = {{"indef", "PERIODO INDEFINIDO"}, {"noite", "NOITE ESTIMADA"}, {"dia", "DIA ESTIMADO"}};
const Label LBL_TEMP[]   = {{"na", "SEM DADOS"}, {"frio", "FRIO"}, {"ameno", "AMENO"}, {"morno", "MORNO"},
                            {"quente", "QUENTE"}, {"muito_quente", "MUITO QUENTE"}};
const Label LBL_HUM[]    = {{"na", "SEM DADOS"}, {"seco", "SECO"}, {"confortavel", "CONFORTAVEL"},
                            {"umido", "UMIDO"}, {"muito_umido", "MUITO UMIDO"}};
const Label LBL_TREND[]  = {{"coletando", "COLETANDO DADOS"}, {"subindo", "SUBINDO"},
                            {"estavel", "ESTAVEL"}, {"caindo", "CAINDO"}};
const Label LBL_RAIN[]   = {{"nenhuma", "SEM CHUVA DETECTADA"}, {"recente", "CHUVA DETECTADA RECENTEMENTE"}};
const Label LBL_INTENSITY[] = {{"nenhuma", "SEM CHUVA"}, {"calculando", "CALCULANDO INTENSIDADE"},
                               {"fraca", "CHUVA FRACA"}, {"moderada", "CHUVA MODERADA"},
                               {"forte", "CHUVA FORTE"}, {"muito_forte", "CHUVA MUITO FORTE"},
                               {"sem_calib", "BASCULA NAO CALIBRADA"}};
const Label LBL_AIR[]    = {{"referencia", "LEITURA DE REFERENCIA"},
                            {"leve", "ALTERACAO LEVE NA LEITURA"},
                            {"moderada", "ALTERACAO MODERADA NA LEITURA"},
                            {"elevada", "ALTERACAO ELEVADA NA LEITURA"},
                            {"aquecendo", "AQUECENDO O SENSOR (AGUARDE)"},
                            {"saturado", "LEITURA SATURADA - VERIFICAR CIRCUITO"},
                            {"sem_dados", "SEM DADOS"}};
const Label LBL_GENERAL[] = {{"insuficiente", "Dados insuficientes para uma conclusao."},
                             {"claro_sem_chuva", "Ambiente claro, sem chuva detectada."},
                             {"escuro_sem_chuva", "Ambiente escuro, sem chuva detectada."},
                             {"claro_com_chuva", "Ambiente claro, com chuva detectada recentemente."},
                             {"escuro_com_chuva", "Ambiente escuro, com chuva detectada recentemente."}};
const Label LBL_TEMP_SOURCE[] = {{"nenhuma", "NENHUMA"}, {"dht22", "DHT22"}, {"bmp280", "BMP280"}};

// "Fotografia" de todas as leituras e interpretações num instante.
struct WeatherSnapshot {
  bool     valid = false;
  uint32_t builtAtMs = 0;
  uint32_t uptimeS = 0;

  bool  dhtOk = false;
  float dhtTempC = NAN;
  float humidityPct = NAN;
  bool  bmpOk = false;
  float bmpTempC = NAN;
  float pressureHpa = NAN;

  float      temperatureC = NAN;          // temperatura principal
  TempSource tempSource = TempSource::None;
  TempClass  tempClass = TempClass::NoData;
  HumClass   humClass = HumClass::NoData;
  bool       tempDivergence = false;

  TrendState trend = TrendState::Collecting;
  float      trendChange3hHpa = NAN;
  uint32_t   trendSpanMin = 0;

  bool       ldrValid = false;
  bool       ldrFault = false;
  float      ldrAdc = NAN;
  float      ldrRelativePct = NAN;
  LightState light = LightState::Unknown;

  bool      reedClosed = false;
  uint32_t  pulses = 0;
  RainState rain = RainState::None;
  bool      hasLastPulse = false;
  uint32_t  secondsSinceLastPulse = 0;
  bool      rainCalibrated = false;
  float     rainMm = NAN;
  RainIntensity rainIntensity = RainIntensity::None;
  float     rainRateMmH = NAN;      // intensidade atual (mm/h)
  float     rainLastHourMm = NAN;   // acumulado na última hora
  float     rain24hMm = NAN;        // acumulado nas últimas 24 h (ou desde que ligou)

  float    mqAdc = NAN;
  float    mqBaseline = NAN;
  float    mqDelta = NAN;
  AirState air = AirState::NoData;
  uint32_t mqWarmupRemainingS = 0;

  GeneralState general = GeneralState::Insufficient;

  // Hora real e resumo do dia (só válidos depois da sincronização NTP)
  bool     timeSynced = false;
  uint32_t epoch = 0;
  bool     dailyValid = false;
  float    tMinC = NAN, tMaxC = NAN;
  uint32_t tMinAt = 0, tMaxAt = 0;        // epoch do mínimo/máximo (0 = sem)
  float    hMinPct = NAN, hMaxPct = NAN;
  float    rainTodayMm = NAN;
  float    rateMaxTodayMmH = NAN;
  uint32_t brightAt = 0, darkAt = 0;      // epoch da última mudança para claro / escuro
};

struct HistorySample {
  uint32_t uptimeS;
  float    temperatureC;
  float    humidityPct;
  float    pressureHpa;
  uint16_t ldrAdc;
  uint16_t mqAdc;
  uint32_t rainPulses;
};

struct PressureTrend {
  TrendState state = TrendState::Collecting;
  float      change3hHpa = NAN;
  uint32_t   spanMinutes = 0;
};

// Média móvel simples (janela fixa). Só usa as amostras já coletadas.
template <size_t N>
class MovingAverage {
 public:
  void add(float v) {
    buffer_[next_] = v;
    next_ = (next_ + 1) % N;
    if (count_ < N) count_++;
  }
  void reset() { next_ = 0; count_ = 0; }
  size_t count() const { return count_; }
  bool isFull() const { return count_ == N; }
  float average() const {
    if (count_ == 0) return NAN;
    float sum = 0.0f;
    for (size_t i = 0; i < count_; i++) sum += buffer_[i];
    return sum / (float)count_;
  }
 private:
  float buffer_[N] = {0};
  size_t next_ = 0;
  size_t count_ = 0;
};

// Temporizador não bloqueante baseado em millis() (seguro contra overflow).
struct IntervalTimer {
  uint32_t intervalMs;
  uint32_t lastMs = 0;
  bool     firstRun;
  explicit IntervalTimer(uint32_t interval, bool runImmediately = true)
      : intervalMs(interval), firstRun(runImmediately) {}
  bool due() {
    const uint32_t now = millis();
    if (firstRun || (uint32_t)(now - lastMs) >= intervalMs) {
      firstRun = false;
      lastMs = now;
      return true;
    }
    return false;
  }
};

// Controle de saúde de cada sensor.
struct SensorHealth {
  bool     hasValid = false;
  uint8_t  failures = 0;
  uint32_t lastValidMs = 0;
  void markValid() { hasValid = true; failures = 0; lastValidMs = millis(); }
  void markFailure() { if (failures < 255) failures++; }
  bool isValid(uint32_t staleMs) const { return hasValid && (uint32_t)(millis() - lastValidMs) <= staleMs; }
};

// Gerador de JSON sem alocação dinâmica (os textos são constantes do programa).
template <size_t CAP>
class JsonBuilder {
 public:
  void begin() { len_ = 0; buf_[0] = '\0'; first_ = true; append("{"); }
  void end() { append("}"); }
  void addInt(const char* key, long long v) { writeKey(key); append("%lld", v); }
  void addFloat(const char* key, float v, int decimals) {
    writeKey(key);
    if (isnan(v) || isinf(v)) append("null"); else append("%.*f", decimals, (double)v);
  }
  void addBool(const char* key, bool v) { writeKey(key); append(v ? "true" : "false"); }
  void addString(const char* key, const char* v) { writeKey(key); append("\"%s\"", v); }
  void addNull(const char* key) { writeKey(key); append("null"); }
  void beginArray(const char* key) { writeKey(key); append("["); firstItem_ = true; }
  void arrayFloat(float v, int decimals) {
    if (!firstItem_) append(",");
    firstItem_ = false;
    if (isnan(v) || isinf(v)) append("null"); else append("%.*f", decimals, (double)v);
  }
  void endArray() { append("]"); }
  const char* c_str() const { return buf_; }
 private:
  char   buf_[CAP];
  size_t len_ = 0;
  bool   first_ = true;
  bool   firstItem_ = true;
  void writeKey(const char* key) {
    if (!first_) append(",");
    first_ = false;
    append("\"%s\":", key);
  }
  void append(const char* fmt, ...) {
    if (len_ >= CAP - 1) return;
    va_list args;
    va_start(args, fmt);
    const int n = vsnprintf(buf_ + len_, CAP - len_, fmt, args);
    va_end(args);
    if (n < 0) return;
    const size_t room = CAP - len_ - 1;
    len_ += ((size_t)n < room) ? (size_t)n : room;
  }
};

// ATENÇÃO (Arduino IDE): a IDE insere protótipos automáticos antes da 1ª função do arquivo.
// Por isso NENHUMA função pode aparecer acima das definições de struct/class (tipos).
template <typename E> constexpr size_t idx(E e) { return static_cast<size_t>(e); }

// =============================================================================
//  OBJETOS E VARIÁVEIS GLOBAIS
// =============================================================================
DHT dht(PIN_DHT, DHT22);
Adafruit_BMP280 bmp(&Wire);
WebServer server(HTTP_PORT);

// Temporizadores
IntervalTimer tLdr(LDR_READ_INTERVAL_MS);
IntervalTimer tMq(MQ_READ_INTERVAL_MS);
IntervalTimer tDht(DHT_READ_INTERVAL_MS, false);   // DHT22 precisa de ~2 s após ligar
IntervalTimer tBmp(BMP_READ_INTERVAL_MS);
IntervalTimer tSnapshot(SNAPSHOT_INTERVAL_MS);
IntervalTimer tSerial(SERIAL_REPORT_INTERVAL_MS, false);
IntervalTimer tBmpRetry(BMP_REINIT_INTERVAL_MS, false);
IntervalTimer tWifiRetry(WIFI_RETRY_INTERVAL_MS);  // 1ª tentativa imediata

// Médias móveis
MovingAverage<LDR_AVG_SAMPLES> gLdrAvg;
MovingAverage<MQ_AVG_SAMPLES>  gMqAvg;
MovingAverage<DHT_AVG_SAMPLES> gDhtTempAvg;
MovingAverage<DHT_AVG_SAMPLES> gDhtHumAvg;
MovingAverage<BMP_AVG_SAMPLES> gBmpTempAvg;
MovingAverage<BMP_AVG_SAMPLES> gBmpPressAvg;

// Estado dos sensores
SensorHealth gDhtHealth;
SensorHealth gBmpHealth;
bool         gBmpPresent = false;
LightState   gLightState = LightState::Unknown;
uint8_t      gMqLevel = 0;                    // 0..3 = Reference..High (com histerese)
float        gMqBaseline = MQ_BASELINE_ADC;
bool         gMqBaselineCaptured = false;

// Reed Switch (compartilhado com a interrupção)
portMUX_TYPE      gReedMux = portMUX_INITIALIZER_UNLOCKED;
volatile uint32_t gReedPulseCount = 0;
uint32_t gRainPulseOffset = 0;             // totalizador preservado quando o contador desde o boot e zerado
volatile int64_t  gReedLastPulseUs = 0;
volatile int64_t  gReedLastChangeUs = 0;
volatile bool     gReedLastLevelHigh = true;
volatile int64_t  gReedPulseLogUs[RAIN_PULSE_LOG_SIZE];   // anel com o horário dos últimos pulsos
volatile size_t   gReedPulseLogHead = 0;      
// Solicitação de reset do pluviômetro (compartilhada entre tarefas)
volatile bool gRainResetPending = false;            // próxima posição de escrita

// Histórico em memória (anel) e tendência
HistorySample gHistory[HISTORY_SIZE];
size_t        gHistoryHead = 0;      // próxima posição de escrita
size_t        gHistoryCount = 0;
uint64_t      gNextHistoryUptimeMs = HISTORY_FIRST_SAMPLE_MS;
PressureTrend gTrend;

// Resumo do dia (uso exclusivo do loop())
struct DailyStats {
  int      dayKey = 0;                    // AAAAMMDD local; 0 = ainda sem hora
  bool     hasTemp = false;
  float    tMin = NAN, tMax = NAN;
  uint32_t tMinAt = 0, tMaxAt = 0;
  bool     hasHum = false;
  float    hMin = NAN, hMax = NAN;
  uint32_t pulsesBase = 0;                // totalizador no início do dia
  float    rateMax = 0.0f;                // maior intensidade do dia (mm/h)
};
DailyStats gDaily;
LightState gPrevLight = LightState::Unknown;
uint32_t   gBrightAtEpoch = 0;
uint32_t   gDarkAtEpoch = 0;

// Compartilhamento entre a tarefa de sensores e a tarefa web
SemaphoreHandle_t gDataMutex = nullptr;
WeatherSnapshot   gSharedSnapshot;   // protegido por gDataMutex
WeatherSnapshot   gLastSnapshot;     // uso exclusivo do loop()

// Rede (tarefa web)
bool     gServerStarted = false;
bool     gMdnsStarted = false;
bool     gWifiWasConnected = false;
uint8_t  gWifiAttempts = 0;
uint32_t gWifiDisconnects = 0;
JsonBuilder<JSON_BUFFER_SIZE>  gDataJson;
JsonBuilder<HISTORY_JSON_SIZE> gHistoryJson;

// =============================================================================
//  UTILITÁRIOS
// =============================================================================
inline uint64_t uptimeMs() { return (uint64_t)(esp_timer_get_time() / 1000LL); }
inline uint32_t uptimeSeconds() { return (uint32_t)(esp_timer_get_time() / 1000000LL); }

// Hora real: só vale depois que o NTP sincronizou (antes disso o relógio marca 1970).
inline bool timeIsSynced() { return time(nullptr) >= MIN_VALID_EPOCH; }

void fmtTime(uint32_t epoch, const char* fmt, char* out, size_t n) {
  const time_t t = (time_t)epoch;
  struct tm tmv;
  localtime_r(&t, &tmv);
  strftime(out, n, fmt, &tmv);
}

void formatDuration(char* out, size_t n, uint32_t sec) {
  if (sec < 60) snprintf(out, n, "%lu s", (unsigned long)sec);
  else if (sec < 3600) snprintf(out, n, "%lu min", (unsigned long)(sec / 60));
  else snprintf(out, n, "%lu h %02lu min", (unsigned long)(sec / 3600), (unsigned long)((sec % 3600) / 60));
}

// Leitura ADC com sobreamostragem (reduz ruído de cada amostra).
uint16_t readAdcOversampled(uint8_t pin) {
  uint32_t sum = 0;
  for (uint8_t i = 0; i < ADC_OVERSAMPLES; i++) sum += analogRead(pin);
  return (uint16_t)(sum / ADC_OVERSAMPLES);
}

// =============================================================================
//  REED SWITCH — interrupção com debounce por "tempo de silêncio"
//  Regra: um pulso só é contado quando o pino muda de ABERTO (HIGH) para
//  FECHADO (LOW) e a linha ficou estável por REED_DEBOUNCE_MS antes da borda.
//  Ricochetes mecânicos (bordas em sequência) são descartados.
// =============================================================================
void IRAM_ATTR onReedChange() {
  const int64_t nowUs = esp_timer_get_time();
  const bool levelHigh = (digitalRead(PIN_REED) == HIGH);
  portENTER_CRITICAL_ISR(&gReedMux);
  if (levelHigh != gReedLastLevelHigh) {              // só reage a mudança real de nível
    const int64_t quietUs = nowUs - gReedLastChangeUs;
    gReedLastChangeUs = nowUs;
    gReedLastLevelHigh = levelHigh;
    if (!levelHigh && quietUs >= REED_DEBOUNCE_US) {  // aberto -> fechado, após silêncio
      gReedPulseCount = gReedPulseCount + 1;
      gReedLastPulseUs = nowUs;
      gReedPulseLogUs[gReedPulseLogHead] = nowUs;
      gReedPulseLogHead = (gReedPulseLogHead + 1) % RAIN_PULSE_LOG_SIZE;
    }
  }
  portEXIT_CRITICAL_ISR(&gReedMux);
}

void initReedSwitch() {
  pinMode(PIN_REED, INPUT_PULLUP);
  const bool levelHigh = (digitalRead(PIN_REED) == HIGH);
  portENTER_CRITICAL(&gReedMux);
  gReedLastLevelHigh = levelHigh;                     // estado inicial: NÃO conta pulso
  gReedLastChangeUs = esp_timer_get_time();
  gReedPulseCount = 0;
  gReedLastPulseUs = 0;
  gReedPulseLogHead = 0;
  portEXIT_CRITICAL(&gReedMux);
  attachInterrupt(digitalPinToInterrupt(PIN_REED), onReedChange, CHANGE);
  Serial.printf("[REED] Estado inicial: %s (a inicializacao nao gera pulso)\n",
                levelHigh ? "ABERTO" : "FECHADO");
}

uint32_t currentPulseCount() {
  portENTER_CRITICAL(&gReedMux);
  const uint32_t c = gReedPulseCount;
  portEXIT_CRITICAL(&gReedMux);
  return c;
}

WeatherSnapshot buildSnapshot();
void publishSnapshot(const WeatherSnapshot& s);
void processRainReset() {
  bool shouldReset = false;

  // Verifica se existe uma solicitação de reset.
  portENTER_CRITICAL(&gReedMux);
  if (gRainResetPending) {
    gRainResetPending = false;
    shouldReset = true;
  }
  portEXIT_CRITICAL(&gReedMux);

  if (!shouldReset) return;

  const int64_t nowUs = esp_timer_get_time();
  const bool levelHigh = (digitalRead(PIN_REED) == HIGH);

  // Zera o contador desde o boot e limpa a indicação de "chuva recente".
  // O anel de horários dos pulsos NÃO é apagado: os acumulados históricos
  // da última hora/24 h e do dia continuam preservados.
  portENTER_CRITICAL(&gReedMux);
  const uint32_t previousPulses = gReedPulseCount;
  gReedPulseCount = 0;
  gReedLastPulseUs = 0;
  gReedLastChangeUs = nowUs;
  gReedLastLevelHigh = levelHigh;
  portEXIT_CRITICAL(&gReedMux);

  // O totalizador mantém os acumulados históricos (1 h/24 h e do dia)
  // contínuos, enquanto o contador público desde o boot volta a zero.
  gRainPulseOffset += previousPulses;

  Serial.println("[CHUVA] Contador zerado e indicacao de chuva recente limpa; acumulados historicos preservados.");

  // Atualiza e publica imediatamente o snapshot.
  gLastSnapshot = buildSnapshot();
  publishSnapshot(gLastSnapshot);
}

// Solicita o reset para ser executado com segurança pelo loop() principal.
// Pode ser chamado pelo Monitor Serial ou pela tarefa HTTP.
bool requestRainReset() {
  bool accepted = false;
  portENTER_CRITICAL(&gReedMux);
  if (!gRainResetPending) {
    gRainResetPending = true;
    accepted = true;
  }
  portEXIT_CRITICAL(&gReedMux);
  return accepted;
}

void processSerialCommands() {
  static char command[40];
  static size_t length = 0;

  while (Serial.available() > 0) {
    const char c = (char)Serial.read();

    if (c == '\r' || c == '\n') {
      if (length == 0) continue;
      command[length] = '\0';

      if (strcmp(command, "ajuda") == 0) {
        Serial.println("\n=== COMANDOS DA ESTACAO ===");
        Serial.println("ajuda        - Lista os comandos");
        Serial.println("reset chuva  - Zera o contador desde o boot; preserva o historico");
        Serial.println("reset geral  - Mesmo comportamento: zera o contador desde o boot");
        Serial.println("===========================");
      } else if (strcmp(command, "reset chuva") == 0 ||
                 strcmp(command, "reset geral") == 0 ||
                 strcmp(command, "reset") == 0) {
        if (requestRainReset()) {
          Serial.println("[CHUVA] Reset solicitado. Aguarde a confirmacao...");
        } else {
          Serial.println("[CHUVA] Ja existe um reset em processamento.");
        }
      } else {
        Serial.printf("[SERIAL] Comando desconhecido: %s\n", command);
        Serial.println("Digite 'ajuda' para ver os comandos.");
      }
      length = 0;
    } else if (c >= 32 && c <= 126) {
      if (length < sizeof(command) - 1) {
        command[length++] = c;
      } else {
        length = 0;
        Serial.println("[SERIAL] Comando muito longo; descartado.");
      }
    }
  }
}

// Lê o anel de pulsos: conta os da última hora e devolve os mais recentes
// (do mais novo para o mais antigo) que pertencem à mesma chuva.
void collectRainTimes(int64_t nowUs, uint32_t& pulsesLastHour, int64_t* recent, uint8_t& nRecent) {
  constexpr int64_t HOUR_US  = 3600LL * 1000000LL;
  constexpr int64_t GROUP_US = (int64_t)RAIN_RATE_GROUP_WINDOW_S * 1000000LL;
  pulsesLastHour = 0;
  nRecent = 0;
  portENTER_CRITICAL(&gReedMux);
  const uint32_t total = gReedPulseCount;
  const size_t avail = (total < RAIN_PULSE_LOG_SIZE) ? (size_t)total : RAIN_PULSE_LOG_SIZE;
  int64_t newestUs = 0;
  for (size_t k = 0; k < avail; k++) {
    const size_t pos = (gReedPulseLogHead + RAIN_PULSE_LOG_SIZE - 1 - k) % RAIN_PULSE_LOG_SIZE;
    const int64_t t = gReedPulseLogUs[pos];
    if (k == 0) newestUs = t;
    const bool inHour  = (nowUs - t) <= HOUR_US;
    const bool inGroup = (newestUs - t) <= GROUP_US;
    if (inHour) pulsesLastHour++;
    if (inGroup && nRecent < RAIN_RATE_MAX_PULSES) recent[nRecent++] = t;
    if (!inHour && !inGroup) break;                    // os próximos são ainda mais antigos
  }
  portEXIT_CRITICAL(&gReedMux);
}

// =============================================================================
//  LUMINOSIDADE (LDR)
// =============================================================================
void updateLightState(float avgAdc) {
  // "darkness" > 0 indica lado escuro do limiar, independentemente da polaridade.
  const float darkness = LDR_DARK_IS_HIGHER_ADC ? (avgAdc - LDR_THRESHOLD_ADC)
                                                : (LDR_THRESHOLD_ADC - avgAdc);
  if (gLightState == LightState::Unknown) {            // 1ª classificação: pelo lado do limiar
    gLightState = (darkness >= 0.0f) ? LightState::Dark : LightState::Bright;
    return;
  }
  if (gLightState != LightState::Dark && darkness >= LDR_HYSTERESIS_ADC) {
    gLightState = LightState::Dark;
  } else if (gLightState != LightState::Bright && darkness <= -LDR_HYSTERESIS_ADC) {
    gLightState = LightState::Bright;
  }                                                    // dentro da faixa de histerese: mantém
}

void sampleLdr() {
  gLdrAvg.add((float)readAdcOversampled(PIN_LDR));
  if (gLdrAvg.isFull()) updateLightState(gLdrAvg.average());
}

// =============================================================================
//  MQ-135 — variação em relação à referência
// =============================================================================
uint8_t updateAirLevel(float delta, uint8_t current) {
  const float thr[3] = {MQ_DELTA_SLIGHT, MQ_DELTA_MODERATE, MQ_DELTA_HIGH};
  uint8_t up = 0, down = 0;
  for (uint8_t i = 0; i < 3; i++) {
    if (delta >= thr[i]) up = i + 1;                          // nível atingido
    if (delta >= thr[i] - MQ_HYSTERESIS_ADC) down = i + 1;    // nível ainda mantido
  }
  if (up > current) return up;          // sobe assim que o limiar é atingido
  if (down < current) return down;      // só desce abaixo de (limiar - histerese)
  return current;
}

void sampleMq() {
  gMqAvg.add((float)readAdcOversampled(PIN_GAS));
  if (uptimeMs() < MQ_WARMUP_MS || !gMqAvg.isFull()) return;   // ainda aquecendo
  if (MQ_AUTO_BASELINE_AFTER_WARMUP && !gMqBaselineCaptured) {
    gMqBaseline = gMqAvg.average();
    gMqBaselineCaptured = true;
    Serial.printf("[MQ-135] Referencia capturada apos o aquecimento: %.0f ADC\n", gMqBaseline);
  }
  gMqLevel = updateAirLevel(gMqAvg.average() - gMqBaseline, gMqLevel);
}

// =============================================================================
//  DHT22
// =============================================================================
void logSensorFailure(const char* name, uint8_t failures) {
  if (failures == 3 || (failures % 20) == 0) {
    Serial.printf("[AVISO] %s: %u falhas de leitura consecutivas (a estacao continua operando)\n",
                  name, (unsigned)failures);
  }
}

void sampleDht() {
  const float h = dht.readHumidity();
  const float t = dht.readTemperature();
  const bool valid = !isnan(h) && !isnan(t) && h >= 0.0f && h <= 100.0f && t > -40.0f && t < 80.0f;
  if (valid) {
    if (gDhtHealth.failures >= 3) Serial.println("[DHT22] Leitura restabelecida.");
    gDhtTempAvg.add(t);
    gDhtHumAvg.add(h);
    gDhtHealth.markValid();
  } else {
    gDhtHealth.markFailure();
    logSensorFailure("DHT22", gDhtHealth.failures);
    if (!gDhtHealth.isValid(DHT_STALE_MS)) { gDhtTempAvg.reset(); gDhtHumAvg.reset(); }  // sem dados velhos
  }
}

// =============================================================================
//  BMP280
// =============================================================================
bool readBmpChipId(uint8_t& id) {
  Wire.beginTransmission(BMP280_I2C_ADDRESS);
  Wire.write(BMP280_REG_CHIP_ID);
  if (Wire.endTransmission(false) != 0) return false;               // sem ACK no endereço
  if (Wire.requestFrom((uint8_t)BMP280_I2C_ADDRESS, (uint8_t)1) != 1) return false;
  id = Wire.read();
  return true;
}

bool initBmp280() {
  uint8_t id = 0;
  if (!readBmpChipId(id)) {
    Serial.printf("[BMP280] Sem resposta no endereco I2C 0x%02X. Verifique SDA/SCL.\n", BMP280_I2C_ADDRESS);
    return false;
  }
  if (id != BMP280_EXPECTED_CHIP_ID) {
    Serial.printf("[BMP280] Chip ID 0x%02X diferente do esperado (0x%02X).\n", id, BMP280_EXPECTED_CHIP_ID);
    return false;
  }
  if (!bmp.begin(BMP280_I2C_ADDRESS, BMP280_EXPECTED_CHIP_ID)) {
    Serial.println("[BMP280] Falha ao inicializar a biblioteca.");
    return false;
  }
  bmp.setSampling(Adafruit_BMP280::MODE_NORMAL,
                  Adafruit_BMP280::SAMPLING_X2,     // temperatura
                  Adafruit_BMP280::SAMPLING_X16,    // pressão
                  Adafruit_BMP280::FILTER_X16,
                  Adafruit_BMP280::STANDBY_MS_500);
  gBmpHealth = SensorHealth();
  gBmpTempAvg.reset();
  gBmpPressAvg.reset();
  Serial.printf("[BMP280] OK | endereco 0x%02X | chip ID 0x%02X\n", BMP280_I2C_ADDRESS, id);
  return true;
}

void sampleBmp() {
  if (!gBmpPresent) {                                   // tenta reiniciar de tempos em tempos
    if (tBmpRetry.due()) gBmpPresent = initBmp280();
    return;
  }
  const float t = bmp.readTemperature();
  const float p = bmp.readPressure() / 100.0f;          // Pa -> hPa
  const bool valid = !isnan(t) && !isnan(p) && t > -40.0f && t < 85.0f &&
                     p > BMP_PRESSURE_MIN_HPA && p < BMP_PRESSURE_MAX_HPA;
  if (valid) {
    if (gBmpHealth.failures >= 3) Serial.println("[BMP280] Leitura restabelecida.");
    gBmpTempAvg.add(t);
    gBmpPressAvg.add(p);
    gBmpHealth.markValid();
  } else {
    gBmpHealth.markFailure();
    logSensorFailure("BMP280", gBmpHealth.failures);
    if (!gBmpHealth.isValid(BMP_STALE_MS)) { gBmpTempAvg.reset(); gBmpPressAvg.reset(); }
    if (gBmpHealth.failures >= SENSOR_FAILURE_LIMIT) {  // considera ausente e passa a tentar reiniciar
      gBmpPresent = false;
      Serial.println("[BMP280] Marcado como ausente; novas tentativas de inicializacao a cada 30 s.");
    }
  }
}

// =============================================================================
//  CLASSIFICAÇÕES
// =============================================================================
TempClass classifyTemperature(float t) {
  if (isnan(t)) return TempClass::NoData;
  if (t < TEMP_COLD_MAX_C) return TempClass::Cold;
  if (t < TEMP_MILD_MAX_C) return TempClass::Mild;
  if (t < TEMP_WARM_MAX_C) return TempClass::Warm;
  if (t < TEMP_HOT_MAX_C)  return TempClass::Hot;
  return TempClass::VeryHot;
}

HumClass classifyHumidity(float h) {
  if (isnan(h)) return HumClass::NoData;
  if (h < HUM_DRY_MAX_PCT)     return HumClass::Dry;
  if (h < HUM_COMFORT_MAX_PCT) return HumClass::Comfortable;
  if (h < HUM_HUMID_MAX_PCT)   return HumClass::Humid;
  return HumClass::VeryHumid;
}

GeneralState evaluateGeneral(const WeatherSnapshot& s) {
  if (s.light == LightState::Unknown) return GeneralState::Insufficient;   // sem base para concluir
  const bool bright = (s.light == LightState::Bright);
  const bool rain = (s.rain == RainState::Recent);
  if (bright) return rain ? GeneralState::BrightRain : GeneralState::BrightDry;
  return rain ? GeneralState::DarkRain : GeneralState::DarkDry;
}

// =============================================================================
//  HISTÓRICO E TENDÊNCIA DA PRESSÃO
//  Tendência = inclinação (regressão linear) da pressão nas últimas 3 h,
//  expressa em hPa/3 h. Usa vários pontos, então é pouco sensível a ruído.
// =============================================================================
void updatePressureTrend() {
  PressureTrend result;                                  // padrão: coletando dados
  if (gHistoryCount > 0) {
    const size_t oldestIdx = (gHistoryHead + HISTORY_SIZE - gHistoryCount) % HISTORY_SIZE;
    const size_t newestIdx = (gHistoryHead + HISTORY_SIZE - 1) % HISTORY_SIZE;
    const uint32_t newestT = gHistory[newestIdx].uptimeS;
    size_t n = 0;
    uint32_t firstT = 0, lastT = 0;
    double y0 = 0.0, sx = 0.0, sy = 0.0, sxx = 0.0, sxy = 0.0;
    for (size_t i = 0; i < gHistoryCount; i++) {
      const HistorySample& h = gHistory[(oldestIdx + i) % HISTORY_SIZE];
      if (isnan(h.pressureHpa)) continue;
      if ((uint32_t)(newestT - h.uptimeS) > PRESSURE_TREND_WINDOW_S) continue;
      if (n == 0) { firstT = h.uptimeS; y0 = h.pressureHpa; }
      const double x = (double)(h.uptimeS - firstT) / 3600.0;   // horas
      const double y = (double)h.pressureHpa - y0;
      sx += x; sy += y; sxx += x * x; sxy += x * y;
      lastT = h.uptimeS;
      n++;
    }
    if (n > 0) result.spanMinutes = (lastT - firstT) / 60;
    if (n >= PRESSURE_TREND_MIN_SAMPLES && (lastT - firstT) >= PRESSURE_TREND_MIN_SPAN_S) {
      const double denom = (double)n * sxx - sx * sx;
      if (denom > 1e-9) {
        const double slopeHpaPerHour = ((double)n * sxy - sx * sy) / denom;
        result.change3hHpa = (float)(slopeHpaPerHour * 3.0);
        if (result.change3hHpa >= PRESSURE_TREND_THRESHOLD_HPA_3H)       result.state = TrendState::Rising;
        else if (result.change3hHpa <= -PRESSURE_TREND_THRESHOLD_HPA_3H) result.state = TrendState::Falling;
        else                                                             result.state = TrendState::Steady;
      }
    }
  }
  gTrend = result;
}

// =============================================================================
//  SNAPSHOT
// =============================================================================
// Preenche hora real, mín/máx do dia, chuva de hoje e mudanças de luminosidade.
// Chamada só pelo loop()/setup(), então gDaily não precisa de mutex.
void applyClockAndDaily(WeatherSnapshot& s) {
  s.timeSynced = timeIsSynced();
  if (!s.timeSynced) return;
  const time_t now = time(nullptr);
  s.epoch = (uint32_t)now;
  const uint32_t cumulativePulses = s.pulses + gRainPulseOffset;
  struct tm tmv;
  localtime_r(&now, &tmv);
  const int key = (tmv.tm_year + 1900) * 10000 + (tmv.tm_mon + 1) * 100 + tmv.tm_mday;

  if (gDaily.dayKey != key) {                       // virou o dia (ou 1ª sincronização)
    const bool firstSync = (gDaily.dayKey == 0);
    gDaily = DailyStats();
    gDaily.dayKey = key;
    const uint32_t secsToday = (uint32_t)tmv.tm_hour * 3600u + (uint32_t)tmv.tm_min * 60u + (uint32_t)tmv.tm_sec;
    // Na 1ª sincronização, se a estação já estava ligada antes da meia-noite, os pulsos
    // anteriores não podem ser atribuídos a "hoje": o dia começa a contar daqui.
    gDaily.pulsesBase = (firstSync && s.uptimeS <= secsToday) ? 0 : cumulativePulses;
  }

  if (!isnan(s.temperatureC)) {
    if (!gDaily.hasTemp || s.temperatureC < gDaily.tMin) { gDaily.tMin = s.temperatureC; gDaily.tMinAt = s.epoch; }
    if (!gDaily.hasTemp || s.temperatureC > gDaily.tMax) { gDaily.tMax = s.temperatureC; gDaily.tMaxAt = s.epoch; }
    gDaily.hasTemp = true;
  }
  if (!isnan(s.humidityPct)) {
    if (!gDaily.hasHum || s.humidityPct < gDaily.hMin) gDaily.hMin = s.humidityPct;
    if (!gDaily.hasHum || s.humidityPct > gDaily.hMax) gDaily.hMax = s.humidityPct;
    gDaily.hasHum = true;
  }
  if (!isnan(s.rainRateMmH) && s.rainRateMmH > gDaily.rateMax) gDaily.rateMax = s.rainRateMmH;

  s.dailyValid = true;
  if (gDaily.hasTemp) { s.tMinC = gDaily.tMin; s.tMaxC = gDaily.tMax; s.tMinAt = gDaily.tMinAt; s.tMaxAt = gDaily.tMaxAt; }
  if (gDaily.hasHum)  { s.hMinPct = gDaily.hMin; s.hMaxPct = gDaily.hMax; }
  if (s.rainCalibrated) {
    const uint32_t today = (cumulativePulses >= gDaily.pulsesBase)
                               ? (cumulativePulses - gDaily.pulsesBase)
                               : cumulativePulses;
    s.rainTodayMm = (float)today * RAIN_MM_PER_PULSE;
    s.rateMaxTodayMmH = gDaily.rateMax;
  }

  // Última mudança de luminosidade (estimativa de nascer/pôr do sol pelo LDR)
  if (s.light != LightState::Unknown && s.light != gPrevLight) {
    if (gPrevLight != LightState::Unknown) {
      if (s.light == LightState::Bright) gBrightAtEpoch = s.epoch; else gDarkAtEpoch = s.epoch;
    }
    gPrevLight = s.light;
  }
  s.brightAt = gBrightAtEpoch;
  s.darkAt = gDarkAtEpoch;
}

WeatherSnapshot buildSnapshot() {
  WeatherSnapshot s;
  s.valid = true;
  s.builtAtMs = millis();
  s.uptimeS = uptimeSeconds();

  // --- DHT22
  s.dhtOk = gDhtHealth.isValid(DHT_STALE_MS) && gDhtTempAvg.count() > 0 && gDhtHumAvg.count() > 0;
  if (s.dhtOk) { s.dhtTempC = gDhtTempAvg.average(); s.humidityPct = gDhtHumAvg.average(); }

  // --- BMP280
  s.bmpOk = gBmpPresent && gBmpHealth.isValid(BMP_STALE_MS) && gBmpPressAvg.count() > 0;
  if (s.bmpOk) { s.bmpTempC = gBmpTempAvg.average(); s.pressureHpa = gBmpPressAvg.average(); }

  // --- Temperatura principal (DHT22; BMP280 só como reserva)
  if (s.dhtOk)      { s.temperatureC = s.dhtTempC; s.tempSource = TempSource::Dht22; }
  else if (s.bmpOk) { s.temperatureC = s.bmpTempC; s.tempSource = TempSource::Bmp280; }
  s.tempClass = classifyTemperature(s.temperatureC);
  s.humClass = classifyHumidity(s.humidityPct);
  s.tempDivergence = s.dhtOk && s.bmpOk && fabsf(s.dhtTempC - s.bmpTempC) > TEMP_SENSORS_DIVERGENCE_C;

  // --- Tendência da pressão
  if (s.bmpOk) {
    s.trend = gTrend.state;
    s.trendChange3hHpa = gTrend.change3hHpa;
    s.trendSpanMin = gTrend.spanMinutes;
  }

  // --- LDR
  if (gLdrAvg.count() > 0) {
    s.ldrAdc = gLdrAvg.average();
    s.ldrFault = (s.ldrAdc <= LDR_ADC_FAULT_LOW || s.ldrAdc >= LDR_ADC_FAULT_HIGH);
    s.ldrValid = gLdrAvg.isFull() && !s.ldrFault;
    float pct = (LDR_ADC_DARK_REFERENCE - s.ldrAdc) / (LDR_ADC_DARK_REFERENCE - LDR_ADC_BRIGHT_REFERENCE) * 100.0f;
    s.ldrRelativePct = pct < 0.0f ? 0.0f : (pct > 100.0f ? 100.0f : pct);
  }
  s.light = s.ldrValid ? gLightState : LightState::Unknown;

  // --- Pluviômetro
  uint32_t pulses;
  int64_t lastPulseUs;
  portENTER_CRITICAL(&gReedMux);
  pulses = gReedPulseCount;
  lastPulseUs = gReedLastPulseUs;
  portEXIT_CRITICAL(&gReedMux);
  s.reedClosed = (digitalRead(PIN_REED) == LOW);
  s.pulses = pulses;
  s.rainCalibrated = (RAIN_MM_PER_PULSE > 0.0f);
  if (s.rainCalibrated) s.rainMm = (float)pulses * RAIN_MM_PER_PULSE;
  if (lastPulseUs > 0) {
    s.hasLastPulse = true;
    const int64_t ageUs = esp_timer_get_time() - lastPulseUs;
    s.secondsSinceLastPulse = (uint32_t)(ageUs / 1000000LL);
    s.rain = (s.secondsSinceLastPulse <= RAIN_RECENT_WINDOW_S) ? RainState::Recent : RainState::None;
  }

  // --- Intensidade da chuva (mm/h) e acumulados (1 h e 24 h)
  {
    const int64_t nowUs = esp_timer_get_time();
    uint32_t pulses1h = 0;
    int64_t recent[RAIN_RATE_MAX_PULSES];
    uint8_t nRecent = 0;
    collectRainTimes(nowUs, pulses1h, recent, nRecent);
    if (!s.rainCalibrated) {
      s.rainIntensity = RainIntensity::NotCalibrated;
    } else {
      // 24 h: pulsos de agora menos os da amostra mais antiga do histórico (quando cheio).
      // Só o loop() escreve em gHistory, então esta leitura é segura aqui.
      uint32_t base24 = 0;
      if (gHistoryCount >= HISTORY_SIZE) base24 = gHistory[gHistoryHead].rainPulses;
      const uint32_t cumulativePulses = pulses + gRainPulseOffset;
      const uint32_t pulses24 = (cumulativePulses >= base24) ? (cumulativePulses - base24) : cumulativePulses;
      s.rainLastHourMm = (float)pulses1h * RAIN_MM_PER_PULSE;
      s.rain24hMm = (float)pulses24 * RAIN_MM_PER_PULSE;
      s.rainRateMmH = 0.0f;
      s.rainIntensity = RainIntensity::None;
      if (s.hasLastPulse && s.secondsSinceLastPulse <= RAIN_RECENT_WINDOW_S) {
        if (nRecent < 2) {                       // um único pulso: ainda não há intervalo
          s.rainIntensity = RainIntensity::Collecting;
          s.rainRateMmH = NAN;
        } else {
          const uint8_t m = nRecent - 1;         // número de intervalos usados
          const float spanS = (float)(recent[0] - recent[m]) / 1000000.0f;
          const float avgIntervalS = spanS / (float)m;
          const float ageS = (float)(nowUs - recent[0]) / 1000000.0f;
          // Se o próximo pulso demora mais que a média, a taxa cai gradualmente.
          float effS = fmaxf(avgIntervalS, ageS);
          if (effS < RAIN_MIN_INTERVAL_S) effS = RAIN_MIN_INTERVAL_S;
          s.rainRateMmH = RAIN_MM_PER_PULSE * 3600.0f / effS;
          if (s.rainRateMmH < RAIN_RATE_LIGHT_MAX_MMH)         s.rainIntensity = RainIntensity::Light;
          else if (s.rainRateMmH < RAIN_RATE_MODERATE_MAX_MMH) s.rainIntensity = RainIntensity::Moderate;
          else if (s.rainRateMmH < RAIN_RATE_HEAVY_MAX_MMH)    s.rainIntensity = RainIntensity::Heavy;
          else                                                 s.rainIntensity = RainIntensity::VeryHeavy;
        }
      }
    }
  }

  // --- MQ-135
  if (gMqAvg.count() > 0) {
    s.mqAdc = gMqAvg.average();
    s.mqBaseline = gMqBaseline;
    s.mqDelta = s.mqAdc - gMqBaseline;
    const uint64_t up = uptimeMs();
    if (up < MQ_WARMUP_MS) {
      s.air = AirState::WarmingUp;
      s.mqWarmupRemainingS = (uint32_t)((MQ_WARMUP_MS - up + 999) / 1000);
    } else if (!gMqAvg.isFull()) {
      s.air = AirState::NoData;
    } else if (s.mqAdc >= MQ_ADC_SATURATION) {
      s.air = AirState::Saturated;
    } else {
      s.air = static_cast<AirState>(gMqLevel);
    }
  }

  s.general = evaluateGeneral(s);
  applyClockAndDaily(s);
  return s;
}

void publishSnapshot(const WeatherSnapshot& s) {
  if (xSemaphoreTake(gDataMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
    gSharedSnapshot = s;
    xSemaphoreGive(gDataMutex);
  }
}

bool copySnapshot(WeatherSnapshot& out) {
  if (xSemaphoreTake(gDataMutex, pdMS_TO_TICKS(100)) != pdTRUE) return false;
  out = gSharedSnapshot;
  xSemaphoreGive(gDataMutex);
  return out.valid;
}

void recordHistorySample() {
  const WeatherSnapshot s = buildSnapshot();
  HistorySample h;
  h.uptimeS = s.uptimeS;
  h.temperatureC = s.temperatureC;
  h.humidityPct = s.humidityPct;
  h.pressureHpa = s.pressureHpa;
  h.ldrAdc = isnan(s.ldrAdc) ? 0 : (uint16_t)s.ldrAdc;
  h.mqAdc = isnan(s.mqAdc) ? 0 : (uint16_t)s.mqAdc;
  h.rainPulses = s.pulses + gRainPulseOffset;
  if (xSemaphoreTake(gDataMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
    gHistory[gHistoryHead] = h;
    gHistoryHead = (gHistoryHead + 1) % HISTORY_SIZE;
    if (gHistoryCount < HISTORY_SIZE) gHistoryCount++;
    xSemaphoreGive(gDataMutex);
  }
  updatePressureTrend();
}

// Copia (do mais antigo ao mais novo) pressão e temperatura para o painel.
bool copyHistoryForWeb(float* pressure, float* temperature, size_t& n, uint32_t& newestUptimeS) {
  if (xSemaphoreTake(gDataMutex, pdMS_TO_TICKS(100)) != pdTRUE) return false;
  n = gHistoryCount;
  newestUptimeS = (n > 0) ? gHistory[(gHistoryHead + HISTORY_SIZE - 1) % HISTORY_SIZE].uptimeS : 0;
  const size_t oldest = (gHistoryHead + HISTORY_SIZE - gHistoryCount) % HISTORY_SIZE;
  for (size_t i = 0; i < n; i++) {
    const HistorySample& h = gHistory[(oldest + i) % HISTORY_SIZE];
    pressure[i] = h.pressureHpa;
    temperature[i] = h.temperatureC;
  }
  xSemaphoreGive(gDataMutex);
  return true;
}

// =============================================================================
//  MONITOR SERIAL
// =============================================================================
void printAnalysisNotes(const WeatherSnapshot& s) {
  if (s.trend == TrendState::Falling)
    Serial.println("- Pressao em queda: indicativo auxiliar, NAO confirma chuva.");
  if (s.humClass == HumClass::VeryHumid && s.rain == RainState::None)
    Serial.println("- Umidade relativa elevada: NAO confirma chuva.");
  if (s.air == AirState::Slight || s.air == AirState::Moderate || s.air == AirState::High)
    Serial.println("- MQ-135 com variacao na leitura (indicador independente do clima).");
  if (s.pulses > 0 && !s.rainCalibrated)
    Serial.println("- Pulsos contados, mas a balanca nao esta calibrada: sem volume em mm.");
  if (s.tempDivergence)
    Serial.println("- DHT22 e BMP280 divergem na temperatura: verifique o posicionamento dos sensores.");
  if (!s.dhtOk) Serial.println("- DHT22 sem leitura valida.");
  if (!s.bmpOk) Serial.println("- BMP280 sem leitura valida.");
  if (s.ldrFault) Serial.println("- LDR fora da faixa esperada: verifique a ligacao.");
}

void printReport(const WeatherSnapshot& s) {
  char buf[24];
  Serial.println();
  Serial.println("========================================");
  Serial.println("       ESTACAO METEOROLOGICA ESP32");
  Serial.println("========================================");
  Serial.println();
  if (s.timeSynced) {
    char tb[24];
    fmtTime(s.epoch, "%d/%m/%Y %H:%M:%S", tb, sizeof(tb));
    Serial.printf("Data/hora: %s\n", tb);
  } else {
    Serial.println("Data/hora: aguardando sincronizacao NTP (precisa de Wi-Fi com internet)");
  }
  Serial.println();

  Serial.println("[ SENSORES ]");
  if (!isnan(s.temperatureC))
    Serial.printf("Temperatura: %.1f °C (%s, fonte: %s)\n", s.temperatureC,
                  LBL_TEMP[idx(s.tempClass)].text, LBL_TEMP_SOURCE[idx(s.tempSource)].text);
  else
    Serial.println("Temperatura: SEM DADOS (falha de leitura)");
  if (!isnan(s.humidityPct))
    Serial.printf("Umidade: %.1f %% (%s)\n", s.humidityPct, LBL_HUM[idx(s.humClass)].text);
  else
    Serial.println("Umidade: SEM DADOS (falha de leitura do DHT22)");
  if (!isnan(s.pressureHpa)) {
    Serial.printf("Pressao atmosferica: %.1f hPa\n", s.pressureHpa);
    if (s.trend == TrendState::Collecting)
      Serial.printf("Tendencia da pressao: COLETANDO DADOS (%lu de %lu min necessarios)\n",
                    (unsigned long)s.trendSpanMin, (unsigned long)(PRESSURE_TREND_MIN_SPAN_S / 60));
    else
      Serial.printf("Tendencia da pressao: %s (%+.1f hPa estimados em 3 h)\n",
                    LBL_TREND[idx(s.trend)].text, s.trendChange3hHpa);
  } else {
    Serial.println("Pressao atmosferica: SEM DADOS (falha de leitura do BMP280)");
  }
  Serial.println();

  Serial.println("[ LUMINOSIDADE ]");
  if (!isnan(s.ldrAdc))
    Serial.printf("LDR: %.0f ADC (limiar %.0f, histerese %.0f)\n", s.ldrAdc, LDR_THRESHOLD_ADC, LDR_HYSTERESIS_ADC);
  else
    Serial.println("LDR: SEM DADOS");
  Serial.printf("Condicao: %s\n", LBL_LIGHT[idx(s.light)].text);
  Serial.printf("Periodo estimado: %s\n", LBL_PERIOD[idx(s.light)].text);
  Serial.println();

  Serial.println("[ PRECIPITACAO ]");
  Serial.printf("Reed Switch: %s\n", s.reedClosed ? "FECHADO" : "ABERTO");
  Serial.printf("Pulsos registrados: %lu\n", (unsigned long)s.pulses);
  if (s.rainCalibrated) Serial.printf("Volume acumulado: %.2f mm\n", s.rainMm);
  else Serial.println("Volume acumulado: NAO CALIBRADO (defina RAIN_MM_PER_PULSE)");
  Serial.printf("Chuva: %s\n", LBL_RAIN[idx(s.rain)].text);
  if (s.rainCalibrated) {
    if (!isnan(s.rainRateMmH))
      Serial.printf("Intensidade: %.1f mm/h (%s)\n", s.rainRateMmH, LBL_INTENSITY[idx(s.rainIntensity)].text);
    else
      Serial.printf("Intensidade: %s\n", LBL_INTENSITY[idx(s.rainIntensity)].text);
    Serial.printf("Ultima hora: %.2f mm | Ultimas 24 h: %.2f mm\n", s.rainLastHourMm, s.rain24hMm);
  }
  if (s.hasLastPulse) {
    formatDuration(buf, sizeof(buf), s.secondsSinceLastPulse);
    Serial.printf("Ultimo pulso: ha %s\n", buf);
  }
  Serial.println();

  Serial.println("[ QUALIDADE DO AR ]");
  if (!isnan(s.mqAdc)) {
    Serial.printf("MQ-135: %.0f ADC (referencia %.0f, variacao %+.0f)\n", s.mqAdc, s.mqBaseline, s.mqDelta);
    if (s.air == AirState::WarmingUp)
      Serial.printf("Aquecimento: faltam cerca de %lu s\n", (unsigned long)s.mqWarmupRemainingS);
  } else {
    Serial.println("MQ-135: SEM DADOS");
  }
  Serial.printf("Indicador: %s\n", LBL_AIR[idx(s.air)].text);
  Serial.println();

  if (s.dailyValid) {
    char hmMin[12] = "--:--", hmMax[12] = "--:--";
    if (s.tMinAt) fmtTime(s.tMinAt, "%H:%M", hmMin, sizeof(hmMin));
    if (s.tMaxAt) fmtTime(s.tMaxAt, "%H:%M", hmMax, sizeof(hmMax));
    Serial.println("[ RESUMO DO DIA ]");
    if (!isnan(s.tMinC))
      Serial.printf("Temperatura: min %.1f °C (%s) | max %.1f °C (%s)\n", s.tMinC, hmMin, s.tMaxC, hmMax);
    if (!isnan(s.hMinPct))
      Serial.printf("Umidade: min %.0f %% | max %.0f %%\n", s.hMinPct, s.hMaxPct);
    if (s.rainCalibrated)
      Serial.printf("Chuva hoje: %.2f mm | intensidade maxima: %.1f mm/h\n", s.rainTodayMm, s.rateMaxTodayMmH);
    Serial.println();
  }

  Serial.println("[ REDE ]");
  if (WiFi.status() == WL_CONNECTED)
    Serial.printf("Wi-Fi: CONECTADO a \"%s\" | IP %s | sinal %d dBm\n", WIFI_SSID,
                  WiFi.localIP().toString().c_str(), WiFi.RSSI());
  else
    Serial.println("Wi-Fi: DESCONECTADO (leituras continuam sendo guardadas em memoria)");
  Serial.printf("Quedas de conexao: %lu | Amostras no historico: %lu\n",
                (unsigned long)gWifiDisconnects, (unsigned long)gHistoryCount);
  Serial.println();

  Serial.println("[ ANALISE GERAL ]");
  Serial.println(LBL_GENERAL[idx(s.general)].text);
  printAnalysisNotes(s);
  Serial.println("========================================");
}

// =============================================================================
//  PAINEL WEB (HTML/CSS/JS servidos diretamente pelo ESP32, sem internet)
// =============================================================================
const char INDEX_HTML[] PROGMEM = R"HTML(<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Estação meteorológica</title>
<style>
:root{--bg:#eef3f7;--panel:#fff;--line:#d3dde6;--ink:#12283b;--muted:#5d7287;
--ok:#2f7d57;--info:#2a6db0;--warn:#b7791f;--bad:#c2410c;--na:#8696a7;
--sky:#d7dee6;--sky-ink:#12283b}
@media(prefers-color-scheme:dark){:root{--bg:#0f1b2b;--panel:#15263b;--line:#27405c;--ink:#e6eef7;--muted:#92a7bd;
--ok:#5fc08d;--info:#6fb0f0;--warn:#e3b24d;--bad:#f08a5d;--na:#7b8da1;--sky:#22344a;--sky-ink:#e6eef7}}
body[data-periodo=dia]{--sky:#a9d4f1;--sky-ink:#0f2438}
body[data-periodo=noite]{--sky:#2a2d6b;--sky-ink:#f1f2ff}
body[data-chuva=recente]{--sky:#667a8d;--sky-ink:#fff}
*{box-sizing:border-box;margin:0}
body{background:var(--bg);color:var(--ink);font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.wrap{max-width:1040px;margin:0 auto;padding:max(18px,env(safe-area-inset-top)) 16px 44px}
header{display:flex;justify-content:space-between;align-items:flex-end;gap:12px;margin-bottom:14px}
h1{font-size:1.25rem;font-weight:650}
.muted{color:var(--muted)}small{font-size:.8rem}
.st{display:flex;align-items:center;gap:8px;margin-top:6px}
.st i{width:9px;height:9px;border-radius:50%;background:var(--c,var(--na));flex:none}
.st b{font-weight:550}
.ok{--c:var(--ok)}.info{--c:var(--info)}.warn{--c:var(--warn)}.bad{--c:var(--bad)}.na{--c:var(--na)}
.conn{text-align:right}.conn .st{justify-content:flex-end;margin:0}
.banner{background:var(--bad);color:#fff;border-radius:8px;padding:10px 14px;margin-bottom:12px;font-weight:550}
.ic{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round;flex:none}
.sky{display:flex;flex-wrap:wrap;gap:20px 40px;justify-content:space-between;align-items:center;
background:var(--sky);color:var(--sky-ink);border-radius:14px;padding:22px 24px;margin-bottom:12px;transition:background .6s}
.lbl{display:flex;align-items:center;gap:8px;font-weight:550;opacity:.85}
.temp{font-size:clamp(3.8rem,15vw,6.2rem);font-weight:300;line-height:1;letter-spacing:-.03em;margin:8px 0 6px;font-variant-numeric:tabular-nums}
.temp em{font-style:normal;font-size:.38em;letter-spacing:0;margin-left:.15em;opacity:.8}
.sky-sub{opacity:.85;min-height:1.4em}
.sum-box{flex:1 1 280px;max-width:440px}
.sum-box .ic{width:34px;height:34px}
.sum{font-size:1.35rem;font-weight:600;line-height:1.25;margin:8px 0 4px}
.per{opacity:.85}
ul{list-style:none;padding:0;margin-top:10px;display:grid;gap:4px;font-size:.92rem}
ul li{opacity:.92;padding-left:12px;position:relative}
ul li:before{content:"";position:absolute;left:0;top:.6em;width:5px;height:5px;border-radius:50%;background:currentColor}
.grid{display:grid;gap:12px;grid-template-columns:repeat(12,minmax(0,1fr))}
.c4,.c6,.c12{grid-column:span 12}
@media(min-width:640px){.c4,.c6{grid-column:span 6}}
@media(min-width:960px){.c4{grid-column:span 4}.c6{grid-column:span 6}}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:16px 18px}
.card h3{display:flex;align-items:center;gap:8px;font-size:1rem;font-weight:600}
.card .ic{color:var(--muted)}
.val{font-size:2.3rem;font-weight:300;line-height:1.1;margin-top:10px;font-variant-numeric:tabular-nums}
.val em{font-style:normal;font-size:1rem;color:var(--muted);margin-left:.3em}
.foot{margin-top:10px;font-size:.88rem;color:var(--muted)}
.rain-actions{display:flex;flex-wrap:wrap;align-items:center;gap:9px;margin-top:14px;padding-top:12px;border-top:1px solid var(--line)}
.rain-actions small{color:var(--muted);font-size:.82rem;flex:1 1 220px}
.btn-reset{border:1px solid var(--bad);background:transparent;color:var(--bad);border-radius:8px;padding:9px 13px;font:inherit;font-weight:600;cursor:pointer}
.btn-reset:disabled{opacity:.55;cursor:wait}
.btn-reset:focus-visible{outline:2px solid var(--ink);outline-offset:3px}
.meter{height:4px;border-radius:2px;background:var(--line);margin-top:12px;overflow:hidden}
.meter i{display:block;height:100%;width:0;background:var(--ink);opacity:.7;transition:width .5s}
.spark{width:100%;height:56px;margin-top:10px;display:block}
.spark path{fill:none;stroke:var(--ink);stroke-width:1.6;vector-effect:non-scaling-stroke;opacity:.75}
dl{display:grid;grid-template-columns:max-content 1fr;gap:6px 18px;margin-top:10px}
dt{color:var(--muted)}dd{font-variant-numeric:tabular-nums}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-top:12px}
.stats b{display:block;font-size:1.5rem;font-weight:400;font-variant-numeric:tabular-nums}
.stats small{color:var(--muted)}
.s2{grid-template-columns:repeat(2,1fr)}
.axis{display:flex;justify-content:space-between;font-size:.78rem;color:var(--muted);margin-top:2px}
.off .grid,.off .sky{opacity:.45;filter:grayscale(.7)}
footer{margin-top:18px;font-size:.84rem;color:var(--muted);max-width:70ch}
@media(prefers-reduced-motion:reduce){*{transition:none!important}}
</style>
</head>
<body data-periodo="indef" data-chuva="nenhuma">
<svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs>
<symbol id="i-temp" viewBox="0 0 24 24"><path d="M14 14.76V3.5a2.5 2.5 0 0 0-5 0v11.26a4.5 4.5 0 1 0 5 0z"/></symbol>
<symbol id="i-drop" viewBox="0 0 24 24"><path d="M12 2.69l5.66 5.66a8 8 0 1 1-11.31 0z"/></symbol>
<symbol id="i-gauge" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 12l3.5-3.5M12 6.5v1M6.5 12h1M17.5 12h-1"/></symbol>
<symbol id="i-sun" viewBox="0 0 24 24"><circle cx="12" cy="12" r="5"/><path d="M12 1v2M12 21v2M4.22 4.22l1.42 1.42M18.36 18.36l1.42 1.42M1 12h2M21 12h2M4.22 19.78l1.42-1.42M18.36 5.64l1.42-1.42"/></symbol>
<symbol id="i-moon" viewBox="0 0 24 24"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></symbol>
<symbol id="i-rain" viewBox="0 0 24 24"><path d="M16 13v8M8 13v8M12 15v8M20 16.58A5 5 0 0 0 18 7h-1.26A8 8 0 1 0 4 15.25"/></symbol>
<symbol id="i-wind" viewBox="0 0 24 24"><path d="M9.59 4.59A2 2 0 1 1 11 8H2m10.59 11.41A2 2 0 1 0 14 16H2m15.73-8.27A2.5 2.5 0 1 1 19.5 12H2"/></symbol>
<symbol id="i-wifi" viewBox="0 0 24 24"><path d="M5 12.55a11 11 0 0 1 14.08 0M1.42 9a16 16 0 0 1 21.16 0M8.53 16.11a6 6 0 0 1 6.95 0M12 20h.01"/></symbol>
</defs></svg>
<div class="wrap" id="wrap">
<header>
<div><h1>Estação meteorológica</h1><p class="muted">Painel local do ESP32</p></div>
<div class="conn"><div class="st na" id="conn"><i></i><b>Conectando…</b></div><small class="muted" id="age"></small><br><small class="muted" id="clock"></small></div>
</header>
<div class="banner" id="banner" role="alert" hidden></div>

<section class="sky">
<div>
<div class="lbl"><svg class="ic"><use href="#i-temp"/></svg>Temperatura</div>
<div class="temp"><span id="v-temp">—</span><em>°C</em></div>
<div class="sky-sub" id="s-temp"></div>
</div>
<div class="sum-box">
<svg class="ic"><use id="sky-use" href="#i-gauge"/></svg>
<p class="sum" id="sum">Aguardando dados da estação…</p>
<p class="per" id="per"></p>
<ul id="notes"></ul>
</div>
</section>

<main class="grid">
<article class="card c4">
<h3><svg class="ic"><use href="#i-drop"/></svg>Umidade do ar</h3>
<div class="val"><span id="v-umid">—</span><em>%</em></div>
<div class="st na" id="st-umid"><i></i><b>—</b></div>
<div class="meter"><i id="m-umid"></i></div>
<p class="foot" id="f-umid"></p>
</article>

<article class="card c4">
<h3><svg class="ic"><use href="#i-gauge"/></svg>Pressão atmosférica</h3>
<div class="val"><span id="v-pres">—</span><em>hPa</em></div>
<div class="st na" id="st-tend"><i></i><b>—</b></div>
<svg class="spark" viewBox="0 0 300 56" preserveAspectRatio="none" aria-hidden="true"><path id="spark" d=""/></svg>
<div class="axis"><span id="h-ini"></span><span id="h-fim"></span></div>
<p class="foot" id="f-pres"></p>
</article>

<article class="card c4">
<h3><svg class="ic"><use href="#i-sun"/></svg>Luminosidade</h3>
<div class="val"><span id="v-ldr">—</span><em>ADC</em></div>
<div class="st na" id="st-luz"><i></i><b>—</b></div>
<div class="meter"><i id="m-luz"></i></div>
<p class="foot" id="f-luz"></p>
</article>

<article class="card c6">
<h3><svg class="ic"><use href="#i-rain"/></svg>Chuva</h3>
<div class="val"><span id="v-taxa">—</span><em>mm/h</em></div>
<div class="st na" id="st-chuva"><i></i><b>—</b></div>
<div class="stats">
<div><b id="v-pulsos">—</b><small>pulsos</small></div>
<div><b id="v-mm">—</b><small id="u-mm">volume</small></div>
<div><b id="v-ult">—</b><small>último pulso</small></div>
</div>
<div class="stats s2">
<div><b id="v-1h">—</b><small>mm na última hora</small></div>
<div><b id="v-24h">—</b><small>mm nas últimas 24 h</small></div>
</div>
<p class="foot" id="f-chuva"></p>
<div class="rain-actions">
  <button type="button" id="reset-rain" class="btn-reset">Zerar pulsos desde o boot</button>
  <small id="reset-status" role="status" aria-live="polite">Zera somente o contador desde o boot; mantém o histórico e os acumulados de chuva.</small>
</div>
</article>

<article class="card c6">
<h3><svg class="ic"><use href="#i-wind"/></svg>Qualidade do ar</h3>
<div class="val"><span id="v-mq">—</span><em>ADC</em></div>
<div class="st na" id="st-ar"><i></i><b>—</b></div>
<p class="foot" id="f-ar"></p>
</article>

<article class="card c12">
<h3><svg class="ic"><use href="#i-temp"/></svg>Resumo do dia</h3>
<dl>
<dt>Temperatura</dt><dd id="r-temp">—</dd>
<dt>Umidade</dt><dd id="r-umid">—</dd>
<dt>Chuva hoje</dt><dd id="r-chuva">—</dd>
<dt>Luz mudou para</dt><dd id="r-luz">—</dd>
</dl>
<p class="foot" id="f-dia"></p>
</article>

<article class="card c12">
<h3><svg class="ic"><use href="#i-wifi"/></svg>Estação</h3>
<div class="st na" id="st-wifi"><i></i><b>—</b></div>
<dl>
<dt>Rede</dt><dd id="d-ssid">—</dd>
<dt>Endereço</dt><dd id="d-ip">—</dd>
<dt>Sinal</dt><dd id="d-rssi">—</dd>
<dt>Ligada há</dt><dd id="d-up">—</dd>
<dt>Sensores</dt><dd id="d-sens">—</dd>
</dl>
</article>
</main>
<footer>Luminosidade indica claridade, não confirma sol. Umidade alta não confirma chuva.
A tendência de pressão é apenas um indício auxiliar. O MQ-135 mostra variação na leitura, não a concentração de gases.</footer>
</div>

<script>
(function(){
'use strict';
var REFRESH_MS=3000,TIMEOUT_MS=4000,STALE_MS=15000,HIST_MS=60000;
var $=function(i){return document.getElementById(i)};
var num=function(v,d){return v==null?'—':Number(v).toFixed(d).replace('.',',')};
var sgn=function(v){return (v>0?'+':'')+num(v,1)};
var M={
temp:{na:['Sem dados','na'],frio:['Frio','info'],ameno:['Ameno','ok'],morno:['Morno','ok'],quente:['Quente','warn'],muito_quente:['Muito quente','bad']},
umid:{na:['Sem dados','na'],seco:['Seco','warn'],confortavel:['Confortável','ok'],umido:['Úmido','info'],muito_umido:['Muito úmido','info']},
tend:{coletando:['Coletando dados','na','…'],subindo:['Subindo','info','↗'],estavel:['Estável','ok','→'],caindo:['Caindo','warn','↘']},
luz:{indef:['Indefinido','na'],escuro:['Ambiente escuro','info'],claro:['Ambiente claro','warn']},
chuva:{nenhuma:['Sem chuva detectada','ok'],recente:['Chuva detectada recentemente','info']},
intens:{nenhuma:['Sem chuva','ok'],calculando:['Calculando intensidade…','info'],fraca:['Chuva fraca','info'],moderada:['Chuva moderada','info'],forte:['Chuva forte','warn'],muito_forte:['Chuva muito forte','bad']},
ar:{referencia:['Leitura de referência','ok'],leve:['Alteração leve','warn'],moderada:['Alteração moderada','warn'],elevada:['Alteração elevada','bad'],aquecendo:['Aquecendo o sensor','na'],saturado:['Saturado: verificar circuito','bad'],sem_dados:['Sem dados','na']},
analise:{insuficiente:'Dados insuficientes para uma conclusão.',claro_sem_chuva:'Ambiente claro, sem chuva detectada.',escuro_sem_chuva:'Ambiente escuro, sem chuva detectada.',claro_com_chuva:'Ambiente claro, com chuva detectada recentemente.',escuro_com_chuva:'Ambiente escuro, com chuva detectada recentemente.'},
periodo:{dia:'Dia estimado',noite:'Noite estimada',indef:'Período indefinido'}
};
function st(id,text,lvl,arrow){var e=$(id);e.className='st '+lvl;e.querySelector('b').textContent=(arrow?arrow+' ':'')+text}
function dur(s){if(s==null)return '—';if(s<60)return s+' s';if(s<3600)return Math.floor(s/60)+' min';
if(s<86400)return Math.floor(s/3600)+' h '+Math.floor(s%3600/60)+' min';return Math.floor(s/86400)+' d '+Math.floor(s%86400/3600)+' h'}
function rssiTxt(r){if(r==null||r===0)return '—';var q=r>=-60?'excelente':r>=-70?'bom':r>=-80?'razoável':'fraco';return q+' ('+r+' dBm)'}

function render(d){
var B=document.body;B.dataset.periodo=d.periodo;B.dataset.chuva=d.chuva;
$('v-temp').textContent=num(d.temp,1);
var t=M.temp[d.temp_cls]||M.temp.na,s=t[0];
if(d.temp!=null){
 if(d.temp_src==='bmp280')s+=', leitura de reserva do BMP280';
 else if(d.temp_bmp!=null)s+=', BMP280 em '+num(d.temp_bmp,1)+' °C';
}
$('s-temp').textContent=s;

$('v-umid').textContent=num(d.umid,1);
var u=M.umid[d.umid_cls]||M.umid.na;st('st-umid',u[0],u[1]);
$('m-umid').style.width=(d.umid==null?0:Math.max(0,Math.min(100,d.umid)))+'%';
$('f-umid').textContent=(d.umid_cls==='umido'||d.umid_cls==='muito_umido')?'Umidade alta não confirma chuva.':'';

$('v-pres').textContent=num(d.pres,1);
var tn=M.tend[d.pres_tend]||M.tend.coletando;st('st-tend',tn[0],tn[1],tn[2]);
$('f-pres').textContent=d.pres_tend==='coletando'
 ?'Coletando histórico: '+d.pres_min+' de '+d.pres_min_req+' min necessários. Pressão na altitude da estação.'
 :'Variação estimada: '+sgn(d.pres_var)+' hPa em 3 h. Pressão na altitude da estação.';

$('v-ldr').textContent=num(d.ldr,0);
var l=M.luz[d.luz]||M.luz.indef;st('st-luz',l[0],l[1]);
$('m-luz').style.width=(d.ldr_pct==null?0:d.ldr_pct)+'%';
$('f-luz').textContent=M.periodo[d.periodo]+'. Mede claridade, não confirma sol.';

var c=(d.chuva_int==='sem_calib')?(M.chuva[d.chuva]||M.chuva.nenhuma):(M.intens[d.chuva_int]||M.chuva.nenhuma);st('st-chuva',c[0],c[1]);
$('v-taxa').textContent=num(d.chuva_taxa,1);
$('v-1h').textContent=num(d.chuva_1h,2);
$('v-24h').textContent=num(d.chuva_24h,2);
$('v-pulsos').textContent=d.pulsos;
if(d.calib){$('v-mm').textContent=num(d.mm,2);$('u-mm').textContent='mm desde que ligou'}
else{$('v-mm').textContent='—';$('u-mm').textContent='volume não calibrado'}
$('v-ult').textContent=d.chuva_ult==null?'—':'há '+dur(d.chuva_ult);
$('f-chuva').textContent='Pluviômetro de báscula (reed switch '+d.reed+'), '+num(d.mm_pulso,2)+' mm por basculada. Intensidade estimada pelo intervalo entre basculadas; vale para pulsos dos últimos '+Math.round(d.chuva_jan/60)+' min. Totais zeram ao reiniciar.';

$('v-mq').textContent=num(d.mq,0);
var a=M.ar[d.ar]||M.ar.sem_dados;st('st-ar',a[0],a[1]);
$('f-ar').textContent=d.ar==='aquecendo'
 ?'Aquecimento: faltam cerca de '+dur(d.ar_resta)+'.'
 :(d.mq==null?'':'Referência '+num(d.mq_ref,0)+', variação '+sgn(d.mq_delta).replace(/,0$/,'')+'. Indicador independente do clima.');

st('st-wifi',d.wifi?'Conectado':'Wi-Fi desconectado',d.wifi?'ok':'bad');
$('d-ssid').textContent=d.ssid;$('d-ip').textContent=d.wifi?d.ip:'—';
$('d-rssi').textContent=d.wifi?rssiTxt(d.rssi):'—';
$('d-up').textContent=dur(d.up)+(d.reconex?' ('+d.reconex+' queda(s) de Wi-Fi)':'');
$('d-sens').textContent='DHT22 '+(d.dht_ok?'ok':'sem leitura')+', BMP280 '+(d.bmp_ok?'ok':'sem leitura');

$('clock').textContent=d.hora_ok?d.hora:'hora ainda não sincronizada';
if(d.dia_ok){
 var rt='—';
 if(d.tmin!=null)rt='mín. '+num(d.tmin,1)+' °C às '+d.tmin_h+' · máx. '+num(d.tmax,1)+' °C às '+d.tmax_h;
 $('r-temp').textContent=rt;
 $('r-umid').textContent=d.umin==null?'—':'mín. '+num(d.umin,0)+' % · máx. '+num(d.umax,0)+' %';
 $('r-chuva').textContent=d.calib?num(d.chuva_hoje,2)+' mm'+(d.taxa_max>0?' (intensidade máx. '+num(d.taxa_max,1)+' mm/h)':''):'báscula não calibrada';
 var lz=[];if(d.claro_as)lz.push('claro em '+d.claro_as);if(d.escuro_as)lz.push('escuro em '+d.escuro_as);
 $('r-luz').textContent=lz.length?lz.join(' · '):'ainda sem mudança registrada';
 $('f-dia').textContent='Valores desde a meia-noite (ou desde que a estação ligou, se foi depois). Horários de luz são estimados pelo LDR.';
}else{
 ['r-temp','r-umid','r-chuva','r-luz'].forEach(function(k){$(k).textContent='—'});
 $('f-dia').textContent='Aguardando a hora da internet (NTP) para calcular o resumo do dia.';
}
$('sum').textContent=M.analise[d.analise]||M.analise.insuficiente;
$('per').textContent=M.periodo[d.periodo];
$('sky-use').setAttribute('href',d.chuva==='recente'?'#i-rain':d.periodo==='noite'?'#i-moon':d.periodo==='dia'?'#i-sun':'#i-gauge');
var n=[];
if(d.pres_tend==='caindo')n.push('Pressão em queda: indício auxiliar, não confirma chuva.');
if(d.umid_cls==='muito_umido'&&d.chuva==='nenhuma')n.push('Umidade elevada, o que não confirma chuva.');
if(d.ar==='leve'||d.ar==='moderada'||d.ar==='elevada')n.push('MQ-135 com variação na leitura, indicador independente do clima.');
if(d.pulsos>0&&!d.calib)n.push('Báscula sem calibração: apenas contagem de pulsos, sem volume.');
if(d.temp_div)n.push('DHT22 e BMP280 divergem na temperatura.');
if(!d.dht_ok)n.push('DHT22 sem leitura válida.');
if(!d.bmp_ok)n.push('BMP280 sem leitura válida.');
var ul=$('notes');ul.textContent='';
n.forEach(function(x){var li=document.createElement('li');li.textContent=x;ul.appendChild(li)});
}

var lastOk=0,fails=0,loaded=false,lastHist=0,stale=false;
function online(ok,d){
 document.body.classList.toggle('off',!ok);
 var b=$('banner');
 if(!ok){b.hidden=false;b.textContent='Sem comunicação com a estação. Confirme que o ESP32 está ligado e que este aparelho está na mesma rede Wi-Fi. Tentando novamente…';st('conn','Sem comunicação','bad')}
 else if(d&&d.idade>STALE_MS){b.hidden=false;b.textContent='A estação respondeu, mas as leituras estão desatualizadas há '+Math.round(d.idade/1000)+' s.';st('conn','Dados desatualizados','warn')}
 else{b.hidden=true;st('conn','Conectado','ok')}
}
function spark(p,step){
 var pts=[];for(var i=0;i<p.length;i++)if(p[i]!=null)pts.push([i,p[i]]);
 var path=$('spark');if(pts.length<2||p.length<2){path.setAttribute('d','');return}
 var lo=Infinity,hi=-Infinity;pts.forEach(function(q){if(q[1]<lo)lo=q[1];if(q[1]>hi)hi=q[1]});
 if(hi-lo<2){var m=(hi+lo)/2;lo=m-1;hi=m+1}
 var n=p.length-1,d='';
 pts.forEach(function(q,k){d+=(k?'L':'M')+(q[0]/n*300).toFixed(1)+' '+(52-(q[1]-lo)/(hi-lo)*48).toFixed(1)})
 path.setAttribute('d',d);
}
function hist(){
 fetch('/historico',{cache:'no-store'}).then(function(r){return r.json()}).then(function(h){spark(h.p,h.intervalo);$('h-ini').textContent=h.ini||'';$('h-fim').textContent=h.fim||''}).catch(function(){});
}
var resetButton=$('reset-rain');
resetButton.addEventListener('click',async function(){
 if(!window.confirm('Zerar somente o contador de pulsos desde o boot? O histórico recente e os acumulados de chuva serão preservados.'))return;
 resetButton.disabled=true;
 $('reset-status').textContent='Solicitando reset ao ESP32…';
 try{
  var response=await fetch('/reset-pluviometro',{method:'POST',headers:{'Accept':'application/json'}});
  var result=await response.json();
  if(!response.ok||result.success!==true)throw new Error(result.message||'O ESP32 não confirmou o reset.');
  $('reset-status').textContent='Contador zerado. Histórico e acumulados de chuva preservados.';
  lastHist=0;
  await poll();
 }catch(error){$('reset-status').textContent='Falha no reset: '+error.message;}
 finally{resetButton.disabled=false;}
});

async function poll(){
 if(!document.hidden){
  var ctl=new AbortController(),to=setTimeout(function(){ctl.abort()},TIMEOUT_MS);
  try{
   var r=await fetch('/dados',{cache:'no-store',signal:ctl.signal});
   if(!r.ok)throw new Error('http '+r.status);
   var d=await r.json();fails=0;lastOk=Date.now();loaded=true;render(d);online(true,d);
   if(Date.now()-lastHist>HIST_MS){lastHist=Date.now();hist()}
  }catch(e){fails++;if(!loaded||fails>=2)online(false)}
  finally{clearTimeout(to)}
 }
 setTimeout(poll,REFRESH_MS);
}
setInterval(function(){if(lastOk)$('age').textContent='atualizado há '+Math.round((Date.now()-lastOk)/1000)+' s'},1000);
poll();
})();
</script>
</body>
</html>)HTML";

// =============================================================================
//  ROTAS HTTP (executam na tarefa "web"; apenas copiam dados já prontos)
// =============================================================================
// Campo de hora no JSON: null quando ainda não há hora real.
template <size_t N>
void addTimeField(JsonBuilder<N>& j, const char* key, uint32_t epoch, const char* fmt) {
  if (epoch == 0) {
    j.addNull(key);
    return;
  }

  char b[24];
  fmtTime(epoch, fmt, b, sizeof(b));
  j.addString(key, b);
}

void handleRoot() {
  server.sendHeader("Cache-Control", "no-cache");
  server.send_P(200, "text/html; charset=utf-8", INDEX_HTML);
}

void handleData() {
  WeatherSnapshot s;
  if (!copySnapshot(s)) {
    server.send(503, "application/json", "{\"erro\":\"dados ainda indisponiveis\"}");
    return;
  }
  JsonBuilder<JSON_BUFFER_SIZE>& j = gDataJson;
  const bool wifiUp = (WiFi.status() == WL_CONNECTED);
  j.begin();
  j.addInt("up", s.uptimeS);
  j.addInt("idade", (long long)(uint32_t)(millis() - s.builtAtMs));
  j.addFloat("temp", s.temperatureC, 1);
  j.addString("temp_src", LBL_TEMP_SOURCE[idx(s.tempSource)].code);
  j.addString("temp_cls", LBL_TEMP[idx(s.tempClass)].code);
  j.addFloat("temp_bmp", s.bmpTempC, 1);
  j.addBool("temp_div", s.tempDivergence);
  j.addFloat("umid", s.humidityPct, 1);
  j.addString("umid_cls", LBL_HUM[idx(s.humClass)].code);
  j.addFloat("pres", s.pressureHpa, 1);
  j.addString("pres_tend", LBL_TREND[idx(s.trend)].code);
  j.addFloat("pres_var", s.trendChange3hHpa, 1);
  j.addInt("pres_min", s.trendSpanMin);
  j.addInt("pres_min_req", PRESSURE_TREND_MIN_SPAN_S / 60);
  j.addFloat("ldr", s.ldrAdc, 0);
  j.addFloat("ldr_pct", s.ldrRelativePct, 0);
  j.addString("luz", LBL_LIGHT[idx(s.light)].code);
  j.addString("periodo", LBL_PERIOD[idx(s.light)].code);
  j.addString("reed", s.reedClosed ? "fechado" : "aberto");
  j.addInt("pulsos", s.pulses);
  j.addString("chuva", LBL_RAIN[idx(s.rain)].code);
  if (s.hasLastPulse) j.addInt("chuva_ult", s.secondsSinceLastPulse); else j.addNull("chuva_ult");
  j.addInt("chuva_jan", RAIN_RECENT_WINDOW_S);
  j.addBool("calib", s.rainCalibrated);
  j.addFloat("mm", s.rainMm, 2);
  j.addFloat("mm_pulso", RAIN_MM_PER_PULSE, 2);
  j.addString("chuva_int", LBL_INTENSITY[idx(s.rainIntensity)].code);
  j.addFloat("chuva_taxa", s.rainRateMmH, 1);
  j.addFloat("chuva_1h", s.rainLastHourMm, 2);
  j.addFloat("chuva_24h", s.rain24hMm, 2);
  j.addFloat("mq", s.mqAdc, 0);
  j.addFloat("mq_ref", s.mqBaseline, 0);
  j.addFloat("mq_delta", s.mqDelta, 0);
  j.addString("ar", LBL_AIR[idx(s.air)].code);
  j.addInt("ar_resta", s.mqWarmupRemainingS);
  j.addString("analise", LBL_GENERAL[idx(s.general)].code);
  j.addBool("dht_ok", s.dhtOk);
  j.addBool("bmp_ok", s.bmpOk);
  j.addBool("hora_ok", s.timeSynced);
  addTimeField(j, "hora", s.epoch, "%d/%m/%Y %H:%M:%S");
  j.addBool("dia_ok", s.dailyValid);
  j.addFloat("tmin", s.tMinC, 1);
  addTimeField(j, "tmin_h", s.tMinAt, "%H:%M");
  j.addFloat("tmax", s.tMaxC, 1);
  addTimeField(j, "tmax_h", s.tMaxAt, "%H:%M");
  j.addFloat("umin", s.hMinPct, 0);
  j.addFloat("umax", s.hMaxPct, 0);
  j.addFloat("chuva_hoje", s.rainTodayMm, 2);
  j.addFloat("taxa_max", s.rateMaxTodayMmH, 1);
  addTimeField(j, "claro_as", s.brightAt, "%d/%m %H:%M");
  addTimeField(j, "escuro_as", s.darkAt, "%d/%m %H:%M");
  j.addBool("wifi", wifiUp);
  j.addString("ssid", WIFI_SSID);
  j.addString("ip", wifiUp ? WiFi.localIP().toString().c_str() : "");
  j.addInt("rssi", wifiUp ? WiFi.RSSI() : 0);
  j.addInt("reconex", gWifiDisconnects);
  j.end();
  server.sendHeader("Cache-Control", "no-store");
  server.send_P(200, "application/json", j.c_str());
}

void handleHistory() {
  static float pressure[HISTORY_SIZE];
  static float temperature[HISTORY_SIZE];
  size_t n = 0;
  uint32_t newestUp = 0;
  if (!copyHistoryForWeb(pressure, temperature, n, newestUp)) {
    server.send(503, "application/json", "{\"erro\":\"historico indisponivel\"}");
    return;
  }
  JsonBuilder<HISTORY_JSON_SIZE>& j = gHistoryJson;
  j.begin();
  j.addInt("intervalo", HISTORY_INTERVAL_MS / 1000);
  j.addInt("n", (long long)n);
  // Horário real da 1ª e da última amostra (a hora de cada amostra = agora - idade).
  if (n > 0 && timeIsSynced()) {
    const uint32_t ageS = uptimeSeconds() - newestUp;
    const uint32_t lastEpoch = (uint32_t)time(nullptr) - ageS;
    const uint32_t firstEpoch = lastEpoch - (uint32_t)(n - 1) * (HISTORY_INTERVAL_MS / 1000);
    char a[16], b[16];
    fmtTime(firstEpoch, "%d/%m %H:%M", a, sizeof(a));
    fmtTime(lastEpoch, "%d/%m %H:%M", b, sizeof(b));
    j.addString("ini", a);
    j.addString("fim", b);
  } else {
    j.addNull("ini");
    j.addNull("fim");
  }
  j.beginArray("p");
  for (size_t i = 0; i < n; i++) j.arrayFloat(pressure[i], 1);
  j.endArray();
  j.beginArray("t");
  for (size_t i = 0; i < n; i++) j.arrayFloat(temperature[i], 1);
  j.endArray();
  j.end();
  server.sendHeader("Cache-Control", "no-store");
  server.send_P(200, "application/json", j.c_str());
}

void handleNotFound() {
  server.send(404, "text/plain", "Pagina nao encontrada");
}

void handleResetRain() {
  if (!requestRainReset()) {
    server.send(409, "application/json",
                "{\"success\":false,\"message\":\"Reset ja solicitado.\"}");
    return;
  }

  server.send(200, "application/json",
              "{\"success\":true,\"message\":\"Reset dos dados de chuva solicitado.\"}");
}

// =============================================================================
//  WI-FI (não bloqueante) E TAREFA WEB
// =============================================================================
void wifiInit() {
  WiFi.persistent(false);                 // não grava credenciais na flash a cada conexão
  WiFi.setHostname(STATION_HOSTNAME);
  WiFi.mode(WIFI_STA);                    // modo Station
  WiFi.setAutoReconnect(true);
  if (WIFI_DISABLE_POWER_SAVE) WiFi.setSleep(false);
  Serial.printf("[WIFI] Modo estacao (STA). Rede: \"%s\" (somente 2,4 GHz)\n", WIFI_SSID);
}

void onWifiConnected() {
  const String ip = WiFi.localIP().toString();
  Serial.printf("[WIFI] Conectado a \"%s\" | IP recebido: %s | sinal: %d dBm\n", WIFI_SSID, ip.c_str(), WiFi.RSSI());
  configTzTime(TIMEZONE_POSIX, NTP_SERVER_1, NTP_SERVER_2, NTP_SERVER_3);   // inicia/reinicia o NTP
  Serial.printf("[NTP] Sincronizando a hora (fuso %s)...\n", TIMEZONE_POSIX);
  if (!gServerStarted) {
    server.on("/", HTTP_GET, handleRoot);
    server.on("/dados", HTTP_GET, handleData);
    server.on("/historico", HTTP_GET, handleHistory);
    server.on("/reset-pluviometro", HTTP_POST, handleResetRain);
    server.onNotFound(handleNotFound);
    server.begin();
    gServerStarted = true;
    Serial.println("[WEB] Servidor HTTP iniciado na porta 80.");
  }
  Serial.printf("[WEB] Abra no navegador: http://%s/\n", ip.c_str());
  if (gMdnsStarted) MDNS.end();
  gMdnsStarted = MDNS.begin(STATION_HOSTNAME);
  if (gMdnsStarted) {
    MDNS.addService("http", "tcp", HTTP_PORT);
    Serial.printf("[WEB] Tambem disponivel em: http://%s.local/\n", STATION_HOSTNAME);
  }
}

// Chamada continuamente pela tarefa web: nunca espera pela conexão.
void wifiMaintain() {
  if (WiFi.status() == WL_CONNECTED) {
    if (!gWifiWasConnected) {
      gWifiWasConnected = true;
      gWifiAttempts = 0;
      onWifiConnected();
    }
    return;
  }
  if (gWifiWasConnected) {
    gWifiWasConnected = false;
    gWifiDisconnects++;
    Serial.println("[WIFI] Conexao perdida. A estacao segue lendo sensores e guardando dados; reconectando...");
  }
  if (!tWifiRetry.due()) return;
  gWifiAttempts++;
  if (gWifiAttempts > WIFI_ATTEMPTS_BEFORE_RADIO_RESET) {
    Serial.println("[WIFI] Varias tentativas sem sucesso: reiniciando o radio Wi-Fi.");
    WiFi.mode(WIFI_OFF);
    vTaskDelay(pdMS_TO_TICKS(200));
    WiFi.setHostname(STATION_HOSTNAME);
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);
    if (WIFI_DISABLE_POWER_SAVE) WiFi.setSleep(false);
    gWifiAttempts = 1;
  }
  Serial.printf("[WIFI] Tentativa %u de conexao a \"%s\"...\n", (unsigned)gWifiAttempts, WIFI_SSID);
  WiFi.disconnect();
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);   // retorna imediatamente
}

void webTask(void* /*param*/) {
  wifiInit();
  for (;;) {
    wifiMaintain();
    if (gServerStarted) server.handleClient();
    vTaskDelay(pdMS_TO_TICKS(WEB_TASK_PERIOD_MS));
  }
}

// =============================================================================
//  SETUP E LOOP
// =============================================================================
void setup() {
  Serial.begin(115200);
  delay(250);   // única espera do programa: só deixa a porta serial estabilizar
  Serial.println();
  Serial.println("Iniciando estacao meteorologica ESP32...");

  // ADC: GPIO34 e GPIO35 pertencem ao ADC1 (funciona com o Wi-Fi ligado).
  // Atenuação de 11 dB = faixa de ~0 a ~3,1 V no pino.
  analogReadResolution(12);
  analogSetPinAttenuation(PIN_LDR, ADC_11db);
  analogSetPinAttenuation(PIN_GAS, ADC_11db);

  Wire.begin(PIN_SDA, PIN_SCL);
  Wire.setClock(100000);
  gBmpPresent = initBmp280();
  if (!gBmpPresent) Serial.println("[BMP280] Seguindo sem BMP280; novas tentativas a cada 30 s.");

  dht.begin();
  initReedSwitch();

  Serial.printf("[MQ-135] Aquecendo por %lu s antes de classificar a variacao.\n",
                (unsigned long)(MQ_WARMUP_MS / 1000));
  if (RAIN_MM_PER_PULSE <= 0.0f)
    Serial.println("[CHUVA] Balanca NAO calibrada: somente a contagem de pulsos sera exibida.");

  gDataMutex = xSemaphoreCreateMutex();
  gLastSnapshot = buildSnapshot();
  publishSnapshot(gLastSnapshot);

  // Wi-Fi + servidor web ficam em outra tarefa (núcleo 0) para nunca travar os sensores.
  if (xTaskCreatePinnedToCore(webTask, "web", WEB_TASK_STACK_BYTES, nullptr, 1, nullptr, 0) != pdPASS)
    Serial.println("[ERRO] Nao foi possivel criar a tarefa web (sem memoria?). Sensores seguem normalmente.");
}

void loop() {
  processSerialCommands();
  processRainReset();

  if (tLdr.due()) sampleLdr();
  if (tMq.due())  sampleMq();
  if (tDht.due()) sampleDht();
  if (tBmp.due()) sampleBmp();

  if (uptimeMs() >= gNextHistoryUptimeMs) {
    gNextHistoryUptimeMs = uptimeMs() + HISTORY_INTERVAL_MS;
    recordHistorySample();
  }

  // Atualiza o snapshot a cada segundo ou imediatamente quando entra um novo pulso de chuva.
  static uint32_t lastSeenPulses = 0;
  const uint32_t pulsesNow = currentPulseCount();
  const bool newPulse = (pulsesNow != lastSeenPulses);
  lastSeenPulses = pulsesNow;
  if (tSnapshot.due() || newPulse) {
    gLastSnapshot = buildSnapshot();
    publishSnapshot(gLastSnapshot);
  }

  static bool ntpLogged = false;
  if (!ntpLogged && timeIsSynced()) {
    ntpLogged = true;
    char tb[24];
    fmtTime((uint32_t)time(nullptr), "%d/%m/%Y %H:%M:%S", tb, sizeof(tb));
    Serial.printf("[NTP] Hora sincronizada: %s\n", tb);
  }

  if (tSerial.due()) printReport(gLastSnapshot);

  delay(2);   // cede CPU; as interrupções do Reed Switch continuam ativas
}
