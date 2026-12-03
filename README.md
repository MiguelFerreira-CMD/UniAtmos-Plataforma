# 🌤️ UniAtmos

> **Conheça o clima de Sorocaba através do Atmos.**

O **UniAtmos** é uma plataforma interativa de informações meteorológicas desenvolvida para apresentar dados climáticos de forma intuitiva, visual e acessível.

O projeto combina informações meteorológicas, tecnologias de visualização e um assistente virtual inteligente para proporcionar uma experiência mais dinâmica e informativa.

Seu principal diferencial é o **Atmos**, um robô virtual integrado à plataforma que atua como assistente meteorológico, permitindo que os usuários consultem informações e esclareçam dúvidas sobre o clima por meio de uma interface conversacional.

---

## 🤖 Atmos — Assistente Virtual

O **Atmos** é o personagem central do UniAtmos, desenvolvido para tornar a consulta de informações meteorológicas mais interativa.

Por meio de um chatbot integrado, o usuário pode conversar com o assistente, realizar perguntas e receber explicações relacionadas às condições climáticas.

### 🕐 Aparência dinâmica

O Atmos possui uma característica visual que adapta sua aparência de acordo com o horário atual:

- 🌅 **Manhã:** aparência temática para o período matutino.
- ☀️ **Tarde:** aparência adaptada ao período diurno.
- 🌙 **Noite:** aparência temática para o período noturno.

Essa adaptação proporciona uma experiência visual mais imersiva, fazendo com que o personagem acompanhe o momento em que a plataforma é acessada.

---

## 💬 Chatbot Meteorológico

O chatbot foi desenvolvido com foco em meteorologia, permitindo que o usuário interaja com o Atmos para obter informações e explicações sobre diferentes fenômenos climáticos.

Entre os assuntos abordados estão:

- 🌡️ Temperatura e sensação térmica.
- 🌧️ Precipitação e probabilidade de chuva.
- 💨 Velocidade e condições dos ventos.
- 💧 Umidade do ar.
- ☁️ Condições e características do céu.
- 🌞 Previsões e condições meteorológicas.
- 🌎 Informações climáticas de diferentes regiões do Brasil.
- 📍 Consultas meteorológicas por unidade federativa.

Além das respostas geradas para as perguntas dos usuários, o assistente também conta com respostas previamente configuradas para situações específicas, proporcionando maior consistência nas interações.

---

## 🔌 Monitoramento Ambiental com Arduino

O UniAtmos também conta com uma integração com **Arduino**, permitindo a coleta de informações ambientais por meio de sensores físicos.

O sistema utiliza componentes eletrônicos para realizar medições e disponibilizar os dados coletados para a plataforma.

Entre as informações monitoradas estão:

- 🌡️ Temperatura ambiente.
- 💧 Umidade do ar.
- 🌬️ Pressão atmosférica.
- 📊 Variações e tendências das medições.

Os dados coletados são enviados ao backend para processamento e posterior disponibilização na interface do UniAtmos.

Essa integração amplia as possibilidades do projeto, unindo desenvolvimento web, programação embarcada e Internet das Coisas (IoT).

---

## 🖥️ Interface e Experiência do Usuário

A interface foi projetada para oferecer uma navegação simples, moderna e interativa, mantendo o Atmos como elemento central da experiência.

### Navegação

A plataforma conta com uma barra de navegação que disponibiliza acesso às seguintes áreas:

- **Ajuda:** orientações sobre a utilização da plataforma.
- **Sobre:** informações sobre o UniAtmos e sua proposta.
- **Créditos:** identificação dos responsáveis pelo desenvolvimento.

### Interface de Conversação

O chatbot possui uma área dedicada à comunicação entre o usuário e o Atmos, permitindo o envio de mensagens e a apresentação das respostas em uma interface conversacional.

---

## 🏗️ Arquitetura e Tecnologias

O UniAtmos utiliza uma arquitetura separada entre frontend, backend e hardware, permitindo organizar a interface, o processamento das informações e a coleta de dados ambientais.

### Frontend

Responsável pela interface visual, interações e apresentação das informações meteorológicas.

- **React** — Construção da interface.
- **TypeScript** — Tipagem estática e organização do código.
- **Vite** — Ambiente de desenvolvimento e build.
- **HTML5** — Estrutura da aplicação.
- **CSS** — Estilização e animações da interface.

### Backend

Responsável pelo processamento das requisições, gerenciamento da lógica da aplicação e comunicação com os serviços necessários.

- **Python** — Linguagem principal do backend.
- **FastAPI** — Framework para construção da API.

### Banco de Dados

- **SQLite** — Banco de dados relacional utilizado para armazenamento e gerenciamento das informações.

### Hardware e IoT

Responsável pela coleta de dados ambientais por meio de componentes físicos.

- **Arduino Uno** — Plataforma de prototipagem eletrônica.
- **Sensores ambientais** — Responsáveis pelas medições de temperatura, umidade e pressão atmosférica.
- **Programação embarcada (C/C++)** — Desenvolvimento do código executado no microcontrolador.

---

## 🎯 Objetivo do Projeto

O UniAtmos busca aproximar a tecnologia da meteorologia, transformando dados climáticos em informações mais acessíveis e fáceis de compreender.

Por meio da combinação de uma interface interativa, informações meteorológicas, integração com hardware e um assistente virtual, o projeto propõe uma maneira diferente de consultar e compreender as condições climáticas.

---

**UniAtmos — Meteorologia de um jeito mais interativo. 🌤️**