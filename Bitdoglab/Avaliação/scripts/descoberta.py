"""Descoberta de hosts: varre uma faixa de IPs DO LABORATORIO e sugere alvos.

Faz conexao TCP (sem ping, como a placa) em portas comuns, em paralelo.
Por regra da disciplina, so aceita redes privadas (RFC 1918) e no maximo /22.

    python -m scripts.descoberta 10.28.0.0/24
    python -m scripts.descoberta 192.168.0.0/24 --portas 22,53,80,443,8080 --timeout 0.4
"""
import argparse
import ipaddress
import json
import socket
from concurrent.futures import ThreadPoolExecutor

SERVICOS = {21: "ftp", 22: "ssh", 23: "telnet", 25: "smtp", 53: "dns", 80: "http", 110: "pop3",
            143: "imap", 443: "https", 445: "smb", 3306: "mysql", 3389: "rdp", 5432: "postgres", 8080: "http-alt"}


def porta_aberta(ip, porta, timeout):
    try:
        with socket.create_connection((str(ip), porta), timeout=timeout):
            return True
    except OSError:
        return False


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("rede", help="faixa CIDR, ex.: 10.28.0.0/24")
    p.add_argument("--portas", default="22,53,80,443,8080")
    p.add_argument("--timeout", type=float, default=0.5)
    p.add_argument("--threads", type=int, default=128)
    a = p.parse_args()

    rede = ipaddress.ip_network(a.rede, strict=False)
    if not rede.is_private or rede.prefixlen < 22:
        raise SystemExit("Recusado: so redes privadas do laboratorio, no maximo /22 (regra do projeto).")
    portas = [int(x) for x in a.portas.split(",")]
    tarefas = [(ip, porta) for ip in rede.hosts() for porta in portas]
    print(f"varrendo {rede} ({rede.num_addresses - 2} hosts x {len(portas)} portas)...")

    with ThreadPoolExecutor(a.threads) as ex:
        abertos = [t for t, ok in zip(tarefas, ex.map(lambda t: porta_aberta(*t, a.timeout), tarefas)) if ok]

    if not abertos:
        print("nenhum servico encontrado")
        return
    sugestoes = []
    for ip, porta in abertos:
        serv = SERVICOS.get(porta, f"p{porta}")
        nome = f"{serv}-{str(ip).split('.')[-1]}"
        if porta in (80, 8080):
            alvo = {"nome": nome, "tipo": "http", "host": str(ip), "porta": porta, "caminho": "/"}
            bot = f"/alvo add {nome} http://{ip}:{porta}/"
        else:
            alvo = {"nome": nome, "tipo": "tcp", "host": str(ip), "porta": porta}
            bot = f"/alvo add {nome} {ip}:{porta}"
        sugestoes.append((alvo, bot))
        print(f"  {str(ip):<15} {porta:>5}/tcp  {serv}")

    print("\nSugestoes para o config.py da placa (ALVOS):")
    for alvo, _ in sugestoes:
        print("    " + json.dumps(alvo, ensure_ascii=False) + ",")
    print("\nOu pelo bot do Telegram:")
    for _, bot in sugestoes:
        print("    " + bot)


if __name__ == "__main__":
    main()
