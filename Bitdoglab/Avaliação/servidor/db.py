"""Camada de banco de dados (SQLite) do NetSonda.

Tabelas exigidas: sondas, alvos, medicoes, incidentes.
Tabelas auxiliares: eventos (fila de alertas lida pelo bot e pelo painel)
e comandos_bot (auditoria de todo comando recebido pelo bot).

Todas as escritas passam por self.trava (threading.Lock) e por uma transacao
(`with self.con:`), entao duas mensagens chegando "ao mesmo tempo" sao
gravadas uma depois da outra, sem misturar dados.
"""
import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS sondas (
    id             INTEGER PRIMARY KEY,
    nome           TEXT UNIQUE NOT NULL,
    token_hash     TEXT NOT NULL,          -- sha256 do token, nunca o token puro
    criada_em      REAL NOT NULL,
    ultimo_contato REAL,                   -- epoch da ultima mensagem recebida
    online         INTEGER NOT NULL DEFAULT 0,
    endereco       TEXT,                   -- ip:porta de origem da conexao
    intervalo_s    INTEGER
);

CREATE TABLE IF NOT EXISTS alvos (
    id              INTEGER PRIMARY KEY,
    sonda_id        INTEGER NOT NULL REFERENCES sondas(id),
    nome            TEXT NOT NULL,
    tipo            TEXT NOT NULL CHECK (tipo IN ('tcp', 'dns', 'http')),
    host            TEXT NOT NULL,
    porta           INTEGER,
    extra           TEXT,                  -- dns: nome consultado; http: caminho
    ativo           INTEGER NOT NULL DEFAULT 1,
    criado_em       REAL NOT NULL,
    estado          TEXT NOT NULL DEFAULT 'desconhecido',  -- ok | falha | desconhecido
    ultima_latencia REAL,
    ultima_medicao  REAL,
    ultimo_detalhe  TEXT,
    UNIQUE (sonda_id, nome)
);

CREATE TABLE IF NOT EXISTS medicoes (
    id          INTEGER PRIMARY KEY,
    alvo_id     INTEGER NOT NULL REFERENCES alvos(id),
    ts          REAL NOT NULL,             -- horario do servidor (epoch)
    ok          INTEGER NOT NULL,
    latencia_ms REAL,
    detalhe     TEXT
);
CREATE INDEX IF NOT EXISTS idx_medicoes_alvo_ts ON medicoes (alvo_id, ts);

CREATE TABLE IF NOT EXISTS incidentes (
    id        INTEGER PRIMARY KEY,
    alvo_id   INTEGER NOT NULL REFERENCES alvos(id),
    inicio    REAL NOT NULL,
    fim       REAL,                        -- NULL = incidente ainda aberto
    duracao_s REAL,
    detalhe   TEXT
);
CREATE INDEX IF NOT EXISTS idx_incidentes_alvo ON incidentes (alvo_id, fim);

CREATE TABLE IF NOT EXISTS eventos (
    id       INTEGER PRIMARY KEY,
    ts       REAL NOT NULL,
    tipo     TEXT NOT NULL,
    mensagem TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS comandos_bot (
    id         INTEGER PRIMARY KEY,
    ts         REAL NOT NULL,
    chat_id    TEXT,
    usuario    TEXT,
    comando    TEXT,
    autorizado INTEGER NOT NULL
);
"""


def iso(ts):
    """epoch -> texto ISO no fuso local (ou None)."""
    if ts is None:
        return None
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def hora(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def duracao_txt(segundos):
    s = int(round(segundos or 0))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    return f"{s // 3600} h {(s % 3600) // 60:02d} min"


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def rotulo_alvo(a):
    destino = f"{a['host']}:{a['porta']}" if a["porta"] else a["host"]
    return f"{a['tipo'].upper()} {a['nome']} ({destino})"


class BancoDados:
    def __init__(self, caminho):
        Path(caminho).parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(caminho, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys = ON")
        self.con.executescript(SCHEMA)
        self.trava = threading.Lock()

    # ------------------------------------------------------------ sondas
    def cadastrar_sonda(self, nome):
        """Cria (ou regenera) o token de uma sonda. Retorna o token puro."""
        token = secrets.token_urlsafe(24)
        with self.trava, self.con:
            self.con.execute(
                """INSERT INTO sondas (nome, token_hash, criada_em) VALUES (?, ?, ?)
                   ON CONFLICT(nome) DO UPDATE SET token_hash = excluded.token_hash""",
                (nome, hash_token(token), time.time()),
            )
        return token

    def remover_sonda(self, nome):
        with self.trava, self.con:
            return self.con.execute(
                "UPDATE sondas SET token_hash = '!revogado' WHERE nome = ?", (nome,)
            ).rowcount

    def autenticar(self, nome, token):
        linha = self.con.execute("SELECT * FROM sondas WHERE nome = ?", (nome,)).fetchone()
        if linha and hmac.compare_digest(linha["token_hash"], hash_token(token)):
            return dict(linha)
        return None

    def sonda_conectou(self, sonda_id, endereco, intervalo):
        """Marca a sonda como online. Retorna True se ela estava sem contato."""
        agora = time.time()
        with self.trava, self.con:
            antes = self.con.execute(
                "SELECT online, ultimo_contato FROM sondas WHERE id = ?", (sonda_id,)
            ).fetchone()
            self.con.execute(
                """UPDATE sondas SET online = 1, ultimo_contato = ?, endereco = ?,
                   intervalo_s = COALESCE(?, intervalo_s) WHERE id = ?""",
                (agora, endereco, intervalo, sonda_id),
            )
        return bool(antes and antes["online"] == 0 and antes["ultimo_contato"] is not None)

    def sonda_contato(self, sonda_id, intervalo=None):
        with self.trava, self.con:
            self.con.execute(
                "UPDATE sondas SET ultimo_contato = ?, online = 1, "
                "intervalo_s = COALESCE(?, intervalo_s) WHERE id = ?",
                (time.time(), intervalo, sonda_id),
            )

    def marcar_sondas_sem_contato(self, timeout_s):
        """Sondas online que nao falam ha timeout_s viram offline. Retorna as afetadas."""
        limite = time.time() - timeout_s
        with self.trava, self.con:
            linhas = self.con.execute(
                "SELECT * FROM sondas WHERE online = 1 AND ultimo_contato < ?", (limite,)
            ).fetchall()
            for s in linhas:
                self.con.execute("UPDATE sondas SET online = 0 WHERE id = ?", (s["id"],))
        return [dict(s) for s in linhas]

    def sondas(self):
        agora = time.time()
        res = []
        for s in self.con.execute(
            """SELECT s.*, (SELECT COUNT(*) FROM alvos a WHERE a.sonda_id = s.id AND a.ativo = 1) AS n_alvos
               FROM sondas s WHERE s.token_hash != '!revogado' ORDER BY s.nome"""
        ):
            res.append({
                "nome": s["nome"],
                "online": bool(s["online"]),
                "endereco": s["endereco"],
                "intervalo_s": s["intervalo_s"],
                "alvos": s["n_alvos"],
                "ultimo_contato": iso(s["ultimo_contato"]),
                "segundos_sem_contato": round(agora - s["ultimo_contato"]) if s["ultimo_contato"] else None,
            })
        return res

    # ------------------------------------------------------------- alvos
    def sincronizar_alvos(self, sonda_id, lista):
        """Grava a lista de alvos que a placa informou. Alvos que sumiram ficam inativos."""
        agora = time.time()
        nomes = []
        with self.trava, self.con:
            for a in lista:
                tipo = str(a.get("tipo", "")).lower()
                nome = str(a.get("nome", "")).strip()[:40]
                if not nome or tipo not in ("tcp", "dns", "http"):
                    continue
                extra = a.get("consulta") if tipo == "dns" else a.get("caminho")
                nomes.append(nome)
                self.con.execute(
                    """INSERT INTO alvos (sonda_id, nome, tipo, host, porta, extra, ativo, criado_em)
                       VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                       ON CONFLICT(sonda_id, nome) DO UPDATE SET
                         tipo = excluded.tipo, host = excluded.host, porta = excluded.porta,
                         extra = excluded.extra, ativo = 1""",
                    (sonda_id, nome, tipo, str(a.get("host", ""))[:120], a.get("porta"), extra, agora),
                )
            # alvos removidos da placa: desativa e fecha incidente aberto
            marcadores = ",".join("?" * len(nomes)) or "''"
            removidos = self.con.execute(
                f"SELECT id FROM alvos WHERE sonda_id = ? AND ativo = 1 AND nome NOT IN ({marcadores})",
                (sonda_id, *nomes),
            ).fetchall()
            for r in removidos:
                self.con.execute("UPDATE alvos SET ativo = 0, estado = 'desconhecido' WHERE id = ?", (r["id"],))
                self.con.execute(
                    "UPDATE incidentes SET fim = ?, duracao_s = ? - inicio, detalhe = COALESCE(detalhe,'') || ' [alvo removido]' "
                    "WHERE alvo_id = ? AND fim IS NULL",
                    (agora, agora, r["id"]),
                )

    # ---------------------------------------------------------- medicoes
    def registrar_medicao(self, sonda_id, nome_alvo, ok, latencia_ms, detalhe, ts=None):
        """Grava a medicao e abre/fecha incidente.

        Retorna (alvo, evento, incidente):
          evento = 'queda'   -> incidente ABERTO aqui (falha sem incidente aberto)
          evento = 'retorno' -> incidente FECHADO aqui (ok com incidente aberto)
          evento = None      -> nada mudou
        """
        ts = ts or time.time()
        with self.trava, self.con:
            alvo = self.con.execute(
                "SELECT * FROM alvos WHERE sonda_id = ? AND nome = ? AND ativo = 1", (sonda_id, nome_alvo)
            ).fetchone()
            if alvo is None:
                return None, None, None
            self.con.execute(
                "INSERT INTO medicoes (alvo_id, ts, ok, latencia_ms, detalhe) VALUES (?, ?, ?, ?, ?)",
                (alvo["id"], ts, int(ok), latencia_ms, detalhe),
            )
            self.con.execute(
                "UPDATE alvos SET estado = ?, ultima_latencia = ?, ultima_medicao = ?, ultimo_detalhe = ? WHERE id = ?",
                ("ok" if ok else "falha", latencia_ms, ts, detalhe, alvo["id"]),
            )
            aberto = self.con.execute(
                "SELECT * FROM incidentes WHERE alvo_id = ? AND fim IS NULL", (alvo["id"],)
            ).fetchone()

            if not ok and aberto is None:
                # >>> ABERTURA DE INCIDENTE <<<
                cur = self.con.execute(
                    "INSERT INTO incidentes (alvo_id, inicio, detalhe) VALUES (?, ?, ?)",
                    (alvo["id"], ts, detalhe),
                )
                return dict(alvo), "queda", {"id": cur.lastrowid, "inicio": ts}

            if ok and aberto is not None:
                # >>> FECHAMENTO DE INCIDENTE <<<
                duracao = ts - aberto["inicio"]
                self.con.execute(
                    "UPDATE incidentes SET fim = ?, duracao_s = ? WHERE id = ?", (ts, duracao, aberto["id"])
                )
                return dict(alvo), "retorno", {"id": aberto["id"], "inicio": aberto["inicio"], "fim": ts, "duracao_s": duracao}

            return dict(alvo), None, None

    # ----------------------------------------------------------- eventos
    def evento(self, tipo, mensagem):
        with self.trava, self.con:
            cur = self.con.execute(
                "INSERT INTO eventos (ts, tipo, mensagem) VALUES (?, ?, ?)", (time.time(), tipo, mensagem)
            )
        return {"id": cur.lastrowid, "ts": iso(time.time()), "tipo": tipo, "mensagem": mensagem}

    def eventos(self, desde=0, limite=100):
        linhas = self.con.execute(
            "SELECT * FROM eventos WHERE id > ? ORDER BY id LIMIT ?", (desde, limite)
        ).fetchall()
        return [{"id": e["id"], "ts": iso(e["ts"]), "tipo": e["tipo"], "mensagem": e["mensagem"]} for e in linhas]

    def ultimo_evento_id(self):
        return self.con.execute("SELECT COALESCE(MAX(id), 0) FROM eventos").fetchone()[0]

    def registrar_comando_bot(self, chat_id, usuario, comando, autorizado):
        with self.trava, self.con:
            self.con.execute(
                "INSERT INTO comandos_bot (ts, chat_id, usuario, comando, autorizado) VALUES (?, ?, ?, ?, ?)",
                (time.time(), str(chat_id), usuario, (comando or "")[:500], int(bool(autorizado))),
            )

    # ---------------------------------------------------------- consultas
    def status(self):
        res = []
        for a in self.con.execute(
            """SELECT a.*, s.nome AS sonda, s.online AS sonda_online,
                      (SELECT inicio FROM incidentes i WHERE i.alvo_id = a.id AND i.fim IS NULL) AS fora_desde
               FROM alvos a JOIN sondas s ON s.id = a.sonda_id
               WHERE a.ativo = 1 ORDER BY s.nome, a.id"""
        ):
            res.append({
                "id": a["id"],
                "sonda": a["sonda"],
                "sonda_online": bool(a["sonda_online"]),
                "nome": a["nome"],
                "tipo": a["tipo"],
                "host": a["host"],
                "porta": a["porta"],
                "extra": a["extra"],
                "estado": a["estado"],
                "latencia_ms": a["ultima_latencia"],
                "detalhe": a["ultimo_detalhe"],
                "ultima_medicao": iso(a["ultima_medicao"]),
                "fora_desde": iso(a["fora_desde"]),
            })
        return res

    def incidentes(self, limite=50, alvo=None, abertos=None, horas=None):
        sql = """SELECT i.*, a.nome AS alvo, a.tipo, a.host, a.porta, s.nome AS sonda
                 FROM incidentes i JOIN alvos a ON a.id = i.alvo_id JOIN sondas s ON s.id = a.sonda_id
                 WHERE 1 = 1"""
        params = []
        if alvo:
            sql += " AND (a.nome = ? OR a.tipo = ?)"
            params += [alvo, alvo.lower()]
        if abertos is True:
            sql += " AND i.fim IS NULL"
        elif abertos is False:
            sql += " AND i.fim IS NOT NULL"
        if horas:
            sql += " AND (i.fim IS NULL OR i.fim >= ?)"
            params.append(time.time() - horas * 3600)
        sql += " ORDER BY i.inicio DESC LIMIT ?"
        params.append(limite)
        agora = time.time()
        res = []
        for i in self.con.execute(sql, params):
            res.append({
                "id": i["id"],
                "sonda": i["sonda"],
                "alvo": i["alvo"],
                "tipo": i["tipo"],
                "destino": f"{i['host']}:{i['porta']}" if i["porta"] else i["host"],
                "inicio": iso(i["inicio"]),
                "fim": iso(i["fim"]),
                "aberto": i["fim"] is None,
                "duracao_s": round(i["duracao_s"] if i["fim"] else agora - i["inicio"], 1),
                "detalhe": i["detalhe"],
            })
        return res

    def disponibilidade(self, dias):
        """Percentual de tempo no ar de cada alvo na janela [agora - dias, agora].

        tempo_fora = soma da parte de cada incidente que cai dentro da janela
                     (incidente aberto conta ate agora)
        disponibilidade = 100 * (1 - tempo_fora / tamanho_da_janela)
        A janela comeca no maior entre (agora - dias) e a criacao do alvo.
        """
        agora = time.time()
        inicio_janela = agora - dias * 86400
        res = []
        for a in self.con.execute(
            "SELECT a.*, s.nome AS sonda FROM alvos a JOIN sondas s ON s.id = a.sonda_id "
            "WHERE a.ativo = 1 ORDER BY s.nome, a.id"
        ).fetchall():
            j0 = max(inicio_janela, a["criado_em"])
            janela = agora - j0
            fora = 0.0
            quedas = 0
            for inc in self.con.execute(
                "SELECT inicio, fim FROM incidentes WHERE alvo_id = ? AND inicio < ? AND (fim IS NULL OR fim > ?)",
                (a["id"], agora, j0),
            ):
                fim = inc["fim"] if inc["fim"] is not None else agora
                fora += min(fim, agora) - max(inc["inicio"], j0)
                quedas += 1
            m = self.con.execute(
                """SELECT COUNT(*) AS n, COALESCE(SUM(ok), 0) AS n_ok,
                          AVG(CASE WHEN ok = 1 THEN latencia_ms END) AS lat_media
                   FROM medicoes WHERE alvo_id = ? AND ts >= ?""",
                (a["id"], j0),
            ).fetchone()
            res.append({
                "sonda": a["sonda"],
                "alvo": a["nome"],
                "tipo": a["tipo"],
                "destino": f"{a['host']}:{a['porta']}" if a["porta"] else a["host"],
                "janela_inicio": iso(j0),
                "janela_s": round(janela),
                "tempo_fora_s": round(fora, 1),
                "quedas": quedas,
                "disponibilidade_pct": round(100 * (1 - fora / janela), 3) if janela > 0 else None,
                "medicoes": m["n"],
                "medicoes_ok_pct": round(100 * m["n_ok"] / m["n"], 2) if m["n"] else None,
                "latencia_media_ms": round(m["lat_media"], 1) if m["lat_media"] is not None else None,
            })
        return res

    def latencias(self, horas=24, pontos=200):
        """Series de latencia por alvo, reduzidas a no maximo `pontos` por alvo."""
        desde = time.time() - horas * 3600
        series = {}
        for r in self.con.execute(
            """SELECT m.alvo_id, m.ts, m.ok, m.latencia_ms, a.nome, s.nome AS sonda
               FROM medicoes m JOIN alvos a ON a.id = m.alvo_id JOIN sondas s ON s.id = a.sonda_id
               WHERE m.ts >= ? AND a.ativo = 1 ORDER BY m.alvo_id, m.ts""",
            (desde,),
        ):
            s = series.setdefault(r["alvo_id"], {"alvo": r["nome"], "sonda": r["sonda"], "pontos": []})
            s["pontos"].append([round(r["ts"]), r["latencia_ms"] if r["ok"] else None])
        for s in series.values():
            passo = max(1, len(s["pontos"]) // pontos)
            s["pontos"] = s["pontos"][::passo]
        return list(series.values())
