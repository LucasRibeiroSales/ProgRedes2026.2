"""Relatorio de disponibilidade das ultimas 24 h (HTML com grafico + CSV).

Usa somente a API REST (como bot e painel). Pronto para o cron:

    # todo dia as 07:00
    0 7 * * * cd /caminho/netsonda && /usr/bin/python3 -m scripts.relatorio >> logs/relatorio.log 2>&1

No Windows, use o Agendador de Tarefas com:  python -m scripts.relatorio

    python -m scripts.relatorio [--horas 24] [--saida relatorios]
"""
import argparse
import csv
import html
import sys
from datetime import datetime
from pathlib import Path

import requests

from comum.env import RAIZ, env

API = env("NETSONDA_API_URL", "http://127.0.0.1:8000").rstrip("/")
CORES = ["#1f77b4", "#d62728", "#2ca02c", "#9467bd", "#ff7f0e", "#17becf", "#8c564b", "#e377c2"]


def get(caminho, **params):
    r = requests.get(API + caminho, params=params, timeout=15)
    r.raise_for_status()
    return r.json()


def dur(s):
    s = int(s or 0)
    return f"{s} s" if s < 60 else f"{s // 60} min" if s < 3600 else f"{s // 3600} h {(s % 3600) // 60:02d} min"


def grafico_svg(series, horas):
    """Grafico de latencia por alvo (SVG puro, sem bibliotecas). Falhas = marcas vermelhas."""
    w, h, m = 900, 260, 45
    if not series:
        return "<p>Sem medições no período.</p>"
    todos = [p for s in series for p in s["pontos"]]
    t0, t1 = min(p[0] for p in todos), max(p[0] for p in todos)
    vmax = max([p[1] for p in todos if p[1] is not None] + [1]) * 1.1
    x = lambda t: m + (t - t0) / max(1, t1 - t0) * (w - 2 * m)
    y = lambda v: h - m + 10 - v / vmax * (h - m - 10)
    partes = [f'<svg viewBox="0 0 {w} {h}" width="100%" style="max-width:{w}px;font:11px sans-serif">']
    for i in range(5):  # grade
        v = vmax * i / 4
        partes.append(f'<line x1="{m}" x2="{w - m}" y1="{y(v):.0f}" y2="{y(v):.0f}" stroke="#ddd"/>'
                      f'<text x="{m - 5}" y="{y(v) + 4:.0f}" text-anchor="end">{v:.0f}</text>')
    partes.append(f'<text x="10" y="15">ms</text>')
    for i in range(5):
        t = t0 + (t1 - t0) * i / 4
        partes.append(f'<text x="{x(t):.0f}" y="{h - 12}" text-anchor="middle">{datetime.fromtimestamp(t):%d/%m %H:%M}</text>')
    for i, s in enumerate(series):
        cor = CORES[i % len(CORES)]
        d, seg = [], []
        for t, v in s["pontos"]:
            if v is None:
                partes.append(f'<line x1="{x(t):.1f}" x2="{x(t):.1f}" y1="{m - 30}" y2="{h - m + 10}" stroke="#d62728" stroke-opacity=".25"/>')
                if seg:
                    d.append(seg); seg = []
                continue
            seg.append(f"{x(t):.1f},{y(v):.1f}")
        if seg:
            d.append(seg)
        for seg in d:
            partes.append(f'<polyline points="{" ".join(seg)}" fill="none" stroke="{cor}" stroke-width="1.5"/>')
        partes.append(f'<rect x="{m + i * 130}" y="2" width="10" height="10" fill="{cor}"/>'
                      f'<text x="{m + 14 + i * 130}" y="11">{html.escape(s["sonda"] + "/" + s["alvo"])}</text>')
    partes.append("</svg>")
    return "".join(partes)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--horas", type=float, default=24)
    p.add_argument("--saida", default=str(RAIZ / "relatorios"))
    a = p.parse_args()

    try:
        disp = get("/api/disponibilidade", dias=a.horas / 24)["alvos"]
        incs = get("/api/incidentes", horas=a.horas, limite=500)["incidentes"]
        series = get("/api/latencias", horas=a.horas, pontos=300)["series"]
    except requests.RequestException as e:
        print(f"[{datetime.now():%F %T}] ERRO: API indisponivel em {API}: {e}", file=sys.stderr)
        sys.exit(1)

    agora = datetime.now()
    saida = Path(a.saida)
    saida.mkdir(parents=True, exist_ok=True)
    base = saida / f"relatorio_{agora:%Y-%m-%d_%H%M}"

    campos = ["sonda", "alvo", "tipo", "destino", "disponibilidade_pct", "tempo_fora_s", "quedas",
              "medicoes", "medicoes_ok_pct", "latencia_media_ms"]
    with open(f"{base}.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=campos, extrasaction="ignore", delimiter=";")
        w.writeheader()
        w.writerows(disp)

    linhas = ""
    for d in disp:
        pct = d["disponibilidade_pct"]
        pct_txt = "—" if pct is None else f"{pct:.2f} %"
        classe = "n ruim" if pct is not None and pct < 99 else "n"
        lat = "—" if d["latencia_media_ms"] is None else f"{d['latencia_media_ms']} ms"
        linhas += (f"<tr><td>{html.escape(d['sonda'])}</td><td>{html.escape(d['alvo'])}</td><td>{d['tipo']}</td>"
                   f"<td>{html.escape(d['destino'])}</td><td class='{classe}'>{pct_txt}</td>"
                   f"<td class='n'>{dur(d['tempo_fora_s'])}</td><td class='n'>{d['quedas']}</td>"
                   f"<td class='n'>{d['medicoes']}</td><td class='n'>{lat}</td></tr>")
    linhas_inc = "".join(
        f"<tr><td>{html.escape(i['sonda'])}</td><td>{html.escape(i['alvo'])} ({html.escape(i['destino'])})</td>"
        f"<td>{i['inicio'][:19].replace('T', ' ')}</td><td>{'EM ABERTO' if i['aberto'] else i['fim'][:19].replace('T', ' ')}</td>"
        f"<td class='n'>{dur(i['duracao_s'])}</td><td>{html.escape(i['detalhe'] or '')}</td></tr>"
        for i in incs) or "<tr><td colspan=6>Nenhuma queda no período 🎉</td></tr>"

    doc = f"""<!DOCTYPE html><html lang="pt-BR"><head><meta charset="utf-8">
<title>NetSonda – relatório {agora:%d/%m/%Y}</title>
<style>body{{font:14px sans-serif;margin:30px;color:#222}} table{{border-collapse:collapse;width:100%;margin:10px 0 25px}}
th,td{{border-bottom:1px solid #ddd;padding:6px 8px;text-align:left}} th{{background:#f4f6f8}} .n{{text-align:right}}
.ruim{{color:#c62828;font-weight:bold}} h1{{margin-bottom:0}} .mut{{color:#777}}</style></head><body>
<h1>NetSonda – disponibilidade das últimas {a.horas:g} h</h1>
<p class="mut">Gerado em {agora:%d/%m/%Y %H:%M:%S} a partir de {html.escape(API)}</p>
<h2>Resumo por alvo</h2>
<table><tr><th>Sonda</th><th>Alvo</th><th>Tipo</th><th>Destino</th><th class=n>Disponibilidade</th>
<th class=n>Tempo fora</th><th class=n>Quedas</th><th class=n>Medições</th><th class=n>Latência média</th></tr>{linhas}</table>
<h2>Latência por alvo</h2>{grafico_svg(series, a.horas)}
<h2>Incidentes</h2>
<table><tr><th>Sonda</th><th>Alvo</th><th>Início</th><th>Fim</th><th class=n>Duração</th><th>Detalhe</th></tr>{linhas_inc}</table>
</body></html>"""
    Path(f"{base}.html").write_text(doc, encoding="utf-8")
    print(f"[{agora:%F %T}] relatorio gerado: {base}.html e {base}.csv ({len(disp)} alvos, {len(incs)} incidentes)")


if __name__ == "__main__":
    main()
