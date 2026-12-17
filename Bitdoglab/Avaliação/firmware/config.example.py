# Copie este arquivo para config.py, preencha e grave na placa junto com main.py.
# O config.py real NAO vai para o Git (esta no .gitignore): tem senha do Wi-Fi e token.

WIFI_SSID = "NOME_DA_REDE"
WIFI_SENHA = "SENHA_DA_REDE"

SERVIDOR_HOST = "10.28.0.50"   # IP do PC que roda `python -m servidor.main`
SERVIDOR_PORTA = 5050

SONDA_NOME = "lab1"
SONDA_TOKEN = "COLE_AQUI_O_TOKEN_GERADO_POR_cadastrar_sonda"

INTERVALO = 30        # segundos entre rodadas de teste (padrao 30)
TIMEOUT = 3           # segundos de timeout de cada teste
HEARTBEAT = 15        # segundos entre heartbeats para o servidor

# Pelo menos 4 alvos, de pelo menos 2 tipos. Um LED da matriz por alvo (max. 25).
#  tcp : conecta em host:porta e mede a latencia
#  dns : sem "consulta" -> resolve "host" com socket.getaddrinfo (DNS do DHCP)
#        com "consulta" -> envia consulta UDP ao servidor DNS host:porta
#  http: GET em host:porta + caminho e confere o codigo (esperado, padrao 200)
ALVOS = [
    {"nome": "web-lab", "tipo": "http", "host": "10.28.0.50", "porta": 8080, "caminho": "/", "esperado": 200},
    {"nome": "ssh-srv", "tipo": "tcp", "host": "10.28.0.10", "porta": 22},
    {"nome": "dns-lab", "tipo": "dns", "host": "10.28.0.2", "porta": 53, "consulta": "www.ifrn.edu.br"},
    {"nome": "ifrn", "tipo": "dns", "host": "portal.ifrn.edu.br"},
    {"nome": "gateway", "tipo": "tcp", "host": "10.28.0.1", "porta": 80},
]
