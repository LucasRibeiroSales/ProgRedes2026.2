"""API REST (+ painel WebSocket e rota SOAP) do NetSonda, com aiohttp.

Rotas de leitura (GET) sao abertas na rede do laboratorio.
Rotas que alteram algo (POST) exigem o cabecalho X-API-Key.
"""
import asyncio
import hmac
import json
import logging
import time
import xml.etree.ElementTree as ET
from functools import partial
from pathlib import Path

from aiohttp import WSMsgType, web

log = logging.getLogger("api")
STATIC = Path(__file__).parent / "static"
dumps = partial(json.dumps, ensure_ascii=False)


def resposta(dados, status=200):
    return web.json_response(dados, status=status, dumps=dumps)


class Hub:
    """Clientes WebSocket do painel; recebem status e eventos em tempo real."""

    def __init__(self, db):
        self.db = db
        self.clientes = set()

    async def publicar(self, payload):
        for ws in list(self.clientes):
            try:
                await ws.send_str(dumps(payload))
            except Exception:
                self.clientes.discard(ws)

    async def publicar_status(self):
        if self.clientes:
            await self.publicar({"tipo": "status", "alvos": self.db.status()})


def criar_app(db, servidor, hub, api_key):
    rotas = web.RouteTableDef()

    def exigir_chave(request):
        recebida = request.headers.get("X-API-Key", "")
        if not api_key or not hmac.compare_digest(recebida, api_key):
            raise web.HTTPUnauthorized(text=dumps({"erro": "X-API-Key ausente ou invalida"}),
                                       content_type="application/json")

    def numero(request, nome, padrao, minimo, maximo, tipo=float):
        try:
            v = tipo(request.query.get(nome, padrao))
        except ValueError:
            raise web.HTTPBadRequest(text=dumps({"erro": f"{nome} deve ser numerico"}), content_type="application/json")
        if not (minimo <= v <= maximo):
            raise web.HTTPBadRequest(text=dumps({"erro": f"{nome} deve estar entre {minimo} e {maximo}"}),
                                     content_type="application/json")
        return v

    # ------------------------------------------------ rotas obrigatorias
    @rotas.get("/api/status")
    async def status(request):
        return resposta({"gerado_em": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "alvos": db.status()})

    @rotas.get("/api/incidentes")
    async def incidentes(request):
        limite = numero(request, "limite", 50, 1, 1000, int)
        abertos = {"1": True, "0": False}.get(request.query.get("abertos", ""))
        horas = numero(request, "horas", 0, 0, 24 * 365) or None
        dados = db.incidentes(limite=limite, alvo=request.query.get("alvo"), abertos=abertos, horas=horas)
        return resposta({"total": len(dados), "incidentes": dados})

    @rotas.get("/api/disponibilidade")
    async def disponibilidade(request):
        dias = numero(request, "dias", 7, 0.001, 365)
        return resposta({"dias": dias, "alvos": db.disponibilidade(dias)})

    # ------------------------------------------------------- rotas extras
    @rotas.get("/api/sondas")
    async def sondas(request):
        return resposta({"sondas": db.sondas(), "conectadas": servidor.sondas_conectadas()})

    @rotas.get("/api/eventos")
    async def eventos(request):
        if "desde" not in request.query:
            return resposta({"ultimo_id": db.ultimo_evento_id(), "eventos": []})
        desde = numero(request, "desde", 0, 0, 10**12, int)
        return resposta({"eventos": db.eventos(desde=desde)})

    @rotas.get("/api/latencias")
    async def latencias(request):
        horas = numero(request, "horas", 24, 0.1, 24 * 31)
        pontos = numero(request, "pontos", 200, 10, 2000, int)
        return resposta({"horas": horas, "series": db.latencias(horas, pontos)})

    @rotas.post("/api/comandos")
    async def comandos(request):
        """Comando remoto para uma placa (entregue pela conexao TCP)."""
        exigir_chave(request)
        try:
            corpo = await request.json()
        except json.JSONDecodeError:
            return resposta({"erro": "corpo deve ser JSON"}, 400)
        sonda = corpo.get("sonda")
        conectadas = servidor.sondas_conectadas()
        if not sonda:
            if len(conectadas) != 1:
                return resposta({"erro": "informe a sonda", "conectadas": conectadas}, 400)
            sonda = conectadas[0]
        acao = corpo.get("acao")
        espera = 60 if acao == "testar" else 15
        try:
            ack = await servidor.enviar_comando(sonda, acao, corpo.get("valor"), espera)
        except ValueError as e:
            return resposta({"erro": str(e)}, 400)
        except LookupError as e:
            return resposta({"erro": str(e), "conectadas": conectadas}, 404)
        except (asyncio.TimeoutError, ConnectionError):
            return resposta({"erro": f"sonda {sonda} nao respondeu ao comando"}, 504)
        return resposta({"sonda": sonda, "acao": acao, "resposta": ack})

    @rotas.post("/api/bot/log")
    async def log_bot(request):
        """O bot registra aqui todo comando recebido (autorizado ou nao)."""
        exigir_chave(request)
        c = await request.json()
        db.registrar_comando_bot(c.get("chat_id"), c.get("usuario"), c.get("comando"), c.get("autorizado"))
        return resposta({"ok": True}, 201)

    # ---------------------------------------------- painel + WebSocket
    @rotas.get("/")
    async def painel(request):
        return web.FileResponse(STATIC / "painel.html")

    @rotas.get("/ws")
    async def websocket(request):
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        hub.clientes.add(ws)
        await ws.send_str(dumps({"tipo": "status", "alvos": db.status()}))
        try:
            async for m in ws:
                if m.type == WSMsgType.ERROR:
                    break
        finally:
            hub.clientes.discard(ws)
        return ws

    # ------------------------------------------- SOAP equivalente a /api/status
    @rotas.post("/soap")
    async def soap(request):
        NS_SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
        NS = "urn:netsonda"
        try:
            env = ET.fromstring(await request.read())
            corpo = env.find(f"{{{NS_SOAP}}}Body")
            operacao = corpo[0].tag.split("}")[-1] if corpo is not None and len(corpo) else ""
        except ET.ParseError:
            operacao = ""
        ET.register_namespace("soap", NS_SOAP)
        envelope = ET.Element(f"{{{NS_SOAP}}}Envelope")
        body = ET.SubElement(envelope, f"{{{NS_SOAP}}}Body")
        if operacao != "GetStatus":
            fault = ET.SubElement(body, f"{{{NS_SOAP}}}Fault")
            ET.SubElement(fault, "faultcode").text = "soap:Client"
            ET.SubElement(fault, "faultstring").text = "Operacao suportada: GetStatus"
            status_http = 500
        else:
            resp = ET.SubElement(body, f"{{{NS}}}GetStatusResponse")
            for a in db.status():
                el = ET.SubElement(resp, f"{{{NS}}}alvo")
                for campo in ("sonda", "nome", "tipo", "host", "porta", "estado", "latencia_ms", "ultima_medicao", "fora_desde"):
                    ET.SubElement(el, f"{{{NS}}}{campo}").text = "" if a[campo] is None else str(a[campo])
            status_http = 200
        xml = ET.tostring(envelope, encoding="utf-8", xml_declaration=True)
        return web.Response(body=xml, status=status_http, content_type="text/xml", charset="utf-8")

    app = web.Application()
    app.add_routes(rotas)
    return app
