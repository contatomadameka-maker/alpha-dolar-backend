# -*- coding: utf-8 -*-
"""SALA-MERCADOS-V1 — Salas de TESTE em mercados reais: Ouro (Rise/Fall 15 min) e Cripto (BTC/ETH, multiplicador com alvo e stop).

Só para o admin (sem cliente, sem dinheiro): a cada vela de 5 min o servidor lê as velas reais da Deriv,
roda 4 estratégias (Tendência, Rompimento, Reversão RSI, Horário fixo) e anota cada sinal com o resultado de verdade:
- Ouro (frxXAUUSD): Rise/Fall de 15 min. WIN se o preço 15 min depois passou do preço de entrada no lado certo.
  O pagamento vem de uma cotação real da Deriv (proposal) quando ela responde; senão usa 80% e marca "estimado".
- Cripto (cryBTCUSD, cryETHUSD): multiplicador sem gale. Alvo e stop do mesmo tamanho (BTC 0,4%, ETH 0,6% do preço).
  Resultado em "R" (1R = o valor arriscado): alvo = +1R, stop = -1R, 2 h sem bater = fecha no preço (fração de R).
  Desconta 0,05R por operação (estimativa da comissão do multiplicador). Se a vela tocou alvo e stop juntos, conta como stop.
Rota: GET /api/admin/sala-mercados/status?dias=N (X-Admin-Token)
"""
import os, json, time, math, threading, uuid
from datetime import datetime, timezone, timedelta

VERSAO = 'SALA-MERCADOS-V3'   # V3: Horario fixo desligado, Ouro em multiplicador, 3 variacoes de RSI, leitura estatistica (sorte x diferenca real), placar antigo guardado (v=2)
P = 'sala_mk:'
BRT = timezone(timedelta(hours=-3))
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
MERC = {
    'frxXAUUSD': {'nome': 'Ouro', 'tipo': 'mult', 'tp': 0.002, 'max_min': 120},   # V3: era Rise/Fall de 15 min (pagava ~73%)
    'cryBTCUSD': {'nome': 'Bitcoin', 'tipo': 'mult', 'tp': 0.004, 'max_min': 120},
    'cryETHUSD': {'nome': 'Ethereum', 'tipo': 'mult', 'tp': 0.006, 'max_min': 120},
}
ESTR = {'tend': 'Tendência', 'romp': 'Rompimento', 'rev': 'RSI 25/75', 'rev30': 'RSI 30/70', 'rev20': 'RSI 20/80', 'revt': 'RSI 30/70 a favor da tendência'}   # V3
ESTR_V2 = {'tend': 'Tendência', 'romp': 'Rompimento', 'rev': 'Reversão (RSI)', 'hora': 'Horário fixo'}   # placar antigo (até 22/12)
ESPERA = 30 * 60          # no máximo 1 sinal a cada 30 min por estratégia e mercado
CUSTO_R = 0.05            # comissão estimada do multiplicador, em R
PM_PADRAO = 0.80
EST = {'ult_min': 0, 'erro': '', 'mercados': {}, 'pm': {}, 'pid': os.getpid(), 'voltas': 0}


def log(*a):
    try:
        print('[SalaMercados]', *a, flush=True)
    except Exception:
        pass


# ---------------- Redis ----------------
class KV(object):
    def __init__(self):
        self._r, self._m = None, {}
        url = os.environ.get('REDIS_URL', '').strip()
        if url:
            try:
                import redis as _redis
                self._r = _redis.from_url(url, decode_responses=True, socket_timeout=4)
            except Exception as e:
                log('Redis indisponível', e)

    def get(self, k):
        if self._r is not None:
            try:
                return self._r.get(k)
            except Exception:
                pass
        return self._m.get(k)

    def set(self, k, v, ex=None):
        self._m[k] = v
        if self._r is not None:
            try:
                self._r.set(k, v, ex=ex) if ex else self._r.set(k, v)
            except Exception:
                pass

    def setnx(self, k, v, ex):
        if self._r is not None:
            try:
                return bool(self._r.set(k, v, nx=True, ex=ex))
            except Exception:
                pass
        if k in self._m:
            return False
        self._m[k] = v
        return True

    def jget(self, k, d=None):
        try:
            v = self.get(k)
            return json.loads(v) if v else d
        except Exception:
            return d

    def jset(self, k, v, ex=None):
        self.set(k, json.dumps(v), ex)


# ---------------- indicadores ----------------
def ema(v, n):
    if len(v) < n:
        return []
    k = 2.0 / (n + 1)
    e = [sum(v[:n]) / n]
    for x in v[n:]:
        e.append(x * k + e[-1] * (1 - k))
    return [None] * (n - 1) + e


def rsi(v, n=14):
    if len(v) < n + 1:
        return None
    g = l = 0.0
    for i in range(1, n + 1):
        d = v[i] - v[i - 1]
        g += max(d, 0)
        l += max(-d, 0)
    g, l = g / n, l / n
    for i in range(n + 1, len(v)):
        d = v[i] - v[i - 1]
        g = (g * (n - 1) + max(d, 0)) / n
        l = (l * (n - 1) + max(-d, 0)) / n
    if l == 0:
        return 100.0
    return 100 - 100 / (1 + g / l)


def vela5(c1):
    """velas de 1 min [epoch,o,h,l,c] -> velas de 5 min completas"""
    out, cur = [], None
    for e, o, h, l, c in c1:
        b = e // 300 * 300
        if cur is None or cur[0] != b:
            if cur is not None:
                out.append(cur)
            cur = [b, o, h, l, c, 1]
        else:
            cur[2], cur[3], cur[4], cur[5] = max(cur[2], h), min(cur[3], l), c, cur[5] + 1
    if cur is not None:
        out.append(cur)
    return [x[:5] for x in out if x[5] == 5]


def decide(est, c5, agora_min):
    """devolve 'up', 'down' ou None para a estratégia, olhando só velas de 5 min fechadas"""
    if len(c5) < 40:
        return None
    cl = [x[4] for x in c5]
    if est == 'tend':
        e9, e21 = ema(cl, 9), ema(cl, 21)
        if e9[-2] is None or e21[-2] is None:
            return None
        if e9[-2] <= e21[-2] and e9[-1] > e21[-1]:
            return 'up'
        if e9[-2] >= e21[-2] and e9[-1] < e21[-1]:
            return 'down'
        return None
    if est == 'romp':
        hh = max(x[2] for x in c5[-13:-1])
        ll = min(x[3] for x in c5[-13:-1])
        if cl[-1] > hh:
            return 'up'
        if cl[-1] < ll:
            return 'down'
        return None
    if est in ('rev', 'rev30', 'rev20', 'revt'):   # V3: variações do RSI
        lo, hi = {'rev': (25, 75), 'rev30': (30, 70), 'rev20': (20, 80), 'revt': (30, 70)}[est]
        r = rsi(cl[-60:])
        if r is None:
            return None
        d = 'up' if r < lo else 'down' if r > hi else None
        if d and est == 'revt':   # só a favor da tendência: média de 100 velas de 5 min subindo (compra) ou caindo (venda)
            if len(cl) < 110:
                return None
            e = ema(cl, 100)
            if e[-1] is None or e[-6] is None:
                return None
            sob = e[-1] > e[-6]
            if (d == 'up') != sob:
                return None
        return d
    if est == 'hora':
        if agora_min % 30 != 0:
            return None
        return 'up' if cl[-1] > cl[-7] else 'down'
    return None


# ---------------- Deriv ----------------
_WSC = {'ws': None}   # SALA-MERCADOS-WS-V2: uma conexao so, reaproveitada a cada minuto
def _fecha_ws():
    w = _WSC.get('ws'); _WSC['ws'] = None
    try:
        if w is not None: w.close()
    except Exception:
        pass

def _ws():
    import websocket
    w = _WSC.get('ws')
    if w is not None:
        try:
            w.ping()
            return w
        except Exception:
            _fecha_ws()
    ult = None
    for tent in range(3):
        for url in WS_URLS:
            try:
                w = websocket.create_connection(url, timeout=20, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaSalaMercados)'])
                _WSC['ws'] = w
                return w
            except Exception as e:
                ult = e
        time.sleep(3 + 5 * tent)
    raise Exception('não conectou na Deriv: %s' % str(ult)[:120])


def _pede(ws, o, rid):
    o['req_id'] = rid
    ws.send(json.dumps(o))
    fim = time.time() + 20
    while time.time() < fim:
        m = json.loads(ws.recv())
        if m.get('req_id') == rid:
            return m
    _fecha_ws()   # SALA-MERCADOS-WS-V2: resposta atrasada nao pode cair na pergunta seguinte
    return {'error': {'message': 'sem resposta'}}


def velas(ws, s, n=900):   # V3: 900 velas de 1 min (180 de 5 min) para a média de 100
    for i, und in enumerate((False, True)):
        o = {'ticks_history': s, 'end': 'latest', 'count': n, 'style': 'candles', 'granularity': 60}
        if und:
            o['underlying_symbol'] = s
        m = _pede(ws, o, 10 + i)
        if m.get('error'):
            continue
        cs = [[int(c['epoch']), float(c['open']), float(c['high']), float(c['low']), float(c['close'])] for c in (m.get('candles') or [])]
        if cs:
            return cs
    return []


def pagamento(ws, s, exp):
    """pagamento real do Rise/Fall (proposal de $10); cache de 1 h"""
    c = EST['pm'].get(s)
    if c and time.time() - c[1] < 3600:
        return c[0], False
    for i, key in enumerate(('underlying_symbol', 'symbol')):
        o = {'proposal': 1, 'amount': 10, 'basis': 'stake', 'contract_type': 'CALL', 'currency': 'USD', 'duration': exp, 'duration_unit': 'm', key: s}
        m = _pede(ws, o, 50 + i)
        p = m.get('proposal') or {}
        try:
            pm = float(p.get('payout')) / float(p.get('ask_price') or 10) - 1
            if 0.3 < pm < 1.5:
                EST['pm'][s] = (round(pm, 4), time.time())
                return round(pm, 4), False
        except Exception:
            pass
    return PM_PADRAO, True


# ---------------- motor ----------------
class Motor(object):
    def __init__(self):
        self.kv = KV()
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.th = None

    def garante(self):
        if self.th is not None and self.th.is_alive():
            return
        self.th = threading.Thread(target=self.laco, name='sala-mercados', daemon=True)
        self.th.start()

    def laco(self):
        time.sleep(15)
        while True:
            try:
                agora = time.time()
                mn = int(agora // 60)
                if mn != EST['ult_min'] and agora % 60 >= 4 and self.kv.setnx(P + 'min:%d' % mn, self.eu, 300):
                    EST['ult_min'] = mn
                    self.volta(mn)
            except Exception as e:
                EST['erro'] = str(e)[:200]
                log('volta', e)
            time.sleep(5)

    def volta(self, mn):
        EST['voltas'] += 1
        ab = self.kv.jget(P + 'abertos', []) or []
        ws = _ws()
        try:
            for s, M in MERC.items():
                c1 = [c for c in velas(ws, s) if c[0] + 60 <= mn * 60]   # só velas de 1 min já fechadas
                if not c1:
                    EST['mercados'][s] = {'aberto': False, 'erro': 'sem velas'}
                    continue
                aberto = mn * 60 - c1[-1][0] <= 600
                EST['mercados'][s] = {'aberto': aberto, 'preco': c1[-1][4], 'ult': c1[-1][0] + 60}
                # 1) resolve os sinais abertos deste mercado
                resto = []
                for x in ab:
                    if x['s'] != s:
                        resto.append(x)
                        continue
                    r = self.resolve(x, c1)
                    if r is None:
                        resto.append(x)
                    else:
                        self.fecha(r)
                ab = resto
                # 2) sinais novos: só no fechamento da vela de 5 min e com o mercado aberto
                if not aberto or mn % 5 != 0:
                    continue
                c5 = vela5(c1)
                if not c5 or c5[-1][0] + 300 != mn * 60:
                    continue
                for est in ESTR:
                    d = decide(est, c5, mn)
                    if not d:
                        continue
                    k = P + 'ult:%s:%s' % (s, est)
                    if mn * 60 - int(self.kv.get(k) or 0) < ESPERA or any(y['s'] == s and y['e'] == est for y in ab):
                        continue
                    sig = {'id': uuid.uuid4().hex[:10], 's': s, 'e': est, 'd': d, 't': mn * 60, 'p': c1[-1][4], 'v': 3}
                    if M['tipo'] == 'rf':
                        pm, estim = pagamento(ws, s, M['exp'])
                        sig.update(fim=mn * 60 + M['exp'] * 60, pm=pm, pm_est=estim)
                    else:
                        sig.update(tp=M['tp'], fim=mn * 60 + M['max_min'] * 60)
                    ab.append(sig)
                    self.kv.set(k, str(mn * 60), ex=86400)
            self.kv.jset(P + 'abertos', ab, ex=86400 * 3)
            self.kv.set(P + 'hb', str(int(time.time())), ex=600)
            EST['erro'] = ''
        except Exception:
            _fecha_ws()   # SALA-MERCADOS-WS-V2: conexao com problema e descartada; a proxima volta abre outra
            raise

    def resolve(self, x, c1):
        up = x['d'] == 'up'
        if x.get('pm') is not None:   # V3: o tipo vem do próprio sinal (sinais antigos do Ouro eram Rise/Fall)
            v = [c for c in c1 if c[0] == x['fim'] - 60]
            if not v:
                if c1[-1][0] + 60 > x['fim'] + 1800:   # 30 min depois e a vela não veio: cancela
                    return dict(x, res='anulado', r=0.0, px=None)
                return None
            px = v[0][4]
            ok = px > x['p'] if up else px < x['p']
            return dict(x, res='win' if ok else 'loss', r=round(x['pm'] if ok else -1.0, 4), px=px)
        tp = x['tp']
        alvo = x['p'] * (1 + tp if up else 1 - tp)
        stop = x['p'] * (1 - tp if up else 1 + tp)
        for e, o, h, l, c in c1:
            if e < x['t'] or e >= x['fim']:
                continue
            bateu_stop = l <= stop if up else h >= stop
            bateu_alvo = h >= alvo if up else l <= alvo
            if bateu_stop:
                return dict(x, res='loss', r=round(-1 - CUSTO_R, 4), px=stop, tf=e + 60)
            if bateu_alvo:
                return dict(x, res='win', r=round(1 - CUSTO_R, 4), px=alvo, tf=e + 60)
        if c1[-1][0] + 60 >= x['fim']:
            u = [c for c in c1 if c[0] < x['fim']]
            px = u[-1][4] if u else c1[-1][4]
            frac = ((px / x['p'] - 1) if up else (1 - px / x['p'])) / tp
            frac = max(-1.0, min(1.0, frac))
            return dict(x, res='win' if frac > 0 else 'loss', r=round(frac - CUSTO_R, 4), px=px, tempo=1)
        return None

    def fecha(self, r):
        r['tr'] = int(time.time())
        dia = datetime.fromtimestamp(r['t'], BRT).strftime('%Y-%m-%d')
        L = self.kv.jget(P + 'dia:' + dia, []) or []
        L.insert(0, r)
        self.kv.jset(P + 'dia:' + dia, L[:3000], ex=86400 * 45)


def resumo(L):
    out = {}
    for x in L:
        if x.get('res') not in ('win', 'loss'):
            continue
        b = out.setdefault(x['s'], {}).setdefault(x['e'], {'n': 0, 'w': 0, 'r': 0.0, 'pm': []})
        b['n'] += 1
        b['w'] += 1 if x['res'] == 'win' else 0
        b['r'] = round(b['r'] + float(x.get('r') or 0), 3)
        if x.get('pm'):
            b['pm'].append(float(x['pm']))
    for s in out:
        for e in out[s]:
            b = out[s][e]
            b['acerto'] = round(b['w'] * 100.0 / b['n'], 1) if b['n'] else None
            pm = sum(b['pm']) / len(b['pm']) if b['pm'] else None
            b['pm'] = round(pm, 3) if pm else None
            b['empate'] = round(100.0 / (1 + pm), 1) if pm else round(100.0 * (1 + CUSTO_R) / 2, 1)
            be, n = b['empate'] / 100.0, b['n']   # V3: leitura estatística
            z = (b['w'] / float(n) - be) / math.sqrt(be * (1 - be) / n) if n else 0
            b['z'] = round(z, 2)
            b['sig'] = 'cedo' if n < 30 else 'acima' if z >= 2 else 'abaixo' if z <= -2 else 'sorte'
            b['sigt'] = {'cedo': 'cedo (menos de 30)', 'acima': 'acima de verdade', 'abaixo': 'abaixo de verdade', 'sorte': 'ainda pode ser sorte'}[b['sig']]
    return out


def register_sala_mercados(app):
    from flask import request, jsonify
    mt = Motor()

    @app.before_request
    def _smk_garante():
        try:
            mt.garante()
        except Exception:
            pass

    @app.route('/api/admin/sala-mercados/status', methods=['GET'])
    def _smk_status():
        s = os.environ.get('ADMIN_SENHA', '')
        if not s or (request.headers.get('X-Admin-Token') or request.args.get('senha', '')) != s:
            return jsonify({'ok': False, 'erro': 'sem acesso'}), 403
        try:
            dias = max(1, min(int(request.args.get('dias', 1)), 30))
        except Exception:
            dias = 1
        L = []
        hoje = datetime.now(BRT)
        for i in range(dias):
            L += mt.kv.jget(P + 'dia:' + (hoje - timedelta(days=i)).strftime('%Y-%m-%d'), []) or []
        ver = 2 if str(request.args.get('v') or '') == '2' else 3   # V3: placar novo (v3) ou o antigo (até 22/12)
        L = [x for x in L if (x.get('v') == 3) == (ver == 3)]
        ES = ESTR if ver == 3 else ESTR_V2
        hb = mt.kv.get(P + 'hb')
        return jsonify({'ok': True, 'versao': VERSAO, 'dias': dias, 'motor': bool(hb) and time.time() - float(hb) < 300,
                        'erro': EST['erro'], 'mercados': {k: dict(v, nome=MERC[k]['nome']) for k, v in EST['mercados'].items()},
                        'nomes': {k: v['nome'] for k, v in MERC.items()}, 'estrategias': ES, 'ver': ver,
                        'cfg': {k: {kk: vv for kk, vv in v.items() if kk != 'nome'} for k, v in MERC.items()}, 'custo_r': CUSTO_R,
                        'resumo': resumo(L), 'abertos': mt.kv.jget(P + 'abertos', []) or [], 'ultimos': L[:60]})

    log('%s registrada' % VERSAO)
    return mt
