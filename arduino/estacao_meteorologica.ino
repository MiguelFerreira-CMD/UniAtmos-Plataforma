/*
 * ESTACAO METEOROLOGICA - ESP32 (Arduino IDE)
 *
 * Sensores: DHT22, BMP280, MQ-135 (ADC bruto), LDR, Reed Switch (pluviometro)
 * Opcional: HX711 (desativado por padrao - veja ENABLE_HX711)
 *
 * Bibliotecas (Gerenciador de Bibliotecas):
 *   - "DHT sensor library"      (Adafruit)
 *   - "Adafruit Unified Sensor" (Adafruit)
 *   - "Adafruit BMP280 Library" (Adafruit)  (instala "Adafruit BusIO" junto)
 *   - "HX711 Arduino Library"   (Bogdan Necula) -> somente se ENABLE_HX711 = 1
 * Placa: "esp32" by Espressif Systems (Gerenciador de Placas) -> "ESP32 Dev Module"
 *
 * Monitor Serial: 115200 baud.
 */

#include <Arduino.h>
#include <Wire.h>
#include <DHT.h>
#include <Adafruit_BMP280.h>
#include "esp_timer.h"

// ============================================================
// CONFIGURACAO
// ============================================================

// 1 = ativa o HX711 (leitura bruta da celula de carga). 0 = desativado.
#define ENABLE_HX711 0

#if ENABLE_HX711
  #include <HX711.h>
#endif

// ---- Pinos (conforme montagem fisica) ----
constexpr uint8_t PIN_I2C_SDA    = 21;
constexpr uint8_t PIN_I2C_SCL    = 22;
constexpr uint8_t PIN_DHT        = 17;
constexpr uint8_t PIN_LDR        = 34;  // ADC1, somente entrada
constexpr uint8_t PIN_MQ135      = 35;  // ADC1, somente entrada
constexpr uint8_t PIN_HX711_DT   = 16;
constexpr uint8_t PIN_HX711_SCK  = 4;
constexpr uint8_t PIN_RAIN_REED  = 27;

constexpr uint8_t BMP280_I2C_ADDRESS = 0x76;

// ---- Pluviometro ----
// Milimetros de chuva por basculada (1 mm = 1 L/m2).
// Informado: 0,64 mm. Conferencia: balde de 7 mL / area do funil de
// 10.929 mm2 = 7000 mm3 / 10929 mm2 = ~0,6405 mm.
// Se for 0, o mm acumulado nao e calculado.
constexpr float    RAIN_MM_PER_TIP    = 0.64f;
constexpr uint32_t RAIN_DEBOUNCE_MS   = 100;   // ignora pulsos mais proximos que isso

// ---- Calibracao do LDR (valores ADC de 12 bits) ----
// Ajuste medindo o ADC no escuro total e sob a luz maxima esperada.
constexpr int LDR_ADC_DARK   = 0;
constexpr int LDR_ADC_BRIGHT = 4095;

// ---- MQ-135 ----
constexpr uint32_t MQ135_WARMUP_MS = 120000UL;  // minimo de 2 min (ideal: burn-in 24-48 h na 1a vez)
// Divisor do guia de montagem: AO -> R1 (10k) -> no -> GPIO35, e no -> R2 (20k) -> GND.
// V_gpio = V_AO * R2/(R1+R2) = V_AO * 2/3  ->  V_AO = V_gpio * 1,5
constexpr float    MQ135_DIVIDER_R1_OHM = 10000.0f;
constexpr float    MQ135_DIVIDER_R2_OHM = 20000.0f;
// Acima disso o ADC (11 dB) satura: a leitura deixa de refletir o AO real (~4,6 V ou mais).
constexpr uint32_t MQ135_ADC_SATURATION_MV = 3100;

// ---- Intervalos (ms) ----
constexpr uint32_t DHT_INTERVAL_MS    = 2500;   // DHT22: minimo 2 s entre leituras
constexpr uint32_t BMP_INTERVAL_MS    = 2000;
constexpr uint32_t LDR_INTERVAL_MS    = 1000;
constexpr uint32_t MQ135_INTERVAL_MS  = 1000;
constexpr uint32_t HX711_INTERVAL_MS  = 1000;
constexpr uint32_t REPORT_INTERVAL_MS = 5000;
constexpr uint32_t BMP_RETRY_MS       = 10000;  // nova tentativa de init se falhou

constexpr uint8_t  ADC_SAMPLES = 16;

// ============================================================
// OBJETOS E ESTADO
// ============================================================

DHT dht(PIN_DHT, DHT22);
Adafruit_BMP280 bmp(&Wire);

// DHT22
float   dhtTemperatureC = NAN;
float   dhtHumidity     = NAN;
bool    dhtValid        = false;
uint8_t dhtFailures     = 0;

// BMP280
bool     bmpReady        = false;
float    bmpTemperatureC = NAN;
float    bmpPressureHpa  = NAN;
bool     bmpValid        = false;
uint32_t bmpLastInitTry  = 0;

// LDR
int   ldrRaw     = 0;
float ldrPercent = 0.0f;

// MQ-135
int      mq135Raw = 0;
uint32_t mq135Millivolts = 0;     // tensao medida no GPIO35 (apos o divisor)
uint32_t mq135AoMillivolts = 0;   // tensao estimada na saida AO do modulo

// Pluviometro (compartilhado com a ISR)
volatile uint32_t rainTipCount   = 0;
volatile int64_t  rainLastTipUs  = 0;
portMUX_TYPE      rainMux        = portMUX_INITIALIZER_UNLOCKED;
uint32_t          rainLastReportedCount = 0;

// HX711 (opcional)
#if ENABLE_HX711
HX711 loadCell;
#endif
bool hx711Ready = false;
bool hx711Valid = false;
long hx711NetRaw = 0;

// Temporizadores
uint32_t lastDhtMs = 0, lastBmpMs = 0, lastLdrMs = 0, lastMqMs = 0,
         lastHxMs = 0, lastReportMs = 0;

// ============================================================
// UTILITARIOS
// ============================================================

bool intervalElapsed(uint32_t &lastMs, uint32_t intervalMs) {
  uint32_t now = millis();
  if (now - lastMs >= intervalMs) {   // seguro contra overflow do millis()
    lastMs = now;
    return true;
  }
  return false;
}

int readAdcAveraged(uint8_t pin) {
  uint32_t sum = 0;
  for (uint8_t i = 0; i < ADC_SAMPLES; i++) sum += analogRead(pin);
  return sum / ADC_SAMPLES;
}

uint32_t readMillivoltsAveraged(uint8_t pin) {
  uint32_t sum = 0;
  for (uint8_t i = 0; i < ADC_SAMPLES; i++) sum += analogReadMilliVolts(pin);
  return sum / ADC_SAMPLES;
}

// ============================================================
// DHT22
// ============================================================

void setupDht() {
  dht.begin();
  // O DHT22 nao tem "begin com verificacao": a validade e conhecida na 1a leitura.
}

void updateDht() {
  float humidity = dht.readHumidity();
  float temperature = dht.readTemperature();

  bool invalid = isnan(humidity) || isnan(temperature) ||
                 humidity < 0.0f || humidity > 100.0f ||
                 temperature < -40.0f || temperature > 80.0f;

  if (invalid) {
    if (dhtFailures < 255) dhtFailures++;
    if (dhtFailures >= 3) dhtValid = false;  // tolera falhas esporadicas
    return;
  }
  dhtHumidity = humidity;
  dhtTemperatureC = temperature;
  dhtFailures = 0;
  dhtValid = true;
}

// ============================================================
// BMP280
// ============================================================

bool tryInitBmp() {
  bmpLastInitTry = millis();
  if (!bmp.begin(BMP280_I2C_ADDRESS)) {
    bmpReady = false;
    return false;
  }
  bmp.setSampling(Adafruit_BMP280::MODE_NORMAL,
                  Adafruit_BMP280::SAMPLING_X2,    // temperatura
                  Adafruit_BMP280::SAMPLING_X16,   // pressao
                  Adafruit_BMP280::FILTER_X16,
                  Adafruit_BMP280::STANDBY_MS_500);
  bmpReady = true;
  return true;
}

void updateBmp() {
  if (!bmpReady) {
    if (millis() - bmpLastInitTry >= BMP_RETRY_MS) tryInitBmp();
    bmpValid = false;
    return;
  }
  float pressurePa = bmp.readPressure();
  float temperature = bmp.readTemperature();
  float pressureHpa = pressurePa / 100.0f;

  if (isnan(pressurePa) || isnan(temperature) ||
      pressureHpa < 300.0f || pressureHpa > 1100.0f ||
      temperature < -40.0f || temperature > 85.0f) {
    bmpValid = false;
    return;
  }
  bmpPressureHpa = pressureHpa;   // pressao NA ESTACAO (nao reduzida ao nivel do mar)
  bmpTemperatureC = temperature;
  bmpValid = true;
}

// ============================================================
// LDR
// ============================================================

void updateLdr() {
  ldrRaw = readAdcAveraged(PIN_LDR);
  float span = (float)(LDR_ADC_BRIGHT - LDR_ADC_DARK);
  float pct = 100.0f * (ldrRaw - LDR_ADC_DARK) / span;
  ldrPercent = constrain(pct, 0.0f, 100.0f);
}

// ============================================================
// MQ-135 (somente valor bruto)
// ============================================================

void updateMq135() {
  mq135Raw = readAdcAveraged(PIN_MQ135);
  mq135Millivolts = readMillivoltsAveraged(PIN_MQ135);
  mq135AoMillivolts = (uint32_t)(mq135Millivolts *
      (MQ135_DIVIDER_R1_OHM + MQ135_DIVIDER_R2_OHM) / MQ135_DIVIDER_R2_OHM);
}

bool mq135WarmedUp() { return millis() >= MQ135_WARMUP_MS; }

// ============================================================
// PLUVIOMETRO (interrupcao + debounce)
// ============================================================

void IRAM_ATTR onRainTip() {
  int64_t nowUs = esp_timer_get_time();
  portENTER_CRITICAL_ISR(&rainMux);
  if ((nowUs - rainLastTipUs) >= (int64_t)RAIN_DEBOUNCE_MS * 1000) {
    rainTipCount++;
    rainLastTipUs = nowUs;
  }
  portEXIT_CRITICAL_ISR(&rainMux);
}

void setupRain() {
  pinMode(PIN_RAIN_REED, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(PIN_RAIN_REED), onRainTip, FALLING);
}

uint32_t getRainTipCount() {
  portENTER_CRITICAL(&rainMux);
  uint32_t count = rainTipCount;
  portEXIT_CRITICAL(&rainMux);
  return count;
}

bool rainIsConfigured() { return RAIN_MM_PER_TIP > 0.0f; }

float getRainAccumulatedMm() { return getRainTipCount() * RAIN_MM_PER_TIP; }

void processRainEvents() {
  uint32_t count = getRainTipCount();
  if (count != rainLastReportedCount) {
    rainLastReportedCount = count;
    Serial.printf("[CHUVA] Basculada detectada! Total: %lu\n", (unsigned long)count);
  }
}

// ============================================================
// HX711 (opcional)
// ============================================================

void setupHx711() {
#if ENABLE_HX711
  loadCell.begin(PIN_HX711_DT, PIN_HX711_SCK);
  uint32_t start = millis();
  while (!loadCell.is_ready() && millis() - start < 1000) delay(10);
  if (loadCell.is_ready()) {
    loadCell.tare(10);   // zera com a carga atual (bloqueia ~1 s, apenas no setup)
    hx711Ready = true;
  }
#endif
}

void updateHx711() {
#if ENABLE_HX711
  if (!hx711Ready) { hx711Valid = false; return; }
  if (!loadCell.is_ready()) return;     // nao bloqueia: tenta na proxima
  hx711NetRaw = loadCell.get_value(1);  // leitura bruta - offset (tara)
  hx711Valid = true;
#endif
}

// ============================================================
// RELATORIO SERIAL
// ============================================================

void printFloatOrError(const char *label, float value, bool valid,
                       const char *unit, uint8_t decimals) {
  Serial.print(label);
  if (valid) {
    Serial.print(value, decimals);
    Serial.print(' ');
    Serial.println(unit);
  } else {
    Serial.println(F("ERRO / sem leitura valida"));
  }
}

void printReport() {
  Serial.println();
  Serial.println(F("================================"));
  Serial.println(F("       ESTACAO METEOROLOGICA"));
  Serial.println(F("================================"));
  Serial.println();

  printFloatOrError("Temperatura (DHT22):  ", dhtTemperatureC, dhtValid, "°C", 1);
  printFloatOrError("Umidade (DHT22):      ", dhtHumidity, dhtValid, "%", 1);
  printFloatOrError("Temperatura (BMP280): ", bmpTemperatureC, bmpValid, "°C", 1);
  printFloatOrError("Pressao (BMP280):     ", bmpPressureHpa, bmpValid, "hPa", 1);

  Serial.printf("Luminosidade:         %.0f %% (ADC: %d)\n", ldrPercent, ldrRaw);

  Serial.printf("Qualidade do ar (ADC): %d  (%lu mV no pino | AO ~%lu mV)", mq135Raw,
                (unsigned long)mq135Millivolts, (unsigned long)mq135AoMillivolts);
  if (mq135Millivolts >= MQ135_ADC_SATURATION_MV) Serial.print(F("  [ADC saturado]"));
  if (!mq135WarmedUp()) Serial.print(F("  [aquecendo - valor instavel]"));
  Serial.println();

  if (rainIsConfigured()) {
    Serial.printf("Chuva acumulada:      %.2f mm\n", getRainAccumulatedMm());
  } else {
    Serial.println(F("Chuva acumulada:      NAO CONFIGURADO (defina RAIN_MM_PER_TIP)"));
  }
  Serial.printf("Total de basculadas:  %lu\n", (unsigned long)getRainTipCount());

#if ENABLE_HX711
  if (!hx711Ready)       Serial.println(F("HX711 (bruto):        ERRO - modulo nao respondeu"));
  else if (!hx711Valid)  Serial.println(F("HX711 (bruto):        aguardando leitura"));
  else                   Serial.printf("HX711 (bruto-tara):   %ld\n", hx711NetRaw);
#else
  Serial.println(F("HX711:                desativado"));
#endif

  Serial.println();
  Serial.println(F("================================"));
}

// ============================================================
// SETUP / LOOP
// ============================================================

void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println(F("\nIniciando estacao meteorologica..."));

  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);

  analogReadResolution(12);
  analogSetPinAttenuation(PIN_LDR, ADC_11db);
  analogSetPinAttenuation(PIN_MQ135, ADC_11db);

  setupDht();

  if (tryInitBmp()) Serial.println(F("[OK]   BMP280 inicializado (0x76)"));
  else Serial.println(F("[ERRO] BMP280 nao encontrado em 0x76 (nova tentativa a cada 10 s)"));

  setupRain();
  Serial.println(F("[OK]   Pluviometro (reed) em GPIO27 com interrupcao"));

  setupHx711();
#if ENABLE_HX711
  Serial.println(hx711Ready ? F("[OK]   HX711 inicializado") : F("[ERRO] HX711 nao respondeu"));
#endif

  if (!rainIsConfigured()) {
    Serial.println(F("[AVISO] RAIN_MM_PER_TIP = 0: mm de chuva nao sera calculado."));
  }
}

void loop() {
  if (intervalElapsed(lastDhtMs, DHT_INTERVAL_MS))     updateDht();
  if (intervalElapsed(lastBmpMs, BMP_INTERVAL_MS))     updateBmp();
  if (intervalElapsed(lastLdrMs, LDR_INTERVAL_MS))     updateLdr();
  if (intervalElapsed(lastMqMs, MQ135_INTERVAL_MS))    updateMq135();
#if ENABLE_HX711
  if (intervalElapsed(lastHxMs, HX711_INTERVAL_MS))    updateHx711();
#endif

  processRainEvents();

  if (intervalElapsed(lastReportMs, REPORT_INTERVAL_MS)) printReport();
}