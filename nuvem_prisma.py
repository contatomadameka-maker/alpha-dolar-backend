# -*- coding: utf-8 -*-
"""NUVEM-PRISMA-V1 — Alpha Prisma no servidor (AUTOMÁTICO na nuvem): funciona com a página fechada e aparece igual no PC e no celular.

O mesmo motor da página (bot-prisma.html):
- lê os 10 mercados (histórico de 1000 ticks + ao vivo, até 1600 por mercado);
- padrões de 1 tick: contexto = últimos 1-3 par/ímpar, o último dígito, últimas 1-3 subidas/quedas;
  resultado = PAR/ÍMPAR, ACIMA DE 4/ABAIXO DE 5 (próximo dígito) e SOBE/DESCE (o tick seguinte ao de entrada);
- validação em 3 etapas: histórico (60% dos ticks), teste (40% restantes) e AO VIVO (o padrão só fica PRONTO depois de
  N casos ao vivo acima da taxa do rigor escolhido: Normal / Alto / Máximo);
- entra no padrão PRONTO cujo contexto acabou de aparecer (mesmo tick), uma operação por vez;
- gerenciamento: Fixa / Recuperar 2 tentativas / Gale multiplicado / Livre (exata até o limite) / Ciclos de gale;
- filtros: acerto mínimo ao vivo, HIT (N LOSS/WIN ao vivo do padrão antes de entrar), confirmar N do outro lado,
  entrada em % da banca, Modo Calmo (cristais acesos, intervalo, pausa depois de perdas, trava de meta);
- meta, limite de perda estrito (nenhuma entrada passa dele; "última recuperação" opcional), trava em degraus.

Rotas: POST /api/nuvem-prisma/ligar|desligar|estado|zerar {token, conta[, cfg]} · GET /api/admin/nuvem-prisma (X-Admin-Token)
"""
import os, json, time, math, uuid, threading, atexit, hashlib
from datetime import datetime, timedelta, timezone

try:
    from nuvem_digitos import KV, Conexao, contas_do_token, _nivel_plano, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, Conexao, contas_do_token, _nivel_plano, log as _log   # noqa

VERSAO = 'NUVEM-PRISMA-V1.1'   # V1.1: a tela pode mostrar os cristais/sinais da nuvem (estado com todos=1)
MERC = ['R_10', 'R_25', 'R_50', 'R_75', 'R_100', '1HZ10V', '1HZ25V', '1HZ50V', '1HZ75V', '1HZ100V']
NOME = {'R_10': 'Vol 10', 'R_25': 'Vol 25', 'R_50': 'Vol 50', 'R_75': 'Vol 75', 'R_100': 'Vol 100', '1HZ10V': 'Vol 10 (1s)',
        '1HZ25V': 'Vol 25 (1s)', '1HZ50V': 'Vol 50 (1s)', '1HZ75V': 'Vol 75 (1s)', '1HZ100V': 'Vol 100 (1s)'}
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
P = 'nuvem_prz:'
K_LISTA, K_LIDER, K_MOTOR, K_DV = P + 'lista', P + 'lider', P + 'motor', P + 'dv'
BRT = timezone(timedelta(hours=-3))
TIPOS = {'EVEN': ('PAR', 'pi', 'DIGITEVEN', None), 'ODD': ('ÍMPAR', 'pi', 'DIGITODD', None),
         'OVER': ('ACIMA DE 4', 'ou', 'DIGITOVER', '4'), 'UNDER': ('ABAIXO DE 5', 'ou', 'DIGITUNDER', '5'),
         'RISE': ('SOBE', 'rf', 'CALL', None), 'FALL': ('DESCE', 'rf', 'PUT', None)}
RIG = {'normal': {'nIn': 50, 'pIn': .56, 'nOut': 30, 'pOut': .55, 'nVivo': 12, 'pVivo': .55},
       'alto': {'nIn': 70, 'pIn': .57, 'nOut': 45, 'pOut': .56, 'nVivo': 20, 'pVivo': .56},
       'max': {'nIn': 90, 'pIn': .58, 'nOut': 60, 'pOut': .57, 'nVivo': 30, 'pVivo': .57}}
CALMO = {'calmo': {'tr': 40, 'ac': 3, 'it': 20, 'pp': 2, 'pm': 3}, 'normal': {'tr': 50, 'ac': 2, 'it': 10, 'pp': 3, 'pm': 2},
         'rapido': {'tr': 60, 'ac': 1, 'it': 4, 'pp': 0, 'pm': 1}}
MIN_T, MAX_T = 300, 1600

# mercados (no processo): preços, hora e dígitos
MK = {s: {'px': [], 'ep': [], 'dg': [], 'pip': None, 'hist': 0, 'cnt': None, 'tchg': 0.0, 'tlt': 0.0} for s in MERC}
PADS = {r: {s: [] for s in MERC} for r in RIG}   # padrões aprovados por rigor
DV = {r: {} for r in RIG}                         # validação ao vivo por rigor: id -> {n, w, sw, sl, desde}
EST = {'pausa': False, 'ws': '', 'ticks': 0, 'testados': 0, 'rigs': set(['alto']), 'an': 0}
LK = threading.RLock()

# ---- PZ-EST-V1: estratégias do usuário (gatilho) — mesmas regras da página (js/prisma-estrategias.js) ----
PEST_TOK = set('PIABSD0123456789')


def _pest_cfg(L):
    out = []
    for e in (L if isinstance(L, list) else [])[:20]:
        try:
            seq = [str(x) for x in (e.get('seq') or [])][:8]
            ent = str(e.get('ent') or '')
            if not seq or ent not in TIPOS or any(x not in PEST_TOK for x in seq):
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
                cand[m] = {'id': 'est:' + e['id'], 's': m, 'mk': NOME[m] + ' · 🎯 ' + e['nome'], 'c': 'EST', 't': e['ent'], 'st': 'pronto',
                           'v': {'sw': int(v.get('sw') or 0), 'sl': int(v.get('sl') or 0)}}
    return cand


def log(*a):
    _log('[Prisma]', *a)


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
        _ex(conta, tipo, cid, sym, stake, pl, 'prisma', 'Alpha Prisma', tp)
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


def saida(dg, px, n):
    if n + 1 >= len(dg):
        return None
    o = dg[n + 1]
    a = {'EVEN': o % 2 == 0, 'ODD': o % 2 == 1, 'OVER': o > 4, 'UNDER': o < 5}
    if n + 2 < len(px):
        r = px[n + 2] - px[n + 1]
        if r != 0:
            a['RISE'], a['FALL'] = r > 0, r < 0
    return a


def conta_mk(dg, px):
    """contagens de histórico (60%) e teste (40%) — não dependem do rigor"""
    a = len(dg)
    h = int(math.floor(.6 * a))
    g, y = {}, {}
    for o in range(3, a - 2):
        m = saida(dg, px, o)
        if not m:
            continue
        T = g if o < h else y
        for c in ctx(dg, px, o):
            w = T.get(c)
            if w is None:
                w = T[c] = {'n': 0}
            w['n'] += 1
            for f, v in m.items():
                if v:
                    w[f] = w.get(f, 0) + 1
    return g, y


def pads_rig(s, cnt, rig):
    g, y = cnt
    E = RIG[rig]
    R, agora = [], time.time()
    D = DV[rig]
    for c, n in g.items():
        a = y.get(c) or {'n': 0}
        for o in ('EVEN', 'ODD', 'OVER', 'UNDER', 'RISE', 'FALL'):
            EST['testados'] += 1
            rf = o in ('RISE', 'FALL')
            i = (n.get('RISE', 0) + n.get('FALL', 0)) if rf else n['n']
            if i < E['nIn']:
                continue
            pa = n.get(o, 0) / float(i)
            if pa < E['pIn']:
                continue
            sB = (a.get('RISE', 0) + a.get('FALL', 0)) if rf else a['n']
            pb = (a.get(o, 0) / float(sB)) if sB else 0
            if sB < E['nOut'] or pb < E['pOut']:
                continue
            pid = s + '|' + c + '|' + o
            t = D.get(pid)
            if t and t['n'] >= E['nVivo'] and t['w'] / float(t['n']) < E['pVivo'] and agora - t['desde'] > 1800:
                t = None
            if not t:
                t = D[pid] = {'n': 0, 'w': 0, 'sw': 0, 'sl': 0, 'desde': agora}
            vp = t['w'] / float(t['n']) if t['n'] else 0
            st = ('pronto' if vp >= E['pVivo'] else 'reprovado') if t['n'] >= E['nVivo'] else 'vivo'
            if st == 'reprovado':
                continue
            R.append({'id': pid, 's': s, 'mk': NOME[s], 'c': c, 't': o, 'pA': round(pa, 4), 'nA': i, 'pB': round(pb, 4), 'nB': sB, 'st': st})
    R.sort(key=lambda x: (0 if x['st'] == 'pronto' else 1, -x['pB']))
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
    """validação AO VIVO a cada tick novo (igual à página): conta o resultado dos padrões do contexto de 2 ticks atrás (dígitos) e 3 (sobe/desce)"""
    m = MK[s]
    dg, px = m['dg'], m['px']
    t = len(dg)
    if t < 6 or len(px) != t:
        return
    for k, idx in enumerate((t - 2, t - 3)):
        a = saida(dg, px, idx)
        if not a:
            continue
        o = set(ctx(dg, px, idx))
        for r in list(EST['rigs']):
            D = DV[r]
            for p in PADS[r][s]:
                if p['c'] not in o:
                    continue
                rf = p['t'] in ('RISE', 'FALL')
                if (k == 1) != rf or p['t'] not in a:
                    continue
                v = D.get(p['id'])
                if not v:
                    continue
                v['n'] += 1
                if a[p['t']]:
                    v['w'] += 1
                    v['sw'], v['sl'] = v.get('sw', 0) + 1, 0
                else:
                    v['sl'], v['sw'] = v.get('sl', 0) + 1, 0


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
class NuvemPrisma(object):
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
                ws = websocket.create_connection(url, timeout=15, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaPrisma nuvem)'])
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
        tmc = 0   # PRISMA-MINIMO-V1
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
                if time.time() - tmc > 2:   # PRISMA-MINIMO-V1: o minimo ao vivo mudou na tela
                    tmc = time.time()
                    mc = self.kv.get(P + 'minac:' + conta)
                    if mc:
                        self.kv.set(P + 'minac:' + conta, '', ex=60)
                        try:
                            mc = max(50.0, min(80.0, float(mc)))
                        except Exception:
                            mc = None
                        if mc is not None and mc != float(u.get('minAc') or 50):
                            u['minAc'] = mc
                            mudou = True
                            self.op_log(conta, {'t': int(time.time()), 'aviso': '🎯 Acerto mínimo ao vivo agora é %d%%' % int(round(mc))})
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
                return self.para(conta, u, 'SUA SESSÃO NA DERIV EXPIROU: abra o Alpha Prisma e ligue o automático de novo')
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

    def stake(self, u, kpay):
        s = u['sess']
        e = self.base(u)
        seq, ger = int(s.get('seq') or 0), u.get('ger') or 'fixa'
        if not seq or ger == 'fixa' or (ger == 'rec2' and seq > 2):
            return e
        if ger == 'mult':
            return e if seq > int(u.get('gales') or 2) else r2(e * math.pow(float(u.get('mult') or 2.3), seq))
        return r2(max(e, (float(s.get('perdaSeq') or 0) + e * kpay) / kpay))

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
        prontos = sum(1 for m in MERC if any(p['st'] == 'pronto' and TIPOS[p['t']][1] in (u.get('ct') or []) for p in PADS[rig][m]))
        u['acesos'] = prontos
        mud = False
        if not u.get('fase') or agora - float(u.get('tf') or 0) > 2:
            if True:
                u['tf'] = agora
                tot = sum(len(MK[m]['dg']) >= MIN_T for m in MERC)
                if tot < len(MERC):
                    u['fase'] = '📡 lendo ticks · %d/%d mercados prontos' % (tot, len(MERC))
                elif agora < float(cm.get('pausaAte') or 0):
                    u['fase'] = '⏸ Modo Calmo: pausa depois de %d perdas · volta em %d s' % (int(cm.get('pp') or 0), int(float(cm['pausaAte']) - agora) + 1)
                elif cm.get('on') and prontos < int(cm.get('ac') or 0):
                    u['fase'] = '⏳ esperando %d cristais acesos (agora %d)' % (int(cm.get('ac') or 0), prontos)
                else:
                    u['fase'] = '🔮 automático ligado · esperando sinal pronto (%d mercado(s) com padrão pronto)' % prontos
                mud = True
        if not novos:
            return mud
        cand = _pest_passo(u, novos)   # PZ-EST-V1
        if u.get('modo') == 'est':
            prontos = 99
        if cm.get('on'):
            if agora < float(cm.get('pausaAte') or 0) or prontos < int(cm.get('ac') or 0) or agora - float(u.get('ultOp') or 0) < max(4, int(cm.get('it') or 0)):
                return mud
        elif agora - float(u.get('ultOp') or 0) < 4:
            return mud
        E = RIG[rig]
        minAc = float(u.get('minAc') or 50)
        hit = str(u.get('hit') or '0')
        for m in novos:
            with LK:
                dg, px = list(MK[m]['dg']), list(MK[m]['px'])
            if len(dg) < 4 or len(dg) != len(px):
                continue
            cx = set(ctx(dg, px, len(dg) - 1))
            for p in (PADS[rig][m] if u.get('modo') != 'est' else []):   # PZ-EST-V1
                if p['c'] not in cx or p['st'] != 'pronto' or TIPOS[p['t']][1] not in (u.get('ct') or []):
                    continue
                v = DV[rig].get(p['id']) or {}
                if minAc > 50 and not (v.get('n') and 100.0 * v['w'] / v['n'] >= minAc - 1e-9):
                    continue
                if not int(s.get('seq') or 0) and hit != '0':
                    q = int(hit[1:] or 0)
                    ser = int(v.get('sw' if hit[0] == 'w' else 'sl') or 0)
                    desde = int(v.get('n') or 0) - int((u.get('hr') or {}).get(p['id'], -10 ** 9))
                    if min(ser, desde) < q:
                        continue
                if not self.confirma(u, p, dg, px, m):
                    continue
                return self.compra(conta, c, u, p, E)
            pe = cand.get(m) if u.get('modo') in ('est', 'ambos') else None   # PZ-EST-V1: estratégia do usuário
            if pe and TIPOS[pe['t']][1] in (u.get('ct') or []):
                if not int(s.get('seq') or 0) and hit != '0':
                    ser = int(pe['v'].get('sw' if hit[0] == 'w' else 'sl') or 0)
                    if ser < int(hit[1:] or 0):
                        pe = None
                if pe and self.confirma(u, pe, dg, px, m):
                    return self.compra(conta, c, u, pe, E)
        return mud

    def confirma(self, u, p, dg, px, m):
        k = int(u.get('conf') or 0)
        if k <= 0:
            return True
        ct = TIPOS[p['t']][2]
        dg2, px2 = dg[:-1], px[:-1]
        sx = u.get('saida') or {}
        lim = 10 ** 9
        if sx.get('mk') == m and sx.get('ep'):
            with LK:
                lim = sum(1 for e in MK[m]['ep'] if e > int(sx['ep'])) - 1
        n = 0
        if ct in ('CALL', 'PUT'):
            for i in range(len(px2) - 1, 0, -1):
                d = px2[i] - px2[i - 1]
                if d == 0:
                    break
                if (ct == 'CALL' and d < 0) or (ct == 'PUT' and d > 0):
                    n += 1
                else:
                    break
        else:
            ganha = {'DIGITEVEN': lambda d: d % 2 == 0, 'DIGITODD': lambda d: d % 2 == 1, 'DIGITOVER': lambda d: d > 4, 'DIGITUNDER': lambda d: d < 5}[ct]
            for d in reversed(dg2):
                if ganha(d):
                    break
                n += 1
        return min(n, max(0, lim)) >= k

    def compra(self, conta, c, u, p, E):
        s = u['sess']
        nm, fam, ct, bar = TIPOS[p['t']]
        pay = u.setdefault('pay', {})
        kp = float((pay.get(ct) or {}).get('k') or 0.85)
        st = self.stake(u, kp)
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
                if u.get('ultima') and L - perda >= 0.35:
                    st = math.floor((L - perda) * 100 + 1e-6) / 100.0
                    self.op_log(conta, {'t': int(time.time()), 'aviso': 'Última recuperação: entrada de %s, o que sobra até o limite de %s' % (w2(st), w2(L))})
                else:
                    s['seq'], s['perdaSeq'] = 0, 0.0
                    st = self.stake(u, kp)
            if perda + st > L + 1e-9:
                return self.para(conta, u, '⛔ LIMITE DE PERDA protegido: a próxima entrada de %s passaria do limite de %s · resultado %s' % (w2(st), w2(L), f2(s['pl'])))
        _pz_ = _piso_deg(u, s)   # DEGRAU-NUVEM-V1
        _dgm_ = int(u.get('dgm') or 0)   # DEGRAU-ULTIMO-V1: com dgm a trava do valor guardado so confere antes do ultimo gale
        _ult_ = {'fixa': True, 'rec2': int(s.get('seq') or 0) >= 2, 'mult': int(s.get('seq') or 0) >= int(u.get('gales') or 2), 'livre': False}.get(u.get('ger') or 'fixa', (int(s.get('seq') or 0) + 1) % (int(u.get('gales') or 2) + 1) == 0)
        if _pz_ > 0 and _dgm_ and not _ult_ and (float(s['pl']) - st < -1e-9 or (not int(s.get('seq') or 0) and float(s['pl']) <= _pz_ + 1e-9)):   # DEGRAU-SALDO-V1: no meio da recuperacao so entra se o lucro da sessao cobrir
            return self.para(conta, u, '🪜 TRAVA EM DEGRAUS: parou e segurou o que tinha · a entrada de $%.2f não cabe no lucro da sessão (guardado +$%.2f) · resultado %s$%.2f' % (st, _pz_, '+' if float(s['pl']) >= 0 else '−', abs(float(s['pl']))))
        if _pz_ > 0 and (not _dgm_ or _ult_) and float(s['pl']) - st < _pz_ - 1e-9:
            return self.para(conta, u, '🪜 TRAVA EM DEGRAUS: a entrada de %s poderia descer abaixo dos +$%.2f guardados · resultado %s' % (w2(st), _pz_, f2(s['pl'])))
        if u.get('saldo') is not None and st > float(u['saldo']) + 1e-9:
            return self.para(conta, u, 'PARADO: saldo insuficiente para a entrada de %s' % w2(st))
        st = r2(st)
        prm = {'contract_type': ct, 'amount': st, 'basis': 'stake', 'currency': u.get('moeda') or 'USD', 'duration': 1, 'duration_unit': 't'}
        if bar:
            prm['barrier'] = bar
        prm[c.symkey] = p['s']
        u['ultOp'] = time.time()
        u.setdefault('hr', {})[p['id']] = int((DV[u.get('rig') or 'alto'].get(p['id']) or {}).get('n') or 0)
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
                pay[ct] = {'k': (po - bp) / bp, 't': time.time()}
        except Exception:
            pass
        u['ab'] = {'cid': b.get('contract_id'), 'st': float(b.get('buy_price') or st), 's': p['s'], 'mk': p['mk'], 'nm': nm, 'c': p['c'], 'id': p['id'],
                   't': time.time(), 'seq': int(s.get('seq') or 0), 'ult': 0}
        u['fase'] = '🔮 entrou: %s · %s · %s%s' % (p['mk'], nm, w2(u['ab']['st']), (' · recuperação %d' % int(s.get('seq') or 0)) if int(s.get('seq') or 0) else '')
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
        else:
            s['l'] = int(s['l']) + 1
        u['saida'] = {'mk': ab['s'], 'ep': int(q.get('exit_tick_time') or q.get('date_expiry') or time.time())}
        self.dia(conta, pl)
        self.op_log(conta, {'t': int(time.time()), 'mk': ab['mk'], 'tipo': ab['nm'], 'st': ab['st'], 'pl': pl, 'cid': ab['cid'], 'g': ab['seq']})
        _extrato(conta, u.get('tipo'), ab['cid'], ab['s'], ab['st'], pl, ab['nm'])
        ger, gales, cic = u.get('ger') or 'fixa', int(u.get('gales') or 2), int(u.get('cic') or 2)
        cic_fim = False
        if won:
            s['seq'], s['perdaSeq'] = 0, 0.0
            u['fase'] = '✅ GANHO %s · %s · %s' % (f2(pl), ab['mk'], ab['nm'])
        else:
            s['seq'] = int(s.get('seq') or 0) + 1
            s['perdaSeq'] = r2(float(s.get('perdaSeq') or 0) + abs(pl))
            if (ger == 'rec2' and s['seq'] > 2) or ger == 'fixa' or (ger == 'mult' and s['seq'] > gales):
                s['seq'], s['perdaSeq'] = 0, 0.0
            elif ger == 'ciclos':
                if s['seq'] > (gales + 1) * cic - 1:
                    s['seq'], s['perdaSeq'] = 0, 0.0
                    cic_fim = u.get('cfim') == 'parar'
                elif s['seq'] % (gales + 1) == 0:
                    u['prox'] = time.time() + 2
                    self.op_log(conta, {'t': int(time.time()), 'aviso': '🔁 Ciclo %d perdido (−%s): a recuperação continua no ciclo %d de %d' % (s['seq'] // (gales + 1), w2(s['perdaSeq']), s['seq'] // (gales + 1) + 1, cic)})
            u['fase'] = '❌ PERDA %s · %s · %s' % (f2(pl), ab['mk'], ab['nm'])
        if not s['seq']:
            u.pop('bcache', None)
        _pz_ = _deg_sobe(u, s)   # DEGRAU-NUVEM-V1
        if _pz_:
            self.op_log(conta, {'t': int(time.time()), 'aviso': '🪜 Degrau: o lucro chegou a +$%.2f · o robô guarda +$%.2f (não faz entrada que possa descer abaixo disso)' % (s['pico'], _pz_)})
        meta, L = float(u.get('meta') or 0), float(u.get('stop') or 0)
        if meta > 0 and s['pl'] >= meta - 1e-9:
            self.para(conta, u, '🎯 META BATIDA: %s em %d operações' % (f2(s['pl']), s['n']))
            return 'parou'
        if float(s.get('piso') or 0) > 0 and s['pl'] <= float(s['piso']) + 1e-9 and not int(u.get('dgm') or 0):
            self.para(conta, u, '🪜 TRAVA EM DEGRAUS: o lucro voltou até o degrau guardado (+$%.2f) · resultado %s' % (float(s['piso']), f2(s['pl'])))
            return 'parou'
        if cic_fim:
            self.para(conta, u, '⛔ PAROU: perdeu os %d ciclos de gale, como você escolheu · resultado %s' % (cic, f2(s['pl'])))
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
    return {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'seq': 0, 'perdaSeq': 0.0}


def sinais(rig, ct, n=10):
    """os padrões para a tela (igual à lista da página)"""
    out = []
    for m in MERC:
        with LK:
            dg, px = list(MK[m]['dg']), list(MK[m]['px'])
        cx = set(ctx(dg, px, len(dg) - 1)) if len(dg) >= 4 and len(dg) == len(px) else set()
        for p in PADS[rig][m]:
            if TIPOS[p['t']][1] not in ct:
                continue
            v = DV[rig].get(p['id']) or {}
            out.append(dict(p, nome=TIPOS[p['t']][0], vn=int(v.get('n') or 0), vp=round(v['w'] / float(v['n']), 4) if v.get('n') else 0, ativo=p['c'] in cx))
    out.sort(key=lambda x: (0 if x['ativo'] else 1, 0 if x['st'] == 'pronto' else 1, -x['pB']))
    return out[:n], len(out)


def register_nuvem_prisma(app):
    from flask import request, jsonify
    nv = NuvemPrisma()

    def solta():
        EST['pausa'] = True
        try:
            if nv.kv.get(K_LIDER) == nv.eu:
                nv.kv.set(K_LIDER, '', ex=1)
        except Exception:
            pass
    atexit.register(solta)

    @app.before_request
    def _nprz_garante():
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
        return {k: v for k, v in u.items() if k not in ('tok', 'hr', 'pay')}

    @app.route('/api/nuvem-prisma/ligar', methods=['POST'])
    def _nprz_ligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta, cf = str(d['conta']), d.get('cfg') or {}
        if nv.ligado(conta):
            return jsonify({'ok': False, 'erro': 'o automático já está ligado na nuvem nesta conta'}), 400
        ab0 = nv.cfg(conta).get('ab')
        if ab0 and time.time() - float(ab0.get('t') or 0) < 90:
            return jsonify({'ok': False, 'erro': 'a última entrada ainda está terminando; tente de novo em 1 minuto'}), 400
        if info.get('tipo') == 'real':
            nvp = _nivel_plano(str(d.get('token') or ''))
            if nvp is None:
                return jsonify({'ok': False, 'erro': 'não consegui confirmar o seu plano agora; tente de novo em instantes'}), 503
            if nvp < 2:
                return jsonify({'ok': False, 'erro': 'Na conta real o Alpha Prisma faz parte do plano Alpha Pro. Na demo é liberado.'}), 403
        stake = num(cf.get('stake'), 1, 0.35, 5000)
        meta, stop = num(cf.get('meta'), 0, 0, 1000000), num(cf.get('stop'), 0, 0, 1000000)
        if not (meta > 0 and stop > 0):
            return jsonify({'ok': False, 'erro': 'defina a meta e o limite de perda antes de ligar'}), 400
        if stake > stop:
            return jsonify({'ok': False, 'erro': 'a entrada é maior que o limite de perda'}), 400
        ct = [x for x in (cf.get('ct') or ['pi', 'ou', 'rf']) if x in ('pi', 'ou', 'rf')] or ['pi', 'ou', 'rf']
        hit = str(cf.get('hit') or '0')
        if hit not in ('0', 'l1', 'l2', 'l3', 'l4', 'l5', 'w1', 'w2', 'w3'):
            hit = '0'
        cmc = cf.get('calmo') or {}
        cm = {'on': bool(cmc.get('on', True)), 'p': cmc.get('p') if cmc.get('p') in CALMO else 'calmo'}
        base_c = CALMO[cm['p']]
        for k in ('tr', 'ac', 'it', 'pp', 'pm'):
            cm[k] = int(num(cmc.get(k), base_c[k], 0, 600))
        cm.update({'mx': 0.0, 'armada': False, 'piso': 0.0, 'seqL': 0, 'pausaAte': 0})
        u = {'conta': conta, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'], 'parado': '', 't_lig': int(time.time()),
             'stake': stake, 'meta': meta, 'stop': stop, 'ger': cf.get('ger') if cf.get('ger') in ('fixa', 'rec2', 'mult', 'livre', 'ciclos') else 'fixa',
             'rig': cf.get('rig') if cf.get('rig') in RIG else 'alto', 'ct': ct, 'minAc': num(cf.get('minAc'), 50, 50, 80),
             'mult': num(cf.get('mult'), 2.3, 1.5, 3.5), 'gales': int(num(cf.get('gales'), 2, 1, 6)), 'cic': int(num(cf.get('cic'), 2, 1, 5)),
             'cfim': 'parar' if cf.get('cfim') == 'parar' else 'reset', 'hit': hit, 'ultima': bool(cf.get('ultima')),
             'conf': int(num(cf.get('conf'), 0, 0, 8)), 'pct': num(cf.get('pct'), 0, 0, 100), 'pmax': num(cf.get('pmax'), 0, 0, 100000),
             'D': num(cf.get('D'), 0, 0, 100000), 'dgp': int(num(cf.get('dgp'), 0, 0, 100)) if int(num(cf.get('dgp'), 0, 0, 100)) in (30, 50, 70, 80) else 0, 'dgm': 1 if str(cf.get('dgm')) in ('1', 'ultimo') else 0, 'modo': cf.get('modo') if cf.get('modo') in ('auto', 'est', 'ambos') else 'auto', 'ests': _pest_cfg(cf.get('ests')), 'cm': cm, 'sess': zera_sess(), 'prox': 0, 'ultOp': 0, 'erros': 0, 'fase': 'ligando',
             'saldo': float(info['saldo']) if info.get('saldo') is not None else None, 'hr': {}, 'pay': nv.cfg(conta).get('pay') or {}}
        nv.salva(conta, u)
        nv.kv.set(P + 'pmot:' + conta, '', ex=60)
        nv.liga(conta, True)
        Ls = nv.lista()
        if conta not in Ls:
            Ls.append(conta)
            nv.kv.jset(K_LISTA, Ls)
        EST['rigs'] = EST['rigs'] | set([u['rig']])
        nv.garante()
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '🤖 AUTOMÁTICO LIGADO NA NUVEM · conta %s · entrada %s · meta %s · limite %s · rigor %s' % (
            info['tipo'].upper(), w2(stake), w2(meta), w2(stop), {'normal': 'Normal', 'alto': 'Alto', 'max': 'Máximo'}[u['rig']])})
        return jsonify({'ok': True, 'cfg': publico(u)})

    @app.route('/api/nuvem-prisma/desligar', methods=['POST'])
    def _nprz_desligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        u = nv.cfg(conta)
        mot = 'Automático desligado por você' + (' (a entrada aberta termina normalmente)' if u.get('ab') else '')
        nv.kv.set(P + 'pmot:' + conta, mot, ex=86400)
        nv.liga(conta, False)
        if u:
            u['parado'], u['t_parou'], u['fase'] = mot, int(time.time()), 'parado'
            nv.salva(conta, u)
        nv.op_log(conta, {'t': int(time.time()), 'aviso': mot})
        return jsonify({'ok': True})

    @app.route('/api/nuvem-prisma/minimo', methods=['POST'])
    def _nprz_minimo():   # PRISMA-MINIMO-V1
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        v = num(d.get('minAc'), 50, 50, 80)
        if nv.ligado(conta):
            nv.kv.set(P + 'minac:' + conta, str(v), ex=120)
        else:
            u = nv.cfg(conta)
            if u:
                u['minAc'] = v
                nv.salva(conta, u)
        return jsonify({'ok': True, 'minAc': v})

    @app.route('/api/nuvem-prisma/zerar', methods=['POST'])
    def _nprz_zerar():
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

    @app.route('/api/nuvem-prisma/estado', methods=['POST'])
    def _nprz_estado():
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
        ct = (u or {}).get('ct') or ['pi', 'ou', 'rf']
        sg, tot = sinais(rig, ct)
        mt = float(nv.kv.get(K_MOTOR) or 0)
        h = nv.kv.get(P + 'hb:' + conta)
        prontos = sum(1 for m in MERC if any(p['st'] == 'pronto' for p in PADS[rig][m]))
        mapa = None
        if d.get('todos') and rig not in EST['rigs']:
            EST['rigs'] = EST['rigs'] | set([rig])
        if d.get('todos'):   # V1.1: todos os padrões da nuvem por mercado, para a tela acender os cristais como a nuvem vê
            mapa = {}
            for m in MERC:
                L = []
                for p in PADS[rig][m][:60]:
                    v = DV[rig].get(p['id']) or {}
                    vn = int(v.get('n') or 0)
                    L.append([p['c'], p['t'], p['pA'], p['nA'], p['pB'], p['nB'], 1 if p['st'] == 'pronto' else 0, vn, int(v.get('w') or 0)])
                mapa[m] = L
        return jsonify({'ok': True, 'versao': VERSAO, 'rig': rig, 'mapa': mapa, 'cfg': publico(u) if u else None,
                        'ops': (nv.kv.jget(P + 'ops:' + conta, []) or [])[:int(num(d.get('n'), 60, 1, 200))],
                        'sinais': sg, 'nsinais': tot, 'prontos': prontos, 'testados': EST['testados'],
                        'mercados': [{'s': m, 'n': NOME[m], 'ticks': len(MK[m]['dg']), 'pads': len(PADS[rig][m])} for m in MERC],
                        'motor': time.time() - mt < 60, 'robo_idade': int(time.time() - float(h)) if h else None, 'saldo': info.get('saldo')})

    @app.route('/api/admin/nuvem-prisma', methods=['GET'])
    def _nprz_admin():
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
