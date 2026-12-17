# -*- coding: utf-8 -*-
"""NUVEM-DOUBLE-V1 — o automático do Alpha Double rodando NO SERVIDOR (funciona com o celular fechado).

Mesma regra do robô do navegador (bot-double.html V1.6):
- I.A Alpha (lado que saiu em 13+ das últimas 20) OU as estratégias da pessoa (sequência gatilho de até 8 PAR/ÍMPAR -> lado).
- RODADAS (V1.1): uma pedra a cada R s (2º tick depois da virada); na virada confere as pedras e, se o padrão completou, compra nessa rodada.
- Gale: exato (recupera + 1 entrada com o pagamento real) ou multiplicador; tentativas por ciclo x ciclos;
  TODO gale espera o padrão da mesma estratégia de novo, contando só os ticks depois da perda (ciclo novo: + pausa).
- Stop win / stop loss em US$ (o navegador já converte % em US$ ao ligar); stop loss é teto real; teto de $10.000 da Deriv.
- Contrato DIGITEVEN / DIGITODD de 1 tick, na conta da pessoa (OTP), um de cada vez.
- Tudo no Redis; só um servidor (o líder) compra; os trabalhadores sobem no processo que atende o site (gunicorn preload).

Rotas (a pessoa prova que é dona da conta mandando o token da Deriv do próprio navegador):
  POST /api/nuvem-double/ligar     {token, conta, cfg}
  POST /api/nuvem-double/desligar  {token, conta}
  POST /api/nuvem-double/estado    {token, conta}
  GET  /api/admin/nuvem-double     (X-Admin-Token)
"""
import os, json, time, math, uuid, threading, atexit, hashlib
from collections import deque

try:
    from nuvem_digitos import KV, Conexao, contas_do_token, digito_saida, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, Conexao, contas_do_token, digito_saida, log as _log   # noqa

VERSAO = 'NUVEM-DOUBLE-V1.4'  # V1.4: modo WIN conta até os gales no virtual (ou só de primeira) ·   # V1.3: gales seguidos dentro do ciclo; ciclo novo espera o padrão; sinal novo só depois da operação
VERSAO_V12 = 'NUVEM-DOUBLE-V1.2'  # V1.2: I.A entra toda rodada no lado mais forte (força mínima opcional); gale da I.A na rodada seguinte; já começa com 3000 ticks de histórico
VERSAO_ANT = 'NUVEM-DOUBLE-V1.1'  # V1.1: rodadas (uma pedra a cada R s, 2º tick depois da virada), decide na virada
MERC = ['R_10', 'R_25', 'R_50', 'R_75', 'R_100', '1HZ10V', '1HZ25V', '1HZ50V', '1HZ75V', '1HZ100V']
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
P = 'nuvem_dbl:'
K_LISTA, K_LIDER, K_MOTOR = P + 'lista', P + 'lider', P + 'motor'
TICKS = {s: deque(maxlen=3000) for s in MERC}   # (epoch, dígito)
PIP = {'R_10': 3, 'R_25': 3, 'R_50': 4, 'R_75': 4, 'R_100': 2}   # V1.2: casas decimais (fallback do histórico)
SKEW = {'v': None}   # epoch da Deriv - relógio do servidor
EST = {'pausa': False, 'ws': '', 'ticks': 0}
LTK = {}   # NUVEM-VIGIA-V1: hora do último preço de cada mercado; mercado parado -> reconecta


def log(*a):
    try:
        _log('[NuvemDouble]', *a)
    except Exception:
        print('[NuvemDouble]', *a)


def r2(v):
    return round(float(v) + 1e-9, 2)


def ceil2(v):
    return math.ceil(float(v) * 100 - 1e-6) / 100.0


def par(d):
    return 'par' if int(d) % 2 == 0 else 'impar'


# ---------- regras (iguais às do navegador) ----------
def pedras(sym, R, ate=None):
    """rodadas de R s: a pedra é o 2º tick depois da virada (o dígito de um contrato de 1 tick comprado na virada)"""
    out, cur, n = [], None, 0
    for (e, d) in list(TICKS.get(sym) or []):
        b = (e // R) * R
        if b != cur:
            cur, n = b, 0
        n += 1
        if n == 2 and (ate is None or b < ate):
            out.append((b, d))
    return out


def digs(sym, ep=0, R=22, ate=None):
    return [d for (b, d) in pedras(sym, R, ate) if b > ep]


def bate(x, d):   # DOUBLE-NUMEROS-V1: PAR, IMPAR ou um numero (d0..d9)
    if x == 'par':
        return int(d) % 2 == 0
    if x == 'impar':
        return int(d) % 2 == 1
    try:
        return int(str(x)[1:]) == int(d)
    except Exception:
        return False


def casa_fim(h, seq):
    for k in range(min(len(seq), len(h)), 0, -1):
        if all(bate(seq[j], h[len(h) - k + j]) for j in range(k)):
            return k
    return 0


def casa_w(h, seq, W):
    """-> (k, ok, wt): com W > 0 o padrao tem que ter completado W rodadas atras"""
    L = len(seq)

    def full(off):
        n = len(h) - off
        return n >= L and all(bate(seq[j], h[n - L + j]) for j in range(L))
    if not W:
        k = casa_fim(h, seq)
        return k, k >= L, -1
    if full(W):
        return L, True, W
    for w in range(W - 1, -1, -1):
        if full(w):
            return L, False, w
    return casa_fim(h, seq), False, -1


def prog(est, sym, ep=0, R=22, ate=None, fm=0):
    """-> (k, n, lado, ok)  (só com as pedras das rodadas)"""
    if est.get('id') == 'alpha':   # V1.2: lado mais forte das últimas 20 a cada rodada (empate: lado da última pedra); força mínima fm
        u = digs(sym, 0, R, ate)[-20:]
        if len(u) < 20:
            return 0, fm or 10, None, False
        p = sum(1 for d in u if d % 2 == 0)
        if p != 20 - p:
            m, lado = (p, 'par') if p > 20 - p else (20 - p, 'impar')
        else:
            m, lado = 10, par(u[-1])
        return m, fm or 10, lado, m >= fm
    seq = est.get('seq') or []
    k, ok, wt = casa_w(digs(sym, ep, R, ate), seq, int(est.get('w') or 0))
    return k, len(seq), est.get('em'), bool(seq) and ok


def nome_est(e):
    if e.get('id') == 'alpha':
        return 'I.A Alpha'
    return e.get('nome') or (''.join('P' if x == 'par' else 'I' for x in e.get('seq') or []) + ' → ' + ('PAR' if e.get('em') == 'par' else 'ÍMPAR'))


def ativas(u):
    if u.get('ia'):
        return [{'id': 'alpha'}]
    return [e for e in (u.get('ests') or []) if e.get('seq')]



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

class NuvemDouble(object):
    def __init__(self):
        self.kv = KV()
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.pid = None
        self.lider = False
        self.trab = {}
        self.locks = {}
        self.lock = threading.Lock()

    def garante(self):
        """sobe as threads no processo que atende (no gunicorn com preload o import roda no processo mestre)"""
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

    # ---------- estado ----------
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

    # ---------- ticks (endpoint público, 10 mercados) ----------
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
                ws = websocket.create_connection(url, timeout=15, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaDouble nuvem)'])
                mapa = {}
                for i, s in enumerate(MERC):
                    mapa[i + 1] = s
                    mapa[i + 101] = s
                    # V1.2: já começa com o histórico (a I.A precisa de 20 rodadas; sem isso esperava ~7 min depois de cada deploy)
                    ws.send(json.dumps({'ticks_history': s, 'end': 'latest', 'count': 3000, 'style': 'ticks', 'req_id': i + 101}))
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
                    hi = m.get('history')
                    if hi and hi.get('prices'):
                        try:
                            sh = (m.get('echo_req') or {}).get('ticks_history') or mapa.get(m.get('req_id'))
                            if sh in TICKS:
                                dec = int(m.get('pip_size') or PIP.get(sh, 2))
                                novo = [(int(e), int(('%.*f' % (dec, float(p)))[-1])) for p, e in zip(hi['prices'], hi.get('times') or [])]
                                junto = dict(novo)
                                junto.update(dict(TICKS[sh]))
                                TICKS[sh].clear()
                                TICKS[sh].extend(sorted(junto.items())[-3000:])
                                if SKEW['v'] is None and novo:
                                    SKEW['v'] = novo[-1][0] - time.time()
                        except Exception as ex:
                            log('historico', ex)
                        continue
                    t = m.get('tick')
                    if not t or t.get('quote') is None:
                        continue
                    sym = t.get('symbol') or t.get('underlying_symbol') or mapa.get(m.get('req_id'))
                    if sym not in TICKS:
                        continue
                    sem = time.time()
                    dec = int(t.get('pip_size') or 2)
                    d = int(('%.*f' % (dec, float(t['quote'])))[-1])
                    ep = int(t.get('epoch') or time.time())
                    TICKS[sym].append((ep, d))
                    sk = ep - time.time()
                    SKEW['v'] = sk if SKEW['v'] is None else SKEW['v'] * .8 + sk * .2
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

    # ---------- um trabalhador por conta ----------
    def trabalha(self, conta):
        c, ult_ep, hb = None, 0, 0
        while self.ligado(conta) and not EST['pausa'] and self.lider:
            try:
                u = self.cfg(conta)
                if not u:
                    return
                if c is None or c.tok != u.get('tok'):
                    c = Conexao(u.get('tok', ''), conta)
                if u.get('aberto'):                       # contrato que ficou aberto (deploy/queda): confere antes de seguir
                    self.confere(conta, c, u['aberto'])
                    continue
                sym = u.get('sym') or 'R_100'
                if time.time() - hb > 5:   # NUVEM-VIGIA-V1: batimento do robô desta conta
                    hb = time.time()
                    self.kv.set(P + 'hb:' + conta, str(int(hb)), ex=600)
                if time.time() - LTK.get(sym, time.time()) > 20:   # preço deste mercado parado: não decide com preço velho
                    time.sleep(0.5)
                    continue
                R = int(u.get('R') or 22)
                if SKEW['v'] is None or not TICKS.get(sym):
                    time.sleep(0.2)
                    continue
                B = int(((time.time() + SKEW['v']) // R) * R)
                if ult_ep == 0:
                    ult_ep = B
                if B == ult_ep:
                    time.sleep(0.05)
                    if c and time.time() - c.ult > 20:
                        try:
                            c.req({'ping': 1}, 8)
                        except PermissionError:
                            raise
                        except Exception:
                            pass
                    continue
                ult_ep = B
                self.decide(conta, c, u, sym, R, B)
            except PermissionError:
                self.para(conta, 'SUA SESSÃO NA DERIV EXPIROU: abra o Alpha Double e ligue a nuvem de novo')
                return
            except Exception as ex:
                log('trabalha', conta[-3:], ex)
                time.sleep(1.5)

    def decide(self, conta, c, u, sym, R=22, B=None):
        if self.sombra(conta, u, sym, R, B):   # ENTRAR-APOS-HIT-V1
            return
        g = u.get('ciclo')
        agora = time.time()
        if g and g.get('nivel', 0) > 0 and not g.get('esp'):
            # V1.3: dentro do ciclo o gale entra já na rodada seguinte, no mesmo lado (a mesma operação)
            return self.compra(conta, c, u, sym, g['lado'], g.get('nome') or ('I.A Alpha' if u.get('ia') else ''), g.get('est') or '', B)
        if g and g.get('nivel', 0) > 0:
            if g.get('esp') and float(g.get('pausa', 0)) > agora:
                self.fase(conta, u, 'pausa entre ciclos: falta %d s' % math.ceil(float(g['pausa']) - agora))
                return
            es = ativas(u)
            pri = [e for e in es if (e.get('id') or nome_est(e)) == g.get('est')] or es
            if u.get('ia'):   # I.A: ciclo novo no lado que ela ler agora
                k, n, lado, ok = prog({'id': 'alpha'}, sym, 0, R, B, int(u.get('IAf') or 0))
                if ok and lado:
                    g['esp'] = False
                    g['lado'] = lado
                    return self.compra(conta, c, u, sym, lado, 'I.A Alpha', 'alpha', B)
                self.fase(conta, u, 'ciclo novo (gale %d): I.A esperando força %d de 20' % (g['nivel'], int(u.get('IAf') or 0)))
                return
            for e in pri:
                k, n, lado, ok = prog(e, sym, int(g.get('ep') or 0), R, B)
                if ok and lado:
                    g['esp'] = False
                    g['lado'] = lado
                    g['nome'] = nome_est(e)
                    return self.compra(conta, c, u, sym, lado, nome_est(e), e.get('id') or nome_est(e), B)
            self.fase(conta, u, 'ciclo %d/%d (gale %d): esperando o padrão de novo' % (g['nivel'] // max(1, int(u.get('T', 1))) + 1, int(u.get('C', 1)), g['nivel']))
            return
        for e in ativas(u):
            k, n, lado, ok = prog(e, sym, int(u.get('fim_b') or 0), R, B, int(u.get('IAf') or 0))   # V1.3: sinal novo só com pedras depois da última operação
            if ok and lado:
                return self.compra(conta, c, u, sym, lado, nome_est(e), e.get('id') or nome_est(e), B)
        self.fase(conta, u, ('🎯 hit confirmado: próxima entrada de verdade · ' if int(u.get('HIT') or 0) else '') + (('I.A esperando força %d de 20' % int(u.get('IAf') or 0)) if u.get('ia') else 'esperando o padrão nas rodadas'))

    # ENTRAR-APOS-HIT-V1: modo virtual. Simula a estrategia (a mao + os gales de 1 ciclo) sem comprar; quando der
    # LOSS completo (o "hit") HIT vezes seguidas, a proxima entrada vai de verdade. Terminou a entrada real, volta ao virtual.
    def vsave(self, conta, u, **kw):
        with self.trava(conta):
            v = self.cfg(conta)
            if v:
                v.update(kw)
                self.salva(conta, v)
        u.update(kw)

    def sombra(self, conta, u, sym, R, B):
        need = int(u.get('HIT') or 0)
        sb = dict(u.get('sb') or {'v': True, 'k': 0})
        if not need or not sb.get('v', True):
            return False
        vab, vc = u.get('vab'), u.get('vc')
        T = max(1, int(u.get('T', 1)))
        fim_b = int(u.get('fim_b') or 0)
        if vab:
            d = None
            for (b, dd) in pedras(sym, R):
                if b == int(vab.get('rb') or 0):
                    d = dd
            if d is None and B is not None and B - int(vab.get('rb') or 0) <= 3 * R:
                self.fase(conta, u, 'virtual: esperando a pedra da rodada')
                return True
            if d is not None:
                won = par(d) == vab.get('lado')
                niv = int((vc or {}).get('nivel') or 0)
                lado_tx = 'PAR' if vab.get('lado') == 'par' else 'ÍMPAR'
                if u.get('HITm') == 'win' and u.get('HITg') != 'mao' and not won and niv < T - 1:   # DOUBLE-HIT-WIN-GALE-V1: WIN conta até os gales
                    vc = {'nivel': niv + 1, 'lado': vab.get('lado'), 'nome': vab.get('nome')}
                    tx = 'LOSS · vai para o gale %d (virtual)' % (niv + 1)
                elif u.get('HITm') == 'win':   # DOUBLE-HIT-WIN-V1: conta WIN seguidos
                    vc, fim_b = None, int(vab['rb'])
                    if won:
                        sb['k'] = int(sb.get('k') or 0) + 1
                        tx = 'WIN' + (' no gale %d' % niv if niv else '') + ' · %d de %d' % (sb['k'], need)
                        if sb['k'] >= need:
                            sb = {'v': False, 'k': 0}
                            tx += ' · a próxima entrada vai na conta de verdade'
                    else:
                        sb['k'] = 0
                        tx = ('LOSS · zera a contagem de wins' if u.get('HITg') == 'mao' or T <= 1 else 'LOSS do ciclo (perdeu a mão e os gales) · zera a contagem de wins')
                elif won:
                    sb['k'] = 0
                    vc, fim_b = None, int(vab['rb'])
                    tx = 'WIN' + (' no gale %d' % niv if niv else '') + ' · zera a contagem de hits'
                elif niv < T - 1:
                    vc = {'nivel': niv + 1, 'lado': vab.get('lado'), 'nome': vab.get('nome')}
                    tx = 'LOSS · vai para o gale %d (virtual)' % (niv + 1)
                else:
                    sb['k'] = int(sb.get('k') or 0) + 1
                    vc, fim_b = None, int(vab['rb'])
                    tx = 'HIT %d de %d (perdeu a mão e os gales)' % (sb['k'], need)
                    if sb['k'] >= need:
                        sb = {'v': False, 'k': 0}
                        tx += ' · a próxima entrada vai na conta de verdade'
                self.op_log(conta, {'t': int(time.time()), 'aviso': '👻 Virtual · %s · saiu %s · %s' % (lado_tx, d, tx)})
            self.vsave(conta, u, sb=sb, vab=None, vc=vc, fim_b=fim_b)
            if not sb.get('v', True):
                self.fase(conta, u, '🎯 hit confirmado no virtual: esperando o padrão para entrar de verdade')
                return False
        hits = ('wins ' if u.get('HITm') == 'win' else 'hits ') + '%d/%d' % (int(sb.get('k') or 0), need)
        if vc and int(vc.get('nivel') or 0) > 0:
            self.vsave(conta, u, vab={'lado': vc['lado'], 'rb': B, 'nome': vc.get('nome')})
            self.fase(conta, u, '👻 virtual · gale %d em %s · %s' % (vc['nivel'], 'PAR' if vc['lado'] == 'par' else 'ÍMPAR', hits))
            return True
        for e in ativas(u):
            k, n, lado, ok = prog(e, sym, fim_b, R, B, int(u.get('IAf') or 0))
            if ok and lado:
                self.vsave(conta, u, vab={'lado': lado, 'rb': B, 'nome': nome_est(e)}, vc={'nivel': 0, 'lado': lado, 'nome': nome_est(e)})
                self.fase(conta, u, '👻 virtual · entrou em %s (%s) · %s' % ('PAR' if lado == 'par' else 'ÍMPAR', nome_est(e), hits))
                return True
        self.fase(conta, u, '👻 virtual · esperando o padrão · %s' % hits)
        return True

    def fase(self, conta, u, txt):
        if u.get('fase') != txt:
            with self.trava(conta):
                v = self.cfg(conta)
                if v:
                    v['fase'] = txt
                    self.salva(conta, v)
            u['fase'] = txt

    def stake(self, u, lado):
        g, b = u.get('ciclo'), float(u.get('E', 1))
        if not g or not g.get('nivel'):
            return r2(max(0.35, b))
        if u.get('M') == 'x':
            pm = float((u.get('pm') or {}).get(lado) or 0.82)
            return max(0.35, ceil2((float(g['perda']) + float(g['base']) * pm) / pm))
        return r2(max(0.35, float(g['ult']) * float(u.get('M') or 2.2)))

    def compra(self, conta, c, u, sym, lado, nome, est_id, B=None):
        s = u.setdefault('sessao', {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0})
        st = self.stake(u, lado)
        pm = float((u.get('pm') or {}).get(lado) or 0.82)
        L = float(u.get('L') or 0)
        if st * (1 + pm) > 9990:
            return self.para(conta, 'PARADO: a entrada de $%.2f passa do pagamento máximo da Deriv ($10.000)' % st)
        if L > 0 and -s['pl'] + st > L + 1e-9:
            return self.para(conta, 'STOP: a próxima entrada ($%.2f) passaria do seu stop loss ($%.2f) · resultado %s$%.2f' % (st, L, '+' if s['pl'] >= 0 else '−', abs(s['pl'])))
        _pz_ = _piso_deg(u, s)   # DEGRAU-NUVEM-V1
        _dgm_ = int(u.get('dgm') or 0)   # DEGRAU-ULTIMO-V1: com dgm a trava do valor guardado so confere antes do ultimo gale
        _ult_ = (int((u.get('ciclo') or {}).get('nivel') or 0) + 1) % max(1, int(u.get('T', 1))) == 0
        if _pz_ > 0 and _dgm_ and not _ult_ and (s['pl'] - st < -1e-9 or (not int((u.get('ciclo') or {}).get('nivel') or 0) and s['pl'] <= _pz_ + 1e-9)):   # DEGRAU-SALDO-V1: no meio da recuperacao so entra se o lucro da sessao cobrir
            return self.para(conta, '🪜 TRAVA EM DEGRAUS: parou e segurou o que tinha · a entrada de $%.2f não cabe no lucro da sessão (guardado +$%.2f) · resultado %s$%.2f' % (st, _pz_, '+' if s['pl'] >= 0 else '−', abs(s['pl'])))
        if _pz_ > 0 and (not _dgm_ or _ult_) and s['pl'] - st < _pz_ - 1e-9:
            return self.para(conta, '🪜 TRAVA EM DEGRAUS: a entrada de $%.2f poderia descer abaixo dos +$%.2f guardados · resultado %s$%.2f' % (st, _pz_, '+' if s['pl'] >= 0 else '−', abs(s['pl'])))
        prm = {'contract_type': 'DIGITEVEN' if lado == 'par' else 'DIGITODD', 'amount': st, 'basis': 'stake',
               'currency': u.get('moeda') or 'USD', 'duration': 1, 'duration_unit': 't'}
        prm[c.symkey] = sym
        r = c.req({'buy': 1, 'price': st, 'parameters': prm}, 10)
        msg = ((r.get('error') or {}).get('message') or '')
        if r.get('error') and ('symbol' in msg.lower() or 'Properties not allowed' in msg or 'validation' in msg.lower()):
            prm.pop(c.symkey, None)
            c.symkey = 'symbol' if c.symkey == 'underlying_symbol' else 'underlying_symbol'
            prm[c.symkey] = sym
            r = c.req({'buy': 1, 'price': st, 'parameters': prm}, 10)
            msg = ((r.get('error') or {}).get('message') or '')
        if r.get('error'):
            u['erros'] = int(u.get('erros', 0)) + 1
            with self.trava(conta):
                v = self.cfg(conta)
                v['erros'] = u['erros']
                self.salva(conta, v)
            self.op_log(conta, {'t': int(time.time()), 'aviso': 'Deriv recusou a entrada: ' + msg[:120]})
            if u['erros'] >= 3 or 'balance' in msg.lower() or 'insufficient' in msg.lower():
                self.para(conta, 'PARADO: a Deriv recusou (%s)' % msg[:90])
            time.sleep(1)
            return
        b = r.get('buy') or {}
        try:
            p = float(b.get('payout')) / float(b.get('buy_price')) - 1
            if 0.3 < p < 1.2:
                u.setdefault('pm', {})[lado] = p
        except Exception:
            pass
        ab = {'cid': b.get('contract_id'), 'st': float(b.get('buy_price') or st), 'lado': lado, 'sym': sym, 'nome': nome, 'est': est_id, 't': int(time.time()), 'rb': B}
        with self.trava(conta):
            v = self.cfg(conta)
            v['erros'] = 0
            v['pm'] = u.get('pm') or v.get('pm')
            v['aberto'] = ab
            v['fase'] = 'operação em andamento · %s $%.2f' % ('PAR' if lado == 'par' else 'ÍMPAR', ab['st'])
            if not v.get('ciclo'):
                v['ciclo'] = {'nivel': 0, 'perda': 0.0, 'base': r2(max(0.35, float(v.get('E', 1)))), 'ult': 0.0, 'lado': lado, 'est': est_id, 'esp': False, 'pausa': 0, 'ep': 0}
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
        with self.trava(conta):
            u = self.cfg(conta)
            u.pop('aberto', None)
            if q is None:
                self.salva(conta, u)
                self.op_log(conta, {'t': int(time.time()), 'aviso': 'a Deriv não confirmou o contrato %s em 90 s: confira no histórico da Deriv' % cid})
                self.liga(conta, False)
                u['parado'] = 'PARADO: a Deriv não confirmou um contrato (confira no histórico da Deriv)'
                self.salva(conta, u)
                return
            if not self.kv.setnx(P + 'contou:%s' % cid, '1', 86400 * 3):
                self.salva(conta, u)
                return
            pl = r2(float(q.get('profit') or 0))
            ganhou = pl > 0
            sym = ab.get('sym')
            saiu = digito_saida(q, sym)
            s = u.setdefault('sessao', {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0})
            s['n'] += 1
            s['pl'] = r2(s['pl'] + pl)
            _pz_ = _deg_sobe(u, s)   # DEGRAU-NUVEM-V1
            g = u.get('ciclo') or {'nivel': 0, 'perda': 0.0, 'base': r2(max(0.35, float(u.get('E', 1)))), 'ult': 0.0, 'lado': ab['lado'], 'est': ab.get('est')}
            T, C = int(u.get('T', 1)), int(u.get('C', 1))
            tot = T * C - 1
            para_cic = False
            if ganhou:
                s['w'] += 1
                tx = 'Gale %d recuperou' % g['nivel'] if g.get('nivel') else 'Vitória'
                u['ciclo'] = None
                u['fim_b'] = int(ab.get('rb') or 0)
            elif g.get('nivel', 0) < tot:
                s['l'] += 1
                nv = g['nivel']
                g['nivel'] = nv + 1
                g['perda'] = r2(float(g['perda']) + ab['st'])
                g['ult'] = ab['st']
                g['lado'] = ab['lado']
                g['est'] = ab.get('est')
                g['nome'] = ab.get('nome')
                g['esp'] = C > 1 and g['nivel'] % T == 0
                pz = int(u.get('P', 0)) if g['esp'] else 0
                g['pausa'] = time.time() + pz
                rb = ab.get('rb') or int(((time.time() + (SKEW['v'] or 0)) // int(u.get('R') or 22)) * int(u.get('R') or 22))
                g['ep'] = int(rb) + pz
                tx = ('Perdeu o gale %d' % nv if nv else 'Perdeu') + (' · ciclo %d perdido, o gale continua no ciclo %d/%d' % (g['nivel'] // T, g['nivel'] // T + 1, C) if g['esp'] else '')
                u['ciclo'] = g
            else:
                s['l'] += 1
                tx = 'Perdeu os %d ciclos' % C if C > 1 else ('Ciclo perdido (todos os gales)' if tot > 0 else 'Perdeu')
                para_cic = tot > 0 and u.get('F') == 'parar'
                u['ciclo'] = None
                u['fim_b'] = int(ab.get('rb') or 0)
            u['fase'] = ('ganhou' if ganhou else 'perdeu') + ' · saiu %s' % ('?' if saiu is None else saiu)
            if int(u.get('HIT') or 0) and not u.get('ciclo'):   # ENTRAR-APOS-HIT-V1: terminou a entrada real, volta ao virtual
                u['sb'] = {'v': True, 'k': 0}
                u['fase'] += ' · volta para o virtual'
            self.salva(conta, u)
        self.op_log(conta, {'t': int(time.time()), 'sym': sym, 'lado': ab['lado'], 'saiu': saiu, 'stake': ab['st'], 'pl': pl, 'tx': tx, 'nome': ab.get('nome'), 'cid': cid})
        _extrato(conta, u.get('tipo'), cid, sym, ab['st'], pl, 'double', 'Alpha Double', ('PAR' if ab['lado'] == 'par' else 'IMPAR') + ' ' + str(ab.get('nome') or '')[:20])   # EXTRATO-NUVEM-V1
        W, L = float(u.get('W') or 0), float(u.get('L') or 0)
        if W > 0 and s['pl'] >= W - 1e-9 and not u.get('ciclo'):
            return self.para(conta, 'META BATIDA: +$%.2f em %d entradas' % (s['pl'], s['n']))
        if L > 0 and -s['pl'] >= L - 1e-9:
            return self.para(conta, 'STOP LOSS de $%.2f atingido · resultado −$%.2f' % (L, abs(s['pl'])))
        if _pz_:
            self.op_log(conta, {'t': int(time.time()), 'aviso': '🪜 Degrau: o lucro chegou a +$%.2f · o robô guarda +$%.2f (não faz entrada que possa descer abaixo disso)' % (s['pico'], _pz_)})
        if float(s.get('piso') or 0) > 0 and s['pl'] <= float(s['piso']) + 1e-9 and not int(u.get('dgm') or 0):   # DEGRAU-NUVEM-V1
            u2 = self.cfg(conta)
            u2['ciclo'] = None
            self.salva(conta, u2)
            return self.para(conta, '🪜 TRAVA EM DEGRAUS: o lucro voltou até o degrau guardado (+$%.2f) · resultado %s$%.2f' % (float(s['piso']), '+' if s['pl'] >= 0 else '−', abs(s['pl'])))
        if para_cic:
            return self.para(conta, 'PAROU: perdeu %s, como você escolheu · resultado %s$%.2f' % ('os %d ciclos de gale' % C if C > 1 else 'todos os %d gales' % tot, '+' if s['pl'] >= 0 else '−', abs(s['pl'])))


def register_nuvem_double(app):
    from flask import request, jsonify
    nv = NuvemDouble()

    def solta():
        EST['pausa'] = True
        try:
            if nv.kv.get(K_LIDER) == nv.eu:
                nv.kv.set(K_LIDER, '', ex=1)
        except Exception:
            pass
    atexit.register(solta)

    @app.before_request
    def _ndb_garante():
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

    def limpa_ests(L):
        out = []
        for e in (L or [])[:12]:
            seq = [x if x in ('par', 'impar') or (isinstance(x, str) and len(x) == 2 and x[0] == 'd' and x[1].isdigit()) else 'impar' for x in (e.get('seq') or [])][:8]
            if not seq:
                continue
            out.append({'id': str(e.get('id') or '')[:20], 'nome': str(e.get('nome') or '').replace('<', '').replace('>', '')[:30], 'seq': seq, 'em': 'par' if e.get('em') == 'par' else 'impar', 'w': max(0, min(10, int(e.get('w') or 0)))})
        return out

    @app.route('/api/nuvem-double/ligar', methods=['POST'])
    def _ndb_ligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta, cf = str(d['conta']), d.get('cfg') or {}
        u = nv.cfg(conta)
        if nv.ligado(conta) or u.get('aberto'):
            return jsonify({'ok': False, 'erro': 'a nuvem já está ligada nesta conta (desligue antes)'}), 400
        ests = limpa_ests(cf.get('ests'))
        ia = bool(cf.get('ia'))
        if not ia and not ests:
            return jsonify({'ok': False, 'erro': 'ligue a I.A Alpha ou pelo menos uma estratégia'}), 400
        M = cf.get('M') if cf.get('M') in ('x', '2', '2.2', '2.5') else 'x'
        u = {'conta': conta, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'], 'parado': '', 't_lig': int(time.time()),
             'sym': cf.get('sym') if cf.get('sym') in MERC else 'R_100', 'ia': ia, 'ests': ests,
             'E': num(cf.get('E'), 1, 0.35, 5000), 'W': num(cf.get('W'), 0, 0, 1000000), 'L': num(cf.get('L'), 0, 0, 1000000),
             'M': M, 'T': int(num(cf.get('T'), 1, 1, 13)), 'C': int(num(cf.get('C'), 1, 1, 10)), 'P': int(num(cf.get('P'), 0, 0, 600)),
             'F': 'parar' if cf.get('F') == 'parar' else 'reset', 'R': int(num(cf.get('R'), 22, 5, 120)), 'IAf': int(num(cf.get('IAf'), 0, 0, 20)), 'HIT': int(num(cf.get('HIT'), 0, 0, 5)), 'HITm': 'win' if cf.get('HITm') == 'win' else 'loss', 'HITg': 'mao' if cf.get('HITg') == 'mao' else 'gale', 'sb': {'v': True, 'k': 0}, 'vab': None, 'vc': None,
             'pm': u.get('pm') or {}, 'erros': 0, 'ciclo': None, 'fase': 'ligando', 'D': num(cf.get('D'), 0, 0, 100000), 'dgp': int(num(cf.get('dgp'), 0, 0, 100)) if int(num(cf.get('dgp'), 0, 0, 100)) in (30, 50, 70, 80) else 0, 'dgm': 1 if str(cf.get('dgm')) in ('1', 'ultimo') else 0,
             'sessao': {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'ini': int(time.time())}}
        nv.salva(conta, u)
        nv.liga(conta, True)
        L = nv.lista()
        if conta not in L:
            L.append(conta)
            nv.kv.jset(K_LISTA, L)
        nv.garante()
        nv.op_log(conta, {'t': int(time.time()), 'aviso': 'NUVEM LIGADA na conta %s · %s · rodada de %d s · %s · entrada $%.2f · stop win %s · stop loss %s' % (
            info['tipo'].upper(), u['sym'], u['R'], 'I.A Alpha' if ia else '%d estratégia(s)' % len(ests), u['E'],
            ('$%.2f' % u['W']) if u['W'] else 'sem', ('$%.2f' % u['L']) if u['L'] else 'sem')})
        return jsonify({'ok': True, 'cfg': publico(u)})

    @app.route('/api/nuvem-double/desligar', methods=['POST'])
    def _ndb_desligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        u = nv.cfg(conta)
        nv.para(conta, 'desligado por você' + (' (o contrato aberto termina normalmente)' if u.get('aberto') else ''))
        return jsonify({'ok': True})

    @app.route('/api/nuvem-double/estado', methods=['POST'])
    def _ndb_estado():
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
        return jsonify({'ok': True, 'versao': VERSAO, 'cfg': publico(u) if u else None, 'ops': (nv.kv.jget(P + 'ops:' + conta, []) or [])[:max(1, min(200, int(d.get('n') or 40)))],   # DOUBLE-HIST-TUDO-V1
                        'motor': (time.time() - mt < 60) if _ti is None else _ti < 25, 'tick_idade': _ti, 'robo_idade': _hb, 'saldo': info.get('saldo')})

    @app.route('/api/admin/nuvem-double', methods=['GET'])
    def _ndb_admin():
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
