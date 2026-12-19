# -*- coding: utf-8 -*-
"""NUVEM-DIGITOS-V1 — o robô Alpha Dígitos seguindo a Sala de Sinais NO SERVIDOR (funciona com o celular fechado).

Como funciona:
- A Sala de Sinais (sala_digitos.py) já lê os ticks no servidor. Este módulo "escuta" o motor da sala:
  quando a sala está em ENTRADA e falta 1 tick para o resultado (o mesmo momento em que o robô do navegador compra),
  compra o contrato de 1 tick (DIGITEVEN / DIGITODD) na conta de cada pessoa ligada na nuvem.
- O gale segue a sala (o mesmo tick decide), até o número de gales que a pessoa escolheu.
- Entrada, modo do gale (recuperação exata ou fator), limite de perda e meta são os da pessoa (vêm da tela do robô).
- Limite de perda é teto real: se a próxima entrada passaria do limite, não entra e desliga.
- Tudo fica no Redis (sobrevive ao deploy); contratos abertos no deploy são conferidos pelo servidor novo.

Rotas (a pessoa prova que é dona da conta mandando o token da Deriv do próprio navegador):
  POST /api/nuvem-digitos/ligar     {token, conta, cfg:{base, modo, fator, gales, sl, tp}}
  POST /api/nuvem-digitos/desligar  {token, conta}
  POST /api/nuvem-digitos/estado    {token, conta}
  GET  /api/admin/nuvem-digitos     (X-Admin-Token)
"""
import os, json, time, math, queue, hashlib, threading, atexit, traceback
import urllib.request, urllib.error
from datetime import datetime, timezone, timedelta

VERSAO = 'NUVEM-DIGITOS-V1.15'  # V1.15 NUVEM-DIGITOS-SYNC-V2: o pulo por atraso foi desligado (so mede) · era 'NUVEM-DIGITOS-V1.14'  # V1.14 NUVEM-DIGITOS-SYNC-V1: nao entra com o tick lido atrasado · era 'NUVEM-DIGITOS-V1.13'  # V1.13 NUVEM-DIGITOS-LOSS5-V1: recuperar depois de 1 a 5 LOSS da sala (a recuperacao espera ate 24 h) + pular ate 6 sinais · V1.12  # V1.12 NUVEM-DIGITOS-DEGRAU-V1: trava em degraus (a cada +$D de lucro guarda 50%; não entra se a entrada puder descer abaixo do piso) ·  # V1.11 NUVEM-DIGITOS-CICLOS-V1: ciclos de gale (o ciclo novo continua o gale) + pausa entre ciclos + se perder tudo: volta à entrada ou para ·  # V1.10 NUVEM-PLANO-V1: conta real so com plano ·  # V1.9 NUVEM-GALES-V1: até 20 gales (continua nos próximos sinais), esperar N LOSS da sala, placar da sala ·  # V1.8: hora do tick = a do tick de saída (não a do último preço consultado) · V1.7 V1.7: entrada da nuvem vai pro Robô x Sala pela rota /api/sala-digitos/robo · V1.6 V1.6: diagnóstico vale para todos os processos (fica no Redis) · V1.5 V1.5: grava no Robô x Sala pelo mesmo armazenamento que a sala usa · V1.4 V1.4: dígito = o tick que a sala julgou (o seguinte ao sinal) + entradas da nuvem no Robô x Sala do admin · V1.3 V1.3: dígito de saída certo (texto da Deriv, casas do mercado ou o tick que a sala viu) · V1.2 V1.2: estado traz a situação da sala (ligada/viva) · V1.1  # V1.1: sinal do motor marcado no próprio tick (gunicorn preload) + cada contrato conta 1 vez só
API = 'https://api.derivws.com/trading/v1/options'
APP_ID = os.environ.get('DERIV_OAUTH_APP_ID', '34lv1PuWzjElEuwWcDLyr')
BRT = timezone(timedelta(hours=-3))
K_LISTA, K_MOTOR = 'nuvem_dig:lista', 'nuvem_dig:motor'
PIP = {'R_10': 3, 'R_25': 3, 'R_50': 4, 'R_75': 4, 'R_100': 2, '1HZ10V': 2, '1HZ25V': 2, '1HZ50V': 2, '1HZ75V': 2, '1HZ100V': 2}
DIG_VISTO = {}   # V1.3: sym -> {epoch: dígito} dos últimos ticks que a sala leu
from collections import deque as _dq_sync
ATRASO = {'v': _dq_sync(maxlen=400), 'pulos': 0, 'ult_pulo': 0}   # NUVEM-DIGITOS-SYNC-V1: atraso (s) entre o tick da Deriv e a leitura no servidor
RES_SALA = {}    # V1.4: (k, g) -> (epoch, dígito) do tick que decidiu aquele passo da sala
BRT = timezone(timedelta(hours=-3))


def digito_saida(q, sym):
    """V1.3: a API nova nem sempre manda exit_tick_display_value; float perde o zero do fim (1234.50 -> 1234.5)"""
    for k in ('exit_tick_display_value', 'exit_spot_display_value', 'sell_spot_display_value'):
        v = q.get(k)
        if v not in (None, ''):
            n = ''.join(ch for ch in str(v) if ch.isdigit())
            if n:
                return int(n[-1])
    ep = q.get('exit_tick_time') or q.get('sell_spot_time') or q.get('date_expiry')
    try:
        d = (DIG_VISTO.get(sym) or {}).get(int(ep))
        if d is not None:
            return int(d)
    except Exception:
        pass
    for k in ('exit_tick', 'exit_spot', 'sell_spot'):
        try:
            f = float(q.get(k))
            return int(round(abs(f) * 10 ** PIP.get(sym, 2))) % 10
        except Exception:
            pass
    return None
PARA = {'pausa': False}
CONFERE_ESPERA = 2      # segundos antes de perguntar à Deriv o resultado do contrato


def log(*a):
    print('[NuvemDig]', *a, flush=True)


def ceil2(v):
    return math.ceil(v * 100 - 1e-6) / 100


def r2(v):
    return round(float(v) + 1e-9, 2)


def _gr(u, gmax):   # NUVEM-DIGITOS-GR-TRAVA-V1: gales de cada ciclo de recuperação (-1 = iguais aos do sinal)
    try:
        v = int(u.get('Gr', -1))
    except Exception:
        v = -1
    return gmax if v < 0 else min(v, 30)


def _ini_rec(n, gmax, gr):   # a entrada n é a 1ª de um ciclo de recuperação?
    return n > gmax and (n - gmax - 1) % (gr + 1) == 0


def _num_rec(n, gmax, gr):   # em qual recuperação está a entrada n (0 = ciclo normal)
    return 0 if n <= gmax else (n - gmax - 1) // (gr + 1) + 1


def _fim_ciclo(n, gmax, gr):   # a entrada n é a última do ciclo dela?
    return n == gmax or (n > gmax and (n - gmax) % (gr + 1) == 0)


def piso_deg(u):   # V1.12: trava em degraus — piso = 50% do último degrau atingido pelo maior lucro da sessão
    D = float(u.get('D') or 0)
    pico = float((u.get('sessao') or {}).get('pico') or 0)
    if D <= 0 or pico < D - 1e-9:
        return 0.0
    dp = int(u.get('dgp') or 0)   # DEGRAU-PCT-V1: com %, a partir de D guarda essa % do maior lucro e vai subindo junto
    if dp > 0:
        return r2(math.floor(pico * dp + 1e-6) / 100.0)
    return r2(math.floor(pico / D + 1e-9) * D * 0.5)


def _m(v):
    v = float(v or 0)
    return '%s$%.2f' % ('+' if v >= 0 else '−', abs(v))


def stake_gale(modo, base, fator, nivel, perda, pm):
    """mesma conta do robô do navegador (bot-digitos.html stakeGale)"""
    if nivel <= 0:
        return r2(base)
    if modo == 'rec':
        return max(0.35, ceil2((perda + base * pm) / pm))
    return r2(base * math.pow(max(1.0, fator), nivel))


class KV(object):
    def __init__(self):   # KV-RECONECTA-V1
        self._m, self._rr, self._tent = {}, None, 0.0
        self._url = os.environ.get('REDIS_URL', '').strip()
        self._conecta()

    def _conecta(self):
        self._tent = time.time()
        if not self._url:
            return
        try:
            import redis as _redis
            r = _redis.from_url(self._url, decode_responses=True, socket_timeout=4)
            r.ping()
            if self._rr is None and self._tent > 0:
                log('Redis conectado')
            self._rr = r
        except Exception as e:
            log('Redis indisponivel (tento de novo em 30 s):', e)
            self._rr = None

    @property
    def _r(self):
        if self._rr is None and self._url and time.time() - self._tent > 30:
            self._conecta()
        return self._rr

    @_r.setter
    def _r(self, v):
        self._rr = v

    def get(self, k):
        if self._r is not None:
            try:
                return self._r.get(k)
            except Exception:
                pass
        return self._m.get(k)

    def set(self, k, v, ex=None):
        self._m[k] = v
        if self._r is not None:
            try:
                self._r.set(k, v, ex=ex) if ex else self._r.set(k, v)
            except Exception:
                pass

    def setnx(self, k, v, ex):
        if self._r is not None:
            try:
                return bool(self._r.set(k, v, nx=True, ex=ex))
            except Exception:
                pass
        if k in self._m:
            return False
        self._m[k] = v
        return True

    def jget(self, k, d=None):
        try:
            v = self.get(k)
            return json.loads(v) if v else d
        except Exception:
            return d

    def jset(self, k, v, ex=None):
        self.set(k, json.dumps(v, ensure_ascii=False), ex)


_CT = {'m': {}, 'pausa': 0.0, 'kv': None}   # CONTAS-CACHE-V1
def _ct_kv():
    if _CT['kv'] is None:
        try:
            _CT['kv'] = KV()
        except Exception:
            _CT['kv'] = False
    return _CT['kv'] or None

def _contas_deriv(tok):
    rq = urllib.request.Request(API + '/accounts', headers={'Authorization': 'Bearer ' + tok, 'Deriv-App-ID': APP_ID, 'User-Agent': 'AlphaDolar-Nuvem'})
    try:
        with urllib.request.urlopen(rq, timeout=12) as r:
            return json.loads(r.read().decode() or '{}').get('data') or []
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise PermissionError('TOKEN')
        raise

def contas_do_token(tok):
    """CONTAS-CACHE-V1: 5 min de cache (memoria + Redis); com 429/erro usa a ultima resposta boa (ate 6 h)."""
    h = hashlib.sha256(str(tok).encode()).hexdigest()[:40]
    agora = time.time()
    c = _CT['m'].get(h)
    kv = _ct_kv()
    if (not c or agora - c[0] >= 300) and kv:
        try:
            v = kv.jget('ct:' + h)
            if v and (not c or v.get('t', 0) > c[0]):
                c = (float(v.get('t') or 0), v.get('d') or [])
                _CT['m'][h] = c
        except Exception:
            pass
    if c and agora - c[0] < 300:
        return c[1]
    if agora < _CT['pausa']:
        if c and agora - c[0] < 6 * 3600:
            return c[1]
        raise RuntimeError('HTTP Error 429: a Deriv pediu para esperar alguns segundos')
    try:
        d = _contas_deriv(tok)
    except PermissionError:
        _CT['m'].pop(h, None)
        raise
    except Exception as e:
        if '429' in str(e):
            _CT['pausa'] = agora + 45
        if c and agora - c[0] < 6 * 3600:
            return c[1]
        raise
    if len(_CT['m']) > 5000:
        _CT['m'].clear()
    _CT['m'][h] = (agora, d)
    if kv and d:
        try:
            kv.jset('ct:' + h, {'t': agora, 'd': d}, ex=6 * 3600)
        except Exception:
            pass
    return d


class Conexao(object):
    """WebSocket com OTP da conta (demo ou real), sempre aberto para comprar rápido"""

    def __init__(self, tok, conta):
        self.tok, self.conta, self.ws, self.n, self.ult, self.symkey = tok, conta, None, 1, 0, 'underlying_symbol'

    def abre(self):
        import websocket
        self.fecha()
        rq = urllib.request.Request(API + '/accounts/%s/otp' % self.conta, data=b'', method='POST',
                                    headers={'Authorization': 'Bearer ' + self.tok, 'Deriv-App-ID': APP_ID, 'User-Agent': 'AlphaDolar-Nuvem'})
        try:
            with urllib.request.urlopen(rq, timeout=12) as r:
                url = (json.loads(r.read().decode() or '{}').get('data') or {}).get('url')
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise PermissionError('TOKEN')
            raise
        if not url:
            raise RuntimeError('OTP sem url')
        self.ws = websocket.create_connection(url, timeout=15)
        self.ult = time.time()

    def fecha(self):
        try:
            if self.ws:
                self.ws.close()
        except Exception:
            pass
        self.ws = None

    # NUVEM-CONEXAO-V2: conexao parada nao atrasa a compra (ping rapido antes de usar; esperas curtas)
    # e compra NUNCA e repetida as cegas: se a resposta se perder, procura o contrato na Deriv antes.
    def _troca(self, obj, to):
        rid = self.n
        self.n += 1
        o = dict(obj)
        o['req_id'] = rid
        self.ws.settimeout(min(to, 1.5))
        self.ws.send(json.dumps(o))
        fim = time.time() + to
        while time.time() < fim:
            try:
                m = json.loads(self.ws.recv())
            except Exception as e:
                if 'timed out' in str(e).lower() and time.time() < fim:
                    continue
                raise
            if m.get('req_id') == rid:
                self.ult = time.time()
                return m
        raise RuntimeError('tempo esgotado')

    def _acha_compra(self, obj, t0):
        prc = float(obj.get('price') or 0)
        for pedido, chave in (({'profit_table': 1, 'description': 1, 'date_from': int(t0) - 5, 'limit': 10, 'sort': 'DESC'}, 'transactions'),
                              ({'portfolio': 1}, 'contracts')):
            try:
                if self.ws is None:
                    self.abre()
                m = self._troca(pedido, 6)
                L = (m.get(pedido.get('profit_table') and 'profit_table' or 'portfolio') or {}).get(chave) or []
                for x in L:
                    if float(x.get('purchase_time') or 0) >= t0 - 3 and abs(float(x.get('buy_price') or 0) - prc) < 0.011:
                        return {'buy': {'contract_id': x.get('contract_id'), 'buy_price': x.get('buy_price'), 'payout': x.get('payout')}, 'achado': True}
            except PermissionError:
                raise
            except Exception:
                self.fecha()
        return None

    def req(self, obj, to=10):
        compra = 'buy' in obj
        if 'ping' in obj:
            to = min(to, 3)
        if 'proposal_open_contract' in obj:
            to = min(to, 5)
        if compra:
            to = min(to, 6)
        if self.ws is not None and 'ping' not in obj and time.time() - self.ult > 12:
            try:
                self._troca({'ping': 1}, 1.5)
            except PermissionError:
                raise
            except Exception:
                self.fecha()
        t0 = time.time()
        for tent in range(2):
            enviou = False
            try:
                if self.ws is None:
                    self.abre()
                enviou = True
                return self._troca(obj, to)
            except PermissionError:
                raise
            except Exception:
                self.fecha()
                if compra and enviou:
                    achou = self._acha_compra(obj, t0)
                    if achou:
                        return achou
                    if tent:
                        raise
                    continue   # a Deriv confirmou que nao comprou: pode tentar de novo
                if tent:
                    raise
        raise RuntimeError('sem resposta')


class Pessoa(object):
    """uma conta ligada na nuvem: fila de compras + conferência dos contratos"""

    def __init__(self, nv, conta):
        self.nv, self.conta, self.q = nv, conta, queue.Queue()
        self.c = None
        self.vivo = True
        self.th = threading.Thread(target=self.laco, daemon=True)
        self.th.start()

    def cfg(self):
        return self.nv.cfg(self.conta)

    def salva(self, u):
        self.nv.salva(self.conta, u)

    def para(self, u, motivo):
        self.nv.para(self.conta, motivo)

    def laco(self):
        while self.vivo:
            try:
                job = self.q.get(timeout=0.5)
            except queue.Empty:
                job = None
            try:
                u = self.cfg()
                if not u:
                    continue
                u['ligado'] = self.nv.ligado(self.conta)
                if self.c is None or self.c.tok != u.get('tok'):
                    if self.c:
                        self.c.fecha()
                    self.c = Conexao(u.get('tok', ''), self.conta)
                if job:
                    self.compra(u, job)
                else:
                    self.confere(u)
                    if u.get('ligado') and time.time() - self.c.ult > 20:
                        self.c.req({'ping': 1}, 8)
            except PermissionError:
                if self.nv.ligado(self.conta):
                    self.nv.para(self.conta, 'SUA SESSÃO NA DERIV EXPIROU: abra o Alpha Dígitos e ligue a nuvem de novo')
            except Exception as e:
                log('pessoa', self.conta[-3:], e)
                time.sleep(1)

    def compra(self, u, job):
        if not self.nv.ligado(self.conta) or PARA['pausa']:
            return
        if time.time() - job['t'] > (0.8 if str(job['sym']).startswith('1HZ') else 1.6):
            self.nv.op_log(self.conta, {'t': int(time.time()), 'aviso': 'entrada %s perdida: o servidor atrasou' % ('SG' if not job['g'] else 'G%d' % job['g'])})
            return
        par = {'contract_type': 'DIGITEVEN' if job['lado'] == 'PAR' else 'DIGITODD', 'amount': job['stake'], 'basis': 'stake',
               'currency': u.get('moeda') or 'USD', 'duration': 1, 'duration_unit': 't'}
        par[self.c.symkey] = job['sym']
        r = self.c.req({'buy': 1, 'price': job['stake'], 'parameters': par}, 8)
        msg = ((r.get('error') or {}).get('message') or '')
        if r.get('error') and ('symbol' in msg.lower() or 'Properties not allowed' in msg):
            par.pop(self.c.symkey, None)
            self.c.symkey = 'symbol' if self.c.symkey == 'underlying_symbol' else 'underlying_symbol'
            par[self.c.symkey] = job['sym']
            r = self.c.req({'buy': 1, 'price': job['stake'], 'parameters': par}, 8)
        if r.get('error') and 'maximum payout' in msg.lower():     # NUVEM-LIMITE-DERIV-V1
            self.nv.para(self.conta, 'PARADO: a Deriv recusou a entrada de $%.2f porque passa do pagamento máximo dela (US$ 10.000 por operação). Diminua a entrada ou os gales.' % float(job['stake']))
            return
        if r.get('error'):
            self.nv.op_log(self.conta, {'t': int(time.time()), 'aviso': 'Deriv recusou a entrada: ' + msg[:120]})
            with self.nv.trava(self.conta):
                u = self.cfg()
                u['erros'] = u.get('erros', 0) + 1
                self.salva(u)
            if u['erros'] >= 3:
                self.nv.para(self.conta, 'PARADO APÓS 3 ERROS SEGUIDOS NA DERIV (%s)' % msg[:80])
            return
        b = r.get('buy') or {}
        with self.nv.trava(self.conta):
            u = self.cfg()
            u['erros'] = 0
            try:
                pm = float(b.get('payout')) / float(b.get('buy_price')) - 1
                if 0.5 < pm < 1.2:
                    u['pm'] = pm
            except Exception:
                pass
            u.setdefault('abertos', []).append({'cid': b.get('contract_id'), 'stake': job['stake'], 'g': job['g'], 'n': job.get('n', job['g']), 'k': job['k'], 'sym': job['sym'],
                                                'lado': job['lado'], 't': int(time.time())})
            self.salva(u)

    def confere(self, u):
        ab = u.get('abertos') or []
        if not ab:
            return
        fechados = []
        for p in list(ab):
            if time.time() - p['t'] < CONFERE_ESPERA:
                continue
            r = self.c.req({'proposal_open_contract': 1, 'contract_id': p['cid']}, 8)
            q = r.get('proposal_open_contract') or {}
            if r.get('error'):
                if time.time() - p['t'] > 600:
                    fechados.append((p, None, None, None, None))
                continue
            if q.get('is_sold') or q.get('status') in ('won', 'lost', 'sold'):
                dg = digito_saida(q, p['sym'])
                rs = RES_SALA.get((p.get('k'), p.get('g')))
                ex = None
                try:
                    ex = int(q.get('exit_tick_time')) if q.get('exit_tick_time') else None
                except Exception:
                    ex = None
                # V1.8: sell_spot_time/current_spot_time são o último preço quando conferimos (1 tick depois): não servem
                if rs:
                    ex = ex or rs[0]
                    if dg is None:
                        dg = rs[1]
                fechados.append((p, r2(float(q.get('profit') or 0)), dg, ex, sorted(q.keys())[:60] if dg is None else None))
        if not fechados:
            return
        with self.nv.trava(self.conta):
            u2 = self.cfg()
            ids = {f[0]['cid'] for f in fechados}
            u2['abertos'] = [p for p in (u2.get('abertos') or []) if p['cid'] not in ids]
            s = u2.setdefault('sessao', {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0})
            for p, pl, dg, ex, chv in fechados:
                if pl is None or not self.nv.kv.setnx('nuvem_dig:contou:%s' % p['cid'], '1', 86400 * 3):
                    continue
                s['pl'] = r2(s['pl'] + pl)
                s['n'] += 1
                s['w' if pl > 0 else 'l'] += 1
                if float(u2.get('D') or 0) > 0:   # V1.12: trava em degraus
                    s['pico'] = max(float(s.get('pico') or 0), s['pl'])
                    _pz = piso_deg(u2)
                    if _pz > float(s.get('piso') or 0) + 1e-9:
                        s['piso'] = _pz
                        self.nv.op_log(self.conta, {'t': int(time.time()), 'aviso': '🪜 Degrau: o lucro chegou a %s · o robô guarda %s (não faz entrada que possa descer abaixo disso)' % (_m(s['pico']), _m(_pz))})
                tv, tp0 = int(u2.get('trava') or 0), float(u2.get('tp') or 0)   # NUVEM-DIGITOS-GR-TRAVA-V1: trava de lucro
                if tv and tp0 > 0 and not u2.get('travaOn') and s['pl'] >= max(tp0 * tv / 100.0, float(u2.get('base') or 0.35)) - 1e-9:
                    u2['travaOn'] = True
                    self.nv.op_log(self.conta, {'t': int(time.time()), 'aviso': '🔒 Trava de lucro ligada: passou de %d%% da meta (+$%.2f). Se vier um LOSS, o robô para e segura o lucro.' % (tv, s['pl'])})
                elif pl <= 0 and u2.get('travaOn'):
                    u2['travaBateu'] = True
                reg = {'t': int(time.time()), 'sym': p['sym'], 'lado': p['lado'], 'g': p['g'], 'stake': p['stake'], 'pl': pl, 'dig': dg, 'ex': ex, 'cid': p.get('cid')}
                if chv:
                    reg['chaves'] = chv      # V1.4: para descobrir o campo do dígito se a Deriv mudar de novo
                self.nv.op_log(self.conta, reg)
                self.nv.robo_x_sala(self.conta, u2.get('tipo'), p, pl, dg, ex)
                try:
                    nuvem_operacao(self.conta, u2.get('tipo'), p, pl)   # NUVEM-OPERACOES-V1
                except Exception as _e_nop:
                    log('NUVEM-OPERACOES', _e_nop)
            cc = u2.get('ciclo') or {}                                      # NUVEM-GALES-V1
            fimc = None
            for p, pl, dg, ex, chv in fechados:
                if pl is not None and p.get('k') == cc.get('k') and p.get('g') == cc.get('g'):
                    cc['perdeu'] = pl <= 0
                    cc['t'] = time.time()
                    cc['pulou'] = 0
                    gm, CC = int(u2.get('gales', 3)), max(1, int(u2.get('C') or 1))   # NUVEM-DIGITOS-CICLOS-V1
                    nn = int(cc.get('n', cc.get('g', 0)) or 0)
                    grr = _gr(u2, gm)
                    if pl <= 0 and CC > 1 and _fim_ciclo(nn, gm, grr):
                        cic = _num_rec(nn, gm, grr) + 1
                        perda = r2(float(cc.get('perda', 0)) + float(cc.get('ult', 0)))
                        if cic < CC:
                            fimc = '🔁 Ciclo %d de %d perdido (−$%.2f): a recuperação continua no ciclo %d' % (cic, CC, perda, cic + 1)
                        else:
                            fimc = 'PERDEU OS %d CICLOS (−$%.2f)' % (CC, perda)
                            if u2.get('cFim') == 'parar':
                                cc['parar'] = True
            if u2.pop('travaBateu', None):
                u2['ciclo'] = {}
                u2['travaOn'] = False
                self.salva(u2)
                if self.nv.ligado(self.conta):
                    self.nv.para(self.conta, 'TRAVA DE LUCRO: perdeu depois de passar de %d%% da meta · resultado %s$%.2f' % (int(u2.get('trava') or 0), '+' if s.get('pl', 0) >= 0 else '−', abs(float(s.get('pl', 0)))))
                return
            u2['ciclo'] = cc
            self.salva(u2)
            if fimc:
                self.nv.op_log(self.conta, {'t': int(time.time()), 'aviso': fimc + ('' if fimc.startswith('🔁') else ' · ' + ('o robô parou, como você escolheu' if cc.get('parar') else 'volta para a entrada inicial'))})
                if cc.get('parar') and self.nv.ligado(self.conta):
                    self.nv.para(self.conta, 'PAROU: perdeu os %d ciclos de gale, como você escolheu · resultado %s$%.2f' % (max(1, int(u2.get('C') or 1)), '+' if s.get('pl', 0) >= 0 else '−', abs(float(s.get('pl', 0)))))
        if self.nv.ligado(self.conta) and u2.get('tp') and s.get('pl', 0) >= u2['tp'] and not u2['abertos']:
            self.nv.para(self.conta, 'META ATINGIDA (+$%.2f)' % s['pl'])
        mx = int(u2.get('max_ent') or 0)                      # NUVEM-MAX-ENT-V1
        if mx > 0 and self.nv.ligado(self.conta) and int(s.get('ciclos', 0)) >= mx and not u2['abertos']:
            c = u2.get('ciclo') or {}
            for p, pl, dg, ex, chv in fechados:
                if pl is not None and p.get('k') == c.get('k') and p.get('g') == c.get('g') and (pl > 0 or int(p.get('n', p.get('g')) or 0) >= int(u2.get('gales', 3))):
                    v = float(s.get('pl', 0))
                    self.nv.para(self.conta, 'FEZ OS %d SINAIS QUE VOCÊ PEDIU · desligou sozinho (%s$%.2f)' % (mx, '+' if v >= 0 else '−', abs(v)))
                    break


class Nuvem(object):
    def __init__(self):
        self.kv = KV()
        self.pessoas = {}
        self.ult_sinal = None
        self.res_pend = {}
        self.sala_kv = None
        self.rxs = {'ok': 0, 'erro': ''}
        self.ult_tick = 0
        self.lock = threading.Lock()
        self.locks = {}
        threading.Thread(target=self.vigia, daemon=True).start()

    def lista(self):
        return self.kv.jget(K_LISTA, []) or []

    def trava(self, conta):
        with self.lock:
            return self.locks.setdefault(conta, threading.RLock())

    def cfg(self, conta):
        return self.kv.jget('nuvem_dig:u:' + conta) or {}

    def salva(self, conta, u):
        u = {k: v for k, v in u.items() if k != 'ligado'}
        self.kv.jset('nuvem_dig:u:' + conta, u)

    def ligado(self, conta):
        return self.kv.get('nuvem_dig:on:' + conta) == '1'

    def liga(self, conta, on):
        self.kv.set('nuvem_dig:on:' + conta, '1' if on else '0')

    def para(self, conta, motivo):
        self.liga(conta, False)
        with self.trava(conta):
            u = self.cfg(conta)
            u['parado'] = motivo
            u['t_parou'] = int(time.time())
            self.salva(conta, u)
        self.op_log(conta, {'t': int(time.time()), 'aviso': motivo})
        log('%s…%s parado: %s' % (conta[:3], conta[-3:], motivo))

    def robo_x_sala(self, conta, tipo, p, pl, dg, ex):
        """V1.7: manda a entrada da nuvem pela MESMA rota que o robô do aparelho usa (/api/sala-digitos/robo).
        O processo que recebe os ticks não enxerga o mesmo armazenamento que o admin lê; pela rota, cai no lugar certo."""
        corpo = json.dumps({'pessoa': (conta + '-nuvem')[:40], 'sym': p['sym'], 'lado': 'PAR' if p['lado'] == 'PAR' else 'IMPAR', 'g': int(p['g']),
                            'stake': r2(float(p['stake'])), 'won': (pl or 0) > 0, 'profit': pl, 'exit_ep': int(ex or 0),
                            'exit_d': dg if isinstance(dg, int) else None, 'local_ep': 0, 'buy_ep': int(p.get('t') or 0),
                            'real': tipo == 'real'}).encode()

        def manda():
            alvos = ['http://127.0.0.1:%s' % os.environ.get('PORT', '10000')]
            pub = os.environ.get('RENDER_EXTERNAL_URL', '').strip().rstrip('/')
            alvos.append(pub or 'https://alpha-dolar-backend.onrender.com')
            erro = ''
            for base in alvos:
                try:
                    rq = urllib.request.Request(base + '/api/sala-digitos/robo', data=corpo, headers={'Content-Type': 'application/json'}, method='POST')
                    with urllib.request.urlopen(rq, timeout=10) as r:
                        j = json.loads(r.read().decode() or '{}')
                    if j.get('ok'):
                        self.rxs = {'ok': self.rxs.get('ok', 0) + 1, 'erro': '', 'via': base.split('//')[-1][:40], 't': int(time.time()), 'pid': os.getpid()}
                        break
                    erro = str(j.get('erro') or j)[:150]
                except Exception as e:
                    erro = '%s: %s' % (base.split('//')[-1][:30], str(e)[:120])
            else:
                self.rxs = {'ok': self.rxs.get('ok', 0), 'erro': erro, 't': int(time.time()), 'pid': os.getpid()}
                log('robo_x_sala', erro)
            try:
                self.kv.set('nuvem_dig:rxs', json.dumps(self.rxs), ex=86400 * 3)
            except Exception:
                pass
        threading.Thread(target=manda, daemon=True).start()

    def ciclos_sala(self, dias=1):
        """NUVEM-GALES-V1: ciclos da Sala (mais novo primeiro) dos últimos dias"""
        hoje = datetime.now(BRT).date()
        L = []
        for i in range(dias):
            d = (hoje - timedelta(days=i)).strftime('%Y-%m-%d')
            try:
                L += (json.loads(self.kv.get('sala_dig:dia:' + d) or 'null') or {}).get('ciclos') or []
            except Exception:
                pass
        return L

    def pausa_ok(self, u, ciclo):   # NUVEM-DIGITOS-CICLOS-V1: pode começar o ciclo novo?
        cp, tl = str(u.get('cp') or 'n0'), float(ciclo.get('t') or 0)
        if cp.startswith('s'):   # NUVEM-DIGITOS-PULO-V2: pular N sinais INTEIROS da sala que COMEÇARAM depois da entrada perdida
            # (o resto do sinal em que o robô perdeu — G2/G3 que ele não faz — nunca conta como pulo)
            need, te = int(cp[1:] or 0), float(ciclo.get('te') or ciclo.get('t') or 0)
            feitos = [x for x in self.ciclos_sala(1)[:60] if x.get('res') in ('win', 'loss') and float(x.get('conf') or x.get('t') or 0) > te + 2]
            ciclo['pulou'] = len(feitos)
            return len(feitos) >= need, 'pulando sinais inteiros da sala (%d de %d)' % (min(len(feitos), need), need)
        mlp = __import__('re').match(r'^l([1-5])p([1-6])$', cp)   # RECUPERA-LOSS-PULO-V1: N LOSS da sala e depois pular X sinais inteiros
        if mlp:
            need, pk, te = int(mlp.group(1)), int(mlp.group(2)), float(ciclo.get('te') or ciclo.get('t') or 0)
            tt = lambda x: float(x.get('conf') or x.get('t') or 0)
            L = sorted([x for x in self.ciclos_sala(2)[:400] if x.get('res') in ('win', 'loss') and tt(x) > te + 2], key=tt)
            perdas = [x for x in L if x.get('res') == 'loss']
            if len(perdas) < need:
                return False, 'esperando a sala dar %d LOSS (%d de %d) e depois pular %d sinal(is)' % (need, len(perdas), need, pk)
            tn = tt(perdas[need - 1])
            feitos = [x for x in L if tt(x) > tn + 2]
            ciclo['pulou'] = len(feitos)
            return len(feitos) >= pk, 'a sala já deu %d LOSS: pulando sinais (%d de %d)' % (need, min(len(feitos), pk), pk)
        if cp in ('l1', 'l2', 'l3', 'l4', 'l5'):   # NUVEM-DIGITOS-LOSS5-V1: ate 5 LOSS da sala   # NUVEM-DIGITOS-LOSSN-V1: esperar a sala dar N LOSS (sinais inteiros que começaram depois da entrada perdida)
            need, te = int(cp[1:]), float(ciclo.get('te') or ciclo.get('t') or 0)
            n = len([x for x in self.ciclos_sala(2)[:400] if x.get('res') == 'loss' and float(x.get('conf') or x.get('t') or 0) > te + 2])
            return n >= need, 'esperando a sala dar %d LOSS (%d de %d)' % (need, min(n, need), need)
        if cp.startswith('m'):   # pausa em minutos
            falta = tl + int(cp[1:] or 0) * 60 - time.time()
            return falta <= 0, 'pausa: falta %d s' % max(0, int(falta))
        return True, ''

    def seq_loss(self):
        c = getattr(self, '_seq_c', None)
        if c and time.time() - c[0] < 8:
            return c[1]
        n = 0
        for x in self.ciclos_sala(2):
            if x.get('res') == 'loss':
                n += 1
            else:
                break
        self._seq_c = (time.time(), n)
        return n

    def placar_sala(self):
        c = getattr(self, '_plc', None)
        if c and time.time() - c[0] < 15:
            return c[1]
        H = self.ciclos_sala(1)
        L2 = self.ciclos_sala(2)
        w = len([x for x in H if x.get('res') == 'win'])
        gx = [len([x for x in H if x.get('res') == 'win' and int(x.get('passo') or 0) == i]) for i in range(4)]   # NUVEM-PLACAR-GALE-V1
        l = len([x for x in H if x.get('res') == 'loss'])
        ult = next((x for x in L2 if x.get('res') == 'loss'), None)
        depois = 0
        for x in L2:
            if x.get('res') == 'loss':
                break
            depois += 1
        seq = 0
        for x in L2:
            if x.get('res') == 'loss':
                seq += 1
            else:
                break
        mx, cur = 0, 0
        for x in reversed(H):
            cur = cur + 1 if x.get('res') == 'loss' else 0
            mx = max(mx, cur)
        est = getattr(self, '_est', None)
        if not est or time.time() - est[0] > 600:      # depois de N LOSS seguidos, o próximo sinal ganhou quantas vezes? (30 dias)
            seqs = list(reversed(self.ciclos_sala(30)))
            r = {}
            for N in (0, 1, 2, 3):
                tot = ok = 0
                for i in range(N, len(seqs)):
                    if all(seqs[j].get('res') == 'loss' for j in range(i - N, i)) and (N == 0 or i - N >= 0):
                        tot += 1
                        ok += 1 if seqs[i].get('res') == 'win' else 0
                r[str(N)] = {'n': tot, 'win': ok, 'pct': round(ok * 100.0 / tot, 1) if tot else None}
            est = (time.time(), r)
            self._est = est
        out = {'win': w, 'loss': l, 'gale': gx, 'pct': round(w * 100.0 / (w + l), 1) if (w + l) else None, 'seq_loss': seq, 'maior_seq_loss_hoje': mx,
               'ultimo_loss': {'t': ult.get('t'), 'sym': ult.get('sym'), 'passo': ult.get('passo')} if ult else None, 'win_depois': depois if ult else None,
               'ult': [{'t': x.get('t'), 'res': x.get('res'), 'passo': x.get('passo'), 'sym': x.get('sym')} for x in L2[:12]], 'depois_de_loss': est[1], 't': int(time.time())}
        self._plc = (time.time(), out)
        return out

    def op_log(self, conta, reg):
        k = 'nuvem_dig:ops:' + conta
        L = self.kv.jget(k, []) or []
        L.insert(0, reg)
        self.kv.jset(k, L[:300], ex=86400 * 30)

    def vigia(self):
        """só no servidor que recebe os ticks da sala: mantém um trabalhador por conta ligada"""
        while True:
            try:
                if time.time() - self.ult_tick < 30:
                    self.kv.set(K_MOTOR, str(int(time.time())), ex=60)
                    for conta in self.lista():
                        u = self.cfg(conta)
                        if (self.ligado(conta) or u.get('abertos')) and conta not in self.pessoas:
                            self.pessoas[conta] = Pessoa(self, conta)
            except Exception as e:
                log('vigia', e)
            time.sleep(5)

    # chamado depois de cada tick que a sala processou
    def no_tick(self, sala, sym, ep):
        agora = time.time()
        if agora - self.ult_tick > 5:
            self.kv.set(K_MOTOR, str(int(agora)), ex=60)   # V1.1: marca daqui (a thread vigia pode estar em outro processo)
        self.ult_tick = agora
        sk = getattr(sala, 'kv', None)
        if sk is not None:
            self.sala_kv = sk
        pend = self.res_pend.pop(sym, None)
        if pend is not None:
            RES_SALA[pend] = (int(ep), (DIG_VISTO.get(sym) or {}).get(int(ep)))
            if len(RES_SALA) > 300:
                for kk in list(RES_SALA)[:100]:
                    RES_SALA.pop(kk, None)
        st = sala.st
        if st.get('fase') != 'entrada' or st.get('falta') != 1 or st.get('sym') != sym:
            return
        chave = (st.get('k'), st.get('passo', 0))
        if chave == self.ult_sinal:
            return
        self.ult_sinal = chave
        g, lado, k = int(st.get('passo', 0)), st.get('lado'), st.get('k')
        self.res_pend[sym] = (k, g)
        try:   # NUVEM-DIGITOS-SYNC-V1: tick lido atrasado = a entrada cairia num tick diferente do da sala (gale fora de hora, entrada dupla)
            atr = round(agora - int(ep), 2)
            ATRASO['v'].append(atr)
            ATRASO.setdefault('ult', []).insert(0, [int(agora), sym, g, atr]); del ATRASO['ult'][60:]   # NUVEM-DIGITOS-SYNC-V2: so mede, NAO pula mais
            if False and atr > (0.75 if str(sym).startswith('1HZ') else 1.4):
                ATRASO['pulos'] += 1
                ATRASO['ult_pulo'] = int(agora)
                log('SYNC: %s G%d pulado, tick lido %.2f s atrasado' % (sym, g, atr))
                for conta in self.lista():
                    try:
                        if not self.ligado(conta):
                            continue
                        if g and (self.cfg(conta).get('ciclo') or {}).get('k') != k:
                            continue
                        self.op_log(conta, {'t': int(agora), 'aviso': '⏱ %s pulado: o servidor leu o tick %.1f s atrasado e a entrada cairia num tick diferente do da sala%s' % ('SG' if not g else 'G%d' % g, atr, ' · a recuperação continua no próximo sinal' if g else '')})
                    except Exception:
                        pass
                return
        except Exception as _e_sync:
            log('SYNC', _e_sync)
        for conta in self.lista():
            try:
                self.entra(conta, sym, lado, g, k)
            except Exception as e:
                log('entra', conta[-3:], e)

    def entra(self, conta, sym, lado, g, k):
        if not self.ligado(conta):
            return
        with self.trava(conta):
            self._entra(conta, sym, lado, g, k)

    def _entra(self, conta, sym, lado, g, k):
        u = self.cfg(conta)
        ciclo = u.get('ciclo') or {}
        gmax = int(u.get('gales', 3))                                     # NUVEM-GALES-V1
        CC = max(1, int(u.get('C') or 1))                                  # NUVEM-DIGITOS-CICLOS-V1
        gr = _gr(u, gmax)                                                   # NUVEM-DIGITOS-GR-TRAVA-V1
        NT = gmax + (CC - 1) * (gr + 1)                                    # última entrada do último ciclo
        cont = False
        if g == 0:
            n0 = int(ciclo.get('n', ciclo.get('g', 0)) or 0)
            cont = bool(ciclo.get('perdeu')) and n0 < NT and time.time() - float(ciclo.get('t') or 0) < (24 if str(u.get('cp') or '').startswith('l') else 3) * 3600   # LOSS5: esperar LOSS da sala pode levar horas
            if cont and CC > 1 and _ini_rec(n0 + 1, gmax, gr):   # ciclo novo: respeita a pausa escolhida
                ok, porque = self.pausa_ok(u, ciclo)
                hr = datetime.now(BRT).strftime('%H:%M:%S')   # NUVEM-DIGITOS-PULO-LOG-V1: deixa escrito no registro o que pulou e onde a recuperação entrou
                if not ok:
                    if str(u.get('cp') or '').startswith('s'):
                        self.op_log(conta, {'t': int(time.time()), 'aviso': '⏭ Pulou o sinal inteiro de %s das %s · pulo %d de %d antes de recuperar' % ({'R_10': 'Vol 10', 'R_25': 'Vol 25', 'R_50': 'Vol 50', 'R_75': 'Vol 75', 'R_100': 'Vol 100'}.get(sym, sym), hr, min(int(ciclo.get('pulou') or 0) + 1, int(str(u.get('cp'))[1:] or 1)), int(str(u.get('cp'))[1:] or 1))})
                    u['ciclo'] = ciclo
                    u['fase_ciclo'] = 'ciclo %d de %d · %s' % (_num_rec(n0 + 1, gmax, gr) + 1, CC, porque)
                    self.salva(conta, u)
                    return
            if cont:   # perdeu o último sinal e ainda tem gale: recupera no próximo sinal da sala
                n, perda = n0 + 1, r2(float(ciclo.get('perda', 0)) + float(ciclo.get('ult', 0)))
                if CC > 1 and _ini_rec(n, gmax, gr):
                    self.op_log(conta, {'t': int(time.time()), 'aviso': '🔁 Recuperação %d de %d: entra no sinal de %s das %s (recupera $%.2f)' % (_num_rec(n, gmax, gr), CC - 1, {'R_10': 'Vol 10', 'R_25': 'Vol 25', 'R_50': 'Vol 50', 'R_75': 'Vol 75', 'R_100': 'Vol 100'}.get(sym, sym), datetime.now(BRT).strftime('%H:%M:%S'), perda)})
            else:
                n, perda = 0, 0.0
                esp = int(u.get('espera') or 0)
                if esp > 0 and self.seq_loss() < esp:
                    return                 # espera a sala dar N LOSS seguidos antes de começar
            ciclo = {'k': k, 'perda': perda, 'g': 0, 'n': n}
            u['fase_ciclo'] = ''
        elif ciclo.get('k') != k or ciclo.get('g') != g - 1:
            return                         # ligou no meio do ciclo: não entra direto num gale
        else:
            n = int(ciclo.get('n', ciclo.get('g', 0)) or 0) + 1
            perda = r2(float(ciclo.get('perda', 0)) + float(ciclo.get('ult', 0)))
            if CC > 1 and _ini_rec(n, gmax, gr):
                return                     # NUVEM-DIGITOS-CICLOS-V1: o ciclo acabou no meio do sinal: o próximo ciclo espera um sinal novo
        if n > NT:
            return
        base = float(u.get('base', 0.35))
        pct = float(u.get('base_pct') or 0)                     # NUVEM-PORCENTO-V1: entrada = % da banca
        if pct > 0:
            if g == 0 and not cont:   # sinal novo: recalcula com a banca de agora (saldo do começo + resultado da sessão)
                s0 = u.get('sessao') or {}
                banca = float(u.get('saldo_ini') or 0) + float(s0.get('pl', 0)) - sum(float(p['stake']) for p in (u.get('abertos') or []))
                base = max(0.35, math.floor(banca * pct + 1e-6) / 100.0)
                if float(u.get('base_max') or 0) > 0:
                    base = min(base, float(u['base_max']))
                ciclo['base'] = base
                u['base_atual'] = base
            else:
                base = float(ciclo.get('base') or u.get('base_atual') or base)
        stake = stake_gale(u.get('modo', 'rec'), base, float(u.get('fator', 2.1)), n, perda, float(u.get('pm', 0.95)))
        if stake * (1 + max(0.75, min(0.95, float(u.get('pm', 0.82))))) > 9990:   # NUVEM-LIMITE-DERIV-V1: a Deriv paga no máximo US$ 10.000 por operação
            self.para(conta, 'PARADO: a entrada de $%.2f%s passaria do limite da Deriv (ela paga no máximo US$ 10.000 por operação, então cada entrada vai até ~US$ 5.490). Diminua a entrada ou os gales.' % (stake, ' (G%d)' % n if n else ''))
            return
        s = u.get('sessao') or {'pl': 0.0}
        aberto = sum(float(p['stake']) for p in (u.get('abertos') or []))
        P = float(s.get('pl', 0)) - aberto
        sl, tp = float(u.get('sl') or 0), float(u.get('tp') or 0)
        if tp > 0 and P >= tp:
            self.para(conta, 'META ATINGIDA (+$%.2f)' % P)
            return
        if sl > 0 and (-P + stake) > sl + 1e-9:
            self.para(conta, 'PARADO: a próxima entrada ($%.2f) passaria do seu limite de perda ($%.2f)' % (stake, sl))
            return
        _pz = piso_deg(u)
        _ult = not int(u.get('dgm') or 0) or _fim_ciclo(n, gmax, gr)   # DEGRAU-ULTIMO-V1: com dgm so confere antes do ultimo gale do ciclo (no sinal novo para se o lucro ja voltou ao guardado)
        if _pz > 0 and ((P - stake < _pz - 1e-9) if _ult else (P - stake < -1e-9 or (n == 0 and P <= _pz + 1e-9))):   # DEGRAU-SALDO-V1: no meio do ciclo so faz o gale se o lucro cobrir · V1.12: a entrada poderia levar a sessão para baixo do piso
            self.para(conta, '🪜 TRAVA EM DEGRAUS: guardou %s · a próxima entrada ($%.2f) poderia descer abaixo de %s' % (_m(P), stake, _m(_pz)))
            return
        mx = int(u.get('max_ent') or 0)                        # NUVEM-MAX-ENT-V1
        if g == 0 and not cont and mx > 0 and int(s.get('ciclos', 0)) >= mx:
            self.para(conta, 'FEZ OS %d SINAIS QUE VOCÊ PEDIU · desligou sozinho (%s$%.2f)' % (mx, '+' if P >= 0 else '−', abs(P)))
            return
        if g == 0 and not cont and mx > 0:
            s['ciclos'] = int(s.get('ciclos', 0)) + 1
            u['sessao'] = s
        ciclo.update({'k': k, 'g': g, 'n': n, 'ult': stake, 'perda': perda, 'perdeu': False, 't': time.time(), 'te': time.time()})   # NUVEM-DIGITOS-PULO-V2: 'te' = hora da entrada
        u['ciclo'] = ciclo
        self.salva(conta, u)
        p = self.pessoas.get(conta)
        if p is None:
            p = self.pessoas[conta] = Pessoa(self, conta)
        p.q.put({'sym': sym, 'lado': lado, 'g': g, 'n': n, 'k': k, 'stake': stake, 't': time.time()})


# ═══ NUVEM-OPERACOES-V1: cada contrato da nuvem (Sinais VIP / Alpha Dígitos) entra na tabela operacoes ═══
# (é dela que o admin tira o Extrato, o lucro por pessoa e o "Ao vivo"; antes a nuvem só gravava no Redis)
_NOP = {'cli': {}, 'pct': {}, 'tpct': 0}


def _nop_supa(path, method='GET', body=None, extra=None):
    url = os.environ.get('SUPABASE_URL', 'https://urlthgicnomfbyklesou.supabase.co').rstrip('/')
    k = os.environ.get('SUPABASE_KEY') or os.environ.get('SUPABASE_SERVICE_KEY') or ''
    if not k:
        raise RuntimeError('sem SUPABASE_KEY')
    h = {'apikey': k, 'Authorization': 'Bearer ' + k, 'Content-Type': 'application/json'}
    if extra:
        h.update(extra)
    rq = urllib.request.Request(url + '/rest/v1/' + path, data=json.dumps(body).encode() if body is not None else None, headers=h, method=method)
    with urllib.request.urlopen(rq, timeout=15) as r:
        t = r.read().decode('utf-8')
        return json.loads(t) if t else None


def _nop_cliente(conta):
    c = _NOP['cli'].get(conta)
    if c and time.time() - c[0] < 900:
        return c[1]
    row = {}
    try:
        rows = _nop_supa('clientes?select=id,bot_name,deriv_id&deriv_id=eq.' + urllib.request.quote(conta) + '&limit=1') or []
        row = rows[0] if rows else {}
    except Exception as e:
        log('NUVEM-OPERACOES cliente', str(e)[:120])
    _NOP['cli'][conta] = (time.time(), row)
    return row


def _nop_pct(bot):
    if time.time() - _NOP['tpct'] > 600:
        try:
            _NOP['pct'] = {b.get('nome'): float(b.get('markup_pct') or 0) for b in (_nop_supa('bots?select=nome,markup_pct') or [])}
            _NOP['tpct'] = time.time()
        except Exception:
            pass
    return _NOP['pct'].get(bot, 0.0)


def _nop_linha(conta, tipo, cid, sym, lado, g, stake, pl, quando=None):
    cli = _nop_cliente(conta)
    bot = cli.get('bot_name') or 'sem bot'
    real = str(tipo) == 'real'
    stake = r2(float(stake or 0))
    pl = r2(float(pl or 0))
    L = {'contract_id': str(cid), 'deriv_id': conta, 'cliente_id': cli.get('id'), 'bot_name': bot, 'ferramenta': 'sinais-vip',
         'conta': 'real' if real else 'demo', 'stake': stake, 'lucro': pl, 'resultado': 'won' if pl > 0 else 'lost',
         'symbol': str(sym or '')[:30], 'tipo': ('%s G%d' % ('PAR' if lado == 'PAR' else 'IMPAR', int(g or 0)))[:30],
         'markup_usd': round(stake * _nop_pct(bot) / 100, 4) if real else 0}
    if quando:
        L['criado_em'] = datetime.fromtimestamp(int(quando), timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
    return L


def _nop_grava(linhas, feed=True):
    if not linhas:
        return 0
    _nop_supa('operacoes?on_conflict=contract_id', 'POST', linhas, {'Prefer': 'resolution=ignore-duplicates,return=minimal'})
    if feed:
        try:
            import sys as _sys
            fr = None
            for mn in ('alpha_bot_api_production', '__main__'):
                fr = getattr(_sys.modules.get(mn), '_feed_registrar', None)
                if fr:
                    break
            for l in linhas:
                if fr and l['conta'] == 'real' and l['lucro'] > 0:
                    fr(l['deriv_id'], '', 'Alpha Sinais VIP', l['symbol'], l['lucro'], l['stake'], 'real', l['contract_id'])
        except Exception as e:
            log('NUVEM-OPERACOES feed', str(e)[:100])
    return len(linhas)


def nuvem_operacao(conta, tipo, p, pl):
    def vai():
        for i in range(3):
            try:
                _nop_grava([_nop_linha(conta, tipo, p.get('cid'), p.get('sym'), p.get('lado'), p.get('g'), p.get('stake'), pl)])
                return
            except Exception as e:
                log('NUVEM-OPERACOES grava', str(e)[:150])
                time.sleep(3 + i * 5)
    threading.Thread(target=vai, daemon=True).start()


def nuvem_operacoes_antigas(nv, dias=7):
    """uma vez só: as operações que já estavam no histórico da nuvem (sem número do contrato) entram no extrato"""
    if not nv.kv.setnx('nuvem_dig:nop_backfill:v1', str(int(time.time())), 86400 * 30):
        return
    tot = 0
    desde = time.time() - dias * 86400
    for conta in nv.lista():
        try:
            tipo = (nv.cfg(conta) or {}).get('tipo')
            L = []
            for reg in nv.kv.jget('nuvem_dig:ops:' + conta, []) or []:
                if 'pl' not in reg or reg.get('cid') or float(reg.get('t') or 0) < desde:
                    continue
                cid = 'nuvem-%s-%s-%s-%s' % (conta, int(reg['t']), reg.get('sym'), reg.get('g'))
                L.append(_nop_linha(conta, tipo, cid, reg.get('sym'), reg.get('lado'), reg.get('g'), reg.get('stake'), reg.get('pl'), reg.get('t')))
            for i in range(0, len(L), 100):
                tot += _nop_grava(L[i:i + 100], feed=False)
        except Exception as e:
            log('NUVEM-OPERACOES antigas', conta[-3:], str(e)[:150])
    log('NUVEM-OPERACOES-V1: %d operações antigas da nuvem foram para o extrato' % tot)


def _nivel_plano(tok):
    """NUVEM-PLANO-V1: pergunta ao proprio servidor (/api/plano) o nivel do plano deste login. None = nao deu para confirmar."""
    corpo = json.dumps({'token': tok}).encode()
    alvos = ['http://127.0.0.1:%s' % os.environ.get('PORT', '10000'), (os.environ.get('RENDER_EXTERNAL_URL', '').strip().rstrip('/') or 'https://alpha-dolar-backend.onrender.com'), 'https://alpha-dolar-backend.onrender.com']   # PROMO-FIX-V1: no servidor das salas nao existe /api/plano
    for base in alvos:
        try:
            rq = urllib.request.Request(base + '/api/plano', data=corpo, headers={'Content-Type': 'application/json'}, method='POST')
            with urllib.request.urlopen(rq, timeout=12) as r:
                j = json.loads(r.read().decode() or '{}')
            if j.get('ok'):
                return int(j.get('nivel') or 0)
        except urllib.error.HTTPError as e:
            if e.code == 503:
                return None
        except Exception:
            pass
    return None


def register_nuvem_digitos(app):
    from flask import request, jsonify
    nv = Nuvem()
    threading.Timer(25, lambda: nuvem_operacoes_antigas(nv)).start()   # NUVEM-OPERACOES-V1
    try:
        import sala_digitos as _sd
        orig = _sd.Sala.on_tick
        if not getattr(orig, '_nuvem', False):
            def on_tick(self, sym, d, ep, _o=orig):
                r = _o(self, sym, d, ep)
                try:
                    try:
                        m = DIG_VISTO.setdefault(sym, {})
                        m[int(ep)] = int(d)
                        if len(m) > 400:
                            for e in sorted(m)[:200]:
                                m.pop(e, None)
                    except Exception:
                        pass
                    nv.no_tick(self, sym, ep)
                except Exception as e:
                    log('no_tick', e)
                return r
            on_tick._nuvem = True
            _sd.Sala.on_tick = on_tick
            log('%s ligada no motor da Sala de Sinais' % VERSAO)
    except Exception as e:
        log('NAO achei a Sala de Sinais:', e)

    atexit.register(lambda: PARA.update(pausa=True))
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

    def num(v, d, lo, hi):
        try:
            v = float(str(v).replace(',', '.'))
            return max(lo, min(hi, v))
        except Exception:
            return d

    def publico(u):
        return {k: v for k, v in u.items() if k not in ('tok',)}

    @app.route('/api/nuvem-digitos/diag', methods=['GET'])
    def _nd_diag():
        # V1.5: sem dados de ninguém, só se a gravação no Robô x Sala está funcionando neste servidor
        dia = datetime.now(BRT).strftime('%Y-%m-%d')
        try:
            L = json.loads(nv.kv.get('sala_dig:robo:' + dia) or '[]')
        except Exception:
            L = []
        try:
            ult = json.loads(nv.kv.get('nuvem_dig:rxs') or 'null')
        except Exception:
            ult = None
        try:
            mt = float(nv.kv.get(K_MOTOR) or 0)
        except Exception:
            mt = 0
        return jsonify({'ok': True, 'versao': VERSAO, 'pid_desta_resposta': os.getpid(), 'redis_nuvem': nv.kv._r is not None,
                        'motor_ha_seg': int(time.time() - mt) if mt else None, 'ultima_gravacao_robo_x_sala': ult,
                        'hoje_na_lista_redis': len(L)})

    @app.route('/api/nuvem-digitos/ligar', methods=['POST'])
    def _nd_ligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        if str(info.get('tipo')) == 'real':                      # NUVEM-PLANO-V1
            nvp = _nivel_plano(str(d.get('token') or ''))
            if nvp is None:
                return jsonify({'ok': False, 'erro': 'nao consegui confirmar o seu plano agora; tente de novo em instantes'}), 503
            if nvp < 1:
                return jsonify({'ok': False, 'erro': 'Conta real exige o plano Sinais (ou superior). Na conta demo continua liberado.'}), 403
        conta = str(d['conta'])
        cf = d.get('cfg') or {}
        u = nv.cfg(conta)
        if u.get('abertos'):
            return jsonify({'ok': False, 'erro': 'ainda tem contrato aberto; espere alguns segundos'}), 400
        u.update({'conta': conta, 'tok': str(d['token']).strip(), 'tipo': info['tipo'], 'moeda': info['moeda'], 'parado': '',
                  't_lig': int(time.time()), 'base': num(cf.get('base'), 0.35, 0.35, 500), 'modo': 'fator' if cf.get('modo') == 'fator' else 'rec',
                  'fator': num(cf.get('fator'), 2.1, 1.0, 5.0), 'gales': int(num(cf.get('gales'), 3, 0, 30)) if 'GALE-LIVRE-V1' else 0, 'espera': int(num(cf.get('espera'), 0, 0, 5)), 'sl': num(cf.get('sl'), 15, 0, 100000),
                  'tp': num(cf.get('tp'), 5, 0, 100000), 'max_ent': int(num(cf.get('max_ent'), 0, 0, 500)),   # NUVEM-MAX-ENT-V1
                  'sessao': {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'ciclos': 0, 'ini': int(time.time())}, 'ciclo': {}, 'erros': 0,
                  'abertos': [], 'pm': u.get('pm', 0.95)})
        u['C'] = int(num(cf.get('C'), 1, 1, 10))                # NUVEM-DIGITOS-CICLOS-V1
        u['Gr'] = int(num(cf.get('Gr'), -1, -1, 3))             # NUVEM-DIGITOS-GR-TRAVA-V1: gales nas recuperações (-1 = iguais)
        u['trava'] = int(num(cf.get('trava'), 0, 0, 90))
        u['D'] = num(cf.get('D'), 0, 0, 1000)   # V1.12: trava em degraus
        u['dgp'] = int(num(cf.get('dgp'), 0, 0, 100)) if int(num(cf.get('dgp'), 0, 0, 100)) in (30, 50, 70, 80) else 0   # DEGRAU-PCT-V1
        u['dgm'] = 1 if str(cf.get('dgm')) in ('1', 'ultimo') else 0   # DEGRAU-ULTIMO-V1: trava so antes do ultimo gale
        u['travaOn'] = False
        u['cp'] = str(cf.get('cp') or 'n0') if str(cf.get('cp') or 'n0') in ('n0', 's1', 's2', 's3', 's4', 's5', 's6', 'l1', 'l2', 'l3', 'l4', 'l5', 'm1', 'm3', 'm5', 'm10') else 'n0'
        if __import__('re').match(r'^l[1-5]p[1-6]$', str(cf.get('cp') or '')):   # RECUPERA-LOSS-PULO-V1
            u['cp'] = str(cf.get('cp'))
        u['cFim'] = 'parar' if cf.get('cFim') == 'parar' else 'reset'
        u['fase_ciclo'] = ''
        u['base_pct'] = num(cf.get('base_pct'), 0, 0, 20)      # NUVEM-PORCENTO-V1
        u['base_max'] = num(cf.get('base_max'), 0, 0, 100000)
        u['base_atual'] = None
        if u['base_pct'] > 0:
            try:
                ac = [a for a in contas_do_token(u['tok']) if str(a.get('account_id')) == conta]
                u['saldo_ini'] = float((ac[0] if ac else {}).get('balance') or info.get('saldo') or 0)
            except Exception:
                u['saldo_ini'] = float(info.get('saldo') or 0)
            if u['saldo_ini'] <= 0:
                return jsonify({'ok': False, 'erro': 'não consegui ler o saldo da conta para calcular a porcentagem; tente de novo'}), 503
            u['base_atual'] = max(0.35, math.floor(u['saldo_ini'] * u['base_pct'] + 1e-6) / 100.0)
        nv.salva(conta, u)
        nv.liga(conta, True)
        L = nv.lista()
        if conta not in L:
            L.append(conta)
            nv.kv.jset(K_LISTA, L)
        nv.op_log(conta, {'t': int(time.time()), 'aviso': 'NUVEM LIGADA na conta %s · entrada %s · %d gale(s) · limite $%.2f · meta $%.2f' % (
            info['tipo'].upper(), ('%s%% da banca ($%.2f de $%.2f)' % (('%g' % u['base_pct']).replace('.', ','), u['base_atual'], u['saldo_ini'])) if u.get('base_pct') else '$%.2f' % u['base'], u['gales'], u['sl'], u['tp']) + (' · para depois de %d sinais' % u['max_ent'] if u.get('max_ent') else '')})
        return jsonify({'ok': True, 'cfg': publico(u)})

    @app.route('/api/sala-digitos/placar', methods=['GET'])
    def _nd_placar():
        # NUVEM-GALES-V1: placar da Sala para quem configura o robô (público, sem dados de ninguém)
        try:
            return jsonify(dict(nv.placar_sala(), ok=True))
        except Exception as e:
            return jsonify({'ok': False, 'erro': str(e)[:120]})

    @app.route('/api/nuvem-digitos/desligar', methods=['POST'])
    def _nd_desligar():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        nv.para(conta, 'desligado por você')
        return jsonify({'ok': True})

    @app.route('/api/nuvem-digitos/limpar', methods=['POST'])
    def _nd_limpar():   # NUVEM-DIGITOS-LIMPAR-V1: o lixinho do registro de operações
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        nv.kv.jset('nuvem_dig:ops:' + conta, [], ex=86400 * 30)
        on = nv.ligado(conta)
        if not on:
            with nv.trava(conta):
                u = nv.cfg(conta)
                if u:
                    s = u.get('sessao') or {}
                    u['sessao'] = {'pl': 0.0, 'n': 0, 'w': 0, 'l': 0, 'ciclos': 0, 'ini': int(time.time())}
                    u['parado'] = ''
                    nv.salva(conta, u)
        nv.op_log(conta, {'t': int(time.time()), 'aviso': '🗑 Registro apagado por você' + (' (o robô continua ligado: meta e limite seguem contando a sessão atual)' if on else '')})
        return jsonify({'ok': True, 'ligado': on})

    @app.route('/api/nuvem-digitos/estado', methods=['POST'])
    def _nd_estado():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        conta = str(d['conta'])
        u = nv.cfg(conta)
        if u:
            u['ligado'] = nv.ligado(conta)
        motor = float(nv.kv.get(K_MOTOR) or 0)
        on = nv.kv.get('sala_dig:on')
        try:
            vivo = time.time() - float((json.loads(nv.kv.get('sala_dig:live') or '{}') or {}).get('tp') or 0) < 20
        except Exception:
            vivo = False
        sala = {'ligada': (on == '1') if on is not None else None, 'vivo': vivo or time.time() - motor < 60}
        return jsonify({'ok': True, 'versao': VERSAO, 'sala': sala, 'cfg': publico(u) if u else None, 'ops': (nv.kv.jget('nuvem_dig:ops:' + conta, []) or [])[:max(1, min(300, int(d.get('n') or 40) if str(d.get('n') or '40').isdigit() else 40))],   # NUVEM-DIGITOS-OPS-V1
                        'motor': time.time() - motor < 60, 'saldo': info.get('saldo')})

    @app.route('/api/admin/nuvem-digitos', methods=['GET'])
    def _nd_admin():
        s = os.environ.get('ADMIN_SENHA', '')
        if not s or request.headers.get('X-Admin-Token') != s:
            return jsonify({'ok': False}), 403
        out = []
        for conta in nv.lista():
            u = nv.cfg(conta)
            out.append({'conta': conta[:3] + '…' + conta[-3:], 'tipo': u.get('tipo'), 'ligado': nv.ligado(conta), 'parado': u.get('parado'),
                        'sessao': u.get('sessao'), 'base': u.get('base'), 'gales': u.get('gales')})
        _v = sorted(ATRASO['v'])   # NUVEM-DIGITOS-SYNC-V1
        _at = {'n': len(_v), 'media': round(sum(_v) / len(_v), 2) if _v else None, 'p90': _v[int(len(_v) * .9)] if _v else None, 'max': _v[-1] if _v else None,
               'acima_1s': sum(1 for x in _v if x > 1), 'pulos': ATRASO['pulos'], 'ult_pulo': ATRASO['ult_pulo'], 'ultimos': ATRASO.get('ult', [])[:30]}
        return jsonify({'ok': True, 'motor': time.time() - float(nv.kv.get(K_MOTOR) or 0) < 60, 'pessoas': out, 'atraso_ticks': _at})

    log('%s registrada' % VERSAO)
    return nv
