# -*- coding: utf-8 -*-
"""NUVEM-GUARDIAO-V1 — Alpha Guardião: um robô na nuvem que faz rodízio entre as salas da Sala Precisão.

- Escuta os sinais das salas (sala_precisao.HOOKS) e entra no PRIMEIRO sinal que aparecer nas salas marcadas,
  uma operação por vez (os outros sinais são ignorados enquanto um ciclo está aberto). Os gales seguem a sala.
- Recuperação parcelada: um ciclo perdido vira uma dívida dividida em N parcelas; cada sinal seguinte (em qualquer sala)
  tenta recuperar só uma parcela + o lucro da entrada.
- Guardião: teto por entrada (% da banca: se a recuperação pedir mais, assume a perda e volta à entrada inicial),
  pausa depois de um ciclo perdido, limite de ciclos perdidos no dia (desliga até amanhã), trava em degraus
  (a cada +$X guarda 50% do pico), trava de lucro (% da meta), meta, limite de perda estrito, quantos sinais fazer,
  começar só depois de N LOSS da sala, modo sombra (só entra de verdade depois de N WIN/LOSS da sala) e agenda.
- Conta demo e real são robôs independentes (a chave é a conta da Deriv). Conta real exige plano.
Rotas: POST /api/nuvem-guardiao/ligar|desligar|estado|limpar|acesso {token, conta[, cfg]}
       GET  /api/admin/guardiao/diag (X-Admin-Token)
"""
import os, re, math, time, queue, hashlib, threading
from datetime import datetime, timedelta, timezone

try:
    from nuvem_digitos import KV, Conexao, contas_do_token, _nivel_plano, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, Conexao, contas_do_token, _nivel_plano, log as _log   # noqa
import sala_precisao as SP
import nuvem_precisao as NP

VERSAO = 'NUVEM-GUARDIAO-V2.6'   # V2.6: rodizio por sala quente, opcional (GUARDIAO-QUENTE-V1) · V2.5: Sala do Acumulador no rodizio (GUARDIAO-ACU-V1) · V2.4: trava em degraus com % do pico e 'so antes do ultimo gale' (GUARDIAO-DEGRAU-PCT-V1) · V2.3: DESENCONTRAR DA SALA (opcional): entra 1 tick depois do sinal e faz os próprios gales tick a tick, pelo resultado do próprio contrato · V2.2: trava em degraus estrita (não entra se a perda daquela entrada levaria o lucro abaixo do garantido) · V2.1: painel do Guardião no admin · V2: Par/Ímpar no rodízio, sombra por entrada (SG) ou sinal inteiro e por sala, só Over/só Under, pular N sinais e esperar N LOSS da sala antes de recuperar, gales na recuperação
P = 'nuvem_gd:'
BRT = timezone(timedelta(hours=-3))
FILAS = ['pi', 'ou', 'o3', 'o4', 'sd', 'df']
NOME = {'pi': 'Par / Ímpar', 'ou': 'Over 2 · Under 7', 'o3': 'Over 3 · Under 6', 'o4': 'Over 4 · Under 5', 'sd': 'Sobe / Desce', 'df': 'Differs'}
PM0 = dict(NP.PM0, pi=0.83)
PM_LIM = dict(NP.PM_LIM, pi=(0.5, 1.0))
GTOP = dict(NP.GTOP, pi=3)
r2, ceil2, f2 = NP.r2, NP.ceil2, NP.f2
# GUARDIAO-ACU-V1: Sala do Acumulador no rodizio (so entrada + gales proprios; nunca recupera divida; ciclo perdido = perda assumida ou divida paga nas salas de digitos)
try:
    import sala_acumulador as SA
except Exception:   # pragma: no cover
    try:
        from backend import sala_acumulador as SA   # noqa
    except Exception:
        SA = None
ACU_G = float(getattr(SA, 'G', 0.03))
ACU_N = int(getattr(SA, 'N', 5))
PM_ACU = (math.pow(1 + ACU_G, ACU_N) - 1) * 0.97   # take profit com folga (igual ao robo da sala)
FILAS.append('acu')
NOME['acu'] = 'Acumulador'
PM0['acu'], PM_LIM['acu'], GTOP['acu'] = PM_ACU, (0.0, 9.9), 3
ACU_EV = P + 'acu_ev'


def acu_ligada(kv):
    try:
        a = kv.jget('sala_acu:agora') or {}
        return bool(a) and time.time() - float(a.get('t') or 0) < 30
    except Exception:
        return False


def liga_acumulador(nv):
    """o motor da sala do Acumulador roda no servidor principal e o Guardiao no servico das salas:
    o sinal vai por uma fila no Redis (principal empurra, o Guardiao le com blpop)"""
    if SA is None:
        return False
    import json as _json

    def empurra(ev):
        try:
            r = nv.kv._r
            if r is None:
                return
            r.rpush(ACU_EV, _json.dumps(ev))
            r.ltrim(ACU_EV, -30, -1)
            r.expire(ACU_EV, 90)
        except Exception as e:
            log('acu empurra', e)

    def no_sinal(s):
        empurra({'ev': 'entra', 'tipo': 'acu', 'k': 'acu:%s' % s.get('id'), 'g': int(s.get('lvl') or 0), 'sym': s.get('mk') or getattr(SA, 'MK', '1HZ25V'),
                 'lado': 'ACU', 'gmax': int(getattr(SA, 'GMAX', 2)), 't': time.time()})

    def no_res(x):
        empurra({'ev': 'res', 'tipo': 'acu', 'k': 'acu:%s' % x.get('id'), 'g': int(x.get('lvl') or 0), 'ok': bool(x.get('win')), 'fim': bool(x.get('fim')),
                 'sym': x.get('mk'), 'lado': 'ACU', 't': time.time()})
    no_sinal._gd = no_res._gd = True
    if not any(getattr(f, '_gd', False) for f in SA.OUVINTES):
        SA.OUVINTES.append(no_sinal)
    if not any(getattr(f, '_gd', False) for f in SA.OUVINTES_RES):
        SA.OUVINTES_RES.append(no_res)
    return True


def contrato(fila, lado):
    if fila == 'pi':   # V2: Par/Ímpar (sala de sinais do Alpha Sinais VIP)
        return ('DIGITEVEN' if str(lado).upper() == 'PAR' else 'DIGITODD'), None
    return NP.contrato(fila, lado)


def som_ok(u):   # V2: estado do modo sombra (formato novo)
    s = u.get('som')
    if not isinstance(s, dict) or not isinstance(s.get('cnt'), dict):
        s = u['som'] = {'cnt': {}, 'arm': [], 'ks': []}
    return s


def som_chave(u, fila):
    return fila if u.get('somE') == 'sala' else '*'


def som_liberado(u, fila):
    if not int(u.get('somN') or 0):
        return True
    return som_chave(u, fila) in (som_ok(u).get('arm') or [])



def log(*a):
    _log('[Guardiao]', *a)


def hoje():
    return datetime.now(BRT).strftime('%Y-%m-%d')


def min_agora():
    d = datetime.now(BRT)
    return d.hour * 60 + d.minute


def le_agenda(txt):
    """'09:00-12:00, 19:00-23:00' -> [[540, 720], [1140, 1380]] · vazio = livre"""
    out = []
    for a, b, c, d in re.findall(r'(\d{1,2})(?::(\d{2}))?\s*[-–a]\s*(\d{1,2})(?::(\d{2}))?', str(txt or '')):
        i, f = int(a) * 60 + int(b or 0), int(c) * 60 + int(d or 0)
        if 0 <= i < 1440 and 0 < f <= 1440 and i != f:
            out.append([i, f])
    return out[:6]


def na_agenda(ag, m=None):
    if not ag:
        return True
    m = min_agora() if m is None else m
    for i, f in ag:
        if (i < f and i <= m < f) or (i > f and (m >= i or m < f)):
            return True
    return False


def hm(m):
    m = int(m) % 1440
    return '%02d:%02d' % (m // 60, m % 60)


def prox_janela(ag):
    m = min_agora()
    ini = sorted(i for i, f in ag)
    for i in ini:
        if i > m:
            return hm(i)
    return hm(ini[0]) if ini else ''


def extrato(conta, tipo, p, pl):   # Extrato do admin (tabela operacoes do Supabase), ferramenta 'guardiao'
    def vai():
        try:
            from nuvem_digitos import _nop_cliente, _nop_pct, _nop_supa
        except Exception:
            from backend.nuvem_digitos import _nop_cliente, _nop_pct, _nop_supa   # noqa
        for i in range(3):
            try:
                cli = _nop_cliente(conta) or {}
                bot = cli.get('bot_name') or 'sem bot'
                real = str(tipo) == 'real'
                st, lu = r2(float(p.get('stake') or 0)), r2(float(pl or 0))
                L = {'contract_id': str(p.get('cid')), 'deriv_id': conta, 'cliente_id': cli.get('id'), 'bot_name': bot, 'ferramenta': 'guardiao',
                     'conta': 'real' if real else 'demo', 'stake': st, 'lucro': lu, 'resultado': 'won' if lu > 0 else 'lost',
                     'symbol': str(p.get('sym') or '')[:30], 'tipo': ('%s %s' % (p.get('fila') or '', p.get('lado') or ''))[:30],
                     'markup_usd': round(st * _nop_pct(bot) / 100, 4) if real else 0}
                _nop_supa('operacoes?on_conflict=contract_id', 'POST', [L], {'Prefer': 'resolution=ignore-duplicates,return=minimal'})
                return
            except Exception as e:
                log('extrato', str(e)[:150])
                time.sleep(3 + i * 5)
    threading.Thread(target=vai, daemon=True).start()


PI = {'pid': None, 'pend': {}, 'ult': None, 'ok': False}


def pi_ligada(kv):
    try:
        if kv.get('sala_dig:on') not in ('1', 'true', 'True'):
            return False
        lv = kv.jget('sala_dig:live') or {}
        return time.time() - float(lv.get('tp') or 0) < 25
    except Exception:
        return False


def liga_par_impar(nv):
    """V2: a sala de Par/Ímpar (sala_digitos) não tem HOOKS: embrulha o on_tick dela (como o robô Sinais VIP faz)
    e transforma o tick em eventos iguais aos das salas Precisão: 'entra' quando falta 1 tick para o resultado
    (o mesmo momento em que o Sinais VIP compra) e 'res' no tick que decide."""
    try:
        import sala_digitos as SD
    except Exception:
        try:
            from backend import sala_digitos as SD   # noqa
        except Exception as e:
            log('Par/Ímpar: sala não encontrada', e)
            return False
    orig = SD.Sala.on_tick
    if getattr(orig, '_guardiao', False):
        return True

    def on_tick(self, sym, d, ep, _o=orig):
        r = _o(self, sym, d, ep)
        try:
            PI['pid'] = os.getpid()
            pend = PI['pend'].pop(sym, None)
            if pend is not None:
                k, g, lado, gm = pend
                ok = (('PAR' if int(d) % 2 == 0 else 'IMPAR') == lado)
                nv.evento({'ev': 'res', 'tipo': 'pi', 'k': k, 'g': g, 'ok': ok, 'fim': bool(ok or g >= gm), 'sym': sym, 'lado': lado, 'd': int(d), 't': time.time()})
            st = self.st or {}
            if st.get('fase') == 'entrada' and st.get('falta') == 1 and st.get('sym') == sym:
                k = 'pi:%s:%s:%s' % (sym, st.get('k'), int(st.get('t_conf') or 0))
                g = int(st.get('passo') or 0)
                if PI['ult'] != (k, g):
                    PI['ult'] = (k, g)
                    gm = int((self.cfg or {}).get('gales', 3))
                    lado = 'PAR' if st.get('lado') == 'PAR' else 'IMPAR'
                    PI['pend'][sym] = (k, g, lado, gm)
                    nv.evento({'ev': 'entra', 'tipo': 'pi', 'k': k, 'g': g, 'sym': sym, 'lado': lado, 'gmax': gm, 't': time.time()})
        except Exception as e:
            log('par/impar', e)
        return r
    on_tick._guardiao = True
    on_tick._nuvem = getattr(orig, '_nuvem', False)
    SD.Sala.on_tick = on_tick
    PI['ok'] = True
    log('Par/Ímpar ligado no rodízio (motor da sala de sinais VIP)')
    return True


def piso_degrau(u):
    D = float(u.get('degrau') or 0)
    pico = float((u.get('sessao') or {}).get('pico') or 0)
    if D <= 0 or pico < D - 1e-9:
        return 0.0
    dp = int(u.get('dgp') or 0)   # GUARDIAO-DEGRAU-PCT-V1: com %, a partir de D guarda essa % do maior lucro e vai subindo junto
    if dp > 0:
        return r2(math.floor(pico * dp + 1e-6) / 100.0)
    return r2(math.floor(pico / D + 1e-9) * D * 0.5)


def degrau_barra(u, Pl, st, ult, novo):
    """GUARDIAO-DEGRAU-PCT-V1 · True = a trava em degraus nao deixa esta entrada
    dgm=0: toda entrada (SG, gale, parcela) confere: Pl - st >= piso
    dgm=1: so o ULTIMO gale do ciclo confere o piso; antes dele o gale so entra se o lucro cobrir (Pl - st >= 0);
           num sinal novo para se o lucro ja voltou ao guardado"""
    pz = piso_degrau(u)
    if pz <= 0:
        return False
    if not int(u.get('dgm') or 0) or ult:
        return Pl - st < pz - 1e-9
    return Pl - st < -1e-9 or (novo and Pl <= pz + 1e-9)


def banca(u):
    s = u.get('sessao') or {}
    return float(u.get('saldo_ini') or 0) + float(s.get('pl') or 0)


def teto(u):
    tp = float(u.get('teto_pct') or 0)
    b = banca(u)
    return r2(b * tp / 100.0) if tp > 0 and b > 0 else 0.0


class Trabalhador(NP.Trabalhador):
    """compras + conferência de uma conta (mesma fila/ligação do robô da Sala Precisão)"""

    def perdeu_entrada(self, job, motivo):
        self.nv.op_log(self.conta, {'t': int(time.time()), 'aviso': motivo})
        with self.nv.trava(self.conta):
            u = self.nv.cfg(self.conta)
            cc = u.get('ciclo') or {}
            if cc.get('k') == job['k'] and cc.get('g') == job['g'] and cc.get('aberto'):
                self.nv.fecha_sem_compra(u, self.conta, cc)
                self.nv.salva(self.conta, u)

    def compra(self, u, job):
        if not self.nv.ligado(self.conta):
            return
        cc0 = u.get('ciclo') or {}
        if cc0.get('k') != job['k'] or cc0.get('g') != job['g'] or not cc0.get('aberto'):
            return self.nv.op_log(self.conta, {'t': int(time.time()), 'aviso': '%s cancelado: a sala já tinha seguido.' % ('O SG' if not job['g'] else 'O G%d' % job['g'])})
        if job.get('adiar'):   # V2.3: desencontrado da sala -> compra um tick depois do sinal
            time.sleep(max(0.0, min(3.0, float(job['t']) - time.time())))
        lim = 0.8 if str(job['sym']).startswith('1HZ') else 1.7
        if time.time() - job['t'] > lim:
            return self.perdeu_entrada(job, '%s perdida: o servidor atrasou (o tick já tinha passado)' % ('Entrada' if not job['g'] else 'G%d' % job['g']))
        if job['fila'] == 'acu':   # GUARDIAO-ACU-V1: Accumulator com take profit (vende sozinho no tick do alvo)
            par = {'contract_type': 'ACCU', 'amount': job['stake'], 'basis': 'stake', 'currency': u.get('moeda') or 'USD', 'growth_rate': ACU_G}
            tpv = math.floor(float(job['stake']) * PM_ACU * 100 + 1e-6) / 100.0
            if tpv >= 0.01:
                par['limit_order'] = {'take_profit': tpv}
        else:
            ct, bar = contrato(job['fila'], job['lado'])
            par = {'contract_type': ct, 'amount': job['stake'], 'basis': 'stake', 'currency': u.get('moeda') or 'USD', 'duration': 1, 'duration_unit': 't'}
            if bar is not None:
                par['barrier'] = bar
        par[self.c.symkey] = job['sym']
        r = self.c.req({'buy': 1, 'price': job['stake'], 'parameters': par}, 6)
        msg = ((r.get('error') or {}).get('message') or '')
        if r.get('error') and ('symbol' in msg.lower() or 'Properties not allowed' in msg or 'validation' in msg.lower()):
            par.pop(self.c.symkey, None)
            self.c.symkey = 'symbol' if self.c.symkey == 'underlying_symbol' else 'underlying_symbol'
            par[self.c.symkey] = job['sym']
            r = self.c.req({'buy': 1, 'price': job['stake'], 'parameters': par}, 6)
            msg = ((r.get('error') or {}).get('message') or '')
        if r.get('error'):
            self.perdeu_entrada(job, 'A Deriv recusou a entrada: ' + msg[:120])
            with self.nv.trava(self.conta):
                u = self.nv.cfg(self.conta)
                u['erros'] = int(u.get('erros') or 0) + 1
                self.nv.salva(self.conta, u)
            if u['erros'] >= 3 or 'balance' in msg.lower() or 'insufficient' in msg.lower():
                self.nv.para(self.conta, 'PARADO: a Deriv recusou (%s)' % msg[:90])
            return
        b = r.get('buy') or {}
        with self.nv.trava(self.conta):
            u = self.nv.cfg(self.conta)
            u['erros'] = 0
            try:
                if job['fila'] == 'acu':
                    raise ValueError('acu')   # GUARDIAO-ACU-V1: pagamento fixo pelo take profit
                pm = float(b.get('payout')) / float(b.get('buy_price')) - 1
                lo, hi = PM_LIM[job['fila']]
                if lo < pm < hi:
                    u.setdefault('pm', {})[job['fila']] = pm
            except Exception:
                pass
            cc1 = u.get('ciclo') or {}
            if cc1.get('k') == job['k'] and cc1.get('g') == job['g']:
                cc1['comprou'] = job['g']
            u.setdefault('abertos', []).append({'cid': b.get('contract_id'), 'stake': float(b.get('buy_price') or job['stake']), 'g': job['g'], 'k': job['k'],
                                                'fila': job['fila'], 'sym': job['sym'], 'lado': job['lado'], 'tag': job.get('tag') or '', 't': int(time.time())})
            self.nv.salva(self.conta, u)

    def confere(self):
        u = self.nv.cfg(self.conta)
        ab = u.get('abertos') or []
        ab = u.get('abertos') or []
        fechados = []
        for p in list(ab):
            if time.time() - p['t'] < 1.5:
                continue
            r = self.c.req({'proposal_open_contract': 1, 'contract_id': p['cid']}, 6)
            q = r.get('proposal_open_contract') or {}
            if r.get('error'):
                if time.time() - p['t'] > 600:
                    fechados.append((p, None))
                continue
            if q.get('is_sold') or q.get('status') in ('won', 'lost', 'sold'):
                fechados.append((p, r2(float(q.get('profit') or 0))))
        if not fechados and not u.get('pararCiclo') and not u.get('avp'):
            return
        parar = None
        with self.nv.trava(self.conta):
            u = self.nv.cfg(self.conta)
            if not u:
                return
            ids = {f[0]['cid'] for f in fechados}
            u['abertos'] = [p for p in (u.get('abertos') or []) if p['cid'] not in ids]
            s = u.setdefault('sessao', {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'sinais': 0, 'pico': 0.0, 'maxst': 0.0})
            for p, pl in fechados:
                if pl is None or not self.nv.kv.setnx(P + 'contou:%s' % p['cid'], '1', 86400 * 3):
                    continue
                s['pl'], s['n'] = r2(s['pl'] + pl), s['n'] + 1
                s['w' if pl > 0 else 'l'] += 1
                p0 = r2(float(s.get('pico') or 0))
                s['pico'] = max(p0, s['pl'])
                self.nv.op_log(self.conta, {'t': int(time.time()), 'fila': p.get('fila'), 'sym': p['sym'], 'lado': '%s · %s' % (NOME.get(p.get('fila'), ''), p['lado']),
                                            'g': p['g'], 'stake': p['stake'], 'pl': pl, 'cid': p['cid'], 'tag': p.get('tag') or ''})
                if p.get('cid'):
                    extrato(str(u.get('conta') or self.conta.split(':')[0]), u.get('tipo'), p, pl)
                self.nv.diario(p.get('fila'), u.get('tipo') == 'real', pl)
                if p.get('fila') == 'acu':
                    self.nv.acu_res(u, self.conta, p, pl)   # GUARDIAO-ACU-V1
                elif u.get('des'):
                    self.nv.des_res(u, self.conta, p, pl)   # V2.3
                D = float(u.get('degrau') or 0)
                if D > 0 and math.floor(s['pico'] / D + 1e-9) > math.floor(p0 / D + 1e-9):
                    self.nv.op_log(self.conta, {'t': int(time.time()), 'aviso': '🔒 Degrau: o lucro passou de %s · o Guardião garante %s' % (f2(math.floor(s['pico'] / D + 1e-9) * D), f2(piso_degrau(u)))})
                tv, tp = int(u.get('trava') or 0), float(u.get('tp') or 0)
                if tv and tp > 0 and not u.get('travaOn') and s['pl'] >= max(tp * tv / 100.0, float(u.get('base') or 0.35)) - 1e-9:
                    u['travaOn'] = True
                    self.nv.op_log(self.conta, {'t': int(time.time()), 'aviso': '🔒 Trava de lucro ligada (passou de %d%% da meta): se vier um LOSS, o robô para e segura o lucro.' % tv})
            if u.get('avp'):   # avisos do ciclo que esperavam o resultado do último contrato
                ks = {p.get('k') for p in (u.get('abertos') or [])}
                fica = []
                for a in (u.get('avp') or []):
                    if a.get('k') in ks and time.time() - float(a.get('t') or 0) < 120:
                        fica.append(a)
                    else:
                        self.nv.op_log(self.conta, dict(a['reg'], t=int(time.time())))
                u['avp'] = fica
            cc = u.get('ciclo') or {}
            livre = not u['abertos'] and not cc.get('aberto')
            if livre:
                tp, sl, mx = float(u.get('tp') or 0), float(u.get('sl') or 0), int(u.get('nsin') or 0)
                pz = piso_degrau(u)
                if tp > 0 and s['pl'] >= tp - 1e-9 and not float(u.get('div') or 0):
                    parar = '🎯 META ATINGIDA: %s' % f2(s['pl'])
                elif sl > 0 and -s['pl'] >= sl - 1e-9:
                    parar = '⛔ LIMITE DE PERDA ATINGIDO · resultado %s' % f2(s['pl'])
                elif pz > 0 and s['pl'] < pz - 1e-9:
                    parar = '🔒 TRAVA EM DEGRAUS: o lucro voltou abaixo do garantido (%s) · resultado %s' % (f2(pz), f2(s['pl']))
                elif u.get('pararCiclo'):
                    parar = u.pop('pararCiclo') + ' · resultado %s' % f2(s['pl'])
                elif mx > 0 and int(s.get('sinais') or 0) >= mx and not float(u.get('div') or 0):
                    parar = '✔ FEZ OS %d SINAIS QUE VOCÊ PEDIU · resultado %s' % (mx, f2(s['pl']))
            self.nv.salva(self.conta, u)
        if parar and self.nv.ligado(self.conta):
            self.nv.para(self.conta, parar)


class NuvemGuardiao(object):
    seq_loss = NP.Nuvem.seq_loss   # mesma leitura da sequência W/L das salas que o robô da Sala Precisão usa

    def lado_ok(self, u, fila, lado):   # V2: só Over / só Under nas salas Over/Under
        ld = u.get('lado') or 'os2'
        if ld == 'os2' or fila not in ('ou', 'o3', 'o4'):
            return True
        return (ld == 'over') == ('OVER' in str(lado or ''))

    def res_dia(self, fila, d):   # V2: Par/Ímpar lê o dia da sala de sinais VIP (com cache)
        if fila == 'acu':   # GUARDIAO-ACU-V1: ciclos da sala do Acumulador (mais novo primeiro)
            c = getattr(self, '_acc', {}).get(d)
            if c and time.time() - c[0] < 20:
                return c[1]
            r = ''.join('W' if x.get('win') else 'L' for x in (self.kv.jget('sala_acu:dia:' + d) or []) if x.get('fim'))
            if not hasattr(self, '_acc'):
                self._acc = {}
            self._acc[d] = (time.time(), r)
            return r
        if fila != 'pi':
            return NP.Nuvem.res_dia(self, fila, d)
        c = getattr(self, '_pic', {}).get(d)
        if c and time.time() - c[0] < 20:
            return c[1]
        h = self.kv.jget('sala_dig:dia:' + d) or {}
        r = ''.join('W' if x.get('res') == 'win' else 'L' for x in (h.get('ciclos') or []) if x.get('res') in ('win', 'loss'))
        h = None
        if not hasattr(self, '_pic'):
            self._pic = {}
        self._pic[d] = (time.time(), r)
        return r

    def __init__(self, sala):
        self.sala, self.kv = sala, KV()
        self.trab, self.lock, self.locks = {}, threading.Lock(), {}

    # ---------- estado no Redis ----------
    def lista(self):
        return self.kv.jget(P + 'lista', []) or []

    def trava(self, conta):
        with self.lock:
            return self.locks.setdefault(conta, threading.RLock())

    def cfg(self, conta):
        return self.kv.jget(P + 'u:' + conta) or {}

    def salva(self, conta, u):
        self.kv.jset(P + 'u:' + conta, {k: v for k, v in u.items() if k != 'ligado'}, ex=86400 * 30)

    def ligado(self, conta):
        return self.kv.get(P + 'on:' + conta) == '1'

    def liga(self, conta, on):
        self.kv.set(P + 'on:' + conta, '1' if on else '0')

    def op_log(self, conta, reg):
        k = P + 'ops:' + conta
        L = self.kv.jget(k, []) or []
        L.insert(0, reg)
        self.kv.jset(k, L[:300], ex=86400 * 30)

    def para(self, conta, motivo):
        motivo = str(motivo).replace('Alpha Sinais Precisão', 'Alpha Guardião')
        self.liga(conta, False)
        with self.trava(conta):
            u = self.cfg(conta)
            u['parado'], u['t_parou'] = motivo, int(time.time())
            self.salva(conta, u)
        self.op_log(conta, {'t': int(time.time()), 'aviso': motivo})
        log('%s…%s parado: %s' % (conta[:3], conta[-6:], motivo))

    def diario(self, fila, real, pl):
        try:
            k = P + 'diario:' + hoje()
            with self.lock:
                D = self.kv.jget(k, {}) or {}
                x = D.setdefault('%s|%s' % (fila, 'real' if real else 'demo'), {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0})
                x['pl'] = round(float(x['pl']) + float(pl), 2)
                x['n'] += 1
                x['w' if pl > 0 else 'l'] += 1
                self.kv.jset(k, D, ex=86400 * 400)
        except Exception as e:
            log('diario', e)

    def trabalhador(self, conta):
        t = self.trab.get(conta)
        if t is None or not t.vivo:
            t = self.trab[conta] = Trabalhador(self, conta)
        return t

    def avisa(self, u, conta, k, reg):   # aviso do ciclo: entra no registro depois do resultado do último contrato
        if any(p.get('k') == k for p in (u.get('abertos') or [])):
            u.setdefault('avp', []).append({'k': k, 'reg': reg, 't': time.time()})
        else:
            self.op_log(conta, reg)

    def stake(self, u, fila, perda, alvo):
        base = float(u.get('base') or 0.35)
        if fila == 'acu':
            base = max(1.0, base)   # GUARDIAO-ACU-V1: a Deriv pede no minimo $1 no Accumulator
        if perda <= 0 and alvo <= 0:
            return r2(base)
        pm = float((u.get('pm') or {}).get(fila) or PM0[fila])
        return max(0.35, ceil2((perda + alvo + base * pm) / pm))

    def dia_ok(self, u):
        if u.get('dia') != hoje():
            u['dia'], u['cicd'] = hoje(), 0

    # ---------- ciclo ----------
    def ganhou(self, u, conta, cc):
        div = float(u.get('div') or 0)
        alvo = float(cc.get('alvo') or 0)
        txt = None
        if alvo > 0 and div > 0:
            div = r2(max(0.0, div - alvo))
            u['parc'] = max(0, int(u.get('parc') or 0) - 1)
            if div <= 0.005 or u['parc'] <= 0:
                div, u['parc'] = 0.0, 0
                txt = '✅ Recuperação concluída: a dívida foi paga.'
            else:
                txt = '✅ Parcela paga · falta %s em %d parcela(s)' % (f2(div).replace('+', ''), u['parc'])
        u['div'] = div
        u['ciclo'] = {}
        if self.som_fim(u, cc.get('fila')):
            txt = (txt + ' ' if txt else '') + '👻 Volta ao modo sombra: espera o próximo hit da sala.'
        if txt:
            self.avisa(u, conta, cc.get('k'), {'t': int(time.time()), 'aviso': txt})

    def perdeu(self, u, conta, cc, assumido=None):
        """ciclo perdido · assumido = texto quando o teto não deixou continuar (a perda fica assumida, sem perseguir)"""
        self.dia_ok(u)
        perda = r2(float(cc.get('perda') or 0))
        Pn = max(1, int(u.get('P') or 1))
        if not assumido and cc.get('fila') == 'acu' and u.get('acuP') != 'div':   # GUARDIAO-ACU-V1
            assumido = '❌ Ciclo perdido no Acumulador (−$%.2f) · perda assumida, sem recuperar (igual a sala) · volta à entrada normal' % perda
        elif not assumido and cc.get('fila') == 'acu':
            Pn = max(1, Pn)
        if assumido:
            u['div'], u['parc'], u['parcTot'] = 0.0, 0, 0
            txt = assumido
        else:
            u['div'] = r2(float(u.get('div') or 0) + perda)
            u['parc'] = u['parcTot'] = Pn
            txt = '❌ Ciclo perdido em %s (−$%.2f) · ' % (NOME.get(cc.get('fila'), cc.get('fila')), perda) + (
                'dívida de $%.2f dividida em %d parcelas de $%.2f' % (u['div'], Pn, u['div'] / Pn) if Pn > 1 else 'recupera $%.2f de uma vez no próximo sinal' % u['div'])
        u['cicd'] = int(u.get('cicd') or 0) + 1
        mx = int(u.get('cicmax') or 0)
        if mx and u['cicd'] >= mx:
            u['pararCiclo'] = '🛡 GUARDIÃO: %d ciclo(s) perdido(s) hoje · desligado até amanhã para proteger a banca' % u['cicd']
        elif int(u.get('pausa') or 0) > 0:
            u['pausa_ate'] = time.time() + int(u['pausa']) * 60
            txt += ' · ⏸ pausa de %d min' % int(u['pausa'])
        u['ciclo'] = {}
        self.som_fim(u, cc.get('fila'))
        u['pul'], u['vl'] = 0, 0   # V2: conta de novo os sinais pulados / LOSS da sala antes de recuperar
        self.avisa(u, conta, cc.get('k'), {'t': int(time.time()), 'aviso': txt})

    def fecha_sem_compra(self, u, conta, cc):
        """a entrada não foi comprada (atraso, recusa): não segue os gales às cegas"""
        if float(cc.get('perda') or 0) > 0:
            cc = dict(cc)
            self.perdeu(u, conta, cc)
        else:
            u['ciclo'] = {}

    def som_fim(self, u, fila):
        """depois de um ciclo real sem dívida: a sala (ou todas) volta para o modo sombra"""
        if not int(u.get('somN') or 0) or float(u.get('div') or 0) > 0:
            return False
        som, ch = som_ok(u), som_chave(u, fila)
        if ch in (som.get('arm') or []):
            som['arm'] = [x for x in som['arm'] if x != ch]
            som['cnt'][ch] = 0
            return True
        return False

    def sombra(self, u, conta, ev):
        """modo sombra: conta os resultados da sala até dar o hit escolhido.
        somM 'entrada' = conta o SG de cada sinal · 'sinal' = conta o sinal inteiro (com os gales que você escolheu)
        somE 'todas' = um contador para todas as salas · 'sala' = cada sala conta o seu e só ela fica liberada"""
        N = int(u.get('somN') or 0)
        if not N:
            return
        som, fila = som_ok(u), ev['tipo']
        ch = som_chave(u, fila)
        if ch in (som.get('arm') or []):
            return
        g, k = int(ev.get('g') or 0), ev.get('k')
        if k in (som.get('ks') or []):
            return
        if u.get('somM') == 'entrada':
            if g != 0:
                return
            r = 'win' if ev['ok'] else 'loss'
        else:
            Gf = min(int(u.get('G') or 0), GTOP.get(fila, 3))
            if ev['ok'] and g <= Gf:
                r = 'win'
            elif (not ev['ok'] and g >= Gf) or ev.get('fim'):
                r = 'loss'
            else:
                return
        som['ks'] = ((som.get('ks') or []) + [k])[-20:]
        c = som['cnt']
        c[ch] = int(c.get(ch) or 0) + 1 if r == (u.get('somT') or 'loss') else 0
        if c[ch] >= N:
            c[ch] = 0
            som['arm'] = (som.get('arm') or []) + [ch]
            oq = 'entrada(s) (SG)' if u.get('somM') == 'entrada' else 'sinal(is) inteiro(s)'
            self.op_log(conta, {'t': int(time.time()), 'aviso': '🎯 Hit da sombra: %s deu %d %s %s seguido(s) · a próxima entrada %s é real' % (
                NOME.get(fila, fila) if ch != '*' else 'a sala', N, (u.get('somT') or 'loss').upper(), oq, ('em ' + NOME.get(fila, fila)) if ch != '*' else 'de qualquer sala')})

    # ---------- eventos da sala ----------
    def evento(self, ev):
        for conta in self.lista():
            if not self.ligado(conta):
                continue
            try:
                with self.trava(conta):
                    self.decide(conta, ev)
            except Exception as e:
                log('decide', conta[-6:], e)

    def decide(self, conta, ev):
        u = self.cfg(conta)
        fila = ev.get('tipo')
        if not u or fila not in (u.get('motores') or []):
            return
        cc = u.get('ciclo') or {}
        s = u.setdefault('sessao', {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'sinais': 0, 'pico': 0.0, 'maxst': 0.0})
        if fila == 'acu':   # GUARDIAO-ACU-V1
            if ev['ev'] == 'res':   # o ciclo do robo segue o proprio contrato; o resultado da sala so conta para sombra / LOSS da sala
                self.sombra(u, conta, ev)
                if float(u.get('div') or 0) > 0 and ev.get('fim') and not ev['ok']:
                    u['vl'] = int(u.get('vl') or 0) + 1
                self.salva(conta, u)
                return
            if cc.get('aberto') and cc.get('fila') == 'acu':
                if cc.get('espera_g') is None or u.get('abertos'):
                    return
                cc['k'] = ev['k']   # o gale do robo vai neste sinal da sala (de qualquer nivel)
                ev = dict(ev, g=int(cc['espera_g']))
            elif int(ev['g']) != 0 or float(u.get('div') or 0) > 0:
                return   # so comeca ciclo no sinal de entrada da sala e nunca usa o acumulador para recuperar divida
        if ev['ev'] == 'res':
            if not (cc.get('aberto') and cc.get('k') == ev['k']):
                if not self.lado_ok(u, fila, ev.get('lado')):
                    return
                self.sombra(u, conta, ev)
                if float(u.get('div') or 0) > 0 and ev.get('fim') and not ev['ok']:
                    u['vl'] = int(u.get('vl') or 0) + 1   # V2: a sala deu LOSS enquanto o robô espera para recuperar
                self.salva(conta, u)
                return
            if u.get('des'):   # V2.3: o ciclo segue o resultado do próprio contrato (tick seguinte), não o da sala
                return
            if cc.get('g') != ev['g']:
                return
            if cc.get('comprou') != ev['g']:
                self.op_log(conta, {'t': int(time.time()), 'aviso': '⚠ %s não foi confirmado pela Deriv a tempo: o robô não fez este passo e não segue os gales deste sinal.' % ('O SG' if not ev['g'] else 'O G%d' % ev['g'])})
                self.fecha_sem_compra(u, conta, cc)
                self.salva(conta, u)
                return
            if ev['ok']:
                self.ganhou(u, conta, cc)
            elif u.get('travaOn'):   # trava de lucro ligada + LOSS: para na hora, sem fazer os gales
                u['ciclo'] = {}
                self.salva(conta, u)
                self.liga(conta, False)
                threading.Thread(target=self.para, args=(conta, '🔒 TRAVA DE LUCRO: perdeu o %s depois de passar de %d%% da meta · parou sem fazer os gales e segurou o lucro' % (
                    'SG' if not ev['g'] else 'G%d' % ev['g'], int(u.get('trava') or 0))), daemon=True).start()
                return
            else:
                cc['perda'] = r2(float(cc.get('perda') or 0) + float(cc.get('ult') or 0))
                if int(ev['g']) >= int(cc.get('gmax') or 0) or ev.get('fim'):
                    self.perdeu(u, conta, cc)
                else:
                    cc['espera_g'] = int(ev['g']) + 1
                    u['ciclo'] = cc
            self.salva(conta, u)
            return
        # ---------- ev == 'entra' ----------
        g = int(ev['g'])
        tt = teto(u)
        if g == 0:
            if cc.get('aberto'):
                if time.time() - float(cc.get('t') or 0) > (300 if cc.get('fila') == 'acu' else 90) and not u.get('abertos'):   # sinal anterior sem resposta: libera (GUARDIAO-ACU-V1: 300 s no acumulador)
                    self.op_log(conta, {'t': int(time.time()), 'aviso': '⚠ O sinal anterior ficou sem resposta da Deriv: liberado para seguir este sinal.'})
                    self.fecha_sem_compra(u, conta, cc)
                    cc = {}
                else:
                    return   # rodízio: um ciclo por vez, os outros sinais passam
            if u.get('pararCiclo') or u.get('abertos'):
                self.salva(conta, u)
                return
            ag = u.get('ag') or []
            if not na_agenda(ag):
                if not u.get('avAg'):
                    u['avAg'] = 1
                    self.salva(conta, u)
                    self.op_log(conta, {'t': int(time.time()), 'aviso': '🕒 Fora da agenda: o Guardião espera e volta às %s' % prox_janela(ag)})
                return
            if u.get('avAg'):
                u['avAg'] = 0
                self.op_log(conta, {'t': int(time.time()), 'aviso': '🕒 Dentro da agenda: o Guardião voltou a operar.'})
            if time.time() < float(u.get('pausa_ate') or 0):
                self.salva(conta, u)
                return
            if not self.lado_ok(u, fila, ev.get('lado')):
                return
            esp = int(u.get('espera') or 0)
            if esp > 0 and self.seq_loss(fila) < esp:
                return
            if not som_liberado(u, fila):
                return
            if int(u.get('qtN') or 0) > 0:   # GUARDIAO-QUENTE-V1: rodizio so nas salas quentes (acima do empate nos ultimos N ciclos)
                qok, qw, qn, qbe = self.quente(u, fila)
                av = u.setdefault('qtAv', {})
                if bool(av.get(fila, True)) != bool(qok):
                    av[fila] = bool(qok)
                    self.op_log(conta, {'t': int(time.time()), 'aviso': ('🔥 %s voltou a ficar quente: %d de %d ciclos (empate %.1f%%) · volta ao rodízio' if qok else
                                                                           '🧊 %s está fria: %d de %d ciclos (empate %.1f%%) · fora do rodízio até esquentar') % (NOME.get(fila, fila), qw, qn, qbe * 100)})
                    self.salva(conta, u)
                if not qok:
                    return
            div = float(u.get('div') or 0)
            if div > 0:   # V2: antes de recuperar: esperar N LOSS da sala e/ou pular N sinais
                rl = int(u.get('recL') or 0)
                if rl and int(u.get('vl') or 0) < rl:
                    if not u.get('avR'):
                        u['avR'] = 1
                        self.salva(conta, u)
                        self.op_log(conta, {'t': int(time.time()), 'aviso': '⏳ Recuperação esperando a sala dar %d LOSS (%d de %d)' % (rl, int(u.get('vl') or 0), rl)})
                    return
                if int(u.get('pul') or 0) < int(u.get('pulo') or 0):
                    u['pul'] = int(u.get('pul') or 0) + 1
                    self.salva(conta, u)
                    self.op_log(conta, {'t': int(time.time()), 'aviso': '⏭ Pulou o sinal %s de %s (pulo %d de %d antes de recuperar)' % (ev['lado'], NOME.get(fila, fila), u['pul'], int(u['pulo']))})
                    return
                u['avR'] = 0
            mx = int(u.get('nsin') or 0)
            if mx > 0 and div <= 0 and int(s.get('sinais') or 0) >= mx:
                return
            if float(u.get('base_pct') or 0) > 0:   # entrada = % da banca de agora
                u['base'] = max(0.35, math.floor(banca(u) * float(u['base_pct']) + 1e-6) / 100.0)
            alvo = r2(div / max(1, int(u.get('parc') or 1))) if div > 0 else 0.0
            st = self.stake(u, fila, 0, alvo)
            if fila == 'acu' and tt > 0 and st > tt + 1e-9:
                return   # GUARDIAO-ACU-V1: a entrada do acumulador ($1) passa do teto: so pula a sala
            if alvo > 0 and tt > 0 and st > tt + 1e-9:
                self.op_log(conta, {'t': int(time.time()), 'aviso': '🛡 Teto de %s: a parcela pediria %s · a dívida de $%.2f fica assumida e o robô volta à entrada inicial.' % (f2(tt).replace('+', ''), f2(st).replace('+', ''), div)})
                u['div'], u['parc'], u['parcTot'], alvo = 0.0, 0, 0, 0.0
                st = self.stake(u, fila, 0, 0)
            if tt > 0 and st > tt + 1e-9:
                self.salva(conta, u)
                threading.Thread(target=self.para, args=(conta, '🛡 a entrada inicial ($%.2f) já é maior que o teto do Guardião (%s): diminua a entrada ou aumente o teto' % (st, f2(tt).replace('+', ''))), daemon=True).start()
                return
            perda = 0.0
            if alvo > 0:
                tag = 'Rec %d/%d' % (int(u.get('parcTot') or 1) - int(u.get('parc') or 1) + 1, int(u.get('parcTot') or 1))
                self.op_log(conta, {'t': int(time.time()), 'aviso': '🔁 Recuperação %s: entra em %s · %s %s (recupera $%.2f)' % (tag, NOME[fila], ev['lado'], SP.NOME.get(ev['sym'], ev['sym']), alvo)})
            else:
                tag = ''
                s['sinais'] = int(s.get('sinais') or 0) + 1
            Gu = int(u.get('G') or 0) if (alvo <= 0 or int(u.get('Gr', -1)) < 0) else int(u['Gr'])   # V2: gales na recuperação
            gmax = min(Gu, GTOP.get(fila, 3), int(ev.get('gmax') if ev.get('gmax') is not None else 3))
            if fila == 'acu':
                gmax = min(int(u.get('Ga') if u.get('Ga') is not None else 1), 3)   # GUARDIAO-ACU-V1: gales proprios no acumulador
            cc = {'k': ev['k'], 'fila': fila, 'g': 0, 'perda': 0.0, 'alvo': alvo, 'gmax': gmax, 'tag': tag}
        else:
            if u.get('des') and fila != 'acu':   # V2.3: desencontrado faz os próprios gales
                return
            if cc.get('k') != ev['k'] or not cc.get('aberto') or cc.get('g') != g - 1:
                return
            if g > int(cc.get('gmax') or 0):
                return
            perda, alvo = float(cc.get('perda') or 0), float(cc.get('alvo') or 0)
            st = self.stake(u, fila, perda, alvo)
            if tt > 0 and st > tt + 1e-9:
                self.perdeu(u, conta, cc, assumido='🛡 Teto de %s: o G%d pediria %s · perda de $%.2f assumida, sem perseguir (volta à entrada inicial)' % (
                    f2(tt).replace('+', ''), g, f2(st).replace('+', ''), perda))
                self.salva(conta, u)
                return
            tag = 'G%d' % g
        aberto = sum(float(p['stake']) for p in (u.get('abertos') or []))
        Pl = float(s.get('pl') or 0) - aberto
        sl, tp = float(u.get('sl') or 0), float(u.get('tp') or 0)
        if sl > 0 and -Pl + st > sl + 1e-9:
            u['ciclo'] = {}
            self.salva(conta, u)
            threading.Thread(target=self.para, args=(conta, '⛔ a próxima entrada ($%.2f) passaria do seu limite de perda ($%.2f) · resultado %s' % (st, sl, f2(Pl))), daemon=True).start()
            return
        pz = piso_degrau(u)
        _ult = g >= int(cc.get('gmax') or 0)   # GUARDIAO-DEGRAU-PCT-V1: ultimo gale do ciclo
        if degrau_barra(u, Pl, st, _ult, g == 0):   # V2.2 DEGRAU-ESTRITO: nenhuma entrada (SG, gale ou parcela) pode levar o lucro abaixo do garantido
            u['ciclo'] = {}
            self.salva(conta, u)
            self.liga(conta, False)
            threading.Thread(target=self.para, args=(conta, '🔒 TRAVA EM DEGRAUS: %s de $%.2f poderia levar o lucro abaixo do garantido (%s) · parou guardando o resultado %s' % (
                'a entrada' if g == 0 else 'o G%d' % g, st, f2(pz), f2(Pl))), daemon=True).start()
            return
        if g == 0 and tp > 0 and Pl >= tp and float(u.get('div') or 0) <= 0:
            threading.Thread(target=self.para, args=(conta, '🎯 META ATINGIDA: %s' % f2(Pl)), daemon=True).start()
            return
        if st * 2 > 9990 and fila != 'df':
            threading.Thread(target=self.para, args=(conta, 'PARADO: a entrada de $%.2f passaria do limite da Deriv por operação' % st), daemon=True).start()
            return
        cc.update({'g': g, 'ult': st, 'aberto': True, 'comprou': None, 't': time.time(), 'sym': ev['sym'], 'lado': ev['lado']})
        cc.pop('espera_g', None)
        u['ciclo'] = cc
        s['maxst'] = max(float(s.get('maxst') or 0), st)
        self.salva(conta, u)
        job = {'fila': fila, 'k': ev['k'], 'g': g, 'sym': ev['sym'], 'lado': ev['lado'], 'stake': st, 'tag': tag, 't': ev.get('t') or time.time()}
        if u.get('des') and fila != 'acu':   # V2.3: um tick depois do sinal (1 s nos mercados 1s, 2 s nos outros)
            job['t'] = float(job['t']) + (1.0 if str(ev['sym']).startswith('1HZ') else 2.0)
            job['adiar'] = True
        self.trabalhador(conta).q.put(job)

    def be_ciclo(self, u, fila):
        """GUARDIAO-QUENTE-V1: acerto de CICLO que empata nesta sala (entrada 1 + gales da sala, recuperando e ganhando a entrada)"""
        pm = float((u.get('pm') or {}).get(fila) or PM0.get(fila) or 0.8)
        if fila == 'acu':
            gm = int(u.get('Ga') if u.get('Ga') is not None else 1)
        else:
            try:
                gm = int(self.sala.filas[fila].cfg().get('gmax'))
            except Exception:
                gm = GTOP.get(fila, 3)
            gm = min(gm, int(u.get('G') or 0)) if fila != 'pi' else min(3, int(u.get('G') or 0))
        tot = 0.0
        for k in range(max(0, gm) + 1):
            st = 1.0 if k == 0 else (tot + pm) / pm
            tot += st
        return tot / (tot + pm)

    def quente(self, u, fila):
        """GUARDIAO-QUENTE-V1: a sala esta acima do empate nos ultimos N ciclos? (ok, acertos, n, empate) · cache 15 s"""
        N = int(u.get('qtN') or 0)
        if N <= 0:
            return True, 0, 0, 0.0
        ch = '%s:%d:%s:%s' % (fila, N, u.get('G'), u.get('Ga'))
        c = getattr(self, '_qtc', {}).get(ch)
        if c and time.time() - c[0] < 15:
            return c[1]
        sq = ''
        for i in range(4):
            sq += self.res_dia(fila, (datetime.now(BRT) - timedelta(days=i)).strftime('%Y-%m-%d'))
            if len(sq) >= N:
                break
        sq = sq[:N]
        be = self.be_ciclo(u, fila)
        n, w = len(sq), sq.count('W')
        ok = True if n < min(N, 10) else (w / float(n) >= be - 1e-9)   # sem historico suficiente: nao bloqueia
        r = (ok, w, n, be)
        if not hasattr(self, '_qtc'):
            self._qtc = {}
        self._qtc[ch] = (time.time(), r)
        return r

    def acu_res(self, u, conta, p, pl):
        """GUARDIAO-ACU-V1: resultado do proprio contrato no acumulador. WIN fecha o ciclo; LOSS espera o proximo sinal da sala para o gale"""
        cc = u.get('ciclo') or {}
        if not (cc.get('aberto') and cc.get('fila') == 'acu' and cc.get('k') == p.get('k') and int(cc.get('g') or 0) == int(p.get('g') or 0)):
            return
        if pl > 0:
            return self.ganhou(u, conta, cc)
        g = int(cc.get('g') or 0)
        if u.get('travaOn'):
            u['ciclo'] = {}
            u['pararCiclo'] = '🔒 TRAVA DE LUCRO: perdeu o %s no Acumulador depois de passar de %d%% da meta · parou sem fazer os gales e segurou o lucro' % ('SG' if not g else 'G%d' % g, int(u.get('trava') or 0))
            return
        cc['perda'] = r2(float(cc.get('perda') or 0) + float(p.get('stake') or cc.get('ult') or 0))
        if g + 1 > int(cc.get('gmax') or 0):
            return self.perdeu(u, conta, cc)
        cc['espera_g'], cc['t'] = g + 1, time.time()
        u['ciclo'] = cc
        self.avisa(u, conta, cc.get('k'), {'t': int(time.time()), 'aviso': '🔋 Acumulador: o G%d vai no próximo sinal da sala' % (g + 1)})

    def acu_laco(self):
        """GUARDIAO-ACU-V1: le os sinais do Acumulador (vem do servidor principal pela fila do Redis), so no processo da sala"""
        import json as _json
        quer, tq = False, 0
        while True:
            try:
                if self.sala.pid != os.getpid() and PI.get('pid') != os.getpid():
                    time.sleep(5)
                    continue
                if time.time() - tq > 10:
                    tq = time.time()
                    quer = any(self.ligado(c) and 'acu' in (self.cfg(c).get('motores') or []) for c in self.lista())
                r = self.kv._r
                if not quer or r is None:
                    time.sleep(3)
                    continue
                x = r.blpop(ACU_EV, timeout=2)
                if not x:
                    continue
                ev = _json.loads(x[1])
                atraso = time.time() - float(ev.get('t') or 0)
                if ev.get('ev') == 'entra' and atraso > 2.0:
                    log('acu: sinal chegou atrasado %.1fs (ignorado)' % atraso)
                    continue
                self.evento(ev)
            except Exception as e:
                log('acu laco', e)
                time.sleep(2)

    def des_res(self, u, conta, p, pl):
        """V2.3 desencontrado: resultado do próprio contrato -> ganha, faz o próximo gale no tick seguinte ou fecha o ciclo"""
        cc = u.get('ciclo') or {}
        if not (cc.get('aberto') and cc.get('k') == p.get('k') and int(cc.get('g') or 0) == int(p.get('g') or 0)):
            return
        if pl > 0:
            return self.ganhou(u, conta, cc)
        g = int(cc.get('g') or 0)
        if u.get('travaOn'):
            u['ciclo'] = {}
            u['pararCiclo'] = '🔒 TRAVA DE LUCRO: perdeu o %s depois de passar de %d%% da meta · parou sem fazer os gales e segurou o lucro' % ('SG' if not g else 'G%d' % g, int(u.get('trava') or 0))
            return
        cc['perda'] = r2(float(cc.get('perda') or 0) + float(cc.get('ult') or 0))
        g += 1
        if g > int(cc.get('gmax') or 0):
            return self.perdeu(u, conta, cc)
        fila, alvo, tt = cc.get('fila'), float(cc.get('alvo') or 0), teto(u)
        st = self.stake(u, fila, float(cc['perda']), alvo)
        if tt > 0 and st > tt + 1e-9:
            return self.perdeu(u, conta, cc, assumido='🛡 Teto de %s: o G%d pediria %s · perda de $%.2f assumida, sem perseguir (volta à entrada inicial)' % (
                f2(tt).replace('+', ''), g, f2(st).replace('+', ''), float(cc['perda'])))
        s = u.setdefault('sessao', {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'sinais': 0, 'pico': 0.0, 'maxst': 0.0})
        Pl = float(s.get('pl') or 0) - sum(float(x['stake']) for x in (u.get('abertos') or []))
        sl, pz = float(u.get('sl') or 0), piso_degrau(u)
        if sl > 0 and -Pl + st > sl + 1e-9:
            u['ciclo'] = {}
            u['pararCiclo'] = '⛔ o G%d ($%.2f) passaria do seu limite de perda ($%.2f)' % (g, st, sl)
            return
        if degrau_barra(u, Pl, st, g >= int(cc.get('gmax') or 0), False):   # GUARDIAO-DEGRAU-PCT-V1
            u['ciclo'] = {}
            u['pararCiclo'] = '🔒 TRAVA EM DEGRAUS: o G%d de $%.2f poderia levar o lucro abaixo do garantido (%s)' % (g, st, f2(pz))
            return
        if st * 2 > 9990 and fila != 'df':
            u['ciclo'] = {}
            u['pararCiclo'] = 'PARADO: a entrada de $%.2f passaria do limite da Deriv por operação' % st
            return
        cc.update({'g': g, 'ult': st, 'aberto': True, 'comprou': None, 't': time.time()})
        u['ciclo'] = cc
        s['maxst'] = max(float(s.get('maxst') or 0), st)
        self.trabalhador(conta).q.put({'fila': fila, 'k': cc['k'], 'g': g, 'sym': cc.get('sym'), 'lado': cc.get('lado'), 'stake': st, 'tag': 'G%d' % g, 't': time.time()})

    def vigia(self):
        """no processo que lê os ticks da sala: mantém um trabalhador para quem está ligado ou tem contrato aberto"""
        while True:
            try:
                if self.sala.pid == os.getpid() or PI.get('pid') == os.getpid():
                    for conta in self.lista():
                        u = self.cfg(conta)
                        if (self.ligado(conta) or u.get('abertos')) and conta not in self.trab:
                            self.trabalhador(conta)
            except Exception as e:
                log('vigia', e)
            time.sleep(5)


def register_nuvem_guardiao(app, sala):
    from flask import request, jsonify
    nv = NuvemGuardiao(sala)
    SP.HOOKS.append(nv.evento)
    try:
        liga_par_impar(nv)
    except Exception as e:
        log('ponte Par/Ímpar', e)
    threading.Thread(target=nv.vigia, daemon=True).start()
    try:
        if liga_acumulador(nv):   # GUARDIAO-ACU-V1
            threading.Thread(target=nv.acu_laco, daemon=True).start()
    except Exception as e:
        log('ponte Acumulador', e)
    cache, sald, cids, slc = {}, {}, {}, {}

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

    def saldo_agora(d, info):   # saldo lido de novo a cada 15 s
        tok, conta = str(d.get('token') or '').strip(), str(d.get('conta') or '').strip()
        h = hashlib.sha256((tok + '|' + conta).encode()).hexdigest()
        c = sald.get(h)
        if c and time.time() - c[0] < 15:
            return c[1]
        try:
            ac = [a for a in contas_do_token(tok) if str(a.get('account_id')) == conta]
            v = ac[0].get('balance') if ac else info.get('saldo')
        except Exception:
            v = info.get('saldo')
        if len(sald) > 2000:
            sald.clear()
        sald[h] = (time.time(), v)
        return v

    def ids_do_token(tok):
        h = hashlib.sha256(tok.encode()).hexdigest()
        c = cids.get(h)
        if c and time.time() - c[0] < 600:
            return c[1]
        L = [str(a.get('account_id')) for a in contas_do_token(tok) if a.get('account_id')]
        cids[h] = (time.time(), L)
        return L

    def ok_admin():
        s = os.environ.get('ADMIN_SENHA', '')
        return bool(s) and (request.headers.get('X-Admin-Token') or request.args.get('senha', '')) == s

    def num(v, d, lo, hi):
        try:
            return max(lo, min(hi, float(str(v).replace(',', '.'))))
        except Exception:
            return d

    def uk(d):
        return str(d['conta']) + ':gd'

    def motores_agora(u):
        out = {}
        esp = int((u or {}).get('espera') or 0)
        for fl in FILAS:
            if fl == 'acu':   # GUARDIAO-ACU-V1
                try:
                    a = nv.kv.jget('sala_acu:agora') or {}
                    lig = acu_ligada(nv.kv)
                    x = {'ligada': lig, 'fase': ('pausa' if a.get('pausada') else ('entrada' if a.get('fase') == 'entrada' else 'busca')) if lig else 'desligada',
                         'sym': a.get('mk'), 'lado': 'ACU', 'dig': 0, 'confirma': 0, 'gmax': 3, 'paga': PM_ACU, 'lvl': a.get('lvl')}
                    if esp > 0:
                        c = slc.get(fl)
                        if not c or time.time() - c[0] > 15:
                            c = slc[fl] = (time.time(), nv.seq_loss(fl))
                        x['seq_loss'] = c[1]
                    out[fl] = x
                except Exception as e:
                    out[fl] = {'ligada': False, 'fase': 'erro', 'erro': str(e)[:60]}
                continue
            if fl == 'pi':
                try:
                    lv = nv.kv.jget('sala_dig:live') or {}
                    lig = pi_ligada(nv.kv)
                    fz = lv.get('fase') or 'livre'
                    if fz == 'livre':
                        fz = 'pausa' if float(lv.get('pausa_ate') or 0) > time.time() else 'busca'
                    x = {'ligada': lig, 'fase': fz if lig else 'desligada', 'sym': lv.get('sym'), 'lado': lv.get('lado'), 'dig': 0, 'confirma': 0, 'gmax': 3, 'paga': PM0['pi'], 'ponte': PI['ok']}
                    if esp > 0:
                        c = slc.get(fl)
                        if not c or time.time() - c[0] > 15:
                            c = slc[fl] = (time.time(), nv.seq_loss(fl))
                        x['seq_loss'] = c[1]
                    out[fl] = x
                except Exception as e:
                    out[fl] = {'ligada': False, 'fase': 'erro', 'erro': str(e)[:60]}
                continue
            try:
                sn = nv.kv.jget(SP.P + fl + ':snap') or {}
                lig = bool(sala.ligada(fl))
                cfx = sala.filas[fl].cfg() if hasattr(sala, 'filas') and fl in sala.filas else {}
                x = {'ligada': lig, 'fase': sn.get('fase') if lig else 'desligada', 'sym': sn.get('sym'), 'lado': sn.get('lado'),
                     'dig': len(sn.get('dig') or []), 'confirma': int(cfx.get('confirma') or 3), 'gmax': int(cfx.get('gmax') or 0), 'paga': PM0[fl]}
                if esp > 0:
                    c = slc.get(fl)
                    if not c or time.time() - c[0] > 15:
                        c = slc[fl] = (time.time(), nv.seq_loss(fl))
                    x['seq_loss'] = c[1]
                out[fl] = x
            except Exception as e:
                out[fl] = {'ligada': False, 'fase': 'erro', 'erro': str(e)[:60]}
        if u and int(u.get('qtN') or 0) > 0:   # GUARDIAO-QUENTE-V1: mostra quente/fria em cada sala
            for fl, x in out.items():
                try:
                    q = nv.quente(u, fl)
                    x['qt'] = {'ok': q[0], 'w': q[1], 'n': q[2], 'be': round(q[3], 4)}
                except Exception:
                    pass
        return out

    @app.route('/api/nuvem-guardiao/acesso', methods=['POST'])
    def _ngd_acesso():   # robô em teste: usa a mesma lista de contas liberadas do robô da Sala Precisão (admin)
        d = request.get_json(silent=True) or {}
        tok = str(d.get('token') or '').strip()
        if not tok:
            return jsonify({'ok': True, 'liberado': False})
        try:
            L = ids_do_token(tok)
        except PermissionError:
            return jsonify({'ok': False, 'erro': 'sua sessão na Deriv expirou: entre de novo'}), 401
        except Exception as e:
            return jsonify({'ok': False, 'erro': 'Deriv não respondeu (%s)' % str(e)[:60]}), 502
        return jsonify({'ok': True, 'liberado': NP.liberado(L, nv.kv)})

    @app.route('/api/nuvem-guardiao/ligar', methods=['POST'])
    def _ngd_ligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        cf = d.get('cfg') or {}
        conta, cdr = uk(d), str(d['conta'])
        try:
            if not NP.liberado(ids_do_token(str(d['token']).strip()), nv.kv):
                return jsonify({'ok': False, 'erro': 'Robô em teste: ainda não liberado para esta conta.', 'bloq': True}), 403
        except PermissionError:
            return jsonify({'ok': False, 'erro': 'sua sessão na Deriv expirou: entre de novo'}), 403
        if str(info.get('tipo')) == 'real':
            nvp = _nivel_plano(str(d.get('token') or ''))
            if nvp is None:
                return jsonify({'ok': False, 'erro': 'não consegui confirmar o seu plano agora; tente de novo em instantes'}), 503
            if nvp < 1:
                return jsonify({'ok': False, 'erro': 'Conta real exige o plano Sinais (ou superior). Na conta demo é liberado.'}), 403
        mot = [f for f in FILAS if f in (cf.get('motores') or [])]
        if not mot:
            return jsonify({'ok': False, 'erro': 'marque pelo menos uma sala no rodízio'}), 400
        vivas = [f for f in mot if (pi_ligada(nv.kv) if f == 'pi' else acu_ligada(nv.kv) if f == 'acu' else sala.ligada(f))]
        if not vivas:
            return jsonify({'ok': False, 'erro': 'as salas marcadas estão desligadas agora'}), 400
        u = nv.cfg(conta)
        if u.get('abertos'):
            return jsonify({'ok': False, 'erro': 'ainda tem contrato aberto; espere alguns segundos'}), 400
        if u.get('dia') == hoje() and int(u.get('cicmax') or 0) and int(u.get('cicd') or 0) >= int(u.get('cicmax') or 0) and not d.get('forca'):
            return jsonify({'ok': False, 'erro': 'O Guardião desligou o robô hoje depois de %d ciclo(s) perdido(s). Ele volta amanhã.' % int(u.get('cicd') or 0), 'hoje': True}), 409
        sl = num(cf.get('L'), 0, 0, 1000000)
        if not (sl > 0):
            return jsonify({'ok': False, 'erro': 'coloque um limite de perda antes de ligar'}), 400
        try:
            ac = [a for a in contas_do_token(str(d['token']).strip()) if str(a.get('account_id')) == cdr]
            saldo = float((ac[0] if ac else {}).get('balance') or info.get('saldo') or 0)
        except Exception:
            saldo = float(info.get('saldo') or 0)
        G = int(num(cf.get('G'), 2, 0, 3))
        ag = le_agenda(cf.get('ag'))
        manter = u.get('dia') == hoje()
        u.update({'conta': cdr, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'], 'parado': '', 't_lig': int(time.time()),
                  'motores': mot, 'G': G, 'P': int(num(cf.get('P'), 3, 1, 5)), 'base': num(cf.get('E'), 0.35, 0.35, 5000), 'saldo_ini': saldo,
                  'teto_pct': num(cf.get('teto'), 5, 0, 100), 'tp': num(cf.get('W'), 0, 0, 1000000), 'sl': sl, 'pausa': int(num(cf.get('pausa'), 30, 0, 240)),
                  'cicmax': int(num(cf.get('cic'), 2, 0, 10)), 'degrau': num(cf.get('D'), 0, 0, 100000), 'trava': int(num(cf.get('tv'), 0, 0, 90)), 'travaOn': False,
                  'espera': int(num(cf.get('esp'), 0, 0, 6)), 'nsin': int(num(cf.get('n'), 0, 0, 500)), 'ag': ag, 'avAg': 0,
                  'somN': int(num(cf.get('somN'), 0, 0, 5)), 'somT': 'win' if cf.get('somT') == 'win' else 'loss', 'som': {'cnt': 0, 'real': False, 'ks': []},
                  'sessao': {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'sinais': 0, 'pico': 0.0, 'maxst': 0.0, 'ini': int(time.time())},
                  'ciclo': {}, 'abertos': [], 'avp': [], 'erros': 0, 'div': 0.0, 'parc': 0, 'parcTot': 0, 'pausa_ate': 0, 'pm': u.get('pm') or {},
                  'dia': hoje(), 'cicd': int(u.get('cicd') or 0) if manter else 0})
        u.pop('pararCiclo', None)
        u.update({'lado': cf.get('lado') if cf.get('lado') in ('os2', 'over', 'under') else 'os2', 'pulo': int(num(cf.get('pulo'), 0, 0, 6)),
                  'recL': int(num(cf.get('recL'), 0, 0, 6)), 'Gr': int(num(cf.get('Gr'), -1, -1, 3)),
                  'somM': 'entrada' if cf.get('somM') == 'entrada' else 'sinal', 'somE': 'sala' if cf.get('somE') == 'sala' else 'todas',
                  'som': {'cnt': {}, 'arm': [], 'ks': []}, 'pul': 0, 'vl': 0, 'avR': 0, 'des': 1 if str(cf.get('des') or '0') in ('1', 'true', 'True') else 0})   # V2.3
        _dp = int(num(cf.get('dgp'), 0, 0, 100))
        u['dgp'] = _dp if _dp in (30, 50, 70, 80, 90) else 0   # GUARDIAO-DEGRAU-PCT-V1: guarda % do pico
        u['dgm'] = 1 if str(cf.get('dgm')) in ('1', 'ultimo') else 0   # so confere antes do ultimo gale
        u['Ga'] = int(num(cf.get('Ga'), 1, 0, 3))   # GUARDIAO-ACU-V1: gales no acumulador
        u['acuP'] = 'div' if cf.get('acuP') == 'div' else 'assume'
        _q = int(num(cf.get('qtN'), 0, 0, 100))
        u['qtN'], u['qtAv'] = (_q if _q in (10, 20, 30, 50) else 0), {}   # GUARDIAO-QUENTE-V1: rodizio por sala quente (0 = desligado)
        if d.get('forca'):
            u['cicd'] = 0
        u['base_pct'] = num(cf.get('Pp'), 0, 0, 20) if cf.get('Em') == 'pct' else 0
        if u['base_pct'] > 0:
            if saldo <= 0:
                return jsonify({'ok': False, 'erro': 'não consegui ler o saldo da conta para calcular a porcentagem; tente de novo'}), 503
            u['base'] = max(0.35, math.floor(saldo * u['base_pct'] + 1e-6) / 100.0)
        if teto(u) and u['base'] > teto(u):
            return jsonify({'ok': False, 'erro': 'a entrada ($%.2f) é maior que o teto do Guardião ($%.2f): diminua a entrada ou aumente o teto' % (u['base'], teto(u))}), 400
        nv.salva(conta, u)
        nv.liga(conta, True)
        L = nv.lista()
        if conta not in L:
            L.append(conta)
            nv.kv.jset(P + 'lista', L)
        partes = ['🛡 ALPHA GUARDIÃO LIGADO · conta %s' % info['tipo'].upper(),
                  'rodízio: ' + ', '.join(NOME[f] for f in mot),
                  'entrada ' + (('%s%% da banca ($%.2f)' % (('%g' % u['base_pct']).replace('.', ','), u['base'])) if u['base_pct'] else '$%.2f' % u['base']),
                  ('até G%d' % G) if G else 'sem gale',
                  ('recupera em %d parcelas' % u['P']) if u['P'] > 1 else 'recupera de uma vez',
                  ('teto %g%% ($%.2f)' % (u['teto_pct'], teto(u))) if u['teto_pct'] else 'sem teto',
                  'meta $%.2f · limite $%.2f' % (u['tp'], u['sl'])]
        if u['somN']:
            partes.append('sombra: %d %s %s%s' % (u['somN'], u['somT'].upper(), 'de entrada (SG)' if u['somM'] == 'entrada' else 'de sinal inteiro', ' · cada sala conta o seu' if u['somE'] == 'sala' else ''))
        if u['lado'] != 'os2':
            partes.append('só ' + u['lado'].upper())
        if u.get('des'):
            partes.append('desencontrado da sala (1 tick depois, gales próprios)')
        if u['pulo'] or u['recL']:
            partes.append('antes de recuperar: ' + ' e '.join(([('pula %d sinal(is)' % u['pulo'])] if u['pulo'] else []) + ([('espera %d LOSS da sala' % u['recL'])] if u['recL'] else [])))
        if u['Gr'] >= 0 and u['Gr'] != G:
            partes.append(('recuperação até G%d' % u['Gr']) if u['Gr'] else 'recuperação sem gale')
        if u.get('qtN'):   # GUARDIAO-QUENTE-V1
            partes.append('só salas quentes (acima do empate nos últimos %d ciclos)' % u['qtN'])
        if 'acu' in mot:   # GUARDIAO-ACU-V1
            partes.append('Acumulador: entrada $%.2f, %s, ciclo perdido %s' % (max(1.0, u['base']), ('até G%d' % u['Ga']) if u['Ga'] else 'sem gale',
                          'vira dívida paga nas salas de dígitos' if u['acuP'] == 'div' else 'fica assumido'))
        if ag:
            partes.append('agenda ' + ' e '.join('%s–%s' % (hm(i), hm(f)) for i, f in ag))
        nv.op_log(conta, {'t': int(time.time()), 'aviso': ' · '.join(partes)})
        if vivas != mot:
            nv.op_log(conta, {'t': int(time.time()), 'aviso': '⚠ Salas desligadas agora (entram quando voltarem): ' + ', '.join(NOME[f] for f in mot if f not in vivas)})
        return jsonify({'ok': True, 'cfg': {k: v for k, v in u.items() if k != 'tok'}})

    @app.route('/api/nuvem-guardiao/desligar', methods=['POST'])
    def _ngd_desligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        c = uk(d)
        nv.para(c, 'desligado por você' + (' (a entrada aberta termina normalmente)' if nv.cfg(c).get('abertos') else ''))
        return jsonify({'ok': True})

    @app.route('/api/nuvem-guardiao/limpar', methods=['POST'])
    def _ngd_limpar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        c = uk(d)
        nv.kv.jset(P + 'ops:' + c, [], ex=86400 * 30)
        if not nv.ligado(c):
            with nv.trava(c):
                u = nv.cfg(c)
                if u:
                    u['sessao'], u['parado'] = {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'sinais': 0, 'pico': 0.0, 'maxst': 0.0, 'ini': int(time.time())}, ''
                    nv.salva(c, u)
        return jsonify({'ok': True})

    @app.route('/api/nuvem-guardiao/estado', methods=['POST'])
    def _ngd_estado():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        c = uk(d)
        u = nv.cfg(c)
        if u:
            u['ligado'] = nv.ligado(c)
            if u.get('dia') != hoje():
                u['cicd'] = 0
        try:
            n = max(1, min(300, int(d.get('n') or 60)))
        except Exception:
            n = 60
        cf = {k: v for k, v in u.items() if k not in ('tok', 'avp')} if u else None
        if cf is not None:
            cf['teto_v'], cf['piso'] = teto(u), piso_degrau(u)
            cf['pausa_falta'] = max(0, int(float(u.get('pausa_ate') or 0) - time.time()))
            cf['na_agenda'] = na_agenda(u.get('ag') or [])
            cf['prox_janela'] = prox_janela(u.get('ag') or []) if u.get('ag') else ''
        return jsonify({'ok': True, 'versao': VERSAO, 'cfg': cf, 'ops': (nv.kv.jget(P + 'ops:' + c, []) or [])[:n], 'saldo': saldo_agora(d, info),
                        'tipo': info.get('tipo'), 'motores': motores_agora(u), 'agora': min_agora()})

    @app.route('/api/admin/guardiao/diag', methods=['GET'])
    def _ngd_diag():   # V2.1: painel do admin (robôs, resultado por dia e por sala, demo e real)
        if not ok_admin():
            return jsonify({'ok': False, 'erro': 'sem acesso'}), 401
        try:
            nd = max(1, min(90, int(request.args.get('dias') or 7)))
        except Exception:
            nd = 7
        out = []
        for c in nv.lista():
            u = nv.cfg(c)
            if not u:
                continue
            s = u.get('sessao') or {}
            ops = [o for o in (nv.kv.jget(P + 'ops:' + c, []) or [])[:40]][:12]
            out.append({'conta': c.split(':')[0], 'tipo': u.get('tipo'), 'ligado': nv.ligado(c), 'pl': s.get('pl'), 'n': s.get('n'), 'w': s.get('w'), 'l': s.get('l'),
                        'sinais': s.get('sinais'), 'maxst': s.get('maxst'), 'div': u.get('div'), 'parc': u.get('parc'), 'parcTot': u.get('parcTot'),
                        'cicd': u.get('cicd') if u.get('dia') == hoje() else 0, 'cicmax': u.get('cicmax'), 'parado': u.get('parado'), 't_parou': u.get('t_parou'),
                        't_lig': u.get('t_lig'), 'motores': u.get('motores'), 'base': u.get('base'), 'G': u.get('G'), 'P': u.get('P'), 'teto': u.get('teto_pct'),
                        'somN': u.get('somN'), 'somM': u.get('somM'), 'tp': u.get('tp'), 'sl': u.get('sl'), 'trab': c in nv.trab, 'ops': ops})
        out.sort(key=lambda r: (not r['ligado'], -(r.get('t_lig') or 0)))
        D = {}
        for i in range(nd):
            dd = (datetime.now(BRT) - timedelta(days=i)).strftime('%Y-%m-%d')
            D[dd] = nv.kv.jget(P + 'diario:' + dd, {}) or {}
        return jsonify({'ok': True, 'versao': VERSAO, 'pid': os.getpid(), 'sala_pid': getattr(sala, 'pid', None), 'pi_pid': PI.get('pid'), 'pi_ponte': PI.get('ok'),
                        'nomes': NOME, 'robos': out, 'dias': D})

    log('%s registrado (processo %s)' % (VERSAO, os.getpid()))
    return nv
