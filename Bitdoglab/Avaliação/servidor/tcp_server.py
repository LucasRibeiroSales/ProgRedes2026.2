"""Servidor TCP concorrente que recebe as placas (asyncio).

Concorrencia: asyncio.start_server cria uma corrotina `tratar()` para cada
conexao. Todas rodam no mesmo event loop (uma thread): enquanto uma espera
dados da rede (`await reader.readline()`), o loop atende as outras. Por isso
duas placas enviando ao mesmo tempo nao travam o servidor, e as gravacoes no
SQLite acontecem uma por vez (ver BancoDados.trava).

Protocolo: uma mensagem JSON por linha (terminada em \\n). Ver README.
"""
import asyncio
import json
import logging
import time

from .db import duracao_txt, hora, rotulo_alvo

log = logging.getLogger("tcp")

TAM_MAX_LINHA = 16 * 1024
ACOES_VALIDAS = {"intervalo", "testar", "alvo_add", "alvo_del", "silenciar"}


class Conexao:
    """Uma placa conectada."""

    def __init__(self, sonda, reader, writer, endereco):
        self.sonda_id = sonda["id"]
        self.nome = sonda["nome"]
        self.reader = reader
        self.writer = writer
        self.endereco = endereco
        self.pendentes = {}  # id do comando -> Future esperando o ack
        self._trava_envio = asyncio.Lock()

    async def enviar(self, msg):
        dados = (json.dumps(msg, ensure_ascii=False) + "\n").encode()
        async with self._trava_envio:
            self.writer.write(dados)
            await self.writer.drain()

    def fechar(self, motivo=""):
        log.info("fechando conexao de %s (%s)", self.nome, motivo)
        self.writer.close()


class ServidorTCP:
    def __init__(self, db, hub, timeout_s=120):
        self.db = db
        self.hub = hub
        self.timeout_s = timeout_s
        self.conexoes = {}  # sonda_id -> Conexao
        self._seq = 0

    async def iniciar(self, host, porta):
        self.servidor = await asyncio.start_server(self.tratar, host, porta, limit=TAM_MAX_LINHA)
        log.info("servidor TCP ouvindo em %s:%s", host, porta)

    # ------------------------------------------------------------------
    async def tratar(self, reader, writer):
        """Corrotina executada para CADA conexao (uma por placa/simulador)."""
        peer = writer.get_extra_info("peername")
        endereco = f"{peer[0]}:{peer[1]}" if peer else "?"
        con = None
        log.info("nova conexao de %s", endereco)
        try:
            # 1) primeira mensagem obrigatoriamente 'hello' com token
            msg = self._decodificar(await asyncio.wait_for(reader.readline(), 15))
            if not msg or msg.get("tipo") != "hello":
                await self._erro(writer, "a primeira mensagem deve ser hello")
                return
            sonda = self.db.autenticar(str(msg.get("sonda", "")), str(msg.get("token", "")))
            if not sonda:
                log.warning("token invalido de %s (sonda=%r)", endereco, msg.get("sonda"))
                await self._erro(writer, "sonda ou token invalido")
                return

            # 2) se a mesma sonda ja tinha conexao (ex.: placa reiniciou), derruba a antiga
            antiga = self.conexoes.get(sonda["id"])
            if antiga:
                antiga.fechar("substituida por nova conexao")
            con = Conexao(sonda, reader, writer, endereco)
            self.conexoes[sonda["id"]] = con

            estava_sem_contato = self.db.sonda_conectou(sonda["id"], endereco, msg.get("intervalo"))
            self.db.sincronizar_alvos(sonda["id"], msg.get("alvos") or [])
            await con.enviar({"tipo": "hello_ok", "sonda": con.nome, "servidor_ts": round(time.time())})
            log.info("sonda %s autenticada (%s)", con.nome, endereco)
            if estava_sem_contato:
                await self._evento("sonda_retorno", f"🟢 sonda {con.nome} voltou a responder ({endereco})")
            await self.hub.publicar_status()

            # 3) laco principal: uma linha JSON por mensagem
            while True:
                linha = await asyncio.wait_for(reader.readline(), self.timeout_s)
                if not linha:
                    break  # placa fechou a conexao
                msg = self._decodificar(linha)
                if msg is None:
                    await con.enviar({"tipo": "erro", "motivo": "json invalido"})
                    continue
                await self._processar(con, msg)

        except asyncio.TimeoutError:
            log.warning("sem dados de %s por muito tempo", con.nome if con else endereco)
        except (ConnectionError, asyncio.IncompleteReadError) as e:
            log.info("conexao perdida com %s: %s", con.nome if con else endereco, e)
        except ValueError as e:  # linha maior que TAM_MAX_LINHA
            log.warning("mensagem invalida de %s: %s", endereco, e)
        finally:
            if con and self.conexoes.get(con.sonda_id) is con:
                del self.conexoes[con.sonda_id]
                for fut in con.pendentes.values():
                    if not fut.done():
                        fut.set_exception(ConnectionError("sonda desconectou"))
            writer.close()
            log.info("conexao encerrada: %s", con.nome if con else endereco)

    # ------------------------------------------------------------------
    async def _processar(self, con, msg):
        tipo = msg.get("tipo")
        self.db.sonda_contato(con.sonda_id, msg.get("intervalo") if tipo == "heartbeat" else None)

        if tipo == "medicao":
            nome = str(msg.get("alvo", ""))
            ok = bool(msg.get("ok"))
            lat = msg.get("latencia_ms")
            lat = round(float(lat), 1) if isinstance(lat, (int, float)) else None
            detalhe = str(msg.get("detalhe", ""))[:200]
            alvo, evento, inc = self.db.registrar_medicao(con.sonda_id, nome, ok, lat, detalhe)
            if alvo is None:
                await con.enviar({"tipo": "erro", "motivo": f"alvo desconhecido: {nome}; envie a lista 'alvos'"})
                return
            if evento == "queda":
                await self._evento(
                    "queda",
                    f"🔴 {rotulo_alvo(alvo)} fora do ar desde {hora(inc['inicio'])} (sonda {con.nome}) — {detalhe}",
                )
            elif evento == "retorno":
                await self._evento(
                    "retorno",
                    f"🟢 {rotulo_alvo(alvo)} voltou às {hora(inc['fim'])}, "
                    f"{duracao_txt(inc['duracao_s'])} fora (sonda {con.nome})",
                )
            await self.hub.publicar_status()

        elif tipo == "heartbeat":
            pass  # contato ja atualizado acima

        elif tipo == "alvos":
            self.db.sincronizar_alvos(con.sonda_id, msg.get("alvos") or [])
            await self.hub.publicar_status()

        elif tipo == "ack":
            fut = con.pendentes.get(msg.get("id"))
            if fut and not fut.done():
                fut.set_result(msg)

        else:
            await con.enviar({"tipo": "erro", "motivo": f"tipo desconhecido: {tipo}"})

    async def _evento(self, tipo, mensagem):
        ev = self.db.evento(tipo, mensagem)
        log.info("EVENTO %s", mensagem)
        await self.hub.publicar({"tipo": "evento", "evento": ev})

    async def vigiar_sondas(self, intervalo=10):
        """Tarefa periodica: avisa quando uma sonda fica sem contato."""
        while True:
            await asyncio.sleep(intervalo)
            for s in self.db.marcar_sondas_sem_contato(self.timeout_s):
                minutos = max(1, round((time.time() - s["ultimo_contato"]) / 60))
                await self._evento("sonda_offline", f"⚠️ sonda {s['nome']} sem contato há {minutos} min")
                await self.hub.publicar_status()

    # ------------------------------------------------------------------
    async def enviar_comando(self, nome_sonda, acao, valor=None, espera=None):
        """Envia um comando a uma placa conectada e espera o 'ack'."""
        if acao not in ACOES_VALIDAS:
            raise ValueError(f"acao invalida: {acao}")
        con = next((c for c in self.conexoes.values() if c.nome == nome_sonda), None)
        if con is None:
            raise LookupError(f"sonda {nome_sonda} nao esta conectada")
        self._seq += 1
        cid = self._seq
        fut = asyncio.get_running_loop().create_future()
        con.pendentes[cid] = fut
        try:
            await con.enviar({"tipo": "comando", "id": cid, "acao": acao, "valor": valor})
            return await asyncio.wait_for(fut, espera or 15)
        finally:
            con.pendentes.pop(cid, None)

    def sondas_conectadas(self):
        return sorted(c.nome for c in self.conexoes.values())

    # ------------------------------------------------------------------
    @staticmethod
    def _decodificar(linha):
        try:
            msg = json.loads(linha.decode("utf-8"))
            return msg if isinstance(msg, dict) else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None

    @staticmethod
    async def _erro(writer, motivo):
        writer.write((json.dumps({"tipo": "erro", "motivo": motivo}) + "\n").encode())
        try:
            await writer.drain()
        except ConnectionError:
            pass
