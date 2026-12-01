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

VERSAO = 'NUVEM-GUARDIAO-V1'
P = 'nuvem_gd:'
BRT = timezone(timedelta(hours=-3))
FILAS = ['ou', 'o3', 'o4', 'sd', 'df']
NOME = {'ou': 'Over 2 · Under 7', 'o3': 'Over 3 · Under 6', 'o4': 'Over 4 · Under 5', 'sd': 'Sobe / Desce', 'df': 'Differs'}
PM0, PM_LIM, GTOP = NP.PM0, NP.PM_LIM, NP.GTOP
r2, ceil2, f2, contrato = NP.r2, NP.ceil2, NP.f2, NP.contrato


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


def piso_degrau(u):
    D = float(u.get('degrau') or 0)
    pico = float((u.get('sessao') or {}).get('pico') or 0)
    return r2(math.floor(pico / D + 1e-9) * D * 0.5) if D > 0 else 0.0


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
        lim = 0.8 if str(job['sym']).startswith('1HZ') else 1.7
        if time.time() - job['t'] > lim:
            return self.perdeu_entrada(job, '%s perdida: o servidor atrasou (o tick já tinha passado)' % ('Entrada' if not job['g'] else 'G%d' % job['g']))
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
    res_dia = NP.Nuvem.res_dia     # mesma leitura da sequência W/L das salas que o robô da Sala Precisão usa
    seq_loss = NP.Nuvem.seq_loss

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
        som = u.setdefault('som', {'cnt': 0, 'real': False, 'ks': []})
        if int(u.get('somN') or 0) and som.get('real') and div <= 0:
            som['real'], som['cnt'] = False, 0
            txt = (txt + ' ' if txt else '') + '👻 Volta ao modo sombra: espera o próximo hit da sala.'
        if txt:
            self.avisa(u, conta, cc.get('k'), {'t': int(time.time()), 'aviso': txt})

    def perdeu(self, u, conta, cc, assumido=None):
        """ciclo perdido · assumido = texto quando o teto não deixou continuar (a perda fica assumida, sem perseguir)"""
        self.dia_ok(u)
        perda = r2(float(cc.get('perda') or 0))
        Pn = max(1, int(u.get('P') or 1))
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
        som = u.setdefault('som', {'cnt': 0, 'real': False, 'ks': []})
        if int(u.get('somN') or 0) and som.get('real') and float(u.get('div') or 0) <= 0:
            som['real'], som['cnt'] = False, 0
        self.avisa(u, conta, cc.get('k'), {'t': int(time.time()), 'aviso': txt})

    def fecha_sem_compra(self, u, conta, cc):
        """a entrada não foi comprada (atraso, recusa): não segue os gales às cegas"""
        if float(cc.get('perda') or 0) > 0:
            cc = dict(cc)
            self.perdeu(u, conta, cc)
        else:
            u['ciclo'] = {}

    def sombra(self, u, conta, ev):
        """modo sombra: conta os resultados da sala (nas salas marcadas) até dar o hit escolhido"""
        N = int(u.get('somN') or 0)
        som = u.setdefault('som', {'cnt': 0, 'real': False, 'ks': []})
        if not N or som.get('real'):
            return
        Gf = min(int(u.get('G') or 0), GTOP.get(ev['tipo'], 3))
        g, k = int(ev.get('g') or 0), ev.get('k')
        if k in (som.get('ks') or []):
            return
        if ev['ok'] and g <= Gf:
            r = 'win'
        elif (not ev['ok'] and g >= Gf) or ev.get('fim'):
            r = 'loss'
        else:
            return
        som['ks'] = ((som.get('ks') or []) + [k])[-12:]
        som['cnt'] = int(som.get('cnt') or 0) + 1 if r == (u.get('somT') or 'loss') else 0
        if som['cnt'] >= N:
            som['real'], som['cnt'] = True, 0
            self.op_log(conta, {'t': int(time.time()), 'aviso': '🎯 Hit da sombra: a sala deu %d %s seguido(s) · a próxima entrada é real' % (N, (u.get('somT') or 'loss').upper())})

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
        if ev['ev'] == 'res':
            if not (cc.get('aberto') and cc.get('k') == ev['k']):
                self.sombra(u, conta, ev)
                self.salva(conta, u)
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
                if time.time() - float(cc.get('t') or 0) > 90 and not u.get('abertos'):   # sinal anterior sem resposta: libera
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
            esp = int(u.get('espera') or 0)
            if esp > 0 and self.seq_loss(fila) < esp:
                return
            som = u.setdefault('som', {'cnt': 0, 'real': False, 'ks': []})
            if int(u.get('somN') or 0) and not som.get('real'):
                return
            div = float(u.get('div') or 0)
            mx = int(u.get('nsin') or 0)
            if mx > 0 and div <= 0 and int(s.get('sinais') or 0) >= mx:
                return
            if float(u.get('base_pct') or 0) > 0:   # entrada = % da banca de agora
                u['base'] = max(0.35, math.floor(banca(u) * float(u['base_pct']) + 1e-6) / 100.0)
            alvo = r2(div / max(1, int(u.get('parc') or 1))) if div > 0 else 0.0
            st = self.stake(u, fila, 0, alvo)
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
            gmax = min(int(u.get('G') or 0), GTOP.get(fila, 3), int(ev.get('gmax') if ev.get('gmax') is not None else 3))
            cc = {'k': ev['k'], 'fila': fila, 'g': 0, 'perda': 0.0, 'alvo': alvo, 'gmax': gmax, 'tag': tag}
        else:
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
        self.trabalhador(conta).q.put({'fila': fila, 'k': ev['k'], 'g': g, 'sym': ev['sym'], 'lado': ev['lado'], 'stake': st, 'tag': tag, 't': ev.get('t') or time.time()})

    def vigia(self):
        """no processo que lê os ticks da sala: mantém um trabalhador para quem está ligado ou tem contrato aberto"""
        while True:
            try:
                if self.sala.pid == os.getpid():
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
    threading.Thread(target=nv.vigia, daemon=True).start()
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
        vivas = [f for f in mot if sala.ligada(f)]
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
            partes.append('sombra: %d %s da sala' % (u['somN'], u['somT'].upper()))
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
    def _ngd_diag():
        if not ok_admin():
            return jsonify({'ok': False, 'erro': 'sem acesso'}), 401
        out = []
        for c in nv.lista():
            u = nv.cfg(c)
            s = u.get('sessao') or {}
            out.append({'conta': c.split(':')[0], 'tipo': u.get('tipo'), 'ligado': nv.ligado(c), 'pl': s.get('pl'), 'n': s.get('n'), 'div': u.get('div'),
                        'cicd': u.get('cicd'), 'parado': u.get('parado'), 'motores': u.get('motores'), 'trab': c in nv.trab})
        D = {}
        for i in range(7):
            dd = (datetime.now(BRT) - timedelta(days=i)).strftime('%Y-%m-%d')
            D[dd] = nv.kv.jget(P + 'diario:' + dd, {}) or {}
        return jsonify({'ok': True, 'versao': VERSAO, 'pid': os.getpid(), 'sala_pid': getattr(sala, 'pid', None), 'robos': out, 'dias': D})

    log('%s registrado (processo %s)' % (VERSAO, os.getpid()))
    return nv
