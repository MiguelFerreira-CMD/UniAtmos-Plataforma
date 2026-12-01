import asyncio
import os
import re
import time
import unicodedata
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
except ModuleNotFoundError:
    from data.unip_campuses import UNIP_CAMPUSES
    from data.database import (
        init_db,
        get_latest_weather_record,
        get_collections_audit,
        get_system_health,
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


# ============================================================
# CONFIGURAÇÃO
# ============================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

PORT = int(os.getenv("PORT", "3001"))
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()

MAX_SESSIONS = 500
MAX_HISTORY_MESSAGES = 20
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

groq_client = AsyncGroq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None

# Modelos para fallback resiliente caso o principal esteja sobrecarregado ou retorne vazio
AVAILABLE_MODELS = [
    GROQ_MODEL,
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
    "openai/gpt-oss-120b",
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
Você é o Atmos, assistente meteorológico oficial da plataforma UniAtmos (UNIP).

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
            "content": content[:MAX_MESSAGE_LENGTH],
        })

    return valid_messages


async def get_weather() -> dict[str, Any] | None:
    """
    Obtém dados meteorológicos validados armazenados no banco SQLite (data/weather.db).
    Se o banco ainda não possuir registros, aciona a coleta inicial para popular.
    """
    latest = get_latest_weather_record()
    if latest is not None:
        return build_weather_response_from_db(latest)

    try:
        campus = find_campus()
        update_result = await execute_weather_update(campus)
        if update_result.get("success"):
            latest = get_latest_weather_record()
            if latest is not None:
                return build_weather_response_from_db(latest)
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
) -> str:
    """Formata os dados meteorológicos reais de Sorocaba com rigor analítico, modularizado por escopo temporal."""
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


def build_messages(
    history: list[dict[str, str]],
    message: str,
    weather: dict[str, Any] | None,
    is_vague: bool = False,
    is_greeting_mode: bool = False,
    is_unsupported_historical: bool = False,
    is_conceptual: bool = False,
) -> list[dict[str, str]]:
    """Monta a pilha de mensagens com instruções, dados meteorológicos e histórico."""
    messages: list[dict[str, str]] = [
        {
            "role": "system",
            "content": SYSTEM_INSTRUCTION,
        },
        {
            "role": "system",
            "content": weather_context(
                weather=weather,
                message=message,
                is_vague=is_vague,
                is_greeting_mode=is_greeting_mode,
                is_unsupported_historical=is_unsupported_historical,
                is_conceptual=is_conceptual,
            ),
        },
    ]

    # Previne duplicação da última mensagem do usuário no histórico
    history = history.copy()
    if (
        history
        and history[-1]["role"] == "user"
        and history[-1]["content"].strip() == message.strip()
    ):
        history.pop()

    messages.extend(history[-MAX_HISTORY_MESSAGES:])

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
    Evita quebras por respostas vazias, tokens esgotados em raciocínio ou quedas temporárias de rede.
    Otimizado para baixa latência com limite de 300 tokens de conclusão (1 a 3 frases objetivas).
    """
    if groq_client is None:
        raise RuntimeError("A chave GROQ_API_KEY não está configurada no backend.")

    last_error: Exception | None = None

    for model_name in MODELS_TO_TRY:
        for attempt in range(2):
            try:
                completion = await groq_client.chat.completions.create(
                    model=model_name,
                    messages=messages,
                    temperature=0.6,
                    max_completion_tokens=300,
                )

                reply = completion.choices[0].message.content
                if isinstance(reply, str) and reply.strip():
                    return remove_emojis(reply.strip())

                print(f"Modelo {model_name} (tentativa {attempt + 1}) retornou conteúdo vazio. Retentando...")
            except Exception as exc:
                last_error = exc
                err_str = str(exc).lower()
                print(f"Falha com modelo {model_name} (tentativa {attempt + 1}): {exc}")

                if "model_not_found" in err_str or "model_decommissioned" in err_str or "404" in err_str:
                    break

                await asyncio.sleep(0.2 * (attempt + 1))

    raise RuntimeError(f"Não foi possível obter resposta dos modelos Groq. Último erro: {last_error}")


def error_response(message: str, status_code: int = 500):
    return JSONResponse(
        status_code=status_code,
        content={"error": message},
    )


# ============================================================
# CICLO DE VIDA DO APLICATIVO (STARTUP / SHUTDOWN)
# ============================================================

@app.on_event("startup")
async def on_startup():
    """Inicializa o banco SQLite e dispara o agendador de atualização meteorológica."""
    print("[UniAtmos] Inicializando banco de dados SQLite (data/weather.db)...")
    init_db()
    start_weather_updater_task()


@app.on_event("shutdown")
async def on_shutdown():
    """Encerra a tarefa periódica em segundo plano de forma limpa."""
    print("[UniAtmos] Encerrando serviço de atualização em segundo plano...")
    stop_weather_updater_task()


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

    # 2. Identificação dos tópicos da pergunta para controle estrito de gráficos
    chart_topics = detect_chart_topics(message)

    # 3. Consulta os dados meteorológicos atuais e previsão de Sorocaba
    weather = await get_weather()

    # 4. Monta a estrutura da conversa
    messages = build_messages(
        history=history,
        message=message,
        weather=weather,
        is_vague=is_vague,
        is_greeting_mode=is_greet,
        is_unsupported_historical=is_unsupported_hist,
        is_conceptual=is_conceptual,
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

        return {
            "reply": reply,
            "response": reply,
            "weather": weather if chart_topics else None,
            "chartTopic": primary_chart_topic,
            "chartTopics": chart_topics,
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
