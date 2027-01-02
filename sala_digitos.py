# -*- coding: utf-8 -*-
"""SALA-DIGITOS-IA-V1 — Sala de Sinais de Dígitos (Over/Under) com a IA do Claude.
Le os ULTIMOS DIGITOS dos sinteticos da Trust (via ticks_history), a IA analisa a
frequencia e decide OVER/UNDER + a barreira (0-9), e publica num endpoint PUBLICO.
Mede acerto (não promete lucro: digito é aleatorio ~10% cada).

Precisa de SALA_TRUST_TOKEN no ambiente (conta demo basta, so pra LER). O robo de
cada cliente opera no token do proprio cliente.
"""
import os, json, time, uuid, threading, math
import urllib.request, urllib.error

VERSAO = 'SALA-DIGITOS-IA-V1'
P = 'sala_digitos:'
K_LIDER = P + 'lider'
MODELO = os.environ.get('SALA_DIGITOS_MODELO', 'claude-haiku-4-5-20251001')
CICLO = int(os.environ.get('SALA_DIGITOS_CICLO', '45'))
CONF_MIN = int(os.environ.get('SALA_DIGITOS_CONFMIN', '45'))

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
        _log('[SalaDigitos]', *a)
    except Exception:
        pass


def _telegram(txt):
    tok = os.environ.get('TELEGRAM_BOT_TOKEN') or os.environ.get('TELEGRAM_TOKEN') or ''
    chat = os.environ.get('SALA_DIGITOS_CHAT_ID') or os.environ.get('TELEGRAM_CHAT_ID') or ''
    if not tok or not chat:
        return
    try:
        data = json.dumps({'chat_id': chat, 'text': txt, 'parse_mode': 'HTML', 'disable_web_page_preview': True}).encode()
        rq = urllib.request.Request('https://api.telegram.org/bot%s/sendMessage' % tok, data=data,
                                    headers={'Content-Type': 'application/json'}, method='POST')
        urllib.request.urlopen(rq, timeout=8).read()
    except Exception as e:
        log('telegram', e)


def _decimais(pip):
    try:
        s = ('%.10f' % float(pip)).rstrip('0')
        return len(s.split('.')[1]) if '.' in s else 0
    except Exception:
        return 2


def _digitos(c, cod, dec, n=60):
    """Ultimos digitos (0-9) do mercado, via ticks_history style='ticks'."""
    tent = [
        {'ticks_history': cod, 'count': n, 'end': 'latest', 'style': 'ticks', 'underlying_symbol': cod},
        {'ticks_history': cod, 'count': n, 'end': 'latest', 'style': 'ticks'},
    ]
    for q in tent:
        try:
            m = c.req(q, 9)
        except PermissionError:
            raise
        except Exception:
            continue
        h = m.get('history') or {}
        prices = h.get('prices') or []
        if len(prices) >= 20:
            out = []
            for p in prices:
                try:
                    out.append(int(('%.*f' % (dec, float(p))).replace('.', '')[-1]))
                except Exception:
                    pass
            if len(out) >= 20:
                return out
    return []


SISTEMA = (
    "Voce analisa DIGITOS de indices sinteticos para contratos Over/Under. Recebe a sequencia dos "
    "ultimos digitos (0-9, do mais antigo ao mais novo) e a frequencia de cada digito. Decida: tipo "
    "OVER (aposta que o proximo digito sera MAIOR que a barreira) ou UNDER (MENOR que a barreira) ou WAIT; "
    "a barreira (0-9); e a confianca honesta 0-100 (digito e quase aleatorio: raramente passe de 75; "
    "use WAIT/baixa confianca quando nao houver vies claro). Para OVER, barreiras baixas (0-3) tem mais "
    "chance; para UNDER, barreiras altas (6-9). Explique em 1 frase curta em portugues. Responda SEMPRE "
    "pela ferramenta 'sinal'."
)
FERRAMENTA = {
    'name': 'sinal',
    'description': 'Sinal de digitos Over/Under.',
    'input_schema': {'type': 'object', 'properties': {
        'ativo': {'type': 'string', 'description': 'codigo do mercado escolhido'},
        'tipo': {'type': 'string', 'enum': ['OVER', 'UNDER', 'WAIT']},
        'barreira': {'type': 'integer', 'description': '0 a 9'},
        'confianca': {'type': 'integer'},
        'motivo': {'type': 'string'},
    }, 'required': ['ativo', 'tipo', 'barreira', 'confianca', 'motivo']},
}


def _ia(series, freqs, mercados):
    key = os.environ.get('ANTHROPIC_API_KEY', '').strip().strip('"').strip("'").strip()
    if not key:
        return None, 'ANTHROPIC_API_KEY ausente'
    linhas = []
    for cod, nome in mercados:
        s = series.get(cod) or []
        f = freqs.get(cod) or {}
        if len(s) >= 20:
            fr = ' '.join('%d:%d%%' % (d, f.get(d, 0)) for d in range(10))
            linhas.append('%s (%s) ultimos: %s | freq: %s' % (cod, nome, ''.join(str(x) for x in s[-30:]), fr))
    if not linhas:
        return None, 'sem digitos'
    user = 'Dados de digitos:\n' + '\n'.join(linhas) + '\n\nQual o melhor sinal Over/Under agora?'
    corpo = {'model': MODELO, 'max_tokens': 400, 'system': SISTEMA, 'tools': [FERRAMENTA],
             'tool_choice': {'type': 'tool', 'name': 'sinal'}, 'messages': [{'role': 'user', 'content': user}]}
    req = urllib.request.Request('https://api.anthropic.com/v1/messages', data=json.dumps(corpo).encode('utf-8'), method='POST')
    req.add_header('content-type', 'application/json')
    req.add_header('x-api-key', key)
    req.add_header('anthropic-version', '2023-06-01')
    try:
        with urllib.request.urlopen(req, timeout=22) as r:
            d = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            det = e.read().decode()[:140]
        except Exception:
            det = str(e)
        return None, 'IA HTTP %s: %s' % (getattr(e, 'code', '?'), det)
    except Exception as e:
        return None, 'IA erro: %s' % str(e)[:120]
    for blk in (d.get('content') or []):
        if blk.get('type') == 'tool_use':
            return (blk.get('input') or {}), None
    return None, 'IA sem resposta'


class SalaDigitos(object):
    def __init__(self):
        self.kv = KV()
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.pid = None
        self._c = None

    def _start_loop(self):
        self._gen = getattr(self, '_gen', 0) + 1
        self._hb = time.time()
        g = self._gen
        self._th = threading.Thread(target=self.loop, args=(g,), daemon=True)
        self._th.start()

    def garante(self):
        meu = os.getpid()
        if self.pid != meu:
            self.pid = meu
            self.eu = '%d-%s' % (meu, uuid.uuid4().hex[:6])
            try:
                self.kv.set(K_LIDER, self.eu, ex=CICLO + 15)
            except Exception:
                pass
            self._start_loop()
            return
        th = getattr(self, '_th', None)
        hb = getattr(self, '_hb', 0)
        if th is None or not th.is_alive() or (time.time() - hb) > (CICLO * 3 + 30):
            log('worker travado/morto — reiniciando')
            self._start_loop()

    def lider(self):
        if not os.environ.get('SALA_TRUST_TOKEN', '').strip():
            return False
        v = self.kv.get(K_LIDER)
        if v == self.eu:
            self.kv.set(K_LIDER, self.eu, ex=CICLO + 15)
            return True
        if v in (None, ''):
            return self.kv.setnx(K_LIDER, self.eu, CICLO + 15)
        return False

    def _descobre_conta(self, tok):
        if getattr(self, '_conta_cache', None) and self._conta_cache[0] == tok:
            return self._conta_cache[1]
        try:
            acs = contas_do_token(tok) or []
        except Exception as e:
            log('descobre conta', e)
            return ''
        demo = [a for a in acs if str(a.get('account_type', '')).lower() == 'demo'
                or str(a.get('account_id', '')).upper().startswith(('DOT', 'VRTC'))]
        escolha = demo or acs
        cid = str(escolha[0].get('account_id') or '') if escolha else ''
        if cid:
            self._conta_cache = (tok, cid)
        return cid

    def _casa(self):
        tok = os.environ.get('SALA_TRUST_TOKEN', '').strip()
        if not tok:
            return None
        conta = os.environ.get('SALA_TRUST_CONTA', '').strip() or self._descobre_conta(tok)
        if not conta:
            return None
        if self._c is None or self._c.tok != tok or self._c.conta != conta:
            self._c = Conexao(tok, conta)
        return self._c

    @staticmethod
    def _code(x):
        return x.get('symbol') or x.get('underlying_symbol') or x.get('symbol_code') or x.get('code') or x.get('id')

    def _mercados(self, c):
        """Sinteticos contínuos abertos (bons pra dígitos), com a precisão (decimais)."""
        if getattr(self, '_mk_cache', None):
            return self._mk_cache
        asr = c.req({'active_symbols': 'full'}, 14)
        syms = asr.get('active_symbols') or []
        SPIKE = ('spike', 'boom', 'crash', 'salto', 'queda', 'jump', 'pico', 'pulo')
        def ok(x):
            d = (x.get('display_name') or '').lower() + ' ' + (self._code(x) or '').lower() + ' ' + (x.get('submarket') or '').lower()
            return not any(k in d for k in SPIKE)
        synth = [x for x in syms if x.get('market') == 'synthetic_index' and x.get('exchange_is_open') and self._code(x) and ok(x)]
        self._mk_cache = [(self._code(x), x.get('display_name') or self._code(x), _decimais(x.get('pip') or 0.01)) for x in synth[:5]]
        if self._mk_cache:
            log('mercados da sala descobertos:', [(a, c2) for a, b, c2 in self._mk_cache])
        return self._mk_cache

    def estado(self):
        return {'sinal': self.kv.jget(P + 'atual') or None,
                'hist': self.kv.jget(P + 'hist', []) or [],
                'placar': self.kv.jget(P + 'placar') or {'n': 0, 'acertos': 0},
                'prox': self.kv.get(P + 'prox') or 0, 'ciclo': CICLO, 'versao': VERSAO,
                'fonte_ok': bool(os.environ.get('SALA_TRUST_TOKEN'))}

    def loop(self, g=0):
        while self.pid == os.getpid() and getattr(self, '_gen', 0) == g:
            self._hb = time.time()
            try:
                if not self.lider():
                    time.sleep(5)
                    continue
                self.tick()
            except Exception as e:
                log('loop', e)
            try:
                self.kv.set(P + 'prox', int(time.time()) + CICLO, ex=CICLO + 30)
            except Exception:
                pass
            for _ in range(int(CICLO)):
                if self.pid != os.getpid() or getattr(self, '_gen', 0) != g:
                    return
                self._hb = time.time()
                time.sleep(1)

    def tick(self):
        c = self._casa()
        if c is None:
            tem = bool(os.environ.get('SALA_TRUST_TOKEN', '').strip())
            msg = ('Token lido, mas não achei conta demo nele.' if tem
                   else 'Sala aguardando o token da casa (SALA_TRUST_TOKEN no Render).')
            self.kv.jset(P + 'atual', {'t': int(time.time()), 'tipo': 'WAIT', 'conf': 0, 'publicado': False,
                                       'motivo': msg, 'avaliado': True}, ex=CICLO * 3)
            return
        try:
            mercados = self._mercados(c)
        except PermissionError:
            self._c = None
            self.kv.jset(P + 'atual', {'t': int(time.time()), 'tipo': 'WAIT', 'conf': 0, 'publicado': False,
                                       'motivo': 'Token recusado pela Trust (401/403). Use o token de login (ory_at_) de uma conta demo.', 'avaliado': True}, ex=CICLO * 3)
            return
        except Exception as e:
            self.kv.jset(P + 'atual', {'t': int(time.time()), 'tipo': 'WAIT', 'conf': 0, 'publicado': False,
                                       'motivo': 'Falhei ao listar mercados: %s' % str(e)[:120], 'avaliado': True}, ex=CICLO * 3)
            return
        if not mercados:
            self.kv.jset(P + 'atual', {'t': int(time.time()), 'tipo': 'WAIT', 'conf': 0, 'publicado': False,
                                       'motivo': 'Não encontrei sintéticos abertos na Trust agora.', 'avaliado': True}, ex=CICLO * 3)
            return
        nome_map = {cod: nome for cod, nome, _ in mercados}
        series, freqs, ultdig = {}, {}, {}
        erro = None
        for cod, _nome, dec in mercados:
            try:
                ds = _digitos(c, cod, dec, 60)
            except PermissionError:
                self._c = None
                erro = 'Token recusado no OTP (401/403).'
                break
            except Exception as e:
                erro = 'Falhei ao ler dígitos de %s: %s' % (cod, str(e)[:80])
                ds = []
            if ds:
                series[cod] = ds
                ultdig[cod] = ds[-1]
                freqs[cod] = {d: int(round(ds.count(d) / len(ds) * 100)) for d in range(10)}
        if not series:
            self.kv.jset(P + 'atual', {'t': int(time.time()), 'tipo': 'WAIT', 'conf': 0, 'publicado': False,
                                       'motivo': erro or 'Conectei, mas ainda não recebi os dígitos — tentando.', 'avaliado': True}, ex=CICLO * 3)
            return
        # avalia o sinal anterior (acerto)
        ant = self.kv.jget(P + 'atual')
        if ant and ant.get('tipo') in ('OVER', 'UNDER') and not ant.get('avaliado'):
            d_now = ultdig.get(ant.get('cod'))
            bar = int(ant.get('barreira') or 0)
            if d_now is not None:
                acerto = (ant['tipo'] == 'OVER' and d_now > bar) or (ant['tipo'] == 'UNDER' and d_now < bar)
                pl = self.kv.jget(P + 'placar') or {'n': 0, 'acertos': 0}
                pl['n'] += 1
                pl['acertos'] += 1 if acerto else 0
                cc = ant.get('cod')
                pl.setdefault(cc, {'n': 0, 'a': 0})
                pl[cc]['n'] += 1
                pl[cc]['a'] += 1 if acerto else 0
                self.kv.jset(P + 'placar', pl, ex=86400 * 30)
                H = self.kv.jget(P + 'hist', []) or []
                H.insert(0, {'t': ant.get('t'), 'cod': cc, 'nome': ant.get('nome'), 'tipo': ant['tipo'],
                             'barreira': bar, 'conf': ant.get('conf'), 'digito': d_now, 'acerto': bool(acerto)})
                self.kv.jset(P + 'hist', H[:40], ex=86400 * 30)
                ant['avaliado'] = True
                self.kv.jset(P + 'atual', ant, ex=CICLO * 3)
        # novo sinal
        dec_ia, err = _ia(series, freqs, mercados)
        if err or not dec_ia:
            self.kv.jset(P + 'atual', {'t': int(time.time()), 'tipo': 'WAIT', 'conf': 0, 'publicado': False,
                                       'motivo': ('Dígitos lidos OK. IA falhou: %s' % err) if err else 'IA não respondeu.', 'avaliado': True}, ex=CICLO * 3)
            return
        cod = dec_ia.get('ativo') if dec_ia.get('ativo') in series else list(series.keys())[0]
        nome = nome_map.get(cod, cod)
        tipo = str(dec_ia.get('tipo') or 'WAIT').upper()
        barreira = int(max(0, min(9, dec_ia.get('barreira') or 0)))
        conf = int(max(0, min(100, dec_ia.get('confianca') or 0)))
        motivo = str(dec_ia.get('motivo') or '')[:400]
        sig = {'t': int(time.time()), 'cod': cod, 'nome': nome, 'tipo': tipo, 'barreira': barreira, 'conf': conf,
               'motivo': motivo, 'freq': freqs.get(cod), 'ultimos': series.get(cod, [])[-20:], 'avaliado': False,
               'publicado': tipo in ('OVER', 'UNDER') and conf >= CONF_MIN}
        self.kv.jset(P + 'atual', sig, ex=CICLO * 3)
        if sig['publicado']:
            _telegram('🔢 <b>SINAL ALPHA DÍGITOS IA</b>\n%s %d em <b>%s</b> · confiança %d%%\n%s\n\n⚠️ Dígito é aleatório — sem garantia de lucro.\n🌐 alphadolar.online/sala-digitos.html' % (tipo, barreira, nome, conf, motivo))
            log('sinal', cod, tipo, barreira, conf)


_REG_DIG = {'done': False}


def register_sala_digitos(app, get_redis=None, **kwargs):
    if _REG_DIG['done']:
        return
    _REG_DIG['done'] = True
    from flask import request, jsonify
    sd = SalaDigitos()
    sd.garante()

    @app.route('/api/sala-tdigitos/estado', methods=['GET', 'POST'])
    def _sala_tdigitos_estado():
        sd.garante()
        r = jsonify(dict(sd.estado(), ok=True))
        r.headers['Cache-Control'] = 'no-store'
        r.headers['Access-Control-Allow-Origin'] = '*'
        return r

    log('%s registrada' % VERSAO)
