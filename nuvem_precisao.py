# -*- coding: utf-8 -*-
"""NUVEM-PRECISAO-V2 — cada sala (Over/Under, Differs, Sobe/Desce) é um robô independente na mesma conta: config, meta, stop e recuperação próprios.
NUVEM-PRECISAO-V1 — robô na nuvem da Sala Precisão (Over/Under, Differs, Sobe/Desce).

- Escuta os eventos da sala (sala_precisao.HOOKS) no mesmo processo que lê os ticks: entra no tick que a sala julga
  (SG no tick seguinte à confirmação, gales nos seguintes), com a conta Deriv da pessoa (token + OTP).
- Proteções iguais às do Sinais VIP: gales no sinal, ciclos de recuperação (+ gales na recuperação), pular N sinais antes
  de recuperar, trava de lucro, meta, limite de perda estrito (nenhuma entrada passa dele), "quantos sinais fazer".
- Conta real só com plano; demo e real só para quem está no grupo do Telegram da sala.
Rotas: POST /api/nuvem-precisao/ligar|desligar|estado|limpar {token, conta[, pessoa, cfg]} · GET /api/sala-precisao/tg/status?pessoa=
"""
import os, json, time, math, threading, queue, hashlib   # PULO-6-V1
from datetime import datetime, timedelta, timezone

try:
    from nuvem_digitos import KV, Conexao, contas_do_token, _nivel_plano, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, Conexao, contas_do_token, _nivel_plano, log as _log   # noqa
import sala_precisao as SP

VERSAO = 'NUVEM-PRECISAO-V2.15'   # V2.15: trava em degraus (a cada +$D de lucro guarda 50%; não entra se a entrada puder descer abaixo do piso) · V2.14: resultado dos robôs por dia (demo e real) no admin · V2.13: o aviso de ciclo perdido entra no registro depois do resultado do último contrato · V2.12: começar depois de / recuperar depois de até 6 LOSS da sala · V2.11: trava de lucro para no primeiro LOSS sem fazer os gales · V2.10: fora do processo da sala lê o dia do Redis (sem guardar cópia) · V2.9: estatística 'depois de N LOSS' e 'LOSS seguidos' leem só a sequência W/L (antes carregavam 30 dias inteiros na memória) · V2.8: começar depois de N LOSS da sala, recuperar depois de N LOSS da sala ou de X minutos, entrada em % da banca, estatística 'depois de N LOSS' (30 dias) · V2.7: robôs das salas Over 3 / Under 6 (o3) e Over 4 / Under 5 (o4) · V2.6: Extrato separa as 3 salas (precisao-ou/df/sd) + histórico da noite volta ao Extrato + 🌙 Noites dos robôs no admin · V2.5: cada contrato entra no Extrato do admin (operacoes, ferramenta 'precisao'), sem feed público enquanto está em teste · V2.4: robô em teste: só contas liberadas (admin) · V2.3: erro na compra não trava mais o robô (registra o motivo e libera o sinal) + destrava sinal sem resposta · V2.2: Robô x Sala (cada contrato da nuvem comparado com o tick e o resultado da sala, no admin) · V2.1: avisa no registro quando o contrato da Deriv deu diferente da sala
P = 'nuvem_pr:'
BRT = timezone(timedelta(hours=-3))
PM0 = {'ou': 0.337, 'df': 0.053, 'sd': 0.797, 'o3': 0.547, 'o4': 0.83}
PM_LIM = {'ou': (0.15, 0.6), 'df': (0.01, 0.15), 'sd': (0.5, 1.0), 'o3': (0.3, 0.8), 'o4': (0.5, 1.1)}
GTOP = {'ou': 2, 'df': 1, 'sd': 3, 'o3': 3, 'o4': 3}
NOMEF = {'ou': 'Over / Under', 'df': 'Differs', 'sd': 'Sobe / Desce', 'o3': 'Over 3 / Under 6', 'o4': 'Over 4 / Under 5'}


# V2.4: acesso ao robô (em teste): só as contas da lista, a não ser que o admin libere para todos.
# Vale para TODAS as contas do mesmo login Deriv (demo e real): basta uma delas estar na lista.
ACESSO0 = {'todos': False, 'ids': [x for x in os.environ.get('PRECISAO_LIBERADOS', 'DOT91985387').replace(' ', '').split(',') if x]}
_KVA = {'kv': None}


def acesso_cfg(kv=None):
    kv = kv or _KVA['kv'] or KV()
    _KVA['kv'] = kv
    a = kv.jget(P + 'acesso') or {}
    return {'todos': bool(a.get('todos', ACESSO0['todos'])), 'ids': list(a.get('ids') if a.get('ids') is not None else ACESSO0['ids'])}


def liberado(contas, kv=None):
    try:   # PRECISAO-ABERTA-V1: liberado para todos (o admin pode fechar de novo gravando nuvem_pr:fechado = 1 no Redis)
        k = kv or _KVA['kv'] or KV()
        _KVA['kv'] = k
        if k.get(P + 'fechado') != '1':
            return True
    except Exception:
        return True
    a = acesso_cfg(kv)
    return a['todos'] or any(str(c) in a['ids'] for c in (contas or []))


def extrato(conta, tipo, p, pl):   # V2.5: igual aos outros robôs da nuvem (tabela operacoes do Supabase)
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
                L = {'contract_id': str(p.get('cid')), 'deriv_id': conta, 'cliente_id': cli.get('id'), 'bot_name': bot, 'ferramenta': 'precisao-' + str(p.get('fila') or 'x'),
                     'conta': 'real' if real else 'demo', 'stake': st, 'lucro': lu, 'resultado': 'won' if lu > 0 else 'lost',
                     'symbol': str(p.get('sym') or '')[:30], 'tipo': str(p.get('lado') or '')[:30], 'markup_usd': round(st * _nop_pct(bot) / 100, 4) if real else 0}
                _nop_supa('operacoes?on_conflict=contract_id', 'POST', [L], {'Prefer': 'resolution=ignore-duplicates,return=minimal'})
                return
            except Exception as e:
                log('extrato', str(e)[:150])
                time.sleep(3 + i * 5)
    threading.Thread(target=vai, daemon=True).start()


def extrato_antigo(kv):   # V2.6: uma vez: contratos dos últimos 8 dias (livro Robô x Sala) entram no Extrato com a hora certa
    if not kv.setnx(P + 'extrato_backfill:v1', str(int(time.time())), 86400 * 60):
        return
    def vai():
        try:
            from nuvem_digitos import _nop_cliente, _nop_pct, _nop_supa
        except Exception:
            from backend.nuvem_digitos import _nop_cliente, _nop_pct, _nop_supa   # noqa
        tot = 0
        for i in range(9):
            dia = (datetime.now(BRT) - timedelta(days=i)).strftime('%Y-%m-%d')
            L = []
            for r in kv.jget(P + 'rxs:' + dia, []) or []:
                if not r.get('cid') or r.get('pl') is None:
                    continue
                conta = str(r.get('uk') or '').split(':')[0]
                try:
                    cli = _nop_cliente(conta) or {}
                    bot = cli.get('bot_name') or 'sem bot'
                    st, lu = r2(float(r.get('stake') or 0)), r2(float(r.get('pl') or 0))
                    L.append({'contract_id': str(r['cid']), 'deriv_id': conta, 'cliente_id': cli.get('id'), 'bot_name': bot, 'ferramenta': 'precisao-' + str(r.get('tipo') or 'x'),
                              'conta': 'real' if r.get('real') else 'demo', 'stake': st, 'lucro': lu, 'resultado': 'won' if lu > 0 else 'lost',
                              'symbol': str(r.get('sym') or '')[:30], 'tipo': str(r.get('lado') or '')[:30], 'markup_usd': round(st * _nop_pct(bot) / 100, 4) if r.get('real') else 0,
                              'criado_em': datetime.fromtimestamp(int(r.get('t') or time.time()), timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')})
                except Exception as e:
                    log('extrato antigo', str(e)[:100])
            for j in range(0, len(L), 100):
                try:
                    _nop_supa('operacoes?on_conflict=contract_id', 'POST', L[j:j + 100], {'Prefer': 'resolution=ignore-duplicates,return=minimal'})
                    tot += len(L[j:j + 100])
                except Exception as e:
                    log('extrato antigo grava', str(e)[:150])
        log('extrato antigo: %d contratos' % tot)
    tm = threading.Timer(30, vai)
    tm.daemon = True
    tm.start()


NOME_FERR = {'sinais-vip': 'Sinais VIP', 'precisao-ou': 'Precisão · Over/Under', 'precisao-df': 'Precisão · Differs', 'precisao-sd': 'Precisão · Sobe/Desce', 'precisao-o3': 'Precisão · Over 3/Under 6', 'precisao-o4': 'Precisão · Over 4/Under 5',
             'double': 'Alpha Double', 'clique': 'Alpha Clique', 'clique2': 'Clique 2.0', 'orbita': 'Alpha Órbita', 'visao': 'Alpha Visão', 'pulso': 'Alpha Pulso', 'auto': 'Automação', 'guardiao': 'Alpha Guardião'}


def _wilson(k, n, z=1.96):
    if not n:
        return None, None
    p = k / float(n)
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(max(0, c - m) * 100, 1), round(min(1, c + m) * 100, 1)


def noites_calc(rows, corte=12, meta=0.0, stop=0.0):
    """V2.6: agrupa as operações por noite (de 'corte' h até 'corte' h do dia seguinte, horário de Brasília)"""
    ops = []
    for r in rows:
        try:
            s = str(r.get('criado_em') or '').replace('Z', '+00:00')
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            ops.append((dt.timestamp(), str(r.get('ferramenta') or '?'), float(r.get('lucro') or 0), str(r.get('resultado')) == 'won'))
        except Exception:
            continue
    ops.sort()
    N = {}
    for ts, fe, pl, w in ops:
        k = (datetime.fromtimestamp(ts, BRT) - timedelta(hours=corte)).strftime('%Y-%m-%d')
        N.setdefault(k, []).append((ts, fe, pl, w))
    noites, ferrs = [], set()
    for k in sorted(N):
        L = N[k]
        por, cum, pico, dd, sim, fim_sim = {}, 0.0, 0.0, 0.0, None, None
        for ts, fe, pl, w in L:
            ferrs.add(fe)
            b = por.setdefault(fe, {'n': 0, 'w': 0, 'pl': 0.0, 'c': 0.0, 'pk': 0.0, 'dd': 0.0})
            b['n'] += 1; b['w'] += 1 if w else 0; b['pl'] += pl
            b['c'] += pl; b['pk'] = max(b['pk'], b['c']); b['dd'] = min(b['dd'], b['c'] - b['pk'])
            cum += pl; pico = max(pico, cum); dd = min(dd, cum - pico)
            if sim is None and ((meta > 0 and cum >= meta) or (stop > 0 and cum <= -stop)):
                sim, fim_sim = cum, ts
        noites.append({'noite': k, 'ini': int(L[0][0]), 'fim': int(L[-1][0]), 'n': len(L), 'w': sum(1 for x in L if x[3]), 'pl': round(cum, 2), 'pico': round(pico, 2), 'queda': round(dd, 2),
                       'sim': round(sim if sim is not None else cum, 2), 'sim_bateu': ('meta' if sim is not None and sim > 0 else 'stop' if sim is not None else None),
                       'sim_hora': int(fim_sim) if fim_sim else None,
                       'por': {fe: {'n': b['n'], 'w': b['w'], 'pl': round(b['pl'], 2), 'queda': round(b['dd'], 2)} for fe, b in por.items()}})

    def resumo(vals, acertos=None):
        n = len(vals)
        pos = sum(1 for v in vals if v > 0)
        lo, hi = _wilson(pos, n)
        seq = mx = 0
        for v in vals:
            seq = seq + 1 if v <= 0 else 0
            mx = max(mx, seq)
        med = sum(vals) / n if n else 0
        dp = math.sqrt(sum((v - med) ** 2 for v in vals) / (n - 1)) if n > 1 else 0
        r = {'noites': n, 'positivas': pos, 'pct': round(pos * 100.0 / n, 1) if n else None, 'ic': [lo, hi], 'prox': round((pos + 1) * 100.0 / (n + 2), 1) if n else None,
             'total': round(sum(vals), 2), 'media': round(med, 2), 'dp': round(dp, 2), 'pior': round(min(vals), 2) if vals else None, 'melhor': round(max(vals), 2) if vals else None,
             'seq_neg': mx}
        if acertos:
            r['ops'], r['acerto_op'] = acertos[0], round(acertos[1] * 100.0 / acertos[0], 1) if acertos[0] else None
        return r
    tot = resumo([x['pl'] for x in noites], (sum(x['n'] for x in noites), sum(x['w'] for x in noites)))
    tot['pico_pos'] = sum(1 for x in noites if x['pico'] > 0)
    sim = resumo([x['sim'] for x in noites])
    sim['metas'] = sum(1 for x in noites if x['sim_bateu'] == 'meta')
    sim['stops'] = sum(1 for x in noites if x['sim_bateu'] == 'stop')
    porf = {}
    for fe in sorted(ferrs):
        vals = [x['por'][fe]['pl'] for x in noites if fe in x['por']]
        porf[fe] = resumo(vals, (sum(x['por'][fe]['n'] for x in noites if fe in x['por']), sum(x['por'][fe]['w'] for x in noites if fe in x['por'])))
        porf[fe]['nome'] = NOME_FERR.get(fe, fe)
        porf[fe]['pior_queda'] = min([x['por'][fe]['queda'] for x in noites if fe in x['por']] or [0])
    return {'noites': noites[::-1], 'total': tot, 'sim': sim, 'por': porf, 'nomes': {fe: NOME_FERR.get(fe, fe) for fe in ferrs}}


def log(*a):
    _log('[NuvemPrecisao]', *a)


def r2(v):
    return round(float(v) + 1e-9, 2)


def ceil2(v):
    return math.ceil(float(v) * 100 - 1e-6) / 100.0


def piso_deg(u):   # V2.15: trava em degraus — piso = 50% do último degrau atingido pelo maior lucro da sessão
    D = float(u.get('D') or 0)
    pico = float((u.get('sessao') or {}).get('pico') or 0)
    if D <= 0 or pico < D - 1e-9:
        return 0.0
    dp = int(u.get('dgp') or 0)   # DEGRAU-PCT-V1: com %, a partir de D guarda essa % do maior lucro e vai subindo junto
    if dp > 0:
        return r2(math.floor(pico * dp + 1e-6) / 100.0)
    return r2(math.floor(pico / D + 1e-9) * D * 0.5)


def f2(v):
    return ('−' if v < 0 else '+') + '$%.2f' % abs(v)


def tamanhos(u):
    G = int(u.get('G', 0))
    gr = G if int(u.get('Gr', -1)) < 0 else int(u['Gr'])
    return [G + 1] + [gr + 1] * (max(1, int(u.get('C') or 1)) - 1)


def fim_do_ciclo(n, tam):
    """índice da última entrada do ciclo onde está a entrada n (e o número do ciclo)"""
    a = 0
    for j, t in enumerate(tam):
        if n < a + t:
            return a + t - 1, j
        a += t
    return a - 1, len(tam) - 1


def contrato(fila, lado):
    if fila == 'ou':
        return ('DIGITOVER', '2') if 'OVER' in lado else ('DIGITUNDER', '7')
    if fila in ('o3', 'o4'):   # V2.7: a barreira vem do próprio sinal (OVER 3 / UNDER 6 · OVER 4 / UNDER 5)
        return ('DIGITOVER' if 'OVER' in lado else 'DIGITUNDER'), ''.join(ch for ch in lado if ch.isdigit())
    if fila == 'df':
        return 'DIGITDIFF', str(int(''.join(ch for ch in lado if ch.isdigit()) or 0))
    return ('CALL', None) if lado == 'SOBE' else ('PUT', None)


class Trabalhador(object):
    """uma conta ligada: fila de compras + conferência dos contratos (thread própria)"""

    def __init__(self, nv, conta):
        self.nv, self.conta, self.q, self.c, self.vivo = nv, conta, queue.Queue(), None, True
        threading.Thread(target=self.laco, daemon=True).start()

    def laco(self):
        while self.vivo:
            try:
                job = self.q.get(timeout=0.4)
            except queue.Empty:
                job = None
            try:
                u = self.nv.cfg(self.conta)
                if not u:
                    continue
                if self.c is None or self.c.tok != u.get('tok'):
                    if self.c:
                        self.c.fecha()
                    self.c = Conexao(u.get('tok', ''), u.get('conta') or self.conta.split(':')[0])   # V2: self.conta = 'conta:fila'
                if job:
                    try:
                        self.compra(u, job)
                    except PermissionError:
                        raise
                    except Exception as e:   # V2.3: antes o erro sumia e o sinal ficava preso (o robô parava de entrar sem avisar)
                        log('compra', self.conta[-6:], e)
                        if self.c:
                            self.c.fecha()
                        self.perdeu_entrada(job, '⚠ %s não entrou: a conexão com a Deriv falhou (%s). O robô segue no próximo sinal.' % (
                            'A entrada' if not job['g'] else 'O G%d' % job['g'], str(e)[:80] or type(e).__name__))
                else:
                    self.confere()
                    if self.nv.ligado(self.conta) and time.time() - self.c.ult > 20:
                        self.c.req({'ping': 1}, 8)
                    if not self.nv.ligado(self.conta) and not (self.nv.cfg(self.conta).get('abertos')):
                        self.vivo = False
                        self.nv.trab.pop(self.conta, None)
            except PermissionError:
                if self.nv.ligado(self.conta):
                    self.nv.para(self.conta, 'SUA SESSÃO NA DERIV EXPIROU: abra o Alpha Sinais Precisão e ligue o robô de novo')
            except Exception as e:
                log('trab', self.conta[-3:], e)
                if time.time() - getattr(self, '_aviso_t', 0) > 120 and self.nv.ligado(self.conta):   # V2.3: mostra no registro (no máx. a cada 2 min)
                    self._aviso_t = time.time()
                    self.nv.op_log(self.conta, {'t': int(time.time()), 'aviso': '⚠ Conexão com a Deriv com problema (%s): tentando de novo.' % (str(e)[:80] or type(e).__name__)})
                time.sleep(1)

    def perdeu_entrada(self, job, motivo):
        self.nv.op_log(self.conta, {'t': int(time.time()), 'aviso': motivo})
        with self.nv.trava(self.conta):
            u = self.nv.cfg(self.conta)
            cc = u.get('ciclo') or {}
            if cc.get('k') == job['k'] and cc.get('g') == job['g']:
                cc['aberto'] = False
                if float(cc.get('perda') or 0) > 0:
                    cc['perdeu'], cc['pul'] = True, 0   # o que já perdeu é recuperado no próximo sinal
                else:
                    cc = {}
                u['ciclo'] = cc
                self.nv.salva(self.conta, u)

    def compra(self, u, job):
        if not self.nv.ligado(self.conta):
            return
        cc0 = u.get('ciclo') or {}
        if cc0.get('k') != job['k'] or cc0.get('g') != job['g'] or not cc0.get('aberto'):   # V2.3: a sala já seguiu sem este passo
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
                cc1['comprou'] = job['g']   # V2.3: este passo foi comprado de verdade
            u.setdefault('abertos', []).append({'cid': b.get('contract_id'), 'stake': float(b.get('buy_price') or job['stake']), 'g': job['g'], 'n': job['n'],
                                                'k': job['k'], 'sym': job['sym'], 'lado': job['lado'], 't': int(time.time())})
            self.nv.salva(self.conta, u)

    def confere(self):
        u = self.nv.cfg(self.conta)
        ab = u.get('abertos') or []
        if u.get('avp'):   # V2.13: avisos do ciclo cujo sinal já não tem contrato aberto
            with self.nv.trava(self.conta):
                u = self.nv.cfg(self.conta)
                ks = {p.get('k') for p in (u.get('abertos') or [])}
                fica = []
                for a in (u.get('avp') or []):
                    if a.get('k') in ks and time.time() - float(a.get('t') or 0) < 120:
                        fica.append(a)
                    else:
                        self.nv.op_log(self.conta, dict(a['reg'], t=int(time.time())))
                u['avp'] = fica
                self.nv.salva(self.conta, u)
                ab = u.get('abertos') or []
        if not ab:
            return
        fechados = []
        for p in list(ab):
            if time.time() - p['t'] < 1.5:
                continue
            r = self.c.req({'proposal_open_contract': 1, 'contract_id': p['cid']}, 6)
            q = r.get('proposal_open_contract') or {}
            if r.get('error'):
                if time.time() - p['t'] > 600:
                    fechados.append((p, None, {}))
                continue
            if q.get('is_sold') or q.get('status') in ('won', 'lost', 'sold'):
                fechados.append((p, r2(float(q.get('profit') or 0)), q))
        if not fechados:
            return
        parar = None
        with self.nv.trava(self.conta):
            u = self.nv.cfg(self.conta)
            ids = {f[0]['cid'] for f in fechados}
            u['abertos'] = [p for p in (u.get('abertos') or []) if p['cid'] not in ids]
            s = u.setdefault('sessao', {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'sinais': 0})
            for p, pl, q in fechados:
                if pl is None or not self.nv.kv.setnx(P + 'contou:%s' % p['cid'], '1', 86400 * 3):
                    continue
                s['pl'], s['n'] = r2(s['pl'] + pl), s['n'] + 1
                s['w' if pl > 0 else 'l'] += 1
                if float(u.get('D') or 0) > 0:   # V2.15: trava em degraus
                    s['pico'] = max(float(s.get('pico') or 0), s['pl'])
                    _pz = piso_deg(u)
                    if _pz > float(s.get('piso') or 0) + 1e-9:
                        s['piso'] = _pz
                        self.nv.op_log(self.conta, {'t': int(time.time()), 'aviso': '🪜 Degrau: o lucro chegou a %s · o robô guarda %s (não faz entrada que possa descer abaixo disso)' % (f2(s['pico']), f2(_pz))})
                self.nv.op_log(self.conta, {'t': int(time.time()), 'sym': p['sym'], 'lado': p['lado'], 'g': p['g'], 'stake': p['stake'], 'pl': pl, 'cid': p['cid']})
                sala_ok = (u.get('sv') or {}).get('%s|%s' % (p.get('k'), p.get('g')))
                if p.get('cid'):
                    p2 = dict(p, fila=u.get('fila'))
                    extrato(str(u.get('conta') or self.conta.split(':')[0]), u.get('tipo'), p2, pl)   # V2.5 · V2.6: com a sala
                try:   # V2.2: Robô x Sala
                    def _ep(a):
                        try:
                            return int(q.get(a + '_tick_time') or 0) or None
                        except Exception:
                            return None
                    rec = {'t': int(time.time()), 'tipo': u.get('fila'), 'uk': self.conta, 'real': u.get('tipo') == 'real', 'sym': p['sym'], 'lado': p['lado'],
                           'k': p.get('k'), 'g': p['g'], 'stake': p['stake'], 'pl': pl, 'won': pl > 0, 'sala': sala_ok, 'buy_t': p.get('t'), 'cid': p.get('cid'),
                           'ex_ep': _ep('exit'), 'ex_q': str(q.get('exit_tick_display_value') or q.get('exit_tick') or ''),
                           'en_ep': _ep('entry'), 'en_q': str(q.get('entry_tick_display_value') or q.get('entry_tick') or '')}
                    if not rec['ex_ep']:
                        rec['chaves'] = sorted(q.keys())[:60]
                    self.nv.rxs(rec)
                    self.nv.diario(u.get('fila'), u.get('tipo') == 'real', pl)   # V2.14
                except Exception as _e:
                    log('rxs', _e)
                if sala_ok is not None and sala_ok != (pl > 0):
                    self.nv.op_log(self.conta, {'t': int(time.time()), 'aviso': '⚠ Diferença: no %s a sala marcou %s, mas o seu contrato na Deriv deu %s (contrato %s).' % (
                        'G%d' % p['g'] if p['g'] else 'SG', 'WIN' if sala_ok else 'LOSS', 'WIN' if pl > 0 else 'LOSS', p['cid'])})
                tv, tp = int(u.get('trava') or 0), float(u.get('tp') or 0)
                if tv and tp > 0 and not u.get('travaOn') and s['pl'] >= max(tp * tv / 100.0, float(u.get('base') or 0.35)) - 1e-9:
                    u['travaOn'] = True
                    self.nv.op_log(self.conta, {'t': int(time.time()), 'aviso': '🔒 Trava de lucro ligada (passou de %d%% da meta): se vier um LOSS, o robô para e segura o lucro.' % tv})
                elif pl <= 0 and u.get('travaOn'):
                    parar = '🔒 TRAVA DE LUCRO: perdeu depois de passar de %d%% da meta · resultado %s' % (int(u.get('trava') or 0), f2(s['pl']))
            cc = u.get('ciclo') or {}
            livre = not u['abertos'] and not cc.get('aberto')
            if not parar and livre:
                tp, mx = float(u.get('tp') or 0), int(u.get('nsin') or 0)
                if tp > 0 and s['pl'] >= tp - 1e-9 and not cc.get('perdeu'):
                    parar = '🎯 META ATINGIDA: %s' % f2(s['pl'])
                elif u.get('pararCiclo'):
                    parar = u.pop('pararCiclo')
                elif mx > 0 and int(s.get('sinais') or 0) >= mx and not cc.get('perdeu'):
                    parar = '✔ FEZ OS %d SINAIS QUE VOCÊ PEDIU · resultado %s' % (mx, f2(s['pl']))
            self.nv.salva(self.conta, u)
        if parar and self.nv.ligado(self.conta):
            self.nv.para(self.conta, parar)


class Nuvem(object):
    def __init__(self, sala):
        self.sala, self.kv = sala, KV()
        self.trab, self.lock, self.locks, self.tgc = {}, threading.Lock(), {}, {}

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
        fl = conta.split(':')[1] if ':' in conta else ''
        if fl in NOMEF and NOMEF[fl] not in motivo:
            motivo = '%s · robô %s' % (motivo, NOMEF[fl])   # V2: diz qual dos robôs parou
        self.liga(conta, False)
        with self.trava(conta):
            u = self.cfg(conta)
            u['parado'], u['t_parou'] = motivo, int(time.time())
            self.salva(conta, u)
        self.op_log(conta, {'t': int(time.time()), 'aviso': motivo})
        log('%s…%s parado: %s' % (conta[:3], conta[-3:], motivo))

    def migra(self):
        """V2: robôs ligados no V1 (chave = conta) passam para a chave conta:fila"""
        try:
            L, novo, mudou = self.lista(), [], False
            for c in L:
                if ':' in c:
                    novo.append(c); continue
                u = self.cfg(c)
                fl = u.get('fila') if u.get('fila') in GTOP else None
                if not fl:
                    mudou = True; continue
                uk = c + ':' + fl
                if not self.cfg(uk):
                    self.kv.jset(P + 'u:' + uk, u, ex=86400 * 30)
                    self.kv.jset(P + 'ops:' + uk, self.kv.jget(P + 'ops:' + c, []) or [], ex=86400 * 30)
                    self.liga(uk, self.ligado(c))
                self.liga(c, False)
                if uk not in novo:
                    novo.append(uk)
                mudou = True
            if mudou:
                self.kv.jset(P + 'lista', novo)
                log('migrou para conta:fila', len(novo))
        except Exception as e:
            log('migra', e)

    def diario(self, fila, real, pl):   # V2.14: resultado dos robôs por dia, sala e conta (demo/real) — guarda 400 dias
        try:
            k = P + 'diario:' + datetime.now(BRT).strftime('%Y-%m-%d')
            with self.lock:
                D = self.kv.jget(k, {}) or {}
                x = D.setdefault('%s|%s' % (fila, 'real' if real else 'demo'), {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0})
                x['pl'] = round(float(x['pl']) + float(pl), 2)
                x['n'] += 1
                x['w' if pl > 0 else 'l'] += 1
                self.kv.jset(k, D, ex=86400 * 400)
        except Exception as e:
            log('diario', e)

    def rxs(self, rec):   # V2.2: livro Robô x Sala (por dia, BRT)
        k = P + 'rxs:' + datetime.now(BRT).strftime('%Y-%m-%d')
        with self.lock:
            L = self.kv.jget(k, []) or []
            L.insert(0, rec)
            self.kv.jset(k, L[:3000], ex=86400 * 8)

    def res_dia(self, fila, d):   # V2.9: só a sequência W/L de um dia (mais novo primeiro); dias passados ficam guardados prontos no Redis
        hoje = datetime.now(BRT).strftime('%Y-%m-%d')
        if d != hoje:
            c = self.kv.get(P + 'rs:' + fila + ':' + d)
            if c is not None:
                return c
        h = None
        if d == hoje and getattr(self.sala, 'pid', None) == os.getpid():   # V2.10: só no processo da sala (nos outros a cópia do dia fica velha e ocupa memória)
            try:
                h = self.sala.filas[fila].dia()
            except Exception:
                h = None
        h = h or self.kv.jget(SP.P + fila + ':dia:' + d) or {}
        r = ''.join('W' if x.get('res') == 'win' else 'L' for x in (h.get('ciclos') or []) if x.get('res') in ('win', 'loss'))
        h = None
        if d != hoje:
            self.kv.set(P + 'rs:' + fila + ':' + d, r, ex=86400 * 40)
        return r

    def seq_loss(self, fila):   # V2.8: quantos LOSS seguidos a sala deu agora (V2.9: lê só a sequência W/L, com cache de 3 s)
        c = getattr(self, '_sl', {}).get(fila)
        if c and time.time() - c[0] < 3:
            return c[1]
        n = 0
        for i in range(2):
            sq = self.res_dia(fila, (datetime.now(BRT) - timedelta(days=i)).strftime('%Y-%m-%d'))
            k = len(sq) - len(sq.lstrip('L'))
            n += k
            if k < len(sq):
                break
        if not hasattr(self, '_sl'):
            self._sl = {}
        self._sl[fila] = (time.time(), n)
        return n

    def depois_loss(self, fila):   # V2.8: depois de N LOSS seguidos da sala, o sinal seguinte ganhou quantas vezes (30 dias)
        c = getattr(self, '_dl', {}).get(fila)
        if c and time.time() - c[0] < 1800 and '6' in c[1]:
            return c[1]
        if not hasattr(self, '_dl_lock'):
            self._dl_lock = threading.Lock()
        with self._dl_lock:   # V2.9: um cálculo por vez (antes vários pedidos juntos carregavam 30 dias inteiros cada um)
            c = getattr(self, '_dl', {}).get(fila)
            if c and time.time() - c[0] < 1800:
                return c[1]
            sq = ''.join(self.res_dia(fila, (datetime.now(BRT) - timedelta(days=i)).strftime('%Y-%m-%d')) for i in range(30))[::-1]
            r = {}
            for N in (0, 1, 2, 3, 4, 5, 6):
                tot = ok = 0
                for i in range(N, len(sq)):
                    if N == 0 or sq[i - N:i] == 'L' * N:
                        tot += 1
                        ok += 1 if sq[i] == 'W' else 0
                r[str(N)] = {'n': tot, 'win': ok, 'pct': round(ok * 100.0 / tot, 1) if tot else None}
            if not hasattr(self, '_dl'):
                self._dl = {}
            self._dl[fila] = (time.time(), r)
            return r

    def trabalhador(self, conta):
        t = self.trab.get(conta)
        if t is None or not t.vivo:
            t = self.trab[conta] = Trabalhador(self, conta)
        return t

    # ---------- eventos da sala ----------
    def evento(self, ev):
        for conta in self.lista():
            if not self.ligado(conta):
                continue
            try:
                with self.trava(conta):
                    self.decide(conta, ev)
            except Exception as e:
                log('decide', conta[-3:], e)
        if ev.get('ev') == 'res':   # depois do resultado da sala, quem tem contrato aberto confere logo
            for conta in self.lista():
                if conta in self.trab:
                    pass

    def segue(self, u, ev):
        if u.get('fila') != ev['tipo']:
            return False
        if ev['tipo'] in ('ou', 'o3', 'o4'):   # V2.7: "só Over" / "só Under" também nas salas novas
            ld = u.get('lado') or 'os2'
            return ld == 'os2' or (ld == 'over') == ('OVER' in ev['lado'])
        return True

    def stake(self, u, n, perda):
        base = float(u.get('base') or 0.35)
        if n <= 0 or perda <= 0:
            return r2(base)
        pm = float((u.get('pm') or {}).get(u['fila']) or PM0[u['fila']])
        return max(0.35, ceil2((perda + base * pm) / pm))

    def aviso_depois(self, u, conta, ev, reg):   # V2.13: o aviso do ciclo entra no registro depois do resultado do último contrato
        if any(p.get('k') == ev['k'] for p in (u.get('abertos') or [])):
            u.setdefault('avp', []).append({'k': ev['k'], 'reg': reg, 't': time.time()})
        else:
            self.op_log(conta, reg)

    def decide(self, conta, ev):
        u = self.cfg(conta)
        if not u or u.get('fila') != ev['tipo']:
            return
        cc, tam = u.get('ciclo') or {}, tamanhos(u)
        NT = sum(tam)
        s = u.setdefault('sessao', {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'sinais': 0})
        if ev['ev'] == 'res':
            sv = u.setdefault('sv', {})   # V2.1: o que a sala marcou em cada passo (para conferir com o contrato)
            sv['%s|%s' % (ev['k'], ev['g'])] = bool(ev['ok'])
            if len(sv) > 30:
                for z in sorted(sv, key=lambda x: x)[:len(sv) - 30]:
                    sv.pop(z, None)
            if cc.get('perdeu') and not cc.get('aberto') and ev.get('fim') and not ev['ok'] and ev['k'] != cc.get('k'):
                cc['vl'] = int(cc.get('vl') or 0) + 1   # V2.8: a sala deu LOSS (outro sinal) enquanto o robô espera para recuperar
                u['ciclo'] = cc
            if cc.get('k') != ev['k'] or cc.get('g') != ev['g'] or not cc.get('aberto'):
                self.salva(conta, u)
                return
            if cc.get('comprou') != ev['g']:   # V2.3: a Deriv não confirmou a compra deste passo a tempo: não segue com gale às cegas
                self.op_log(conta, {'t': int(time.time()), 'aviso': '⚠ %s não foi confirmado pela Deriv a tempo: o robô não fez este passo e não segue os gales deste sinal.' % ('O SG' if not ev['g'] else 'O G%d' % ev['g'])})
                u['ciclo'] = {'perdeu': True, 'perda': cc.get('perda') or 0, 'n': max(0, int(cc.get('n') or 0) - 1), 'pul': 0} if float(cc.get('perda') or 0) > 0 else {}
                self.salva(conta, u)
                return
            if ev['ok']:
                u['ciclo'] = {}
            elif u.get('travaOn'):   # V2.11: trava de lucro ligada + LOSS: para na hora, antes do próximo gale (antes o gale já tinha sido comprado quando o robô via o LOSS)
                u['ciclo'] = {}
                self.salva(conta, u)
                self.liga(conta, False)
                threading.Thread(target=self.para, args=(conta, '🔒 TRAVA DE LUCRO: perdeu o %s depois de passar de %d%% da meta · parou sem fazer os gales e segurou o lucro' % (
                    'SG' if not ev['g'] else 'G%d' % ev['g'], int(u.get('trava') or 0))), daemon=True).start()
                return
            else:
                n = int(cc.get('n') or 0)
                cc['perda'] = r2(float(cc.get('perda') or 0) + float(cc.get('ult') or 0))
                fim, j = fim_do_ciclo(n, tam)
                if n >= fim or ev.get('fim'):
                    cc['aberto'] = False
                    if fim >= NT - 1:
                        self.aviso_depois(u, conta, ev, {'t': int(time.time()), 'aviso': '❌ Perdeu %s (−$%.2f)%s' % ('todos os %d ciclos' % len(tam) if len(tam) > 1 else 'o sinal inteiro', cc['perda'],
                                                                                                 ' · o robô vai parar, como você escolheu' if u.get('cFim') == 'parar' else ' · volta para a entrada inicial')})
                        if u.get('cFim') == 'parar':
                            u['pararCiclo'] = 'PAROU: perdeu %s, como você escolheu' % ('os %d ciclos' % len(tam) if len(tam) > 1 else 'o sinal')
                        cc = {}
                    else:
                        cc.update({'perdeu': True, 'n': fim, 'pul': 0, 't': time.time()})
                        self.aviso_depois(u, conta, ev, {'t': int(time.time()), 'aviso': '🔁 Ciclo %d de %d perdido (−$%.2f): a recuperação entra %s' % (
                            j + 1, len(tam), cc['perda'], 'no próximo sinal' if not int(u.get('pulo') or 0) else 'depois de pular %d sinal(is)' % int(u['pulo']))})
                u['ciclo'] = cc
            self.salva(conta, u)
            return
        # ev == 'entra'
        if not self.segue(u, ev):
            return
        g = int(ev['g'])
        if g == 0:
            if cc.get('aberto') and time.time() - float(cc.get('t') or 0) > 90 and not u.get('abertos'):   # V2.3: sinal anterior sem resposta: libera
                self.op_log(conta, {'t': int(time.time()), 'aviso': '⚠ O sinal anterior ficou sem resposta da Deriv: liberado para seguir este sinal.'})
                cc = {'perdeu': True, 'perda': cc.get('perda') or 0, 'n': cc.get('n') or 0, 'pul': 0} if float(cc.get('perda') or 0) > 0 else {}
                u['ciclo'] = cc
            if cc.get('aberto'):
                return
            cp = str(u.get('cp') or '')
            if cc.get('perdeu') and cp[:1] in ('l', 'm'):   # V2.8: recuperar só depois de N LOSS da sala ou de X minutos
                need = int(__import__('re').match(r'^[lm](\d+)', cp).group(1))   # RECUPERA-LOSS-PULO-V1: 'l2p3' = 2 LOSS
                if cp[0] == 'l':
                    falta, txt = int(cc.get('vl') or 0) < need, '⏳ Recuperação esperando a sala dar %d LOSS (%d de %d)' % (need, min(int(cc.get('vl') or 0), need), need)
                else:
                    seg = float(cc.get('t') or 0) + need * 60 - time.time()
                    falta, txt = seg > 0, '⏳ Recuperação esperando %d min (falta %d:%02d)' % (need, max(0, int(seg)) // 60, max(0, int(seg)) % 60)
                if falta:
                    if not cc.get('av'):
                        cc['av'] = 1
                        u['ciclo'] = cc
                        self.salva(conta, u)
                        self.op_log(conta, {'t': int(time.time()), 'aviso': txt + ' · pulou %s de %s' % (ev['lado'], SP.NOME.get(ev['sym'], ev['sym']))})
                    return
            if cc.get('perdeu'):
                pl_ = int(u.get('pulo') or 0) if not cp else (int(cp.split('p')[1]) if (cp[:1] == 'l' and 'p' in cp) else 0)   # RECUPERA-LOSS-PULO-V1
                if pl_ and int(cc.get('pul') or 0) < pl_:
                    cc['pul'] = int(cc.get('pul') or 0) + 1
                    u['ciclo'] = cc
                    self.salva(conta, u)
                    self.op_log(conta, {'t': int(time.time()), 'aviso': '⏭ Pulou o sinal %s de %s (pulo %d de %d antes de recuperar%s)' % (ev['lado'], SP.NOME.get(ev['sym'], ev['sym']), cc['pul'], pl_, ', depois do LOSS da sala' if cp else '')})
                    return
                n, perda = int(cc.get('n') or 0) + 1, float(cc.get('perda') or 0)
                if n > NT - 1:
                    u['ciclo'] = {}
                    self.salva(conta, u)
                    return
                self.op_log(conta, {'t': int(time.time()), 'aviso': '🔁 Recuperação: entra em %s · %s (recupera $%.2f)' % (ev['lado'], SP.NOME.get(ev['sym'], ev['sym']), perda)})
            else:
                mx = int(u.get('nsin') or 0)
                if mx > 0 and int(s.get('sinais') or 0) >= mx:
                    return
                esp = int(u.get('espera') or 0)
                if esp > 0 and self.seq_loss(u['fila']) < esp:
                    return   # V2.8: espera a sala dar N LOSS seguidos antes de começar
                if float(u.get('base_pct') or 0) > 0:   # V2.8: entrada = % da banca de agora (saldo do começo + resultado da sessão)
                    banca = float(u.get('saldo_ini') or 0) + float(s.get('pl') or 0) - sum(float(p['stake']) for p in (u.get('abertos') or []))
                    u['base'] = max(0.35, math.floor(banca * float(u['base_pct']) + 1e-6) / 100.0)
                n, perda = 0, 0.0
                s['sinais'] = int(s.get('sinais') or 0) + 1
        else:
            if cc.get('k') != ev['k'] or not cc.get('aberto') or cc.get('g') != g - 1:
                return
            n = int(cc.get('n') or 0) + 1
            fim, _j = fim_do_ciclo(int(cc.get('n') or 0), tam)
            if n > fim:
                return
            perda = float(cc.get('perda') or 0)
        st = self.stake(u, n, perda)
        aberto = sum(float(p['stake']) for p in (u.get('abertos') or []))
        Pl = float(s.get('pl') or 0) - aberto
        sl, tp = float(u.get('sl') or 0), float(u.get('tp') or 0)
        if sl > 0 and -Pl + st > sl + 1e-9:
            u['ciclo'] = {}
            self.salva(conta, u)
            threading.Thread(target=self.para, args=(conta, '⛔ a próxima entrada ($%.2f) passaria do seu limite de perda ($%.2f) · resultado %s' % (st, sl, f2(Pl))), daemon=True).start()
            return
        _pz = piso_deg(u)
        _ult = not int(u.get('dgm') or 0) or fim_do_ciclo(n, tam)[0] == n   # DEGRAU-ULTIMO-V1: com dgm so confere antes do ultimo gale do ciclo (no sinal novo para se o lucro ja voltou ao guardado)
        if _pz > 0 and ((Pl - st < _pz - 1e-9) if _ult else (Pl - st < -1e-9 or (n == 0 and Pl <= _pz + 1e-9))):   # DEGRAU-SALDO-V1: no meio do ciclo so faz o gale se o lucro cobrir · V2.15: a entrada poderia levar a sessão para baixo do piso
            u['ciclo'] = {}
            self.salva(conta, u)
            threading.Thread(target=self.para, args=(conta, '🪜 TRAVA EM DEGRAUS: guardou %s · a próxima entrada ($%.2f) poderia descer abaixo de %s' % (f2(Pl), st, f2(_pz))), daemon=True).start()
            return
        if g == 0 and tp > 0 and Pl >= tp and not cc.get('perdeu'):
            threading.Thread(target=self.para, args=(conta, '🎯 META ATINGIDA: %s' % f2(Pl)), daemon=True).start()
            return
        if st * 2 > 9990 and u['fila'] != 'df':
            threading.Thread(target=self.para, args=(conta, 'PARADO: a entrada de $%.2f passaria do limite da Deriv por operação' % st), daemon=True).start()
            return
        u['ciclo'] = {'k': ev['k'], 'g': g, 'n': n, 'perda': perda, 'ult': st, 'aberto': True, 'perdeu': False, 'pul': 0, 't': time.time()}
        self.salva(conta, u)
        self.trabalhador(conta).q.put({'fila': u['fila'], 'k': ev['k'], 'g': g, 'n': n, 'sym': ev['sym'], 'lado': ev['lado'], 'stake': st, 't': ev.get('t') or time.time()})

    def vigia(self):
        """no processo que lê os ticks da sala: mantém um trabalhador para quem tem contrato aberto"""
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

    # ---------- Telegram: a pessoa está no grupo? ----------
    def membro(self, pessoa, forca=False):
        c = self.tgc.get(pessoa)
        if c and time.time() - c[2] < (6 if forca else (300 if c[1] else 12)):
            return c[0], c[1]
        uid = self.kv.get('sala_dig:tguser:' + pessoa)
        if not uid:
            r = (False, False, time.time())
        else:
            cfg = self.sala.tg.cfg()
            ok, erro, j = SP._tg_call('getChatMember', {'chat_id': cfg['chat'], 'user_id': int(uid)})
            st = ((j or {}).get('result') or {}) if ok else {}
            s = st.get('status') or ''
            mem = s in ('creator', 'administrator', 'member') or (s == 'restricted' and bool(st.get('is_member')))
            ce = self.sala.tg.cfg_es() if (not mem and hasattr(self.sala.tg, 'cfg_es')) else None   # NUVEM-PRECISAO-ES-V1: vale o grupo em espanhol
            if ce:
                ok2, erro2, j2 = SP._tg_call('getChatMember', {'chat_id': ce['chat'], 'user_id': int(uid)})
                st2 = ((j2 or {}).get('result') or {}) if ok2 else {}
                s2 = st2.get('status') or ''
                mem = s2 in ('creator', 'administrator', 'member') or (s2 == 'restricted' and bool(st2.get('is_member')))
            r = (True, bool(mem), time.time())
        self.tgc[pessoa] = r
        return r[0], r[1]


def register_nuvem_precisao(app, sala):
    from flask import request, jsonify
    import re
    nv = Nuvem(sala)
    nv.migra()
    extrato_antigo(nv.kv)   # V2.6
    SP.HOOKS.append(nv.evento)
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
        cache[h] = (time.time(), info)
        return info, None

    cids = {}
    sald = {}

    def saldo_agora(d, info):   # SALDO-AGORA-V1: o saldo da conta lido de novo a cada 15 s (antes ficava até 10 min parado)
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


    def ids_do_token(tok):   # V2.4: todas as contas deste login (cache 10 min)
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

    @app.route('/api/sala-precisao/depois-loss', methods=['GET'])
    def _npr_depois_loss():   # V2.8: "Começar depois de" — quanto o sinal seguinte ganhou depois de N LOSS (30 dias)
        fl = request.args.get('tipo')
        fl = fl if fl in GTOP else 'ou'
        try:
            return jsonify({'ok': True, 'tipo': fl, 'depois_de_loss': nv.depois_loss(fl), 'seq_loss': nv.seq_loss(fl)})
        except Exception as e:
            return jsonify({'ok': False, 'erro': str(e)[:80]}), 500

    @app.route('/api/nuvem-precisao/acesso', methods=['POST'])
    def _npr_acesso():   # V2.4: a página/menu pergunta se este login pode usar o robô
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
        return jsonify({'ok': True, 'liberado': liberado(L, nv.kv)})

    @app.route('/api/admin/sala-precisao/acesso', methods=['GET', 'POST'])
    def _npr_acesso_adm():   # V2.4
        if not ok_admin():
            return jsonify({'ok': False, 'erro': 'sem acesso'}), 401
        if request.method == 'POST':
            d = request.get_json(silent=True) or {}
            a = acesso_cfg(nv.kv)
            if 'todos' in d:
                a['todos'] = bool(d['todos'])
            if 'ids' in d:
                raw = d['ids'] if isinstance(d['ids'], list) else re.split(r'[\s,;]+', str(d['ids']))
                a['ids'] = [x.strip().upper() for x in raw if re.match(r'^[A-Za-z]{2,4}\d{4,14}$', x.strip())][:200]
            nv.kv.jset(P + 'acesso', a)
        return jsonify({'ok': True, 'acesso': acesso_cfg(nv.kv)})

    def num(v, d, lo, hi):
        try:
            return max(lo, min(hi, float(str(v).replace(',', '.'))))
        except Exception:
            return d

    def unidade(d, cf=None):
        """V2: cada sala é um robô: chave conta:fila"""
        fl = (cf or {}).get('fila') or d.get('fila')
        fl = fl if fl in GTOP else 'ou'
        return str(d['conta']) + ':' + fl, fl

    def resumo(conta):
        out = {}
        for fl in GTOP:
            u = nv.cfg(conta + ':' + fl)
            if u:
                s = u.get('sessao') or {}
                out[fl] = {'ligado': nv.ligado(conta + ':' + fl), 'pl': s.get('pl', 0), 'sinais': s.get('sinais', 0), 'w': s.get('w', 0), 'l': s.get('l', 0),
                           'parado': u.get('parado') or '', 't_parou': u.get('t_parou'), 'abertos': len(u.get('abertos') or [])}
        return out

    def pessoa_ok(v):
        v = (v or '').strip()
        return v if re.match(r'^[A-Za-z0-9_-]{3,40}$', v) else ''

    @app.route('/api/sala-precisao/tg/status', methods=['GET'])
    def _npr_tg():
        p = pessoa_ok(request.args.get('pessoa'))
        if not p:
            return jsonify({'ok': False, 'erro': 'conta invalida'}), 400
        con, mem = nv.membro(p, forca=request.args.get('forca') == '1')
        ce = sala.tg.cfg_es() if (request.args.get('lang') == 'es' and hasattr(sala.tg, 'cfg_es')) else None
        return jsonify({'ok': True, 'conectado': con, 'membro': mem, 'grupo': (ce or sala.tg.cfg()).get('link')})

    @app.route('/api/nuvem-precisao/ligar', methods=['POST'])
    def _npr_ligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        cf = d.get('cfg') or {}
        conta, fila = unidade(d, cf)
        cdr = str(d['conta'])
        try:   # V2.4: robô em teste
            if not liberado(ids_do_token(str(d['token']).strip()), nv.kv):
                return jsonify({'ok': False, 'erro': 'Robô em teste: ainda não liberado para esta conta.', 'bloq': True}), 403
        except PermissionError:
            return jsonify({'ok': False, 'erro': 'sua sessão na Deriv expirou: entre de novo'}), 403
        p = pessoa_ok(d.get('pessoa'))
        con, mem = nv.membro(p, forca=True) if p else (False, False)
        if not mem:
            return jsonify({'ok': False, 'erro': 'entre no grupo do Telegram da Alpha Sinais Precisão (ou Alpha Señales Precisión) para ligar o robô (botão do Telegram na página)', 'tg': True}), 403
        if str(info.get('tipo')) == 'real':
            nvp = _nivel_plano(str(d.get('token') or ''))
            if nvp is None:
                return jsonify({'ok': False, 'erro': 'não consegui confirmar o seu plano agora; tente de novo em instantes'}), 503
            if nvp < 1:
                return jsonify({'ok': False, 'erro': 'Conta real exige o plano Sinais (ou superior). Na conta demo é liberado.'}), 403
        if not sala.ligada(fila):
            return jsonify({'ok': False, 'erro': 'a sala %s está desligada agora' % NOMEF[fila]}), 400
        u = nv.cfg(conta)
        if u.get('abertos'):
            return jsonify({'ok': False, 'erro': 'ainda tem contrato aberto; espere alguns segundos'}), 400
        gm = min(GTOP[fila], int(sala.filas[fila].cfg()['gmax']))
        G = int(num(cf.get('G'), gm, 0, gm))
        u.update({'conta': cdr, 'fila_uk': conta, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'], 'pessoa': p, 'parado': '', 't_lig': int(time.time()),
                  'fila': fila, 'lado': cf.get('lado') if cf.get('lado') in ('os2', 'over', 'under') else 'os2', 'base': num(cf.get('E'), 1, 0.35, 5000), 'G': G,
                  'C': int(num(cf.get('C'), 1, 1, 2)), 'Gr': int(num(cf.get('Gr'), -1, -1, gm)), 'pulo': int(num(cf.get('pulo'), 0, 0, 6)),
                  'trava': int(num(cf.get('tv'), 0, 0, 90)), 'tp': num(cf.get('W'), 0, 0, 1000000), 'sl': num(cf.get('L'), 0, 0, 1000000),
                  'nsin': int(num(cf.get('n'), 0, 0, 500)), 'cFim': 'parar' if cf.get('cFim') == 'parar' else 'reset', 'travaOn': False,
                  'sessao': {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'sinais': 0, 'ini': int(time.time())}, 'ciclo': {}, 'abertos': [], 'erros': 0,
                  'pm': u.get('pm') or {}})
        u['espera'] = int(num(cf.get('esp'), 0, 0, 6))   # V2.8
        u['D'] = num(cf.get('D'), 0, 0, 1000)   # V2.15: trava em degraus
        u['dgp'] = int(num(cf.get('dgp'), 0, 0, 100)) if int(num(cf.get('dgp'), 0, 0, 100)) in (30, 50, 70, 80) else 0   # DEGRAU-PCT-V1
        u['dgm'] = 1 if str(cf.get('dgm')) in ('1', 'ultimo') else 0   # DEGRAU-ULTIMO-V1: trava so antes do ultimo gale
        u['cp'] = str(cf.get('cp') or '') if str(cf.get('cp') or '') in ('l1', 'l2', 'l3', 'l4', 'l5', 'l6', 'm1', 'm3', 'm5', 'm10', 'm15') else ''
        if __import__('re').match(r'^l[1-6]p[1-6]$', str(cf.get('cp') or '')):   # RECUPERA-LOSS-PULO-V1: N LOSS da sala + pular X sinais
            u['cp'] = str(cf.get('cp'))
        u['base_pct'] = num(cf.get('P'), 0, 0, 20) if cf.get('Em') == 'pct' else 0
        if u['base_pct'] > 0:
            try:
                ac = [a for a in contas_do_token(u['tok']) if str(a.get('account_id')) == cdr]
                u['saldo_ini'] = float((ac[0] if ac else {}).get('balance') or info.get('saldo') or 0)
            except Exception:
                u['saldo_ini'] = float(info.get('saldo') or 0)
            if u['saldo_ini'] <= 0:
                return jsonify({'ok': False, 'erro': 'não consegui ler o saldo da conta para calcular a porcentagem; tente de novo'}), 503
            u['base'] = max(0.35, math.floor(u['saldo_ini'] * u['base_pct'] + 1e-6) / 100.0)
        if not (u['sl'] > 0):
            return jsonify({'ok': False, 'erro': 'coloque um limite de perda antes de ligar'}), 400
        nv.salva(conta, u)
        nv.liga(conta, True)
        L = nv.lista()
        if conta not in L:
            L.append(conta)
            nv.kv.jset(P + 'lista', L)
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '🤖 ROBÔ %s LIGADO · %s · conta %s · entrada %s · %s · meta $%.2f · limite $%.2f%s%s' % (
            NOMEF[fila].upper(), NOMEF[fila], info['tipo'].upper(), ('%s%% da banca ($%.2f de $%.2f)' % (('%g' % u['base_pct']).replace('.', ','), u['base'], u['saldo_ini'])) if u.get('base_pct') else '$%.2f' % u['base'],
            ('até G%d' % G) if G else 'sem gale', u['tp'], u['sl'], (' · %d sinais' % u['nsin']) if u['nsin'] else '', (' · começa depois de %d LOSS da sala' % u['espera']) if u['espera'] else '')})
        return jsonify({'ok': True, 'cfg': {k: v for k, v in u.items() if k != 'tok'}})

    @app.route('/api/nuvem-precisao/desligar', methods=['POST'])
    def _npr_desligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        uk, _fl = unidade(d)
        nv.para(uk, 'desligado por você' + (' (a entrada aberta termina normalmente)' if nv.cfg(uk).get('abertos') else ''))
        return jsonify({'ok': True})

    @app.route('/api/nuvem-precisao/limpar', methods=['POST'])
    def _npr_limpar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta, _fl = unidade(d)
        nv.kv.jset(P + 'ops:' + conta, [], ex=86400 * 30)
        if not nv.ligado(conta):
            with nv.trava(conta):
                u = nv.cfg(conta)
                if u:
                    u['sessao'], u['parado'] = {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'sinais': 0, 'ini': int(time.time())}, ''
                    nv.salva(conta, u)
        return jsonify({'ok': True})

    @app.route('/api/nuvem-precisao/estado', methods=['POST'])
    def _npr_estado():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta, _fl = unidade(d)
        u = nv.cfg(conta)
        if u:
            u['ligado'] = nv.ligado(conta)
        try:
            n = max(1, min(300, int(d.get('n') or 60)))
        except Exception:
            n = 60
        return jsonify({'ok': True, 'versao': VERSAO, 'cfg': {k: v for k, v in u.items() if k != 'tok'} if u else None, 'ops': (nv.kv.jget(P + 'ops:' + conta, []) or [])[:n],
                        'saldo': saldo_agora(d, info), 'tipo': info.get('tipo'), 'todas': resumo(str(d['conta']))})

    @app.route('/api/admin/sala-precisao/robos-dia', methods=['GET'])
    def _npr_robos_dia():   # V2.14: o resultado dos seus robôs por dia (demo e real separados) e o acumulado
        if not ok_admin():
            return jsonify({'ok': False, 'erro': 'sem acesso'}), 401
        try:
            n = max(1, min(120, int(request.args.get('dias') or 30)))
        except Exception:
            n = 30
        hj = datetime.now(BRT).date()
        out = []
        for i in range(n - 1, -1, -1):
            d = (hj - timedelta(days=i)).strftime('%Y-%m-%d')
            D = None
            L = nv.kv.jget(P + 'rxs:' + d)   # últimos 8 dias: o livro Robô x Sala tem todos os contratos do dia
            if True:
                if L:
                    D = {}
                    for r in L:
                        try:
                            x = D.setdefault('%s|%s' % (r.get('tipo'), 'real' if r.get('real') else 'demo'), {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0})
                            pl = float(r.get('pl') or 0)
                            x['pl'] = round(x['pl'] + pl, 2); x['n'] += 1; x['w' if pl > 0 else 'l'] += 1
                        except Exception:
                            pass
                    D['_fonte'] = 'rxs'
            if not D:
                D = nv.kv.jget(P + 'diario:' + d)
            if D:
                out.append({'dia': d, 'r': D})
        return jsonify({'ok': True, 'dias': out})

    @app.route('/api/admin/noites', methods=['GET'])
    def _npr_noites():   # V2.6: 🌙 Noites dos robôs (Extrato do Supabase, por noite)
        if not ok_admin():
            return jsonify({'ok': False, 'erro': 'sem acesso'}), 401
        try:
            from nuvem_digitos import _nop_supa
        except Exception:
            from backend.nuvem_digitos import _nop_supa   # noqa
        ids = [x for x in re.split(r'[\s,;]+', request.args.get('ids') or '') if re.match(r'^[A-Za-z]{2,4}\d{4,14}$', x)][:20]
        if not ids:
            return jsonify({'ok': False, 'erro': 'informe as contas (ex.: DOT123, ROT456)'}), 400
        try:
            dias = max(1, min(120, int(request.args.get('dias') or 30)))
            corte = max(0, min(23, int(request.args.get('corte') or 12)))
            meta = max(0.0, float(request.args.get('meta') or 0))
            stop = max(0.0, float(request.args.get('stop') or 0))
        except Exception:
            return jsonify({'ok': False, 'erro': 'parâmetro inválido'}), 400
        conta = request.args.get('conta') if request.args.get('conta') in ('real', 'demo') else None
        ferr = [x for x in re.split(r'[\s,;]+', request.args.get('ferr') or '') if re.match(r'^[a-z0-9-]{2,30}$', x)]
        desde = (datetime.now(timezone.utc) - timedelta(days=dias + 1)).strftime('%Y-%m-%dT%H:%M:%S')
        q = 'operacoes?select=ferramenta,lucro,resultado,criado_em&deriv_id=in.(%s)&criado_em=gte.%s&order=criado_em.asc' % (','.join(ids), desde)
        if conta:
            q += '&conta=eq.' + conta
        if ferr:
            q += '&ferramenta=in.(%s)' % ','.join(ferr)
        rows = []
        try:
            for off in range(0, 40000, 1000):
                L = _nop_supa(q + '&limit=1000&offset=%d' % off) or []
                rows.extend(L)
                if len(L) < 1000:
                    break
        except Exception as e:
            return jsonify({'ok': False, 'erro': 'Supabase: %s' % str(e)[:120]}), 502
        r = noites_calc(rows, corte, meta, stop)
        r.update({'ok': True, 'ops': len(rows), 'dias': dias, 'corte': corte, 'meta': meta, 'stop': stop, 'conta': conta or 'todas'})
        return jsonify(r)

    @app.route('/api/admin/sala-precisao/robo-x-sala', methods=['GET'])
    def _npr_rxs():   # V2.2
        s = os.environ.get('ADMIN_SENHA', '')
        if not s or (request.headers.get('X-Admin-Token') or request.args.get('senha', '')) != s:
            return jsonify({'ok': False, 'erro': 'sem acesso'}), 401
        tipo = request.args.get('tipo') if request.args.get('tipo') in GTOP else None
        dia = request.args.get('dia') or datetime.now(BRT).strftime('%Y-%m-%d')
        if not re.match(r'^\d{4}-\d{2}-\d{2}$', dia):
            return jsonify({'ok': False, 'erro': 'dia invalido'}), 400
        recs = [r for r in (nv.kv.jget(P + 'rxs:' + dia, []) or []) if not tipo or r.get('tipo') == tipo]
        cic = {}
        for fl in ([tipo] if tipo else list(GTOP)):
            for c in ((nv.kv.jget(SP.P + fl + ':dia:' + dia) or {}).get('ciclos') or []):
                cic['%s:%s:%s' % (fl, c.get('sym'), c.get('t'))] = c
        snap = {fl: (nv.kv.jget(SP.P + fl + ':snap') or {}) for fl in GTOP}
        tot = {'n': 0, 'ok': 0, 'res': 0, 'tick': 0, 'sem': 0, 'aberta': 0}
        por = {}
        linhas = []
        for r in recs:
            c, g = cic.get(r.get('k')), int(r.get('g') or 0)
            ps = (c or {}).get('passos') or []
            x = {'t': r.get('t'), 'tipo': r.get('tipo'), 'conta': str(r.get('uk') or '').split(':')[0][-4:], 'real': r.get('real'), 'sym': r.get('sym'), 'lado': r.get('lado'),
                 'g': g, 'stake': r.get('stake'), 'pl': r.get('pl'), 'won': r.get('won'), 'ex_ep': r.get('ex_ep'), 'ex_q': r.get('ex_q'), 'en_ep': r.get('en_ep'), 'en_q': r.get('en_q'),
                 'cid': r.get('cid'), 'conf': (c or {}).get('t') or (int(str(r.get('k')).split(':')[-1]) if str(r.get('k') or '').split(':')[-1].isdigit() else None)}
            if c and g < len(ps):
                pa = ps[g]
                x.update({'s_ep': pa.get('ep'), 's_q': pa.get('q'), 's_d': pa.get('d'), 's_ok': g == len(ps) - 1 and c.get('res') == 'win'})
            else:
                x['s_ok'] = r.get('sala')
            if not c:
                sn = snap.get(r.get('tipo')) or {}
                x['st'] = 'aberta' if sn.get('k') == r.get('k') else 'sem'
            elif g >= len(ps):
                x['st'] = 'sem'
            elif x['s_ok'] is not None and bool(x['s_ok']) != bool(r.get('won')):
                x['st'] = 'res'
            elif r.get('ex_ep') and x.get('s_ep') and int(r['ex_ep']) != int(x['s_ep']):
                x['st'] = 'tick'
            else:
                x['st'] = 'ok'
            if x['st'] in ('res', 'tick') and r.get('ex_ep') and x.get('s_ep'):
                x['dt'] = int(r['ex_ep']) - int(x['s_ep'])
            b = por.setdefault(r.get('tipo') or '?', {'n': 0, 'ok': 0, 'res': 0, 'tick': 0, 'sem': 0, 'aberta': 0})
            for z in (tot, b):
                z['n'] += 1
                z[x['st']] += 1
            linhas.append(x)
        return jsonify({'ok': True, 'versao': VERSAO, 'dia': dia, 'tipo': tipo, 'total': tot, 'por': por, 'linhas': linhas[:600]})

    log('%s registrada' % VERSAO)
    return nv
