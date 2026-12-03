# 🌦️ Estação Meteorológica — ESP32 | UniAtmos

## 1. Sobre

Este projeto consiste no desenvolvimento de uma estação meteorológica utilizando uma placa ESP32 e diferentes sensores para monitoramento de condições ambientais.

A estação realiza leituras periódicas de temperatura, umidade, pressão atmosférica, luminosidade, informações relacionadas à qualidade do ar e precipitação de chuva.

Os dados são processados pela ESP32 e disponibilizados por meio de um servidor HTTP integrado ao firmware, permitindo que o backend Python/FastAPI do UniAtmos consulte as informações pela rede Wi-Fi.

O sistema também apresenta informações pelo Monitor Serial para facilitar o acompanhamento e a identificação de possíveis problemas.

## 2. Hardware utilizado

| Componente | Função |
|---|---|
| ESP32 | Unidade central de processamento |
| DHT22 | Medição de temperatura e umidade |
| BMP280 | Medição de pressão atmosférica e temperatura |
| MQ-135 | Leitura analógica relacionada à qualidade do ar |
| LDR | Detecção de luminosidade |
| Reed Switch | Detecção das basculadas do pluviômetro |

O HX711 não está implementado na versão atual do firmware.

## 3. Mapeamento dos pinos

A configuração dos pinos está definida diretamente no código-fonte.

| Componente | GPIO ESP32 |
|---|---:|
| SDA (BMP280) | 21 |
| SCL (BMP280) | 22 |
| DHT22 | 4 |
| LDR | 34 |
| MQ-135 | 35 |
| Reed Switch | 16 |

O BMP280 utiliza comunicação I2C, configurada no endereço `0x76`.

**Atenção:** confira sempre as definições do arquivo `.ino` antes de realizar as conexões físicas.

## 4. Funcionamento dos sensores

### DHT22 — Temperatura e umidade

Realiza a medição da temperatura ambiente em graus Celsius (°C) e da umidade relativa do ar (%).

- Intervalo de leitura: conforme configuração do firmware.
- Validação dos valores recebidos.
- Tratamento de falhas de leitura.

### BMP280 — Pressão atmosférica

Responsável por medir a pressão atmosférica e também a temperatura.

- Pressão apresentada em hPa.
- Temperatura apresentada em °C.
- Comunicação I2C.
- Endereço configurado: `0x76`.

A pressão registrada corresponde à pressão medida na estação, sem redução ao nível do mar.

### MQ-135 — Qualidade do ar

Realiza a leitura analógica do sensor MQ-135, utilizando o conversor ADC da ESP32.

O sistema pode apresentar:
- Valor bruto do ADC.
- Tensão medida no GPIO35.
- Tensão estimada na saída analógica do módulo.

**Importante:** a leitura analógica não representa automaticamente uma concentração precisa de gases em ppm nem um índice oficial de qualidade do ar. Para isso seriam necessários procedimentos de calibração e validação adequados.

### LDR — Luminosidade

Responsável por detectar a intensidade de luz no ambiente.

- Leitura analógica.
- Conversão para percentual, conforme calibração do firmware.
- Valores de calibração definidos no código.

A leitura representa uma estimativa relativa de luminosidade, não uma medição profissional em lux.

### Pluviômetro — Reed Switch

O pluviômetro utiliza um interruptor magnético Reed Switch para detectar cada basculada do mecanismo de medição de chuva.

A cada basculada identificada, o sistema incrementa um contador.

A precipitação acumulada é calculada utilizando a quantidade de basculadas e o fator de calibração configurado no firmware.

**Atenção:** o fator de calibração deve ser validado com o pluviômetro físico. O valor configurado no código não substitui a calibração experimental do equipamento.

## 5. Comunicação com o UniAtmos

A ESP32 disponibiliza um servidor HTTP para permitir que o backend consulte as informações meteorológicas.

A comunicação ocorre pela rede Wi-Fi.

### Endpoints disponibilizados

| Endpoint | Função |
|---|---|
| `GET /dados` | Disponibiliza as leituras atuais da estação |
| `GET /historico` | Disponibiliza o histórico de medições mantido pelo firmware |

O backend FastAPI consulta os dados disponibilizados pela ESP32, valida as informações e realiza o armazenamento no SQLite.

O chatbot Atmos pode consultar os dados armazenados pelo backend para responder perguntas sobre as medições da estação.

A comunicação depende de:
- ESP32 conectada à rede Wi-Fi.
- Backend configurado com o endereço da estação.
- Endpoints disponíveis.
- Estrutura de dados compatível entre firmware e backend.

## 6. Bibliotecas necessárias

As bibliotecas utilizadas pelo firmware devem ser conferidas no arquivo `platformio.ini`.

Entre as dependências do projeto estão:

- DHT sensor library — Adafruit.
- Adafruit Unified Sensor.
- Adafruit BMP280 Library.
- Adafruit BusIO.

As bibliotecas de Wi-Fi, HTTP, servidor web, I2C e funcionalidades básicas são fornecidas pelo framework Arduino para ESP32.

## 7. Compilação com PlatformIO

O projeto utiliza PlatformIO com a placa ESP32 Dev Module e framework Arduino.

Para compilar, abra o terminal na pasta `arduino` e execute:

```bash
pio run
```

A compilação bem-sucedida gera o firmware em:

```text
.pio/build/esp32dev/firmware.bin
```

Para gravar o firmware, conecte a placa ESP32 e execute:

```bash
pio run -t upload
```

A gravação depende da conexão física e da identificação correta da porta serial.

## 8. Monitor Serial

Após carregar o programa, abra um monitor serial com velocidade de:

```text
115200 baud
```

O monitor permite acompanhar a inicialização da estação, o estado dos sensores, as leituras e possíveis problemas de conexão.

## 9. Integração com o backend

O backend do UniAtmos utiliza Python e FastAPI.

A integração permite:

1. Consultar os dados disponibilizados pelo ESP32.
2. Validar as informações recebidas.
3. Armazenar as leituras no SQLite.
4. Consultar o histórico da estação.
5. Verificar a disponibilidade da estação.
6. Disponibilizar os dados para o chatbot Atmos.

Os dados da estação devem permanecer identificados separadamente dos dados meteorológicos obtidos pela Open-Meteo.

Leituras simuladas não devem ser apresentadas como medições reais do hardware.

## 10. Estrutura do projeto

```text
arduino/
│
├── README.md
├── platformio.ini
├── estacao_meteorologica_integrada.ino
├── src/
│   └── main.cpp
└── .pio/
    └── build/
```

A pasta `.pio` é gerada automaticamente pelo PlatformIO durante a compilação.

## 11. Observações importantes

- A precisão das medições depende dos sensores e de sua calibração.
- O MQ-135 fornece leituras analógicas que exigem calibração para interpretações quantitativas.
- O LDR fornece uma leitura relativa de luminosidade.
- O pluviômetro precisa de calibração física.
- A disponibilidade dos dados depende da conexão Wi-Fi e do backend.
- A compilação do firmware não comprova o funcionamento físico dos sensores.

---

**Projeto UniAtmos — Estação Meteorológica**

Desenvolvido para monitoramento de condições ambientais utilizando ESP32, sensores e integração com uma aplicação meteorológica acadêmica.