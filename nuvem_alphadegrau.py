# -*- coding: utf-8 -*-
"""NUVEM-ALPHADEGRAU-V1 — o Alpha Degrau rodando NO SERVIDOR (funciona com o celular fechado).

Mesmas regras da página (bot-degrau.html):
- Contrato de dígito de 1 tick: entrada em Over/Under N e gale em OUTRA linha (mesmo lado); gale exato (recupera a perda + o lucro de 1 entrada).
- Gales por ciclo × ciclos de gale (a recuperação continua no ciclo seguinte; perdeu todos: recomeça ou para).
- Confirmar N dígitos do outro lado antes de entrar; HIT (entradas virtuais antes da real: N LOSS ou N WIN).
- Trocar mercado depois de N perdas seguidas (o mais calmo ou o mais agitado agora).
- Meta, stop loss (nenhuma entrada passa dele), trava de lucro (% da meta) e TRAVA EM DEGRAUS (D).
Rotas: POST /api/nuvem-alphadegrau/ligar|desligar|estado {token, conta[, cfg]} · GET /api/admin/nuvem-alphadegrau (X-Admin-Token)
"""
import os, json, time, math, uuid, threading, atexit, hashlib
from collections import deque

try:
    from nuvem_digitos import KV, Conexao, contas_do_token, digito_saida, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, Conexao, contas_do_token, digito_saida, log as _log   # noqa

VERSAO = 'NUVEM-ALPHADEGRAU-V1'
MERC = ['R_10', 'R_25', 'R_50', 'R_75', 'R_100', '1HZ10V', '1HZ25V', '1HZ50V', '1HZ75V', '1HZ100V']
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
P = 'nuvem_adg:'
K_LISTA, K_LIDER, K_MOTOR = P + 'lista', P + 'lider', P + 'motor'
TICKS = {s: deque(maxlen=200) for s in MERC}   # (epoch, dígito, subiu)


def _est_cfg(e):   # EST-DIGITOS-V1: estratégia (gatilho) vinda da tela
    try:
        if not isinstance(e, dict):
            return None
        seq = [str(x) for x in (e.get('seq') or [])][:8]
        if not seq or any(x not in ('A', 'B', '0', '1', '2', '3', '4', '5', '6', '7', '8', '9') for x in seq):
            return None
        return {'nome': str(e.get('nome') or 'estratégia')[:40], 'seq': seq, 'esp': int(max(0, min(20, int(float(e.get('esp') or 0)))))}
    except Exception:
        return None


def _est_casa(tok, d):
    return d >= 5 if tok == 'A' else (d <= 4 if tok == 'B' else d == int(tok))


def _est_txt(seq):
    return ' '.join(seq)
ULTQ = {}
PXQ = {s: deque(maxlen=300) for s in MERC}
EST = {'pausa': False, 'ws': '', 'ticks': 0}
LTK = {}
NOMEP = {'R_10': 'Vol 10', 'R_25': 'Vol 25', 'R_50': 'Vol 50', 'R_75': 'Vol 75', 'R_100': 'Vol 100', '1HZ10V': 'Vol 10 (1s)', '1HZ25V': 'Vol 25 (1s)', '1HZ50V': 'Vol 50 (1s)', '1HZ75V': 'Vol 75 (1s)', '1HZ100V': 'Vol 100 (1s)'}


def log(*a):
    try:
        _log('[NuvemAlphaDegrau]', *a)
    except Exception:
        print('[NuvemAlphaDegrau]', *a)


def r2(v):
    return round(float(v) + 1e-9, 2)


def sinal(v):
    v = float(v or 0)
    return ('+' if v >= 0 else '−') + '$%.2f' % abs(v)


# ---------- contratos (igual à página) ----------
def ganha(t, l, d):
    return d > l if t == 'over' else d < l


def chance(t, l):
    return (9 - l) / 10.0 if t == 'over' else l / 10.0


def nome_c(t, l):
    return ('Over ' if t == 'over' else 'Under ') + str(l)


def perde_fx(t, l):
    return ('0' if l == 0 else '0–%d' % l) if t == 'over' else ('9' if l == 9 else '%d–9' % l)


def agitacao(px):
    if len(px) < 10:
        return None
    s = 0.0
    for i in range(1, len(px)):
        if px[i - 1]:
            s += abs(px[i] - px[i - 1]) / px[i - 1]
    return s / (len(px) - 1)


# ═══ EXTRATO-NUVEM-V1: cada contrato da nuvem entra na tabela operacoes (Extrato e "Ao vivo" do admin) ═══

def _piso_deg(u, s):   # DEGRAU-NUVEM-V1: trava em degraus — a cada +$D de lucro guarda a metade (piso = 50% do último degrau atingido pelo maior lucro)
    try:
        D = float(u.get('D') or 0)
        pico = float((s or {}).get('pico') or 0)
    except Exception:
        return 0.0
    if D <= 0 or pico < D - 1e-9:
        return 0.0
    dp = int(u.get('dgp') or 0)   # DEGRAU-PCT-V1: com %, a partir de D guarda essa % do maior lucro e vai subindo junto
    if dp > 0:
        return round(math.floor(pico * dp + 1e-6) / 100.0 + 1e-9, 2)
    return round(math.floor(pico / D + 1e-9) * D * 0.5 + 1e-9, 2)


def _deg_sobe(u, s):   # DEGRAU-NUVEM-V1: depois de cada resultado; devolve o novo piso se subiu de degrau (senão None)
    if float(u.get('D') or 0) <= 0:
        return None
    s['pico'] = max(float(s.get('pico') or 0), float(s.get('pl') or 0))
    pz = _piso_deg(u, s)
    if pz > float(s.get('piso') or 0) + 1e-9:
        s['piso'] = pz
        return pz
    return None


def _extrato(conta, tipo, cid, sym, stake, pl, ferr, nome_feed, tp):
    def vai():
        try:
            from nuvem_digitos import _nop_cliente, _nop_pct, _nop_supa
        except Exception:
            from backend.nuvem_digitos import _nop_cliente, _nop_pct, _nop_supa   # noqa
        for i in range(3):
            try:
                cli = _nop_cliente(conta)
                bot = cli.get('bot_name') or 'sem bot'
                real = str(tipo) == 'real'
                st, lu = r2(float(stake or 0)), r2(float(pl or 0))
                L = {'contract_id': str(cid), 'deriv_id': conta, 'cliente_id': cli.get('id'), 'bot_name': bot, 'ferramenta': ferr,
                     'conta': 'real' if real else 'demo', 'stake': st, 'lucro': lu, 'resultado': 'won' if lu > 0 else 'lost',
                     'symbol': str(sym or '')[:30], 'tipo': str(tp or '')[:30],
                     'markup_usd': round(st * _nop_pct(bot) / 100, 4) if real else 0}
                _nop_supa('operacoes?on_conflict=contract_id', 'POST', [L], {'Prefer': 'resolution=ignore-duplicates,return=minimal'})
                if real and lu > 0:
                    try:
                        import sys as _sys
                        for mn in ('alpha_bot_api_production', '__main__'):
                            fr = getattr(_sys.modules.get(mn), '_feed_registrar', None)
                            if fr:
                                fr(conta, '', nome_feed, L['symbol'], lu, st, 'real', L['contract_id'])
                                break
                    except Exception as e:
                        log('extrato feed', str(e)[:100])
                return
            except Exception as e:
                log('extrato grava', str(e)[:150])
                time.sleep(3 + i * 5)
    if cid:
        threading.Thread(target=vai, daemon=True).start()

class NuvemAlphaDegrau(object):
    def __init__(self):
        self.kv = KV()
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.pid = None
        self.lider = False
        self.trab = {}
        self.locks = {}
        self.lock = threading.Lock()

    def garante(self):
        if self.pid == os.getpid():
            return
        with self.lock:
            if self.pid == os.getpid():
                return
            self.pid = os.getpid()
            self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
            self.trab = {}
            threading.Thread(target=self.leitor, daemon=True).start()
            threading.Thread(target=self.vigia, daemon=True).start()
            log('threads no processo', self.pid)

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

    def lista(self):
        return self.kv.jget(K_LISTA, []) or []

    def op_log(self, conta, reg):
        k = P + 'ops:' + conta
        L = self.kv.jget(k, []) or []
        L.insert(0, reg)
        self.kv.jset(k, L[:200], ex=86400 * 30)

    def para(self, conta, motivo):
        self.liga(conta, False)
        with self.trava(conta):
            u = self.cfg(conta)
            if u:
                u['parado'] = motivo
                u['t_parou'] = int(time.time())
                u['fase'] = 'parado'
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

    def leitor(self):
        import websocket
        idx = 0
        while not EST['pausa']:
            if not self.lista():
                time.sleep(5)
                continue
            url = WS_URLS[idx % len(WS_URLS)]
            ws = None
            try:
                ws = websocket.create_connection(url, timeout=15, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaDegrau nuvem)'])
                mapa = {}
                for i, s in enumerate(MERC):
                    mapa[i + 1] = s
                    ws.send(json.dumps({'ticks': s, 'subscribe': 1, 'req_id': i + 1}))
                ws.settimeout(10)
                EST['con'] = time.time()
                EST['vistos'] = set()
                EST['ws'] = ''
                ult_ping, sem = time.time(), time.time()
                while not EST['pausa']:
                    if time.time() - ult_ping > 25:
                        ws.send('{"ping": 1}')
                        ult_ping = time.time()
                    _vel = [x for x in EST.get('vistos', ()) if time.time() - LTK.get(x, 0) > 20]
                    if _vel and time.time() - EST.get('con', 0) > 30:   # NUVEM-VIGIA-V1: um mercado parou sozinho -> reconecta
                        raise Exception('sem preço de %s há 20 s' % ','.join(_vel))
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
                    q = float(t['quote'])
                    dec = int(t.get('pip_size') or 2)
                    d = int(('%.*f' % (dec, q))[-1])
                    up = None if sym not in ULTQ else (1 if q > ULTQ[sym] else 0)
                    ULTQ[sym] = q
                    PXQ[sym].append(q)
                    TICKS[sym].append((int(t.get('epoch') or time.time()), d, up))
                    EST['ticks'] += 1
                    LTK[sym] = time.time()
                    EST.setdefault('vistos', set()).add(sym)
                    if time.time() - EST.get('tkw', 0) > 4:
                        EST['tkw'] = time.time()
                        try:
                            self.kv.set(P + 'tk:' + self.eu, json.dumps(LTK), ex=60)
                        except Exception:
                            pass
                    if EST['ticks'] % 50 == 0:
                        self.kv.set(K_MOTOR, str(int(time.time())), ex=60)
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

    def vigia(self):
        while not EST['pausa'] and self.pid == os.getpid():
            try:
                if self.sou_lider():
                    for conta in self.lista():
                        t = self.trab.get(conta)
                        if self.ligado(conta) and (t is None or not t.is_alive()):
                            t = threading.Thread(target=self.trabalha, args=(conta,), daemon=True)
                            self.trab[conta] = t
                            t.start()
            except Exception as e:
                log('vigia', e)
            time.sleep(4)

    def fase(self, conta, u, txt):
        if u.get('fase') != txt:
            with self.trava(conta):
                v = self.cfg(conta)
                if v:
                    v['fase'] = txt
                    self.salva(conta, v)
            u['fase'] = txt

    def trabalha(self, conta):
        c, ult_ep, hb = None, 0, 0
        while self.ligado(conta) and not EST['pausa'] and self.lider:
            try:
                u = self.cfg(conta)
                if not u:
                    return
                if c is None or c.tok != u.get('tok'):
                    c = Conexao(u.get('tok', ''), conta)
                if u.get('aberto'):
                    self.confere(conta, c, u['aberto'])
                    continue
                sym = u.get('sym') or 'R_100'
                if time.time() - hb > 5:   # NUVEM-VIGIA-V1: batimento do robô desta conta
                    hb = time.time()
                    self.kv.set(P + 'hb:' + conta, str(int(hb)), ex=600)
                if time.time() - LTK.get(sym, time.time()) > 20:   # preço deste mercado parado: não decide com preço velho
                    time.sleep(0.5)
                    continue
                T = TICKS.get(sym)
                if not T or T[-1][0] <= ult_ep:
                    time.sleep(0.05)
                    if c and time.time() - c.ult > 20:
                        try:
                            c.req({'ping': 1}, 8)
                        except PermissionError:
                            raise
                        except Exception:
                            pass
                    continue
                ult_ep = T[-1][0]
                self.decide(conta, c, u, sym)
            except PermissionError:
                self.para(conta, 'SUA SESSÃO NA DERIV EXPIROU: abra o Alpha Degrau e ligue a nuvem de novo')
                return
            except Exception as ex:
                log('trabalha', conta[-3:], ex)
                time.sleep(1.5)

    # ---------- gestão (igual à página) ----------
    # ---------- gestão (igual à página) ----------
    def paga(self, u, t, l):
        k = '%s:%s:%s' % (u.get('sym'), t, l)
        r = (u.get('pm') or {}).get(k)
        if r:
            return float(r)
        return max(0.05, min(9.0, 0.92 / chance(t, l) - 1))

    def gale(self, u, perda, b):
        return max(0.35, math.ceil((perda + b * self.paga(u, u['tipo'], int(u['lin']))) / self.paga(u, u['tipo'], int(u['gLin'])) * 100 - 1e-6) / 100.0)   # DEGRAU-MINIMO-V1: a Deriv nao aceita menos de $0,35

    def tot(self, u):
        return (int(u.get('gal', 1)) + 1) * max(1, int(u.get('cic', 1)))

    def rot(self, u, n):
        g1, C = int(u.get('gal', 1)) + 1, max(1, int(u.get('cic', 1)))
        if C < 2:
            return 'gale %d' % n
        c, k = n // g1 + 1, n % g1
        return 'ciclo %d · %s' % (c, ('gale %d' % k) if k else 'entrada')

    def troca_mercado(self, conta, u):
        s = u['sessao']
        de = u.get('sym')
        A = []
        for m in MERC:
            if m == de or time.time() - LTK.get(m, 0) > 20:
                continue
            a = agitacao(list(PXQ.get(m) or [])[-80:])
            if a is not None:
                A.append((a, m))
        if A:
            A.sort(reverse=(u.get('pref') == 'agitado'))
            u['sym'] = A[0][1]
            self.op_log(conta, {'t': int(time.time()), 'aviso': '🔁 %d perda%s seguida%s: saiu de %s → %s (%s)%s' % (
                int(u.get('auto') or 0), '' if int(u.get('auto') or 0) == 1 else 's', '' if int(u.get('auto') or 0) == 1 else 's', NOMEP.get(de, de), NOMEP.get(u['sym'], u['sym']),
                'mais agitado' if u.get('pref') == 'agitado' else 'mais calmo', (' · gale %d continua aqui' % s['ciclo']['n']) if s.get('ciclo') and s['ciclo'].get('n') else '')})
        else:
            self.op_log(conta, {'t': int(time.time()), 'aviso': '🔁 não consegui medir os outros mercados agora: continua em %s' % NOMEP.get(de, de)})
        s['trocar'] = False
        s['seqL'] = 0
        s['cont'] = 0
        s['espera'] = 1

    def decide(self, conta, c, u, sym):
        """um tick novo do mercado: igual ao aoTick() da página"""
        s = u['sessao']
        d = TICKS[sym][-1][1]
        t, lin, glin = u['tipo'], int(u['lin']), int(u['gLin'])
        hn, hm = int(u.get('hitn') or 0), u.get('hitm') or 'loss'
        mudou = True
        if s.get('vab'):   # resultado da entrada virtual (o tick seguinte)
            ok = ganha(t, lin, d)
            s['vab'] = None
            s['hseq'] = int(s.get('hseq') or 0) + 1 if ((hm == 'win') == ok) else 0
            s['cont'] = 0
            s['espera'] = 0
            self.op_log(conta, {'t': int(time.time()), 'virt': 1, 'c': nome_c(t, lin), 'd': d, 'ok': 1 if ok else 0, 'sym': sym,
                                'tx': '👻 virtual %s · %d/%d %s%s' % ('WIN' if ok else 'LOSS', min(s['hseq'], hn), hn, hm.upper(), ' · a próxima é REAL' if s['hseq'] >= hn else '')})
            u['fase'] = '👻 virtual %s · dígito %d · %d/%d %s' % ('WIN' if ok else 'LOSS', d, min(s['hseq'], hn), hn, hm.upper())
            return self.salva_s(conta, u)
        if int(s.get('espera') or 0) > 0:
            s['espera'] = int(s['espera']) - 1
            return self.salva_s(conta, u)
        if s.get('trocar'):
            self.troca_mercado(conta, u)
            return self.salva_s(conta, u)
        cic = s.get('ciclo')
        n = int(cic['n']) if cic else 0
        cl = glin if n else lin
        est = u.get('est') if not cic else None   # EST-DIGITOS-V1: o ciclo só começa quando o gatilho sai
        if est:
            if int(s.get('estN') or 0) > 0:
                s['estN'] = int(s['estN']) - 1
                if s['estN'] > 0:
                    u['fase'] = '🎯 %s: o gatilho saiu · esperando %d dígito%s' % (est['nome'], s['estN'], '' if s['estN'] == 1 else 's')
                    return self.salva_s(conta, u)
            else:
                sq = est['seq']
                ult = list(TICKS[sym])[-len(sq):]
                if len(ult) < len(sq) or not all(_est_casa(a, x[1]) for a, x in zip(sq, ult)):
                    u['fase'] = '🎯 %s: esperando o gatilho %s · últimos: %s' % (est['nome'], _est_txt(sq), ' '.join(str(x[1]) for x in ult))
                    return self.salva_s(conta, u)
                if int(est.get('esp') or 0) > 0:
                    s['estN'] = int(est['esp'])
                    u['fase'] = '🎯 %s: o gatilho saiu · esperando %d dígito%s' % (est['nome'], s['estN'], '' if s['estN'] == 1 else 's')
                    return self.salva_s(conta, u)
        conf = int(u.get('conf') or 0)
        if conf > 0 and not est:
            s['cont'] = int(s.get('cont') or 0) + 1 if not ganha(t, cl, d) else 0
            if s['cont'] < conf:
                u['fase'] = '%sesperando %d dígito%s %s para entrar em %s · %d/%d' % ((self.rot(u, n) + ' · ') if n else '', conf, 's' if conf > 1 else '', perde_fx(t, cl), nome_c(t, cl), s['cont'], conf)
                return self.salva_s(conta, u)
        s['cont'] = 0
        if not cic and hn > 0 and int(s.get('hseq') or 0) < hn:   # HIT: entrada virtual (sem dinheiro)
            s['vab'] = {'t': int(time.time())}
            u['fase'] = '👻 HIT: entrada virtual em %s · entra na real depois de %d %s seguido%s · %d/%d' % (nome_c(t, lin), hn, hm.upper(), 's' if hn > 1 else '', int(s.get('hseq') or 0), hn)
            return self.salva_s(conta, u)
        self.compra(conta, c, u, sym)

    def salva_s(self, conta, u):
        with self.trava(conta):
            v = self.cfg(conta)
            if v and not v.get('aberto'):
                v['sessao'], v['fase'], v['sym'] = u['sessao'], u.get('fase'), u.get('sym')
                self.salva(conta, v)

    def compra(self, conta, c, u, sym):
        s = u['sessao']
        t, lin, glin = u['tipo'], int(u['lin']), int(u['gLin'])
        novo = not s.get('ciclo')
        if novo:
            s['ciclo'] = {'n': 0, 'perda': 0.0, 'b': r2(max(0.35, float(u.get('E', 1)))), 'sts': []}
        cic = s['ciclo']
        n = int(cic['n'])
        cl = glin if n else lin
        st = self.gale(u, float(cic['perda']), float(cic['b'])) if n else float(cic['b'])
        sl = float(u.get('sl') or 0)
        if sl > 0 and -float(s['pl']) + st > sl + 1e-9:
            return self.para(conta, ('O próximo gale ($%.2f) passaria do stop loss: sessão encerrada antes de arriscar' % st if n else 'STOP LOSS PROTEGIDO: a próxima entrada passaria do stop loss') + ' · resultado ' + sinal(s['pl']))
        pz = _piso_deg(u, s)   # DEGRAU-NUVEM-V1
        _dgm_ = int(u.get('dgm') or 0)   # DEGRAU-ULTIMO-V1: com dgm a trava do valor guardado so confere antes do ultimo gale
        _ult_ = (n + 1) % (int(u.get('gal', 1)) + 1) == 0
        if pz > 0 and _dgm_ and not _ult_ and (float(s['pl']) - st < -1e-9 or (not n and float(s['pl']) <= pz + 1e-9)):   # DEGRAU-SALDO-V1: no meio da recuperacao so entra se o lucro da sessao cobrir
            return self.para(conta, '🪜 TRAVA EM DEGRAUS: parou e segurou o que tinha · a entrada de $%.2f não cabe no lucro da sessão (guardado +$%.2f) · resultado %s$%.2f' % (st, pz, '+' if float(s['pl']) >= 0 else '−', abs(float(s['pl']))))
        if pz > 0 and (not _dgm_ or _ult_) and float(s['pl']) - st < pz - 1e-9:
            return self.para(conta, '🪜 TRAVA EM DEGRAUS: a entrada de $%.2f poderia descer abaixo dos +$%.2f guardados · resultado %s' % (st, pz, sinal(s['pl'])))
        if st * (1 + self.paga(u, t, cl)) > 9990:
            return self.para(conta, 'A próxima entrada passa do pagamento máximo da Deriv ($10.000) · resultado ' + sinal(s['pl']))
        prm = {'contract_type': 'DIGITOVER' if t == 'over' else 'DIGITUNDER', 'barrier': str(cl), 'amount': r2(st), 'basis': 'stake',
               'currency': u.get('moeda') or 'USD', 'duration': 1, 'duration_unit': 't'}
        prm[c.symkey] = sym
        r = c.req({'buy': 1, 'price': r2(st), 'parameters': prm}, 10)
        msg = ((r.get('error') or {}).get('message') or '')
        if r.get('error') and ('symbol' in msg.lower() or 'Properties not allowed' in msg or 'validation' in msg.lower()):
            prm.pop(c.symkey, None)
            c.symkey = 'symbol' if c.symkey == 'underlying_symbol' else 'underlying_symbol'
            prm[c.symkey] = sym
            r = c.req({'buy': 1, 'price': r2(st), 'parameters': prm}, 10)
            msg = ((r.get('error') or {}).get('message') or '')
        if r.get('error'):
            if novo:
                s['ciclo'] = None
            u['erros'] = int(u.get('erros', 0)) + 1
            with self.trava(conta):
                v = self.cfg(conta)
                v['erros'], v['sessao'] = u['erros'], s
                self.salva(conta, v)
            self.op_log(conta, {'t': int(time.time()), 'aviso': 'Deriv recusou a entrada (%s · $%.2f): %s' % (nome_c(t, cl), st, msg[:120])})
            if u['erros'] >= 5 or 'balance' in msg.lower() or 'insufficient' in msg.lower():
                self.para(conta, 'PARADO: a Deriv recusou (%s)' % msg[:90])
            return
        b = r.get('buy') or {}
        try:
            p = float(b.get('payout')) / float(b.get('buy_price')) - 1
            if 0.03 < p < 12:
                u.setdefault('pm', {})['%s:%s:%s' % (sym, t, cl)] = p
        except Exception:
            pass
        ab = {'cid': b.get('contract_id'), 'st': float(b.get('buy_price') or st), 'sym': sym, 'cl': cl, 'n': n, 't': int(time.time()), 'op': int(s.get('ops', 0)) + 1}
        with self.trava(conta):
            v = self.cfg(conta)
            v['erros'] = 0
            v['pm'] = u.get('pm') or v.get('pm')
            v['sessao'] = s
            v['aberto'] = ab
            v['fase'] = '%scomprou %s · $%.2f' % ((self.rot(u, n) + ' · ') if n else '', nome_c(t, cl), ab['st'])
            self.salva(conta, v)
        self.confere(conta, c, ab)

    def confere(self, conta, c, ab):
        cid = ab.get('cid')
        q, fim = None, time.time() + 90
        time.sleep(1.0)
        while time.time() < fim:
            try:
                rr = c.req({'proposal_open_contract': 1, 'contract_id': cid}, 8)
            except PermissionError:
                raise
            except Exception:
                time.sleep(1)
                continue
            q = rr.get('proposal_open_contract') or {}
            if q.get('is_sold') or q.get('status') in ('won', 'lost', 'sold'):
                break
            q = None
            time.sleep(0.4)
        parar = None
        with self.trava(conta):
            u = self.cfg(conta)
            u.pop('aberto', None)
            if q is None:
                self.liga(conta, False)
                u['parado'] = 'PARADO: a Deriv não confirmou o contrato %s (confira no histórico da Deriv)' % cid
                u['t_parou'] = int(time.time())
                self.salva(conta, u)
                self.op_log(conta, {'t': int(time.time()), 'aviso': u['parado']})
                return
            if not self.kv.setnx(P + 'contou:%s' % cid, '1', 86400 * 3):
                self.salva(conta, u)
                return
            s = u['sessao']
            pl = r2(float(q.get('profit') or 0))
            ok = pl > 0
            st, n, cl = float(ab['st']), int(ab['n']), int(ab['cl'])
            t = u['tipo']
            dg = digito_saida(q, ab['sym'])
            s['ops'] = int(s.get('ops', 0)) + 1
            s['n'] = s['ops']
            s['w' if ok else 'l'] = int(s.get('w' if ok else 'l', 0)) + 1
            s['pl'] = r2(float(s['pl']) + pl)
            g, GC = int(u.get('gal', 1)), max(1, int(u.get('cic', 1)))
            tinha_trava = bool(s.get('travaOn'))
            cic_perdeu = False
            if ok:
                s['seqL'] = 0
            else:
                s['seqL'] = int(s.get('seqL', 0)) + 1
                if int(u.get('auto') or 0) and s['seqL'] >= int(u['auto']):
                    s['trocar'] = True
            cic = s.get('ciclo') or {'n': 0, 'perda': 0.0, 'b': st, 'sts': []}
            if ok:
                tx = 'GANHO' + (' · %s recuperou' % self.rot(u, n) if n else '')
                s['ciclo'], s['espera'], s['hseq'] = None, 1, 0
            elif n + 1 < self.tot(u) and not tinha_trava:
                cic['n'] = n + 1
                cic['perda'] = r2(float(cic['perda']) + st)
                cic['sts'] = (cic.get('sts') or []) + [st]
                s['ciclo'], s['espera'] = cic, 0
                if cic['n'] % (g + 1) == 0:
                    s['espera'] = 2
                    tx = 'PERDA · ciclo %d perdido (−$%.2f): a recuperação continua no ciclo %d de %d em %s' % (cic['n'] // (g + 1), cic['perda'], cic['n'] // (g + 1) + 1, GC, nome_c(t, int(u['gLin'])))
                else:
                    tx = 'PERDA · %s vem aí' % self.rot(u, cic['n'])
            else:
                cic_perdeu = (not tinha_trava) and GC > 1
                s['ciclo'], s['espera'], s['hseq'] = None, 1, 0
                tx = 'PERDA' + (' · ciclo perdido' if n else '')
            s['cont'] = 0
            _pz_ = _deg_sobe(u, s)   # DEGRAU-NUVEM-V1
            if _pz_:
                self.op_log(conta, {'t': int(time.time()), 'aviso': '🪜 Degrau: o lucro chegou a +$%.2f · o robô guarda +$%.2f (não faz entrada que possa descer abaixo disso)' % (s['pico'], _pz_)})
            tp, sl, trv = float(u.get('tp') or 0), float(u.get('sl') or 0), float(u.get('trava') or 0)
            if float(s.get('piso') or 0) > 0 and s['pl'] <= float(s['piso']) + 1e-9 and not int(u.get('dgm') or 0):
                parar = '🪜 TRAVA EM DEGRAUS: o lucro voltou até o degrau guardado (+$%.2f)' % float(s['piso'])
            elif tp > 0 and s['pl'] >= tp - 1e-9 and not s.get('ciclo'):
                parar = '🎯 META BATIDA: %s em %d operações' % (sinal(s['pl']), s['ops'])
            elif sl > 0 and -s['pl'] >= sl - 1e-9:
                parar = '🛑 STOP LOSS atingido'
            elif cic_perdeu and u.get('cfim') == 'parar':
                parar = '⛔ Perdeu os %d ciclos de gale: o robô parou, como você escolheu' % GC
            elif not ok and tinha_trava:
                parar = '🔒 TRAVA DE LUCRO: perdeu depois de passar de %d%% da meta' % int(trv)
            elif trv and tp > 0 and not s.get('travaOn') and s['pl'] >= tp * trv / 100.0 - 1e-9:
                s['travaOn'] = True
                self.op_log(conta, {'t': int(time.time()), 'aviso': '🔒 Trava de lucro armada (%d%% da meta): a próxima perda encerra a sessão' % int(trv)})
            u['fase'] = ('✅ ganho ' if ok else '❌ perda ') + sinal(pl)
            self.salva(conta, u)
        self.op_log(conta, {'t': int(time.time()), 'n': s['ops'], 'g': n, 'gtx': self.rot(u, n) if n else '', 'sym': ab['sym'], 'c': nome_c(u['tipo'], cl), 'st': st, 'pl': pl, 'd': dg, 'tx': tx, 'cid': cid})
        _extrato(conta, u.get('tipo_conta'), cid, ab['sym'], st, pl, 'degrau', 'Alpha Degrau', nome_c(u['tipo'], cl))
        if parar:
            self.para(conta, parar + ' · resultado ' + sinal(s['pl']))


def register_nuvem_alphadegrau(app):
    from flask import request, jsonify
    nv = NuvemAlphaDegrau()

    def solta():
        EST['pausa'] = True
        try:
            if nv.kv.get(K_LIDER) == nv.eu:
                nv.kv.set(K_LIDER, '', ex=1)
        except Exception:
            pass
    atexit.register(solta)

    @app.before_request
    def _nadg_garante():
        # barato: só confere o Redis a cada 10 s por processo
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
        if len(cache) > 5000:
            cache.clear()
        return info, None

    def num(v, d, lo, hi):
        try:
            return max(lo, min(hi, float(str(v).replace(',', '.'))))
        except Exception:
            return d

    def publico(u):
        return {k: v for k, v in u.items() if k != 'tok'}

    @app.route('/api/nuvem-alphadegrau/ligar', methods=['POST'])
    def _nadg_ligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        cf = d.get('cfg') or {}
        u = nv.cfg(conta)
        if nv.ligado(conta) or u.get('aberto'):
            return jsonify({'ok': False, 'erro': 'a nuvem já está ligada nesta conta (desligue antes)'}), 400
        tipo = 'under' if cf.get('tipo') == 'under' else 'over'
        lin, glin = int(num(cf.get('lin'), 1, 0, 9)), int(num(cf.get('gLin'), 3, 0, 9))
        if tipo == 'over':
            lin = max(0, min(7, lin))
            if glin <= lin or glin > 8:
                glin = min(8, lin + 2)
        else:
            lin = max(2, min(9, lin))
            if glin >= lin or glin < 1:
                glin = max(1, lin - 2)
        hit = str(cf.get('hit') or '0')
        hn = int(hit[1:]) if len(hit) > 1 and hit[1:].isdigit() else 0
        u = {'conta': conta, 'tok': str(d['token']).strip(), 'tipo_conta': info['tipo'], 'moeda': info['moeda'], 'parado': '', 't_lig': int(time.time()),
             'sym': cf.get('mk') if cf.get('mk') in MERC else '1HZ100V', 'tipo': tipo, 'lin': lin, 'gLin': glin,
             'E': num(cf.get('E'), 0.35, 0.35, 5000), 'gal': int(num(cf.get('gal'), 1, 0, 8)), 'cic': int(num(cf.get('cic'), 1, 1, 5)),
             'cfim': 'parar' if cf.get('cfim') == 'parar' else 'reset', 'hitn': max(0, min(5, hn)), 'hitm': 'win' if hit[:1] == 'w' else 'loss',
             'tp': num(cf.get('tp'), 0, 0, 1000000), 'sl': num(cf.get('sl'), 0, 0, 1000000), 'conf': int(num(cf.get('conf'), 0, 0, 6)),
             'auto': int(num(cf.get('auto'), 0, 0, 3)), 'pref': 'agitado' if cf.get('pref') == 'agitado' else 'calmo', 'trava': num(cf.get('trava'), 0, 0, 90),
             'D': num(cf.get('D'), 0, 0, 100000), 'dgp': int(num(cf.get('dgp'), 0, 0, 100)) if int(num(cf.get('dgp'), 0, 0, 100)) in (30, 50, 70, 80) else 0, 'dgm': 1 if str(cf.get('dgm')) in ('1', 'ultimo') else 0, 'est': _est_cfg(cf.get('est')), 'pm': u.get('pm') or {}, 'erros': 0, 'fase': 'ligando',
             'sessao': {'pl': 0.0, 'ops': 0, 'w': 0, 'l': 0, 'seqL': 0, 'ciclo': None, 'espera': 1, 'cont': 0, 'hseq': 0, 'vab': None, 'trocar': False,
                        'travaOn': False, 'pico': 0.0, 'piso': 0.0, 'ini': int(time.time())}}
        if not u['tp'] > 0:
            return jsonify({'ok': False, 'erro': 'coloque uma meta maior que zero'}), 400
        if u['sl'] > 0 and u['E'] > u['sl']:
            return jsonify({'ok': False, 'erro': 'a entrada é maior que o stop loss'}), 400
        nv.salva(conta, u)
        nv.liga(conta, True)
        L = nv.lista()
        if conta not in L:
            L.append(conta)
            nv.kv.jset(K_LISTA, L)
        nv.garante()
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '🤖 NUVEM LIGADA na conta %s · %s · entrada %s $%.2f · gale em %s (%d por ciclo × %d ciclo%s) · meta $%.2f · stop $%.2f%s%s' % (
            info['tipo'].upper(), NOMEP.get(u['sym'], u['sym']), nome_c(tipo, lin), u['E'], nome_c(tipo, glin), u['gal'], u['cic'], '' if u['cic'] == 1 else 's', u['tp'], u['sl'],
            (' · HIT %d %s virtual' % (u['hitn'], u['hitm'].upper())) if u['hitn'] else '', (' · degrau +$%s' % ('%g' % u['D'])) if u['D'] else '')})
        if u.get('est'):
            nv.op_log(conta, {'t': int(time.time()), 'aviso': '🎯 Estratégia: %s · gatilho %s%s · entrada em %s' % (u['est']['nome'], _est_txt(u['est']['seq']), (' · espera %d' % u['est']['esp']) if u['est']['esp'] else '', nome_c(u['tipo'], u['lin']))})
        return jsonify({'ok': True, 'cfg': publico(u)})

    @app.route('/api/nuvem-alphadegrau/desligar', methods=['POST'])
    def _nadg_desligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        u = nv.cfg(conta)
        nv.para(conta, 'desligado por você' + (' (o contrato aberto termina normalmente)' if u.get('aberto') else ''))
        return jsonify({'ok': True})

    @app.route('/api/nuvem-alphadegrau/estado', methods=['POST'])
    def _nadg_estado():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        u = nv.cfg(conta)
        if u:
            u['ligado'] = nv.ligado(conta)
        mt = float(nv.kv.get(K_MOTOR) or 0)
        _ti, _hb = None, None
        try:   # NUVEM-VIGIA-V1: idade do último preço do mercado desta conta no robô líder + batimento
            _ld = nv.kv.get(K_LIDER) or ''
            _tk = nv.kv.jget(P + 'tk:' + _ld, {}) if _ld else {}
            if u and _tk.get(u.get('sym') or 'R_100'):
                _ti = int(time.time() - float(_tk[u.get('sym') or 'R_100']))
            _h = nv.kv.get(P + 'hb:' + conta)
            _hb = int(time.time() - float(_h)) if _h else None
        except Exception:
            pass
        return jsonify({'ok': True, 'versao': VERSAO, 'cfg': publico(u) if u else None, 'ops': (nv.kv.jget(P + 'ops:' + conta, []) or [])[:40],
                        'motor': (time.time() - mt < 60) if _ti is None else _ti < 25, 'tick_idade': _ti, 'robo_idade': _hb, 'saldo': info.get('saldo')})

    @app.route('/api/admin/nuvem-alphadegrau', methods=['GET'])
    def _nadg_admin():
        s = os.environ.get('ADMIN_SENHA', '')
        if not s or request.headers.get('X-Admin-Token') != s:
            return jsonify({'ok': False}), 403
        out = []
        for conta in nv.lista():
            u = nv.cfg(conta)
            out.append({'conta': conta[:3] + '…' + conta[-3:], 'tipo': u.get('tipo'), 'ligado': nv.ligado(conta), 'parado': u.get('parado'), 'fase': u.get('fase'),
                        'sessao': u.get('sessao'), 'sym': u.get('sym')})
        return jsonify({'ok': True, 'versao': VERSAO, 'lider': nv.lider, 'pid': nv.pid, 'ws': EST['ws'], 'ticks': EST['ticks'], 'pessoas': out})

    log('%s registrada' % VERSAO)
    return nv

