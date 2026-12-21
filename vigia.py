#!/usr/bin/env python3
"""Vigia do Discord: escuta o canal, roda a busca quando pedem e nos horarios fixos.

Fica conectado ao gateway (WebSocket) e se reencadeia antes de acabar o tempo do job.
"""
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comando import CANAL, api, gravar_json, ler_json, normaliza, token, _digitando
from gateway import Gateway

DATA_DIR = os.environ.get("GARIMPO_DATA") or "data"
ESTADO = os.path.join(DATA_DIR, "estado_vigia.json")
COMANDO_ESTADO = os.path.join(DATA_DIR, "comando.json")
LIMITE_COMANDO = int(os.environ.get("GARIMPO_LIMITE_COMANDO", "5"))
LIMITE_RODADA = int(os.environ.get("GARIMPO_LIMITE_RODADA", "10"))
HORAS = (7, 12, 17, 22)
SECO = os.environ.get("VIGIA_SECO") == "1"
VIDA = 5.5 * 3600
FUSO = timedelta(hours=-3)
AQUI = os.path.dirname(os.path.abspath(__file__))

fila = queue.Queue()
ocupado = threading.Event()


def agora_brt():
    return datetime.utcnow() + FUSO


def commit(mensagem):
    if SECO:
        return
    try:
        subprocess.run(["git", "add", "data"], capture_output=True)
        r = subprocess.run(["git", "diff", "--cached", "--quiet"], capture_output=True)
        if r.returncode == 0:
            return
        subprocess.run(["git", "commit", "-m", mensagem], capture_output=True)
        subprocess.run(["git", "push"], capture_output=True)
    except Exception as e:
        print("commit falhou:", e)


def guardar(estado):
    gravar_json(ESTADO, estado)
    gravar_json(COMANDO_ESTADO, {"ultimo": estado.get("ultimo", "0"), "guia": estado.get("guia", "")})


def criar_guia(estado):
    if estado.get("guia"):
        return
    texto = ("Para rodar uma busca de ate %d produtos, responda esta mensagem com **buscar** "
             "ou me marque aqui no canal (@ATLAS AUTOMATO)." % LIMITE_COMANDO)
    st, criada = api("/channels/%s/messages" % CANAL, "POST", {"content": texto})
    if st in (200, 201) and isinstance(criada, dict):
        estado["guia"] = str(criada.get("id") or "")
        print("guia criada:", estado["guia"])


def trabalhador():
    while True:
        limite = fila.get()
        ocupado.set()
        if SECO:
            print("(seco) busca de ate %d ignorada" % limite)
            ocupado.clear()
            fila.task_done()
            continue
        print("rodando busca de ate %d..." % limite)
        parar = threading.Event()
        fio = threading.Thread(target=_digitando, args=(token(), CANAL, parar), daemon=True)
        fio.start()
        t0 = time.time()
        r = None
        try:
            r = subprocess.run([sys.executable, os.path.join(AQUI, "garimpo.py"), "buscar", "--limite", str(limite)])
        finally:
            parar.set()
            fio.join(timeout=3)
        print("busca terminou em %.0fs (codigo %s)" % (time.time() - t0, getattr(r, "returncode", "?")))
        commit("estado da busca %s" % agora_brt().strftime("%Y-%m-%dT%H:%M"))
        ocupado.clear()
        fila.task_done()


def eh_pedido(msg, bot_id, guia):
    autor = msg.get("author") or {}
    if autor.get("bot") or msg.get("webhook_id"):
        return False
    if any((u or {}).get("id") == bot_id for u in msg.get("mentions") or []):
        return True
    ref = msg.get("referenced_message") or {}
    if guia and str(ref.get("id") or "") == str(guia):
        return True
    return bool(re.search(r"\bbuscar\b", normaliza(msg.get("content") or "")))


def idade_msg(msg):
    try:
        return time.time() - ((int(msg["id"]) >> 22) / 1000.0 + 1420070400)
    except Exception:
        return 0.0


def tratar(msg, estado, bot_id):
    try:
        if int(msg["id"]) <= int(estado.get("ultimo") or 0):
            return
    except Exception:
        return
    estado["ultimo"] = str(msg["id"])
    if (msg.get("author") or {}).get("bot") or msg.get("webhook_id"):
        guardar(estado)
        return
    if eh_pedido(msg, bot_id, estado.get("guia")):
        if idade_msg(msg) > 1800:
            print("pedido antigo ignorado:", msg.get("id"))
        elif ocupado.is_set() or not fila.empty():
            api("/channels/%s/messages" % CANAL, "POST", {
                "content": "Ja estou em uma busca; assim que terminar eu volto com os cartoes."})
        else:
            api("/channels/%s/messages" % CANAL, "POST", {
                "content": "Rodando a busca de ate %d produtos, ja volto com os cartoes." % LIMITE_COMANDO})
            print("pedido de busca na mensagem", msg.get("id"))
            fila.put(LIMITE_COMANDO)
    guardar(estado)


def catch_up(estado, bot_id):
    st, msgs = api("/channels/%s/messages?limit=50" % CANAL)
    if st != 200 or not isinstance(msgs, list):
        print("catch-up indisponivel:", st)
        return
    for m in sorted(msgs, key=lambda x: int(x["id"])):
        tratar(m, estado, bot_id)
    print("catch-up ok (%d mensagens)" % len(msgs))


def checar_horarios(estado):
    agora = agora_brt()
    slot = None
    for h in HORAS:
        cand = agora.replace(hour=h, minute=0, second=0, microsecond=0)
        if cand <= agora:
            slot = cand
    if slot is None:
        return
    if (agora - slot).total_seconds() > 45 * 60:
        return
    chave = slot.strftime("%Y-%m-%d %H")
    rodadas = estado.setdefault("rodadas", {})
    if chave in rodadas:
        return
    rodadas[chave] = True
    guardar(estado)
    if ocupado.is_set() or not fila.empty():
        print("horario %s chegou com busca em andamento" % chave)
        return
    print("rodada fixa das", slot.strftime("%H:%M"))
    fila.put(LIMITE_RODADA)


def despachar_proximo():
    if SECO:
        return
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    tok = os.environ.get("GITHUB_TOKEN", "")
    if not repo or not tok:
        print("sem token para encadear o vigia")
        return
    url = "https://api.github.com/repos/%s/actions/workflows/vigia.yml/dispatches" % repo
    corpo = json.dumps({"ref": "main"}).encode("utf-8")
    for tentativa in range(3):
        try:
            req = urllib.request.Request(url, data=corpo, method="POST", headers={
                "Authorization": "Bearer " + tok,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
                "User-Agent": "atlas-garimpo",
            })
            with urllib.request.urlopen(req, timeout=20) as r:
                print("proximo vigia despachado:", r.status)
                return
        except Exception as e:
            print("falha ao despachar (%d):" % (tentativa + 1), e)
            time.sleep(10)


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    estado = ler_json(ESTADO, None)
    if estado is None:
        estado = {"ultimo": "0", "guia": "", "rodadas": {}}
        st, msgs = api("/channels/%s/messages?limit=1" % CANAL)
        if st == 200 and isinstance(msgs, list) and msgs:
            estado["ultimo"] = str(msgs[0]["id"])
        guardar(estado)
    criar_guia(estado)
    guardar(estado)
    threading.Thread(target=trabalhador, daemon=True).start()
    inicio = time.time()
    ultimo_commit = time.time()
    gw = None
    while time.time() - inicio < VIDA:
        if gw is None:
            try:
                gw = Gateway(token())
                gw.conectar()
                print("conectado ao gateway")
            except Exception as e:
                print("falha ao conectar:", e)
                time.sleep(10)
                continue
            try:
                prazo = time.time() + 20
                while not gw.pronto and time.time() < prazo:
                    for _ in gw.eventos(0.2):
                        pass
                catch_up(estado, gw.bot_id)
            except Exception as e:
                print("catch-up falhou:", e)
        try:
            for ev in gw.eventos(0.3):
                if ev.get("t") == "MESSAGE_CREATE":
                    tratar(ev.get("d") or {}, estado, gw.bot_id)
        except Exception as e:
            print("gateway caiu:", e)
            gw = None
            time.sleep(5)
            continue
        checar_horarios(estado)
        if time.time() - ultimo_commit > 600:
            commit("estado do vigia %s" % agora_brt().strftime("%Y-%m-%dT%H:%M"))
            ultimo_commit = time.time()
        if time.time() - inicio > VIDA - 20 * 60:
            despachar_proximo()
            break
    print("vigia encerrando")


if __name__ == "__main__":
    main()
