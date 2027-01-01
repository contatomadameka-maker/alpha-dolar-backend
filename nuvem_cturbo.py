# -*- coding: utf-8 -*-
"""NUVEM-TURBO-V1 — Alpha Turbo na nuvem: rodadas no Acumulador (ACCU) da Trust, com 1 a 3 entradas por rodada.

Cada rodada: contagem → compra das entradas ligadas (ACCU, taxa 1–5% por tick) → cada entrada sai sozinha no seu
multiplicador (take profit) ou na mão ("Sair agora" = venda do contrato) → a rodada acaba quando todas fecham
(saíram ou o preço rompeu o corredor). Gale próprio por entrada (sem/×1,5/×2/×2,2, teto 20×), stop estrito (não abre
rodada que passaria do stop), meta e degrau. Conta real exige plano nível 2.
Rotas: POST /api/nuvem-cturbo/ligar|desligar|estado|sair|zerar {token, conta[, cfg|i]} · GET /api/admin/nuvem-cturbo
Índices sintéticos são aleatórios: sair cedo ganha mais vezes e paga menos; nada aqui garante resultado.
"""
import os, json, time, math, uuid, threading, hashlib
from datetime import datetime, timedelta, timezone

try:
    from nuvem_digitos import KV, log as _log
    from nuvem_ctrust import Conexao, contas_do_token, _nivel_plano as _ctrust_nivel
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, log as _log   # noqa
    from backend.nuvem_ctrust import Conexao, contas_do_token, _nivel_plano as _ctrust_nivel   # noqa

VERSAO = 'NUVEM-CTURBO-V1'
P = 'nuvem_cturbo:'
K_LISTA, K_LIDER = P + 'lista', P + 'lider'
BRT = timezone(timedelta(hours=-3))
MERC = ['cryETHUSD', 'BTCUSD-SIM', 'XAUUSD-SIM', 'EURUSD-SIM', 'FLOW100_1S', 'SPIKE500', 'DIVE500', 'LADDER100', 'LADDER200', 'FLOW100', 'IMPULSE100', 'BREAKOUT100']
NOME = {'LADDER100': 'Ladder 100', 'LADDER200': 'Ladder 200', 'LADDER300': 'Ladder 300', 'LADDER400': 'Ladder 400', 'LADDER500': 'Ladder 500',
        'FLOW10': 'Flow 10', 'FLOW25': 'Flow 25', 'FLOW50': 'Flow 50', 'FLOW75': 'Flow 75', 'FLOW100': 'Flow 100',
        'SPIKE50': 'Spike 50', 'SPIKE100': 'Spike 100', 'SPIKE200': 'Spike 200', 'SPIKE300': 'Spike 300', 'SPIKE500': 'Spike 500', 'SPIKE1000': 'Spike 1000',
        'DIVE50': 'Dive 50', 'DIVE100': 'Dive 100', 'DIVE200': 'Dive 200', 'DIVE500': 'Dive 500', 'DIVE1000': 'Dive 1000',
        'IMPULSE10': 'Impulse 10', 'IMPULSE25': 'Impulse 25', 'IMPULSE50': 'Impulse 50', 'IMPULSE100': 'Impulse 100',
        'BULLRUN': 'Bull Run', 'BEARRUN': 'Bear Run', 'BREAKOUT100': 'Breakout 100',
        'FLOW100_1S': 'Flow 100 (1s)', 'FLOW30_1S': 'Flow 30 (1s)', 'FLOW50_1S': 'Flow 50 (1s)',
        'cryETHUSD': 'Ethereum', 'cryBTCUSD': 'Bitcoin', 'BTCUSD-SIM': 'Bitcoin 24h', 'XAUUSD-SIM': 'Ouro 24h', 'EURUSD-SIM': 'Euro 24h'}
TAXAS = (0.01, 0.02, 0.03, 0.04, 0.05)
GALES = (0, 1.5, 2, 2.2)
NIVEL_PLANO = 2


def log(*a):
    _log('[CTurbo]', *a)


def r2(v):
    return round(float(v) + 1e-9, 2)


def f2(v):
    v = float(v or 0)
    return ('−' if v < 0 else '') + '$%.2f' % abs(v)


def fs(v):
    v = float(v or 0)
    return ('+' if v >= 0 else '−') + '$%.2f' % abs(v)


def fx(m):
    return ('%.2f' % float(m)).replace('.', ',') + 'x'


def _nivel_plano(tok):
    try:
        from nuvem_digitos import _nivel_plano as f
    except Exception:
        try:
            from backend.nuvem_digitos import _nivel_plano as f   # noqa
        except Exception:
            return None
    return f(tok)


def _extrato(conta, tipo, cid, sym, stake, pl, tp):
    try:
        from nuvem_clique import _extrato as _ex
    except Exception:
        try:
            from backend.nuvem_clique import _extrato as _ex   # noqa
        except Exception:
            return
    try:
        _ex(conta, tipo, cid, sym, stake, pl, 'cripto-turbo', 'Cripto Turbo', tp)
    except Exception as e:
        log('extrato', str(e)[:120])


def sess_nova():
    return {'pl': 0.0, 'rds': 0, 'n': 0, 'w': 0, 'l': 0, 'seg': 0, 'mk_stat': {}, 'ent_stat': {}, 'pico': 0.0, 'piso': None, 'ini': int(time.time())}


class NuvemTurbo(object):
    def __init__(self):
        self.kv = KV()
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.pid = None
        self.lider = False
        self.trab = {}
        self.lock = threading.Lock()
        self._mr = {}   # cache do multiplier_range por mercado

    def garante(self):
        if self.pid == os.getpid():
            return
        with self.lock:
            if self.pid == os.getpid():
                return
            self.pid = os.getpid()
            self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
            self.trab = {}
            threading.Thread(target=self.vigia, daemon=True).start()

    # ---------- armazenamento ----------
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

    def op_log(self, conta, reg):   # o push_alpha embrulha este método
        k = P + 'ops:' + conta
        L = self.kv.jget(k, []) or []
        L.insert(0, reg)
        self.kv.jset(k, L[:200], ex=86400 * 30)

    def para(self, conta, motivo):   # o push_alpha embrulha este método
        self.liga(conta, False)
        u = self.cfg(conta)
        u['parado'], u['t_parou'], u['fase'] = motivo, int(time.time()), 'parado'
        self.salva(conta, u)
        self.op_log(conta, {'t': int(time.time()), 'aviso': motivo})
        log('%s…%s parado: %s' % (conta[:3], conta[-3:], motivo))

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

    def vigia(self):
        while self.pid == os.getpid():
            try:
                if self.sou_lider():
                    for conta in self.lista():
                        t = self.trab.get(conta)
                        if (self.ligado(conta) or (self.cfg(conta).get('rod') or {}).get('aberta')) and (t is None or not t.is_alive()):
                            t = threading.Thread(target=self.trabalha, args=(conta,), daemon=True)
                            self.trab[conta] = t
                            t.start()
            except Exception as e:
                log('vigia', e)
            time.sleep(3)

    def snap(self, conta, R):   # a rodada ao vivo (a página desenha a curva e o corredor com isto)
        self.kv.jset(P + 'rod:' + conta, R, ex=600)

    # ---------- o robô de cada conta ----------
    def trabalha(self, conta):
        c = None
        while self.lider:
            u = self.cfg(conta)
            if not u:
                return
            if not self.ligado(conta) and not (u.get('rod') or {}).get('aberta'):
                return
            try:
                if c is None or c.tok != u.get('tok'):
                    c = Conexao(u.get('tok', ''), conta)
                if (u.get('rod') or {}).get('aberta'):
                    self.acompanha(conta, c)
                    continue
                if not self.ligado(conta):
                    return
                esp = float(u.get('esp') or 3)
                prox = float(u.get('prox') or 0)
                if time.time() < prox:
                    self.snap(conta, {'fase': 'cont', 'falta': round(prox - time.time(), 1), 'rd': int((u.get('sess') or {}).get('rds') or 0) + 1})
                    time.sleep(0.3)
                    continue
                self.abre(conta, c, u)
                u = self.cfg(conta)
                if not (u.get('rod') or {}).get('aberta'):
                    u['prox'] = time.time() + max(esp, 3)
                    self.salva(conta, u)
            except PermissionError:
                return self.para(conta, '⛔ SUA SESSÃO NA TRUST EXPIROU: abra o Alpha Turbo e ligue de novo')
            except Exception as e:
                log('trabalha', conta[-3:], e)
                time.sleep(2)

    def _mult_ok(self, c, mkt, want):
        rng = self._mr.get(mkt)
        if rng is None:
            rng = []
            try:
                cf = c.req({'contracts_for': mkt, 'currency': 'USD'}, 8)
                for x in ((cf.get('contracts_for') or {}).get('available') or []):
                    if x.get('contract_type') in ('MULTUP', 'MULTDOWN') and x.get('multiplier_range'):
                        rng = [int(v) for v in x['multiplier_range']]
                        break
            except Exception:
                rng = []
            self._mr[mkt] = rng
        if not rng:
            return int(want)
        menores = [v for v in rng if v <= want]
        return max(menores) if menores else min(rng)

    def _ordem_mercados(self, u):
        pool = [m for m in (u.get('pool') or []) if m in MERC]
        if not pool:
            pool = list(MERC)
        mk = u.get('mk')
        ordem = ([mk] if mk in pool else []) + [m for m in pool if m != mk]
        return ordem or list(MERC)

    def abre(self, conta, c, u):
        ss = u.get('sess') or sess_nova()
        ents = [e for e in (u.get('ents') or [])[:int(u.get('ne') or 2)]]
        if not ents:
            return self.para(conta, 'Nenhuma entrada ligada')
        total = sum(float(e.get('cur') or e['st']) for e in ents)
        pl = float(ss.get('pl') or 0)
        if float(u['stop']) > 0 and max(0.0, -pl) + total > float(u['stop']) + 1e-9:
            return self.para(conta, '⛔ STOP PROTEGIDO: a próxima rodada (%s) passaria do stop de %s. Sessão: %s' % (f2(total), f2(u['stop']), fs(pl)))
        if ss.get('piso') is not None and pl - total < float(ss['piso']) - 1e-9:
            return self.para(conta, '🎯 META (trava de degrau): a próxima rodada (%s) poderia levar a sessão abaixo do lucro guardado (%s). Sessão: %s' % (f2(total), f2(ss['piso']), fs(pl)))
        rd = int(ss.get('rds') or 0) + 1
        mult = int(u.get('mult') or 50)
        ORD = self._ordem_mercados(u)
        off = int(ss.get('mkoff') or 0) if u.get('auto_mk') else 0
        R = {'fase': 'on', 'rd': rd, 'aberta': True, 't0': time.time(), 'mk': ORD[off % len(ORD)], 'mult': mult, 'mx': 1.0, 'curva': [1.0], 'ents': []}
        for i, e in enumerate(ents):
            mkt = ORD[(off + i) % len(ORD)]   # uma entrada por mercado
            st = r2(max(0.35, float(e.get('cur') or e['st'])))
            mv = self._mult_ok(c, mkt, mult)
            par = {'contract_type': 'MULTUP', 'amount': st, 'basis': 'stake', 'currency': u.get('moeda') or 'USD', 'multiplier': mv, 'underlying_symbol': mkt}
            if e.get('on', True):
                tp = math.floor(st * (float(e['sx']) - 1) * 100 + 1e-6) / 100.0
                if tp >= 0.01:
                    par['limit_order'] = {'take_profit': tp}
            # Trust: cotacao (proposal) -> compra pelo id dela
            pp = dict(par)
            pp['proposal'] = 1
            pr = c.req(pp, 8)
            if pr.get('error') and 'underlying_symbol' in json.dumps(pr['error']):
                pp2 = dict(pp)
                pp2['symbol'] = pp2.pop('underlying_symbol')
                c.symkey = 'symbol'
                pr = c.req(pp2, 8)
            pid = (pr.get('proposal') or {}).get('id')
            if pid:
                r = c.req({'buy': pid, 'price': st}, 8)
            else:
                r = {'error': (pr.get('error') or {'message': 'sem cotação'})}
            err = r.get('error')
            if err:
                m = str((err or {}).get('message') or 'recusada')
                self.op_log(conta, {'t': int(time.time()), 'aviso': '⚠ A Trust não aceitou a entrada %d em %s (%s): %s' % (i + 1, NOME.get(mkt, mkt), f2(st), m[:140])})
                if 'insufficient' in m.lower() or 'balance' in m.lower() or 'saldo' in m.lower():
                    self.para(conta, '⛔ Saldo insuficiente para a rodada.')
                    break
                continue
            b = r.get('buy') or {}
            R['ents'].append({'i': i, 'cid': str(b.get('contract_id')), 'mk': mkt, 'mult': mv, 'st': float(b.get('buy_price') or st), 'sx': float(e['sx']), 'auto': bool(e.get('on', True)), 'est': 'dentro', 'm': 1.0, 'pl': None, 'hb': None, 'lb': None, 'spot': None})
        if not R['ents']:
            return
        u = self.cfg(conta)
        u['rod'] = R
        u['fase'] = 'Rodada %d aberta' % rd
        self.salva(conta, u)
        self.snap(conta, R)
        self.op_log(conta, {'t': int(time.time()), 'aviso': '⚡ Rodada %d · mult %dx · %s' % (rd, mult, ' + '.join('%s %s→%s' % (f2(x['st']), NOME.get(x['mk'], x['mk']), fx(x['sx']) if x['auto'] else 'mão') for x in R['ents']))})

    def acompanha(self, conta, c):
        u = self.cfg(conta)
        R = u.get('rod') or {}
        abertos = [x for x in R.get('ents', []) if x['est'] == 'dentro']
        if not abertos:
            return self.fecha(conta, u, R)
        pedidos = self.kv.jget(P + 'sair:' + conta, []) or []
        if pedidos:
            self.kv.jset(P + 'sair:' + conta, [], ex=60)
        for x in abertos:
            if x['i'] in pedidos:
                try:
                    c.req({'sell': int(x['cid']), 'price': 0}, 6)
                except Exception as e:
                    log('venda', conta[-3:], e)
        mudou = False
        for x in abertos:
            try:
                m = c.req({'proposal_open_contract': 1, 'contract_id': int(x['cid'])}, 6)
            except PermissionError:
                raise
            except Exception:
                continue
            p = m.get('proposal_open_contract') or {}
            if not p:
                continue
            bp = float(p.get('buy_price') or x['st']) or x['st']
            for k in ('high_barrier', 'low_barrier', 'current_spot'):
                if p.get(k) is not None:
                    x[{'high_barrier': 'hb', 'low_barrier': 'lb', 'current_spot': 'spot'}[k]] = float(p[k])
            if p.get('tick_count') is not None or p.get('tick_passed') is not None:
                x['tk'] = int(p.get('tick_passed') or p.get('tick_count') or 0)
            vend = p.get('is_sold') or p.get('status') in ('won', 'lost', 'sold')
            if vend:
                try:
                    lucro = float(p.get('profit'))
                except Exception:
                    lucro = float(p.get('sell_price') or 0) - bp
                x['pl'] = r2(lucro)
                x['m'] = round((bp + lucro) / bp, 3) if lucro > 0 else x['m']
                x['est'] = 'saiu' if lucro > 0 else 'caiu'
                mudou = True
            else:
                try:
                    pr_ = p.get('profit')
                    if pr_ is not None:
                        x['m'] = round(1 + float(pr_) / (x['st'] or 1), 3)
                    else:
                        v = float(p.get('bid_price') or 0)
                        if v > 0:
                            x['m'] = round(v / bp, 3)
                except Exception:
                    pass
        vivos = [x for x in R['ents'] if x['est'] == 'dentro']
        ref = max([x['m'] for x in vivos] or [max([x['m'] for x in R['ents']] or [1.0])])
        if ref > R['mx'] + 1e-6:
            R['mx'] = ref
            R['curva'] = (R.get('curva') or [1.0])[-400:] + [ref]
            mudou = True
        if any(x['est'] == 'caiu' for x in R['ents']):
            R['caiu'] = True
        # tempo máximo por rodada: fecha entradas presas (que não bateram o alvo) e troca de mercado
        tmax = float(u.get('tmax') or 0)
        if tmax > 0 and vivos and not R.get('_timeout') and (time.time() - float(R.get('t0') or time.time())) > tmax:
            R['_timeout'] = True
            for x in vivos:
                try:
                    c.req({'sell': int(x['cid']), 'price': 0}, 6)
                except Exception as e:
                    log('sell timeout', conta[-3:], e)
            self.op_log(conta, {'t': int(time.time()), 'aviso': '⏱ Tempo limite da rodada: fechei o que não bateu o alvo e vou trocar de mercado.'})
        u['rod'] = R
        self.salva(conta, u)
        self.snap(conta, R)
        if not vivos:
            return self.fecha(conta, self.cfg(conta), R)
        time.sleep(0.35)

    def fecha(self, conta, u, R):
        ss = u.get('sess') or sess_nova()
        res = 0.0
        ents = u.get('ents') or []
        for x in R.get('ents', []):
            pl = float(x.get('pl') or 0)
            res += pl
            ss['n'] = int(ss['n']) + 1
            _mk = x.get('mk') or R.get('mk') or ''
            _ms = ss.setdefault('mk_stat', {}).setdefault(_mk, {'n': 0, 'w': 0, 'pl': 0.0})
            _ms['n'] += 1; _ms['pl'] = r2(_ms['pl'] + pl); _ms['w'] += (1 if pl > 0 else 0)
            _es = ss.setdefault('ent_stat', {}).setdefault(str(x['i']), {'n': 0, 'w': 0, 'pl': 0.0})
            _es['n'] += 1; _es['pl'] = r2(_es['pl'] + pl); _es['w'] += (1 if pl > 0 else 0)
            e = ents[x['i']] if x['i'] < len(ents) else None
            if pl > 0:
                ss['w'] = int(ss['w']) + 1
                if e:
                    e['cur'] = e['st']
            else:
                ss['l'] = int(ss['l']) + 1
                if e:
                    gm = float(e.get('gm') or 0)
                    e['cur'] = r2(min(float(e.get('cur') or e['st']) * gm, float(e['st']) * 20)) if gm > 1 else e['st']
            self.op_log(conta, {'t': int(time.time()), 'cid': x['cid'], 'pl': r2(pl), 'stake': r2(x['st']), 'g': 0, 'tipo': 'Entrada %d · %s' % (x['i'] + 1, ('saiu em ' + fx(x['m'])) if pl > 0 else 'caiu'), 'nome': NOME.get(x.get('mk'), x.get('mk'))})
            _extrato(conta, u.get('tipo'), x['cid'], x.get('mk') or R.get('mk'), x['st'], pl, 'MULT %dx' % int(R.get('mult') or 0))
        ss['rds'] = int(ss.get('rds') or 0) + 1
        ss['pl'] = r2(float(ss['pl']) + res)
        ss['seg'] = (int(ss.get('seg') or 0) + 1) if res < 0 else 0
        if u.get('auto_mk') and (res < 0 or R.get('caiu') or R.get('_timeout')):
            ss['mkoff'] = (int(ss.get('mkoff') or 0) + 1) % len(self._ordem_mercados(u))
        aviso = None
        D = float(u.get('deg') or 0)
        if D > 0:
            ss['pico'] = max(float(ss.get('pico') or 0), ss['pl'])
            if ss['pico'] >= 2 * D:
                pp = r2((math.floor(ss['pico'] / D + 1e-9) - 1) * D)
                if pp > 0 and (ss.get('piso') is None or pp > float(ss['piso'])):
                    ss['piso'] = pp
                    aviso = '🔒 Trava de degrau: lucro guardado %s' % f2(pp)
        H = self.kv.jget(P + 'hist:' + conta, []) or []
        H.insert(0, {'t': int(time.time()), 'rd': ss['rds'], 'mx': round(float(R.get('mx') or 1), 3), 'caiu': bool(R.get('caiu')), 'res': r2(res)})
        self.kv.jset(P + 'hist:' + conta, H[:300], ex=86400 * 7)
        u['sess'], u['ents'], u['rod'] = ss, ents, None
        u['fase'] = 'Rodada %d: %s' % (ss['rds'], fs(res))
        u['prox'] = time.time() + max(3.0, float(u.get('esp') or 3))
        self.salva(conta, u)
        self.snap(conta, dict(R, fase='fim', aberta=False, res=r2(res)))
        self.op_log(conta, {'t': int(time.time()), 'aviso': '%s Rodada %d %s em %s · %s' % ('🔴' if R.get('caiu') else '🟢', ss['rds'], 'rompeu o corredor' if R.get('caiu') else 'fechou', fx(R.get('mx') or 1), fs(res))})
        if aviso:
            self.op_log(conta, {'t': int(time.time()), 'aviso': aviso})
        if not self.ligado(conta):
            return
        pl = float(ss['pl'])
        if float(u.get('meta') or 0) > 0 and pl >= float(u['meta']) - 1e-9:
            return self.para(conta, '🎯 META BATIDA: %s (meta %s)' % (fs(pl), f2(u['meta'])))
        if float(u['stop']) > 0 and -pl >= float(u['stop']) - 1e-9:
            return self.para(conta, '⛔ STOP DA SESSÃO: %s (limite %s)' % (fs(pl), f2(u['stop'])))
        if ss.get('piso') is not None and pl <= float(ss['piso']) + 1e-9:
            return self.para(conta, '🎯 META (trava de degrau): o lucro voltou até o valor guardado. Sessão: %s' % fs(pl))
        fr = int(u.get('freio') or 0)
        if fr > 0 and int(ss.get('seg') or 0) >= fr:
            return self.para(conta, '🛑 FREIO: %d rodadas perdidas seguidas. Parei para proteger a banca. Sessão: %s' % (fr, fs(pl)))


def register_nuvem_cturbo(app):
    from flask import request, jsonify
    nv = NuvemTurbo()

    @app.before_request
    def _ncturbo_garante():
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
        if cc and time.time() - cc[0] < 120:
            return cc[1], None
        try:
            ac = [a for a in contas_do_token(tok) if str(a.get('account_id')) == conta]
        except PermissionError:
            return None, 'sua sessão na Trust expirou: entre de novo'
        except Exception as e:
            return None, 'Trust não respondeu (%s)' % str(e)[:60]
        if not ac:
            return None, 'essa conta não é deste login'
        info = {'tipo': ac[0].get('account_type'), 'moeda': ac[0].get('currency') or 'USD', 'saldo': ac[0].get('balance')}
        if len(cache) > 3000:
            cache.clear()
        cache[h] = (time.time(), info)
        return info, None

    def num(v, d, lo, hi):
        try:
            return max(lo, min(hi, float(str(v).replace(',', '.'))))
        except Exception:
            return d

    def publico(u):
        return {k: v for k, v in u.items() if k not in ('tok',)}

    @app.route('/api/nuvem-cturbo/ligar', methods=['POST'])
    def _ncturbo_ligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        # Trust: sem trava de plano (libera demo e real)
        conta = str(d['conta'])
        cf = d.get('cfg') or {}
        u = nv.cfg(conta)
        if (u.get('rod') or {}).get('aberta'):
            return jsonify({'ok': False, 'erro': 'ainda tem uma rodada aberta; espere ela terminar'}), 400
        ents = []
        for e in (cf.get('ents') or [])[:3]:
            st = r2(num(e.get('st'), 1, 1, 5000))
            gm = num(e.get('gm'), 0, 0, 3)
            ents.append({'st': st, 'cur': st, 'sx': round(num(e.get('sx'), 1.5, 1.05, 100), 2), 'on': bool(e.get('on', True)), 'gm': gm if gm in GALES else 0})
        if not ents:
            return jsonify({'ok': False, 'erro': 'configure pelo menos uma entrada'}), 400
        ne = int(num(cf.get('ne'), 2, 1, 3))
        ne = min(ne, len(ents))
        mult = int(num(cf.get('mult'), 50, 10, 1000))
        mk = cf.get('mk') if cf.get('mk') in MERC else 'cryETHUSD'
        pool = [m for m in (cf.get('pool') or []) if m in MERC]
        auto_mk = bool(cf.get('auto_mk'))
        total = sum(e['st'] for e in ents[:ne])
        stop = r2(num(cf.get('stop'), 50, 1, 1000000))
        if stop < total:
            return jsonify({'ok': False, 'erro': 'o stop precisa ser maior que o total de uma rodada (%s)' % f2(total)}), 400
        u.update({'conta': conta, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'], 'parado': '', 't_lig': int(time.time()), 't_parou': None,
                  'mk': mk, 'pool': pool, 'auto_mk': auto_mk, 'mult': mult, 'ne': ne, 'ents': ents, 'meta': r2(num(cf.get('meta'), 10, 0, 1000000)), 'stop': stop, 'deg': r2(num(cf.get('deg'), 0, 0, 1000000)),
                  'esp': num(cf.get('esp'), 3, 3, 60), 'freio': int(num(cf.get('freio'), 0, 0, 20)), 'tmax': int(num(cf.get('tmax'), 150, 0, 1800)), 'sess': sess_nova(), 'rod': None, 'prox': time.time() + 2, 'fase': 'Ligado · primeira rodada em instantes', 'v': VERSAO})
        nv.salva(conta, u)
        nv.liga(conta, True)
        L = nv.lista()
        if conta not in L:
            L.append(conta)
            nv.kv.jset(K_LISTA, L)
        nv.kv.jset(P + 'hist:' + conta, [], ex=86400 * 7)
        nv.garante()
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '⚡ CRIPTO TURBO LIGADO NA NUVEM · conta %s · %s · mult %dx · %d entrada(s): %s · meta %s · stop %s%s' % (
            info['tipo'].upper(), NOME.get(mk, mk), mult, ne, ' + '.join('%s→%s%s' % (f2(e['st']), fx(e['sx']) if e['on'] else 'mão', (' gale ×%s' % ('%g' % e['gm']).replace('.', ',')) if e['gm'] else '') for e in ents[:ne]),
            f2(u['meta']), f2(stop), (' · degrau %s' % f2(u['deg']) if u['deg'] else '') + (' · freio %d perdas' % u['freio'] if u.get('freio') else ''))})
        return jsonify({'ok': True, 'cfg': publico(u)})

    @app.route('/api/nuvem-cturbo/desligar', methods=['POST'])
    def _ncturbo_desligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        if nv.ligado(conta):
            nv.para(conta, '■ Desligado por você. Sessão: %s' % fs(((nv.cfg(conta).get('sess') or {}).get('pl')) or 0))
        return jsonify({'ok': True})

    @app.route('/api/nuvem-cturbo/sair', methods=['POST'])
    def _ncturbo_sair():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        i = int(num(d.get('i'), -1, -1, 2))
        L = nv.kv.jget(P + 'sair:' + conta, []) or []
        if i >= 0 and i not in L:
            L.append(i)
        nv.kv.jset(P + 'sair:' + conta, L, ex=60)
        return jsonify({'ok': True})

    @app.route('/api/nuvem-cturbo/zerar', methods=['POST'])
    def _ncturbo_zerar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        if nv.ligado(conta):
            return jsonify({'ok': False, 'erro': 'desligue o robô antes de zerar'}), 400
        u = nv.cfg(conta)
        u['sess'], u['parado'] = sess_nova(), ''
        nv.salva(conta, u)
        nv.kv.jset(P + 'ops:' + conta, [], ex=86400 * 30)
        nv.kv.jset(P + 'hist:' + conta, [], ex=86400 * 7)
        return jsonify({'ok': True})

    @app.route('/api/nuvem-cturbo/estado', methods=['POST'])
    def _ncturbo_estado():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        u = nv.cfg(conta)
        if u:
            u['ligado'] = nv.ligado(conta)
        r = jsonify({'ok': True, 'versao': VERSAO, 'cfg': publico(u) if u else None, 'rod': nv.kv.jget(P + 'rod:' + conta) if u else None,
                     'ops': (nv.kv.jget(P + 'ops:' + conta, []) or [])[:int(num(d.get('n'), 40, 1, 120))], 'hist': (nv.kv.jget(P + 'hist:' + conta, []) or [])[:200],
                     'saldo': info.get('saldo'), 'tipo': info.get('tipo'), 'lider': bool(nv.kv.get(K_LIDER))})
        r.headers['Cache-Control'] = 'no-store'
        return r

    @app.route('/api/admin/nuvem-cturbo', methods=['GET'])
    def _ncturbo_admin():
        s = os.environ.get('ADMIN_SENHA', '')
        if not s or request.headers.get('X-Admin-Token') != s:
            return jsonify({'ok': False}), 403
        out = []
        for conta in nv.lista():
            u = nv.cfg(conta)
            ss = u.get('sess') or {}
            out.append({'conta': conta[:3] + '…' + conta[-3:], 'tipo': u.get('tipo'), 'ligado': nv.ligado(conta), 'parado': u.get('parado'), 'pl': ss.get('pl'), 'rds': ss.get('rds'), 'w': ss.get('w'), 'l': ss.get('l')})
        return jsonify({'ok': True, 'versao': VERSAO, 'lider': nv.lider, 'pessoas': out})

    @app.route('/api/nuvem-cturbo/diag', methods=['POST'])
    def _ncturbo_diag():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        moeda = info.get('moeda') or 'USD'
        mk = d.get('mk') or '1HZ100V'
        c = Conexao(str(d['token']).strip(), str(d['conta']))
        out = {'ok': True}
        def _code(x):
            return x.get('symbol') or x.get('underlying_symbol') or x.get('symbol_code') or x.get('code') or x.get('id')
        syms = []
        try:
            asr = c.req({'active_symbols': 'full'}, 12)
            syms = asr.get('active_symbols') or []
            out['n'] = len(syms)
            out['amostra_raw'] = syms[:2]
            synth = [x for x in syms if x.get('market') == 'synthetic_index' and x.get('exchange_is_open')]
            out['synth_abertos'] = [{'s': _code(x), 'd': x.get('display_name'), 'sub': x.get('submarket')} for x in synth[:45]]
        except Exception as e:
            out['active_symbols_err'] = str(e)[:200]
        alvo = None
        for x in syms:
            if x.get('market') == 'synthetic_index' and x.get('exchange_is_open') and _code(x):
                alvo = _code(x); break
        out['alvo'] = alvo
        if alvo:
            av = []
            try:
                cf = c.req({'contracts_for': alvo, 'currency': moeda}, 10)
                av = (cf.get('contracts_for') or {}).get('available') or []
                out['contract_types_alvo'] = sorted(set(x.get('contract_type') for x in av))
                mult = [x for x in av if x.get('contract_type') in ('MULTUP', 'MULTDOWN')]
                out['mult_info'] = [{k: x.get(k) for k in ('contract_type', 'multiplier_range', 'multiplier', 'cancellation_range', 'min_contract_duration')} for x in mult[:4]]
            except Exception as e:
                out['contracts_for_err'] = str(e)[:200]
            for mv in (100, 50, 30, 200, 400, 20, 10):
                try:
                    pr = c.req({'proposal': 1, 'contract_type': 'MULTUP', 'amount': 1, 'basis': 'stake', 'currency': moeda, 'multiplier': mv, 'underlying_symbol': alvo}, 10)
                    if pr.get('proposal'):
                        out['proposal_MULTUP_ok_mult'] = mv
                        out['proposal_MULTUP'] = pr
                        break
                    else:
                        out['proposal_MULTUP_%d_err' % mv] = (pr.get('error') or {}).get('message', '')[:160]
                except Exception as e:
                    out['proposal_MULTUP_%d_exc' % mv] = str(e)[:120]
        try:
            c.fecha()
        except Exception:
            pass
        r = jsonify(out)
        r.headers['Cache-Control'] = 'no-store'
        return r

    @app.route('/api/nuvem-cturbo/explorar', methods=['POST'])
    def _ncturbo_explorar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        moeda = info.get('moeda') or 'USD'
        c = Conexao(str(d['token']).strip(), str(d['conta']))
        def _code(x):
            return x.get('symbol') or x.get('underlying_symbol') or x.get('symbol_code') or x.get('code') or x.get('id')
        out = {'ok': True, 'mercados': {}, 'contratos_por_mercado': {}}
        try:
            asr = c.req({'active_symbols': 'full'}, 14)
            syms = asr.get('active_symbols') or []
            out['total'] = len(syms)
            grp = {}
            for x in syms:
                grp.setdefault(x.get('market') or '?', []).append(x)
            for mk, xs in grp.items():
                abertos = [x for x in xs if x.get('exchange_is_open')]
                out['mercados'][mk] = {
                    'n': len(xs), 'abertos': len(abertos),
                    'subs': sorted(set(str(x.get('submarket') or '') for x in xs)),
                    'amostra': [{'s': _code(x), 'd': x.get('display_name'), 'sub': x.get('submarket'), 'open': bool(x.get('exchange_is_open'))} for x in xs[:20]],
                }
                alvo = (abertos[0] if abertos else (xs[0] if xs else None))
                if alvo and _code(alvo):
                    try:
                        cf = c.req({'contracts_for': _code(alvo), 'currency': moeda}, 10)
                        av = (cf.get('contracts_for') or {}).get('available') or []
                        out['contratos_por_mercado'][mk] = {'simbolo': _code(alvo), 'tipos': sorted(set(y.get('contract_type') for y in av))}
                    except Exception as e:
                        out['contratos_por_mercado'][mk] = {'simbolo': _code(alvo), 'erro': str(e)[:120]}
        except Exception as e:
            out['err'] = str(e)[:200]
        try:
            c.fecha()
        except Exception:
            pass
        r = jsonify(out)
        r.headers['Cache-Control'] = 'no-store'
        return r

    log('%s registrada' % VERSAO)
    return nv
