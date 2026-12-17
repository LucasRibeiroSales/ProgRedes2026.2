"""Carrega variaveis do arquivo .env (segredos ficam fora do codigo).

Leitor minimo, sem dependencias: linhas CHAVE=valor, comentarios com #.
Variaveis ja definidas no ambiente tem prioridade sobre o arquivo.
"""
import os
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


def carregar_env(caminho=None):
    caminho = Path(caminho) if caminho else RAIZ / ".env"
    if not caminho.exists():
        return
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        chave, valor = linha.split("=", 1)
        os.environ.setdefault(chave.strip(), valor.strip().strip('"').strip("'"))


carregar_env()


def env(nome, padrao=None, obrigatorio=False):
    valor = os.environ.get(nome, padrao)
    if obrigatorio and not valor:
        raise SystemExit(f"Variavel {nome} nao definida. Copie .env.example para .env e preencha.")
    return valor
