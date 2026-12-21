# -*- coding: utf-8 -*-
"""NUVEM-DGT-V1 — Alpha Dígitos na nuvem: o mesmo motor da IA Alpha Dígitos (Par/Ímpar) rodando no servidor, com a página fechada.

- Leituras iguais às da página: Segue maioria (janela 25/50/100/500/1000), Quebra (4 iguais -> entra no oposto), Repetição
  (2 ou 3 iguais -> entra no mesmo), combinadas por "Qualquer uma" ou "Todas concordam".
- Gale: Recuperação exata (paga a perda da sequência + o lucro de uma entrada, com o pagamento real) ou Fator fixo; perfil
  Conservador/Moderado/Agressivo/Livre; intervalo entre entradas (ticks); Modo Sombra (N perdas simuladas seguidas -> entra de verdade).
- Meta, limite de perda que nunca passa, máximo de operações; % da banca, confirmar N do outro lado e lado fixo (ajustes extras);
  TRAVA EM DEGRAUS (D, % do pico, só antes do último gale), igual aos outros robôs.
- MINHAS ESTRATÉGIAS (DGT-EST-V1): gatilho com os últimos dígitos (PAR, ÍMPAR, dígito exato ou qualquer), entrada PAR ou ÍMPAR,
  esperar 0-3 ticks, mercado; fonte = leitura da IA / só estratégias / as duas; "quente agora" pelas últimas aparições ao vivo.
- CATALOGADOR (DGT-CAT-V1): testa gatilhos prontos de Par/Ímpar (todas as sequências de 2 a 5 de par/ímpar e dígitos repetidos)
  no histórico de cada mercado, dividido em antigo (60%) e novo (40%), e ao vivo sem dinheiro.

Rotas: POST /api/nuvem-dgt/ligar|desligar|estado|limpar|catalogo {token, conta[, cfg]} · GET /api/admin/nuvem-dgt (X-Admin-Token)
"""
import os, json, time, math, uuid, threading, atexit, hashlib
from collections import deque
from datetime import datetime, timedelta, timezone

try:
    from nuvem_digitos import KV, Conexao, contas_do_token, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, Conexao, contas_do_token, log as _log   # noqa

VERSAO = 'NUVEM-DGT-V1.1'   # V1.1 DGT-SOMBRA-V2: o resultado de cada entrada simulada vai para a página
MERC = ['1HZ10V', '1HZ25V', '1HZ50V', '1HZ75V', '1HZ100V', 'R_10', 'R_25', 'R_50', 'R_75', 'R_100']
NOME = {'R_10': 'Volatility 10', 'R_25': 'Volatility 25', 'R_50': 'Volatility 50', 'R_75': 'Volatility 75', 'R_100': 'Volatility 100',
        '1HZ10V': 'Volatility 10 (1s)', '1HZ25V': 'Volatility 25 (1s)', '1HZ50V': 'Volatility 50 (1s)', '1HZ75V': 'Volatility 75 (1s)', '1HZ100V': 'Volatility 100 (1s)'}
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
P = 'nuvem_dgt:'
K_LISTA, K_LIDER, K_MOTOR = P + 'lista', P + 'lider', P + 'motor'
BRT = timezone(timedelta(hours=-3))
MAXH = 6000
DG = {s: deque(maxlen=MAXH) for s in MERC}
EP = {s: deque(maxlen=MAXH) for s in MERC}
PIP = {s: None for s in MERC}
TC = {s: 0 for s in MERC}
EST = {'pausa': False, 'ws': '', 'ticks': 0, 'quer_cat': 0}
LK = threading.RLock()
PAR, IMP = frozenset((0, 2, 4, 6, 8)), frozenset((1, 3, 5, 7, 9))
PAYK = {}   # 'p' / 'i' -> pagamento aprendido (lucro/entrada)


def log(*a):
    _log('[Digitos]', *a)


def r2(v):
    return round(float(v) + 1e-9, 2)


def ceil2(v):
    return math.ceil(float(v) * 100 - 1e-6) / 100.0


def _f(v):
    v = float(v or 0)
    return ('+' if v >= 0 else '−') + '$%.2f' % abs(v)


def dig(q, pip):
    try:
        return int((('%.' + str(int(pip)) + 'f') % float(q))[-1])
    except Exception:
        return 0


def wil(w, n, z=1.96):
    if n <= 0:
        return 0.0
    p = w / float(n)
    return (p + z * z / (2 * n) - z * math.sqrt(p * (1 - p) / n + z * z / (4.0 * n * n))) / (1 + z * z / n)


def lado_nome(l):
    return 'PAR' if l == 'p' else 'ÍMPAR'


def _extrato(conta, tipo, cid, sym, stake, pl, tp):
    try:
        from nuvem_clique import _extrato as _ex
    except Exception:
        try:
            from backend.nuvem_clique import _extrato as _ex   # noqa
        except Exception:
            return
    try:
        _ex(conta, tipo, cid, sym, stake, pl, 'digitos', 'Alpha Dígitos', tp)
    except Exception as e:
        log('extrato', str(e)[:120])


def _nivel_plano(tok):
    try:
        from nuvem_digitos import _nivel_plano as f
    except Exception:
        try:
            from backend.nuvem_digitos import _nivel_plano as f   # noqa
        except Exception:
            return None
    return f(tok)


def kpay(l):
    return PAYK.get(l) or 0.9


# ---------------- leituras (iguais à página: a = mais novo primeiro) ----------------
def regra(m, a, N):
    if not a:
        return None
    k = a[0] % 2 == 0
    c = 1
    while c < len(a) and (a[c] % 2 == 0) == k:
        c += 1
    if m == 'quebra':
        return ('i' if k else 'p') if c >= 4 else None
    if m == 'repete':
        return ('p' if k else 'i') if 2 <= c <= 3 else None
    w = a[:N]
    if len(w) < 20:
        return None
    np_ = sum(1 for x in w if x % 2 == 0)
    if np_ * 2 == len(w):
        return 'p' if k else 'i'
    return 'p' if np_ * 2 > len(w) else 'i'


def combinar(u, a):
    ms = u.get('modos') or ['maioria']
    N = int(u.get('N') or 100)
    if u.get('comb') == 'todas' and len(ms) > 1:
        sig = [regra(m, a, N) for m in ms]
        return sig[0] if all(v and v == sig[0] for v in sig) else None
    for m in ms:
        if m != 'maioria':
            v = regra(m, a, N)
            if v:
                return v
    return regra('maioria', a, N) if 'maioria' in ms else None


# ---------------- trava em degraus (igual aos outros robôs) ----------------
def _piso_deg(u, s):
    try:
        D = float(u.get('D') or 0)
        pico = float((s or {}).get('pico') or 0)
    except Exception:
        return 0.0
    if D <= 0 or pico < D - 1e-9:
        return 0.0
    dp = int(u.get('dgp') or 0)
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


# ---------------- DGT-EST-V1: minhas estratégias ----------------
ETOK = 'PI0123456789*'
ESTS = {}       # estratégias em uso: ekey -> {e, ate}
ESTAT = {}      # ekey -> (t, estatística)
VIV = {}        # 'E|ekey' -> {'n','w','r'} ao vivo sem dinheiro
VPEND = []
VULT = {}


def ekey(e):
    return '%s~%s~%d~%s' % (''.join(e['seq']), e['ent'], int(e.get('esp') or 0), e.get('mk') or 'todos')


def le_ests(L):
    out = []
    for e in (L if isinstance(L, list) else [])[:20]:
        if not isinstance(e, dict):
            continue
        seq = [str(x) for x in (e.get('seq') or [])][:8]
        if not seq or any(len(x) != 1 or x not in ETOK for x in seq):
            continue
        ent = 'p' if str(e.get('ent') or '') in ('p', 'PAR', 'DIGITEVEN|') else 'i' if str(e.get('ent') or '') in ('i', 'IMPAR', 'ÍMPAR', 'DIGITODD|') else None
        if not ent:
            continue
        try:
            esp = max(0, min(3, int(float(e.get('esp') or 0))))
        except Exception:
            esp = 0
        x = {'id': str(e.get('id') or '')[:24], 'nome': str(e.get('nome') or 'minha estratégia')[:40], 'seq': seq, 'ent': ent, 'esp': esp,
             'mk': e.get('mk') if e.get('mk') in MERC else 'todos', 'on': e.get('on') is not False}
        x['k'] = ekey(x)
        out.append(x)
    return out


def poe_ests(L, seg=600):
    agora = time.time()
    for e in L or []:
        ESTS[e['k']] = {'e': e, 'ate': agora + seg}
    for k in [k for k, v in ESTS.items() if v['ate'] < agora]:
        ESTS.pop(k, None)


def bate(seq, D, n):
    """a sequência (do mais antigo ao mais novo) terminou no dígito n? (D = mais antigo primeiro)"""
    k = len(seq)
    if n - k + 1 < 0 or n >= len(D):
        return False
    for j in range(k):
        t, d = seq[j], D[n - k + 1 + j]
        if t == '*':
            continue
        if t == 'P':
            ok = d % 2 == 0
        elif t == 'I':
            ok = d % 2 == 1
        else:
            ok = d == int(t)
        if not ok:
            return False
    return True


def est_stats(e):
    W, esp, seq = (PAR if e['ent'] == 'p' else IMP), int(e.get('esp') or 0), e['seq']
    tot = {'n': 0, 'w': 0, 'nA': 0, 'wA': 0, 'nB': 0, 'wB': 0}
    pm = {}
    for s in (MERC if e.get('mk') == 'todos' else [e['mk']]):
        with LK:
            D = list(DG[s])
        L = len(D)
        if L < 300:
            continue
        h = int(.6 * L)
        n = w = 0
        prox = 0
        for i in range(len(seq) + esp, L - 1):
            if i < prox or not bate(seq, D, i - esp):
                continue
            prox = i + 2
            g = D[i + 1] in W
            n += 1
            w += 1 if g else 0
            ab = 'A' if i < h else 'B'
            tot['n' + ab] += 1
            tot['w' + ab] += 1 if g else 0
        tot['n'] += n
        tot['w'] += w
        if n:
            pm[s] = (n, w)
    b = 1.0 / (1.0 + kpay(e['ent']))
    mb = max(pm.items(), key=lambda kv: wil(kv[1][1], kv[1][0])) if pm else None
    return {'k': e['k'], 'n': tot['n'], 'p': round(tot['w'] / float(tot['n']), 4) if tot['n'] else 0, 'be': round(b, 4),
            'pA': round(tot['wA'] / float(tot['nA']), 4) if tot['nA'] else 0, 'nA': tot['nA'], 'pB': round(tot['wB'] / float(tot['nB']), 4) if tot['nB'] else 0, 'nB': tot['nB'],
            'sc': round(wil(tot['w'], tot['n']), 4), 'mb': ({'s': mb[0], 'n': mb[1][0], 'p': round(mb[1][1] / float(mb[1][0]), 4)} if mb else None)}


def est_stats_cache(L, maxnovos=4):
    out, novos = {}, 0
    for e in L or []:
        t = ESTAT.get(e['k'])
        if t and time.time() - t[0] < 180:
            r = dict(t[1])
        elif novos < maxnovos:
            novos += 1
            r = est_stats(e)
            if r['n']:
                ESTAT[e['k']] = (time.time(), r)
        else:
            continue
        v = VIV.get('E|' + e['k']) or {}
        r.update(vn=int(v.get('n') or 0), vp=round(v['w'] / float(v['n']), 4) if v.get('n') else 0, vr=str(v.get('r') or ''))
        out[e['k']] = r
    if len(ESTAT) > 500:
        ESTAT.clear()
    return out


def vivo(s):
    """estratégias ao vivo, sem dinheiro, a cada tick novo do mercado"""
    with LK:
        D = list(DG[s])[-12:]
        t = TC[s]
    if len(D) < 10:
        return
    novo = D[-1]
    for vp in [x for x in VPEND if x['s'] == s and x['t'] < t]:
        VPEND.remove(vp)
        v = VIV.setdefault(vp['k'], {'n': 0, 'w': 0, 'r': ''})
        ok = novo in vp['win']
        v['n'] += 1
        v['w'] += 1 if ok else 0
        v['r'] = (v['r'] + ('1' if ok else '0'))[-20:]
    for ek, x in list(ESTS.items()):
        e = x['e']
        if e['mk'] not in ('todos', s):
            continue
        if bate(e['seq'], D, len(D) - 1 - int(e.get('esp') or 0)):
            vk = 'E|' + ek + '|' + s
            if t - VULT.get(vk, -9) >= 2:
                VULT[vk] = t
                VPEND.append({'k': 'E|' + ek, 's': s, 't': t, 'win': PAR if e['ent'] == 'p' else IMP})
    if len(VPEND) > 3000:
        del VPEND[:len(VPEND) - 3000]


def quente(ek):
    r = str((VIV.get('E|' + ek) or {}).get('r') or '')
    if len(r) < 10:
        return 0
    return round(100.0 * r.count('1') / len(r))


# ---------------- DGT-CAT-V1: catalogador de estratégias de Par/Ímpar ----------------
CATE = {}


def _gatilhos():
    G = []
    for n in range(2, 6):
        for i in range(2 ** n):
            G.append(['P' if (i >> (n - 1 - j)) & 1 == 0 else 'I' for j in range(n)])
    for d in range(10):
        G.append([str(d)])
        G.append([str(d), str(d)])
    return G


def cat_est(mk='todos'):
    c0 = CATE.get(mk)
    if c0 and time.time() - c0[0] < 300:
        return c0[1]
    mks = MERC if mk == 'todos' else [mk]
    G = _gatilhos()
    H = {}
    tot_ticks = 0
    for s in mks:
        with LK:
            D = list(DG[s])
        L = len(D)
        if L < 1500:
            continue
        tot_ticks += L
        h = int(.6 * L)
        for gi, seq in enumerate(G):
            hh = H.setdefault(gi, [[0, 0], [0, 0]])   # [antigo: par, ímpar], [novo: par, ímpar]
            prox = 0
            for i in range(len(seq) - 1, L - 1):
                if i < prox or not bate(seq, D, i):
                    continue
                prox = i + 2
                hh[0 if i < h else 1][D[i + 1] % 2] += 1
    out = []
    for gi, (ha, hb) in H.items():
        seq = G[gi]
        nA, nB = sum(ha), sum(hb)
        if nA + nB < 60:
            continue
        for ent, ix in (('p', 0), ('i', 1)):
            wA, wB = ha[ix], hb[ix]
            b = 1.0 / (1.0 + kpay(ent))
            pA = wA / float(nA) if nA else 0
            pB = wB / float(nB) if nB else 0
            p = (wA + wB) / float(nA + nB)
            out.append({'seq': seq, 'ent': ent, 'ct': lado_nome(ent), 'n': nA + nB, 'p': round(p, 4), 'pA': round(pA, 4), 'nA': nA,
                        'pB': round(pB, 4), 'nB': nB, 'be': round(b, 4), 'sc': round(wil(wA + wB, nA + nB), 4), 'ed': round(p - b, 4),
                        'ok': bool(nA >= 40 and nB >= 25 and pA >= b + .02 and pB >= b + .01 and wil(wA + wB, nA + nB) >= b)})
    out.sort(key=lambda x: (0 if x['ok'] else 1, -x['ed']))
    res = {'t': int(time.time()), 'ticks': tot_ticks, 'itens': out[:40], 'testadas': len(out)}
    if tot_ticks:
        CATE[mk] = (time.time(), res)
    return res


class NuvemDgt(object):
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
            threading.Thread(target=self.leitor, daemon=True).start()
            threading.Thread(target=self.vigia, daemon=True).start()
            threading.Thread(target=self.aovivo, daemon=True).start()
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

    def quer(self):
        if time.time() - EST['quer_cat'] < 600:
            return True
        try:
            return time.time() - float(self.kv.get(P + 'quer') or 0) < 600
        except Exception:
            return False

    def leitor(self):
        import websocket
        idx = 0
        while not EST['pausa']:
            if not self.lista() and not self.quer():
                time.sleep(5)
                continue
            url = WS_URLS[idx % len(WS_URLS)]
            ws = None
            try:
                ws = websocket.create_connection(url, timeout=15, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaDigitos nuvem)'])
                mapa, pags = {}, {}
                for i, s in enumerate(MERC):
                    mapa[i + 1] = s
                    ws.send(json.dumps({'ticks': s, 'subscribe': 1, 'req_id': i + 1}))
                for i, s in enumerate(MERC):
                    mapa[100 + i] = s
                    ws.send(json.dumps({'ticks_history': s, 'end': 'latest', 'count': 5000, 'style': 'ticks', 'req_id': 100 + i}))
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
                        hs = (m.get('echo_req') or {}).get('ticks_history') or mapa.get(m.get('req_id'))
                        hh = m.get('history') or {}
                        if hs in DG and hh.get('prices'):
                            if m.get('pip_size') is not None:
                                PIP[hs] = int(m['pip_size'])
                            pp = PIP[hs] if PIP[hs] is not None else 2
                            HH = [(int(e), dig(q, pp)) for e, q in zip(hh.get('times') or [], hh.get('prices') or [])]
                            if HH:
                                with LK:
                                    al = dict(zip(EP[hs], DG[hs]))
                                    al.update(HH)
                                    T = sorted(al.items())[-MAXH:]
                                    EP[hs] = deque([x[0] for x in T], maxlen=MAXH)
                                    DG[hs] = deque([x[1] for x in T], maxlen=MAXH)
                                pags[hs] = pags.get(hs, 0) + 1
                                if pags[hs] < 2 and len(DG[hs]) < MAXH - 1000:
                                    ws.send(json.dumps({'ticks_history': hs, 'end': int(EP[hs][0]) - 1, 'count': 5000, 'style': 'ticks', 'req_id': 200 + MERC.index(hs)}))
                        continue
                    t = m.get('tick')
                    if not t or t.get('quote') is None:
                        continue
                    sym = t.get('symbol') or t.get('underlying_symbol') or mapa.get(m.get('req_id'))
                    if sym not in DG:
                        continue
                    sem = time.time()
                    if t.get('pip_size') is not None:
                        PIP[sym] = int(t['pip_size'])
                    ep = int(t.get('epoch') or time.time())
                    with LK:
                        if EP[sym] and EP[sym][-1] >= ep:
                            continue
                        EP[sym].append(ep)
                        DG[sym].append(dig(t['quote'], PIP[sym] if PIP[sym] is not None else 2))
                        TC[sym] += 1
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

    def aovivo(self):
        vist = {}
        while not EST['pausa'] and self.pid == os.getpid():
            try:
                if self.lider and ESTS:
                    for s in MERC:
                        if TC[s] != vist.get(s):
                            vist[s] = TC[s]
                            vivo(s)
            except Exception as e:
                log('aovivo', e)
            time.sleep(0.3)

    def vigia(self):
        while not EST['pausa'] and self.pid == os.getpid():
            try:
                if self.sou_lider():
                    for conta in self.lista():
                        t = self.trab.get(conta)
                        if (self.ligado(conta) or self.cfg(conta).get('ab')) and (t is None or not t.is_alive()):
                            t = threading.Thread(target=self.trabalha, args=(conta,), daemon=True)
                            self.trab[conta] = t
                            t.start()
                        if self.ligado(conta):
                            _u = self.cfg(conta)
                            if _u.get('ests'):
                                poe_ests(_u['ests'], 600)
                                EST['quer_cat'] = time.time()
            except Exception as e:
                log('vigia', e)
            time.sleep(4)

    # ---------- o agente ----------
    def hist(self, conta, u, motivo):
        try:
            ss = u.get('sess') or {}
            k = P + 'hist:' + conta
            H = self.kv.jget(k, []) or []
            H.insert(0, {'t_lig': int(u.get('t_lig') or 0), 't_parou': int(u.get('t_parou') or time.time()), 'pl': r2(ss.get('pl') or 0), 'n': int(ss.get('n') or 0), 'w': int(ss.get('w') or 0), 'm': str(motivo)[:160]})
            self.kv.jset(k, H[:60], ex=86400 * 30)
        except Exception:
            pass

    def para(self, conta, u, motivo):
        self.liga(conta, False)
        u['parado'], u['t_parou'], u['fase'] = motivo, int(time.time()), 'parado'
        u['tipo_fim'] = u.get('tipo_fim') or ('win' if float((u.get('sess') or {}).get('pl') or 0) > 0 else 'stop')
        self.salva(conta, u)
        self.op_log(conta, {'t': int(time.time()), 'aviso': motivo})
        self.hist(conta, u, motivo)
        log('%s…%s parado: %s' % (conta[:3], conta[-3:], motivo))

    def trabalha(self, conta):
        c, hb, sb, tf, vt = None, 0, 0, 0, None
        u = self.cfg(conta)
        while (self.ligado(conta) or u.get('ab')) and not EST['pausa'] and self.lider:
            try:
                if not u:
                    return
                if c is None or c.tok != u.get('tok'):
                    c = Conexao(u.get('tok', ''), conta)
                mudou = False
                if time.time() - hb > 5:
                    hb = time.time()
                    self.kv.set(P + 'hb:' + conta, str(int(hb)), ex=600)
                if time.time() - sb > 15:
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
                elif self.ligado(conta):
                    s = u.get('mk') or MERC[0]
                    if TC[s] != vt:
                        vt = TC[s]
                        mudou = self.passo(conta, c, u) or mudou
                if mudou or time.time() - tf > 3:
                    tf = time.time()
                    tl = self.kv.get(P + 'tlig:' + conta)
                    if tl and str(tl) != str(u.get('t_lig')) and not u.get('ab'):   # religado com config nova: lê de novo
                        u = self.cfg(conta)
                        continue
                    u['t_upd'] = int(time.time())
                    self.salva(conta, u)
                else:
                    time.sleep(0.06)
                if not self.ligado(conta) and not u.get('ab'):
                    break
            except PermissionError:
                return self.para(conta, u, 'SUA SESSÃO NA DERIV EXPIROU: abra o Alpha Dígitos e ligue de novo')
            except Exception as ex:
                log('trabalha', conta[-3:], ex)
                time.sleep(1.5)
        if u and not self.ligado(conta):
            pm = self.kv.get(P + 'pmot:' + conta)
            if pm:
                u['parado'], u['t_parou'], u['fase'] = pm, int(time.time()), 'parado'
            self.salva(conta, u)

    def fase(self, u, t, s=''):
        u['fase'], u['fase2'] = t, s

    def decide(self, u, sess):
        """o lado da próxima entrada: (lado, fonte, nome da estratégia) ou (None, motivo)"""
        s = u.get('mk') or MERC[0]
        with LK:
            D = list(DG[s])[-1000:]
        if len(D) < 20:
            return None, 'coletando dígitos (%d)' % len(D)
        g = int(sess.get('g') or 0)
        if g and sess.get('ladoE'):   # gale de uma estratégia: mesmo lado
            return (sess['ladoE'], 'est', sess.get('nomeE')), ''
        fonte = u.get('fonte') or 'ia'
        if fonte != 'ia' and not g:
            qt, firam, fria = int(u.get('qt') or 0), [], ''
            for e in u.get('ests') or []:
                if not e.get('on') or e['mk'] not in ('todos', s):
                    continue
                if bate(e['seq'], D, len(D) - 1 - int(e.get('esp') or 0)):
                    q = quente(e['k'])
                    if qt and q < qt:
                        fria = 'estratégia "%s" fria agora: %d%% nas últimas aparições (quer %d%%)' % (e['nome'], q, qt)
                        continue
                    st = (ESTAT.get(e['k']) or (0, {}))[1]
                    firam.append((st.get('sc', 0) - st.get('be', 0), e))
            if firam:
                firam.sort(key=lambda x: -x[0])
                e = firam[0][1]
                return (e['ent'], 'est', e['nome']), ''
            if fonte == 'est':
                n = sum(1 for e in (u.get('ests') or []) if e.get('on'))
                return None, fria or 'esperando o gatilho de uma das suas estratégias (%d ligada%s)' % (n, '' if n == 1 else 's')
        lf = u.get('lado')
        if lf in ('EVEN', 'ODD'):
            return ('p' if lf == 'EVEN' else 'i', 'fixo', None), ''
        a = list(reversed(D))
        l = combinar(u, a)
        if not l:
            return None, 'aguardando sinal da leitura'
        return (l, 'ia', None), ''

    def confirmado(self, u, l):
        k = int(u.get('conf') or 0)
        if k <= 0:
            return True, 0
        s = u.get('mk') or MERC[0]
        with LK:
            D = list(DG[s])[-30:]
        W = PAR if l == 'p' else IMP
        n = 0
        for x in reversed(D):
            if x in W:
                break
            n += 1
        return n >= k, n

    def base(self, u):
        b = float(u.get('stake') or 0.35)
        if float(u.get('pct') or 0) > 0 and u.get('saldo'):
            sess = u.get('sess') or {}
            if not int(sess.get('g') or 0) or u.get('bcache') is None:
                x = math.floor(float(u['saldo']) * float(u['pct'])) / 100.0
                if float(u.get('pmax') or 0) > 0:
                    x = min(x, float(u['pmax']))
                u['bcache'] = max(0.35, round(x, 2))
            b = float(u['bcache'])
        return r2(max(0.35, b))

    def stake(self, u, l):
        sess = u['sess']
        a = self.base(u)
        g = int(sess.get('g') or 0)
        if g <= 0:
            return a
        if u.get('galeModo') == 'fator':
            return r2(a * math.pow(max(1.0, float(u.get('mg') or 2)), g))
        k = kpay(l)
        return max(0.35, ceil2((float(sess.get('perdaSeq') or 0) + a * k) / k))

    def passo(self, conta, c, u):
        sess = u.setdefault('sess', {'pl': 0.0, 'n': 0, 'w': 0, 'g': 0, 'perdaSeq': 0.0, 'cd': 1})
        agora = time.time()
        s = u.get('mk') or MERC[0]
        if u.get('exec') == 'sombra' and u.get('sfase', 'sombra') == 'sombra':   # Modo Sombra: entradas simuladas
            with LK:
                dd = DG[s][-1] if DG[s] else None
            vp = u.get('vPend')
            if vp and dd is not None:
                ok = (dd % 2 == 0) == (vp == 'p')
                u['vLoss'] = 0 if ok else int(u.get('vLoss') or 0) + 1
                u['vN'], u['vW'] = int(u.get('vN') or 0) + 1, int(u.get('vW') or 0) + (1 if ok else 0)
                u['vPend'] = None
                u['simR'] = (str(u.get('simR') or '') + ('1' if ok else '0'))[-20:]   # DGT-SOMBRA-V2: a página mostra cada simulação
                u['simU'] = {'l': vp, 'd': dd, 'ok': ok, 't': int(agora)}
                if u['vLoss'] >= int(u.get('sbN') or 3):
                    u['sfase'] = 'real'
                    sess['cd'], sess['g'], sess['perdaSeq'] = 0, 0, 0.0
                    self.op_log(conta, {'t': int(agora), 'aviso': '👁 Sombra: %d perdas simuladas seguidas · a próxima entrada vai de verdade' % u['vLoss']})
                    self.fase(u, 'Entrando de verdade', 'depois de %d perdas simuladas' % u['vLoss'])
                    return True
            d, mt = self.decide(u, sess)
            if d:
                u['vPend'] = d[0]
                self.fase(u, 'Simulando (sombra)', '%s simulado · %d/%d perdas seguidas' % (lado_nome(d[0]), int(u.get('vLoss') or 0), int(u.get('sbN') or 3)))
            else:
                self.fase(u, 'Simulando (sombra)', mt)
            return True
        if int(sess.get('cd') or 0) > 0:
            sess['cd'] = int(sess['cd']) - 1
        if int(sess.get('cd') or 0) > 0:
            self.fase(u, 'Analisando', 'próxima entrada em %d tick(s)' % int(sess['cd']))
            return False
        d, mt = self.decide(u, sess)
        if not d:
            self.fase(u, 'Aguardando sinal', mt)
            return False
        l, fonte, nomeE = d
        ok, nc = self.confirmado(u, l)
        if not ok:
            self.fase(u, 'Confirmando', '%s · esperando %d do outro lado (%d/%d)' % (lado_nome(l), int(u['conf']), nc, int(u['conf'])))
            return False
        return self.compra(conta, c, u, l, fonte, nomeE)

    def compra(self, conta, c, u, l, fonte, nomeE):
        sess = u['sess']
        s = u.get('mk') or MERC[0]
        g, maxG = int(sess.get('g') or 0), int(u.get('maxG') or 3)
        st = self.stake(u, l)
        tp, sl, mx, pl = float(u.get('tp') or 0), float(u.get('sl') or 0), int(u.get('mx') or 0), float(sess['pl'])
        if mx > 0 and int(sess['n']) >= mx:
            self.para(conta, u, 'MÁXIMO DE %d OPERAÇÕES · resultado %s' % (mx, _f(pl)))
            return True
        if sl > 0 and -pl + st > sl + 1e-9:
            u['tipo_fim'] = 'stop'
            self.para(conta, u, '⛔ A próxima entrada ($%.2f) ultrapassaria o limite de perda ($%.2f) · resultado %s' % (st, sl, _f(pl)))
            return True
        pz = _piso_deg(u, sess)
        if pz > 0:
            ult = g >= maxG
            dgm = int(u.get('dgm') or 0)
            if dgm and not ult and (pl - st < -1e-9 or (not g and pl <= pz + 1e-9)):
                u['tipo_fim'] = 'trava'
                self.para(conta, u, '🪜 TRAVA EM DEGRAUS: parou e segurou o que tinha · a entrada de $%.2f não cabe no lucro da sessão (guardado +$%.2f) · resultado %s' % (st, pz, _f(pl)))
                return True
            if (not dgm or ult) and pl - st < pz - 1e-9:
                u['tipo_fim'] = 'trava'
                self.para(conta, u, '🪜 TRAVA EM DEGRAUS: guardou +$%.2f · a próxima entrada ($%.2f) poderia descer abaixo disso · resultado %s' % (pz, st, _f(pl)))
                return True
        if u.get('saldo') is not None and st > float(u['saldo']) + 1e-9:
            self.para(conta, u, 'PARADO: saldo insuficiente para a entrada de $%.2f' % st)
            return True
        prm = {'contract_type': 'DIGITEVEN' if l == 'p' else 'DIGITODD', 'amount': st, 'basis': 'stake', 'currency': u.get('moeda') or 'USD', 'duration': 1, 'duration_unit': 't'}
        prm[c.symkey] = s
        r = c.req({'buy': 1, 'price': st, 'parameters': prm}, 10)
        msg = ((r.get('error') or {}).get('message') or '')
        if r.get('error') and ('symbol' in msg.lower() or 'Properties not allowed' in msg or 'validation' in msg.lower()):
            prm.pop(c.symkey, None)
            c.symkey = 'symbol' if c.symkey == 'underlying_symbol' else 'underlying_symbol'
            prm[c.symkey] = s
            r = c.req({'buy': 1, 'price': st, 'parameters': prm}, 10)
            msg = ((r.get('error') or {}).get('message') or '')
        if r.get('error'):
            u['erros'] = int(u.get('erros') or 0) + 1
            sess['cd'] = 2
            self.op_log(conta, {'t': int(time.time()), 'aviso': 'A Deriv recusou a entrada: ' + msg[:120]})
            if u['erros'] >= 3 or 'balance' in msg.lower() or 'insufficient' in msg.lower():
                self.para(conta, u, 'PARADO: a Deriv recusou 3 entradas seguidas (%s)' % msg[:90])
            return True
        b = r.get('buy') or {}
        u['erros'] = 0
        try:
            k = float(b.get('payout')) / float(b.get('buy_price')) - 1
            if 0.3 < k < 1.2:
                PAYK[l] = k
                u.setdefault('pay', {})[l] = k
        except Exception:
            pass
        if fonte == 'est' and not g:
            sess['ladoE'], sess['nomeE'] = l, nomeE
        elif fonte != 'est':
            sess['ladoE'], sess['nomeE'] = None, None
        u['ab'] = {'cid': b.get('contract_id'), 'st': float(b.get('buy_price') or st), 'mk': s, 'l': l, 't': time.time(), 'g': g, 'fonte': fonte}
        self.op_log(conta, {'t': int(time.time()), 'aviso': '→ %s · %s · $%.2f%s%s' % (lado_nome(l), NOME.get(s, s), u['ab']['st'], (' · G%d' % g) if g else '',
                                                                                 (' · estratégia "%s"' % nomeE) if nomeE else (' · lado fixo' if fonte == 'fixo' else ''))})
        self.fase(u, 'Em operação', '%s · %s · $%.2f%s' % (NOME.get(s, s), lado_nome(l), u['ab']['st'], (' · G%d' % g) if g else ''))
        return True

    def confere(self, conta, c, u):
        ab = u['ab']
        if time.time() - float(ab['t']) < 1.2 or time.time() - float(ab.get('ult') or 0) < 0.6:
            return None
        ab['ult'] = time.time()
        try:
            q = c.req({'proposal_open_contract': 1, 'contract_id': ab['cid']}, 5).get('proposal_open_contract') or {}
        except PermissionError:
            raise
        except Exception:
            q = {}
        if not (q.get('is_sold') or q.get('status') in ('won', 'lost', 'sold')):
            if time.time() - float(ab['t']) > 180:
                u.pop('ab', None)
                u['sess']['cd'] = 1
                self.op_log(conta, {'t': int(time.time()), 'aviso': 'Sem resultado do contrato %s em 3 min: confira no histórico da Deriv' % ab['cid']})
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
        sess = u['sess']
        maxG = int(u.get('maxG') or 3)
        sess['pl'], sess['n'] = r2(float(sess['pl']) + pl), int(sess['n']) + 1
        saiu = None
        try:
            v = q.get('exit_tick_display_value') or q.get('exit_spot_display_value') or q.get('exit_tick') or q.get('sell_spot')
            if v is not None:
                saiu = int(str(v).strip()[-1]) if isinstance(v, str) and str(v).strip()[-1:].isdigit() else dig(v, PIP.get(ab['mk']) if PIP.get(ab['mk']) is not None else 2)
        except Exception:
            pass
        self.op_log(conta, {'t': int(time.time()), 'mk': ab['mk'], 'nome': NOME.get(ab['mk'], ab['mk']), 'tipo': lado_nome(ab['l']), 'l': ab['l'], 'st': ab['st'], 'pl': pl, 'cid': ab['cid'], 'g': ab['g'], 'saiu': saiu})
        _extrato(conta, u.get('tipo'), ab['cid'], ab['mk'], ab['st'], pl, lado_nome(ab['l']) + (' G%d' % ab['g'] if ab['g'] else ''))
        if won:
            sess['w'] = int(sess['w']) + 1
            sess['g'], sess['perdaSeq'] = 0, 0.0
        else:
            sess['g'] = int(sess.get('g') or 0) + 1 if int(sess.get('g') or 0) < maxG else 0
            sess['perdaSeq'] = 0.0 if sess['g'] == 0 else r2(float(sess.get('perdaSeq') or 0) + ab['st'])
            if sess['g'] == 0:
                self.op_log(conta, {'t': int(time.time()), 'aviso': 'Gale completo perdido (%d entradas): voltando para a entrada inicial.' % (maxG + 1)})
        if sess['g'] == 0:
            sess['ladoE'], sess['nomeE'] = None, None
            u['bcache'] = None
            if u.get('exec') == 'sombra':
                u['sfase'], u['vLoss'], u['vPend'] = 'sombra', 0, None
                self.op_log(conta, {'t': int(time.time()), 'aviso': '👁 Sequência fechada: volta a simular até %d perdas seguidas' % int(u.get('sbN') or 3)})
        sess['cd'] = 1 if sess['g'] > 0 else max(1, int(u.get('iv') or 1))
        self.fase(u, 'WIN' if won else 'LOSS', '%s%s · %s' % (('saiu %d · ' % saiu) if saiu is not None else '', lado_nome(ab['l']), _f(pl)))
        pz = _deg_sobe(u, sess)
        if pz:
            self.op_log(conta, {'t': int(time.time()), 'aviso': '🪜 Degrau: o lucro chegou a +$%.2f · o robô guarda +$%.2f (não faz entrada que possa descer abaixo disso)' % (sess['pico'], pz)})
        tp, sl, mx = float(u.get('tp') or 0), float(u.get('sl') or 0), int(u.get('mx') or 0)
        if tp > 0 and sess['pl'] >= tp - 1e-9:
            u['tipo_fim'] = 'win'
            self.para(conta, u, '🎯 META BATIDA: %s em %d operações' % (_f(sess['pl']), sess['n']))
            return 'parou'
        if sl > 0 and -sess['pl'] >= sl - 1e-9:
            u['tipo_fim'] = 'stop'
            self.para(conta, u, '⛔ LIMITE DE PERDA de $%.2f atingido · resultado %s' % (sl, _f(sess['pl'])))
            return 'parou'
        if float(sess.get('piso') or 0) > 0 and sess['pl'] <= float(sess['piso']) + 1e-9 and not int(u.get('dgm') or 0) and not int(sess.get('g') or 0):
            u['tipo_fim'] = 'trava'
            self.para(conta, u, '🪜 TRAVA EM DEGRAUS: o lucro voltou até o degrau guardado (+$%.2f) · resultado %s' % (float(sess['piso']), _f(sess['pl'])))
            return 'parou'
        if mx > 0 and sess['n'] >= mx and not int(sess.get('g') or 0):
            self.para(conta, u, 'MÁXIMO DE %d OPERAÇÕES · resultado %s' % (mx, _f(sess['pl'])))
            return 'parou'
        return 'ok'


def register_nuvem_dgt(app):
    from flask import request, jsonify
    nv = NuvemDgt()

    def solta():
        EST['pausa'] = True
        try:
            if nv.kv.get(K_LIDER) == nv.eu:
                nv.kv.set(K_LIDER, '', ex=1)
        except Exception:
            pass
    atexit.register(solta)

    @app.before_request
    def _ndg_garante():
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
        return {k: v for k, v in u.items() if k not in ('tok', 'pay')}

    def ch(v, ops, d):
        return v if v in ops else d

    def quer():
        EST['quer_cat'] = time.time()
        nv.kv.set(P + 'quer', str(int(time.time())), ex=900)
        nv.garante()

    @app.route('/api/nuvem-dgt/ligar', methods=['POST'])
    def _ndg_ligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta, cf = str(d['conta']), d.get('cfg') or {}
        u0 = nv.cfg(conta)
        ab0 = u0.get('ab')
        if ab0 and not nv.ligado(conta) and time.time() - float(ab0.get('t') or 0) > 200:
            u0.pop('ab', None)
            nv.salva(conta, u0)
            ab0 = None
        if nv.ligado(conta):
            return jsonify({'ok': False, 'erro': 'o Alpha Dígitos já está ligado na nuvem nesta conta'}), 400
        if ab0:
            return jsonify({'ok': False, 'erro': 'o robô está terminando a última operação. Espere alguns segundos e ligue de novo.'}), 400
        if str(info.get('tipo')) == 'real':
            nvp = _nivel_plano(str(d.get('token') or ''))
            if nvp is None:
                return jsonify({'ok': False, 'erro': 'não consegui confirmar o seu plano agora; tente de novo em instantes'}), 503
            if nvp < 1:
                return jsonify({'ok': False, 'erro': 'Na conta real o Alpha Dígitos exige o plano Sinais (ou superior). Na demo é liberado.'}), 403
        stake = num(cf.get('stake'), 0.35, 0.35, 5000)
        tp, sl = num(cf.get('tp'), 0, 0, 1000000), num(cf.get('sl'), 0, 0, 1000000)
        if not (tp > 0 and sl > 0):
            return jsonify({'ok': False, 'erro': 'defina a meta e o limite de perda antes de ligar'}), 400
        if stake > sl:
            return jsonify({'ok': False, 'erro': 'a entrada é maior que o limite de perda'}), 400
        modos = [m for m in (cf.get('modos') or []) if m in ('maioria', 'quebra', 'repete')] or ['maioria']
        dgp = int(num(cf.get('dgp'), 0, 0, 100))
        u = {'conta': conta, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'], 'parado': '', 't_lig': int(time.time()),
             'mk': ch(cf.get('mk'), MERC, '1HZ100V'), 'modos': modos, 'comb': ch(cf.get('comb'), ('qualquer', 'todas'), 'qualquer'),
             'N': int(ch(int(num(cf.get('N'), 100, 25, 1000)), (25, 50, 100, 500, 1000), 100)),
             'galeModo': ch(cf.get('galeModo'), ('rec', 'fator'), 'rec'), 'mg': num(cf.get('mg'), 2.1, 1, 10), 'maxG': int(num(cf.get('maxG'), 3, 0, 10)),
             'stake': stake, 'tp': tp, 'sl': sl, 'mx': int(num(cf.get('mx'), 0, 0, 1000)), 'iv': int(num(cf.get('iv'), 3, 1, 60)),
             'exec': ch(cf.get('exec'), ('direto', 'sombra'), 'direto'), 'sbN': int(num(cf.get('sbN'), 3, 1, 10)),
             'pct': num(cf.get('pct'), 0, 0, 20), 'pmax': num(cf.get('pmax'), 0, 0, 100000), 'conf': int(num(cf.get('conf'), 0, 0, 5)),
             'lado': ch(cf.get('lado'), ('EVEN', 'ODD'), ''),
             'D': num(cf.get('D'), 0, 0, 100000), 'dgp': dgp if dgp in (30, 50, 70, 80, 90) else 0, 'dgm': 1 if str(cf.get('dgm')) in ('1', 'ultimo') else 0,
             'fonte': ch(cf.get('fonte'), ('ia', 'est', 'duas'), 'ia'), 'qt': int(ch(int(num(cf.get('qt'), 0, 0, 80)), (0, 55, 60, 65), 0)),
             'sess': {'pl': 0.0, 'n': 0, 'w': 0, 'g': 0, 'perdaSeq': 0.0, 'cd': 1}, 'erros': 0, 'fase': 'ligando', 'fase2': '',
             'saldo': float(info['saldo']) if info.get('saldo') is not None else None, 'sfase': 'sombra', 'vLoss': 0, 'vPend': None, 'vN': 0, 'vW': 0, 'tipo_fim': ''}
        u['ests'] = [e for e in le_ests(cf.get('ests')) if e.get('on')] if u['fonte'] != 'ia' else []
        if u['fonte'] != 'ia' and not u['ests']:
            return jsonify({'ok': False, 'erro': 'ligue pelo menos uma estratégia em "Minhas estratégias" (ou escolha a fonte Leitura da IA)'}), 400
        if u['ests']:
            poe_ests(u['ests'], 86400)
            EST['quer_cat'] = time.time()
        for k, v in (u0.get('pay') or {}).items():
            PAYK.setdefault(k, v)
        u['pay'] = u0.get('pay') or {}
        nv.salva(conta, u)
        nv.kv.set(P + 'tlig:' + conta, str(u['t_lig']), ex=86400 * 30)
        nv.kv.set(P + 'pmot:' + conta, '', ex=60)
        nv.liga(conta, True)
        Ls = nv.lista()
        if conta not in Ls:
            Ls.append(conta)
            nv.kv.jset(K_LISTA, Ls)
        nv.garante()
        nm = {'maioria': 'Segue maioria', 'quebra': 'Quebra', 'repete': 'Repetição'}
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '🤖 ALPHA DÍGITOS LIGADO NA NUVEM · conta %s · %s · %s · entrada $%.2f · %s até G%d · meta $%.2f · limite $%.2f%s%s%s' % (
            info['tipo'].upper(), NOME[u['mk']],
            'lado fixo ' + ('PAR' if u['lado'] == 'EVEN' else 'ÍMPAR') if u['lado'] else ' + '.join(nm[m] for m in modos) + (' (todas concordam)' if u['comb'] == 'todas' and len(modos) > 1 else ''),
            stake, 'recuperação exata' if u['galeModo'] == 'rec' else 'fator %.2f' % u['mg'], u['maxG'], tp, sl,
            ' · 🪜 degrau $%.2f' % u['D'] if u['D'] > 0 else '', ' · 👁 sombra %d' % u['sbN'] if u['exec'] == 'sombra' else '', ' · quente %d%%' % u['qt'] if u['qt'] and u['ests'] else '')})
        if u['ests']:
            nv.op_log(conta, {'t': int(time.time()), 'aviso': '🎯 %s: %s' % ('Só as suas estratégias' if u['fonte'] == 'est' else 'Suas estratégias + a leitura da IA', ' · '.join(e['nome'] for e in u['ests'])[:300])})
        return jsonify({'ok': True, 'cfg': publico(u)})

    @app.route('/api/nuvem-dgt/desligar', methods=['POST'])
    def _ndg_desligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        u = nv.cfg(conta)
        mot = 'encerrado por você' + (' (a operação aberta termina normalmente)' if u.get('ab') else '')
        nv.kv.set(P + 'pmot:' + conta, mot, ex=86400)
        nv.liga(conta, False)
        if u:
            u['parado'], u['t_parou'], u['fase'], u['tipo_fim'] = mot, int(time.time()), 'parado', 'voce'
            nv.salva(conta, u)
            nv.hist(conta, u, mot)
        nv.op_log(conta, {'t': int(time.time()), 'aviso': 'ALPHA DÍGITOS ENCERRADO por você'})
        return jsonify({'ok': True})

    @app.route('/api/nuvem-dgt/catalogo', methods=['POST'])
    def _ndg_catalogo():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        quer()
        r = cat_est(d.get('mk') if d.get('mk') in MERC else 'todos')
        if not r['ticks']:
            return jsonify({'ok': True, 'itens': [], 'lendo': True})
        return jsonify(dict(r, ok=True))

    @app.route('/api/nuvem-dgt/limpar', methods=['POST'])
    def _ndg_limpar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        nv.kv.jset(P + 'ops:' + str(d['conta']), [], ex=86400 * 30)
        return jsonify({'ok': True})

    @app.route('/api/nuvem-dgt/estado', methods=['POST'])
    def _ndg_estado():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        u = nv.cfg(conta)
        if u:
            u['ligado'] = nv.ligado(conta)
        ee = le_ests(d.get('ests'))
        pv = le_ests([d.get('prev')]) if d.get('prev') else []
        if ee or pv:
            quer()
            poe_ests(ee + pv)
        est = est_stats_cache(pv + ee)
        mt = float(nv.kv.get(K_MOTOR) or 0)
        h = nv.kv.get(P + 'hb:' + conta)
        return jsonify({'ok': True, 'versao': VERSAO, 'hist': nv.kv.jget(P + 'hist:' + conta, []) or [], 'est': est, 'prev': est.get(pv[0]['k']) if pv else None,
                        'cfg': publico(u) if u else None, 'ops': (nv.kv.jget(P + 'ops:' + conta, []) or [])[:int(num(d.get('n'), 60, 1, 200))],
                        'motor': time.time() - mt < 60, 'robo_idade': int(time.time() - float(h)) if h else None,
                        'saldo': (u.get('saldo') if (u and u.get('ligado') and u.get('saldo') is not None) else info.get('saldo'))})

    @app.route('/api/admin/nuvem-dgt', methods=['GET'])
    def _ndg_admin():
        s = os.environ.get('ADMIN_SENHA', '')
        if not s or request.headers.get('X-Admin-Token') != s:
            return jsonify({'ok': False}), 403
        out = []
        for conta in nv.lista():
            u = nv.cfg(conta)
            out.append({'conta': conta[:3] + '…' + conta[-3:], 'tipo': u.get('tipo'), 'ligado': nv.ligado(conta), 'parado': u.get('parado'), 'sess': u.get('sess'), 'fase': u.get('fase')})
        return jsonify({'ok': True, 'versao': VERSAO, 'lider': nv.lider, 'pid': nv.pid, 'ws': EST['ws'], 'ticks': EST['ticks'], 'pessoas': out})

    log('%s registrada' % VERSAO)
    return nv
