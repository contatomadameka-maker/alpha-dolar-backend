# -*- coding: utf-8 -*-
"""NUVEM-IAV-V1 — Alpha IA Avançado na nuvem: o MESMO motor da página do IA Avançado rodando no servidor, com a página fechada.

- Contrato escolhido: Par, Ímpar, Acima de X, Abaixo de X, Diferente de X, Igual a X, duração de N ticks, no mercado escolhido.
- Entra quando as REGRAS DE FREQUÊNCIA batem (dígito d < ou > p%% nos últimos n) e, se ligado, depois de N PERDAS VIRTUAIS
  seguidas com o dígito REAL (antes de cada entrada / só no início / depois de perder; na recuperação: espera ou direto).
- Gestão: fixa · multiplicada (×mult) · inteligente (recupera a perda + o lucro de uma entrada com o pagamento real) com N tentativas;
  depois aceita a perda. Para ANTES se a próxima entrada passaria do limite. Meta.
- Ajustes extras (iguais aos da página): % da banca, confirmar N do outro lado, trava de lucro (%% da meta), trava em degraus.
Rotas: POST /api/nuvem-iav/ligar|desligar|estado|limpar {token, conta[, cfg]} · GET /api/admin/nuvem-iav (X-Admin-Token)
"""
import os, json, time, math, uuid, threading, atexit, hashlib
from collections import deque
from datetime import timedelta, timezone
try:
    import estrategias_dig as ES   # ESTRATEGIAS-DIG-V1
except Exception:   # pragma: no cover
    from backend import estrategias_dig as ES   # noqa

try:
    from nuvem_digitos import KV, Conexao, contas_do_token, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, Conexao, contas_do_token, log as _log   # noqa

VERSAO = 'NUVEM-IAV-V1.1'   # V1.1 ESTRATEGIAS-DIG-V1: minhas estratégias + catalogador
MERC = ['R_10', 'R_25', 'R_50', 'R_75', 'R_100', '1HZ10V', '1HZ25V', '1HZ50V', '1HZ75V', '1HZ100V']
NOME = {'R_10': 'Volatility 10', 'R_25': 'Volatility 25', 'R_50': 'Volatility 50', 'R_75': 'Volatility 75', 'R_100': 'Volatility 100',
        '1HZ10V': 'Volatility 10 (1s)', '1HZ25V': 'Volatility 25 (1s)', '1HZ50V': 'Volatility 50 (1s)', '1HZ75V': 'Volatility 75 (1s)', '1HZ100V': 'Volatility 100 (1s)'}
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
P = 'nuvem_iav:'
K_LISTA, K_LIDER, K_MOTOR = P + 'lista', P + 'lider', P + 'motor'
BRT = timezone(timedelta(hours=-3))
MAXH = 6000
DG = {s: deque(maxlen=MAXH) for s in MERC}
EP = {s: deque(maxlen=MAXH) for s in MERC}
PIP = {s: None for s in MERC}
TC = {s: 0 for s in MERC}
EST = {'pausa': False, 'ws': '', 'ticks': 0}
LK = threading.RLock()
TIPO = {'par': ('DIGITEVEN', 0, 'Par'), 'impar': ('DIGITODD', 0, 'Ímpar'), 'over': ('DIGITOVER', 1, 'Acima de'), 'under': ('DIGITUNDER', 1, 'Abaixo de'),
        'diff': ('DIGITDIFF', 1, 'Diferente de'), 'match': ('DIGITMATCH', 1, 'Igual a')}
RATE0 = {'par': .95, 'impar': .95, 'over': .9, 'under': .9, 'diff': .09, 'match': 8}   # pagamento padrão da página antes da 1ª compra


def log(*a):
    _log('[IA Avançado]', *a)


def r2(v):
    return round(float(v) + 1e-9, 2)


def _f(v):
    v = float(v or 0)
    return ('+' if v >= 0 else '−') + '$%.2f' % abs(v)


def dig(q, pip):
    try:
        return int((('%.' + str(int(pip)) + 'f') % float(q))[-1])
    except Exception:
        return 0


def ganha(ct, bar, d):
    if ct == 'DIGITEVEN':
        return d % 2 == 0
    if ct == 'DIGITODD':
        return d % 2 == 1
    if ct == 'DIGITOVER':
        return d > int(4 if bar is None else bar)
    if ct == 'DIGITUNDER':
        return d < int(5 if bar is None else bar)
    if ct == 'DIGITMATCH':
        return d == int(bar if bar is not None else -1)
    if ct == 'DIGITDIFF':
        return d != int(bar if bar is not None else -1)
    return False


def _extrato(conta, tipo, cid, sym, stake, pl, tp):
    try:
        from nuvem_clique import _extrato as _ex
    except Exception:
        try:
            from backend.nuvem_clique import _extrato as _ex   # noqa
        except Exception:
            return
    try:
        _ex(conta, tipo, cid, sym, stake, pl, 'ia-avancado', 'Alpha IA Avançado', tp)
    except Exception as e:
        log('extrato', str(e)[:120])


def _nivel_plano(tok):
    try:
        from nuvem_digitos import _nivel_plano as f
    except Exception:
        try:
            from backend.nuvem_digitos import _nivel_plano as f   # noqa
        except Exception:
            return None
    return f(tok)


def _piso_deg(u, s):   # DEGRAU (igual aos outros robôs)
    D = float(u.get('D') or 0)
    if D <= 0:
        return 0.0
    pico = float(s.get('pico') or 0)
    if pico < D - 1e-9:
        return 0.0
    dgp = int(u.get('dgp') or 0)
    if dgp in (30, 50, 70, 80, 90):
        return r2(math.floor(pico * dgp + 1e-6) / 100.0)
    return r2(math.floor(pico / D + 1e-9) * D / 2.0)


def _deg_sobe(u, s):
    if float(u.get('D') or 0) <= 0:
        return None
    a = _piso_deg(u, s)
    s['pico'] = r2(max(float(s.get('pico') or 0), float(s.get('pl') or 0)))
    b = _piso_deg(u, s)
    if b > a + 1e-9:
        s['piso'] = b
        return b
    return None


class NuvemIAv(object):
    def __init__(self):
        self.kv = KV()
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.pid = None
        self.lider = False
        self.trab = {}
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

    # ---------- ticks dos 10 mercados (WebSocket público) ----------
    def leitor(self):
        import websocket
        idx = 0
        while not EST['pausa']:
            if not self.lista() and time.time() - float(EST.get('quer') or 0) > 900:   # ESTRATEGIAS-DIG-V1: o catalogador também liga o leitor
                time.sleep(5)
                continue
            url = WS_URLS[idx % len(WS_URLS)]
            ws = None
            try:
                ws = websocket.create_connection(url, timeout=15, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaIAAvancado nuvem)'])
                mapa = {}
                for i, s in enumerate(MERC):
                    mapa[i + 1] = s
                    ws.send(json.dumps({'ticks': s, 'subscribe': 1, 'req_id': i + 1}))
                for i, s in enumerate(MERC):
                    mapa[100 + i] = s
                    ws.send(json.dumps({'ticks_history': s, 'end': 'latest', 'count': 5000, 'style': 'ticks', 'req_id': 100 + i}))
                ws.settimeout(10)
                EST['ws'], sem, ult_ping = '', time.time(), time.time()
                while not EST['pausa']:
                    if time.time() - ult_ping > 25:
                        ws.send('{"ping": 1}')
                        ult_ping = time.time()
                    if time.time() - sem > 45:
                        raise Exception('nenhum tick em 45 s')
                    try:
                        raw = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    if not raw:
                        raise Exception('conexão fechada')
                    m = json.loads(raw)
                    if m.get('msg_type') == 'history':
                        hs = (m.get('echo_req') or {}).get('ticks_history') or mapa.get(m.get('req_id'))
                        hh = m.get('history') or {}
                        if hs in DG and hh.get('prices'):
                            if m.get('pip_size') is not None:
                                PIP[hs] = int(m['pip_size'])
                            pp = PIP[hs] if PIP[hs] is not None else 2
                            HH = [(int(e), dig(q, pp)) for e, q in zip(hh.get('times') or [], hh.get('prices') or [])]
                            if HH:
                                with LK:
                                    al = dict(zip(EP[hs], DG[hs]))
                                    al.update(HH)
                                    T = sorted(al.items())[-MAXH:]
                                    EP[hs] = deque([x[0] for x in T], maxlen=MAXH)
                                    DG[hs] = deque([x[1] for x in T], maxlen=MAXH)
                        continue
                    t = m.get('tick')
                    if not t or t.get('quote') is None:
                        continue
                    sym = t.get('symbol') or t.get('underlying_symbol') or mapa.get(m.get('req_id'))
                    if sym not in DG:
                        continue
                    sem = time.time()
                    if t.get('pip_size') is not None:
                        PIP[sym] = int(t['pip_size'])
                    ep = int(t.get('epoch') or time.time())
                    with LK:
                        if EP[sym] and EP[sym][-1] >= ep:
                            continue
                        EP[sym].append(ep)
                        DG[sym].append(dig(t['quote'], PIP[sym] if PIP[sym] is not None else 2))
                        TC[sym] += 1
                    EST['ticks'] += 1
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
                        if (self.ligado(conta) or self.cfg(conta).get('ab')) and (t is None or not t.is_alive()):
                            t = threading.Thread(target=self.trabalha, args=(conta,), daemon=True)
                            self.trab[conta] = t
                            t.start()
            except Exception as e:
                log('vigia', e)
            time.sleep(4)

    def hist(self, conta, u, motivo):
        try:
            ss = u.get('sess') or {}
            k = P + 'hist:' + conta
            H = self.kv.jget(k, []) or []
            H.insert(0, {'t_lig': int(u.get('t_lig') or 0), 't_parou': int(u.get('t_parou') or time.time()), 'pl': r2(ss.get('pl') or 0), 'n': int(ss.get('n') or 0), 'w': int(ss.get('w') or 0), 'm': str(motivo)[:160]})
            self.kv.jset(k, H[:60], ex=86400 * 30)
        except Exception:
            pass

    def para(self, conta, u, motivo, tipo_fim=None):
        self.liga(conta, False)
        u['parado'], u['t_parou'], u['fase'] = motivo, int(time.time()), 'parado'
        u['tipo_fim'] = tipo_fim or u.get('tipo_fim') or ('win' if float((u.get('sess') or {}).get('pl') or 0) > 0 else 'stop')
        self.salva(conta, u)
        self.op_log(conta, {'t': int(time.time()), 'aviso': motivo})
        self.hist(conta, u, motivo)
        log('%s…%s parado: %s' % (conta[:3], conta[-3:], motivo))

    def trabalha(self, conta):
        c, hb, sb, tf, vt = None, 0, 0, 0, None
        u = self.cfg(conta)
        while (self.ligado(conta) or u.get('ab')) and not EST['pausa'] and self.lider:
            try:
                if not u:
                    return
                if c is None or c.tok != u.get('tok'):
                    c = Conexao(u.get('tok', ''), conta)
                mudou = False
                if time.time() - hb > 5:
                    hb = time.time()
                    self.kv.set(P + 'hb:' + conta, str(int(hb)), ex=600)
                if time.time() - sb > 15:
                    sb = time.time()
                    try:
                        r = c.req({'balance': 1}, 6)
                        if (r.get('balance') or {}).get('balance') is not None:
                            u['saldo'] = float(r['balance']['balance'])
                            mudou = True
                    except PermissionError:
                        raise
                    except Exception:
                        pass
                if u.get('ab'):
                    fim = self.confere(conta, c, u)
                    if fim:
                        mudou = True
                        if fim == 'parou':
                            return
                elif self.ligado(conta):
                    s = u.get('mk') or 'R_100'
                    if TC[s] != vt:
                        vt = TC[s]
                        mudou = self.passo(conta, c, u) or mudou
                    elif self.espera_fase(u):
                        mudou = True
                if mudou or time.time() - tf > 3:
                    tf = time.time()
                    tl = self.kv.get(P + 'tlig:' + conta)
                    if tl and str(tl) != str(u.get('t_lig')) and not u.get('ab'):
                        u = self.cfg(conta)
                        continue
                    u['t_upd'] = int(time.time())
                    self.salva(conta, u)
                else:
                    time.sleep(0.06)
                if not self.ligado(conta) and not u.get('ab'):
                    break
            except PermissionError:
                return self.para(conta, u, 'SUA SESSÃO NA DERIV EXPIROU: abra o Alpha IA Avançado e ligue de novo', 'stop')
            except Exception as ex:
                log('trabalha', conta[-3:], ex)
                time.sleep(1.5)
        if u and not self.ligado(conta):
            pm = self.kv.get(P + 'pmot:' + conta)
            if pm:
                u['parado'], u['t_parou'], u['fase'] = pm, int(time.time()), 'parado'
            self.salva(conta, u)

    def fase(self, u, t, s=''):
        if u.get('fase') != t or u.get('fase2') != s:
            u['fase'], u['fase2'] = t, s
            return True
        return False

    def espera_fase(self, u):
        a, T = time.time(), u.get('T') or {}
        if a < float(T.get('pausaAte') or 0):
            return self.fase(u, '⏸ Em pausa', 'volta em %d s' % int(float(T['pausaAte']) - a + 1))
        return False

    # ---------- o motor (igual ao da página do IA Avançado) ----------
    def nome(self, u):
        t = TIPO[u['ctp']]
        return t[2] + ((' %d' % int(u['bar'])) if t[1] else '')

    def regras_ok(self, u, D):
        for r in u.get('rules') or []:
            L = D[-int(r['n']):]
            if len(L) < min(int(r['n']), 20):
                return False
            p = L.count(int(r['d'])) * 100.0 / len(L)
            if not (p < float(r['p']) if r['op'] == '<' else p > float(r['p'])):
                return False
        return True

    def tt(self, u):   # o virtual vale agora?
        s, V = u['sess'], int(u.get('virt') or 0)
        if not V or u.get('vmodo') == 'off':
            return False
        if int(s.get('seq') or 0) > 0 and u.get('vrec') == 'direto':
            return False
        m = u.get('vmodo')
        return m == 'sempre' or (m == 'inicio' and int(s.get('reais') or 0) == 0) or (m == 'perda' and int(s.get('seq') or 0) > 0)

    def conf_ok(self, u, E, D, ct=None, bar=None):   # ROBO-EXTRA: N resultados seguidos do outro lado (só ticks depois do último contrato)
        n = int(u.get('conf') or 0)
        if ct is None:
            ct, bar = TIPO[u['ctp']][0], u['bar']
        if not n or ct not in ('DIGITEVEN', 'DIGITODD', 'DIGITOVER', 'DIGITUNDER'):
            return True, 0
        k = 0
        for e, d in zip(reversed(E), reversed(D)):
            if e <= float(u['sess'].get('epRes') or 0) or ganha(ct, bar, d):
                break
            k += 1
        return k >= n, k

    def g_tela(self, u):   # o contrato da tela (como sempre foi)
        t = TIPO[u['ctp']]
        bar = int(u['bar']) if t[1] else None
        return {'ct': t[0], 'bar': bar, 'dur': int(u['dur']), 'nm': self.nome(u), 'key': '%s|%s|%s|%s' % (u['mk'], u['ctp'], u['bar'], u['dur']), 'r0': RATE0[u['ctp']], 'est': None}

    def gatilho(self, u, Di):   # ESTRATEGIAS-DIG-V1: de onde vem a entrada (a tela, as suas estratégias ou as duas)
        f = u.get('fonte') or 'tela'
        if f != 'tela' and u.get('ests'):
            e, inf = ES.dispara(u['ests'], Di, u['mk'], int(u.get('qt') or 0))
            if e:
                c = ES.ent(e['ent'])
                return {'ct': c[0], 'bar': c[1], 'dur': 1, 'nm': c[2], 'key': '%s|%s|1' % (u['mk'], e['ent']), 'r0': {'DIGITEVEN': .95, 'DIGITODD': .95}.get(c[0], .9), 'est': e['nome']}, ''
            if f == 'est':
                return None, inf or 'esperando o gatilho das suas estratégias'
        return self.g_tela(u), ''

    def passo(self, conta, c, u):
        s, sess, V = u['mk'], u['sess'], u['V']
        with LK:
            D = list(DG[s])[-1500:]
            E = list(EP[s])[-1500:]
        if not E:
            return self.fase(u, 'Conectando', 'juntando os dígitos do mercado')
        ult = float(sess.get('ultEp') or 0)
        idx = [i for i in range(len(E)) if E[i] > ult][-5:]
        sess['ultEp'] = E[-1]
        mud = False
        for i in idx:
            d, Di, Ei = D[i], D[:i + 1], E[:i + 1]
            if V.get('ab'):   # entrada virtual aberta: conta o tick
                V['ab']['falta'] = int(V['ab']['falta']) - 1
                if V['ab']['falta'] <= 0:
                    gv = V['ab'].get('g') or self.g_tela(u)
                    V['ab'] = None
                    if ganha(gv['ct'], gv['bar'], d):
                        V['cnt'] = 0
                        self.op_log(conta, {'t': int(time.time()), 'aviso': '👻 virtual ✅ dígito %d · contador zerado' % d, 'virt': 1})
                    else:
                        V['cnt'] = int(V.get('cnt') or 0) + 1
                        self.op_log(conta, {'t': int(time.time()), 'aviso': '👻 virtual ❌ dígito %d · %d/%d' % (d, V['cnt'], int(u['virt'])), 'virt': 1})
                    if V['cnt'] >= int(u['virt']):
                        V['pronto'] = True
                    mud = True
            if not self.regras_ok(u, Di):
                mud = self.fase(u, 'Esperando a frequência', 'as regras de dígitos ainda não bateram') or mud
                continue
            g, porque = self.gatilho(u, Di)
            if not g:
                mud = self.fase(u, '🎯 Esperando o gatilho', porque) or mud
                continue
            if self.tt(u):
                if V.get('pronto'):
                    ok, k = self.conf_ok(u, Ei, Di, g['ct'], g['bar'])
                    if not ok:
                        mud = self.fase(u, '🔎 Confirmando', 'esperando %d do outro lado (%d/%d)' % (int(u['conf']), k, int(u['conf']))) or mud
                        continue
                    V['pronto'], V['cnt'] = False, 0
                    return self.compra(conta, c, u, g)
                if not V.get('ab'):
                    V['ab'] = {'falta': int(g['dur']), 'g': g}
                    mud = self.fase(u, 'Simulando', 'perdas virtuais %d/%d · sem dinheiro%s' % (int(V.get('cnt') or 0), int(u['virt']), (' · estratégia "%s"' % g['est']) if g.get('est') else '')) or mud
                continue
            ok, k = self.conf_ok(u, Ei, Di, g['ct'], g['bar'])
            if not ok:
                mud = self.fase(u, '🔎 Confirmando', 'esperando %d do outro lado (%d/%d)' % (int(u['conf']), k, int(u['conf']))) or mud
                continue
            return self.compra(conta, c, u, g)
        return mud

    def taxa(self, u, g=None):
        g = g or self.g_tela(u)
        return float((u.get('rate') or {}).get(g['key']) or g['r0'])

    def base(self, u):
        s = u['sess']
        if not float(u.get('pct') or 0):
            return float(u['stake'])
        if int(s.get('seq') or 0) and s.get('bcache'):
            return float(s['bcache'])
        b = u.get('saldo')
        if b is None:
            return float(u['stake'])
        x = math.floor(float(b) * float(u['pct'])) / 100.0
        if float(u.get('pmax') or 0) > 0:
            x = min(x, float(u['pmax']))
        x = max(0.35, r2(x))
        s['bcache'] = x
        return x

    def valor(self, u, g=None):   # W(seq, perdaSeq, ultStake) da página
        s = u['sess']
        seq, perda, ultS = int(s.get('seq') or 0), float(s.get('perdaSeq') or 0), float(s.get('ultStake') or 0)
        a = max(0.35, self.base(u))
        if not seq or u['ger'] == 'fixa':
            return r2(a)
        if u['ger'] == 'mult':
            return r2(max(0.35, ultS * float(u['mult'])))
        o = self.taxa(u, g)
        return r2(max(0.35, (perda + a * o) / o))

    def compra(self, conta, c, u, g=None):
        g = g or self.g_tela(u)
        s = u['sess']
        t = 0 if u['ger'] == 'fixa' else int(u['tent'])
        if int(s.get('seq') or 0) > t:
            self.op_log(conta, {'t': int(time.time()), 'aviso': '↩ Fim das %d tentativas: perda aceita, volta para a entrada inicial' % t})
            s['seq'], s['perdaSeq'], s['ultStake'], s['bcache'] = 0, 0.0, 0.0, None
        e, pl, stop = self.valor(u, g), float(s['pl']), float(u['stop'])
        if stop > 0 and (float(s.get('perdaSeq') or 0) + e > stop + 1e-9 or -pl + e > stop + 1e-9):
            self.para(conta, u, '🛡 Proteção do limite: a próxima entrada (%s) faria a perda passar do seu limite de $%.2f, então o robô parou antes · resultado %s' % ('$%.2f' % e, stop, _f(pl)), 'stop')
            return True
        pz = float(s.get('piso') or 0)
        if float(u.get('deg') or 0) > 0 and pz > 0 and pl - e < pz - 1e-9:
            self.para(conta, u, '🪜 Trava em degraus: a próxima entrada de $%.2f poderia descer abaixo do lucro guardado ($%.2f). O robô parou · resultado %s' % (e, pz, _f(pl)), 'trava')
            return True
        if u.get('saldo') is not None and e > float(u['saldo']) + 1e-9:
            self.para(conta, u, 'Saldo insuficiente: a próxima entrada ($%.2f) é maior que o saldo da conta' % e, 'stop')
            return True
        prm = {'contract_type': g['ct'], 'amount': e, 'basis': 'stake', 'currency': u.get('moeda') or 'USD', 'duration': int(g['dur']), 'duration_unit': 't'}
        if g['bar'] is not None:
            prm['barrier'] = str(int(g['bar']))
        prm[c.symkey] = u['mk']
        q = c.req({'buy': 1, 'price': e, 'parameters': prm}, 12)
        msg = ((q.get('error') or {}).get('message') or '')
        if q.get('error') and ('symbol' in msg.lower() or 'Properties not allowed' in msg or 'validation' in msg.lower() or 'parameters' in msg.lower()):
            prm.pop(c.symkey, None)
            c.symkey = 'symbol' if c.symkey == 'underlying_symbol' else 'underlying_symbol'
            prm[c.symkey] = u['mk']
            q = c.req({'buy': 1, 'price': e, 'parameters': prm}, 12)
            msg = ((q.get('error') or {}).get('message') or '')
        if q.get('error'):
            u['erros'] = int(u.get('erros') or 0) + 1
            self.op_log(conta, {'t': int(time.time()), 'aviso': '⚠ ' + msg[:120]})
            if u['erros'] >= 3:
                self.para(conta, u, 'Robô parado: três erros seguidos ao enviar a ordem (%s)' % msg[:90], 'stop')
            return True
        b = q.get('buy') or {}
        u['erros'] = 0
        try:
            k = float(b.get('payout')) / float(b.get('buy_price')) - 1
            if k > 0:
                u.setdefault('rate', {})[g['key']] = k
        except Exception:
            pass
        s['reais'] = int(s.get('reais') or 0) + 1
        u['ab'] = {'cid': b.get('contract_id'), 'st': float(b.get('buy_price') or e), 'mk': u['mk'], 'nm': g['nm'], 't': time.time(), 'seq': int(s.get('seq') or 0)}
        self.op_log(conta, {'t': int(time.time()), 'aviso': '📤 %s · %s · $%.2f%s%s' % (g['nm'], NOME.get(u['mk'], u['mk']), u['ab']['st'], (' · recuperação %d/%d' % (u['ab']['seq'], int(u['tent']))) if u['ab']['seq'] and u['ger'] != 'fixa' else '',
                                                                       (' · estratégia "%s"' % g['est']) if g.get('est') else '')})
        self.fase(u, 'Operação aberta', '#%s · $%.2f' % (b.get('contract_id'), u['ab']['st']))
        return True

    def confere(self, conta, c, u):
        ab = u['ab']
        if time.time() - float(ab['t']) < 1.0 + int(u.get('dur') or 1) * 0.5 or time.time() - float(ab.get('ult') or 0) < 0.6:
            return None
        ab['ult'] = time.time()
        try:
            q = c.req({'proposal_open_contract': 1, 'contract_id': ab['cid']}, 5).get('proposal_open_contract') or {}
        except PermissionError:
            raise
        except Exception:
            q = {}
        if not (q.get('is_sold') or q.get('status') in ('won', 'lost', 'sold')):
            if time.time() - float(ab['t']) > 180:
                u.pop('ab', None)
                self.op_log(conta, {'t': int(time.time()), 'aviso': '⚠ Sem resultado da #%s em 3 min. Confira no histórico da Deriv.' % ab['cid']})
                return 'ok'
            return None
        u.pop('ab', None)
        if not self.kv.setnx(P + 'contou:%s' % ab['cid'], '1', 86400 * 3):
            return 'ok'
        try:
            pl = r2(float(q.get('profit')))
        except Exception:
            pl = r2(float(q.get('sell_price') or 0) - float(q.get('buy_price') or ab['st']))
        won = q.get('status') == 'won' or pl > 0
        s = u['sess']
        s['pl'], s['n'] = r2(float(s['pl']) + pl), int(s['n']) + 1
        try:
            s['epRes'] = int(q.get('exit_tick_time') or q.get('sell_spot_time') or q.get('sell_time') or time.time())
        except Exception:
            s['epRes'] = int(time.time())
        with LK:
            if EP[ab['mk']]:
                s['ultEp'] = EP[ab['mk']][-1]   # os ticks que passaram durante a operação não viram entrada atrasada
        saiu = None
        try:
            v = q.get('exit_tick_display_value') or q.get('exit_tick')
            if v is not None:
                saiu = int(str(v).strip()[-1]) if isinstance(v, str) and str(v).strip()[-1:].isdigit() else dig(v, PIP.get(ab['mk']) if PIP.get(ab['mk']) is not None else 2)
        except Exception:
            pass
        self.op_log(conta, {'t': int(time.time()), 'mk': ab['mk'], 'nome': NOME.get(ab['mk'], ab['mk']), 'tipo': ab['nm'], 'st': ab['st'], 'pl': pl, 'cid': ab['cid'], 'g': ab['seq'], 'saiu': saiu})
        _extrato(conta, u.get('tipo'), ab['cid'], ab['mk'], ab['st'], pl, ab['nm'] + (' R%d' % ab['seq'] if ab['seq'] else ''))
        if won:
            s['w'] = int(s['w']) + 1
            s['seq'], s['perdaSeq'], s['ultStake'], s['bcache'] = 0, 0.0, 0.0, None
        else:
            s['l'] = int(s.get('l') or 0) + 1
            s['seq'] = int(s.get('seq') or 0) + 1
            s['perdaSeq'] = r2(float(s.get('perdaSeq') or 0) + abs(pl))
            s['ultStake'] = ab['st']
        self.fase(u, 'WIN' if won else 'LOSS', '%s%s · %s' % (('saiu %d · ' % saiu) if saiu is not None else '', ab['nm'], _f(pl)))
        pl, meta, stop = float(s['pl']), float(u['meta']), float(u['stop'])
        D_ = float(u.get('deg') or 0)   # ROBO-EXTRA: trava em degraus (a cada +D guarda a metade)
        if D_ > 0:
            s['pico'] = r2(max(float(s.get('pico') or 0), pl))
            pz = r2(math.floor(s['pico'] / D_ + 1e-9) * D_ * 0.5) if s['pico'] >= D_ - 1e-9 else 0.0
            if pz > float(s.get('piso') or 0) + 1e-9:
                s['piso'] = pz
                self.op_log(conta, {'t': int(time.time()), 'aviso': '🪜 Degrau: o lucro chegou a +$%.2f · o robô guarda +$%.2f' % (s['pico'], pz)})
            if float(s.get('piso') or 0) > 0 and pl <= float(s['piso']) + 1e-9:
                self.para(conta, u, '🪜 Trava em degraus: o lucro voltou até o degrau guardado: a sessão parou com %s (o robô guardava $%.2f)' % (_f(pl), float(s['piso'])), 'trava')
                return 'parou'
        tr = int(u.get('trava') or 0)   # ROBO-EXTRA: trava de lucro (% da meta)
        if tr and meta > 0:
            if s.get('armada') and not won:
                self.para(conta, u, '🛡 Trava de lucro: passou de %d%% da meta e veio uma perda: a sessão parou com %s' % (tr, _f(pl)), 'trava')
                return 'parou'
            if not s.get('armada') and pl >= meta * tr / 100.0 - 1e-9 and pl < meta - 1e-9:
                s['armada'] = True
                self.op_log(conta, {'t': int(time.time()), 'aviso': '🛡 Trava de lucro armada: passou de %d%% da meta; a próxima perda encerra a sessão' % tr})
        if meta > 0 and pl >= meta - 1e-9:
            self.para(conta, u, '🎯 META BATIDA: %s em %d operações' % (_f(pl), s['n']), 'win')
            return 'parou'
        if stop > 0 and (float(s.get('perdaSeq') or 0) >= stop - 1e-9 or -pl >= stop - 1e-9):
            self.para(conta, u, '🛑 Stop loss atingido · resultado %s' % _f(pl), 'stop')
            return 'parou'
        return 'ok'


def register_nuvem_iav(app):
    from flask import request, jsonify
    nv = NuvemIAv()

    def solta():
        EST['pausa'] = True
        try:
            if nv.kv.get(K_LIDER) == nv.eu:
                nv.kv.set(K_LIDER, '', ex=1)
        except Exception:
            pass
    atexit.register(solta)

    @app.before_request
    def _niav_garante():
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
        if cc and time.time() - cc[0] < 600:
            return cc[1], None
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
        return {k: v for k, v in u.items() if k not in ('tok',)}

    def ch(v, ops, d):
        return v if v in ops else d

    @app.route('/api/nuvem-iav/ligar', methods=['POST'])
    def _niav_ligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta, cf = str(d['conta']), d.get('cfg') or {}
        u0 = nv.cfg(conta)
        ab0 = u0.get('ab')
        if ab0 and not nv.ligado(conta) and time.time() - float(ab0.get('t') or 0) > 200:
            u0.pop('ab', None)
            nv.salva(conta, u0)
            ab0 = None
        if nv.ligado(conta):
            return jsonify({'ok': False, 'erro': 'o Alpha IA Avançado já está ligado na nuvem nesta conta'}), 400
        if ab0:
            return jsonify({'ok': False, 'erro': 'o robô está terminando a última operação. Espere alguns segundos e ligue de novo.'}), 400
        if str(info.get('tipo')) == 'real':
            nvp = _nivel_plano(str(d.get('token') or ''))
            if nvp is None:
                return jsonify({'ok': False, 'erro': 'não consegui confirmar o seu plano agora; tente de novo em instantes'}), 503
            if nvp < 2:
                return jsonify({'ok': False, 'erro': 'Na conta real o Alpha IA Avançado faz parte do plano Alpha Pro. Na demo é liberado.'}), 403
        stake = num(cf.get('stake'), 0.35, 0.35, 5000)
        meta, stop = num(cf.get('meta'), 0, 0, 1000000), num(cf.get('stop'), 0, 0, 1000000)
        if not (meta > 0 and stop > 0):
            return jsonify({'ok': False, 'erro': 'defina o lucro alvo e o limite de perda antes de ligar'}), 400
        if stake > stop:
            return jsonify({'ok': False, 'erro': 'a entrada é maior que o limite de perda'}), 400
        tipo = ch(cf.get('tipo'), tuple(TIPO), 'par')
        lo, hi = {'over': (0, 8), 'under': (1, 9), 'diff': (0, 9), 'match': (0, 9)}.get(tipo, (0, 9))
        rules = []
        for r in (cf.get('rules') or [])[:10]:
            try:
                rules.append({'d': int(num(r.get('d'), 0, 0, 9)), 'op': '<' if r.get('op') == '<' else '>', 'p': num(r.get('p'), 10, 0, 100), 'n': int(num(r.get('n'), 50, 5, 300))})
            except Exception:
                pass
        u = {'conta': conta, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'], 'parado': '', 't_lig': int(time.time()),
             'mk': ch(cf.get('mk'), MERC, 'R_100'), 'ctp': tipo, 'bar': int(num(cf.get('bar'), 5, lo, hi)), 'dur': int(num(cf.get('dur'), 1, 1, 10)),
             'stake': stake, 'meta': meta, 'stop': stop, 'ger': ch(cf.get('ger'), ('fixa', 'mult', 'smart'), 'smart'), 'mult': num(cf.get('mult'), 2.2, 1.0, 10),
             'tent': int(num(cf.get('tent'), 3, 0, 20)), 'virt': int(num(cf.get('virt'), 0, 0, 20)), 'vmodo': ch(cf.get('vmodo'), ('sempre', 'inicio', 'perda', 'off'), 'sempre'),
             'vrec': ch(cf.get('vrec'), ('espera', 'direto'), 'espera'), 'rules': rules,
             'pct': num(cf.get('pct'), 0, 0, 20), 'pmax': num(cf.get('pmax'), 0, 0, 100000), 'conf': int(num(cf.get('conf'), 0, 0, 10)), 'trava': int(ch(int(num(cf.get('trava'), 0, 0, 90)), (0, 30, 40, 50, 60), 0)),
             'deg': num(cf.get('deg'), 0, 0, 100000), 'rate': u0.get('rate') or {},
             'sess': {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'seq': 0, 'perdaSeq': 0.0, 'ultStake': 0.0, 'reais': 0, 'epRes': int(time.time()), 'ultEp': 0},
             'V': {'cnt': 0, 'pronto': False, 'ab': None}, 'T': {}, 'fonte': ch(cf.get('fonte'), ('tela', 'est', 'duas'), 'tela'), 'qt': int(ch(int(num(cf.get('qt'), 0, 0, 80)), (0, 55, 60, 65), 0)),   # ESTRATEGIAS-DIG-V1
             'erros': 0, 'fase': 'ligando', 'fase2': '', 'saldo': float(info['saldo']) if info.get('saldo') is not None else None, 'tipo_fim': ''}
        u['ests'] = [e for e in ES.le(cf.get('ests')) if e['on']] if u['fonte'] != 'tela' else []   # ESTRATEGIAS-DIG-V1
        if u['fonte'] != 'tela' and not u['ests']:
            return jsonify({'ok': False, 'erro': 'ligue pelo menos uma estratégia em "Minhas estratégias" (ou escolha a fonte Configuração da tela)'}), 400
        nv.salva(conta, u)
        nv.kv.set(P + 'tlig:' + conta, str(u['t_lig']), ex=86400 * 30)
        nv.kv.set(P + 'pmot:' + conta, '', ex=60)
        nv.liga(conta, True)
        Ls = nv.lista()
        if conta not in Ls:
            Ls.append(conta)
            nv.kv.jset(K_LISTA, Ls)
        nv.garante()
        ex = []
        if u['virt'] and u['vmodo'] != 'off':
            ex.append('%d perda(s) virtual(is) %s' % (u['virt'], {'sempre': 'antes de cada entrada', 'inicio': 'só no início', 'perda': 'depois de perder'}[u['vmodo']]))
        if rules:
            ex.append('%d regra(s) de frequência' % len(rules))
        if u['conf']:
            ex.append('confirma %d do outro lado' % u['conf'])
        if u['pct']:
            ex.append('entrada %s%% da banca' % ('%g' % u['pct']))
        if u['trava']:
            ex.append('trava de lucro %d%%' % u['trava'])
        if u['deg'] > 0:
            ex.append('🪜 degrau $%.2f' % u['deg'])
        if u['ests']:
            ex.append('🎯 %s: %s' % ('só as suas estratégias' if u['fonte'] == 'est' else 'estratégias + tela', ' | '.join(e['nome'] for e in u['ests'])[:200]) + (' · quente %d%%' % u['qt'] if u['qt'] else ''))
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '🤖 ALPHA IA AVANÇADO LIGADO NA NUVEM · conta %s · %s · %s · %d tick(s) · entrada $%.2f · %s · meta $%.2f · limite $%.2f%s' % (
            info['tipo'].upper(), NOME[u['mk']], nv.nome(u), u['dur'], stake, {'fixa': 'entrada fixa', 'mult': 'gale ×%g · %d tentativas' % (u['mult'], u['tent']), 'smart': 'recuperação inteligente · %d tentativas' % u['tent']}[u['ger']],
            meta, stop, (' · ' + ' · '.join(ex)) if ex else '')})
        return jsonify({'ok': True, 'cfg': publico(u)})

    @app.route('/api/nuvem-iav/desligar', methods=['POST'])
    def _niav_desligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        u = nv.cfg(conta)
        mot = 'encerrado por você' + (' (a operação aberta termina normalmente)' if u.get('ab') else '')
        nv.kv.set(P + 'pmot:' + conta, mot, ex=86400)
        nv.liga(conta, False)
        if u:
            u['parado'], u['t_parou'], u['fase'], u['tipo_fim'] = mot, int(time.time()), 'parado', 'voce'
            nv.salva(conta, u)
            nv.hist(conta, u, mot)
        nv.op_log(conta, {'t': int(time.time()), 'aviso': 'ALPHA IA AVANÇADO ENCERRADO por você'})
        return jsonify({'ok': True})

    @app.route('/api/nuvem-iav/limpar', methods=['POST'])
    def _niav_limpar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        nv.kv.jset(P + 'ops:' + str(d['conta']), [], ex=86400 * 30)
        return jsonify({'ok': True})

    @app.route('/api/nuvem-iav/catalogo', methods=['POST'])   # ESTRATEGIAS-DIG-V1
    def _niav_catalogo():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        EST['quer'] = time.time()
        nv.garante()
        mk = d.get('mk') if d.get('mk') in MERC else 'R_100'
        with LK:
            D = list(DG[mk])
        if len(D) < 300:
            return jsonify({'ok': True, 'lendo': True, 'ticks': len(D), 'mk': mk, 'ests': [], 'auto': None})
        ee = ES.le(d.get('ests'))
        out = []
        for e in ee:
            st = ES.stats(e, D)
            st.update({'id': e['id'], 'nome': e['nome']})
            out.append(st)
        auto = ES.catalogo(D, ('pi', 'ab'), mk) if d.get('auto') else None
        return jsonify({'ok': True, 'ticks': len(D), 'mk': mk, 'ests': out, 'auto': auto})

    @app.route('/api/nuvem-iav/estado', methods=['POST'])
    def _niav_estado():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        u = nv.cfg(conta)
        if u:
            u['ligado'] = nv.ligado(conta)
        mt = float(nv.kv.get(K_MOTOR) or 0)
        h = nv.kv.get(P + 'hb:' + conta)
        return jsonify({'ok': True, 'versao': VERSAO, 'hist': nv.kv.jget(P + 'hist:' + conta, []) or [],
                        'cfg': publico(u) if u else None, 'ops': (nv.kv.jget(P + 'ops:' + conta, []) or [])[:int(num(d.get('n'), 60, 1, 200))],
                        'motor': time.time() - mt < 60, 'robo_idade': int(time.time() - float(h)) if h else None,
                        'saldo': (u.get('saldo') if (u and u.get('ligado') and u.get('saldo') is not None) else info.get('saldo'))})

    @app.route('/api/admin/nuvem-iav', methods=['GET'])
    def _niav_admin():
        s = os.environ.get('ADMIN_SENHA', '')
        if not s or request.headers.get('X-Admin-Token') != s:
            return jsonify({'ok': False}), 403
        out = []
        for conta in nv.lista():
            u = nv.cfg(conta)
            out.append({'conta': conta[:3] + '…' + conta[-3:], 'tipo': u.get('tipo'), 'ligado': nv.ligado(conta), 'parado': u.get('parado'), 'sess': u.get('sess'), 'fase': u.get('fase')})
        return jsonify({'ok': True, 'versao': VERSAO, 'lider': nv.lider, 'pid': nv.pid, 'ws': EST['ws'], 'ticks': EST['ticks'], 'pessoas': out})

    log('%s registrada' % VERSAO)
    return nv
