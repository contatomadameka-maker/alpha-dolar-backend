# -*- coding: utf-8 -*-
"""NUVEM-ESPECTRO-V1 — Alpha Espectro no servidor (aceso na nuvem): funciona com a página fechada e aparece igual no PC e no celular.

O mesmo motor da página (bot-espectro.html, ALPHA ESPECTRO v3):
- lê os 10 mercados (histórico de 1000 ticks + ao vivo, até 1600 por mercado);
- 7 famílias de contrato de 1 tick: Par/Ímpar, Acima 4/Abaixo 5, Acima 1-3/Abaixo 6-8, Acima 5-7/Abaixo 2-4, Iguala, Difere, Sobe/Desce;
- validação medida por VANTAGEM sobre o acerto natural de cada contrato: histórico (60%) -> teste (40%) -> AO VIVO sem dinheiro;
- depois de uma perda, o contrato entra em quarentena naquele mercado até acertar de novo ao vivo;
- gerenciamento: Fixa / Pausa / Gale multiplicado / Livre / Escada; Modo Sprint; proteção de lucro (60% da meta); meta e limite estrito;
- Modo Calmo, trava em degraus e "Minhas estratégias" (gatilho do usuário), iguais ao Prisma.

Rotas: POST /api/nuvem-espectro/ligar|desligar|estado|zerar {token, conta[, cfg]} · GET /api/admin/nuvem-espectro (X-Admin-Token)
"""
import os, json, time, math, uuid, threading, atexit, hashlib
from datetime import datetime, timedelta, timezone

try:
    from nuvem_digitos import KV, Conexao, contas_do_token, _nivel_plano, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, Conexao, contas_do_token, _nivel_plano, log as _log   # noqa

VERSAO = 'NUVEM-ESPECTRO-V1'
MERC = ['R_10', 'R_25', 'R_50', 'R_75', 'R_100', '1HZ10V', '1HZ25V', '1HZ50V', '1HZ75V', '1HZ100V']
NOME = {'R_10': 'Vol 10', 'R_25': 'Vol 25', 'R_50': 'Vol 50', 'R_75': 'Vol 75', 'R_100': 'Vol 100', '1HZ10V': 'V10 (1s)',
        '1HZ25V': 'V25 (1s)', '1HZ50V': 'V50 (1s)', '1HZ75V': 'V75 (1s)', '1HZ100V': 'V100 (1s)'}
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
P = 'nuvem_esp:'
K_LISTA, K_LIDER, K_MOTOR, K_DV = P + 'lista', P + 'lider', P + 'motor', P + 'dv'
BRT = timezone(timedelta(hours=-3))
FAMS = ['pi', 'ou', 'ob', 'rf', 'oa', 'ig', 'df']
TIPOS = {}   # id -> {n, ct, b, f, mask, rf, nat, sd}   (igual à página: 7 famílias, 40 contratos de 1 tick)


def _tp(i, n, ct, b, f, fn):
    mask = [bool(fn(d)) for d in range(10)] if fn else None
    nat = (sum(mask) / 10.0) if mask else 0.5
    TIPOS[i] = {'n': n, 'ct': ct, 'b': b, 'f': f, 'mask': mask, 'rf': mask is None, 'nat': nat, 'sd': math.sqrt(nat * (1 - nat))}


_tp('EVEN', 'PAR', 'DIGITEVEN', None, 'pi', lambda d: d % 2 == 0)
_tp('ODD', 'ÍMPAR', 'DIGITODD', None, 'pi', lambda d: d % 2 == 1)
_tp('O4', 'ACIMA DE 4', 'DIGITOVER', '4', 'ou', lambda d: d > 4)
_tp('U5', 'ABAIXO DE 5', 'DIGITUNDER', '5', 'ou', lambda d: d < 5)
for _t in (1, 2, 3):
    _tp('O%d' % _t, 'ACIMA DE %d' % _t, 'DIGITOVER', str(_t), 'ob', (lambda t: lambda d: d > t)(_t))
for _t in (6, 7, 8):
    _tp('U%d' % _t, 'ABAIXO DE %d' % _t, 'DIGITUNDER', str(_t), 'ob', (lambda t: lambda d: d < t)(_t))
for _t in (5, 6, 7):
    _tp('O%d' % _t, 'ACIMA DE %d' % _t, 'DIGITOVER', str(_t), 'oa', (lambda t: lambda d: d > t)(_t))
for _t in (2, 3, 4):
    _tp('U%d' % _t, 'ABAIXO DE %d' % _t, 'DIGITUNDER', str(_t), 'oa', (lambda t: lambda d: d < t)(_t))
for _t in range(10):
    _tp('M%d' % _t, 'IGUALA %d' % _t, 'DIGITMATCH', str(_t), 'ig', (lambda t: lambda d: d == t)(_t))
    _tp('D%d' % _t, 'DIFERE DE %d' % _t, 'DIGITDIFF', str(_t), 'df', (lambda t: lambda d: d != t)(_t))
_tp('RISE', 'SOBE', 'CALL', None, 'rf', None)
_tp('FALL', 'DESCE', 'PUT', None, 'rf', None)
RIG = {'normal': {'nIn': 50, 'kIn': .12, 'nOut': 30, 'kOut': .10, 'nVivo': 12, 'kVivo': .10},
       'alto': {'nIn': 70, 'kIn': .14, 'nOut': 45, 'kOut': .12, 'nVivo': 20, 'kVivo': .12},
       'max': {'nIn': 90, 'kIn': .16, 'nOut': 60, 'kOut': .14, 'nVivo': 30, 'kVivo': .14}}
CALMO = {'calmo': {'tr': 40, 'ac': 3, 'it': 20, 'pp': 2, 'pm': 3}, 'normal': {'tr': 50, 'ac': 2, 'it': 10, 'pp': 3, 'pm': 2},
         'rapido': {'tr': 60, 'ac': 1, 'it': 4, 'pp': 0, 'pm': 1}}
MIN_T, MAX_T = 300, 1600
PAY = {}   # 'ct|barreira' -> pagamento real visto nas compras (para todos)


def paga(t, pay=None):
    T = TIPOS[t]
    k = (pay or {}).get(T['ct'] + '|' + (T['b'] or '')) or PAY.get(T['ct'] + '|' + (T['b'] or ''))
    if k:
        return float(k)
    n = T['nat']
    return max(0.02, (0.925 + 0.075 * max(0, n - 0.5)) / n - 1)


# mercados (no processo): preços, hora e dígitos
MK = {s: {'px': [], 'ep': [], 'dg': [], 'pip': None, 'hist': 0, 'cnt': None, 'tchg': 0.0, 'tlt': 0.0} for s in MERC}
PADS = {r: {s: [] for s in MERC} for r in RIG}   # padrões aprovados por rigor
DV = {r: {} for r in RIG}                         # validação ao vivo por rigor: id -> {n, w, desde}
EST = {'pausa': False, 'ws': '', 'ticks': 0, 'testados': 0, 'rigs': set(['alto']), 'an': 0}
LK = threading.RLock()
PEST_ENT = {'EVEN': 'EVEN', 'ODD': 'ODD', 'OVER': 'O4', 'UNDER': 'U5', 'RISE': 'RISE', 'FALL': 'FALL'}   # estratégia -> contrato do Espectro

# ---- PZ-EST-V1: estratégias do usuário (gatilho) — mesmas regras da página (js/prisma-estrategias.js) ----
PEST_TOK = set('PIABSD0123456789')


def _pest_cfg(L):
    out = []
    for e in (L if isinstance(L, list) else [])[:20]:
        try:
            seq = [str(x) for x in (e.get('seq') or [])][:8]
            ent = str(e.get('ent') or '')
            if not seq or ent not in PEST_ENT or any(x not in PEST_TOK for x in seq):
                continue
            out.append({'id': (str(e.get('id') or '')[:24] or 'e%d' % len(out)), 'nome': str(e.get('nome') or 'estratégia')[:40], 'seq': seq, 'ent': ent,
                        'esp': int(max(0, min(20, int(float(e.get('esp') or 0))))), 'mk': e.get('mk') if e.get('mk') in MERC else 'todos'})
        except Exception:
            continue
    return out


def _pest_casa(tok, dg, px, i):
    if i < 0 or i >= len(dg):
        return False
    if tok in ('S', 'D'):
        if i < 1:
            return False
        r = px[i] - px[i - 1]
        return r > 0 if tok == 'S' else r < 0
    d = dg[i]
    if tok == 'P':
        return d % 2 == 0
    if tok == 'I':
        return d % 2 == 1
    if tok == 'A':
        return d >= 5
    if tok == 'B':
        return d <= 4
    return d == int(tok)


def _pest_res(ent, dg, px, j):
    if ent in ('RISE', 'FALL'):
        if j + 2 >= len(px):
            return None
        r = px[j + 2] - px[j + 1]
        return r > 0 if ent == 'RISE' else r < 0
    if j + 1 >= len(dg):
        return None
    o = dg[j + 1]
    return {'EVEN': o % 2 == 0, 'ODD': o % 2 == 1, 'OVER': o > 4, 'UNDER': o < 5}[ent]


def _pest_idx(ep, e):
    for k in range(len(ep) - 1, -1, -1):
        if ep[k] == e:
            return k
        if ep[k] < e:
            return None
    return None


def _pest_passo(u, novos):
    """acompanha ao vivo (sem dinheiro) cada estratégia e devolve, por mercado, a que quer entrar agora"""
    L = u.get('ests') or []
    if not L:
        return {}
    st = u.setdefault('pest', {'w': {}, 'pend': [], 'v': {}})
    cand = {}
    for m in novos:
        with LK:
            dg, px, ep = list(MK[m]['dg']), list(MK[m]['px']), list(MK[m]['ep'])
        if len(dg) < 4 or len(dg) != len(px) or len(ep) != len(dg):
            continue
        i = len(dg) - 1
        rest = []
        for q in st['pend']:
            if q[1] != m:
                rest.append(q)
                continue
            j = _pest_idx(ep, q[2])
            if j is None:
                continue
            r = _pest_res(q[3], dg, px, j)
            if r is None:
                rest.append(q)
                continue
            v = st['v'].setdefault(q[0], {'n': 0, 'w': 0, 'sw': 0, 'sl': 0})
            v['n'] += 1
            if r:
                v['w'] += 1
                v['sw'], v['sl'] = v['sw'] + 1, 0
            else:
                v['sl'], v['sw'] = v['sl'] + 1, 0
        st['pend'] = rest[-300:]
        for e in L:
            if e['mk'] != 'todos' and e['mk'] != m:
                continue
            ch, dec = e['id'] + '|' + m, False
            w = st['w'].get(ch)
            if w:
                j0 = _pest_idx(ep, w[0])
                if j0 is None:
                    st['w'].pop(ch, None)
                elif i - j0 >= int(w[1]):
                    st['w'].pop(ch, None)
                    dec = True
            elif all(_pest_casa(a, dg, px, i - len(e['seq']) + 1 + k) for k, a in enumerate(e['seq'])):
                if e['esp'] > 0:
                    st['w'][ch] = [ep[i], e['esp']]
                else:
                    dec = True
            if not dec:
                continue
            st['pend'].append([e['id'], m, ep[i], e['ent']])
            if m not in cand:
                v = st['v'].get(e['id']) or {}
                cand[m] = {'id': 'est:' + e['id'], 's': m, 'mk': NOME[m] + ' · 🎯 ' + e['nome'], 'c': 'EST', 't': PEST_ENT[e['ent']], 'f': TIPOS[PEST_ENT[e['ent']]]['f'], 'nat': .5, 'st': 'pronto',
                           'v': {'sw': int(v.get('sw') or 0), 'sl': int(v.get('sl') or 0)}}
    return cand


def log(*a):
    _log('[Espectro]', *a)


def r2(v):
    return round(float(v) + 1e-9, 2)


def f2(v):
    return ('−' if v < 0 else '+') + '$%.2f' % abs(v)


def w2(v):
    return '$%.2f' % abs(float(v))


def dig(q, pip):
    return int(('%.*f' % (int(pip), float(q)))[-1])


def _piso_deg(u, s):   # DEGRAU-NUVEM-V1
    try:
        D = float(u.get('D') or 0)
        pico = float((s or {}).get('pico') or 0)
    except Exception:
        return 0.0
    if D <= 0 or pico < D - 1e-9:
        return 0.0
    dp = int(u.get('dgp') or 0)   # DEGRAU-PCT-V1: com %, a partir de D guarda essa % do maior lucro e vai subindo junto
    if dp > 0:
        return round(math.floor(pico * dp + 1e-6) / 100.0 + 1e-9, 2)
    return round(math.floor(pico / D + 1e-9) * D * 0.5 + 1e-9, 2)


def _deg_sobe(u, s):
    if float(u.get('D') or 0) <= 0:
        return None
    s['pico'] = max(float(s.get('pico') or 0), float(s.get('pl') or 0))
    pz = _piso_deg(u, s)
    if pz > float(s.get('piso') or 0) + 1e-9:
        s['piso'] = pz
        return pz
    return None


def _extrato(conta, tipo, cid, sym, stake, pl, tp):
    try:
        from nuvem_clique import _extrato as _ex
    except Exception:
        try:
            from backend.nuvem_clique import _extrato as _ex   # noqa
        except Exception:
            return
    try:
        _ex(conta, tipo, cid, sym, stake, pl, 'espectro', 'Alpha Espectro', tp)
    except Exception as e:
        log('extrato', str(e)[:120])


# ---------------- o motor de padrões (igual à página) ----------------
def ctx(dg, px, n):
    a = []
    for o in range(1, 4):
        if n - o + 1 < 0:
            break
        a.append('P' + ''.join('I' if dg[i] % 2 else 'P' for i in range(n - o + 1, n + 1)))
    a.append('D%d' % dg[n])
    s = ''
    for o in range(3):
        c = n - o
        if c < 1:
            break
        l = px[c] - px[c - 1]
        s = ('S' if l > 0 else 'C' if l < 0 else '=') + s
        a.append('R' + s)
    return a


def conta_mk(dg, px):
    """contagens de histórico (60%) e teste (40%): por contexto, quantas vezes saiu cada dígito e quantas subiu/desceu"""
    a = len(dg)
    h = int(math.floor(.6 * a))
    g, y = {}, {}
    for o in range(3, a - 2):
        T = g if o < h else y
        S, b = dg[o + 1], px[o + 2] - px[o + 1]
        for c in ctx(dg, px, o):
            w = T.get(c)
            if w is None:
                w = T[c] = {'n': 0, 'h': [0] * 10, 'up': 0, 'dn': 0}
            w['n'] += 1
            w['h'][S] += 1
            if b > 0:
                w['up'] += 1
            elif b < 0:
                w['dn'] += 1
    return g, y


def _rt(w, T, t):
    if not w:
        return 0, 0
    if T['rf']:
        return w['up'] + w['dn'], (w['up'] if t == 'RISE' else w['dn'])
    return w['n'], sum(w['h'][d] for d in range(10) if T['mask'][d])


def pads_rig(s, cnt, rig):
    g, y = cnt
    E = RIG[rig]
    R, agora = [], time.time()
    D = DV[rig]
    for c, w in g.items():
        a = y.get(c)
        for t, T in TIPOS.items():
            EST['testados'] += 1
            nA, kA = _rt(w, T, t)
            if nA < E['nIn']:
                continue
            pa = kA / float(nA)
            if pa - T['nat'] < E['kIn'] * T['sd']:
                continue
            nB, kB = _rt(a, T, t)
            if nB < E['nOut']:
                continue
            pb = kB / float(nB)
            if pb - T['nat'] < E['kOut'] * T['sd']:
                continue
            pid = s + '|' + c + '|' + t
            v = D.get(pid)
            if v and v['n'] >= E['nVivo'] and v['w'] / float(v['n']) - T['nat'] < E['kVivo'] * T['sd'] and agora - v['desde'] > 1800:
                v = None
            if not v:
                v = D[pid] = {'n': 0, 'w': 0, 'desde': agora}
            vp = v['w'] / float(v['n']) if v['n'] else 0
            if v['n'] >= E['nVivo']:
                st = 'pronto' if (vp - T['nat'] >= E['kVivo'] * T['sd'] and vp >= 1 / (1 + paga(t)) + .005) else 'reprovado'
            else:
                st = 'vivo'
            if st == 'reprovado':
                continue
            R.append({'id': pid, 's': s, 'mk': NOME[s], 'c': c, 't': t, 'f': T['f'], 'nat': T['nat'], 'pA': round(pa, 4), 'nA': nA,
                      'pB': round(pb, 4), 'nB': nB, 'eB': round(pb - T['nat'], 4), 'st': st})
    R.sort(key=lambda x: (0 if x['st'] == 'pronto' else 1, -x['eB']))
    return R


def analisa_mk(s):
    m = MK[s]
    with LK:
        dg, px = list(m['dg']), list(m['px'])
    if len(dg) < MIN_T or len(dg) != len(px):
        for r in RIG:
            PADS[r][s] = []
        return
    cnt = conta_mk(dg, px)
    for r in list(EST['rigs']):
        PADS[r][s] = pads_rig(s, cnt, r)


def vivo_tick(s):
    """validação AO VIVO a cada tick (igual à página): dígitos pelo contexto de 2 ticks atrás, sobe/desce pelo de 3"""
    m = MK[s]
    dg, px = m['dg'], m['px']
    e = len(dg)
    if e < 6 or len(px) != e:
        return
    cd, ultimo = set(ctx(dg, px, e - 2)), dg[e - 1]
    cr, r = set(ctx(dg, px, e - 3)), px[e - 1] - px[e - 2]
    for rg in list(EST['rigs']):
        D = DV[rg]
        for p in PADS[rg][s]:
            T = TIPOS[p['t']]
            if T['rf']:
                if p['c'] not in cr or r == 0:
                    continue
                ok = (r > 0) == (p['t'] == 'RISE')
            else:
                if p['c'] not in cd:
                    continue
                ok = T['mask'][ultimo]
            v = D.get(p['id'])
            if v:
                v['n'] += 1
                if ok:
                    v['w'] += 1


def poe_tick(s, ep, q, pip=None):
    m = MK[s]
    with LK:
        if m['ep'] and ep <= m['ep'][-1]:
            return False
        if pip is not None:
            if m['pip'] != int(pip):
                m['pip'] = int(pip)
                m['dg'] = [dig(x, m['pip']) for x in m['px']]
        p = m['pip'] if m['pip'] is not None else 2
        m['px'].append(float(q))
        m['ep'].append(int(ep))
        m['dg'].append(dig(q, p))
        if len(m['px']) > MAX_T:
            del m['px'][:-MAX_T], m['ep'][:-MAX_T], m['dg'][:-MAX_T]
        m['tlt'] = time.time()
        vivo_tick(s)
    return True


def poe_hist(s, times, prices, pip=None):
    m = MK[s]
    with LK:
        if pip is None:
            pip = m['pip']
        if pip is None:
            dd = 0
            for x in prices[-50:]:
                t = repr(float(x))
                if '.' in t:
                    dd = max(dd, len(t.split('.')[1]))
            pip = dd or 2
        m['pip'] = int(pip)
        H = [(int(e), float(q)) for e, q in zip(times, prices)]
        if not H:
            return
        resto = [(e, q) for e, q in zip(m['ep'], m['px']) if e > H[-1][0]]
        T = (H + resto)[-MAX_T:]
        m['ep'] = [x[0] for x in T]
        m['px'] = [x[1] for x in T]
        m['dg'] = [dig(x[1], m['pip']) for x in T]
        m['hist'] = len(H)


# ---------------- o robô ----------------
class NuvemEspectro(object):
    def __init__(self):
        self.kv = KV()
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.pid = None
        self.lider = False
        self.trab = {}
        self.lock = threading.Lock()

    def garante(self):
        if self.pid == os.getpid():
            return
        with self.lock:
            if self.pid == os.getpid():
                return
            self.pid = os.getpid()
            self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
            self.trab = {}
            try:
                dv = self.kv.jget(K_DV) or {}
                for r in RIG:
                    if isinstance(dv.get(r), dict):
                        DV[r].update(dv[r])
            except Exception:
                pass
            threading.Thread(target=self.leitor, daemon=True).start()
            threading.Thread(target=self.analista, daemon=True).start()
            threading.Thread(target=self.vigia, daemon=True).start()
            log('threads no processo', self.pid)

    def cfg(self, conta):
        return self.kv.jget(P + 'u:' + conta) or {}

    def salva(self, conta, u):
        self.kv.jset(P + 'u:' + conta, {k: v for k, v in u.items() if k != 'ligado'}, ex=86400 * 30)

    def ligado(self, conta):
        return self.kv.get(P + 'on:' + conta) == '1'

    def liga(self, conta, on):
        self.kv.set(P + 'on:' + conta, '1' if on else '0')

    def lista(self):
        return self.kv.jget(K_LISTA, []) or []

    def op_log(self, conta, reg):
        k = P + 'ops:' + conta
        L = self.kv.jget(k, []) or []
        L.insert(0, reg)
        self.kv.jset(k, L[:200], ex=86400 * 30)

    def dia(self, conta, pl):
        k = P + 'dia:' + conta + ':' + datetime.now(BRT).strftime('%Y-%m-%d')
        try:
            v = float(self.kv.get(k) or 0)
        except Exception:
            v = 0.0
        self.kv.set(k, str(r2(v + pl)), ex=86400 * 10)

    def sou_lider(self):
        v = self.kv.get(K_LIDER)
        if v == self.eu:
            self.kv.set(K_LIDER, self.eu, ex=20)
            self.lider = True
        elif v in (None, ''):
            self.lider = self.kv.setnx(K_LIDER, self.eu, 20)
        else:
            self.lider = False
        return self.lider

    # --- leitura dos mercados (WebSocket público) ---
    def leitor(self):
        import websocket
        idx = 0
        while not EST['pausa']:
            if not self.lista():
                time.sleep(5)
                continue
            url = WS_URLS[idx % len(WS_URLS)]
            ws = None
            try:
                ws = websocket.create_connection(url, timeout=15, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaEspectro nuvem)'])
                mapa = {}
                for i, s in enumerate(MERC):
                    mapa[i + 1] = s
                    ws.send(json.dumps({'ticks': s, 'subscribe': 1, 'req_id': i + 1}))
                for i, s in enumerate(MERC):
                    mapa[100 + i] = s
                    ws.send(json.dumps({'ticks_history': s, 'end': 'latest', 'count': 1000, 'style': 'ticks', 'req_id': 100 + i}))
                ws.settimeout(10)
                EST['ws'], sem, ult_ping = '', time.time(), time.time()
                while not EST['pausa']:
                    if time.time() - ult_ping > 25:
                        ws.send('{"ping": 1}')
                        ult_ping = time.time()
                    if time.time() - sem > 45:
                        raise Exception('nenhum tick em 45 s')
                    try:
                        raw = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    if not raw:
                        raise Exception('conexão fechada')
                    m = json.loads(raw)
                    if m.get('msg_type') == 'history':
                        s = (m.get('echo_req') or {}).get('ticks_history') or mapa.get(m.get('req_id'))
                        h = m.get('history') or {}
                        if s in MK and h.get('prices'):
                            poe_hist(s, h.get('times') or [], h.get('prices') or [], m.get('pip_size'))
                            MK[s]['tchg'] = 0
                        continue
                    t = m.get('tick')
                    if not t or t.get('quote') is None:
                        continue
                    s = t.get('symbol') or t.get('underlying_symbol') or mapa.get(m.get('req_id'))
                    if s not in MK:
                        continue
                    sem = time.time()
                    if poe_tick(s, int(t.get('epoch') or time.time()), t['quote'], t.get('pip_size')):
                        EST['ticks'] += 1
                        if EST['ticks'] % 50 == 0:
                            self.kv.set(K_MOTOR, str(int(time.time())), ex=60)
            except Exception as e:
                EST['ws'] = ('%s -> %s' % (url.split('/')[2], e))[:200]
                idx += 1
                time.sleep(3)
            finally:
                try:
                    if ws:
                        ws.close()
                except Exception:
                    pass

    def analista(self):
        ult_dv = time.time()
        while not EST['pausa'] and self.pid == os.getpid():
            try:
                if self.lista():
                    t0 = time.time()
                    for s in MERC:
                        analisa_mk(s)
                    EST['an'] = round(time.time() - t0, 2)
                    if self.lider and time.time() - ult_dv > 60:
                        ult_dv = time.time()
                        self.kv.jset(K_DV, {r: {k: v for k, v in DV[r].items() if v.get('n')} for r in RIG}, ex=86400 * 3)
            except Exception as e:
                log('analista', e)
            time.sleep(6)

    def vigia(self):
        while not EST['pausa'] and self.pid == os.getpid():
            try:
                if self.sou_lider():
                    rigs = set()
                    for conta in self.lista():
                        if self.ligado(conta):
                            rigs.add(self.cfg(conta).get('rig') or 'alto')
                            t = self.trab.get(conta)
                            if t is None or not t.is_alive():
                                t = threading.Thread(target=self.trabalha, args=(conta,), daemon=True)
                                self.trab[conta] = t
                                t.start()
                    novos = rigs - EST['rigs']
                    EST['rigs'] = EST['rigs'] | rigs if rigs else EST['rigs']
                    for r in novos:
                        for s in MERC:
                            try:
                                analisa_mk(s)
                            except Exception:
                                pass
            except Exception as e:
                log('vigia', e)
            time.sleep(4)

    def para(self, conta, u, motivo):
        self.liga(conta, False)
        u['parado'], u['t_parou'], u['fase'] = motivo, int(time.time()), 'parado'
        self.salva(conta, u)
        self.op_log(conta, {'t': int(time.time()), 'aviso': motivo})
        log('%s…%s parado: %s' % (conta[:3], conta[-3:], motivo))

    def trabalha(self, conta):
        c, hb, sb, tf = None, 0, 0, 0
        u = self.cfg(conta)
        vistos = {}
        while self.ligado(conta) and not EST['pausa'] and self.lider:
            try:
                if not u:
                    return
                if c is None or c.tok != u.get('tok'):
                    c = Conexao(u.get('tok', ''), conta)
                mudou = False
                if self.kv.get(P + 'zerar:' + conta) == '1' and not u.get('ab'):
                    self.kv.set(P + 'zerar:' + conta, '0', ex=60)
                    u['sess'] = zera_sess()
                    mudou = True
                if time.time() - hb > 5:
                    hb = time.time()
                    self.kv.set(P + 'hb:' + conta, str(int(hb)), ex=600)
                if time.time() - sb > 30:
                    sb = time.time()
                    try:
                        r = c.req({'balance': 1}, 6)
                        if (r.get('balance') or {}).get('balance') is not None:
                            u['saldo'] = float(r['balance']['balance'])
                            mudou = True
                    except PermissionError:
                        raise
                    except Exception:
                        pass
                if u.get('ab'):
                    fim = self.confere(conta, c, u)
                    if fim:
                        mudou = True
                        if fim == 'parou':
                            return
                else:
                    fim = self.passo(conta, c, u, vistos)
                    if fim == 'parou':
                        return
                    mudou = bool(fim) or mudou
                if mudou or time.time() - tf > 3:
                    tf = time.time()
                    u['t_upd'] = int(time.time())
                    self.salva(conta, u)
                else:
                    time.sleep(0.05)
                if not self.ligado(conta):
                    break
            except PermissionError:
                return self.para(conta, u, 'SUA SESSÃO NA DERIV EXPIROU: abra o Alpha Espectro e acenda de novo na nuvem')
            except Exception as ex:
                log('trabalha', conta[-3:], ex)
                time.sleep(1.5)
        if u and not self.ligado(conta):
            pm = self.kv.get(P + 'pmot:' + conta)
            if pm:
                u['parado'], u['t_parou'], u['fase'] = pm, int(time.time()), 'parado'
            self.salva(conta, u)

    # --- quanto entrar ---
    def base(self, u):
        b = max(0.35, float(u.get('stake') or 0.35))
        pct = float(u.get('pct') or 0)
        if pct > 0:
            if int(u['sess'].get('seq') or 0) and u.get('bcache'):
                return float(u['bcache'])
            sd = u.get('saldo')
            if sd:
                x = math.floor(float(sd) * pct) / 100.0
                if float(u.get('pmax') or 0) > 0:
                    x = min(x, float(u['pmax']))
                b = max(0.35, r2(x))
                u['bcache'] = b
        return r2(b)

    def stake(self, u, k):
        s = u['sess']
        e = self.base(u)
        seq, ger = int(s.get('seq') or 0), u.get('ger') or 'pausa'
        if not seq or ger in ('fixa', 'pausa'):
            return e
        if ger == 'mult':
            return e if seq > int(u.get('gales') or 2) else r2(e * math.pow(float(u.get('mult') or 2.3), seq))
        return r2(max(e, (float(s.get('perdaSeq') or 0) + e * k) / k))

    def quarentena(self, u, p):
        """depois de uma perda, aquele contrato naquele mercado fica de quarentena: cada padrão precisa acertar de novo ao vivo"""
        q = (u.get('quar') or {}).get(p['s'] + '|' + p['t'])
        if not q:
            return False
        v = DV[u.get('rig') or 'alto'].get(p['id']) or {}
        n, w = int(v.get('n') or 0), int(v.get('w') or 0)
        b = q.get(p['id'])
        if b == 'ok':
            return False
        if b is None or n < b[0]:
            q[p['id']] = [n, w]
            return True
        dn, dw = n - b[0], w - b[1]
        if dn >= 5 and dw / float(dn) >= TIPOS[p['t']]['nat']:
            q[p['id']] = 'ok'
            return False
        if dn >= 12:
            q[p['id']] = [n, w]
        return True

    # --- espera o padrão ---
    def passo(self, conta, c, u, vistos):
        s, agora = u['sess'], time.time()
        cm = u.get('cm') or {}
        rig = u.get('rig') or 'alto'
        if agora < float(u.get('prox') or 0):
            return False
        novos = []
        with LK:
            for m in MERC:
                ep = MK[m]['ep'][-1] if MK[m]['ep'] else 0
                if ep and ep != vistos.get(m):
                    vistos[m] = ep
                    if agora - MK[m]['tlt'] < 0.9:
                        novos.append(m)
        fam = u.get('fam') or ['pi', 'ou', 'rf']
        prontos = sum(1 for m in MERC if any(p['st'] == 'pronto' for p in PADS[rig][m]))
        u['acesos'] = prontos
        mud = False
        if not u.get('fase') or agora - float(u.get('tf') or 0) > 2:
            u['tf'] = agora
            tot = sum(len(MK[m]['dg']) >= MIN_T for m in MERC)
            if tot < len(MERC):
                u['fase'] = '📡 lendo ticks · %d/%d mercados prontos' % (tot, len(MERC))
            elif agora < float(cm.get('pausaAte') or 0):
                u['fase'] = '⏸ Modo Calmo: pausa depois de %d perdas · volta em %d s' % (int(cm.get('pp') or 0), int(float(cm['pausaAte']) - agora) + 1)
            elif u.get('modo') == 'est':
                u['fase'] = '🎯 aceso · esperando o gatilho das suas estratégias'
            else:
                u['fase'] = '✨ ACESO · ESPERANDO PADRÃO (%d mercado(s) com padrão pronto)' % prontos
            mud = True
        if not novos:
            return mud
        cand = _pest_passo(u, novos)   # PZ-EST-V1: estratégias do usuário
        if u.get('modo') == 'est':
            prontos = 99
        if cm.get('on'):
            if agora < float(cm.get('pausaAte') or 0) or prontos < int(cm.get('ac') or 0) or agora - float(u.get('ultOp') or 0) < max(4, int(cm.get('it') or 0)):
                return mud
        elif agora - float(u.get('ultOp') or 0) < 4:
            return mud
        if agora < float(u.get('pausaAte') or 0):
            return mud
        seq, ger = int(s.get('seq') or 0), u.get('ger') or 'pausa'
        pmin, vmin = float(u.get('pmin') or 0), float(u.get('vmin') or 0)

        def G(f):
            return f in fam or (ger == 'escada' and f in ('ob', 'df'))
        for m in novos:
            if u.get('ent') == 'fixo' and m != u.get('mkF'):
                continue
            with LK:
                dg, px = list(MK[m]['dg']), list(MK[m]['px'])
            if len(dg) < 4 or len(dg) != len(px):
                continue
            cx = set(ctx(dg, px, len(dg) - 1))
            L = []
            for p in (PADS[rig][m] if u.get('modo') != 'est' else []):
                if p['c'] not in cx or p['st'] != 'pronto':
                    continue
                if not (p['f'] in fam or (seq and G(p['f']))):
                    continue
                v = DV[rig].get(p['id']) or {}
                vn = int(v.get('n') or 0)
                vp = v['w'] / float(vn) if vn else 0
                if vmin > 0 and not (vn > 0 and 100 * (vp - p['nat']) >= vmin - 1e-9):
                    continue
                k = paga(p['t'], u.get('pay'))
                if 100 * k < pmin - 1e-9:
                    continue
                if seq and ger not in ('fixa', 'pausa', 'mult') and k < .5 - 1e-9:
                    continue
                if ger == 'escada' and seq and agora - float(u.get('escDesde') or 0) <= 45 and p['nat'] < .6 - 1e-9:
                    continue
                if u.get('ent') == 'dupla' and sum(1 for mm in MERC if any(x['t'] == p['t'] and x['st'] == 'pronto' for x in PADS[rig][mm])) < 2:
                    continue
                if self.quarentena(u, p):
                    continue
                L.append((vp - p['nat'], p))
            if L:
                L.sort(key=lambda x: -x[0])
                return self.compra(conta, c, u, L[0][1])
            pe = cand.get(m) if u.get('modo') in ('est', 'ambos') else None
            if pe and TIPOS[pe['t']]['f'] in fam:
                return self.compra(conta, c, u, pe)
        return mud

    def compra(self, conta, c, u, p):
        s = u['sess']
        T = TIPOS[p['t']]
        pay = u.setdefault('pay', {})
        k = paga(p['t'], pay)
        st = self.stake(u, k)
        cm = u.get('cm') or {}
        if cm.get('on') and cm.get('armada'):
            folga = math.floor((float(s['pl']) - float(cm.get('piso') or 0)) * 100 + 1e-6) / 100.0
            if folga < 0.35:
                return self.para(conta, u, '🔒 TRAVA DE LUCRO: não cabe mais nenhuma entrada sem passar do piso garantido · resultado %s' % f2(s['pl']))
            st = min(st, folga)
        L = float(u.get('stop') or 0)
        perda = max(0.0, -float(s['pl']))
        if perda + st > L + 1e-9:
            if int(s.get('seq') or 0):
                s['seq'], s['perdaSeq'] = 0, 0.0
                st = self.stake(u, k)
                self.op_log(conta, {'t': int(time.time()), 'aviso': 'A próxima recuperação passaria do limite de perda: voltou para a entrada inicial'})
            if perda + st > L + 1e-9:
                return self.para(conta, u, '⛔ LIMITE DE PERDA protegido: a próxima entrada de %s passaria do limite de %s · resultado %s' % (w2(st), w2(L), f2(s['pl'])))
        _pz_ = _piso_deg(u, s)   # DEGRAU-NUVEM-V1
        _dgm_ = int(u.get('dgm') or 0)   # DEGRAU-ULTIMO-V1: com dgm a trava do valor guardado so confere antes do ultimo gale
        _ult_ = {'mult': int(s.get('seq') or 0) >= int(u.get('gales') or 2), 'escada': int(s.get('seq') or 0) >= 2, 'livre': False}.get(u.get('ger') or 'pausa', True)
        if _pz_ > 0 and _dgm_ and not _ult_ and (float(s['pl']) - st < -1e-9 or (not int(s.get('seq') or 0) and float(s['pl']) <= _pz_ + 1e-9)):   # DEGRAU-SALDO-V1: no meio da recuperacao so entra se o lucro da sessao cobrir
            return self.para(conta, u, '🪜 TRAVA EM DEGRAUS: parou e segurou o que tinha · a entrada de $%.2f não cabe no lucro da sessão (guardado +$%.2f) · resultado %s$%.2f' % (st, _pz_, '+' if float(s['pl']) >= 0 else '−', abs(float(s['pl']))))
        if _pz_ > 0 and (not _dgm_ or _ult_) and float(s['pl']) - st < _pz_ - 1e-9:
            return self.para(conta, u, '🪜 TRAVA EM DEGRAUS: a entrada de %s poderia descer abaixo dos +$%.2f guardados · resultado %s' % (w2(st), _pz_, f2(s['pl'])))
        if u.get('saldo') is not None and st > float(u['saldo']) + 1e-9:
            return self.para(conta, u, 'PARADO: saldo insuficiente para a entrada de %s' % w2(st))
        st = r2(max(0.35, st))
        prm = {'contract_type': T['ct'], 'amount': st, 'basis': 'stake', 'currency': u.get('moeda') or 'USD', 'duration': 1, 'duration_unit': 't'}
        if T['b'] is not None:
            prm['barrier'] = T['b']
        prm[c.symkey] = p['s']
        u['ultOp'] = time.time()
        r = c.req({'buy': 1, 'price': st, 'parameters': prm}, 10)
        msg = ((r.get('error') or {}).get('message') or '')
        if r.get('error') and ('symbol' in msg.lower() or 'Properties not allowed' in msg or 'validation' in msg.lower()):
            prm.pop(c.symkey, None)
            c.symkey = 'symbol' if c.symkey == 'underlying_symbol' else 'underlying_symbol'
            prm[c.symkey] = p['s']
            r = c.req({'buy': 1, 'price': st, 'parameters': prm}, 10)
            msg = ((r.get('error') or {}).get('message') or '')
        if r.get('error'):
            if 'rate' in msg.lower() or 'too many' in msg.lower():
                u['pausa'] = min(90, int(u.get('pausa') or 0) + 30)
                u['prox'] = time.time() + u['pausa']
                self.op_log(conta, {'t': int(time.time()), 'aviso': 'A Deriv pediu uma pausa (limite de pedidos): volto em %d s, nenhuma entrada foi feita' % u['pausa']})
                return True
            u['erros'] = int(u.get('erros') or 0) + 1
            self.op_log(conta, {'t': int(time.time()), 'aviso': 'A Deriv recusou a entrada: ' + msg[:120]})
            if u['erros'] >= 5 or 'balance' in msg.lower() or 'insufficient' in msg.lower():
                return self.para(conta, u, 'PARADO: a Deriv recusou %d entradas seguidas (%s)' % (u['erros'], msg[:90]))
            u['prox'] = time.time() + 3
            return True
        b = r.get('buy') or {}
        u['erros'], u['pausa'] = 0, 0
        try:
            bp, po = float(b.get('buy_price')), float(b.get('payout'))
            if po > bp > 0:
                pay[T['ct'] + '|' + (T['b'] or '')] = (po - bp) / bp
                PAY[T['ct'] + '|' + (T['b'] or '')] = (po - bp) / bp
        except Exception:
            pass
        u['ab'] = {'cid': b.get('contract_id'), 'st': float(b.get('buy_price') or st), 's': p['s'], 'mk': p['mk'], 'nm': T['n'], 'c': p['c'], 'id': p['id'], 't_': p['t'],
                   't': time.time(), 'seq': int(s.get('seq') or 0), 'ult': 0}
        u['fase'] = '🔮 entrou: %s · %s · %s%s' % (p['mk'], T['n'], w2(u['ab']['st']), (' · recuperação %d' % int(s.get('seq') or 0)) if int(s.get('seq') or 0) else '')
        return True

    # --- resultado ---
    def confere(self, conta, c, u):
        ab = u['ab']
        if time.time() - float(ab['t']) < 0.8 or time.time() - float(ab.get('ult') or 0) < 0.5:
            return None
        ab['ult'] = time.time()
        try:
            q = c.req({'proposal_open_contract': 1, 'contract_id': ab['cid']}, 5).get('proposal_open_contract') or {}
        except PermissionError:
            raise
        except Exception:
            q = {}
        if not (q.get('is_sold') or q.get('status') in ('won', 'lost', 'sold')):
            if time.time() - float(ab['t']) > 90:
                u.pop('ab', None)
                self.op_log(conta, {'t': int(time.time()), 'aviso': 'Sem resultado do contrato %s em 90 s: confira no histórico da Deriv' % ab['cid']})
                return 'ok'
            return None
        u.pop('ab', None)
        if not self.kv.setnx(P + 'contou:%s' % ab['cid'], '1', 86400 * 3):
            return 'ok'
        try:
            pl = r2(float(q.get('profit')))
        except Exception:
            pl = r2(float(q.get('sell_price') or 0) - float(q.get('buy_price') or ab['st']))
        won = pl > 0
        s = u['sess']
        s['pl'], s['n'] = r2(float(s['pl']) + pl), int(s['n']) + 1
        if won:
            s['w'] = int(s['w']) + 1
            s['erSeq'] = 0
        else:
            s['l'] = int(s['l']) + 1
            s['erSeq'] = int(s.get('erSeq') or 0) + 1
        self.dia(conta, pl)
        self.op_log(conta, {'t': int(time.time()), 'mk': ab['mk'], 'tipo': ab['nm'], 'st': ab['st'], 'pl': pl, 'cid': ab['cid'], 'g': ab['seq']})
        _extrato(conta, u.get('tipo'), ab['cid'], ab['s'], ab['st'], pl, ab['nm'])
        ger, gales = u.get('ger') or 'pausa', int(u.get('gales') or 2)
        if won:
            s['seq'], s['perdaSeq'] = 0, 0.0
            u['fase'] = '✅ GANHO %s · %s · %s' % (f2(pl), ab['mk'], ab['nm'])
        else:
            if ab.get('t_') and ab.get('c') != 'EST':   # quarentena: esse contrato nesse mercado precisa acertar de novo ao vivo
                v = DV[u.get('rig') or 'alto'].get(ab['id']) or {}
                u.setdefault('quar', {})[ab['s'] + '|' + ab['t_']] = {ab['id']: [int(v.get('n') or 0), int(v.get('w') or 0)]}
            u['pausaAte'] = time.time() + 3
            s['seq'] = int(s.get('seq') or 0) + 1
            s['perdaSeq'] = r2(float(s.get('perdaSeq') or 0) + abs(pl))
            u['escDesde'] = time.time()
            if ger in ('fixa', 'pausa') or (ger == 'mult' and s['seq'] > gales) or (ger == 'escada' and s['seq'] > 2):
                s['seq'], s['perdaSeq'] = 0, 0.0
            u['fase'] = '❌ PERDA %s · %s · %s%s' % (f2(pl), ab['mk'], ab['nm'], ' · DEGRAU %d' % s['seq'] if ger == 'escada' and s['seq'] else ' · QUARENTENA')
        if not s['seq']:
            u.pop('bcache', None)
        s['pico'] = max(float(s.get('pico') or 0), float(s['pl']))
        _pz_ = _deg_sobe(u, s)   # DEGRAU-NUVEM-V1
        if _pz_:
            self.op_log(conta, {'t': int(time.time()), 'aviso': '🪜 Degrau: o lucro chegou a +$%.2f · o robô guarda +$%.2f (não faz entrada que possa descer abaixo disso)' % (s['pico'], _pz_)})
        meta, L = float(u.get('meta') or 0), float(u.get('stop') or 0)
        if u.get('sprint') and int(s['w']) >= int(u.get('sAc') or 3):
            self.para(conta, u, '⚡ SPRINT COMPLETO: %d acertos nesta sessão · resultado %s' % (int(s['w']), f2(s['pl'])))
            return 'parou'
        if u.get('sprint') and int(s.get('erSeq') or 0) >= int(u.get('sEr') or 2):
            self.para(conta, u, '⚡ SPRINT ENCERRADO: %d erros seguidos · resultado %s' % (int(s['erSeq']), f2(s['pl'])))
            return 'parou'
        if meta > 0 and s['pl'] < meta - 1e-9 and u.get('trail') and not won and float(s['pico']) >= .6 * meta - 1e-9:
            self.para(conta, u, '🔒 LUCRO PROTEGIDO: a sessão já tinha passado de 60%% da meta (%s) e veio uma perda · resultado %s' % (f2(s['pico']), f2(s['pl'])))
            return 'parou'
        if meta > 0 and s['pl'] >= meta - 1e-9:
            self.para(conta, u, '🎯 META BATIDA: %s em %d operações' % (f2(s['pl']), s['n']))
            return 'parou'
        if float(s.get('piso') or 0) > 0 and s['pl'] <= float(s['piso']) + 1e-9 and not int(u.get('dgm') or 0):
            self.para(conta, u, '🪜 TRAVA EM DEGRAUS: o lucro voltou até o degrau guardado (+$%.2f) · resultado %s' % (float(s['piso']), f2(s['pl'])))
            return 'parou'
        cm = u.get('cm') or {}
        if cm.get('on'):
            cm['mx'] = max(float(cm.get('mx') or 0), float(s['pl']))
            tr = float(cm.get('tr') or 0)
            if tr > 0 and meta > 0 and not cm.get('armada') and s['pl'] >= meta * tr / 100.0 - 1e-9:
                cm['armada'] = True
                self.op_log(conta, {'t': int(time.time()), 'aviso': '🔒 Trava de meta armada (%d%% da meta): uma perda agora encerra a sessão' % tr})
            if cm.get('armada'):
                cm['piso'] = r2(float(cm['mx']) * 0.5)
            cm['seqL'] = 0 if won else int(cm.get('seqL') or 0) + 1
            if cm.get('armada') and not won:
                self.para(conta, u, '🔒 TRAVA DE LUCRO: o lucro tinha passado de %d%% da meta e veio uma perda · resultado %s' % (tr, f2(s['pl'])))
                return 'parou'
            if int(cm.get('pp') or 0) > 0 and cm['seqL'] >= int(cm['pp']):
                cm['seqL'] = 0
                cm['pausaAte'] = time.time() + int(cm.get('pm') or 1) * 60
                self.op_log(conta, {'t': int(time.time()), 'aviso': '⏸ Modo Calmo: %d perdas seguidas, pausa de %d min' % (int(cm['pp']), int(cm.get('pm') or 1))})
            u['cm'] = cm
        if L > 0 and -s['pl'] >= L - 1e-9:
            self.para(conta, u, '⛔ STOP LOSS: limite de %s alcançado · resultado %s' % (w2(L), f2(s['pl'])))
            return 'parou'
        return 'ok'


def zera_sess():
    return {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'seq': 0, 'perdaSeq': 0.0, 'erSeq': 0, 'pico': 0.0}


def register_nuvem_espectro(app):
    from flask import request, jsonify
    nv = NuvemEspectro()

    def solta():
        EST['pausa'] = True
        try:
            if nv.kv.get(K_LIDER) == nv.eu:
                nv.kv.set(K_LIDER, '', ex=1)
        except Exception:
            pass
    atexit.register(solta)

    @app.before_request
    def _nesp_garante():
        try:
            if nv.pid == os.getpid() or time.time() - getattr(nv, '_chk', 0) < 10:
                return
            nv._chk = time.time()
            if nv.lista():
                nv.garante()
        except Exception:
            pass

    cache = {}

    def dono(d):
        tok, conta = str(d.get('token') or '').strip(), str(d.get('conta') or '').strip()
        if not tok or not conta:
            return None, 'faltou token ou conta'
        h = hashlib.sha256((tok + '|' + conta).encode()).hexdigest()
        cc = cache.get(h)
        if cc and time.time() - cc[0] < 600:
            return cc[1], None
        try:
            ac = [a for a in contas_do_token(tok) if str(a.get('account_id')) == conta]
        except PermissionError:
            return None, 'sua sessão na Deriv expirou: entre de novo'
        except Exception as e:
            return None, 'Deriv não respondeu (%s)' % str(e)[:60]
        if not ac:
            return None, 'essa conta não é deste login'
        info = {'tipo': ac[0].get('account_type'), 'moeda': ac[0].get('currency') or 'USD', 'saldo': ac[0].get('balance')}
        cache[h] = (time.time(), info)
        if len(cache) > 5000:
            cache.clear()
        return info, None

    def num(v, d, lo, hi):
        try:
            return max(lo, min(hi, float(str(v).replace(',', '.'))))
        except Exception:
            return d

    def publico(u):
        return {k: v for k, v in u.items() if k not in ('tok', 'hr', 'pay', 'quar')}

    @app.route('/api/nuvem-espectro/ligar', methods=['POST'])
    def _nesp_ligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta, cf = str(d['conta']), d.get('cfg') or {}
        if nv.ligado(conta):
            return jsonify({'ok': False, 'erro': 'o Espectro já está aceso na nuvem nesta conta'}), 400
        ab0 = nv.cfg(conta).get('ab')
        if ab0 and time.time() - float(ab0.get('t') or 0) < 90:
            return jsonify({'ok': False, 'erro': 'a última entrada ainda está terminando; tente de novo em 1 minuto'}), 400
        if info.get('tipo') == 'real':
            nvp = _nivel_plano(str(d.get('token') or ''))
            if nvp is None:
                return jsonify({'ok': False, 'erro': 'não consegui confirmar o seu plano agora; tente de novo em instantes'}), 503
            if nvp < 2:
                return jsonify({'ok': False, 'erro': 'Na conta real o Alpha Espectro faz parte do plano Alpha Pro. Na demo é liberado.'}), 403
        stake = num(cf.get('stake'), 1, 0.35, 5000)
        meta, stop = num(cf.get('meta'), 0, 0, 1000000), num(cf.get('stop'), 0, 0, 1000000)
        if not (meta > 0 and stop > 0):
            return jsonify({'ok': False, 'erro': 'defina a meta e o limite de perda antes de acender'}), 400
        if stake > stop:
            return jsonify({'ok': False, 'erro': 'a entrada é maior que o limite de perda'}), 400
        fam = [x for x in (cf.get('fam') or ['pi', 'ou', 'rf']) if x in FAMS] or ['pi', 'ou', 'rf']
        cmc = cf.get('calmo') or {}
        cm = {'on': bool(cmc.get('on', True)), 'p': cmc.get('p') if cmc.get('p') in CALMO else 'calmo'}
        base_c = CALMO[cm['p']]
        for k in ('tr', 'ac', 'it', 'pp', 'pm'):
            cm[k] = int(num(cmc.get(k), base_c[k], 0, 600))
        cm.update({'mx': 0.0, 'armada': False, 'piso': 0.0, 'seqL': 0, 'pausaAte': 0})
        u = {'conta': conta, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'], 'parado': '', 't_lig': int(time.time()),
             'stake': stake, 'meta': meta, 'stop': stop, 'ger': cf.get('ger') if cf.get('ger') in ('fixa', 'pausa', 'mult', 'livre', 'escada') else 'pausa',
             'rig': cf.get('rig') if cf.get('rig') in RIG else 'alto', 'fam': fam, 'ent': cf.get('ent') if cf.get('ent') in ('forte', 'fixo', 'dupla') else 'forte',
             'mkF': cf.get('mkF') if cf.get('mkF') in MERC else 'R_100', 'vmin': num(cf.get('vmin'), 0, 0, 10), 'pmin': num(cf.get('pmin'), 0, 0, 900),
             'mult': num(cf.get('mult'), 2.3, 1.5, 3.5), 'gales': int(num(cf.get('gales'), 2, 1, 6)), 'trail': bool(cf.get('trail')),
             'sprint': bool(cf.get('sprint')), 'sAc': int(num(cf.get('sAc'), 3, 1, 20)), 'sEr': int(num(cf.get('sEr'), 2, 1, 20)),
             'pct': num(cf.get('pct'), 0, 0, 100), 'pmax': num(cf.get('pmax'), 0, 0, 100000), 'D': num(cf.get('D'), 0, 0, 100000), 'dgp': int(num(cf.get('dgp'), 0, 0, 100)) if int(num(cf.get('dgp'), 0, 0, 100)) in (30, 50, 70, 80) else 0, 'dgm': 1 if str(cf.get('dgm')) in ('1', 'ultimo') else 0,
             'modo': cf.get('modo') if cf.get('modo') in ('auto', 'est', 'ambos') else 'auto', 'ests': _pest_cfg(cf.get('ests')),
             'cm': cm, 'sess': zera_sess(), 'prox': 0, 'ultOp': 0, 'erros': 0, 'fase': 'acendendo', 'quar': {},
             'saldo': float(info['saldo']) if info.get('saldo') is not None else None, 'pay': nv.cfg(conta).get('pay') or {}}
        nv.salva(conta, u)
        nv.kv.set(P + 'pmot:' + conta, '', ex=60)
        nv.liga(conta, True)
        Ls = nv.lista()
        if conta not in Ls:
            Ls.append(conta)
            nv.kv.jset(K_LISTA, Ls)
        EST['rigs'] = EST['rigs'] | set([u['rig']])
        nv.garante()
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '✨ ESPECTRO ACESO NA NUVEM · conta %s · entrada %s · meta %s · limite %s · rigor %s · %s' % (
            info['tipo'].upper(), w2(stake), w2(meta), w2(stop), {'normal': 'Normal', 'alto': 'Alto', 'max': 'Máximo'}[u['rig']],
            {'auto': 'sinais do Espectro', 'est': 'só minhas estratégias', 'ambos': 'sinais + minhas estratégias'}[u['modo']])})
        return jsonify({'ok': True, 'cfg': publico(u)})

    @app.route('/api/nuvem-espectro/desligar', methods=['POST'])
    def _nesp_desligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        u = nv.cfg(conta)
        mot = 'Espectro apagado por você' + (' (a entrada aberta termina normalmente)' if u.get('ab') else '')
        nv.kv.set(P + 'pmot:' + conta, mot, ex=86400)
        nv.liga(conta, False)
        if u:
            u['parado'], u['t_parou'], u['fase'] = mot, int(time.time()), 'parado'
            nv.salva(conta, u)
        nv.op_log(conta, {'t': int(time.time()), 'aviso': mot})
        return jsonify({'ok': True})

    @app.route('/api/nuvem-espectro/zerar', methods=['POST'])
    def _nesp_zerar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        u = nv.cfg(conta)
        nv.kv.jset(P + 'ops:' + conta, [], ex=86400 * 30)
        if nv.ligado(conta):
            nv.kv.set(P + 'zerar:' + conta, '1', ex=60)
        elif u:
            u['sess'] = zera_sess()
            nv.salva(conta, u)
        return jsonify({'ok': True})

    @app.route('/api/nuvem-espectro/estado', methods=['POST'])
    def _nesp_estado():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        nv.garante()
        u = nv.cfg(conta)
        if u:
            u['ligado'] = nv.ligado(conta)
        rig = (u or {}).get('rig') or (d.get('rig') if d.get('rig') in RIG else 'alto')
        mt = float(nv.kv.get(K_MOTOR) or 0)
        h = nv.kv.get(P + 'hb:' + conta)
        prontos = sum(1 for m in MERC if any(p['st'] == 'pronto' for p in PADS[rig][m]))
        return jsonify({'ok': True, 'versao': VERSAO, 'cfg': publico(u) if u else None,
                        'ops': (nv.kv.jget(P + 'ops:' + conta, []) or [])[:int(num(d.get('n'), 60, 1, 200))],
                        'prontos': prontos, 'testados': EST['testados'],
                        'motor': time.time() - mt < 60, 'robo_idade': int(time.time() - float(h)) if h else None, 'saldo': info.get('saldo')})

    @app.route('/api/admin/nuvem-espectro', methods=['GET'])
    def _nesp_admin():
        s = os.environ.get('ADMIN_SENHA', '')
        if not s or request.headers.get('X-Admin-Token') != s:
            return jsonify({'ok': False}), 403
        out = []
        for conta in nv.lista():
            u = nv.cfg(conta)
            out.append({'conta': conta[:3] + '…' + conta[-3:], 'tipo': u.get('tipo'), 'ligado': nv.ligado(conta), 'parado': u.get('parado'), 'sess': u.get('sess'), 'fase': u.get('fase')})
        return jsonify({'ok': True, 'versao': VERSAO, 'lider': nv.lider, 'pid': nv.pid, 'ws': EST['ws'], 'ticks': EST['ticks'], 'analise_s': EST['an'],
                        'rigs': sorted(EST['rigs']), 'mercados': {m: len(MK[m]['dg']) for m in MERC}, 'pessoas': out})

    log('%s registrada' % VERSAO)
    return nv
