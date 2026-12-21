#!/usr/bin/env python3
"""Garimpo — caça promoções em lojas confiáveis e avisa no Discord.

Filtro (regras combinadas):
  - loja confiável e categoria de giro rápido
  - custo total do item dentro do caixa (no máximo 35% do caixa por item)
  - modo demanda (padrão): só produto com saída comprovada (carregador, cabo,
    capinha, fone, fatiador, potes, garrafa térmica etc.); a margem sobre o preço do
    produto varia com a demanda local em Ariquemes (família do produto, lojas na
    cidade e vendas/encalhes reais), frete e entrega local (R$ 8) cobrados à parte;
    exige lucro mínimo de R$ 8 com frete grátis
  - modo revenda: foco amplo sem exigir promoção, pela conta antiga (custo x 1,5)
  - modo promo: exige desconto de pelo menos 30% sobre o preço antigo e preço
    sugerido dentro do teto local (85% do preço antigo)
  - frete grátis confirmado ou "a confirmar": no modo demanda o cartão diz até
    quanto vale pagar de frete (no máximo R$ 5; com caixa pequeno, só se for
    grátis ou até R$ 5) e ofertas com frete grátis confirmado são postadas antes

Uso:
  python garimpo.py buscar [--dry-run] [--limite N]
  python garimpo.py comprar <oferta_id>
  python garimpo.py vender <oferta_id> --valor 52
  python garimpo.py caixa
  python garimpo.py resumo
"""

import argparse
import hashlib
import html
import io
import json
import math
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urljoin, urlparse

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# ---------------------------------------------------------------- constantes
CAIXA_INICIAL = 100.00
LIMITE_ITEM_PCT = 0.35        # regra: no máximo 35% do caixa por item (dividir em produtos baratos)
LIMITE_EXCECAO_PCT = 0.45     # exceção: item de até 45% do caixa, só com frete grátis confirmado e um por vez
ENTREGA_LOCAL = 8.00          # reserva de entrega no 99 (Ariquemes)
FRETE_ESTIMADO = 12.00        # usado só quando o frete grátis não está confirmado
MARGEM_ALVO = 1.50
MARGEM_PISO = 1.30
PISO_DEMANDA_FATOR = 1.25    # piso no modo demanda: preço do produto x 1,25
DESCONTO_MIN = 30             # %
TETO_FATOR = 0.85             # teto local = 85% do preço antigo
MAX_POSTS_POR_RODADA = 10
LUCRO_MIN_LIVRE = 8.00        # lucro mínimo por item na retirada, com frete grátis
LUCRO_MIN_FRETE = 6.00        # lucro mínimo que precisa sobrar depois de um eventual frete
FRETE_MAX_A_CONFIRMAR = 5.00  # frete a confirmar só vale se grátis ou até R$ 5 (caixa pequeno)

CATEGORIAS = [
    "eletronicos-audio-e-video",
    "informatica",
    "smartphones-tablets-e-telefones",
    "utensilios-domesticos",
    "eletroportateis",
    "ferramentas-e-jardim",
    "casa-e-construcao",
    "perfumes-e-beleza",
    "saude-e-higiene",
    "esporte-e-lazer",
    "mochilas-e-malas",
    "brinquedos-e-hobbies",
]
LOJAS = [
    "amazon",
    "mercado-livre",
    "shopee",
    "magazine-luiza",
    "kabum",
    "pichau",
    "casas-bahia",
    "aliexpress",
    "americanas",
    "submarino",
    "extra",
    "ponto-frio",
    "shoptime",
    "fastshop",
    "carrefour",
    "loja-multilaser",
    "compra-certa",
]
LOJAS_CONFIAVEIS = {
    "Amazon": "Amazon",
    "Mercado Livre": "Mercado Livre",
    "Shopee": "Shopee",
    "Magazine Luiza": "Magazine Luiza",
    "KaBuM!": "KaBuM!",
    "Kabum": "KaBuM!",
    "Pichau": "Pichau",
    "Casas Bahia": "Casas Bahia",
    "AliExpress": "AliExpress",
    "Americanas": "Americanas",
    "Submarino": "Submarino",
    "Extra": "Extra",
    "Ponto Frio": "Ponto Frio",
    "Shoptime": "Shoptime",
    "Fast Shop": "Fast Shop",
    "Carrefour": "Carrefour",
    "Multi": "Multilaser",
    "Compra Certa": "Compra Certa",
}

CATEGORIAS_TECH = [
    "eletronicos-audio-e-video",
    "informatica",
    "smartphones-tablets-e-telefones",
]
SUBCATEGORIAS_TECH = [
    "fone-de-ouvido",
    "caixa-de-som",
    "acessorios-smartphones",
    "hardware-perifericos",
    "teclado-mouse",
    "cooler",
    "smartwatch-smartband",
]
TERMOS_FONE = ["fone", "headset", "headphone", "earbud", "earpods", "tws"]
# foco "giro": casa/cozinha, acessórios de celular/PC e assistência técnica
SUBCATEGORIAS_GIRO = [
    "acessorios-smartphones", "hardware-perifericos", "mouse", "mouse-sem-fio", "mouse-gamer",
    "teclado", "teclado-mouse", "teclado-mecanico", "webcam", "roteador-e-repetidor",
    "hd-ssd", "pendrive-cartao-memoria", "memoria-ram", "fone-de-ouvido", "headset",
    "headset-gamer", "caixa-de-som", "caixa-de-som-bluetooth", "smartwatch-smartband",
    "cooler", "acessorios-cozinha", "aparelho-jantar", "talheres", "itens-lavanderia",
    "produtos-de-limpeza",
]
CATEGORIAS_GIRO = [
    "eletronicos-audio-e-video", "informatica", "smartphones-tablets-e-telefones",
    "utensilios-domesticos", "eletroportateis", "casa-e-construcao",
]

TERMOS_TECH = [
    "fone", "headset", "headphone", "earbud", "carregador", "cabo", "adaptador",
    "power bank", "powerbank", "película", "pelicula", "capa", "capinha", "mouse",
    "teclado", "caixa de som", "microfone", "webcam", "hub", "pen drive",
    "cartão de memória", "cartao de memoria", "usb", "hdmi", "suporte", "ring light",
    "carcaça", "carcaca", "tela", "bateria", "alto-falante", "conector", "magsafe",
    "tipo c", "type-c", "lightning", "repetidor", "roteador", "cooler", "tripé", "tripe",
    "fonte", "filtro de linha", "extensão", "extensao", "controle", "gamepad",
    "joystick", "conversor", "dock", "estação de solda", "estacao de solda",
]

TERMOS_ACESSORIOS = [
    "suporte de celular", "suporte para celular", "suporte celular", "suporte veicular",
    "suporte carro", "suporte moto", "suporte de mesa", "ssd", "hd externo", "disco rígido",
    "disco rigido", "memória ram", "memoria ram", "pendrive", "micro sd", "microsd",
    "cartão sd", "cartao sd", "armazenamento",
]
TERMOS_CASA = [
    "organizador", "pote", "hermético", "hermetico", "gancho", "fatiador", "air fryer",
    "garrafa térmica", "garrafa termica", "copo térmico", "copo termico", "escorredor",
    "utensílio", "utensilio",
]
TERMOS_GIRO = list(dict.fromkeys(TERMOS_TECH + TERMOS_ACESSORIOS + TERMOS_CASA))

BASE = "https://www.promobit.com.br"
PELANDO_BASE = "https://www.pelando.com.br"
PECHINCHOU_BASE = "https://www.pechinchou.com.br"
# fontes extras: só subcategorias do nosso foco (mesmas lojas confiáveis)
PECHINCHOU_SUBS_FONE = ["eletronicos/sub/fones-de-ouvido"]
PECHINCHOU_SUBS_TECH = [
    "informatica/sub/acessorios-informatica", "telefonia/sub/acessorios-para-celular",
    "eletronicos/sub/fones-de-ouvido", "eletronicos/sub/smartwatch",
    "eletronicos/sub/som", "games/sub/acessorios-gamer",
]
PECHINCHOU_SUBS_GIRO = PECHINCHOU_SUBS_TECH + [
    "utilidades-domesticas/sub/potes", "utilidades-domesticas/sub/garrafas",
    "utilidades-domesticas/sub/utensilios-domesticos", "utilidades-domesticas/sub/porta-condimentos",
    "eletroportateis/sub/fritadeira-eletrica",
]
PECHINCHOU_MAX_DIAS = 7        # oferta do Pechinchou mais velha que isso é ignorada
PROMOBIT_MAX_DIAS = 3          # oferta do Promobit mais velha que isso é ignorada
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
    "Referer": BASE + "/",
}

DATA_DIR = os.environ.get("GARIMPO_DATA") or os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Jarvis", "garimpo")
CAIXA_FILE = os.path.join(DATA_DIR, "caixa.json")
VISTOS_FILE = os.path.join(DATA_DIR, "vistos.json")
ULTIMA_FILE = os.path.join(DATA_DIR, "ultima_busca.json")
CUPONS_FILE = os.path.join(DATA_DIR, "cupons.json")
DEMANDA_LOCAL_FILE = os.path.join(DATA_DIR, "demanda_local.json")
DISCORD_IDS_FILE = os.path.join(DATA_DIR, "discord_msgs.json")
WEBHOOK_FILE = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Jarvis", "secrets", "discord_promocoes.txt")


# ---------------------------------------------------------------- utilidades
def ler_json(path, default):
    if not os.path.exists(path):
        return default
    with io.open(path, encoding="utf-8") as fh:
        return json.load(fh)


def gravar_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def webhook_url():
    env = os.environ.get("DISCORD_WEBHOOK", "").strip()
    if env:
        return env
    with io.open(WEBHOOK_FILE, encoding="ascii") as fh:
        return fh.read().strip()


def _webhook_base():
    return webhook_url().split("?", 1)[0].rstrip("/")


def discord_post(payload):
    url = _webhook_base() + "?wait=true"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "AtlasGarimpo/1.0 (local)")
    with urllib.request.urlopen(req, timeout=30) as resp:
        corpo = resp.read().decode("utf-8", "replace")
        status = resp.status
    try:
        msg = json.loads(corpo) if corpo else {}
    except Exception:
        msg = {}
    mid = msg.get("id") if isinstance(msg, dict) else None
    if mid:
        ids = ler_json(DISCORD_IDS_FILE, [])
        if not isinstance(ids, list):
            ids = []
        embed = (payload.get("embeds") or [{}])[0] if isinstance(payload, dict) else {}
        ids.append({
            "id": str(mid),
            "canal": msg.get("channel_id") or "",
            "quando": agora(),
            "titulo": (embed.get("title") or payload.get("content") or "")[:120] if isinstance(embed, dict) else "",
        })
        gravar_json(DISCORD_IDS_FILE, ids[-500:])
    return status


def discord_apagar(mid):
    url = "%s/messages/%s" % (_webhook_base(), mid)
    req = urllib.request.Request(url, method="DELETE")
    req.add_header("User-Agent", "AtlasGarimpo/1.0 (local)")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, ""
    except urllib.error.HTTPError as e:
        try:
            corpo = e.read().decode("utf-8", "replace")
        except Exception:
            corpo = ""
        return e.code, corpo[:200]


def caixa_estado():
    st = ler_json(CAIXA_FILE, {"caixa_inicial": CAIXA_INICIAL, "compras": [], "vendas": []})
    comprado = sum(float(c.get("valor", 0)) for c in st.get("compras", []))
    vendido = sum(float(v.get("valor", 0)) for v in st.get("vendas", []))
    disponivel = float(st.get("caixa_inicial", CAIXA_INICIAL)) - comprado + vendido
    reinvestido = vendido - comprado
    return st, disponivel, reinvestido


def moeda(v):
    return ("R$ %.2f" % float(v)).replace(".", ",")


def agora():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------- coleta
def baixar(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", "replace")


def ofertas_da_pagina(html):
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return [], None
    try:
        pp = json.loads(m.group(1))["props"]["pageProps"]
    except Exception:
        return [], None
    out = []
    after = None
    for holder in ("serverOffers", "serverFeaturedOffers"):
        bloco = pp.get(holder)
        if isinstance(bloco, dict):
            out.extend(bloco.get("offers", []) or [])
            if holder == "serverOffers":
                after = bloco.get("after")
        elif isinstance(bloco, list):
            out.extend(bloco)
    return out, after


def tags_texto(oferta):
    tags = oferta.get("offerTags") or []
    nomes = []
    for t in tags:
        if isinstance(t, dict):
            nomes.append(str(t.get("name", "")))
        else:
            nomes.append(str(t))
    return ", ".join(n[2:] if n.startswith("📱") or n.startswith("🔥") else n for n in nomes)


def frete_gratis_confirmado(oferta, tags_str):
    if "frete grátis" in tags_str.lower() or "frete gratis" in tags_str.lower():
        return True
    return False


def _campo_pelando(hb, nome):
    m = re.search(r'"%s":\[0,("(?:[^"\\]|\\.)*"|[0-9.]+|true|false|null)\]' % re.escape(nome), hb)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def _num_preco(txt):
    t = (txt or "").strip()
    if not t:
        return None
    if "," in t:
        return float(t.replace(".", "").replace(",", "."))
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", t):
        return float(t.replace(".", ""))
    return float(t)


def _antigo_pelando(descricao, preco):
    """Preço antigo só quando o anúncio do Pelando declara o valor: 'antes R$ X' ou 'de X por Y' (Y = preço atual)."""
    txt = html.unescape(re.sub(r"<[^>]+>", " ", descricao or ""))
    txt = re.sub(r"\s+", " ", txt).strip()
    if not txt:
        return None
    achados = []
    for m in re.finditer(r"(?<![\dxX] )(?:de|era|antes era)\s+(?:R\$\s*)?(\d[\d.,]*)\s+por\s+(?:R\$\s*)?(\d[\d.,]*)(?![\d.,])", txt, re.I):
        depois = txt[m.end():m.end() + 16].lower()
        if re.match(r"\s*(?:cm|mm|kg|g\b|ml|l\b|litros|polegadas|un\b|unidades|pe[cç]as|anos|meses|dias|horas|min)", depois):
            continue
        try:
            antigo, atual = _num_preco(m.group(1)), _num_preco(m.group(2))
        except Exception:
            continue
        if antigo and atual and abs(atual - preco) <= max(0.02, preco * 0.01) and antigo > preco:
            achados.append(antigo)
    padroes = (
        r"antes\s+(?:era|custava|sa[ií]a|estava)?\s*(?:por\s+)?R\$\s*(\d[\d.,]*)",
        r"(?:pre[cç]o\s+(?:normal|original|de\s+antes)|originalmente)\s*:?\s*(?:era\s+|de\s+|por\s+)?R\$\s*(\d[\d.,]*)",
        r"\bera\s+R\$\s*(\d[\d.,]*)",
    )
    for pat in padroes:
        for m in re.finditer(pat, txt, re.I):
            janela = txt[max(0, m.start() - 35): m.start()].lower()
            if "frete" in janela or re.search(r"\d+\s*[xX]\s*$", janela.strip()):
                continue
            try:
                v = _num_preco(m.group(1))
            except Exception:
                continue
            if v and v > preco:
                achados.append(v)
    return min(achados) if achados else None


def oferta_pelando(pagina, url, slug):
    hb = html.unescape(pagina)
    titulo = _campo_pelando(hb, "title") or ""
    preco = _campo_pelando(hb, "price")
    loja = _campo_pelando(hb, "storeName") or ""
    if not titulo or preco is None or not loja:
        return None
    try:
        preco = float(preco)
    except Exception:
        return None
    antigo = _antigo_pelando(_campo_pelando(hb, "shortDescription") or "", preco)
    return {
        "offerId": "pelando:%s" % slug,
        "offerTitle": titulo,
        "offerPrice": preco,
        "offerOldPrice": antigo or 0,
        "storeName": loja,
        "categoryName": "",
        "offerPhoto": None,
        "offerImage": _campo_pelando(hb, "imageUrl"),
        "offerLink": url,
        "offerTags": [],
        "offerPublished": _campo_pelando(hb, "createdAt") or "",
    }


def coletar_pelando(termos):
    """Ofertas recentes do Pelando no nosso foco; preço antigo só quando o texto do anúncio declara."""
    ofertas, requisicoes, falhas = [], 0, 0
    try:
        xml = baixar(PELANDO_BASE + "/sitemaps/promotions_recent.xml")
        requisicoes += 1
    except Exception:
        return ofertas, requisicoes, 1
    corte = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")
    filtro = termos or TERMOS_GIRO
    alvos = []
    for url, data in re.findall(r"<loc>(.*?)</loc>\s*<lastmod>(.*?)</lastmod>", xml, re.S):
        if data[:10] < corte or "/d/" not in url:
            continue
        slug = url.split("/d/")[-1].strip("/")
        if eh_do_foco(slug.replace("-", " "), filtro):
            alvos.append((url, slug))
    for url, slug in alvos[:60]:
        try:
            pagina = baixar(url)
            requisicoes += 1
            o = oferta_pelando(pagina, url, slug)
            if o:
                ofertas.append(o)
        except urllib.error.HTTPError as e:
            falhas += 1
            if e.code == 403:
                time.sleep(4)
        except Exception:
            falhas += 1
        time.sleep(1.1)
    return ofertas, requisicoes, falhas


def coletar_pechinchou(subs):
    """Ofertas do Pechinchou nas subcategorias do foco; preço antigo, preço e frete vêm estruturados."""
    ofertas, requisicoes, falhas = [], 0, 0
    vistos = set()
    for sub in subs:
        url = "%s/categorias/%s" % (PECHINCHOU_BASE, sub)
        try:
            pagina = baixar(url)
            requisicoes += 1
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', pagina, re.S)
            res = (json.loads(m.group(1))["props"]["pageProps"].get("promos") or {}).get("results") or [] if m else []
            if not m:
                falhas += 1
        except urllib.error.HTTPError as e:
            falhas += 1
            if e.code == 403:
                time.sleep(4)
            time.sleep(1.0)
            continue
        except Exception:
            falhas += 1
            time.sleep(1.0)
            continue
        for o in res:
            oid = o.get("id")
            if not oid or oid in vistos:
                continue
            if (o.get("status") or "") != "ACTIVE" or o.get("is_coupon_bundle") or o.get("redeem_coupon"):
                continue
            loja = (o.get("store") or {}).get("name") or ""
            if loja not in LOJAS_CONFIAVEIS:
                continue
            titulo = (o.get("title") or "").strip()
            if not titulo or titulo.lower().startswith("[regional]"):
                continue
            try:
                preco = float(o.get("price") or 0)
                antigo = float(o.get("old_price") or 0)
            except Exception:
                continue
            if preco <= 0:
                continue
            criado = o.get("created_at") or ""
            if criado:
                try:
                    dt = datetime.fromisoformat(criado)
                    if dt.tzinfo is not None:
                        idade = datetime.now().astimezone() - dt
                    else:
                        idade = datetime.now() - dt
                    if idade.days > PECHINCHOU_MAX_DIAS:
                        continue
                except Exception:
                    pass
            frete = (o.get("freight") or "").lower()
            # só "Frete Grátis todo o Brasil" confirma; assinante/Prime/retirada na loja não confirmam
            tags = [{"name": "Frete grátis"}] if "frete gr" in frete and "todo o brasil" in frete else []
            vistos.add(oid)
            ofertas.append({
                "offerId": "pechinchou:%s" % oid,
                "offerTitle": titulo,
                "offerPrice": preco,
                "offerOldPrice": antigo,
                "storeName": loja,
                "categoryName": sub.split("/")[-1],
                "offerPhoto": None,
                "offerImage": o.get("image"),
                "offerLink": o.get("long_url") or o.get("short_url") or url,
                "offerTags": tags,
                "offerPublished": o.get("created_at") or "",
            })
        time.sleep(0.9)
    return ofertas, requisicoes, falhas


def coletar_externas(foco, termos):
    if foco == "fone":
        subs = PECHINCHOU_SUBS_FONE
    elif foco == "tech":
        subs = PECHINCHOU_SUBS_TECH
    else:
        subs = PECHINCHOU_SUBS_GIRO
    o1, r1, f1 = coletar_pechinchou(subs)
    o2, r2, f2 = coletar_pelando(termos)
    return o1 + o2, r1 + r2, f1 + f2, {"Pechinchou": len(o1), "Pelando": len(o2)}


def coletar(max_paginas_categoria=1, foco="geral"):
    """Varre as fontes conforme o foco.

    foco="tech": subcategorias de assistência técnica, paginando pelo cursor.
    foco="geral": home + categorias de giro rápido + lojas confiáveis.
    """
    vistas = set()
    ofertas = []
    requisicoes = 0
    falhas = 0

    def absorver(html):
        nonlocal falhas
        try:
            lista, after = ofertas_da_pagina(html)
        except Exception:
            falhas += 1
            return None
        for o in lista:
            oid = o.get("offerId")
            if oid and oid not in vistas:
                vistas.add(oid)
                ofertas.append(o)
        return after

    if foco == "giro":
        for sub in SUBCATEGORIAS_GIRO:
            url = "%s/promocoes/%s/s/" % (BASE, sub)
            for alvo in (url, url + "?page=3"):
                try:
                    html = baixar(alvo)
                    requisicoes += 1
                    absorver(html)
                except urllib.error.HTTPError as e:
                    falhas += 1
                    if e.code == 403:
                        time.sleep(4)
                except Exception:
                    falhas += 1
                time.sleep(1.2)
        extras = [BASE + "/"]
        extras += ["%s/promocoes/%s/" % (BASE, c) for c in CATEGORIAS_GIRO]
        extras += ["%s/promocoes/loja/%s/" % (BASE, l) for l in LOJAS]
        for url in extras:
            try:
                html = baixar(url)
                requisicoes += 1
                absorver(html)
            except urllib.error.HTTPError as e:
                falhas += 1
                if e.code == 403:
                    time.sleep(4)
            except Exception:
                falhas += 1
            time.sleep(1.2)
        return ofertas, requisicoes, falhas

    if foco in ("tech", "fone"):
        subcats = ["fone-de-ouvido"] if foco == "fone" else SUBCATEGORIAS_TECH
        for sub in subcats:
            url = "%s/promocoes/%s/s/" % (BASE, sub)
            after = None
            for p in range(max_paginas_categoria):
                alvo = url if not after else "%s?after=%s" % (url, after)
                try:
                    html = baixar(alvo)
                    requisicoes += 1
                    after = absorver(html)
                except urllib.error.HTTPError as e:
                    falhas += 1
                    if e.code == 403:
                        time.sleep(4)
                    break
                except Exception:
                    falhas += 1
                    break
                if not after:
                    break
                time.sleep(1.2)
            # o site serve um lote extra fora da paginação normal (?page=3)
            try:
                html = baixar(url + "?page=3")
                requisicoes += 1
                absorver(html)
            except Exception:
                falhas += 1
            time.sleep(1.2)
        if foco == "tech":
            extras = ["%s/promocoes/%s/" % (BASE, c) for c in CATEGORIAS_TECH]
            extras += ["%s/promocoes/loja/%s/" % (BASE, l) for l in LOJAS]
            for url in extras:
                try:
                    html = baixar(url)
                    requisicoes += 1
                    absorver(html)
                except urllib.error.HTTPError as e:
                    falhas += 1
                    if e.code == 403:
                        time.sleep(4)
                except Exception:
                    falhas += 1
                time.sleep(1.2)
        return ofertas, requisicoes, falhas

    paginas = [BASE + "/"]
    for cat in CATEGORIAS:
        paginas.append("%s/promocoes/%s/" % (BASE, cat))
    for loja in LOJAS:
        paginas.append("%s/promocoes/loja/%s/" % (BASE, loja))

    for url in paginas:
        try:
            html = baixar(url)
            requisicoes += 1
            absorver(html)
        except urllib.error.HTTPError as e:
            falhas += 1
            if e.code == 403:
                time.sleep(4)
        except Exception:
            falhas += 1
        time.sleep(1.2)
    return ofertas, requisicoes, falhas


# ---------------------------------------------------------------- filtro
def eh_cupom_ou_servico(titulo):
    t = titulo.lower()
    proibidos = ("cupom", "cartão", "cartao", "cashback", "assinatura", "plano ", "anuidade", "empréstimo")
    return any(p in t for p in proibidos)


TERMOS_BORDA = {
    "pote": r"\bpotes?\b",
    "tela": r"\btelas?\b",
    "capa": r"\bcapas?\b",
    "fonte": r"\bfontes?\b",
    "dock": r"\bdock(?:ing)?\b",
    "hub": r"\bhub\b",
    "usb": r"\busb\b",
    "mouse": r"\bmouse\b",
}
CABO_CONTEXTO = r"usb|hdmi|tipo[\s-]?c|type[\s-]?c|lightning|carregador|for[çc]a|rede|ethernet|auxiliar|p2\b|p3\b|dados|extens[ãa]o|adaptador|[áa]udio|energia|tomada|micro[\s-]?usb|displayport|\bvga\b|sata"
SUPORTE_CONTEXTO = r"celular|smartphone|telefone|iphone|android|headset|fone|notebook|monitor|mesa|carro|moto|veicular|trip[ée]|microfone|webcam|retr[áa]til|bast[ãa]o|console|controle"
FOCO_BLOQUEIOS = (
    r"\blivros?\b", r"capa\s+dura", r"\bmang[aá]s?\b", r"\bquadrinhos?\b",
    r"\bmartelos?\b", r"\bralos?\b", r"\bdrywall\b", r"\bpara\s+tvs?\b",
    r"\bpilhas?\b", r"\bbaterias\b", r"\bcr20\d{2}\b",
    r"\blumin[aá]rias?\b", r"\bl[aâ]mpadas?\b", r"\blanternas?\b",
    r"\bcapacete\b", r"capa\s+(?:de\s+)?(?:sof[aá]|colch[aã]o|edredom|almofada|chuva|cadeira|mesa|volante|estepe)\b",
    r"\btela\s+(?:de\s+)?(?:arame|galinheiro|mosquiteira|sombrite|pintura|pintar)\b",
    r"\bfaqueiros?\b",
    r"\balicates?\b", r"\bserrotes?\b", r"\bfuradeiras?\b", r"\bparafusadeiras?\b",
    r"\benxadas?\b", r"\bmachad[oa]s?\b", r"\bro[çc]adeiras?\b", r"\besmerilhadeiras?\b",
)

# Modo demanda: só produtos com saída comprovada (mais vendidos no Mercado Livre/Shopee)
# e margem que varia com a demanda local de Ariquemes (lojas e assistências da cidade,
# ranking de vendas online e, depois, as vendas e os encalhes registrados no negócio).
DEMANDA_PADROES = [
    # (familia, padrao)
    ("carregador", r"carregador.*(turbo|r[aá]pido|super|25w|30w|45w|65w|20w|usb|tipo[\s-]?c|type[\s-]?c)|carregador de tomada|carregador veicular|tomada (com |de )?usb"),
    ("cabo", r"\bcabos?\b.*(usb|tipo[\s-]?c|type[\s-]?c|lightning|dados|turbo|60w)|cabo carregador"),
    ("capa", r"\b(capa|capinha|case)\b.*(iphone|samsung|galaxy|motorola|moto|xiaomi|redmi|celular|magsafe)|pel[ií]cula.*(iphone|samsung|celular|3d|vidro)"),
    ("fone", r"\bfones?\b|\bheadset\b|\bearbuds?\b|\btws\b"),
    ("powerbank", r"carplay|\bpower\s*bank\b|carregador port[aá]til"),
    ("suporte", r"suporte.*(celular|smartphone|iphone|carro|moto|veicular)"),
    ("periferico", r"\bmouse\b(?!\s*pad)|\bteclado\b|\bwebcam\b"),
    ("hub", r"\bhub\b.*usb|adaptador.*(usb|tipo[\s-]?c|type[\s-]?c|multiporta)|adaptador wi-?fi"),
    ("filtro", r"filtro de linha|extens[aã]o.*(tomada|usb|el[eé]trica)"),
    ("game", r"placa de captura|\bcontrole\b.*(xbox|playstation|\bps[345]\b|\bpc\b|sem fio)|\bgamepad\b"),
    ("fatiador", r"fatiador|mandolina|processador.*(alho|legume)"),
    ("potes", r"\bpotes?\b|\bmarmita\b|porta[- ]?(temperos?|condimentos?)"),
    ("termica", r"garrafa t[eé]rmica|copo t[eé]rmico|garrafa.*inox"),
    ("organizador", r"organizador.*(gaveta|arm[aá]rio|cozinha|colmeia|guarda)|colmeia organizadora|bandeja.*bambu|escorredor"),
]
DEMANDA_BLOQUEIOS = (
    r"\bsuporte\s+(de\s+)?(headset|fone|controle|mouse)\b",
)

# Demanda local em Ariquemes (medida em 21/12/2026 no Google Maps: lojas e assistências
# da cidade) + ranking de vendas online. O fator de venda sai do nível de demanda e é
# ajustado sozinho pelas vendas e pelos encalhes registrados (arquivo demanda_local.json).
DEMANDA_NIVEIS = {
    "alta": 1.70,
    "media_alta": 1.60,
    "media": 1.50,
    "baixa": 1.40,
}
DEMANDA_PRIORIDADE = {"alta": 1, "media_alta": 2, "media": 2, "baixa": 3}
DEMANDA_ROTULO_NIVEL = {"alta": "alta", "media_alta": "média-alta", "media": "média", "baixa": "baixa"}
DEMANDA_FAMILIAS = {
    "carregador": {"categoria": "celular", "rotulo": "Carregador/cabo", "nivel": "alta", "lojas_locais": 14,
                   "motivo": "14 lojas e assistências de celular em Ariquemes; carregador turbo é campeão de vendas online"},
    "cabo": {"categoria": "celular", "rotulo": "Cabo USB-C", "nivel": "alta", "lojas_locais": 14,
             "motivo": "as mesmas lojas de acessório vendem cabo; cabo USB-C tem saída constante"},
    "capa": {"categoria": "celular", "rotulo": "Capa/película", "nivel": "alta", "lojas_locais": 14,
             "motivo": "10+ lojas de capinha em Ariquemes (Império, Rei, Ponto, Premium, Majé, Sr. iPhone); capa anti-shock com +50 mil vendidos online"},
    "fone": {"categoria": "celular", "rotulo": "Fone/headset", "nivel": "alta", "lojas_locais": 14,
             "motivo": "quase toda loja/assistência vende fone; fones TWS com dezenas de milhares de avaliações online"},
    "powerbank": {"categoria": "celular", "rotulo": "Power bank/CarPlay", "nivel": "alta", "lojas_locais": 14,
                  "motivo": "acessório de celular com procura em cidade de porte médio; poucas lojas locais oferecem"},
    "suporte": {"categoria": "celular", "rotulo": "Suporte de celular", "nivel": "media_alta", "lojas_locais": 14,
                "motivo": "uso no carro e na moto é comum na região; 14 lojas de acessório concorrendo"},
    "periferico": {"categoria": "pc", "rotulo": "Mouse/teclado/webcam", "nivel": "media", "lojas_locais": 8,
                   "motivo": "assistências de informática (ON Tech, Introtech, Conserta Smart) e 37 empresas ativas do setor; balcão de periféricos é menor"},
    "hub": {"categoria": "pc", "rotulo": "Hub/adaptador", "nivel": "media", "lojas_locais": 8,
            "motivo": "assistências de informática atendem, mas vitrine de acessório é pequena"},
    "filtro": {"categoria": "pc", "rotulo": "Filtro de linha/extensão", "nivel": "media", "lojas_locais": 8,
               "motivo": "vendido em informática e utilidades; saída constante em casa e escritório"},
    "game": {"categoria": "assistencia", "rotulo": "Controle/game", "nivel": "media", "lojas_locais": 8,
             "motivo": "ON Tech vende vídeo games e assistência; procura pontual"},
    "fatiador": {"categoria": "casa", "rotulo": "Fatiador/mandolina", "nivel": "media", "lojas_locais": 4,
                 "motivo": "só 3–4 lojas de utilidades domésticas em Ariquemes (Top Utilidades, Casa Bella, Mundo das Utilidades, Mult-Lar); fatiador inox tem +62 mil avaliações online"},
    "potes": {"categoria": "casa", "rotulo": "Potes/marmita", "nivel": "media", "lojas_locais": 4,
              "motivo": "3–4 lojas de utilidades domésticas; potes herméticos vendem bem online, concorrência local fraca"},
    "termica": {"categoria": "casa", "rotulo": "Garrafa/copo térmico", "nivel": "media", "lojas_locais": 4,
                "motivo": "3–4 lojas de utilidades; garrafa térmica inox 500 ml é top vendedor online"},
    "organizador": {"categoria": "casa", "rotulo": "Organizador", "nivel": "baixa", "lojas_locais": 4,
                    "motivo": "poucas lojas de utilidades; organizador vende online, mas procura local é menor"},
}
DEMANDA_AJUSTE_POR_VENDA = 0.02
DEMANDA_AJUSTE_VENDA_ABAIXO = -0.03
DEMANDA_AJUSTE_ENCALHE = -0.02
DEMANDA_AJUSTE_MIN = -0.15
DEMANDA_AJUSTE_MAX = 0.15
DEMANDA_FATOR_MIN = 1.30
DEMANDA_FATOR_MAX = 1.85
DEMANDA_DIAS_ENCALHE = 14


def _termina_90(valor):
    return round(max(0.0, math.ceil(valor) - 0.10), 2)


def _info_demanda_padrao(nome):
    info = DEMANDA_FAMILIAS[nome]
    return {
        "rotulo": info["rotulo"],
        "categoria": info["categoria"],
        "nivel": info["nivel"],
        "lojas_locais": info["lojas_locais"],
        "motivo": info["motivo"],
        "fator_base": DEMANDA_NIVEIS[info["nivel"]],
        "ajuste": 0.0,
        "vendas": 0,
        "encalhes": 0,
    }


def demanda_indice(gravar=True):
    ind = ler_json(DEMANDA_LOCAL_FILE, None)
    if not isinstance(ind, dict) or not isinstance(ind.get("familias"), dict):
        ind = {
            "cidade": "Ariquemes/RO",
            "atualizado": agora(),
            "origem": "medição local (Google Maps, 21/12/2026) + ranking de vendas online (Mercado Livre/Shopee)",
            "familias": {nome: _info_demanda_padrao(nome) for nome in DEMANDA_FAMILIAS},
        }
        if gravar:
            gravar_json(DEMANDA_LOCAL_FILE, ind)
        return ind
    mudou = False
    if not ind.get("cidade"):
        ind["cidade"] = "Ariquemes/RO"
        mudou = True
    for nome in DEMANDA_FAMILIAS:
        if nome not in ind["familias"]:
            ind["familias"][nome] = _info_demanda_padrao(nome)
            mudou = True
        else:
            info = ind["familias"][nome]
            padrao = _info_demanda_padrao(nome)
            for campo in ("rotulo", "categoria", "nivel", "lojas_locais", "motivo", "fator_base"):
                if info.get(campo) in (None, ""):
                    info[campo] = padrao[campo]
                    mudou = True
            if info.get("ajuste") is None:
                info["ajuste"] = 0.0
                mudou = True
    if mudou and gravar:
        gravar_json(DEMANDA_LOCAL_FILE, ind)
    return ind


def fator_demanda(familia, indice=None):
    ind = indice or demanda_indice(gravar=False)
    info = (ind.get("familias") or {}).get(familia) or {}
    base = info.get("fator_base")
    if base is None:
        base = DEMANDA_NIVEIS.get(info.get("nivel") or "media", 1.50)
    fator = float(base) + float(info.get("ajuste") or 0.0)
    return round(max(DEMANDA_FATOR_MIN, min(DEMANDA_FATOR_MAX, fator)), 2)


def _ajustar_familia(familia, delta, contar_venda=False, contar_encalhe=False):
    if not familia or familia not in DEMANDA_FAMILIAS:
        return None
    ind = demanda_indice()
    info = ind["familias"].setdefault(familia, _info_demanda_padrao(familia))
    base = float(info.get("fator_base") or DEMANDA_NIVEIS.get(info.get("nivel") or "media", 1.50))
    atual = float(info.get("ajuste") or 0.0)
    novo = max(DEMANDA_AJUSTE_MIN, min(DEMANDA_AJUSTE_MAX, round(atual + delta, 2)))
    novo = max(novo, round(DEMANDA_FATOR_MIN - base, 2))
    novo = min(novo, round(DEMANDA_FATOR_MAX - base, 2))
    if contar_venda:
        info["vendas"] = int(info.get("vendas") or 0) + 1
    if contar_encalhe:
        info["encalhes"] = int(info.get("encalhes") or 0) + 1
    info["ajuste"] = round(novo, 2)
    info["atualizado"] = agora()
    gravar_json(DEMANDA_LOCAL_FILE, ind)
    return fator_demanda(familia, ind)


def aplicar_encalhes():
    """Compra aberta há mais de DEMANDA_DIAS_ENCALHE puxa o fator da família para baixo (uma vez por compra)."""
    st = ler_json(CAIXA_FILE, {"caixa_inicial": CAIXA_INICIAL, "compras": [], "vendas": []})
    mudou = False
    for c in st.get("compras", []):
        if c.get("vendida_em") or c.get("encalhe_contado"):
            continue
        try:
            dt = datetime.strptime(c.get("data", ""), "%Y-%m-%d %H:%M")
        except Exception:
            continue
        if (datetime.now() - dt).total_seconds() / 86400 >= DEMANDA_DIAS_ENCALHE:
            c["encalhe_contado"] = True
            mudou = True
            fam = c.get("familia") or familia_demanda(c.get("titulo") or "")
            _ajustar_familia(fam, DEMANDA_AJUSTE_ENCALHE, contar_encalhe=True)
    if mudou:
        gravar_json(CAIXA_FILE, st)


def categoria_demanda(titulo):
    t = (titulo or "").lower()
    if any(re.search(p, t) for p in DEMANDA_BLOQUEIOS):
        return None
    for familia, padrao in DEMANDA_PADROES:
        if re.search(padrao, t):
            return familia
    return None


def eh_do_foco(titulo, termos):
    if not termos:
        return True
    t = titulo.lower()
    if any(re.search(p, t) for p in FOCO_BLOQUEIOS):
        return False
    for termo in termos:
        if termo == "cabo":
            if re.search(r"\bcabos?\b", t) and re.search(CABO_CONTEXTO, t):
                return True
            continue
        if termo == "suporte":
            if re.search(r"\bsuportes?\b", t) and re.search(SUPORTE_CONTEXTO, t):
                return True
            continue
        if termo == "controle":
            if re.search(r"\bcontroles?\b", t) and re.search(
                    r"gamer|gamepad|joystick|console|playstation|\bps[345]\b|\bxbox\b|nintendo|switch|\bpc\b|usb|bluetooth|sem fio|celular|android|ios", t):
                return True
            continue
        pad = TERMOS_BORDA.get(termo)
        if pad:
            if re.search(pad, t):
                return True
        elif termo in t:
            return True
    return False


LINK_CAMINHO_RUIM = re.compile(
    r"(?:^|/)(?:social|lists?|perfil|perfis|profile|profiles|usuarios?|users?|search|busca|"
    r"login|entrar|cadastro|register|cart|carrinho|checkout|account-verification)(?:/|$)", re.I)


def _link_ml_produto(url):
    """True se a URL for página de produto do Mercado Livre (não perfil, lista ou home)."""
    p = urlparse(url)
    host = p.netloc.lower()
    if not (host == "mercadolivre.com.br" or host.endswith(".mercadolivre.com.br")):
        return False
    caminho = p.path or "/"
    if not re.search(r"/p/MLB\d{5,}|/up/MLBU\d{4,}|/MLB-?\d{6,}", caminho, re.I):
        return False
    if re.search(r"/social(?:/|$)", caminho, re.I):
        return False
    return True


def _link_destino_ok(final, status):
    """Confere o endereço final depois de seguir os redirecionamentos."""
    pf = urlparse(final)
    if pf.scheme not in ("http", "https"):
        return False
    hostf = pf.netloc.lower()
    caminhof = pf.path or "/"
    if hostf.endswith("meli.la") or LINK_CAMINHO_RUIM.search(caminhof):
        return False
    if "mercadolivre.com" in hostf:
        return _link_ml_produto(final)
    if hostf.endswith("magazinevoce.com.br"):
        # vitrine da loja e /<perfil>/; produto tem /p/<id>
        return "/p/" in caminhof.lower()
    if hostf.endswith("amazon.com.br") or hostf.endswith("amazon.com"):
        return bool(re.search(r"/(?:dp|gp/product|gp/aw/d)/[A-Z0-9]{10}", caminhof, re.I))
    if caminhof in ("", "/"):
        return False
    if status >= 400:
        return False
    return True


def link_confirmado(url, timeout=15):
    """Confere o link antes de postar o cartão.
    - Promobit/Pelando: só aceita endereço de página de oferta da própria fonte
      (a oferta foi lida pelo coletor dessa mesma página).
    - Loja: segue redirecionamentos (inclusive encurtadores) e exige que o destino
      final seja uma página de produto; perfil social, lista, busca, login, home
      ou vitrine derruba o cartão."""
    alvo = (url or "").strip()
    if not alvo.lower().startswith(("http://", "https://")):
        return False
    p0 = urlparse(alvo)
    host0 = p0.netloc.lower()
    caminho0 = p0.path or "/"
    if host0.endswith("promobit.com.br"):
        return bool(re.match(r"^/oferta/[a-z0-9][a-z0-9-]*-\d+/?$", caminho0, re.I))
    if host0.endswith("pelando.com.br"):
        return bool(re.match(r"^/d/[a-z0-9][a-z0-9-]{4,}/?$", caminho0, re.I))
    if LINK_CAMINHO_RUIM.search(caminho0) or host0.endswith("meli.la"):
        return False
    try:
        req = urllib.request.Request(alvo, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final = resp.geturl()
            status = resp.status
            resp.read(1024)
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400 and e.headers.get("Location"):
            final = urljoin(alvo, e.headers.get("Location"))
            status = e.code
        else:
            return False
    except Exception:
        return False
    # páginas de verificação de bot: desembrulha o destino real
    for _ in range(3):
        pf = urlparse(final)
        qs = parse_qs(pf.query)
        if "account-verification" in pf.path and qs.get("go"):
            final = qs["go"][0]
            status = 200
        elif "az-request-verify" in pf.path and qs.get("url"):
            final = qs["url"][0]
            status = 200
        else:
            break
    return _link_destino_ok(final, status)


def chave_produto(titulo, preco):
    """Chave para não postar o mesmo produto duas vezes quando aparece em fontes diferentes."""
    t = unicodedata.normalize("NFKD", (titulo or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"^\s*\[[^\]]*\]\s*", "", t)
    t = re.sub(r"[^a-z0-9]+", " ", t).strip()
    try:
        p = "%.2f" % float(preco)
    except Exception:
        p = str(preco)
    return "produto:" + hashlib.md5(("%s|%s" % (t, p)).encode("utf-8")).hexdigest()[:16]


def _cupom_da_oferta(oferta):
    """Código de cupom que o próprio anúncio indica (campo offerCoupon dos sites de oferta)."""
    cod = str(oferta.get("offerCoupon") or "").strip()
    if re.fullmatch(r"[A-Za-z0-9._-]{3,30}", cod):
        return cod.upper()
    return None


def avaliar(oferta, caixa_disponivel, termos=None, modo="demanda", cupom=None):
    """Devolve dict com números se passar no filtro, ou None com motivo.
    modo="demanda" (padrão): só produto com saída comprovada; venda realista sobre o preço do produto.
    modo="revenda": foco amplo, sem exigir promoção, com a conta antiga de custo x 1,5.
    modo="promo": exige desconto mínimo sobre o preço antigo e preço sugerido no teto.
    Quando há cupom aplicável, a conta toda (limite do caixa, lucro, margem e preço sugerido)
    usa o preço com cupom; o preço de vitrine fica guardado em preco_loja."""
    try:
        preco_loja = float(oferta.get("offerPrice") or 0)
        antigo = float(oferta.get("offerOldPrice") or 0)
    except Exception:
        return None, "preço inválido"
    titulo = (oferta.get("offerTitle") or "").strip()
    if not titulo:
        return None, "sem título"
    if not eh_do_foco(titulo, termos):
        return None, "fora do foco"
    if preco_loja <= 0.01:
        return None, "serviço/cupom"
    if eh_cupom_ou_servico(titulo):
        return None, "cupom/serviço"
    status = (oferta.get("offerStatusName") or "").upper()
    if status == "FINISHED":
        return None, "oferta encerrada"
    publicado = oferta.get("offerPublished") or ""
    if oferta.get("offerStatusName") is not None and publicado:
        try:
            dt_pub = datetime.strptime(str(publicado)[:19], "%Y-%m-%dT%H:%M:%S")
            if datetime.now() - dt_pub > timedelta(days=PROMOBIT_MAX_DIAS):
                return None, "oferta antiga"
        except Exception:
            pass
    preco = round(preco_loja, 2)
    cupom = dict(cupom) if cupom else None
    if cupom:
        regra_cp = " ".join([cupom.get("titulo") or "", cupom.get("em") or "", cupom.get("instrucoes") or ""])
        com_cupom = valor_com_cupom(preco_loja, cupom.get("curto") or cupom.get("titulo"), regra_cp)
        if com_cupom is None or com_cupom <= 0.01 or com_cupom >= preco_loja:
            cupom = None
        else:
            preco = round(com_cupom, 2)
    tem_antigo = antigo > preco_loja
    desconto = 0.0
    if tem_antigo:
        desconto = oferta.get("offerDiscontPercentage")
        if desconto is None:
            desconto = (antigo - preco_loja) / antigo * 100
        desconto = float(desconto)
        if desconto <= 0:
            desconto = (antigo - preco_loja) / antigo * 100
    if modo == "promo":
        if not tem_antigo:
            return None, "sem preço antigo"
        if desconto < DESCONTO_MIN:
            return None, "desconto baixo (%.0f%%)" % desconto

    loja = oferta.get("storeName") or ""
    if loja not in LOJAS_CONFIAVEIS:
        return None, "loja fora da lista"

    limite_item = caixa_disponivel * LIMITE_ITEM_PCT
    limite_excecao = caixa_disponivel * LIMITE_EXCECAO_PCT
    if preco > limite_excecao:
        return None, "acima do limite do caixa"

    tags = tags_texto(oferta)
    frete_gratis = frete_gratis_confirmado(oferta, tags)
    excecao = preco > limite_item
    if excecao and not frete_gratis:
        return None, "acima de 35% sem frete confirmado"
    frete = 0.0 if frete_gratis else FRETE_ESTIMADO

    if modo == "demanda":
        familia = categoria_demanda(titulo)
        if not familia:
            return None, "sem demanda comprovada"
        meta = DEMANDA_FAMILIAS.get(familia, {})
        nivel = meta.get("nivel", "media")
        fator_venda = fator_demanda(familia)
        sugerido = _termina_90(preco * fator_venda)
        piso = _termina_90(preco * PISO_DEMANDA_FATOR)
        lucro_livre = round(sugerido - preco, 2)
        if lucro_livre < LUCRO_MIN_LIVRE:
            return None, "lucro baixo (R$ %.2f)" % lucro_livre
        max_frete = round(lucro_livre - LUCRO_MIN_FRETE, 2)
        if max_frete <= 0:
            return None, "frete come a margem"
        if not frete_gratis:
            if max_frete < FRETE_MAX_A_CONFIRMAR:
                return None, "frete a confirmar sem folga para R$ 5"
            max_frete = FRETE_MAX_A_CONFIRMAR
        custo_total = round(preco + frete, 2)
        teto = None
        margem = lucro_livre
        demanda = meta.get("categoria") or "giro"
        prioridade = DEMANDA_PRIORIDADE.get(nivel, 2)
        familia_venda = familia
        demanda_nivel = nivel
        demanda_rotulo = meta.get("rotulo") or familia
        demanda_motivo = meta.get("motivo") or ""
        max_frete = None if frete_gratis else max_frete
    else:
        custo_total = round(preco + frete + ENTREGA_LOCAL, 2)
        sugerido = round(custo_total * MARGEM_ALVO, 2)
        piso = round(custo_total * MARGEM_PISO, 2)
        teto = round(antigo * TETO_FATOR, 2) if tem_antigo else None
        if modo == "promo" and sugerido > teto:
            return None, "preço sugerido acima do teto"
        margem = round(sugerido - custo_total, 2)
        demanda = None
        prioridade = None
        max_frete = None
        familia_venda = None
        demanda_nivel = None
        demanda_rotulo = None
        demanda_motivo = None
        fator_venda = None

    cupom_obrigatorio = bool(cupom) and avaliar(
        oferta, caixa_disponivel, termos, modo=modo, cupom=None)[0] is None

    return {
        "offerId": oferta.get("offerId"),
        "codigo": str(oferta.get("offerId") or "").split(":")[-1],
        "titulo": titulo,
        "loja": loja,
        "preco": round(preco, 2),
        "preco_loja": round(preco_loja, 2),
        "cupom": cupom,
        "cupom_obrigatorio": cupom_obrigatorio,
        "cupom_oferta": _cupom_da_oferta(oferta),
        "preco_antigo": round(antigo, 2) if tem_antigo else None,
        "desconto": round(desconto),
        "modo": modo,
        "demanda": demanda,
        "familia": familia_venda,
        "demanda_nivel": demanda_nivel,
        "demanda_rotulo": demanda_rotulo,
        "demanda_motivo": demanda_motivo,
        "fator_venda": fator_venda,
        "prioridade": prioridade,
        "max_frete": max_frete,
        "frete_gratis": frete_gratis,
        "frete": frete,
        "entrega": ENTREGA_LOCAL,
        "custo_total": round(custo_total, 2),
        "piso": piso,
        "sugerido": sugerido,
        "teto": teto,
        "margem": margem,
        "categoria": oferta.get("categoryName") or "",
        "foto": (oferta.get("offerImage") or (("https://i.promobit.com.br/268" + oferta.get("offerPhoto")) if oferta.get("offerPhoto") else None)),
        "link": (oferta.get("offerLink") or ("%s/oferta/%s/" % (BASE, oferta.get("offerSlug") or ""))),
        "tags": tags,
        "excecao_caixa": excecao,
        "publicada": oferta.get("offerPublished") or "",
    }, None


def cartao(oferta, placar=None):
    codigo = oferta.get("codigo", str(oferta.get("offerId") or "").split(":")[-1])
    if oferta.get("modo") == "demanda":
        rotulo_cat = {"celular": "celular", "pc": "PC", "assistencia": "assistência técnica",
                      "casa": "casa/cozinha"}.get(oferta.get("demanda"), "giro")
        nivel_txt = DEMANDA_ROTULO_NIVEL.get(oferta.get("demanda_nivel") or "",
                                             oferta.get("demanda_nivel") or "média")
        rotulo_fam = oferta.get("demanda_rotulo") or oferta.get("familia") or rotulo_cat
        fator = oferta.get("fator_venda")
        preco_loja = round(float(oferta.get("preco_loja", oferta["preco"])), 2)
        preco_efetivo = round(float(oferta["preco"]), 2)
        if oferta.get("preco_antigo") and oferta.get("desconto"):
            preco_txt = "%s (de %s, -%d%%)" % (moeda(preco_loja), moeda(oferta["preco_antigo"]), oferta["desconto"])
        else:
            preco_txt = "%s (preço de mercado)" % moeda(preco_loja)
        if oferta.get("frete_gratis"):
            frete_txt = "grátis confirmado"
        else:
            frete_txt = "a confirmar — comprar só se grátis ou até %s (garante %s de lucro)" % (
                moeda(oferta.get("max_frete") or 0), moeda(LUCRO_MIN_FRETE))
        demanda_txt = "**%s** — %s (%s)" % (nivel_txt, rotulo_fam, rotulo_cat)
        if oferta.get("demanda_motivo"):
            demanda_txt += " · " + oferta["demanda_motivo"]
        margem_pct = ("%d%% sobre o produto" % round((fator - 1) * 100)) if fator else ""
        campos = [
            {"name": "Loja", "value": oferta["loja"], "inline": True},
            {"name": "Demanda local (Ariquemes)", "value": demanda_txt, "inline": False},
            {"name": "Preço na loja", "value": preco_txt, "inline": False},
        ]
        if preco_loja != preco_efetivo:
            obs = "a conta de caixa e margem usa este valor"
            if oferta.get("cupom_obrigatorio"):
                obs = "só fecha a conta com o cupom aplicado no carrinho"
            campos.append({"name": "Preço com cupom (usado na conta)", "value": "**%s** — %s" % (moeda(preco_efetivo), obs), "inline": False})
        campos += [
            {"name": "Venda sugerida (retirada)", "value": "**%s** — sobra %s%s" % (
                moeda(oferta["sugerido"]), moeda(oferta["margem"]),
                (" (margem alvo %s)" % margem_pct) if margem_pct else ""), "inline": False},
            {"name": "Piso (retirada)", "value": "%s — abaixo disso não vale" % moeda(oferta["piso"]), "inline": True},
            {"name": "Entrega local", "value": "+ %s (opcional, cobrar do cliente)" % moeda(oferta["entrega"]), "inline": True},
            {"name": "Frete até você", "value": frete_txt, "inline": False},
            {"name": "Código", "value": "`%s`" % codigo, "inline": False},
        ]
    else:
        if oferta.get("preco_antigo") and oferta.get("desconto"):
            desconto_txt = "%d%% (de %s)" % (oferta["desconto"], moeda(oferta["preco_antigo"]))
        else:
            desconto_txt = "sem promoção (preço normal)"
        preco_loja = round(float(oferta.get("preco_loja", oferta["preco"])), 2)
        preco_efetivo = round(float(oferta["preco"]), 2)
        produto_txt = moeda(preco_efetivo)
        if preco_loja != preco_efetivo:
            produto_txt += " com cupom (de %s)" % moeda(preco_loja)
        if oferta.get("frete", 0) > 0:
            custo_txt = "%s (produto %s + frete %s + entrega %s)" % (
                moeda(oferta["custo_total"]), produto_txt, moeda(oferta["frete"]), moeda(oferta["entrega"]))
        else:
            custo_txt = "%s (produto %s + entrega %s)" % (
                moeda(oferta["custo_total"]), produto_txt, moeda(oferta["entrega"]))
        teto = oferta.get("teto")
        if teto and teto >= oferta["sugerido"]:
            piso_teto = {"name": "Piso / teto", "value": "%s / %s" % (moeda(oferta["piso"]), moeda(teto)), "inline": False}
        else:
            piso_teto = {"name": "Piso (mínimo)", "value": "%s — sobra mínima de %s" % (
                moeda(oferta["piso"]), moeda(round(oferta["piso"] - oferta["custo_total"], 2))), "inline": False}
        campos = [
            {"name": "Loja", "value": oferta["loja"], "inline": True},
            {"name": "Desconto", "value": desconto_txt, "inline": True},
            {"name": "Frete até você", "value": "grátis" if oferta["frete_gratis"] else "a confirmar (reserva %s)" % moeda(oferta["frete"]), "inline": True},
            {"name": "Custo total", "value": custo_txt, "inline": False},
            {"name": "Preço sugerido", "value": "**%s** — sobra %s" % (moeda(oferta["sugerido"]), moeda(oferta["margem"])), "inline": False},
            piso_teto,
            {"name": "Código", "value": "`%s`" % codigo, "inline": False},
        ]
    if oferta.get("excecao_caixa"):
        campos.append({"name": "Exceção de caixa", "value": "item acima de 35% do caixa: comprar um só, frete grátis confirmado", "inline": False})
    cp = oferta.get("cupom")
    if cp:
        regra = cp.get("curto") or cp.get("titulo") or "cupom da loja"
        ate = (" (até %s)" % cp["ate"][:10]) if cp.get("ate") else ""
        campos.append({"name": "Cupom", "value": "**%s** — %s%s" % (cp["codigo"], regra, ate), "inline": False})
        if cp.get("instrucoes"):
            campos.append({"name": "Regra do cupom", "value": cp["instrucoes"][:300], "inline": False})
        if oferta.get("cupom_obrigatorio"):
            campos.append({"name": "Atenção", "value": "sem o cupom o preço de %s não fecha a conta; aplicar o cupom no carrinho e conferir o valor antes de pagar" % moeda(preco_loja), "inline": False})
    cod_oferta = oferta.get("cupom_oferta")
    if cod_oferta and (not cp or str(cp.get("codigo") or "").upper() != str(cod_oferta).upper()):
        campos.append({"name": "Cupom da oferta", "value": "`%s` — código indicado no anúncio; conferir o valor no carrinho" % cod_oferta, "inline": False})
    rodape = "Garimpo — margem pela demanda local de Ariquemes" if oferta.get("modo") == "demanda" else "Garimpo — passou no filtro"
    embed = {
        "title": oferta["titulo"][:250],
        "url": oferta["link"],
        "color": 15105570,
        "fields": campos,
        "footer": {"text": rodape + ((" | %s" % placar) if placar else "")},
        "timestamp": datetime.utcnow().isoformat() + "Z",
    }
    if oferta.get("foto"):
        embed["thumbnail"] = {"url": oferta["foto"]}
    return {
        "username": "Atlas | Promoções",
        "embeds": [embed],
    }


# ---------------------------------------------------------------- cupons
STOPWORDS = {
    "para", "com", "sem", "produto", "produtos", "loja", "lojas", "desconto", "cupom",
    "cupons", "usando", "compre", "novo", "nova", "mais", "toda", "todos", "todas",
    "pelo", "pela", "dos", "das", "uma", "por", "que", "aplicar", "aproveite", "off",
    "apenas", "acima", "varios", "varias", "selecionados", "selecionadas",
    "oferece", "site", "todo", "suas", "compras", "ganhe", "economize", "use",
    "aplique", "resgate", "seu", "sua", "itens", "item", "primeira", "compra",
    "link", "carrinho", "codigo", "garanta", "promobit", "natal", "black", "friday",
    "promocional", "valido", "valida", "validas", "validos", "disponibilidade",
    "sujeito", "limitado", "limite", "minimo", "minima", "maximo", "maxima", "valor",
    "pedido", "pedidos", "forma", "pagamento", "pix", "frete", "saiba", "confira",
    "regras", "regulamento", "participar", "participantes", "participam", "elegivel",
    "elegiveis", "exclusivo", "exclusiva", "exclusivos", "exclusivas", "brasil",
    "finalizar", "checkout", "app", "aplicativo", "aplicando", "aplicado", "aplicavel",
    "partir", "ate", "entre", "sobre", "cada", "pode", "ser", "sao", "nao", "nas",
    "nos", "num", "numa", "outros", "outras", "outro", "outra", "mesmo", "mesma",
    "conforme", "durante", "periodo", "dentro", "somente", "exceto", "alem", "tambem",
    "quando", "onde", "como", "menos", "muito", "pouco", "promocionais", "ganhar",
    "garantir", "economizar", "usar", "utilizar", "aproveitar", "selecao",
    "selecionado", "selecionada", "variados", "variadas", "online", "tenha", "obtenha",
    "concede", "faca", "veja", "voce", "lista", "completa", "mercadorias", "ofertas",
    "especial", "melhores", "tempo", "geracao", "ultima", "adicionais", "consulte",
    "abaixo", "pelos", "pelas", "este", "esta", "estes", "estas", "isso", "esse",
    "essa", "esses", "essas", "aquele", "aquela", "primeiro", "segunda", "segundo",
    "for", "the", "and", "you", "seus", "disponivel", "disponiveis", "unidades",
    "unidade", "vendidos", "vendido", "entregues", "entregue", "parceiras", "parceiros",
    "limitada", "limitadas", "momento", "divulgacao", "atingir", "excluido",
    "foi", "era", "tem", "ter", "ver", "ele", "ela", "mas", "aos", "new", "all",
    "any", "aqui", "tudo", "bem", "sob", "dia", "dias", "ano", "mes", "meses",
    "hora", "horas", "min", "max", "rs", "eh", "ja", "so", "la", "no", "na", "de",
    "do", "da", "em", "ao", "os", "as", "um", "ou", "se", "me", "te",
}


def _radical(t):
    """Normaliza plural simples para casar 'fonte/fontes', 'monitor/monitores', 'ssd/ssds'."""
    if len(t) > 6 and t.endswith("ores"):
        return t[:-4] + "or"
    if len(t) > 5:
        if t.endswith("oes") or t.endswith("aes"):
            return t[:-3] + "ao"
        if t.endswith("ais"):
            return t[:-3] + "al"
        if t.endswith("eis"):
            return t[:-3] + "el"
        if t.endswith("is"):
            return t[:-2] + "il"
    if t.endswith("s") and len(t) > 3:
        return t[:-1]
    return t


def _tokens(texto):
    texto = re.sub(r"#\S+|@\S+", " ", texto or "")
    texto = unicodedata.normalize("NFKD", texto.lower())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    out = set()
    for t in re.findall(r"[a-z0-9]+", texto):
        if len(t) < 3 or t[0].isdigit() or t in STOPWORDS:
            continue
        out.add(_radical(t))
    return out


def buscar_cupons():
    """Lê as páginas de cupons das lojas da lista e devolve os aprovados e válidos."""
    cupons = []
    vistos = set()
    agora = datetime.now().astimezone()
    for loja in LOJAS:
        try:
            html = baixar("%s/cupons/loja/%s/" % (BASE, loja))
        except Exception:
            time.sleep(1.2)
            continue
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
        if m:
            try:
                pp = json.loads(m.group(1))["props"]["pageProps"]
                sc = pp.get("serverCoupons") or {}
                for c in sc.get("coupons", []) or []:
                    cid = c.get("couponId")
                    if cid in vistos:
                        continue
                    if (c.get("couponStatusName") or "") != "APPROVED":
                        continue
                    ate = c.get("couponUntil")
                    if ate:
                        try:
                            if datetime.fromisoformat(ate) < agora:
                                continue
                        except Exception:
                            pass
                    if not re.fullmatch(r"[A-Za-z0-9._-]{3,}", c.get("couponCode") or ""):
                        continue
                    vistos.add(cid)
                    cupons.append({
                        "id": cid,
                        "loja": c.get("storeName") or "",
                        "codigo": c.get("couponCode"),
                        "titulo": c.get("couponTitle") or "",
                        "curto": c.get("couponDiscountShort") or c.get("couponDiscount") or "",
                        "em": c.get("couponDiscountOn") or "",
                        "instrucoes": c.get("couponInstructions") or "",
                        "ate": c.get("couponUntil") or "",
                        "verificado": c.get("couponVerified") or "",
                    })
            except Exception:
                pass
        time.sleep(1.2)
    return cupons


def _num(txt):
    try:
        return float(str(txt).replace(".", "").replace(",", "."))
    except Exception:
        return None


APELIDOS_LOJA = {
    "Magazine Luiza": ["magalu", "magazineluiza"],
    "Mercado Livre": ["meli", "mercadolivre"],
    "Multilaser": ["multi"],
    "Casas Bahia": ["casasbahia"],
    "KaBuM!": ["kabum"],
    "Fast Shop": ["fastshop"],
    "Compra Certa": ["compracerta"],
    "Ponto Frio": ["pontofrio"],
}


def _tokens_loja(loja):
    base = _tokens(loja)
    for apelido in APELIDOS_LOJA.get(loja, []):
        base |= _tokens(apelido)
    return base


def _minimo_cupom(texto):
    m = re.search(r"(?:acima(?:\s+de)?|m[ií]nim[oa](?:\s+de)?|a\s+partir\s+de)\s*R\$\s*([\d.,]+)",
                  texto or "", re.I)
    return _num(m.group(1)) if m else 0.0


CUPOM_GENERICO = ("todo o site", "toda a loja", "em suas compras", "no site todo",
                  "em todo o site", "em toda a loja")


def assuntos_dos_cupons(cupons):
    """Assunto (restrição) de cada código: junta as descrições de todas as cópias do
    mesmo código na loja e tira o nome da loja e o próprio código. Código sem assunto
    só vale para o site todo (CUPOM_GENERICO)."""
    textos = {}
    for c in cupons:
        chave = (c.get("loja") or "", (c.get("codigo") or "").upper())
        texto = " ".join([c.get("titulo") or "", c.get("em") or "", c.get("instrucoes") or ""])
        textos[chave] = textos.get(chave, "") + " " + texto
    assuntos = {}
    for (loja, cod), texto in textos.items():
        tokens = _tokens(texto) - _tokens_loja(loja)
        for t in _tokens(cod):
            tokens.discard(t)
        assuntos[(loja, cod)] = tokens
    return assuntos


def achar_cupom(oferta, cupons, assuntos=None):
    """Escolhe, entre os cupons da mesma loja, o que combina com o produto e dá o maior desconto.
    Cupom com valor mínimo acima do preço, de produto específico que não bate, ou sem valor
    calculável fica de fora."""
    alvo = _tokens(oferta.get("titulo", "")) | _tokens(oferta.get("categoria", ""))
    preco = float(oferta.get("preco") or 0)
    if assuntos is None:
        assuntos = assuntos_dos_cupons(cupons)
    melhor, melhor_valor = None, None
    for c in cupons:
        if c["loja"] != oferta.get("loja"):
            continue
        regra = " ".join([c.get("titulo", ""), c.get("em", ""), c.get("instrucoes", "")])
        if _minimo_cupom(regra) > preco:
            continue
        assunto = assuntos.get((c["loja"], (c.get("codigo") or "").upper()), set())
        if assunto:
            comum = assunto & alvo
            # exige o assunto do cupom todo presente no produto, ou pelo menos duas palavras em comum
            if not (assunto <= alvo or len(comum) >= 2):
                continue
        else:
            baixo = regra.lower()
            if not any(k in baixo for k in CUPOM_GENERICO):
                continue
        com = valor_com_cupom(preco, c.get("curto") or c.get("titulo"), regra)
        if com is None or com <= 0.01 or com >= preco:
            continue
        if melhor_valor is None or com < melhor_valor:
            melhor, melhor_valor = c, com
    return melhor


def valor_com_cupom(preco, desconto_txt, regra=""):
    desconto = None
    m = re.search(r"R\$\s*([\d.,]+)", desconto_txt or "")
    if m:
        v = _num(m.group(1))
        if v is not None:
            desconto = v
    if desconto is None:
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*%", desconto_txt or "")
        if m:
            pct = float(m.group(1).replace(",", "."))
            desconto = preco * pct / 100.0
    if desconto is None:
        return None
    cap = re.search(r"(?:desconto\s+m[aá]ximo\s+de|m[aá]ximo\s+de)\s*R\$\s*([\d.,]+)", regra or "", re.I)
    if not cap:
        cap = re.search(r"at[eé]\s*R\$\s*([\d.,]+)\s*(?:off|de\s+desconto)", regra or "", re.I)
    if cap:
        c = _num(cap.group(1))
        if c is not None:
            desconto = min(desconto, c)
    return round(max(0.0, preco - desconto), 2)


# ---------------------------------------------------------------- comandos
def cmd_buscar(args):
    aplicar_encalhes()
    demanda_indice()
    st, caixa_disponivel, reinvestido = caixa_estado()
    print("caixa disponível: %s | reinvestido: %s" % (moeda(caixa_disponivel), moeda(reinvestido)))
    if caixa_disponivel <= 0:
        print("caixa zerado — nada a comprar.")
        return

    foco = getattr(args, "foco", "giro") or "giro"
    modo = getattr(args, "modo", "demanda") or "demanda"
    paginas_cat = 8 if foco == "fone" else (4 if foco == "tech" else 1)
    termos = {"fone": TERMOS_FONE, "tech": TERMOS_TECH, "giro": TERMOS_GIRO}.get(foco)
    ofertas, paginas, falhas = coletar(max_paginas_categoria=paginas_cat, foco=foco)
    extras, req_ext, falhas_ext, vistas_ext = coletar_externas(foco, termos)
    n_promobit = len(ofertas)
    ofertas.extend(extras)
    paginas += req_ext
    falhas += falhas_ext
    rotulo = {"tech": "assistência técnica", "fone": "fones de ouvido",
              "giro": "giro rápido (casa/cozinha, celular/PC, assistência técnica)"}.get(foco, "geral")
    rotulo_modo = {"demanda": "demanda (saída comprovada; margem varia pela demanda local em Ariquemes; frete e entrega à parte)",
                   "revenda": "revenda (sem exigir promoção; margem 50%, piso 30%)",
                   "promo": "promo (desconto mínimo de 30% e teto de 85% do preço antigo)"}.get(modo, modo)
    print("modo: %s" % rotulo_modo)
    print("foco: %s | páginas varridas: %d (falhas: %d) | ofertas vistas: %d (Promobit %d | Pechinchou %d | Pelando %d)" % (
        rotulo, paginas, falhas, len(ofertas), n_promobit, vistas_ext["Pechinchou"], vistas_ext["Pelando"]))

    cupons = buscar_cupons()
    print("cupons válidos nas lojas: %d" % len(cupons))
    gravar_json(CUPONS_FILE, cupons)
    assuntos_cupom = assuntos_dos_cupons(cupons)
    vistos = {str(v) for v in ler_json(VISTOS_FILE, [])}
    abertas = [c for c in st.get("compras", []) if not c.get("vendida_em")]
    aprovadas = []
    descartes = {}
    chaves_rodada = set()
    for o in ofertas:
        chave = chave_produto(o.get("offerTitle") or o.get("title"), o.get("offerPrice"))
        if str(o.get("offerId")) in vistos or chave in vistos:
            descartes["já postada"] = descartes.get("já postada", 0) + 1
            continue
        try:
            preco_bruto = float(o.get("offerPrice") or 0)
        except Exception:
            preco_bruto = 0.0
        vista = {
            "titulo": o.get("offerTitle") or "",
            "categoria": o.get("categoryName") or "",
            "loja": o.get("storeName") or "",
            "preco": preco_bruto,
        }
        cp = achar_cupom(vista, cupons, assuntos_cupom) if preco_bruto > 0.01 else None
        res, motivo = avaliar(o, caixa_disponivel, termos, modo=modo, cupom=cp)
        if res is None:
            motivo_curto = (motivo or "").split(" (")[0]
            descartes[motivo_curto] = descartes.get(motivo_curto, 0) + 1
            continue
        if res.get("excecao_caixa") and abertas:
            descartes["exceção bloqueada: compra em aberto"] = descartes.get("exceção bloqueada: compra em aberto", 0) + 1
            continue
        if chave in chaves_rodada:
            descartes["repetida na rodada"] = descartes.get("repetida na rodada", 0) + 1
            continue
        chaves_rodada.add(chave)
        res["chave_produto"] = chave
        aprovadas.append(res)

    if modo == "promo":
        aprovadas.sort(key=lambda x: (-x["desconto"], x["preco"]))
    elif modo == "demanda":
        aprovadas.sort(key=lambda x: (0 if x.get("frete_gratis") else 1,
                                      1 if x.get("excecao_caixa") else 0,
                                      x.get("prioridade") or 9, -x["margem"], x["preco"]))
    else:
        aprovadas.sort(key=lambda x: (-x["margem"], x["preco"]))
    with ThreadPoolExecutor(max_workers=8) as ex:
        oks = list(ex.map(lambda a: link_confirmado(a.get("link")), aprovadas))
    validas = []
    for a, ok in zip(aprovadas, oks):
        if not ok:
            descartes["link quebrado"] = descartes.get("link quebrado", 0) + 1
            continue
        validas.append(a)
    aprovadas = validas
    placar_total = "%d analisados | %d descartados | %d aprovados" % (
        len(ofertas), sum(descartes.values()), len(aprovadas))

    print(placar_total)
    for k, v in sorted(descartes.items(), key=lambda kv: -kv[1]):
        print("  descartado — %s: %d" % (k, v))

    if args.dry_run:
        for a in aprovadas[: args.limite]:
            cp = a.get("cupom")
            extra = ""
            if cp:
                extra = " | cupom %s (%s)" % (cp["codigo"], cp.get("curto") or "")
                if a.get("preco_loja") and a["preco_loja"] != a["preco"]:
                    extra += " de %s" % moeda(a["preco_loja"])
                if a.get("cupom_obrigatorio"):
                    extra += " [só fecha com o cupom]"
            print("  APROVADA [%s] %s | %s -> sugerido %s (piso %s, teto %s)%s" % (
                a["loja"], a["titulo"][:70], moeda(a["preco"]), moeda(a["sugerido"]), moeda(a["piso"]),
                moeda(a["teto"]) if a.get("teto") else "sem teto", extra))
        print("dry-run: nada enviado.")
        gravar_json(ULTIMA_FILE, {
            "quando": agora(), "foco": foco, "modo": modo, "analisados": len(ofertas), "descartados": sum(descartes.values()),
            "aprovados": len(aprovadas), "postados": 0, "dry_run": True,
            "ofertas": aprovadas,
        })
        return

    if not aprovadas:
        gravar_json(ULTIMA_FILE, {
            "quando": agora(), "foco": foco, "modo": modo, "analisados": len(ofertas), "descartados": sum(descartes.values()),
            "aprovados": 0, "postados": 0, "ofertas": [],
        })
        print("nada passou no filtro.")
        return

    postados = 0
    for a in aprovadas[: min(args.limite, MAX_POSTS_POR_RODADA)]:
        try:
            discord_post(cartao(a, placar_total))
            vistos.add(str(a["offerId"]))
            if a.get("chave_produto"):
                vistos.add(a["chave_produto"])
            postados += 1
            time.sleep(0.8)
        except Exception as e:
            print("falha ao postar %s: %s" % (a["titulo"][:40], e))
            break
    gravar_json(VISTOS_FILE, sorted(vistos))
    gravar_json(ULTIMA_FILE, {
        "quando": agora(), "foco": foco, "modo": modo, "analisados": len(ofertas), "descartados": sum(descartes.values()),
        "aprovados": len(aprovadas), "postados": postados, "ofertas": aprovadas,
    })
    print("postados: %d" % postados)


def cmd_comprar(args):
    aplicar_encalhes()
    st, disponivel, _ = caixa_estado()
    ultima = ler_json(ULTIMA_FILE, {})
    alvo = str(args.oferta_id)
    achada = next((o for o in ultima.get("ofertas", [])
                   if str(o.get("offerId")) == alvo or str(o.get("offerId") or "").split(":")[-1] == alvo
                   or str(o.get("codigo") or "") == alvo), None)
    valor = args.valor
    if valor is None:
        if not achada:
            sys.exit("não achei a oferta %s no último resultado; informe --valor e --titulo" % args.oferta_id)
        valor = achada["custo_total"]
    if valor > disponivel:
        sys.exit("caixa insuficiente: disponível %s, compra %s" % (moeda(disponivel), moeda(valor)))
    titulo = args.titulo or (achada["titulo"] if achada else "produto")
    compra = {
        "id": str(args.oferta_id), "titulo": titulo,
        "valor": round(float(valor), 2), "data": agora(),
    }
    familia = (achada.get("familia") if achada else None) or familia_demanda(titulo)
    if familia:
        compra["familia"] = familia
    if achada:
        if achada.get("preco") is not None:
            compra["preco"] = round(float(achada["preco"]), 2)
        if achada.get("sugerido") is not None:
            compra["sugerido"] = round(float(achada["sugerido"]), 2)
        if achada.get("piso") is not None:
            compra["piso"] = round(float(achada["piso"]), 2)
        if achada.get("fator_venda"):
            compra["fator_venda"] = float(achada["fator_venda"])
    st.setdefault("compras", []).append(compra)
    gravar_json(CAIXA_FILE, st)
    _, disponivel, reinvestido = caixa_estado()
    print("compra registrada: %s | caixa agora: %s" % (moeda(valor), moeda(disponivel)))
    if familia:
        print("demanda local de %s: fator %.2f | %s" % (
            familia, fator_demanda(familia), DEMANDA_FAMILIAS.get(familia, {}).get("rotulo", familia)))


def cmd_apagar(args):
    ids = ler_json(DISCORD_IDS_FILE, [])
    if not isinstance(ids, list):
        ids = []
    if args.listar:
        if not ids:
            print("nenhuma mensagem registrada.")
            return
        for m in ids:
            print("%s | %s | %s" % (m.get("id"), m.get("quando"), m.get("titulo")))
        print("total: %d" % len(ids))
        return
    alvo = args.id
    if alvo:
        alvos = [m for m in ids if str(m.get("id")) == str(alvo)]
        if not alvos:
            sys.exit("não achei a mensagem %s no registro." % alvo)
        manter = [m for m in ids if str(m.get("id")) != str(alvo)]
    else:
        alvos = list(ids)
        manter = []
    if not alvos:
        print("nenhuma mensagem registrada para apagar (só vale para as postadas com registro de IDs).")
        return
    restantes, apagadas, falhas = list(manter), 0, 0
    for m in alvos:
        status, erro = discord_apagar(m.get("id"))
        if status == 429:
            time.sleep(2.0)
            status, erro = discord_apagar(m.get("id"))
        if status in (200, 204, 404):
            apagadas += 1
        else:
            restantes.append(m)
            falhas += 1
            print("falhou %s: HTTP %s %s" % (m.get("id"), status, erro))
        time.sleep(0.6)
    gravar_json(DISCORD_IDS_FILE, restantes)
    print("apagadas: %d | restantes no registro: %d | falhas: %d" % (apagadas, len(restantes), falhas))


def cmd_vender(args):
    st, _, _ = caixa_estado()
    alvo = str(args.oferta_id)
    compra = next((c for c in reversed(st.get("compras", []))
                   if (str(c.get("id")) == alvo or str(c.get("id") or "").split(":")[-1] == alvo) and not c.get("vendida_em")), None)
    if args.oferta_id not in ("produto", None) and compra is None and args.titulo is None:
        pass
    titulo = args.titulo or (compra["titulo"] if compra else "produto")
    valor = round(float(args.valor), 2)
    entrega = float(getattr(args, "entrega", 0) or 0)
    ajuste_txt = ""
    if compra is not None:
        compra["vendida_em"] = agora()
        compra["vendida_por"] = valor
        familia = compra.get("familia") or familia_demanda(compra.get("titulo") or "")
        if familia:
            compra["familia"] = familia
            preco_prod = compra.get("preco")
            if preco_prod:
                fator_alvo = float(compra.get("fator_venda") or fator_demanda(familia))
                fator_real = (valor - entrega) / float(preco_prod)
                if fator_real >= fator_alvo * 0.95:
                    delta = DEMANDA_AJUSTE_POR_VENDA
                elif fator_real < fator_alvo * 0.85:
                    delta = DEMANDA_AJUSTE_VENDA_ABAIXO
                else:
                    delta = 0.0
                novo = _ajustar_familia(familia, delta, contar_venda=True)
                ajuste_txt = " | demanda local de %s: fator agora %.2f (%+.2f)" % (familia, novo, delta)
            else:
                _ajustar_familia(familia, 0.0, contar_venda=True)
    st.setdefault("vendas", []).append({
        "id": str(args.oferta_id), "titulo": titulo, "valor": valor, "data": agora(),
        "entrega": args.entrega,
    })
    gravar_json(CAIXA_FILE, st)
    _, disponivel, reinvestido = caixa_estado()
    print("venda registrada: %s | caixa agora: %s | reinvestido: %s%s" % (
        moeda(args.valor), moeda(disponivel), moeda(reinvestido), ajuste_txt))


def cmd_caixa(args):
    st, disponivel, reinvestido = caixa_estado()
    print("caixa inicial : %s" % moeda(st.get("caixa_inicial", CAIXA_INICIAL)))
    print("disponível    : %s" % moeda(disponivel))
    print("reinvestido   : %s" % moeda(reinvestido))
    for c in st.get("compras", []):
        print("  compra  %s  %-45s %s" % (c.get("data"), (c.get("titulo") or "")[:45], moeda(c.get("valor", 0))))
    for v in st.get("vendas", []):
        print("  venda   %s  %-45s %s" % (v.get("data"), (v.get("titulo") or "")[:45], moeda(v.get("valor", 0))))


def cmd_demanda(args):
    aplicar_encalhes()
    ind = demanda_indice()
    print("Demanda local — %s | atualizado: %s" % (ind.get("cidade", "Ariquemes/RO"), ind.get("atualizado") or "sem data"))
    print("origem: %s" % (ind.get("origem") or ""))
    ordem = sorted(ind.get("familias", {}).items(), key=lambda kv: (-fator_demanda(kv[0], ind), kv[0]))
    print("%-12s | %-10s | %5s | %5s | %-16s | %4s | %4s | %s" % (
        "família", "nível", "fator", "lojas", "categoria", "vend", "enc", "motivo"))
    for fam, info in ordem:
        print("%-12s | %-10s | %5.2f | %5s | %-16s | %4s | %4s | %s" % (
            fam, DEMANDA_ROTULO_NIVEL.get(info.get("nivel") or "", "?"), fator_demanda(fam, ind),
            info.get("lojas_locais") or 0, info.get("categoria") or "", info.get("vendas") or 0,
            info.get("encalhes") or 0, (info.get("motivo") or "")[:64]))
    print("fator = margem alvo sobre o preço do produto (venda sugerida = preço x fator, terminando em ,90).")
    print("cada venda acima do alvo sobe o fator da família em +%.2f; venda abaixo do piso tira %.2f; encalhe de %d dias tira %.2f." % (
        DEMANDA_AJUSTE_POR_VENDA, -DEMANDA_AJUSTE_VENDA_ABAIXO, DEMANDA_DIAS_ENCALHE, -DEMANDA_AJUSTE_ENCALHE))


def cmd_resumo(args):
    st, disponivel, reinvestido = caixa_estado()
    ultima = ler_json(ULTIMA_FILE, {})
    embed = {
        "title": "Resumo do garimpo",
        "color": 15105570,
        "fields": [
            {"name": "Caixa disponível", "value": moeda(disponivel), "inline": True},
            {"name": "Reinvestido", "value": moeda(reinvestido), "inline": True},
            {"name": "Última busca", "value": "%s — %d analisados, %d descartados, %d postados" % (
                ultima.get("quando", "sem registro"), ultima.get("analisados", 0),
                ultima.get("descartados", 0), ultima.get("postados", 0)), "inline": False},
            {"name": "Compras / vendas", "value": "%d / %d" % (len(st.get("compras", [])), len(st.get("vendas", []))), "inline": True},
        ],
        "footer": {"text": "Garimpo — nada passa sem filtro"},
        "timestamp": datetime.utcnow().isoformat() + "Z",
    }
    print(discord_post({"username": "Atlas | Promoções", "embeds": [embed]}))


def main():
    ap = argparse.ArgumentParser(prog="garimpo")
    sub = ap.add_subparsers(dest="cmd")

    b = sub.add_parser("buscar")
    b.add_argument("--dry-run", action="store_true")
    b.add_argument("--limite", type=int, default=MAX_POSTS_POR_RODADA)
    b.add_argument("--foco", choices=["giro", "geral", "tech", "fone"], default="giro")
    b.add_argument("--modo", choices=["demanda", "revenda", "promo"], default="demanda")
    b.set_defaults(fn=cmd_buscar)

    c = sub.add_parser("comprar")
    c.add_argument("oferta_id")
    c.add_argument("--valor", type=float)
    c.add_argument("--titulo")
    c.set_defaults(fn=cmd_comprar)

    v = sub.add_parser("vender")
    v.add_argument("oferta_id")
    v.add_argument("--valor", type=float, required=True)
    v.add_argument("--titulo")
    v.add_argument("--entrega", type=float, default=0.0)
    v.set_defaults(fn=cmd_vender)

    k = sub.add_parser("caixa")
    k.set_defaults(fn=cmd_caixa)

    d = sub.add_parser("demanda")
    d.set_defaults(fn=cmd_demanda)

    x = sub.add_parser("apagar")
    x.add_argument("id", nargs="?")
    x.add_argument("--listar", action="store_true")
    x.set_defaults(fn=cmd_apagar)

    r = sub.add_parser("resumo")
    r.set_defaults(fn=cmd_resumo)

    args = ap.parse_args()
    if not getattr(args, "fn", None):
        ap.print_help()
        return
    args.fn(args)


if __name__ == "__main__":
    main()
