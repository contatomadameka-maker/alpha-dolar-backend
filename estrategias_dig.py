# -*- coding: utf-8 -*-
"""ESTRATEGIAS-DIG-V1 — "Minhas estratégias" e catalogador de dígitos, usados pelo Alpha IA Pro e pelo Alpha IA Avançado na nuvem.

Estratégia = sequência de 1 a 8 tokens (do mais antigo para o mais novo) + a entrada + esperar 0-3 ticks + mercado.
Tokens: P (par) · I (ímpar) · A (acima: 5 a 9) · B (abaixo: 0 a 4) · 0-9 (o dígito exato) · * (qualquer).
Entradas: p (PAR) · i (ÍMPAR) · oX (ACIMA DE X) · uX (ABAIXO DE X). Contrato de 1 tick.
Catálogo: testa no histórico do mercado, dividido em antigo (60%) e novo (40%); "agora" = as últimas 20 aparições.
O empate é aproximado pelo pagamento da Deriv (~97,5% do justo): par/ímpar 51,3%, acima de 4 51,3%, acima de 2 71,8%...
"""
import math, time, threading

TOKS = 'PIAB0123456789*'
_LK = threading.RLock()
_CACHE = {}


def casa(t, d):
    if t == '*':
        return True
    if t == 'P':
        return d % 2 == 0
    if t == 'I':
        return d % 2 == 1
    if t == 'A':
        return d >= 5
    if t == 'B':
        return d <= 4
    return t.isdigit() and int(t) == d


def bate(seq, D, n):
    """a sequência termina no índice n de D?"""
    L = len(seq)
    if n < L - 1 or n >= len(D):
        return False
    for k in range(L):
        if not casa(seq[k], D[n - L + 1 + k]):
            return False
    return True


def ent(e):
    """(contrato, barreira, nome, chance) da entrada"""
    e = str(e or '')
    if e == 'p':
        return 'DIGITEVEN', None, 'PAR', .5
    if e == 'i':
        return 'DIGITODD', None, 'ÍMPAR', .5
    if len(e) == 2 and e[0] in 'ou' and e[1].isdigit():
        x = int(e[1])
        if e[0] == 'o' and 0 <= x <= 8:
            return 'DIGITOVER', x, 'ACIMA DE %d' % x, (9 - x) / 10.0
        if e[0] == 'u' and 1 <= x <= 9:
            return 'DIGITUNDER', x, 'ABAIXO DE %d' % x, x / 10.0
    return None


def ganha(e, d):
    c = ent(e)
    if not c:
        return False
    ct, b = c[0], c[1]
    if ct == 'DIGITEVEN':
        return d % 2 == 0
    if ct == 'DIGITODD':
        return d % 2 == 1
    if ct == 'DIGITOVER':
        return d > b
    return d < b


def empate(e):
    c = ent(e)
    return min(.99, c[3] / 0.975) if c else .513


def wil(w, n, z=1.96):
    if n <= 0:
        return 0.0
    p = w / float(n)
    return (p + z * z / (2 * n) - z * math.sqrt(p * (1 - p) / n + z * z / (4.0 * n * n))) / (1 + z * z / n)


def le(L, max_n=20):
    """limpa a lista de estratégias que veio da página"""
    out = []
    for x in (L or [])[:max_n]:
        try:
            seq = [str(t).upper() for t in (x.get('seq') or [])][:8]
            if not seq or any(t not in TOKS for t in seq) or not ent(x.get('ent')):
                continue
            out.append({'id': str(x.get('id') or '')[:20], 'nome': str(x.get('nome') or '')[:60] or (' '.join(seq) + ' → ' + ent(x.get('ent'))[2]),
                        'seq': seq, 'ent': str(x.get('ent')), 'esp': max(0, min(3, int(x.get('esp') or 0))), 'mk': str(x.get('mk') or 'todos'), 'on': x.get('on') is not False})
        except Exception:
            continue
    return out


def stats(e, D):
    """acerto no antigo (60%), no novo (40%) e nas últimas 20 aparições"""
    seq, esp, en = e['seq'], int(e.get('esp') or 0), e['ent']
    n0 = len(D)
    cut = int(n0 * .6)
    a = [0, 0]
    b = [0, 0]
    rs = []
    for i in range(len(seq) - 1, n0 - 1 - esp):
        if bate(seq, D, i):
            w = ganha(en, D[i + 1 + esp])
            t = a if i < cut else b
            t[0] += 1
            t[1] += 1 if w else 0
            rs.append('1' if w else '0')
    n, w = a[0] + b[0], a[1] + b[1]
    be = empate(en)
    r20 = ''.join(rs[-20:])
    return {'nA': a[0], 'wA': a[1], 'nB': b[0], 'wB': b[1], 'n': n, 'w': w, 'p': round(w / n, 4) if n else 0, 'pA': round(a[1] / a[0], 4) if a[0] else 0,
            'pB': round(b[1] / b[0], 4) if b[0] else 0, 'wil': round(wil(w, n), 4), 'be': round(be, 4), 'r20': r20, 'q20': round(r20.count('1') / float(len(r20)), 4) if r20 else 0,
            'ok': bool(a[0] >= 30 and b[0] >= 20 and a[1] / float(a[0]) >= be + .02 and b[1] / float(b[0]) >= be + .01 and wil(w, n) >= be)}


def quente(e, D, qt):
    """a estratégia está acertando agora? (qt% nas últimas 20 aparições, com pelo menos 10)"""
    if not qt:
        return True, None
    s = stats(e, D[-1500:])
    r = s['r20']
    if len(r) < 10:
        return False, s
    return r.count('1') * 100.0 / len(r) >= qt, s


def dispara(ests, D, mk, qt=0):
    """a primeira estratégia ligada cujo gatilho acabou de completar (considerando o esperar); devolve (estratégia, stats|None) ou (None, motivo)"""
    n = len(D) - 1
    frio = ''
    for e in ests:
        if not e.get('on') or e.get('mk') not in ('todos', mk):
            continue
        if bate(e['seq'], D, n - int(e.get('esp') or 0)):
            ok, s = quente(e, D, qt)
            if ok:
                return e, s
            frio = 'a estratégia "%s" apareceu, mas está fria agora (%s nas últimas 20)' % (e['nome'], ('%d%%' % round(s['q20'] * 100)) if s and s['r20'] else 'poucas aparições')
    return None, frio


def candidatos(fam):
    C = []
    seqs2 = []
    for L in range(2, 6):
        for m in range(2 ** L):
            seqs2.append([('A' if (m >> k) & 1 else 'B') for k in range(L)])
    if 'pi' in fam:
        for s in seqs2:
            s2 = ['P' if t == 'A' else 'I' for t in s]
            C.append((s2, 'p'))
            C.append((s2, 'i'))
        for d in range(10):
            for q in ([str(d)], [str(d), str(d)]):
                C.append((q, 'p'))
                C.append((q, 'i'))
    if 'ab' in fam:
        for s in seqs2:
            C.append((s, 'o4'))
            C.append((s, 'u5'))
        for d in range(10):
            for q in ([str(d)], [str(d), str(d)]):
                C.append((q, 'o4'))
                C.append((q, 'u5'))
    return C


def catalogo(D, fam=('pi', 'ab'), chave=None, n=40):
    """testa os gatilhos prontos no histórico; cache de 2 min por chave"""
    k = (chave, tuple(fam), len(D) // 200)
    with _LK:
        c = _CACHE.get(k)
        if c and time.time() - c[0] < 120:
            return c[1]
    out = []
    for seq, en in candidatos(fam):
        e = {'seq': seq, 'ent': en, 'esp': 0}
        s = stats(e, D)
        if s['n'] < 50:
            continue
        s.update({'seq': seq, 'ent': en, 'nome': ' '.join(seq) + ' → ' + ent(en)[2]})
        out.append(s)
    out.sort(key=lambda x: (not x['ok'], -(x['wil'] - x['be'])))
    res = {'testadas': len(out), 'passaram': sum(1 for x in out if x['ok']), 'itens': out[:n], 'ticks': len(D)}
    with _LK:
        if len(_CACHE) > 60:
            _CACHE.clear()
        _CACHE[k] = (time.time(), res)
    return res
