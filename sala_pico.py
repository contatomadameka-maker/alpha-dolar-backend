# -*- coding: utf-8 -*-
"""SALA-PICO-V1 — Sala de Sinais do Pico (Maior / Menor tick, TICKHIGH / TICKLOW) com ticks reais.

O motor lê os ticks reais dos 10 índices de volatilidade. A cada 15 min (e depois de um ciclo perdido) ele testa, nos últimos
1.000 ticks de cada mercado, as opções (Maior ou Menor tick; padrão só T1 e T5, env SALA_PICO_TICKS) com o pagamento real da Deriv e escolhe a melhor
(maior resultado por entrada, com pelo menos 50 entradas simuladas). Os sinais saem nessa opção: entrada no tick atual,
resultado pelos 5 ticks seguintes (o tick escolhido tem que ser o maior / o menor dos 5).
Gale (padrão até o G2, env SALA_PICO_GALES): perdeu, o gale entra no tick seguinte na mesma opção, com entrada calculada para
recuperar o ciclo e ainda ganhar o mesmo que a entrada. Placar por ciclo (com gale) e por sinal de entrada (sem gale), em R.
Testar dezenas de combinações e escolher a melhor favorece o passado (viés de seleção): o placar ao vivo é o que vale.

O motor roda só onde SALAS_FORA não está ligado (serviço alpha-salas). O serviço principal só lê o Redis.
Rotas: GET /api/sala-pico/agora  ·  GET /api/sala-pico/placar?dias=N
"""
import os, json, time, threading, uuid, random
from datetime import datetime, timezone, timedelta

VERSAO = 'SALA-PICO-V1.3'   # V1.3: laboratório de filtros (sem dinheiro) · V1.2: assina um mercado de cada vez e guarda o erro · V1.1: acha o mercado do tick pela assinatura (a API nova pode mandar o tick sem o nome)
P = 'sala_pico:'
BRT = timezone(timedelta(hours=-3))
NOMES = {'1HZ10V': 'Volatility 10 (1s)', '1HZ25V': 'Volatility 25 (1s)', '1HZ50V': 'Volatility 50 (1s)', '1HZ75V': 'Volatility 75 (1s)',
         '1HZ100V': 'Volatility 100 (1s)', 'R_10': 'Volatility 10', 'R_25': 'Volatility 25', 'R_50': 'Volatility 50', 'R_75': 'Volatility 75', 'R_100': 'Volatility 100'}
MKS = [m for m in (os.environ.get('SALA_PICO_MKS', '') or ','.join(NOMES)).split(',') if m in NOMES] or list(NOMES)
GMAX = max(0, min(3, int(os.environ.get('SALA_PICO_GALES', '2'))))
ESPERA = int(os.environ.get('SALA_PICO_ESPERA', '20'))       # segundos entre um ciclo e o próximo
ESPERA_GALE = int(os.environ.get('SALA_PICO_ESPERA_GALE', '1'))
REVE = int(os.environ.get('SALA_PICO_REVE', '900'))          # segundos entre as escolhas de mercado/opção
JAN, NMIN = 1000, 50
TICKS = [t for t in (int(x) for x in (os.environ.get('SALA_PICO_TICKS', '1,5') or '1,5').split(',') if x.strip().isdigit()) if 1 <= t <= 5] or [1, 5]   # padrão: só as pontas (T1 e T5), que acertam mais
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
EST = {'ws': None, 'ticks': 0, 'brutos': 0, 'sem_mk': 0, 'amostra': None, 'ult_tick': 0, 'erro': '', 'pid': os.getpid(), 'lider': False, 'pm_fonte': 'estimado'}


def log(*a):
    try:
        print('[SalaPico]', *a, flush=True)
    except Exception:
        pass


def _prob():
    """chance de cada posição (T1..T5) ser o maior dos 5 num passeio aleatório (para o pagamento estimado)"""
    r, c = random.Random(7), [0] * 5
    for _ in range(40000):
        p, mx, im = 0.0, -1e9, 0
        for j in range(5):
            p += r.gauss(0, 1)
            if p > mx:
                mx, im = p, j
        c[im] += 1
    return [x / 40000.0 for x in c]


PROB = _prob()


def pm_padrao(t):
    return max(0.2, 0.95 / PROB[t - 1] - 1)


# ---------- LABORATÓRIO (V1.3): filtros testados sem dinheiro nos ticks reais dos 10 mercados ----------
LAB_F = [('base', 'Sem filtro (controle)'), ('sobe2', 'Depois de 2 ticks subindo'), ('sobe3', 'Depois de 3 ticks subindo'),
         ('desce2', 'Depois de 2 ticks descendo'), ('desce3', 'Depois de 3 ticks descendo'), ('grande', 'Depois de um tick grande (2× a média)'),
         ('calmo', 'Mercado calmo (últimos 10 ticks pequenos)'), ('agitado', 'Mercado agitado (últimos 10 ticks grandes)'), ('repete', 'Pico repetido nas 2 últimas rodadas')]
LAB_O = [('max', 1), ('max', 5), ('min', 1), ('min', 5)]


def ext(w, lado):
    ix = 0
    for i in range(1, len(w)):
        if (w[i] > w[ix]) if lado == 'max' else (w[i] < w[ix]):
            ix = i
    return ix


def stakes(pm, gm=None):
    """entradas de cada nível para entrada 1: cada WIN no nível k recupera o que foi gasto antes e ainda ganha pm"""
    gm = GMAX if gm is None else gm
    s = []
    for k in range(gm + 1):
        s.append(round((sum(s) + pm) / pm, 4) if k else 1.0)
    return s


def simula(px, lado, t, pm):
    w = l = 0
    i = 0
    while i + 5 < len(px):
        if ext(px[i + 1:i + 6], lado) + 1 == t:
            w += 1
        else:
            l += 1
        i += 6
    n = w + l
    return {'n': n, 'w': w, 'l': l, 'R': round(w * pm - l, 2), 'ac': round(w * 100.0 / n, 1) if n else 0, 'pre': round(100.0 / (1 + pm), 1)}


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
        self.pm = {}                 # (lado, t) -> lucro por $1 (proposal real)
        self.pm_t = 0
        self.esc = None              # opção escolhida
        self.esc_t = 0
        self.rank = []
        self.sinal = None
        self.ult = None
        self.prox = time.time() + 20
        self.lvl = 0
        self.ciclo = uuid.uuid4().hex[:8]
        self.th = None
        self.ws = None
        self.n_pub = 0
        self.lab_ab = {}       # (filtro, lado, t, mk) -> ticks depois da entrada virtual
        self.lab_cnt = None
        self.lab_dia = None
        self.lab_t = 0

    def pmv(self, lado, t):
        return self.pm.get('%s%d' % (lado, t)) or pm_padrao(t)

    # ---------- laboratório ----------
    def lab(self, mk, L):
        dia = hoje()
        if self.lab_dia != dia:
            if self.lab_cnt is not None and self.lab_dia:
                self.kv.jset(P + 'lab:dia:' + self.lab_dia, self.lab_cnt, ex=86400 * 45)
            self.lab_dia = dia
            self.lab_cnt = self.kv.jget(P + 'lab:dia:' + dia, {}) or {}
        q = L[-1]
        for k in [k for k in self.lab_ab if k[3] == mk]:
            tk = self.lab_ab[k]
            tk.append(q)
            if len(tk) >= 5:
                f, lado, t = k[0], k[1], k[2]
                c = self.lab_cnt.setdefault('%s|%s|%d' % (f, lado, t), [0, 0])
                c[0] += 1
                if ext(tk[:5], lado) + 1 == t:
                    c[1] += 1
                del self.lab_ab[k]
        n = len(L)
        if n < 110:
            return
        d = [abs(L[i] - L[i - 1]) for i in range(n - 100, n)]
        m100 = sum(d) / 100.0 or 1e-12
        m30 = sum(d[-30:-1]) / 29.0 or 1e-12
        m10 = sum(d[-10:]) / 10.0
        up = [L[-i] > L[-i - 1] for i in (1, 2, 3)]
        dn = [L[-i] < L[-i - 1] for i in (1, 2, 3)]
        g = {'base': True, 'sobe2': up[0] and up[1], 'sobe3': all(up), 'desce2': dn[0] and dn[1], 'desce3': all(dn),
             'grande': d[-1] >= 2 * m30, 'calmo': m10 < 0.7 * m100, 'agitado': m10 > 1.3 * m100}
        for f, _ in LAB_F:
            for lado, t in LAB_O:
                k = (f, lado, t, mk)
                if k in self.lab_ab:
                    continue
                ok = g.get(f)
                if f == 'repete':
                    ok = ext(L[-5:], lado) == t - 1 and ext(L[-10:-5], lado) == t - 1
                if ok:
                    self.lab_ab[k] = []
        if time.time() - self.lab_t > 30:
            self.lab_t = time.time()
            self.lab_cnt['_pm'] = {'%s%d' % (lado, t): round(self.pmv(lado, t), 4) for lado, t in LAB_O}
            self.kv.jset(P + 'lab:dia:' + dia, self.lab_cnt, ex=86400 * 45)

    # ---------- escolha do mercado e da opção ----------
    def escolhe(self, motivo):
        rk = []
        for mk in MKS:
            px = self.px[mk][-JAN:]
            if len(px) < 300:
                continue
            for lado in ('max', 'min'):
                for t in TICKS:
                    r = simula(px, lado, t, self.pmv(lado, t))
                    if r['n'] >= NMIN:
                        rk.append(dict(r, mk=mk, lado=lado, t=t, s=r['R'] / r['n']))
        rk.sort(key=lambda x: -x['s'])
        self.esc_t = time.time()
        if not rk:
            log('escolha: poucos ticks ainda')
            return
        self.rank = [{k: x[k] for k in ('mk', 'lado', 't', 'n', 'w', 'ac', 'pre', 'R')} for x in rk[:8]]
        b = rk[0]
        novo = {'mk': b['mk'], 'nome': NOMES.get(b['mk'], b['mk']), 'lado': b['lado'], 't': b['t'], 'pm': round(self.pmv(b['lado'], b['t']), 4),
                'ac': b['ac'], 'pre': b['pre'], 'n': b['n'], 'R': b['R'], 'motivo': motivo, 'quando': time.time()}
        if not self.esc or (self.esc['mk'], self.esc['lado'], self.esc['t']) != (novo['mk'], novo['lado'], novo['t']):
            log('escolha', motivo, novo['mk'], novo['lado'], novo['t'], novo['ac'], '% precisa', novo['pre'])
        self.esc = novo

    # ---------- ticks ----------
    def on_tick(self, mk, q, ep):
        L = self.px.get(mk)
        if L is None:
            return
        L.append(q)
        if len(L) > 1500:
            del L[:300]
        EST['ticks'] += 1
        EST['ult_tick'] = ep
        try:
            self.lab(mk, L)
        except Exception as e:
            EST['lab_erro'] = str(e)[:120]
        s = self.sinal
        if s and mk == s['mk']:
            s['tk'].append(q)
            if len(s['tk']) >= 5:
                self.fecha(ext(s['tk'][:5], s['lado']) + 1 == s['t_'])
            else:
                self.publica()
            return
        agora = time.time()
        if not self.sinal and self.lvl == 0 and (not self.esc or agora - self.esc_t > REVE):
            self.escolhe('a cada %d min' % (REVE // 60) if self.esc else 'início')
        e = self.esc
        if not self.sinal and e and mk == e['mk'] and agora >= self.prox:
            pm = self.pmv(e['lado'], e['t'])
            self.sinal = {'id': uuid.uuid4().hex[:10], 't': agora, 'ep': ep, 'mk': e['mk'], 'nome': e['nome'], 'lado': e['lado'], 't_': e['t'], 'pm': round(pm, 4),
                          'p0': q, 'tk': [], 'lvl': self.lvl, 'ciclo': self.ciclo}
            self.publica()
            return
        if e and mk == e['mk']:
            self.n_pub += 1
            if self.n_pub % 2 == 0:
                self.publica()

    def fecha(self, win):
        s = self.sinal
        self.sinal = None
        st = stakes(s['pm'])
        res = {'id': s['id'], 't': s['t'], 'mk': s['mk'], 'lado': s['lado'], 'tick': s['t_'], 'pm': s['pm'], 'win': win, 'lvl': s['lvl'], 'ciclo': s['ciclo'], 'gm': GMAX, 'st': st,
               'tk': [round(x, 5) for x in s['tk'][:5]], 'p0': s['p0']}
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
        log('resultado', 'WIN' if win else 'LOSS', 'G%d' % s['lvl'])
        if perdeu:
            self.escolhe('depois do ciclo perdido')
        self.publica()

    def publica(self):
        e = self.esc
        pm = self.pmv(e['lado'], e['t']) if e else None
        sn = None
        if self.sinal:
            sn = {k: self.sinal[k] for k in ('id', 't', 'mk', 'nome', 'lado', 'pm', 'p0', 'lvl', 'ciclo')}
            sn['tick'] = self.sinal['t_']
            sn['n'] = len(self.sinal['tk'])
            sn['tk'] = [round(x, 5) for x in self.sinal['tk']]
        out = {'v': VERSAO, 't': time.time(), 'gm': GMAX, 'esc': e, 'rank': self.rank, 'stakes': stakes(pm) if pm else None, 'lvl': self.lvl, 'ciclo': self.ciclo,
               'fase': 'entrada' if self.sinal else 'espera', 'sinal': sn, 'ult': self.ult, 'prox': self.prox, 'ticks': EST['ticks'], 'pm_fonte': EST['pm_fonte'],
               'reve_em': (self.esc_t + REVE) if self.esc_t else None}
        if e and self.px.get(e['mk']):
            out['px'] = [round(x, 5) for x in self.px[e['mk']][-40:]]
        self.kv.jset(P + 'agora', out, ex=30)

    # ---------- conexão ----------
    def garante(self):
        if self.th is not None and self.th.is_alive():
            return
        self.th = threading.Thread(target=self.laco, name='sala-pico', daemon=True)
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

    def roda(self):   # V1.2: assina um mercado de cada vez, esperando a resposta (igual à Sala do Acumulador), e guarda o erro da Deriv
        import websocket
        ws, ult = None, None
        for url in WS_URLS:
            try:
                ws = websocket.create_connection(url, timeout=20, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaSalaPico)'])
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
            for mk in MKS:
                if len(self.px[mk]) >= JAN:
                    continue
                for k in (key[0], None):
                    o = {'ticks_history': mk, 'end': 'latest', 'count': JAN, 'style': 'ticks'}
                    if k:
                        o[k] = mk
                    m = self.pede(ws, o, subs, 10)
                    pr = ((m or {}).get('history') or {}).get('prices') or []
                    if pr:
                        self.px[mk] = [float(x) for x in pr] + self.px[mk]
                        break
                time.sleep(0.25)
            log('assinaturas', EST['subs'])
            ws.settimeout(5)
            ult_lid, ult_pm = time.time(), 0
            while True:
                agora = time.time()
                if agora - ult_lid > 5:
                    if not self.kv.lider(P + 'lider', self.eu, 20):
                        return
                    ult_lid = agora
                if agora - ult_pm > 600 and not self.sinal:
                    ult_pm = agora
                    mk = (self.esc or {}).get('mk') or MKS[0]
                    for lado in ('max', 'min'):
                        for t in range(1, 6):
                            o = {'proposal': 1, 'contract_type': 'TICKHIGH' if lado == 'max' else 'TICKLOW', 'amount': 10, 'basis': 'stake', 'currency': 'USD',
                                 'duration': 5, 'duration_unit': 't', 'selected_tick': t, key[0]: mk}
                            m = self.pede(ws, o, subs, 6)
                            if m and m.get('proposal'):
                                try:
                                    a, b = float(m['proposal']['ask_price']), float(m['proposal']['payout'])
                                    if a > 0:
                                        self.pm['%s%d' % (lado, t)] = round(b / a - 1, 4)
                                        EST['pm_fonte'] = 'deriv'
                                except Exception:
                                    pass
                                if m.get('subscription'):
                                    try:
                                        ws.send(json.dumps({'forget': m['subscription']['id']}))
                                    except Exception:
                                        pass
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
            'sem_gale': {'n': len(sg), 'w': sum(1 for x in sg if x.get('win')), 'R': sem}}


def _motor_aqui(var):   # SALAS-TESTE-PRINCIPAL-V1: onde o motor roda (padrao: servidor principal)
    onde = (os.environ.get(var) or 'principal').strip().lower()
    fora = bool(os.environ.get('SALAS_FORA'))   # SALAS_FORA=1 = servidor principal
    return fora if onde == 'principal' else not fora

def register_sala_pico(app):
    from flask import request, jsonify
    sala = Sala()
    if _motor_aqui('SALA_PICO_ONDE'):
        sala.garante()

    @app.route('/api/sala-pico/agora', methods=['GET'])
    def _spico_agora():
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

    @app.route('/api/sala-pico/lab', methods=['GET'])
    def _spico_lab():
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
            f, lado, t = k.split('|')
            p = pm.get(lado + t) or pm_padrao(int(t))
            pre = 1.0 / (1 + p)
            ac = w * 1.0 / n if n else 0
            z = (ac - pre) / ((pre * (1 - pre) / n) ** 0.5) if n else 0
            rows.append({'f': f, 'nome': nomes.get(f, f), 'lado': lado, 't': int(t), 'n': n, 'w': w, 'ac': round(ac * 100, 2), 'pre': round(pre * 100, 2),
                         'pm': round(p, 4), 'R': round(w * p - (n - w), 2), 'Rn': round((w * p - (n - w)) / n, 4) if n else 0, 'z': round(z, 2)})
        rows.sort(key=lambda r: -r['Rn'])
        r = jsonify({'ok': True, 'dias': dias, 'rows': rows})
        r.headers['Cache-Control'] = 'no-store'
        return r

    @app.route('/api/sala-pico/placar', methods=['GET'])
    def _spico_placar():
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

    log('%s registrada (motor %s)' % (VERSAO, 'ligado' if _motor_aqui('SALA_PICO_ONDE') else 'fora'))
    return sala
