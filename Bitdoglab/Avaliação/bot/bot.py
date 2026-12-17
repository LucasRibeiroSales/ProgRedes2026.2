"""Bot do Telegram do NetSonda.

- Usa LONG POLLING (getUpdates com timeout): o bot so faz conexoes de SAIDA
  para api.telegram.org. Por isso funciona dentro da rede do campus, atras de
  NAT, sem IP publico e sem regra de firewall de entrada.
- E apenas mais um cliente da API REST do servidor: nao fala com a placa nem
  com o banco diretamente.
- Somente os chat_id em TELEGRAM_USUARIOS podem usar. Os demais sao
  ignorados e registrados. Todo comando e gravado no banco (via API).

Executar a partir da raiz do repositorio:
    python -m bot.bot
"""
import json
import logging
import threading
import time
from pathlib import Path

import requests

from comum.env import RAIZ, env

TOKEN = env("TELEGRAM_TOKEN", obrigatorio=True)
_ids = env("TELEGRAM_USUARIOS") or env("TELEGRAM_CHAT_ID", "")
AUTORIZADOS = {int(x) for x in _ids.replace(";", ",").split(",") if x.strip()}
API = env("NETSONDA_API_URL", "http://127.0.0.1:8000").rstrip("/")
API_KEY = env("API_KEY", "")
INTERVALO_ALERTAS = int(env("BOT_INTERVALO_ALERTAS", "5"))
ARQ_ESTADO = Path(env("BOT_ESTADO", str(RAIZ / "dados" / "bot_estado.json")))

TG = f"https://api.telegram.org/bot{TOKEN}"
log = logging.getLogger("bot")

AJUDA = """NetSonda 🛰️ comandos:
/status – estado atual de cada alvo
/historico [alvo|tipo] – últimas quedas (ex.: /historico dns)
/disponibilidade [dias] – % de tempo no ar (padrão 7)
/sondas – sondas e último contato

Comandos remotos (entregues à placa):
/alvo add <nome> <destino> [@sonda]
   destino: 10.28.0.10:80 (tcp) · http://10.28.0.10:8080/ · dns://10.28.0.2/ifrn.edu.br · dns://ifrn.edu.br
/alvo del <nome> [@sonda]
/intervalo <segundos> [@sonda]
/testar [sonda]
/silenciar <minutos> [@sonda] – silencia o buzzer da placa"""


# ------------------------------------------------------------ Telegram
def tg(metodo, timeout=40, **params):
    r = requests.post(f"{TG}/{metodo}", json=params, timeout=timeout)
    dados = r.json()
    if not dados.get("ok"):
        raise RuntimeError(f"Telegram {metodo}: {dados.get('description')}")
    return dados["result"]


def enviar(chat_id, texto):
    try:
        tg("sendMessage", chat_id=chat_id, text=texto[:4000], disable_web_page_preview=True)
    except Exception as e:
        log.error("falha ao enviar para %s: %s", chat_id, e)


# ------------------------------------------------------------ API REST
def api_get(caminho, **params):
    r = requests.get(API + caminho, params=params, timeout=10)
    r.raise_for_status()
    return r.json()


def api_post(caminho, dados, timeout=20):
    r = requests.post(API + caminho, json=dados, headers={"X-API-Key": API_KEY}, timeout=timeout)
    try:
        corpo = r.json()
    except ValueError:
        corpo = {"erro": r.text}
    return r.status_code, corpo


# -------------------------------------------------- alertas automaticos
def carregar_ultimo_evento():
    try:
        return json.loads(ARQ_ESTADO.read_text())["ultimo_evento"]
    except (FileNotFoundError, KeyError, ValueError):
        return None


def salvar_ultimo_evento(eid):
    ARQ_ESTADO.parent.mkdir(parents=True, exist_ok=True)
    ARQ_ESTADO.write_text(json.dumps({"ultimo_evento": eid}))


def laco_alertas():
    """Thread: consulta /api/eventos e avisa todos os autorizados, sem ninguem pedir."""
    ultimo = carregar_ultimo_evento()
    falhas_api = 0
    while True:
        try:
            if ultimo is None:  # primeira execucao: nao reenvia eventos antigos
                ultimo = api_get("/api/eventos")["ultimo_id"]
                salvar_ultimo_evento(ultimo)
            for ev in api_get("/api/eventos", desde=ultimo)["eventos"]:
                for chat in AUTORIZADOS:
                    enviar(chat, ev["mensagem"])
                ultimo = ev["id"]
                salvar_ultimo_evento(ultimo)
            if falhas_api >= 3:
                for chat in AUTORIZADOS:
                    enviar(chat, "✅ bot voltou a falar com o servidor central")
            falhas_api = 0
        except requests.RequestException as e:
            falhas_api += 1
            log.warning("API indisponivel (%s): %s", falhas_api, e)
            if falhas_api == 3:
                for chat in AUTORIZADOS:
                    enviar(chat, f"⚠️ bot não consegue falar com o servidor central ({API})")
        time.sleep(INTERVALO_ALERTAS)


# ---------------------------------------------------------- formatacao
ICONE = {"ok": "🟢", "falha": "🔴", "desconhecido": "⚪"}


def hhmm(iso):
    return iso[11:16] if iso else "—"


def dur(s):
    s = int(s or 0)
    return f"{s} s" if s < 60 else f"{s // 60} min" if s < 3600 else f"{s // 3600} h {(s % 3600) // 60:02d} min"


def cmd_status(args):
    alvos = api_get("/api/status")["alvos"]
    if not alvos:
        return "Nenhum alvo cadastrado. A placa já se conectou?"
    linhas, sonda_atual = [], None
    for a in alvos:
        if a["sonda"] != sonda_atual:
            sonda_atual = a["sonda"]
            linhas.append(f"\n📡 sonda {sonda_atual}" + ("" if a["sonda_online"] else " (SEM CONTATO)"))
        estado = a["estado"] if a["sonda_online"] else "desconhecido"
        destino = f"{a['host']}:{a['porta']}" if a["porta"] else a["host"]
        extra = f"{a['latencia_ms']:.0f} ms" if estado == "ok" and a["latencia_ms"] is not None else (a["detalhe"] or "")
        if a["fora_desde"]:
            extra += f" · fora desde {hhmm(a['fora_desde'])}"
        linhas.append(f"{ICONE[estado]} {a['nome']} ({a['tipo']} {destino}) {extra}")
    return "Status NetSonda" + "\n".join(linhas)


def cmd_historico(args):
    params = {"limite": 10}
    if args:
        params["alvo"] = args[0]
    incs = api_get("/api/incidentes", **params)["incidentes"]
    if not incs:
        return "Nenhuma queda registrada" + (f" para {args[0]}" if args else "") + " 🎉"
    linhas = ["Últimas quedas:"]
    for i in incs:
        fim = "EM ABERTO" if i["aberto"] else hhmm(i["fim"])
        linhas.append(f"{'🔴' if i['aberto'] else '✔️'} {i['inicio'][:10]} {hhmm(i['inicio'])}→{fim} "
                      f"{i['alvo']} ({i['tipo']} {i['destino']}) {dur(i['duracao_s'])} · {i['sonda']}")
    return "\n".join(linhas)


def cmd_disponibilidade(args):
    dias = args[0] if args else "7"
    r = api_get("/api/disponibilidade", dias=dias)
    linhas = [f"Disponibilidade – últimos {dias} dia(s):"]
    for a in r["alvos"]:
        pct = f"{a['disponibilidade_pct']:.2f}%" if a["disponibilidade_pct"] is not None else "—"
        linhas.append(f"• {a['alvo']} ({a['sonda']}): {pct}  quedas={a['quedas']}  fora={dur(a['tempo_fora_s'])}")
    return "\n".join(linhas)


def cmd_sondas(args):
    r = api_get("/api/sondas")
    if not r["sondas"]:
        return "Nenhuma sonda cadastrada."
    linhas = ["Sondas:"]
    for s in r["sondas"]:
        estado = "🟢 conectada" if s["nome"] in r["conectadas"] else "🔴 desconectada"
        contato = f"há {dur(s['segundos_sem_contato'])}" if s["segundos_sem_contato"] is not None else "nunca"
        linhas.append(f"{estado} {s['nome']} · {s['alvos']} alvos · intervalo {s['intervalo_s']} s · "
                      f"último contato {contato} · {s['endereco'] or ''}")
    return "\n".join(linhas)


# ------------------------------------------------- comandos remotos (extra)
def separar_sonda(args):
    """Tira o '@sonda' opcional da lista de argumentos."""
    sonda = None
    resto = []
    for a in args:
        if a.startswith("@"):
            sonda = a[1:]
        else:
            resto.append(a)
    return sonda, resto


def interpretar_destino(nome, destino):
    """'10.28.0.10:80' -> tcp; 'http://h:p/c' -> http; 'dns://srv/nome' ou 'dns://nome' -> dns."""
    if destino.startswith(("http://", "https://")):
        resto = destino.split("://", 1)[1]
        hostporta, _, caminho = resto.partition("/")
        host, _, porta = hostporta.partition(":")
        return {"nome": nome, "tipo": "http", "host": host, "porta": int(porta or 80), "caminho": "/" + caminho}
    if destino.startswith("dns://"):
        resto = destino[6:].strip("/")
        if "/" in resto:  # servidor DNS especifico + nome consultado
            servidor, consulta = resto.split("/", 1)
            host, _, porta = servidor.partition(":")
            return {"nome": nome, "tipo": "dns", "host": host, "porta": int(porta or 53), "consulta": consulta}
        return {"nome": nome, "tipo": "dns", "host": resto, "porta": None}
    host, sep, porta = destino.rpartition(":")
    if not sep or not porta.isdigit():
        raise ValueError("destino TCP deve ser host:porta")
    return {"nome": nome, "tipo": "tcp", "host": host, "porta": int(porta)}


def comando_remoto(acao, valor, sonda):
    codigo, r = api_post("/api/comandos", {"sonda": sonda, "acao": acao, "valor": valor}, timeout=70)
    if codigo != 200:
        extra = f" (conectadas: {', '.join(r['conectadas'])})" if r.get("conectadas") else ""
        return f"❌ {r.get('erro', codigo)}{extra}"
    ack = r["resposta"]
    return f"{'✅' if ack.get('ok') else '❌'} {r['sonda']}: {ack.get('msg', '')}"


def cmd_alvo(args):
    sonda, args = separar_sonda(args)
    if len(args) >= 3 and args[0] == "add":
        try:
            alvo = interpretar_destino(args[1], args[2])
        except ValueError as e:
            return f"❌ {e}\n\n{AJUDA}"
        return comando_remoto("alvo_add", alvo, sonda)
    if len(args) == 2 and args[0] == "del":
        return comando_remoto("alvo_del", args[1], sonda)
    return "Uso: /alvo add <nome> <destino> [@sonda]  ou  /alvo del <nome> [@sonda]"


def cmd_intervalo(args):
    sonda, args = separar_sonda(args)
    if not args or not args[0].isdigit() or not 5 <= int(args[0]) <= 3600:
        return "Uso: /intervalo <segundos entre 5 e 3600> [@sonda]"
    return comando_remoto("intervalo", int(args[0]), sonda)


def cmd_testar(args):
    sonda, args = separar_sonda(args)
    return comando_remoto("testar", None, sonda or (args[0] if args else None))


def cmd_silenciar(args):
    sonda, args = separar_sonda(args)
    minutos = int(args[0]) if args and args[0].isdigit() else 30
    return comando_remoto("silenciar", minutos, sonda)


COMANDOS = {
    "/start": lambda a: AJUDA, "/ajuda": lambda a: AJUDA, "/help": lambda a: AJUDA,
    "/status": cmd_status, "/historico": cmd_historico, "/disponibilidade": cmd_disponibilidade,
    "/sondas": cmd_sondas, "/alvo": cmd_alvo, "/intervalo": cmd_intervalo, "/testar": cmd_testar,
    "/silenciar": cmd_silenciar,
}


def tratar_mensagem(msg):
    chat_id = msg["chat"]["id"]
    texto = (msg.get("text") or "").strip()
    usuario = msg.get("from", {}).get("username") or msg.get("from", {}).get("first_name", "?")
    autorizado = chat_id in AUTORIZADOS

    # auditoria: todo comando vai para o banco (autorizado ou nao)
    try:
        api_post("/api/bot/log", {"chat_id": chat_id, "usuario": usuario, "comando": texto, "autorizado": autorizado})
    except requests.RequestException as e:
        log.warning("nao consegui registrar comando: %s", e)

    if not autorizado:
        log.warning("mensagem IGNORADA de chat_id=%s (%s): %r", chat_id, usuario, texto)
        return
    if not texto.startswith("/"):
        enviar(chat_id, AJUDA)
        return

    partes = texto.split()
    nome = partes[0].split("@")[0].lower()  # /status@meubot -> /status
    funcao = COMANDOS.get(nome)
    if not funcao:
        enviar(chat_id, "Comando desconhecido.\n\n" + AJUDA)
        return
    try:
        enviar(chat_id, funcao(partes[1:]))
    except requests.RequestException as e:
        enviar(chat_id, f"⚠️ servidor central indisponível: {e.__class__.__name__}")
    except Exception as e:  # nao deixa um comando com erro derrubar o bot
        log.exception("erro no comando %s", texto)
        enviar(chat_id, f"⚠️ erro: {e}")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    if not AUTORIZADOS:
        raise SystemExit("Defina TELEGRAM_USUARIOS (chat_ids autorizados separados por virgula)")
    eu = tg("getMe")
    log.info("bot @%s iniciado; autorizados=%s; API=%s", eu["username"], sorted(AUTORIZADOS), API)
    tg("setMyCommands", commands=[
        {"command": c.strip("/"), "description": d} for c, d in [
            ("/status", "estado atual dos alvos"), ("/historico", "últimas quedas"),
            ("/disponibilidade", "% de tempo no ar"), ("/sondas", "sondas conectadas"),
            ("/testar", "testar agora"), ("/ajuda", "lista de comandos")]])

    threading.Thread(target=laco_alertas, daemon=True, name="alertas").start()

    offset = None
    while True:
        # LONG POLLING: o bot abre uma conexao de SAIDA e o Telegram a segura
        # por ate 30 s, respondendo assim que chega mensagem nova.
        try:
            r = requests.post(f"{TG}/getUpdates", timeout=40,
                              json={"offset": offset, "timeout": 30, "allowed_updates": ["message"]})
            updates = r.json()["result"]
        except Exception as e:
            log.warning("getUpdates falhou: %s", e)
            time.sleep(5)
            continue
        for up in updates:
            offset = up["update_id"] + 1
            if "message" in up:
                tratar_mensagem(up["message"])


if __name__ == "__main__":
    main()
