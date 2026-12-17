# NetSonda – monitoramento distribuído de serviços com BitDogLab

Projeto final de **Programação para Redes** (CST em Redes de Computadores – IFRN).

**Dupla:** _NOME DO INTEGRANTE 1_ · _NOME DO INTEGRANTE 2_

A placa BitDogLab testa serviços da rede (TCP, DNS e HTTP), mostra o estado na matriz de LEDs, no LED RGB e no display e envia cada resultado a um servidor central. O servidor guarda o histórico em SQLite, calcula a disponibilidade de cada serviço e avisa o administrador pelo Telegram quando algo cai ou volta.

---

## 1. Arquitetura

```
 ┌──────────────┐  TCP 5050 (linhas JSON)  ┌───────────────────────────────────────┐
 │ BitDogLab    │ ───────────────────────▶ │ Servidor central (Python, asyncio)    │
 │ lab1         │ ◀─── comandos remotos ── │                                       │
 └──────────────┘                          │  tcp_server.py ─┐                     │
 ┌──────────────┐                          │                 ├─▶ SQLite (db.py)    │
 │ simulador    │ ───────────────────────▶ │  api.py ────────┘   sondas, alvos,    │
 │ sim1 (PC)    │                          │   REST · WebSocket   medicoes,        │
 └──────────────┘                          │   SOAP · painel      incidentes,      │
                                           └────────┬─────────────eventos──────────┘
                                                    │ HTTP 8000 (REST)
                     ┌──────────────────────────────┼───────────────────────────┐
                     ▼                              ▼                           ▼
            ┌─────────────────┐          ┌───────────────────┐        ┌──────────────────┐
            │ Bot do Telegram │          │ Painel web        │        │ Scripts (cron)   │
            │ (long polling)  │          │ (WebSocket)       │        │ relatório, desc. │
            └────────┬────────┘          └───────────────────┘        └──────────────────┘
                     │ só conexões de SAÍDA (HTTPS)
                     ▼
               api.telegram.org
```

* A **placa conversa somente com o servidor TCP**. É ela que abre a conexão, então funciona atrás de NAT.
* Bot, painel e scripts são **clientes da API REST**. Nenhum deles acessa a placa ou o banco diretamente.
* Quando o servidor recebe uma falha de um alvo que estava ok, ele **abre um incidente** no banco e grava um **evento**. O bot lê os eventos novos pela API (`/api/eventos`) e manda o alerta. O painel recebe o mesmo evento na hora, por WebSocket.

### Estrutura do repositório

| Pasta / arquivo | O que é |
|---|---|
| `firmware/main.py` | Firmware MicroPython da BitDogLab |
| `firmware/config.example.py` | Modelo do `config.py` da placa (Wi-Fi, servidor, token, alvos) |
| `servidor/main.py` | Sobe o servidor TCP, a API REST, o painel e a vigia de sondas |
| `servidor/tcp_server.py` | Servidor TCP concorrente (asyncio) e o protocolo |
| `servidor/db.py` | Banco SQLite: tabelas, abertura e fechamento de incidentes, disponibilidade |
| `servidor/api.py` | API REST, WebSocket, rota SOAP |
| `servidor/cadastrar_sonda.py` | Gera o token de cada placa |
| `servidor/static/painel.html` | Painel web em tempo real |
| `bot/bot.py` | Bot do Telegram |
| `scripts/relatorio.py` | Relatório de 24 h em HTML (com gráfico) e CSV, para o cron |
| `scripts/descoberta.py` | Varre a faixa do laboratório e sugere alvos |
| `simulador/sim.py` | Simulador de placa (mesmo protocolo, testes reais a partir do PC) |

---

## 2. Instalação e execução

Requisitos: Python 3.10+ no PC, e MicroPython instalado na BitDogLab.

```bash
git clone <url-do-repositorio> netsonda && cd netsonda
python -m venv .venv
# Linux:   source .venv/bin/activate
# Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp .env.example .env        # Windows: copy .env.example .env
# edite o .env: API_KEY, TELEGRAM_TOKEN, TELEGRAM_USUARIOS
```

> Todos os comandos abaixo são executados **a partir da raiz do repositório** (por causa do `python -m`).

### 2.1 Servidor central

```bash
python -m servidor.cadastrar_sonda lab1     # mostra o token da placa (guarde)
python -m servidor.cadastrar_sonda sim1     # token do simulador
python -m servidor.main                     # TCP :5050 + API/painel :8000
```

O painel fica em `http://IP-DO-PC:8000/`. No Windows, libere as portas 5050 e 8000 no firewall para a placa conseguir se conectar.

### 2.2 Placa BitDogLab

1. Copie `firmware/config.example.py` para `firmware/config.py` e preencha Wi-Fi, `SERVIDOR_HOST` (IP do PC), `SONDA_NOME`, `SONDA_TOKEN` e os alvos.
2. No Thonny, grave `main.py` e `config.py` na placa. Para usar o OLED, grave também `ssd1306.py` (driver do micropython-lib), se ele ainda não estiver lá.
3. Reinicie a placa. O console mostra cada teste, e o LED RGB indica o estado:
   - azul: iniciando ou aguardando a primeira rodada;
   - amarelo: sem servidor;
   - verde: tudo ok;
   - vermelho: algum alvo em falha.

### 2.3 Simulador (desenvolvimento sem placa / segunda conexão)

```bash
python -m http.server 8080            # serviço de teste para derrubar (outro terminal)
python -m simulador.sim --sonda sim1 --token <TOKEN> --alvos simulador/alvos_exemplo.json --intervalo 10
```

Com o simulador rodando, dá para digitar no terminal dele: `falha web-teste` (força o alvo a falhar), `ok web-teste` (volta ao normal) e `testar`.

### 2.4 Bot do Telegram

```bash
python -m bot.bot
```

O bot lê do `.env` ou do ambiente: `TELEGRAM_TOKEN`, `TELEGRAM_USUARIOS` (chat_ids autorizados, separados por vírgula; se estiver vazio, usa `TELEGRAM_CHAT_ID`), `NETSONDA_API_URL` e `API_KEY`.

### 2.5 Scripts de automação

```bash
python -m scripts.relatorio                 # gera relatorios/relatorio_AAAA-MM-DD_HHMM.html e .csv
python -m scripts.descoberta 10.28.0.0/24   # só aceita redes privadas, no máximo /22
```

Para agendar no cron (Linux), use `crontab -e`:

```
0 7 * * * cd /home/aluno/netsonda && .venv/bin/python -m scripts.relatorio >> logs/relatorio.log 2>&1
```

No Windows, o equivalente é o Agendador de Tarefas: Programa = `python`, Argumentos = `-m scripts.relatorio`, Iniciar em = pasta do repositório.

---

## 3. Protocolo (TCP, linhas JSON)

* Transporte: TCP, porta 5050. **Uma mensagem JSON por linha**, codificada em UTF-8 e terminada com `\n`. A linha pode ter no máximo 16 KiB.
* A placa abre a conexão. A **primeira mensagem tem que ser `hello`**, com o token da sonda. Se a sonda ou o token forem inválidos, o servidor responde `erro` e fecha a conexão.
* Se o servidor ficar `SONDA_TIMEOUT_S` (120 s) sem receber nada, fecha a conexão e o bot avisa "sonda sem contato". A placa manda `heartbeat` a cada 15 s para isso não acontecer.
* Se a mesma sonda abrir uma conexão nova (por exemplo, depois de reiniciar), o servidor fecha a antiga.

### Placa → servidor

| tipo | Campos | Exemplo |
|---|---|---|
| `hello` | `sonda`, `token`, `versao`, `intervalo`, `alvos[]` | `{"tipo":"hello","sonda":"lab1","token":"Xy...","versao":1,"intervalo":30,"alvos":[{"nome":"dns-lab","tipo":"dns","host":"10.28.0.2","porta":53,"consulta":"www.ifrn.edu.br"},{"nome":"web","tipo":"http","host":"10.28.0.10","porta":80,"caminho":"/"}]}` |
| `medicao` | `alvo`, `ok`, `latencia_ms` (ou `null`), `detalhe` | `{"tipo":"medicao","alvo":"web","ok":false,"latencia_ms":null,"detalhe":"conexao recusada"}` |
| `heartbeat` | `intervalo`, `mem_livre` | `{"tipo":"heartbeat","intervalo":30,"mem_livre":101232}` |
| `alvos` | `alvos[]` (lista completa, depois de uma mudança) | `{"tipo":"alvos","alvos":[...]}` |
| `ack` | `id`, `ok`, `msg` (resposta a um comando) | `{"tipo":"ack","id":7,"ok":true,"msg":"intervalo agora e 10 s"}` |

### Servidor → placa

| tipo | Campos | Exemplo |
|---|---|---|
| `hello_ok` | `sonda`, `servidor_ts` | `{"tipo":"hello_ok","sonda":"lab1","servidor_ts":1766000000}` |
| `erro` | `motivo` | `{"tipo":"erro","motivo":"sonda ou token invalido"}` |
| `comando` | `id`, `acao`, `valor` | `{"tipo":"comando","id":7,"acao":"intervalo","valor":10}` |

Ações de comando: `intervalo` (segundos), `testar`, `alvo_add` (objeto alvo), `alvo_del` (nome) e `silenciar` (minutos de buzzer mudo).

### Formato de um alvo

| tipo | Campos | O que a placa faz |
|---|---|---|
| `tcp` | `host`, `porta` | `connect()` e mede o tempo do handshake |
| `dns` | `host` | `socket.getaddrinfo(host)`, usando o DNS que veio do DHCP |
| `dns` | `host`, `porta`, `consulta` | Monta uma consulta DNS tipo A e envia por UDP ao servidor `host:porta` (testa um servidor DNS específico) |
| `http` | `host`, `porta`, `caminho`, `esperado` (padrão 200) | `GET` e compara o código da resposta |

A hora de cada medição é a **hora do servidor** no momento em que a mensagem chega, porque a placa não tem relógio sincronizado.

---

## 4. Banco de dados (SQLite – `dados/netsonda.db`)

| Tabela | Conteúdo |
|---|---|
| `sondas` | Nome, **hash SHA-256 do token**, último contato, online, endereço, intervalo |
| `alvos` | Alvos de cada sonda (tipo, host, porta, extra) e o último estado conhecido |
| `medicoes` | Cada teste: alvo, horário, ok, latência, detalhe |
| `incidentes` | Uma linha por queda: `inicio`, `fim` (`NULL` = em aberto) e `duracao_s` |
| `eventos` | Mensagens de alerta (queda, retorno, sonda sem contato/voltou), lidas pelo bot e pelo painel |
| `comandos_bot` | Auditoria: todo comando recebido pelo bot, com chat_id, usuário, horário e se era autorizado |

**Abertura e fechamento de incidente** (`servidor/db.py`, `registrar_medicao`):

* Medição com falha e **nenhum incidente aberto** para o alvo → `INSERT` em `incidentes` com `inicio = agora`. Isso gera o evento "fora do ar".
* Medição ok e **existe incidente aberto** → `UPDATE` com `fim = agora` e `duracao_s = fim - inicio`. Isso gera o evento "voltou".

A medição e o incidente são gravados na mesma transação.

---

## 5. API REST (porta 8000)

| Método e rota | Descrição |
|---|---|
| `GET /api/status` | Estado atual de cada alvo (estado, latência, `fora_desde`, sonda online) |
| `GET /api/incidentes?limite=50&alvo=dns&abertos=1&horas=24` | Histórico de quedas. O filtro `alvo` aceita nome ou tipo |
| `GET /api/disponibilidade?dias=N` | Percentual de tempo no ar por alvo |
| `GET /api/sondas` | Sondas cadastradas, último contato, conectadas |
| `GET /api/eventos?desde=ID` | Eventos novos. Sem `desde`, devolve só `ultimo_id` |
| `GET /api/latencias?horas=24&pontos=200` | Séries de latência (para gráfico) |
| `POST /api/comandos` (cabeçalho `X-API-Key`) | `{"sonda":"lab1","acao":"intervalo","valor":10}` → entregue à placa por TCP |
| `POST /api/bot/log` (cabeçalho `X-API-Key`) | Auditoria dos comandos do bot |
| `GET /ws` | WebSocket do painel (status e eventos em tempo real) |
| `POST /soap` | SOAP `GetStatus`, equivalente a `/api/status` |
| `GET /` | Painel web |

**Como a disponibilidade é calculada:** a janela vai de `agora - N dias` até agora. Se o alvo foi criado depois do início da janela, ela começa na criação do alvo.

* `tempo_fora` = soma, para cada incidente que cruza a janela, de `min(fim, agora) - max(inicio, início_da_janela)`. Um incidente em aberto conta até agora.
* `disponibilidade = 100 × (1 − tempo_fora / tamanho_da_janela)`.

A resposta também traz `medicoes_ok_pct` (testes ok ÷ total de testes) para comparação. Limitação: quando a sonda está sem contato, o tempo não é contado como queda, porque não há como saber se o serviço estava fora.

### REST × SOAP (extra)

```bash
curl http://localhost:8000/api/status
curl -X POST http://localhost:8000/soap -H "Content-Type: text/xml" -d \
 '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body><GetStatus xmlns="urn:netsonda"/></soap:Body></soap:Envelope>'
```

| | REST/JSON | SOAP/XML |
|---|---|---|
| Operação | Definida pela URL e pelo método HTTP (`GET /api/status`) | Sempre `POST /soap`; a operação vai dentro do envelope (`GetStatus`) |
| Formato | JSON, compacto | XML com envelope e namespaces, cerca de 2 a 3 vezes maior |
| Erros | Código HTTP (400, 401, 404, 504) + JSON | `soap:Fault` dentro do corpo |
| Uso | Simples para bot, painel, `curl` | Contrato formal (WSDL), comum em sistemas corporativos legados |

---

## 6. Bot do Telegram

Alertas automáticos, enviados sem ninguém pedir para todos os chat_ids autorizados:

* "🔴 DNS dns-lab (10.28.0.2:53) fora do ar desde 14:32 (sonda lab1) — timeout"
* "🟢 DNS dns-lab (10.28.0.2:53) voltou às 14:41, 9 min fora (sonda lab1)"
* "⚠️ sonda lab2 sem contato há 2 min" / "🟢 sonda lab2 voltou a responder"

| Comando | Função |
|---|---|
| `/status` | Estado atual de cada alvo, agrupado por sonda |
| `/historico [alvo ou tipo]` | Últimas 10 quedas (ex.: `/historico dns`) |
| `/disponibilidade [dias]` | % de tempo no ar (padrão 7 dias) |
| `/sondas` | Sondas, conexão e último contato |
| `/alvo add web 10.28.0.10:80` | Adiciona alvo TCP na placa. Também aceita `http://h:p/caminho`, `dns://servidor/nome` e `dns://nome` |
| `/alvo del web` | Remove alvo |
| `/intervalo 10` | Muda o intervalo de testes na placa |
| `/testar lab1` | Roda os testes agora |
| `/silenciar 30` | Deixa o buzzer da placa mudo por 30 min |

Os comandos remotos aceitam `@sonda` quando há mais de uma placa conectada (ex.: `/intervalo 10 @lab2`).

**Segurança:** só os chat_ids de `TELEGRAM_USUARIOS` são atendidos. Mensagens de outros usuários são ignoradas, registradas no log e gravadas em `comandos_bot` com `autorizado = 0`.

**Por que funciona na rede do campus sem IP público:** o bot usa **long polling** (`getUpdates` com `timeout=30`). É ele que abre uma conexão HTTPS de **saída** para `api.telegram.org`, e o Telegram segura essa conexão até chegar uma mensagem. Como nenhuma conexão vem de fora para dentro, não é preciso IP público, redirecionamento de porta nem regra de firewall de entrada. O NAT do campus deixa passar a resposta porque ela pertence a uma conexão iniciada por dentro. Com webhook seria o contrário: o Telegram teria que alcançar um servidor nosso com HTTPS público.

---

## 7. Segurança e organização

* Segredos ficam fora do código: `.env` (servidor e bot) e `firmware/config.py` (placa) estão no `.gitignore`. No repositório vão só os modelos `.env.example` e `config.example.py`.
* Cada placa tem um **token próprio**, gerado por `cadastrar_sonda`. O banco guarda só o **hash SHA-256** do token, e a comparação usa `hmac.compare_digest`.
* Rotas que alteram algo (`POST`) exigem `X-API-Key`.
* `descoberta.py` recusa redes que não sejam privadas ou maiores que /22.

---

## 8. Extras implementados

| Extra | Pontos | Onde |
|---|---|---|
| Painel web em tempo real por WebSocket | 0,5 | `servidor/static/painel.html`, `/ws` |
| Comandos remotos pelo bot entregues à placa por TCP | 0,5 | `bot.py` → `POST /api/comandos` → `tcp_server.enviar_comando` → `firmware.executar_comando` |
| OLED com nome e latência do alvo escolhido no joystick | 0,25 | `firmware/main.py` (`atualizar_oled`, `ler_joystick`) |
| Rota SOAP/XML equivalente a `/api/status`, comparada com REST | 0,25 | `servidor/api.py`, seção 5 |
| Script de descoberta de hosts | 0,25 | `scripts/descoberta.py` |
| Gráfico de latência por alvo (painel e relatório) | 0,25 | `painel.html`, `scripts/relatorio.py` |
| Duas ou mais placas reais | 0,5 | _(marcar se fizerem)_ |

---

## 9. Roteiro do vídeo (até 5 min)

1. (0:00) Arquitetura, em 20 s, mostrando este README.
2. (0:20) Servidor no ar, painel aberto, placa com a matriz verde e o simulador como segunda conexão (`/sondas` no Telegram).
3. (1:00) Derrubar o serviço de teste (`Ctrl+C` no `python -m http.server 8080`). Mostrar o LED da matriz ficando vermelho, o buzzer tocando e o botão A silenciando.
4. (1:40) Alerta "fora do ar" chegando no celular, seguido de `/status` e `/historico`.
5. (2:20) `curl http://IP:8000/api/incidentes`, mostrando o incidente em aberto.
6. (2:50) Subir o serviço de novo: matriz verde, alerta "voltou", incidente com `fim` e `duracao_s`.
7. (3:30) `/disponibilidade 1`, `/intervalo 10` (mostrar o efeito na placa) e o relatório HTML gerado.

---

## 10. Uso de ferramentas de IA e fontes

* **IA:** usamos o Claude (Anthropic) como apoio para gerar a estrutura inicial do código e da documentação. Todo o código foi revisado, testado e ajustado pela dupla, que consegue explicar cada parte. _(Ajustem este texto ao uso real.)_
* Pinagem da BitDogLab: documentação oficial do projeto BitDogLab.
* Formato da mensagem DNS: RFC 1035.
* Bot: documentação da Telegram Bot API (`getUpdates`, `sendMessage`).
* Driver do OLED: `ssd1306.py` do micropython-lib (MIT).
