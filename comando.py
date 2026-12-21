#!/usr/bin/env python3
"""Le o canal do Discord em busca de um pedido de busca e dispara a rodada de 5 produtos.

O Discord esconde o texto de mensagens comuns de bots sem a permissao de conteudo,
entao o pedido vale quando a pessoa responde a mensagem-guia do bot ou menciona o bot.
"""
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

CANAL = os.environ.get("DISCORD_CANAL", "1584414129454846045")
DATA_DIR = os.environ.get("GARIMPO_DATA") or "data"
ESTADO = os.path.join(DATA_DIR, "comando.json")
LIMITE = int(os.environ.get("GARIMPO_LIMITE_COMANDO", "5"))
TEXTO_GUIA = (
    "Para rodar uma busca de ate %d produtos, responda esta mensagem com **buscar** "
    "ou me marque aqui no canal (@ATLAS AUTOMATO)."
)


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


def eh_pedido(msg, meu_id, guia):
    if msg.get("webhook_id") or (msg.get("author") or {}).get("bot"):
        return False
    ref = msg.get("referenced_message") or {}
    if guia and str(ref.get("id") or "") == str(guia):
        return True
    texto = msg.get("content") or ""
    if meu_id and (("<%s>" % meu_id) in texto or ("<@!%s>" % meu_id) in texto):
        return True
    return bool(re.search(r"\bbuscar\b", normaliza(texto)))


def _digitando(tok, canal, parar):
    """Mantem o 'digitando...' no canal enquanto a busca roda (POST /typing a cada 7s)."""
    url = "https://discord.com/api/v10/channels/%s/typing" % canal
    cabecalhos = {"Authorization": "Bot " + tok, "User-Agent": "DiscordBot (atlas-garimpo, 1.0)"}
    while not parar.is_set():
        try:
            req = urllib.request.Request(url, data=b"", method="POST", headers=cabecalhos)
            with urllib.request.urlopen(req, timeout=20) as resp:
                resp.read()
        except Exception as e:
            print("falha no indicador de digitando:", e)
        parar.wait(7)


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    status, eu = api("/users/@me")
    meu_id = (eu or {}).get("id") if status == 200 and isinstance(eu, dict) else ""
    status, msgs = api("/channels/%s/messages?limit=50" % CANAL)
    if status != 200 or not isinstance(msgs, list):
        print("nao consegui ler o canal (status %s): %s" % (status, str(msgs)[:200]))
        return
    if not msgs:
        print("canal sem mensagens")
        return
    estado = ler_json(ESTADO, {}) or {}
    guia = str(estado.get("guia") or "")
    if not guia:
        texto = TEXTO_GUIA % LIMITE
        st, criada = api("/channels/%s/messages" % CANAL, "POST", {"content": texto})
        if st in (200, 201) and isinstance(criada, dict):
            guia = str(criada.get("id") or "")
            print("mensagem-guia criada:", guia)
        else:
            print("nao consegui criar a mensagem-guia (status %s): %s" % (st, str(criada)[:200]))
    maior = max(int(m["id"]) for m in msgs)
    if not estado.get("ultimo"):
        gravar_json(ESTADO, {"ultimo": str(maior), "guia": guia})
        print("baseline registrado:", maior)
        return
    ultimo = int(estado.get("ultimo") or 0)
    novos = sorted((m for m in msgs if int(m["id"]) > ultimo), key=lambda m: int(m["id"]))
    comando = None
    for m in novos:
        if eh_pedido(m, meu_id, guia):
            comando = m
    gravar_json(ESTADO, {"ultimo": str(max(maior, ultimo)), "guia": guia})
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
    parar = threading.Event()
    fio = threading.Thread(target=_digitando, args=(token(), CANAL, parar), daemon=True)
    fio.start()
    try:
        r = subprocess.run([sys.executable, os.path.join(aqui, "garimpo.py"), "buscar", "--limite", str(LIMITE)])
    finally:
        parar.set()
        fio.join(timeout=3)
    print("busca terminou em %.0fs com codigo %s" % (time.time() - t0, r.returncode))
    if r.returncode != 0:
        api("/channels/%s/messages" % CANAL, "POST", {
            "content": "A busca falhou (codigo %s). Tente de novo em alguns minutos." % r.returncode,
        })


if __name__ == "__main__":
    main()
