"""Bot que responde ao comando /dados com as informações da máquina."""
import asyncio
import html
import logging
import os

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes

from enviar_dados import coletar_dados, montar_mensagem

logging.basicConfig(format="%(asctime)s [%(levelname)s] %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("bot")

TOKEN = os.environ.get("TELEGRAM_TOKEN")
USUARIOS_AUTORIZADOS = {
    int(uid) for uid in os.environ.get("TELEGRAM_USUARIOS", "").split(",") if uid.strip().isdigit()
}


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Cumprimenta o usuário e informa o seu ID."""
    usuario = update.effective_user
    await update.message.reply_text(
        f"Olá, {html.escape(usuario.first_name)}! O seu ID é <code>{usuario.id}</code>.\n"
        "Use /dados para ver as informações da máquina.",
        parse_mode=ParseMode.HTML,
    )


async def dados(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Envia os dados da máquina, apenas para usuários autorizados."""
    usuario = update.effective_user
    if usuario.id not in USUARIOS_AUTORIZADOS:
        log.warning("NEGADO: /dados (id=%s, @%s)", usuario.id, usuario.username)
        await update.message.reply_text("Acesso não autorizado.")
        return
    log.info("COMANDO: /dados (id=%s, @%s)", usuario.id, usuario.username)
    # cpu_percent(interval=1) bloqueia por 1 s; to_thread evita parar o bot (seção 2.7)
    info = await asyncio.to_thread(coletar_dados)
    await update.message.reply_text(montar_mensagem(info), parse_mode=ParseMode.HTML)


def main() -> None:
    if not TOKEN:
        raise SystemExit("Defina a variável de ambiente TELEGRAM_TOKEN.")
    if not USUARIOS_AUTORIZADOS:
        log.warning("Nenhum usuário autorizado. Defina TELEGRAM_USUARIOS com o seu ID.")

    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("dados", dados))

    print("Bot em execução. Pressione Ctrl+C para encerrar.")
    app.run_polling()


if __name__ == "__main__":
    main()