# -*- coding: utf-8 -*-
"""NUVEM-SALATP-V1 — robôs da Sala do Touch e da Sala do Pico NA NUVEM (servidor principal, junto com o motor das salas).

Quando a sala dá o sinal, o robô de cada pessoa compra no mesmo tick (Touch: ONETOUCH/NOTOUCH com a barreira da sala;
Pico: TICKHIGH/TICKLOW no tick da sala). Os gales vão no próximo sinal da sala (o gale da sala ou o sinal novo).
Por conta Deriv (demo e real separados): entrada, meta, stop estrito (não faz entrada que passaria dele), degrau,
gales 0–4, ciclos de recuperação (0/2/3/4/6) com teto (× a entrada).
Conta real exige plano nível 2. Operações no Redis (registro), no Supabase (operacoes) e avisadas por push.
Índices sintéticos são aleatórios: nada aqui garante resultado.
"""
import os, json, time, math, hashlib, threading
from datetime import datetime, timezone, timedelta

try:
    from nuvem_digitos import KV, Conexao, contas_do_token, _nivel_plano, _nop_supa, _nop_cliente, _nop_pct
except Exception:   # noqa
    from backend.nuvem_digitos import KV, Conexao, contas_do_token, _nivel_plano, _nop_supa, _nop_cliente, _nop_pct   # noqa

VERSAO = 'NUVEM-SALATP-V1'
NIVEL_PLANO = 2
BRT = timezone(timedelta(hours=-3))


def log(*a):
    try:
        print('[NuvemSalaTP]', *a, flush=True)
    except Exception:
        pass


def c2(v):
    return round(float(v) + 1e-9, 2)


def cima(v):
    return math.ceil(float(v) * 100 - 1e-6) / 100.0


def f2(v):
    v = float(v)
    return ('-' if v < 0 else '') + '$%.2f' % abs(v)


def sess_nova():
    return {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'ini': int(time.time()), 'pico': 0.0, 'piso': None, 'cic': None, 'nivel': 0, 'gastou': 0.0,
            'perda': 0.0, 'rest': 0, 'parc': 0.0, 'T': None}


class BaseSalaTP(object):
    P = ''          # prefixo Redis
    SALA = None     # módulo da sala (sala_touch / sala_pico)
    NOME = ''
    FERR = ''
    SLUG = ''

    def __init__(self):
        self.kv = KV()
        self.K_LISTA = self.P + 'lista'
        self.lock = threading.Lock()
        self.locks, self.cons, self.vendo = {}, {}, set()
        self.ult = {}
        self.motor = False
        self.t_motor = 0
        threading.Thread(target=self.aquece, name='ntp-aquece-' + self.SLUG, daemon=True).start()
        threading.Thread(target=self.vigia, name='ntp-vigia-' + self.SLUG, daemon=True).start()

    # ---------- armazenamento ----------
    def lista(self):
        return self.kv.jget(self.K_LISTA, []) or []

    def trava(self, conta):
        with self.lock:
            return self.locks.setdefault(conta, threading.RLock())

    def cfg(self, conta):
        return self.kv.jget(self.P + 'u:' + conta) or {}

    def salva(self, conta, u):
        self.kv.jset(self.P + 'u:' + conta, {k: v for k, v in u.items() if k != 'ligado'})

    def ligado(self, conta):
        return self.kv.get(self.P + 'on:' + conta) == '1'

    def liga(self, conta, on):
        self.kv.set(self.P + 'on:' + conta, '1' if on else '0')

    def op_log(self, conta, reg):   # o push_alpha embrulha este método
        k = self.P + 'ops:' + conta
        L = self.kv.jget(k, []) or []
        L.insert(0, reg)
        self.kv.jset(k, L[:300], ex=86400 * 30)

    def para(self, conta, motivo):   # o push_alpha embrulha este método
        self.liga(conta, False)
        with self.trava(conta):
            u = self.cfg(conta)
            u['parado'] = motivo
            u['t_parou'] = int(time.time())
            self.salva(conta, u)
        self.op_log(conta, {'t': int(time.time()), 'aviso': motivo})
        log('%s %s…%s parado: %s' % (self.SLUG, conta[:3], conta[-3:], motivo))

    def con(self, conta, u):
        c = self.cons.get(conta)
        if c is None or c.tok != u.get('tok'):
            if c is not None:
                c.fecha()
            c = Conexao(u.get('tok'), conta)
            self.cons[conta] = c
        return c

    def fase(self, conta, txt):
        try:
            with self.trava(conta):
                u = self.cfg(conta)
                if u.get('fase') != txt:
                    u['fase'] = txt
                    self.salva(conta, u)
        except Exception:
            pass

    # ---------- conexão quente (a compra sai sem esperar o ping) ----------
    def aquece(self):
        while True:
            time.sleep(4)
            try:
                if not self.motor:
                    continue
                agora = time.time()
                for conta in self.lista():
                    if not self.ligado(conta):
                        continue
                    c = self.cons.get(conta)
                    if c is not None and c.ws is not None and agora - (c.ult or 0) < 8:
                        continue
                    lk = self.trava(conta)
                    if not lk.acquire(False):
                        continue
                    try:
                        u = self.cfg(conta)
                        if u.get('aberto') or not u.get('tok'):
                            continue
                        self.con(conta, u).req({'ping': 1}, 3)
                    except PermissionError:
                        pass
                    except Exception as e:
                        log('aquece', self.SLUG, conta[-3:], str(e)[:80])
                    finally:
                        lk.release()
            except Exception as e:
                log('aquece', str(e)[:100])

    # ---------- sinal da sala (no tick do sinal, no processo do motor) ----------
    def no_sinal(self, s):
        self.motor = True
        self.t_motor = time.time()
        for conta in self.lista():
            try:
                if self.ligado(conta) and self.ult.get(conta) != s.get('id'):
                    self.ult[conta] = s.get('id')
                    threading.Thread(target=self.entra, args=(conta, dict(s)), daemon=True).start()
            except Exception as e:
                log('no_sinal', conta[-3:], e)

    def entrada0(self, u):
        return float(u['ent'])

    def entra(self, conta, s):
        fim = time.time() + 3.5   # o resultado da entrada anterior pode chegar um pouco depois do sinal (gale da sala logo em seguida)
        while time.time() < fim and (self.cfg(conta).get('aberto') or {}).get('cid'):
            time.sleep(0.25)
        with self.trava(conta):
            if not self.ligado(conta):
                return
            u = self.cfg(conta)
            ss = u.get('sess') or sess_nova()
            if u.get('aberto'):
                self.op_log(conta, {'t': int(time.time()), 'aviso': '⏳ Sinal das %s pulado: a entrada anterior ainda estava aberta na Deriv.' % datetime.now(BRT).strftime('%H:%M:%S')})
                return
            pm = float(s.get('pm') or 0)
            if pm <= 0.01:
                return
            lvl = int(s.get('lvl') or 0)
            gm = int(u.get('gm', 2))
            ent = self.entrada0(u)
            if ss.get('cic') is None:
                if lvl != 0:
                    return   # o ciclo do robô começa num sinal de ENTRADA da sala
                ss['parc'] = c2(ss['perda'] / ss['rest']) if int(ss.get('rest') or 0) > 0 else 0.0
                ss['T'] = ent * pm + float(ss['parc'])   # o WIN cobre a entrada normal e a parte da perda deste ciclo
                ss['cic'], ss['nivel'], ss['gastou'] = s.get('id'), 0, 0.0
            lv = int(ss.get('nivel') or 0)
            st = ent if (lv == 0 and not float(ss.get('parc') or 0)) else (float(ss.get('gastou') or 0) + float(ss['T'])) / pm
            st = max(0.35, cima(st))
            teto = float(u.get('teto') or 0)
            if teto > 0 and st > teto * ent + 1e-9 and (lv > 0 or int(ss.get('rest') or 0) > 0):
                self.op_log(conta, {'t': int(time.time()), 'aviso': '🛡 A próxima entrada (%s) passaria do teto de %d× a entrada (%s): assumi a perda e voltei para a entrada normal.' % (f2(st), teto, f2(teto * ent))})
                ss.update({'perda': 0.0, 'rest': 0, 'parc': 0.0, 'cic': s.get('id'), 'nivel': 0, 'gastou': 0.0, 'T': ent * pm})
                lv, st = 0, max(0.35, cima(ent))
            pl = float(ss.get('pl') or 0)
            u['sess'] = ss
            self.salva(conta, u)
            if max(0.0, -pl) + st > float(u['stop']) + 1e-9:
                return self.para(conta, '⛔ STOP PROTEGIDO: a próxima entrada (%s) passaria do stop de %s. Sessão: %s' % (f2(st), f2(u['stop']), f2(pl)))
            if ss.get('piso') is not None and pl - st < float(ss['piso']) - 1e-9 and lv == 0:
                return self.para(conta, '🎯 META (trava de degrau): a próxima entrada (%s) poderia levar a sessão abaixo do lucro guardado (%s). Sessão: %s' % (f2(st), f2(ss['piso']), f2(pl)))
            self.compra(conta, u, s, st, lv)

    def parametros(self, s):   # cada sala diz o contrato
        raise NotImplementedError

    def tipo_txt(self, s):
        return s.get('nome') or ''

    def compra(self, conta, u, s, st, lv):
        c = self.con(conta, u)
        par = self.parametros(s)
        if not par:
            return
        par.update({'amount': c2(st), 'basis': 'stake', 'currency': u.get('moeda') or 'USD', 'underlying_symbol': s.get('mk')})
        t0 = time.time()
        try:
            r = c.req({'buy': 1, 'price': c2(st), 'parameters': par}, 6)
            if r.get('error') and 'underlying_symbol' in str(r['error'].get('message', '')) + str(r['error'].get('details', '')):
                par2 = dict(par)
                par2['symbol'] = par2.pop('underlying_symbol')
                r = c.req({'buy': 1, 'price': c2(st), 'parameters': par2}, 6)
        except PermissionError:
            return self.para(conta, '⛔ A sessão na Deriv expirou: entre de novo na Alpha Dolar e ligue o robô outra vez.')
        except Exception as e:
            r = {'error': {'message': str(e)[:120]}}
        if r.get('error'):
            m = str(r['error'].get('message') or 'recusada')
            self.op_log(conta, {'t': int(time.time()), 'aviso': '⚠ A Deriv não aceitou a entrada de %s: %s' % (f2(st), m[:140])})
            if 'insufficient' in m.lower() or 'saldo' in m.lower() or 'balance' in m.lower():
                return self.para(conta, '⛔ Saldo insuficiente para a entrada de %s.' % f2(st))
            u = self.cfg(conta)
            ss = u.get('sess') or {}
            if int(ss.get('nivel') or 0) == 0 and not float(ss.get('gastou') or 0):
                ss['cic'], ss['T'] = None, None   # nem entrou: não conta como ciclo
                u['sess'] = ss
                self.salva(conta, u)
            return
        b = r.get('buy') or {}
        cid = str(b.get('contract_id'))
        u = self.cfg(conta)
        u['aberto'] = {'cid': cid, 'st': float(b.get('buy_price') or st), 'lv': lv, 't': int(t0), 'sid': s.get('id'), 'tipo': self.tipo_txt(s), 'mk': s.get('mk'),
                       'ms': int((time.time() - float(s.get('t') or t0)) * 1000)}
        u['fase'] = 'Entrada aberta · %s%s' % (self.tipo_txt(s), ' · G%d' % lv if lv else '')
        self.salva(conta, u)
        self.op_log(conta, {'t': int(time.time()), 'aviso': '📤 %s · %s · %s%s' % (self.tipo_txt(s), (self.SALA.NOMES.get(s.get('mk')) or s.get('mk')), f2(st), ' · gale %d' % lv if lv else '')})
        threading.Thread(target=self.acompanha, args=(conta, cid), daemon=True).start()

    def acompanha(self, conta, cid):
        if cid in self.vendo:
            return
        self.vendo.add(cid)
        try:
            fim = time.time() + 180
            while time.time() < fim:
                time.sleep(0.45)
                u = self.cfg(conta)
                ab = u.get('aberto') or {}
                if str(ab.get('cid')) != str(cid):
                    return
                try:
                    with self.trava(conta):
                        m = self.con(conta, u).req({'proposal_open_contract': 1, 'contract_id': int(cid)}, 5)
                except PermissionError:
                    return self.para(conta, '⛔ A sessão na Deriv expirou com uma entrada aberta: confira o resultado na Deriv.')
                except Exception:
                    continue
                p = m.get('proposal_open_contract') or {}
                if not (p.get('is_sold') or p.get('status') in ('won', 'lost', 'sold')):
                    continue
                try:
                    lucro = float(p.get('profit'))
                except Exception:
                    lucro = float(p.get('sell_price') or 0) - float(p.get('buy_price') or ab.get('st') or 0)
                self.resultado(conta, cid, lucro > 0, c2(lucro), float(p.get('buy_price') or ab.get('st') or 0), int(ab.get('lv') or 0))
                return
            self.op_log(conta, {'t': int(time.time()), 'aviso': '⚠ Não recebi o resultado da entrada %s em 3 minutos: confira na Deriv.' % cid})
            with self.trava(conta):
                u = self.cfg(conta)
                if str((u.get('aberto') or {}).get('cid')) == str(cid):
                    u['aberto'] = None
                    self.salva(conta, u)
        finally:
            self.vendo.discard(cid)

    def resultado(self, conta, cid, win, lucro, st, lv):
        with self.trava(conta):
            u = self.cfg(conta)
            ab = u.get('aberto') or {}
            if str(ab.get('cid')) != str(cid):
                return
            u['aberto'] = None
            ss = u.get('sess') or sess_nova()
            gm = int(u.get('gm', 2))
            ss['n'] = int(ss['n']) + 1
            ss['w' if win else 'l'] = int(ss['w' if win else 'l']) + 1
            ss['pl'] = c2(float(ss['pl']) + lucro)
            ss['gastou'] = c2(float(ss.get('gastou') or 0) + st)
            aviso = None
            if win:
                if int(ss.get('rest') or 0) > 0:
                    ss['perda'] = max(0.0, c2(float(ss['perda']) - float(ss.get('parc') or 0)))
                    ss['rest'] = int(ss['rest']) - 1
                    if ss['perda'] < 0.01:
                        ss['perda'], ss['rest'] = 0.0, 0
                if float(ss.get('perda') or 0) > 0:
                    aviso = 'Falta recuperar %s em %d ciclo(s)' % (f2(ss['perda']), ss['rest'])
                ss['cic'], ss['nivel'], ss['gastou'], ss['T'], ss['parc'] = None, 0, 0.0, None, 0.0
            elif lv >= gm:
                gastou = float(ss['gastou'])
                if int(u.get('cic') or 0) > 0:
                    ss['perda'] = c2(float(ss.get('perda') or 0) + gastou)
                    ss['rest'] = int(u['cic'])
                else:
                    ss['perda'], ss['rest'] = 0.0, 0
                aviso = '✖ Ciclo perdido (%s)%s%s' % (f2(gastou), ' · perdeu o gale %d' % lv if lv else '', ' · recuperar %s em %d ciclo(s)' % (f2(ss['perda']), ss['rest']) if ss['rest'] else '')
                ss['cic'], ss['nivel'], ss['gastou'], ss['T'], ss['parc'] = None, 0, 0.0, None, 0.0
            else:
                ss['nivel'] = lv + 1
            dgr = float(u.get('deg') or 0)
            if dgr > 0:
                ss['pico'] = max(float(ss.get('pico') or 0), ss['pl'])
                if ss['pico'] >= 2 * dgr:
                    pp = c2((math.floor(ss['pico'] / dgr + 1e-9) - 1) * dgr)
                    if pp > 0 and (ss.get('piso') is None or pp > float(ss['piso'])):
                        ss['piso'] = pp
                        aviso = (aviso + ' · ' if aviso else '') + '🔒 Trava de degrau: lucro guardado %s' % f2(pp)
            u['sess'] = ss
            u['fase'] = 'Esperando o próximo sinal da sala' + (' (gale %d)' % ss['nivel'] if ss.get('cic') is not None else '')
            self.salva(conta, u)
        reg = {'t': int(time.time()), 'cid': cid, 'pl': lucro, 'stake': c2(st), 'g': lv, 'tipo': ab.get('tipo') or self.NOME, 'sym': self.SALA.NOMES.get(ab.get('mk'), ab.get('mk')), 'sid': ab.get('sid'), 'ms': ab.get('ms')}
        self.op_log(conta, reg)
        if aviso:
            self.op_log(conta, {'t': int(time.time()), 'aviso': aviso})
        self.grava_operacao(conta, u.get('tipo'), cid, c2(st), lucro, lv, ab.get('mk'), ab.get('tipo'))
        pl = float(ss['pl'])
        if not self.ligado(conta):
            return
        if pl >= float(u['meta']) - 1e-9:
            return self.para(conta, '🎯 META BATIDA: %s (meta %s)' % (f2(pl), f2(u['meta'])))
        if -pl >= float(u['stop']) - 1e-9:
            return self.para(conta, '⛔ STOP DA SESSÃO: %s (limite %s)' % (f2(pl), f2(u['stop'])))
        if ss.get('piso') is not None and pl <= float(ss['piso']) + 1e-9 and ss.get('cic') is None:
            return self.para(conta, '🎯 META (trava de degrau): o lucro voltou até o valor guardado. Sessão: %s' % f2(pl))

    def grava_operacao(self, conta, tipo, cid, stake, pl, lv, mk, tx):
        ferr, nome = self.FERR, self.NOME

        def vai():
            for i in range(3):
                try:
                    cli = _nop_cliente(conta)
                    bot = cli.get('bot_name') or 'sem bot'
                    real = str(tipo) == 'real'
                    L = {'contract_id': str(cid), 'deriv_id': conta, 'cliente_id': cli.get('id'), 'bot_name': bot, 'ferramenta': ferr,
                         'conta': 'real' if real else 'demo', 'stake': c2(stake), 'lucro': c2(pl), 'resultado': 'won' if pl > 0 else 'lost',
                         'symbol': mk or '', 'tipo': ('%s G%d' % (tx or '', int(lv or 0)))[:30], 'markup_usd': round(stake * _nop_pct(bot) / 100, 4) if real else 0}
                    _nop_supa('operacoes?on_conflict=contract_id', 'POST', [L], {'Prefer': 'resolution=ignore-duplicates,return=minimal'})
                    if real and pl > 0:
                        import sys as _sys
                        for mn in ('alpha_bot_api_production', '__main__'):
                            fr = getattr(_sys.modules.get(mn), '_feed_registrar', None)
                            if fr:
                                fr(conta, '', nome, mk or '', c2(pl), c2(stake), 'real', str(cid))
                                break
                    return
                except Exception as e:
                    log('grava operacao', str(e)[:150])
                    time.sleep(3 + i * 5)
        threading.Thread(target=vai, daemon=True).start()

    def vigia(self):
        while True:
            time.sleep(10)
            try:
                if not self.motor:
                    continue
                for conta in self.lista():
                    ab = (self.cfg(conta).get('aberto') or {})
                    if ab.get('cid') and ab['cid'] not in self.vendo and time.time() - float(ab.get('t') or 0) > 20:
                        threading.Thread(target=self.acompanha, args=(conta, ab['cid']), daemon=True).start()
            except Exception as e:
                log('vigia', e)


def gancho(mod, nv):
    """embrulha Sala.on_tick da sala: quando nasce um sinal novo, avisa o robô na nuvem (no mesmo tick)"""
    S = mod.Sala
    L = getattr(S, '_ntp_ouvintes', None)
    if L is None:
        L = []
        orig = S.on_tick

        def on_tick(self, mk, q, ep):
            s0 = self.sinal
            antes = s0.get('id') if s0 else None
            r = orig(self, mk, q, ep)
            s = self.sinal
            if s and s.get('id') != antes:
                d = {k: v for k, v in s.items() if k != 'tk'}
                for f in list(S._ntp_ouvintes):
                    try:
                        f(d)
                    except Exception as e:
                        log('ouvinte', e)
            return r
        S.on_tick = on_tick
        S._ntp_ouvintes = L
    if nv.no_sinal not in L:
        L.append(nv.no_sinal)


def registra(app, nv):
    from flask import request, jsonify
    gancho(nv.SALA, nv)
    P, slug, SA = nv.P, nv.SLUG, nv.SALA
    cache = {}

    def dono(d):
        tok, conta = str(d.get('token') or '').strip(), str(d.get('conta') or '').strip()
        if not tok or not conta:
            return None, 'faltou token ou conta'
        h = hashlib.sha256((tok + '|' + conta).encode()).hexdigest()
        c = cache.get(h)
        if c and time.time() - c[0] < 600:
            return c[1], None
        try:
            ac = [a for a in contas_do_token(tok) if str(a.get('account_id')) == conta]
        except PermissionError:
            return None, 'sua sessão na Deriv expirou: entre de novo'
        except Exception as e:
            return None, 'Deriv não respondeu (%s)' % str(e)[:60]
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
        return {k: v for k, v in u.items() if k != 'tok'}

    def sala_viva():
        a = nv.kv.jget(SA.P + 'agora', None)
        return bool(a) and time.time() - float(a.get('t') or 0) < 60

    def ligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        if str(info.get('tipo')) == 'real':
            nvp = _nivel_plano(str(d.get('token') or ''))
            if nvp is None:
                return jsonify({'ok': False, 'erro': 'não consegui confirmar o seu plano agora; tente de novo em instantes'}), 503
            if nvp < NIVEL_PLANO:
                return jsonify({'ok': False, 'erro': 'Conta real exige o plano Pro. Na conta demo é liberado.'}), 403
        if not sala_viva():
            return jsonify({'ok': False, 'erro': 'a sala está sem sinal agora (servidor reiniciando?); tente de novo em 1 minuto'}), 503
        conta = str(d['conta'])
        cf = d.get('cfg') or {}
        with nv.trava(conta):
            u = nv.cfg(conta)
            if u.get('aberto'):
                return jsonify({'ok': False, 'erro': 'ainda tem uma entrada aberta; espere alguns segundos'}), 400
            ent = round(num(cf.get('ent'), 1, 0.35, 2000), 2)
            gm = int(num(cf.get('gm'), 2, 0, 4))
            cic = int(num(cf.get('cic'), 0, 0, 10))
            teto = int(num(cf.get('teto'), 20, 0, 100))
            u.update({'conta': conta, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'], 'parado': '', 't_lig': int(time.time()), 't_parou': None,
                      'ent': ent, 'meta': round(num(cf.get('meta'), 5, 0.01, 100000), 2), 'stop': round(num(cf.get('stop'), 50, 1, 100000), 2),
                      'deg': round(num(cf.get('deg'), 0, 0, 100000), 2), 'gm': gm, 'cic': cic if cic in (0, 2, 3, 4, 6) else 0,
                      'teto': teto if teto in (0, 10, 20, 50, 100) else 20, 'sess': sess_nova(), 'aberto': None, 'fase': 'Esperando o próximo sinal da sala', 'v': VERSAO})
            if u['stop'] < ent:
                return jsonify({'ok': False, 'erro': 'o stop precisa ser maior que a entrada'}), 400
            nv.salva(conta, u)
            nv.liga(conta, True)
            ag = nv.kv.jget(SA.P + 'agora', {}) or {}
            nv.ult[conta] = (ag.get('sinal') or {}).get('id')   # não entra num sinal que já estava andando
            L = nv.lista()
            if conta not in L:
                L.append(conta)
                nv.kv.jset(nv.K_LISTA, L)
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '☁ ROBÔ LIGADO NA NUVEM · %s · conta %s · entrada %s · %s%s%s · meta %s · stop %s%s' % (
            nv.NOME, info['tipo'].upper(), f2(ent), 'sem gale' if not gm else 'até G%d' % gm, ' · recupera em %d ciclo(s)' % u['cic'] if u['cic'] else '',
            ' · teto %d×' % u['teto'] if u['teto'] else '', f2(u['meta']), f2(u['stop']), ' · degrau %s' % f2(u['deg']) if u['deg'] else '')})
        return jsonify({'ok': True, 'cfg': publico(u)})

    def desligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        if nv.ligado(conta):
            u = nv.cfg(conta)
            nv.para(conta, '■ Desligado por você. Sessão: %s' % f2(((u.get('sess') or {}).get('pl')) or 0))
        return jsonify({'ok': True})

    def estado():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        u = nv.cfg(conta)
        if u:
            u['ligado'] = nv.ligado(conta)
        r = jsonify({'ok': True, 'versao': VERSAO, 'cfg': publico(u) if u else None, 'ops': (nv.kv.jget(P + 'ops:' + conta, []) or [])[:60],
                     'sala': sala_viva(), 'motor': bool(nv.motor and time.time() - nv.t_motor < 900), 'saldo': info.get('saldo'), 'tipo': info.get('tipo')})
        r.headers['Cache-Control'] = 'no-store'
        return r

    def admin():
        s = os.environ.get('ADMIN_SENHA', '')
        if not s or request.headers.get('X-Admin-Token') != s:
            return jsonify({'ok': False}), 403
        out = []
        for conta in nv.lista():
            u = nv.cfg(conta)
            ss = u.get('sess') or {}
            out.append({'conta': conta[:3] + '…' + conta[-3:], 'tipo': u.get('tipo'), 'ligado': nv.ligado(conta), 'parado': u.get('parado'), 'pl': ss.get('pl'), 'n': ss.get('n'), 'w': ss.get('w'), 'l': ss.get('l')})
        return jsonify({'ok': True, 'versao': VERSAO, 'motor_aqui': nv.motor, 'pessoas': out})

    base = '/api/nuvem-' + slug
    app.add_url_rule(base + '/ligar', 'ntp_%s_ligar' % slug, ligar, methods=['POST'])
    app.add_url_rule(base + '/desligar', 'ntp_%s_desligar' % slug, desligar, methods=['POST'])
    app.add_url_rule(base + '/estado', 'ntp_%s_estado' % slug, estado, methods=['POST'])
    app.add_url_rule('/api/admin/nuvem-' + slug, 'ntp_%s_admin' % slug, admin, methods=['GET'])
    log('%s %s registrada' % (VERSAO, slug))
    return nv
