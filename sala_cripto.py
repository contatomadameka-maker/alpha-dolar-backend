# -*- coding: utf-8 -*-
"""SALA-CRIPTO-IA-V1 — Sala de Sinais Cripto com a IA do Claude.
Le o preco REAL de ETH/BTC de fonte publica (Binance; cai pra Coinbase),
a IA do Claude decide o sinal (direcao + confianca + motivo) e publica num
endpoint PUBLICO (sem login). Mede acerto de DIRECAO (nao promete lucro).
Opcional: manda cada sinal pro Telegram.

Nao precisa de token da Trust nem opera dinheiro: so gera e publica sinais.
"""
import os, json, time, uuid, threading
import urllib.request, urllib.error

VERSAO = 'SALA-CRIPTO-IA-V1'
P = 'sala_cripto:'
K_LIDER = P + 'lider'
MODELO = os.environ.get('SALA_CRIPTO_MODELO', 'claude-haiku-4-5-20251001')
CICLO = int(os.environ.get('SALA_CRIPTO_CICLO', '90'))   # segundos entre analises
CONF_MIN = int(os.environ.get('SALA_CRIPTO_CONFMIN', '62'))
ATIVOS = [('ETH', 'ETHUSDT', 'Ethereum'), ('BTC', 'BTCUSDT', 'Bitcoin')]

try:
    from nuvem_digitos import KV, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, log as _log   # noqa


def log(*a):
    try:
        _log('[SalaCripto]', *a)
    except Exception:
        pass


def _telegram(txt):
    tok = os.environ.get('TELEGRAM_BOT_TOKEN') or os.environ.get('TELEGRAM_TOKEN') or ''
    chat = os.environ.get('SALA_CRIPTO_CHAT_ID') or os.environ.get('TELEGRAM_CHAT_ID') or ''
    if not tok or not chat:
        return
    try:
        data = json.dumps({'chat_id': chat, 'text': txt, 'parse_mode': 'HTML', 'disable_web_page_preview': True}).encode()
        rq = urllib.request.Request('https://api.telegram.org/bot%s/sendMessage' % tok, data=data,
                                    headers={'Content-Type': 'application/json'}, method='POST')
        urllib.request.urlopen(rq, timeout=8).read()
    except Exception as e:
        log('telegram', e)


def _precos(symbol, n=40):
    """Ultimos fechamentos de 1 minuto. Binance -> Coinbase (fallback)."""
    try:
        u = 'https://api.binance.com/api/v3/klines?symbol=%s&interval=1m&limit=%d' % (symbol, n)
        rq = urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0'})
        d = json.loads(urllib.request.urlopen(rq, timeout=8).read().decode())
        out = [float(k[4]) for k in d]
        if len(out) >= 6:
            return out
    except Exception:
        pass
    try:
        prod = symbol.replace('USDT', '-USD')
        u = 'https://api.exchange.coinbase.com/products/%s/candles?granularity=60' % prod
        rq = urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0'})
        d = json.loads(urllib.request.urlopen(rq, timeout=8).read().decode())
        d = sorted(d, key=lambda r: r[0])[-n:]
        out = [float(r[4]) for r in d]
        if len(out) >= 6:
            return out
    except Exception:
        pass
    return []


SISTEMA = (
    "Voce e um analista tecnico de cripto. Recebe series de precos recentes (1 min, mais antigo -> mais novo) "
    "de alguns ativos. Escolha UM com o sinal mais claro AGORA e a direcao: UP (alta), DOWN (baixa) ou WAIT. "
    "Confianca honesta 0-100 (raramente acima de 85; use WAIT e confianca baixa se estiver lateral). "
    "Explique em 1-2 frases curtas em portugues simples (tendencia, rompimento, topos/fundos). Nunca prometa lucro. "
    "Responda SEMPRE pela ferramenta 'sinal'."
)
FERRAMENTA = {
    'name': 'sinal',
    'description': 'Sinal de trade a partir das series.',
    'input_schema': {'type': 'object', 'properties': {
        'ativo': {'type': 'string', 'description': 'ETH ou BTC'},
        'direcao': {'type': 'string', 'enum': ['UP', 'DOWN', 'WAIT']},
        'confianca': {'type': 'integer'},
        'motivo': {'type': 'string'},
    }, 'required': ['ativo', 'direcao', 'confianca', 'motivo']},
}


def _ia(series):
    key = os.environ.get('ANTHROPIC_API_KEY', '').strip().strip('"').strip("'").strip()
    if not key:
        return None, 'ANTHROPIC_API_KEY ausente'
    linhas = []
    for cod, _sym, nome in ATIVOS:
        s = series.get(cod) or []
        if len(s) >= 6:
            linhas.append('%s (%s): %s' % (cod, nome, ', '.join('%.2f' % v for v in s[-24:])))
    if not linhas:
        return None, 'sem precos'
    user = 'Series de precos (1 min):\n' + '\n'.join(linhas) + '\n\nQual o melhor sinal agora?'
    corpo = {'model': MODELO, 'max_tokens': 400, 'system': SISTEMA, 'tools': [FERRAMENTA],
             'tool_choice': {'type': 'tool', 'name': 'sinal'}, 'messages': [{'role': 'user', 'content': user}]}
    req = urllib.request.Request('https://api.anthropic.com/v1/messages', data=json.dumps(corpo).encode('utf-8'), method='POST')
    req.add_header('content-type', 'application/json')
    req.add_header('x-api-key', key)
    req.add_header('anthropic-version', '2023-06-01')
    try:
        with urllib.request.urlopen(req, timeout=22) as r:
            d = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            det = e.read().decode()[:140]
        except Exception:
            det = str(e)
        return None, 'IA HTTP %s: %s' % (getattr(e, 'code', '?'), det)
    except Exception as e:
        return None, 'IA erro: %s' % str(e)[:120]
    for blk in (d.get('content') or []):
        if blk.get('type') == 'tool_use':
            return (blk.get('input') or {}), None
    return None, 'IA sem resposta'


class SalaCripto(object):
    def __init__(self):
        self.kv = KV()
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.pid = None

    def garante(self):
        if self.pid == os.getpid():
            return
        self.pid = os.getpid()
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        threading.Thread(target=self.loop, daemon=True).start()

    def lider(self):
        v = self.kv.get(K_LIDER)
        if v == self.eu:
            self.kv.set(K_LIDER, self.eu, ex=CICLO * 2 + 30)
            return True
        if v in (None, ''):
            return self.kv.setnx(K_LIDER, self.eu, CICLO * 2 + 30)
        return False

    def estado(self):
        return {'sinal': self.kv.jget(P + 'atual') or None,
                'hist': self.kv.jget(P + 'hist', []) or [],
                'placar': self.kv.jget(P + 'placar') or {'n': 0, 'acertos': 0, 'ETH': {'n': 0, 'a': 0}, 'BTC': {'n': 0, 'a': 0}},
                'prox': self.kv.get(P + 'prox') or 0, 'ciclo': CICLO, 'versao': VERSAO}

    def loop(self):
        while self.pid == os.getpid():
            try:
                if not self.lider():
                    time.sleep(5)
                    continue
                self.tick()
            except Exception as e:
                log('loop', e)
            # proximo ciclo
            try:
                self.kv.set(P + 'prox', int(time.time()) + CICLO, ex=CICLO + 30)
            except Exception:
                pass
            time.sleep(CICLO)

    def tick(self):
        series, precoAgora = {}, {}
        for cod, sym, _nome in ATIVOS:
            s = _precos(sym, 40)
            if s:
                series[cod] = s
                precoAgora[cod] = s[-1]
        if not series:
            return
        # 1) avalia o sinal anterior (acerto de DIRECAO desde que foi dado)
        ant = self.kv.jget(P + 'atual')
        if ant and ant.get('dir') in ('UP', 'DOWN') and not ant.get('avaliado'):
            pa = precoAgora.get(ant.get('cod'))
            p0 = ant.get('preco')
            if pa is not None and p0:
                subiu = pa > p0
                acerto = (ant['dir'] == 'UP' and subiu) or (ant['dir'] == 'DOWN' and not subiu)
                pl = self.kv.jget(P + 'placar') or {'n': 0, 'acertos': 0, 'ETH': {'n': 0, 'a': 0}, 'BTC': {'n': 0, 'a': 0}}
                pl['n'] += 1
                pl['acertos'] += 1 if acerto else 0
                cc = ant.get('cod')
                if cc in pl:
                    pl[cc]['n'] += 1
                    pl[cc]['a'] += 1 if acerto else 0
                self.kv.jset(P + 'placar', pl, ex=86400 * 30)
                H = self.kv.jget(P + 'hist', []) or []
                H.insert(0, {'t': ant.get('t'), 'cod': cc, 'nome': ant.get('nome'), 'dir': ant['dir'],
                             'conf': ant.get('conf'), 'acerto': bool(acerto),
                             'var': round((pa - p0) / p0 * 100, 3) if p0 else 0})
                self.kv.jset(P + 'hist', H[:40], ex=86400 * 30)
                ant['avaliado'] = True
                self.kv.jset(P + 'atual', ant, ex=CICLO * 3)
        # 2) gera novo sinal
        dec, err = _ia(series)
        if err or not dec:
            log('sem sinal', err)
            return
        cod = dec.get('ativo') if dec.get('ativo') in series else list(series.keys())[0]
        nome = dict((a[0], a[2]) for a in ATIVOS).get(cod, cod)
        direc = str(dec.get('direcao') or 'WAIT').upper()
        conf = int(max(0, min(100, dec.get('confianca') or 0)))
        motivo = str(dec.get('motivo') or '')[:400]
        sig = {'t': int(time.time()), 'cod': cod, 'nome': nome, 'dir': direc, 'conf': conf,
               'motivo': motivo, 'preco': precoAgora.get(cod), 'avaliado': False,
               'publicado': direc in ('UP', 'DOWN') and conf >= CONF_MIN}
        self.kv.jset(P + 'atual', sig, ex=CICLO * 3)
        if sig['publicado']:
            seta = '🟢 COMPRA' if direc == 'UP' else '🔴 VENDA'
            _telegram('🧠 <b>SINAL ALPHA CRIPTO IA</b>\n%s em <b>%s</b> · confiança %d%%\n%s\n\n⚠️ Mercado é incerto — leitura com contexto, sem garantia de lucro.\n🌐 alphadolar.online/sala-cripto.html' % (seta, nome, conf, motivo))
            log('sinal', cod, direc, conf)


def register_sala_cripto(app):
    from flask import request, jsonify
    sc = SalaCripto()
    sc.garante()

    @app.route('/api/sala-cripto/estado', methods=['GET', 'POST'])
    def _sala_cripto_estado():
        sc.garante()
        r = jsonify(dict(sc.estado(), ok=True))
        r.headers['Cache-Control'] = 'no-store'
        r.headers['Access-Control-Allow-Origin'] = '*'
        return r

    log('%s registrada' % VERSAO)
