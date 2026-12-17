"""Ponto de entrada do servidor central.

Executar a partir da raiz do repositorio:
    python -m servidor.main
"""
import asyncio
import logging

from aiohttp import web

from . import config
from .api import Hub, criar_app
from .db import BancoDados
from .tcp_server import ServidorTCP


async def principal():
    db = BancoDados(config.DB_PATH)
    hub = Hub(db)
    servidor = ServidorTCP(db, hub, timeout_s=config.SONDA_TIMEOUT_S)
    await servidor.iniciar(config.TCP_HOST, config.TCP_PORTA)

    if not config.API_KEY:
        logging.warning("API_KEY vazia no .env: rotas POST (comandos do bot) ficarao bloqueadas")
    runner = web.AppRunner(criar_app(db, servidor, hub, config.API_KEY))
    await runner.setup()
    await web.TCPSite(runner, config.API_HOST, config.API_PORTA).start()
    logging.info("API REST e painel em http://%s:%s/", config.API_HOST, config.API_PORTA)

    await servidor.vigiar_sondas()  # roda para sempre


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    try:
        asyncio.run(principal())
    except KeyboardInterrupt:
        print("\nservidor encerrado")
