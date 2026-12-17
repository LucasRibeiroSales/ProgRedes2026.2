"""Simulador de sonda NetSonda (substitui a BitDogLab no PC).

Fala exatamente o mesmo protocolo da placa e faz testes REAIS (tcp/dns/http)
a partir do PC. Serve para desenvolver o servidor sem a placa e como
"segunda conexao" na demonstracao de concorrencia.

    python -m simulador.sim --sonda sim1 --token TOKEN [--servidor 127.0.0.1:5050]
                            [--alvos simulador/alvos_exemplo.json] [--intervalo 10]

Durante a execucao, digite no terminal:
    falha <alvo>   forca o alvo a falhar     ok <alvo>   volta ao normal
    testar         roda os testes agora      sair
"""
import argparse
import json
import os
import random
import socket
import struct
import sys
import threading
import time

from comum.env import env

ALVOS_PADRAO = [
    {"nome": "web-local", "tipo": "http", "host": "127.0.0.1", "porta": 8080, "caminho": "/"},
    {"nome": "api-local", "tipo": "tcp", "host": "127.0.0.1", "porta": 8000},
    {"nome": "dns-sistema", "tipo": "dns", "host": "localhost"},
    {"nome": "dns-google", "tipo": "dns", "host": "8.8.8.8", "porta": 53, "consulta": "www.ifrn.edu.br"},
]


class Sonda:
    def __init__(self, a):
        self.nome, self.token = a.sonda, a.token
        host, _, porta = a.servidor.partition(":")
        self.servidor = (host, int(porta or 5050))
        self.intervalo = a.intervalo
        self.timeout = 3
        self.alvos = json.load(open(a.alvos, encoding="utf-8")) if a.alvos else list(ALVOS_PADRAO)
        self.forcados = set()
        self.sock = None
        self.trava = threading.Lock()
        self.testar_agora = threading.Event()

    # ------------------------------------------------------------ testes
    def testar(self, a):
        if a["nome"] in self.forcados:
            return False, None, "falha forcada no simulador"
        try:
            return getattr(self, "t_" + a["tipo"])(a)
        except socket.timeout:
            return False, None, "timeout"
        except ConnectionRefusedError:
            return False, None, "conexao recusada"
        except socket.gaierror:
            return False, None, "nome nao resolvido"
        except OSError as e:
            return False, None, f"erro {e.errno}"

    def t_tcp(self, a):
        t0 = time.perf_counter()
        with socket.create_connection((a["host"], a["porta"]), timeout=self.timeout):
            return True, round((time.perf_counter() - t0) * 1000, 1), f"porta {a['porta']} aberta"

    def t_dns(self, a):
        t0 = time.perf_counter()
        if not a.get("consulta"):
            ip = socket.getaddrinfo(a["host"], 80)[0][4][0]
            return True, round((time.perf_counter() - t0) * 1000, 1), f"-> {ip}"
        tid = random.randint(0, 0xFFFF)
        q = struct.pack(">HHHHHH", tid, 0x0100, 1, 0, 0, 0)
        q += b"".join(bytes([len(p)]) + p.encode() for p in a["consulta"].split(".")) + b"\x00\x00\x01\x00\x01"
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(self.timeout)
            s.sendto(q, (a["host"], a.get("porta") or 53))
            resp = s.recv(512)
        lat = round((time.perf_counter() - t0) * 1000, 1)
        rid, flags, _, n = struct.unpack(">HHHH", resp[:8])
        if rid != tid or flags & 0xF or n == 0:
            return False, lat, f"rcode {flags & 0xF}, {n} resp"
        return True, lat, f"{a['consulta']}: {n} resp"

    def t_http(self, a):
        t0 = time.perf_counter()
        with socket.create_connection((a["host"], a.get("porta") or 80), timeout=self.timeout) as s:
            s.sendall(f"GET {a.get('caminho') or '/'} HTTP/1.0\r\nHost: {a['host']}\r\n\r\n".encode())
            linha = s.makefile("rb").readline()
        lat = round((time.perf_counter() - t0) * 1000, 1)
        partes = linha.split()
        codigo = int(partes[1]) if len(partes) > 1 else 0
        return codigo == a.get("esperado", 200), lat, f"HTTP {codigo}"

    # --------------------------------------------------------- protocolo
    def enviar(self, msg):
        with self.trava:
            if self.sock:
                self.sock.sendall((json.dumps(msg, ensure_ascii=False) + "\n").encode())

    def conectar(self):
        s = socket.create_connection(self.servidor, timeout=5)
        s.sendall((json.dumps({"tipo": "hello", "sonda": self.nome, "token": self.token, "versao": 1,
                               "intervalo": self.intervalo, "alvos": self.alvos}) + "\n").encode())
        arq = s.makefile("rb")
        resp = json.loads(arq.readline() or b"{}")
        if resp.get("tipo") != "hello_ok":
            s.close()
            raise ConnectionError(f"servidor recusou: {resp.get('motivo')}")
        s.settimeout(None)
        self.sock = s
        threading.Thread(target=self.receber, args=(arq,), daemon=True).start()
        print(f"[{self.nome}] conectado a {self.servidor[0]}:{self.servidor[1]}")

    def receber(self, arq):
        try:
            for linha in arq:
                msg = json.loads(linha)
                if msg.get("tipo") == "comando":
                    self.comando(msg)
                elif msg.get("tipo") == "erro":
                    print(f"[{self.nome}] servidor: {msg.get('motivo')}")
        except (OSError, ValueError):
            pass
        print(f"[{self.nome}] conexao encerrada")
        with self.trava:
            if self.sock:
                self.sock.close()
            self.sock = None

    def comando(self, m):
        acao, v, ok, texto = m.get("acao"), m.get("valor"), True, ""
        if acao == "intervalo":
            self.intervalo = int(v)
            texto = f"intervalo agora e {v} s"
            self.testar_agora.set()
        elif acao == "testar":
            texto = f"testando {len(self.alvos)} alvos agora"
            self.testar_agora.set()
        elif acao == "alvo_add":
            self.alvos = [x for x in self.alvos if x["nome"] != v["nome"]] + [v]
            self.enviar({"tipo": "alvos", "alvos": self.alvos})
            texto = f"alvo {v['nome']} adicionado"
            self.testar_agora.set()
        elif acao == "alvo_del":
            antes = len(self.alvos)
            self.alvos = [x for x in self.alvos if x["nome"] != v]
            ok = len(self.alvos) < antes
            self.enviar({"tipo": "alvos", "alvos": self.alvos})
            texto = f"alvo {v} removido" if ok else f"alvo {v} nao existe"
        elif acao == "silenciar":
            texto = f"(simulador nao tem buzzer) mudo por {v} min"
        else:
            ok, texto = False, f"acao desconhecida: {acao}"
        print(f"[{self.nome}] comando {acao} -> {texto}")
        self.enviar({"tipo": "ack", "id": m.get("id"), "ok": ok, "msg": texto})

    # -------------------------------------------------------------- laco
    def rodar(self):
        espera = 2
        proximo_hb = 0
        proximo_teste = 0
        while True:
            if self.sock is None:
                try:
                    self.conectar()
                    espera = 2
                except (OSError, ConnectionError, ValueError) as e:
                    print(f"[{self.nome}] sem servidor ({e}); nova tentativa em {espera} s")
                    time.sleep(espera)
                    espera = min(espera * 2, 60)
                    continue
            try:
                agora = time.time()
                if agora >= proximo_teste or self.testar_agora.is_set():
                    self.testar_agora.clear()
                    proximo_teste = agora + self.intervalo
                    for a in list(self.alvos):
                        ok, lat, det = self.testar(a)
                        print(f"[{self.nome}] {a['nome']:<12} {'OK   ' if ok else 'FALHA'} {lat} ms  {det}")
                        self.enviar({"tipo": "medicao", "alvo": a["nome"], "ok": ok, "latencia_ms": lat, "detalhe": det})
                if agora >= proximo_hb:
                    proximo_hb = agora + 15
                    self.enviar({"tipo": "heartbeat", "intervalo": self.intervalo})
            except OSError as e:
                print(f"[{self.nome}] envio falhou: {e}")
                with self.trava:
                    self.sock = None
            self.testar_agora.wait(0.5)


def console(sonda):
    for linha in sys.stdin:
        partes = linha.split()
        if not partes:
            continue
        if partes[0] == "falha" and len(partes) > 1:
            sonda.forcados.add(partes[1])
            sonda.testar_agora.set()
        elif partes[0] == "ok" and len(partes) > 1:
            sonda.forcados.discard(partes[1])
            sonda.testar_agora.set()
        elif partes[0] == "testar":
            sonda.testar_agora.set()
        elif partes[0] == "sair":
            os._exit(0)
        print(f"forcados: {sorted(sonda.forcados) or 'nenhum'}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--sonda", default=env("SIM_SONDA", "sim1"))
    p.add_argument("--token", default=env("SIM_TOKEN"), help="token gerado por servidor.cadastrar_sonda")
    p.add_argument("--servidor", default=env("SIM_SERVIDOR", "127.0.0.1:5050"))
    p.add_argument("--alvos", help="arquivo JSON com a lista de alvos")
    p.add_argument("--intervalo", type=int, default=10)
    a = p.parse_args()
    if not a.token:
        p.error("informe --token (ou SIM_TOKEN no .env)")
    sonda = Sonda(a)
    threading.Thread(target=console, args=(sonda,), daemon=True).start()
    try:
        sonda.rodar()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
