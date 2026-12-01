"""Coleta os dados da máquina com psutil e envia/responde comandos no Telegram."""
import html
import os
import platform
import socket
import time  # [NOVO] Necessário para loop contínuo, intervalo de 1h e polling
from datetime import datetime

import psutil
import requests


# [NOVO] Lê a lista de IDs autorizados a partir de TELEGRAM_USUARIOS
def usuarios_autorizados():
    """Retorna o conjunto de IDs autorizados a partir de TELEGRAM_USUARIOS."""
    bruto = os.environ.get("TELEGRAM_USUARIOS", "").strip()
    ids = set()
    if bruto:
        for parte in bruto.split(","):
            item = parte.strip()
            if item.isdigit() or (item.startswith("-") and item[1:].isdigit()):
                ids.add(int(item))
    if not ids:
        chat_padrao = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if chat_padrao.isdigit() or (chat_padrao.startswith("-") and chat_padrao[1:].isdigit()):
            ids.add(int(chat_padrao))
    return ids


def enderecos_ipv4():
    """Retorna a lista 'interface: endereço' dos IPv4 da máquina, sem o loopback."""
    enderecos = []
    for interface, lista in psutil.net_if_addrs().items():
        for endereco in lista:
            if endereco.family == socket.AF_INET and not endereco.address.startswith("127."):
                enderecos.append(f"{interface}: {endereco.address}")
    return enderecos


# [NOVO] Obtém temperatura da CPU com segurança (no Windows 10 costuma retornar None)
def temperatura_cpu():
    """Retorna a temperatura da CPU em °C ou None se indisponível."""
    sensores_fn = getattr(psutil, "sensors_temperatures", None)
    if not callable(sensores_fn):
        return None

    try:
        sensores = sensores_fn()
    except (AttributeError, NotImplementedError, OSError):
        return None

    if not sensores:
        return None

    for chave_preferencial in ("coretemp", "k10temp", "zenpower", "cpu_thermal"):
        if chave_preferencial in sensores and sensores[chave_preferencial]:
            for entrada in sensores[chave_preferencial]:
                if entrada.current is not None:
                    return float(entrada.current)

    for entradas in sensores.values():
        for entrada in entradas:
            if entrada.current is not None:
                return float(entrada.current)

    return None


# [ALTERADO] Adicionado campo "temp_cpu" ao dicionário de dados
def coletar_dados():
    """Retorna um dicionário com os principais dados da máquina."""
    memoria = psutil.virtual_memory()
    disco = psutil.disk_usage(os.path.abspath(os.sep))  # "/" no Linux, "C:\" no Windows
    rede = psutil.net_io_counters()
    return {
        "host": socket.gethostname(),
        "sistema": f"{platform.system()} {platform.release()}",
        "ligada_desde": datetime.fromtimestamp(psutil.boot_time()).strftime("%d/%m/%Y %H:%M"),
        "cpu_pct": psutil.cpu_percent(interval=1),  # mede o uso durante 1 segundo
        "nucleos": psutil.cpu_count(),
        "temp_cpu": temperatura_cpu(),  # [NOVO]
        "mem_pct": memoria.percent,
        "mem_total_gb": memoria.total / 1024**3,
        "disco_pct": disco.percent,
        "disco_livre_gb": disco.free / 1024**3,
        "enviados_mb": rede.bytes_sent / 1024**2,
        "recebidos_mb": rede.bytes_recv / 1024**2,
        "ipv4": enderecos_ipv4(),
    }


# [ALTERADO] Inclui temperatura da CPU e alerta em negrito quando disco > 90%
def montar_mensagem(d):
    """Monta o texto da mensagem em HTML (parse_mode="HTML")."""
    ips = "\n".join(f"  <code>{html.escape(ip)}</code>" for ip in d["ipv4"]) or "  (nenhum)"
    temp_texto = f"{d['temp_cpu']:.1f}°C" if d["temp_cpu"] is not None else "indisponível"  # [NOVO]
    alerta_disco = "\n\n<b>ALERTA: Uso de disco acima de 90%!</b>" if d["disco_pct"] > 90 else ""  # [NOVO]

    return (
        f"<b>Dados da máquina {html.escape(d['host'])}</b>\n"
        f"Sistema: {html.escape(d['sistema'])}\n"
        f"Ligada desde: {d['ligada_desde']}\n\n"
        f"CPU: {d['cpu_pct']:.1f}% ({d['nucleos']} núcleos)\n"
        f"Temperatura da CPU: {temp_texto}\n"  # [NOVO]
        f"Memória: {d['mem_pct']:.1f}% de {d['mem_total_gb']:.1f} GB\n"
        f"Disco: {d['disco_pct']:.1f}% usado, {d['disco_livre_gb']:.1f} GB livres\n"
        f"Rede: {d['enviados_mb']:.1f} MB enviados, {d['recebidos_mb']:.1f} MB recebidos\n\n"
        f"Endereços IPv4:\n{ips}"
        f"{alerta_disco}"  # [NOVO]
    )


# [NOVO] Coleta os 5 processos com maior consumo percentual de memória
def top_processos_memoria(limite=5):
    """Retorna os N processos com maior consumo percentual de memória."""
    processos = []
    for proc in psutil.process_iter(["name", "memory_percent"]):
        try:
            info = proc.info
            mem = float(info.get("memory_percent") or 0.0)
            nome = info.get("name") or "desconhecido"
            processos.append((mem, nome, proc.pid))
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    processos.sort(key=lambda item: item[0], reverse=True)
    return processos[:limite]


# [NOVO] Formata a lista dos 5 processos em HTML para o Telegram
def formatar_processos(limite=5):
    """Monta a mensagem HTML com os processos que mais consomem memória."""
    top = top_processos_memoria(limite=limite)
    if not top:
        return "<b>Top processos por memória</b>\nNenhum processo disponível."

    linhas = [f"<b>Top {len(top)} processos por memória</b>\n"]
    for idx, (mem, nome, pid) in enumerate(top, start=1):
        linhas.append(f"{idx}. <code>{html.escape(nome)}</code> (PID {pid}): <b>{mem:.2f}%</b>")
    return "\n".join(linhas)


def enviar_mensagem(token, chat_id, texto):
    """Envia o texto com o método sendMessage. Retorna True se o Telegram confirmar."""
    resposta = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": texto, "parse_mode": "HTML"},
        timeout=10,
    )
    dados = resposta.json()
    if not dados.get("ok"):
        print("Erro do Telegram:", dados.get("error_code"), dados.get("description"))
    return bool(dados.get("ok"))


# [NOVO] Consulta atualizações do Telegram via getUpdates com offset
def buscar_atualizacoes(token, offset=None, timeout=5):
    """Busca atualizações pendentes via getUpdates."""
    params = {"timeout": timeout}
    if offset is not None:
        params["offset"] = offset
    resposta = requests.get(
        f"https://api.telegram.org/bot{token}/getUpdates",
        params=params,
        timeout=timeout + 5,
    )
    dados = resposta.json()
    if not dados.get("ok"):
        print("Erro ao buscar atualizações:", dados.get("error_code"), dados.get("description"))
        return []
    return dados.get("result", [])


# [NOVO] Processa comandos recebidos do celular (/processos e /dados) e valida TELEGRAM_USUARIOS
def processar_comandos_pendentes(token, permitidos, ultimo_update_id):
    """Lê comandos pendentes, responde apenas aos IDs permitidos e retorna o novo offset."""
    atualizacoes = buscar_atualizacoes(token, offset=ultimo_update_id, timeout=2)
    for upd in atualizacoes:
        ultimo_update_id = upd["update_id"] + 1
        msg = upd.get("message") or {}
        texto = (msg.get("text") or "").strip()
        remetente = (msg.get("from") or {}).get("id")
        chat_id = (msg.get("chat") or {}).get("id")

        if not texto or chat_id is None:
            continue

        comando = texto.split()[0].split("@")[0].lower()
        if comando in ("/processos", "/dados"):
            if remetente not in permitidos:
                enviar_mensagem(token, chat_id, "Acesso negado para este usuário.")
                continue

            if comando == "/processos":
                enviar_mensagem(token, chat_id, formatar_processos(5))
            elif comando == "/dados":
                enviar_mensagem(token, chat_id, montar_mensagem(coletar_dados()))

    return ultimo_update_id


# [ALTERADO] Executa relatório a cada 3600s (1h) e checa comandos do celular continuamente
def main():
    token = os.environ.get("TELEGRAM_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        raise SystemExit("Defina as variáveis de ambiente TELEGRAM_TOKEN e TELEGRAM_CHAT_ID.")

    permitidos = usuarios_autorizados()
    intervalo_relatorio = 180  # 3min em segundos
    ultimo_relatorio = 0.0
    ultimo_update_id = None

    while True:
        agora = time.monotonic()
        try:
            if agora - ultimo_relatorio >= intervalo_relatorio:
                texto = montar_mensagem(coletar_dados())
                print(texto)
                if enviar_mensagem(token, chat_id, texto):
                    print("\nMensagem enviada.")
                ultimo_relatorio = time.monotonic()

            ultimo_update_id = processar_comandos_pendentes(token, permitidos, ultimo_update_id)
        except requests.exceptions.RequestException as erro:
            print("Falha na comunicação com o Telegram:", type(erro).__name__)
            time.sleep(5)

        time.sleep(1)


if __name__ == "__main__":
    main()