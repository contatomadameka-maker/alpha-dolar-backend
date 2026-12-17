# -*- coding: utf-8 -*-
"""LINHA-GLOBAL-V1 — Alpha Linha Global: 6 robôs na nuvem que operam MULTIPLICADORES da Deriv (MULTUP/MULTDOWN)
em ouro, prata, platina, paládio, Bitcoin, Ethereum e euro/dólar, lendo velas de verdade (1 min a 1 h).

  ouro   : Alpha Ouro   — rompimento da caixa da madrugada nas aberturas de Londres / Nova York / Ásia (metais)
  cripto : Alpha Cripto — surfista de tendência no BTC/ETH (médias 50/200, Nuvem, ADX) · recuo na média 21 ou rompimento
  titan  : Alpha Titan  — gráfico com 16 análises (confluência N de 16, Padrões Alpha, ou os dois)
  orion  : Alpha Órion  — rodízio: dá nota a cada mercado e opera só o mais forte
  atlas  : Alpha Atlas  — volta à média (bandas + Termômetro), fica de fora em tendência forte
  fenix  : Alpha Fênix  — correção até a Régua Áurea (38/50/61,8%) e retomada a favor da tendência

Cada entrada já sai com ALVO (take profit) e LIMITE (stop loss) em dinheiro na própria Deriv: a perda de uma entrada
nunca passa do valor da entrada. Gestão: meta, perda máxima (teto real), trava de lucro, trava em degraus,
recuperação com gale (×M ou exata) em ciclos, teto da recuperação e pausa.

Rotas: POST /api/nuvem-global/ligar|desligar|estado|zerar|lab {token, conta, robo[, cfg]} · GET /api/admin/nuvem-global
"""
import os, json, time, math, uuid, threading, atexit, hashlib
from collections import deque
from datetime import datetime, timedelta, timezone

try:
    from nuvem_digitos import KV, Conexao, contas_do_token, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, Conexao, contas_do_token, log as _log   # noqa

VERSAO = 'LINHA-GLOBAL-V1.4'   # V1.4 SINAIS-SMC-V1: robô Alpha Sinais SMC (a regra que passou no Laboratório) + lista pública de sinais com o resultado de cada um · V1.3 TITAN-V2: confluência que vale enquanto se mantém (1 entrada por vela em cada mercado) + não joga fora sinal com alvo/limite pequeno (o robô fecha sozinho) + limite encurtado quando passa da entrada + radar dos mercados + degrau em % / só antes do último gale · V1.2: resultados guardados numa lista própria (não somem com os avisos) + a sessão continua até meta/limite/trava ou Nova sessão (não zera na virada do dia) · V1.1: V1.1: trava de proporção (alvo ≥ N× o limite) + multiplicador automático (o limite sempre cabe na entrada)
MERC = ['frxXAUUSD', 'frxXAGUSD', 'frxXPTUSD', 'frxXPDUSD', 'cryBTCUSD', 'cryETHUSD', 'frxEURUSD']
NOME = {'frxXAUUSD': 'Ouro', 'frxXAGUSD': 'Prata', 'frxXPTUSD': 'Platina', 'frxXPDUSD': 'Paládio',
        'cryBTCUSD': 'Bitcoin', 'cryETHUSD': 'Ethereum', 'frxEURUSD': 'Euro/Dólar'}
CURTO = {'XAU': 'frxXAUUSD', 'XAG': 'frxXAGUSD', 'XPT': 'frxXPTUSD', 'XPD': 'frxXPDUSD', 'BTC': 'cryBTCUSD', 'ETH': 'cryETHUSD', 'EUR': 'frxEURUSD'}
GRANS = [60, 300, 900, 3600, 86400]   # SINAIS-SMC-V1: + diário
NV = 300
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
P = 'nuvem_glb:'
K_LISTA, K_LIDER, K_MOTOR = P + 'lista', P + 'lider', P + 'motor'
VELAS = {(s, g): deque(maxlen=NV) for s in MERC for g in GRANS}   # [t, o, h, l, c]
ULT = {}                    # s -> (epoch, preço) do último tick
EST = {'pausa': False, 'ws': '', 'ticks': 0, 'hist': {}}
BRT = timezone(timedelta(hours=-3))
ROBOS = {
    'ouro':   {'n': 'Alpha Ouro', 'g': 300, 'mks': ['XAU', 'XAG', 'XPT', 'XPD'], 'pad': ['XAU', 'XAG'], 'max': 24},
    'cripto': {'n': 'Alpha Cripto', 'g': 900, 'mks': ['BTC', 'ETH'], 'pad': ['BTC', 'ETH'], 'max': 60},
    'titan':  {'n': 'Alpha Titan', 'g': 300, 'mks': ['XAU', 'BTC', 'ETH', 'XAG', 'EUR', 'XPT', 'XPD'], 'pad': ['XAU', 'BTC', 'ETH'], 'max': 20},
    'orion':  {'n': 'Alpha Órion', 'g': 300, 'mks': ['XAU', 'XAG', 'BTC', 'ETH', 'EUR', 'XPT', 'XPD'], 'pad': ['XAU', 'XAG', 'BTC', 'ETH', 'EUR'], 'max': 24},
    'atlas':  {'n': 'Alpha Atlas', 'g': 300, 'mks': ['XAG', 'EUR', 'XAU'], 'pad': ['XAG', 'EUR'], 'max': 12},
    'fenix':  {'n': 'Alpha Fênix', 'g': 300, 'mks': ['XAU', 'BTC', 'ETH', 'XAG'], 'pad': ['XAU', 'BTC', 'ETH'], 'max': 30},
    'smc':    {'n': 'Alpha Sinais SMC', 'g': 300, 'mks': ['XAU', 'BTC', 'EUR', 'ETH', 'XAG'], 'pad': ['XAU', 'BTC'], 'max': 864},   # SINAIS-SMC-V1
}
SESS = {'lon': ('Londres', 4 * 60, 6 * 60), 'ny': ('Nova York', 9 * 60 + 30, 11 * 60 + 30), 'asia': ('Ásia', 21 * 60, 23 * 60)}   # minutos do dia (Brasília)
NOTICIA = [6 * 60, 7 * 60, 10 * 60 + 30, 12 * 60, 16 * 60]   # horários de notícia forte (Brasília), ±20 min


def log(*a):
    _log('[Global]', *a)


def r2(v):
    return round(float(v) + 1e-9, 2)


def ceil2(v):
    return math.ceil(float(v) * 100 - 1e-6) / 100.0


def _extrato(conta, tipo, cid, sym, stake, pl, tp):
    try:
        from nuvem_clique import _extrato as _ex
    except Exception:
        try:
            from backend.nuvem_clique import _extrato as _ex   # noqa
        except Exception:
            return
    try:
        _ex(conta, tipo, cid, sym, stake, pl, 'global', 'Alpha Linha Global', tp)
    except Exception as e:
        log('extrato', str(e)[:120])


def _nivel_plano(tok):
    try:
        from nuvem_digitos import _nivel_plano as f
    except Exception:
        try:
            from backend.nuvem_digitos import _nivel_plano as f   # noqa
        except Exception:
            return 0
    try:
        return f(tok)
    except Exception:
        return None


def _padroes(cs):
    try:
        from nuvem_visao import padroes as f
    except Exception:
        try:
            from backend.nuvem_visao import padroes as f   # noqa
        except Exception:
            return {}
    try:
        return f(cs) or {}
    except Exception:
        return {}


NPAD = {'cn': 'Radar de Canal', 'lt': 'Linha Mestra', 'es': 'Escada de Topos', 'sr': 'Muralha', 'bb': 'Elástico'}


# ============================ indicadores ============================
def ema(xs, n):
    k, o, e = 2.0 / (n + 1), [], None
    for x in xs:
        e = x if e is None else x * k + e * (1 - k)
        o.append(e)
    return o


def wilder(xs, n):
    o, e = [], None
    for i, x in enumerate(xs):
        if i < n:
            e = sum(xs[:i + 1]) / float(i + 1)
        else:
            e = (e * (n - 1) + x) / n
        o.append(e)
    return o


def sma_at(xs, i, n):
    if i < n - 1:
        return None
    return sum(xs[i - n + 1:i + 1]) / float(n)


def hh(cs, i, n):
    return max(c[2] for c in cs[max(0, i - n + 1):i + 1])


def ll(cs, i, n):
    return min(c[3] for c in cs[max(0, i - n + 1):i + 1])


def rsi_s(C, n=14):
    g = q = 0.0
    o = [50.0]
    for i in range(1, len(C)):
        d = C[i] - C[i - 1]
        g = (g * (n - 1) + max(0.0, d)) / n
        q = (q * (n - 1) + max(0.0, -d)) / n
        o.append(100 - 100 / (1 + g / q) if q else 100.0)
    return o


def trs(cs):
    return [max(cs[i][2] - cs[i][3], abs(cs[i][2] - cs[i - 1][4]), abs(cs[i][3] - cs[i - 1][4])) for i in range(1, len(cs))]


def atr(cs, n=14):
    t = trs(cs)
    return (wilder(t, n)[-1] if t else 0) or 1e-9


def dmi(cs, n=14):
    tr, pdm, ndm = [], [], []
    for i in range(1, len(cs)):
        tr.append(max(cs[i][2] - cs[i][3], abs(cs[i][2] - cs[i - 1][4]), abs(cs[i][3] - cs[i - 1][4])))
        up, dn = cs[i][2] - cs[i - 1][2], cs[i - 1][3] - cs[i][3]
        pdm.append(up if up > dn and up > 0 else 0.0)
        ndm.append(dn if dn > up and dn > 0 else 0.0)
    at, pd, nd = wilder(tr, n), wilder(pdm, n), wilder(ndm, n)
    dx = []
    for a, p, m in zip(at, pd, nd):
        P_, N_ = p / (a or 1e-9) * 100, m / (a or 1e-9) * 100
        dx.append(abs(P_ - N_) / (P_ + N_) * 100 if P_ + N_ else 0.0)
    return wilder(dx, n)[-1], pd[-1] / (at[-1] or 1e-9) * 100, nd[-1] / (at[-1] or 1e-9) * 100


def bands(C, i, n=20, k=2.0):
    if i < n - 1:
        return None
    xs = C[i - n + 1:i + 1]
    m = sum(xs) / float(n)
    d = (sum((x - m) ** 2 for x in xs) / float(n)) ** .5
    return m, m + k * d, m - k * d


def nuvem(cs, i):
    j = i - 26
    if j < 52:
        return None
    tk = (hh(cs, j, 9) + ll(cs, j, 9)) / 2
    kj = (hh(cs, j, 26) + ll(cs, j, 26)) / 2
    return (tk + kj) / 2, (hh(cs, j, 52) + ll(cs, j, 52)) / 2


def trilho(cs):
    """Supertrend 10/3: devolve a direção (1 alta, -1 baixa) da última vela"""
    t = trs(cs)
    a10 = ema(t, 10)
    d, ub, lb = 1, 0.0, 0.0
    for i in range(len(cs)):
        a = a10[max(0, i - 2)] if a10 else 0
        m = (cs[i][2] + cs[i][3]) / 2
        u, l = m + 3 * a, m - 3 * a
        if i:
            ub = u if (u < ub or cs[i - 1][4] > ub) else ub
            lb = l if (l > lb or cs[i - 1][4] < lb) else lb
            if d > 0 and cs[i][4] < lb:
                d = -1
            elif d < 0 and cs[i][4] > ub:
                d = 1
        else:
            ub, lb = u, l
    return d


def piv(cs, a, b, q=3):
    H, L = [], []
    for i in range(max(a, q), min(b, len(cs) - q)):
        h, l = cs[i][2], cs[i][3]
        if all(cs[j][2] < h for j in range(i - q, i + q + 1) if j != i):
            H.append(i)
        if all(cs[j][3] > l for j in range(i - q, i + q + 1) if j != i):
            L.append(i)
    return H, L


def v16(cs):
    """Alpha Titan: as 16 análises (mesma conta do gráfico da página). Devolve {'V': {id: 'u'|'d'|'n'}, ...}"""
    n = len(cs)
    k = n - 1
    C = [c[4] for c in cs]
    p = C[k]
    e9, e21 = ema(C, 9), ema(C, 21)
    bb = bands(C, k)
    R = rsi_s(C)
    m12, m26 = ema(C, 12), ema(C, 26)
    mc = [a - b for a, b in zip(m12, m26)]
    sg = ema(mc, 9)
    mh = mc[k] - sg[k]
    K = []
    for i in range(k - 6, k + 1):
        H_, L_ = hh(cs, i, 14), ll(cs, i, 14)
        K.append((C[i] - L_) / (H_ - L_) * 100 if H_ > L_ else 50.0)
    Ks = [sum(K[j - 2:j + 1]) / 3 for j in range(2, len(K))]
    stK, stD = Ks[-1], sum(Ks[-3:]) / 3
    adx, pdi, ndi = dmi(cs[-120:])
    at = atr(cs[-120:])
    st = trilho(cs[-150:])
    nvm = nuvem(cs, k)
    d0, d1 = max(0, n - 120), n - 60
    dH, dL, dC = max(c[2] for c in cs[d0:d1]), min(c[3] for c in cs[d0:d1]), C[d1 - 1]
    PP = (dH + dL + dC) / 3
    hi = lo = None
    ih = il = 0
    for i in range(max(0, n - 120), n):
        if hi is None or cs[i][2] > hi:
            hi, ih = cs[i][2], i
        if lo is None or cs[i][3] < lo:
            lo, il = cs[i][3], i
    N = 60
    i0 = k - N + 1
    mx, my = (N - 1) / 2.0, sum(C[i0:]) / float(N)
    sl = sum((i - mx) * (C[i0 + i] - my) for i in range(N)) / (sum((i - mx) ** 2 for i in range(N)) or 1e-9)
    H, L = piv(cs, k - 120, k + 1)
    lt = None
    if len(L) >= 2 and cs[L[-1]][3] > cs[L[-2]][3]:
        a_, b_ = L[-2], L[-1]
        lt = ('LTA', cs[a_][3] + (cs[b_][3] - cs[a_][3]) * (k - a_) / float(b_ - a_))
    elif len(H) >= 2 and cs[H[-1]][2] < cs[H[-2]][2]:
        a_, b_ = H[-2], H[-1]
        lt = ('LTB', cs[a_][2] + (cs[b_][2] - cs[a_][2]) * (k - a_) / float(b_ - a_))
    H2, L2 = piv(cs, k - 240, k - 3)
    lv = sorted([cs[i][2] for i in H2] + [cs[i][3] for i in L2])
    Z, g = [], []
    for v in lv:
        if g and v - g[0] > .6 * at:
            if len(g) >= 3:
                Z.append(sum(g) / len(g))
            g = []
        g.append(v)
    if len(g) >= 3:
        Z.append(sum(g) / len(g))
    Z.sort(key=lambda z: abs(z - p))
    u, d = 'u', 'd'
    V = {}
    if len(H) > 1 and len(L) > 1:
        V['pv'] = u if cs[H[-1]][2] > cs[H[-2]][2] and cs[L[-1]][3] > cs[L[-2]][3] else d if cs[H[-1]][2] < cs[H[-2]][2] and cs[L[-1]][3] < cs[L[-2]][3] else 'n'
    else:
        V['pv'] = 'n'
    V['om'] = u if p > e9[k] > e21[k] else d if p < e9[k] < e21[k] else 'n'
    pos = (p - lo) / ((hi - lo) or 1e-9)
    V['ra'] = (u if pos > .382 else d) if il < ih else (d if pos < .618 else u)
    V['bu'] = u if sl > at * .02 else d if sl < -at * .02 else 'n'
    V['te'] = 'n' if R[k] >= 78 or R[k] <= 22 else u if R[k] > 50 else d
    V['rc'] = u if sl > 0 else d
    V['lm'] = 'n' if not lt else ((u if p > lt[1] else d) if lt[0] == 'LTA' else (d if p < lt[1] else u))
    V['et'] = V['pv']
    V['mu'] = (u if p > Z[0] else d) if Z else 'n'
    V['el'] = (u if p > bb[0] else d) if bb else 'n'
    V['nv'] = 'n' if not nvm else u if p > max(nvm) else d if p < min(nvm) else 'n'
    V['tr'] = u if st > 0 else d
    V['pu'] = u if mh > 0 else d
    V['ga'] = u if stK > stD else d
    V['fo'] = 'n' if adx < 20 else u if pdi > ndi else d
    V['pi'] = u if p > PP else d
    return {'V': V, 'atr': at, 'adx': adx, 'rsi': R[k], 'p': p}


I16 = [('pv', 'Picos e Vales'), ('om', 'Onda das Médias'), ('ra', 'Régua Áurea'), ('bu', 'Bússola'), ('te', 'Termômetro'), ('rc', 'Radar de Canal'),
       ('lm', 'Linha Mestra'), ('et', 'Escada de Topos'), ('mu', 'Muralha'), ('el', 'Elástico'), ('nv', 'Nuvem'), ('tr', 'Trilho'),
       ('pu', 'Pulso'), ('ga', 'Gatilho'), ('fo', 'Força'), ('pi', 'Pivôs')]


def _lado(v):
    return 'u' if v else 'd'


def _brt_min(t):
    d = datetime.fromtimestamp(t, BRT)
    return d.hour * 60 + d.minute, d


# ============================ as 6 estratégias ============================
# cada uma recebe as velas FECHADAS (cs) e a config dela (x) e devolve
# {'leit': [[nome, 'u'|'d'|'n'|'', texto]], 'fase': texto, 'nota': 0-99, 'gat': None | {'dir','alvo','stop','mot','tag','tv'}}

def e_ouro(cs, x, s, agora, px, g=300):
    out = {'leit': [], 'fase': '', 'nota': 0, 'gat': None}
    if len(cs) < 60:
        out['fase'] = 'juntando velas'
        return out
    mm, dd = _brt_min(agora)
    ses = None
    for k in (x.get('ses') or ['lon', 'ny']):
        nm, a, b = SESS[k]
        if a <= mm < b:
            ses = k
            break
    at = atr(cs[-100:])
    prox = None
    for k in (x.get('ses') or ['lon', 'ny']):
        nm, a, b = SESS[k]
        if mm < a and (prox is None or a < prox[1]):
            prox = (nm, a)
    if not ses:
        out['leit'] = [['Caixa da madrugada', '', 'espera a sessão'], ['Sessão aberta', 'n', 'fora do horário'], ['Rompimento', '', '—'], ['Reteste', '', '—'],
                       ['Força (ADX)', '', '—'], ['Volatilidade', '', '%.2f%%' % (at / cs[-1][4] * 100)]]
        out['fase'] = ('esperando a abertura de %s (%02dh%02d)' % (prox[0], prox[1] // 60, prox[1] % 60)) if prox else 'fora das sessões escolhidas: espera o próximo dia'
        return out
    nm, a, b = SESS[ses]
    ini = int(dd.replace(hour=a // 60, minute=a % 60, second=0, microsecond=0).timestamp())
    jan = {'2h': 7200, '4h': 14400}.get(x.get('cx'), None)
    if jan is None:
        jan = ini - int(dd.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()) if ses != 'asia' else 6 * 3600
        jan = max(jan, 7200)
    cx = [c for c in cs if ini - jan <= c[0] < ini]
    if len(cx) < 8:
        out['fase'] = 'sem velas suficientes para a caixa de %s' % nm
        return out
    top, bot = max(c[2] for c in cx), min(c[3] for c in cx)
    h = top - bot
    pr = cs[-1][4]
    ok_h = .0006 * pr <= h <= .02 * pr and h >= .5 * at
    adx, pdi, ndi = dmi(cs[-100:])
    dep = [c for c in cs if c[0] >= ini]
    c = cs[-1]
    rom = None
    for i, q in enumerate(dep):
        if q[4] > top:
            rom = ('u', i)
            break
        if q[4] < bot:
            rom = ('d', i)
            break
    out['leit'] = [['Caixa da madrugada', 'n', '%s – %s' % (_px(s, bot), _px(s, top))], ['Sessão aberta', 'u', nm],
                   ['Rompimento', (rom[0] if rom else 'n'), ('para CIMA' if rom and rom[0] == 'u' else 'para BAIXO' if rom else 'ainda dentro')],
                   ['Reteste', 'n', '—'], ['Força (ADX)', 'u' if adx >= 20 else 'n', '%.0f' % adx], ['Volatilidade', 'n', '%.2f%%' % (at / pr * 100)]]
    out['nota'] = int(min(99, 40 + adx + (20 if rom else 0)))
    out['caixa'] = [round(bot, 6), round(top, 6), ini - jan, ini]
    if not ok_h:
        out['fase'] = 'caixa de %s fora do tamanho bom (%.2f%%): não opera hoje nesta sessão' % (nm, h / pr * 100)
        return out
    alv = float(x.get('alvo') or 1)
    conf = x.get('conf') or 'fecha'
    sid = '%s:%s' % (dd.strftime('%Y%m%d'), ses)
    base = {'sid': sid, 'caixa': out['caixa']}
    if conf == 'toque' and px:
        if px > top + .05 * h:
            out['gat'] = dict(base, dir='u', alvo=top + alv * h, stop=(top + bot) / 2, tag='TOQUE NO TOPO', mot='%s rompeu o topo da caixa na abertura de %s' % (NOME[s], nm), tv=sid)
        elif px < bot - .05 * h:
            out['gat'] = dict(base, dir='d', alvo=bot - alv * h, stop=(top + bot) / 2, tag='TOQUE NO FUNDO', mot='%s rompeu o fundo da caixa na abertura de %s' % (NOME[s], nm), tv=sid)
        out['fase'] = 'preço dentro da caixa · esperando o toque fora' if not out['gat'] else 'rompeu a caixa'
        return out
    if not rom:
        out['fase'] = 'sessão de %s aberta · preço dentro da caixa' % nm
        return out
    d, i = rom
    if conf == 'fecha':
        if i == len(dep) - 1:
            lvl = top if d == 'u' else bot
            out['gat'] = dict(base, dir=d, alvo=lvl + (alv * h if d == 'u' else -alv * h), stop=(top + bot) / 2, tag='ROMPEU A CAIXA',
                              mot='vela de 5 min fechou %s da caixa na abertura de %s' % ('ACIMA' if d == 'u' else 'ABAIXO', nm), tv=sid)
        out['fase'] = 'rompeu %s · %s' % ('para cima' if d == 'u' else 'para baixo', 'entrando' if out['gat'] else 'já passou do ponto de entrada')
        return out
    # reteste: depois de fechar fora, uma vela volta a tocar a borda e fecha fora de novo (até 6 velas depois)
    lvl = top if d == 'u' else bot
    ult = len(dep) - 1
    tocou = (c[3] <= lvl + .15 * h and c[4] > lvl) if d == 'u' else (c[2] >= lvl - .15 * h and c[4] < lvl)
    out['leit'][3] = ['Reteste', d if tocou else 'n', 'voltou e segurou' if tocou else 'esperando voltar na borda']
    if ult > i and ult - i <= 6 and tocou:
        out['gat'] = dict(base, dir=d, alvo=lvl + (alv * h if d == 'u' else -alv * h), stop=(top + bot) / 2, tag='RETESTE',
                          mot='rompeu a caixa, voltou para testar a borda e segurou (%s)' % nm, tv=sid)
    out['fase'] = 'rompeu · ' + ('reteste confirmado' if out['gat'] else 'esperando o reteste da borda' if ult - i <= 6 else 'reteste não veio a tempo')
    return out


def _tend(cs, fil):
    C = [c[4] for c in cs]
    k = len(C) - 1
    e50, e200 = ema(C, 50), ema(C, 200)
    adx, pdi, ndi = dmi(cs[-120:])
    nvm = nuvem(cs, k)
    p = C[k]
    vt = {}
    vt['mm'] = 'u' if e50[k] > e200[k] and p > e50[k] else 'd' if e50[k] < e200[k] and p < e50[k] else 'n'
    vt['nv'] = 'n' if not nvm else 'u' if p > max(nvm) else 'd' if p < min(nvm) else 'n'
    vt['adx'] = 'n' if adx < 25 else 'u' if pdi > ndi else 'd'
    sel = [vt[f] for f in (fil or ['mm', 'adx'])]
    d = sel[0] if sel and all(v == sel[0] for v in sel) and sel[0] != 'n' else None
    return d, vt, adx, e50, e200


def e_cripto(cs, x, s, agora, px, g=900):
    out = {'leit': [], 'fase': '', 'nota': 0, 'gat': None}
    if len(cs) < 220:
        out['fase'] = 'juntando velas (%d de 220)' % len(cs)
        return out
    d, vt, adx, e50, e200 = _tend(cs, x.get('fil'))
    C = [c[4] for c in cs]
    k = len(C) - 1
    e21 = ema(C, 21)
    at = atr(cs[-120:])
    c, c1 = cs[k], cs[k - 1]
    tocou = any((cs[k - j][3] <= e21[k - j] * 1.0004) if d == 'u' else (cs[k - j][2] >= e21[k - j] * .9996) for j in range(0, 3)) if d else False
    out['leit'] = [['Médias 50/200', vt['mm'], ''], ['Nuvem', vt['nv'], ''], ['Força ADX', vt['adx'], '%.0f' % adx],
                   ['Recuo na média', (d if tocou else 'n') if d else 'n', 'tocou a média 21' if tocou else '—'],
                   ['Corpo da vela', 'u' if c[4] > c[1] else 'd', ''], ['Tendência', d or 'n', 'ALTA' if d == 'u' else 'BAIXA' if d == 'd' else 'sem tendência firme']]
    out['nota'] = int(min(99, 35 + adx + (15 if d else 0) + (10 if tocou else 0)))
    if not d:
        out['fase'] = 'sem tendência firme (os filtros não concordam)'
        return out
    gat = None
    if (x.get('ent') or 'recuo') == 'recuo':
        if tocou and ((c[4] > e21[k] and c[4] > c[1] and c[4] > c1[2]) if d == 'u' else (c[4] < e21[k] and c[4] < c[1] and c[4] < c1[3])):
            gat = ('RECUO NA MÉDIA', 'recuou até a média 21 e voltou a favor da tendência')
    else:
        H20, L20 = max(q[2] for q in cs[k - 20:k]), min(q[3] for q in cs[k - 20:k])
        if (d == 'u' and c[4] > H20 and c1[4] <= H20) or (d == 'd' and c[4] < L20 and c1[4] >= L20):
            gat = ('ROMPEU O TOPO' if d == 'u' else 'ROMPEU O FUNDO', 'rompeu a máxima/mínima das últimas 20 velas a favor da tendência')
    if not gat:
        out['fase'] = 'tendência de %s · esperando %s' % ('ALTA' if d == 'u' else 'BAIXA', 'o recuo até a média 21' if (x.get('ent') or 'recuo') == 'recuo' else 'o rompimento')
        return out
    ext = min(q[3] for q in cs[k - 8:k + 1]) if d == 'u' else max(q[2] for q in cs[k - 8:k + 1])
    dist = abs(c[4] - ext) + .2 * at
    dist = max(at, min(3 * at, dist))
    stop = c[4] - dist if d == 'u' else c[4] + dist
    R_ = 4 if (x.get('sai') or 'trail') == 'trail' else 2
    alvo = c[4] + R_ * dist if d == 'u' else c[4] - R_ * dist
    out['gat'] = {'dir': d, 'alvo': alvo, 'stop': stop, 'tag': gat[0], 'mot': gat[1], 'tv': c[0], 'trail': 2.5 * at if R_ == 4 else 0}
    out['fase'] = 'sinal: ' + gat[1]
    return out


def e_titan(cs, x, s, agora, px, g=300):
    out = {'leit': [], 'fase': '', 'nota': 0, 'gat': None}
    if len(cs) < 150:
        out['fase'] = 'juntando velas (%d de 150)' % len(cs)
        return out
    A = v16(cs)
    V = A['V']
    nu, nd = sum(1 for v in V.values() if v == 'u'), sum(1 for v in V.values() if v == 'd')
    out['leit'] = [[nm, V[k], ''] for k, nm in I16]
    out['votos'] = [nu, nd]
    N = int(x.get('n') or 11)
    jeito = x.get('jeito') or 'ambos'
    d = 'u' if nu > nd else 'd' if nd > nu else None
    out['nota'] = int(max(nu, nd) / 16.0 * 100)
    k = len(cs) - 1
    at, p = A['atr'], cs[k][4]
    gat = None
    if jeito in ('pad', 'ambos'):
        Pd = _padroes(cs)
        melhor = None
        for kk in ('cn', 'lt', 'es', 'sr', 'bb'):
            q = Pd.get(kk) or {}
            if not q.get('gat'):
                continue
            apoio = nu if q['dir'] == 'u' else nd
            if jeito == 'ambos' and apoio < N - 2:
                continue
            if melhor is None or apoio > melhor[1]:
                melhor = (kk, apoio, q)
        if melhor:
            kk, apoio, q = melhor
            stop = q.get('stop')
            if stop is None or abs(p - stop) < .6 * at:
                stop = p - at if q['dir'] == 'u' else p + at
            alvo = q.get('alvo')
            if alvo is None or abs(alvo - p) < .8 * at:
                alvo = p + 1.5 * at if q['dir'] == 'u' else p - 1.5 * at
            gat = {'dir': q['dir'], 'alvo': alvo, 'stop': stop, 'tag': q.get('tag') or NPAD[kk], 'mot': '%s: %s · %d de 16 a favor' % (NPAD[kk], q.get('txt'), apoio), 'tv': cs[k][0], 'pad': kk}
    if not gat and jeito in ('conf', 'ambos') and d and max(nu, nd) >= N:
        na = 0 if int(x.get('cont') or 0) else sum(1 for v in v16(cs[:-1])['V'].values() if v == d)   # TITAN-V2: com 'cont' vale enquanto a confluência se mantém
        if na < N:   # a confluência acabou de chegar (não entra em toda vela)
            gat = {'dir': d, 'alvo': p + 2 * at if d == 'u' else p - 2 * at, 'stop': p - 1.5 * at if d == 'u' else p + 1.5 * at,
                   'tag': 'CONFLUÊNCIA %d/16' % max(nu, nd), 'mot': '%d das 16 análises concordam com %s' % (max(nu, nd), 'ALTA' if d == 'u' else 'BAIXA'), 'tv': cs[k][0]}
    if gat and int(x.get('cont') or 0):
        gat['sid'] = 'v%d' % int(cs[k][0])   # TITAN-V2: no máximo 1 entrada por vela em cada mercado
    out['gat'] = gat
    out['fase'] = ('sinal: ' + gat['mot']) if gat else '%d ▲ × %d ▼ das 16 · precisa de %d%s' % (nu, nd, N, ' ou um padrão' if jeito != 'conf' else '')
    return out


def e_atlas(cs, x, s, agora, px, g=300):
    out = {'leit': [], 'fase': '', 'nota': 0, 'gat': None}
    if len(cs) < 60:
        out['fase'] = 'juntando velas'
        return out
    C = [c[4] for c in cs]
    k = len(C) - 1
    kb = float(x.get('bd') or 2)
    b0, b1 = bands(C, k, 20, kb), bands(C, k - 1, 20, kb)
    R = rsi_s(C[-200:])
    hi = int(x.get('rsi') or 75)
    lo = 100 - hi
    adx, pdi, ndi = dmi(cs[-120:])
    at = atr(cs[-120:])
    c, c1 = cs[k], cs[k - 1]
    prot = x.get('prot') if isinstance(x.get('prot'), list) else ['adx']
    forte = 'adx' in prot and adx > 25
    mm, dd = _brt_min(agora)
    noticia = 'news' in prot and dd.weekday() < 5 and any(abs(mm - t) <= 20 for t in NOTICIA)
    dist = (c[4] - b0[0]) / ((b0[1] - b0[0]) or 1e-9)
    out['leit'] = [['Banda superior', 'd' if c1[4] > b1[1] else 'n', _px(s, b0[1])], ['Banda inferior', 'u' if c1[4] < b1[2] else 'n', _px(s, b0[2])],
                   ['Termômetro', 'd' if R[-2] >= hi else 'u' if R[-2] <= lo else 'n', '%.0f' % R[-1]], ['Força ADX', 'n' if not forte else 'd', '%.0f%s' % (adx, ' · forte demais' if forte else '')],
                   ['Vela de reversão', 'u' if c[4] > c[1] else 'd', ''], ['Distância da média', 'n', '%.1f desvios' % (dist * kb)]]
    out['nota'] = int(min(99, 40 + abs(R[-2] - 50) * 1.1 + max(0, 25 - adx)))
    if forte:
        out['fase'] = 'tendência forte (ADX %.0f): fica de fora' % adx
        return out
    if noticia:
        out['fase'] = 'perto de horário de notícia: fica de fora'
        return out
    gat = None
    meio = (x.get('alvo') or 'media') == 'meio'
    if c1[4] > b1[1] and R[-2] >= hi and c[4] < c[1] and c[4] < b0[1]:
        alvo = b0[0] if not meio else (c[4] + b0[0]) / 2
        gat = {'dir': 'd', 'alvo': alvo, 'stop': max(c[2], c1[2]) + .3 * at, 'tag': 'VOLTA À MÉDIA', 'mot': 'esticou acima da banda (termômetro %.0f) e virou' % R[-2], 'tv': c[0]}
    elif c1[4] < b1[2] and R[-2] <= lo and c[4] > c[1] and c[4] > b0[2]:
        alvo = b0[0] if not meio else (c[4] + b0[0]) / 2
        gat = {'dir': 'u', 'alvo': alvo, 'stop': min(c[3], c1[3]) - .3 * at, 'tag': 'VOLTA À MÉDIA', 'mot': 'esticou abaixo da banda (termômetro %.0f) e virou' % R[-2], 'tv': c[0]}
    out['gat'] = gat
    out['fase'] = ('sinal: ' + gat['mot']) if gat else 'medindo o esticamento (termômetro %.0f)' % R[-1]
    return out


ZONAS = {'382': (.30, .44), '50': (.44, .56), '618': (.56, .70)}


def e_fenix(cs, x, s, agora, px, g=300):
    out = {'leit': [], 'fase': '', 'nota': 0, 'gat': None}
    if len(cs) < 220:
        out['fase'] = 'juntando velas (%d de 220)' % len(cs)
        return out
    C = [c[4] for c in cs]
    k = len(C) - 1
    p = C[k]
    e9, e50, e200 = ema(C, 9), ema(C, 50), ema(C, 200)
    base = x.get('base') or 'mm50'
    if base == 'mm50200':
        d = 'u' if e50[k] > e200[k] and p > e200[k] else 'd' if e50[k] < e200[k] and p < e200[k] else None
    elif base == 'nuvem':
        nv = nuvem(cs, k)
        d = None if not nv else 'u' if p > min(nv) and e50[k] > e50[k - 10] else 'd' if p < max(nv) and e50[k] < e50[k - 10] else None
    else:
        d = 'u' if p > e50[k] * .998 and e50[k] > e50[k - 10] else 'd' if p < e50[k] * 1.002 and e50[k] < e50[k - 10] else None
    at = atr(cs[-120:])
    out['leit'] = [['Tendência base', d or 'n', 'ALTA' if d == 'u' else 'BAIXA' if d == 'd' else 'sem tendência'], ['Correção', 'n', '—'], ['Zona da Régua', 'n', '—'],
                   ['Vela de força', 'n', '—'], ['Média 9', 'u' if p > e9[k] else 'd', ''], ['Alvo livre', 'n', '—']]
    if not d:
        out['fase'] = 'esperando uma tendência firme'
        return out
    W = cs[k - 60:k - 1]
    if d == 'u':
        ih = max(range(len(W)), key=lambda i: W[i][2])
        H = W[ih][2]
        Lo = min(q[3] for q in cs[max(0, k - 60 + ih - 40):k - 60 + ih + 1])
        ab = cs[k - 60 + ih + 1:k + 1]
        if not ab:
            out['fase'] = 'preço no topo: esperando a correção'
            return out
        fundo = min(q[3] for q in ab)
        rr = (H - fundo) / ((H - Lo) or 1e-9)
        ifundo = max(i for i, q in enumerate(ab) if q[3] == fundo)
    else:
        il = max(range(len(W)), key=lambda i: -W[i][3])
        H = W[il][3]
        Lo = max(q[2] for q in cs[max(0, k - 60 + il - 40):k - 60 + il + 1])
        ab = cs[k - 60 + il + 1:k + 1]
        if not ab:
            out['fase'] = 'preço no fundo: esperando a correção'
            return out
        fundo = max(q[2] for q in ab)
        rr = (fundo - H) / ((Lo - H) or 1e-9)
        ifundo = max(i for i, q in enumerate(ab) if q[2] == fundo)
    imp = abs(H - Lo)
    zs = [ZONAS[z] for z in (x.get('zonas') or ['50', '618']) if z in ZONAS]
    na = any(a <= rr <= b for a, b in zs)
    c, c1 = cs[k], cs[k - 1]
    forca = (c[4] > c[1] and (c[4] - c[1]) >= .6 * (c[2] - c[3]) and c[4] > c1[2]) if d == 'u' else (c[4] < c[1] and (c[1] - c[4]) >= .6 * (c[2] - c[3]) and c[4] < c1[3])
    cruz = (c[4] > e9[k] and c1[4] <= e9[k - 1]) if d == 'u' else (c[4] < e9[k] and c1[4] >= e9[k - 1])
    out['leit'][1] = ['Correção', 'n', '%.0f%% do impulso' % (rr * 100)]
    out['leit'][2] = ['Zona da Régua', d if na else 'n', 'dentro da zona' if na else 'fora da zona']
    out['leit'][3] = ['Vela de força', d if forca else 'n', 'apareceu' if forca else '—']
    out['leit'][4] = ['Média 9', d if cruz else ('u' if p > e9[k] else 'd'), 'cruzou agora' if cruz else '']
    out['nota'] = int(min(99, 40 + (25 if na else 0) + (15 if forca else 0) + (10 if cruz else 0)))
    if imp < 3 * at:
        out['fase'] = 'impulso pequeno demais: esperando um movimento maior'
        return out
    if not na or len(ab) - 1 - ifundo > 12 or rr > .78:
        out['fase'] = 'correção em %.0f%% · esperando entrar na zona' % (rr * 100)
        return out
    gt = x.get('gat') or 'ambos'
    ok = forca and cruz if gt == 'ambos' else forca if gt == 'forca' else cruz
    if not ok:
        out['fase'] = 'na zona de %.0f%% · esperando o renascimento' % (rr * 100)
        return out
    alvo = H if (x.get('alvo') or 'topo') == 'topo' else (H + .272 * imp if d == 'u' else H - .272 * imp)
    stop = fundo - .3 * at if d == 'u' else fundo + .3 * at
    out['leit'][5] = ['Alvo livre', d, _px(s, alvo)]
    out['gat'] = {'dir': d, 'alvo': alvo, 'stop': stop, 'tag': 'RENASCEU', 'mot': 'corrigiu %.0f%% (zona da Régua Áurea) e voltou com força' % (rr * 100), 'tv': c[0]}
    out['fase'] = 'sinal: ' + out['gat']['mot']
    return out


def e_orion(cs, x, s, agora, px, g=300):
    """Órion: roda as estratégias escolhidas e dá uma nota; só vale sinal com nota mínima"""
    out = {'leit': [], 'fase': '', 'nota': 0, 'gat': None}
    if len(cs) < 220:
        out['fase'] = 'juntando velas (%d de 220)' % len(cs)
        return out
    est = x.get('est') or ['ten', 'rom', 'vol']
    res = []
    if 'ten' in est:
        r = e_cripto(cs, {'fil': ['mm', 'adx'], 'ent': 'recuo', 'sai': '2r'}, s, agora, px)
        res.append(('Tendência', r))
    if 'rom' in est:
        r = e_cripto(cs, {'fil': ['adx'], 'ent': 'rompe', 'sai': '2r'}, s, agora, px)
        res.append(('Rompimento', r))
    if 'vol' in est:
        r = e_atlas(cs, {'bd': 2, 'rsi': 70, 'prot': ['adx']}, s, agora, px)
        res.append(('Volta à média', r))
    adx = dmi(cs[-120:])[0]
    melhor = max(res, key=lambda z: z[1]['nota']) if res else None
    out['leit'] = [[nm, (r['gat'] or {}).get('dir') or 'n', 'nota %d' % r['nota']] for nm, r in res] + [['Força ADX', 'n', '%.0f' % adx]]
    out['nota'] = melhor[1]['nota'] if melhor else 0
    gats = [(nm, r) for nm, r in res if r['gat']]
    if gats:
        nm, r = max(gats, key=lambda z: z[1]['nota'])
        out['nota'] = r['nota']
        if r['nota'] >= int(x.get('nmin') or 80):
            out['gat'] = dict(r['gat'], mot='%s (nota %d): %s' % (nm, r['nota'], r['gat']['mot']), tag=nm.upper())
            out['fase'] = 'sinal: ' + out['gat']['mot']
        else:
            out['fase'] = '%s armou com nota %d (precisa de %d)' % (nm, r['nota'], int(x.get('nmin') or 80))
    else:
        out['fase'] = 'nota %d · %s' % (out['nota'], melhor[1]['fase'] if melhor else '')
    return out


# ============================ ALPHA SINAIS SMC (SINAIS-SMC-V1) ============================
# A regra que passou no Laboratório do Alpha Global (treino e conferência): SMC — depois de um rompimento de
# estrutura (BOS), entra quando o preço volta ao order block e fecha a favor (velas de 5 min), a favor da tendência do
# diário (fechamento acima/abaixo da EMA 20 do diário), stop 1× ATR de 1 h e alvo 2× ATR de 1 h.
SMC_MKS = ['frxXAUUSD', 'cryBTCUSD', 'frxEURUSD', 'cryETHUSD', 'frxXAGUSD']
SMC_SX = {'a12': (1.0, 2.0), 'a153': (1.5, 3.0)}
SMC_K = 3


def smc_le(cs):
    """porta do global-smc.js (analisa): só usa velas até i. Devolve (sinal da última vela, tendência, order block do sinal, último evento)"""
    n = len(cs)
    SH, SL, obs, ev = [], [], [], []
    tr, lastSH, lastSL, sig, zona = 0, None, None, 0, None
    for i in range(n):
        j = i - SMC_K
        if j >= SMC_K:
            isH = isL = True
            for q in range(j - SMC_K, j + SMC_K + 1):
                if q == j:
                    continue
                if cs[q][2] >= cs[j][2]:
                    isH = False
                if cs[q][3] <= cs[j][3]:
                    isL = False
            if isH:
                lastSH = {'i': j, 'p': cs[j][2], 'br': False}
                SH.append(lastSH)
            if isL:
                lastSL = {'i': j, 'p': cs[j][3], 'br': False}
                SL.append(lastSL)
        b = cs[i]
        if lastSH and not lastSH['br'] and b[4] > lastSH['p']:
            lastSH['br'] = True
            ev.append({'t': 'CHoCH' if tr == -1 else 'BOS', 'd': 1, 'i': i, 'p': lastSH['p']})
            tr = 1
            for u in range(i - 1, max(0, i - 25) - 1, -1):
                if cs[u][4] < cs[u][1]:
                    obs.append({'d': 1, 'h': cs[u][2], 'l': cs[u][3], 'i0': u, 'i': i, 'viva': True, 'tocou': False})
                    break
        if lastSL and not lastSL['br'] and b[4] < lastSL['p']:
            lastSL['br'] = True
            ev.append({'t': 'CHoCH' if tr == 1 else 'BOS', 'd': -1, 'i': i, 'p': lastSL['p']})
            tr = -1
            for w in range(i - 1, max(0, i - 25) - 1, -1):
                if cs[w][4] > cs[w][1]:
                    obs.append({'d': -1, 'h': cs[w][2], 'l': cs[w][3], 'i0': w, 'i': i, 'viva': True, 'tocou': False})
                    break
        sig, zona = 0, None
        for z in reversed(obs[-8:]):
            if not z['viva'] or z['i'] >= i:
                continue
            if z['d'] > 0:
                if b[4] < z['l']:
                    z['viva'] = False
                    continue
                if not z['tocou'] and b[3] <= z['h']:
                    z['tocou'] = True
                    if tr == 1 and b[4] > z['l']:
                        sig, zona = 1, z
            else:
                if b[4] > z['h']:
                    z['viva'] = False
                    continue
                if not z['tocou'] and b[2] >= z['l']:
                    z['tocou'] = True
                    if tr == -1 and b[4] < z['h']:
                        sig, zona = -1, z
    return sig, tr, zona, (ev[-1] if ev else None)


def smc_diario(s):
    D = fechadas(list(VELAS.get((s, 86400)) or []), 86400)
    if len(D) < 21:
        return 0
    e = ema([c[4] for c in D], 20)
    return 1 if D[-1][4] > e[-1] else -1


def e_smc(cs, x, s, agora, px, g=300):
    out = {'leit': [], 'fase': '', 'nota': 0, 'gat': None}
    if len(cs) < 80:
        out['fase'] = 'juntando velas (%d de 80)' % len(cs)
        return out
    sig, tr, z, ev = smc_le(cs[-300:])
    H = fechadas(list(VELAS.get((s, 3600)) or []), 3600)
    a1h = atr(H, 14) if len(H) > 20 else 0
    dia = smc_diario(s)
    usa_dia = int(x.get('dia') if x.get('dia') is not None else 1)
    out['leit'] = [['Estrutura (BOS)', 'u' if tr > 0 else 'd' if tr < 0 else 'n', ''], ['Diário (EMA 20)', 'u' if dia > 0 else 'd' if dia < 0 else 'n', ''],
                   ['Reteste do order block', 'u' if sig > 0 else 'd' if sig < 0 else 'n', '']]
    out['votos'] = [sum(1 for v in (tr, dia, sig) if v > 0), sum(1 for v in (tr, dia, sig) if v < 0)]
    out['nota'] = int(100 * max(out['votos']) / 3.0)
    lado = {1: 'ALTA', -1: 'BAIXA'}
    if not sig:
        out['fase'] = 'estrutura de %s%s · esperando o preço voltar ao order block' % (lado.get(tr, 'lado nenhum'), (' · diário de ' + lado[dia]) if dia else '')
        return out
    if usa_dia and dia and sig != dia:
        out['fase'] = 'reteste do order block de %s, mas o diário está de %s: fica de fora' % (lado[sig], lado[dia])
        return out
    if usa_dia and not dia:
        out['fase'] = 'reteste do order block, mas ainda sem o diário (juntando velas)'
        return out
    if not a1h > 0:
        out['fase'] = 'reteste do order block, mas sem o ATR de 1 h ainda'
        return out
    a1, a2 = SMC_SX.get(x.get('sx') or 'a12', SMC_SX['a12'])
    p = cs[-1][4]
    stop, alvo = (p - a1 * a1h, p + a2 * a1h) if sig > 0 else (p + a1 * a1h, p - a2 * a1h)
    tags = ['%s %s' % ((ev or {}).get('t') or 'BOS', '↑' if sig > 0 else '↓'), 'reteste do OB de %s' % ('demanda' if sig > 0 else 'oferta')]
    if usa_dia:
        tags.append('diário a favor')
    out['gat'] = {'dir': 'u' if sig > 0 else 'd', 'alvo': alvo, 'stop': stop, 'tag': 'SMC', 'tv': cs[-1][0], 'sid': 'smc%d' % int(cs[-1][0]),
                  'mot': 'SMC: %s · stop %g× e alvo %g× o ATR de 1 h' % (' · '.join(tags), a1, a2), 'tags': tags, 'ob': [z['h'], z['l']] if z else None, 'atr': a1h}
    out['fase'] = 'sinal: ' + out['gat']['mot']
    return out


ESTR = {'ouro': e_ouro, 'cripto': e_cripto, 'titan': e_titan, 'orion': e_orion, 'atlas': e_atlas, 'fenix': e_fenix, 'smc': e_smc}
CASAS = {'frxXAUUSD': 2, 'frxXAGUSD': 3, 'frxXPTUSD': 2, 'frxXPDUSD': 2, 'cryBTCUSD': 1, 'cryETHUSD': 2, 'frxEURUSD': 5}


def _px(s, v):
    try:
        return ('%.' + str(CASAS.get(s, 2)) + 'f') % float(v)
    except Exception:
        return '—'


def escolhe_mult(da, ds, mq, Lm, rr):
    """LINHA-GLOBAL-V1.1: o maior multiplicador (até o escolhido) em que o limite cabe na entrada (≤ 90% dela),
    e só se o alvo for pelo menos rr× o limite. Devolve (mult, '') ou (None, motivo)."""
    if da <= 0 or ds <= 0:
        return None, 'alvo ou limite inválido'
    if rr and da / ds < rr - 1e-9:
        return None, 'o alvo (%.2f%%) é menor que %s× o limite (%.2f%%)' % (da * 100, ('%g' % rr).replace('.', ','), ds * 100)
    ok = sorted(v for v in (Lm or [mq]) if v <= mq) or ([min(Lm)] if Lm else [mq])
    cabe = [v for v in ok if v * ds <= 0.9]
    if not cabe:
        return None, 'o limite fica longe demais até com ×%d' % ok[0]
    return max(cabe), ''


_RADAR = {}   # TITAN-V2: cache do radar com o robô desligado


def fechadas(cs, g, agora=None):
    """só as velas já fechadas (a última do leitor ainda está se formando)"""
    agora = agora or time.time()
    if cs and cs[-1][0] + g > agora:
        return cs[:-1]
    return cs


def _sinal(rb, s, x, agora=None, px=None, cs=None):
    g = int(x.get('g') or ROBOS[rb]['g'])
    agora = agora or time.time()
    if cs is None:
        cs = fechadas(list(VELAS.get((s, g)) or []), g, agora)
    try:
        return ESTR[rb](cs, x, s, agora, px, g)
    except Exception as e:
        log('estrategia', rb, s, str(e)[:160])
        return {'leit': [], 'fase': 'erro na análise: %s' % str(e)[:80], 'nota': 0, 'gat': None}


def aberto(s):
    t = ULT.get(s)
    return bool(t) and time.time() - t[0] < 180


class NuvemGlobal(object):
    def __init__(self):
        self.kv = KV()
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.pid = None
        self.lider = False
        self.trab = {}
        self.lock = threading.Lock()
        self.lk_ops = threading.Lock()
        self.cache = {}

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
            log('threads no processo', self.pid)

    # ---- guarda: chave = conta:robo ----
    def cfg(self, conta, rb=None):
        if rb is None and ':' in str(conta):
            conta, rb = str(conta).split(':', 1)
        if rb is None:   # (ganchos do push chamam cfg(conta)): devolve o robô ligado mais recente
            us = [self.kv.jget(P + 'u:%s:%s' % (conta, r)) or {} for r in ROBOS]
            us = [u for u in us if u]
            return max(us, key=lambda u: u.get('t_upd') or 0) if us else {}
        return self.kv.jget(P + 'u:%s:%s' % (conta, rb)) or {}

    def salva(self, conta, rb, u):
        self.kv.jset(P + 'u:%s:%s' % (conta, rb), {k: v for k, v in u.items() if k != 'ligado'}, ex=86400 * 30)

    def ligado(self, conta, rb):
        return self.kv.get(P + 'on:%s:%s' % (conta, rb)) == '1'

    def liga(self, conta, rb, on):
        self.kv.set(P + 'on:%s:%s' % (conta, rb), '1' if on else '0')

    def lista(self):
        return self.kv.jget(K_LISTA, []) or []

    def pedidos(self):
        d = self.kv.jget(P + 'pede', {}) or {}
        out = []
        for k, t in d.items():
            try:
                s, g = k.split('|')
                if s in MERC and int(g) in GRANS and time.time() - float(t) < 90:
                    out.append((s, int(g)))
            except Exception:
                pass
        return out

    def pede(self, s, g):
        if s not in MERC or g not in GRANS:
            return
        d = self.kv.jget(P + 'pede', {}) or {}
        k = '%s|%d' % (s, g)
        if time.time() - float(d.get(k) or 0) > 20:
            d[k] = int(time.time())
            self.kv.jset(P + 'pede', {m: t for m, t in d.items() if time.time() - float(t) < 120}, ex=300)

    def op_log(self, conta, reg):
        """V1.2: resultados (com pl) numa lista só deles, que guarda até 1000 por conta por 60 dias; avisos numa lista curta"""
        res = isinstance(reg, dict) and reg.get('pl') is not None and not reg.get('aviso')
        k = P + ('opsr:' if res else 'ops:') + conta
        with self.lk_ops:
            L = self.kv.jget(k, []) or []
            L.insert(0, reg)
            self.kv.jset(k, L[:1000] if res else L[:200], ex=86400 * (60 if res else 30))

    def ops(self, conta, rb=None, nr=300, na=60):
        R = [o for o in (self.kv.jget(P + 'opsr:' + conta, []) or []) if not rb or o.get('rb') == rb][:nr]
        A0 = [o for o in (self.kv.jget(P + 'ops:' + conta, []) or []) if not rb or o.get('rb') == rb]
        ja = set(str(o.get('cid')) for o in R)
        A = [o for o in A0 if o.get('pl') is None][:na] + [o for o in A0 if o.get('pl') is not None and str(o.get('cid')) not in ja]   # (resultados antigos, de antes da V1.2)
        return sorted(R + A, key=lambda o: -float(o.get('t') or 0))

    def ignora(self, conta, rb, u, s, txt):
        """V1.2: o mesmo motivo de sinal ignorado aparece no máximo 1 vez a cada 20 min por mercado"""
        ig = u.setdefault('ign', {})
        if time.time() - float(ig.get(s) or 0) > 1200:
            ig[s] = int(time.time())
            self.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': txt})

    def dia(self, conta, pl):
        k = P + 'dia:' + conta + ':' + datetime.now(BRT).strftime('%Y-%m-%d')
        try:
            v = float(self.kv.get(k) or 0)
        except Exception:
            v = 0.0
        self.kv.set(k, str(r2(v + pl)), ex=86400 * 10)

    def dias(self, conta):
        out, hoje = [], datetime.now(BRT).date()
        for i in range(6, -1, -1):
            d = hoje - timedelta(days=i)
            try:
                v = float(self.kv.get(P + 'dia:' + conta + ':' + d.strftime('%Y-%m-%d')) or 0)
            except Exception:
                v = 0.0
            out.append([d.strftime('%d/%m'), r2(v)])
        return out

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

    # ---------------- preços: velas de 1 min, 5 min, 15 min e 1 h + ticks ----------------
    def leitor(self):
        import websocket
        idx = 0
        while not EST['pausa']:
            if not self.lista() and not self.pedidos():
                time.sleep(4)
                continue
            url = WS_URLS[idx % len(WS_URLS)]
            ws = None
            try:
                ws = websocket.create_connection(url, timeout=15, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaGlobal nuvem)'])
                mapa, hist = {}, {}

                def pede_hist(rid, s, g, und=False):
                    o = {'ticks_history': s, 'end': 'latest', 'count': NV, 'style': 'candles', 'granularity': g, 'req_id': rid}
                    if und:
                        o['underlying_symbol'] = s
                    hist[rid] = (s, g, und)
                    ws.send(json.dumps(o))
                rid = 1000
                for i, s in enumerate(MERC):
                    mapa[i + 1] = s
                    ws.send(json.dumps({'ticks': s, 'subscribe': 1, 'req_id': i + 1}))
                    for g in GRANS:
                        rid += 1
                        pede_hist(rid, s, g)
                ws.settimeout(5)
                EST['ws'] = ''
                ult_ping, sem, ult_px, ult_h = time.time(), time.time(), 0, time.time()
                while not EST['pausa']:
                    if time.time() - ult_ping > 25:
                        ws.send('{"ping": 1}')
                        ult_ping = time.time()
                    if time.time() - sem > 120:   # cripto roda 24 h: 2 min sem nenhum tick = conexão ruim
                        raise Exception('nenhum tick em 120 s')
                    if time.time() - ult_px > 1.5:
                        ult_px = time.time()
                        self.publica()
                    if time.time() - ult_h > 1200:   # de 20 em 20 min corrige as velas com o histórico da Deriv
                        ult_h = time.time()
                        for s in MERC:
                            for g in GRANS:
                                rid += 1
                                pede_hist(rid, s, g)
                    try:
                        raw = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    if not raw:
                        raise Exception('conexão fechada')
                    m = json.loads(raw)
                    r_ = m.get('req_id')
                    if r_ in hist:
                        s, g, und = hist.pop(r_)
                        if m.get('error'):
                            if not und:
                                rid += 1
                                pede_hist(rid, s, g, True)
                            continue
                        cs = m.get('candles') or []
                        novas = [[int(c['epoch']), float(c['open']), float(c['high']), float(c['low']), float(c['close'])] for c in cs]
                        if novas:
                            V = VELAS[(s, g)]
                            atual = list(V)
                            V.clear()
                            for c in novas:
                                V.append(c)
                            for c in atual:   # as velas que chegaram pelo tick depois do histórico
                                if c[0] > V[-1][0]:
                                    V.append(c)
                            EST['hist']['%s|%d' % (s, g)] = int(time.time())
                        continue
                    if m.get('error') and r_ in mapa:
                        s = mapa[r_]
                        ws.send(json.dumps({'ticks': s, 'underlying_symbol': s, 'subscribe': 1, 'req_id': r_ + 50}))
                        mapa[r_ + 50] = s
                        continue
                    t = m.get('tick')
                    if not t or t.get('quote') is None:
                        continue
                    sym = t.get('symbol') or t.get('underlying_symbol') or mapa.get(r_)
                    if sym not in NOME:
                        continue
                    sem = time.time()
                    ep, q = int(t.get('epoch') or time.time()), float(t['quote'])
                    ULT[sym] = (ep, q)
                    EST['ticks'] += 1
                    for g in GRANS:
                        V, m0 = VELAS[(sym, g)], ep // g * g
                        if V and V[-1][0] == m0:
                            c = V[-1]
                            c[2], c[3], c[4] = max(c[2], q), min(c[3], q), q
                        elif not V or m0 > V[-1][0]:
                            V.append([m0, V[-1][4] if V else q, max(q, V[-1][4] if V else q), min(q, V[-1][4] if V else q), q])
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

    def publica(self):
        if not self.lider:
            return
        self.kv.set(K_MOTOR, str(int(time.time())), ex=60)
        self.kv.jset(P + 'px', {s: [ULT[s][0], ULT[s][1]] for s in ULT}, ex=300)
        uso = set(self.pedidos())
        for s, g in uso:
            V = VELAS.get((s, g))
            if V:
                try:
                    self.kv.jset(P + 'cd:%s:%d' % (s, g), [[c[0], c[1], c[2], c[3], c[4]] for c in list(V)[-260:]], ex=120)
                except Exception:
                    pass

    def smc_scan(self):   # SINAIS-SMC-V1: os sinais do Alpha Sinais SMC (iguais para todos), com o resultado de cada um
        agora = time.time()
        if agora - getattr(self, '_smc_t', 0) < 3:
            return
        self._smc_t = agora
        if agora - getattr(self, '_smc_p', 0) > 50:   # mantém as velas desses mercados chegando mesmo sem ninguém ligado
            self._smc_p = agora
            for s in SMC_MKS:
                for g in (300, 3600, 86400):
                    self.pede(s, g)
        L = self.kv.jget(P + 'smc:sin', []) or []
        mud = False
        for o in L:   # acompanha os sinais em andamento
            if o.get('st') != 'aberto':
                continue
            q = (ULT.get(o['sym']) or (0, 0))[1]
            if not q:
                continue
            d, ris = o['dir'], abs(o['ent'] - o['sl']) or 1e-9
            o['mx'] = max(float(o.get('mx') or 0), (q - o['ent']) * d / ris)
            if (d > 0 and q >= o['tp']) or (d < 0 and q <= o['tp']):
                o.update({'st': 'alvo', 'fim': int(agora), 'res': round(abs(o['tp'] - o['ent']) / ris, 2), 'px': q})
            elif (d > 0 and q <= o['sl']) or (d < 0 and q >= o['sl']):
                o.update({'st': 'stop', 'fim': int(agora), 'res': -1.0, 'px': q})
            elif agora - o['t'] > 72 * 3600:
                o.update({'st': 'expirou', 'fim': int(agora), 'res': round((q - o['ent']) * d / ris, 2), 'px': q})
            else:
                continue
            mud = True
        ult = self.kv.jget(P + 'smc:ult', {}) or {}
        for s in SMC_MKS:
            if not aberto(s):
                continue
            cs = fechadas(list(VELAS.get((s, 300)) or []), 300, agora)
            if len(cs) < 80 or ult.get(s) == cs[-1][0] or agora - (cs[-1][0] + 300) > 150:
                continue
            ult[s] = cs[-1][0]
            try:
                R = e_smc(cs, {'dia': 1, 'sx': 'a12'}, s, agora, None, 300)
            except Exception as e:
                log('smc', s, str(e)[:120])
                continue
            q = R.get('gat')
            if not q:
                continue
            d = 1 if q['dir'] == 'u' else -1
            L.insert(0, {'id': '%s:%d' % (s, cs[-1][0]), 'sym': s, 'nome': NOME.get(s, s), 'dir': d, 't': int(cs[-1][0] + 300), 'ent': cs[-1][4],
                         'sl': round(q['stop'], 6), 'tp': round(q['alvo'], 6), 'atr': round(q.get('atr') or 0, 6), 'tags': q.get('tags') or [], 'ob': q.get('ob'),
                         'st': 'aberto', 'mx': 0.0})
            mud = True
            log('SMC sinal', NOME.get(s, s), 'ALTA' if d > 0 else 'BAIXA', cs[-1][4])
        self.kv.jset(P + 'smc:ult', ult)
        if mud:
            self.kv.jset(P + 'smc:sin', [o for o in L if agora - o['t'] < 86400 * 45][:600])

    def vigia(self):
        while not EST['pausa'] and self.pid == os.getpid():
            try:
                if self.sou_lider():
                    try:
                        self.smc_scan()   # SINAIS-SMC-V1
                    except Exception as e_:
                        log('smc_scan', str(e_)[:120])
                    for ch in self.lista():
                        conta, rb = ch.split(':', 1)
                        t = self.trab.get(ch)
                        if (t is None or not t.is_alive()) and (self.ligado(conta, rb) or self.cfg(conta, rb).get('ab')):
                            t = threading.Thread(target=self.trabalha, args=(conta, rb), daemon=True)
                            self.trab[ch] = t
                            t.start()
            except Exception as e:
                log('vigia', e)
            time.sleep(1)

    # ---------------- o robô ----------------
    def para(self, conta, rb, u, motivo):
        self.liga(conta, rb, False)
        motivo = '%s · %s' % (ROBOS[rb]['n'], motivo)
        u['parado'], u['t_parou'], u['fase'] = motivo, int(time.time()), 'parado'
        self.salva(conta, rb, u)
        self.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': motivo})
        log('%s…%s %s parado: %s' % (conta[:3], conta[-3:], rb, motivo))

    def mults(self, c, s):
        """multiplicadores que a Deriv aceita para o mercado (lista do contracts_for, guardada por 12 h)"""
        k = P + 'mults:' + s
        L = self.kv.jget(k)
        if L:
            return L
        L = []
        for chave in ('contracts_for', None):
            try:
                o = {'contracts_for': s} if chave else {'contracts_for': s, 'underlying_symbol': s}
                r = c.req(o, 8)
                for a in ((r.get('contracts_for') or {}).get('available') or []):
                    if str(a.get('contract_category')) == 'multiplier' or str(a.get('contract_type', '')).startswith('MULT'):
                        for v in (a.get('multiplier_range') or []):
                            if int(v) not in L:
                                L.append(int(v))
                if L:
                    break
            except PermissionError:
                raise
            except Exception:
                pass
        L.sort()
        if L:
            self.kv.jset(k, L, ex=43200)
        return L

    def trabalha(self, conta, rb):
        c, hb, sb, tf, ta = None, 0, 0, 0, 0
        u = self.cfg(conta, rb)
        while (self.ligado(conta, rb) or (u or {}).get('ab')) and not EST['pausa'] and self.lider:
            try:
                if not u:
                    return
                if c is None or c.tok != u.get('tok'):
                    c = Conexao(u.get('tok', ''), conta)
                mudou = False
                if time.time() - hb > 5:
                    hb = time.time()
                    self.kv.set(P + 'hb:%s:%s' % (conta, rb), str(int(hb)), ex=600)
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
                    fim = self.confere(conta, rb, c, u)
                    if fim:
                        mudou = True
                        if fim == 'parou':
                            return
                elif not self.ligado(conta, rb):
                    break
                elif time.time() - ta > 1.0:
                    ta = time.time()
                    mudou = self.passo(conta, rb, c, u) or mudou
                    if not self.ligado(conta, rb):
                        return
                if mudou or time.time() - tf > 3:
                    tf = time.time()
                    u['t_upd'] = int(time.time())
                    self.salva(conta, rb, u)
                else:
                    time.sleep(0.15)
            except PermissionError:
                return self.para(conta, rb, u, 'SUA SESSÃO NA DERIV EXPIROU: abra a Linha Global e entre de novo')
            except Exception as ex:
                log('trabalha', conta[-3:], rb, ex)
                time.sleep(1.5)
        if u and not self.ligado(conta, rb):
            pm = self.kv.get(P + 'pmot:%s:%s' % (conta, rb))
            if pm:
                u['parado'], u['t_parou'], u['fase'] = pm, int(time.time()), 'parado'
            self.salva(conta, rb, u)

    def varre(self, u, rb):
        """lê todos os mercados do robô; devolve o melhor sinal (ou None)"""
        x, agora = u.get('x') or {}, time.time()
        g = int(x.get('g') or ROBOS[rb]['g'])
        leit, nota, fases, cand, rad = {}, {}, {}, [], {}   # TITAN-V2: rad = radar dos mercados
        fora = (u.get('ciclo') or {}).get('fora') or []
        for s in u['mks']:
            if not aberto(s):
                fases[s] = 'mercado fechado agora (fim de semana ou fora do horário)'
                nota[s] = 0
                continue
            V = VELAS.get((s, g)) or []
            cs = fechadas(list(V), g, agora)
            if not cs:
                fases[s] = 'juntando velas'
                continue
            ck = (rb, s, g, cs[-1][0], json.dumps(x, sort_keys=True), int(agora // 60) if rb == 'ouro' else 0)
            R = self.cache.get(ck)
            px = (ULT.get(s) or (0, 0))[1]
            if R is None or (rb == 'ouro' and (x.get('conf') == 'toque')):
                R = _sinal(rb, s, x, agora, px, cs)
                self.cache[ck] = R
                if len(self.cache) > 400:
                    self.cache.clear()
            leit[s], nota[s], fases[s] = R.get('leit'), R.get('nota'), R.get('fase')
            rad[s] = [NOME.get(s, s), int(R.get('nota') or 0)] + [int(v) for v in (R.get('votos') or [0, 0])[:2]] + [1 if R.get('gat') else 0, R.get('fase') or '']
            q = R.get('gat')
            if not q:
                continue
            if rb != 'ouro' and agora - (cs[-1][0] + g) > max(25, g * .5):   # o sinal ficou velho (ex.: o servidor reiniciou)
                continue
            if q.get('sid') and q['sid'] in ((u.get('feito') or {}).get(s) or []):
                continue
            if [s, q.get('tag'), q.get('tv')] == list(u.get('pult') or []):
                continue
            if s in fora and len([m for m in u['mks'] if m not in fora and aberto(m)]):
                continue
            if s in (u.get('evita') or {}) and agora < float(u['evita'][s]):
                fases[s] = 'fora do rodízio por 30 min depois do LOSS'
                continue
            cand.append((R.get('nota') or 0, s, q, R))
        u['leit'], u['nota'], u['fases'] = leit, nota, fases
        u['rad'] = {s: rad.get(s) or [NOME.get(s, s), 0, 0, 0, 0, fases.get(s) or ''] for s in u['mks']}
        if not [s for s in u['mks'] if aberto(s)]:
            u['fase'] = 'mercados escolhidos fechados agora (metais e euro fecham no fim de semana): o robô espera'
        if not cand:
            return None
        cand.sort(key=lambda z: -z[0])
        return cand[0]

    def passo(self, conta, rb, c, u):
        if time.time() < float(u.get('prox') or 0):
            u['fase'] = 'pausa: volta a analisar em %d s' % max(1, int(float(u['prox']) - time.time()))
            self.varre(u, rb)
            return True
        m = self.varre(u, rb)
        if not m:
            if u.get('ciclo') and int(u['ciclo'].get('nivel') or 0):
                g = u['ciclo']
                u['fase'] = 'RECUPERAÇÃO %d (ciclo %d) · faltam $%.2f · esperando o próximo sinal' % (g['nivel'], g.get('cic', 1), g['perda'])
            elif [s for s in u['mks'] if aberto(s)]:
                best = max(u['mks'], key=lambda s: (u.get('nota') or {}).get(s) or 0)
                u['fase'] = '%s · %s' % (NOME[best], (u.get('fases') or {}).get(best) or 'analisando')
            return True
        nota, s, q, R = m
        self.compra(conta, rb, c, u, s, q)
        return True

    def stake(self, u, g, dist_a, mult):
        if not g['nivel']:
            return g['base']
        if u.get('rec') == 'exata' and dist_a > 0:
            return max(g['base'], ceil2(g['base'] + g['perda'] / (mult * dist_a)))
        return max(g['base'], r2(g['base'] * math.pow(float(u.get('M') or 2), g['nivel'])))

    def piso(self, u):
        D = float(u.get('D') or 0)
        pico = float((u.get('sess') or {}).get('pico') or 0)
        if D <= 0 or pico < D - 1e-9:
            return 0.0
        if int(u.get('dgp') or 0) > 0:   # DEGRAU-PCT-V1: guarda essa % do maior lucro e sobe junto
            return r2(math.floor(pico * int(u['dgp']) + 1e-6) / 100.0)
        return r2(math.floor(pico / D + 1e-9) * D * 0.5)

    def compra(self, conta, rb, c, u, s, q):
        s_ = u.setdefault('sess', {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'cw': 0, 'cl': 0, 'pico': 0.0})
        g = u.get('ciclo')
        if not g:
            g = u['ciclo'] = {'nivel': 0, 'perda': 0.0, 'base': r2(max(1.0, float(u['E']))), 'cic': 1}
        px = (ULT.get(s) or (0, 0))[1]
        if not px:
            return
        d = q['dir']
        alvo, stop = float(q['alvo']), float(q['stop'])
        if (d == 'u' and not (alvo > px * 1.0002 and stop < px)) or (d == 'd' and not (alvo < px * .9998 and stop > px)):
            u['pult'] = [s, q.get('tag'), q.get('tv')]
            self.ignora(conta, rb, u, s, '%s: o preço já passou do ponto (alvo/limite) — sinal ignorado' % NOME[s])
            return
        da, ds = abs(alvo - px) / px, abs(stop - px) / px
        L_ = self.mults(c, s)
        mq = int(u.get('mult') or 100)
        mult, pq = escolhe_mult(da, ds, mq, L_, float(u.get('rr') if u.get('rr') is not None else 1))
        if not mult and pq.startswith('o limite fica longe'):   # TITAN-V2: encurta o limite para caber na entrada (no menor multiplicador aceito)
            m0 = min([v for v in (L_ or [mq]) if v <= mq] or ([min(L_)] if L_ else [mq]))
            ds0 = 0.85 / m0
            if da / ds0 >= float(u.get('rr') if u.get('rr') is not None else 1) - 1e-9:
                self.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': '✂ %s: o limite da análise (%.2f%%) passava da entrada até com ×%d; encurtei para %.2f%% do preço' % (NOME[s], ds * 100, m0, ds0 * 100)})
                ds, mult, pq = ds0, m0, ''
                stop = px * (1 - ds) if d == 'u' else px * (1 + ds)
        if not mult:
            u['pult'] = [s, q.get('tag'), q.get('tv')]
            self.ignora(conta, rb, u, s, '⏭ %s: sinal ignorado — %s' % (NOME[s], pq))
            return
        st = self.stake(u, g, da, mult)
        tp, sl = r2(st * mult * da), r2(st * mult * ds)
        if sl >= st - 0.005:
            sl = 0   # o limite fica além do stop-out: a própria Deriv fecha quando perder a entrada inteira
        rob0 = False
        if tp < max(0.10, st * .05) or (sl and sl < max(0.10, st * .05)):   # TITAN-V2: não joga o sinal fora — entra sem a ordem na Deriv e o robô fecha sozinho no alvo/limite
            if tp <= 0.01:
                u['pult'] = [s, q.get('tag'), q.get('tv')]
                self.ignora(conta, rb, u, s, '⏭ %s: alvo pequeno demais para ×%d (alvo $%.2f) — sinal ignorado' % (NOME[s], mult, tp))
                return
            rob0 = True
        pior = sl * 1.15 if sl else st
        pior = min(st, pior)
        W, L = float(u.get('W') or 0), float(u.get('L') or 0)
        sinal = '+' if s_['pl'] >= 0 else '−'
        if L > 0 and -s_['pl'] + pior > L + 1e-9:
            if g['nivel']:
                self.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': '🛡 A recuperação ($%.2f) passaria da perda máxima: assumiu −$%.2f e voltou à entrada.' % (st, g['perda'])})
                s_['cl'] += 1
                u['ciclo'] = None
                if -s_['pl'] + min(g['base'], pior) > L + 1e-9:
                    return self.para(conta, rb, u, 'PERDA MÁXIMA: a próxima entrada passaria do limite de $%.2f · resultado %s$%.2f' % (L, sinal, abs(s_['pl'])))
                return
            return self.para(conta, rb, u, 'PERDA MÁXIMA: a próxima entrada passaria do limite de $%.2f · resultado %s$%.2f' % (L, sinal, abs(s_['pl'])))
        tt, b0 = float(u.get('teto') or 0), float(u.get('banca0') or 0)
        if g['nivel'] and tt > 0 and b0 > 0 and g['perda'] + pior > b0 * tt / 100.0 + 1e-9:
            self.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': '🛡 A recuperação passaria do teto de %d%% da banca ($%.2f): assumiu −$%.2f e voltou à entrada.' % (tt, b0 * tt / 100.0, g['perda'])})
            s_['cl'] += 1
            u['ciclo'] = None
            return
        pz = self.piso(u)
        _dgm_ = int(u.get('dgm') or 0)   # DEGRAU-ULTIMO-V1: com dgm a trava do valor guardado so confere antes da ultima recuperacao do ciclo
        _ult_ = u.get('rec') == 'sem' or int(u.get('G') or 0) == 0 or (int(g['nivel']) + 1) % (int(u.get('G') or 0) + 1) == 0
        if pz > 0 and _dgm_ and not _ult_ and (s_['pl'] - pior < -1e-9 or (not g['nivel'] and s_['pl'] <= pz + 1e-9)):   # DEGRAU-SALDO-V1: no meio da recuperacao so entra se o lucro da sessao cobrir
            return self.para(conta, rb, u, 'TRAVA EM DEGRAUS: parou e segurou o que tinha · a entrada não cabe no lucro da sessão (guardado +$%.2f) · resultado %s$%.2f' % (pz, sinal, abs(s_['pl'])))
        if pz > 0 and (not _dgm_ or _ult_) and s_['pl'] - pior < pz - 1e-9:
            return self.para(conta, rb, u, 'TRAVA EM DEGRAUS: a próxima entrada poderia descer abaixo de +$%.2f guardados · resultado %s$%.2f' % (pz, sinal, abs(s_['pl'])))
        if u.get('saldo') is not None and st > float(u['saldo']) + 1e-9:
            return self.para(conta, rb, u, 'PARADO: saldo insuficiente para a entrada de $%.2f' % st)
        ct = 'MULTUP' if d == 'u' else 'MULTDOWN'
        lo = {'take_profit': tp}
        if sl:
            lo['stop_loss'] = sl
        prm = {'contract_type': ct, 'amount': st, 'basis': 'stake', 'currency': u.get('moeda') or 'USD', 'multiplier': mult, 'limit_order': lo}
        if rob0:   # TITAN-V2
            prm.pop('limit_order', None)
        prm[c.symkey] = s
        r = c.req({'buy': 1, 'price': st, 'parameters': prm}, 10)
        msg = ((r.get('error') or {}).get('message') or '')
        if r.get('error') and ('symbol' in msg.lower() or 'Properties not allowed' in msg or 'validation' in msg.lower()):
            prm.pop(c.symkey, None)
            c.symkey = 'symbol' if c.symkey == 'underlying_symbol' else 'underlying_symbol'
            prm[c.symkey] = s
            r = c.req({'buy': 1, 'price': st, 'parameters': prm}, 10)
            msg = ((r.get('error') or {}).get('message') or '')
        rob = rob0   # TITAN-V2
        if r.get('error') and any(w in msg.lower() for w in ('take profit', 'stop loss', 'limit order', 'take_profit', 'stop_loss')):
            prm.pop('limit_order', None)   # a Deriv não aceitou o alvo/limite: o robô fecha sozinho no preço
            rob = True
            r = c.req({'buy': 1, 'price': st, 'parameters': prm}, 10)
            msg = ((r.get('error') or {}).get('message') or '')
        if r.get('error') and 'multiplier' in msg.lower():   # a Deriv diz quais aceita: guarda para a próxima
            try:
                import re as _re
                ok_ = sorted(set(int(v) for v in _re.findall(r'\b(\d{1,4})\b', msg.split('ccept')[-1]) if 1 <= int(v) <= 2000))
                self.kv.jset(P + 'mults:' + s, ok_, ex=43200) if ok_ else self.kv.set(P + 'mults:' + s, '', ex=1)
            except Exception:
                pass
        if r.get('error'):
            u['erros'] = int(u.get('erros') or 0) + 1
            u['pult'] = [s, q.get('tag'), q.get('tv')]
            self.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': 'A Deriv recusou a entrada em %s: %s' % (NOME[s], msg[:140])})
            if u['erros'] >= 3 or 'balance' in msg.lower() or 'insufficient' in msg.lower():
                return self.para(conta, rb, u, 'PARADO: a Deriv recusou (%s)' % msg[:90])
            u['prox'] = time.time() + 20
            return
        b = r.get('buy') or {}
        u['erros'] = 0
        u['pult'] = [s, q.get('tag'), q.get('tv')]
        if q.get('sid'):
            fe = u.setdefault('feito', {})
            fe[s] = (fe.get(s) or [])[-5:] + [q['sid']]
        gg = int((u.get('x') or {}).get('g') or ROBOS[rb]['g'])
        u['ab'] = {'cid': b.get('contract_id'), 'st': float(b.get('buy_price') or st), 'dir': d, 'mk': s, 't': time.time(), 'nivel': g['nivel'],
                   'p0': px, 'alvo': alvo, 'stop': stop, 'tp': tp, 'sl': sl, 'mult': mult, 'rob': rob, 'tag': q.get('tag'), 'mot': q.get('mot'),
                   'tmax': time.time() + ROBOS[rb]['max'] * gg, 'trail': float(q.get('trail') or 0), 'pico': px, 'tst': stop}
        tipo = 'Compra' if d == 'u' else 'Venda'
        if rob0:
            self.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': '🎯 %s: alvo/limite pequenos para a ordem da Deriv (alvo $%.2f, limite $%.2f): o robô fecha sozinho quando o preço chegar' % (NOME[s], tp, sl or st)})
        if mult < mq:
            self.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': '⚙ multiplicador ajustado para ×%d (×%d deixaria o limite maior que a entrada)' % (mult, mq)})
        u['fase'] = '%s %s ×%d · $%.2f · alvo +$%.2f · limite −$%.2f%s' % (tipo, NOME[s], mult, u['ab']['st'], tp, sl or u['ab']['st'], (' · RECUPERAÇÃO %d' % g['nivel']) if g['nivel'] else '')
        self.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': '▶ %s %s ×%d · entrada $%.2f · %s' % (tipo, NOME[s], mult, u['ab']['st'], q.get('mot') or '')})

    def vende(self, c, ab, porque):
        try:
            r = c.req({'sell': ab['cid'], 'price': 0}, 8)
            if r.get('error'):
                ab['venda_erro'] = ((r.get('error') or {}).get('message') or '')[:100]
            else:
                ab['vendeu'] = porque
        except PermissionError:
            raise
        except Exception as e:
            ab['venda_erro'] = str(e)[:100]

    def confere(self, conta, rb, c, u):
        ab = u['ab']
        if time.time() - float(ab['t']) < 2 or time.time() - float(ab.get('ult') or 0) < 1.2:
            return None
        ab['ult'] = time.time()
        try:
            q = c.req({'proposal_open_contract': 1, 'contract_id': ab['cid']}, 5).get('proposal_open_contract') or {}
        except PermissionError:
            raise
        except Exception:
            q = {}
        if not (q.get('is_sold') or q.get('status') in ('won', 'lost', 'sold')):
            if q:
                try:
                    sp = float(q.get('current_spot') or 0)
                    ab['pl'] = r2(float(q.get('profit') or 0))
                except Exception:
                    sp = 0
                if sp and not ab.get('vendeu'):
                    up = ab['dir'] == 'u'
                    if ab.get('trail'):   # limite que acompanha o preço (Alpha Cripto)
                        ab['pico'] = max(ab['pico'], sp) if up else min(ab['pico'], sp)
                        ns = ab['pico'] - ab['trail'] if up else ab['pico'] + ab['trail']
                        ab['tst'] = max(ab['tst'], ns) if up else min(ab['tst'], ns)
                        if (up and sp <= ab['tst']) or (not up and sp >= ab['tst']):
                            self.vende(c, ab, 'o limite que acompanha o preço foi tocado')
                    if ab.get('rob') and not ab.get('vendeu'):
                        if (up and (sp >= ab['alvo'] or sp <= ab['stop'])) or (not up and (sp <= ab['alvo'] or sp >= ab['stop'])):
                            self.vende(c, ab, 'alvo' if (sp >= ab['alvo']) == up else 'limite')
                    if not ab.get('vendeu') and time.time() > float(ab['tmax']):
                        self.vende(c, ab, 'tempo máximo da operação')
                    if not ab.get('vendeu') and self.kv.get(P + 'vende:%s:%s' % (conta, rb)) == '1':
                        self.kv.set(P + 'vende:%s:%s' % (conta, rb), '', ex=5)
                        self.vende(c, ab, 'encerrado por você')
            if time.time() - float(ab['t']) > float(ab['tmax']) - float(ab['t']) + 900:
                u.pop('ab', None)
                u['ciclo'] = None
                self.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': 'a Deriv não confirmou o fechamento do contrato %s: confira no histórico da Deriv' % ab['cid']})
                return 'ok'
            return 'ok' if q else None
        u.pop('ab', None)
        if not self.kv.setnx(P + 'contou:%s' % ab['cid'], '1', 86400 * 3):
            return 'ok'
        pl = r2(float(q.get('profit') or 0))
        won = pl > 0
        s = u.setdefault('sess', {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'cw': 0, 'cl': 0, 'pico': 0.0})
        g = u.get('ciclo') or {'nivel': 0, 'perda': 0.0, 'base': r2(max(1.0, float(u['E']))), 'cic': 1}
        s['pl'], s['n'] = r2(s['pl'] + pl), s['n'] + 1
        s['pico'] = max(float(s.get('pico') or 0), s['pl'])
        self.dia(conta, pl)
        tipo = 'Compra' if ab['dir'] == 'u' else 'Venda'
        motv = ab.get('vendeu') or ('alvo' if won else 'limite')
        self.op_log(conta, {'t': int(time.time()), 'rb': rb, 'mk': ab['mk'], 'nome': NOME[ab['mk']], 'tipo': '%s · %s' % (ROBOS[rb]['n'], tipo), 'st': ab['st'], 'pl': pl,
                            'g': ab.get('nivel') or 0, 'cid': ab['cid'], 'mult': ab.get('mult'), 'pe': q.get('entry_spot'), 'px': q.get('exit_tick') or q.get('sell_spot'),
                            'sai': motv, 'tag': ab.get('tag')})
        _extrato(conta, u.get('tipo'), ab['cid'], ab['mk'], ab['st'], pl, '%s ×%s %s' % (tipo, ab.get('mult'), ROBOS[rb]['n']) + (' R%d' % ab['nivel'] if ab.get('nivel') else ''))
        W, L = float(u.get('W') or 0), float(u.get('L') or 0)
        sinal = '+' if s['pl'] >= 0 else '−'
        if float(u.get('D') or 0) > 0:
            pz = self.piso(u)
            if pz > float(s.get('piso') or 0) + 1e-9:
                s['piso'] = pz
                self.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': '🪜 Degrau: o lucro chegou a +$%.2f · o robô guarda +$%.2f (não faz entrada que possa descer abaixo disso)' % (s['pico'], pz)})
        if L > 0 and -s['pl'] >= L - 1e-9:
            u['ciclo'] = None
            self.para(conta, rb, u, 'PERDA MÁXIMA de $%.2f atingida · resultado −$%.2f' % (L, abs(s['pl'])))
            return 'parou'
        espera = int(u.get('pausa') or 0)
        if won:
            s['w'] += 1
            tv = int(u.get('trava') or 0)
            if tv and W > 0 and not u.get('travaOn') and s['pl'] >= max(W * tv / 100.0, g['base'] * .5) - 1e-9:
                u['travaOn'] = True
                self.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': '🔒 Trava de lucro ligada: passou de %d%% da meta (+$%.2f). Se vier um LOSS, o robô para e segura o lucro.' % (tv, s['pl'])})
            if g['nivel'] and r2(g['perda'] - pl) > 0.01:   # ganhou, mas não cobriu toda a recuperação (saiu antes do alvo)
                g['perda'] = r2(g['perda'] - pl)
                u['ciclo'] = g
                u['fase'] = 'WIN +$%.2f · ainda faltam $%.2f da recuperação' % (pl, g['perda'])
            else:
                s['cw'] += 1
                u['ciclo'] = None
                u['fase'] = 'WIN %s %s +$%.2f' % (tipo, NOME[ab['mk']], pl)
            u['prox'] = time.time() + espera
            if W > 0 and s['pl'] >= W - 1e-9:
                self.para(conta, rb, u, 'META BATIDA: +$%.2f em %d entradas' % (s['pl'], s['n']))
                return 'parou'
            return 'ok'
        s['l'] += 1
        if u.get('travaOn'):
            u['ciclo'] = None
            self.para(conta, rb, u, 'TRAVA DE LUCRO: perdeu depois de passar de %d%% da meta · resultado %s$%.2f' % (int(u.get('trava') or 0), sinal, abs(s['pl'])))
            return 'parou'
        pz = float(s.get('piso') or 0)
        if pz > 0 and s['pl'] <= pz + 1e-9 and not int(u.get('dgm') or 0):   # DEGRAU-ULTIMO-V1: com dgm quem decide e a proxima entrada
            u['ciclo'] = None
            self.para(conta, rb, u, 'TRAVA EM DEGRAUS: o lucro voltou até o degrau guardado (+$%.2f) · resultado %s$%.2f' % (pz, sinal, abs(s['pl'])))
            return 'parou'
        if rb == 'orion' and (u.get('x') or {}).get('apos', 'troca') == 'troca':   # Órion: o mercado que perdeu sai do rodízio por 30 min
            ev = u.setdefault('evita', {})
            ev[ab['mk']] = time.time() + 1800
        g['perda'] = r2(float(g['perda']) - pl)
        G, C = int(u.get('G') or 0), max(1, int(u.get('C') or 1))
        T = G + 1
        g['nivel'] = int(g['nivel']) + 1
        if u.get('rec') == 'sem' or G == 0:
            s['cl'] += 1
            u['ciclo'], u['prox'] = None, time.time() + espera
            u['fase'] = 'LOSS %s %s −$%.2f' % (tipo, NOME[ab['mk']], abs(pl))
            return 'ok'
        if g['nivel'] % T:
            u['ciclo'] = g
            u['prox'] = time.time() + espera
            u['fase'] = 'LOSS · RECUPERAÇÃO %d: entra no próximo sinal (faltam $%.2f)' % (g['nivel'], g['perda'])
            return 'ok'
        if g['cic'] < C:
            g['cic'] += 1
            u['ciclo'] = g
            u['prox'] = time.time() + max(espera, int(u.get('pc') or 0))
            u['fase'] = 'ciclo %d perdido (−$%.2f) · a recuperação continua no ciclo %d/%d' % (g['cic'] - 1, g['perda'], g['cic'], C)
            self.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': '🔁 Ciclo %d perdido (−$%.2f): a recuperação continua no ciclo %d de %d.' % (g['cic'] - 1, g['perda'], g['cic'], C)})
            return 'ok'
        s['cl'] += 1
        u['ciclo'], u['prox'] = None, time.time() + max(espera, int(u.get('pc') or 0))
        u['fase'] = 'LOSS: perdeu %s · −$%.2f' % (('os %d ciclos' % C) if C > 1 else 'o ciclo', g['perda'])
        if u.get('cFim') == 'parar':
            self.para(conta, rb, u, 'PAROU: perdeu %s de recuperação, como você escolheu · resultado %s$%.2f' % (('os %d ciclos' % C) if C > 1 else 'o ciclo', sinal, abs(s['pl'])))
            return 'parou'
        self.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': '↩ Perdeu %s (−$%.2f): volta para a entrada normal.' % (('os %d ciclos' % C) if C > 1 else 'o ciclo', g['perda'])})
        return 'ok'


# ============================ laboratório (velas reais da Deriv) ============================
def baixa_velas(s, g, n):
    import websocket
    ult = None
    for url in WS_URLS:
        ws = None
        try:
            ws = websocket.create_connection(url, timeout=20, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaGlobal lab)'])
            for und in (False, True):
                o = {'ticks_history': s, 'end': 'latest', 'count': min(5000, n), 'style': 'candles', 'granularity': g, 'req_id': 7}
                if und:
                    o['underlying_symbol'] = s
                ws.send(json.dumps(o))
                fim = time.time() + 30
                while time.time() < fim:
                    m = json.loads(ws.recv())
                    if m.get('req_id') == 7:
                        break
                if m.get('error'):
                    ult = m['error'].get('message')
                    continue
                cs = [[int(c['epoch']), float(c['open']), float(c['high']), float(c['low']), float(c['close'])] for c in (m.get('candles') or [])]
                if cs:
                    return cs
        except Exception as e:
            ult = str(e)
        finally:
            try:
                if ws:
                    ws.close()
            except Exception:
                pass
    raise RuntimeError('não consegui baixar as velas: %s' % (ult or '?'))


def simula(rb, s, x, cs, mult=100, prog=None, rr=1.0):
    """passa vela por vela: quando a estratégia dá sinal, entra no fechamento e anda para frente até o alvo, o limite ou o tempo máximo"""
    g = int(x.get('g') or ROBOS[rb]['g'])
    W0 = 260
    ops, i, feitos = [], W0, set()
    mx = ROBOS[rb]['max']
    while i < len(cs) - 1:
        if prog and i % 150 == 0:
            prog('analisando vela %d de %d' % (i, len(cs)))
            time.sleep(0.001)
        jan = cs[i - W0 + 1:i + 1]
        R = _sinal(rb, s, x, cs[i][0] + g, cs[i][4], jan)
        q = R.get('gat')
        if not q or (q.get('sid') and q['sid'] in feitos):
            i += 1
            continue
        if q.get('sid'):
            feitos.add(q['sid'])
        p0, d = cs[i][4], q['dir']
        alvo, stop = float(q['alvo']), float(q['stop'])
        up = d == 'u'
        if (up and not (alvo > p0 and stop < p0)) or (not up and not (alvo < p0 and stop > p0)):
            i += 1
            continue
        m_, pq_ = escolhe_mult(abs(alvo - p0) / p0, abs(stop - p0) / p0, mult, None, rr)
        if not m_:
            i += 1
            continue
        tr, tst, pico = float(q.get('trail') or 0), stop, p0
        res, j = None, i + 1
        while j < len(cs) and j <= i + mx:
            h, l = cs[j][2], cs[j][3]
            if up:
                if l <= tst:
                    res = tst
                    break
                if h >= alvo:
                    res = alvo
                    break
                if tr:
                    pico = max(pico, h)
                    tst = max(tst, pico - tr)
            else:
                if h >= tst:
                    res = tst
                    break
                if l <= alvo:
                    res = alvo
                    break
                if tr:
                    pico = min(pico, l)
                    tst = min(tst, pico + tr)
            j += 1
        if res is None:
            j = min(j, len(cs) - 1)
            res = cs[j][4]
        mv = (res - p0) / p0 * (1 if up else -1)
        risco = abs(stop - p0) / p0
        ops.append({'t': cs[i][0], 'dir': d, 'mv': mv, 'R': mv / (risco or 1e-9), 'pl': max(-1.0, mv * m_), 'tag': q.get('tag'), 'velas': j - i, 'm': m_})
        i = j + 1
    n = len(ops)
    w = sum(1 for o in ops if o['mv'] > 0)
    pl = sum(o['pl'] for o in ops)
    seq = mxl = 0
    for o in ops:
        seq = seq + 1 if o['mv'] <= 0 else 0
        mxl = max(mxl, seq)
    tags = {}
    for o in ops:
        a = tags.setdefault(o['tag'] or '—', [0, 0, 0.0])
        a[0] += 1
        a[1] += 1 if o['mv'] > 0 else 0
        a[2] += o['pl']
    return {'n': n, 'acerto': round(100.0 * w / n, 1) if n else None, 'pl': r2(pl), 'R': round(sum(o['R'] for o in ops) / n, 2) if n else None,
            'seq_loss': mxl, 'velas_med': round(sum(o['velas'] for o in ops) / float(n), 1) if n else None,
            'tags': [[k, v[0], round(100.0 * v[1] / v[0], 1), r2(v[2])] for k, v in sorted(tags.items(), key=lambda z: -z[1][0])],
            'ult': [[o['t'], o['dir'], round(o['mv'] * 100, 3), r2(o['pl'])] for o in ops[-12:]]}


def laboratorio(rb, s, x, mult, prog=None, rr=1.0):
    g = int(x.get('g') or ROBOS[rb]['g'])
    if prog:
        prog('baixando as velas de %s' % NOME[s])
    cs = baixa_velas(s, g, 2300)
    r = simula(rb, s, x, cs, mult, prog, rr)
    r.update({'rb': rb, 'mk': s, 'g': g, 'velas': len(cs), 'de': cs[0][0] if cs else 0, 'ate': cs[-1][0] if cs else 0, 'mult': mult, 'rr': rr})
    return r


# ============================ rotas ============================
def register_nuvem_global(app):
    from flask import request, jsonify
    nv = NuvemGlobal()

    def solta():
        EST['pausa'] = True
        try:
            if nv.kv.get(K_LIDER) == nv.eu:
                nv.kv.set(K_LIDER, '', ex=1)
        except Exception:
            pass
    atexit.register(solta)

    @app.before_request
    def _glb_garante():
        try:
            if nv.pid == os.getpid() or time.time() - getattr(nv, '_chk', 0) < 10:
                return
            nv._chk = time.time()
            nv.garante()   # SINAIS-SMC-V1: os sinais do Alpha Sinais SMC rodam sempre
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

    def robo(d):
        r = str(d.get('robo') or '')
        return r if r in ROBOS else None

    def publico(u):
        return {k: v for k, v in u.items() if k not in ('tok', 'leit', 'feito')}

    def limpa_x(rb, x):
        x = x or {}
        R = ROBOS[rb]
        o = {}

        def lst(k, ok, pad):
            v = [a for a in (x.get(k) or []) if a in ok]
            return v or list(pad)

        def one(k, ok, pad):
            return x.get(k) if x.get(k) in ok else pad
        if rb == 'ouro':
            o.update(ses=lst('ses', SESS, ['lon', 'ny']), cx=one('cx', ('2h', '4h', 'mad'), '4h'), conf=one('conf', ('fecha', 'reteste', 'toque'), 'fecha'),
                     alvo=one('alvo', (1, 1.5, 0.5), 1))
        elif rb == 'cripto':
            o.update(g=one('g', (300, 900, 3600), 900), fil=lst('fil', ('mm', 'nv', 'adx'), ['mm', 'adx']), ent=one('ent', ('recuo', 'rompe'), 'recuo'), sai=one('sai', ('trail', '2r'), 'trail'))
        elif rb == 'titan':
            o.update(g=one('g', (60, 300, 900), 300), jeito=one('jeito', ('conf', 'pad', 'ambos'), 'ambos'), n=one('n', (9, 11, 13), 11), cont=int(x.get('cont')) if x.get('cont') in (0, 1, '0', '1') else 1)   # TITAN-V2
        elif rb == 'orion':
            o.update(est=lst('est', ('ten', 'rom', 'vol'), ['ten', 'rom', 'vol']), nmin=one('nmin', (70, 80, 90), 80), apos=one('apos', ('troca', 'fica'), 'troca'))
        elif rb == 'atlas':
            o.update(bd=one('bd', (2, 2.5), 2), rsi=one('rsi', (70, 75, 80), 75), alvo=one('alvo', ('media', 'meio'), 'media'), prot=[a for a in (x.get('prot') or ['adx']) if a in ('adx', 'news')])
        elif rb == 'fenix':
            o.update(base=one('base', ('mm50', 'mm50200', 'nuvem'), 'mm50'), zonas=lst('zonas', ZONAS, ['50', '618']), gat=one('gat', ('forca', 'mm9', 'ambos'), 'ambos'),
                     alvo=one('alvo', ('topo', '1272'), 'topo'))
        elif rb == 'smc':   # SINAIS-SMC-V1
            o.update(dia=int(x.get('dia')) if x.get('dia') in (0, 1, '0', '1') else 1, sx=one('sx', tuple(SMC_SX), 'a12'))
        mks = [CURTO.get(m, m) for m in (x.get('mks') or R['pad'])]
        ok = [CURTO[m] for m in R['mks']]
        o['mks'] = [m for m in mks if m in ok][:7] or [CURTO[m] for m in R['pad']]
        return o

    def sessao_ativa(u0):
        if not u0 or not u0.get('sess'):
            return False
        if str(u0.get('parado') or '').split(' · ', 1)[-1].startswith(('META BATIDA', 'PERDA MÁXIMA', 'PAROU', 'SUA SESSÃO', 'TRAVA')):
            return False
        return True   # V1.2: a sessão só termina na meta, no limite, na trava ou no botão Nova sessão

    @app.route('/api/sinais-smc/lista', methods=['GET'])   # SINAIS-SMC-V1: sinais do Alpha Sinais SMC + placar real dos últimos 30 dias
    def _smc_lista():
        try:
            if nv.pid != os.getpid():
                nv.garante()
        except Exception:
            pass
        L = nv.kv.jget(P + 'smc:sin', []) or []
        ag = time.time()
        F = [o for o in L if o.get('st') != 'aberto' and ag - o['t'] < 30 * 86400]

        def pl(M):
            w = len([o for o in M if o['st'] == 'alvo'])
            n = len(M)
            return {'n': n, 'w': w, 'l': len([o for o in M if o['st'] == 'stop']), 'e': len([o for o in M if o['st'] == 'expirou']),
                    'acerto': round(100.0 * w / n, 1) if n else None, 'R': round(sum(float(o.get('res') or 0) for o in M), 2)}
        por = {s: pl([o for o in F if o['sym'] == s]) for s in SMC_MKS}
        pxs = nv.kv.jget(P + 'px', {}) or {}
        return jsonify({'ok': True, 'versao': VERSAO, 'agora': ag, 'sinais': L[:60], 'placar': pl(F), 'por': por, 'mks': SMC_MKS,
                        'nomes': {s: NOME.get(s, s) for s in SMC_MKS}, 'px': {s: v[1] for s, v in pxs.items() if s in SMC_MKS},
                        'motor': ag - float(nv.kv.get(K_MOTOR) or 0) < 60, 'desde': min([o['t'] for o in L] or [int(ag)])})

    @app.route('/api/nuvem-global/ligar', methods=['POST'])
    def _glb_ligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        rb = robo(d)
        if not rb:
            return jsonify({'ok': False, 'erro': 'robô desconhecido'}), 400
        conta, cf = str(d['conta']), d.get('cfg') or {}
        u0 = nv.cfg(conta, rb)
        if nv.ligado(conta, rb) or u0.get('ab'):
            return jsonify({'ok': False, 'erro': 'o %s já está operando nesta conta (espere a operação aberta terminar ou desligue)' % ROBOS[rb]['n']}), 400
        if str(info.get('tipo')) == 'real':
            nvp = _nivel_plano(str(d.get('token') or ''))
            if nvp is None:
                return jsonify({'ok': False, 'erro': 'não consegui confirmar o seu plano agora; tente de novo em instantes'}), 503
            if nvp < 2:
                return jsonify({'ok': False, 'erro': 'Na conta real a Linha Global exige o plano Pro (ou superior). Na demo é liberado.'}), 403
        continua = sessao_ativa(u0) and not cf.get('nova')
        saldo = float(info['saldo']) if info.get('saldo') is not None else None
        E, W, L = r2(num(cf.get('E'), 1, 1, 2000)), r2(num(cf.get('W'), 0, 0, 1000000)), r2(num(cf.get('L'), 0, 0, 1000000))
        if not L > 0:
            return jsonify({'ok': False, 'erro': 'coloque o limite de perda da sessão antes de ligar'}), 400
        if L < E:
            return jsonify({'ok': False, 'erro': 'o limite de perda precisa ser pelo menos o valor da entrada ($%.2f)' % E}), 400
        rec = cf.get('rec') if cf.get('rec') in ('sem', 'mult', 'exata') else 'sem'
        G = 0 if rec == 'sem' else int(num(cf.get('G'), 1, 1, 4))
        x = limpa_x(rb, cf.get('x'))
        u = {'conta': conta, 'rb': rb, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'], 'parado': '', 't_lig': int(time.time()),
             'mks': x['mks'], 'x': x, 'E': E, 'W': W, 'L': L, 'mult': int(num(cf.get('mult'), 100, 1, 1000)), 'rr': num(cf.get('rr'), 1, 0, 5),
             'rec': rec, 'G': G, 'M': num(cf.get('M'), 2, 1.2, 4), 'C': int(num(cf.get('C'), 1, 1, 5)), 'cFim': 'parar' if cf.get('cFim') == 'parar' else 'reset',
             'pc': int(num(cf.get('pc'), 0, 0, 3600)), 'pausa': int(num(cf.get('pausa'), 0, 0, 3600)), 'teto': int(num(cf.get('teto'), 0, 0, 90)),
             'trava': int(num(cf.get('trava'), 0, 0, 90)), 'D': r2(num(cf.get('D'), 0, 0, 100000)), 'dgp': int(num(cf.get('dgp'), 0, 0, 100)) if int(num(cf.get('dgp'), 0, 0, 100)) in (30, 50, 70, 80) else 0, 'dgm': 1 if str(cf.get('dgm')) in ('1', 'ultimo') else 0,
             'travaOn': bool(u0.get('travaOn')) if continua else False, 'banca0': float(u0.get('banca0') or 0) if continua else (saldo or 0),
             'sess': u0['sess'] if continua else {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'cw': 0, 'cl': 0, 'pico': 0.0},
             't_sess': u0.get('t_sess') if continua else int(time.time()), 'feito': u0.get('feito') or {}, 'pult': u0.get('pult'),
             'ciclo': None, 'prox': 0, 'erros': 0, 'fase': 'lendo os mercados…', 'saldo': saldo}
        if continua:
            s = u['sess']
            if W > 0 and s['pl'] >= W - 1e-9:
                return jsonify({'ok': False, 'erro': 'a meta desta sessão já foi batida: toque em “Nova sessão” para começar outra'}), 400
            if -s['pl'] + E > L + 1e-9:
                return jsonify({'ok': False, 'erro': 'a próxima entrada passaria do limite de perda desta sessão: toque em “Nova sessão”'}), 400
        nv.salva(conta, rb, u)
        nv.kv.set(P + 'pmot:%s:%s' % (conta, rb), '', ex=60)
        nv.kv.set(P + 'vende:%s:%s' % (conta, rb), '', ex=5)
        nv.liga(conta, rb, True)
        Ls, ch = nv.lista(), conta + ':' + rb
        if ch not in Ls:
            Ls.append(ch)
            nv.kv.jset(K_LISTA, Ls)
        nv.garante()
        nv.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': '☁ %s LIGADO na conta %s · entrada $%.2f ×%d · meta %s · limite $%.2f%s' % (
            ROBOS[rb]['n'], str(info['tipo']).upper(), E, u['mult'], ('$%.2f' % W) if W else 'sem', L,
            (' · recuperação %s até %d por ciclo × %d ciclo%s' % ('exata' if rec == 'exata' else '×%s' % str(u['M']).replace('.', ','), G, u['C'], 's' if u['C'] > 1 else '')) if G else '')})
        return jsonify({'ok': True, 'cfg': publico(u)})

    @app.route('/api/nuvem-global/desligar', methods=['POST'])
    def _glb_desligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        rb = robo(d)
        if not rb:
            return jsonify({'ok': False, 'erro': 'robô desconhecido'}), 400
        conta = str(d['conta'])
        u = nv.cfg(conta, rb)
        if u and not nv.ligado(conta, rb) and not u.get('ab') and u.get('parado'):
            return jsonify({'ok': True, 'ja': True})
        fecha = d.get('fecha', True) is not False
        mot = '%s · encerrado por você%s' % (ROBOS[rb]['n'], (' (a posição aberta será fechada agora)' if fecha else ' (a posição aberta termina no alvo ou no limite)') if u.get('ab') else '')
        nv.kv.set(P + 'pmot:%s:%s' % (conta, rb), mot, ex=86400)
        if fecha and u.get('ab'):
            nv.kv.set(P + 'vende:%s:%s' % (conta, rb), '1', ex=600)
        nv.liga(conta, rb, False)
        if u:
            u['parado'], u['t_parou'], u['fase'] = mot, int(time.time()), 'parado'
            nv.salva(conta, rb, u)
        nv.op_log(conta, {'t': int(time.time()), 'rb': rb, 'aviso': mot})
        return jsonify({'ok': True})

    @app.route('/api/nuvem-global/zerar', methods=['POST'])
    def _glb_zerar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta, rb = str(d['conta']), robo(d)
        if d.get('hist'):
            nv.kv.jset(P + 'ops:' + conta, [], ex=86400 * 30)
            nv.kv.jset(P + 'opsr:' + conta, [], ex=86400 * 60)
            return jsonify({'ok': True})
        if not rb:
            return jsonify({'ok': False, 'erro': 'robô desconhecido'}), 400
        if nv.ligado(conta, rb):
            return jsonify({'ok': False, 'erro': 'desligue antes de zerar a sessão'}), 400
        u = nv.cfg(conta, rb)
        if u:
            u['sess'] = {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'cw': 0, 'cl': 0, 'pico': 0.0}
            u['t_sess'], u['parado'], u['travaOn'], u['ciclo'] = int(time.time()), '', False, None
            u['banca0'] = float(info['saldo']) if info.get('saldo') is not None else u.get('banca0')
            nv.salva(conta, rb, u)
        return jsonify({'ok': True})

    @app.route('/api/nuvem-global/estado', methods=['POST'])
    def _glb_estado():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        rb = robo(d) or 'titan'
        try:
            if nv.pid != os.getpid():
                nv.garante()
        except Exception:
            pass
        rs, u = {}, None
        for r in ROBOS:
            ur = nv.cfg(conta, r)
            if not ur:
                continue
            lg = nv.ligado(conta, r)
            rs[r] = {'ligado': lg, 'parado': ur.get('parado'), 'fase': ur.get('fase'), 'sess': ur.get('sess'), 'ab': bool(ur.get('ab'))}
            if r == rb:
                u = dict(ur)
                u['ligado'] = lg
        x = (u or {}).get('x') or limpa_x(rb, d.get('x'))
        g = int(num(d.get('g'), 0, 0, 3600)) or int(x.get('g') or ROBOS[rb]['g'])
        g = g if g in GRANS else ROBOS[rb]['g']
        mk = CURTO.get(d.get('mk'), d.get('mk'))
        if mk not in NOME:
            mk = ((u or {}).get('ab') or {}).get('mk') or (x.get('mks') or [CURTO[ROBOS[rb]['pad'][0]]])[0]
        nv.pede(mk, g)
        mt = float(nv.kv.get(K_MOTOR) or 0)
        h = nv.kv.get(P + 'hb:%s:%s' % (conta, rb))
        cd = nv.kv.jget(P + 'cd:%s:%d' % (mk, g), []) or []
        pxs = nv.kv.jget(P + 'px', {}) or {}
        ag = time.time()
        merc = {s: {'p': v[1], 'ab': ag - float(v[0]) < 180} for s, v in pxs.items() if s in NOME}
        leit = None
        if u and u.get('ligado') and (u.get('leit') or {}).get(mk):
            leit = {'leit': u['leit'][mk], 'fase': (u.get('fases') or {}).get(mk), 'nota': (u.get('nota') or {}).get(mk)}
        elif cd and g == int(x.get('g') or ROBOS[rb]['g']):
            try:
                R = _sinal(rb, mk, x, ag, (merc.get(mk) or {}).get('p'), fechadas(cd, g, ag))
                leit = {k: R.get(k) for k in ('leit', 'fase', 'nota', 'votos', 'caixa')}
                if R.get('gat'):
                    leit['gat'] = {k: R['gat'].get(k) for k in ('dir', 'alvo', 'stop', 'tag', 'mot')}
            except Exception as e:
                leit = {'fase': 'erro: %s' % str(e)[:80]}
        rad = (u or {}).get('rad') if u and u.get('ligado') else None   # TITAN-V2: radar dos mercados
        if rad is None and rb == 'titan':
            try:
                gx = int(x.get('g') or ROBOS[rb]['g'])
                ck = json.dumps([rb, x], sort_keys=True)
                cc = _RADAR.get(ck)
                if cc and ag - cc[0] < 15:
                    rad = cc[1]
                else:
                    rad = {}
                    for s in x.get('mks') or []:
                        nv.pede(s, gx)
                        cs_ = fechadas(nv.kv.jget(P + 'cd:%s:%d' % (s, gx), []) or [], gx, ag)
                        if not cs_ or not (merc.get(s) or {}).get('ab'):
                            rad[s] = [NOME.get(s, s), 0, 0, 0, 0, 'mercado fechado agora' if cs_ else 'juntando velas']
                            continue
                        R_ = _sinal(rb, s, x, ag, (merc.get(s) or {}).get('p'), cs_)
                        rad[s] = [NOME.get(s, s), int(R_.get('nota') or 0)] + [int(v) for v in (R_.get('votos') or [0, 0])[:2]] + [1 if R_.get('gat') else 0, R_.get('fase') or '']
                    if len(_RADAR) > 200:
                        _RADAR.clear()
                    _RADAR[ck] = (ag, rad)
            except Exception as e:
                rad = {'erro': str(e)[:80]}
        ops = nv.ops(conta, rb, 150, 60) if d.get('so') else nv.ops(conta, None, int(num(d.get('n'), 300, 1, 600)), 60)
        return jsonify({'ok': True, 'versao': VERSAO, 'robo': rb, 'cfg': publico(u) if u else None, 'robos': rs, 'ops': ops,
                        'dias': nv.dias(conta), 'mk': mk, 'g': g, 'cd': cd, 'merc': merc, 'leit': leit, 'motor': ag - mt < 60,
                        'robo_idade': int(ag - float(h)) if h else None, 'saldo': info.get('saldo'), 'agora': ag, 'rad': rad})

    @app.route('/api/nuvem-global/lab', methods=['POST'])
    def _glb_lab():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        rb = robo(d)
        if not rb:
            return jsonify({'ok': False, 'erro': 'robô desconhecido'}), 400
        x = limpa_x(rb, d.get('x'))
        mk = CURTO.get(d.get('mk'), d.get('mk'))
        mk = mk if mk in x['mks'] or mk in NOME else x['mks'][0]
        mult = int(num(d.get('mult'), 100, 1, 1000))
        rr = num(d.get('rr'), 1, 0, 5)
        ch = P + 'lab:' + hashlib.sha1(json.dumps([rb, mk, x, mult, rr], sort_keys=True).encode()).hexdigest()[:16]
        st = nv.kv.jget(ch) or {}
        if st.get('st') == 'pronto' and time.time() - float(st.get('t') or 0) < 3600 and not d.get('novo'):
            return jsonify({'ok': True, 'st': 'pronto', 'res': st.get('res'), 't': st.get('t')})
        if st.get('st') == 'erro' and time.time() - float(st.get('t') or 0) < 60 and not d.get('novo'):
            return jsonify({'ok': False, 'erro': 'o laboratório falhou: ' + str(st.get('msg') or '')})
        if st.get('st') == 'rodando' and time.time() - float(st.get('t') or 0) < 300:
            return jsonify({'ok': True, 'st': 'rodando', 'msg': st.get('msg') or 'começando'})
        rodam = nv.kv.jget(P + 'labs', {}) or {}
        rodam = {k: v for k, v in rodam.items() if time.time() - float(v) < 300}
        if len(rodam) >= 2:
            return jsonify({'ok': False, 'erro': 'o laboratório está ocupado com outros testes: tente de novo em 1 minuto'})
        rodam[ch] = time.time()
        nv.kv.jset(P + 'labs', rodam, ex=600)

        def roda():
            def prog(m):
                nv.kv.jset(ch, {'st': 'rodando', 't': time.time(), 'msg': m}, ex=600)
            try:
                r = laboratorio(rb, mk, x, mult, prog, rr)
                nv.kv.jset(ch, {'st': 'pronto', 't': time.time(), 'res': r}, ex=86400)
            except Exception as e:
                nv.kv.jset(ch, {'st': 'erro', 't': time.time(), 'msg': str(e)[:200]}, ex=600)
            finally:
                R_ = nv.kv.jget(P + 'labs', {}) or {}
                R_.pop(ch, None)
                nv.kv.jset(P + 'labs', R_, ex=600)
        nv.kv.jset(ch, {'st': 'rodando', 't': time.time(), 'msg': 'começando'}, ex=600)
        threading.Thread(target=roda, daemon=True).start()
        return jsonify({'ok': True, 'st': 'rodando', 'msg': 'começando'})

    @app.route('/api/nuvem-global/versao', methods=['GET'])
    def _glb_versao():
        return jsonify({'ok': True, 'versao': VERSAO, 'robos': list(ROBOS), 'motor': time.time() - float(nv.kv.get(K_MOTOR) or 0) < 60})

    @app.route('/api/admin/nuvem-global', methods=['GET'])
    def _glb_admin():
        s = os.environ.get('ADMIN_SENHA', '')
        if not s or request.headers.get('X-Admin-Token') != s:
            return jsonify({'ok': False}), 403
        out = []
        for ch in nv.lista():
            conta, rb = ch.split(':', 1)
            u = nv.cfg(conta, rb)
            out.append({'conta': conta[:3] + '…' + conta[-3:], 'robo': rb, 'tipo': u.get('tipo'), 'ligado': nv.ligado(conta, rb), 'parado': u.get('parado'), 'sess': u.get('sess'), 'fase': u.get('fase')})
        return jsonify({'ok': True, 'versao': VERSAO, 'lider': nv.lider, 'pid': nv.pid, 'ws': EST['ws'], 'ticks': EST['ticks'], 'hist': len(EST['hist']),
                        'abertos': [s for s in MERC if aberto(s)], 'pessoas': out})

    log('%s registrada' % VERSAO)
    return nv
