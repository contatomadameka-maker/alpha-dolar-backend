# -*- coding: utf-8 -*-
"""NUVEM-CACADOR-V1 — Alpha Caçador de Padrões (na nuvem): monta o catálogo sozinho, escolhe o "padrão da vez" e troca depois de 1–2 LOSS.

- lê os 10 mercados Volatility (histórico de 5000 ticks + ao vivo);
- cria os padrões sozinho: 1–6 par/ímpar, 2–6 acima/abaixo, último dígito, os 2 últimos dígitos, 1–5 subidas/quedas
  e "3 movimentos + 2 dígitos" (o estilo "3 desceu · 8 9");
- só aprova com amostra mínima e acerto alto NAS DUAS metades do catálogo (antiga e nova), e depois AO VIVO sem dinheiro;
- nota = acerto mínimo provável (Wilson 95%), não o % bruto: "100% em 3" fica com nota baixa;
- opera só o PADRÃO DA VEZ; depois de N LOSS (1, 2 ou 3, você escolhe) ele vai para a quarentena (30 min) e entra o próximo da fila;
- gestão, meta, limite estrito e trava em degraus iguais ao Prisma.

Rotas: POST /api/nuvem-cacador/ligar|desligar|estado|zerar {token, conta[, cfg]} · GET /api/admin/nuvem-cacador (X-Admin-Token)
"""
import os, json, time, math, uuid, threading, atexit, hashlib
from datetime import datetime, timedelta, timezone

try:
    from nuvem_digitos import KV, Conexao, contas_do_token, _nivel_plano, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, Conexao, contas_do_token, _nivel_plano, log as _log   # noqa

VERSAO = 'NUVEM-CACADOR-V3.0'   # V3.0 CACADOR-V3: mesa de padrões (até 5 prontos), prova antes de cada entrada (catálogo e ao vivo acima do empate real, quente nas últimas 10), confluência opcional, sem Prisma
_V20 = 'NUVEM-CACADOR-V2.0'   # V2.0 CACADOR-V2: busca curta com muita amostra, entra depois de N LOSS pelo catálogo, quente agora, minhas estratégias do Prisma, lapidado monta sequências igual ao Prisma
_V1 = 'NUVEM-CACADOR-V1.2'   # V1.2 CACADOR-LAPIDADO-V1: rigor 'Lapidado' (base + condições até perto de 100%, testado fora da montagem) · V1.1 CACADOR-TROCA-V2: cada LOSS conta para a troca, também no meio da recuperação (o gale segue no padrão novo)
MERC = ['R_10', 'R_25', 'R_50', 'R_75', 'R_100', '1HZ10V', '1HZ25V', '1HZ50V', '1HZ75V', '1HZ100V']
NOME = {'R_10': 'Vol 10', 'R_25': 'Vol 25', 'R_50': 'Vol 50', 'R_75': 'Vol 75', 'R_100': 'Vol 100', '1HZ10V': 'Vol 10 (1s)',
        '1HZ25V': 'Vol 25 (1s)', '1HZ50V': 'Vol 50 (1s)', '1HZ75V': 'Vol 75 (1s)', '1HZ100V': 'Vol 100 (1s)'}
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
P = 'nuvem_cac:'
K_LISTA, K_LIDER, K_MOTOR, K_DV = P + 'lista', P + 'lider', P + 'motor', P + 'dv'
BRT = timezone(timedelta(hours=-3))
TIPOS = {'EVEN': ('PAR', 'pi', 'DIGITEVEN', None), 'ODD': ('ÍMPAR', 'pi', 'DIGITODD', None),
         'OVER': ('ACIMA DE 4', 'ou', 'DIGITOVER', '4'), 'UNDER': ('ABAIXO DE 5', 'ou', 'DIGITUNDER', '5'),
         'RISE': ('SOBE', 'rf', 'CALL', None), 'FALL': ('DESCE', 'rf', 'PUT', None)}
RIG = {'normal': {'nIn': 25, 'pIn': .60, 'nOut': 15, 'pOut': .57, 'nVivo': 8, 'pVivo': .56},
       'alto': {'nIn': 30, 'pIn': .62, 'nOut': 20, 'pOut': .58, 'nVivo': 10, 'pVivo': .57},
       'max': {'nIn': 40, 'pIn': .64, 'nOut': 25, 'pOut': .60, 'nVivo': 15, 'pVivo': .58},
       'lap': {'nIn': 30, 'pIn': .64, 'nOut': 15, 'pOut': .56, 'nVivo': 8, 'pVivo': .56},   # CACADOR-V2: o lapidado agora monta sequências tick a tick (igual ao Prisma)
       'c100': {'nIn': 55, 'pIn': .555, 'nOut': 30, 'pOut': .53, 'nVivo': 10, 'pVivo': .55, 'amin': 100, 'curto': 4},   # CACADOR-V2: só padrões curtos (até 4 condições) com muita amostra
       'c150': {'nIn': 83, 'pIn': .56, 'nOut': 45, 'pOut': .54, 'nVivo': 10, 'pVivo': .55, 'amin': 150, 'curto': 4},
       'c200': {'nIn': 110, 'pIn': .58, 'nOut': 60, 'pOut': .555, 'nVivo': 10, 'pVivo': .55, 'amin': 200, 'curto': 4},
       'u': {'nIn': 0, 'pIn': 0, 'nOut': 0, 'pOut': 0, 'nVivo': 0, 'pVivo': 0}}   # CACADOR-V2: as estratégias da pessoa (montadas no Prisma)
RIGS_OK = ('normal', 'alto', 'max', 'lap', 'c100', 'c150', 'c200')
QUAR = 1800   # o padrão que perdeu N vezes fica 30 min fora
CALMO = {'calmo': {'tr': 40, 'ac': 3, 'it': 20, 'pp': 2, 'pm': 3}, 'normal': {'tr': 50, 'ac': 2, 'it': 10, 'pp': 3, 'pm': 2},
         'rapido': {'tr': 60, 'ac': 1, 'it': 4, 'pp': 0, 'pm': 1}}
MIN_T, MAX_T = 1500, 5000

# mercados (no processo): preços, hora e dígitos
MK = {s: {'px': [], 'ep': [], 'dg': [], 'pip': None, 'hist': 0, 'cnt': None, 'tchg': 0.0, 'tlt': 0.0} for s in MERC}
PADS = {r: {s: [] for s in MERC} for r in RIG}   # padrões aprovados por rigor
DV = {r: {} for r in RIG}                         # validação ao vivo por rigor: id -> {n, w, sw, sl, desde}
EST = {'pausa': False, 'ws': '', 'ticks': 0, 'testados': 0, 'rigs': set(['alto']), 'an': 0}
LK = threading.RLock()


def log(*a):
    _log('[Caçador]', *a)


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
        _ex(conta, tipo, cid, sym, stake, pl, 'cacador', 'Alpha Caçador', tp)
    except Exception as e:
        log('extrato', str(e)[:120])


# ---------------- o motor de padrões (igual à página) ----------------
def ctx(dg, px, n):
    """os padrões que acabaram de aparecer no tick n (do mais curto ao mais raro)"""
    a = []
    for o in range(1, 7):
        if n - o + 1 < 0:
            break
        a.append('P' + ''.join('I' if dg[i] % 2 else 'P' for i in range(n - o + 1, n + 1)))
    for o in range(2, 7):
        if n - o + 1 < 0:
            break
        a.append('A' + ''.join('A' if dg[i] > 4 else 'B' for i in range(n - o + 1, n + 1)))
    a.append('D%d' % dg[n])
    if n >= 1:
        a.append('E%d%d' % (dg[n - 1], dg[n]))
    s = ''
    for o in range(5):
        c = n - o
        if c < 1:
            break
        l = px[c] - px[c - 1]
        s = ('S' if l > 0 else 'C' if l < 0 else '=') + s
        a.append('R' + s)
        if o == 2 and n >= 1:
            a.append('M%s|%d%d' % (s, dg[n - 1], dg[n]))
    return a


def _seq(t, nomes):
    if len(set(t)) == 1:
        return '%d %s' % (len(t), nomes[t[0]][1] if len(t) > 1 else nomes[t[0]][0])
    return ' · '.join(nomes[x][0] for x in t)


def nome_ctx(c):
    """o padrão em português (igual ao que a pessoa monta no catalogador)"""
    if c[:1] == 'U':   # CACADOR-V2: sequência tick a tick (igual ao Prisma)
        q, esp = u_parse(c)
        return ' · '.join(TOKN.get(x, 'dígito ' + x) for x in q) + (' · espera %d tick(s)' % esp if esp else '')
    if '&' in c:   # CACADOR-LAPIDADO-V1
        return ' + '.join(nome_ctx(x) for x in c.split('&'))
    k, t = c[0], c[1:]
    if k == 'P':
        return _seq(t, {'P': ('par', 'pares seguidos'), 'I': ('ímpar', 'ímpares seguidos')})
    if k == 'A':
        return _seq(t, {'A': ('acima de 4', 'acima de 4 seguidos'), 'B': ('abaixo de 5', 'abaixo de 5 seguidos')})
    if k == 'D':
        return 'último dígito ' + t
    if k == 'E':
        return 'dígitos %s e %s' % (t[0], t[1])
    mv = {'S': ('subiu', 'subidas seguidas'), 'C': ('desceu', 'quedas seguidas'), '=': ('igual', 'iguais seguidos')}
    if k == 'R':
        return _seq(t, mv)
    if k == 'M':
        r, d = t.split('|')
        return '%s · dígitos %s %s' % (_seq(r, mv), d[0], d[1])
    return c


def wil(w, n, z=1.96):
    """acerto mínimo provável (Wilson 95%)"""
    if n <= 0:
        return 0.0
    p = w / float(n)
    return (p + z * z / (2 * n) - z * math.sqrt(p * (1 - p) / n + z * z / (4.0 * n * n))) / (1 + z * z / n)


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
        if E.get('curto') and (c[0] == 'M' or nconds(c) > E['curto']):   # CACADOR-V2
            continue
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
            if E.get('amin') and i + sB < E['amin']:   # CACADOR-V2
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
            sc = wil(n.get(o, 0) + a.get(o, 0) + t['w'], i + sB + t['n'])   # CACADOR: nota = acerto mínimo provável (catálogo + ao vivo)
            R.append({'id': pid, 's': s, 'mk': NOME[s], 'c': c, 't': o, 'pA': round(pa, 4), 'nA': i, 'pB': round(pb, 4), 'nB': sB, 'st': st, 'sc': round(sc, 4), 'rg': rig})
    R.sort(key=lambda x: (0 if x['st'] == 'pronto' else 1, -x['sc']))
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
    T, CX = None, {}
    for r in list(EST['rigs']):
        if r == 'lap':   # CACADOR-V2: o lapidado monta sequências tick a tick, no máximo 1x por minuto por mercado
            if time.time() - LAP_T.get(s, 0) > 60:
                LAP_T[s] = time.time()
                T = T or toks(dg, px)
                PADS[r][s] = pads_lap2(s, dg, px, T)
                auto_h(dg, px, PADS[r][s], T, CX)
            continue
        if r == 'u':   # CACADOR-V2: as estratégias que a pessoa montou no Prisma
            T = T or toks(dg, px)
            PADS[r][s] = pads_u(s, dg, px, T)
            auto_h(dg, px, PADS[r][s], T, CX)
            continue
        PADS[r][s] = pads_rig(s, cnt, r)
        auto_h(dg, px, PADS[r][s], None, CX)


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
                if not ativo(p, dg, px, idx, o):   # CACADOR-V2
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
                v['r'] = (str(v.get('r') or '') + ('1' if a[p['t']] else '0'))[-20:]   # CACADOR-V2: as últimas 20 aparições ao vivo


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



# ---------------- CACADOR-LAPIDADO-V1: padrões lapidados (base + condições até chegar perto de 100%) ----------------
LAP_T = {}   # mercado -> última vez que lapidou (pesado: no máximo 1x por minuto)


def tem(c, o):
    """o padrão (simples ou lapidado 'base&extra&extra') está no contexto o?"""
    if '&' not in c:
        return c in o
    return all(x in o for x in c.split('&'))


# ---------------- CACADOR-V2 ----------------
TOKS = 'PIABSD0123456789'
TOKN = {'P': 'par', 'I': 'ímpar', 'A': 'acima', 'B': 'abaixo', 'S': 'subiu', 'D': 'desceu'}
ESTS = {}   # estratégias da pessoa (do Prisma) que algum robô/página está usando: chave -> {c, t, mk, nome, ate}


def nconds(c):
    """quantas condições o padrão tem (para a busca curta)"""
    k, t = c[0], c[1:]
    if k in ('P', 'A', 'R'):
        return len(t)
    if k == 'D':
        return 1
    if k == 'E':
        return 2
    return 9


def u_parse(c):
    q, esp = c[1:], 0
    if '~' in q:
        q, e = q.split('~', 1)
        try:
            esp = int(e)
        except Exception:
            esp = 0
    return q, esp


def toks(dg, px):
    """o que cada tick é, nos símbolos do Prisma: P/I, A/B, o dígito e S/D (subiu/desceu)"""
    T = []
    for i, d in enumerate(dg):
        s = set(('P' if d % 2 == 0 else 'I', 'A' if d >= 5 else 'B', str(d)))
        if i >= 1:
            r = px[i] - px[i - 1]
            if r > 0:
                s.add('S')
            elif r < 0:
                s.add('D')
        T.append(s)
    return T


def _casa1(tok, dg, px, i):
    if i < 0 or i >= len(dg):
        return False
    if tok in ('S', 'D'):
        if i < 1:
            return False
        r = px[i] - px[i - 1]
        return r > 0 if tok == 'S' else r < 0
    d = dg[i]
    return d % 2 == 0 if tok == 'P' else d % 2 == 1 if tok == 'I' else d >= 5 if tok == 'A' else d <= 4 if tok == 'B' else d == int(tok)


def bate_u(c, dg, px, n, T=None):
    """a sequência (do mais antigo ao mais novo) terminou no tick n - espera, e a decisão é no tick n (igual ao Prisma)"""
    q, esp = u_parse(c)
    fim = n - esp
    k = len(q)
    if fim - k + 1 < 0 or not k:
        return False
    if T is not None:
        for j in range(k):
            if q[j] not in T[fim - k + 1 + j]:
                return False
        return True
    for j in range(k):
        if not _casa1(q[j], dg, px, fim - k + 1 + j):
            return False
    return True


def ativo(p, dg, px, n, o=None):
    """o padrão apareceu agora (decisão no tick n)?"""
    c = p['c']
    if c[:1] == 'U':
        return bate_u(c, dg, px, n)
    if o is None:
        o = set(ctx(dg, px, n))
    return tem(c, o)


def quente(v):
    """acerto nas últimas aparições ao vivo (0 se ainda não tem 10)"""
    r = str((v or {}).get('r') or '')
    if len(r) < 10:
        return 0
    return round(100.0 * r.count('1') / len(r))


def auto_h(dg, px, L, T, CX=None):
    """CACADOR-V2: no catálogo, como o padrão foi depois de 1 LOSS e depois de 2 LOSS seguidos dele.
    Se entrar depois do LOSS foi claramente melhor (com amostra), marca h = 1 ou 2."""
    if not L:
        return
    simples, outros = {}, []
    for p in L:
        if p['c'][:1] == 'U' or '&' in p['c']:
            outros.append(p)
        else:
            simples.setdefault(p['c'], []).append(p)
    H = {p['id']: [] for p in L}
    a = len(dg)
    CX = {} if CX is None else CX
    for o in range(6, a - 2):
        x = CX.get(o)
        if x is None:
            m = saida(dg, px, o)
            x = CX[o] = (m, ctx(dg, px, o) if m else None)
        m = x[0]
        if not m:
            continue
        if simples:
            for c in x[1]:
                for p in simples.get(c, ()):
                    if p['t'] in m:
                        H[p['id']].append(1 if m[p['t']] else 0)
        if outros:
            cs = None
            for p in outros:
                if p['t'] not in m:
                    continue
                if p['c'][:1] == 'U':
                    ok = bate_u(p['c'], dg, px, o, T)
                else:
                    cs = cs or set(x[1])
                    ok = tem(p['c'], cs)
                if ok:
                    H[p['id']].append(1 if m[p['t']] else 0)
    for p in L:
        h = H[p['id']]
        n0 = len(h)
        if n0 < 20:
            p['h'], p['p1'], p['n1'], p['p2'], p['n2'] = 0, 0, 0, 0, 0
            continue
        p0 = sum(h) / float(n0)
        n1 = w1 = n2 = w2_ = 0
        for i in range(1, n0):
            if h[i - 1] == 0:
                n1 += 1
                w1 += h[i]
                if i >= 2 and h[i - 2] == 0:
                    n2 += 1
                    w2_ += h[i]
        p1 = w1 / float(n1) if n1 else 0
        p2 = w2_ / float(n2) if n2 else 0
        hh = 0
        if n2 >= 25 and p2 >= p0 + .03 and p2 >= p1:
            hh = 2
        elif n1 >= 40 and p1 >= p0 + .03:
            hh = 1
        p['h'], p['p0'], p['p1'], p['n1'], p['p2'], p['n2'] = hh, round(p0, 4), round(p1, 4), n1, round(p2, 4), n2


def pads_u(s, dg, px, T):
    """CACADOR-V2: as estratégias que a pessoa montou no Prisma, com o catálogo deste mercado (60% / 40%) e o ao vivo"""
    agora, D = time.time(), DV['u']
    for k in [k for k, e in ESTS.items() if e['ate'] < agora]:
        ESTS.pop(k, None)
    a = len(dg)
    h = int(math.floor(.6 * a))
    R, vistos = [], set()
    for e in list(ESTS.values()):
        if e['mk'] not in ('todos', s):
            continue
        c, t = e['c'], e['t']
        pid = s + '|' + c + '|' + t
        if pid in vistos:
            continue
        vistos.add(pid)
        nA = wA = nB = wB = 0
        for o in range(6, a - 2):
            if not bate_u(c, dg, px, o, T):
                continue
            m = saida(dg, px, o)
            if not m or t not in m:
                continue
            if o < h:
                nA += 1
                wA += 1 if m[t] else 0
            else:
                nB += 1
                wB += 1 if m[t] else 0
        tv = D.get(pid)
        if not tv:
            tv = D[pid] = {'n': 0, 'w': 0, 'sw': 0, 'sl': 0, 'desde': agora}
        sc = wil(wA + wB + tv['w'], nA + nB + tv['n'])
        R.append({'id': pid, 's': s, 'mk': NOME[s], 'c': c, 't': t, 'pA': round(wA / float(nA), 4) if nA else 0, 'nA': nA,
                  'pB': round(wB / float(nB), 4) if nB else 0, 'nB': nB, 'st': 'pronto', 'sc': round(sc, 4), 'rg': 'u', 'u': 1,
                  'k': c + '|' + t, 'nome_u': e['nome'], 'q': list(u_parse(c)[0])})
    R.sort(key=lambda x: -x['sc'])
    return R


def pads_lap2(s, dg, px, T):
    """CACADOR-V2: o lapidado monta sozinho sequências tick a tick igual às do Prisma (par, ímpar, acima, abaixo, subiu, desceu, dígito),
    até 6 ticks. Monta na metade antiga (60%) escolhendo o tick que mais melhora o acerto mínimo provável (com pelo menos 30 aparições),
    depois TESTA na metade nova (que ele não viu) e AO VIVO. Só fica o que continua acertando fora da montagem."""
    E = RIG['lap']
    a = len(dg)
    h = int(math.floor(.6 * a))
    outs = {}
    for o in range(6, a - 2):
        m = saida(dg, px, o)
        if m:
            outs[o] = m
    oA = [o for o in outs if o < h]
    oB = [o for o in outs if o >= h]

    def nota(L):
        N, W = {}, {}
        for o in L:
            for t, v in outs[o].items():
                N[t] = N.get(t, 0) + 1
                if v:
                    W[t] = W.get(t, 0) + 1
        best = None
        for t, n in N.items():
            if n >= E['nIn']:
                sc = wil(W.get(t, 0), n)
                if best is None or sc > best[0]:
                    best = (sc, t, n, W.get(t, 0))
        return best

    beam = [((x,), [o for o in oA if x in T[o]]) for x in TOKS]
    cand = {}
    for prof in range(1, 7):
        av = []
        for q, L in beam:
            if len(L) < E['nIn']:
                continue
            b = nota(L)
            if not b:
                continue
            av.append((b[0], q, L))
            if b[2] and b[3] / float(b[2]) >= E['pIn']:
                cand[(q, b[1])] = (b[0], b[2], b[3])
        if prof == 6 or not av:
            break
        av.sort(key=lambda x: -x[0])
        beam = []
        for sc, q, L in av[:36]:
            k = len(q)
            for x in TOKS:
                L2 = [o for o in L if o - k >= 0 and x in T[o - k]]
                if len(L2) >= E['nIn']:
                    beam.append(((x,) + q, L2))
    R, agora, D = [], time.time(), DV['lap']
    for (q, t), (sc, nA, wA) in sorted(cand.items(), key=lambda kv: -kv[1][0])[:60]:
        c = 'U' + ''.join(q)
        nB = wB = 0
        for o in oB:
            if t in outs[o] and bate_u(c, dg, px, o, T):
                nB += 1
                wB += 1 if outs[o][t] else 0
        pb = wB / float(nB) if nB else 0
        if nB < E['nOut'] or pb < E['pOut']:
            continue
        pid = s + '|' + c + '|' + t
        tv = D.get(pid)
        if tv and tv['n'] >= E['nVivo'] and tv['w'] / float(tv['n']) < E['pVivo'] and agora - tv['desde'] > 1800:
            tv = None
        if not tv:
            tv = D[pid] = {'n': 0, 'w': 0, 'sw': 0, 'sl': 0, 'desde': agora}
        vp = tv['w'] / float(tv['n']) if tv['n'] else 0
        st = ('pronto' if vp >= E['pVivo'] else 'reprovado') if tv['n'] >= E['nVivo'] else 'vivo'
        if st == 'reprovado':
            continue
        R.append({'id': pid, 's': s, 'mk': NOME[s], 'c': c, 't': t, 'pA': round(wA / float(nA), 4), 'nA': nA, 'pB': round(pb, 4), 'nB': nB, 'st': st,
                  'sc': round(wil(wA + wB + tv['w'], nA + nB + tv['n']), 4), 'lap': 2, 'rg': 'lap', 'q': list(q)})
    R.sort(key=lambda x: (0 if x['st'] == 'pronto' else 1, -x['sc']))
    return R[:15]


def le_ests(L):
    """as estratégias que vieram da página (formato do Prisma)"""
    out = []
    for e in (L if isinstance(L, list) else [])[:30]:
        if not isinstance(e, dict):
            continue
        seq = [str(x) for x in (e.get('seq') or [])][:8]
        ent = str(e.get('ent') or '')
        if not seq or ent not in TIPOS or any(x not in TOKS or len(x) != 1 for x in seq):
            continue
        try:
            esp = max(0, min(5, int(float(e.get('esp') or 0))))
        except Exception:
            esp = 0
        mk = e.get('mk') if e.get('mk') in MERC else 'todos'
        c = 'U' + ''.join(seq) + ('~%d' % esp if esp else '')
        out.append({'k': c + '|' + ent, 'c': c, 't': ent, 'mk': mk, 'nome': str(e.get('nome') or 'minha estratégia')[:40]})
    return out


def poe_ests(L, seg=600):
    agora = time.time()
    for e in L or []:
        ESTS[e['k'] + '@' + e['mk']] = {'c': e['c'], 't': e['t'], 'mk': e['mk'], 'nome': e['nome'], 'ate': agora + seg}
    if len(ESTS) > 300:
        for k in sorted(ESTS, key=lambda k: ESTS[k]['ate'])[:len(ESTS) - 300]:
            ESTS.pop(k, None)


def fila_de(rig, ct, mks, fonte, ests, quar=None, qt=0, manter=None):
    """CACADOR-V2: os padrões prontos que o robô pode usar (catálogo e/ou minhas estratégias), já filtrados pelo 'quente agora'"""
    quar = quar or {}
    mks = mks or MERC
    L = []
    if fonte != 'u':
        L += [p for m in MERC if m in mks for p in PADS[rig][m] if p['st'] == 'pronto' and TIPOS[p['t']][1] in ct and p['id'] not in quar]
    if fonte != 'cat':
        ok = {}
        for e in ests or []:
            ok.setdefault(e['k'], set()).add(e['mk'])
        L += [p for m in MERC if m in mks for p in PADS['u'][m] if p.get('k') in ok and ('todos' in ok[p['k']] or m in ok[p['k']]) and p['id'] not in quar]
    if qt:
        L = [p for p in L if quente(DV[p.get('rg') or rig].get(p['id'])) >= (qt - 5 if p['id'] == manter else qt)]
    return L


def pads_lap(s, dg, px):
    """monta na metade antiga (60%): pega os padrões de base com alguma vantagem e vai somando a condição que mais melhora
    (último dígito, 2 dígitos, movimentos, sequência mais longa...) até 100% ou até não melhorar mais;
    depois TESTA na metade nova (que ele não viu) e AO VIVO. Só fica o que continua acertando fora da montagem."""
    E = RIG['lap']
    a = len(dg)
    h = int(math.floor(.6 * a))
    fs, outs, occA, occB = {}, {}, {}, {}
    for o in range(3, a - 2):
        m = saida(dg, px, o)
        if not m:
            continue
        cs = ctx(dg, px, o)
        fs[o], outs[o] = set(cs), m
        T = occA if o < h else occB
        for c in cs:
            T.setdefault(c, []).append(o)
    cands = []
    for c, L in occA.items():
        if not (60 <= len(L) <= 1200):
            continue
        for t in TIPOS:
            idx = [o for o in L if t in outs[o]]
            n = len(idx)
            if n < 60:
                continue
            w = sum(1 for o in idx if outs[o][t])
            if w / float(n) >= .52:
                cands.append((w / float(n), c, t, idx))
    cands.sort(key=lambda x: -x[0])
    R, vistos, agora, D = [], set(), time.time(), DV['lap']
    for p0, c, t, cur in cands[:24]:
        parts = [c]
        for _ in range(3):
            cnt = {}
            for o in cur:
                v = 1 if outs[o][t] else 0
                for f in fs[o]:
                    if f in parts:
                        continue
                    x = cnt.get(f)
                    if x is None:
                        x = cnt[f] = [0, 0]
                    x[0] += 1
                    x[1] += v
            wc = sum(1 for o in cur if outs[o][t])
            best, bsc = None, wil(wc, len(cur))
            for f, (n, w) in cnt.items():
                if n < E['nIn'] or n == len(cur):
                    continue
                sc = wil(w, n) + (0.02 if w == n else 0)
                if sc > bsc + 0.005:
                    best, bsc = f, sc
            if not best:
                break
            parts.append(best)
            cur = [o for o in cur if best in fs[o]]
            if all(outs[o][t] for o in cur):
                break
        if len(parts) < 2:
            continue
        nA = len(cur)
        wA = sum(1 for o in cur if outs[o][t])
        pa = wA / float(nA) if nA else 0
        if nA < E['nIn'] or pa < E['pIn']:
            continue
        cc = '&'.join(parts)
        pid = s + '|' + cc + '|' + t
        if pid in vistos:
            continue
        vistos.add(pid)
        bL = [o for o in occB.get(c, []) if t in outs[o] and all(x in fs[o] for x in parts)]
        nB = len(bL)
        wB = sum(1 for o in bL if outs[o][t])
        pb = wB / float(nB) if nB else 0
        if nB < E['nOut'] or pb < E['pOut']:
            continue
        tv = D.get(pid)
        if tv and tv['n'] >= E['nVivo'] and tv['w'] / float(tv['n']) < E['pVivo'] and agora - tv['desde'] > 1800:
            tv = None
        if not tv:
            tv = D[pid] = {'n': 0, 'w': 0, 'sw': 0, 'sl': 0, 'desde': agora}
        vp = tv['w'] / float(tv['n']) if tv['n'] else 0
        st = ('pronto' if vp >= E['pVivo'] else 'reprovado') if tv['n'] >= E['nVivo'] else 'vivo'
        if st == 'reprovado':
            continue
        sc = wil(wA + wB + tv['w'], nA + nB + tv['n'])
        R.append({'id': pid, 's': s, 'mk': NOME[s], 'c': cc, 't': t, 'pA': round(pa, 4), 'nA': nA, 'pB': round(pb, 4), 'nB': nB, 'st': st, 'sc': round(sc, 4),
                  'lap': 1, 'base': c, 'p0': round(p0, 4)})
    R.sort(key=lambda x: (0 if x['st'] == 'pronto' else 1, -x['sc']))
    return R


# ---------------- o robô ----------------
class NuvemCacador(object):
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
                ws = websocket.create_connection(url, timeout=15, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaCacador nuvem)'])
                mapa = {}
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
            time.sleep(15)

    def vigia(self):
        while not EST['pausa'] and self.pid == os.getpid():
            try:
                if self.sou_lider():
                    rigs = set()
                    for conta in self.lista():
                        if self.ligado(conta):
                            _u = self.cfg(conta)
                            rigs.add(_u.get('rig') or 'alto')
                            if (_u.get('fonte') or 'cat') != 'cat':   # CACADOR-V2
                                rigs.add('u')
                                poe_ests(_u.get('ests') or [])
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
                if time.time() - sb > 10:   # CACADOR-SALDO-V1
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
                return self.para(conta, u, 'SUA SESSÃO NA DERIV EXPIROU: abra o Alpha Caçador e ligue o automático de novo')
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
        prontos = len(set(p['s'] for p in self.fila(u)))   # CACADOR-V2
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
        if cm.get('on'):
            if agora < float(cm.get('pausaAte') or 0) or prontos < int(cm.get('ac') or 0) or agora - float(u.get('ultOp') or 0) < max(4, int(cm.get('it') or 0)):
                return mud
        elif agora - float(u.get('ultOp') or 0) < 4:
            return mud
        E = RIG[rig]
        minAc = float(u.get('minAc') or 50)
        hit = str(u.get('hit') or '0')
        if u.get('v3'):   # CACADOR-V3: mesa de padrões com prova
            return self.passo3(conta, c, u, rig, novos, mud, E, minAc, hit)
        p = self.escolhe(conta, u, rig)   # CACADOR: só o padrão da vez
        chg = mud or bool(u.pop('_chg', None))
        if not p:
            t = '🔎 procurando o padrão da vez: nenhum padrão aprovado e confirmado ao vivo nos mercados e famílias escolhidos agora'
            if int(u.get('qt') or 0):   # CACADOR-V2
                t += ' (quente agora ligado: só entra padrão com %d%%+ nas últimas 20 aparições ao vivo)' % int(u['qt'])
            if u.get('fase') != t:
                u['fase'], chg = t, True
            return chg
        m = p['s']
        t = '🎯 padrão da vez: %s · %s → %s · esperando ele aparecer%s' % (p['mk'], nome_ctx(p['c']), TIPOS[p['t']][0], (' · recuperação %d' % int(s.get('seq') or 0)) if int(s.get('seq') or 0) else '')
        if hit != '0' and not int(s.get('seq') or 0):   # CACADOR-CICLOS-V1
            t += ' · entra depois de %s %s seguido(s) dele' % (hit[1:], 'LOSS' if hit[0] == 'l' else 'WIN')
        hh = int(p.get('h') or 0) if (u.get('ah') and hit == '0') else 0   # CACADOR-V2: o catálogo mostrou que depois de LOSS ele acerta mais
        if hh and not int(s.get('seq') or 0):
            t += ' · pelo catálogo entra depois de %d LOSS dele (%d%% contra %d%% normal)' % (hh, round(100 * float(p.get('p%d' % hh) or 0)), round(100 * float(p.get('p0') or 0)))
        if u.get('fase') != t:
            u['fase'], chg = t, True
        if m not in novos:
            return chg
        with LK:
            dg, px = list(MK[m]['dg']), list(MK[m]['px'])
        if len(dg) < 4 or len(dg) != len(px):
            return chg
        if not ativo(p, dg, px, len(dg) - 1):   # CACADOR-V2
            return chg
        v = DV[p.get('rg') or rig].get(p['id']) or {}
        if minAc > 50 and not (v.get('n') and 100.0 * v['w'] / v['n'] >= minAc - 1e-9):
            return chg
        if not int(s.get('seq') or 0) and hit != '0':
            q = int(hit[1:] or 0)
            ser = int(v.get('sw' if hit[0] == 'w' else 'sl') or 0)
            desde = int(v.get('n') or 0) - int((u.get('hr') or {}).get(p['id'], -10 ** 9))
            if min(ser, desde) < q:
                return chg
        if hh and not int(s.get('seq') or 0):   # CACADOR-V2
            desde = int(v.get('n') or 0) - int((u.get('hr') or {}).get(p['id'], -10 ** 9))
            if min(int(v.get('sl') or 0), desde) < hh:
                return chg
        if not self.confirma(u, p, dg, px, m):
            return chg
        return self.compra(conta, c, u, p, E)

    # ---------------- CACADOR-V3 ----------------
    def be3(self, u, t):
        """acerto necessário para empatar com o pagamento real daquele contrato (o aprendido nas compras, senão o típico)"""
        ct = TIPOS[t][2]
        try:
            k = float(((u.get('pay') or {}).get(ct) or {}).get('k') or 0)
        except Exception:
            k = 0
        if not k:
            k = 0.80 if t in ('RISE', 'FALL') else 0.85
        return 1.0 / (1.0 + k)

    def prova(self, u, p, rig):
        """a prova do padrão: catálogo e ao vivo acima do empate real, e quente agora"""
        b = self.be3(u, p['t'])
        v = DV[p.get('rg') or rig].get(p['id']) or {}
        vn = int(v.get('n') or 0)
        vp = v['w'] / float(vn) if vn else 0
        cat = float(p.get('pA') or 0) >= b + .02 and float(p.get('pB') or 0) >= b and int(p.get('nA') or 0) + int(p.get('nB') or 0) >= 40
        viv = vn >= 15 and vp >= b + .01
        rr = str(v.get('r') or '')
        qt = int(u.get('qt') or 0)
        if qt:
            q = len(rr) >= 10 and 100.0 * rr.count('1') / len(rr) >= qt
        else:
            r10 = rr[-10:]
            q = len(r10) >= 6 and r10.count('1') >= math.ceil(.6 * len(r10))
        return {'cat': cat, 'viv': viv, 'q': q, 'b': b, 'vp': vp, 'vn': vn, 'r10': rr[-10:]}

    def passo3(self, conta, c, u, rig, novos, mud, E, minAc, hit):
        s, agora = u['sess'], time.time()
        q = u.setdefault('quar', {})
        for k in [k for k, t in q.items() if t < agora]:
            q.pop(k, None)
        L = sorted(self.fila(u), key=lambda p: -p.get('sc', 0))
        K = int(u.get('mesaN') or 5)
        mesa, permk, ncat, nviv = [], {}, 0, 0
        for p in L:
            pr = self.prova(u, p, rig)
            ncat += 1 if pr['cat'] else 0
            nviv += 1 if (pr['cat'] and pr['viv']) else 0
            if not (pr['cat'] and pr['viv']):
                continue
            if permk.get(p['s'], 0) >= 2 or len(mesa) >= K:
                continue
            permk[p['s']] = permk.get(p['s'], 0) + 1
            mesa.append((p, pr))
        u['mesa'] = [{'id': p['id'], 'mk': p['mk'], 's': p['s'], 'pad': nome_ctx(p['c']), 't': p['t'], 'sc': p.get('sc', 0), 'vp': round(pr['vp'], 4), 'vn': pr['vn'],
                      'be': round(pr['b'], 4), 'q': pr['q'], 'r10': pr['r10']} for p, pr in mesa]
        tv = u.setdefault('trav', {})
        chg = mud or bool(u.pop('_chg', None))
        if not mesa:
            tv.update({'cat': ncat > 0, 'viv': False, 'q': None, 'conf': None})
            t = '🔎 montando a mesa: %d padrão(ões) aprovado(s) na fila · %d acima do empate no catálogo · %d também ao vivo (precisa 15+ aparições acima do empate)' % (len(L), ncat, nviv)
            if u.get('fase') != t:
                u['fase'], chg = t, True
            return chg
        t = '🎯 mesa com %d padrão(ões) provado(s): %s · entra no primeiro que aparecer%s' % (
            len(mesa), ' | '.join('%s · %s → %s' % (p['mk'], nome_ctx(p['c']), TIPOS[p['t']][0]) for p, pr in mesa[:3]) + (' …' if len(mesa) > 3 else ''),
            (' · recuperação %d' % int(s.get('seq') or 0)) if int(s.get('seq') or 0) else '')
        if u.get('fase') != t and not str(u.get('fase') or '').startswith('⏸'):
            u['fase'], chg = t, True
        tv.update({'cat': True, 'viv': True})
        for p, pr in mesa:
            m = p['s']
            if m not in novos:
                continue
            with LK:
                dg, px = list(MK[m]['dg']), list(MK[m]['px'])
            if len(dg) < 4 or len(dg) != len(px):
                continue
            o = set(ctx(dg, px, len(dg) - 1))
            if not ativo(p, dg, px, len(dg) - 1, o):
                continue
            nome = '%s · %s → %s' % (p['mk'], nome_ctx(p['c']), TIPOS[p['t']][0])
            if not pr['q']:
                tv['q'] = False
                u['fase'], chg = '🧊 apareceu %s, mas está frio agora (%s nas últimas 10): não entrou' % (nome, pr['r10'].count('1') if pr['r10'] else 0), True
                continue
            tv['q'] = True
            v = DV[p.get('rg') or rig].get(p['id']) or {}
            if minAc > 50 and not (v.get('n') and 100.0 * v['w'] / v['n'] >= minAc - 1e-9):
                continue
            if not int(s.get('seq') or 0) and hit != '0':
                qh = int(hit[1:] or 0)
                ser = int(v.get('sw' if hit[0] == 'w' else 'sl') or 0)
                desde = int(v.get('n') or 0) - int((u.get('hr') or {}).get(p['id'], -10 ** 9))
                if min(ser, desde) < qh:
                    continue
            hh = int(p.get('h') or 0) if (u.get('ah') and hit == '0') else 0
            if hh and not int(s.get('seq') or 0):
                desde = int(v.get('n') or 0) - int((u.get('hr') or {}).get(p['id'], -10 ** 9))
                if min(int(v.get('sl') or 0), desde) < hh:
                    continue
            nconf = 0
            if u.get('conf2'):
                outros = [x for x in L if x['s'] == m and x['t'] == p['t'] and x['id'] != p['id'] and x['c'] != p['c'] and ativo(x, dg, px, len(dg) - 1, o) and self.prova(u, x, rig)['cat']]
                nconf = len(outros)
                if not outros:
                    tv['conf'] = False
                    u['fase'], chg = '🤝 apareceu %s, mas sem um 2º padrão confirmando no mesmo tick: não entrou' % nome, True
                    continue
                tv['conf'] = True
            else:
                tv['conf'] = None
            if not self.confirma(u, p, dg, px, m):
                continue
            if (u.get('vez') or {}).get('id') != p['id']:
                u['vez_l'] = 0
            u['vez'] = dict(p)
            self.op_log(conta, {'t': int(agora), 'aviso': '🎯 Entrada provada: %s · catálogo %d%%/%d%% · ao vivo %d%% em %d (precisa %d%%) · quente %d/%d%s' % (
                nome, round(100 * p['pA']), round(100 * p['pB']), round(100 * pr['vp']), pr['vn'], round(100 * pr['b']), pr['r10'].count('1'), len(pr['r10']),
                (' · confluência com %d padrão(ões)' % nconf) if nconf else '')})
            return self.compra(conta, c, u, p, E)
        return chg

    def escolhe(self, conta, u, rig):
        """CACADOR: mantém o padrão da vez enquanto ele estiver aprovado; senão pega o de maior nota da fila"""
        agora, s = time.time(), u['sess']
        q = u.setdefault('quar', {})
        for k in [k for k, t in q.items() if t < agora]:
            q.pop(k, None)
        vz = u.get('vez')
        L = self.fila(u, (vz or {}).get('id'))   # CACADOR-V2
        ids = {p['id']: p for p in L}
        if vz and vz.get('id') in ids:
            nv_ = dict(ids[vz['id']])
            if nv_ != vz:
                u['vez'], u['_chg'] = nv_, 1
            return u['vez']
        if vz and int(s.get('seq') or 0):   # no meio da recuperação continua no mesmo padrão (se ele só perdeu a aprovação; se bateu os LOSS, a troca já tirou ele)
            return vz
        if vz:
            _qt = int(u.get('qt') or 0)
            _v = DV[vz.get('rg') or rig].get(vz['id']) or {}
            if _qt and quente(_v) < _qt - 5 and any(p['id'] == vz['id'] for p in self.fila(dict(u, qt=0))):   # CACADOR-V2
                self.op_log(conta, {'t': int(agora), 'aviso': '🧊 O padrão da vez (%s · %s → %s) esfriou: %s nas últimas %d aparições ao vivo · procurando um quente' % (vz['mk'], nome_ctx(vz['c']), TIPOS[vz['t']][0], str(_v.get('r') or '').count('1'), len(str(_v.get('r') or '')))})
            else:
                self.op_log(conta, {'t': int(agora), 'aviso': '🔄 O padrão da vez (%s · %s → %s) perdeu a aprovação ao vivo: procurando outro' % (vz['mk'], nome_ctx(vz['c']), TIPOS[vz['t']][0])})
            u['vez'], u['_chg'] = None, 1
        if not L:
            return None
        L.sort(key=lambda p: -p.get('sc', 0))
        p = dict(L[0])
        dv = DV[p.get('rg') or rig].get(p['id']) or {}
        u['vez'], u['vez_l'], u['_chg'] = p, 0, 1
        self.op_log(conta, {'t': int(agora), 'aviso': '🎯 Padrão da vez: %s · %s → %s · catálogo %d%% em %d + %d%% em %d · ao vivo %s · nota %d%%' % (
            p['mk'], nome_ctx(p['c']), TIPOS[p['t']][0], round(p['pA'] * 100), p['nA'], round(p['pB'] * 100), p['nB'],
            ('%d%% em %d' % (round(100.0 * dv['w'] / dv['n']), dv['n'])) if dv.get('n') else '—', round(p.get('sc', 0) * 100))})
        return p

    def fila(self, u, manter=None):   # CACADOR-V2
        return fila_de(u.get('rig') or 'alto', u.get('ct') or ['pi', 'ou', 'rf'], u.get('mks') or MERC, u.get('fonte') or 'cat', u.get('ests') or [],
                       u.get('quar') or {}, int(u.get('qt') or 0), manter)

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
        u.setdefault('hr', {})[p['id']] = int((DV[p.get('rg') or u.get('rig') or 'alto'].get(p['id']) or {}).get('n') or 0)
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
        vz = u.get('vez')   # CACADOR: conta os LOSS do padrão da vez e troca depois de N
        if vz and vz.get('id') == ab.get('id'):
            if won:
                u['vez_l'] = 0
            else:   # CACADOR-TROCA-V2: antes só contava o ciclo inteiro perdido; agora cada LOSS conta (o padrão não fica preso na recuperação)
                u['vez_l'] = int(u.get('vez_l') or 0) + 1
                if u['vez_l'] >= int(u.get('troca') or 2):
                    u.setdefault('quar', {})[vz['id']] = time.time() + QUAR
                    self.op_log(conta, {'t': int(time.time()), 'aviso': '🔁 Trocou de padrão: %s · %s → %s perdeu %d vez(es) seguida(s) e ficou 30 min de fora%s' % (vz['mk'], nome_ctx(vz['c']), TIPOS[vz['t']][0], u['vez_l'], (' · a recuperação %d continua no próximo padrão da fila' % int(s['seq'])) if int(s.get('seq') or 0) else '')})
                    u['vez'], u['vez_l'], u['_chg'] = None, 0, 1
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


def sinais2(rig, ct, n=14, mks=None, fonte='cat', ests=None, qt=0):   # CACADOR-V2: a fila que a página mostra (catálogo e/ou minhas estratégias)
    out = []
    ok = {}
    for e in ests or []:
        ok.setdefault(e['k'], set()).add(e['mk'])
    for m in MERC:
        if mks and m not in mks:
            continue
        with LK:
            dg, px = list(MK[m]['dg']), list(MK[m]['px'])
        cx = set(ctx(dg, px, len(dg) - 1)) if len(dg) >= 4 and len(dg) == len(px) else None
        L = []
        if fonte != 'u':
            L += [p for p in PADS[rig][m] if TIPOS[p['t']][1] in ct]
        if fonte != 'cat':
            L += [p for p in PADS['u'][m] if p.get('k') in ok and ('todos' in ok[p['k']] or m in ok[p['k']])]
        for p in L:
            v = DV[p.get('rg') or rig].get(p['id']) or {}
            out.append(dict(p, be=round(1.0 / (1.0 + (0.80 if p['t'] in ('RISE', 'FALL') else 0.85)), 4), nome=TIPOS[p['t']][0], pad=nome_ctx(p['c']), vn=int(v.get('n') or 0), vp=round(v['w'] / float(v['n']), 4) if v.get('n') else 0,   # CACADOR-V3
                            ativo=bool(cx is not None and ativo(p, dg, px, len(dg) - 1, cx)), qr=str(v.get('r') or ''), qq=quente(v), frio=bool(qt and p['st'] == 'pronto' and quente(v) < qt)))
    out.sort(key=lambda x: (0 if (x['st'] == 'pronto' and not x['frio']) else 1, -x.get('sc', 0)))
    return out[:n], len(out)


def sinais(rig, ct, n=12, mks=None):
    """os padrões para a tela (igual à lista da página)"""
    out = []
    for m in MERC:
        if mks and m not in mks:
            continue
        with LK:
            dg, px = list(MK[m]['dg']), list(MK[m]['px'])
        cx = set(ctx(dg, px, len(dg) - 1)) if len(dg) >= 4 and len(dg) == len(px) else set()
        for p in PADS[rig][m]:
            if TIPOS[p['t']][1] not in ct:
                continue
            v = DV[rig].get(p['id']) or {}
            out.append(dict(p, nome=TIPOS[p['t']][0], pad=nome_ctx(p['c']), vn=int(v.get('n') or 0), vp=round(v['w'] / float(v['n']), 4) if v.get('n') else 0, ativo=tem(p['c'], cx)))
    out.sort(key=lambda x: (0 if x['st'] == 'pronto' else 1, -x.get('sc', 0)))
    return out[:n], len(out)


def register_nuvem_cacador(app):
    from flask import request, jsonify
    nv = NuvemCacador()

    def solta():
        EST['pausa'] = True
        try:
            if nv.kv.get(K_LIDER) == nv.eu:
                nv.kv.set(K_LIDER, '', ex=1)
        except Exception:
            pass
    atexit.register(solta)

    @app.before_request
    def _ncac_garante():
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

    @app.route('/api/nuvem-cacador/ligar', methods=['POST'])
    def _ncac_ligar():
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
                return jsonify({'ok': False, 'erro': 'Na conta real o Alpha Caçador faz parte do plano Alpha Pro. Na demo é liberado.'}), 403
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
        cm = {'on': bool(cmc.get('on', False)), 'p': cmc.get('p') if cmc.get('p') in CALMO else 'calmo'}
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
             'D': num(cf.get('D'), 0, 0, 100000), 'dgp': int(num(cf.get('dgp'), 0, 0, 100)) if int(num(cf.get('dgp'), 0, 0, 100)) in (30, 50, 70, 80) else 0, 'dgm': 1 if str(cf.get('dgm')) in ('1', 'ultimo') else 0, 'cm': cm, 'sess': zera_sess(), 'prox': 0, 'ultOp': 0, 'erros': 0, 'fase': 'ligando',
             'saldo': float(info['saldo']) if info.get('saldo') is not None else None, 'hr': {}, 'pay': nv.cfg(conta).get('pay') or {},
             'troca': int(num(cf.get('troca'), 2, 1, 3)), 'mks': [m for m in (cf.get('mks') or MERC) if m in MERC] or list(MERC), 'vez': None, 'vez_l': 0, 'quar': {}}   # CACADOR
        u['rig'] = cf.get('rig') if cf.get('rig') in RIGS_OK else 'alto'   # CACADOR-V2
        u['fonte'] = 'cat'   # CACADOR-V3: o Caçador usa só os padrões que ele mesmo acha (nada do Prisma)
        u['v3'] = 1
        u['mesaN'] = int(num(cf.get('mesa'), 5, 1, 5)) if int(num(cf.get('mesa'), 5, 1, 5)) in (1, 3, 5) else 5
        u['conf2'] = 1 if cf.get('conf2') in (1, True, '1') else 0
        u['mesa'], u['trav'] = [], {}
        u['ests'] = []
        if u['fonte'] != 'cat' and not u['ests']:
            return jsonify({'ok': False, 'erro': 'nenhuma estratégia do Prisma veio da página: monte ou ligue uma no Alpha Prisma (Minhas estratégias) ou escolha a fonte Catalogador'}), 400
        u['qt'] = int(num(cf.get('qt'), 0, 0, 80)) if int(num(cf.get('qt'), 0, 0, 80)) in (55, 60, 65, 70) else 0
        u['ah'] = 1 if cf.get('ah') in (1, True, '1') else 0
        if u['fonte'] != 'cat':
            poe_ests(u['ests'])
            EST['rigs'] = EST['rigs'] | set(['u'])
        nv.salva(conta, u)
        nv.kv.set(P + 'pmot:' + conta, '', ex=60)
        nv.liga(conta, True)
        Ls = nv.lista()
        if conta not in Ls:
            Ls.append(conta)
            nv.kv.jset(K_LISTA, Ls)
        EST['rigs'] = EST['rigs'] | set([u['rig']])
        nv.garante()
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '🤖 CAÇADOR LIGADO NA NUVEM · conta %s · entrada %s · meta %s · limite %s · rigor %s · troca depois de %d LOSS' % (
            info['tipo'].upper(), w2(stake), w2(meta), w2(stop), {'normal': 'Normal', 'alto': 'Alto', 'max': 'Máximo', 'lap': 'Lapidado', 'c100': 'Curtos leves', 'c150': 'Curtos', 'c200': 'Curtos fortes'}.get(u['rig'], u['rig']), u['troca'])})
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '🧪 V3: mesa de até %d padrão(ões) · só entra com a prova (catálogo e ao vivo acima do empate real, quente nas últimas 10)%s' % (u['mesaN'], ' · confluência de 2 padrões' if u['conf2'] else '')})   # CACADOR-V3
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '⚙️ Fonte: %s%s%s' % ({'cat': 'Catalogador', 'u': 'Minhas estratégias do Prisma (%d)' % len(u['ests']), 'duas': 'Catalogador + minhas estratégias (%d)' % len(u['ests'])}[u['fonte']],
            (' · quente agora: só usa padrão com %d%%+ nas últimas 20 aparições' % u['qt']) if u['qt'] else '', ' · entra depois de LOSS quando o catálogo mostrar que vale' if u['ah'] else '')})   # CACADOR-V2
        return jsonify({'ok': True, 'cfg': publico(u)})

    @app.route('/api/nuvem-cacador/desligar', methods=['POST'])
    def _ncac_desligar():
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

    @app.route('/api/nuvem-cacador/zerar', methods=['POST'])
    def _ncac_zerar():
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

    @app.route('/api/nuvem-cacador/estado', methods=['POST'])
    def _ncac_estado():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        nv.garante()
        u = nv.cfg(conta)
        if u:
            u['ligado'] = nv.ligado(conta)
        lig = bool(u and u.get('ligado'))
        rig = (u.get('rig') if lig else None) or (d.get('rig') if d.get('rig') in RIGS_OK else 'alto')   # CACADOR-V2
        fonte = (u.get('fonte') if lig else d.get('fonte')) or 'cat'
        fonte = fonte if fonte in ('cat', 'u', 'duas') else 'cat'
        ests = (u.get('ests') or []) if lig else le_ests(d.get('ests'))
        qt = int((u.get('qt') if lig else num(d.get('qt'), 0, 0, 80)) or 0)
        if not lig and fonte != 'cat' and ests:
            poe_ests(ests)
        novos = set([rig] + (['u'] if fonte != 'cat' else [])) - EST['rigs']
        if novos:   # a página já mostra a fila antes de ligar
            EST['rigs'] = EST['rigs'] | novos
        ct = (u or {}).get('ct') or ['pi', 'ou', 'rf']
        sg, tot = sinais2(rig, ct, 14, (u or {}).get('mks') or ([m for m in (d.get('mks') or []) if m in MERC] or None), fonte, ests, qt)   # CACADOR-V2
        mt = float(nv.kv.get(K_MOTOR) or 0)
        h = nv.kv.get(P + 'hb:' + conta)
        prontos = len(set(p['s'] for p in fila_de(rig, ct, (u or {}).get('mks') or MERC, fonte, ests, None, qt)))   # CACADOR-V2
        return jsonify({'ok': True, 'versao': VERSAO, 'cfg': publico(u) if u else None,
                        'ops': (nv.kv.jget(P + 'ops:' + conta, []) or [])[:int(num(d.get('n'), 60, 1, 200))],
                        'sinais': sg, 'nsinais': tot, 'prontos': prontos, 'testados': EST['testados'], 'vez': (u or {}).get('vez'), 'vez_l': (u or {}).get('vez_l') or 0,
                        'quar': len(((u or {}).get('quar') or {})), 'vez_nome': nome_ctx((u or {}).get('vez', {}).get('c', 'P')) if (u or {}).get('vez') else '',
                        'mercados': [{'s': m, 'n': NOME[m], 'ticks': len(MK[m]['dg']), 'pads': len(PADS[rig][m]) + (len(PADS['u'][m]) if fonte != 'cat' else 0)} for m in MERC], 'fonte': fonte, 'nests': len(ests),
                        'motor': time.time() - mt < 60, 'robo_idade': int(time.time() - float(h)) if h else None, 'saldo': (u.get('saldo') if (u and u.get('ligado') and u.get('saldo') is not None) else info.get('saldo'))})

    @app.route('/api/admin/nuvem-cacador', methods=['GET'])
    def _ncac_admin():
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
