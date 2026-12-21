#!/usr/bin/env python3
"""Le o canal do Discord em busca de um pedido "buscar" e dispara a rodada de 5 produtos."""
import io
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

CANAL = os.environ.get("DISCORD_CANAL", "1584414129454846045")
DATA_DIR = os.environ.get("GARIMPO_DATA") or "data"
ESTADO = os.path.join(DATA_DIR, "comando.json")
LIMITE = int(os.environ.get("GARIMPO_LIMITE_COMANDO", "5"))


def token():
    tok = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if tok:
        return tok
    caminho = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Jarvis", "secrets", "discord_garimpo_bot.txt")
    with io.open(caminho, encoding="utf-8-sig") as fh:
        return fh.read().strip()


def api(path, method="GET", data=None):
    req = urllib.request.Request(
        "https://discord.com/api/v10" + path,
        data=json.dumps(data).encode("utf-8") if data is not None else None,
        method=method,
        headers={
            "Authorization": "Bot " + token(),
            "Content-Type": "application/json",
            "User-Agent": "DiscordBot (atlas-garimpo, 1.0)",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            body = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    try:
        return status, json.loads(body) if body else {}
    except Exception:
        return status, body


def ler_json(path, default):
    if not os.path.exists(path):
        return default
    with io.open(path, encoding="utf-8") as fh:
        return json.load(fh)


def gravar_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def normaliza(texto):
    t = unicodedata.normalize("NFKD", (texto or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    status, msgs = api("/channels/%s/messages?limit=50" % CANAL)
    if status != 200 or not isinstance(msgs, list):
        print("nao consegui ler o canal (status %s): %s" % (status, str(msgs)[:200]))
        return
    if not msgs:
        print("canal sem mensagens")
        return
    maior = max(int(m["id"]) for m in msgs)
    estado = ler_json(ESTADO, None)
    if estado is None:
        gravar_json(ESTADO, {"ultimo": str(maior)})
        print("baseline registrado:", maior)
        return
    ultimo = int(estado.get("ultimo") or 0)
    novos = sorted((m for m in msgs if int(m["id"]) > ultimo), key=lambda m: int(m["id"]))
    comando = None
    for m in novos:
        if m.get("webhook_id") or (m.get("author") or {}).get("bot"):
            continue
        if re.search(r"\bbuscar\b", normaliza(m.get("content") or "")):
            comando = m
    gravar_json(ESTADO, {"ultimo": str(max(maior, ultimo))})
    if not comando:
        print("nenhum comando novo (%d mensagens novas)" % len(novos))
        return
    quem = (comando.get("author") or {}).get("username") or "alguem"
    print("comando de %s na mensagem %s" % (quem, comando.get("id")))
    api("/channels/%s/messages" % CANAL, "POST", {
        "content": "Rodando a busca de ate %d produtos, ja volto com os cartoes." % LIMITE,
    })
    t0 = time.time()
    aqui = os.path.dirname(os.path.abspath(__file__))
    r = subprocess.run([sys.executable, os.path.join(aqui, "garimpo.py"), "buscar", "--limite", str(LIMITE)])
    print("busca terminou em %.0fs com codigo %s" % (time.time() - t0, r.returncode))
    if r.returncode != 0:
        api("/channels/%s/messages" % CANAL, "POST", {
            "content": "A busca falhou (codigo %s). Tente de novo em alguns minutos." % r.returncode,
        })


if __name__ == "__main__":
    main()
