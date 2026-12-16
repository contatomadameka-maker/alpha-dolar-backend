# -*- coding: utf-8 -*-
"""SALA-ACU-LAB-V1 — Laboratório da Sala do Acumulador (só no admin).

A sala de verdade não muda. Em paralelo, o laboratório roda várias "salas virtuais" com os mesmos ticks reais:
mercado (Vol 10/25/50 (1s)) × crescimento (1% / 3%) × colher em (3 / 5 / 8 ticks) × filtro de calma (0,40 / 0,55 / 0,70 / livre).
Cada sala virtual segue as mesmas regras da sala real (sinal com mercado calmo, conta a partir do 1º tick depois do sinal,
gale até G2 no próximo momento calmo, espera 45 s entre ciclos e 8 s até o gale) e tem o seu placar por dia em R (R = entrada).
A distância da parede vem da cotação real do Accumulator (proposal) de cada mercado e crescimento; sem cotação, é estimada pelos ticks.
Nada é comprado: são só contas.

Rota (X-Admin-Token): GET /api/admin/sala-acu/lab?dias=N
Redis: sala_acu:lab:dia:AAAA-MM-DD  ·  líder sala_acu:lab:lider (só 1 processo roda)
Para desligar: env SALA_ACU_LAB=0
"""
import os, json, time, math, threading, uuid
from collections import deque
from datetime import datetime, timezone, timedelta

try:
    import sala_acumulador as SA
except Exception:   # noqa
    from backend import sala_acumulador as SA   # noqa

VERSAO = 'SALA-ACU-LAB-V1'
P = 'sala_acu:lab:'
BRT = timezone(timedelta(hours=-3))
MKS = [m for m in (os.environ.get('SALA_ACU_LAB_MKS') or '1HZ10V,1HZ25V,1HZ50V').split(',') if m.strip()]
GS = [0.01, 0.03]
NS = [3, 5, 8]
FS = [0.40, 0.55, 0.70, None]          # None = sem filtro de calma
GM = 2
ESPERA, ESPERA_GALE, K = 45, 8, 8
MARGEM = 0.97
EST = {'v': VERSAO, 'ws': None, 'ticks': {}, 'dist': {}, 'erro': '', 'lider': False, 'ini': None}


def log(*a):
    try:
        print('[SalaAcuLab]', *a, flush=True)
    except Exception:
        pass


def ganho(g, n):
    return math.pow(1 + g, n) - 1


def stakes(gn, gm=GM):
    s = []
    for k in range(gm + 1):
        s.append((sum(s) + gn) / gn if k else 1.0)
    return s


def chave(mk, g, n, f):
    return '%s|%g|%d|%s' % (mk, g, n, 'livre' if f is None else '%.2f' % f)


def dia(ep):
    return datetime.fromtimestamp(ep, BRT).strftime('%Y-%m-%d')


class Virtual(object):
    __slots__ = ('mk', 'g', 'n', 'f', 'k', 'gn', 'st', 'sinal', 'lvl', 'prox')

    def __init__(self, mk, g, n, f):
        self.mk, self.g, self.n, self.f = mk, g, n, f
        self.k = chave(mk, g, n, f)
        self.gn = ganho(g, n)
        self.st = stakes(self.gn)
        self.sinal, self.lvl, self.prox = None, 0, 0


class Lab(object):
    def __init__(self):
        self.kv = SA.KV()
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.V = {m: [Virtual(m, g, n, f) for g in GS for n in NS for f in FS] for m in MKS}
        self.px = {m: None for m in MKS}
        self.dl = {m: deque(maxlen=K) for m in MKS}
        self.hist = {m: deque(maxlen=400) for m in MKS}
        self.dist = {}       # (mk, g) -> (D, t)
        self.dia, self.S = None, {}
        self.lock = threading.Lock()
        self.ult_grava = 0

    # ---------- placar ----------
    def _conta(self, ep, k):
        d = dia(ep)
        if d != self.dia:
            self.grava(True)
            self.dia = d
            self.S = self.kv.jget(P + 'dia:' + d, {}) or {}
        return self.S.setdefault(k, [0, 0, 0, 0, 0.0, 0.0, 0])   # sinais, win, ciclos, perdidos, R c/ gale, R sem gale, entradas SG

    def grava(self, forca=False):
        if not self.dia or (not forca and time.time() - self.ult_grava < 30):
            return
        self.ult_grava = time.time()
        with self.lock:
            dados = {k: [v[0], v[1], v[2], v[3], round(v[4], 4), round(v[5], 4), v[6]] for k, v in self.S.items()}
        self.kv.jset(P + 'dia:' + self.dia, dados, ex=86400 * 40)

    # ---------- distância da parede ----------
    def D(self, mk, g):
        x = self.dist.get((mk, g))
        if x and time.time() - x[1] < 900:
            return x[0]
        h = self.hist[mk]
        if len(h) < 120:
            return None
        d = sorted(h)
        s = MARGEM / (1 + g)
        return d[min(len(d) - 1, int(len(d) * s))]

    # ---------- ticks ----------
    def tick(self, mk, q, ep):
        if mk not in self.V:
            return
        EST['ticks'][mk] = EST['ticks'].get(mk, 0) + 1
        p0 = self.px[mk]
        self.px[mk] = q
        if p0 is None:
            return
        d = abs(q - p0)
        self.hist[mk].append(d)
        dl = self.dl[mk]
        with self.lock:
            for v in self.V[mk]:
                s = v.sinal
                if s:
                    s[0] += 1
                    if s[0] == 1:
                        continue   # tick de entrada de quem comprou no sinal (a Deriv começa a contar dele)
                    nn = s[0] - 1
                    if d >= s[1]:
                        self.fecha(v, ep, False)
                    elif nn >= v.n + getattr(SA, 'EXTRA', 1):   # SALA-ACU-V3.2: igual a Deriv (N+1 ticks)
                        self.fecha(v, ep, True)
                    continue
                if ep < v.prox or len(dl) < K:
                    continue
                Dv = self.D(mk, v.g)
                if not Dv:
                    continue
                if v.f is not None and max(dl) >= v.f * Dv:
                    continue
                v.sinal = [0, Dv]
        dl.append(d)
        self.grava()

    def fecha(self, v, ep, win):
        x = self._conta(ep, v.k)
        lv = v.lvl
        x[0] += 1
        if win:
            x[1] += 1
        if lv == 0:
            x[6] += 1
            x[5] += v.gn if win else -1.0
        v.sinal = None
        if win:
            x[2] += 1
            x[4] += v.gn
            v.lvl, v.prox = 0, ep + ESPERA
        elif lv >= GM:
            x[2] += 1
            x[3] += 1
            x[4] -= sum(v.st[:lv + 1])
            v.lvl, v.prox = 0, ep + ESPERA
        else:
            v.lvl, v.prox = lv + 1, ep + ESPERA_GALE

    # ---------- conexão ----------
    def garante(self):
        threading.Thread(target=self.laco, name='sala-acu-lab', daemon=True).start()

    def laco(self):
        time.sleep(15)
        while True:
            try:
                if not self.kv.lider(P + 'lider', self.eu, 30):
                    EST['lider'] = False
                    time.sleep(10)
                    continue
                EST['lider'] = True
                self.roda()
            except Exception as e:
                EST['erro'] = str(e)[:200]
                log('caiu', e)
            EST['ws'] = None
            try:
                self.grava(True)
            except Exception:
                pass
            time.sleep(5)

    def roda(self):
        import websocket
        ws, ult = None, None
        for url in SA.WS_URLS:
            try:
                ws = websocket.create_connection(url, timeout=20, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaSalaAcuLab)'])
                EST['ws'] = url
                break
            except Exception as e:
                ult = e
        if ws is None:
            raise Exception('não conectou: %s' % ult)
        EST['ini'] = EST['ini'] or time.time()
        try:
            rid, mapa, keys = 2000, {}, ['underlying_symbol', 'symbol']
            for mk in MKS:
                for kk in keys:
                    rid += 1
                    o = {'ticks': mk, 'subscribe': 1, 'req_id': rid}
                    o[kk] = mk
                    if kk == 'symbol':
                        o.pop('symbol', None)
                    ws.send(json.dumps(o))
                    mapa[rid] = ('t', mk)
                    break
            ws.settimeout(5)
            ult_prop, ult_lid, ult_tick = 0, time.time(), time.time()
            while True:
                agora = time.time()
                if agora - ult_lid > 10:
                    if not self.kv.lider(P + 'lider', self.eu, 30):
                        return
                    ult_lid = agora
                if agora - ult_prop > 120:
                    ult_prop = agora
                    for mk in MKS:
                        for g in GS:
                            rid += 1
                            o = {'proposal': 1, 'contract_type': 'ACCU', 'amount': 1, 'basis': 'stake', 'currency': 'USD', 'growth_rate': g, 'req_id': rid}
                            o[keys[0]] = mk
                            mapa[rid] = ('p', mk, g)
                            ws.send(json.dumps(o))
                try:
                    m = json.loads(ws.recv())
                except Exception:
                    if time.time() - ult_tick > 40:
                        raise Exception('sem ticks há 40 s')
                    continue
                t = m.get('msg_type')
                if t == 'tick' and m.get('tick'):
                    tk = m['tick']
                    mk = tk.get('symbol') or tk.get('underlying_symbol') or (m.get('echo_req') or {}).get('ticks')
                    try:
                        self.tick(mk, float(tk.get('quote')), int(tk.get('epoch') or time.time()))
                        ult_tick = time.time()
                    except Exception:
                        pass
                elif t == 'proposal':
                    info = mapa.pop(m.get('req_id'), None)
                    if m.get('error'):
                        if 'underlying_symbol' in str(m['error']):
                            keys.reverse()
                        continue
                    if info and info[0] == 'p':
                        cd = (m.get('proposal') or {}).get('contract_details') or {}
                        try:
                            d = float(cd.get('barrier_spot_distance'))
                            if d > 0:
                                self.dist[(info[1], info[2])] = (d, time.time())
                                EST['dist']['%s|%g' % (info[1], info[2])] = d
                        except Exception:
                            pass
                    if m.get('subscription'):
                        try:
                            ws.send(json.dumps({'forget': m['subscription']['id']}))
                        except Exception:
                            pass
                elif m.get('error') and (m.get('msg_type') == 'ticks' or 'ticks' in (m.get('echo_req') or {})):
                    er = m.get('echo_req') or {}
                    mk = er.get('ticks')
                    if mk and 'underlying_symbol' in er:   # API antiga: tenta com o nome antigo do campo
                        ws.send(json.dumps({'ticks': mk, 'subscribe': 1}))
        finally:
            try:
                ws.close()
            except Exception:
                pass


def resumo(dados):
    rows = []
    for k, x in dados.items():
        try:
            mk, g, n, f = k.split('|')
            g, n = float(g), int(n)
        except Exception:
            continue
        sn, sw, cic, cl, R, Rs, sg = (list(x) + [0] * 7)[:7]
        gn = ganho(g, n)
        pre = 1.0 / (1 + gn)
        z = (sw - sn * pre) / math.sqrt(sn * pre * (1 - pre)) if sn else 0.0
        rows.append({'k': k, 'mk': mk, 'nome': SA.NOMES.get(mk, mk), 'g': g, 'n': n, 'f': f, 'sinais': sn, 'w': sw,
                     'acerto': round(sw * 100.0 / sn, 2) if sn else None, 'precisa': round(pre * 100, 2), 'z': round(z, 2),
                     'ciclos': cic, 'cl': cl, 'acerto_ciclo': round((cic - cl) * 100.0 / cic, 2) if cic else None,
                     'R': round(R, 3), 'R_sem': round(Rs, 3), 'sg': sg, 'R100': round(R * 100.0 / cic, 2) if cic else None,
                     'risco': round(sum(stakes(gn)), 2), 'ganho': round(gn * 100, 2),
                     'atual': (mk == SA.MK and abs(g - SA.G) < 1e-9 and n == SA.N and f == '%.2f' % SA.CALMA_F)})
    rows.sort(key=lambda r: (-(r['R'] or 0)))
    return rows


def register_sala_acu_lab(app):
    from flask import request, jsonify
    lab = Lab()
    if os.environ.get('SALA_ACU_LAB', '1') != '0' and SA._motor_aqui('SALA_ACU_ONDE'):
        lab.garante()

    @app.route('/api/admin/sala-acu/lab', methods=['GET'])
    def _sacu_lab():
        s = os.environ.get('ADMIN_SENHA', '')
        if not s or (request.headers.get('X-Admin-Token') or request.args.get('senha', '')) != s:
            return jsonify({'ok': False, 'erro': 'sem acesso'}), 401
        try:
            dias = max(1, min(int(request.args.get('dias', 1)), 30))
        except Exception:
            dias = 1
        try:
            lab.grava(True)
        except Exception:
            pass
        hj = datetime.now(BRT)
        tot = {}
        for i in range(dias):
            d = (hj - timedelta(days=i)).strftime('%Y-%m-%d')
            for k, x in (lab.kv.jget(P + 'dia:' + d, {}) or {}).items():
                t = tot.setdefault(k, [0, 0, 0, 0, 0.0, 0.0, 0])
                for j in range(7):
                    try:
                        t[j] += x[j]
                    except Exception:
                        pass
        r = jsonify({'ok': True, 'v': VERSAO, 'dias': dias, 'rows': resumo(tot), 'est': EST, 'testes': sum(len(v) for v in lab.V.values()),
                     'regras': {'mks': MKS, 'gs': GS, 'ns': NS, 'fs': ['livre' if f is None else f for f in FS], 'gm': GM, 'espera': ESPERA, 'espera_gale': ESPERA_GALE}})
        r.headers['Cache-Control'] = 'no-store'
        return r

    log('%s registrado (%s)' % (VERSAO, 'rodando aqui' if EST.get('lider') is not None and SA._motor_aqui('SALA_ACU_ONDE') else 'fora'))
    return lab
