# -*- coding: utf-8 -*-
"""SALA-BOOM-IA-V1 — Sala de Sinais Boom/Crash com a IA do Claude.
Le os ticks REAIS dos indices Boom/Crash da Trust usando
um token "da casa" (conta demo, so pra LER), a IA do Claude decide o sinal
(direcao + confianca + motivo) e publica num endpoint PUBLICO (sem login).
Mede acerto de DIRECAO (nao promete lucro). Opcional: manda cada sinal pro Telegram.

Os indices sao sinteticos e exclusivos da Trust: nao ha fonte publica, por isso a
sala precisa de SALA_TRUST_TOKEN + SALA_TRUST_CONTA no ambiente (conta demo basta).
O robo de cada cliente opera no token do proprio cliente, nao neste.
"""
import os, json, time, uuid, threading
import urllib.request, urllib.error

VERSAO = 'SALA-BOOM-IA-V1'
P = 'sala_boom:'
K_LIDER = P + 'lider'
MODELO = os.environ.get('SALA_BOOM_MODELO', 'claude-haiku-4-5-20251001')
CICLO = int(os.environ.get('SALA_BOOM_CICLO', '90'))
CONF_MIN = int(os.environ.get('SALA_BOOM_CONFMIN', '62'))
ATIVOS = []  # descobertos dinamicamente (Boom/Crash abertos)
NOME = dict(ATIVOS)

try:
    from nuvem_digitos import KV, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, log as _log   # noqa
try:
    from nuvem_ctrust import Conexao, contas_do_token
except Exception:   # pragma: no cover
    from backend.nuvem_ctrust import Conexao, contas_do_token   # noqa
try:
    from nuvem_mente import _hist
except Exception:   # pragma: no cover
    from backend.nuvem_mente import _hist   # noqa


def log(*a):
    try:
        _log('[SalaBoom]', *a)
    except Exception:
        pass


def _telegram(txt):
    tok = os.environ.get('TELEGRAM_BOT_TOKEN') or os.environ.get('TELEGRAM_TOKEN') or ''
    chat = os.environ.get('SALA_BOOM_CHAT_ID') or os.environ.get('TELEGRAM_CHAT_ID') or ''
    if not tok or not chat:
        return
    try:
        data = json.dumps({'chat_id': chat, 'text': txt, 'parse_mode': 'HTML', 'disable_web_page_preview': True}).encode()
        rq = urllib.request.Request('https://api.telegram.org/bot%s/sendMessage' % tok, data=data,
                                    headers={'Content-Type': 'application/json'}, method='POST')
        urllib.request.urlopen(rq, timeout=8).read()
    except Exception as e:
        log('telegram', e)


SISTEMA = (
    "Voce e um analista tecnico de indices Boom e Crash da Trust. Boom sobe em PICOS raros e entre picos cai devagar; Crash cai em PICOS raros e entre picos sobe devagar. Recebe series de precos recentes "
    "(mais antigo -> mais novo) de alguns indices. Escolha UM com o sinal mais claro AGORA e a direcao: "
    "UP (alta), DOWN (baixa) ou WAIT. Confianca honesta 0-100 (raramente acima de 85; use WAIT e confianca "
    "baixa se estiver lateral). Explique em 1-2 frases curtas em portugues simples (tendencia, rompimento, "
    "topos/fundos). Nunca prometa lucro. Responda SEMPRE pela ferramenta 'sinal'."
)
FERRAMENTA = {
    'name': 'sinal',
    'description': 'Sinal de trade a partir das series.',
    'input_schema': {'type': 'object', 'properties': {
        'ativo': {'type': 'string', 'description': 'o codigo exato do indice Boom/Crash escolhido'},
        'direcao': {'type': 'string', 'enum': ['UP', 'DOWN', 'WAIT']},
        'confianca': {'type': 'integer'},
        'motivo': {'type': 'string'},
    }, 'required': ['ativo', 'direcao', 'confianca', 'motivo']},
}


def _ia(series, mercados):
    key = os.environ.get('ANTHROPIC_API_KEY', '').strip().strip('"').strip("'").strip()
    if not key:
        return None, 'ANTHROPIC_API_KEY ausente'
    linhas = []
    for cod, nome in mercados:
        s = series.get(cod) or []
        if len(s) >= 6:
            linhas.append('%s (%s): %s' % (cod, nome, ', '.join('%.4f' % v for v in s[-24:])))
    if not linhas:
        return None, 'sem precos'
    user = 'Series de precos dos indices:\n' + '\n'.join(linhas) + '\n\nQual o melhor sinal agora?'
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


class SalaBoom(object):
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
            log('worker travado/morto — reiniciando a thread da sala')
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
        """Acha a conta demo a partir do token (quando SALA_TRUST_CONTA nao foi dado)."""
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
            log('conta da casa descoberta automaticamente:', cid)
        return cid

    @staticmethod
    def _code(x):
        return x.get('symbol') or x.get('underlying_symbol') or x.get('symbol_code') or x.get('code') or x.get('id')

    def _mercados(self, c):
        """Descobre ate 4 indices Boom/Crash ABERTOS na Trust (qualquer nomenclatura)."""
        if getattr(self, '_mk_cache', None):
            return self._mk_cache
        asr = c.req({'active_symbols': 'full'}, 14)
        syms = asr.get('active_symbols') or []
        todos_synth = [x for x in syms if x.get('market') == 'synthetic_index' and self._code(x)]
        # catálogo completo (aberto/fechado) pra diagnóstico
        self._synth_disp = [((x.get('display_name') or self._code(x)) + ('' if x.get('exchange_is_open') else ' (fechado)')) for x in todos_synth][:30]
        synth = [x for x in todos_synth if x.get('exchange_is_open')]

        CHAVES = ('boom', 'crash', 'salto', 'queda', 'jump', 'spike', 'pico', 'pulo', 'baccarat')
        def score(x):
            d = (x.get('display_name') or '').lower()
            sub = (x.get('submarket') or '').lower()
            bc = any(k in d for k in CHAVES) or any(k in sub for k in CHAVES)
            return 2 if bc else -3

        synth.sort(key=score, reverse=True)
        bons = [x for x in synth if score(x) > 0]   # produtos de spike (boom/crash/salto/…)
        mk = [(self._code(x), x.get('display_name') or self._code(x)) for x in bons[:4]]
        if mk:
            self._mk_cache = mk
            log('indices da sala descobertos:', mk)
        return mk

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
            tem_tok = bool(os.environ.get('SALA_TRUST_TOKEN', '').strip())
            msg = ('Token lido, mas não encontrei uma conta demo nele — confira se o token tem uma conta demo.'
                   if tem_tok else 'Sala aguardando o token da casa (SALA_TRUST_TOKEN no Render).')
            self.kv.jset(P + 'atual', {'t': int(time.time()), 'dir': 'WAIT', 'conf': 0, 'publicado': False,
                                       'motivo': msg, 'avaliado': True}, ex=CICLO * 3)
            return
        try:
            mercados = self._mercados(c)
        except PermissionError:
            self._c = None
            self.kv.jset(P + 'atual', {'t': int(time.time()), 'dir': 'WAIT', 'conf': 0, 'publicado': False,
                                       'motivo': ('Token recusado pela Trust (401/403). Tente o token de login (ory_at_) '
                                                  'de uma conta demo em SALA_TRUST_TOKEN.'), 'avaliado': True}, ex=CICLO * 3)
            return
        except Exception as e:
            self.kv.jset(P + 'atual', {'t': int(time.time()), 'dir': 'WAIT', 'conf': 0, 'publicado': False,
                                       'motivo': 'Conectei, mas falhei ao listar os mercados: %s' % str(e)[:120], 'avaliado': True}, ex=CICLO * 3)
            return
        if not mercados:
            disp = getattr(self, '_synth_disp', []) or []
            extra = (' Sintéticos abertos na Trust agora: ' + ', '.join(disp) + '.') if disp else ''
            self.kv.jset(P + 'atual', {'t': int(time.time()), 'dir': 'WAIT', 'conf': 0, 'publicado': False,
                                       'motivo': 'Não encontrei índices Boom/Crash na Trust.' + extra, 'avaliado': True}, ex=CICLO * 3)
            return
        nome_map = dict(mercados)
        series, precoAgora, erro = {}, {}, None
        for cod, _nome in mercados:
            try:
                s = _hist(c, cod, 40)
            except PermissionError:
                self._c = None
                erro = 'Token recusado pela Trust no passo do OTP (401/403).'
                log('token recusado (OTP)')
                break
            except Exception as e:
                erro = 'Conectei mas falhei ao ler ticks de %s: %s' % (cod, str(e)[:100])
                log('hist', cod, e)
                s = []
            if s:
                series[cod] = s
                precoAgora[cod] = s[-1]
        if not series:
            self.kv.jset(P + 'atual', {'t': int(time.time()), 'dir': 'WAIT', 'conf': 0, 'publicado': False,
                                       'motivo': erro or ('Achei os Boom/Crash %s, mas ainda não recebi os ticks deles — tentando.' % ', '.join(c0 for c0, _ in mercados)),
                                       'avaliado': True}, ex=CICLO * 3)
            return
        # 1) avalia o sinal anterior
        ant = self.kv.jget(P + 'atual')
        if ant and ant.get('dir') in ('UP', 'DOWN') and not ant.get('avaliado'):
            pa = precoAgora.get(ant.get('cod'))
            p0 = ant.get('preco')
            if pa is not None and p0:
                subiu = pa > p0
                acerto = (ant['dir'] == 'UP' and subiu) or (ant['dir'] == 'DOWN' and not subiu)
                pl = self.kv.jget(P + 'placar') or {'n': 0, 'acertos': 0}
                pl['n'] += 1
                pl['acertos'] += 1 if acerto else 0
                cc = ant.get('cod')
                pl.setdefault(cc, {'n': 0, 'a': 0})
                pl[cc]['n'] += 1
                pl[cc]['a'] += 1 if acerto else 0
                self.kv.jset(P + 'placar', pl, ex=86400 * 30)
                H = self.kv.jget(P + 'hist', []) or []
                H.insert(0, {'t': ant.get('t'), 'cod': cc, 'nome': ant.get('nome'), 'dir': ant['dir'],
                             'conf': ant.get('conf'), 'acerto': bool(acerto),
                             'var': round((pa - p0) / p0 * 100, 4) if p0 else 0})
                self.kv.jset(P + 'hist', H[:40], ex=86400 * 30)
                ant['avaliado'] = True
                self.kv.jset(P + 'atual', ant, ex=CICLO * 3)
        # 2) gera novo sinal
        dec, err = _ia(series, mercados)
        if err or not dec:
            log('sem sinal', err)
            self.kv.jset(P + 'atual', {'t': int(time.time()), 'dir': 'WAIT', 'conf': 0, 'publicado': False,
                                       'motivo': ('Ticks lidos OK (%d índices). Mas a IA falhou: %s' % (len(series), err))
                                       if err else 'Ticks lidos OK, mas a IA não respondeu — tentando de novo.',
                                       'avaliado': True}, ex=CICLO * 3)
            return
        cod = dec.get('ativo') if dec.get('ativo') in series else list(series.keys())[0]
        nome = nome_map.get(cod, cod)
        direc = str(dec.get('direcao') or 'WAIT').upper()
        conf = int(max(0, min(100, dec.get('confianca') or 0)))
        motivo = str(dec.get('motivo') or '')[:400]
        sig = {'t': int(time.time()), 'cod': cod, 'nome': nome, 'dir': direc, 'conf': conf,
               'motivo': motivo, 'preco': precoAgora.get(cod), 'avaliado': False,
               'publicado': direc in ('UP', 'DOWN') and conf >= CONF_MIN}
        self.kv.jset(P + 'atual', sig, ex=CICLO * 3)
        if sig['publicado']:
            seta = '🟢 COMPRA' if direc == 'UP' else '🔴 VENDA'
            _telegram('🧠 <b>SINAL ALPHA BOOM/CRASH IA</b>\n%s em <b>%s</b> · confiança %d%%\n%s\n\n⚠️ Mercado é incerto — leitura com contexto, sem garantia de lucro.\n🌐 alphadolar.online/sala-boom.html' % (seta, nome, conf, motivo))
            log('sinal', cod, direc, conf)


def register_sala_boom(app):
    from flask import request, jsonify
    sv = SalaBoom()
    sv.garante()

    @app.route('/api/sala-boom/estado', methods=['GET', 'POST'])
    def _sala_boom_estado():
        sv.garante()
        r = jsonify(dict(sv.estado(), ok=True))
        r.headers['Cache-Control'] = 'no-store'
        r.headers['Access-Control-Allow-Origin'] = '*'
        return r

    log('%s registrada' % VERSAO)
