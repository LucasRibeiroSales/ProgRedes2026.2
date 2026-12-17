"""Cadastra uma sonda e gera o token dela (guardado no banco so como hash).

    python -m servidor.cadastrar_sonda lab1          # cria ou gera token novo
    python -m servidor.cadastrar_sonda --listar
    python -m servidor.cadastrar_sonda --revogar lab1

Copie o token mostrado para o config.py da placa (SONDA_TOKEN) ou para o
parametro --token do simulador. Ele nao pode ser recuperado depois.
"""
import argparse

from . import config
from .db import BancoDados


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("nome", nargs="?", help="nome da sonda, ex.: lab1")
    p.add_argument("--listar", action="store_true")
    p.add_argument("--revogar", metavar="NOME")
    a = p.parse_args()
    db = BancoDados(config.DB_PATH)

    if a.listar:
        for s in db.sondas():
            print(f"{s['nome']:<12} online={s['online']} alvos={s['alvos']} ultimo_contato={s['ultimo_contato']}")
    elif a.revogar:
        print("revogada" if db.remover_sonda(a.revogar) else "sonda nao encontrada")
    elif a.nome:
        token = db.cadastrar_sonda(a.nome)
        print(f"Sonda: {a.nome}\nToken: {token}\n(guarde agora; o banco so armazena o hash)")
    else:
        p.print_help()


if __name__ == "__main__":
    main()
