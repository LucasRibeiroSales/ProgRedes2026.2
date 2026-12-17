# NetSonda - firmware da BitDogLab (Raspberry Pi Pico W, MicroPython)
#
# Testa servicos da rede (tcp, dns, http), mostra o estado na matriz 5x5,
# no LED RGB e no OLED, toca o buzzer quando um alvo cai e envia cada
# resultado ao servidor central por TCP (linhas JSON), reconectando sozinha.
#
# Pinos da BitDogLab usados:
#   matriz WS2812 5x5 ... GP7        LED RGB ........ R=GP13 G=GP11 B=GP12
#   buzzer A ............ GP21       botao A/B ...... GP5 / GP6
#   OLED SSD1306 (I2C1) . SDA=GP14 SCL=GP15         joystick Y ..... GP26 (ADC0)
#
# Por que nao usamos ping? ICMP exige socket raw, que o MicroPython do Pico W
# nao oferece. Testar a porta TCP/DNS/HTTP e ainda melhor: prova que o SERVICO
# responde, nao so que a maquina esta ligada.

import gc
import json
import select
import socket
import struct
import time

import neopixel
import network
from machine import ADC, I2C, PWM, Pin

import config

TIMEOUT = getattr(config, "TIMEOUT", 3)
HEARTBEAT = getattr(config, "HEARTBEAT", 15)
ARQ_ESTADO = "estado.json"   # alvos/intervalo alterados por comando remoto

# ------------------------------------------------------------- hardware
np = neopixel.NeoPixel(Pin(7), 25)
# alvo i -> LED fisico. Ordem de leitura: linha de cima, da esquerda p/ direita.
# (a matriz da BitDogLab e ligada em "zigue-zague"; ajuste se ficar invertida)
MATRIZ = [24, 23, 22, 21, 20,
          15, 16, 17, 18, 19,
          14, 13, 12, 11, 10,
          5, 6, 7, 8, 9,
          4, 3, 2, 1, 0]
VERDE, VERMELHO, AZUL, AMARELO, APAGADO = (0, 25, 0), (30, 0, 0), (0, 0, 12), (25, 18, 0), (0, 0, 0)

led_r, led_g, led_b = PWM(Pin(13)), PWM(Pin(11)), PWM(Pin(12))
for _p in (led_r, led_g, led_b):
    _p.freq(1000)

buzzer = PWM(Pin(21))
buzzer.freq(2000)
buzzer.duty_u16(0)

botao_a = Pin(5, Pin.IN, Pin.PULL_UP)
botao_b = Pin(6, Pin.IN, Pin.PULL_UP)
joy_y = ADC(26)

try:  # OLED e opcional (extra): se o driver ssd1306.py nao estiver na placa, segue sem
    import ssd1306
    oled = ssd1306.SSD1306_I2C(128, 64, I2C(1, sda=Pin(14), scl=Pin(15), freq=400000))
except Exception as e:
    print("OLED indisponivel:", e)
    oled = None

wlan = network.WLAN(network.STA_IF)
wlan.active(True)

# --------------------------------------------------------------- estado
alvos = list(config.ALVOS)
intervalo = config.INTERVALO
resultados = {}            # nome -> (ok, latencia_ms, detalhe); ok None = ainda nao testado
alarme = False
silenciado_ate = 0         # time.time() ate quando o buzzer fica mudo (/silenciar)
flag_botao_a = False
flag_botao_b = False
_ultimo_irq = 0
selecionado = 0            # alvo mostrado no OLED (joystick / botao B)
testando = -1

sock = None
poller = None
buf = b""
espera_reconexao = 2
proxima_conexao = 0
proximo_teste = 0
proximo_hb = 0


def carregar_estado():
    global alvos, intervalo
    try:
        with open(ARQ_ESTADO) as f:
            d = json.load(f)
        alvos = d.get("alvos", alvos)
        intervalo = d.get("intervalo", intervalo)
        print("estado salvo carregado:", len(alvos), "alvos, intervalo", intervalo)
    except (OSError, ValueError):
        pass


def salvar_estado():
    with open(ARQ_ESTADO, "w") as f:
        json.dump({"alvos": alvos, "intervalo": intervalo}, f)


# ----------------------------------------------------------- botoes (IRQ)
def _irq_botao(pin):
    global flag_botao_a, flag_botao_b, _ultimo_irq
    agora = time.ticks_ms()
    if time.ticks_diff(agora, _ultimo_irq) < 250:   # debounce
        return
    _ultimo_irq = agora
    if pin is botao_a:
        flag_botao_a = True
    else:
        flag_botao_b = True


botao_a.irq(trigger=Pin.IRQ_FALLING, handler=_irq_botao)
botao_b.irq(trigger=Pin.IRQ_FALLING, handler=_irq_botao)


# --------------------------------------------------------------- saidas
def rgb(r, g, b):
    led_r.duty_u16(r * 257)
    led_g.duty_u16(g * 257)
    led_b.duty_u16(b * 257)


def mostrar_matriz():
    for i in range(25):
        np[i] = APAGADO
    for i, a in enumerate(alvos[:25]):
        ok = resultados.get(a["nome"], (None,))[0]
        cor = AMARELO if i == testando else AZUL if ok is None else VERDE if ok else VERMELHO
        np[MATRIZ[i]] = cor
    np.write()


def atualizar_rgb():
    """LED RGB = estado geral."""
    estados = [resultados.get(a["nome"], (None,))[0] for a in alvos]
    if False in estados:
        rgb(60, 0, 0)          # vermelho: algum alvo em falha
    elif sock is None:
        rgb(50, 35, 0)         # amarelo: sem conexao com o servidor
    elif None in estados:
        rgb(0, 0, 50)          # azul: aguardando primeira rodada
    else:
        rgb(0, 50, 0)          # verde: tudo ok


def bip(ms=120):
    buzzer.duty_u16(20000)
    time.sleep_ms(ms)
    buzzer.duty_u16(0)


def atualizar_buzzer():
    """Alarme intermitente (200 ms a cada 1 s) enquanto nao for silenciado."""
    if alarme and time.time() >= silenciado_ate and time.ticks_ms() % 1000 < 200:
        buzzer.duty_u16(20000)
    else:
        buzzer.duty_u16(0)


def atualizar_oled():
    if oled is None:
        return
    oled.fill(0)
    oled.text("NetSonda " + config.SONDA_NOME, 0, 0)
    oled.text("srv:" + ("ok" if sock else "OFF") + " %ds" % intervalo, 0, 10)
    if alvos:
        a = alvos[selecionado % len(alvos)]
        ok, lat, det = resultados.get(a["nome"], (None, None, ""))
        oled.text("%d/%d %s" % (selecionado % len(alvos) + 1, len(alvos), a["nome"][:10]), 0, 24)
        oled.text((a["tipo"] + " " + a["host"])[:16], 0, 34)
        if ok is None:
            oled.text("aguardando...", 0, 46)
        elif ok:
            oled.text("OK %d ms" % lat if lat is not None else "OK", 0, 46)
        else:
            oled.text("FALHA", 0, 46)
        oled.text(str(det)[:16], 0, 56)
    oled.show()


_ultimo_joy = 0


def ler_joystick():
    global selecionado, _ultimo_joy, flag_botao_b
    agora = time.ticks_ms()
    if flag_botao_b:
        flag_botao_b = False
        selecionado += 1
        return
    if time.ticks_diff(agora, _ultimo_joy) < 300:
        return
    v = joy_y.read_u16()
    if v > 50000:
        selecionado -= 1
        _ultimo_joy = agora
    elif v < 15000:
        selecionado += 1
        _ultimo_joy = agora
    if alvos:
        selecionado %= len(alvos)


# --------------------------------------------------------------- testes
ERROS = {110: "timeout", 111: "conexao recusada", 104: "conexao resetada", 113: "host inalcancavel",
         103: "conexao abortada", -2: "nome nao resolvido", -3: "falha de DNS"}


def texto_erro(e):
    codigo = e.args[0] if e.args else 0
    return ERROS.get(codigo, "erro %s" % codigo)


def resolver(host, porta):
    return socket.getaddrinfo(host, porta)[0][-1]


def testar_tcp(a):
    endereco = resolver(a["host"], a["porta"])
    s = socket.socket()
    s.settimeout(TIMEOUT)
    try:
        t0 = time.ticks_ms()
        s.connect(endereco)              # 3-way handshake completo = porta aberta
        lat = time.ticks_diff(time.ticks_ms(), t0)
    finally:
        s.close()
    return True, lat, "porta %d aberta" % a["porta"]


def testar_dns(a):
    if a.get("consulta"):
        return consulta_dns_udp(a["host"], a.get("porta") or 53, a["consulta"])
    t0 = time.ticks_ms()
    info = socket.getaddrinfo(a["host"], 80)   # usa o DNS recebido via DHCP
    lat = time.ticks_diff(time.ticks_ms(), t0)
    end = info[0][-1]
    ip = end[0] if isinstance(end, tuple) else str(end)
    return True, lat, "-> %s" % ip


def consulta_dns_udp(servidor, porta, nome):
    """Monta uma consulta DNS tipo A e envia direto ao servidor escolhido (UDP)."""
    tid = time.ticks_ms() & 0xFFFF
    q = bytearray(struct.pack(">HHHHHH", tid, 0x0100, 1, 0, 0, 0))  # id, RD=1, 1 pergunta
    for parte in nome.split("."):
        q.append(len(parte))
        q += parte.encode()
    q += b"\x00\x00\x01\x00\x01"                                     # fim do nome, tipo A, classe IN
    endereco = resolver(servidor, porta)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(TIMEOUT)
    try:
        t0 = time.ticks_ms()
        s.sendto(q, endereco)
        resp = s.recv(512)
        lat = time.ticks_diff(time.ticks_ms(), t0)
    finally:
        s.close()
    if len(resp) < 12:
        return False, lat, "resposta curta"
    rid, flags, _, n_resp = struct.unpack(">HHHH", resp[:8])
    if rid != tid:
        return False, lat, "id diferente"
    if flags & 0x000F:
        return False, lat, "rcode %d" % (flags & 0x000F)              # 3 = NXDOMAIN, 2 = SERVFAIL
    if n_resp == 0:
        return False, lat, "sem respostas"
    return True, lat, "%s: %d resp" % (nome, n_resp)


def testar_http(a):
    porta = a.get("porta") or 80
    s = socket.socket()
    s.settimeout(TIMEOUT)
    try:
        endereco = resolver(a["host"], porta)
        t0 = time.ticks_ms()
        s.connect(endereco)
        pedido = "GET %s HTTP/1.0\r\nHost: %s\r\nUser-Agent: NetSonda\r\nConnection: close\r\n\r\n" % (
            a.get("caminho") or "/", a["host"])
        s.write(pedido.encode())
        linha = s.readline()                     # "HTTP/1.0 200 OK"
        lat = time.ticks_diff(time.ticks_ms(), t0)
    finally:
        s.close()
    partes = linha.split()
    if len(partes) < 2:
        return False, lat, "resposta invalida"
    codigo = int(partes[1])
    return codigo == a.get("esperado", 200), lat, "HTTP %d" % codigo


TESTES = {"tcp": testar_tcp, "dns": testar_dns, "http": testar_http}


def testar(a):
    try:
        return TESTES[a["tipo"]](a)
    except OSError as e:
        return False, None, texto_erro(e)
    except Exception as e:
        return False, None, str(e)[:40]


def rodada_de_testes():
    global alarme, testando
    buzzer.duty_u16(0)
    for i, a in enumerate(list(alvos)):
        testando = i
        mostrar_matriz()
        ok, lat, detalhe = testar(a)
        anterior = resultados.get(a["nome"], (None,))[0]
        resultados[a["nome"]] = (ok, lat, detalhe)
        print("%-10s %-4s %-5s %s ms  %s" % (a["nome"], a["tipo"], "OK" if ok else "FALHA", lat, detalhe))
        if anterior is True and not ok and time.time() >= silenciado_ate:
            alarme = True                         # transicao ok -> falha
            bip(300)
        enviar({"tipo": "medicao", "alvo": a["nome"], "ok": ok, "latencia_ms": lat, "detalhe": detalhe})
        ler_servidor()
    testando = -1
    if all(resultados.get(a["nome"], (False,))[0] for a in alvos):
        alarme = False                            # tudo voltou: desliga o alarme
    mostrar_matriz()
    gc.collect()


# --------------------------------------------- conexao com o servidor TCP
def conectar_wifi():
    if wlan.isconnected():
        return True
    print("conectando ao Wi-Fi", config.WIFI_SSID)
    wlan.connect(config.WIFI_SSID, config.WIFI_SENHA)
    for i in range(30):
        if wlan.isconnected():
            print("Wi-Fi ok, IP", wlan.ifconfig()[0])
            return True
        rgb(0, 0, 40 if i % 2 else 0)
        time.sleep_ms(500)
    print("Wi-Fi falhou")
    return False


def conectar_servidor():
    global sock, poller, buf
    s = socket.socket()
    s.settimeout(5)
    try:
        s.connect(resolver(config.SERVIDOR_HOST, config.SERVIDOR_PORTA))
        hello = {"tipo": "hello", "sonda": config.SONDA_NOME, "token": config.SONDA_TOKEN,
                 "versao": 1, "intervalo": intervalo, "alvos": alvos}
        s.write((json.dumps(hello) + "\n").encode())
        resp = json.loads(s.readline().decode())
        if resp.get("tipo") != "hello_ok":
            raise OSError("servidor recusou: %s" % resp.get("motivo"))
    except Exception as e:
        print("servidor indisponivel:", e)
        s.close()
        return False
    sock, buf = s, b""
    poller = select.poll()
    poller.register(sock, select.POLLIN)
    print("conectado ao servidor", config.SERVIDOR_HOST)
    return True


def desconectar(motivo):
    global sock
    if sock:
        print("conexao com servidor perdida:", motivo)
        try:
            sock.close()
        except OSError:
            pass
    sock = None


def enviar(msg):
    if sock is None:
        return False
    try:
        sock.write((json.dumps(msg) + "\n").encode())
        return True
    except OSError as e:
        desconectar("envio falhou (%s)" % texto_erro(e))
        return False


def ler_servidor():
    """Le comandos do servidor sem bloquear (select.poll com timeout 0)."""
    global buf
    if sock is None:
        return
    try:
        eventos = poller.poll(0)
        if not eventos:
            return
        if eventos[0][1] & (select.POLLHUP | select.POLLERR):
            desconectar("POLLHUP")
            return
        dados = sock.recv(512)
    except OSError as e:
        desconectar(texto_erro(e))
        return
    if not dados:
        desconectar("servidor fechou a conexao")
        return
    buf += dados
    while b"\n" in buf:
        linha, buf = buf.split(b"\n", 1)
        try:
            msg = json.loads(linha.decode())
        except ValueError:
            continue
        if msg.get("tipo") == "comando":
            executar_comando(msg)
        elif msg.get("tipo") == "erro":
            print("servidor:", msg.get("motivo"))


def executar_comando(m):
    """Comandos remotos (vindos do bot via API -> servidor -> esta conexao)."""
    global intervalo, proximo_teste, silenciado_ate, alarme, alvos
    acao, valor = m.get("acao"), m.get("valor")
    ok, texto = True, ""
    try:
        if acao == "intervalo":
            valor = int(valor)
            if not 5 <= valor <= 3600:
                raise ValueError("intervalo deve ficar entre 5 e 3600 s")
            intervalo = valor
            proximo_teste = time.ticks_ms()
            salvar_estado()
            texto = "intervalo agora e %d s" % valor
        elif acao == "testar":
            proximo_teste = time.ticks_ms()
            texto = "testando %d alvos agora" % len(alvos)
        elif acao == "alvo_add":
            a = dict(valor)
            if a.get("tipo") not in TESTES or not a.get("nome") or not a.get("host"):
                raise ValueError("alvo precisa de nome, tipo (tcp/dns/http) e host")
            if a["tipo"] == "tcp" and not a.get("porta"):
                raise ValueError("alvo tcp precisa de porta")
            novos = [x for x in alvos if x["nome"] != a["nome"]]
            if len(novos) >= 25:
                raise ValueError("matriz comporta no maximo 25 alvos")
            alvos = novos + [a]
            salvar_estado()
            enviar({"tipo": "alvos", "alvos": alvos})
            proximo_teste = time.ticks_ms()
            texto = "alvo %s adicionado (%d alvos)" % (a["nome"], len(alvos))
        elif acao == "alvo_del":
            novos = [x for x in alvos if x["nome"] != valor]
            if len(novos) == len(alvos):
                raise ValueError("alvo %s nao existe" % valor)
            alvos = novos
            resultados.pop(valor, None)
            salvar_estado()
            enviar({"tipo": "alvos", "alvos": alvos})
            mostrar_matriz()
            texto = "alvo %s removido (%d alvos)" % (valor, len(alvos))
        elif acao == "silenciar":
            minutos = int(valor or 30)
            silenciado_ate = time.time() + minutos * 60
            alarme = False
            texto = "buzzer mudo por %d min" % minutos
        else:
            ok, texto = False, "acao desconhecida: %s" % acao
    except Exception as e:
        ok, texto = False, str(e)
    print("comando", acao, "->", texto)
    enviar({"tipo": "ack", "id": m.get("id"), "ok": ok, "msg": texto})


# ---------------------------------------------------------- laco principal
def principal():
    global proxima_conexao, espera_reconexao, proximo_teste, proximo_hb, flag_botao_a, alarme
    carregar_estado()
    rgb(0, 0, 40)
    mostrar_matriz()
    proximo_teste = proximo_hb = proxima_ui = time.ticks_ms()

    while True:
        agora = time.ticks_ms()

        if not wlan.isconnected():
            desconectar("Wi-Fi caiu")
            conectar_wifi()

        # reconexao automatica com espera crescente (2, 4, 8 ... 60 s)
        if sock is None and wlan.isconnected() and time.ticks_diff(agora, proxima_conexao) >= 0:
            if conectar_servidor():
                espera_reconexao = 2
            else:
                proxima_conexao = time.ticks_add(agora, espera_reconexao * 1000)
                espera_reconexao = min(espera_reconexao * 2, 60)

        ler_servidor()

        if flag_botao_a:            # botao A silencia o alarme atual
            flag_botao_a = False
            alarme = False
            buzzer.duty_u16(0)
            print("alarme silenciado pelo botao A")

        if time.ticks_diff(agora, proximo_teste) >= 0:
            proximo_teste = time.ticks_add(agora, intervalo * 1000)
            rodada_de_testes()

        if sock and time.ticks_diff(agora, proximo_hb) >= 0:
            proximo_hb = time.ticks_add(agora, HEARTBEAT * 1000)
            enviar({"tipo": "heartbeat", "intervalo": intervalo, "mem_livre": gc.mem_free()})

        atualizar_buzzer()
        ler_joystick()
        if time.ticks_diff(agora, proxima_ui) >= 0:
            proxima_ui = time.ticks_add(agora, 500)
            atualizar_rgb()
            atualizar_oled()
        time.sleep_ms(30)


principal()
