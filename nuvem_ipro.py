# -*- coding: utf-8 -*-
"""NUVEM-IPRO-V1 — Alpha IA Pro na nuvem: o MESMO motor da página do IA Pro rodando no servidor, com a página fechada.

- Nota de cada contrato = a mesma função do site (/api/pro/analisar do frontend_server.py, copiada na instalação):
  Par/Ímpar (frequência nos 20, sequência, reforço) · Over 4/Under 5 (baixos/altos nos 10, seguidos, média) · Igual/Diferente.
  FIXO: entra com nota >= 52 no contrato escolhido · AUTO: o melhor dos 6, com nota >= 45.
- Espera depois de cada resultado pelo modo (Baixo risco 30 s · Preciso 20 s · Balanceado 10 s · Veloz 5 s; no AUTO pela nota).
- Gale igual ao da página: max((perda da sequência + entrada) / pagamento da tabela, entrada × mult^passo, entrada), passo até 5.
- Travas iguais: limite de perda (para ANTES), trava da meta (30-60%), Sprint, pausa depois de N perdas, espera, confirmar N do
  outro lado, regras de frequência de dígitos, % da banca, entradas virtuais (agora com o dígito REAL: antes era sorteio).
- Novo (opcional, desligado): trava em degraus (D, % do pico, só antes do último gale).
Rotas: POST /api/nuvem-ipro/ligar|desligar|estado|limpar {token, conta[, cfg]} · GET /api/admin/nuvem-ipro (X-Admin-Token)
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

VERSAO = 'NUVEM-IPRO-V1.1'   # V1.1 ESTRATEGIAS-DIG-V1: minhas estratégias + catalogador
MERC = ['R_10', 'R_25', 'R_50', 'R_75', 'R_100', '1HZ10V', '1HZ25V', '1HZ50V', '1HZ75V', '1HZ100V']
NOME = {'R_10': 'Volatility 10', 'R_25': 'Volatility 25', 'R_50': 'Volatility 50', 'R_75': 'Volatility 75', 'R_100': 'Volatility 100',
        '1HZ10V': 'Volatility 10 (1s)', '1HZ25V': 'Volatility 25 (1s)', '1HZ50V': 'Volatility 50 (1s)', '1HZ75V': 'Volatility 75 (1s)', '1HZ100V': 'Volatility 100 (1s)'}
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
P = 'nuvem_ipro:'
K_LISTA, K_LIDER, K_MOTOR = P + 'lista', P + 'lider', P + 'motor'
BRT = timezone(timedelta(hours=-3))
MAXH = 6000
DG = {s: deque(maxlen=MAXH) for s in MERC}
EP = {s: deque(maxlen=MAXH) for s in MERC}
PIP = {s: None for s in MERC}
TC = {s: 0 for s in MERC}
EST = {'pausa': False, 'ws': '', 'ticks': 0}
LK = threading.RLock()
TIPOS = ['DIGITEVEN', 'DIGITODD', 'DIGITOVER', 'DIGITUNDER', 'DIGITMATCH', 'DIGITDIFF']
NCT = {'DIGITEVEN': 'PAR', 'DIGITODD': 'ÍMPAR', 'DIGITOVER': 'OVER 4', 'DIGITUNDER': 'UNDER 5', 'DIGITMATCH': 'IGUAL', 'DIGITDIFF': 'DIFERENTE'}
PAYT = {'DIGITEVEN': 0.87, 'DIGITODD': 0.87, 'DIGITOVER': 0.95, 'DIGITUNDER': 0.95, 'DIGITMATCH': 8.0, 'DIGITDIFF': 0.05}   # a tabela da página (proGetPayout)
MODOS = {'baixo_risco': 30, 'preciso': 20, 'balanceado': 10, 'veloz': 5}   # espera (s) depois de cada resultado (_proModoNegConfig)
LIM_FIXO, LIM_AUTO = 52, 45   # (trocados na instalação se o site usar outros)


# ---------------- a nota (a MESMA do site; o instalador põe aqui a cópia exata do frontend_server.py) ----------------
#@@ANALISAR@@  (copiada de ~/alpha-dolar-2.0/frontend_server.py em 23/12/2026)
def analisar_tipo(ct, d):
    u20=d[-20:]; u10=d[-10:]; u30=d[-30:] if len(d)>=30 else d[:]
    pares=sum(1 for x in u20 if x%2==0); rp=pares/20
    media_u10=sum(u10)/10; last=d[-1]; last_par=last%2
    streak=1
    for i in range(len(d)-2, max(len(d)-9,-1), -1):
        if d[i]%2==last_par: streak+=1
        else: break
    score=0; barrier=None; desc=''
    if ct=='DIGITEVEN':
        s1=rp if rp>=0.60 else (rp*0.85 if rp>=0.55 else rp*0.5)
        s2=min(0.55+streak*0.05,0.80) if streak>=4 and last_par==1 else (0.58 if streak<=2 and last_par==0 else 0.45)
        s3=0.65 if rp>=0.55 else 0.40
        score=s1*0.45+s2*0.35+s3*0.20; desc=f'Par:{round(rp*100)}% Str:{streak}'
    elif ct=='DIGITODD':
        ri=1-rp
        s1=ri if ri>=0.60 else (ri*0.85 if ri>=0.55 else ri*0.5)
        s2=min(0.55+streak*0.05,0.80) if streak>=4 and last_par==0 else (0.58 if streak<=2 and last_par==1 else 0.45)
        s3=0.65 if ri>=0.55 else 0.40
        score=s1*0.45+s2*0.35+s3*0.20; desc=f'Impar:{round(ri*100)}% Str:{streak}'
    elif ct=='DIGITOVER':
        baixos=sum(1 for x in u10 if x<5)
        s1=0.75 if baixos>=7 else (0.65 if baixos>=6 else (0.55 if baixos>=5 else 0.30))
        seqB=0
        for i in range(len(d)-1, max(len(d)-6,-1), -1):
            if d[i]<5: seqB+=1
            else: break
        s2=0.70 if seqB>=3 else (0.60 if seqB>=2 else 0.40)
        s3=0.70 if media_u10<4 else (0.60 if media_u10<4.5 else 0.35)
        score=s1*0.40+s2*0.35+s3*0.25; desc=f'Baixos:{baixos}/10'
    elif ct=='DIGITUNDER':
        altos=sum(1 for x in u10 if x>=5)
        s1=0.75 if altos>=7 else (0.65 if altos>=6 else (0.55 if altos>=5 else 0.30))
        seqA=0
        for i in range(len(d)-1, max(len(d)-6,-1), -1):
            if d[i]>=5: seqA+=1
            else: break
        s2=0.70 if seqA>=3 else (0.60 if seqA>=2 else 0.40)
        s3=0.70 if media_u10>5.5 else (0.60 if media_u10>5 else 0.35)
        score=s1*0.40+s2*0.35+s3*0.25; desc=f'Altos:{altos}/10'
    elif ct=='DIGITMATCH':
        freq=[0]*10
        for x in u30: freq[x]+=1
        max_f=max(freq); dig_f=freq.index(max_f); pct=max_f/len(u30)
        s1=0.75 if pct>=0.20 else (0.65 if pct>=0.15 else (0.55 if pct>=0.12 else 0.35))
        recente=sum(1 for x in d[-5:] if x==dig_f)
        s2=0.70 if recente>=2 else (0.55 if recente>=1 else 0.35)
        b1=sum(1 for x in u10 if x==dig_f); b2=sum(1 for x in u20[:10] if x==dig_f)
        s3=0.70 if b1>=2 and b2>=2 else (0.55 if b1>=2 or b2>=2 else 0.35)
        score=s1*0.40+s2*0.35+s3*0.25; barrier=dig_f; desc=f'Digito:{dig_f} Freq:{round(pct*100)}%'
    elif ct=='DIGITDIFF':
        freq=[0]*10
        for x in u20: freq[x]+=1
        max_f=max(freq); entropia=max_f/20
        s1=0.75 if entropia<=0.15 else (0.65 if entropia<=0.20 else (0.55 if entropia<=0.25 else 0.35))
        last_dig=d[-1]; rep=sum(1 for x in d[-5:-1] if x==last_dig)
        s2=0.70 if rep==0 else (0.50 if rep==1 else 0.30)
        score=s1*0.45+s2*0.35+0.50*0.20; barrier=last_dig; desc=f'Entr:{round(entropia*100)}%'
    return {'score':round(score*100), 'barrier':barrier, 'desc':desc}
#@@FIM@@


def analisa(modo, ct, d):
    """o mesmo que /api/pro/analisar: {score, entrar, ct, barrier, desc}"""
    if len(d) < 20:
        return {'score': 0, 'entrar': False, 'ct': ct, 'barrier': None, 'desc': 'Coletando...'}
    if modo == 'auto':
        m = {'score': 0, 'ct': 'DIGITEVEN', 'barrier': None, 'desc': ''}
        for t in TIPOS:
            r = analisar_tipo(t, d)
            if r['score'] > m['score']:
                m = {'score': r['score'], 'ct': t, 'barrier': r['barrier'], 'desc': r['desc']}
        return dict(m, entrar=m['score'] >= LIM_AUTO)
    r = analisar_tipo(ct, d)
    return dict(r, ct=ct, entrar=r['score'] >= LIM_FIXO)


def log(*a):
    _log('[IA Pro]', *a)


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


def contrario(ct):   # IAPRO-CONFIRMA: o lado contrário (texto, teste)
    if ct == 'DIGITEVEN':
        return 'ímpares', lambda d: d % 2 == 1
    if ct == 'DIGITODD':
        return 'pares', lambda d: d % 2 == 0
    if ct == 'DIGITOVER':
        return 'de 0 a 4', lambda d: d <= 4
    if ct == 'DIGITUNDER':
        return 'de 5 a 9', lambda d: d >= 5
    return None


def _extrato(conta, tipo, cid, sym, stake, pl, tp):
    try:
        from nuvem_clique import _extrato as _ex
    except Exception:
        try:
            from backend.nuvem_clique import _extrato as _ex   # noqa
        except Exception:
            return
    try:
        _ex(conta, tipo, cid, sym, stake, pl, 'ia-pro', 'Alpha IA Pro', tp)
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


class NuvemIPro(object):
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
                ws = websocket.create_connection(url, timeout=15, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaIAPro nuvem)'])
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
                            if u.get('saldo_ini') is None:
                                u['saldo_ini'] = r2(u['saldo'] - float(u['sess']['pl']))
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
                return self.para(conta, u, 'SUA SESSÃO NA DERIV EXPIROU: abra o Alpha IA Pro e ligue de novo', 'stop')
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
        a, T = time.time(), u['T']
        if a < float(T.get('pausaAte') or 0):
            return self.fase(u, '⏸ Em pausa', 'volta em %d s' % int(float(T['pausaAte']) - a + 1))
        return False

    # ---------- o motor (igual ao proOnTick da página) ----------
    def passo(self, conta, c, u):
        s, sess, T = u.get('mk') or 'R_100', u['sess'], u['T']
        with LK:
            D = list(DG[s])[-50:]
            E = list(EP[s])[-50:]
        pl = float(sess['pl'])
        if float(u['tp']) > 0 and pl >= float(u['tp']) - 1e-9:
            self.para(conta, u, '🎯 META BATIDA: %s em %d operações' % (_f(pl), sess['n']), 'win')
            return True
        vp = u.get('vp')
        if vp:   # entrada virtual aberta: o resultado é o dígito do tick seguinte (dígito REAL)
            nx = [(e, d) for e, d in zip(E, D) if e > vp['ep']]
            if not nx:
                return False
            d0 = nx[0][1]
            ok = ganha(vp['ct'], vp['bar'], d0)
            u['vp'] = None
            u['vc'] = int(u.get('vc') or 0) + 1
            u['vr'] = (str(u.get('vr') or '') + ('1' if ok else '0'))[-20:]
            self.op_log(conta, {'t': int(time.time()), 'aviso': '🎭 Virtual %d/%d · %s · saiu %d · %s' % (u['vc'], int(u['vN']), NCT.get(vp['ct'], vp['ct']), d0, 'teria GANHO' if ok else 'teria PERDIDO')})
            return True
        a = time.time()
        if a < float(T.get('pausaAte') or 0):
            return self.espera_fase(u)
        if a < float(T.get('esperaAte') or 0) or a < float(sess.get('cdAte') or 0):
            return self.fase(u, '⏳ Esperando', 'espera depois do resultado (%d s)' % int(max(float(T.get('esperaAte') or 0), float(sess.get('cdAte') or 0)) - a + 1))
        g, porque = None, ''
        if (u.get('fonte') or 'ia') != 'ia' and u.get('ests'):   # ESTRATEGIAS-DIG-V1: as suas estratégias
            with LK:
                DL = list(DG[s])[-1500:]
            g, porque = ES.dispara(u['ests'], DL, s, int(u.get('qt') or 0))
        if g:
            ce = ES.ent(g['ent'])
            r = {'score': 0, 'entrar': True, 'ct': ce[0], 'barrier': ce[1], 'desc': 'estratégia', 'est': g['nome']}
            ct, bar = ce[0], ce[1]
        elif (u.get('fonte') or 'ia') == 'est':
            return self.fase(u, '🎯 Esperando o gatilho', porque or 'esperando o gatilho das suas estratégias')
        else:
            r = analisa(u['modo'], u['ct'], D)
            u['nota'] = {'score': r['score'], 'ct': r['ct'], 'desc': r['desc']}
            if not r['entrar']:
                return self.fase(u, '🧠 Analisando', 'nota %d%% · %s · %s (entra com %d%%)' % (r['score'], NCT.get(r['ct'], r['ct']), r['desc'], LIM_AUTO if u['modo'] == 'auto' else LIM_FIXO))
            ct, bar = r['ct'], r['barrier']
            if ct == 'DIGITOVER':
                bar = 4
            elif ct == 'DIGITUNDER':
                bar = 5
        n = int(u.get('conf') or 0)   # confirmar antes de entrar: N dígitos seguidos do outro lado, só depois do último resultado
        L = contrario(ct) if n else None
        if L:
            k = 0
            for e, d in zip(reversed(E), reversed(D)):
                if e <= float(sess.get('epRes') or 0) or not L[1](d):
                    break
                k += 1
            if k < n:
                return self.fase(u, '🔎 Confirmando', 'esperando %d dígitos %s seguidos para entrar em %s (%d/%d)' % (n, L[0], NCT.get(ct, ct), k, n))
        F = u.get('freq') or {}
        if F.get('on') and F.get('regras'):   # regras de frequência de dígitos
            q = int(F.get('qtd') or 25)
            rec = D[-q:] if q <= len(D) else list(DG[s])[-q:]
            if len(rec) < q:
                return self.fase(u, '📊 Freq. dígitos', 'juntando %d dígitos' % q)
            for rg in F['regras']:
                if rec.count(int(rg['d'])) * 100.0 / len(rec) >= float(rg['p']):
                    return self.fase(u, '📊 Freq. dígitos', 'aguardando condição (dígito %d < %s%%)' % (int(rg['d']), rg['p']))
        if int(u.get('vN') or 0) > 0 and int(u.get('vc') or 0) < int(u['vN']):   # entrada virtual antes da real
            u['vp'] = {'ct': ct, 'bar': bar, 'ep': E[-1] if E else 0}
            return self.fase(u, '🎭 Virtual', '%d/%d · %s (sem dinheiro)' % (int(u.get('vc') or 0) + 1, int(u['vN']), NCT.get(ct, ct)))
        return self.compra(conta, c, u, ct, bar, r)

    def stake(self, u, ct):
        sess = u['sess']
        base = float(sess.get('base') or u['stake'])
        if float(sess.get('perdaAcum') or 0) <= 0:
            base = float(u['stake'])
            if u.get('pct'):   # % da banca: a cada ciclo novo
                b = (u.get('saldo_ini') if u.get('saldo_ini') is not None else u.get('saldo'))
                if b is not None:
                    b = float(b) + float(sess['pl'])
                    x = math.floor(b * float(u['pct'])) / 100.0
                    if float(u.get('pmax') or 0) > 0:
                        x = min(x, float(u['pmax']))
                    base = max(0.35, r2(x))
            sess['base'] = base
            return r2(base)
        x = max((float(sess['perdaAcum']) + base) / PAYT.get(ct, 0.87), base * math.pow(float(u['mult']), int(sess.get('step') or 0)), base)
        return r2(x)

    def compra(self, conta, c, u, ct, bar, r):
        sess, T = u['sess'], u['T']
        s = u.get('mk') or 'R_100'
        st = self.stake(u, ct)
        pl, lim = float(sess['pl']), float(u['sl'])
        if T.get('armada'):   # trava da meta: a entrada cabe no piso
            cabe = math.floor((pl - float(T['piso'])) * 100 + 1e-6) / 100.0
            if cabe < 0.35:
                self.para(conta, u, '🛡 TRAVA: não cabe mais nenhuma entrada sem descer do lucro garantido de $%.2f · resultado %s' % (float(T['piso']), _f(pl)), 'trava')
                return True
            if st > cabe:
                self.op_log(conta, {'t': int(time.time()), 'aviso': '🛡 Trava armada: entrada reduzida de $%.2f para $%.2f para não descer do piso' % (st, cabe)})
                st = r2(cabe)
        if lim > 0 and -pl + st > lim + 1e-9:
            self.para(conta, u, '🧯 A próxima entrada ($%.2f) passaria do seu limite de perda ($%.2f). O robô parou ANTES de entrar · resultado %s' % (st, lim, _f(pl)), 'stop')
            return True
        pz = _piso_deg(u, sess)
        if pz > 0:
            ult = int(sess.get('step') or 0) >= 5
            if int(u.get('dgm') or 0) and not ult and (pl - st < -1e-9 or (float(sess.get('perdaAcum') or 0) <= 0 and pl <= pz + 1e-9)):
                self.para(conta, u, '🪜 TRAVA EM DEGRAUS: parou e segurou o que tinha · a entrada de $%.2f não cabe no lucro da sessão (guardado +$%.2f) · resultado %s' % (st, pz, _f(pl)), 'trava')
                return True
            if (not int(u.get('dgm') or 0) or ult) and pl - st < pz - 1e-9:
                self.para(conta, u, '🪜 TRAVA EM DEGRAUS: guardou +$%.2f · a próxima entrada ($%.2f) poderia descer abaixo disso · resultado %s' % (pz, st, _f(pl)), 'trava')
                return True
        if u.get('saldo') is not None and st > float(u['saldo']) + 1e-9:
            self.para(conta, u, 'PARADO: saldo insuficiente para a entrada de $%.2f' % st, 'stop')
            return True
        prm = {'contract_type': ct, 'amount': st, 'basis': 'stake', 'currency': u.get('moeda') or 'USD', 'duration': 1, 'duration_unit': 't'}
        if bar is not None and ct in ('DIGITOVER', 'DIGITUNDER', 'DIGITMATCH', 'DIGITDIFF'):
            prm['barrier'] = str(int(bar))
        prm[c.symkey] = s
        q = c.req({'buy': 1, 'price': st, 'parameters': prm}, 10)
        msg = ((q.get('error') or {}).get('message') or '')
        if q.get('error') and ('symbol' in msg.lower() or 'Properties not allowed' in msg or 'validation' in msg.lower()):
            prm.pop(c.symkey, None)
            c.symkey = 'symbol' if c.symkey == 'underlying_symbol' else 'underlying_symbol'
            prm[c.symkey] = s
            q = c.req({'buy': 1, 'price': st, 'parameters': prm}, 10)
            msg = ((q.get('error') or {}).get('message') or '')
        if q.get('error'):
            u['erros'] = int(u.get('erros') or 0) + 1
            sess['cdAte'] = time.time() + 3
            self.op_log(conta, {'t': int(time.time()), 'aviso': 'A Deriv recusou a entrada: ' + msg[:120]})
            if u['erros'] >= 3 or 'balance' in msg.lower() or 'insufficient' in msg.lower():
                self.para(conta, u, 'PARADO: a Deriv recusou 3 entradas seguidas (%s)' % msg[:90], 'stop')
            return True
        b = q.get('buy') or {}
        u['erros'] = 0
        if int(u.get('vN') or 0) > 0:
            u['vc'] = 0   # atingiu as virtuais: entrou de verdade e zera para a próxima
        nm = NCT.get(ct, ct) if ct not in ('DIGITMATCH', 'DIGITDIFF') else '%s %d' % (NCT[ct], int(bar))
        u['ab'] = {'cid': b.get('contract_id'), 'st': float(b.get('buy_price') or st), 'mk': s, 'ct': ct, 'bar': bar, 'nm': nm, 't': time.time(), 'step': int(sess.get('step') or 0), 'nota': r['score']}
        self.op_log(conta, {'t': int(time.time()), 'aviso': '📤 Entrada: %s · %s · $%.2f · %s%s' % (nm, NOME.get(s, s), u['ab']['st'], ('estratégia "%s"' % r['est']) if r.get('est') else 'nota %d%%' % r['score'], (' · recuperação %d' % u['ab']['step']) if float(sess.get('perdaAcum') or 0) > 0 else '')})
        self.fase(u, 'Em operação', '%s · %s · $%.2f' % (NOME.get(s, s), nm, u['ab']['st']))
        return True

    def confere(self, conta, c, u):
        ab = u['ab']
        if time.time() - float(ab['t']) < 1.2 or time.time() - float(ab.get('ult') or 0) < 0.6:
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
                self.op_log(conta, {'t': int(time.time()), 'aviso': 'Sem resultado do contrato %s em 3 min: confira no histórico da Deriv' % ab['cid']})
                return 'ok'
            return None
        u.pop('ab', None)
        if not self.kv.setnx(P + 'contou:%s' % ab['cid'], '1', 86400 * 3):
            return 'ok'
        try:
            pl = r2(float(q.get('profit')))
        except Exception:
            pl = r2(float(q.get('sell_price') or 0) - float(q.get('buy_price') or ab['st']))
        won = pl > 0
        sess, T = u['sess'], u['T']
        sess['pl'], sess['n'] = r2(float(sess['pl']) + pl), int(sess['n']) + 1
        try:
            sess['epRes'] = int(q.get('exit_tick_time') or q.get('sell_spot_time') or q.get('sell_time') or time.time())
        except Exception:
            sess['epRes'] = int(time.time())
        saiu = None
        try:
            v = q.get('exit_tick_display_value') or q.get('exit_tick')
            if v is not None:
                saiu = int(str(v).strip()[-1]) if isinstance(v, str) and str(v).strip()[-1:].isdigit() else dig(v, PIP.get(ab['mk']) if PIP.get(ab['mk']) is not None else 2)
        except Exception:
            pass
        self.op_log(conta, {'t': int(time.time()), 'mk': ab['mk'], 'nome': NOME.get(ab['mk'], ab['mk']), 'tipo': ab['nm'], 'st': ab['st'], 'pl': pl, 'cid': ab['cid'], 'g': ab['step'], 'saiu': saiu})
        _extrato(conta, u.get('tipo'), ab['cid'], ab['mk'], ab['st'], pl, ab['nm'] + (' G%d' % ab['step'] if ab['step'] else ''))
        if won:
            sess['w'] = int(sess['w']) + 1
            sess['perdaAcum'], sess['step'] = 0.0, 0
        else:
            sess['l'] = int(sess.get('l') or 0) + 1
            sess['perdaAcum'] = r2(float(sess.get('perdaAcum') or 0) + abs(pl))
            sess['step'] = min(int(sess.get('step') or 0) + 1, 5)
        cd = MODOS.get(u.get('modoNeg'), 10)
        if u['modo'] == 'auto':   # no AUTO a espera vem da nota (proGetModoConfig)
            with LK:
                D = list(DG[ab['mk']])[-50:]
            if len(D) >= 20:
                mm = max(analisar_tipo(t, D)['score'] for t in TIPOS[:4])
                cd = 30 if mm >= 72 else 20 if mm >= 60 else 10 if mm >= 50 else 5
        sess['cdAte'] = time.time() + cd
        self.fase(u, 'WIN' if won else 'LOSS', '%s%s · %s' % (('saiu %d · ' % saiu) if saiu is not None else '', ab['nm'], _f(pl)))
        pz = _deg_sobe(u, sess)
        if pz:
            self.op_log(conta, {'t': int(time.time()), 'aviso': '🪜 Degrau: o lucro chegou a +$%.2f · o robô guarda +$%.2f' % (sess['pico'], pz)})
        # travas (iguais às da página)
        pl, lim, meta, tr = float(sess['pl']), float(u['sl']), float(u['tp']), int(u.get('trv') or 0)
        if won:
            T['w'] = int(T.get('w') or 0) + 1; T['ls'] = 0
        else:
            T['l'] = int(T.get('l') or 0) + 1; T['ls'] = int(T.get('ls') or 0) + 1
        T['mx'] = max(float(T.get('mx') or 0), pl)
        if tr and not T.get('armada') and pl >= meta * tr / 100.0 - 1e-9:
            T['armada'] = True
            self.op_log(conta, {'t': int(time.time()), 'aviso': '🛡 Trava armada: o lucro passou de %d%% da meta. Daqui pra frente a entrada cabe no piso e a próxima perda para o robô.' % tr})
        if T.get('armada'):
            T['piso'] = r2(float(T['mx']) * 0.5)
        if int(u.get('itv') or 0):
            T['esperaAte'] = time.time() + int(u['itv'])
        if meta > 0 and pl >= meta - 1e-9:
            self.para(conta, u, '🎯 META BATIDA: %s em %d operações' % (_f(pl), sess['n']), 'win')
            return 'parou'
        if T.get('armada') and not won:
            self.para(conta, u, '🛡 A trava segurou o lucro: veio uma perda depois de armar · resultado %s' % _f(pl), 'trava')
            return 'parou'
        if lim > 0 and -pl >= lim - 1e-9:
            self.para(conta, u, '🧯 Limite de perda de $%.2f atingido · resultado %s' % (lim, _f(pl)), 'stop')
            return 'parou'
        if int(u.get('sw') or 0) and int(T['w']) >= int(u['sw']):
            self.para(conta, u, '🏁 Sprint concluído: %d acertos · resultado %s' % (T['w'], _f(pl)))
            return 'parou'
        if int(u.get('slx') or 0) and int(T['l']) >= int(u['slx']):
            self.para(conta, u, '🏁 Sprint encerrado: %d erros · resultado %s' % (T['l'], _f(pl)))
            return 'parou'
        if float(sess.get('piso') or 0) > 0 and pl <= float(sess['piso']) + 1e-9 and not int(u.get('dgm') or 0) and float(sess.get('perdaAcum') or 0) <= 0:
            self.para(conta, u, '🪜 TRAVA EM DEGRAUS: o lucro voltou até o degrau guardado (+$%.2f) · resultado %s' % (float(sess['piso']), _f(pl)), 'trava')
            return 'parou'
        if not won and int(u.get('pp') or 0) and int(T['ls']) >= int(u['pp']):
            T['ls'] = 0
            T['pausaAte'] = time.time() + int(u.get('pm') or 3) * 60
            self.op_log(conta, {'t': int(time.time()), 'aviso': '⏸ %d perdas seguidas: pausa de %d min. O robô volta sozinho%s' % (int(u['pp']), int(u.get('pm') or 3), ' e continua a recuperação (sempre dentro do limite).' if float(sess.get('perdaAcum') or 0) > 0 else '.')})
        return 'ok'


def register_nuvem_ipro(app):
    from flask import request, jsonify
    nv = NuvemIPro()

    def solta():
        EST['pausa'] = True
        try:
            if nv.kv.get(K_LIDER) == nv.eu:
                nv.kv.set(K_LIDER, '', ex=1)
        except Exception:
            pass
    atexit.register(solta)

    @app.before_request
    def _nipro_garante():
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

    @app.route('/api/nuvem-ipro/ligar', methods=['POST'])
    def _nipro_ligar():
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
            return jsonify({'ok': False, 'erro': 'o Alpha IA Pro já está ligado na nuvem nesta conta'}), 400
        if ab0:
            return jsonify({'ok': False, 'erro': 'o robô está terminando a última operação. Espere alguns segundos e ligue de novo.'}), 400
        if str(info.get('tipo')) == 'real':
            nvp = _nivel_plano(str(d.get('token') or ''))
            if nvp is None:
                return jsonify({'ok': False, 'erro': 'não consegui confirmar o seu plano agora; tente de novo em instantes'}), 503
            if nvp < 2:
                return jsonify({'ok': False, 'erro': 'Na conta real o Alpha IA Pro faz parte do plano Alpha Pro. Na demo é liberado.'}), 403
        stake = num(cf.get('stake'), 0.35, 0.35, 5000)
        tp, sl = num(cf.get('tp'), 0, 0, 1000000), num(cf.get('sl'), 0, 0, 1000000)
        if not (tp > 0 and sl > 0):
            return jsonify({'ok': False, 'erro': 'defina o lucro alvo e o stop loss antes de ligar'}), 400
        if stake > sl:
            return jsonify({'ok': False, 'erro': 'a entrada é maior que o stop loss'}), 400
        fr = cf.get('freq') or {}
        regras = []
        for rg in (fr.get('regras') or [])[:10]:
            try:
                regras.append({'d': int(rg.get('d', rg.get('digito'))), 'p': float(rg.get('p', rg.get('pct')))})
            except Exception:
                pass
        dgp = int(num(cf.get('dgp'), 0, 0, 100))
        u = {'conta': conta, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'], 'parado': '', 't_lig': int(time.time()),
             'mk': ch(cf.get('mk'), MERC, 'R_100'), 'ct': ch(cf.get('ct'), TIPOS, 'DIGITEVEN'), 'modo': ch(cf.get('modo'), ('fixo', 'auto'), 'fixo'),
             'modoNeg': ch(cf.get('modoNeg'), tuple(MODOS), 'balanceado'), 'stake': stake, 'mult': num(cf.get('mult'), 2.2, 1.0, 5),
             'tp': tp, 'sl': sl, 'trv': int(ch(int(num(cf.get('trv'), 40, 0, 90)), (0, 30, 40, 50, 60), 40)),
             'sw': int(num(cf.get('sw'), 0, 0, 100)), 'slx': int(num(cf.get('slx'), 0, 0, 100)), 'pp': int(num(cf.get('pp'), 3, 0, 20)), 'pm': int(num(cf.get('pm'), 3, 1, 60)),
             'itv': int(num(cf.get('itv'), 0, 0, 600)), 'conf': int(num(cf.get('conf'), 0, 0, 10)),
             'pct': num(cf.get('pct'), 0, 0, 20), 'pmax': num(cf.get('pmax'), 0, 0, 100000), 'vN': int(num(cf.get('vN'), 0, 0, 10)), 'vc': 0, 'vp': None, 'vr': '',
             'freq': {'on': bool(fr.get('on')) and bool(regras), 'qtd': int(num(fr.get('qtd'), 25, 10, 100)), 'regras': regras},
             'D': num(cf.get('D'), 0, 0, 100000), 'dgp': dgp if dgp in (30, 50, 70, 80, 90) else 0, 'dgm': 1 if str(cf.get('dgm')) in ('1', 'ultimo') else 0,
             'sess': {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'perdaAcum': 0.0, 'step': 0, 'cdAte': 0, 'epRes': int(time.time())},
             'T': {'armada': False, 'piso': 0.0, 'mx': 0.0, 'w': 0, 'l': 0, 'ls': 0, 'pausaAte': 0, 'esperaAte': 0},
             'erros': 0, 'fase': 'ligando', 'fase2': '', 'saldo': float(info['saldo']) if info.get('saldo') is not None else None, 'tipo_fim': ''}
        u['saldo_ini'] = u['saldo']
        u['fonte'] = ch(cf.get('fonte'), ('ia', 'est', 'duas'), 'ia')   # ESTRATEGIAS-DIG-V1
        u['ests'] = [e for e in ES.le(cf.get('ests')) if e['on'] and ES.ent(e['ent'])[0] in ('DIGITEVEN', 'DIGITODD', 'DIGITOVER', 'DIGITUNDER')] if u['fonte'] != 'ia' else []
        u['qt'] = int(ch(int(num(cf.get('qt'), 0, 0, 80)), (0, 55, 60, 65), 0))
        if u['fonte'] != 'ia' and not u['ests']:
            return jsonify({'ok': False, 'erro': 'ligue pelo menos uma estratégia em "Minhas estratégias" (ou escolha a fonte Nota da IA)'}), 400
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
        if u['conf']:
            ex.append('confirma %d do outro lado' % u['conf'])
        if u['vN']:
            ex.append('%d virtuais (dígito real)' % u['vN'])
        if u['freq']['on']:
            ex.append('%d regra(s) de frequência' % len(regras))
        if u['pct']:
            ex.append('entrada %s%% da banca' % ('%g' % u['pct']))
        if u['D'] > 0:
            ex.append('🪜 degrau $%.2f' % u['D'])
        if u['ests']:
            ex.append('🎯 %s: %s' % ('só as suas estratégias' if u['fonte'] == 'est' else 'estratégias + nota', ' | '.join(e['nome'] for e in u['ests'])[:200]) + (' · quente %d%%' % u['qt'] if u['qt'] else ''))
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '🤖 ALPHA IA PRO LIGADO NA NUVEM · conta %s · %s · %s · %s · entrada $%.2f · gale ×%g · alvo $%.2f · stop $%.2f%s' % (
            info['tipo'].upper(), NOME[u['mk']], 'AUTO (melhor dos 6, nota ≥ %d)' % LIM_AUTO if u['modo'] == 'auto' else '%s (nota ≥ %d)' % (NCT[u['ct']], LIM_FIXO),
            {'baixo_risco': 'Baixo risco', 'preciso': 'Preciso', 'balanceado': 'Balanceado', 'veloz': 'Veloz'}[u['modoNeg']] if u['modo'] != 'auto' else 'espera pela nota',
            stake, u['mult'], tp, sl, (' · ' + ' · '.join(ex)) if ex else '')})
        return jsonify({'ok': True, 'cfg': publico(u)})

    @app.route('/api/nuvem-ipro/desligar', methods=['POST'])
    def _nipro_desligar():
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
        nv.op_log(conta, {'t': int(time.time()), 'aviso': 'ALPHA IA PRO ENCERRADO por você'})
        return jsonify({'ok': True})

    @app.route('/api/nuvem-ipro/limpar', methods=['POST'])
    def _nipro_limpar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        nv.kv.jset(P + 'ops:' + str(d['conta']), [], ex=86400 * 30)
        return jsonify({'ok': True})

    @app.route('/api/nuvem-ipro/catalogo', methods=['POST'])   # ESTRATEGIAS-DIG-V1
    def _nipro_catalogo():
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

    @app.route('/api/nuvem-ipro/estado', methods=['POST'])
    def _nipro_estado():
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

    @app.route('/api/admin/nuvem-ipro', methods=['GET'])
    def _nipro_admin():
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
