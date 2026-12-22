# -*- coding: utf-8 -*-
"""SALA-PESQUISA-V1 — pesquisa longa das salas de teste (Pico e Touch), no lugar de "a melhor dos últimos 1.000 ticks".

- Cada opção (mercado × aposta) é testada em até 20.000 ticks reais, divididos em 4 pedaços seguidos.
- Só passa a opção que, com o pagamento real, ficou acima do acerto de empate em TODOS os pedaços e com folga estatística
  (z >= ZMIN no total). Se nenhuma passar, a sala fica em pausa ("nenhuma opção passou") em vez de mandar sinal fraco.
- Ao vivo: a opção escolhida é reprovada se, nas entradas de verdade da sala, ficar 5 pontos abaixo do empate (40+ entradas).
- Placar com ciclos de recuperação simulados (2 e 3 ciclos, teto de 20× a entrada), para comparar com o placar sem ciclos.
Testar muitas opções faz algumas passarem por sorte; por isso o corte é alto e o ao vivo pode reprovar.
"""
import math, os, time

NSEG = 4
ZMIN = float(os.environ.get('SALA_PQ_ZMIN', '2.5'))
TETO = 20.0


def avalia(cont, pm_fn, bloq=None, nmin=500, zmin=None):
    """cont: {(mk, opt): [[n, w] por pedaço]} · pm_fn(opt) = lucro por $1 · devolve (linhas ordenadas, melhor que passou ou None)"""
    zmin = ZMIN if zmin is None else zmin
    agora = time.time()
    rows = []
    for (mk, opt), segs in cont.items():
        n = sum(s[0] for s in segs)
        w = sum(s[1] for s in segs)
        if not n:
            continue
        pm = float(pm_fn(opt))
        pre = 1.0 / (1 + pm)
        ac = w * 1.0 / n
        z = (ac - pre) / math.sqrt(pre * (1 - pre) / n)
        sok = sum(1 for s in segs if s[0] and s[1] * 1.0 / s[0] >= pre)
        bl = bool(bloq and bloq.get((mk, opt), 0) > agora)
        passa = n >= nmin and z >= zmin and sok == len(segs) and not bl
        rows.append({'mk': mk, 'opt': opt, 'n': n, 'w': w, 'ac': round(ac * 100, 2), 'pre': round(pre * 100, 2), 'pm': round(pm, 4), 'z': round(z, 2),
                     'segs': [round(s[1] * 100.0 / s[0], 1) if s[0] else None for s in segs], 'sok': sok, 'nseg': len(segs), 'R': round(w * pm - (n - w), 1),
                     'passa': passa, 'bloq': bl})
    rows.sort(key=lambda r: (0 if r['passa'] else 1, -r['z']))
    best = rows[0] if rows and rows[0]['passa'] else None
    return rows, best


def pag_ok(ac_pct, pm):
    """o pagamento de agora ainda compensa a chance medida na pesquisa?"""
    return (ac_pct / 100.0) * (1 + pm) - 1 >= 0


def stakes(pm, gm):
    s = []
    for k in range(gm + 1):
        s.append((sum(s) + pm) / pm if k else 1.0)
    return s


def rec_sim(cic, C, teto=TETO):
    """cic: ciclos em ordem de tempo [{'win', 'lvl', 'pm', 'gm'}] · recuperação em C ciclos (como os robôs), teto em × a entrada"""
    R, div, parc, maior, assumiu = 0.0, 0.0, 0, 1.0, 0
    for c in cic:
        pm, gm = float(c.get('pm') or 1), int(c.get('gm') or 0)
        alvo = div / parc if div > 1e-9 and parc else 0.0
        st, perda = [], 0.0
        for k in range(gm + 1):
            v = (perda + alvo + pm) / pm if (k or alvo) else 1.0
            st.append(v)
            perda += v
        if max(st) > teto + 1e-9 and alvo > 0:   # passou do teto: assume a dívida e faz o ciclo normal
            assumiu += 1
            div, parc, alvo = 0.0, 0, 0.0
            st = stakes(pm, gm)
        maior = max(maior, max(st))
        L = int(c.get('lvl') or 0)
        if c.get('win'):
            ganho = pm * st[L] - sum(st[:L])
            R += ganho
            if alvo > 0:
                div = max(0.0, div - alvo)
                parc -= 1
                if parc <= 0 or div <= 1e-9:
                    div, parc = 0.0, 0
        else:
            p = sum(st)
            R -= p
            div += p
            parc = C
    return {'R': round(R, 2), 'maior': round(maior, 2), 'assumiu': assumiu, 'divida': round(div, 2)}


def ciclos_em_ordem(L, gm_padrao):
    """sinais da sala (mais novo primeiro) -> ciclos fechados em ordem de tempo"""
    por = {}
    for x in L:
        por.setdefault(x.get('ciclo') or x.get('id'), []).append(x)
    out = []
    for xs in por.values():
        xs = sorted(xs, key=lambda y: y.get('t', 0))
        u = xs[-1]
        if not (u.get('fim') or u.get('win')):
            continue
        out.append({'t': xs[0].get('t', 0), 'win': bool(u.get('win')), 'lvl': int(u.get('lvl') or 0), 'pm': float(u.get('pm') or 1), 'gm': int(u.get('gm', gm_padrao))})
    out.sort(key=lambda c: c['t'])
    return out


def com_ciclos(L, gm_padrao):
    cic = ciclos_em_ordem(L, gm_padrao)
    return {str(C): rec_sim(cic, C) for C in (2, 3)}
