"""Configuracao do servidor central (lida do .env)."""
from comum.env import RAIZ, env

DB_PATH = env("NETSONDA_DB", str(RAIZ / "dados" / "netsonda.db"))

# Servidor TCP onde as placas se conectam
TCP_HOST = env("TCP_HOST", "0.0.0.0")
TCP_PORTA = int(env("TCP_PORTA", "5050"))

# API REST / painel / WebSocket / SOAP
API_HOST = env("API_HOST", "0.0.0.0")
API_PORTA = int(env("API_PORTA", "8000"))
API_KEY = env("API_KEY", "")  # exigida nas rotas que alteram algo (POST)

# Sonda sem enviar nada por este tempo -> alerta "sem contato"
SONDA_TIMEOUT_S = int(env("SONDA_TIMEOUT_S", "120"))
