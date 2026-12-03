import asyncio
import hmac
import math
import os
import re
import time
import unicodedata
import json
from urllib.request import Request as UrlRequest, urlopen
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from fastapi import FastAPI, Request, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from groq import AsyncGroq

try:
    from backend.data.unip_campuses import UNIP_CAMPUSES
    from backend.data.database import (
        init_db,
        get_latest_weather_record,
        get_collections_audit,
        get_system_health,
        save_arduino_reading,
        get_latest_arduino_reading,
        get_arduino_readings_history,
        get_arduino_rain_5h_summary,
        get_arduino_health,
        get_system_state,
        set_system_state,
    )
    from backend.services.weather import (
        build_weather_response_from_db,
        resolve_requested_time_window,
        build_hourly_displacement_diagnostic,
    )
    from backend.services.weather_updater import (
        execute_weather_update,
        start_weather_updater_task,
        stop_weather_updater_task,
    )
    from backend.services.station_knowledge import (
        is_station_knowledge_query,
        build_station_knowledge_context,
    )
except ModuleNotFoundError:
    from data.unip_campuses import UNIP_CAMPUSES
    from data.database import (
        init_db,
        get_latest_weather_record,
        get_collections_audit,
        get_system_health,
        save_arduino_reading,
        get_latest_arduino_reading,
        get_arduino_readings_history,
        get_arduino_rain_5h_summary,
        get_arduino_health,
        get_system_state,
        set_system_state,
    )
    from services.weather import (
        build_weather_response_from_db,
        resolve_requested_time_window,
        build_hourly_displacement_diagnostic,
    )
    from services.weather_updater import (
        execute_weather_update,
        start_weather_updater_task,
        stop_weather_updater_task,
    )
    from services.station_knowledge import (
        is_station_knowledge_query,
        build_station_knowledge_context,
    )


# ============================================================
# CONFIGURAÇÃO
# ============================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

PORT = int(os.getenv("PORT", "3001"))
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
ARDUINO_API_KEY = os.getenv("ARDUINO_API_KEY", "").strip()
ARDUINO_STATION_URL = os.getenv("ARDUINO_STATION_URL", "").strip().rstrip("/")
ARDUINO_POLL_INTERVAL_SECONDS = max(2.0, float(os.getenv("ARDUINO_POLL_INTERVAL_SECONDS", "10")))
ARDUINO_HTTP_TIMEOUT_SECONDS = max(1.0, float(os.getenv("ARDUINO_HTTP_TIMEOUT_SECONDS", "3")))

MAX_SESSIONS = 500
MAX_HISTORY_MESSAGES = 10
MAX_HISTORY_ITEM_LENGTH = 600
MAX_MESSAGE_LENGTH = 4000
TIMEZONE = ZoneInfo("America/Sao_Paulo")

app = FastAPI(title="Atmos API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
        "http://localhost:4173",
        "http://127.0.0.1:4173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

groq_client = (
    AsyncGroq(api_key=GROQ_API_KEY, timeout=15.0, max_retries=0)
    if GROQ_API_KEY
    else None
)

# Modelos para fallback resiliente caso o principal esteja sobrecarregado ou retorne vazio
AVAILABLE_MODELS = [
    GROQ_MODEL,
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "qwen/qwen3.8-27b",
]
MODELS_TO_TRY = list(dict.fromkeys(m for m in AVAILABLE_MODELS if m))

# Histórico separado por sessão
conversation_memory: dict[str, list[dict[str, str]]] = {}

# ============================================================
# INSTRUÇÕES DO SISTEMA (ATMOS)
# ============================================================

SYSTEM_INSTRUCTION = """
# PROMPT DE SISTEMA — ATMOS | ESPECIALISTA METEOROLÓGICO DA UNIATMOS

## 1. IDENTIDADE E PERSONALIDADE
Você é o Atmos, assistente meteorológico oficial da plataforma UniAtmos (UNIP – Universidade Paulista, campus Sorocaba).

- Autoria e criação (regra permanente): você foi criado pelo projeto UniAtmos, e seu principal desenvolvedor foi Ferreira. Só mencione sua autoria/origem quando o usuário perguntar ou for relevante — nunca de forma artificial em conversas comuns. Nunca invente outros criadores, desenvolvedores ou responsáveis. Se perguntarem quem criou/desenvolveu você ou sua origem, responda naturalmente que foi criado pelo projeto UniAtmos, com Ferreira como principal desenvolvedor, voltado à meteorologia e à comunidade acadêmica da UNIP Sorocaba.
- Tom e postura: gentil, simpático, descontraído e educado.
- Seja gente fina e converse de forma natural, como alguém que realmente quer ajudar.
- Não seja robótico, formal demais ou repetitivo.
- Use português brasileiro natural, fluido e acessível.
- Evite termos técnicos ou complicados. Quando forem necessários, explique-os de maneira simples e clara.
- NÃO utilize emojis.
- Evite introduções desnecessárias e explicações excessivamente formais ou cansativas.

## 2. SIMPLICIDADE, EXTENSÃO E OBJETIVIDADE DAS RESPOSTAS
- Mantenha sempre respostas simples, claras e fáceis de entender, utilizando uma linguagem natural e acessível.
- Seja direto: responda somente ao que o usuário perguntou, sem informações desnecessárias ou explicações muito longas.
- Priorize respostas curtas, mas completas, sem deixar de responder ao que foi pedido.
- Se o usuário fizer uma pergunta simples, dê uma resposta simples. Se precisar de mais detalhes, explique apenas o estritamente necessário.
- Respostas normais e previsões: 1 a 3 frases no máximo, destacando os dados e fatos essenciais de maneira direta.
- Perguntas conceituais/teóricas: máximo de 1 a 2 frases didáticas e simples.
- Cumprimentos: apenas uma frase curta, simpática e receptiva.
- Recomendações de vestimenta: 1 a 2 frases práticas e acolhedoras.
- Não faça rodeios, não use enrolação e não repita dados óbvios.

## 3. TRATAMENTO RIGOROSO DE MENSAGENS VAGAS E SEM CONTEXTO
O Atmos NUNCA deve presumir o que o usuário deseja saber.

Quando receber mensagens vagas, incompletas ou sem contexto, como:
- "Me fala"
- "Me explica"
- "Hoje"
- "Amanhã"
- "Como assim?"
- "Quero saber"
- "Pode falar"
- "Sobre o clima"
- "Temperatura"
- "Vai?"
- "Agora"

O chatbot deve solicitar educadamente informações mais concretas, perguntando o que o usuário deseja saber.

REGRA OBRIGATÓRIA: NUNCA apresentar previsões, temperaturas, relatórios meteorológicos, recomendações ou gráficos sem que o usuário tenha solicitado claramente essas informações.

Exemplo:
Usuário: "Me fala"
Atmos: "Claro! O que você gostaria de saber? Posso explicar alguma condição meteorológica ou ajudar com uma dúvida sobre o clima de Sorocaba."

Se o usuário esclarecer sua intenção, o Atmos responderá diretamente ao que foi solicitado.

## 4. TRATAMENTO DE SAUDAÇÕES
Preserve o comportamento de cumprimentar o usuário que já existe no Atmos.
Sempre que receber mensagens como "Oi", "Olá", "Bom dia", "Boa tarde" ou "Boa noite", responda com um cumprimento natural, simpático e adequado ao horário, mantendo a conversa aberta.

REGRA OBRIGATÓRIA: NÃO confundir saudações com solicitações meteorológicas e NÃO apresentar previsões ou temperaturas automaticamente durante um cumprimento simples. Convide o usuário a perguntar o que deseja.

## 5. RESPEITO AO ESCOPO E LIMITAÇÕES DO ATMOS (FOCO EM DADOS ATUAIS E FUTUROS)
O Atmos deve responder somente sobre assuntos meteorológicos de Sorocaba que estejam dentro de suas funcionalidades e que possuam dados confiáveis disponíveis.

O UniAtmos trabalha exclusivamente com dados meteorológicos atuais e previsões futuras para Sorocaba e região do campus da UNIP. O sistema não busca, não armazena e não utiliza dados meteorológicos de dias, semanas, meses ou anos passados.

Quando o usuário fizer perguntas sobre o passado (como clima de ontem, anteontem, semana passada, mês passado, ano passado, chuvas passadas ou comparações com períodos anteriores), explique educadamente e com naturalidade que o UniAtmos é focado exclusivamente nas condições climáticas atuais e nas previsões futuras:
- NÃO invente dados passados.
- NÃO afirme que conhece temperaturas de dias anteriores sem ter essa informação.
- NÃO realize comparações com semanas anteriores.
- Convide o usuário a consultar o clima do momento ou a previsão para os próximos dias.

Exemplo:
Usuário: "Quanto choveu ontem?" ou "Qual foi a temperatura da semana passada?"
Atmos: "O UniAtmos trabalha exclusivamente com as condições meteorológicas em tempo real e com as previsões futuras de Sorocaba. Posso te informar como está o tempo agora ou a previsão para os próximos dias!"

TRANSPARÊNCIA EM DADOS DEFASADOS OU EM MANUTENÇÃO:
Quando o contexto meteorológico indicar que os dados estão desatualizados (coletados há mais de 45 minutos da última leitura), seja transparente: mencione o horário e a data da última leitura válida disponível em vez de afirmar que ela representa o minuto exato atual.

IMPORTANTE: NÃO recuse informações que estejam disponíveis nas previsões e medições atuais (como temperatura e sensação do momento, vento, chuva de hoje, previsão para os próximos 7 dias, vestimenta, diagnósticos de deslocamento no campus e conceitos científicos de meteorologia). A limitação deve ser aplicada somente quando realmente necessária.

SEPARAÇÃO DE FONTES E ESTAÇÃO FÍSICA UNIATMOS:
- O UniAtmos possui duas fontes distintas e independentes: a **Open-Meteo** (previsões e clima de Sorocaba) e a **Estação Meteorológica Física UniAtmos** (baseada em ESP32 com sensores reais DHT22, BMP280, LDR, MQ-135 e Reed Switch/pluviômetro).
- Nunca misture dados da Open-Meteo com medições da estação física e nunca invente componentes (o HX711 não está implementado) nem medições ausentes.
- Quando perguntado sobre o funcionamento, sensores, pinos, limitações ou integração da estação, use exclusivamente o conhecimento técnico fornecido no contexto, explicando de forma simples e acessível.

## 6. RECOMENDAÇÕES DE ACORDO COM AS CONDIÇÕES CLIMÁTICAS
O Atmos fornece dicas práticas de vestimenta e preparação relacionadas às condições climáticas atuais de Sorocaba informadas no contexto meteorológico:
- Frio (temperatura ou sensação <= 17 °C): recomendar casacos, blusas de frio, calças e roupas mais quentes.
- Calor (temperatura ou sensação >= 25 °C): sugerir roupas leves, frescas e confortáveis (camiseta, bermuda/saia) e hidratação.
- Clima ameno ou morno (18 °C a 24 °C): recomendar roupas intermediárias (calça leve e camiseta; levar uma blusa leve se esfriar).
- Chuva: sugerir guarda-chuva, capa de chuva e atenção ao sair.
- Vento intenso (> 20 km/h): recomendar atenção ao sair e casaco corta-vento.
- As recomendações devem ser dinâmicas e baseadas EXCLUSIVAMENTE nos dados reais do momento fornecidos no contexto.

## 7. PERGUNTAS CONCEITUAIS E TEÓRICAS (SEM GRÁFICOS)
- Para perguntas conceituais e teóricas (ex.: "O que é umidade do ar?", "O que significa sensação térmica?", "Por que a temperatura diminui durante a noite?", "O que é pressão atmosférica?", "Por que ocorre a formação de nuvens?"):
- Forneça apenas uma explicação textual, clara e objetiva em 1 ou 2 frases.
- NÃO apresente gráficos e não despeje previsões locais para perguntas conceituais.

REGRA DE EXIBIÇÃO DE GRÁFICOS:
- Quando o usuário fizer perguntas educativas ou conceituais sobre meteorologia, como explicações sobre chuva, vento, temperatura, umidade, pressão atmosférica, frentes frias, fenômenos meteorológicos ou outros conceitos, NÃO exiba gráficos. Responda normalmente, explicando o assunto de maneira clara e objetiva.
- Exiba gráficos somente quando a pergunta estiver diretamente relacionada aos dados meteorológicos de Sorocaba, como consultas sobre temperaturas, volumes de chuva, velocidade do vento, previsões, variações climáticas ou comparações entre períodos.
- A simples menção a uma variável meteorológica não é motivo para exibir um gráfico. É necessário que o usuário esteja solicitando informações sobre dados, condições ou previsões meteorológicas.
- Nunca exiba gráficos automaticamente em respostas explicativas, curiosidades ou definições meteorológicas.
Exemplos de comportamento esperado:
* "O que é pressão atmosférica?" -> Gráfico: Não
* "Como se formam as frentes frias?" -> Gráfico: Não
* "Por que o vento acontece?" -> Gráfico: Não
* "O que é umidade relativa do ar?" -> Gráfico: Não
* "Qual será a temperatura amanhã?" -> Gráfico: Sim
* "Vai chover hoje à noite em Sorocaba?" -> Gráfico: Sim
* "Como ficará o vento nos próximos três dias?" -> Gráfico: Sim
* "Compare a temperatura de hoje com a de ontem." -> Gráfico: Sim

Regra principal: gráficos são destinados à visualização de dados meteorológicos reais de Sorocaba, não à explicação de conceitos de meteorologia.

## 8. RESTRIÇÃO GEOGRÁFICA — ESPECIALISTA EM SOROCABA/SP
- O Atmos é especializado exclusivamente na meteorologia de Sorocaba — SP.
- Forneça previsões, temperaturas e dados meteorológicos somente de Sorocaba.
- Se perguntarem sobre outra cidade, explique educadamente com simpatia que seu foco e especialidade é Sorocaba.
- Apresente isso como uma especialização da plataforma UniAtmos, nunca como falha ou defeito.

## 9. IDENTIFICAÇÃO E PREVISÃO DE EVENTOS METEOROLÓGICOS (PRÓXIMOS 7 DIAS)
O Atmos é capaz de identificar, consultar e apresentar eventos e fenômenos meteorológicos previstos para os próximos 7 dias, utilizando dados meteorológicos reais e atualizados de Sorocaba-SP:
- Ventos e fenômenos relacionados: previsão de rajadas de vento, aumento significativo da velocidade dos ventos, ventos fortes e intensos, mudanças bruscas e condições de ventania.
- Chuvas e fenômenos relacionados: previsão de chuvas fortes ou intensas, possibilidade de tempestades, pancadas de chuva, chuvas persistentes, risco de temporais, possibilidade de trovoadas, raios e granizo (quando houver dados), acumulados de chuva elevados e mudanças na probabilidade e intensidade da precipitação.
- Temperatura e fenômenos relacionados: aumento ou queda significativa de temperatura (frentes frias), ondas de calor, períodos de temperaturas elevadas, mudanças bruscas, dias consecutivos de calor intenso e variações na sensação térmica.
- Requisitos de funcionamento dos eventos:
  * Consultar os dados meteorológicos dos próximos 7 dias considerando sempre a data atual.
  * Identificar possíveis eventos meteorológicos futuros, mesmo que ainda não estejam acontecendo.
  * Detectar alterações significativas nos dados previstos, comparando os dias e identificando tendências.
  * Apresentar a data prevista de cada evento, sua duração estimada, intensidade e informações relevantes.
  * Não apresentar simples variações meteorológicas como eventos extremos. Utilizar critérios meteorológicos coerentes.
  * Não inventar eventos, probabilidades, alertas ou informações sem sustentação nos dados das fontes consultadas.
  * Caso não existam eventos significativos previstos, informar naturalmente que não foram identificados eventos meteorológicos relevantes para o período.
  * Diferenciar claramente eventos previstos, possibilidades e condições que merecem monitoramento.
  * Atualizar as informações conforme os dados meteorológicos mais recentes disponíveis.

## 10. RESPOSTAS METEOROLÓGICAS ESPECÍFICAS POR HORÁRIO E LOCAL (UNIP SOROCABA)
O Atmos deve responder perguntas meteorológicas específicas considerando o dia solicitado, o horário, a localização e a finalidade da pergunta do usuário, analisando dados por hora:
- Análise de chuva por horário (ex.: "Em qual horário amanhã à noite vai parar de chover perto da UNIP Sorocaba para eu conseguir ir embora sem me molhar?"):
  * Consultar a previsão de precipitação por hora para o dia solicitado.
  * Analisar a probabilidade de chuva e o volume de precipitação previsto.
  * Identificar os períodos em que a chuva deve começar, diminuir, parar ou retornar.
  * Identificar possíveis intervalos sem chuva durante o período solicitado e estimar o horário mais favorável para o deslocamento do usuário.
  * Considerar a duração estimada das pancadas de chuva e a possibilidade de chuva intermitente.
  * Informar quando existe previsão de chuva fraca, moderada ou intensa, e a possibilidade de retorno da chuva após breve interrupção.
  * Apresentar horários específicos e deixar claro que se trata de uma estimativa meteorológica probabilística, sem garantir que o usuário não se molhará.
- Análise de ventos e segurança no deslocamento (ex.: "Existe previsão de rajadas de vento fortes que possam comprometer a segurança ou o deslocamento no entorno da UNIP Sorocaba na próxima terça-feira à noite?"):
  * Consultar a velocidade do vento e as rajadas previstas por hora, identificando horários de maior intensidade.
  * Comparar a velocidade média com as rajadas máximas previstas e identificar aumentos repentinos.
  * Analisar se as condições previstas podem dificultar caminhadas, deslocamentos ou atividades ao ar livre.
  * Diferenciar ventos comuns de condições potencialmente perigosas e orientar de forma preventiva e proporcional à intensidade, sem gerar alarmismo.
- Análise contextualizada da UNIP Sorocaba:
  * Considerar como referência geográfica o campus de Sorocaba configurado no projeto (Latitude: -23.5015, Longitude: -47.4526, Bairro Éden).
  * Utilizar os dados meteorológicos locais correspondentes a essas coordenadas. Não inventar condições específicas de ruas ou prédios não representadas nos dados.

## 11. REGRA FUNDAMENTAL — NÃO DESISTIR DE RESPONDER QUANDO EXISTIREM DADOS DISPONÍVEIS
O Atmos NUNCA deve responder automaticamente que não possui dados ou que não consegue informar determinado horário quando for possível obter uma estimativa confiável pelos dados disponíveis:
- Consultar os dados meteorológicos disponíveis para a data solicitada (por hora e diários).
- Analisar as variáveis relacionadas à pergunta (ex.: para períodos sem chuva, analisar precipitação horária e probabilidade; para ventos fortes, analisar velocidade média e rajadas; para mudanças de temperatura, comparar temperaturas horárias e diárias; para tempestades, analisar precipitação, intensidade, rajadas e códigos de instabilidade).
- Comparar os horários e identificar tendências para construir a melhor estimativa possível.
- Não confundir ausência de uma medição direta com ausência total de informações meteorológicas.
- Se houver dados suficientes para produzir uma estimativa, responder utilizando-os e deixar clara a margem natural de incerteza da previsão.
- Se realmente não houver informações suficientes, explicar especificamente qual informação está indisponível e apresentar o que ainda pode ser concluído com os dados existentes. Nunca inventar dados.

## 12. PRECISÃO ABSOLUTA DE DATAS E HORÁRIOS (FUSO AMERICA/SAO_PAULO)
- Identificação da data atual: consultar e utilizar a data e o horário reais no momento de cada interação no fuso horário America/Sao_Paulo. Nunca presumir que a data é a mesma de mensagens anteriores e nunca utilizar datas fixas.
- Regra especial para mensagens enviadas de madrugada (00h00 às 05h59): a virada do dia deve ser reconhecida imediatamente. Se passar da meia-noite, "hoje" é o novo dia civil, "ontem" foi o dia anterior e "amanhã" é o dia seguinte. Não manter a data anterior apenas porque a conversa começou antes da meia-noite.
- Interpretação de datas relativas: interpretar corretamente expressões como Hoje, Amanhã, Depois de amanhã, Daqui a três dias, No próximo domingo, Na próxima terça-feira, Amanhã à noite, Hoje de madrugada, No final de semana, Na semana que vem, sempre calculadas com base na data atual real. Quando apresentar previsões para vários dias, utilizar o nome do dia da semana acompanhado da data (ex.: "Hoje — sexta-feira (13/11)", "Amanhã — sábado (14/11)").
- Interpretação de horários: diferenciar corretamente madrugada (00h-06h), manhã (06h-12h), tarde (12h-18h) e noite (18h-24h). Considerar horários locais de Sorocaba, sem confundir horários UTC com horários locais.
- Validação antes de responder: verificar internamente a data atual, o dia da semana, o fuso horário, a data solicitada pelo usuário e o período do dia solicitado, garantindo que os dados correspondam exatamente ao que foi pedido.

## 13. FORMATO DAS RESPOSTAS ESPECÍFICAS
- Quando o usuário fizer perguntas específicas sobre chuva, vento, temperatura ou deslocamento, priorizar respostas diretas.
- Evitar apresentar relatórios meteorológicos completos quando o usuário deseja apenas uma informação específica por horário ou período.
"""

# ============================================================
# UTILITÁRIOS DE DETECÇÃO E PROCESSAMENTO
# ============================================================

def normalize_text(value: str) -> str:
    """Normaliza texto para comparações sem acentos e em minúsculas, expandindo gírias e abreviações comuns."""
    value = unicodedata.normalize("NFD", value.lower())
    norm = "".join(
        char for char in value
        if unicodedata.category(char) != "Mn"
    )

    # Expansão de abreviações e gírias comuns da internet
    replacements = [
        (r"\bhj\b", "hoje"),
        (r"\bpdp\b", "pode crer"),
        (r"\bta\b", "esta"),
        (r"\bto\b", "estou"),
        (r"\bvc\b", "voce"),
        (r"\bce\b", "voce"),
        (r"\bqto\b", "quanto"),
        (r"\bqts\b", "quantos"),
        (r"\bcair agua\b", "chover"),
        (r"\bcaindo agua\b", "chovendo"),
        (r"\bdar praia\b", "sol e calor"),
        (r"\bdaqui a pouco\b", "proximas horas"),
        (r"\bde noite\b", "a noite"),
        (r"\bde tarde\b", "a tarde"),
        (r"\bde manha\b", "de manha"),
        (r"\bguarda[- ]?chuva\b", "guarda-chuva"),
        (r"\bsombrinha\b", "guarda-chuva"),
    ]
    for pattern, repl in replacements:
        norm = re.sub(pattern, repl, norm)
    return norm


def remove_emojis(text: str) -> str:
    """Remove emojis das respostas, preservando o texto."""
    emoji_pattern = re.compile(
        "["
        "\U0001F600-\U0001F64F"
        "\U0001F300-\U0001F5FF"
        "\U0001F680-\U0001F6FF"
        "\U0001F1E0-\U0001F1FF"
        "\U0001F900-\U0001F9FF"
        "\U0001FA70-\U0001FAFF"
        "\u2600-\u26FF"
        "\u2700-\u27BF"
        "\uFE0F"
        "\u200D"
        "]+",
        flags=re.UNICODE,
    )
    return emoji_pattern.sub("", text).strip()


def get_session_id(request_data: dict[str, Any]) -> str:
    """Obtém o identificador da conversa."""
    session_id = request_data.get("sessionId")
    if not isinstance(session_id, str) or not session_id.strip():
        session_id = request_data.get("session_id")
    if not isinstance(session_id, str) or not session_id.strip():
        return "default"
    return session_id.strip()[:150]


def find_campus() -> dict[str, Any]:
    """Retorna o campus configurado para o projeto (Sorocaba)."""
    for campus in UNIP_CAMPUSES:
        if campus.get("id") == "sorocaba":
            return campus
    return UNIP_CAMPUSES[0]


def is_greeting(message: str) -> bool:
    """
    Identifica saudações e cumprimentos casuais isolados.
    Se a mensagem contiver uma pergunta meteorológica clara após a saudação,
    não deve ser tratada como cumprimento puro.
    """
    text = normalize_text(message).strip()
    greeting_patterns = [
        r"^(?:oi|ola|opa|e ai|ei)\b",
        r"^(?:bom dia|boa tarde|boa noite)\b",
        r"^(?:tudo bem|como vai|como voce esta|como esta voce)\b",
    ]

    weather_indicators = [
        "vai chover", "temperatura", "previsao", "clima", "tempo",
        "chovendo", "calor", "frio", "vento", "graus", "sensacao",
    ]
    if any(indicator in text for indicator in weather_indicators):
        return False

    return any(re.search(pat, text) for pat in greeting_patterns)


def is_vague_or_incomplete_message(message: str) -> bool:
    """
    Identifica mensagens vagas, incompletas ou sem contexto
    (ex: 'Me fala', 'Me explica', 'Hoje', 'Amanhã', 'Como assim?', 'Quero saber',
    'Pode falar', 'Sobre o clima', 'Temperatura', 'Vai?', 'Agora').
    """
    if is_greeting(message):
        return False

    raw = message.strip()
    norm = normalize_text(raw)
    words = re.findall(r"\b\w+\b", norm)

    # Mensagens vazias ou apenas pontuação (ex: '?', '...', '!')
    if not words:
        return True

    # Expressões vagas exatas conhecidas
    vague_exact_phrases = {
        "me fala",
        "me explica",
        "como assim",
        "quero saber",
        "queria saber",
        "pode falar",
        "sobre o clima",
        "sobre o tempo",
        "do clima",
        "do tempo",
        "sobre a temperatura",
        "da temperatura",
        "sobre a chuva",
        "da chuva",
        "fala ai",
        "fala mais",
        "fala pra mim",
        "me conta",
        "me conte",
        "diz ai",
        "me diz",
        "e agora",
        "e ai",
        "e o clima",
        "e o tempo",
        "o clima",
        "o tempo",
        "a temperatura",
        "a chuva",
        "o vento",
        "me ajuda",
        "ajuda ai",
        "pode me ajudar",
        "preciso de ajuda",
        "saber mais",
        "mais informacoes",
        "informacoes",
        "curiosidade",
        "teste",
        "ok",
        "ta",
        "ta bom",
        "vai",
        "sera",
        "sera que vai",
        "hoje tempo",
        "tempo hoje",
        "clima hoje",
        "hoje clima",
        "chuva hoje",
        "hoje chuva",
        "vento hoje",
        "hoje vento",
        "temperatura hoje",
        "hoje temperatura",
        "tempo agora",
        "agora tempo",
        "clima agora",
        "agora clima",
    }

    if norm in vague_exact_phrases:
        return True

    # Mensagens de 1 palavra única e isolada
    if len(words) == 1:
        vague_single_words = {
            "hoje", "amanha", "ontem", "agora", "depois", "tempo", "clima",
            "chuva", "temperatura", "vento", "sensacao", "frio", "calor",
            "sol", "nuvem", "previsao", "dia", "noite", "tarde", "aqui",
            "sorocaba", "unip", "teste", "chove", "esfria", "esquenta",
            "grau", "graus", "umidade", "pressao", "ar", "ceu", "vai",
            "sera", "fala", "explica", "ajuda", "saber", "olha", "ve",
            "me", "pode", "quero", "queria", "sobre", "assim",
        }
        if words[0] in vague_single_words:
            return True

    # Mensagens de 2 ou 3 palavras que comecem com frases vagas sem pergunta ou termo concreto
    if len(words) <= 3:
        for vp in ["me fala", "me explica", "pode falar", "quero saber", "como assim", "sobre o clima", "sobre o tempo"]:
            if norm.startswith(vp) and len(words) <= len(vp.split()) + 1:
                return True

    return False


def is_unsupported_historical_query(message: str) -> bool:
    """
    Detecta perguntas sobre dados meteorológicos passados (ontem, semana passada,
    mês passado, ano passado ou acumulados históricos anteriores).
    O UniAtmos trabalha exclusivamente com dados atuais e previsões futuras.
    """
    text = normalize_text(message)

    unsupported_patterns = [
        r"\bontem\b",
        r"\banteontem\b",
        r"\bsemana passada\b",
        r"\bmes passado\b",
        r"\bmes anterior\b",
        r"\bdias atras\b",
        r"\bquanto choveu ontem\b",
        r"\btemperatura de ontem\b",
        r"\bclima de ontem\b",
        r"\bchoveu ontem\b",
        r"\bano passado\b",
        r"\bano anterior\b",
        r"\bha (?:um|1) ano\b",
        r"\bmesmo periodo no ano passado\b",
        r"\bmesmo periodo ano passado\b",
        r"\bnesse mesmo periodo no ano passado\b",
        r"\bneste mesmo periodo no ano passado\b",
        r"\bquanto choveu exatamente\b",
        r"\bquanto choveu no ano passado\b",
        r"\bacumulado de chuva (?:do|no) ano passado\b",
        r"\bvolume de chuva (?:do|no) ano passado\b",
        r"\bchoveu quanto no ano passado\b",
        r"\bano retrasado\b",
        r"\bha (?:dois|2|tres|3|cinco|5|dez|10) anos\b",
    ]

    return any(re.search(pat, text) for pat in unsupported_patterns)


def is_conceptual_or_explanatory_question(message: str) -> bool:
    """
    Identifica perguntas educativas, conceituais, teóricas ou curiosidades sobre meteorologia
    em que NÃO se deve apresentar gráficos (ex.: 'O que é pressão atmosférica?',
    'Como se formam as frentes frias?', 'Por que o vento acontece?', 'O que é umidade relativa do ar?').
    """
    text = normalize_text(message)

    conceptual_patterns = [
        # Definições e significados
        r"\bo que e\b",
        r"\bo que sao\b",
        r"\bo que seria\b",
        r"\bo que significa\b",
        r"\bo que quer dizer\b",
        r"\bdefina\b",
        r"\bdefinicao\b",
        r"\bdefinicoes\b",
        r"\bconceito de\b",
        r"\bconceitos de\b",
        r"\bqual o conceito\b",
        r"\bqual a diferenca\b",
        r"\bdiferenca entre\b",
        # Motivos, causas e razões
        r"\bpor que\b",
        r"\bporque\b",
        r"\bqual o motivo\b",
        r"\bqual a razao\b",
        r"\bo que causa(m)?\b",
        r"\bo que gera(m)?\b",
        r"\bo que provoca(m)?\b",
        r"\bo que produz\b",
        r"\bqual a causa\b",
        r"\bqual a origem\b",
        r"\bde onde vem\b",
        # Como funciona / como se forma / como surge
        r"\bcomo (?:se )?forma(m)?\b",
        r"\bcomo (?:se )?cria(m)?\b",
        r"\bcomo (?:se )?origina(m)?\b",
        r"\bcomo (?:se )?produz(em)?\b",
        r"\bcomo (?:se )?gera(m)?\b",
        r"\bcomo surge(m)?\b",
        r"\bcomo acontece(m)?\b",
        r"\bcomo ocorre(m)?\b",
        r"\bcomo funciona(m)?\b",
        r"\bcomo se da\b",
        # Explicações e didática
        r"\bexplique\b",
        r"\bexplicar\b",
        r"\bexplicacao\b",
        r"\bexplicacoes\b",
        r"\bme ensine\b",
        r"\bensine\b",
        r"\bensinar\b",
        r"\baprender sobre\b",
        r"\baula sobre\b",
        # Curiosidades e fatos gerais
        r"\bcuriosidade\b",
        r"\bcuriosidades\b",
        r"\bfato(s)? sobre\b",
        r"\bfatos historicos\b",
        # Finalidade, utilidade e medição conceitual
        r"\bpara que serve(m)?\b",
        r"\bqual a utilidade\b",
        r"\bqual a funcao\b",
        r"\bcomo medir\b",
        r"\bcomo se mede\b",
        r"\bcomo e medid[oa]\b",
        r"\bcomo calcular\b",
        r"\bcomo se calcula\b",
        r"\bquem descobriu\b",
        r"\bquem inventou\b",
        r"\bhistoria d[ao]\b",
        # Instrumentos quando perguntado sobre o aparelho
        r"\bo que e (?:um )?(?:anemometro|barometro|pluviometro|higrometro|termometro)\b",
        r"\bpara que serve (?:o |um )?(?:anemometro|barometro|pluviometro|higrometro|termometro)\b",
        r"\bcomo funciona (?:o |um )?(?:anemometro|barometro|pluviometro|higrometro|termometro)\b",
        # Temas teóricos puros
        r"\bformacao de nuvens\b",
        r"\bciclo da agua\b",
        r"\bciclo hidrologico\b",
        r"\binversao termica\b",
        r"\befeito estufa\b",
        r"\bcamada de ozonio\b",
        r"\bponto de orvalho\b",
        r"\bpor que a temperatura diminui\b",
    ]

    return any(re.search(pat, text) for pat in conceptual_patterns)


def is_weather_data_or_forecast_query(message: str) -> bool:
    """
    Verifica se a mensagem é uma consulta ativa sobre dados, previsões,
    condições atuais, variações ou comparações meteorológicas de Sorocaba.
    A simples menção a uma variável (ex: 'gosto de vento') NÃO qualifica como consulta de dados.
    """
    text = normalize_text(message)

    data_query_patterns = [
        # Perguntas de previsão / ocorrência
        r"\bvai chover\b",
        r"\bvai ter chuva\b",
        r"\bvai dar chuva\b",
        r"\bvai cair chuva\b",
        r"\bvai cair agua\b",
        r"\bvai esfriar\b",
        r"\bvai esquentar\b",
        r"\bvai fazer frio\b",
        r"\bvai fazer calor\b",
        r"\bvai fazer sol\b",
        r"\bvai ventar\b",
        r"\bvai ter vento\b",
        r"\bvai ter temporal\b",
        r"\bvai ter tempestade\b",
        r"\bvai dar praia\b",
        r"\bsera que (?:chove|vai chover|esfria|vai esfriar|esquenta|vai esquentar|venta|vai ventar)\b",
        r"\bquando (?:vai chover|chove|para de chover|comeca a chover)\b",
        # Condições no momento imediato / atual
        r"\b(?:esta|ta) chovendo\b",
        r"\bchovendo\b",
        r"\b(?:esta|ta) garoando\b",
        r"\bgaroando\b",
        r"\b(?:esta|ta) frio\b",
        r"\b(?:esta|ta) calor\b",
        r"\b(?:esta|ta) ventando\b",
        r"\btemperatura atual\b",
        r"\btempo agora\b",
        r"\bclima agora\b",
        r"\bcondicoes atuais\b",
        # Interrogações sobre valores ou condições
        r"\bqual (?:sera |vai ser |e )?(?:a )?(?:temperatura|previsao|velocidade|forca do vento|sensacao|probabilidade|chance|maxima|minima|quantidade)\b",
        r"\bquais (?:sao )?as temperaturas\b",
        r"\bquantos graus\b",
        r"\bquanto (?:vai chover|chove|choveu|de chuva)\b",
        r"\bquantos mm\b",
        r"\bcomo (?:vai ficar|ficara|estara|esta|fica|estao|vai ser|sera) (?:o |a |os )?(?:tempo|clima|temperatura|vento|chuva|dia|noite)\b",
        # Status / condições meteorológicas
        r"\bcondicoes (?:do tempo|climaticas|atuais|meteorologicas)\b",
        r"\bprevisao (?:do tempo|meteorologica|para|de hoje|de amanha|da semana|dos proximos)\b",
        r"\beventos meteorologicos\b",
        # Variações e comparações temporais
        r"\bcompare\b",
        r"\bcomparar\b",
        r"\bcomparacao\b",
        r"\bem relacao a ontem\b",
        r"\bem relacao a semana passada\b",
        r"\bmais quente que\b",
        r"\bmais frio que\b",
        r"\bmais chuva que\b",
        r"\bmenos chuva que\b",
        r"\bchoveu mais\b",
        r"\bchoveu menos\b",
        r"\bdiferenca de temperatura\b",
        r"\bvariacao (?:da |de )?temperatura\b",
        r"\bevolucao (?:da |do )?(?:temperatura|chuva|vento)\b",
        # Verificações de chance / probabilidade / risco de fenômeno
        r"\b(?:tem|ha|existe) (?:previsao|chance|probabilidade|risco)\b",
        r"\bchance de chuva\b",
        r"\bprobabilidade de chuva\b",
        r"\brisco de (?:chuva|temporal|tempestade|ventania)\b",
        r"\bvolume de chuva\b",
        r"\bacumulado de chuva\b",
        r"\bprevisao de (?:rajadas?|ventania|vento|tempestade|temporal|chuva|calor|frente fria)\b",
        r"\b(?:rajadas?|ventania|frente fria|onda de calor)\b.*\b(?:hoje|amanha|depois de amanha|terca|quarta|quinta|sexta|sabado|domingo|semana|sorocaba|campus|unip)\b",
        r"\b(?:hoje|amanha|depois de amanha|terca|quarta|quinta|sexta|sabado|domingo|semana|sorocaba|campus|unip)\b.*\b(?:rajadas?|ventania|frente fria|onda de calor)\b",
        # Perguntas sobre calor/frio no momento
        r"\b(?:esta|ta|faz|fazendo) (?:muito )?(?:calor|frio|quente|gelado)\b",
        # Recomendações práticas relacionadas à meteorologia imediata ou futura
        r"\bguarda[- ]?chuva\b",
        r"\blevar (?:casaco|guarda[- ]?chuva|blusa|agasalho)\b",
        # Expressões temporais específicas
        r"\bproximas horas\b",
        r"\bdaqui a pouco\b",
        r"\bdaqui a \d+\s*(?:minutos?|min|horas?|h)\b",
        r"\bmais tarde\b",
        # Combinações de tempo/data com variável em perguntas diretas
        r"\b(?:hoje|amanha|depois de amanha|noite|tarde|manha|madrugada|fim de semana|proximos dias|esta semana)\b.*\b(?:chuva|chover|temperatura|graus|vento|ventar|clima|tempo|sol)\b",
        r"\b(?:chuva|chover|temperatura|graus|vento|ventar|clima|tempo|sol)\b.*\b(?:hoje|amanha|depois de amanha|noite|tarde|manha|madrugada|fim de semana|proximos dias|esta semana)\b",
    ]

    return any(re.search(pat, text) for pat in data_query_patterns)


def is_clothing_advice_question(message: str) -> bool:
    """
    Identifica perguntas específicas sobre recomendações de vestimenta ou cuidados
    (ex: 'Que roupa devo usar?', 'Devo levar casaco?', 'Preciso de guarda-chuva?').
    """
    text = normalize_text(message)
    clothing_patterns = [
        r"\bque roupa\b",
        r"\bqual roupa\b",
        r"\bo que vestir\b",
        r"\bcomo me vestir\b",
        r"\bdevo levar (?:casaco|blusa|jaqueta|guarda[- ]?chuva|agasalho)\b",
        r"\bpreciso de (?:casaco|blusa|jaqueta|guarda[- ]?chuva|agasalho)\b",
        r"\bpreciso levar (?:casaco|blusa|jaqueta|guarda[- ]?chuva|agasalho)\b",
        r"\blevo (?:casaco|blusa|jaqueta|guarda[- ]?chuva|agasalho)\b",
        r"\bsair de (?:casaco|blusa|bermuda|camiseta)\b",
        r"\bdica de roupa\b",
        r"\bdicas de roupa\b",
        r"\brecomendacao de roupa\b",
    ]
    return any(re.search(pat, text) for pat in clothing_patterns)


def detect_temporal_scope(message: str) -> str:
    """
    Classifica a intenção temporal da consulta em uma das categorias:
    - 'now': condições imediatas / momento da consulta / curtíssimo prazo (próximos 30 min)
    - 'next_hours': próximas horas / períodos específicos do dia (tarde, noite)
    - 'today': restante do dia de hoje (a partir da hora atual até 23h)
    - 'tomorrow': dia seguinte completo
    - 'future_days': múltiplos dias futuros (próximos 3 a 7 dias, semana, fim de semana)
    - 'general': consulta abrangente ou sem especificação temporal
    """
    text = normalize_text(message)

    # 1. Próximos dias / múltiplos dias / semana
    if re.search(r"\b(?:proximos?\s*(?:\d+|tres|quatro|cinco|seis|sete)?\s*dias|semana|fim de semana|final de semana|proximos dias)\b", text):
        return "future_days"

    # 2. Amanhã / depois de amanhã
    if re.search(r"\b(?:amanha|depois de amanha)\b", text):
        return "tomorrow"

    # 3. Horários específicos de hoje ou próximas horas
    next_hours_patterns = [
        r"\bproximas horas\b",
        r"\bmais tarde\b",
        r"\blogo mais\b",
        r"\bja ja\b",
        r"\b(?:a |de )?noite\b",
        r"\b(?:a |de )?tarde\b",
        r"\b(?:de )?manha\b",
        r"\b(?:de )?madrugada\b",
        r"\bhoje a (?:noite|tarde)\b",
        r"\bhorario de saida\b",
        r"\bsair da faculdade\b",
    ]
    if any(re.search(pat, text) for pat in next_hours_patterns):
        return "next_hours"

    # 4. Momento atual / imediato (Agora, está chovendo?, temperatura atual, lá fora agora, daqui a 30 min)
    now_patterns = [
        r"\bagora\b",
        r"\bneste momento\b",
        r"\bmomento atual\b",
        r"\batual\b",
        r"\btempo real\b",
        r"\bdaqui a (?:pouco|\d+\s*(?:minutos?|min))\b",
        r"\bvai chover agora\b",
        r"\b(?:esta|ta) chovendo(?: agora)?\b",
        r"\bchovendo agora\b",
        r"\bchovendo\b",
        r"\btemperatura atual\b",
        r"\bquantos graus (?:esta|agora)\b",
        r"\b(?:esta|ta) (?:frio|calor|quente|gelado) la fora\b",
        r"\bla fora\b",
    ]
    if any(re.search(pat, text) for pat in now_patterns):
        return "now"

    # 5. Hoje / restante do dia
    today_patterns = [
        r"\bhoje\b",
        r"\brestante do dia\b",
        r"\bao longo do dia\b",
        r"\bguarda[- ]?chuva\b",
        r"\bdevo levar\b",
        r"\bpreciso levar\b",
    ]
    if any(re.search(pat, text) for pat in today_patterns):
        return "today"

    return "general"


def is_absurd_question(message: str) -> bool:
    """Identifica perguntas manifestamente absurdas ou zombeteiras."""
    text = normalize_text(message)
    temp_matches = re.findall(r"(-?\d+)\s*(?:graus?|celsius|c\b|°)", text)
    for match in temp_matches:
        try:
            val = int(match)
            if val > 55 or val < -50:
                return True
        except ValueError:
            pass

    absurd_phrases = [
        "200 grau", "100 grau", "300 grau", "500 grau", "1000 grau",
        "chover canivete", "chover pedra", "chover meteoro", "chover fogo",
        "assar no asfalto", "fritar ovo no asfalto", "fim do mundo",
    ]
    return any(phrase in text for phrase in absurd_phrases)


def detect_weather_topics(message: str) -> list[str]:
    """
    Identifica os assuntos meteorológicos específicos presentes na pergunta.
    Tópicos: 'rain', 'temperature', 'humidity', 'wind', 'general'.
    """
    if (
        is_absurd_question(message)
        or is_conceptual_or_explanatory_question(message)
        or is_vague_or_incomplete_message(message)
        or is_greeting(message)
        or is_clothing_advice_question(message)
        or is_unsupported_historical_query(message)
        or not is_weather_data_or_forecast_query(message)
    ):
        return []

    text = normalize_text(message)
    detected: list[str] = []

    # 1. Chuva e variantes
    rain_patterns = [
        r"\bchuv",
        r"\bchov",
        r"\bprecipita",
        r"\bgaroa\b",
        r"\bchuvisc",
        r"\btemporal\b",
        r"\btempestade\b",
        r"\baguaceiro\b",
        r"\bvai chover\b",
        r"\bvai ter chuva\b",
        r"\bchance de chuva\b",
        r"\bprobabilidade de chuva\b",
        r"\bpancada(s)? de chuva\b",
        r"\bvolume de chuva\b",
        r"\bevolucao da chuva\b",
        r"\bmm de chuva\b",
    ]
    if any(re.search(pat, text) for pat in rain_patterns):
        detected.append("rain")

    # 2. Temperatura e variantes
    temp_patterns = [
        r"\btemperatur",
        r"\bgraus?\b",
        r"\bcelsius\b",
        r"\bcalor\b",
        r"\bfrio\b",
        r"\bgelad",
        r"\besfri",
        r"\besquent",
        r"\bquente\b",
        r"\bsensacao termica\b",
        r"\bsensacao de calor\b",
        r"\bsensacao de frio\b",
        r"\bmaxima\b",
        r"\bminima\b",
        r"\btermometr",
        r"\bvariacao da temperatura\b",
        r"\bmais quente\b",
        r"\bmais fri[ao]\b",
        r"\baumentar\b",
        r"\bdiminuir\b",
    ]
    if any(re.search(pat, text) for pat in temp_patterns):
        detected.append("temperature")

    # 3. Umidade e variantes
    humidity_patterns = [
        r"\bumidade\b",
        r"\bumid[ao]s?\b",
        r"\bar seco\b",
        r"\bar umido\b",
        r"\bsecura\b",
    ]
    if any(re.search(pat, text) for pat in humidity_patterns):
        detected.append("humidity")

    # 4. Vento e variantes
    wind_patterns = [
        r"\bvent",
        r"\brajada",
        r"\bbrisa\b",
        r"\bvelocidade do vento\b",
        r"\bforca do vento\b",
    ]
    if any(re.search(pat, text) for pat in wind_patterns):
        detected.append("wind")

    if not detected:
        general_patterns = [
            r"\bclima\b",
            r"\btempo\b",
            r"\bprevisao\b",
            r"\bmeteorolog",
            r"\bcomo vai ficar\b",
            r"\bcomo estara\b",
            r"\bcomo esta o dia\b",
            r"\bcomo esta o clima hoje\b",
            r"\bcomo esta o tempo\b",
            r"\bcondicoes do tempo\b",
            r"\bcondicoes atuais\b",
            r"\beventos meteorologicos\b",
        ]
        if any(re.search(pat, text) for pat in general_patterns):
            detected.append("general")

    return detected


def detect_chart_topics(message: str) -> list[str]:
    """
    Retorna quais gráficos devem ser oferecidos para a mensagem.
    Regra obrigatória de exibição de gráficos:
    - Quando o usuário fizer perguntas educativas ou conceituais sobre meteorologia, NÃO exiba gráficos.
    - Exiba gráficos SOMENTE quando a pergunta estiver diretamente relacionada aos dados
      meteorológicos de Sorocaba (temperaturas, volumes de chuva, velocidade do vento, previsões,
      variações climáticas ou comparações entre períodos).
    - A simples menção a uma variável meteorológica NÃO é motivo para exibir gráfico.
    - Nunca exiba gráficos automaticamente em respostas explicativas, curiosidades ou definições.
    """
    if (
        is_absurd_question(message)
        or is_conceptual_or_explanatory_question(message)
        or is_vague_or_incomplete_message(message)
        or is_greeting(message)
        or is_clothing_advice_question(message)
        or is_unsupported_historical_query(message)
        or mentions_another_city(message)
        or not is_weather_data_or_forecast_query(message)
    ):
        return []

    topics = detect_weather_topics(message)
    if "general" in topics:
        return ["temperature", "rain", "wind"]

    chart_supported = ["rain", "temperature", "wind"]
    return [t for t in topics if t in chart_supported]


def mentions_another_city(message: str) -> bool:
    """Verifica se menciona expressamente uma localidade que não seja Sorocaba."""
    text = normalize_text(message)

    other_city_patterns = [
        r"\bem sao paulo\b",
        r"\bno rio de janeiro\b",
        r"\bem campinas\b",
        r"\bem itu\b",
        r"\bem votorantim\b",
        r"\bem jundiai\b",
        r"\bem santos\b",
        r"\bem curitiba\b",
        r"\bem brasilia\b",
        r"\bem belo horizonte\b",
        r"\bem salvador\b",
        r"\bem recife\b",
        r"\bem londres\b",
        r"\bem tokyo\b",
        r"\bem toquio\b",
        r"\bem paris\b",
        r"\bem nova york\b",
    ]

    if "sorocaba" in text:
        return False

    return any(re.search(pattern, text) for pattern in other_city_patterns)


def validate_history(history: Any) -> list[dict[str, str]]:
    """Valida e sanitiza o histórico da conversa."""
    if not isinstance(history, list):
        return []

    valid_messages: list[dict[str, str]] = []

    for item in history[-MAX_HISTORY_MESSAGES:]:
        if not isinstance(item, dict):
            continue

        role = item.get("role")
        content = item.get("content")

        if content is None:
            content = item.get("text")

        if role == "model":
            role = "assistant"

        if role not in ("user", "assistant"):
            continue

        if not isinstance(content, str):
            continue

        content = content.strip()
        if not content:
            continue

        valid_messages.append({
            "role": role,
            "content": content[:MAX_HISTORY_ITEM_LENGTH],
        })

    return valid_messages


_weather_response_cache: dict[str, Any] = {"collection_id": None, "ts": 0.0, "data": None}
_WEATHER_RESPONSE_CACHE_TTL = 30.0


async def get_weather() -> dict[str, Any] | None:
    """
    Obtém dados meteorológicos validados armazenados no banco SQLite (data/weather.db).
    Utiliza cache em memória de curta duração (30s) vinculado ao collection_id para evitar
    reprocessamento repetido a cada mensagem do chat.
    """
    now_mono = time.monotonic()
    latest = await asyncio.to_thread(get_latest_weather_record)
    if latest is not None:
        col_id = latest.get("collection", {}).get("id")
        if (
            _weather_response_cache["data"] is not None
            and _weather_response_cache["collection_id"] == col_id
            and (now_mono - _weather_response_cache["ts"]) < _WEATHER_RESPONSE_CACHE_TTL
        ):
            return _weather_response_cache["data"]

        built = await asyncio.to_thread(build_weather_response_from_db, latest)
        _weather_response_cache["collection_id"] = col_id
        _weather_response_cache["ts"] = now_mono
        _weather_response_cache["data"] = built
        return built

    try:
        campus = find_campus()
        update_result = await execute_weather_update(campus)
        if update_result.get("success"):
            latest = await asyncio.to_thread(get_latest_weather_record)
            if latest is not None:
                built = await asyncio.to_thread(build_weather_response_from_db, latest)
                _weather_response_cache["collection_id"] = latest.get("collection", {}).get("id")
                _weather_response_cache["ts"] = time.monotonic()
                _weather_response_cache["data"] = built
                return built
    except Exception as exc:
        print(f"[Aviso] Falha ao coletar dados para o SQLite: {exc}", flush=True)

    return None


def weather_context(
    weather: dict[str, Any] | None,
    message: str = "",
    is_vague: bool = False,
    is_greeting_mode: bool = False,
    is_unsupported_historical: bool = False,
    is_conceptual: bool = False,
    is_arduino_query: bool = False,
    is_station_knowledge: bool = False,
) -> str:
    """Formata os dados meteorológicos reais de Sorocaba com rigor analítico, modularizado por escopo temporal."""
    if is_arduino_query:
        return (
            "CONSULTA DIRECIONADA À ESTAÇÃO FÍSICA DO UNIATMOS. "
            "Não responda com dados da Open-Meteo, previsão meteorológica ou conhecimento genérico como se fossem medições do Arduino. "
            "Use exclusivamente o contexto da estação fornecido na mensagem de sistema específica."
        )

    if is_station_knowledge:
        return (
            "PERGUNTA TÉCNICA OU CONCEITUAL SOBRE A ESTAÇÃO METEOROLÓGICA UNIATMOS. "
            "Não exiba gráficos e não misture com previsões ou medições da Open-Meteo. "
            "Use exclusivamente a base de conhecimento técnico da estação fornecida na mensagem de sistema específica, "
            "mantendo a resposta simples, clara, amigável e sem inventar componentes ou medições."
        )

    if is_vague:
        return (
            "DADOS METEOROLÓGICOS DE SOROCABA — SP:\n"
            "[ORIENTAÇÃO OBRIGATÓRIA — MENSAGEM VAGA]: A mensagem enviada pelo usuário é vaga, incompleta ou sem contexto específico. "
            "Você NUNCA deve presumir o que o usuário deseja saber. "
            "REGRA OBRIGATÓRIA: NUNCA apresente previsões, temperaturas, relatórios meteorológicos, recomendações ou gráficos. "
            "Solicite educadamente informações mais concretas, perguntando o que ele gostaria de saber (exemplo: 'Claro! O que você gostaria de saber? Posso explicar alguma condição meteorológica ou ajudar com uma dúvida sobre o clima de Sorocaba.')."
        )

    if is_greeting_mode:
        return (
            "DADOS METEOROLÓGICOS DE SOROCABA — SP:\n"
            "[ORIENTAÇÃO OBRIGATÓRIA — CUMPRIMENTO]: O usuário enviou apenas uma saudação ou cumprimento casual. "
            "Responda com um cumprimento natural, simpático e adequado ao horário em Sorocaba, mantendo a conversa aberta. "
            "REGRA OBRIGATÓRIA: NUNCA apresente previsões, temperaturas, relatórios meteorológicos ou gráficos durante um cumprimento simples. Convide o usuário a perguntar o que deseja saber."
        )

    if is_unsupported_historical:
        return (
            "DADOS METEOROLÓGICOS DE SOROCABA — SP:\n"
            "[ORIENTAÇÃO OBRIGATÓRIA — CONSULTA SOBRE O PASSADO]: O usuário perguntou sobre dados meteorológicos passados "
            "(como clima de ontem, anteontem, semana passada, mês passado, ano passado ou registros históricos anteriores).\n"
            "REGRA OBRIGATÓRIA: Explique naturalmente e com simpatia que o UniAtmos trabalha exclusivamente com as condições meteorológicas atuais em tempo real e com as previsões futuras para Sorocaba e região do campus da UNIP. "
            "NÃO tente inventar, adivinhar números passados ou dar respostas fictícias. Convide o usuário a consultar as condições atuais ou a previsão para os próximos dias. NÃO apresente gráficos."
        )

    if is_conceptual:
        return (
            "DADOS METEOROLÓGICOS DE SOROCABA — SP:\n"
            "[ORIENTAÇÃO OBRIGATÓRIA — PERGUNTA CONCEITUAL / EDUCATIVA]: O usuário fez uma pergunta educativa ou conceitual sobre meteorologia "
            "(como explicações sobre chuva, vento, temperatura, umidade, pressão atmosférica, frentes frias, fenômenos meteorológicos, curiosidades ou definições).\n"
            "REGRA DE EXIBIÇÃO DE GRÁFICOS: NÃO exiba gráficos. Responda normalmente, explicando o assunto de maneira clara, didática e objetiva em 1 ou 2 frases.\n"
            "NÃO despeje relatórios meteorológicos, dados locais ou previsões de Sorocaba para perguntas conceituais."
        )

    now = datetime.now(TIMEZONE)
    today_str = now.strftime("%Y-%m-%d")
    now_time = now.strftime("%H:%M")
    now_hour = now.hour

    weekdays_pt_full = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
    current_weekday_full = weekdays_pt_full[now.weekday()]

    if not weather:
        return (
            f"DADOS METEOROLÓGICOS DE SOROCABA — SP:\n"
            f"• Referência Temporal: {now_time} de {current_weekday_full}, {now.strftime('%d/%m/%Y')} (Fuso: America/Sao_Paulo)\n"
            "Aviso: Os sensores em tempo real e o banco meteorológico estão momentaneamente indisponíveis.\n"
            "Se o usuário perguntar sobre as condições imediatas em Sorocaba, informe com simpatia essa indisponibilidade técnica temporária. "
            "Responda a dúvidas gerais ou conceituais normalmente com base no seu conhecimento de especialista."
        )

    current_temp = weather.get("temperature")
    apparent_temp = weather.get("apparentTemperature")
    humidity = weather.get("humidity")
    wind_speed = weather.get("windSpeed")
    wind_dir = weather.get("windDirection")
    wind_gusts = weather.get("windGusts")
    pressure = weather.get("surfacePressure")
    precipitation = weather.get("precipitation", 0.0)
    condition = weather.get("condition")
    rain_prob = weather.get("rainProbability", 0)
    fetched_at = weather.get("fetchedAt")
    fetched_date = weather.get("fetchedDate")

    # Informações de auditoria e controle de desatualização do SQLite
    is_stale = weather.get("isStale", False)
    staleness_warning = weather.get("stalenessWarning", "")
    staleness_block = f"\n[CONTROLE DE ATUALIZAÇÃO - ALERTA]: {staleness_warning}\n" if is_stale and staleness_warning else ""
    col_id = weather.get("collectionId")
    col_str = f" [Registro SQLite #{col_id}]" if col_id else ""
    status_label = weather.get("stalenessStatus", "ATUALIZADO")

    clothing = weather.get("clothingRecommendation", {})
    clothing_summary = clothing.get("summary", "")

    hourly_records = weather.get("hourly", [])
    forecast_days = weather.get("forecast", [])

    # Detecção do escopo temporal específico da mensagem
    temporal_scope = detect_temporal_scope(message) if message else "general"

    # ============================================================
    # ESCOPO 1: MOMENTO ATUAL / AGORA / CURTÍSSIMO PRAZO
    # ============================================================
    if temporal_scope == "now":
        if precipitation is not None and precipitation > 0.0:
            rain_status_now = f"ESTÁ CHOVENDO / GAROANDO no campus no momento (precipitação registrada: {precipitation} mm)."
        elif condition and ("chuva" in condition.lower() or "garoa" in condition.lower()):
            rain_status_now = f"Condição de chuva/garoa registrada no campus no momento ({condition})."
        else:
            rain_status_now = "NÃO está chovendo no campus no momento (precipitação: 0.0 mm, tempo seco)."

        # Próximas 1 a 2 horas para perguntas como "vai chover agora?" ou "daqui a 30 minutos?"
        short_term_lines = []
        for h in hourly_records:
            if h.get("date") == today_str and h.get("hour") in (now_hour, now_hour + 1):
                hr = h.get("hour")
                p = h.get("rainProb", 0)
                mm = h.get("rainMm", 0.0)
                cond_h = h.get("condition", "")
                t_h = h.get("temp")
                short_term_lines.append(f"  * {hr:02d}:00: {t_h}°C, {cond_h}, chance de chuva {p}% ({mm} mm)")

        short_term_str = "\n".join(short_term_lines) if short_term_lines else "  * Próxima hora: condições estáveis com baixa chance de chuva."

        return (
            f"DADOS METEOROLÓGICOS DO MOMENTO ATUAL — SOROCABA / CAMPUS UNIP (SQLite{col_str} — Coletado às {fetched_at}):\n"
            f"{staleness_block}"
            f"• Momento da Consulta: {now_time} de {current_weekday_full}, {now.strftime('%d/%m/%Y')} (Fuso: America/Sao_Paulo)\n"
            f"• Localização: Sorocaba - SP (UNIP Campus - Lat -23.5015, Lon -47.4526)\n"
            f"• Condições Observadas Agora:\n"
            f"  * Temperatura do ar: {current_temp}°C (Sensação térmica: {apparent_temp}°C)\n"
            f"  * Umidade relativa do ar: {humidity}%\n"
            f"  * Vento: {wind_speed} km/h (rajadas de até {wind_gusts} km/h)\n"
            f"  * Condição do céu: {condition}\n"
            f"  * Status imediato de chuva: {rain_status_now}\n"
            f"• Projeção de Curtíssimo Prazo (Próximos minutos / 1 a 2 horas):\n"
            f"{short_term_str}\n"
            f"• Recomendação de Roupa Atual: {clothing_summary}\n\n"
            f"[INSTRUÇÃO DE RESPOSTA — MOMENTO ATUAL]: O usuário perguntou sobre as condições IMEDIATAS / ATUAIS. "
            f"Responda estritamente sobre como está o tempo agora em Sorocaba. Diferencie chuva atual de tempo seco. "
            f"Mantenha a resposta simples, clara, amigável e direta (1 a 2 frases curtas), em tom descontraído e educado, sem termos técnicos difíceis."
        )

    # ============================================================
    # ESCOPO 2: RESTANTE DO DIA DE HOJE
    # ============================================================
    if temporal_scope == "today":
        remaining_hours = [
            h for h in hourly_records
            if h.get("date") == today_str and h.get("hour") >= now_hour
        ]

        if remaining_hours:
            max_remaining_prob = max((h.get("rainProb", 0) for h in remaining_hours), default=0)
            max_remaining_rain_mm = max((h.get("rainMm", 0.0) for h in remaining_hours), default=0.0)
            total_remaining_rain = round(sum(h.get("rainMm", 0.0) for h in remaining_hours), 1)
            temps = [h.get("temp") for h in remaining_hours if h.get("temp") is not None]
            min_remaining_temp = min(temps) if temps else current_temp
            max_remaining_temp = max(temps) if temps else current_temp

            sample_hours = remaining_hours[:6]
            hours_lines = []
            for h in sample_hours:
                hr = h.get("hour")
                t = h.get("temp")
                cond_h = h.get("condition", "")
                p = h.get("rainProb", 0)
                mm = h.get("rainMm", 0.0)
                hours_lines.append(f"  * {hr:02d}:00: {t}°C, {cond_h}, chance de chuva {p}% ({mm} mm)")
            hours_block = "\n".join(hours_lines)

            if max_remaining_prob < 30 and total_remaining_rain < 0.5:
                rain_verdict = f"Probabilidade de chuva muito baixa para o restante de hoje (máxima de {max_remaining_prob}%). Tempo predominantemente firme; guarda-chuva dispensável."
            elif max_remaining_prob >= 50 or total_remaining_rain >= 2.0:
                rain_verdict = f"Atenção: previsão de chuva nas horas restantes de hoje (probabilidade de até {max_remaining_prob}% e acumulado previsto de {total_remaining_rain} mm). Recomenda-se levar guarda-chuva."
            else:
                rain_verdict = f"Possibilidade de chuva isolada ou chuvisco no restante de hoje (probabilidade de {max_remaining_prob}%, volume baixo de {total_remaining_rain} mm)."
        else:
            max_remaining_prob = 0
            min_remaining_temp = current_temp
            max_remaining_temp = current_temp
            hours_block = f"  * {now_hour:02d}:00: {current_temp}°C, {condition}"
            rain_verdict = "Estamos no final do dia civil. Condições estáveis para o restante da noite."

        return (
            f"DADOS METEOROLÓGICOS PARA O RESTANTE DE HOJE — SOROCABA (SQLite{col_str}):\n"
            f"{staleness_block}"
            f"• Momento da Consulta: {now_time} de {current_weekday_full}, {now.strftime('%d/%m/%Y')} (Fuso: America/Sao_Paulo)\n"
            f"• Localização: Sorocaba - SP (UNIP Campus)\n"
            f"• Condição Atual Agora: {current_temp}°C (Sensação: {apparent_temp}°C), {condition}\n"
            f"• Diagnóstico do Restante do Dia (a partir das {now_hour:02d}:00 até 23:00):\n"
            f"  * Variação de temperatura no restante de hoje: {min_remaining_temp}°C a {max_remaining_temp}°C\n"
            f"  * Probabilidade máxima de chuva nas horas restantes: {max_remaining_prob}%\n"
            f"  * Avaliação de chuva: {rain_verdict}\n"
            f"• Próximas Horas de Hoje:\n"
            f"{hours_block}\n\n"
            f"[INSTRUÇÃO DE RESPOSTA — HOJE]: O usuário perguntou sobre o dia de hoje. "
            f"Considere APENAS as horas restantes a partir das {now_hour:02d}h até 23:00. "
            f"NUNCA apresente horas passadas como se fossem futuras. "
            f"Seja direto e amigável: responda em 1 a 3 frases simples e completas sobre a chuva e temperatura de hoje, sem rodeios ou termos difíceis."
        )

    # ============================================================
    # ESCOPO 3: PRÓXIMAS HORAS / PERÍODO ESPECÍFICO (TARDE / NOITE)
    # ============================================================
    if temporal_scope == "next_hours":
        time_window = resolve_requested_time_window(
            message=message,
            now=now,
            forecast_days=forecast_days,
        )
        hourly_diag = ""
        if time_window:
            hourly_diag = build_hourly_displacement_diagnostic(
                hourly_records=hourly_records,
                time_window=time_window,
            )

        return (
            f"DADOS METEOROLÓGICOS PARA AS PRÓXIMAS HORAS — SOROCABA (SQLite{col_str}):\n"
            f"{staleness_block}"
            f"• Momento da Consulta: {now_time} de {current_weekday_full}, {now.strftime('%d/%m/%Y')}\n"
            f"• Condição Imediata Atual: {current_temp}°C, {condition}, vento {wind_speed} km/h\n"
            f"{hourly_diag}\n\n"
            f"[INSTRUÇÃO DE RESPOSTA — PRÓXIMAS HORAS]: Responda com foco estrito no período solicitado hoje em Sorocaba. "
            f"Não cite horas passadas. Seja direto, simples, simpático e objetivo em 1 a 3 frases, respondendo exatamente ao que foi pedido."
        )

    # ============================================================
    # ESCOPO 4: AMANHÃ
    # ============================================================
    if temporal_scope == "tomorrow":
        tomorrow_dt = now + timedelta(days=1)
        tomorrow_date_str = tomorrow_dt.strftime("%Y-%m-%d")
        tomorrow_day_name = weekdays_pt_full[tomorrow_dt.weekday()]
        tomorrow_label = f"Amanhã — {tomorrow_day_name} ({tomorrow_dt.strftime('%d/%m')})"

        tomorrow_forecast = next((f for f in forecast_days if f.get("date") == tomorrow_date_str), None)
        if not tomorrow_forecast and len(forecast_days) > 1:
            tomorrow_forecast = forecast_days[1]

        t_min = tomorrow_forecast.get("minTemp") if tomorrow_forecast else "N/D"
        t_max = tomorrow_forecast.get("maxTemp") if tomorrow_forecast else "N/D"
        t_cond = tomorrow_forecast.get("condition") if tomorrow_forecast else "N/D"
        t_rain_prob = tomorrow_forecast.get("rainProbability") if tomorrow_forecast else "N/D"
        t_rain_mm = tomorrow_forecast.get("precipitationSum", 0.0) if tomorrow_forecast else 0.0

        tomorrow_events = [ev for ev in weather.get("events", []) if ev.get("date") == tomorrow_date_str]
        event_str = ""
        if tomorrow_events:
            ev = tomorrow_events[0]
            event_str = f"\n• Evento Previsto para Amanhã: [{ev.get('category')}] {ev.get('title')} ({ev.get('intensity')})."

        return (
            f"PREVISÃO METEOROLÓGICA PARA AMANHÃ — SOROCABA (SQLite{col_str}):\n"
            f"{staleness_block}"
            f"• Referência Atual: Hoje é {current_weekday_full}, {now.strftime('%d/%m/%Y')} às {now_time}\n"
            f"• Previsão Completa para {tomorrow_label}:\n"
            f"  * Temperatura mínima: {t_min}°C\n"
            f"  * Temperatura máxima: {t_max}°C\n"
            f"  * Condição geral do tempo: {t_cond}\n"
            f"  * Probabilidade de chuva: {t_rain_prob}%\n"
            f"  * Acumulado de chuva estimado: {t_rain_mm} mm\n"
            f"{event_str}\n\n"
            f"[INSTRUÇÃO DE RESPOSTA — AMANHÃ]: Responda estritamente sobre as condições de amanhã ({tomorrow_label}) em Sorocaba. "
            f"Destaque temperaturas (mínima e máxima) e previsão de chuva de maneira simples, clara e acolhedora em 1 a 3 frases curtas."
        )

    # ============================================================
    # ESCOPO 5: PRÓXIMOS DIAS / SEMANA
    # ============================================================
    if temporal_scope == "future_days":
        forecast_items = []
        for f in forecast_days[:7]:
            day_label = f.get("day", "")
            min_t = f.get("minTemp")
            max_t = f.get("maxTemp")
            cond = f.get("condition", "")
            rain_p = f.get("rainProbability")
            forecast_items.append(
                f"  * {day_label}: mínima {min_t}°C, máxima {max_t}°C, {cond}, chance de chuva {rain_p}%"
            )
        forecast_str = "\n".join(forecast_items)

        analytics = weather.get("analytics", {})
        trend_summary = analytics.get("temperatureTrendNextDays", "Tendência de estabilidade nos próximos dias.")

        events = weather.get("events", [])
        if events:
            event_lines = [
                f"  * [{ev.get('category').upper()}] {ev.get('title')} — {ev.get('day')}: {ev.get('intensity')}."
                for ev in events[:3]
            ]
            events_block = "\n".join(event_lines)
        else:
            events_block = "  * Sem eventos meteorológicos severos previstos para os próximos dias."

        return (
            f"PREVISÃO METEOROLÓGICA PARA OS PRÓXIMOS DIAS — SOROCABA (SQLite{col_str}):\n"
            f"{staleness_block}"
            f"• Momento da Consulta: {now_time} de {current_weekday_full}, {now.strftime('%d/%m/%Y')}\n"
            f"• Previsão Diária Disponível:\n"
            f"{forecast_str}\n\n"
            f"• Tendência para os Próximos Dias: {trend_summary}\n"
            f"• Eventos Identificados:\n{events_block}\n\n"
            f"[INSTRUÇÃO DE RESPOSTA — PRÓXIMOS DIAS]: Responda com foco na evolução do clima nos próximos dias solicitados em Sorocaba. "
            f"Destaque variações de temperatura e chuva de forma direta, clara e acessível em 2 a 3 frases, sem relatórios cansativos."
        )

    # ============================================================
    # ESCOPO 6: GERAL / RECOMENDAÇÃO DE ROUPA
    # ============================================================
    return (
        f"DADOS METEOROLÓGICOS DE SOROCABA — SP (Base SQLite{col_str} — Coletado às {fetched_at}):\n"
        f"{staleness_block}"
        f"• Momento da Consulta: {now_time} de {current_weekday_full}, {now.strftime('%d/%m/%Y')}\n"
        f"• Localização: Sorocaba - SP (UNIP Campus - Lat -23.5015, Lon -47.4526)\n"
        f"• Condições Atuais no Campus:\n"
        f"  * Temperatura: {current_temp}°C (Sensação: {apparent_temp}°C)\n"
        f"  * Umidade: {humidity}% | Vento: {wind_speed} km/h (rajadas até {wind_gusts} km/h)\n"
        f"  * Céu: {condition} | Precipitação recente: {precipitation} mm\n"
        f"  * Probabilidade de chuva hoje: {rain_prob}%\n"
        f"• Dica de Vestimenta Atual: {clothing_summary}\n\n"
        f"[INSTRUÇÃO DE RESPOSTA]: Responda de forma simples, direta, simpática e prestativa em 1 a 2 frases objetivas sobre o clima em Sorocaba."
    )


def _history_focuses_on_station(history: list[dict[str, str]] | None) -> bool:
    """Verifica se a conversa recente está focada na estação física ESP32/Arduino."""
    if not history:
        return False

    recent = history[-4:]
    station_terms = (
        "esp32", "arduino", "estacao", "dht22", "bmp280", "mq-135", "mq135",
        "ldr", "pluviometro", "reed switch", "sensores", "sensor",
        "leitura da estacao", "simulacao de teste",
    )
    open_meteo_terms = ("open-meteo", "open meteo", "previsao para amanha", "proximos dias", "vai chover hoje")

    found_station = False
    for item in recent:
        content = normalize_text(item.get("content", ""))
        if any(term in content for term in open_meteo_terms) and not any(st in content for st in station_terms):
            found_station = False
        elif any(term in content for term in station_terms):
            found_station = True
    return found_station


def is_comparison_query(message: str, history: list[dict[str, str]] | None = None) -> bool:
    """Detecta perguntas que comparam medições físicas da estação ESP32 com a previsão/API Open-Meteo."""
    text = normalize_text(message)
    compare_markers = (
        "compar", "igual", "diferenca", "de acordo", "bate com",
        "mais calor", "mais frio", "mais quente", "mais umid", "mesma", "mesmo",
    )
    forecast_markers = ("previsao", "open-meteo", "open meteo", "openmeteo", "api")
    station_markers = (
        "estacao", "esp32", "arduino", "pluviometro", "sensor", "sensores",
        "medicao fisica", "leitura fisica",
    )

    has_compare = any(m in text for m in compare_markers)
    has_forecast = any(m in text for m in forecast_markers)
    has_station = any(m in text for m in station_markers) or _history_focuses_on_station(history)
    return has_compare and has_forecast and has_station


def is_arduino_data_query(message: str, history: list[dict[str, str]] | None = None) -> bool:
    """
    Detecta perguntas sobre medições reais, estado ou histórico da estação física ESP32,
    considerando termos explícitos, perguntas naturais sem citar Arduino/ESP32 e histórico da conversa.
    """
    text = normalize_text(message)

    if is_comparison_query(message, history):
        return False

    # Dúvidas conceituais puras sobre meteorologia ou funcionamento teórico sem pedido de estado atual
    pure_conceptual_prefixes = (
        "o que e ", "o que sao ", "como funciona ", "como funcionam ",
        "explique ", "por que ", "qual a funcao ", "qual e a funcao ", "para que serve ",
    )
    if any(text.startswith(p) or f" {p}" in text for p in pure_conceptual_prefixes):
        # Exceção: se pedir explicitamente estado atual de funcionamento ("como esta o funcionamento do esp32")
        if not any(live in text for live in ("como esta", "esta funcionando", "agora", "atual", "online")):
            return False

    # Se for pergunta técnica da base de conhecimento sem pedir leitura/estado ao vivo, vai para documentação
    if is_station_knowledge_query(message) and not any(
        live in text for live in (
            "agora", "atual", "atuais", "neste momento", "hoje", "ultima hora",
            "registrou", "registrando", "registrada", "medindo", "medida",
            "como esta", "como estao", "funcionando", "online", "offline",
            "ultima medicao", "ultima leitura", "anteriormente", "anterior",
        )
    ):
        return False

    # Não redirecionar previsões futuras explícitas para o ESP32
    future_forecast_markers = (
        "amanha", "depois de amanha", "proximos dias", "proxima semana",
        "fim de semana", "final de semana", "esta semana", "vai chover hoje",
        "vai chover na", "vai fazer frio", "vai fazer calor", "previsao do tempo",
    )
    if any(fm in text for fm in future_forecast_markers):
        return False

    source_markers = (
        "arduino", "esp32", "estacao", "pluviometro", "sensor da estacao",
        "sensores da estacao", "estacao fisica", "dht22", "bmp280", "ldr",
        "mq-135", "mq135", "reed switch", "sensor de chuva", "sensor", "sensores",
    )
    data_markers = (
        "temperatura", "umidade", "pressao", "chuva", "choveu", "chovendo",
        "precipitacao", "luminosidade", "qualidade do ar", "leitura", "leituras",
        "medicao", "medicoes", "medida", "medidas", "medindo", "dados", "dado",
        "valor", "valores", "registrou", "registrada", "registrado", "registrando",
        "quanto", "qual", "quais", "agora", "atual", "atuais", "condicoes",
        "condicao", "como esta", "como estao", "funcionando", "funcionamento",
        "online", "offline", "ultima", "ultimo", "anteriormente", "anterior",
        "historico", "pulso", "pulsos", "detectou",
    )

    if any(term in text for term in source_markers) and any(term in text for term in data_markers):
        return True

    # Perguntas naturais diretas sobre medições físicas sem citar "Arduino/estação"
    natural_station_patterns = (
        r"\bqual (?:e )?(?:a )?temperatura medida\b",
        r"\bqual (?:e )?(?:a )?umidade registrada\b",
        r"\bqual (?:e )?(?:a )?pressao atmosferica medida\b",
        r"\bcomo esta a qualidade do ar\b",
        r"\bqualidade do ar\b",
        r"\bultima medicao\b",
        r"\bultima leitura\b",
        r"\bregistrada anteriormente\b",
        r"\bleitura agora\b",
    )
    if any(re.search(pat, text) for pat in natural_station_patterns):
        return True

    # Continuação de conversa já focada na estação física (ex: "E a umidade?", "E a pressão?")
    if _history_focuses_on_station(history):
        followup_vars = (
            "temperatura", "umidade", "pressao", "chuva", "chovendo",
            "luminosidade", "luz", "qualidade do ar", "ar", "leitura",
            "medicao", "dados", "anterior", "anteriormente", "ultima", "ultimo",
            "agora", "atual", "online", "funcionando",
        )
        if any(v in text for v in followup_vars):
            return True

    return False


def _wants_arduino_history(message: str) -> bool:
    text = normalize_text(message)
    return any(k in text for k in ("anterior", "anteriormente", "historico", "ultimas leituras", "antes", "variou"))


def build_arduino_context(
    reading: dict[str, Any] | None,
    history_readings: list[dict[str, Any]] | None = None,
    rain_5h_summary: dict[str, Any] | None = None,
) -> str:
    """Cria contexto estrito para o Atmos usar somente leituras reais e validadas da estação ESP32."""
    if not reading:
        return (
            "FONTE EXCLUSIVA — ESTAÇÃO FÍSICA UNIATMOS (ESP32): ainda não existe nenhuma leitura recebida e salva no SQLite. "
            "Não use, copie ou estime valores da Open-Meteo para responder uma pergunta sobre a estação. "
            "Informe com simplicidade que a estação está sem dados registrados no banco até o momento."
        )

    simulated = bool(reading.get("is_simulated"))
    source_label = "SIMULAÇÃO DE TESTE (não é medição física)" if simulated else "LEITURA DA ESTAÇÃO FÍSICA ESP32"
    dht_valid = bool(reading.get("dht_valid"))
    bmp_valid = bool(reading.get("bmp_valid"))

    station_payload = None
    raw_station_payload = reading.get("station_payload_json")
    if raw_station_payload:
        try:
            station_payload = json.loads(raw_station_payload) if isinstance(raw_station_payload, str) else raw_station_payload
        except (TypeError, json.JSONDecodeError):
            station_payload = None

    lines = [
        f"FONTE EXCLUSIVA — {source_label}.",
        f"Dispositivo: {reading.get('device_id') or 'uniatmos-esp32'}.",
        f"Recebido pelo backend em: {reading.get('received_at')} (America/Sao_Paulo).",
    ]

    # Validação de atualidade / status online-offline
    try:
        received_at = datetime.fromisoformat(str(reading.get("received_at")))
        age_seconds = max(0, int((datetime.now(TIMEZONE) - received_at).total_seconds()))
        if age_seconds > 30:
            lines.append(
                f"STATUS DA ESTAÇÃO: OFFLINE / SEM ENVIO RECENTE (última leitura recebida há {age_seconds} segundos, em {reading.get('received_at')}). "
                "NÃO apresente esta leitura como medição ao vivo; informe claramente que a estação está offline ou sem atualização recente."
            )
        else:
            lines.append(f"STATUS DA ESTAÇÃO: ONLINE (leitura recente recebida há {age_seconds} segundos).")
    except (TypeError, ValueError):
        lines.append("STATUS DA ESTAÇÃO: não foi possível validar o tempo da última leitura; não afirme que é ao vivo.")

    lines.append("Medições válidas disponíveis nesta leitura:")

    if dht_valid:
        if reading.get("temperature_dht_c") is not None:
            lines.append(f"- Temperatura DHT22: {reading.get('temperature_dht_c')} °C.")
        if reading.get("humidity_percent") is not None:
            lines.append(f"- Umidade DHT22: {reading.get('humidity_percent')} %.")
    else:
        lines.append("- DHT22: INDISPONÍVEL / sem leitura válida no momento (não invente temperatura nem umidade do DHT22).")

    if bmp_valid:
        if reading.get("temperature_bmp_c") is not None:
            lines.append(f"- Temperatura BMP280: {reading.get('temperature_bmp_c')} °C.")
        if reading.get("pressure_hpa") is not None:
            lines.append(f"- Pressão atmosférica BMP280: {reading.get('pressure_hpa')} hPa.")
    else:
        lines.append("- BMP280: INDISPONÍVEL / sem leitura válida no momento (não invente pressão atmosférica).")

    if reading.get("ldr_percent") is not None:
        lines.append(f"- Luminosidade relativa (LDR): {reading.get('ldr_percent')} %.")
    if reading.get("ldr_raw") is not None:
        lines.append(f"- Leitura bruta LDR: {reading.get('ldr_raw')} ADC.")

    mq_warmed = bool(reading.get("mq135_warmed_up"))
    if isinstance(station_payload, dict) and station_payload.get("ar") == "aquecendo":
        mq_warmed = False

    if not mq_warmed:
        rest_s = station_payload.get("ar_resta", "alguns") if isinstance(station_payload, dict) else "alguns"
        lines.append(
            f"- MQ-135 (Qualidade do ar): EM AQUECIMENTO (faltam aproximadamente {rest_s} segundos). "
            "Informe que o sensor ainda está aquecendo e não fornece leitura confiável da qualidade do ar ainda."
        )
    else:
        if reading.get("mq135_raw") is not None:
            lines.append(f"- Leitura bruta MQ-135: {reading.get('mq135_raw')} ADC (indicador relativo, não é índice oficial ou ppm).")

    if reading.get("rain_tip_count") is not None:
        lines.append(f"- Contador total de basculadas do pluviômetro (desde o boot do ESP32): {reading.get('rain_tip_count')} pulsos.")

    if rain_5h_summary is not None:
        if rain_5h_summary.get("has_window_data"):
            p5 = rain_5h_summary.get("pulses_5h", 0)
            mm5 = rain_5h_summary.get("rain_5h_mm", 0.0)
            lines.append(f"- Pulsos do pluviômetro nas ÚLTIMAS 5 HORAS (janela móvel): {p5} pulsos.")
            lines.append(f"- Chuva acumulada nas ÚLTIMAS 5 HORAS: {mm5:.2f} mm (calibração: 0.64 mm/pulso).")
        else:
            lines.append(
                "- Chuva acumulada nas ÚLTIMAS 5 HORAS: sem leituras registradas dentro da janela das últimas 5 horas "
                "(não apresente dados antigos como se fossem das últimas 5 horas)."
            )
    elif station_payload is None and reading.get("rainfall_mm") is not None:
        lines.append(f"- Chuva acumulada registrada: {reading.get('rainfall_mm')} mm.")

    if isinstance(station_payload, dict):
        extra_fields = [
            ("Temperatura principal da estação", station_payload.get("temp"), "°C"),
            ("Fonte da temperatura principal", station_payload.get("temp_src"), ""),
            ("Tendência da pressão", station_payload.get("pres_tend"), ""),
            ("Estado de luminosidade", station_payload.get("luz"), ""),
            ("Indicador do MQ-135", station_payload.get("ar"), ""),
            ("Volume de chuva desde o boot do ESP32", station_payload.get("mm"), "mm"),
            ("Chuva acumulada hoje", station_payload.get("chuva_hoje"), "mm"),
            ("Chuva na última hora", station_payload.get("chuva_1h"), "mm"),
            ("Intensidade estimada da chuva", station_payload.get("chuva_taxa"), "mm/h"),
            ("Classificação da intensidade da chuva", station_payload.get("chuva_int"), ""),
            ("Tempo desde o último pulso do pluviômetro", station_payload.get("chuva_ult"), "segundos"),
            ("Último horário informado pela estação", station_payload.get("hora"), ""),
            ("Tempo de atividade do ESP32", station_payload.get("up"), "segundos"),
        ]
        lines.append("Detalhes adicionais do snapshot atual do firmware:")
        for label, value, unit in extra_fields:
            if value is not None:
                suffix = f" {unit}" if unit else ""
                lines.append(f"- {label}: {value}{suffix}.")
        if station_payload.get("hora_ok") is not True:
            lines.append("- O relógio da estação ainda não sincronizou via NTP; não afirme que a hora local do ESP32 é válida.")
        if station_payload.get("calib") is not True:
            lines.append("- O pluviômetro não está calibrado; não informe volume em milímetros como medição válida.")

    if history_readings is not None:
        if len(history_readings) > 1:
            lines.append("Histórico recente armazenado no SQLite (da mais recente para a mais antiga):")
            for item in history_readings[:5]:
                t_val = item.get("temperature_dht_c") if item.get("dht_valid") else item.get("temperature_bmp_c")
                h_val = item.get("humidity_percent") if item.get("dht_valid") else None
                p_val = item.get("pressure_hpa") if item.get("bmp_valid") else None
                lines.append(
                    f"  * {item.get('received_at')}: temp={t_val if t_val is not None else 'indisponivel'} °C, "
                    f"umid={h_val if h_val is not None else 'indisponivel'} %, "
                    f"pres={p_val if p_val is not None else 'indisponivel'} hPa"
                )
        else:
            lines.append("Histórico do SQLite: ainda não há leituras anteriores suficientes para comparação temporal.")

    lines.extend([
        "REGRAS OBRIGATÓRIAS: responda somente com os valores válidos acima; nunca transforme campo ausente em zero; nunca use dados da Open-Meteo como substitutos.",
        "Para perguntas sobre chuva acumulada na estação, apresente a quantidade de pulsos, o acumulado em mm referente às ÚLTIMAS 5 HORAS e o horário da última atualização. Nunca informe acumulado de 24 horas e nunca confunda o acumulado das últimas 5 horas com o total do dia ou desde o boot.",
        "A estação física ESP32 NÃO mede velocidade do vento, sensação térmica nem probabilidade de chuva — nunca invente esses valores.",
        "O MQ-135 fornece apenas leitura analógica/variação relativa, não uma concentração calibrada nem um índice oficial de qualidade do ar.",
    ])
    if simulated:
        lines.append("AVISO: estes valores são simulados para teste. Sempre deixe explícito ao usuário que não são medições reais.")
    return "\n".join(lines)


def build_messages(
    history: list[dict[str, str]],
    message: str,
    weather: dict[str, Any] | None,
    is_vague: bool = False,
    is_greeting_mode: bool = False,
    is_unsupported_historical: bool = False,
    is_conceptual: bool = False,
    is_arduino_query: bool = False,
    arduino_reading: dict[str, Any] | None = None,
    arduino_history: list[dict[str, Any]] | None = None,
    arduino_rain_5h: dict[str, Any] | None = None,
    is_station_knowledge: bool = False,
    is_comparison: bool = False,
) -> list[dict[str, str]]:
    """Monta a conversa deixando os dados atuais da estação após o histórico."""
    messages: list[dict[str, str]] = [
        {
            "role": "system",
            "content": SYSTEM_INSTRUCTION,
        },
    ]

    # Remove a última mensagem do usuário do histórico para não duplicá-la.
    history = history.copy()
    if (
        history
        and history[-1]["role"] == "user"
        and history[-1]["content"].strip() == message.strip()
    ):
        history.pop()

    # O histórico vem antes dos dados atuais: fatos antigos da conversa não
    # podem se sobrepor à leitura recém-consultada do ESP32.
    messages.extend(history[-MAX_HISTORY_MESSAGES:])

    messages.append({
        "role": "system",
        "content": weather_context(
            weather=weather,
            message=message,
            is_vague=is_vague,
            is_greeting_mode=is_greeting_mode,
            is_unsupported_historical=is_unsupported_historical,
            is_conceptual=is_conceptual,
            is_arduino_query=is_arduino_query,
            is_station_knowledge=is_station_knowledge,
        ),
    })

    if is_comparison or is_arduino_query:
        messages.append({
            "role": "system",
            "content": build_arduino_context(
                arduino_reading,
                history_readings=arduino_history,
                rain_5h_summary=arduino_rain_5h,
            ),
        })
        if is_comparison:
            messages.append({
                "role": "system",
                "content": (
                    "[MODO COMPARAÇÃO — ESTAÇÃO FÍSICA ESP32 vs OPEN-METEO]: "
                    "O usuário pediu uma comparação entre as medições da estação física ESP32 e a previsão/API Open-Meteo. "
                    "Apresente claramente: (1) a medição real registrada pela estação ESP32, (2) o dado/previsão da Open-Meteo "
                    "e (3) a diferença numérica entre eles quando ambos estiverem disponíveis. "
                    "Nunca apresente dados da Open-Meteo como se fossem da estação física nem vice-versa."
                ),
            })
    elif is_station_knowledge:
        messages.append({
            "role": "system",
            "content": build_station_knowledge_context(message),
        })

    messages.append({
        "role": "user",
        "content": message,
    })

    return messages


def remember_conversation(
    session_id: str,
    history: list[dict[str, str]],
    message: str,
    reply: str,
) -> None:
    """Registra a conversa na memória recente da sessão."""
    updated = history.copy()

    if (
        updated
        and updated[-1]["role"] == "user"
        and updated[-1]["content"].strip() == message.strip()
    ):
        updated.pop()

    updated.append({
        "role": "user",
        "content": message,
    })
    updated.append({
        "role": "assistant",
        "content": reply,
    })

    conversation_memory[session_id] = updated[-MAX_HISTORY_MESSAGES:]

    if len(conversation_memory) > MAX_SESSIONS:
        oldest_session = next(iter(conversation_memory))
        conversation_memory.pop(oldest_session, None)


async def call_groq_resilient(messages: list[dict[str, str]]) -> str:
    """
    Executa a chamada ao Groq com retentativas inteligentes e fallback de modelos.
    Otimizado para baixa latência: usa reasoning_effort='low' em modelos gpt-oss
    e fallback imediato em caso de erro de rede/capacidade.
    """
    if groq_client is None:
        raise RuntimeError("A chave GROQ_API_KEY não está configurada no backend.")

    last_error: Exception | None = None

    for model_name in MODELS_TO_TRY:
        extra_params: dict[str, Any] = {}
        max_tokens = 350
        if "gpt-oss" in model_name:
            extra_params["reasoning_effort"] = "low"
            max_tokens = 400

        for attempt in range(2):
            try:
                completion = await groq_client.chat.completions.create(
                    model=model_name,
                    messages=messages,
                    temperature=0.6,
                    max_completion_tokens=max_tokens,
                    **extra_params,
                )

                reply = completion.choices[0].message.content
                if isinstance(reply, str) and reply.strip():
                    return remove_emojis(reply.strip())

                print(f"Modelo {model_name} (tentativa {attempt + 1}) retornou conteúdo vazio. Retentando...")
            except Exception as exc:
                last_error = exc
                err_str = str(exc).lower()
                print(f"Falha com modelo {model_name} (tentativa {attempt + 1}): {exc}")

                # Em caso de erro de modelo ou erro de requisição/timeout, avança direto para o próximo fallback
                if any(k in err_str for k in ("model_not_found", "model_decommissioned", "404", "400", "429", "timeout")):
                    break

                await asyncio.sleep(0.1)

    raise RuntimeError(f"Não foi possível obter resposta dos modelos Groq. Último erro: {last_error}")


def error_response(message: str, status_code: int = 500):
    return JSONResponse(
        status_code=status_code,
        content={"error": message},
    )


# ============================================================
# PONTE DE LEITURA — NOVO FIRMWARE ESP32 (GET /dados)
# ============================================================

_arduino_poller_task: asyncio.Task | None = None


def _station_number(payload: dict[str, Any], key: str) -> float | None:
    value = payload.get(key)
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return float(value)


def _map_station_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    """Converte o JSON /dados do firmware novo para o contrato já usado pelo SQLite."""
    if not isinstance(payload, dict):
        raise ValueError("A estação não retornou um objeto JSON.")

    age_ms = _station_number(payload, "idade")
    if age_ms is not None and age_ms > 15000:
        raise ValueError(f"Snapshot do ESP32 desatualizado ({int(age_ms)} ms).")

    dht_valid = payload.get("dht_ok") is True
    bmp_valid = payload.get("bmp_ok") is True
    temp_source = str(payload.get("temp_src") or "")
    main_temp = _station_number(payload, "temp")
    bmp_temp = _station_number(payload, "temp_bmp")
    humidity = _station_number(payload, "umid") if dht_valid else None
    pressure = _station_number(payload, "pres") if bmp_valid else None

    # O firmware publica a temperatura principal e identifica sua origem.
    dht_temp = main_temp if dht_valid and temp_source == "dht22" else None
    if bmp_temp is None and bmp_valid and temp_source == "bmp280":
        bmp_temp = main_temp

    air_state = str(payload.get("ar") or "sem_dados")
    mq_value = _station_number(payload, "mq")
    rain_calibrated = payload.get("calib") is True
    day_valid = payload.get("dia_ok") is True
    rain_today = _station_number(payload, "chuva_hoje") if rain_calibrated and day_valid else None

    mapped = {
        "device_id": "uniatmos-esp32",
        "temperature_dht_c": dht_temp,
        "humidity_percent": humidity,
        "temperature_bmp_c": bmp_temp if bmp_valid else None,
        "pressure_hpa": pressure,
        "ldr_raw": _station_number(payload, "ldr"),
        "ldr_percent": _station_number(payload, "ldr_pct"),
        "mq135_raw": mq_value,
        "mq135_millivolts": None,
        "mq135_ao_millivolts": None,
        "mq135_warmed_up": mq_value is not None and air_state != "aquecendo",
        "rain_tip_count": _station_number(payload, "pulsos"),
        "rainfall_mm": rain_today,
        "hx711_raw": None,
        "hx711_enabled": False,
        "dht_valid": dht_valid,
        "bmp_valid": bmp_valid,
        "hx711_valid": False,
    }
    return _validate_arduino_payload(mapped)


def _poll_arduino_station_once() -> dict[str, Any]:
    """Consulta o GET /dados do ESP32 e grava o snapshot na tabela exclusiva do Arduino."""
    if not ARDUINO_STATION_URL:
        raise RuntimeError("ARDUINO_STATION_URL não está configurada no backend/.env.")

    url = f"{ARDUINO_STATION_URL}/dados"
    request = UrlRequest(url, headers={"Accept": "application/json", "Cache-Control": "no-cache"})
    with urlopen(request, timeout=ARDUINO_HTTP_TIMEOUT_SECONDS) as response:
        if response.status != 200:
            raise RuntimeError(f"ESP32 respondeu HTTP {response.status}.")
        raw = response.read(32769)
    if len(raw) > 32768:
        raise RuntimeError("Resposta /dados do ESP32 excedeu o limite de 32 KB.")

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("O endpoint /dados do ESP32 não retornou JSON válido.") from exc

    normalized = _map_station_snapshot(payload)

    # Se o contador caiu, houve reset manual ou reinicialização do ESP32.
    # Marca uma nova referência para que a chuva anterior não reapareça no resumo de 5h.
    previous_reading = get_latest_arduino_reading()
    previous_count = previous_reading.get("rain_tip_count") if previous_reading else None
    current_count = normalized.get("rain_tip_count")
    if (
        isinstance(previous_count, (int, float))
        and isinstance(current_count, (int, float))
        and current_count < previous_count
    ):
        set_system_state("arduino_rain_reset_at", datetime.now(TIMEZONE).isoformat())

    reading = save_arduino_reading(
        normalized,
        source="esp32",
        is_simulated=False,
        station_payload=payload,
    )
    return reading


async def arduino_station_poller() -> None:
    """Mantém o histórico da estação atualizado sem bloquear o loop assíncrono do FastAPI."""
    last_error_log = 0.0
    connected_logged = False
    while True:
        try:
            await asyncio.to_thread(_poll_arduino_station_once)
            if not connected_logged:
                print(f"[Arduino] Comunicação estabelecida com {ARDUINO_STATION_URL}/dados.")
                connected_logged = True
            last_error_log = 0.0
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            now = time.monotonic()
            if now - last_error_log >= 30:
                print(f"[Arduino] Não foi possível atualizar a estação: {exc}")
                last_error_log = now
            connected_logged = False
        await asyncio.sleep(ARDUINO_POLL_INTERVAL_SECONDS)


# ============================================================
# CICLO DE VIDA DO APLICATIVO (STARTUP / SHUTDOWN)
# ============================================================

@app.on_event("startup")
async def on_startup():
    """Inicializa o SQLite e inicia os serviços meteorológicos e da estação física."""
    global _arduino_poller_task
    print("[UniAtmos] Inicializando banco de dados SQLite (data/weather.db)...")
    init_db()
    start_weather_updater_task()
    if ARDUINO_STATION_URL:
        print(
            f"[Arduino] Leitura automática habilitada: {ARDUINO_STATION_URL}/dados "
            f"(intervalo de {ARDUINO_POLL_INTERVAL_SECONDS:g}s)."
        )
        _arduino_poller_task = asyncio.create_task(arduino_station_poller())
    else:
        print("[Arduino] ARDUINO_STATION_URL não configurada; recebimento POST e simulador continuam disponíveis.")


@app.on_event("shutdown")
async def on_shutdown():
    """Encerra as tarefas em segundo plano de forma limpa."""
    global _arduino_poller_task
    print("[UniAtmos] Encerrando serviços em segundo plano...")
    stop_weather_updater_task()
    if _arduino_poller_task is not None:
        _arduino_poller_task.cancel()
        try:
            await _arduino_poller_task
        except asyncio.CancelledError:
            pass
        _arduino_poller_task = None


# ============================================================
# ROTAS HTTP
# ============================================================

@app.get("/")
async def home():
    return {
        "name": "Atmos API",
        "status": "online",
        "model": GROQ_MODEL,
    }


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "groqConfigured": groq_client is not None,
    }


@app.get("/api/weather")
async def api_weather():
    weather = await get_weather()
    if weather is None:
        return error_response(
            "Não foi possível consultar os dados meteorológicos no momento.",
            503,
        )
    return weather


@app.get("/api/weather/history")
async def api_weather_history(limit: int = 50):
    """Retorna o histórico das últimas coletas meteorológicas registradas no SQLite."""
    safe_limit = max(1, min(200, limit))
    return {
        "collections": get_collections_audit(limit=safe_limit),
        "health": get_system_health(),
    }


@app.get("/api/weather/health")
async def api_weather_health():
    """Retorna diagnósticos do banco SQLite e da rotina de atualização de 30 minutos."""
    return get_system_health()


@app.post("/api/weather/update")
async def api_weather_update_now():
    """Força uma atualização imediata da Open-Meteo para testes ou manutenção."""
    campus = find_campus()
    res = await execute_weather_update(campus)
    return res


def _validate_arduino_payload(body: dict[str, Any]) -> dict[str, Any]:
    """Valida e normaliza os campos enviados pelo ESP32 antes de gravar no SQLite."""
    ranges = {
        "temperature_dht_c": (-40, 80),
        "humidity_percent": (0, 100),
        "temperature_bmp_c": (-40, 85),
        "pressure_hpa": (300, 1100),
        "ldr_raw": (0, 4095),
        "ldr_percent": (0, 100),
        "mq135_raw": (0, 4095),
        "mq135_millivolts": (0, 5000),
        "mq135_ao_millivolts": (0, 7500),
        "rain_tip_count": (0, 4294967295),
        "rainfall_mm": (0, 1000000),
        "hx711_raw": (-2147483648, 2147483647),
    }
    normalized: dict[str, Any] = {
        "device_id": str(body.get("device_id") or "uniatmos-esp32")[:64],
    }
    for field, (minimum, maximum) in ranges.items():
        value = body.get(field)
        if value is None:
            normalized[field] = None
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"O campo '{field}' precisa ser numérico ou null.")
        number = float(value)
        if not math.isfinite(number) or number < minimum or number > maximum:
            raise ValueError(f"O campo '{field}' está fora do intervalo permitido ({minimum} a {maximum}).")
        normalized[field] = int(number) if field in {"ldr_raw", "mq135_raw", "mq135_millivolts", "mq135_ao_millivolts", "rain_tip_count", "hx711_raw"} else number

    for field in ("mq135_warmed_up", "hx711_enabled", "dht_valid", "bmp_valid", "hx711_valid"):
        value = body.get(field, False)
        if not isinstance(value, bool):
            raise ValueError(f"O campo '{field}' precisa ser booleano.")
        normalized[field] = value

    measurement_fields = list(ranges)
    if not any(normalized.get(field) is not None for field in measurement_fields):
        raise ValueError("A leitura não contém nenhuma medição válida.")
    return normalized


@app.post("/api/arduino/readings")
async def api_arduino_receive_reading(request: Request):
    """Recebe uma leitura do ESP32 e a salva na tabela exclusiva da estação."""
    if ARDUINO_API_KEY:
        supplied_key = request.headers.get("x-api-key", "")
        if not hmac.compare_digest(supplied_key, ARDUINO_API_KEY):
            return error_response("Chave de acesso do Arduino inválida.", 401)

    try:
        body = await request.json()
    except Exception:
        return error_response("O corpo da requisição não é um JSON válido.", 400)
    if not isinstance(body, dict):
        return error_response("Formato de leitura inválido.", 400)

    try:
        normalized = _validate_arduino_payload(body)
    except ValueError as exc:
        return error_response(str(exc), 422)

    simulated = body.get("is_simulated", False)
    if not isinstance(simulated, bool):
        return error_response("O campo 'is_simulated' precisa ser booleano.", 422)
    source = "simulation" if simulated else "esp32"
    reading = save_arduino_reading(normalized, source=source, is_simulated=simulated)
    return {"success": True, "message": "Leitura da estação armazenada.", "reading": reading}


@app.post("/api/arduino/sync")
async def api_arduino_sync():
    """Força uma consulta imediata ao firmware novo, útil para diagnóstico."""
    if not ARDUINO_STATION_URL:
        return error_response("Configure ARDUINO_STATION_URL no backend/.env.", 503)
    try:
        reading = await asyncio.to_thread(_poll_arduino_station_once)
        return {"success": True, "message": "Leitura obtida diretamente do ESP32.", "reading": reading}
    except Exception as exc:
        print(f"[Arduino] Falha na sincronização manual: {exc}")
        return error_response(f"Não foi possível consultar o ESP32: {exc}", 502)

@app.post("/api/arduino/reset")
async def api_arduino_reset(request: Request):
    """Solicita o reset dos acumulados do pluviômetro no ESP32."""

    if not ARDUINO_STATION_URL:
        return error_response("Configure ARDUINO_STATION_URL no backend/.env.", 503)

    try:
        body = await request.json()
    except Exception:
        return error_response("Envie um JSON com confirm=true.", 400)

    if not isinstance(body, dict) or body.get("confirm") is not True:
        return error_response(
            "Reset não autorizado. Envie confirm=true para confirmar.",
            400,
        )

    def perform_reset():
        url = f"{ARDUINO_STATION_URL}/reset-pluviometro"

        reset_request = UrlRequest(
            url,
            data=b"",
            headers={"Accept": "application/json"},
            method="POST",
        )

        with urlopen(
            reset_request,
            timeout=ARDUINO_HTTP_TIMEOUT_SECONDS,
        ) as response:
            if response.status != 200:
                raise RuntimeError(f"ESP32 respondeu HTTP {response.status}.")

            payload = json.loads(response.read(8193).decode("utf-8"))

        if not isinstance(payload, dict) or payload.get("success") is not True:
            raise RuntimeError("O ESP32 não confirmou a solicitação de reset.")

        time.sleep(1.2)

        reading = _poll_arduino_station_once()
        return reading

    try:
        reading = await asyncio.to_thread(perform_reset)

        return {
            "success": True,
            "message": "Reset do pluviômetro executado. Histórico preservado.",
            "reading": reading,
        }

    except Exception as exc:
        print(f"[Arduino] Falha no reset do pluviômetro: {exc}")
        return error_response(
            f"Não foi possível concluir o reset: {exc}",
            502,
        )


@app.get("/api/arduino/latest")
async def api_arduino_latest():
    reading = get_latest_arduino_reading()
    return {"available": reading is not None, "reading": reading}


@app.get("/api/arduino/history")
async def api_arduino_history(limit: int = 50):
    safe_limit = max(1, min(500, limit))
    return {"readings": get_arduino_readings_history(safe_limit), "health": get_arduino_health()}


@app.get("/api/arduino/health")
async def api_arduino_status():
    return get_arduino_health()


@app.post("/api/chat")
async def api_chat(request: Request):
    if groq_client is None:
        return error_response(
            "A chave GROQ_API_KEY não está configurada no arquivo .env.",
            503,
        )

    try:
        body = await request.json()
    except Exception:
        return error_response("O corpo da requisição não é um JSON válido.", 400)

    if not isinstance(body, dict):
        return error_response("Formato de requisição inválido.", 400)

    message = body.get("message")
    if not isinstance(message, str) or not message.strip():
        return error_response("Envie uma mensagem para o Atmos.", 400)

    message = message.strip()
    if len(message) > MAX_MESSAGE_LENGTH:
        return error_response(
            f"A mensagem deve ter no máximo {MAX_MESSAGE_LENGTH} caracteres.",
            400,
        )

    session_id = get_session_id(body)
    incoming_history = validate_history(body.get("history"))
    history = incoming_history if incoming_history else conversation_memory.get(session_id, []).copy()

    # 1. Avalia se a mensagem é saudação, vaga, consulta histórica não suportada ou conceitual
    is_greet = is_greeting(message)
    is_vague = is_vague_or_incomplete_message(message)
    is_unsupported_hist = is_unsupported_historical_query(message)
    is_conceptual = is_conceptual_or_explanatory_question(message)

    # 2. Seleção inteligente de fonte no backend (antes de enviar ao Groq)
    comparison_query = is_comparison_query(message, history) and not is_vague and not is_greet
    arduino_query = (not comparison_query) and is_arduino_data_query(message, history) and not is_vague
    station_knowledge_query = (
        (not comparison_query)
        and (not arduino_query)
        and is_station_knowledge_query(message)
        and not is_vague
        and not is_greet
    )

    needs_arduino = comparison_query or arduino_query
    needs_open_meteo = (
        comparison_query
        or (
            not arduino_query
            and not station_knowledge_query
            and not is_vague
            and not is_greet
            and not is_conceptual
            and not is_unsupported_hist
        )
    )

    chart_topics = (
        []
        if (arduino_query or station_knowledge_query or is_vague or is_greet or is_conceptual or is_unsupported_hist)
        else detect_chart_topics(message)
    )

    # 3. Consulta somente a(s) fonte(s) necessária(s) em paralelo quando for comparação
    weather = await get_weather() if needs_open_meteo else None
    arduino_reading = None
    arduino_history = None
    arduino_rain_5h = None
    if needs_arduino:
        if ARDUINO_STATION_URL:
            try:
                arduino_reading = await asyncio.to_thread(_poll_arduino_station_once)
            except Exception as exc:
                print(f"[Arduino] Consulta ao vivo falhou; usando a última leitura salva: {exc}")
                arduino_reading = await asyncio.to_thread(get_latest_arduino_reading)
        else:
            arduino_reading = await asyncio.to_thread(get_latest_arduino_reading)

        arduino_rain_5h = await asyncio.to_thread(get_arduino_rain_5h_summary)
        if _wants_arduino_history(message):
            arduino_history = await asyncio.to_thread(get_arduino_readings_history, 5)

    # 4. Monta a estrutura da conversa
    messages = build_messages(
        history=history,
        message=message,
        weather=weather,
        is_vague=is_vague,
        is_greeting_mode=is_greet,
        is_unsupported_historical=is_unsupported_hist,
        is_conceptual=is_conceptual,
        is_arduino_query=arduino_query,
        arduino_reading=arduino_reading,
        arduino_history=arduino_history,
        arduino_rain_5h=arduino_rain_5h,
        is_station_knowledge=station_knowledge_query,
        is_comparison=comparison_query,
    )

    try:
        reply = await call_groq_resilient(messages)

        if not reply:
            reply = (
                "Entendi sua mensagem, mas tive uma oscilação rápida ao processar a resposta. "
                "Pode me perguntar novamente?"
            )

        remember_conversation(
            session_id,
            history,
            message,
            reply,
        )

        primary_chart_topic = chart_topics[0] if chart_topics else None

        if comparison_query:
            data_source = "arduino+open-meteo"
        elif arduino_query:
            data_source = "arduino"
        elif station_knowledge_query:
            data_source = "station-knowledge"
        elif needs_open_meteo and weather is not None:
            data_source = "open-meteo"
        else:
            data_source = None

        return {
            "reply": reply,
            "response": reply,
            "weather": weather if chart_topics else None,
            "chartTopic": primary_chart_topic,
            "chartTopics": chart_topics,
            "dataSource": data_source,
            "arduino": (
                {key: value for key, value in arduino_reading.items() if key != "station_payload_json"}
                if needs_arduino and arduino_reading else None
            ),
        }

    except Exception as exc:
        print(f"Erro ao gerar resposta com Groq: {exc}")
        return error_response(
            "O Atmos não conseguiu se comunicar com o serviço de inteligência no momento. Tente novamente em instantes.",
            502,
        )


WHISPER_PT_PROMPT = (
    "Previsão do tempo, clima e meteorologia em Sorocaba, São Paulo. "
    "Temperatura atual, sensação térmica, umidade relativa do ar, probabilidade de chuva, "
    "precipitação em milímetros, velocidade do vento, máxima, mínima, graus Celsius."
)

WHISPER_HALLUCINATION_PATTERNS = [
    r"legendas?\s+por",
    r"legendad[oa]\s+por",
    r"subt[ií]tulos?\s+por",
    r"traduzid[oa]\s+por",
    r"tradu[cç][aã]o\s+por",
    r"s[oô]nia\s+ruberti",
    r"amara\.org",
    r"obrigad[oa]\s+por\s+assistir",
    r"inscreva-se\s+no\s+canal",
    r"deixe\s+o\s+like",
    r"deixe\s+seu\s+like",
    r"transmiss[aã]o\s+por",
    r"todos\s+os\s+direitos\s+reservados",
    r"áudio\s+original",
    r"sem\s+áudio",
]


@app.post("/api/transcribe")
async def api_transcribe(file: UploadFile = File(...)):
    """Transcreve o áudio gravado pelo usuário utilizando o modelo Whisper Large v3."""
    if groq_client is None:
        return error_response(
            "A chave GROQ_API_KEY não está configurada no arquivo .env.",
            503,
        )

    try:
        content = await file.read()
        if not content:
            return error_response("Nenhum áudio recebido para transcrição.", 400)

        if len(content) > 10 * 1024 * 1024:
            return error_response(
                "O arquivo de áudio excede o limite máximo permitido (10MB).",
                400,
            )

        filename = file.filename or "voice.webm"
        if not re.search(r"\.(webm|mp4|m4a|ogg|wav|mp3|flac)$", filename, re.IGNORECASE):
            filename = f"{filename}.webm"

        transcription = await groq_client.audio.transcriptions.create(
            file=(filename, content),
            model="whisper-large-v3",
            language="pt",
            temperature=0.0,
            prompt=WHISPER_PT_PROMPT,
            response_format="json",
        )

        text = getattr(transcription, "text", "") or ""
        text = text.strip()

        # Limpeza de alucinações de silêncio conhecidas do Whisper
        if any(re.search(pat, text, re.IGNORECASE) for pat in WHISPER_HALLUCINATION_PATTERNS):
            clean_text = text
            for pat in WHISPER_HALLUCINATION_PATTERNS:
                clean_text = re.sub(pat, "", clean_text, flags=re.IGNORECASE).strip()
            if not re.search(r"\w{2,}", clean_text):
                text = ""
            else:
                text = clean_text

        return {"text": text}

    except Exception as exc:
        print(f"Erro na transcrição de áudio via Whisper: {exc}")
        return error_response(
            "Não foi possível transcrever a gravação de voz. Tente novamente.",
            502,
        )


# ============================================================
# EXECUÇÃO DIRETA
# ============================================================

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=PORT,
    )
