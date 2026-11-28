# -*- coding: utf-8 -*-
"""SALA-PRECISAO-V1 — Sala de Sinais "Precisão" (separada da sala de Par/Ímpar).

Fila 1 (esta versão): OVER 2 / UNDER 7 nos índices R_10, R_25, R_50, R_75, R_100.
- Lê os ticks públicos da Deriv (um único processo trabalha: trava no Redis).
- ATENÇÃO: (confirma − 1) dígitos "contra" seguidos num mercado (0–2 para o OVER 2, 7–9 para o UNDER 7).
- CONFIRMADA: o próximo também é contra → o sinal é OVER 2 (ou UNDER 7) no tick seguinte.
  Se o tick quebrar a sequência antes de confirmar, o sinal é ABORTADO (só conta no admin).
- SG = primeiro tick depois da confirmação; G1, G2 = ticks seguintes (até gmax, padrão 2).
- Pausa entre sinais (padrão 300 s). Registro por dia no Redis (31 dias), como a sala de Par/Ímpar.
- Sem Telegram nesta versão (vem depois, em tópicos).

Rotas: GET /api/admin/sala-precisao/status · POST ligar|desligar|config · GET historico (?dias= ou ?dia=) · GET analise (?dias=)
       GET /api/sala-precisao/agora (público: o sinal da vez, para o robô e a página)
Admin: cabeçalho X-Admin-Token (ou ?senha=) = ADMIN_SENHA.
"""
import os, json, time, math, uuid, threading, atexit
from collections import deque
from datetime import datetime, timedelta, timezone

try:
    from nuvem_digitos import KV, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, log as _log   # noqa

VERSAO = 'SALA-PRECISAO-V3'  # V3: fila Sobe / Desce (preço de 1 tick) · V2: fila Differs (diferente do dígito que repetiu) · V1: fila Over 2 / Under 7
P = 'sala_pr:'
MERC = ['R_10', 'R_25', 'R_50', 'R_75', 'R_100']
NOME = {'R_10': 'Vol 10', 'R_25': 'Vol 25', 'R_50': 'Vol 50', 'R_75': 'Vol 75', 'R_100': 'Vol 100'}
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
BRT = timezone(timedelta(hours=-3))
# pagamento medido pelo App ID da Alpha (28/11/2026): lucro de um acerto sobre $1
PAGA = {'ou': 0.337, 'df': 0.053, 'sd': 0.797}
CHANCE = {'ou': .7, 'df': .9, 'sd': .5}
TIPOS = {'ou': {'nome': 'Over / Under', 'lados': {'OVER 2': (lambda d: d > 2), 'UNDER 7': (lambda d: d < 7)},
                'contra': {'OVER 2': (lambda d: d <= 2), 'UNDER 7': (lambda d: d >= 7)}, 'gtop': 3},
         # SALA-PRECISAO-V2: Differs — o dígito X saiu (confirma) vezes seguidas → "DIFERENTE DE X" no tick seguinte
         'df': {'nome': 'Differs', 'lados': {('DIFERENTE DE %d' % x): (lambda d, x=x: d != x) for x in range(10)},
                'contra': {('DIFERENTE DE %d' % x): (lambda d, x=x: d == x) for x in range(10)}, 'gtop': 2},
         # SALA-PRECISAO-V3: Sobe / Desce — o preço caiu (confirma) ticks seguidos → SOBE no tick seguinte (e o contrário). Empate (= preço igual) perde.
         'sd': {'nome': 'Sobe / Desce', 'campo': 'up', 'lados': {'SOBE': (lambda v: v == 1), 'DESCE': (lambda v: v == 0)},
                'contra': {'SOBE': (lambda v: v == 0), 'DESCE': (lambda v: v == 1)}, 'gtop': 3}}
CFG0 = {'ou': {'gmax': 2, 'confirma': 3, 'pausa': 300, 'mercados': MERC},
        'df': {'gmax': 1, 'confirma': 3, 'pausa': 300, 'mercados': MERC},
        'sd': {'gmax': 3, 'confirma': 4, 'pausa': 300, 'mercados': MERC}}
TICKS = {s: deque(maxlen=60) for s in MERC}
ULTQ = {}
EST = {'pausa': False, 'ws': '', 'ticks': 0, 'con': 0}


def log(*a):
    _log('[SalaPrecisao]', *a)


def hoje_str():
    return datetime.now(BRT).strftime('%Y-%m-%d')


def escada(gmax, r):
    """entradas da recuperação exata para $1 (SG, G1, G2...)"""
    st, perda = [1.0], 1.0
    for _ in range(gmax):
        s = math.ceil((perda + r) / r * 100 - 1e-6) / 100.0
        st.append(s)
        perda += s
    return st


class Fila(object):
    """uma fila de sinais (um tipo de contrato)"""

    def __init__(self, sala, tipo):
        self.sala, self.kv, self.tipo = sala, sala.kv, tipo
        self.T = TIPOS[tipo]
        self.k = P + tipo + ':'
        self.st = {'fase': 'busca', 'ate': 0}
        self.runs = {}          # (sym, lado) -> contra seguidos
        self.ult = {}           # sym -> último epoch visto
        self.hoje = None

    def cfg(self):
        c = dict(CFG0[self.tipo])
        c.update(self.kv.jget(self.k + 'cfg') or {})
        c['gmax'] = max(0, min(self.T.get('gtop', 3), int(c.get('gmax', 2))))
        c['confirma'] = max(2, min(6, int(c.get('confirma', 3))))
        c['pausa'] = max(30, min(3600, int(c.get('pausa', 300))))
        c['mercados'] = [s for s in (c.get('mercados') or MERC) if s in MERC] or MERC
        return c

    # ---------- registro do dia ----------
    def dia(self):
        d = hoje_str()
        if not self.hoje or self.hoje.get('dia') != d:
            self.hoje = self.kv.jget(self.k + 'dia:' + d) or {'dia': d, 'win': 0, 'loss': 0, 'abort': 0, 'gale': [0, 0, 0, 0], 'un': 0.0, 'ciclos': []}
        return self.hoje

    def salva_dia(self):
        h = self.hoje
        self.kv.jset(self.k + 'dia:' + h['dia'], h, ex=86400 * 31)
        t = h['win'] + h['loss']
        self.kv.jset(self.k + 'res:' + h['dia'], {'win': h['win'], 'loss': h['loss'], 'abort': h['abort'], 'gale': h['gale'], 'un': h['un'],
                                                  'pct': round(h['win'] * 100.0 / t, 1) if t else 0.0}, ex=86400 * 400)

    def snap(self):
        s = dict(self.st)
        s['tipo'], s['t'] = self.tipo, int(time.time())
        self.kv.jset(self.k + 'snap', s, ex=600)

    # ---------- motor ----------
    def novo_tick(self, sym, ep, d, up=None):
        if self.T.get('campo') == 'up':   # V3: Sobe/Desce olha a direção do preço
            if up is None:
                return
            d = up
        c, st, agora = self.cfg(), self.st, time.time()
        if st['fase'] == 'pausa':
            if agora < st['ate']:
                return
            self.st = st = {'fase': 'busca'}
            self.runs = {}
            self.snap()
        if st['fase'] == 'busca':
            if sym not in c['mercados']:
                return
            for lado, contra in self.T['contra'].items():
                n = self.runs.get((sym, lado), 0) + 1 if contra(d) else 0
                self.runs[(sym, lado)] = n
                if n == c['confirma'] - 1:
                    self.st = {'fase': 'atencao', 'sym': sym, 'lado': lado, 't0': int(ep), 'dig': [d]}
                    self.snap()
                    return
            return
        if sym != st.get('sym'):
            return
        if st['fase'] == 'atencao':
            if self.T['contra'][st['lado']](d):
                st.update({'fase': 'entrada', 'passo': 0, 't_conf': int(ep), 'passos': []})
            else:
                h = self.dia()
                h['abort'] += 1
                self.salva_dia()
                self.st = {'fase': 'busca'}
                self.runs = {}
            self.snap()
            return
        if st['fase'] == 'entrada':
            g, ok = st['passo'], self.T['lados'][st['lado']](d)
            st['passos'].append({'g': g, 'ep': int(ep), 'd': ({1: '▲', 0: '▼', -1: '='}.get(d, d) if self.T.get('campo') == 'up' else d)})
            if ok or g >= c['gmax']:
                self.fecha(ok, c)
            else:
                st['passo'] = g + 1
                self.snap()

    def fecha(self, ganhou, c):
        st, h = self.st, self.dia()
        p = st['passo']
        stakes = escada(c['gmax'], PAGA[self.tipo])
        if ganhou:
            un = round(stakes[p] * PAGA[self.tipo] - sum(stakes[:p]), 3)
            h['win'] += 1
            h['gale'][p] += 1
        else:
            un = round(-sum(stakes[:p + 1]), 3)
            h['loss'] += 1
        h['un'] = round(h['un'] + un, 3)
        h['ciclos'].insert(0, {'t': st.get('t_conf') or int(time.time()), 'sym': st['sym'], 'lado': st['lado'], 'res': 'win' if ganhou else 'loss',
                               'passo': p, 'dig': [x['d'] for x in st['passos']], 'un': un, 'passos': st['passos'], 'gmax': c['gmax']})
        h['ciclos'] = h['ciclos'][:1000]
        self.salva_dia()
        self.st = {'fase': 'pausa', 'ate': time.time() + c['pausa'], 'ult': {'sym': st['sym'], 'lado': st['lado'], 'res': 'win' if ganhou else 'loss', 'passo': p,
                                                                             'dig': [x['d'] for x in st['passos']], 't': int(time.time())}}
        self.snap()
        log('%s %s %s %s' % (self.tipo, st['sym'], st['lado'], ('WIN G%d' % p) if ganhou else 'LOSS'))


class Sala(object):
    def __init__(self, kv):
        self.kv = kv
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.pid = None
        self.lock = threading.Lock()
        self.filas = {t: Fila(self, t) for t in TIPOS}

    def ligada(self, tipo='ou'):
        return self.kv.get(P + tipo + ':on') == '1'

    def alguma(self):
        return any(self.ligada(t) for t in TIPOS)

    def sou_lider(self):
        v = self.kv.get(P + 'lider')
        if v == self.eu:
            self.kv.set(P + 'lider', self.eu, ex=20)
            return True
        if v in (None, ''):
            return self.kv.setnx(P + 'lider', self.eu, 20)
        return False

    def garante(self):
        if self.pid == os.getpid():
            return
        with self.lock:
            if self.pid == os.getpid():
                return
            self.pid = os.getpid()
            self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
            threading.Thread(target=self.leitor, daemon=True).start()
            log('%s: leitor no processo %s' % (VERSAO, self.pid))

    def leitor(self):
        import websocket
        idx = 0
        while not EST['pausa'] and self.pid == os.getpid():
            if not self.alguma() or not self.sou_lider():
                time.sleep(5)
                continue
            url = WS_URLS[idx % len(WS_URLS)]
            ws = None
            try:
                ws = websocket.create_connection(url, timeout=15, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaSalaPrecisao)'])
                mapa = {}
                for i, s in enumerate(MERC):
                    mapa[i + 1] = s
                    ws.send(json.dumps({'ticks': s, 'subscribe': 1, 'req_id': i + 1}))
                ws.settimeout(10)
                EST['con'], EST['ws'] = time.time(), ''
                ult_ping, sem, ult_lider = time.time(), time.time(), time.time()
                while not EST['pausa']:
                    if time.time() - ult_ping > 25:
                        ws.send('{"ping": 1}')
                        ult_ping = time.time()
                    if time.time() - ult_lider > 8:
                        ult_lider = time.time()
                        if not self.alguma() or not self.sou_lider():
                            break
                        self.kv.set(P + 'hb', str(int(time.time())), ex=60)
                    if time.time() - sem > 45:
                        raise Exception('nenhum tick em 45 s')
                    try:
                        raw = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    if not raw:
                        raise Exception('conexão fechada')
                    m = json.loads(raw)
                    t = m.get('tick')
                    if not t or t.get('quote') is None:
                        continue
                    sym = t.get('symbol') or t.get('underlying_symbol') or mapa.get(m.get('req_id'))
                    if sym not in TICKS:
                        continue
                    sem = time.time()
                    ep = int(t.get('epoch') or time.time())
                    T = TICKS[sym]
                    if T and T[-1][0] >= ep:
                        continue
                    dec = int(t.get('pip_size') or 2)
                    q = float(t['quote'])
                    d = int(('%.*f' % (dec, q))[-1])
                    q0 = ULTQ.get(sym)
                    ULTQ[sym] = q
                    up = None if q0 is None else (1 if q > q0 else 0 if q < q0 else -1)
                    T.append((ep, d))
                    EST['ticks'] += 1
                    for tipo, f in self.filas.items():
                        if self.ligada(tipo):
                            try:
                                f.novo_tick(sym, ep, d, up)
                            except Exception as e:
                                log('motor', tipo, e)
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


def register_sala_precisao(app):
    from flask import request, jsonify
    kv = KV()
    sala = Sala(kv)

    def solta():
        EST['pausa'] = True
        try:
            if kv.get(P + 'lider') == sala.eu:
                kv.set(P + 'lider', '', ex=1)
        except Exception:
            pass
    atexit.register(solta)

    @app.before_request
    def _spr_garante():
        try:
            if sala.pid == os.getpid() or time.time() - getattr(sala, '_chk', 0) < 10:
                return
            sala._chk = time.time()
            if sala.alguma():
                sala.garante()
        except Exception:
            pass

    def ok_admin():
        s = os.environ.get('ADMIN_SENHA', '')
        return bool(s) and (request.headers.get('X-Admin-Token') or request.args.get('senha', '')) == s

    def negado():
        return jsonify({'ok': False, 'erro': 'sem acesso'}), 401

    def tipo_req():
        t = (request.args.get('tipo') or (request.get_json(silent=True) or {}).get('tipo') or 'ou')
        return t if t in TIPOS else 'ou'

    def resumo(tipo, d):
        r = kv.jget(P + tipo + ':res:' + d)
        if not r:
            h = kv.jget(P + tipo + ':dia:' + d)
            if h:
                t = h['win'] + h['loss']
                r = {'win': h['win'], 'loss': h['loss'], 'abort': h.get('abort', 0), 'gale': h.get('gale', [0, 0, 0, 0]), 'un': h.get('un', 0),
                     'pct': round(h['win'] * 100.0 / t, 1) if t else 0.0}
        if r:
            r['dia'] = d
        return r

    @app.route('/api/admin/sala-precisao/status', methods=['GET'])
    def _spr_status():
        if not ok_admin():
            return negado()
        tipo = tipo_req()
        f = sala.filas[tipo]
        h = kv.jget(P + tipo + ':dia:' + hoje_str()) or {'win': 0, 'loss': 0, 'abort': 0, 'gale': [0, 0, 0, 0], 'un': 0.0, 'ciclos': []}
        t = h['win'] + h['loss']
        h['pct'] = round(h['win'] * 100.0 / t, 1) if t else 0.0
        hb = kv.get(P + 'hb')
        if sala.ligada(tipo):
            sala.garante()
        return jsonify({'ok': True, 'versao': VERSAO, 'tipo': tipo, 'nome': TIPOS[tipo]['nome'], 'ligada': sala.ligada(tipo), 'cfg': f.cfg(),
                        'paga': PAGA[tipo], 'chance': CHANCE[tipo], 'ligadas': {k: sala.ligada(k) for k in TIPOS}, 'snap': kv.jget(P + tipo + ':snap'), 'hoje': h,
                        'motor': bool(hb) and time.time() - float(hb) < 40, 'ws': EST['ws'], 'ticks': EST['ticks'], 'pid': os.getpid()})

    @app.route('/api/admin/sala-precisao/ligar', methods=['POST'])
    def _spr_ligar():
        if not ok_admin():
            return negado()
        tipo = tipo_req()
        kv.set(P + tipo + ':on', '1')
        sala.garante()
        log('%s ligada' % tipo)
        return jsonify({'ok': True, 'ligada': True})

    @app.route('/api/admin/sala-precisao/desligar', methods=['POST'])
    def _spr_desligar():
        if not ok_admin():
            return negado()
        tipo = tipo_req()
        kv.set(P + tipo + ':on', '0')
        f = sala.filas[tipo]
        f.st, f.runs = {'fase': 'busca'}, {}
        kv.jset(P + tipo + ':snap', {'fase': 'desligada', 't': int(time.time())}, ex=600)
        return jsonify({'ok': True, 'ligada': False})

    @app.route('/api/admin/sala-precisao/config', methods=['POST'])
    def _spr_config():
        if not ok_admin():
            return negado()
        tipo = tipo_req()
        d = (request.get_json(silent=True) or {}).get('cfg') or {}
        c = kv.jget(P + tipo + ':cfg') or {}
        for k in ('gmax', 'confirma', 'pausa'):
            if k in d:
                try:
                    c[k] = int(d[k])
                except Exception:
                    pass
        if isinstance(d.get('mercados'), list):
            c['mercados'] = [s for s in d['mercados'] if s in MERC] or MERC
        kv.jset(P + tipo + ':cfg', c)
        return jsonify({'ok': True, 'cfg': sala.filas[tipo].cfg()})

    @app.route('/api/admin/sala-precisao/historico', methods=['GET'])
    def _spr_hist():
        if not ok_admin():
            return negado()
        tipo = tipo_req()
        dia = (request.args.get('dia') or '').strip()
        if dia:
            h = kv.jget(P + tipo + ':dia:' + dia) or {'win': 0, 'loss': 0, 'abort': 0, 'gale': [0, 0, 0, 0], 'un': 0.0, 'ciclos': []}
            t = h['win'] + h['loss']
            h['pct'] = round(h['win'] * 100.0 / t, 1) if t else 0.0
            return jsonify({'ok': True, 'dia': dia, 'hoje': h})
        try:
            n = max(1, min(365, int(request.args.get('dias', 7))))
        except Exception:
            n = 7
        hj = datetime.now(BRT).date()
        dias, tot = [], {'win': 0, 'loss': 0, 'abort': 0, 'gale': [0, 0, 0, 0], 'un': 0.0}
        for i in range(n):
            r = resumo(tipo, (hj - timedelta(days=i)).strftime('%Y-%m-%d'))
            if not r:
                continue
            dias.append(r)
            for k in ('win', 'loss', 'abort'):
                tot[k] += r.get(k, 0)
            tot['gale'] = [a + b for a, b in zip(tot['gale'], (r.get('gale') or [0, 0, 0, 0]) + [0] * 4)]
            tot['un'] = round(tot['un'] + float(r.get('un') or 0), 3)
        t = tot['win'] + tot['loss']
        tot['pct'] = round(tot['win'] * 100.0 / t, 1) if t else 0.0
        return jsonify({'ok': True, 'dias': dias, 'total': tot, 'n': n})

    @app.route('/api/admin/sala-precisao/analise', methods=['GET'])
    def _spr_analise():
        if not ok_admin():
            return negado()
        tipo = tipo_req()
        try:
            n = max(1, min(90, int(request.args.get('dias', 30))))
        except Exception:
            n = 30
        hj = datetime.now(BRT).date()
        cic = []
        for i in range(n):
            h = kv.jget(P + tipo + ':dia:' + (hj - timedelta(days=i)).strftime('%Y-%m-%d')) or {}
            cic.extend(c for c in (h.get('ciclos') or []) if c.get('res') in ('win', 'loss'))
        cic.sort(key=lambda c: c['t'])
        p = CHANCE.get(tipo, .5)

        def novo():
            return {'sinais': 0, 'win': 0, 'loss': 0, 'sg': 0, 'entradas': 0, 'acertos': 0}

        def soma(b, c):
            b['sinais'] += 1
            b['entradas'] += len(c.get('passos') or []) or int(c.get('passo') or 0) + 1
            if c['res'] == 'win':
                b['win'] += 1
                b['acertos'] += 1
                b['sg'] += 1 if int(c.get('passo') or 0) == 0 else 0
            else:
                b['loss'] += 1

        def fecha(b):
            e = b['entradas']
            b['pct'] = round(b['acertos'] * 100.0 / e, 1) if e else None
            b['margem'] = round(196.0 * (p * (1 - p) / e) ** 0.5, 1) if e else None
            b['pct_sg'] = round(b['sg'] * 100.0 / b['sinais'], 1) if b['sinais'] else None
            b['assert'] = round(b['win'] * 100.0 / b['sinais'], 1) if b['sinais'] else None
            return b

        hora = {('%02d' % k): novo() for k in range(24)}
        depois = {'0': novo(), '1': novo(), '2': novo(), '3+': novo()}
        merc, lado, tot, seq = {}, {}, novo(), 0
        for c in cic:
            soma(hora[datetime.fromtimestamp(c['t'], BRT).strftime('%H')], c)
            soma(depois['3+' if seq >= 3 else str(seq)], c)
            soma(merc.setdefault(str(c.get('sym')), novo()), c)
            soma(lado.setdefault(str(c.get('lado')), novo()), c)
            soma(tot, c)
            seq = seq + 1 if c['res'] == 'loss' else 0
        return jsonify({'ok': True, 'dias': n, 'chance': p, 'total': fecha(tot), 'hora': {k: fecha(v) for k, v in hora.items()},
                        'depois_loss': {k: fecha(v) for k, v in depois.items()}, 'mercado': {k: fecha(v) for k, v in sorted(merc.items())},
                        'lado': {k: fecha(v) for k, v in sorted(lado.items())}})

    @app.route('/api/sala-precisao/agora', methods=['GET'])
    def _spr_agora():
        tipo = tipo_req()
        s = kv.jget(P + tipo + ':snap') or {'fase': 'desligada'}
        if not sala.ligada(tipo):
            s = {'fase': 'desligada'}
        r = resumo(tipo, hoje_str()) or {'win': 0, 'loss': 0, 'gale': [0, 0, 0, 0], 'pct': 0.0}
        return jsonify({'ok': True, 'tipo': tipo, 'agora': s, 'placar': {k: r.get(k) for k in ('win', 'loss', 'gale', 'pct')}})

    if sala.alguma():
        sala.garante()
    log('%s registrada (processo %s)' % (VERSAO, os.getpid()))
    return sala
