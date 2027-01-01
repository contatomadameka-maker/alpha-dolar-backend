# -*- coding: utf-8 -*-
"""NUVEM-CTRUST-V1 — conexao com a Trust Global (engine.trustmarkets.live), gemea da Deriv.
API clone da Deriv (OTP por conta + WebSocket + mesmos comandos). Manda User-Agent de navegador
porque o Cloudflare da Trust bane user-agent nao-navegador (erro 1010). Reusa o KV (Redis) da Deriv.
"""
import os, json, time, hashlib
import urllib.request, urllib.error

API = 'https://engine.trustmarkets.live/trading/v1/options'
APP_ID = os.environ.get('TRUST_APP_ID', '175098')
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'

try:
    from nuvem_digitos import KV
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV   # noqa


def _hdr(tok):
    return {'Authorization': 'Bearer ' + tok, 'App-ID': APP_ID, 'User-Agent': UA}


_CT = {'m': {}, 'pausa': 0.0, 'kv': None}


def _ct_kv():
    if _CT['kv'] is None:
        try:
            _CT['kv'] = KV()
        except Exception:
            _CT['kv'] = None
    return _CT['kv']


def _contas_trust(tok):
    rq = urllib.request.Request(API + '/accounts', headers=_hdr(tok))
    try:
        with urllib.request.urlopen(rq, timeout=12) as r:
            return json.loads(r.read().decode() or '{}').get('data') or []
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise PermissionError('TOKEN')
        raise


def contas_do_token(tok):
    """5 min de cache (memoria + Redis); com 429/erro usa a ultima resposta boa (ate 6 h)."""
    h = hashlib.sha256(str(tok).encode()).hexdigest()[:40]
    agora = time.time()
    c = _CT['m'].get(h)
    kv = _ct_kv()
    if (not c or agora - c[0] >= 300) and kv:
        try:
            v = kv.jget('ctr:' + h)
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
        raise RuntimeError('HTTP Error 429: a Trust pediu para esperar')
    try:
        d = _contas_trust(tok)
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
            kv.jset('ctr:' + h, {'t': agora, 'd': d}, ex=6 * 3600)
        except Exception:
            pass
    return d


class Conexao(object):
    """WebSocket com OTP da conta (demo ou real) na Trust, sempre aberto para comprar rapido."""

    def __init__(self, tok, conta):
        self.tok, self.conta, self.ws, self.n, self.ult, self.symkey = tok, conta, None, 1, 0, 'underlying_symbol'

    def abre(self):
        import websocket
        self.fecha()
        rq = urllib.request.Request(API + '/accounts/%s/otp' % self.conta, data=b'', method='POST', headers=_hdr(self.tok))
        try:
            with urllib.request.urlopen(rq, timeout=12) as r:
                url = (json.loads(r.read().decode() or '{}').get('data') or {}).get('url')
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise PermissionError('TOKEN')
            raise
        if not url:
            raise RuntimeError('OTP sem url')
        self.ws = websocket.create_connection(url, timeout=15, header=['User-Agent: ' + UA])
        self.ult = time.time()

    def fecha(self):
        try:
            if self.ws:
                self.ws.close()
        except Exception:
            pass
        self.ws = None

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
                    raise   # nunca repete compra as cegas
                if tent:
                    raise
        raise RuntimeError('sem resposta')


def _nivel_plano(tok):
    return 99   # Trust nao tem o sistema de planos da Deriv: libera demo e real
