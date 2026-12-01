# 🌦️ Estação Meteorológica — ESP32

## 1. Sobre

Este projeto consiste no desenvolvimento de uma estação meteorológica utilizando uma placa ESP32 e diferentes sensores para monitoramento de condições ambientais.

O sistema realiza leituras periódicas de temperatura, umidade, pressão atmosférica, luminosidade, qualidade do ar e precipitação de chuva.

As informações são processadas pela ESP32 e apresentadas em tempo real por meio do Monitor Serial da Arduino IDE.

## 2. Hardware utilizado

| Componente | Função |
|---|---|
| ESP32 | Unidade central de processamento |
| DHT22 | Medição de temperatura e umidade |
| BMP280 | Medição de pressão atmosférica e temperatura |
| MQ-135 | Leitura analógica relacionada à qualidade do ar |
| LDR | Detecção de luminosidade |
| Reed Switch | Detecção das basculadas do pluviômetro |
| HX711 (opcional) | Leitura de célula de carga |

## 3. Mapeamento dos pinos

A configuração dos pinos está definida diretamente no código-fonte.

| Componente | GPIO ESP32 |
|---|---:|
| SDA (BMP280) | 21 |
| SCL (BMP280) | 22 |
| DHT22 | 17 |
| LDR | 34 |
| MQ-135 | 35 |
| Reed Switch | 27 |
| HX711 DT | 16 |
| HX711 SCK | 4 |

O BMP280 utiliza comunicação I2C, configurada no endereço `0x76`.

## 4. Funcionamento dos sensores

### DHT22 — Temperatura e umidade

Realiza a medição da temperatura ambiente em graus Celsius (°C) e da umidade relativa do ar (%).

- Intervalo de leitura: 2,5 segundos.
- Validação dos valores recebidos.
- Tolerância a falhas ocasionais de leitura.

### BMP280 — Pressão atmosférica

Responsável por medir a pressão atmosférica e também a temperatura.

- Pressão apresentada em hPa.
- Temperatura apresentada em °C.
- Intervalo de leitura: 2 segundos.
- Nova tentativa de inicialização a cada 10 segundos caso o sensor não seja encontrado.

A pressão registrada corresponde à pressão medida na estação, sem redução ao nível do mar.

### MQ-135 — Qualidade do ar

Realiza a leitura analógica do sensor MQ-135, utilizando o conversor ADC da ESP32.

O sistema apresenta:
- Valor bruto do ADC.
- Tensão medida no GPIO35.
- Tensão estimada na saída analógica do módulo.

**Importante:** o código apresenta leituras brutas e tensões. Ele não realiza calibração nem calcula concentrações de gases em ppm.

O sensor possui tempo mínimo de aquecimento de 2 minutos, sendo recomendado um período inicial de estabilização de 24 a 48 horas.

### LDR — Luminosidade

Responsável por detectar a intensidade de luz no ambiente.

- Leitura analógica de 12 bits.
- Conversão para percentual de 0% a 100%.
- Intervalo de leitura: 1 segundo.

A calibração pode ser ajustada conforme as condições de iluminação utilizando os valores `LDR_ADC_DARK` e `LDR_ADC_BRIGHT`.

### Pluviômetro — Reed Switch

O pluviômetro utiliza um interruptor magnético Reed Switch para detectar cada basculada do mecanismo de medição de chuva.

A cada basculada identificada, o sistema incrementa um contador.

**Configuração atual:**
- Pino: GPIO27.
- Calibração: 0,64 mm por basculada.
- Debounce: 100 ms.
- Detecção por interrupção.

O volume acumulado é calculado pela quantidade de basculadas multiplicada pelo valor de calibração.

Exemplo:

- 1 basculada = 0,64 mm.
- 5 basculadas = 3,20 mm.
- 10 basculadas = 6,40 mm.

### HX711 — Célula de carga (opcional)

O código possui suporte para o módulo HX711, permitindo realizar leituras brutas de uma célula de carga.

Por padrão, essa funcionalidade está desativada.

Para ativá-la, altere:

```cpp
#define ENABLE_HX711 0
```

Para:

```cpp
#define ENABLE_HX711 1
```

## 5. Bibliotecas necessárias

Instale as seguintes bibliotecas pelo Gerenciador de Bibliotecas da Arduino IDE:

- DHT sensor library — Adafruit.
- Adafruit Unified Sensor.
- Adafruit BMP280 Library.
- Adafruit BusIO (dependência do BMP280).
- HX711 Arduino Library — Bogdan Necula (somente se habilitar o HX711).

As bibliotecas `Arduino.h`, `Wire.h` e `esp_timer.h` fazem parte do ambiente de desenvolvimento ESP32.

## 6. Configuração da Arduino IDE

Para compilar e gravar o programa:

1. Instale a Arduino IDE.
2. Instale o pacote de placas ESP32 da Espressif Systems.
3. Selecione a placa **ESP32 Dev Module**.
4. Instale as bibliotecas necessárias.
5. Abra o arquivo `.ino`.
6. Selecione a porta COM correspondente à placa.
7. Compile e envie o código para a ESP32.

## 7. Monitor Serial

Após carregar o programa, abra o Monitor Serial da Arduino IDE.

Configure a velocidade para:

```text
115200 baud
```

O sistema apresenta um relatório a cada 5 segundos, contendo:

- Temperatura do DHT22.
- Umidade do DHT22.
- Temperatura do BMP280.
- Pressão atmosférica.
- Luminosidade.
- Leitura analógica do MQ-135.
- Chuva acumulada.
- Total de basculadas do pluviômetro.
- Estado do HX711, quando habilitado.

## 8. Intervalos de atualização

| Sensor / Processo | Intervalo |
|---|---:|
| DHT22 | 2,5 segundos |
| BMP280 | 2 segundos |
| LDR | 1 segundo |
| MQ-135 | 1 segundo |
| HX711 | 1 segundo |
| Relatório Serial | 5 segundos |

## 9. Estrutura do projeto

```text
arduino/
│
├── README.md
│
└── estacao_meteorologica.ino
```

## 10. Arquivo principal

O arquivo `estacao_meteorologica.ino` contém toda a programação da estação meteorológica, incluindo:

- Inicialização dos sensores.
- Configuração dos pinos GPIO.
- Coleta e validação das informações.
- Processamento das leituras.
- Contabilização da precipitação.
- Controle dos intervalos de atualização.
- Exibição dos resultados no Monitor Serial.

---

**Projeto UniAtmos — Estação Meteorológica**

Desenvolvido para monitoramento de condições ambientais utilizando ESP32 e sensores meteorológicos.