# -*- coding: utf-8 -*-
"""SALA-TOUCH-V1 — Sala de Sinais do Touch (Toca / Não toca, ONETOUCH / NOTOUCH) com ticks reais.

Contrato: barreira acima (▲) ou abaixo (▼) do preço de entrada, por N ticks (padrão 10, env SALA_TOUCH_N).
TOCA ganha se o preço encostar na barreira em algum momento; NÃO TOCA ganha se nunca encostar.
A distância da barreira é medida no tamanho do mercado: k × (movimento médio dos últimos 100 ticks) × √N, com k = 0,7 / 1,0 / 1,5.
Assim a mesma opção vale nos 10 mercados e o pagamento (pedido à Deriv num mercado, a cada 10 min) serve para todos.
A cada 15 min (e depois de um ciclo perdido) a sala testa as opções (padrão 11: sem o Toca 1,5×, env SALA_TOUCH_OPC) (Toca/Não toca × ▲/▼ × k) nos últimos 1.000 ticks dos 10 mercados
e usa a melhor (maior resultado por entrada, mínimo 40 entradas). Gale até o G2 (env SALA_TOUCH_GALES) no tick seguinte.
Laboratório: filtros testados sem dinheiro nos ticks reais. Testar muitas opções favorece o passado: o placar ao vivo é o que vale.

Roda no servidor principal (onde SALAS_FORA=1); para mudar: SALA_TOUCH_ONDE=salas.
Rotas: GET /api/sala-touch/agora · /api/sala-touch/placar?dias=N · /api/sala-touch/lab?dias=N
"""
import os, json, time, threading, uuid, math
from datetime import datetime, timezone, timedelta
try:
    import sala_pesquisa as SPQ   # SALA-PESQUISA-V1
except Exception:   # pragma: no cover
    from backend import sala_pesquisa as SPQ   # noqa
LONGO = int(os.environ.get('SALA_PQ_TICKS', '20000'))
PAUSA_REVE = 300
NMIN_L = 800

VERSAO = 'SALA-TOUCH-V1-PQ'   # SALA-PESQUISA-V1: pesquisa longa (20.000 ticks, 4 pedaços), pagamento conferido, reprovação ao vivo, placar com ciclos
P = 'sala_touch:'
BRT = timezone(timedelta(hours=-3))
NOMES = {'1HZ10V': 'Volatility 10 (1s)', '1HZ25V': 'Volatility 25 (1s)', '1HZ50V': 'Volatility 50 (1s)', '1HZ75V': 'Volatility 75 (1s)',
         '1HZ100V': 'Volatility 100 (1s)', 'R_10': 'Volatility 10', 'R_25': 'Volatility 25', 'R_50': 'Volatility 50', 'R_75': 'Volatility 75', 'R_100': 'Volatility 100'}
MKS = [m for m in (os.environ.get('SALA_TOUCH_MKS', '') or ','.join(NOMES)).split(',') if m in NOMES] or list(NOMES)
N = max(5, min(15, int(os.environ.get('SALA_TOUCH_N', '10'))))
GMAX = max(0, min(3, int(os.environ.get('SALA_TOUCH_GALES', '2'))))
ESPERA = int(os.environ.get('SALA_TOUCH_ESPERA', '20'))
ESPERA_GALE = int(os.environ.get('SALA_TOUCH_ESPERA_GALE', '1'))
REVE = int(os.environ.get('SALA_TOUCH_REVE', '900'))
JAN, NMIN = 1000, 40
KS = [0.7, 1.0, 1.5]
OPC = [(tp, ld, k) for tp in ('touch', 'notouch') for ld in ('up', 'dn') for k in KS]
# opções que a sala pode usar nos sinais (o laboratório testa todas). Padrão: tira o "Toca 1,5×", que acerta só ~16%.
_SO = (os.environ.get('SALA_TOUCH_OPC') or '').strip()
OPC_SINAL = [o for o in OPC if ('%s|%s|%s' % o) in _SO.split(',')] if _SO else [o for o in OPC if not (o[0] == 'touch' and o[2] >= 1.5)]
OPC_SINAL = OPC_SINAL or OPC
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
EST = {'ws': None, 'ticks': 0, 'brutos': 0, 'sem_mk': 0, 'amostra': None, 'ult_tick': 0, 'erro': '', 'pid': os.getpid(), 'lider': False, 'pm_fonte': 'estimado', 'pm_erro': ''}
LAB_F = [('base', 'Sem filtro (controle)'), ('sobe2', 'Depois de 2 ticks subindo'), ('sobe3', 'Depois de 3 ticks subindo'),
         ('desce2', 'Depois de 2 ticks descendo'), ('desce3', 'Depois de 3 ticks descendo'), ('grande', 'Depois de um tick grande (2× a média)'),
         ('calmo', 'Mercado calmo (últimos 10 ticks pequenos)'), ('agitado', 'Mercado agitado (últimos 10 ticks grandes)'), ('tend', 'A favor da tendência dos últimos 10 ticks')]


def log(*a):
    try:
        print('[SalaTouch]', *a, flush=True)
    except Exception:
        pass


def _motor_aqui(var):
    onde = (os.environ.get(var) or 'principal').strip().lower()
    fora = bool(os.environ.get('SALAS_FORA'))
    return fora if onde == 'principal' else not fora


def nome_op(tp, ld, k):
    return ('Toca' if tp == 'touch' else 'Não toca') + ' ' + ('▲' if ld == 'up' else '▼') + ' ' + ('%.1f' % k).replace('.', ',') + '×'


def chave(tp, ld, k):
    return '%s|%s|%s' % (tp, ld, k)


def mov(px, i):
    """movimento médio dos 100 ticks até i (inclusive)"""
    a = max(1, i - 99)
    s = 0.0
    for j in range(a, i + 1):
        s += abs(px[j] - px[j - 1])
    return s / max(1, i + 1 - a)


def dist(px, i, k):
    return k * mov(px, i) * math.sqrt(N)


def ganha(tp, ld, spot, D, tk):
    b = spot + D if ld == 'up' else spot - D
    toc = any((x >= b) if ld == 'up' else (x <= b) for x in tk[:N])
    return toc if tp == 'touch' else not toc


def pm_estimado(p):
    return max(0.05, 0.95 / max(0.02, p) - 1)


def simula(px, tp, ld, k, pm):
    w = l = 0
    i = 100
    while i + N < len(px):
        D = dist(px, i, k)
        if D > 0:
            if ganha(tp, ld, px[i], D, px[i + 1:i + 1 + N]):
                w += 1
            else:
                l += 1
        i += N + 1
    n = w + l
    return {'n': n, 'w': w, 'l': l, 'R': round(w * pm - l, 2), 'ac': round(w * 100.0 / n, 1) if n else 0, 'pre': round(100.0 / (1 + pm), 1)}


def stakes(pm, gm=None):
    gm = GMAX if gm is None else gm
    s = []
    for k in range(gm + 1):
        s.append(round((sum(s) + pm) / pm, 4) if k else 1.0)
    return s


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

    def lider(self, k, eu, ex):
        if self._r is not None:
            try:
                if self._r.set(k, eu, nx=True, ex=ex):
                    return True
                if self._r.get(k) == eu:
                    self._r.expire(k, ex)
                    return True
                return False
            except Exception:
                pass
        return True

    def jget(self, k, d=None):
        try:
            v = self.get(k)
            return json.loads(v) if v else d
        except Exception:
            return d

    def jset(self, k, v, ex=None):
        self.set(k, json.dumps(v), ex)



def hoje():
    return datetime.now(BRT).strftime('%Y-%m-%d')


class Sala(object):
    def __init__(self):
        self.kv = KV()
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.px = {m: [] for m in MKS}
        self.pip = {}
        self.pm = {}                 # chave(tp, ld, k) -> lucro por $1 (proposal real)
        self.pest = {}               # chave -> chance medida (para o pagamento estimado)
        self.esc = None
        self.esc_t = 0
        self.rank = []
        self.sinal = None
        self.ult = None
        self.prox = time.time() + 25
        self.lvl = 0
        self.ciclo = uuid.uuid4().hex[:8]
        self.th = None
        self.ws = None
        self.n_pub = 0
        self.rid = 100
        self.lab_ab = {}
        self.lab_cnt = None
        self.lab_dia = None
        self.lab_t = 0

    def pmv(self, tp, ld, k):
        c = chave(tp, ld, k)
        return self.pm.get(c) or pm_estimado(self.pest.get(c, 0.5))

    # ---------- pagamento real: proposal num mercado só (a barreira é medida no tamanho do mercado, então serve para todos) ----------
    def cota(self, ws, subs, key):
        mk = (self.esc or {}).get('mk') or MKS[1]
        px = self.px.get(mk) or []
        if len(px) < 120:
            return
        dec = self.pip.get(mk, 2)
        ok = 0
        for tp, ld, k in OPC:
            D = dist(px, len(px) - 1, k)
            bar = ('+' if ld == 'up' else '-') + ('%.' + str(dec) + 'f') % max(D, 10 ** -dec)
            o = {'proposal': 1, 'contract_type': 'ONETOUCH' if tp == 'touch' else 'NOTOUCH', 'amount': 10, 'basis': 'stake', 'currency': 'USD',
                 'duration': N, 'duration_unit': 't', 'barrier': bar, key: mk}
            m = self.pede(ws, o, subs, 6)
            if m and m.get('proposal'):
                try:
                    a, b = float(m['proposal']['ask_price']), float(m['proposal']['payout'])
                    if a > 0:
                        self.pm[chave(tp, ld, k)] = round(b / a - 1, 4)
                        ok += 1
                except Exception:
                    pass
                if m.get('subscription'):
                    try:
                        ws.send(json.dumps({'forget': m['subscription']['id']}))
                    except Exception:
                        pass
            elif m and m.get('error'):
                EST['pm_erro'] = str((m.get('error') or {}).get('message', ''))[:120]
            time.sleep(0.25)
        if ok:
            EST['pm_fonte'] = 'deriv'

    # ---------- escolha ----------

    # ---------- SALA-PESQUISA-V1: pesquisa longa, pagamento conferido, reprovação ao vivo ----------
    def vivo_conta(self, s, win):
        e = self.esc
        if not e or s.get('lvl') or s.get('mk') != e['mk'] or self.op_de(s) != e['opt']:
            return
        v = self.vivo = getattr(self, 'vivo', None) or [0, 0]
        v[0] += 1
        v[1] += 1 if win else 0
        if self.lvl == 0 and v[0] >= 40 and v[1] * 100.0 / v[0] < e['pre'] - 5:
            self.bloq = getattr(self, 'bloq', {})
            self.bloq[(e['mk'], e['opt'])] = time.time() + 86400
            log('reprovou ao vivo', e['mk'], e['opt'], v)
            self.esc, self.esc_t = None, time.time()
            self.pausa = 'A opção %s em %s reprovou ao vivo (%d de %d, precisa %.1f%%): fora por 24 h · refazendo a pesquisa' % (self.op_txt(e['opt']), NOMES.get(e['mk'], e['mk']), v[1], v[0], e['pre'])
            self.escolhe('reprovou ao vivo')

    def pag_ok(self, e):
        pm = self.pm_opt(e['opt'])
        if SPQ.pag_ok(e['ac'], pm):
            return True
        log('pagamento caiu', e['mk'], e['opt'], pm)
        self.esc, self.esc_t = None, time.time()
        self.pausa = 'O pagamento de %s caiu para +%d%%: não compensa mais o acerto medido (%.1f%%). Sala em pausa até a próxima pesquisa.' % (self.op_txt(e['opt']), round(pm * 100), e['ac'])
        return False

    def escolhe(self, motivo):
        self.esc_t = time.time()
        cont, mks_ok = {}, 0
        for mk in MKS:
            px = self.px[mk][-LONGO:]
            if len(px) < 4000:
                continue
            mks_ok += 1
            for opt in self.opcoes():
                cont[(mk, opt)] = self.conta_segs(px, opt)
        if hasattr(self, 'pos_conta'):
            self.pos_conta(cont)
        if not cont:
            self.esc, self.pq = None, {'t': time.time(), 'motivo': motivo, 'rows': [], 'mks': 0, 'zmin': SPQ.ZMIN}
            mx_ = max([len(self.px[m]) for m in MKS] or [0])
            self.pausa = 'Juntando o histórico dos mercados para a pesquisa longa… (maior: %d de 4.000 ticks)' % mx_   # SALA-PESQUISA-FIX2
            self.esc_t = time.time() - PAUSA_REVE + 30   # tenta de novo em 30 s
            return
        rows, b = SPQ.avalia(cont, self.pm_opt, getattr(self, 'bloq', {}), NMIN_L)
        for r in rows:
            r['nome'] = NOMES.get(r['mk'], r['mk'])
            r['op'] = self.op_txt(r['opt'])
        self.pq = {'t': time.time(), 'motivo': motivo, 'mks': mks_ok, 'ticks': min(len(self.px[m]) for m in MKS) if MKS else 0, 'zmin': SPQ.ZMIN,
                   'testadas': len(rows), 'passaram': sum(1 for r in rows if r['passa']), 'rows': rows[:12]}
        self.rank = self.rank_de(rows[:8])
        if not b:
            if self.esc:
                log('pesquisa: nenhuma opção passou', motivo)
            self.esc = None
            self.pausa = 'Nenhuma das %d opções passou na pesquisa longa (acima do empate nos 4 pedaços e z ≥ %.1f). Sala em pausa: refaz a pesquisa a cada 5 min.' % (len(rows), SPQ.ZMIN)
            return
        novo = self.esc_de(b, motivo)
        if not self.esc or (self.esc['mk'], self.esc['opt']) != (novo['mk'], novo['opt']):
            log('pesquisa escolheu', motivo, novo['mk'], novo['opt'], novo['ac'], '% precisa', novo['pre'], 'z', b['z'])
            self.vivo = [0, 0]
            self.quer_cota = True
        self.esc, self.pausa = novo, ''

    def opcoes(self):
        return list(OPC_SINAL)

    def conta_segs(self, px, opt):
        tp, ld, k = opt
        n = len(px)
        C = [0.0] * n
        for j in range(1, n):
            C[j] = C[j - 1] + abs(px[j] - px[j - 1])
        sq = math.sqrt(N)
        segs = [[0, 0] for _ in range(SPQ.NSEG)]
        i = 100
        while i + N < n:
            a = max(1, i - 99)
            D = k * (C[i] - C[a - 1]) / max(1, i + 1 - a) * sq
            if D > 0:
                sg = min(SPQ.NSEG - 1, i * SPQ.NSEG // n)
                segs[sg][0] += 1
                if ganha(tp, ld, px[i], D, px[i + 1:i + 1 + N]):
                    segs[sg][1] += 1
            i += N + 1
        return segs

    def pos_conta(self, cont):
        tot = {}
        for (mk, opt), segs in cont.items():
            t = tot.setdefault(chave(*opt), [0, 0])
            t[0] += sum(s[0] for s in segs)
            t[1] += sum(s[1] for s in segs)
        for c, (n, w) in tot.items():
            if n:
                self.pest[c] = w * 1.0 / n

    def pm_opt(self, opt):
        return self.pmv(*opt)

    def op_txt(self, opt):
        return nome_op(*opt)

    def op_de(self, s):
        return (s.get('tp'), s.get('ld'), s.get('k'))

    def rank_de(self, rows):
        return [{'mk': r['mk'], 'tp': r['opt'][0], 'ld': r['opt'][1], 'k': r['opt'][2], 'n': r['n'], 'w': r['w'], 'ac': round(r['ac'], 1), 'pre': round(r['pre'], 1), 'R': r['R'], 'z': r['z'], 'passa': r['passa']} for r in rows]

    def esc_de(self, b, motivo):
        tp, ld, k = b['opt']
        return {'mk': b['mk'], 'nome': NOMES.get(b['mk'], b['mk']), 'tp': tp, 'ld': ld, 'k': k, 'op': nome_op(tp, ld, k), 'opt': (tp, ld, k), 'pm': round(self.pm_opt(b['opt']), 4),
                'ac': round(b['ac'], 1), 'pre': round(b['pre'], 1), 'n': b['n'], 'R': b['R'], 'z': b['z'], 'motivo': motivo, 'quando': time.time()}

    # ---------- ticks ----------
    def on_tick(self, mk, q, ep):
        L = self.px.get(mk)
        if L is None:
            return
        L.append(q)
        if len(L) > LONGO + 500:   # SALA-PESQUISA-V1: guarda até 20.000 ticks
            del L[:500]
        EST['ticks'] += 1
        EST['ult_tick'] = ep
        try:
            self.lab(mk, L)
        except Exception as e:
            EST['lab_erro'] = str(e)[:120]
        s = self.sinal
        if s and mk == s['mk']:
            s['tk'].append(q)
            b = s['bar']
            if (s['ld'] == 'up' and q >= b) or (s['ld'] == 'dn' and q <= b):
                s['tocou'] = True
            if s['tocou'] or len(s['tk']) >= N:
                self.fecha((s['tp'] == 'touch') == bool(s['tocou']))
            else:
                self.publica()
            return
        agora = time.time()
        if not self.sinal and self.lvl == 0 and ((not self.esc and agora - self.esc_t > PAUSA_REVE) or (self.esc and agora - self.esc_t > REVE)):   # SALA-PESQUISA-V1: em pausa, refaz a pesquisa a cada 5 min
            self.escolhe('a cada %d min' % (REVE // 60) if self.esc else 'início')
        e = self.esc
        if not self.sinal and e and mk == e['mk'] and agora >= self.prox and len(L) > 110 and (self.lvl > 0 or self.pag_ok(e)):   # SALA-PESQUISA-V1
            D = dist(L, len(L) - 1, e['k'])
            pm = self.pmv(e['tp'], e['ld'], e['k'])
            self.sinal = {'id': uuid.uuid4().hex[:10], 't': agora, 'ep': ep, 'mk': e['mk'], 'nome': e['nome'], 'tp': e['tp'], 'ld': e['ld'], 'k': e['k'], 'op': e['op'], 'pm': round(pm, 4),
                          'p0': q, 'D': D, 'dec': self.pip.get(mk, 2), 'bar': q + D if e['ld'] == 'up' else q - D, 'tk': [], 'tocou': False, 'lvl': self.lvl, 'ciclo': self.ciclo}
            self.publica()
            return
        if e and mk == e['mk']:
            self.n_pub += 1
            if self.n_pub % 2 == 0:
                self.publica()
        elif not e and time.time() - getattr(self, '_pub_t', 0) > 2:   # SALA-PESQUISA-FIX1: em pausa a sala continua publicando (antes ficava "fora do ar")
            self._pub_t = time.time()
            self.publica()

    def fecha(self, win):
        s = self.sinal
        self.sinal = None
        st = stakes(s['pm'])
        res = {'id': s['id'], 't': s['t'], 'mk': s['mk'], 'tp': s['tp'], 'ld': s['ld'], 'k': s['k'], 'op': s['op'], 'pm': s['pm'], 'win': win, 'lvl': s['lvl'], 'ciclo': s['ciclo'], 'gm': GMAX, 'st': st,
               'nt': len(s['tk']), 'tocou': bool(s['tocou'])}
        perdeu = False
        if win or s['lvl'] >= GMAX:
            res['fim'] = 1
            perdeu = not win
            self.lvl, self.ciclo = 0, uuid.uuid4().hex[:8]
            self.prox = time.time() + ESPERA
        else:
            self.lvl = s['lvl'] + 1
            self.prox = time.time() + ESPERA_GALE
        self.ult = dict(res, tf=time.time())
        k = P + 'dia:' + datetime.fromtimestamp(s['t'], BRT).strftime('%Y-%m-%d')
        L = self.kv.jget(k, []) or []
        L.insert(0, res)
        self.kv.jset(k, L[:4000], ex=86400 * 45)
        self.vivo_conta(s, win)   # SALA-PESQUISA-V1
        if perdeu and self.esc:
            self.escolhe('depois do ciclo perdido')
        self.publica()

    def publica(self):
        e = self.esc
        pm = self.pmv(e['tp'], e['ld'], e['k']) if e else None
        sn = None
        if self.sinal:
            s = self.sinal
            sn = {q: s[q] for q in ('id', 't', 'mk', 'nome', 'tp', 'ld', 'k', 'op', 'pm', 'p0', 'D', 'dec', 'bar', 'lvl', 'ciclo', 'tocou')}
            sn['n'] = len(s['tk'])
            sn['tk'] = [round(x, 5) for x in s['tk']]
        out = {'v': VERSAO, 't': time.time(), 'N': N, 'gm': GMAX, 'esc': e, 'rank': self.rank, 'stakes': stakes(pm) if pm else None, 'lvl': self.lvl, 'ciclo': self.ciclo,
               'fase': 'entrada' if self.sinal else 'espera', 'sinal': sn, 'ult': self.ult, 'prox': self.prox, 'ticks': EST['ticks'], 'pm_fonte': EST['pm_fonte'],
               'reve_em': (self.esc_t + REVE) if self.esc_t else None}
        if e and self.px.get(e['mk']):
            out['px'] = [round(x, 5) for x in self.px[e['mk']][-40:]]
        out['pausa'] = getattr(self, 'pausa', '') or ''   # SALA-PESQUISA-V1
        out['pq'] = getattr(self, 'pq', None)
        out['pq_diag'] = {'px': {m: len(self.px[m]) for m in MKS}, 'erro': EST.get('hist_erro') or {}, 'ws': EST.get('ws'), 'lider': EST.get('lider'), 'cai': EST.get('erro', '')}   # SALA-PESQUISA-FIX2
        self.kv.jset(P + 'agora', out, ex=30)

    # ---------- laboratório ----------
    def lab(self, mk, L):
        dia = hoje()
        if self.lab_dia != dia:
            if self.lab_cnt is not None and self.lab_dia:
                self.kv.jset(P + 'lab:dia:' + self.lab_dia, self.lab_cnt, ex=86400 * 45)
            self.lab_dia = dia
            self.lab_cnt = self.kv.jget(P + 'lab:dia:' + dia, {}) or {}
        q = L[-1]
        for kk in [kk for kk in self.lab_ab if kk[4] == mk]:
            a = self.lab_ab[kk]
            a['tk'].append(q)
            f, tp, ld, k = kk[0], kk[1], kk[2], kk[3]
            b = a['bar']
            if (ld == 'up' and q >= b) or (ld == 'dn' and q <= b):
                a['toc'] = True
            if a['toc'] or len(a['tk']) >= N:
                c = self.lab_cnt.setdefault('%s|%s' % (f, chave(tp, ld, k)), [0, 0])
                c[0] += 1
                if (tp == 'touch') == a['toc']:
                    c[1] += 1
                del self.lab_ab[kk]
        n = len(L)
        if n < 110:
            return
        d = [abs(L[i] - L[i - 1]) for i in range(n - 100, n)]
        m100 = sum(d) / 100.0 or 1e-12
        m30 = sum(d[-30:-1]) / 29.0 or 1e-12
        m10 = sum(d[-10:]) / 10.0
        up = [L[-i] > L[-i - 1] for i in (1, 2, 3)]
        dn = [L[-i] < L[-i - 1] for i in (1, 2, 3)]
        tr = L[-1] - L[-11]
        g = {'base': True, 'sobe2': up[0] and up[1], 'sobe3': all(up), 'desce2': dn[0] and dn[1], 'desce3': all(dn),
             'grande': d[-1] >= 2 * m30, 'calmo': m10 < 0.7 * m100, 'agitado': m10 > 1.3 * m100}
        sq = math.sqrt(N)
        for f, _ in LAB_F:
            for tp, ld, k in OPC:
                kk = (f, tp, ld, k, mk)
                if kk in self.lab_ab:
                    continue
                ok = g.get(f)
                if f == 'tend':
                    ok = (tr > 1.5 * m100 * math.sqrt(10)) if ld == 'up' else (tr < -1.5 * m100 * math.sqrt(10))
                if ok:
                    D = k * m100 * sq
                    self.lab_ab[kk] = {'tk': [], 'toc': False, 'bar': L[-1] + D if ld == 'up' else L[-1] - D}
        if time.time() - self.lab_t > 30:
            self.lab_t = time.time()
            self.lab_cnt['_pm'] = {chave(tp, ld, k): round(self.pmv(tp, ld, k), 4) for tp, ld, k in OPC}
            self.kv.jset(P + 'lab:dia:' + dia, self.lab_cnt, ex=86400 * 45)

    # ---------- conexão ----------
    def garante(self):
        if self.th is not None and self.th.is_alive():
            return
        self.th = threading.Thread(target=self.laco, name='sala-touch', daemon=True)
        self.th.start()

    def laco(self):
        time.sleep(10)
        while True:
            try:
                if not self.kv.lider(P + 'lider', self.eu, 20):
                    EST['lider'] = False
                    time.sleep(5)
                    continue
                EST['lider'] = True
                self.roda()
            except Exception as e:
                EST['erro'] = str(e)[:200]
                log('caiu', e)
            EST['ws'] = None
            self.sinal = None
            time.sleep(3)

    def tick_bruto(self, m, subs):
        t = m.get('tick') or {}
        EST['brutos'] += 1
        if EST['amostra'] is None:
            EST['amostra'] = sorted(list(t.keys()))[:12]
        sid = (m.get('subscription') or {}).get('id')
        mk = t.get('symbol') or t.get('underlying_symbol') or (m.get('echo_req') or {}).get('ticks') or subs.get(sid)
        if mk not in self.px:
            EST['sem_mk'] += 1
            return
        try:
            if t.get('pip_size') is not None:
                self.pip[mk] = int(t.get('pip_size'))
            self.on_tick(mk, float(t.get('quote')), int(t.get('epoch') or time.time()))
        except Exception:
            pass

    def pede(self, ws, o, subs, seg=6):
        """manda um pedido e espera a resposta dele (os ticks que chegarem no meio são processados)"""
        self.rid += 1
        r0 = self.rid
        o = dict(o, req_id=r0)
        ws.send(json.dumps(o))
        fim = time.time() + seg
        while time.time() < fim:
            try:
                m = json.loads(ws.recv())
            except Exception:
                continue
            if m.get('req_id') == r0:
                return m
            if m.get('msg_type') == 'tick' and m.get('tick'):
                self.tick_bruto(m, subs)
        return None

    def carrega_hist(self, ws, subs, key):   # SALA-PESQUISA-FIX2: histórico em páginas, renovando a liderança e guardando o erro da Deriv
        EST['hist_erro'] = {}
        for mk in MKS:
            if len(self.px[mk]) >= LONGO // 2:
                continue
            H, fim_, cnt, t0, err, modo = [], 'latest', 5000, time.time(), '', 0
            while len(H) < LONGO and time.time() - t0 < 120:
                if not self.kv.lider(P + 'lider', self.eu, 30):
                    return
                pr, tm = [], []
                for k in (key[0], None):
                    o = {'ticks_history': mk, 'end': fim_, 'count': cnt, 'style': 'ticks'}
                    if modo and fim_ != 'latest':
                        o['start'] = int(fim_) - cnt * 3
                    if k:
                        o[k] = mk
                    m = self.pede(ws, o, subs, 15)
                    if m is None:
                        err = 'sem resposta'
                        continue
                    if m.get('error'):
                        err = str((m.get('error') or {}).get('code', '')) + ' ' + str((m.get('error') or {}).get('message', ''))[:90]
                        continue
                    hh = m.get('history') or {}
                    pr, tm = hh.get('prices') or [], hh.get('times') or []
                    if pr:
                        break
                if not pr:
                    if cnt > 1000:
                        cnt = 1000
                        continue
                    if not modo and fim_ != 'latest':
                        modo = 1
                        continue
                    break
                H = [float(x) for x in pr] + H
                if not tm or len(pr) < 50:
                    break
                cnt = min(cnt, len(pr))
                novo = int(tm[0]) - 1
                if fim_ != 'latest' and novo >= int(fim_):
                    break
                fim_ = novo
                time.sleep(0.25)
            if H:
                self.px[mk] = H[-LONGO:]
            EST.setdefault('hist', {})[mk] = len(self.px[mk])
            if len(H) < 4000:
                EST['hist_erro'][mk] = (err or 'só %d ticks' % len(H))[:120]
            log('historico', mk, len(H), err)
            time.sleep(0.25)

    def roda(self):   # V1.2: assina um mercado de cada vez, esperando a resposta (igual à Sala do Acumulador), e guarda o erro da Deriv
        import websocket
        ws, ult = None, None
        for url in WS_URLS:
            try:
                ws = websocket.create_connection(url, timeout=20, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaSalaTouch)'])
                EST['ws'] = url
                break
            except Exception as e:
                ult = e
        if ws is None:
            raise Exception('não conectou: %s' % ult)
        self.ws = ws
        self.rid = getattr(self, 'rid', 100)
        subs, key = {}, ['underlying_symbol']
        EST['ult_tick'] = time.time()
        EST['subs'] = {}
        try:
            ws.settimeout(3)
            for mk in MKS:
                res = None
                for k in (key[0], 'symbol' if key[0] == 'underlying_symbol' else 'underlying_symbol', None):
                    o = {'ticks': mk, 'subscribe': 1}
                    if k:
                        o[k] = mk
                    m = self.pede(ws, o, subs)
                    if m is None:
                        res = 'sem resposta'
                        continue
                    if m.get('error'):
                        res = 'erro: ' + str((m.get('error') or {}).get('code', '')) + ' ' + str((m.get('error') or {}).get('message', ''))[:90]
                        if 'already' in res.lower():
                            res = 'ok'
                            break
                        continue
                    sid = (m.get('subscription') or {}).get('id')
                    if sid:
                        subs[sid] = mk
                    if m.get('tick'):
                        self.tick_bruto(m, subs)
                    res = 'ok' + ('' if k else ' (só ticks)') + (' · ' + k if k else '')
                    if k:
                        key[0] = k
                    break
                EST['subs'][mk] = res
                time.sleep(0.25)
            self.carrega_hist(ws, subs, key)   # SALA-PESQUISA-FIX2
            log('assinaturas', EST['subs'])
            ws.settimeout(5)
            ult_lid, ult_pm = time.time(), 0
            while True:
                agora = time.time()
                if agora - ult_lid > 5:
                    if not self.kv.lider(P + 'lider', self.eu, 20):
                        return
                    ult_lid = agora
                if (agora - ult_pm > 600 or getattr(self, 'quer_cota', False)) and not self.sinal:   # SALA-PESQUISA-V1: cota logo depois de trocar de opção
                    self.quer_cota = False
                    ult_pm = agora
                    self.cota(ws, subs, key[0])
                try:
                    m = json.loads(ws.recv())
                except Exception:
                    if time.time() - (EST['ult_tick'] or 0) > 30:
                        raise Exception('sem ticks há 30 s · ' + json.dumps(EST.get('subs'))[:300])
                    continue
                if m.get('msg_type') == 'tick' and m.get('tick'):
                    self.tick_bruto(m, subs)
        finally:
            try:
                ws.close()
            except Exception:
                pass


def placar(L):
    """L = sinais (mais novo primeiro). Placar por CICLO (com gale) e por sinal de entrada (sem gale), em R (entrada = 1)."""
    n = len(L)
    w = sum(1 for x in L if x.get('win'))
    sg = [x for x in L if not x.get('lvl')]
    sem = round(sum(x.get('pm', 0) if x.get('win') else -1.0 for x in sg), 3)
    por, cic = {}, []
    for x in L:
        por.setdefault(x.get('ciclo') or x['id'], []).append(x)
    for k, xs in por.items():
        xs = sorted(xs, key=lambda y: y.get('t', 0))
        u = xs[-1]
        if not (u.get('fim') or u.get('win')):
            continue
        st = u.get('st') or stakes(u.get('pm', 1), u.get('gm', GMAX))
        if u.get('win'):
            cic.append({'win': True, 'lvl': u.get('lvl', 0), 'r': round(u.get('pm', 0), 4)})
        else:
            cic.append({'win': False, 'lvl': u.get('lvl', 0), 'r': -round(sum(st[:u.get('lvl', 0) + 1]), 4)})
    cw = [0] * (GMAX + 1)
    for c in cic:
        if c['win'] and c['lvl'] <= GMAX:
            cw[c['lvl']] += 1
    nc, wc = len(cic), sum(cw)
    return {'n': n, 'w': w, 'l': n - w, 'acerto': round(w * 100.0 / n, 1) if n else None, 'R': round(sum(c['r'] for c in cic), 3),
            'ciclos': nc, 'cw': cw, 'cl': nc - wc, 'acerto_ciclo': round(wc * 100.0 / nc, 1) if nc else None,
            'sem_gale': {'n': len(sg), 'w': sum(1 for x in sg if x.get('win')), 'R': sem}, 'rec': SPQ.com_ciclos(L, GMAX)}   # SALA-PESQUISA-V1: com ciclos de recuperação simulados


def register_sala_touch(app):
    from flask import request, jsonify
    sala = Sala()
    if _motor_aqui('SALA_TOUCH_ONDE'):
        sala.garante()

    @app.route('/api/sala-touch/agora', methods=['GET'])
    def _stouch_agora():
        a = sala.kv.jget(P + 'agora', None)
        L = sala.kv.jget(P + 'dia:' + hoje(), []) or []
        out = a or {'v': VERSAO, 'fase': 'off', 'gm': GMAX}
        out['agora_srv'] = time.time()
        out['placar'] = placar(L)
        out['hist'] = L[:40]
        out['no_ar'] = bool(a)
        r = jsonify(out)
        r.headers['Cache-Control'] = 'no-store'
        return r

    @app.route('/api/sala-touch/lab', methods=['GET'])
    def _stouch_lab():
        try:
            dias = max(1, min(int(request.args.get('dias', 1)), 30))
        except Exception:
            dias = 1
        hj = datetime.now(BRT)
        tot, pm = {}, {}
        for i in range(dias):
            c = sala.kv.jget(P + 'lab:dia:' + (hj - timedelta(days=i)).strftime('%Y-%m-%d'), {}) or {}
            for k, v in c.items():
                if k == '_pm':
                    for a, b in (v or {}).items():
                        pm.setdefault(a, b)
                    continue
                x = tot.setdefault(k, [0, 0])
                x[0] += v[0]
                x[1] += v[1]
        rows = []
        nomes = dict(LAB_F)
        for k, (n, w) in tot.items():
            f, tp, ld, kk = k.split('|')
            p = pm.get(chave(tp, ld, kk)) or pm_estimado(w * 1.0 / n if n else 0.5)
            pre = 1.0 / (1 + p)
            ac = w * 1.0 / n if n else 0
            z = (ac - pre) / ((pre * (1 - pre) / n) ** 0.5) if n else 0
            rows.append({'f': f, 'nome': nomes.get(f, f), 'tp': tp, 'ld': ld, 'k': float(kk), 'op': nome_op(tp, ld, float(kk)), 'n': n, 'w': w, 'ac': round(ac * 100, 2), 'pre': round(pre * 100, 2),
                         'pm': round(p, 4), 'R': round(w * p - (n - w), 2), 'Rn': round((w * p - (n - w)) / n, 4) if n else 0, 'z': round(z, 2)})
        rows.sort(key=lambda r: -r['Rn'])
        r = jsonify({'ok': True, 'dias': dias, 'rows': rows})
        r.headers['Cache-Control'] = 'no-store'
        return r

    @app.route('/api/sala-touch/placar', methods=['GET'])
    def _stouch_placar():
        try:
            dias = max(1, min(int(request.args.get('dias', 7)), 30))
        except Exception:
            dias = 7
        hj = datetime.now(BRT)
        out = []
        for i in range(dias):
            d = (hj - timedelta(days=i)).strftime('%Y-%m-%d')
            out.append(dict(placar(sala.kv.jget(P + 'dia:' + d, []) or []), dia=d))
        return jsonify({'ok': True, 'dias': out, 'gm': GMAX, 'motor': EST})

    log('%s registrada (motor %s)' % (VERSAO, 'ligado' if _motor_aqui('SALA_TOUCH_ONDE') else 'fora'))
    return sala
