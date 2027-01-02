# -*- coding: utf-8 -*-
"""NUVEM-SALAOURO-V1 — Robô da Sala Ouro & Índices IA.
Segue EXATAMENTE o sinal público da Sala Ouro & Índices IA (sala_ouro:atual no Redis):
quando a sala publica um sinal novo (ETH/BTC, COMPRA/VENDA), o robô entra no
mercado correspondente da Trust (MULT real), com gestão (valor, alvo, stop, meta,
freio, tempo máx, sacar). Trade real; sem garantia de lucro.

Símbolos: R_100/R_75/R_25 (índices sintéticos da Trust; o cod do sinal já é o símbolo).
"""
import os, json, time, uuid, math, threading

P = 'nuvem_salaouro:'
K_LISTA = P + 'lista'
K_LIDER = P + 'lider'
VERSAO = 'NUVEM-SALAOURO-V1'
SALA_ATUAL = 'sala_ouro:atual'
NOME = {}  # preenchido com o nome que a sala descobre (ouro/índices)

try:
    from nuvem_digitos import KV, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, log as _log   # noqa
try:
    from nuvem_ctrust import Conexao, contas_do_token
except Exception:   # pragma: no cover
    from backend.nuvem_ctrust import Conexao, contas_do_token   # noqa


def log(*a):
    try:
        _log('[RoboOuro]', *a)
    except Exception:
        pass


def r2(v):
    try:
        return round(float(v) + 1e-9, 2)
    except Exception:
        return 0.0


def f2(v):
    return '$%.2f' % (float(v or 0))


def fs(v):
    v = float(v or 0)
    return ('+$%.2f' % v) if v >= 0 else ('-$%.2f' % abs(v))


def fx(m):
    return ('%.2fx' % (float(m or 1))).replace('.', ',')


def num(v, d, lo, hi):
    try:
        return max(lo, min(hi, float(str(v).replace(',', '.'))))
    except Exception:
        return d


def sess_nova():
    return {'pl': 0.0, 'rds': 0, 'n': 0, 'w': 0, 'l': 0, 'seg': 0, 'ini': int(time.time())}


class NuvemSalaOuro(object):
    def __init__(self):
        self.kv = KV()
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.pid = None
        self.lider = False
        self.trab = {}
        self.lock = threading.Lock()
        self._mr = {}

    def _start_vigia(self):
        self._vgen = getattr(self, '_vgen', 0) + 1
        self._vhb = time.time()
        g = self._vgen
        self._vth = threading.Thread(target=self.vigia, args=(g,), daemon=True)
        self._vth.start()

    def garante(self):
        meu = os.getpid()
        if self.pid != meu:
            with self.lock:
                if self.pid == meu:
                    return
                self.pid = meu
                self.eu = '%d-%s' % (meu, uuid.uuid4().hex[:6])
                self.trab = {}
                self._start_vigia()
            return
        # mesmo processo: reinicia o vigia se morreu/travou (auto-cura)
        vth = getattr(self, '_vth', None)
        vhb = getattr(self, '_vhb', 0)
        if vth is None or not vth.is_alive() or (time.time() - vhb) > 60:
            with self.lock:
                self._start_vigia()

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

    def para(self, conta, motivo):
        self.liga(conta, False)
        u = self.cfg(conta)
        u['parado'], u['t_parou'], u['fase'] = motivo, int(time.time()), 'parado'
        self.salva(conta, u)
        self.op_log(conta, {'t': int(time.time()), 'aviso': motivo})
        log('%s…%s parou: %s' % (conta[:3], conta[-3:], motivo))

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

    def vigia(self, g=0):
        while self.pid == os.getpid() and getattr(self, '_vgen', 0) == g:
            self._vhb = time.time()
            try:
                if self.sou_lider():
                    for conta in self.lista():
                        t = self.trab.get(conta)
                        aberta = (self.cfg(conta).get('rod') or {}).get('aberta')
                        if (self.ligado(conta) or aberta) and (t is None or not t.is_alive()):
                            t = threading.Thread(target=self.trabalha, args=(conta,), daemon=True)
                            self.trab[conta] = t
                            t.start()
            except Exception as e:
                log('vigia', e)
            time.sleep(3)

    def snap(self, conta, R):
        self.kv.jset(P + 'rod:' + conta, R, ex=600)

    def sinal_sala(self):
        return self.kv.jget(SALA_ATUAL) or {}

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
                self.segue_sinal(conta, c, u)
                time.sleep(1.5)
            except PermissionError:
                return self.para(conta, '⛔ SUA SESSÃO NA TRUST EXPIROU: abra o robô e ligue de novo')
            except Exception as e:
                log('trabalha', conta[-3:], e)
                time.sleep(2)

    def _stake_gale(self, u, ss):
        """Valor da próxima entrada: base, ou recuperação se houver perda acumulada no ciclo."""
        base = r2(max(0.35, float(u.get('valor') or 5)))
        alvo = float(num(u.get('alvo'), 2.0, 1.1, 100))
        acc = float(ss.get('acc') or 0)
        stake = base
        if u.get('gale') and acc > 0.009 and (alvo - 1) > 0.01:
            stake = base + acc / (alvo - 1)   # ganho na próxima cobre as perdas + o lucro base
            stake = min(stake, base * float(num(u.get('gale_teto'), 25, 2, 200)))
        return base, r2(max(0.35, stake))

    def segue_sinal(self, conta, c, u):
        ss = u.get('sess') or sess_nova()
        pl = float(ss.get('pl') or 0)
        base, val = self._stake_gale(u, ss)
        if float(u.get('stop') or 0) > 0 and max(0.0, -pl) + val > float(u['stop']) + 1e-9:
            # se o gale não cabe no limite, tenta voltar pro valor base antes de parar
            if val > base + 1e-9 and max(0.0, -pl) + base <= float(u['stop']) + 1e-9:
                val = base
            else:
                return self.para(conta, '⛔ STOP PROTEGIDO: a próxima entrada (%s) passaria do limite de %s. Sessão: %s' % (f2(val), f2(u['stop']), fs(pl)))
        sig = self.sinal_sala()
        u['sala'] = {'nome': sig.get('nome'), 'dir': sig.get('dir'), 'conf': sig.get('conf'),
                     'motivo': sig.get('motivo'), 'pub': bool(sig.get('publicado')), 't': sig.get('t')}
        if not sig or not sig.get('publicado') or sig.get('dir') not in ('UP', 'DOWN'):
            u['fase'] = 'Aguardando sinal forte da sala…'
            self.salva(conta, u)
            return
        sigt = sig.get('t')
        if u.get('ult_sig') == sigt:
            u['fase'] = 'Já segui esse sinal · aguardando o próximo'
            self.salva(conta, u)
            return
        mkt = sig.get('cod') or None
        if not mkt:
            u['fase'] = 'Sinal sem mercado definido'
            self.salva(conta, u)
            return
        if sig.get('nome'):
            NOME[mkt] = sig['nome']   # usa o nome bonito que a sala descobriu
        u['ult_sig'] = sigt
        self.salva(conta, u)
        self.abre(conta, c, u, mkt, sig['dir'], int(sig.get('conf') or 0), str(sig.get('motivo') or ''), val)

    def abre(self, conta, c, u, mkt, direc, conf, motivo, stake=None):
        ss = u.get('sess') or sess_nova()
        base = r2(max(0.35, float(u.get('valor') or 5)))
        val = r2(max(0.35, float(stake if stake is not None else base)))
        glv = int(ss.get('glv') or 0)
        alvo = float(num(u.get('alvo'), 2.0, 1.1, 100))
        mult = int(num(u.get('mult'), 100, 10, 1000))
        mv = self._mult_ok(c, mkt, mult)
        ct = 'MULTUP' if direc == 'UP' else 'MULTDOWN'
        par = {'contract_type': ct, 'amount': val, 'basis': 'stake', 'currency': u.get('moeda') or 'USD',
               'multiplier': mv, 'underlying_symbol': mkt}
        tp = math.floor(val * (alvo - 1) * 100 + 1e-6) / 100.0
        if tp >= 0.01:
            par['limit_order'] = {'take_profit': tp}
        pp = dict(par)
        pp['proposal'] = 1
        pr = c.req(pp, 8)
        if pr.get('error') and 'underlying_symbol' in json.dumps(pr['error']):
            pp2 = dict(pp)
            pp2['symbol'] = pp2.pop('underlying_symbol')
            c.symkey = 'symbol'
            pr = c.req(pp2, 8)
        pid = (pr.get('proposal') or {}).get('id')
        r = c.req({'buy': pid, 'price': val}, 8) if pid else {'error': (pr.get('error') or {'message': 'sem cotação'})}
        err = r.get('error')
        if err:
            m = str((err or {}).get('message') or 'recusada')
            self.op_log(conta, {'t': int(time.time()), 'aviso': '⚠ A Trust não aceitou a entrada em %s (%s): %s' % (NOME.get(mkt, mkt), f2(val), m[:140])})
            ml = m.lower()
            if 'insufficient' in ml or 'balance' in ml or 'saldo' in ml:
                self.para(conta, '⛔ Saldo insuficiente.')
            elif any(k in ml for k in ('limite', 'limit', 'rate', 'chamadas', 'too many')):
                u2 = self.cfg(conta); u2['ult_sig'] = None; self.salva(conta, u2)   # não consome o sinal
                time.sleep(6)   # respira no rate limit da Trust
            return
        b = r.get('buy') or {}
        rd = int(ss.get('rds') or 0) + 1
        R = {'rd': rd, 'aberta': True, 't0': time.time(), 'mk': mkt, 'dir': direc, 'mult': mv, 'm': 1.0, 'mx': 1.0,
             'alvo': alvo, 'conf': conf, 'tmax': int(num(u.get('tmax'), 180, 30, 1800)),
             'cid': str(b.get('contract_id')), 'st': float(b.get('buy_price') or val), 'pl': None}
        u = self.cfg(conta)
        u['rod'] = R
        u['fase'] = 'Seguiu o sinal: %s %s · %d%%' % (NOME.get(mkt, mkt), 'COMPRA' if direc == 'UP' else 'VENDA', conf)
        self.salva(conta, u)
        self.snap(conta, R)
        gtag = (' · 🔁 gale nível %d (recuperando)' % glv) if (glv > 0 and val > base + 1e-9) else ''
        self.op_log(conta, {'t': int(time.time()), 'aviso': '📡 Seguiu o sinal da sala: %s em %s · %s %dx · alvo %s · %d%%%s' % (
            'COMPRA' if direc == 'UP' else 'VENDA', NOME.get(mkt, mkt), f2(val), mv, fx(alvo), conf, gtag)})

    def acompanha(self, conta, c):
        u = self.cfg(conta)
        R = u.get('rod') or {}
        if not R or R.get('est') in ('saiu', 'caiu') or not R.get('cid'):
            return self.fecha(conta, u, R)
        pedidos = self.kv.jget(P + 'sair:' + conta, []) or []
        if pedidos:
            self.kv.jset(P + 'sair:' + conta, [], ex=60)
            try:
                c.req({'sell': int(R['cid']), 'price': 0}, 6)
            except Exception as e:
                log('venda', conta[-3:], e)
        try:
            m = c.req({'proposal_open_contract': 1, 'contract_id': int(R['cid'])}, 6)
        except PermissionError:
            raise
        except Exception:
            time.sleep(1.2)
            return
        p = m.get('proposal_open_contract') or {}
        if not p:
            time.sleep(1.2)
            return
        bp = float(p.get('buy_price') or R['st']) or R['st']
        aberto_ainda = not (p.get('is_sold') or p.get('status') in ('won', 'lost', 'sold'))
        if aberto_ainda and not R.get('_vendeu') and (time.time() - float(R.get('t0') or time.time())) > float(R.get('tmax') or 180):
            try:
                c.req({'sell': int(R['cid']), 'price': 0}, 6)
                R['_vendeu'] = True
                self.op_log(conta, {'t': int(time.time()), 'aviso': '⏱ Tempo limite: fechou a operação (não bateu o alvo).'})
            except Exception as e:
                log('sell tempo', conta[-3:], e)
        vend = p.get('is_sold') or p.get('status') in ('won', 'lost', 'sold')
        if vend:
            try:
                lucro = float(p.get('profit'))
            except Exception:
                lucro = float(p.get('sell_price') or 0) - bp
            R['pl'] = r2(lucro)
            R['m'] = round((bp + lucro) / bp, 3) if bp else 1.0
            R['est'] = 'saiu' if lucro > 0 else 'caiu'
            u['rod'] = R
            self.salva(conta, u)
            self.snap(conta, R)
            return self.fecha(conta, u, R)
        pr_ = p.get('profit')
        if pr_ is not None:
            R['m'] = round(1 + float(pr_) / (R['st'] or 1), 3)
            R['pl'] = r2(float(pr_))
        if R['m'] > R.get('mx', 1) + 1e-6:
            R['mx'] = R['m']
        u['rod'] = R
        self.salva(conta, u)
        self.snap(conta, R)
        time.sleep(4.0)

    def fecha(self, conta, u, R):
        ss = u.get('sess') or sess_nova()
        res = float(R.get('pl') or 0)
        ss['rds'] = int(ss.get('rds') or 0) + 1
        ss['n'] = int(ss.get('n') or 0) + 1
        ss['pl'] = r2(float(ss.get('pl') or 0) + res)
        gmax = int(num(u.get('gale_max'), 2, 0, 12))
        if res > 0:
            ss['w'] = int(ss.get('w') or 0) + 1
            ss['seg'] = 0
            ss['acc'] = 0.0
            ss['glv'] = 0
        else:
            ss['l'] = int(ss.get('l') or 0) + 1
            ss['seg'] = int(ss.get('seg') or 0) + 1
            if u.get('gale') and int(ss.get('glv') or 0) + 1 < gmax:
                ss['glv'] = int(ss.get('glv') or 0) + 1
                ss['acc'] = r2(float(ss.get('acc') or 0) + abs(res))
            else:
                ss['glv'] = 0          # fim do ciclo de gale: absorve e volta pro valor base
                ss['acc'] = 0.0
        u['sess'], u['rod'] = ss, None
        u['fase'] = 'Fechou %s: %s' % (NOME.get(R.get('mk'), R.get('mk')), fs(res))
        self.salva(conta, u)
        self.snap(conta, dict(R, aberta=False, res=r2(res)))
        self.op_log(conta, {'t': int(time.time()), 'cid': R.get('cid'), 'pl': r2(res), 'stake': R.get('st'),
                            'tipo': '%s · %s' % ('COMPRA' if R.get('dir') == 'UP' else 'VENDA', NOME.get(R.get('mk'), R.get('mk'))),
                            'nome': NOME.get(R.get('mk'), R.get('mk'))})
        self.op_log(conta, {'t': int(time.time()), 'aviso': '%s %s em %s · saiu em %s' % (
            '✅ WIN' if res > 0 else '❌ LOSS', fs(res), NOME.get(R.get('mk'), R.get('mk')), fx(R.get('mx') or 1))})
        if not self.ligado(conta):
            return
        pl = float(ss['pl'])
        deg = float(u.get('deg') or 0)
        if deg > 0:
            ss['pico'] = max(float(ss.get('pico') or 0), pl)
            ss['piso'] = max(float(ss.get('piso') or 0), (int(float(ss['pico']) / deg)) * deg)
            u['sess'] = ss
            self.salva(conta, u)
            if float(ss['piso']) > 0 and pl <= float(ss['piso']) - 1e-9:
                return self.para(conta, '🔒 DEGRAU: a sessão recuou abaixo do nível travado (%s). Parei pra proteger. Sessão: %s' % (f2(ss['piso']), fs(pl)))
        if float(u.get('meta') or 0) > 0 and pl >= float(u['meta']) - 1e-9:
            return self.para(conta, '🎯 META BATIDA: %s' % fs(pl))
        if float(u.get('stop') or 0) > 0 and -pl >= float(u['stop']) - 1e-9:
            return self.para(conta, '⛔ STOP DA SESSÃO: %s' % fs(pl))
        fr = int(u.get('freio') or 0)
        if fr > 0 and int(ss.get('seg') or 0) >= fr:
            return self.para(conta, '🛑 FREIO: %d perdas seguidas. Parei pra proteger a banca. Sessão: %s' % (fr, fs(pl)))


def _nivel_plano(tok):
    return 99


def register_nuvem_salaouro(app):
    from flask import request, jsonify
    import hashlib
    nv = NuvemSalaOuro()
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

    def publico(u):
        return {k: v for k, v in u.items() if k not in ('tok',)}

    @app.route('/api/nuvem-salaouro/ligar', methods=['POST'])
    def _rso_ligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        cf = d.get('cfg') or {}
        stop = r2(num(cf.get('stop'), 50, 1, 1000000))
        val = r2(num(cf.get('valor'), 5, 0.35, 5000))
        if stop < val:
            return jsonify({'ok': False, 'erro': 'o limite de perda precisa ser maior que o valor da entrada'}), 400
        u = nv.cfg(conta)
        u.update({'conta': conta, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'],
                  'parado': '', 't_lig': int(time.time()), 't_parou': None,
                  'valor': val, 'alvo': r2(num(cf.get('alvo'), 2.0, 1.1, 100)), 'stop': stop,
                  'meta': r2(num(cf.get('meta'), 0, 0, 1000000)), 'freio': int(num(cf.get('freio'), 3, 0, 20)),
                  'mult': int(num(cf.get('mult'), 100, 10, 1000)), 'tmax': int(num(cf.get('tmax'), 180, 30, 1800)),
                  'gale': bool(cf.get('gale')), 'gale_max': int(num(cf.get('gale_max'), 2, 0, 12)), 'gale_teto': float(num(cf.get('gale_teto'), 25, 2, 200)),
                  'deg': r2(num(cf.get('deg'), 0, 0, 1000000)), 'sess': sess_nova(), 'rod': None, 'sala': {}, 'ult_sig': None,
                  'fase': 'Ligado · seguindo a Sala Ouro & Índices IA', 'v': VERSAO})
        nv.salva(conta, u)
        nv.liga(conta, True)
        L = nv.lista()
        if conta not in L:
            L.append(conta)
            nv.kv.jset(K_LISTA, L)
        nv.garante()
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '📡 ROBÔ DA SALA LIGADO · %s · segue os sinais da Sala Ouro & Índices IA · entrada %s · alvo %s' % (
            info['tipo'].upper(), f2(val), fx(r2(num(cf.get('alvo'), 2.0, 1.1, 100))))})
        return jsonify({'ok': True, 'cfg': publico(u)})

    @app.route('/api/nuvem-salaouro/desligar', methods=['POST'])
    def _rso_desligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        if nv.ligado(conta):
            nv.para(conta, '■ Desligado por você. Sessão: %s' % fs(((nv.cfg(conta).get('sess') or {}).get('pl')) or 0))
        return jsonify({'ok': True})

    @app.route('/api/nuvem-salaouro/sair', methods=['POST'])
    def _rso_sair():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        nv.kv.jset(P + 'sair:' + conta, [0], ex=60)
        nv.garante()
        L = nv.lista()
        if conta not in L:
            L.append(conta)
            nv.kv.jset(K_LISTA, L)
        return jsonify({'ok': True})

    @app.route('/api/nuvem-salaouro/zerar', methods=['POST'])
    def _rso_zerar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        if nv.ligado(conta):
            return jsonify({'ok': False, 'erro': 'desligue o robô antes de zerar'}), 400
        u = nv.cfg(conta)
        u['sess'], u['parado'], u['rod'] = sess_nova(), '', None
        nv.salva(conta, u)
        nv.kv.jset(P + 'ops:' + conta, [], ex=86400 * 30)
        return jsonify({'ok': True})

    @app.route('/api/nuvem-salaouro/estado', methods=['POST'])
    def _rso_estado():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        nv.garante()
        u0 = nv.cfg(conta)
        if u0 and (nv.ligado(conta) or (u0.get('rod') or {}).get('aberta')):
            L = nv.lista()
            if conta not in L:
                L.append(conta)
                nv.kv.jset(K_LISTA, L)
        u = nv.cfg(conta)
        cf = publico(u) if u else {}
        if cf:
            cf['ligado'] = nv.ligado(conta)
        r = jsonify({'ok': True, 'versao': VERSAO, 'saldo': info.get('saldo'), 'cfg': cf,
                     'sala': (u.get('sala') or {}), 'rod': nv.kv.jget(P + 'rod:' + conta) if u else None,
                     'ss': (u.get('sess') or {}), 'ops': (nv.kv.jget(P + 'ops:' + conta, []) or [])[:40],
                     'sinal_sala': nv.sinal_sala()})
        r.headers['Cache-Control'] = 'no-store'
        return r

    log('%s registrada' % VERSAO)
