# -*- coding: utf-8 -*-
"""SALA-ACU-V2 — Sala de Sinais do Acumulador (Accumulator) com ticks reais.

Um mercado só (padrão 1HZ25V), crescimento e alvo fixos (padrão 3% e 5 ticks).
O motor lê os ticks reais da Deriv e só dá sinal quando o mercado fica calmo (os últimos 8 ticks andaram menos de
55% da distância da parede). Depois conta os ticks: se algum tick andar a distância da parede ou mais, o sinal
"tocou a parede" (LOSS, perde a entrada). Se passar os N ticks, WIN (+((1+g)^N - 1) da entrada).
A distância da parede vem da cotação real do Accumulator (proposal). Se a Deriv não responder, usa uma estimativa
pelos próprios ticks e marca "corredor estimado".
O placar é em dinheiro (R = valor da entrada), porque no Accumulator muitos WIN pequenos podem perder para um LOSS.

O motor roda só onde SALAS_FORA não está ligado (serviço alpha-salas). O serviço principal só lê o Redis.
V2: ciclos com gale (padrão até o G2, env SALA_ACU_GALES): depois de um LOSS a sala manda o G1 no próximo momento calmo, com
entrada maior (calculada para recuperar e ainda ganhar o valor da entrada). Placar por ciclo (com gale) e por sinal de entrada (sem gale).
Rotas: GET /api/sala-acu/agora  ·  GET /api/sala-acu/placar?dias=N
"""
import os, json, time, math, threading, uuid
from datetime import datetime, timezone, timedelta

VERSAO = 'SALA-ACU-V3'   # V3: conta a partir do tick em que a compra no sinal comeca (ALINHA) + avisa o robo na nuvem no tick do sinal
OUVINTES = []   # SALA-ACU-V3: funcoes chamadas no tick do sinal (robo na nuvem compra na hora)
OUVINTES_RES = []   # SALA-ACU-V3.1: funcoes chamadas com o resultado de cada sinal
ULT = []   # SALA-ACU-V3.1: ultimos ticks (epoch, cotacao) para conferir o tick de entrada do robo
ALINHA = os.environ.get('SALA_ACU_ALINHA', '1') != '0'
EXTRA = int(os.environ.get('SALA_ACU_EXTRA', '1'))   # SALA-ACU-V3.2: na Deriv o 1o tick depois da entrada nao cresce; colher N crescimentos = N+1 ticks (igual ao robo)
_VERSAO_V2 = 'SALA-ACU-V2'   # V2: gale 1 e 2 (ciclos), placar por ciclo com e sem gale
P = 'sala_acu:'
BRT = timezone(timedelta(hours=-3))
MK = os.environ.get('SALA_ACU_MK', '1HZ25V')
G = float(os.environ.get('SALA_ACU_G', '0.03'))
N = int(os.environ.get('SALA_ACU_N', '5'))
CALMA_K, CALMA_F = 8, 0.55
ESPERA = int(os.environ.get('SALA_ACU_ESPERA', '45'))   # segundos entre um ciclo e o próximo
ESPERA_GALE = int(os.environ.get('SALA_ACU_ESPERA_GALE', '8'))   # segundos até o gale (o gale também espera o mercado calmo)
GMAX = max(0, min(3, int(os.environ.get('SALA_ACU_GALES', '2'))))
MARGEM = 0.97
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
NOMES = {'1HZ10V': 'Volatility 10 (1s)', '1HZ25V': 'Volatility 25 (1s)', '1HZ50V': 'Volatility 50 (1s)', '1HZ75V': 'Volatility 75 (1s)',
         '1HZ100V': 'Volatility 100 (1s)', 'R_10': 'Volatility 10', 'R_25': 'Volatility 25', 'R_50': 'Volatility 50', 'R_75': 'Volatility 75', 'R_100': 'Volatility 100'}
EST = {'ws': None, 'ticks': 0, 'ult_tick': 0, 'erro': '', 'dist_fonte': None, 'pid': os.getpid(), 'lider': False}


def log(*a):
    try:
        print('[SalaAcu]', *a, flush=True)
    except Exception:
        pass


def ganho():
    return math.pow(1 + G, N) - 1


def precisa():
    return 1.0 / (1 + ganho())


def stakes(gm=None):
    """entradas de cada nível para uma entrada de 1: cada WIN no nível k recupera o que foi gasto antes e ainda ganha o mesmo que a entrada"""
    gm = GMAX if gm is None else gm
    g, s = ganho(), []
    for k in range(gm + 1):
        s.append(round((sum(s) + g) / g, 4) if k else 1.0)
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


_PAUSA = {'t': 0, 'v': False}


def pausada(kv):   # ADMIN-ACU-V1: sala pausada pelo admin (so segura o comeco de um ciclo novo; gale em andamento continua)
    if time.time() - _PAUSA['t'] > 5:
        _PAUSA['t'] = time.time()
        _PAUSA['v'] = kv.get(P + 'pausa') == '1'
    return _PAUSA['v']


class Sala(object):
    def __init__(self):
        self.kv = KV()
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.px = []
        self.dist = None          # distância da parede (preço)
        self.dist_t = 0
        self.sinal = None
        self.ult = None
        self.prox = time.time() + 20
        self.lvl = 0
        self.ciclo = uuid.uuid4().hex[:8]
        self.th = None
        self.ws = None

    # ---------- regras ----------
    def dist_estimada(self):
        if len(self.px) < 120:
            return None
        d = sorted(abs(self.px[i] - self.px[i - 1]) for i in range(len(self.px) - 200 if len(self.px) > 200 else 1, len(self.px)))
        s = MARGEM / (1 + G)
        return d[min(len(d) - 1, int(len(d) * s))]

    def D(self):
        if self.dist and time.time() - self.dist_t < 600:
            return self.dist, 'deriv'
        e = self.dist_estimada()
        return e, ('estimado' if e else None)

    def calmo(self, D):
        if len(self.px) <= CALMA_K or not D:
            return False
        for i in range(len(self.px) - CALMA_K, len(self.px)):
            if abs(self.px[i] - self.px[i - 1]) >= CALMA_F * D:
                return False
        return True

    def on_tick(self, q, ep):
        self.px.append(q)
        ULT.append((ep, q))   # SALA-ACU-V3.1
        if len(ULT) > 900:
            del ULT[:300]
        if len(self.px) > 400:
            del self.px[:100]
        EST['ticks'] += 1
        EST['ult_tick'] = ep
        agora = time.time()
        s = self.sinal
        if s:
            s['n'] += 1
            if ALINHA and s['n'] == 1:   # SALA-ACU-V3: este e o tick de entrada de quem comprou no sinal (a Deriv comeca a contar dele)
                s['pe'] = q
                self.publica()
                return
            nn = s['n'] - (1 if ALINHA else 0)
            d = abs(self.px[-1] - self.px[-2])
            if d >= s['D']:
                self.fecha(False, nn)
            elif nn >= s['N'] + EXTRA:   # SALA-ACU-V3.2
                self.fecha(True, nn)
            else:
                self.publica()
            return
        D, fonte = self.D()
        EST['dist_fonte'] = fonte
        if agora >= self.prox and not (self.lvl == 0 and pausada(self.kv)) and self.calmo(D):
            self.sinal = {'id': uuid.uuid4().hex[:10], 't': agora, 'ep': ep, 'mk': MK, 'g': G, 'N': N, 'D': D, 'fonte': fonte, 'p0': q, 'n': 0, 'lvl': self.lvl, 'ciclo': self.ciclo}
            log('sinal', self.sinal['id'], MK, 'D=%.5f' % D, fonte)
            if ALINHA:
                self.sinal['al'] = 1
            for f in list(OUVINTES):   # SALA-ACU-V3: robo na nuvem compra agora, no tick do sinal
                try:
                    f(dict(self.sinal))
                except Exception as e:
                    log('ouvinte', e)
        if EST['ticks'] % 2 == 0 or self.sinal:
            self.publica()

    def fecha(self, win, n):
        s = self.sinal
        self.sinal = None
        r = round(ganho(), 4) if win else -1.0
        res = {'id': s['id'], 't': s['t'], 'mk': s['mk'], 'g': s['g'], 'N': s['N'], 'n': n, 'win': win, 'r': r, 'fonte': s['fonte'], 'lvl': s.get('lvl', 0), 'ciclo': s.get('ciclo'), 'gm': GMAX}
        if win or s.get('lvl', 0) >= GMAX:
            res['fim'] = 1   # o ciclo acabou neste sinal
            self.lvl, self.ciclo = 0, uuid.uuid4().hex[:8]
            self.prox = time.time() + ESPERA
        else:
            self.lvl = s.get('lvl', 0) + 1
            self.prox = time.time() + ESPERA_GALE
        self.ult = dict(res, tf=time.time())
        k = P + 'dia:' + datetime.fromtimestamp(s['t'], BRT).strftime('%Y-%m-%d')
        L = self.kv.jget(k, []) or []
        L.insert(0, res)
        self.kv.jset(k, L[:3000], ex=86400 * 45)
        log('resultado', 'WIN' if win else 'LOSS', n, 'ticks')
        for f in list(OUVINTES_RES):   # SALA-ACU-V3.1
            try:
                f(dict(res))
            except Exception as e:
                log('ouvinte res', e)
        self.publica()

    def publica(self):
        D, fonte = self.D()
        out = {'v': VERSAO, 't': time.time(), 'mk': MK, 'nome': NOMES.get(MK, MK), 'g': G, 'N': N, 'ganho': round(ganho(), 4), 'precisa': round(precisa(), 4), 'gm': GMAX, 'stakes': stakes(), 'lvl': self.lvl, 'ciclo': self.ciclo,
               'fase': 'entrada' if self.sinal else 'espera', 'sinal': self.sinal, 'ult': self.ult, 'prox': self.prox,
               'calmo': bool(not self.sinal and self.calmo(D)), 'pausada': pausada(self.kv), 'fonte': fonte, 'ticks': EST['ticks']}
        if self.px and D:
            out['dist_pct'] = round(D / self.px[-1] * 100, 4)
        self.kv.jset(P + 'agora', out, ex=30)

    # ---------- conexão ----------
    def garante(self):
        if self.th is not None and self.th.is_alive():
            return
        self.th = threading.Thread(target=self.laco, name='sala-acu', daemon=True)
        self.th.start()

    def laco(self):
        time.sleep(8)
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
            time.sleep(3)

    def roda(self):
        import websocket
        ws, ult = None, None
        for url in WS_URLS:
            try:
                ws = websocket.create_connection(url, timeout=20, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaSalaAcu)'])
                EST['ws'] = url
                break
            except Exception as e:
                ult = e
        if ws is None:
            raise Exception('não conectou: %s' % ult)
        self.ws = ws
        try:
            for i, o in enumerate(({'ticks': MK, 'subscribe': 1, 'underlying_symbol': MK}, {'ticks': MK, 'subscribe': 1})):
                o['req_id'] = 900 + i
                ws.send(json.dumps(o))
                ok = None
                fim = time.time() + 10
                while time.time() < fim:
                    m = json.loads(ws.recv())
                    if m.get('msg_type') == 'tick' and m.get('tick'):
                        self.tick_msg(m['tick'])
                        ok = True
                        break
                    if m.get('req_id') == 900 + i and m.get('error'):
                        ok = False
                        break
                if ok:
                    break
            else:
                raise Exception('ticks recusados')
            ws.settimeout(5)
            ult_prop, ult_lid, rid, keys = 0, time.time(), 1000, ['underlying_symbol', 'symbol']
            while True:
                agora = time.time()
                if agora - ult_lid > 5:
                    if not self.kv.lider(P + 'lider', self.eu, 20):
                        return
                    ult_lid = agora
                if agora - ult_prop > 60 and not self.sinal:
                    ult_prop = agora
                    rid += 1
                    o = {'proposal': 1, 'contract_type': 'ACCU', 'amount': 1, 'basis': 'stake', 'currency': 'USD', 'growth_rate': G, 'req_id': rid}
                    o[keys[0]] = MK
                    ws.send(json.dumps(o))
                try:
                    m = json.loads(ws.recv())
                except Exception:
                    if time.time() - (EST['ult_tick'] or 0) > 30:
                        raise Exception('sem ticks há 30 s')
                    continue
                if m.get('msg_type') == 'tick' and m.get('tick'):
                    self.tick_msg(m['tick'])
                elif m.get('msg_type') == 'proposal':
                    if m.get('error'):
                        keys.reverse()
                    else:
                        cd = (m.get('proposal') or {}).get('contract_details') or {}
                        try:
                            d = float(cd.get('barrier_spot_distance'))
                            if d > 0:
                                self.dist, self.dist_t = d, time.time()
                        except Exception:
                            pass
                    if m.get('subscription'):
                        try:
                            ws.send(json.dumps({'forget': m['subscription']['id']}))
                        except Exception:
                            pass
        finally:
            try:
                ws.close()
            except Exception:
                pass

    def tick_msg(self, t):
        try:
            q = float(t.get('quote'))
            ep = int(t.get('epoch') or time.time())
        except Exception:
            return
        self.on_tick(q, ep)


def placar(L):
    """L = sinais (mais novo primeiro). Placar por CICLO (com gale) e por sinal de entrada (sem gale)."""
    n = sum(1 for x in L)
    w = sum(1 for x in L if x.get('win'))
    g = ganho()
    sg = [x for x in L if not x.get('lvl')]
    sem = round(sum(g if x.get('win') else -1.0 for x in sg), 3)
    cic, por = [], {}
    for x in L:
        if x.get('ciclo') is None:
            por[x['id']] = [x]
        else:
            por.setdefault(x['ciclo'], []).append(x)
    for k, xs in por.items():
        xs = sorted(xs, key=lambda y: y.get('t', 0))
        u = xs[-1]
        if not (u.get('fim') or u.get('win') or u.get('ciclo') is None):
            continue   # ciclo ainda em andamento
        st = stakes(u.get('gm', GMAX))
        if u.get('win'):
            cic.append({'win': True, 'lvl': u.get('lvl', 0), 'r': round(g, 4), 't': xs[0].get('t')})
        else:
            cic.append({'win': False, 'lvl': u.get('lvl', 0), 'r': -round(sum(st[:u.get('lvl', 0) + 1]), 4), 't': xs[0].get('t')})
    cw = [0] * (GMAX + 1)
    for c in cic:
        if c['win'] and c['lvl'] <= GMAX:
            cw[c['lvl']] += 1
    nc = len(cic)
    wc = sum(cw)
    return {'n': n, 'w': w, 'l': n - w, 'acerto': round(w * 100.0 / n, 1) if n else None, 'R': round(sum(c['r'] for c in cic), 3),
            'ciclos': nc, 'cw': cw, 'cl': nc - wc, 'acerto_ciclo': round(wc * 100.0 / nc, 1) if nc else None,
            'sem_gale': {'n': len(sg), 'w': sum(1 for x in sg if x.get('win')), 'R': sem}}


def _motor_aqui(var):   # SALAS-TESTE-PRINCIPAL-V1: onde o motor roda (padrao: servidor principal)
    onde = (os.environ.get(var) or 'principal').strip().lower()
    fora = bool(os.environ.get('SALAS_FORA'))   # SALAS_FORA=1 = servidor principal
    return fora if onde == 'principal' else not fora

def register_sala_acumulador(app):
    from flask import request, jsonify
    sala = Sala()
    if _motor_aqui('SALA_ACU_ONDE'):
        sala.garante()

    @app.route('/api/sala-acu/agora', methods=['GET'])
    def _sacu_agora():
        a = sala.kv.jget(P + 'agora', None)
        L = sala.kv.jget(P + 'dia:' + hoje(), []) or []
        out = a or {'v': VERSAO, 'fase': 'off', 'mk': MK, 'nome': NOMES.get(MK, MK), 'g': G, 'N': N, 'ganho': round(ganho(), 4), 'precisa': round(precisa(), 4), 'gm': GMAX, 'stakes': stakes()}
        out['agora_srv'] = time.time()
        out['placar'] = placar(L)
        out['hist'] = L[:40]
        out['n_hoje'] = len(L)   # SALA-ACU-DIA-V1
        out['no_ar'] = bool(a)
        r = jsonify(out)
        r.headers['Cache-Control'] = 'no-store'
        return r

    @app.route('/api/sala-acu/placar', methods=['GET'])
    def _sacu_placar():
        try:
            dias = max(1, min(int(request.args.get('dias', 7)), 30))
        except Exception:
            dias = 7
        hj = datetime.now(BRT)
        out = []
        for i in range(dias):
            d = (hj - timedelta(days=i)).strftime('%Y-%m-%d')
            out.append(dict(placar(sala.kv.jget(P + 'dia:' + d, []) or []), dia=d))
        return jsonify({'ok': True, 'dias': out, 'ganho': round(ganho(), 4), 'precisa': round(precisa(), 4), 'gm': GMAX, 'stakes': stakes(), 'motor': EST})

    @app.route('/api/sala-acu/dia', methods=['GET'])
    def _sacu_dia():   # SALA-ACU-DIA-V1: todos os sinais de um dia (para a lista com rolagem e os horários dos LOSS)
        d = str(request.args.get('dia') or hoje())[:10]
        if not __import__('re').match(r'^\d{4}-\d{2}-\d{2}$', d):
            d = hoje()
        L = sala.kv.jget(P + 'dia:' + d, []) or []
        g = ganho()
        st = stakes()
        S = [{'t': int(x.get('t') or 0), 'lvl': int(x.get('lvl') or 0), 'win': bool(x.get('win')), 'n': x.get('n'), 'fim': 1 if x.get('fim') else 0,
              'r': round(g * (st[min(int(x.get('lvl') or 0), len(st) - 1)]) if x.get('win') else -st[min(int(x.get('lvl') or 0), len(st) - 1)], 3)} for x in L]
        horas = {}
        for x in S:
            h = datetime.fromtimestamp(x['t'], BRT).hour
            y = horas.setdefault(h, {'h': h, 'n': 0, 'l': 0, 'cl': 0})
            y['n'] += 1
            if not x['win']:
                y['l'] += 1
                if x['fim']:
                    y['cl'] += 1
        r = jsonify({'ok': True, 'dia': d, 'n': len(S), 'sinais': S, 'placar': placar(L), 'horas': sorted(horas.values(), key=lambda y: y['h']), 'stakes': st, 'ganho': round(g, 4)})
        r.headers['Cache-Control'] = 'no-store'
        return r

    log('%s registrada (motor %s)' % (VERSAO, 'ligado' if _motor_aqui('SALA_ACU_ONDE') else 'fora'))
    return sala
