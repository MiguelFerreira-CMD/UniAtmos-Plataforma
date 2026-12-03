import { useState, useRef, useEffect, type FormEvent } from "react";

import {
  Send,
  Volume2,
  VolumeX,
  AlertCircle,
  User,
  Bot,
  RotateCcw,
  Copy,
  Check,
  Mic,
  MicOff,
  Loader2,
} from "lucide-react";

import {
  ResponsiveContainer,
  LineChart,
  Line,
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
} from "recharts";

import { type ThemeColors } from "../../../components/ui/robot-hero.tsx";

interface AtmosChatProps {
  theme: ThemeColors;
  isExpanded?: boolean;
  onExpandedChange?: (expanded: boolean) => void;
  onUserMessageSent?: (hasSent: boolean) => void;
  onAtmosSpeakingChange?: (isSpeaking: boolean) => void;
}

interface WeatherForecast {
  day?: string;
  condition?: string;
  minTemp?: number | null;
  maxTemp?: number | null;
  rainProbability?: number | null;
}

interface WeatherData {
  temperature?: number | null;
  apparentTemperature?: number | null;
  humidity?: number | null;
  windSpeed?: number | null;
  condition?: string;
  fetchedAt?: string;
  forecast?: WeatherForecast[];
}

interface ChatMessage {
  id: string;
  text: string;
  sender: "user" | "bot";
  weather?: WeatherData | null;
  chartTopic?: ChartType | null;
}

interface ApiError {
  detail?: string;
  error?: string;
  message?: string;
}

type ChartType = "temperature" | "rain" | "wind";
type ChartPeriod = "today" | "tomorrow" | "2days" | "3days" | "7days";

interface ChartDataPoint {
  day: string;
  minTemp?: number;
  maxTemp?: number;
  avgTemp?: number;
  rainProbability?: number;
  windSpeed?: number;
}

const API_URL = "http://localhost:3001";

function cleanMessageText(text: string): string {
  return text
    .replace(/\\([*_\`~[\]()])/g, "$1")
    .replace(/```[a-zA-Z]*\n?/g, "")
    .replace(/\*\*(.*?)\*\*/gs, "$1")
    .replace(/__(.*?)__/gs, "$1")
    .replace(/(?<!\*)\*([^*\n]+)\*(?!\*)/g, "$1")
    .replace(/(?<!_)_([^_\n]+)_(?!_)/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\\[\s*\\]/g, "")
    .replace(/[ \t]{2,}/g, " ")
    .replace(/[ \t]+([,.;!?])/g, "$1")
    .trim();
}

function normalizeText(text: string): string {
  return cleanMessageText(text)
    .toLowerCase()
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[’']/g, "")
    .replace(/[!?.,;:()[\]{}]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function isWeatherDataOrForecastQuery(norm: string): boolean {
  const dataQueryPatterns = [
    // Perguntas de previsão / ocorrência
    /\bvai chover\b/,
    /\bvai ter chuva\b/,
    /\bvai dar chuva\b/,
    /\bvai cair chuva\b/,
    /\bvai esfriar\b/,
    /\bvai esquentar\b/,
    /\bvai fazer frio\b/,
    /\bvai fazer calor\b/,
    /\bvai ventar\b/,
    /\bvai ter vento\b/,
    /\bvai ter temporal\b/,
    /\bvai ter tempestade\b/,
    /\bsera que (?:chove|vai chover|esfria|vai esfriar|esquenta|vai esquentar|venta|vai ventar)\b/,
    /\bquando (?:vai chover|chove|para de chover|comeca a chover)\b/,
    // Interrogações sobre valores ou condições
    /\bqual (?:sera |vai ser |e )?(?:a )?(?:temperatura|previsao|velocidade|forca do vento|sensacao|probabilidade|chance|maxima|minima|quantidade)\b/,
    /\bquais (?:sao )?as temperaturas\b/,
    /\bquantos graus\b/,
    /\bquanto (?:vai chover|chove|choveu|de chuva)\b/,
    /\bquantos mm\b/,
    /\bcomo (?:vai ficar|ficara|estara|esta|fica|estao|vai ser|sera) (?:o |a |os )?(?:tempo|clima|temperatura|vento|chuva|dia|noite)\b/,
    // Status / condições meteorológicas
    /\bcondicoes (?:do tempo|climaticas|atuais|meteorologicas)\b/,
    /\bprevisao (?:do tempo|meteorologica|para|de hoje|de amanha|da semana|dos proximos)\b/,
    /\beventos meteorologicos\b/,
    // Variações e comparações temporais
    /\bcompare\b/,
    /\bcomparar\b/,
    /\bcomparacao\b/,
    /\bem relacao a ontem\b/,
    /\bem relacao a semana passada\b/,
    /\bmais quente que\b/,
    /\bmais frio que\b/,
    /\bmais chuva que\b/,
    /\bmenos chuva que\b/,
    /\bchoveu mais\b/,
    /\bchoveu menos\b/,
    /\bdiferenca de temperatura\b/,
    /\bvariacao (?:da |de )?temperatura\b/,
    /\bevolucao (?:da |do )?(?:temperatura|chuva|vento)\b/,
    // Verificações de chance / probabilidade / risco de fenômeno
    /\b(?:tem|ha|existe) (?:previsao|chance|probabilidade|risco)\b/,
    /\bchance de chuva\b/,
    /\bprobabilidade de chuva\b/,
    /\brisco de (?:chuva|temporal|tempestade|ventania)\b/,
    /\bvolume de chuva\b/,
    /\bacumulado de chuva\b/,
    /\bprevisao de (?:rajadas?|ventania|vento|tempestade|temporal|chuva|calor|frente fria)\b/,
    /\b(?:rajadas?|ventania|frente fria|onda de calor)\b.*\b(?:hoje|amanha|depois de amanha|terca|quarta|quinta|sexta|sabado|domingo|semana|sorocaba|campus|unip)\b/,
    /\b(?:hoje|amanha|depois de amanha|terca|quarta|quinta|sexta|sabado|domingo|semana|sorocaba|campus|unip)\b.*\b(?:rajadas?|ventania|frente fria|onda de calor)\b/,
    // Perguntas sobre calor/frio no momento
    /\b(?:esta|ta|faz|fazendo) (?:muito )?(?:calor|frio|quente|gelado)\b/,
    // Combinações de tempo/data com variável em perguntas diretas
    /\b(?:hoje|amanha|depois de amanha|noite|tarde|manha|madrugada|fim de semana|proximos dias|esta semana)\b.*\b(?:chuva|chover|temperatura|graus|vento|ventar|clima|tempo)\b/,
    /\b(?:chuva|chover|temperatura|graus|vento|ventar|clima|tempo)\b.*\b(?:hoje|amanha|depois de amanha|noite|tarde|manha|madrugada|fim de semana|proximos dias|esta semana)\b/,
  ];

  return dataQueryPatterns.some((pattern) => pattern.test(norm));
}

function detectLocalChartTopic(text: string): ChartType | null {
  const norm = normalizeText(text);

  if (!norm) return null;

  // 1. Saudações e cumprimentos casuais NÃO exibem gráficos
  const greetingPatterns = [
    /^(?:oi|ola|opa|e ai|ei)\b/,
    /^(?:bom dia|boa tarde|boa noite)\b/,
    /^(?:tudo bem|como vai|como voce esta|como esta voce)\b/,
  ];
  const weatherIndicators = [
    "vai chover",
    "temperatura",
    "previsao",
    "clima",
    "tempo",
    "chovendo",
    "calor",
    "frio",
    "vento",
    "graus",
    "sensacao",
  ];
  const hasWeatherIndicator = weatherIndicators.some((ind) => norm.includes(ind));
  if (!hasWeatherIndicator && greetingPatterns.some((pattern) => pattern.test(norm))) {
    return null;
  }

  // 2. Perguntas educativas, conceituais, teóricas ou curiosidades NÃO exibem gráficos
  const conceptualPatterns = [
    // Definições e significados
    /\bo que e\b/,
    /\bo que sao\b/,
    /\bo que seria\b/,
    /\bo que significa\b/,
    /\bo que quer dizer\b/,
    /\bdefina\b/,
    /\bdefinicao\b/,
    /\bdefinicoes\b/,
    /\bconceito de\b/,
    /\bconceitos de\b/,
    /\bqual o conceito\b/,
    /\bqual a diferenca\b/,
    /\bdiferenca entre\b/,
    // Motivos, causas e razões
    /\bpor que\b/,
    /\bporque\b/,
    /\bqual o motivo\b/,
    /\bqual a razao\b/,
    /\bo que causa(m)?\b/,
    /\bo que gera(m)?\b/,
    /\bo que provoca(m)?\b/,
    /\bo que produz\b/,
    /\bqual a causa\b/,
    /\bqual a origem\b/,
    /\bde onde vem\b/,
    // Como funciona / como se forma / como surge
    /\bcomo (?:se )?forma(m)?\b/,
    /\bcomo (?:se )?cria(m)?\b/,
    /\bcomo (?:se )?origina(m)?\b/,
    /\bcomo (?:se )?produz(em)?\b/,
    /\bcomo (?:se )?gera(m)?\b/,
    /\bcomo surge(m)?\b/,
    /\bcomo acontece(m)?\b/,
    /\bcomo ocorre(m)?\b/,
    /\bcomo funciona(m)?\b/,
    /\bcomo se da\b/,
    // Explicações e didática
    /\bexplique\b/,
    /\bexplicar\b/,
    /\bexplicacao\b/,
    /\bexplicacoes\b/,
    /\bme ensine\b/,
    /\bensine\b/,
    /\bensinar\b/,
    /\baprender sobre\b/,
    /\baula sobre\b/,
    // Curiosidades e fatos gerais
    /\bcuriosidade\b/,
    /\bcuriosidades\b/,
    /\bfato(s)? sobre\b/,
    /\bfatos historicos\b/,
    // Finalidade, utilidade e medição conceitual
    /\bpara que serve(m)?\b/,
    /\bqual a utilidade\b/,
    /\bqual a funcao\b/,
    /\bcomo medir\b/,
    /\bcomo se mede\b/,
    /\bcomo e medid[oa]\b/,
    /\bcomo calcular\b/,
    /\bcomo se calcula\b/,
    /\bquem descobriu\b/,
    /\bquem inventou\b/,
    /\bhistoria d[ao]\b/,
    // Instrumentos quando perguntado sobre o aparelho
    /\bo que e (?:um )?(?:anemometro|barometro|pluviometro|higrometro|termometro)\b/,
    /\bpara que serve (?:o |um )?(?:anemometro|barometro|pluviometro|higrometro|termometro)\b/,
    /\bcomo funciona (?:o |um )?(?:anemometro|barometro|pluviometro|higrometro|termometro)\b/,
    // Temas teóricos puros
    /\bformacao de nuvens\b/,
    /\bciclo da agua\b/,
    /\bciclo hidrologico\b/,
    /\binversao termica\b/,
    /\befeito estufa\b/,
    /\bcamada de ozonio\b/,
    /\bponto de orvalho\b/,
    /\bpor que a temperatura diminui\b/,
  ];
  if (conceptualPatterns.some((pattern) => pattern.test(norm))) {
    return null;
  }

  // 3. Mensagens vagas, incompletas ou sem contexto (ex: 'me fala', 'me explica', 'hoje', 'amanha', 'vai?', 'temperatura')
  const vagueExactPhrases = [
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
  ];
  if (vagueExactPhrases.includes(norm)) {
    return null;
  }

  const words = norm.split(/\s+/).filter(Boolean);
  if (words.length <= 1) {
    return null;
  }
  if (words.length <= 3) {
    for (const vp of [
      "me fala",
      "me explica",
      "pode falar",
      "quero saber",
      "como assim",
      "sobre o clima",
      "sobre o tempo",
    ]) {
      if (norm.startsWith(vp) && words.length <= vp.split(" ").length + 1) {
        return null;
      }
    }
  }

  // 4. Limitações históricas e anos anteriores NÃO exibem gráficos
  const unsupportedHistoricalPatterns = [
    /\bano passado\b/,
    /\bano anterior\b/,
    /\bha (?:um|1) ano\b/,
    /\bmesmo periodo no ano passado\b/,
    /\bquanto choveu exatamente\b/,
    /\bquanto choveu no ano passado\b/,
    /\bacumulado de chuva (?:do|no) ano passado\b/,
    /\bvolume de chuva (?:do|no) ano passado\b/,
    /\bchoveu quanto no ano passado\b/,
    /\bano retrasado\b/,
  ];
  if (unsupportedHistoricalPatterns.some((pattern) => pattern.test(norm))) {
    return null;
  }

  // 5. Perguntas específicas sobre vestimenta, roupas ou guarda-chuva
  const clothingPatterns = [
    /\bque roupa\b/,
    /\bqual roupa\b/,
    /\bo que vestir\b/,
    /\bcomo me vestir\b/,
    /\bdevo levar (?:casaco|blusa|jaqueta|guarda[- ]?chuva|agasalho)\b/,
    /\bpreciso de (?:casaco|blusa|jaqueta|guarda[- ]?chuva|agasalho)\b/,
    /\bpreciso levar (?:casaco|blusa|jaqueta|guarda[- ]?chuva|agasalho)\b/,
    /\blevo (?:casaco|blusa|jaqueta|guarda[- ]?chuva|agasalho)\b/,
    /\bsair de (?:casaco|blusa|bermuda|camiseta)\b/,
    /\bdica de roupa\b/,
    /\bdicas de roupa\b/,
  ];
  if (clothingPatterns.some((pattern) => pattern.test(norm))) {
    return null;
  }

  // Não exibe gráficos para perguntas com temperaturas absurdas.
  const temperatureMatches = [
    ...norm.matchAll(
      /(-?\d+(?:[.,]\d+)?)\s*(?:graus?|celsius|°\s*c\b)/gi,
    ),
  ];

  for (const match of temperatureMatches) {
    const value = Number(match[1].replace(",", "."));

    if (value > 55 || value < -50) {
      return null;
    }
  }

  const absurdTemperatureKeywords = [
    "200 graus",
    "100 graus",
    "300 graus",
    "500 graus",
    "200 celsius",
    "100 celsius",
    "300 celsius",
    "500 celsius",
  ];

  if (
    absurdTemperatureKeywords.some((keyword) => norm.includes(keyword)) ||
    /\b(?:canivete|meteoro)\b/.test(norm)
  ) {
    return null;
  }

  // A simples menção a uma variável não é motivo para exibir gráfico.
  // É necessário que o usuário esteja solicitando informações sobre dados, condições ou previsões meteorológicas.
  if (!isWeatherDataOrForecastQuery(norm)) {
    return null;
  }

  // Identifica perguntas diretamente relacionadas à chuva.
  const rainKeywords = [
    "chuva",
    "chuvas",
    "chover",
    "chove",
    "chovendo",
    "choveu",
    "chovera",
    "choveria",
    "chovesse",
    "precipitacao",
    "precipitar",
    "temporal",
    "tempestade",
    "garoa",
    "chuvisco",
    "aguaceiro",
    "guarda chuva",
    "pancada de chuva",
    "probabilidade de chuva",
    "chance de chuva",
    "risco de chuva",
    "volume de chuva",
    "indice pluviometrico",
  ];

  if (
    rainKeywords.some((keyword) => norm.includes(keyword))
  ) {
    return "rain";
  }

  // Identifica perguntas diretamente relacionadas ao vento.
  const windKeywords = [
    "vento",
    "ventos",
    "ventania",
    "ventando",
    "rajada",
    "rajadas",
    "velocidade do vento",
    "forca do vento",
    "brisa",
    "anemometro",
  ];

  if (
    windKeywords.some((keyword) => norm.includes(keyword))
  ) {
    return "wind";
  }

  // Identifica perguntas diretamente relacionadas à temperatura.
  const temperatureKeywords = [
    "temperatura",
    "temperaturas",
    "temperatura atual",
    "temperatura maxima",
    "temperatura minima",
    "temperatura media",
    "sensacao termica",
    "sensacao de calor",
    "sensacao de frio",
    "grau celsius",
    "graus celsius",
    "termometro",
    "termometrica",
    "previsao de temperatura",
    "maxima de temperatura",
    "minima de temperatura",
    "vai esfriar",
    "vai esquentar",
    "esfriar",
    "esquentar",
    "esta quente",
    "esta frio",
    "ta quente",
    "ta frio",
    "muito quente",
    "muito frio",
    "faz calor",
    "faz frio",
    "temperatura vai",
    "quantos graus",
    "quantos celsius",
    "calor intenso",
    "onda de calor",
    "frente fria",
    "queda de temperatura",
    "aumento de temperatura",
    "temperatura negativa",
  ];

  if (
    temperatureKeywords.some((keyword) => norm.includes(keyword))
  ) {
    return "temperature";
  }

  // Permite expressões curtas como "está calor" ou "está frio",
  // sem ativar o gráfico para qualquer ocorrência dessas palavras.
  const temperatureExpressions = [
    /^(?:esta|ta|faz|que)\s+(?:muito\s+)?(?:quente|frio|calor)$/,
    /^(?:e|esta|ta)\s+(?:um\s+)?(?:calor|frio|quente)$/,
    /^(?:qual|quais)\s+(?:a|as)\s+temperaturas?\b/,
    /^como esta a temperatura\b/,
    /^como esta o calor\b/,
    /^como esta o frio\b/,
  ];

  if (
    temperatureExpressions.some((pattern) => pattern.test(norm))
  ) {
    return "temperature";
  }

  // Nenhum gráfico para assuntos que não correspondam às categorias.
  return null;
}

const PT_WEEKDAYS = ["Dom", "Seg", "Ter", "Qua", "Qui", "Sex", "Sáb"];

function formatForecastDayLabel(
  dateStr?: string,
  isToday?: boolean,
): string {
  if (isToday) {
    return "Hoje";
  }

  if (dateStr) {
    const parts = dateStr.split("-");
    if (parts.length === 3) {
      const year = parseInt(parts[0], 10);
      const month = parseInt(parts[1], 10);
      const day = parseInt(parts[2], 10);

      // Instanciar data ao meio-dia para garantir estabilidade e fuso horário America/Sao_Paulo
      const dateObj = new Date(year, month - 1, day, 12, 0, 0);
      const weekday = PT_WEEKDAYS[dateObj.getDay()];
      const dayFormatted = String(day).padStart(2, "0");
      const monthFormatted = String(month).padStart(2, "0");

      return `${weekday} (${dayFormatted}/${monthFormatted})`;
    }
  }

  return "Hoje";
}

function getChartData(
  weather: WeatherData,
  period: ChartPeriod,
): ChartDataPoint[] {
  const forecasts = Array.isArray(weather.forecast)
    ? weather.forecast
    : [];

  const todayForecast = forecasts[0];

  const selectedForecasts =
    period === "tomorrow"
      ? forecasts.slice(1, 2)
      : forecasts.slice(
          0,
          period === "today"
            ? 1
            : period === "2days"
              ? 2
              : period === "3days"
                ? 3
                : 7,
        );

  return selectedForecasts.map((forecast) => {
    const isToday = forecast === todayForecast;
    const label = formatForecastDayLabel(forecast.date, isToday);

    const point: ChartDataPoint = {
      day: label,
    };

    if (typeof forecast.minTemp === "number") {
      point.minTemp = forecast.minTemp;
    }

    if (typeof forecast.maxTemp === "number") {
      point.maxTemp = forecast.maxTemp;
    }

    if (
      typeof forecast.minTemp === "number" &&
      typeof forecast.maxTemp === "number"
    ) {
      point.avgTemp = Number(
        ((forecast.minTemp + forecast.maxTemp) / 2).toFixed(1),
      );
    }

    if (typeof forecast.rainProbability === "number") {
      point.rainProbability = forecast.rainProbability;
    }

    if (typeof forecast.windSpeedMax === "number") {
      point.windSpeed = forecast.windSpeedMax;
    } else if (isToday && typeof weather.windSpeed === "number") {
      point.windSpeed = weather.windSpeed;
    }

    return point;
  });
}

export function AtmosChat({
  theme,
  isExpanded: externalIsExpanded,
  onExpandedChange,
  onUserMessageSent,
  onAtmosSpeakingChange,
}: AtmosChatProps) {
  const [messages, setMessages] = useState<ChatMessage[]>([
    {
      id: "initial",
      text: "Como posso ajudar com o clima hoje?",
      sender: "bot",
    },
  ]);

  const [inputText, setInputText] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  const [isRecording, setIsRecording] = useState(false);
  const [isTranscribing, setIsTranscribing] = useState(false);
  const [speakingMessageId, setSpeakingMessageId] = useState<string | null>(
    null,
  );
  const [copiedMessageId, setCopiedMessageId] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);

  const [openChartMessageId, setOpenChartMessageId] = useState<string | null>(
    null,
  );
  const [messageChartTypes, setMessageChartTypes] = useState<
    Record<string, ChartType>
  >({});
  const [chartPeriod, setChartPeriod] = useState<ChartPeriod>("3days");

  const messagesEndRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const isMountedRef = useRef(true);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const audioChunksRef = useRef<BlobPart[]>([]);
  const maxRecordingTimerRef = useRef<number | null>(null);
  const baseTextRef = useRef<string>("");

  const hasUserSentMessage = messages.some((msg) => msg.sender === "user");

  const isChatExpanded =
    externalIsExpanded !== undefined
      ? externalIsExpanded
      : messages.length > 1;

  useEffect(() => {
    onExpandedChange?.(messages.length > 1);
  }, [messages.length, onExpandedChange]);

  useEffect(() => {
    onUserMessageSent?.(hasUserSentMessage);
  }, [hasUserSentMessage, onUserMessageSent]);

  useEffect(() => {
    onAtmosSpeakingChange?.(isLoading || speakingMessageId !== null);
  }, [isLoading, speakingMessageId, onAtmosSpeakingChange]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, isLoading, openChartMessageId]);

  useEffect(() => {
    isMountedRef.current = true;

    return () => {
      isMountedRef.current = false;

      if ("speechSynthesis" in window) {
        window.speechSynthesis.cancel();
      }

      cleanupRecording();
    };
  }, []);

  const handleCopyMessage = async (msgId: string, text: string) => {
    try {
      await navigator.clipboard.writeText(cleanMessageText(text));

      setCopiedMessageId(msgId);
      setFeedback(null);

      window.setTimeout(() => {
        if (!isMountedRef.current) return;

        setCopiedMessageId((current) =>
          current === msgId ? null : current,
        );
      }, 1800);
    } catch (error) {
      console.error("Erro ao copiar mensagem:", error);

      setFeedback(
        "Não foi possível copiar a mensagem. Verifique as permissões do navegador.",
      );
    }
  };

  const sendMessage = async (rawText: string) => {
    const trimmed = rawText.trim();

    if (!trimmed || isLoading) return;

    const history = messages
      .filter((msg) => msg.id !== "initial")
      .slice(-10)
      .map((msg) => ({
        role: msg.sender === "user" ? "user" : "model",
        text: msg.text,
      }));

    setMessages((prev) => [
      ...prev,
      {
        id: `user-${Date.now()}`,
        text: trimmed,
        sender: "user",
      },
    ]);

    setInputText("");
    setIsLoading(true);
    setFeedback(null);

    cleanupRecording();

    try {
      const response = await fetch(`${API_URL}/api/chat`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          message: trimmed,
          history,
        }),
      });

      const data = (await response.json()) as {
        reply?: string;
        weather?: WeatherData | null;
        chartTopic?: ChartType | null;
      } & ApiError;

      if (!response.ok) {
        throw new Error(
          data.detail ||
            data.error ||
            data.message ||
            `Falha ao consultar o Atmos (${response.status}).`,
        );
      }

      if (typeof data.reply !== "string" || !data.reply.trim()) {
        throw new Error("O servidor retornou uma resposta inválida.");
      }

      const cleanReply = cleanMessageText(data.reply);

      if (!cleanReply) {
        throw new Error("O Atmos retornou uma mensagem vazia.");
      }

      if (!isMountedRef.current) return;

      // O backend avalia a intenção da pergunta com critério rigoroso (evitando gráficos em dúvidas conceituais, vagas ou vestimenta).
      // Respeitamos a determinação do backend quando fornecida; caso ausente, aplicamos o detector local atualizado.
      const topic: ChartType | null =
        data.chartTopic !== undefined
          ? (data.chartTopic as ChartType | null)
          : detectLocalChartTopic(trimmed);

      setMessages((prev) => [
        ...prev,
        {
          id: `bot-${Date.now()}`,
          text: cleanReply,
          sender: "bot",
          weather: topic ? (data.weather ?? null) : null,
          chartTopic: topic,
        },
      ]);
    } catch (error) {
      console.error("Erro ao conversar com o Atmos:", error);

      if (!isMountedRef.current) return;

      let errorMessage =
        "Não consegui responder agora. Verifique se o backend Python está funcionando e tente novamente.";

      if (error instanceof TypeError) {
        errorMessage =
          "Não foi possível conectar ao backend do Atmos na porta 3001. Verifique se o servidor Python está ligado.";
      } else if (error instanceof Error) {
        const normalizedError = error.message.toLowerCase();

        if (
          normalizedError.includes("429") ||
          normalizedError.includes("resource_exhausted") ||
          normalizedError.includes("muitas solicitações") ||
          normalizedError.includes("limite de solicitações")
        ) {
          errorMessage =
            "Estou recebendo muitas solicitações neste momento. Tente novamente mais tarde.";
        } else {
          errorMessage = error.message;
        }
      }

      setMessages((prev) => [
        ...prev,
        {
          id: `error-${Date.now()}`,
          text: errorMessage,
          sender: "bot",
        },
      ]);
    } finally {
      if (isMountedRef.current) {
        setIsLoading(false);
      }
    }
  };

  const handleSubmit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    void sendMessage(inputText);
  };

  const cleanupRecording = () => {
    if (maxRecordingTimerRef.current !== null) {
      window.clearTimeout(maxRecordingTimerRef.current);
      maxRecordingTimerRef.current = null;
    }

    if (
      mediaRecorderRef.current &&
      mediaRecorderRef.current.state !== "inactive"
    ) {
      try {
        mediaRecorderRef.current.stop();
      } catch {
        // ignore
      }
    }
    mediaRecorderRef.current = null;

    if (mediaStreamRef.current) {
      try {
        mediaStreamRef.current.getTracks().forEach((track) => track.stop());
      } catch {
        // ignore
      }
      mediaStreamRef.current = null;
    }

    if (isMountedRef.current) {
      setIsRecording(false);
    }
  };

  const handleResetChat = () => {
    if ("speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }

    cleanupRecording();

    setSpeakingMessageId(null);
    setCopiedMessageId(null);
    setOpenChartMessageId(null);
    setMessageChartTypes({});
    setChartPeriod("3days");

    setMessages([
      {
        id: "initial",
        text: "Como posso ajudar com o clima hoje?",
        sender: "bot",
      },
    ]);

    setInputText("");
    setFeedback(null);
    onExpandedChange?.(false);
  };

  const toggleRecording = async () => {
    if (isLoading || isTranscribing) return;

    if (isRecording) {
      if (maxRecordingTimerRef.current !== null) {
        window.clearTimeout(maxRecordingTimerRef.current);
        maxRecordingTimerRef.current = null;
      }
      if (
        mediaRecorderRef.current &&
        mediaRecorderRef.current.state === "recording"
      ) {
        try {
          mediaRecorderRef.current.requestData();
        } catch {
          // ignore
        }
        mediaRecorderRef.current.stop();
      }
      return;
    }

    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      setFeedback(
        "O microfone não é suportado pelo seu navegador ou a página precisa ser acessada via HTTPS / localhost.",
      );
      return;
    }

    try {
      baseTextRef.current = inputText;

      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          sampleRate: 48000,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });

      if (!isMountedRef.current) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      mediaStreamRef.current = stream;

      let mimeType = "";
      if (typeof MediaRecorder.isTypeSupported === "function") {
        if (MediaRecorder.isTypeSupported("audio/webm;codecs=opus")) {
          mimeType = "audio/webm;codecs=opus";
        } else if (MediaRecorder.isTypeSupported("audio/webm")) {
          mimeType = "audio/webm";
        } else if (MediaRecorder.isTypeSupported("audio/mp4")) {
          mimeType = "audio/mp4";
        } else if (MediaRecorder.isTypeSupported("audio/aac")) {
          mimeType = "audio/aac";
        }
      }

      const recorderOptions: MediaRecorderOptions = {
        audioBitsPerSecond: 128000,
      };
      if (mimeType) {
        recorderOptions.mimeType = mimeType;
      }

      const recorder = new MediaRecorder(stream, recorderOptions);
      audioChunksRef.current = [];

      recorder.ondataavailable = (event: BlobEvent) => {
        if (event.data && event.data.size > 0) {
          audioChunksRef.current.push(event.data);
        }
      };

      recorder.onstop = async () => {
        stream.getTracks().forEach((track) => track.stop());
        mediaStreamRef.current = null;
        mediaRecorderRef.current = null;

        if (maxRecordingTimerRef.current !== null) {
          window.clearTimeout(maxRecordingTimerRef.current);
          maxRecordingTimerRef.current = null;
        }

        if (!isMountedRef.current) return;
        setIsRecording(false);

        const chunks = audioChunksRef.current;
        if (chunks.length === 0) return;

        const blob = new Blob(chunks, { type: mimeType || "audio/webm" });
        if (blob.size < 500) return;

        setIsTranscribing(true);
        setFeedback(null);

        try {
          const formData = new FormData();
          const ext = mimeType.includes("mp4") ? "mp4" : "webm";
          formData.append("file", blob, `voice.${ext}`);

          const response = await fetch(`${API_URL}/api/transcribe`, {
            method: "POST",
            body: formData,
          });

          if (!response.ok) {
            const errData = await response.json().catch(() => ({}));
            throw new Error(
              errData.error || "Não foi possível transcrever a fala.",
            );
          }

          const data = await response.json();
          const transcribedText = (data.text || "").trim();

          if (transcribedText && isMountedRef.current) {
            const base = baseTextRef.current.trim();
            setInputText(base ? `${base} ${transcribedText}` : transcribedText);
          }
        } catch (error) {
          console.error("Erro na transcrição de áudio:", error);
          if (isMountedRef.current) {
            const msg =
              error instanceof Error
                ? error.message
                : "Não foi possível transcrever a gravação de voz. Tente novamente.";
            setFeedback(msg);
          }
        } finally {
          if (isMountedRef.current) {
            setIsTranscribing(false);
            inputRef.current?.focus();
          }
        }
      };

      recorder.start(250);
      mediaRecorderRef.current = recorder;
      setIsRecording(true);
      setFeedback(null);

      maxRecordingTimerRef.current = window.setTimeout(() => {
        if (recorder.state === "recording") {
          try {
            recorder.requestData();
          } catch {
            // ignore
          }
          recorder.stop();
        }
      }, 60000);
    } catch (err: unknown) {
      console.warn("Erro ao iniciar captura de microfone:", err);
      setIsRecording(false);
      mediaStreamRef.current = null;
      mediaRecorderRef.current = null;

      if (
        err instanceof DOMException &&
        (err.name === "NotAllowedError" ||
          err.name === "PermissionDeniedError")
      ) {
        setFeedback(
          "Permissão de microfone negada. Autorize o microfone nas permissões do site para ditar.",
        );
      } else if (
        err instanceof DOMException &&
        err.name === "NotFoundError"
      ) {
        setFeedback("Nenhum microfone encontrado ou conectado ao dispositivo.");
      } else {
        setFeedback("Não foi possível acessar o microfone.");
      }
    }
  };

  const handleSpeakReply = (msgId: string, text: string) => {
    if (!("speechSynthesis" in window)) {
      setFeedback("A leitura em voz alta não é suportada neste navegador.");
      return;
    }

    if (speakingMessageId === msgId) {
      window.speechSynthesis.cancel();
      setSpeakingMessageId(null);
      return;
    }

    window.speechSynthesis.cancel();

    const utterance = new SpeechSynthesisUtterance(cleanMessageText(text));

    utterance.lang = "pt-BR";
    utterance.rate = 1.05;

    utterance.onend = () => {
      if (!isMountedRef.current) return;
      setSpeakingMessageId(null);
    };

    utterance.onerror = () => {
      if (!isMountedRef.current) return;
      setSpeakingMessageId(null);
    };

    setSpeakingMessageId(msgId);
    window.speechSynthesis.speak(utterance);
  };

  return (
    <div className="w-full">
      <div
        className={`w-full bg-white rounded-2xl sm:rounded-3xl border border-[#E2E1DF] p-4 sm:p-6 flex flex-col justify-between transition-all duration-500 ease-out shadow-[0_8px_30px_rgba(0,0,0,0.04)] ${
          isChatExpanded
            ? "min-h-[68vh] sm:min-h-[70vh] lg:min-h-[560px] max-h-[78vh]"
            : "min-h-[175px] sm:min-h-[190px]"
        }`}
        style={{
          boxShadow: "0 8px 30px rgba(0, 0, 0, 0.04)",
        }}
      >
        {isChatExpanded && (
          <div className="flex items-center justify-between pb-3 mb-2 border-b border-zinc-100 text-xs">
            <div className="flex items-center gap-2">
              <span className="w-2 h-2 rounded-full bg-emerald-500 animate-pulse" />
              <span className="font-bold text-[#263448]">ATMOS</span>
            </div>

            <button
              type="button"
              onClick={handleResetChat}
              className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium text-zinc-500 hover:text-zinc-900 hover:bg-zinc-100 rounded-lg transition-colors cursor-pointer"
              title="Iniciar nova conversa"
            >
              <RotateCcw className="w-3 h-3" />
              <span>Nova conversa</span>
            </button>
          </div>
        )}

        <div
          className={`overflow-y-auto overscroll-contain space-y-3.5 pr-1.5 py-1 scrollbar-thin scrollbar-thumb-zinc-300 hover:scrollbar-thumb-zinc-400 scrollbar-track-transparent transition-all duration-500 ${
            isChatExpanded
              ? "flex-1 min-h-[300px] max-h-[calc(78vh-110px)]"
              : "h-[96px] sm:h-[108px]"
          }`}
        >
          {messages.map((msg) => (
            <div
              key={msg.id}
              className={`flex items-start gap-2.5 sm:gap-3 w-full animate-in fade-in duration-300 ${
                msg.sender === "user" ? "justify-end" : "justify-start"
              }`}
            >
              {msg.sender === "bot" && (
                <div
                  className="w-9 h-9 rounded-full flex items-center justify-center shrink-0 mt-0.5 border shadow-sm"
                  style={{
                    backgroundColor: `${theme.primary}18`,
                    borderColor: `${theme.primary}65`,
                    color: theme.primary,
                  }}
                  title="Atmos"
                  aria-label="Ícone do Atmos"
                >
                  <Bot className="w-5 h-5" />
                </div>
              )}

              <div
                className={`flex flex-col ${
                  msg.sender === "user"
                    ? "items-end max-w-[85%] sm:max-w-[78%]"
                    : "items-start max-w-[85%] sm:max-w-[78%]"
                }`}
              >
                <div
                  className={`rounded-2xl px-4 py-2.5 text-xs sm:text-sm font-medium leading-relaxed shadow-sm whitespace-pre-wrap break-words ${
                    msg.sender === "user"
                      ? "bg-[#244FA3] text-white rounded-tr-xs shadow-2xs"
                      : "bg-[#F8FAFC] text-[#1E293B] border border-[#E2E1DF] rounded-tl-xs shadow-2xs"
                  }`}
                >
                  {cleanMessageText(msg.text)}
                </div>

                {msg.sender === "bot" && msg.weather && msg.chartTopic && (
                  <div className="mt-2 w-full">
                    <button
                      type="button"
                      onClick={() => {
                        setOpenChartMessageId((current) => {
                          if (current === msg.id) return null;

                          if (
                            !messageChartTypes[msg.id] &&
                            msg.chartTopic
                          ) {
                            setMessageChartTypes((prev) => ({
                              ...prev,
                              [msg.id]: msg.chartTopic!,
                            }));
                          }

                          return msg.id;
                        });
                      }}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-white px-3 py-2 text-xs font-medium text-zinc-700 transition-colors hover:bg-zinc-50 cursor-pointer"
                      aria-expanded={openChartMessageId === msg.id}
                    >
                      📊{" "}
                      {openChartMessageId === msg.id
                        ? "Fechar gráfico"
                        : "Visualizar gráfico"}
                    </button>

                    {openChartMessageId === msg.id &&
                      (() => {
                        const currentChartType =
                          messageChartTypes[msg.id] ??
                          msg.chartTopic ??
                          "temperature";

                        const weather = msg.weather!;
                        const chartData = getChartData(weather, chartPeriod);

                        const hasTemperatureData = chartData.some(
                          (point) =>
                            typeof point.minTemp === "number" ||
                            typeof point.maxTemp === "number",
                        );

                        const hasRainData = chartData.some(
                          (point) =>
                            typeof point.rainProbability === "number",
                        );

                        const hasWindData =
                          chartData.some(
                            (point) => typeof point.windSpeed === "number",
                          ) || typeof weather.windSpeed === "number";

                        const hasData =
                          currentChartType === "temperature"
                            ? hasTemperatureData
                            : currentChartType === "rain"
                              ? hasRainData
                              : hasWindData;

                        return (
                          <div className="mt-2 w-full min-w-0 rounded-xl border border-zinc-200 bg-white p-3">
                            <div className="mb-3 flex flex-wrap gap-2">
                              <select
                                value={currentChartType}
                                onChange={(e) => {
                                  const newType = e.target.value as ChartType;
                                  setMessageChartTypes((prev) => ({
                                    ...prev,
                                    [msg.id]: newType,
                                  }));
                                }}
                                className="max-w-full rounded-lg border border-zinc-200 bg-white px-2 py-1.5 text-xs text-zinc-700 font-medium"
                                aria-label="Tipo de gráfico"
                              >
                                <option value="rain">
                                  Probabilidade de chuva
                                </option>
                                <option value="temperature">
                                  Temperatura
                                </option>
                                <option value="wind">Vento</option>
                              </select>

                              <select
                                value={chartPeriod}
                                onChange={(e) =>
                                  setChartPeriod(
                                    e.target.value as ChartPeriod,
                                  )
                                }
                                className="max-w-full rounded-lg border border-zinc-200 bg-white px-2 py-1.5 text-xs text-zinc-700 font-medium"
                                aria-label="Período da previsão"
                              >
                                <option value="today">Hoje</option>
                                <option value="tomorrow">Amanhã</option>
                                <option value="2days">2 dias</option>
                                <option value="3days">3 dias</option>
                                <option value="7days">Semana (7 dias)</option>
                              </select>
                            </div>

                            {!hasData ? (
                              <p className="py-8 text-center text-xs text-zinc-500">
                                Não há dados reais disponíveis para este
                                gráfico no momento.
                              </p>
                            ) : (
                              <div className="h-56 w-full">
                                <ResponsiveContainer width="100%" height="100%">
                                  {currentChartType === "temperature" ? (
                                    <LineChart
                                      data={chartData}
                                      margin={{
                                        top: 18,
                                        right: 12,
                                        left: 4,
                                        bottom: 4,
                                      }}
                                    >
                                      <CartesianGrid strokeDasharray="3 3" />

                                      <XAxis
                                        dataKey="day"
                                        tick={{ fontSize: 10 }}
                                        interval={0}
                                      />

                                      <YAxis
                                        unit=" °C"
                                        tick={{ fontSize: 11 }}
                                        width={55}
                                      />

                                      <Tooltip
                                        formatter={(value, name) => [
                                          `${value} °C`,
                                          name,
                                        ]}
                                      />

                                      <Legend />

                                      <Line
                                        type="monotone"
                                        dataKey="maxTemp"
                                        name="Máxima"
                                        stroke="#f59e0b"
                                        strokeWidth={2}
                                        connectNulls={false}
                                        dot={{ r: 4 }}
                                        activeDot={{ r: 6 }}
                                        label={{
                                          position: "top",
                                          formatter: (value: number) =>
                                            `${value}°`,
                                          fontSize: 10,
                                        }}
                                      />

                                      <Line
                                        type="monotone"
                                        dataKey="minTemp"
                                        name="Mínima"
                                        stroke="#0284c7"
                                        strokeWidth={2}
                                        connectNulls={false}
                                        dot={{ r: 4 }}
                                        activeDot={{ r: 6 }}
                                        label={{
                                          position: "bottom",
                                          formatter: (value: number) =>
                                            `${value}°`,
                                          fontSize: 10,
                                        }}
                                      />

                                      <Line
                                        type="monotone"
                                        dataKey="avgTemp"
                                        name="Média estimada"
                                        stroke="#8b5cf6"
                                        strokeDasharray="5 4"
                                        connectNulls={false}
                                        dot={false}
                                      />
                                    </LineChart>
                                  ) : currentChartType === "rain" ? (
                                    <BarChart
                                      data={chartData}
                                      margin={{
                                        top: 22,
                                        right: 12,
                                        left: 4,
                                        bottom: 4,
                                      }}
                                    >
                                      <CartesianGrid strokeDasharray="3 3" />

                                      <XAxis
                                        dataKey="day"
                                        tick={{ fontSize: 10 }}
                                        interval={0}
                                      />

                                      <YAxis
                                        domain={[0, 100]}
                                        unit="%"
                                        tick={{ fontSize: 11 }}
                                        width={45}
                                      />

                                      <Tooltip
                                        formatter={(value) => [
                                          `${value}%`,
                                          "Probabilidade de chuva",
                                        ]}
                                      />

                                      <Bar
                                        dataKey="rainProbability"
                                        name="Probabilidade de chuva"
                                        fill="#0284c7"
                                        radius={[5, 5, 0, 0]}
                                        label={{
                                          position: "top",
                                          formatter: (value: number) =>
                                            `${value}%`,
                                          fontSize: 10,
                                          fill: "#0369a1",
                                        }}
                                      />
                                    </BarChart>
                                  ) : (
                                    <BarChart
                                      data={chartData}
                                      margin={{
                                        top: 22,
                                        right: 12,
                                        left: 4,
                                        bottom: 4,
                                      }}
                                    >
                                      <CartesianGrid strokeDasharray="3 3" />

                                      <XAxis
                                        dataKey="day"
                                        tick={{ fontSize: 10 }}
                                        interval={0}
                                      />

                                      <YAxis
                                        unit=" km/h"
                                        tick={{ fontSize: 11 }}
                                        width={60}
                                      />

                                      <Tooltip
                                        formatter={(value) => [
                                          `${value} km/h`,
                                          "Vento",
                                        ]}
                                      />

                                      <Bar
                                        dataKey="windSpeed"
                                        name="Vento"
                                        fill="#6366f1"
                                        radius={[5, 5, 0, 0]}
                                        label={{
                                          position: "top",
                                          formatter: (value: number) =>
                                            `${value} km/h`,
                                          fontSize: 10,
                                          fill: "#4f46e5",
                                        }}
                                      />
                                    </BarChart>
                                  )}
                                </ResponsiveContainer>
                              </div>
                            )}

                            {currentChartType === "temperature" && (
                              <p className="mt-2 text-[11px] text-zinc-500">
                                A média estimada é calculada entre as
                                temperaturas mínima e máxima; não representa
                                uma medição independente.
                              </p>
                            )}

                            {currentChartType === "wind" && (
                              <p className="mt-2 text-[11px] text-zinc-500">
                                Este gráfico apresenta a velocidade atual do
                                vento. A previsão diária de vento não está
                                disponível nos dados utilizados aqui.
                              </p>
                            )}
                          </div>
                        );
                      })()}
                  </div>
                )}

                <div
                  className={`mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 ${
                    msg.sender === "user" ? "justify-end" : "justify-start"
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => void handleCopyMessage(msg.id, msg.text)}
                    className="inline-flex items-center gap-1 text-[11px] text-zinc-500 hover:text-zinc-900 transition-colors cursor-pointer"
                    title={
                      copiedMessageId === msg.id
                        ? "Mensagem copiada"
                        : "Copiar mensagem"
                    }
                    aria-label={
                      copiedMessageId === msg.id
                        ? "Mensagem copiada"
                        : "Copiar mensagem"
                    }
                  >
                    {copiedMessageId === msg.id ? (
                      <>
                        <Check className="w-3.5 h-3.5 text-emerald-600" />
                        <span className="text-emerald-700 font-semibold">
                          Copiado!
                        </span>
                      </>
                    ) : (
                      <>
                        <Copy className="w-3.5 h-3.5" />
                        <span>Copiar</span>
                      </>
                    )}
                  </button>

                  {msg.sender === "bot" && (
                    <button
                      type="button"
                      onClick={() => handleSpeakReply(msg.id, msg.text)}
                      className="inline-flex items-center gap-1 text-[11px] text-zinc-500 hover:text-zinc-900 transition-colors cursor-pointer"
                      title={
                        speakingMessageId === msg.id
                          ? "Parar leitura"
                          : "Ouvir resposta"
                      }
                    >
                      {speakingMessageId === msg.id ? (
                        <>
                          <VolumeX className="w-3.5 h-3.5 text-sky-700" />
                          <span className="text-sky-800 font-semibold">
                            Parar leitura
                          </span>
                        </>
                      ) : (
                        <>
                          <Volume2 className="w-3.5 h-3.5" />
                          <span>Ouvir</span>
                        </>
                      )}
                    </button>
                  )}
                </div>
              </div>

              {msg.sender === "user" && (
                <div
                  className="w-9 h-9 rounded-full flex items-center justify-center shrink-0 mt-0.5 bg-sky-100 border border-sky-200 text-sky-800 shadow-sm"
                  title="Você"
                  aria-label="Ícone do usuário"
                >
                  <User className="w-5 h-5" />
                </div>
              )}
            </div>
          ))}

          {isLoading && (
            <div className="flex items-start gap-2.5 sm:gap-3 justify-start animate-in fade-in">
              <div
                className="w-9 h-9 rounded-full flex items-center justify-center shrink-0 border shadow-sm"
                style={{
                  backgroundColor: `${theme.primary}18`,
                  borderColor: `${theme.primary}65`,
                  color: theme.primary,
                }}
              >
                <Bot className="w-5 h-5" />
              </div>

              <div className="rounded-2xl rounded-tl-xs bg-white border border-zinc-200 px-4 py-2.5 text-xs text-zinc-600 flex items-center gap-2 shadow-sm">
                <span
                  className="w-2 h-2 rounded-full animate-pulse"
                  style={{ backgroundColor: theme.primary }}
                />
                <span>Atmos está pensando...</span>
              </div>
            </div>
          )}

          <div ref={messagesEndRef} />
        </div>

        {feedback && (
          <div className="flex items-center justify-between gap-2 px-3 py-2 my-1.5 bg-amber-50 border border-amber-200 rounded-xl text-xs text-amber-900 animate-in fade-in">
            <div className="flex items-center gap-2 min-w-0">
              <AlertCircle className="w-4 h-4 text-amber-600 shrink-0" />
              <span className="font-medium break-words">{feedback}</span>
            </div>

            <button
              type="button"
              onClick={() => setFeedback(null)}
              className="text-amber-700 hover:text-amber-950 p-0.5 cursor-pointer"
              title="Fechar aviso"
              aria-label="Fechar aviso"
            >
              <span aria-hidden="true">×</span>
            </button>
          </div>
        )}

        <form onSubmit={handleSubmit} className="w-full pt-1.5">
          <div className="flex items-center gap-2 rounded-xl p-1.5 sm:p-2 bg-[#F8FAFC] border border-[#E2E1DF] focus-within:bg-white focus-within:border-[#244FA3] transition-all">
            <input
              ref={inputRef}
              type="text"
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              placeholder="Digite sua mensagem para o Atmos..."
              aria-label="Mensagem para o Atmos"
              className="flex-1 min-w-0 bg-transparent px-2 py-1.5 text-xs sm:text-sm text-zinc-900 placeholder-zinc-400 focus:outline-none"
              disabled={isLoading}
            />

            <div className="relative inline-flex items-center group/mic shrink-0">
              <button
                type="button"
                onClick={toggleRecording}
                disabled={isLoading || isTranscribing}
                aria-label={
                  isTranscribing
                    ? "Transcrevendo fala..."
                    : isRecording
                      ? "Gravando voz... Clique para concluir e transcrever"
                      : "Ditar mensagem por voz"
                }
                aria-pressed={isRecording}
                className={`p-2 rounded-lg text-xs font-medium transition-all flex items-center justify-center cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed ${
                  isRecording
                    ? "bg-red-50 text-red-600 border border-red-200 ring-2 ring-red-400/30 animate-pulse"
                    : isTranscribing
                      ? "bg-sky-50 text-sky-600 border border-sky-200 animate-pulse"
                      : "text-zinc-500 hover:text-zinc-900 hover:bg-zinc-200/70"
                }`}
              >
                {isTranscribing ? (
                  <Loader2 className="w-4 h-4 text-sky-600 animate-spin" />
                ) : isRecording ? (
                  <MicOff className="w-4 h-4 text-red-600" />
                ) : (
                  <Mic className="w-4 h-4" />
                )}
              </button>

              <div
                role="tooltip"
                className="absolute bottom-full left-1/2 -translate-x-1/2 mb-2 pointer-events-none z-30 transition-all duration-200 ease-out opacity-0 translate-y-1 group-hover/mic:opacity-100 group-hover/mic:translate-y-0"
              >
                <div className="bg-zinc-900 text-white text-[11px] font-medium py-1 px-2.5 rounded-md shadow-md whitespace-nowrap flex items-center gap-1.5">
                  {isTranscribing ? (
                    <>
                      <Loader2 className="w-3 h-3 animate-spin text-sky-300" />
                      <span>Transcrevendo...</span>
                    </>
                  ) : isRecording ? (
                    <>
                      <span className="w-1.5 h-1.5 rounded-full bg-red-400 animate-ping" />
                      <span>Gravando... Clique para concluir</span>
                    </>
                  ) : (
                    <span>Ditar</span>
                  )}
                </div>
                <div className="w-0 h-0 border-x-4 border-x-transparent border-t-4 border-t-zinc-900 mx-auto" />
              </div>
            </div>

            <button
              type="submit"
              disabled={!inputText.trim() || isLoading}
              className="px-3.5 sm:px-4 py-2 bg-[#244FA3] text-white rounded-lg text-xs font-semibold hover:bg-[#1D4086] disabled:opacity-40 disabled:cursor-not-allowed transition-all flex items-center gap-1.5 cursor-pointer shrink-0 shadow-xs"
            >
              <span>{isLoading ? "Enviando..." : "Enviar"}</span>
              <Send className="w-3.5 h-3.5" />
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

export default AtmosChat;