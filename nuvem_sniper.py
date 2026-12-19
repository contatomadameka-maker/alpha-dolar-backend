# -*- coding: utf-8 -*-
"""NUVEM-SNIPER-V1 — Alpha Sniper na nuvem: o mesmo motor da página (leituras Frequência / Pulso / Janelas / IA Combinada,
Over/Under, Par/Ímpar, Combina/Difere, IA escolhe a linha, caçar mercado, Modo Sombra, gestão fixo/suave/agressivo/livre/ciclos,
meta, limite que nunca passa, trava de lucro, pausa depois de 3 perdas, trava em degraus) rodando no servidor, com a página fechada.

+ CATALOGADOR (SNIPER-CAT-V1): a cada poucos minutos testa no histórico de cada mercado cada receita
  (contrato × leitura × rigor) em duas metades (antiga 60% / nova 40%) e ao vivo sem dinheiro; aprova só o que acerta
  acima do necessário para empatar. Cada mercado ganha a sua "receita da vez" por família (Over/Under, Par/Ímpar, Difere).
+ CHECAGEM ANTES DE CADA TIRO: 1) receita aprovada  2) quente agora (últimas 20 ao vivo)  3) confirmação do outro lado  4) cabe no limite/degrau.

Rotas: POST /api/nuvem-sniper/ligar|desligar|estado|zerar|limpar {token, conta[, cfg]} · GET /api/admin/nuvem-sniper (X-Admin-Token)
"""
import os, json, time, math, uuid, threading, atexit, hashlib
from collections import deque
from datetime import datetime, timedelta, timezone

try:
    from nuvem_digitos import KV, Conexao, contas_do_token, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, Conexao, contas_do_token, log as _log   # noqa

VERSAO = 'NUVEM-SNIPER-V1.3'   # V1.3 SNIPER-HIST-V1: histórico das sessões encerradas (a página soma nas sessões acumuladas)
_V12 = 'NUVEM-SNIPER-V1.2'   # V1.2 SNIPER-CATEST-V1: catalogador de estratégias (sugere gatilhos prontos)
_V11 = 'NUVEM-SNIPER-V1.1'   # V1.1 SNIPER-EST-V1: minhas estratégias (gatilho de dígitos montado na página)
MERC = ['1HZ10V', '1HZ25V', '1HZ50V', '1HZ75V', '1HZ100V', 'R_10', 'R_25', 'R_50', 'R_75', 'R_100']
NOME = {'R_10': 'Vol 10', 'R_25': 'Vol 25', 'R_50': 'Vol 50', 'R_75': 'Vol 75', 'R_100': 'Vol 100', '1HZ10V': 'Vol 10 (1s)',
        '1HZ25V': 'Vol 25 (1s)', '1HZ50V': 'Vol 50 (1s)', '1HZ75V': 'Vol 75 (1s)', '1HZ100V': 'Vol 100 (1s)'}
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
P = 'nuvem_snp:'
K_LISTA, K_LIDER, K_MOTOR = P + 'lista', P + 'lider', P + 'motor'
BRT = timezone(timedelta(hours=-3))
MAXH = 6000                                   # dígitos guardados por mercado (catálogo)
DG = {s: deque(maxlen=MAXH) for s in MERC}    # dígitos
EP = {s: deque(maxlen=MAXH) for s in MERC}    # hora de cada tick
PIP = {s: None for s in MERC}
TC = {s: 0 for s in MERC}                     # contador de ticks ao vivo por mercado
LTK = {}
EST = {'pausa': False, 'ws': '', 'ticks': 0, 'quer_cat': 0}
LK = threading.RLock()
RIG = {'leve': 55, 'medio': 62, 'forte': 70}
TENT = {'fixo': 0, 'suave': 2, 'agressivo': 4, 'livre': 10 ** 9}
LEITS = ('combo', 'freq', 'pulso', 'janelas')


def log(*a):
    _log('[Sniper]', *a)


def r2(v):
    return round(float(v) + 1e-9, 2)


def ceil2(v):
    return math.ceil(float(v) * 100 - 1e-6) / 100.0


def dig(q, pip):
    try:
        t = ('%.' + str(int(pip)) + 'f') % float(q)
        return int(t[-1])
    except Exception:
        return 0


def wil(w, n, z=1.96):
    if n <= 0:
        return 0.0
    p = w / float(n)
    return (p + z * z / (2 * n) - z * math.sqrt(p * (1 - p) / n + z * z / (4.0 * n * n))) / (1 + z * z / n)


def _extrato(conta, tipo, cid, sym, stake, pl, tp):
    try:
        from nuvem_clique import _extrato as _ex
    except Exception:
        try:
            from backend.nuvem_clique import _extrato as _ex   # noqa
        except Exception:
            return
    try:
        _ex(conta, tipo, cid, sym, stake, pl, 'sniper', 'Alpha Sniper', tp)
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


# ---------------- contratos (iguais à página) ----------------
def contrato(modo, side=None, bar=None, pi=None, md=None, mdD=None):
    if modo == 'ou':
        if side == 'under':
            b = min(9, max(1, int(bar if bar is not None else 5)))
            return {'ct': 'DIGITUNDER', 'bar': b, 'nome': 'UNDER %d' % b, 'p': b / 10.0, 'win': frozenset(range(0, b)), 'fam': 'ou', 'side': 'under'}
        b = min(8, max(0, int(bar if bar is not None else 4)))
        return {'ct': 'DIGITOVER', 'bar': b, 'nome': 'OVER %d' % b, 'p': (9 - b) / 10.0, 'win': frozenset(range(b + 1, 10)), 'fam': 'ou', 'side': 'over'}
    if modo == 'pi':
        if pi == 'impar':
            return {'ct': 'DIGITODD', 'bar': None, 'nome': 'ÍMPAR', 'p': .5, 'win': frozenset((1, 3, 5, 7, 9)), 'fam': 'pi', 'pi': 'impar'}
        return {'ct': 'DIGITEVEN', 'bar': None, 'nome': 'PAR', 'p': .5, 'win': frozenset((0, 2, 4, 6, 8)), 'fam': 'pi', 'pi': 'par'}
    d = min(9, max(0, int(mdD if mdD is not None else 7)))
    if md == 'match':
        return {'ct': 'DIGITMATCH', 'bar': d, 'nome': 'COMBINA %d' % d, 'p': .1, 'win': frozenset((d,)), 'fam': 'md', 'md': 'match'}
    return {'ct': 'DIGITDIFF', 'bar': d, 'nome': 'DIFERE %d' % d, 'p': .9, 'win': frozenset(x for x in range(10) if x != d), 'fam': 'md', 'md': 'diff'}


def ck(c):
    return '%s|%s' % (c['ct'], '' if c.get('bar') is None else c['bar'])


def ct_de(k):
    """o contrato a partir da chave 'DIGITOVER|6'"""
    t, b = k.split('|')
    b = int(b) if b != '' else None
    if t == 'DIGITOVER':
        return contrato('ou', 'over', b)
    if t == 'DIGITUNDER':
        return contrato('ou', 'under', b)
    if t == 'DIGITODD':
        return contrato('pi', pi='impar')
    if t == 'DIGITEVEN':
        return contrato('pi', pi='par')
    if t == 'DIGITMATCH':
        return contrato('md', md='match', mdD=b)
    return contrato('md', md='diff', mdD=b)


CAT_CTS = [contrato('ou', 'over', b) for b in (2, 3, 4, 5, 6)] + [contrato('ou', 'under', b) for b in (3, 4, 5, 6, 7)] + \
          [contrato('pi', pi='par'), contrato('pi', pi='impar')] + [contrato('md', md='diff', mdD=d) for d in range(10)]


def _cl(x):
    return 0.0 if x < 0 else 100.0 if x > 100 else x


def notas(p, o, r, i, s):
    """as leituras da página a partir das taxas de acerto em 100 / 8 / 25 / 50 ticks"""
    a = 2.5 / max(.1, 2 * math.sqrt(p * (1 - p)))
    c = _cl(50 + 100 * (o - p) * a)
    l = _cl(50 + 100 * (1 - r - (1 - p)) * a * .55)
    d = _cl(50 + 100 * (i - p) * a)
    pp = _cl(50 + 100 * (s - p) * a)
    m = c
    f = (d + pp + m) / 3 if (d >= 50 and pp >= 50 and m >= 50) else min(d, pp, m)
    v = sum(1 for x in (c, l, f) if x >= 50)
    cb = (c + l + f) / 3 if v >= 2 else min(49, (c + l + f) / 3)
    return {'combo': cb, 'freq': c, 'pulso': l, 'janelas': f, 'manual': 100.0,
            'acJ': sum(1 for x in (d, pp, m) if x >= 50), 'w100': o, 'w8': r}


def leitura(c, D):
    """G() da página: leituras do contrato c nos dígitos D (o mais novo no fim)"""
    n = len(D)
    if n < 20:
        return None
    W = c['win']

    def H(t):
        L = D[-t:]
        return sum(1 for x in L if x in W) / float(len(L))
    return notas(c['p'], H(100), H(8), H(25), H(50))


def candidatos(u, ambos=False, over=None):
    """B() da página: os contratos que a IA compara"""
    modo = u.get('modo') or 'ou'
    if modo == 'ou' and (u.get('linhaIA') or ambos):
        out = []
        for sd in (['over', 'under'] if ambos else [u.get('side') or 'over']):
            for b in ((2, 3, 4, 5, 6) if sd == 'over' else (3, 4, 5, 6, 7)):
                out.append(contrato('ou', sd, b))
        return out
    if modo == 'pi' and (u.get('pi') == 'ia' or ambos):
        return [contrato('pi', pi='par'), contrato('pi', pi='impar')]
    o = over or {}
    if modo == 'ou':
        return [contrato('ou', o.get('side') or u.get('side') or 'over', o.get('bar') if o.get('bar') is not None else u.get('bar'))]
    if modo == 'pi':
        return [contrato('pi', pi=o.get('pi') or ('par' if u.get('pi') == 'ia' else u.get('pi')))]
    return [contrato('md', md=u.get('md'), mdD=u.get('mdD'))]


def melhor(u, D, ambos=False, over=None):
    best = None
    for c in candidatos(u, ambos, over):
        g = leitura(c, D)
        n = g[u.get('leit') or 'combo'] if g else 0
        if best is None or n > best['n']:
            best = {'c': c, 'g': g, 'n': n}
    return best


def inverte(c):
    if c['ct'] == 'DIGITOVER':
        return {'side': 'under', 'bar': 9 - c['bar']}
    if c['ct'] == 'DIGITUNDER':
        return {'side': 'over', 'bar': 9 - c['bar']}
    if c['ct'] == 'DIGITEVEN':
        return {'pi': 'impar'}
    if c['ct'] == 'DIGITODD':
        return {'pi': 'par'}
    return None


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


# ---------------- SNIPER-CAT-V1: catalogador ----------------
CAPR = {'nA': 40, 'nB': 25, 'mA': .03, 'mB': .02, 'nV': 15}   # aprovação (margens sobre o acerto para empatar)
CATM = {}   # mercado -> {'t', 'ticks', 'fam': {'ou': receita|None, 'pi': ..., 'md': ...}, 'top': {...}, 'ok': n}
VIV = {}    # 'mercado|chave|leitura|rigor' -> {'n','w','r'}
VPEND = []
VULT = {}
PAYK = {}   # 'DIGITOVER|6' -> pagamento aprendido nas compras (lucro/entrada)


def kpay(c):
    k = PAYK.get(ck(c))
    return k if k else max(.05, .95 / c['p'] - 1)


def be(c):
    """acerto necessário para empatar"""
    k = kpay(c)
    return 1.0 / (1.0 + k)


def rec_id(s, c, l, rg):
    return '%s|%s|%s|%d' % (s, ck(c), l, rg)


def rec_nome(c, l, rg):
    return '%s · %s · filtro %d' % (c['nome'], {'combo': 'IA Combinada', 'freq': 'Frequência', 'pulso': 'Pulso', 'janelas': 'Janelas'}[l], rg)


def cat_mk(s):
    """testa as receitas (contrato × leitura × rigor) no histórico do mercado: 60% antigo / 40% novo"""
    with LK:
        D = list(DG[s])
    n = len(D)
    if n < 1500:
        return {'t': int(time.time()), 'ticks': n, 'fam': {'ou': None, 'pi': None, 'md': None}, 'top': {}, 'ok': 0}
    h = int(.6 * n)
    res = []
    for c in CAT_CTS:
        W = c['win']
        cw = [0] * (n + 1)
        acc = 0
        for i, x in enumerate(D):
            if x in W:
                acc += 1
            cw[i + 1] = acc
        p = c['p']
        cnt = {}
        prox = {}
        for i in range(100, n - 1):
            e1 = i + 1
            o = (cw[e1] - cw[e1 - 100]) / 100.0
            r = (cw[e1] - cw[e1 - 8]) / 8.0
            q = (cw[e1] - cw[e1 - 25]) / 25.0
            w5 = (cw[e1] - cw[e1 - 50]) / 50.0
            g = notas(p, o, r, q, w5)
            ganhou = D[i + 1] in W
            meta = 0 if i < h else 1
            for l in LEITS:
                v = g[l]
                if v < 55:
                    continue
                for rg in (55, 62, 70):
                    if v < rg:
                        break
                    key = (l, rg)
                    if i < prox.get(key, 0):
                        continue
                    prox[key] = i + 2
                    t = cnt.get(key)
                    if t is None:
                        t = cnt[key] = [0, 0, 0, 0]
                    t[meta * 2] += 1
                    if ganhou:
                        t[meta * 2 + 1] += 1
        b = be(c)
        for (l, rg), (nA, wA, nB, wB) in cnt.items():
            rid = rec_id(s, c, l, rg)
            v = VIV.get(rid) or {}
            vn, vw = int(v.get('n') or 0), int(v.get('w') or 0)
            pA = wA / float(nA) if nA else 0
            pB = wB / float(nB) if nB else 0
            sc = wil(wA + wB + vw, nA + nB + vn)
            ok = (nA >= CAPR['nA'] and nB >= CAPR['nB'] and pA >= b + CAPR['mA'] and pB >= b + CAPR['mB'] and sc >= b
                  and not (vn >= CAPR['nV'] and vw / float(vn) < b))
            res.append({'id': rid, 'k': ck(c), 'nome': rec_nome(c, l, rg), 'ct': c['nome'], 'fam': c['fam'], 'leit': l, 'rig': rg,
                        'nA': nA, 'pA': round(pA, 4), 'nB': nB, 'pB': round(pB, 4), 'vn': vn, 'vp': round(vw / float(vn), 4) if vn else 0,
                        'vr': str(v.get('r') or ''), 'be': round(b, 4), 'sc': round(sc, 4), 'ed': round(sc - b, 4), 'ok': ok})
    fam, top, nok = {}, {}, 0
    for f in ('ou', 'pi', 'md'):
        L = [x for x in res if x['fam'] == f]
        A = sorted([x for x in L if x['ok']], key=lambda x: -x['ed'])
        nok += len(A)
        fam[f] = A[0] if A else None
        top[f] = sorted(L, key=lambda x: -x['ed'])[:1]
    return {'t': int(time.time()), 'ticks': n, 'fam': fam, 'top': top, 'ok': nok}


def vivo_rec(s):
    """entradas virtuais (sem dinheiro) de todas as receitas, a cada tick novo do mercado"""
    with LK:
        D = list(DG[s])[-101:]
        t = TC[s]
    if len(D) < 101:
        return
    novo = D[-1]
    for vp in [x for x in VPEND if x['s'] == s and x['t'] < t]:   # resultado: o dígito do tick seguinte (1 tick)
        VPEND.remove(vp)
        v = VIV.setdefault(vp['k'], {'n': 0, 'w': 0, 'r': ''})
        ok = novo in vp['win']
        v['n'] += 1
        v['w'] += 1 if ok else 0
        v['r'] = (v['r'] + ('1' if ok else '0'))[-20:]
    for ek, x in list(ESTS.items()):   # SNIPER-EST-V1: as estratégias também ao vivo, sem dinheiro
        e = x['e']
        if e['mk'] not in ('todos', s):
            continue
        n = len(D) - 1 - int(e.get('esp') or 0)
        if bate_est(e['seq'], D, n):
            rid = 'E|' + ek
            vk = rid + '|' + s
            if t - VULT.get(vk, -9) >= 2:
                VULT[vk] = t
                VPEND.append({'k': rid, 's': s, 't': t, 'win': ct_de(e['ent'])['win']})
    D = D[-100:]
    for c in CAT_CTS:
        g = leitura(c, D)
        if not g:
            continue
        for l in LEITS:
            for rg in (55, 62, 70):
                if g[l] < rg:
                    break
                rid = rec_id(s, c, l, rg)
                if t - VULT.get(rid, -9) < 2:
                    continue
                VULT[rid] = t
                VPEND.append({'k': rid, 's': s, 't': t, 'win': c['win']})
    if len(VPEND) > 5000:
        del VPEND[:len(VPEND) - 5000]


def quente(rid):
    r = str((VIV.get(rid) or {}).get('r') or '')
    if len(r) < 10:
        return 0
    return round(100.0 * r.count('1') / len(r))


# ---------------- SNIPER-EST-V1: minhas estratégias (gatilho de dígitos) ----------------
ETOK = 'PIAB0123456789*'
ETOKN = {'P': 'par', 'I': 'ímpar', 'A': 'acima (5-9)', 'B': 'abaixo (0-4)', '*': 'qualquer'}
ESTS = {}       # estratégias em uso (robôs ligados e páginas abertas): ekey -> {e, ate}
ESTAT = {}      # ekey -> (t, estatística no histórico)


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
        ent = str(e.get('ent') or '')
        try:
            c = ct_de(ent)
        except Exception:
            continue
        try:
            esp = max(0, min(3, int(float(e.get('esp') or 0))))
        except Exception:
            esp = 0
        x = {'id': str(e.get('id') or '')[:24], 'nome': str(e.get('nome') or 'minha estratégia')[:40], 'seq': seq, 'ent': ck(c), 'esp': esp,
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


def bate_est(seq, D, n):
    """a sequência (do mais antigo ao mais novo) terminou no dígito n?"""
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
        elif t == 'A':
            ok = d >= 5
        elif t == 'B':
            ok = d <= 4
        else:
            ok = d == int(t)
        if not ok:
            return False
    return True


def est_stats(e):
    """a estratégia no histórico de cada mercado (1 entrada por gatilho, resultado no dígito seguinte)"""
    c = ct_de(e['ent'])
    W, esp, seq = c['win'], int(e.get('esp') or 0), e['seq']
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
            if i < prox or not bate_est(seq, D, i - esp):
                continue
            prox = i + 2
            g = D[i + 1] in W
            n += 1
            w += 1 if g else 0
            if i < h:
                tot['nA'] += 1
                tot['wA'] += 1 if g else 0
            else:
                tot['nB'] += 1
                tot['wB'] += 1 if g else 0
        tot['n'] += n
        tot['w'] += w
        if n:
            pm[s] = (n, w)
    b = be(c)
    melhor = max(pm.items(), key=lambda kv: wil(kv[1][1], kv[1][0])) if pm else None
    v = VIV.get('E|' + e['k']) or {}
    return {'k': e['k'], 'n': tot['n'], 'p': round(tot['w'] / float(tot['n']), 4) if tot['n'] else 0, 'be': round(b, 4),
            'pA': round(tot['wA'] / float(tot['nA']), 4) if tot['nA'] else 0, 'nA': tot['nA'], 'pB': round(tot['wB'] / float(tot['nB']), 4) if tot['nB'] else 0, 'nB': tot['nB'],
            'sc': round(wil(tot['w'], tot['n']), 4), 'mb': ({'s': melhor[0], 'n': melhor[1][0], 'p': round(melhor[1][1] / float(melhor[1][0]), 4)} if melhor else None),
            'vn': int(v.get('n') or 0), 'vp': round(v['w'] / float(v['n']), 4) if v.get('n') else 0, 'vr': str(v.get('r') or ''), 'ct': c['nome']}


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


# ---------------- SNIPER-CATEST-V1: catalogador de estratégias (gatilhos prontos testados no histórico) ----------------
CATE = {}   # (mk, fam) -> (t, lista)


def _gatilhos():
    G = []
    for t in 'PIAB':
        for n in range(2, 6):
            G.append([t] * n)
    for a, b in (('P', 'I'), ('I', 'P'), ('A', 'B'), ('B', 'A')):
        G.append([a, b, a])
        G.append([a, b, a, b])
    for d in range(10):
        G.append([str(d)])
        G.append([str(d), str(d)])
    return G


def _entradas(seq, fam):
    E = []
    if fam in ('todas', 'pi'):
        E += ['DIGITEVEN|', 'DIGITODD|']
    if fam in ('todas', 'ou'):
        E += ['DIGITOVER|%d' % b for b in (3, 4, 5, 6)] + ['DIGITUNDER|%d' % b for b in (3, 4, 5, 6)]
    if fam in ('todas', 'md') and seq[-1].isdigit():
        E += ['DIGITDIFF|' + seq[-1]]
    return E


def cat_est(mk='todos', fam='todas'):
    ch_ = (mk, fam)
    c0 = CATE.get(ch_)
    if c0 and time.time() - c0[0] < 300:
        return c0[1]
    mks = MERC if mk == 'todos' else [mk]
    G = _gatilhos()
    H = {}   # índice do gatilho -> [hist antigo(10), hist novo(10)] do dígito seguinte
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
            k = len(seq)
            hh = H.setdefault(gi, [[0] * 10, [0] * 10])
            prox = 0
            for i in range(k - 1, L - 1):
                if i < prox or not bate_est(seq, D, i):
                    continue
                prox = i + 2
                hh[0 if i < h else 1][D[i + 1]] += 1
    out = []
    for gi, (ha, hb) in H.items():
        seq = G[gi]
        nA, nB = sum(ha), sum(hb)
        if nA + nB < 60:
            continue
        for ent in _entradas(seq, fam):
            c = ct_de(ent)
            wA = sum(ha[d] for d in c['win'])
            wB = sum(hb[d] for d in c['win'])
            b = be(c)
            pA = wA / float(nA) if nA else 0
            pB = wB / float(nB) if nB else 0
            sc = wil(wA + wB, nA + nB)
            out.append({'seq': seq, 'ent': ent, 'ct': c['nome'], 'n': nA + nB, 'p': round((wA + wB) / float(nA + nB), 4), 'pA': round(pA, 4), 'nA': nA,
                        'pB': round(pB, 4), 'nB': nB, 'be': round(b, 4), 'sc': round(sc, 4), 'ed': round((wA + wB) / float(nA + nB) - b, 4),
                        'ok': bool(nA >= 40 and nB >= 25 and pA >= b and pB >= b)})
    out.sort(key=lambda x: (0 if x['ok'] else 1, -x['ed']))
    res = {'t': int(time.time()), 'ticks': tot_ticks, 'itens': out[:40], 'testadas': len(out)}
    if tot_ticks:
        CATE[ch_] = (time.time(), res)
    return res


class NuvemSniper(object):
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
            threading.Thread(target=self.catalogo, daemon=True).start()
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
                ws = websocket.create_connection(url, timeout=15, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaSniper nuvem)'])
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
                    LTK[sym] = time.time()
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

    def quer(self):
        if time.time() - EST['quer_cat'] < 600:
            return True
        try:
            return time.time() - float(self.kv.get(P + 'quer') or 0) < 600
        except Exception:
            return False

    def catalogo(self):
        """SNIPER-CAT-V1: um mercado a cada ~25 s (o catálogo inteiro em ~4 min) + o ao vivo sem dinheiro, só enquanto alguém usa"""
        i, ultc, vist = 0, 0, {}
        while not EST['pausa'] and self.pid == os.getpid():
            try:
                if self.lider and self.quer():
                    for s in MERC:
                        if TC[s] != vist.get(s):
                            vist[s] = TC[s]
                            vivo_rec(s)
                    if time.time() - ultc > 25:
                        ultc = time.time()
                        s = MERC[i % len(MERC)]
                        i += 1
                        CATM[s] = cat_mk(s)
                        self.kv.jset(P + 'cat', {'t': int(time.time()), 'mk': CATM, 'capr': CAPR}, ex=1800)
            except Exception as e:
                log('catalogo', e)
            time.sleep(0.5)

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
                            if (_u.get('rcm') or 'fixa') != 'fixa' or _u.get('ests'):
                                EST['quer_cat'] = time.time()
                            if _u.get('ests'):
                                poe_ests(_u['ests'], 600)
            except Exception as e:
                log('vigia', e)
            time.sleep(4)

    # ---------- o agente ----------
    def para(self, conta, u, motivo):
        self.liga(conta, False)
        u['parado'], u['t_parou'], u['fase'] = motivo, int(time.time()), 'parado'
        u['tipo_fim'] = u.get('tipo_fim') or ('win' if float((u.get('sess') or {}).get('pl') or 0) > 0 else 'stop')
        self.salva(conta, u)
        self.op_log(conta, {'t': int(time.time()), 'aviso': motivo})
        try:   # SNIPER-HIST-V1
            ss = u.get('sess') or {}
            k = P + 'hist:' + conta
            H = self.kv.jget(k, []) or []
            H.insert(0, {'t_lig': int(u.get('t_lig') or 0), 't_parou': int(u['t_parou']), 'pl': r2(ss.get('pl') or 0), 'n': int(ss.get('n') or 0), 'w': int(ss.get('w') or 0), 'm': str(motivo)[:160]})
            self.kv.jset(k, H[:60], ex=86400 * 30)
        except Exception:
            pass
        log('%s…%s parado: %s' % (conta[:3], conta[-3:], motivo))

    def trabalha(self, conta):
        c, hb, sb, tf = None, 0, 0, 0
        vistos = {}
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
                    novo = False
                    for s in MERC:
                        if TC[s] != vistos.get(s):
                            vistos[s] = TC[s]
                            novo = True
                    if novo:
                        mudou = self.passo(conta, c, u) or mudou
                if mudou or time.time() - tf > 3:
                    tf = time.time()
                    u['t_upd'] = int(time.time())
                    self.salva(conta, u)
                else:
                    time.sleep(0.08)
                if not self.ligado(conta) and not u.get('ab'):
                    break
            except PermissionError:
                return self.para(conta, u, 'SUA SESSÃO NA DERIV EXPIROU: abra o Alpha Sniper e ligue de novo')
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

    def decide(self, u, s, sess):
        """a mira em um mercado: devolve {'c','n','fonte','rid','txt'} ou (None, motivo)"""
        with LK:
            D = list(DG[s])[-120:]
        if len(D) < (10 if u.get('leit') == 'manual' else 60):
            return None, 'coletando ticks (%d)' % len(D)
        seq = int(sess.get('seq') or 0)
        rcm, fam = u.get('rcm') or 'fixa', u.get('modo') or 'ou'
        if seq and sess.get('rck'):   # recuperação de uma receita do catálogo: o mesmo contrato (ou o lado invertido)
            ov = sess.get('over')
            if u.get('apos') == 'inverter' and ov:
                return {'c': candidatos(dict(u, modo=ct_de(sess['rck'])['fam']), False, ov)[0], 'n': 100, 'fonte': 'inv'}, ''
            return {'c': ct_de(sess['rck']), 'n': 100, 'fonte': 'rec'}, ''
        fonte = u.get('fonte') or 'sniper'
        if fonte != 'sniper' and not seq:   # SNIPER-EST-V1: o gatilho das suas estratégias
            qt, firam, fria = int(u.get('qt') or 0), [], ''
            for e in u.get('ests') or []:
                if not e.get('on') or e['mk'] not in ('todos', s):
                    continue
                if bate_est(e['seq'], D, len(D) - 1 - int(e.get('esp') or 0)):
                    q = quente('E|' + e['k'])
                    if qt and q < qt:
                        fria = 'estratégia "%s" fria agora: %d%% nas últimas aparições (quer %d%%)' % (e['nome'], q, qt)
                        continue
                    st = (ESTAT.get(e['k']) or (0, {}))[1]
                    firam.append((st.get('sc', 0) - st.get('be', 0), e, q))
            if firam:
                firam.sort(key=lambda x: -x[0])
                e, q = firam[0][1], firam[0][2]
                return {'c': ct_de(e['ent']), 'n': 100, 'fonte': 'est', 'est': e['nome'], 'q': q}, ''
            if fonte == 'est':
                return None, fria or 'esperando o gatilho de uma das suas estratégias (%d ligada%s)' % (sum(1 for e in (u.get('ests') or []) if e.get('on')), '' if sum(1 for e in (u.get('ests') or []) if e.get('on')) == 1 else 's')
        if rcm != 'fixa' and not seq:
            rc = ((CATM.get(s) or {}).get('fam') or {}).get(fam)
            if rc:
                c = ct_de(rc['k'])
                g = leitura(c, D[-100:])
                n = g[rc['leit']] if g else 0
                if n < rc['rig']:
                    return None, 'receita da vez (%s): leitura %d · filtro %d' % (rc['nome'], round(n), rc['rig'])
                qt = int(u.get('qt') or 0)
                q = quente(rc['id'])
                if qt and q < qt:
                    return None, 'receita da vez fria agora: %d%% nas últimas aparições (quer %d%%)' % (q, qt)
                return {'c': c, 'n': n, 'fonte': 'cat', 'rid': rc['id'], 'q': q, 'rc': rc}, ''
            if rcm == 'auto':
                return None, 'sem receita aprovada neste mercado'
        ov = sess.get('over')
        if seq and u.get('apos') == 'inverter' and ov:
            return {'c': candidatos(u, False, ov)[0], 'n': 100, 'fonte': 'inv'}, ''
        b = melhor(u, D, ambos=bool(seq and u.get('apos') == 'ia'), over=ov if seq else None)
        if not b:
            return None, 'sem leitura'
        rg = RIG.get(u.get('rigor') or 'medio', 62)
        if u.get('leit') != 'manual' and b['n'] < rg:
            return None, 'mira aberta · leitura %d · filtro %d' % (round(b['n']), rg)
        return {'c': b['c'], 'n': b['n'], 'fonte': 'fixa', 'g': b['g']}, ''

    def confirmado(self, u, c, s):
        """confirmar antes de entrar: N dígitos seguidos do outro lado (igual ao robo-extra)"""
        k = int(u.get('conf') or 0)
        if k <= 0:
            return True, 0
        with LK:
            D = list(DG[s])[-30:]
        n = 0
        for x in reversed(D):
            if x in c['win']:
                break
            n += 1
        return n >= k, n

    def passo(self, conta, c, u):
        sess = u.setdefault('sess', {'pl': 0.0, 'n': 0, 'w': 0, 'pk': 0.0, 'seq': 0, 'perdaSeq': 0.0, 'streak': 0})
        agora = time.time()
        tv = u.setdefault('trav', {})
        if int(u.get('tmp') or 0) > 0 and agora - float(u.get('t_lig') or agora) >= 60 * int(u['tmp']):
            self.para(conta, u, '⏱ Tempo máximo de %d min · resultado %s' % (int(u['tmp']), _f(sess['pl'])))
            return True
        sa = u.get('simAb')   # Modo Sombra: entrada simulada
        if sa:
            s = sa['mk']
            if TC[s] - sa['t'] < int(u.get('dur') or 1):
                return False
            with LK:
                dd = DG[s][-1] if DG[s] else 0
            ok = dd in set(sa['win'])
            quer_w = u.get('sbM') == 'win'
            u['simSeq'] = (int(u.get('simSeq') or 0) + 1) if ok == quer_w else 0
            u['simW' if ok else 'simL'] = int(u.get('simW' if ok else 'simL') or 0) + 1
            u['simAb'] = None
            self.op_log(conta, {'t': int(agora), 'aviso': '👻 Simulação %s · saiu %d · %s · %d/%d %s seguido(s)' % ('ganhou' if ok else 'perdeu', dd, sa['nome'], u['simSeq'], int(u.get('sbN') or 3), 'WIN' if quer_w else 'LOSS')})
            if u['simSeq'] >= int(u.get('sbN') or 3):
                u['real'] = True
                self.op_log(conta, {'t': int(agora), 'aviso': '🎯 Modo Sombra: a próxima entrada vai de verdade'})
            return True
        if agora < float(sess.get('pausaAte') or 0):
            self.fase(u, 'Pausa de proteção', 'volta em %d s' % int(float(sess['pausaAte']) - agora))
            return False
        seq = int(sess.get('seq') or 0)
        mks = [sess['mk']] if (seq and sess.get('mk')) else (MERC if u.get('auto') else [u.get('mk') or MERC[0]])
        if agora - float(sess.get('ultEnt') or 0) < max(1, int(u.get('intv') or 1)) * (1 if (u.get('mk') or '').startswith('1HZ') else 2):
            return False
        best, motivo = None, ''
        for s in mks:
            d, mt = self.decide(u, s, sess)
            if d and (best is None or d['n'] > best['n']):
                d['s'] = s
                best = d
            elif not d and s == (u.get('mk') or mks[0]):
                motivo = mt
            elif not d and not motivo:
                motivo = mt
        rcm = u.get('rcm') or 'fixa'
        tv['cat'] = (True if best and (best.get('fonte') == 'est' or (best.get('fonte') == 'rec' and (u.get('fonte') or 'sniper') != 'sniper')) else None) if rcm == 'fixa' else (bool(best and (best.get('fonte') in ('cat', 'rec', 'est') or sess.get('rck'))) or (rcm == 'misto' and bool(best)))
        if not int(u.get('qt') or 0) or (rcm == 'fixa' and (u.get('fonte') or 'sniper') == 'sniper'):
            tv['quente'] = None
        else:
            tv['quente'] = True if (best and best.get('fonte') in ('cat', 'est')) else (None if best else (False if 'fria' in motivo else None))
        if not best:
            tv['conf'], tv['lim'] = None, None
            self.fase(u, 'Mira aberta' if 'mira' in motivo or 'receita' in motivo else 'Procurando', motivo)
            u['mira'] = None
            return False
        s, ct = best['s'], best['c']
        u['mira'] = {'mk': s, 'nome': ct['nome'], 'n': round(best['n']), 'fonte': best['fonte'], 'rc': (best.get('rc') or {}).get('nome'), 'est': best.get('est')}
        if u.get('exec') == 'sombra' and not u.get('real') and not seq:
            u['simAb'] = {'mk': s, 't': TC[s], 'win': sorted(ct['win']), 'nome': ct['nome']}
            sess['ultEnt'] = agora
            self.fase(u, 'Simulando', '%s · %s · sem dinheiro · %d/%d' % (NOME[s], ct['nome'], int(u.get('simSeq') or 0), int(u.get('sbN') or 3)))
            return True
        ok, nc = self.confirmado(u, ct, s)
        tv['conf'] = None if not int(u.get('conf') or 0) else ok
        if not ok:
            self.fase(u, 'Confirmando', '%s · esperando %d do outro lado (%d/%d)' % (ct['nome'], int(u['conf']), nc, int(u['conf'])))
            return False
        return self.compra(conta, c, u, s, ct, best)

    def base(self, u):
        b = float(u.get('stake') or 1)
        if float(u.get('pct') or 0) > 0 and u.get('saldo'):
            sess = u.get('sess') or {}
            if not int(sess.get('seq') or 0) or u.get('bcache') is None:
                x = math.floor(float(u['saldo']) * float(u['pct'])) / 100.0
                if float(u.get('pmax') or 0) > 0:
                    x = min(x, float(u['pmax']))
                u['bcache'] = max(0.35, round(x, 2))
            b = float(u['bcache'])
        return r2(max(0.35, b * float(u.get('mult') or 1)))

    def stake(self, u, ct):
        sess = u['sess']
        a = self.base(u)
        if not int(sess.get('seq') or 0) or u.get('ger') == 'fixo':
            return a
        k = kpay(ct)
        return r2(max(0.35, (float(sess.get('perdaSeq') or 0) + a * k) / k))

    def tent(self, u):
        if u.get('ger') == 'ciclo':
            return (int(u.get('gal') or 2) + 1) * max(1, int(u.get('cic') or 1)) - 1
        return TENT.get(u.get('ger') or 'suave', 2)

    def compra(self, conta, c, u, s, ct, best):
        sess, tv = u['sess'], u.setdefault('trav', {})
        n_t = self.tent(u)
        if int(sess.get('seq') or 0) > n_t:
            self.op_log(conta, {'t': int(time.time()), 'aviso': 'Fim das %d tentativas: perda aceita, volta para a entrada inicial.' % n_t})
            sess['seq'], sess['perdaSeq'], sess['over'], sess['mk'], sess['rck'] = 0, 0.0, None, None, None
            u['bcache'] = None
        st = self.stake(u, ct)
        L = float(u.get('stop') or 0)
        if L > 0 and -float(sess['pl']) + st > L + 1e-9:
            if int(sess.get('seq') or 0) and u.get('recLim', True):
                self.op_log(conta, {'t': int(time.time()), 'aviso': 'A recuperação de $%.2f passaria do limite. Assumiu −$%.2f e voltou para a entrada inicial.' % (st, float(sess['perdaSeq']))})
                sess['seq'], sess['perdaSeq'], sess['over'], sess['mk'], sess['rck'] = 0, 0.0, None, None, None
                u['bcache'] = None
                st = self.stake(u, ct)
            if -float(sess['pl']) + st > L + 1e-9:
                tv['lim'] = False
                u['tipo_fim'] = 'stop'
                self.para(conta, u, '⛔ Proteção do limite: a próxima entrada ($%.2f) faria a perda passar do seu limite de $%.2f · resultado %s' % (st, L, _f(sess['pl'])))
                return True
        pz = _piso_deg(u, sess)
        if pz > 0:
            ult = int(sess.get('seq') or 0) >= n_t
            dgm = int(u.get('dgm') or 0)
            pl = float(sess['pl'])
            if dgm and not ult and (pl - st < -1e-9 or (not int(sess.get('seq') or 0) and pl <= pz + 1e-9)):
                tv['lim'] = False
                u['tipo_fim'] = 'trava'
                self.para(conta, u, '🪜 TRAVA EM DEGRAUS: parou e segurou o que tinha · a entrada de $%.2f não cabe no lucro da sessão (guardado +$%.2f) · resultado %s' % (st, pz, _f(pl)))
                return True
            if (not dgm or ult) and pl - st < pz - 1e-9:
                tv['lim'] = False
                u['tipo_fim'] = 'trava'
                self.para(conta, u, '🪜 TRAVA EM DEGRAUS: guardou +$%.2f · a próxima entrada ($%.2f) poderia descer abaixo disso · resultado %s' % (pz, st, _f(pl)))
                return True
        if u.get('saldo') is not None and st > float(u['saldo']) + 1e-9:
            self.para(conta, u, 'PARADO: saldo insuficiente para a entrada de $%.2f' % st)
            return True
        tv['lim'] = True
        prm = {'contract_type': ct['ct'], 'amount': st, 'basis': 'stake', 'currency': u.get('moeda') or 'USD', 'duration': int(u.get('dur') or 1), 'duration_unit': 't'}
        if ct.get('bar') is not None:
            prm['barrier'] = str(ct['bar'])
        prm[c.symkey] = s
        sess['ultEnt'] = time.time()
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
            self.op_log(conta, {'t': int(time.time()), 'aviso': 'A Deriv recusou a entrada: ' + msg[:120]})
            if 'rate' in msg.lower() or 'too many' in msg.lower():
                sess['pausaAte'] = time.time() + 30
                return True
            if u['erros'] >= 3 or 'balance' in msg.lower() or 'insufficient' in msg.lower():
                self.para(conta, u, 'PARADO: a Deriv recusou 3 entradas seguidas (%s)' % msg[:90])
            return True
        b = r.get('buy') or {}
        u['erros'] = 0
        try:
            k = float(b.get('payout')) / float(b.get('buy_price')) - 1
            if 0.01 < k < 20:
                PAYK[ck(ct)] = k
                u.setdefault('pay', {})[ck(ct)] = k
        except Exception:
            pass
        sess['mk'] = s
        if best.get('fonte') in ('cat', 'est'):
            sess['rck'] = ck(ct)
        u['ab'] = {'cid': b.get('contract_id'), 'st': float(b.get('buy_price') or st), 'mk': s, 'ct': ct['ct'], 'bar': ct.get('bar'), 'nome': ct['nome'],
                   't': time.time(), 'seq': int(sess.get('seq') or 0), 'fonte': best.get('fonte'), 'n': round(best['n'])}
        self.op_log(conta, {'t': int(time.time()), 'aviso': '🎯 Mira travada em %s · %s · %s%s · entrada $%.2f%s' % (
            NOME[s], ct['nome'], ('estratégia "%s"' % best['est']) if best.get('est') else 'leitura %d' % round(best['n']), (' · receita do catálogo (%s)' % best['rc']['nome']) if best.get('rc') else '', u['ab']['st'],
            (' · recuperação %d' % int(sess['seq'])) if int(sess.get('seq') or 0) else '')})
        self.fase(u, 'Operação aberta', '%s · %s · $%.2f' % (NOME[s], ct['nome'], u['ab']['st']))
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
        sess['pl'], sess['n'] = r2(float(sess['pl']) + pl), int(sess['n']) + 1
        sess['pk'] = max(float(sess.get('pk') or 0), float(sess['pl']))
        saiu = None
        try:
            v = q.get('exit_tick_display_value') or q.get('exit_tick') or q.get('sell_spot')
            if v is not None:
                saiu = dig(v, PIP.get(ab['mk']) if PIP.get(ab['mk']) is not None else 2)
        except Exception:
            pass
        self.dia(conta, pl)
        self.op_log(conta, {'t': int(time.time()), 'mk': ab['mk'], 'nome': NOME[ab['mk']], 'tipo': ab['nome'], 'st': ab['st'], 'pl': pl, 'cid': ab['cid'], 'g': ab['seq'], 'saiu': saiu})
        _extrato(conta, u.get('tipo'), ab['cid'], ab['mk'], ab['st'], pl, ab['nome'] + (' R%d' % ab['seq'] if ab['seq'] else ''))
        n_t = self.tent(u)
        if won:
            sess['w'] = int(sess['w']) + 1
            sess['streak'] = 0
            sess['seq'], sess['perdaSeq'], sess['over'], sess['mk'], sess['rck'] = 0, 0.0, None, None, None
            u['bcache'] = None
            if u.get('exec') == 'sombra':
                u['real'], u['simSeq'] = False, 0
            self.fase(u, 'WIN', '%s%s · +$%.2f' % (('saiu %d · ' % saiu) if saiu is not None else '', ab['nome'], pl))
        else:
            sess['seq'] = int(sess.get('seq') or 0) + 1
            sess['streak'] = int(sess.get('streak') or 0) + 1
            sess['perdaSeq'] = r2(float(sess.get('perdaSeq') or 0) + abs(pl))
            if u.get('apos') == 'inverter':
                sess['over'] = inverte(ct_de('%s|%s' % (ab['ct'], '' if ab.get('bar') is None else ab['bar'])))
            fim = sess['seq'] > n_t
            if u.get('ger') == 'ciclo' and not fim and sess['seq'] % (int(u.get('gal') or 2) + 1) == 0:
                self.op_log(conta, {'t': int(time.time()), 'aviso': '🔁 Ciclo %d perdido (−$%.2f): a recuperação continua no ciclo %d de %d.' % (sess['seq'] // (int(u.get('gal') or 2) + 1), sess['perdaSeq'], sess['seq'] // (int(u.get('gal') or 2) + 1) + 1, int(u.get('cic') or 1))})
                sess['pausaAte'] = time.time() + 3
            if fim or u.get('ger') == 'fixo':
                cicfim = u.get('ger') == 'ciclo' and u.get('cfim') == 'parar' and fim
                sess['seq'], sess['perdaSeq'], sess['over'], sess['mk'], sess['rck'] = 0, 0.0, None, None, None
                u['bcache'] = None
                if u.get('exec') == 'sombra':
                    u['real'], u['simSeq'] = False, 0
                if cicfim:
                    u['tipo_fim'] = 'stop'
                    self.para(conta, u, '⛔ Perdeu os %d ciclos de gale: o robô parou, como você escolheu · resultado %s' % (int(u.get('cic') or 1), _f(sess['pl'])))
                    return 'parou'
            if u.get('pausa', True) and sess['streak'] >= 3:
                sess['streak'] = 0
                sess['pausaAte'] = time.time() + 45
                self.op_log(conta, {'t': int(time.time()), 'aviso': 'Pausa de proteção: 3 perdas seguidas. O robô espera ~30 ticks.'})
            self.fase(u, 'LOSS', '%s%s · −$%.2f' % (('saiu %d · ' % saiu) if saiu is not None else '', ab['nome'], abs(pl)))
        pz = _deg_sobe(u, sess)
        if pz:
            self.op_log(conta, {'t': int(time.time()), 'aviso': '🪜 Degrau: o lucro chegou a +$%.2f · o Sniper guarda +$%.2f (não faz entrada que possa descer abaixo disso)' % (sess['pico'], pz)})
        W, L = float(u.get('meta') or 0), float(u.get('stop') or 0)
        if W > 0 and sess['pl'] >= W - 1e-9:
            u['tipo_fim'] = 'win'
            self.para(conta, u, '🎯 META BATIDA: %s em %d operações' % (_f(sess['pl']), sess['n']))
            return 'parou'
        if L > 0 and -sess['pl'] >= L - 1e-9:
            u['tipo_fim'] = 'stop'
            self.para(conta, u, '⛔ LIMITE DE PERDA de $%.2f atingido · resultado %s' % (L, _f(sess['pl'])))
            return 'parou'
        if float(sess.get('piso') or 0) > 0 and sess['pl'] <= float(sess['piso']) + 1e-9 and not int(u.get('dgm') or 0) and not int(sess.get('seq') or 0):
            u['tipo_fim'] = 'trava'
            self.para(conta, u, '🪜 TRAVA EM DEGRAUS: o lucro voltou até o degrau guardado (+$%.2f) · resultado %s' % (float(sess['piso']), _f(sess['pl'])))
            return 'parou'
        if u.get('trava') and W > 0 and sess['pk'] >= .5 * W and 0 < sess['pl'] <= .5 * sess['pk']:
            u['tipo_fim'] = 'trava'
            self.para(conta, u, '🔒 TRAVA DE LUCRO: parou para guardar o lucro que sobrou do pico de +$%.2f · resultado %s' % (sess['pk'], _f(sess['pl'])))
            return 'parou'
        if int(u.get('maxOps') or 0) > 0 and sess['n'] >= int(u['maxOps']):
            self.para(conta, u, 'Limite de %d operações · resultado %s' % (int(u['maxOps']), _f(sess['pl'])))
            return 'parou'
        return 'ok'


def _f(v):
    v = float(v or 0)
    return ('+' if v >= 0 else '−') + '$%.2f' % abs(v)


def register_nuvem_sniper(app):
    from flask import request, jsonify
    nv = NuvemSniper()

    def solta():
        EST['pausa'] = True
        try:
            if nv.kv.get(K_LIDER) == nv.eu:
                nv.kv.set(K_LIDER, '', ex=1)
        except Exception:
            pass
    atexit.register(solta)

    @app.before_request
    def _nsn_garante():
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

    @app.route('/api/nuvem-sniper/ligar', methods=['POST'])
    def _nsn_ligar():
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
            return jsonify({'ok': False, 'erro': 'o Sniper já está ligado na nuvem nesta conta'}), 400
        if ab0:
            return jsonify({'ok': False, 'erro': 'o Sniper está terminando a última operação. Espere alguns segundos e ligue de novo.'}), 400
        if str(info.get('tipo')) == 'real':
            nvp = _nivel_plano(str(d.get('token') or ''))
            if nvp is None:
                return jsonify({'ok': False, 'erro': 'não consegui confirmar o seu plano agora; tente de novo em instantes'}), 503
            if nvp < 2:
                return jsonify({'ok': False, 'erro': 'Na conta real o Alpha Sniper faz parte do plano Alpha Pro. Na demo é liberado.'}), 403
        stake = num(cf.get('stake'), 1, 0.35, 5000)
        meta, stop = num(cf.get('meta'), 0, 0, 1000000), num(cf.get('stop'), 0, 0, 1000000)
        if not (meta > 0 and stop > 0):
            return jsonify({'ok': False, 'erro': 'defina a meta e o limite de perda antes de ligar'}), 400
        if stake > stop:
            return jsonify({'ok': False, 'erro': 'a entrada é maior que o limite de perda'}), 400
        dgp = int(num(cf.get('dgp'), 0, 0, 100))
        u = {'conta': conta, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'], 'parado': '', 't_lig': int(time.time()),
             'mk': ch(cf.get('mk'), MERC, '1HZ10V'), 'modo': ch(cf.get('modo'), ('ou', 'pi', 'md'), 'ou'), 'side': ch(cf.get('side'), ('over', 'under'), 'over'),
             'bar': int(num(cf.get('bar'), 4, 0, 9)), 'linhaIA': bool(cf.get('linhaIA')), 'pi': ch(cf.get('pi'), ('par', 'impar', 'ia'), 'par'),
             'md': ch(cf.get('md'), ('diff', 'match'), 'diff'), 'mdD': int(num(cf.get('mdD'), 7, 0, 9)), 'leit': ch(cf.get('leit'), ('combo', 'freq', 'pulso', 'janelas', 'manual'), 'combo'),
             'rigor': ch(cf.get('rigor'), ('leve', 'medio', 'forte'), 'medio'), 'exec': ch(cf.get('exec'), ('direto', 'sombra'), 'direto'),
             'sbN': int(num(cf.get('sbN'), 3, 1, 10)), 'sbM': ch(cf.get('sbM'), ('loss', 'win'), 'loss'), 'dur': int(ch(int(num(cf.get('dur'), 1, 1, 10)), (1, 2, 3, 5), 1)),
             'stake': stake, 'meta': meta, 'stop': stop, 'mult': num(cf.get('mult'), 1, 1, 3), 'ger': ch(cf.get('ger'), ('fixo', 'suave', 'agressivo', 'livre', 'ciclo'), 'suave'),
             'gal': int(num(cf.get('gal'), 2, 0, 6)), 'cic': int(num(cf.get('cic'), 2, 1, 5)), 'cfim': ch(cf.get('cfim'), ('reset', 'parar'), 'reset'),
             'apos': ch(cf.get('apos'), ('manter', 'inverter', 'ia'), 'manter'), 'auto': bool(cf.get('auto')), 'trava': bool(cf.get('trava', True)),
             'pausa': bool(cf.get('pausa', True)), 'recLim': bool(cf.get('recLim', True)), 'intv': int(num(cf.get('intv'), 1, 1, 10)),
             'maxOps': int(num(cf.get('maxOps'), 0, 0, 500)), 'tmp': int(num(cf.get('tmp'), 0, 0, 600)),
             'pct': num(cf.get('pct'), 0, 0, 20), 'pmax': num(cf.get('pmax'), 0, 0, 100000), 'conf': int(num(cf.get('conf'), 0, 0, 5)),
             'D': num(cf.get('D'), 0, 0, 100000), 'dgp': dgp if dgp in (30, 50, 70, 80) else 0, 'dgm': 1 if str(cf.get('dgm')) in ('1', 'ultimo') else 0,
             'rcm': ch(cf.get('rcm'), ('fixa', 'misto', 'auto'), 'fixa'), 'qt': int(ch(int(num(cf.get('qt'), 0, 0, 80)), (0, 55, 60, 65), 0)),
             'sess': {'pl': 0.0, 'n': 0, 'w': 0, 'pk': 0.0, 'seq': 0, 'perdaSeq': 0.0, 'streak': 0}, 'erros': 0, 'fase': 'ligando', 'fase2': '',
             'saldo': float(info['saldo']) if info.get('saldo') is not None else None, 'real': False, 'simSeq': 0, 'simW': 0, 'simL': 0, 'simAb': None,
             'trav': {}, 'mira': None, 'tipo_fim': ''}
        u['fonte'] = ch(cf.get('fonte'), ('sniper', 'est', 'duas'), 'sniper')   # SNIPER-EST-V1
        u['ests'] = [e for e in le_ests(cf.get('ests')) if e.get('on')] if u['fonte'] != 'sniper' else []
        if u['fonte'] != 'sniper' and not u['ests']:
            return jsonify({'ok': False, 'erro': 'ligue pelo menos uma estratégia em "Minhas estratégias" (ou escolha a fonte Leitura do Sniper)'}), 400
        if u['ests']:
            poe_ests(u['ests'], 86400)
            EST['quer_cat'] = time.time()
        for k, v in (u0.get('pay') or {}).items():
            PAYK.setdefault(k, v)
        u['pay'] = u0.get('pay') or {}
        nv.salva(conta, u)
        nv.kv.set(P + 'pmot:' + conta, '', ex=60)
        nv.liga(conta, True)
        Ls = nv.lista()
        if conta not in Ls:
            Ls.append(conta)
            nv.kv.jset(K_LISTA, Ls)
        if u['rcm'] != 'fixa':
            EST['quer_cat'] = time.time()
        nv.garante()
        c0 = candidatos(u)[0]
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '🤖 SNIPER LIGADO NA NUVEM · conta %s · %s · %s · leitura %s/%s · entrada $%.2f · meta $%.2f · limite $%.2f%s%s%s' % (
            info['tipo'].upper(), 'caça os 10 mercados' if u['auto'] else NOME[u['mk']], 'IA escolhe a linha' if (u['modo'] == 'ou' and u['linhaIA']) else c0['nome'],
            u['leit'], u['rigor'], stake, meta, stop, ' · 🪜 degrau $%.2f' % u['D'] if u['D'] > 0 else '',
            {'misto': ' · 🧪 catálogo + fixa', 'auto': ' · 🧪 só catálogo'}.get(u['rcm'], ''), ' · quente %d%%' % u['qt'] if u['qt'] else '')})
        if u['ests']:
            nv.op_log(conta, {'t': int(time.time()), 'aviso': '🎯 %s: %s' % ('Só as suas estratégias' if u['fonte'] == 'est' else 'Suas estratégias + a leitura do Sniper', ' · '.join(e['nome'] for e in u['ests'])[:300])})
        return jsonify({'ok': True, 'cfg': publico(u)})

    @app.route('/api/nuvem-sniper/desligar', methods=['POST'])
    def _nsn_desligar():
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
            try:   # SNIPER-HIST-V1
                ss = u.get('sess') or {}
                H = nv.kv.jget(P + 'hist:' + conta, []) or []
                H.insert(0, {'t_lig': int(u.get('t_lig') or 0), 't_parou': int(u['t_parou']), 'pl': r2(ss.get('pl') or 0), 'n': int(ss.get('n') or 0), 'w': int(ss.get('w') or 0), 'm': mot})
                nv.kv.jset(P + 'hist:' + conta, H[:60], ex=86400 * 30)
            except Exception:
                pass
        nv.op_log(conta, {'t': int(time.time()), 'aviso': 'SNIPER ENCERRADO por você'})
        return jsonify({'ok': True})

    @app.route('/api/nuvem-sniper/catalogo', methods=['POST'])
    def _nsn_catalogo():   # SNIPER-CATEST-V1
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        EST['quer_cat'] = time.time()
        nv.kv.set(P + 'quer', str(int(time.time())), ex=900)
        nv.garante()
        mk = d.get('mk') if d.get('mk') in MERC else 'todos'
        fam = d.get('fam') if d.get('fam') in ('pi', 'ou', 'md') else 'todas'
        r = cat_est(mk, fam)
        if not r['ticks']:
            return jsonify({'ok': True, 'itens': [], 'lendo': True})
        return jsonify(dict(r, ok=True))

    @app.route('/api/nuvem-sniper/limpar', methods=['POST'])
    def _nsn_limpar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        nv.kv.jset(P + 'ops:' + str(d['conta']), [], ex=86400 * 30)
        return jsonify({'ok': True})

    @app.route('/api/nuvem-sniper/estado', methods=['POST'])
    def _nsn_estado():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        u = nv.cfg(conta)
        if u:
            u['ligado'] = nv.ligado(conta)
        if d.get('cat'):   # a página mostra o catálogo: o motor liga a leitura dos mercados e o catálogo
            EST['quer_cat'] = time.time()
            nv.kv.set(P + 'quer', str(int(time.time())), ex=900)
            nv.garante()
        ee = le_ests(d.get('ests'))   # SNIPER-EST-V1: o histórico das suas estratégias (e da que está sendo montada)
        pv = le_ests([d.get('prev')]) if d.get('prev') else []
        if ee or pv:
            EST['quer_cat'] = time.time()
            nv.kv.set(P + 'quer', str(int(time.time())), ex=900)
            nv.garante()
            poe_ests(ee + pv)
        est = est_stats_cache(pv + ee)
        mt = float(nv.kv.get(K_MOTOR) or 0)
        h = nv.kv.get(P + 'hb:' + conta)
        return jsonify({'ok': True, 'versao': VERSAO, 'hist': nv.kv.jget(P + 'hist:' + conta, []) or [], 'est': est, 'prev': est.get(pv[0]['k']) if pv else None, 'cfg': publico(u) if u else None, 'ops': (nv.kv.jget(P + 'ops:' + conta, []) or [])[:int(num(d.get('n'), 60, 1, 200))],
                        'cat': nv.kv.jget(P + 'cat', {}) or {}, 'motor': time.time() - mt < 60,
                        'robo_idade': int(time.time() - float(h)) if h else None,
                        'saldo': (u.get('saldo') if (u and u.get('ligado') and u.get('saldo') is not None) else info.get('saldo'))})

    @app.route('/api/admin/nuvem-sniper', methods=['GET'])
    def _nsn_admin():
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
