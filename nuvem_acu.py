# -*- coding: utf-8 -*-
"""NUVEM-ACU-V1 — robô da Sala do Acumulador NA NUVEM.

Roda no mesmo processo do motor da sala (servidor principal): quando a sala dá o sinal, o robô de cada pessoa compra
na mesma hora, no tick do sinal. Com a sala "alinhada" (SALA-ACU-V3), o placar da sala conta a partir do tick em que
essa compra começa: o robô e o placar olham os mesmos ticks.

Por conta Deriv (demo e real são robôs separados):
  entrada, meta, stop (estrito: não faz entrada que passaria dele), trava de degrau,
  gales que segue (só entrada / até G1 / até G2 — o gale do robô vai no próximo sinal da sala),
  ciclos de recuperação (off/2/3/4/6) e pular sinais depois de perder o ciclo (0–3).
Conta real exige plano (Pro). Operações gravadas no Redis (registro), no Supabase (operacoes) e avisadas por push.
Rotas: POST /api/nuvem-acu/ligar | desligar | estado | zerar   ·   GET /api/admin/nuvem-acu (X-Admin-Token)
Índices sintéticos são aleatórios: nada aqui garante resultado.
"""
import os, json, time, math, hashlib, threading
from datetime import datetime, timezone, timedelta

try:
    from nuvem_digitos import KV, Conexao, contas_do_token, _nivel_plano, _nop_supa, _nop_cliente, _nop_pct
except Exception:   # noqa
    from backend.nuvem_digitos import KV, Conexao, contas_do_token, _nivel_plano, _nop_supa, _nop_cliente, _nop_pct   # noqa
try:
    import sala_acumulador as SA
except Exception:   # noqa
    from backend import sala_acumulador as SA   # noqa

VERSAO = 'NUVEM-ACU-V2.2'   # V2.2: conexao com a Deriv sempre aberta e testada (compra sem ping antes) + tempo de cada compra · V2.1 era:
_V21 = 'NUVEM-ACU-V2.1'   # V2.1: Telegram obrigatorio (membro do grupo Alpha Colheita) para ligar · V2   # V2: gales ate G3, gales na recuperacao, recuperar em 1 ciclo, esperar N LOSS da sala, pular ate 10, teto da entrada, tick certo pela cotacao
P = 'nuvem_acu:'
K_LISTA = P + 'lista'
FOLGA = 0.97          # take profit um pouco abaixo do lucro do último tick: a Deriv vende no tick certo
NIVEL_PLANO = 2       # 'sala-acu' = Pro na conta real
BRT = timezone(timedelta(hours=-3))


def log(*a):
    try:
        print('[NuvemAcu]', *a, flush=True)
    except Exception:
        pass


def c2(v):
    return round(float(v) + 1e-9, 2)


def f2(v):
    v = float(v)
    return ('-' if v < 0 else '') + '$%.2f' % abs(v)


def ganho():
    return (math.pow(1 + SA.G, SA.N) - 1) * FOLGA


def niveis(T, gm):
    """entradas do ciclo para o alvo T: cada WIN recupera o que foi gasto antes no ciclo e ainda ganha T"""
    g, s, soma = ganho(), [], 0.0
    for i in range(int(gm) + 1):
        x = (soma + T) / g if i else T / g
        x = max(1.0, math.ceil(x * 100 - 1e-6) / 100.0)
        s.append(x)
        soma += x
    return s


def sess_nova():
    return {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'ini': int(time.time()), 'pico': 0.0, 'piso': None, 'cic': None, 'nivel': 0, 'gastou': 0.0,
            'perda': 0.0, 'rest': 0, 'parc': 0.0, 'T': None, 'pulo': 0, 'espL': 0, 'gmc': None}


class NuvemAcu(object):
    def __init__(self):
        self.kv = KV()
        self.lock = threading.Lock()
        self.locks, self.cons, self.vendo = {}, {}, set()
        self.ult = {}           # conta -> id do último sinal tratado (não entra 2 vezes)
        self.motor = False
        threading.Thread(target=self.aquece, name='nacu-aquece', daemon=True).start()   # V2.2
        self.tgc = {}   # V2.1: pessoa -> (conectado, membro, quando)

    # ---------- V2.1: Telegram (precisa estar no grupo da sala para ligar) ----------
    def tg_cfg(self):
        return self.kv.jget(SA.P + 'tg') or {}

    def exige_tg(self):
        return bool(self.tg_cfg().get('chat')) and os.environ.get('SALA_ACU_TG_LIVRE', '') != '1'

    def membro(self, pessoa, forca=False):
        c = self.tgc.get(pessoa)
        if c and time.time() - c[2] < (6 if forca else (300 if c[1] else 12)):
            return c[0], c[1]
        uid = self.kv.get('sala_dig:tguser:' + pessoa) if pessoa else None
        chat = self.tg_cfg().get('chat')
        if not uid:
            r = (False, False, time.time())
        elif not chat:
            r = (True, False, time.time())
        else:
            try:
                try:
                    from sala_digitos import _tg_raw
                except Exception:
                    from backend.sala_digitos import _tg_raw   # noqa
                ok, erro, j = _tg_raw('getChatMember', {'chat_id': chat, 'user_id': int(uid)})
                st = ((j or {}).get('result') or {}) if ok else {}
                s = st.get('status') or ''
                mem = s in ('creator', 'administrator', 'member') or (s == 'restricted' and bool(st.get('is_member')))
            except Exception as e:
                log('membro', e)
                mem = bool(c and c[1])
            r = (True, bool(mem), time.time())
        self.tgc[pessoa] = r
        return r[0], r[1]


    # ---------- V2.2: conexao sempre quente (a compra sai sem o ping antes e cai no tick que a sala conta) ----------
    def aquece(self):
        while True:
            time.sleep(3)
            try:
                if not self.motor:
                    continue
                ag = self.kv.jget(SA.P + 'agora') or {}
                agora = time.time()
                janela = (not ag.get('sinal')) and agora >= float(ag.get('prox') or 0) - 1.5
                for conta in self.lista():
                    if not self.ligado(conta):
                        continue
                    c = self.cons.get(conta)
                    if c is not None and c.ws is not None and agora - (c.ult or 0) < (9 if janela else 5):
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
                        log('aquece', conta[-3:], str(e)[:80])
                    finally:
                        lk.release()
            except Exception as e:
                log('aquece', str(e)[:100])

    # ---------- armazenamento ----------
    def lista(self):
        return self.kv.jget(K_LISTA, []) or []

    def trava(self, conta):
        with self.lock:
            return self.locks.setdefault(conta, threading.RLock())

    def cfg(self, conta):
        return self.kv.jget(P + 'u:' + conta) or {}

    def salva(self, conta, u):
        self.kv.jset(P + 'u:' + conta, {k: v for k, v in u.items() if k != 'ligado'})

    def ligado(self, conta):
        return self.kv.get(P + 'on:' + conta) == '1'

    def liga(self, conta, on):
        self.kv.set(P + 'on:' + conta, '1' if on else '0')

    def op_log(self, conta, reg):   # o push_alpha embrulha este método (WIN/LOSS no celular)
        k = P + 'ops:' + conta
        L = self.kv.jget(k, []) or []
        L.insert(0, reg)
        self.kv.jset(k, L[:300], ex=86400 * 30)

    def para(self, conta, motivo):   # o push_alpha embrulha este método (aviso de robô parado / meta)
        self.liga(conta, False)
        with self.trava(conta):
            u = self.cfg(conta)
            u['parado'] = motivo
            u['t_parou'] = int(time.time())
            self.salva(conta, u)
        self.op_log(conta, {'t': int(time.time()), 'aviso': motivo})
        log('%s…%s parado: %s' % (conta[:3], conta[-3:], motivo))

    def con(self, conta, u):
        c = self.cons.get(conta)
        if c is None or c.tok != u.get('tok'):
            if c is not None:
                c.fecha()
            c = Conexao(u.get('tok'), conta)
            self.cons[conta] = c
        return c

    # ---------- sinal da sala (chamado no tick do sinal, no processo do motor) ----------
    def no_sinal(self, s):
        self.motor = True
        for conta in self.lista():
            try:
                if self.ligado(conta) and self.ult.get(conta) != s.get('id'):
                    self.ult[conta] = s.get('id')
                    threading.Thread(target=self.entra, args=(conta, dict(s)), daemon=True).start()
            except Exception as e:
                log('no_sinal', conta[-3:], e)

    def no_res(self, res):
        """V2: resultado de cada sinal da sala (para "esperar N LOSS da sala antes de recuperar")"""
        if res.get('win'):
            return
        for conta in self.lista():
            try:
                if not self.ligado(conta):
                    continue
                with self.trava(conta):
                    u = self.cfg(conta)
                    ss = u.get('sess') or {}
                    if ss.get('cic') is None and int(ss.get('espL') or 0) > 0:
                        ss['espL'] = int(ss['espL']) - 1
                        u['sess'] = ss
                        self.salva(conta, u)
                        self.op_log(conta, {'t': int(time.time()), 'aviso': '📉 LOSS da sala' + (' · faltam %d LOSS antes de recuperar' % ss['espL'] if ss['espL'] else ' · a recuperação pode começar' + (' (depois de pular %d sinal(is))' % int(ss.get('pulo') or 0) if int(ss.get('pulo') or 0) else ' no próximo sinal'))})
            except Exception as e:
                log('no_res', conta[-3:], e)

    def entra(self, conta, s):
        with self.trava(conta):
            if not self.ligado(conta):
                return
            u = self.cfg(conta)
            ss = u.get('sess') or sess_nova()
            if u.get('aberto'):
                self.op_log(conta, {'t': int(time.time()), 'aviso': '⏳ Sinal das %s pulado: a entrada anterior ainda estava aberta na Deriv.' % datetime.now(BRT).strftime('%H:%M:%S')})
                return
            lvl = int(s.get('lvl') or 0)
            gm = int(u.get('gm', 2))
            if ss.get('cic') is None:
                if lvl != 0:
                    return   # o ciclo do robô começa num sinal de ENTRADA da sala
                if int(ss.get('espL') or 0) > 0:   # V2: esperando N LOSS da sala antes de recuperar
                    return
                if int(ss.get('pulo') or 0) > 0:
                    ss['pulo'] = int(ss['pulo']) - 1
                    u['sess'] = ss
                    self.salva(conta, u)
                    self.op_log(conta, {'t': int(time.time()), 'aviso': '⏭ Pulou um sinal da sala' + (' · faltam %d' % ss['pulo'] if ss['pulo'] else ' · a recuperação começa no próximo sinal')})
                    return
                ss['parc'] = c2(ss['perda'] / ss['rest']) if int(ss.get('rest') or 0) > 0 else 0.0
                ss['T'] = float(u['ent']) * ganho() + ss['parc']
                ss['cic'] = s.get('id')
                ss['nivel'] = 0
                ss['gastou'] = 0.0
                gr = int(u.get('gr', -1))
                ss['gmc'] = gr if (int(ss.get('rest') or 0) > 0 and gr >= 0) else gm   # V2: gales do ciclo de recuperacao
            gmc = int(ss['gmc']) if ss.get('gmc') is not None else gm
            lv = int(ss.get('nivel') or 0)
            st = niveis(ss['T'], gmc)[min(lv, gmc)]
            teto = float(u.get('teto') or 0)
            if teto > 0 and st > teto * float(u['ent']) + 1e-9 and (lv > 0 or int(ss.get('rest') or 0) > 0):   # V2: teto da entrada
                self.op_log(conta, {'t': int(time.time()), 'aviso': '🛡 A próxima entrada (%s) passaria do teto de %d× a entrada (%s): assumi a perda e voltei para a entrada normal.' % (f2(st), teto, f2(teto * float(u['ent'])))})
                ss.update({'perda': 0.0, 'rest': 0, 'parc': 0.0, 'cic': s.get('id'), 'nivel': 0, 'gastou': 0.0, 'T': float(u['ent']) * ganho(), 'gmc': gm})
                gmc, lv = gm, 0
                st = niveis(ss['T'], gm)[0]
            pl = float(ss.get('pl') or 0)
            u['sess'] = ss
            self.salva(conta, u)
            if max(0.0, -pl) + st > float(u['stop']) + 1e-9:
                return self.para(conta, '⛔ STOP PROTEGIDO: a próxima entrada (%s) passaria do stop de %s. Sessão: %s' % (f2(st), f2(u['stop']), f2(pl)))
            if ss.get('piso') is not None and (not int(u.get('dgm') or 0) or lv >= gmc) and pl - st < float(ss['piso']) - 1e-9:   # DEGRAU-ULTIMO-V1: com dgm a trava so confere antes do ultimo gale
                return self.para(conta, '🎯 META (trava de degrau): a próxima entrada (%s) poderia levar a sessão abaixo do lucro guardado (%s). Sessão: %s' % (f2(st), f2(ss['piso']), f2(pl)))
            if ss.get('piso') is not None and float(ss['piso']) > 0 and int(u.get('dgm') or 0) and lv < gmc and pl - st < -1e-9:   # DEGRAU-SALDO-V1: com lucro guardado, no meio do ciclo so faz o gale se o lucro da sessao cobrir
                return self.para(conta, '🎯 META (trava de degrau): o lucro da sessão (%s) não cobre a próxima entrada (%s) · parou e segurou o que tinha.' % (f2(pl), f2(st)))
            self.compra(conta, u, s, st, lv)

    def compra(self, conta, u, s, st, lv):
        c = self.con(conta, u)
        tp = math.floor(st * ganho() * 100 + 1e-6) / 100.0
        par = {'contract_type': 'ACCU', 'amount': c2(st), 'basis': 'stake', 'currency': u.get('moeda') or 'USD', 'growth_rate': SA.G, 'underlying_symbol': s.get('mk') or SA.MK}
        if tp >= 0.01:
            par['limit_order'] = {'take_profit': tp}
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
                ss['cic'] = None   # nem entrou: não conta como ciclo
                ss['T'] = None
                u['sess'] = ss
                self.salva(conta, u)
            return
        b = r.get('buy') or {}
        cid = str(b.get('contract_id'))
        u = self.cfg(conta)
        u['aberto'] = {'cid': cid, 'st': float(b.get('buy_price') or st), 'lv': lv, 't': int(t0), 'ep': int(s.get('ep') or 0), 'sid': s.get('id'), 'ms': int((time.time() - float(s.get('t') or t0)) * 1000)}
        self.salva(conta, u)
        log('%s…%s entrou %s G%d cid=%s em %.2fs' % (conta[:3], conta[-3:], f2(st), lv, cid, time.time() - t0))
        threading.Thread(target=self.acompanha, args=(conta, cid), daemon=True).start()

    def acompanha(self, conta, cid):
        if cid in self.vendo:
            return
        self.vendo.add(cid)
        try:
            fim = time.time() + 180
            while time.time() < fim:
                time.sleep(0.9)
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
                tk = int(p.get('tick_passed') or p.get('tick_count') or 0)
                atr, dg = None, None
                try:   # V2: 0 = entrou no tick seguinte ao sinal (o mesmo que a sala conta)
                    ep0 = int(ab.get('ep') or 0)
                    et = p.get('entry_tick_time') or p.get('entry_spot_time')
                    eq = p.get('entry_tick') if p.get('entry_tick') is not None else p.get('entry_spot')
                    if et and ep0:
                        atr = int(et) - ep0 - 1
                    elif eq is not None and ep0:
                        for (e, qq) in list(getattr(SA, 'ULT', [])):
                            if e > ep0 and abs(float(qq) - float(eq)) < 1e-9:
                                atr = int(e) - ep0 - 1
                                break
                    if atr is None:
                        dg = sorted(k for k in p.keys() if 'entry' in k or 'start' in k)[:10]
                except Exception as _e:
                    dg = [str(_e)[:60]]
                self.resultado(conta, cid, lucro > 0, c2(lucro), float(p.get('buy_price') or ab.get('st') or 0), int(ab.get('lv') or 0), tk, atr, dg)
                return
            self.op_log(conta, {'t': int(time.time()), 'aviso': '⚠ Não recebi o resultado da entrada %s em 3 minutos: confira na Deriv.' % cid})
            with self.trava(conta):
                u = self.cfg(conta)
                if str((u.get('aberto') or {}).get('cid')) == str(cid):
                    u['aberto'] = None
                    self.salva(conta, u)
        finally:
            self.vendo.discard(cid)

    def resultado(self, conta, cid, win, lucro, st, lv, tk, atr, dg=None):
        with self.trava(conta):
            u = self.cfg(conta)
            if str((u.get('aberto') or {}).get('cid')) != str(cid):
                return
            sid = (u.get('aberto') or {}).get('sid')
            ms = (u.get('aberto') or {}).get('ms')   # V2.2
            u['aberto'] = None
            ss = u.get('sess') or sess_nova()
            gm = int(ss['gmc']) if ss.get('gmc') is not None else int(u.get('gm', 2))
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
                ss['cic'], ss['nivel'], ss['gastou'], ss['T'], ss['gmc'] = None, 0, 0.0, None, None
            elif lv >= gm:
                gastou = float(ss['gastou'])
                if int(u.get('cic') or 0) > 0:
                    ss['perda'] = c2(float(ss.get('perda') or 0) + gastou)
                    ss['rest'] = int(u['cic'])
                else:
                    ss['perda'], ss['rest'] = 0.0, 0
                ss['pulo'] = int(u.get('pulo') or 0)
                ss['espL'] = int(u.get('espL') or 0)
                aviso = '✖ Ciclo perdido (%s)%s%s%s%s' % (f2(gastou), ' · perdeu o gale %d' % lv if lv else '', ' · recuperar em %d ciclo(s)' % ss['rest'] if ss['rest'] else '',
                                                        ' · espera %d LOSS da sala' % ss['espL'] if ss['espL'] else '', ' · vai pular %d sinal(is)' % ss['pulo'] if ss['pulo'] else '')
                ss['cic'], ss['nivel'], ss['gastou'], ss['T'], ss['gmc'] = None, 0, 0.0, None, None
            else:
                ss['nivel'] = lv + 1
            dgr = float(u.get('deg') or 0)   # ADMIN-ACU-V1: nao reaproveita o nome dg (campos do contrato)
            if dgr > 0:
                ss['pico'] = max(float(ss.get('pico') or 0), ss['pl'])
                if ss['pico'] >= 2 * dgr:
                    pp = c2((math.floor(ss['pico'] / dgr + 1e-9) - 1) * dgr)
                    if ss.get('piso') is None or pp > float(ss['piso']):
                        ss['piso'] = pp
                        aviso = (aviso + ' · ' if aviso else '') + '🔒 Trava de degrau: lucro guardado %s' % f2(pp)
            u['sess'] = ss
            self.salva(conta, u)
        reg = {'t': int(time.time()), 'cid': cid, 'pl': lucro, 'stake': c2(st), 'g': lv, 'tipo': 'Acumulador %d%%' % round(SA.G * 100), 'sym': SA.NOMES.get(SA.MK, SA.MK), 'tk': tk, 'sid': sid, 'ms': ms}
        if atr is not None:
            reg['atr'] = atr
        elif dg:
            reg['dg'] = dg
        self.op_log(conta, reg)
        livro_add(self.kv, conta, u.get('tipo'), reg, win)   # ADMIN-ACU-V1
        if aviso:
            self.op_log(conta, {'t': int(time.time()), 'aviso': aviso})
        grava_operacao(conta, u.get('tipo'), cid, c2(st), lucro, lv)
        pl = float(ss['pl'])
        if not self.ligado(conta):
            return
        if pl >= float(u['meta']) - 1e-9:
            return self.para(conta, '🎯 META BATIDA: %s (meta %s)' % (f2(pl), f2(u['meta'])))
        if -pl >= float(u['stop']) - 1e-9:
            return self.para(conta, '⛔ STOP DA SESSÃO: %s (limite %s)' % (f2(pl), f2(u['stop'])))
        if ss.get('piso') is not None and pl <= float(ss['piso']) + 1e-9 and (not int(u.get('dgm') or 0) or ss.get('cic') is None):   # DEGRAU-ULTIMO-V1: no meio do ciclo continua ate o ultimo gale
            return self.para(conta, '🎯 META (trava de degrau): o lucro voltou até o valor guardado. Sessão: %s' % f2(pl))

    def vigia(self):
        """entrada que ficou aberta (ex.: servidor reiniciou no meio): volta a acompanhar até o resultado"""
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


def grava_operacao(conta, tipo, cid, stake, pl, lv):
    """linha na tabela operacoes (admin, extrato, ao vivo); WIN real também vai para o feed"""
    def vai():
        for i in range(3):
            try:
                cli = _nop_cliente(conta)
                bot = cli.get('bot_name') or 'sem bot'
                real = str(tipo) == 'real'
                L = {'contract_id': str(cid), 'deriv_id': conta, 'cliente_id': cli.get('id'), 'bot_name': bot, 'ferramenta': 'sala-acu',
                     'conta': 'real' if real else 'demo', 'stake': c2(stake), 'lucro': c2(pl), 'resultado': 'won' if pl > 0 else 'lost',
                     'symbol': SA.MK, 'tipo': ('ACCU G%d' % int(lv or 0))[:30], 'markup_usd': round(stake * _nop_pct(bot) / 100, 4) if real else 0}
                _nop_supa('operacoes?on_conflict=contract_id', 'POST', [L], {'Prefer': 'resolution=ignore-duplicates,return=minimal'})
                if real and pl > 0:
                    import sys as _sys
                    for mn in ('alpha_bot_api_production', '__main__'):
                        fr = getattr(_sys.modules.get(mn), '_feed_registrar', None)
                        if fr:
                            fr(conta, '', 'Sala do Acumulador', SA.MK, c2(pl), c2(stake), 'real', str(cid))
                            break
                return
            except Exception as e:
                log('grava operacao', str(e)[:150])
                time.sleep(3 + i * 5)
    threading.Thread(target=vai, daemon=True).start()


# ---------------- ADMIN-ACU-V1: painel da Sala do Acumulador (Alpha Colheita) no admin ----------------
_LIVRO_LOCK = threading.Lock()


def livro_add(kv, conta, tipo, reg, win):
    """livro do dia com cada contrato dos robos na nuvem (Robo x Sala e resultado por dia, demo e real)"""
    try:
        dia = datetime.fromtimestamp(reg.get('t') or time.time(), BRT).strftime('%Y-%m-%d')
        k = P + 'livro:' + dia
        with _LIVRO_LOCK:
            L = kv.jget(k, []) or []
            L.insert(0, {'t': reg.get('t'), 'conta': conta, 'real': str(tipo) == 'real', 'cid': reg.get('cid'), 'pl': reg.get('pl'), 'stake': reg.get('stake'),
                         'g': reg.get('g'), 'atr': reg.get('atr'), 'tk': reg.get('tk'), 'sid': reg.get('sid'), 'ms': reg.get('ms'), 'win': bool(win)})
            kv.jset(k, L[:4000], ex=86400 * 100)
    except Exception as e:
        log('livro', str(e)[:120])


def _dias_periodo(per):
    hj = datetime.now(BRT).date()
    if per == 'ontem':
        return [(hj - timedelta(days=1)).strftime('%Y-%m-%d')]
    try:
        n = int(per)
    except Exception:
        n = 1
    n = max(1, min(90, n))
    return [(hj - timedelta(days=i)).strftime('%Y-%m-%d') for i in range(n)]


def _ciclos(L):
    """ciclos fechados de uma lista de sinais da sala (mais novo primeiro): hora do fim, win, nivel, R"""
    g, out, por = SA.ganho(), [], {}
    for x in L:
        por.setdefault(x.get('ciclo') or x.get('id'), []).append(x)
    for xs in por.values():
        xs = sorted(xs, key=lambda y: y.get('t', 0))
        u = xs[-1]
        if not (u.get('fim') or u.get('win') or u.get('ciclo') is None):
            continue
        st = SA.stakes(u.get('gm', SA.GMAX))
        lv = int(u.get('lvl') or 0)
        out.append({'t': xs[0].get('t'), 'tf': u.get('t'), 'win': bool(u.get('win')), 'lvl': lv, 'r': round(g, 4) if u.get('win') else -round(sum(st[:lv + 1]), 4)})
    return out


def register_admin_acu(app, nv):
    from flask import request, jsonify
    kvs = SA.KV()

    def ok_admin():
        s = os.environ.get('ADMIN_SENHA', '')
        return bool(s) and (request.headers.get('X-Admin-Token') or request.args.get('senha', '')) == s

    def nome_cli(conta):
        try:
            return (_nop_cliente(conta) or {}).get('bot_name') or ''
        except Exception:
            return ''

    @app.route('/api/admin/sala-acu/painel', methods=['GET'])
    def _adacu_painel():
        if not ok_admin():
            return jsonify({'ok': False, 'erro': 'sem acesso'}), 401
        per = request.args.get('per') or 'hoje'
        dias = _dias_periodo('1' if per in ('hoje', 'rxs') else per)
        agora = kvs.jget(SA.P + 'agora', None)
        L, por_dia = [], []
        for d in dias:
            Ld = kvs.jget(SA.P + 'dia:' + d, []) or []
            L.extend(Ld)
            if len(dias) > 1:
                por_dia.append(dict(SA.placar(Ld), dia=d))
        cic = _ciclos(L)
        horas = {}
        for c in cic:
            h = datetime.fromtimestamp(c['t'] or 0, BRT).hour
            x = horas.setdefault(h, {'h': h, 'n': 0, 'w': 0, 'r': 0.0})
            x['n'] += 1
            x['w'] += 1 if c['win'] else 0
            x['r'] = round(x['r'] + c['r'], 3)
        # robos na nuvem
        robos = []
        for conta in nv.lista()[:80]:
            u = nv.cfg(conta)
            if not u:
                continue
            ss = u.get('sess') or {}
            ops = [o for o in (nv.kv.jget(P + 'ops:' + conta, []) or []) if o.get('cid')][:60]
            ult = max([int(o.get('t') or 0) for o in ops] + [int(u.get('t_lig') or 0), int(u.get('t_parou') or 0)])
            if not nv.ligado(conta) and time.time() - ult > 86400 * 7:
                continue
            robos.append({'id': conta, 'nome': nome_cli(conta), 'tipo': u.get('tipo'), 'ligado': nv.ligado(conta), 'parado': u.get('parado'), 'ult': ult,
                          'cfg': {k: u.get(k) for k in ('ent', 'meta', 'stop', 'deg', 'dgm', 'gm', 'gr', 'cic', 'pulo', 'espL', 'teto')},
                          'pl': ss.get('pl'), 'n': ss.get('n'), 'w': ss.get('w'), 'l': ss.get('l'), 'perda': ss.get('perda'), 'nivel': ss.get('nivel'),
                          'aberto': bool(u.get('aberto')), 'tick_certo': sum(1 for o in ops if o.get('atr') == 0), 'tick_fora': sum(1 for o in ops if o.get('atr') not in (None, 0)),
                          'ops': [{k: o.get(k) for k in ('t', 'pl', 'stake', 'g', 'atr', 'tk')} for o in ops[:8]]})
        robos.sort(key=lambda r: (not r['ligado'], -(r['ult'] or 0)))
        # resultado dos robos por dia (livro)
        rdia = []
        for d in dias:
            Lv = nv.kv.jget(P + 'livro:' + d, []) or []
            if not Lv:
                continue
            x = {'dia': d}
            for r in Lv:
                k = 'real' if r.get('real') else 'demo'
                y = x.setdefault(k, {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'contas': {}})
                y['pl'] = round(y['pl'] + float(r.get('pl') or 0), 2)
                y['n'] += 1
                y['w' if r.get('win') else 'l'] += 1
                y['contas'][r.get('conta')] = 1
            for k in ('real', 'demo'):
                if k in x:
                    x[k]['contas'] = len(x[k]['contas'])
            rdia.append(x)
        out = {'ok': True, 'versao': 'ADMIN-ACU-V1', 'robo_versao': VERSAO, 'per': per, 'agora': agora, 'no_ar': bool(agora), 'pausada': kvs.get(SA.P + 'pausa') == '1',
               'motor': dict(SA.EST), 'motor_aqui': nv.motor, 'mk': SA.MK, 'nome_mk': SA.NOMES.get(SA.MK, SA.MK), 'N': SA.N, 'g': SA.G, 'ganho': round(SA.ganho(), 4),
               'precisa': round(SA.precisa(), 4), 'gm': SA.GMAX, 'stakes': SA.stakes(), 'placar': SA.placar(L), 'por_dia': por_dia,
               'horas': sorted(horas.values(), key=lambda x: x['h']), 'sinais': L[:150], 'robos': robos, 'robos_dia': rdia}
        if per == 'rxs':   # Robo x Sala de hoje: cada contrato do robo comparado com o sinal da sala
            sala = {x.get('id'): x for x in L}
            lin, tot = [], {'n': 0, 'ok': 0, 'tick': 0, 'res': 0, 'sem': 0}
            for r in (nv.kv.jget(P + 'livro:' + dias[0], []) or [])[:300]:
                s = sala.get(r.get('sid'))
                st = 'sem' if not s else ('res' if bool(s.get('win')) != bool(r.get('win')) else ('tick' if r.get('atr') not in (None, 0) else 'ok'))
                tot['n'] += 1
                tot[st] += 1
                a = r.get('atr')   # ADMIN-ACU-V1.1: em que tick o robo entrou e quanto a compra demorou
                kk = 'a?' if a is None else ('a0' if a <= 0 else ('a1' if a == 1 else 'a2'))
                tot[kk] = tot.get(kk, 0) + 1
                if r.get('ms') is not None:
                    tot['ms_n'] = tot.get('ms_n', 0) + 1
                    tot['ms_s'] = tot.get('ms_s', 0) + int(r['ms'])
                    tot['ms_max'] = max(tot.get('ms_max', 0), int(r['ms']))
                    tot['ms_' + kk] = tot.get('ms_' + kk, 0) + int(r['ms'])
                lin.append({'t': r.get('t'), 'conta': str(r.get('conta') or '')[-4:], 'real': r.get('real'), 'g': r.get('g'), 'stake': r.get('stake'), 'pl': r.get('pl'), 'win': r.get('win'),
                            'atr': r.get('atr'), 'ms': r.get('ms'), 'tk': r.get('tk'), 's_win': s.get('win') if s else None, 's_n': s.get('n') if s else None, 's_lvl': s.get('lvl') if s else None, 'st': st})
            out['rxs'] = {'total': tot, 'linhas': lin}
        r = jsonify(out)
        r.headers['Cache-Control'] = 'no-store'
        return r

    @app.route('/api/admin/sala-acu/motor', methods=['POST'])
    def _adacu_motor():
        if not ok_admin():
            return jsonify({'ok': False, 'erro': 'sem acesso'}), 401
        d = request.get_json(silent=True) or {}
        pausa = (d.get('acao') == 'pausa')
        kvs.set(SA.P + 'pausa', '1' if pausa else '0')
        return jsonify({'ok': True, 'pausada': pausa})

    @app.route('/api/admin/nuvem-acu/parar', methods=['POST'])
    def _adacu_parar():
        if not ok_admin():
            return jsonify({'ok': False, 'erro': 'sem acesso'}), 401
        conta = str((request.get_json(silent=True) or {}).get('conta') or '')
        if conta not in nv.lista():
            return jsonify({'ok': False, 'erro': 'conta não encontrada'}), 404
        if nv.ligado(conta):
            u = nv.cfg(conta)
            nv.para(conta, '■ Desligado pelo suporte da Alpha. Sessão: %s' % f2(((u.get('sess') or {}).get('pl')) or 0))
        return jsonify({'ok': True})

    log('ADMIN-ACU-V1 registrado')


def register_nuvem_acu(app):
    from flask import request, jsonify
    nv = NuvemAcu()
    if nv.no_sinal not in SA.OUVINTES:
        SA.OUVINTES.append(nv.no_sinal)
    if isinstance(getattr(SA, 'OUVINTES_RES', None), list) and nv.no_res not in SA.OUVINTES_RES:
        SA.OUVINTES_RES.append(nv.no_res)
    threading.Thread(target=nv.vigia, daemon=True).start()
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

    def pessoa_ok(v):
        v = str(v or '').strip()
        return v if __import__('re').match(r'^[A-Za-z0-9_-]{3,40}$', v) else ''

    @app.route('/api/sala-acu/tg/status', methods=['GET'])
    def _sacu_tg_status():   # V2.1
        p = pessoa_ok(request.args.get('pessoa'))
        if not p:
            return jsonify({'ok': False, 'erro': 'conta invalida'}), 400
        con, mem = nv.membro(p, forca=request.args.get('forca') == '1')
        c = nv.tg_cfg()
        return jsonify({'ok': True, 'conectado': con, 'membro': mem, 'exige': nv.exige_tg(), 'grupo': c.get('link') or 'https://t.me/+L2KWWwhEcrIxMTMx'})

    def sala_viva():
        a = nv.kv.jget(SA.P + 'agora', None)
        return bool(a) and time.time() - float(a.get('t') or 0) < 60

    @app.route('/api/nuvem-acu/ligar', methods=['POST'])
    def _nacu_ligar():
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
        if nv.exige_tg():   # V2.1: precisa estar no grupo do Telegram da sala
            p = pessoa_ok(d.get('pessoa'))
            con, mem = nv.membro(p, forca=True) if p else (False, False)
            if not mem:
                return jsonify({'ok': False, 'erro': 'entre no grupo do Telegram da Alpha Colheita para ligar o robô (botão do Telegram na página)', 'tg': True}), 403
        if not sala_viva():
            return jsonify({'ok': False, 'erro': 'a sala está sem sinal agora (servidor reiniciando?); tente de novo em 1 minuto'}), 503
        conta = str(d['conta'])
        cf = d.get('cfg') or {}
        with nv.trava(conta):
            u = nv.cfg(conta)
            if u.get('aberto'):
                return jsonify({'ok': False, 'erro': 'ainda tem uma entrada aberta; espere alguns segundos'}), 400
            ent = round(num(cf.get('ent'), 1, 1, 2000), 2)
            gm = int(num(cf.get('gm'), 2, 0, 3))
            cic = int(num(cf.get('cic'), 0, 0, 10))
            pulo = int(num(cf.get('pulo'), 0, 0, 10))
            teto = int(num(cf.get('teto'), 0, 0, 100))
            u.update({'conta': conta, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'], 'parado': '', 't_lig': int(time.time()),
                      'ent': ent, 'meta': round(num(cf.get('meta'), 5, 0.01, 100000), 2), 'stop': round(num(cf.get('stop'), 70, 1, 100000), 2),
                      'deg': round(num(cf.get('deg'), 0, 0, 100000), 2), 'gm': gm, 'cic': cic if cic in (0, 1, 2, 3, 4, 6, 10) else 0,
                      'pulo': pulo if pulo in (0, 1, 2, 3, 5, 10) else 0, 'gr': int(num(cf.get('gr'), -1, -1, 3)), 'espL': int(num(cf.get('espL'), 0, 0, 3)),
                      'teto': teto if teto in (0, 10, 20, 50, 100) else 0, 'dgm': 1 if str(cf.get('dgm')) in ('1', 'ultimo') else 0, 'sess': sess_nova(), 'aberto': None, 'v': VERSAO})   # DEGRAU-ULTIMO-V1
            if u['stop'] < ent:
                return jsonify({'ok': False, 'erro': 'o stop precisa ser maior que a entrada'}), 400
            nv.salva(conta, u)
            nv.liga(conta, True)
            ag = nv.kv.jget(SA.P + 'agora', {}) or {}
            nv.ult[conta] = (ag.get('sinal') or {}).get('id')   # não entra num sinal que já estava andando
            L = nv.lista()
            if conta not in L:
                L.append(conta)
                nv.kv.jset(K_LISTA, L)
        risco = sum(niveis(ent * ganho(), gm))
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '☁ ROBÔ LIGADO NA NUVEM · conta %s · entrada %s · %s%s%s%s%s%s · meta %s · stop %s%s · risco do ciclo %s' % (
            info['tipo'].upper(), f2(ent), ['só entrada', 'até G1', 'até G2', 'até G3'][gm], ' · recupera em %d ciclo(s)' % u['cic'] if u['cic'] else '',
            (' · gales na recuperação: ' + ['sem gale', 'até G1', 'até G2', 'até G3'][u['gr']]) if u['cic'] and u['gr'] >= 0 else '',
            ' · espera %d LOSS da sala' % u['espL'] if u['cic'] and u['espL'] else '', ' · pula %d' % u['pulo'] if u['pulo'] else '',
            ' · teto %d×' % u['teto'] if u['teto'] else '', f2(u['meta']), f2(u['stop']), (' · degrau %s%s' % (f2(u['deg']), ' (trava só antes do último gale)' if u.get('dgm') else '')) if u['deg'] else '', f2(risco))})
        return jsonify({'ok': True, 'cfg': publico(u)})

    @app.route('/api/nuvem-acu/desligar', methods=['POST'])
    def _nacu_desligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        if nv.ligado(conta):
            u = nv.cfg(conta)
            nv.para(conta, '■ Desligado por você. Sessão: %s' % f2(((u.get('sess') or {}).get('pl')) or 0))
        return jsonify({'ok': True})

    @app.route('/api/nuvem-acu/zerar', methods=['POST'])
    def _nacu_zerar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        if nv.ligado(conta):
            return jsonify({'ok': False, 'erro': 'desligue o robô antes de zerar'}), 400
        with nv.trava(conta):
            u = nv.cfg(conta)
            u['sess'] = sess_nova()
            u['parado'] = ''
            nv.salva(conta, u)
            nv.kv.jset(P + 'ops:' + conta, [], ex=86400 * 30)
        return jsonify({'ok': True})

    @app.route('/api/nuvem-acu/estado', methods=['POST'])
    def _nacu_estado():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        u = nv.cfg(conta)
        if u:
            u['ligado'] = nv.ligado(conta)
        r = jsonify({'ok': True, 'versao': VERSAO, 'cfg': publico(u) if u else None, 'ops': (nv.kv.jget(P + 'ops:' + conta, []) or [])[:80],
                     'sala': sala_viva(), 'saldo': info.get('saldo'), 'tipo': info.get('tipo'), 'ganho': round(ganho(), 4), 'gmax': SA.GMAX})
        r.headers['Cache-Control'] = 'no-store'
        return r

    @app.route('/api/admin/nuvem-acu', methods=['GET'])
    def _nacu_admin():
        s = os.environ.get('ADMIN_SENHA', '')
        if not s or request.headers.get('X-Admin-Token') != s:
            return jsonify({'ok': False}), 403
        out = []
        for conta in nv.lista():
            u = nv.cfg(conta)
            ss = u.get('sess') or {}
            ops = [o for o in (nv.kv.jget(P + 'ops:' + conta, []) or []) if o.get('atr') is not None][:50]
            out.append({'conta': conta[:3] + '…' + conta[-3:], 'tipo': u.get('tipo'), 'ligado': nv.ligado(conta), 'parado': u.get('parado'), 'pl': ss.get('pl'),
                        'n': ss.get('n'), 'w': ss.get('w'), 'l': ss.get('l'), 'tick_certo': sum(1 for o in ops if o['atr'] == 0), 'tick_fora': sum(1 for o in ops if o['atr'] != 0)})
        return jsonify({'ok': True, 'versao': VERSAO, 'motor_aqui': nv.motor, 'pessoas': out})

    register_admin_acu(app, nv)   # ADMIN-ACU-V1
    log('%s registrada' % VERSAO)
    return nv
