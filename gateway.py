#!/usr/bin/env python3
"""Cliente minimo do gateway do Discord (WebSocket) usando so a biblioteca padrao."""
import base64
import json
import os
import socket
import ssl
import struct
import time


class Gateway:
    def __init__(self, token, intents=513):
        self.token = token
        self.intents = intents
        self.sock = None
        self.buf = bytearray()
        self.seq = None
        self.hb = 41.25
        self.prox_hb = 0
        self.pronto = False
        self.bot_id = None

    def conectar(self, timeout=20):
        ctx = ssl.create_default_context()
        bruto = socket.create_connection(("gateway.discord.gg", 443), timeout=timeout)
        self.sock = ctx.wrap_socket(bruto, server_hostname="gateway.discord.gg")
        chave = base64.b64encode(os.urandom(16)).decode("ascii")
        pedido = (
            "GET /?v=10&encoding=json HTTP/1.1\r\n"
            "Host: gateway.discord.gg\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n" % chave
        )
        self.sock.sendall(pedido.encode("ascii"))
        dados = b""
        while b"\r\n\r\n" not in dados:
            parte = self.sock.recv(4096)
            if not parte:
                raise ConnectionError("gateway fechou no handshake")
            dados += parte
        cabecalho, sobra = dados.split(b"\r\n\r\n", 1)
        if b" 101 " not in cabecalho.split(b"\r\n")[0]:
            raise ConnectionError("handshake recusado: %r" % cabecalho[:80])
        self.buf = bytearray(sobra)
        self.sock.settimeout(0.25)
        self.seq = None
        self.pronto = False

    def _enviar(self, opcode, carga):
        if isinstance(carga, str):
            carga = carga.encode("utf-8")
        mascara = os.urandom(4)
        cab = bytearray([0x80 | opcode])
        n = len(carga)
        if n < 126:
            cab.append(0x80 | n)
        elif n < 65536:
            cab.append(0x80 | 126)
            cab += struct.pack(">H", n)
        else:
            cab.append(0x80 | 127)
            cab += struct.pack(">Q", n)
        cab += mascara
        mascarada = bytes(b ^ mascara[i % 4] for i, b in enumerate(carga))
        self.sock.sendall(bytes(cab) + mascarada)

    def _tentar_ler(self, espera):
        try:
            self.sock.settimeout(espera)
            parte = self.sock.recv(65536)
        except socket.timeout:
            return
        if not parte:
            raise ConnectionError("gateway desconectou")
        self.buf += parte

    def _frames(self):
        validos = []
        while True:
            if len(self.buf) < 2:
                break
            b0, b1 = self.buf[0], self.buf[1]
            opcode = b0 & 0x0F
            mascarado = bool(b1 & 0x80)
            n = b1 & 0x7F
            pos = 2
            if n == 126:
                if len(self.buf) < 4:
                    break
                n = struct.unpack(">H", bytes(self.buf[2:4]))[0]
                pos = 4
            elif n == 127:
                if len(self.buf) < 10:
                    break
                n = struct.unpack(">Q", bytes(self.buf[2:10]))[0]
                pos = 10
            if mascarado:
                pos += 4
            if len(self.buf) < pos + n:
                break
            carga = bytes(self.buf[pos:pos + n])
            del self.buf[:pos + n]
            validos.append((opcode, carga))
        return validos

    def _identificar(self):
        self._enviar(2, json.dumps({"op": 2, "d": {
            "token": self.token,
            "intents": self.intents,
            "properties": {"os": "linux", "browser": "atlas-garimpo", "device": "atlas-garimpo"},
        }}))

    def eventos(self, espera=0.3):
        self._tentar_ler(espera)
        saida = []
        for opcode, carga in self._frames():
            if opcode == 1:
                msg = json.loads(carga.decode("utf-8"))
                if msg.get("s") is not None:
                    self.seq = msg["s"]
                op = msg.get("op")
                if op == 10:
                    self.hb = float(msg["d"]["heartbeat_interval"]) / 1000.0
                    self._identificar()
                    self.prox_hb = time.time() + self.hb
                elif op == 0:
                    if msg.get("t") == "READY":
                        self.pronto = True
                        self.bot_id = (msg["d"].get("user") or {}).get("id")
                    saida.append(msg)
                elif op == 1:
                    self._enviar(1, json.dumps(self.seq))
                elif op in (7, 9):
                    raise ConnectionError("gateway pediu reconexao (%s)" % op)
            elif opcode == 8:
                raise ConnectionError("gateway fechou a conexao")
            elif opcode == 9:
                self._enviar(10, carga)
        if self.pronto and time.time() >= self.prox_hb:
            self._enviar(1, json.dumps(self.seq))
            self.prox_hb = time.time() + self.hb
        return saida

    def fechar(self):
        try:
            self._enviar(8, b"")
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass
