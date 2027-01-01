# -*- coding: utf-8 -*-
"""NUVEM-MENTE-V1 — Alpha Mente: a IA do Claude le mercados REAIS da Trust
(Ethereum, Bitcoin, Ouro...), escolhe o melhor agora, decide direcao (alta/baixa),
opera MULT de verdade e EXPLICA cada decisao. Trade real; sem garantia de lucro.

Reusa a conexao da Trust (nuvem_ctrust) e o Redis (nuvem_digitos).
IA: api.anthropic.com/v1/messages (mesmo padrao do IA Contextual), modelo Haiku.
"""
import os, json, time, uuid, math, threading
import urllib.request, urllib.error

VERSAO = 'NUVEM-MENTE-V1'
P = 'nuvem_mente:'
K_LISTA = P + 'lista'
K_LIDER = P + 'lider'
MODELO = os.environ.get('MENTE_MODELO', 'claude-haiku-4-5-20251001')

NOME = {'cryETHUSD': 'Ethereum', 'cryBTCUSD': 'Bitcoin', 'BTCUSD-SIM': 'Bitcoin 24h',
        'XAUUSD-SIM': 'Ouro 24h', 'EURUSD-SIM': 'Euro 24h', 'XAGUSD-SIM': 'Prata 24h'}
MERC_OK = set(NOME.keys())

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
        _log('[Mente]', *a)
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


SISTEMA = (
    "Voce e um analista tecnico de trading. Recebe series de precos recentes (mais antigo -> mais novo) "
    "de alguns mercados reais. Escolha UM mercado com o setup mais claro AGORA e a direcao: "
    "UP (tendencia/rompimento de alta), DOWN (de baixa) ou WAIT (sem setup claro). "
    "De uma confianca honesta de 0 a 100 (raramente acima de 85; use WAIT e confianca baixa quando o mercado estiver lateral ou confuso). "
    "Explique em 1 ou 2 frases curtas, em portugues simples, citando o que viu (tendencia, rompimento, topos/fundos). "
    "Nunca prometa lucro. Responda SEMPRE pela ferramenta 'decisao'."
)
FERRAMENTA = {
    'name': 'decisao',
    'description': 'Decisao de trade a partir das series de preco.',
    'input_schema': {
        'type': 'object',
        'properties': {
            'mercado': {'type': 'string', 'description': 'o simbolo escolhido (exatamente um dos fornecidos)'},
            'direcao': {'type': 'string', 'enum': ['UP', 'DOWN', 'WAIT']},
            'confianca': {'type': 'integer', 'description': '0 a 100'},
            'motivo': {'type': 'string', 'description': '1-2 frases em portugues'},
            'ranking': {'type': 'array', 'items': {'type': 'object', 'properties': {
                'mercado': {'type': 'string'}, 'confianca': {'type': 'integer'}}, 'required': ['mercado', 'confianca']}},
        },
        'required': ['mercado', 'direcao', 'confianca', 'motivo', 'ranking'],
    },
}


def _ia_decide(series, markets, evitar=None):
    """series: {mk: [precos...]}. Retorna (dict, erro)."""
    key = os.environ.get('ANTHROPIC_API_KEY', '').strip().strip('"').strip("'").strip()
    if not key:
        return None, 'ANTHROPIC_API_KEY ausente no servidor'
    linhas = []
    for mk in markets:
        s = series.get(mk) or []
        if len(s) >= 6:
            linhas.append('%s (%s): %s' % (mk, NOME.get(mk, mk), ', '.join('%.5f' % v for v in s[-24:])))
    if not linhas:
        return None, 'sem dados de mercado (history vazio)'
    user = 'Series de precos recentes (mais antigo -> mais novo):\n' + '\n'.join(linhas)
    if evitar:
        user += ('\n\nEVITE operar nestes mercados agora (vieram de perda recente / estao ruins): %s. '
                 'Prefira OUTRO mercado com tendencia clara; so volte a um deles se o setup estiver muito obvio.'
                 % ', '.join(NOME.get(m, m) for m in evitar))
    user += '\n\nEscolha o melhor mercado e a direcao agora. Use WAIT se nada estiver claro.'
    corpo = {'model': MODELO, 'max_tokens': 500, 'system': SISTEMA, 'tools': [FERRAMENTA],
             'tool_choice': {'type': 'tool', 'name': 'decisao'}, 'messages': [{'role': 'user', 'content': user}]}
    req = urllib.request.Request('https://api.anthropic.com/v1/messages',
                                 data=json.dumps(corpo).encode('utf-8'), method='POST')
    req.add_header('content-type', 'application/json')
    req.add_header('x-api-key', key)
    req.add_header('anthropic-version', '2023-06-01')
    try:
        with urllib.request.urlopen(req, timeout=22) as r:
            d = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            det = e.read().decode()[:160]
        except Exception:
            det = str(e)
        return None, 'IA HTTP %s: %s' % (getattr(e, 'code', '?'), det)
    except Exception as e:
        return None, 'IA erro: %s' % str(e)[:120]
    for blk in (d.get('content') or []):
        if blk.get('type') == 'tool_use':
            return (blk.get('input') or {}), None
    return None, 'IA sem resposta estruturada'


def _hist(c, mkt, n=40):
    """Ultimos precos de fechamento do mercado (candles 1m; cai pra ticks)."""
    tentativas = [
        {'ticks_history': mkt, 'count': n, 'end': 'latest', 'style': 'candles', 'granularity': 60, 'underlying_symbol': mkt},
        {'ticks_history': mkt, 'count': n, 'end': 'latest', 'style': 'ticks', 'underlying_symbol': mkt},
        {'ticks_history': mkt, 'count': n, 'end': 'latest', 'style': 'candles', 'granularity': 60},
    ]
    for q in tentativas:
        try:
            m = c.req(q, 9)
            if m.get('candles'):
                out = [float(k.get('close')) for k in m['candles'] if k.get('close') is not None]
                if len(out) >= 6:
                    return out
            h = m.get('history') or {}
            if h.get('prices'):
                out = [float(x) for x in h['prices'] if x is not None]
                if len(out) >= 6:
                    return out
        except Exception:
            continue
    return []


class NuvemMente(object):
    def __init__(self):
        self.kv = KV()
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.pid = None
        self.lider = False
        self.trab = {}
        self.lock = threading.Lock()
        self._mr = {}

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

    def op_log(self, conta, reg):   # o push_alpha pode embrulhar
        k = P + 'ops:' + conta
        L = self.kv.jget(k, []) or []
        L.insert(0, reg)
        self.kv.jset(k, L[:200], ex=86400 * 30)

    def para(self, conta, motivo):   # o push_alpha pode embrulhar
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

    def vigia(self):
        while self.pid == os.getpid():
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

    # ---------- robô por conta ----------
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
                prox = float(u.get('prox') or 0)
                if time.time() < prox:
                    time.sleep(0.4)
                    continue
                self.analisa_e_opera(conta, c, u)
                u = self.cfg(conta)
                if not (u.get('rod') or {}).get('aberta'):
                    u['prox'] = time.time() + max(float(u.get('esp') or 4), 4)
                    self.salva(conta, u)
            except PermissionError:
                return self.para(conta, '⛔ SUA SESSÃO NA TRUST EXPIROU: abra o Alpha Mente e ligue de novo')
            except Exception as e:
                log('trabalha', conta[-3:], e)
                time.sleep(2)

    def analisa_e_opera(self, conta, c, u):
        ss = u.get('sess') or sess_nova()
        pl = float(ss.get('pl') or 0)
        val = r2(max(0.35, float(u.get('valor') or 5)))
        if float(u.get('stop') or 0) > 0 and max(0.0, -pl) + val > float(u['stop']) + 1e-9:
            return self.para(conta, '⛔ STOP PROTEGIDO: a próxima entrada (%s) passaria do limite de %s. Sessão: %s' % (f2(val), f2(u['stop']), fs(pl)))
        mercados = [m for m in (u.get('mercados') or []) if m in MERC_OK] or ['cryETHUSD']
        # cooldown: evita mercados que acabaram de dar perda, forcando rotacao
        agora = time.time()
        cd = {k: v for k, v in (ss.get('cd') or {}).items() if float(v) > agora}
        ss['cd'] = cd
        u['sess'] = ss
        evitar = list(cd.keys())
        if len(evitar) >= len(mercados):   # nunca bloqueia todos: mantem so o mais recente
            evitar = sorted(evitar, key=lambda k: cd[k], reverse=True)[:max(1, len(mercados) - 1)]
        series = {}
        for mk in mercados:
            s = _hist(c, mk, 40)
            if s:
                series[mk] = s
        dec, err = _ia_decide(series, mercados, evitar)
        ia = {'t': int(time.time())}
        if err or not dec:
            ia.update({'conf': 0, 'dir': 'WAIT', 'motivo': 'IA sem leitura agora (%s)' % (err or '—')})
            u['ia'] = ia
            u['fase'] = 'IA aguardando leitura'
            self.salva(conta, u)
            self.op_log(conta, {'t': int(time.time()), 'aviso': '⏸ IA não leu o mercado agora: %s' % (err or '—')})
            return
        mk = dec.get('mercado') if dec.get('mercado') in series else (mercados[0])
        direc = str(dec.get('direcao') or 'WAIT').upper()
        conf = int(num(dec.get('confianca'), 0, 0, 100))
        motivo = str(dec.get('motivo') or '')[:400]
        rank = []
        for it in (dec.get('ranking') or []):
            m2 = it.get('mercado')
            if m2 in MERC_OK:
                rank.append({'mk': m2, 'nome': NOME.get(m2, m2), 'conf': int(num(it.get('confianca'), 0, 0, 100))})
        if not rank:
            rank = [{'mk': mk, 'nome': NOME.get(mk, mk), 'conf': conf}]
        serie = series.get(mk) or []
        px = serie[-1] if serie else None
        varp = None
        if len(serie) >= 2 and serie[0]:
            varp = (serie[-1] - serie[0]) / serie[0] * 100.0
        ia.update({'conf': conf, 'dir': direc, 'mercado': mk, 'motivo': motivo,
                   'preco': px, 'var': (round(varp, 2) if varp is not None else None)})
        u['ia'] = ia
        u['ranking'] = rank
        u['serie'] = [round(v, 6) for v in serie[-42:]]
        cmin = int(num(u.get('cmin'), 60, 0, 100))
        self.salva(conta, u)   # garante ia/ranking/serie persistidos antes de abrir
        if direc in ('UP', 'DOWN') and conf >= cmin:
            self.abre(conta, c, u, mk, direc, conf, motivo)
        else:
            u['fase'] = 'IA aguardando (melhor %d%% < %d%%)' % (conf, cmin) if direc != 'WAIT' else 'IA aguardando setup'
            self.salva(conta, u)
            self.snap(conta, {'fase': 'espera', 'aberta': False})
            self.op_log(conta, {'t': int(time.time()), 'aviso': '⏸ Aguardou: %s (%d%%) · %s' % (NOME.get(mk, mk), conf, motivo[:120])})

    def abre(self, conta, c, u, mkt, direc, conf, motivo):
        ss = u.get('sess') or sess_nova()
        val = r2(max(0.35, float(u.get('valor') or 5)))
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
            if 'insufficient' in m.lower() or 'balance' in m.lower() or 'saldo' in m.lower():
                self.para(conta, '⛔ Saldo insuficiente.')
            return
        b = r.get('buy') or {}
        rd = int(ss.get('rds') or 0) + 1
        R = {'fase': 'on', 'rd': rd, 'aberta': True, 't0': time.time(), 'mk': mkt, 'dir': direc, 'mult': mv,
             'm': 1.0, 'mx': 1.0, 'alvo': alvo, 'conf': conf, 'tmax': int(num(u.get('tmax'), 180, 30, 1800)),
             'cid': str(b.get('contract_id')), 'st': float(b.get('buy_price') or val), 'pl': None, 'spot': None}
        u = self.cfg(conta)
        u['rod'] = R
        u['fase'] = 'Operando %s (%s) · %d%%' % (NOME.get(mkt, mkt), 'COMPRA' if direc == 'UP' else 'VENDA', conf)
        self.salva(conta, u)
        self.snap(conta, R)
        self.op_log(conta, {'t': int(time.time()), 'aviso': '🧠 %s em %s · %s %dx · alvo %s · %d%% — %s' % (
            'COMPRA' if direc == 'UP' else 'VENDA', NOME.get(mkt, mkt), f2(val), mv, fx(alvo), conf, motivo[:120])})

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
            time.sleep(0.4)
            return
        p = m.get('proposal_open_contract') or {}
        if not p:
            time.sleep(0.4)
            return
        bp = float(p.get('buy_price') or R['st']) or R['st']
        if p.get('current_spot') is not None:
            R['spot'] = float(p['current_spot'])
        aberto_ainda = not (p.get('is_sold') or p.get('status') in ('won', 'lost', 'sold'))
        if aberto_ainda and not R.get('_vendeu') and (time.time() - float(R.get('t0') or time.time())) > float(R.get('tmax') or 180):
            try:
                c.req({'sell': int(R['cid']), 'price': 0}, 6)
                R['_vendeu'] = True
                self.op_log(conta, {'t': int(time.time()), 'aviso': '⏱ Tempo limite: a IA fechou a operação (não bateu o alvo) e vai reanalisar.'})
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
            R['pl'] = r2(float(pr_))   # lucro/prejuízo AO VIVO
        elif p.get('bid_price') is not None:
            R['pl'] = r2(float(p.get('bid_price') or 0) - bp)
        if R['m'] > R.get('mx', 1) + 1e-6:
            R['mx'] = R['m']
        # atualiza a serie ao vivo com o spot (pro grafico mexer)
        if R.get('spot'):
            sv = u.get('serie') or []
            sv = (sv + [round(float(R['spot']), 6)])[-60:]
            u['serie'] = sv
        u['rod'] = R
        self.salva(conta, u)
        self.snap(conta, R)
        time.sleep(0.5)

    def fecha(self, conta, u, R):
        ss = u.get('sess') or sess_nova()
        res = float(R.get('pl') or 0)
        ss['rds'] = int(ss.get('rds') or 0) + 1
        ss['n'] = int(ss.get('n') or 0) + 1
        ss['pl'] = r2(float(ss.get('pl') or 0) + res)
        if res > 0:
            ss['w'] = int(ss.get('w') or 0) + 1
            ss['seg'] = 0
        else:
            ss['l'] = int(ss.get('l') or 0) + 1
            ss['seg'] = int(ss.get('seg') or 0) + 1
            cd = ss.get('cd') or {}
            if R.get('mk'):
                cd[R.get('mk')] = time.time() + 210   # evita esse mercado por ~3-4 analises
            ss['cd'] = cd
            self.op_log(conta, {'t': int(time.time()), 'aviso': '🔄 %s deu perda — vou procurar outro mercado nas próximas análises.' % NOME.get(R.get('mk'), R.get('mk'))})
        H = self.kv.jget(P + 'hist:' + conta, []) or []
        H.insert(0, {'t': int(time.time()), 'rd': ss['rds'], 'mk': R.get('mk'), 'dir': R.get('dir'), 'res': r2(res), 'm': round(float(R.get('mx') or 1), 3)})
        self.kv.jset(P + 'hist:' + conta, H[:300], ex=86400 * 7)
        u['sess'], u['rod'] = ss, None
        u['fase'] = 'Fechou %s: %s' % (NOME.get(R.get('mk'), R.get('mk')), fs(res))
        u['prox'] = time.time() + max(float(u.get('esp') or 4), 4)
        self.salva(conta, u)
        self.snap(conta, dict(R, fase='fim', aberta=False, res=r2(res)))
        self.op_log(conta, {'t': int(time.time()), 'cid': R.get('cid'), 'pl': r2(res), 'stake': R.get('st'),
                            'tipo': '%s · %s' % ('COMPRA' if R.get('dir') == 'UP' else 'VENDA', NOME.get(R.get('mk'), R.get('mk'))),
                            'nome': NOME.get(R.get('mk'), R.get('mk'))})
        self.op_log(conta, {'t': int(time.time()), 'aviso': '%s %s em %s · saiu em %s' % (
            '✅ WIN' if res > 0 else '❌ LOSS', fs(res), NOME.get(R.get('mk'), R.get('mk')), fx(R.get('mx') or 1))})
        if not self.ligado(conta):
            return
        pl = float(ss['pl'])
        if float(u.get('meta') or 0) > 0 and pl >= float(u['meta']) - 1e-9:
            return self.para(conta, '🎯 META BATIDA: %s' % fs(pl))
        if float(u.get('stop') or 0) > 0 and -pl >= float(u['stop']) - 1e-9:
            return self.para(conta, '⛔ STOP DA SESSÃO: %s' % fs(pl))
        fr = int(u.get('freio') or 0)
        if fr > 0 and int(ss.get('seg') or 0) >= fr:
            return self.para(conta, '🛑 FREIO: %d perdas seguidas. Parei pra proteger a banca. Sessão: %s' % (fr, fs(pl)))


def _nivel_plano(tok):
    return 99


def register_nuvem_mente(app):
    from flask import request, jsonify
    nv = NuvemMente()
    cache = {}

    def dono(d):
        tok, conta = str(d.get('token') or '').strip(), str(d.get('conta') or '').strip()
        if not tok or not conta:
            return None, 'faltou token ou conta'
        h = __import__('hashlib').sha256((tok + '|' + conta).encode()).hexdigest()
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

    @app.route('/api/nuvem-mente/ligar', methods=['POST'])
    def _nmente_ligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        cf = d.get('cfg') or {}
        mercados = [m for m in (cf.get('mercados') or []) if m in MERC_OK] or ['cryETHUSD']
        stop = r2(num(cf.get('stop'), 50, 1, 1000000))
        val = r2(num(cf.get('valor'), 5, 0.35, 5000))
        if stop < val:
            return jsonify({'ok': False, 'erro': 'o limite de perda precisa ser maior que o valor da entrada'}), 400
        u = nv.cfg(conta)
        u.update({'conta': conta, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'],
                  'parado': '', 't_lig': int(time.time()), 't_parou': None,
                  'mercados': mercados, 'valor': val, 'alvo': r2(num(cf.get('alvo'), 2.0, 1.1, 100)),
                  'stop': stop, 'meta': r2(num(cf.get('meta'), 0, 0, 1000000)), 'freio': int(num(cf.get('freio'), 3, 0, 20)),
                  'mult': int(num(cf.get('mult'), 100, 10, 1000)), 'cmin': int(num(cf.get('cmin'), 60, 0, 100)),
                  'esp': num(cf.get('esp'), 4, 4, 60), 'tmax': int(num(cf.get('tmax'), 180, 30, 1800)), 'sess': sess_nova(), 'rod': None, 'ia': {}, 'ranking': [], 'serie': [],
                  'prox': time.time() + 1, 'fase': 'Ligado · a IA vai analisar em instantes', 'v': VERSAO})
        nv.salva(conta, u)
        nv.liga(conta, True)
        L = nv.lista()
        if conta not in L:
            L.append(conta)
            nv.kv.jset(K_LISTA, L)
        nv.garante()
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '🧠 ALPHA MENTE LIGADA · %s · mercados: %s · entrada %s · alvo %s · conf mín %d%%' % (
            info['tipo'].upper(), ', '.join(NOME.get(m, m) for m in mercados), f2(val), fx(r2(num(cf.get('alvo'), 2.0, 1.1, 100))), int(num(cf.get('cmin'), 60, 0, 100)))})
        return jsonify({'ok': True, 'cfg': publico(u)})

    @app.route('/api/nuvem-mente/desligar', methods=['POST'])
    def _nmente_desligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        if nv.ligado(conta):
            nv.para(conta, '■ Desligado por você. Sessão: %s' % fs(((nv.cfg(conta).get('sess') or {}).get('pl')) or 0))
        return jsonify({'ok': True})

    @app.route('/api/nuvem-mente/sair', methods=['POST'])
    def _nmente_sair():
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

    @app.route('/api/nuvem-mente/zerar', methods=['POST'])
    def _nmente_zerar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        if nv.ligado(conta):
            return jsonify({'ok': False, 'erro': 'desligue a IA antes de zerar'}), 400
        u = nv.cfg(conta)
        u['sess'], u['parado'], u['ia'], u['ranking'], u['serie'] = sess_nova(), '', {}, [], []
        nv.salva(conta, u)
        nv.kv.jset(P + 'ops:' + conta, [], ex=86400 * 30)
        nv.kv.jset(P + 'hist:' + conta, [], ex=86400 * 7)
        return jsonify({'ok': True})

    @app.route('/api/nuvem-mente/estado', methods=['POST'])
    def _nmente_estado():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        nv.garante()   # religa a thread do robô se o Render reiniciou
        # reanexa esta conta ao loop se ela ficou ligada ou com operação aberta após um reinício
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
        r = jsonify({'ok': True, 'versao': VERSAO, 'saldo': info.get('saldo'),
                     'cfg': cf, 'ia': (u.get('ia') or {}), 'ranking': (u.get('ranking') or []),
                     'serie': (u.get('serie') or []), 'rod': nv.kv.jget(P + 'rod:' + conta) if u else None,
                     'ss': (u.get('sess') or {}), 'ops': (nv.kv.jget(P + 'ops:' + conta, []) or [])[:40]})
        r.headers['Cache-Control'] = 'no-store'
        return r

    @app.route('/api/nuvem-mente/diag', methods=['POST'])
    def _nmente_diag():
        """Testa history + IA SEM operar. Use na demo pra validar o cérebro."""
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        mercados = [m for m in (d.get('mercados') or ['cryETHUSD', 'BTCUSD-SIM', 'XAUUSD-SIM']) if m in MERC_OK]
        c = Conexao(str(d['token']).strip(), str(d['conta']))
        out = {'ok': True, 'ia_key': bool(os.environ.get('ANTHROPIC_API_KEY')), 'history': {}}
        series = {}
        for mk in mercados:
            s = _hist(c, mk, 40)
            series[mk] = s
            out['history'][mk] = {'n': len(s), 'amostra': s[-5:]}
        dec, e2 = _ia_decide(series, mercados)
        out['ia_decisao'] = dec
        out['ia_erro'] = e2
        try:
            c.fecha()
        except Exception:
            pass
        r = jsonify(out)
        r.headers['Cache-Control'] = 'no-store'
        return r

    @app.route('/api/admin/nuvem-mente', methods=['POST'])
    def _nmente_admin():
        d = request.get_json(silent=True) or {}
        if str(d.get('senha') or '') != os.environ.get('ADMIN_SENHA', '\x00'):
            return jsonify({'ok': False}), 403
        return jsonify({'ok': True, 'contas': nv.lista()})

    log('%s registrada' % VERSAO)
