# -*- coding: utf-8 -*-
"""SALA-PRECISAO-V1 — Sala de Sinais "Precisão" (separada da sala de Par/Ímpar).

Fila 1 (esta versão): OVER 2 / UNDER 7 nos índices R_10, R_25, R_50, R_75, R_100.
- Lê os ticks públicos da Deriv (um único processo trabalha: trava no Redis).
- ATENÇÃO: (confirma − 1) dígitos "contra" seguidos num mercado (0–2 para o OVER 2, 7–9 para o UNDER 7).
- CONFIRMADA: o próximo também é contra → o sinal é OVER 2 (ou UNDER 7) no tick seguinte.
  Se o tick quebrar a sequência antes de confirmar, o sinal é ABORTADO (só conta no admin).
- SG = primeiro tick depois da confirmação; G1, G2 = ticks seguintes (até gmax, padrão 2).
- Pausa entre sinais (padrão 300 s). Registro por dia no Redis (31 dias), como a sala de Par/Ímpar.
- Sem Telegram nesta versão (vem depois, em tópicos).

Rotas: GET /api/admin/sala-precisao/status · POST ligar|desligar|config · GET historico (?dias= ou ?dia=) · GET analise (?dias=)
       GET /api/sala-precisao/agora (público: o sinal da vez, para o robô e a página)
Admin: cabeçalho X-Admin-Token (ou ?senha=) = ADMIN_SENHA.
"""
import os, re, json, time, math, uuid, threading, atexit, queue
from collections import deque
from datetime import datetime, timedelta, timezone

try:
    from nuvem_digitos import KV, log as _log
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, log as _log   # noqa

VERSAO = 'SALA-PRECISAO-V16'  # V16: boas-vindas fixada no topo (PT e ES) + lembrete 'chegou agora?' 4x ao dia (PREC-FIXADA-V1) · V15: grupo em espanhol (espelho traduzido) + banner em cada postagem + OVER 2 / UNDER 7 no titulo ·  # V14: mapa dos LOSS no admin (horários, dias, LOSS seguidos) + simulação do robô com a configuração escolhida · V13: a página da sala não lê mais o dia inteiro a cada consulta (o resumo já traz o saldo com ciclo e os últimos sinais) — era o que enchia a memória · V12: saldo com ciclo do Par/Ímpar guarda os dias passados prontos (menos memória) · V11: saldo em unidades também COM +1 ciclo de recuperação (como o robô faz) · admin Par/Ímpar também · V10: /api/sala-precisao/dia — todos os sinais do dia (também os da sala de Par/Ímpar, tipo=pi) · V9: filas novas Over 3 / Under 6 (o3) e Over 4 / Under 5 (o4), cada uma no seu tópico · V8: a pausa entre sinais continua depois que o servidor reinicia (deploy) · V7: Sobe/Desce julga o mesmo movimento do contrato da Deriv (entra no tick seguinte e compara com o próximo) · V6: avisa o robô na nuvem (HOOKS) a cada entrada/gale/resultado · V5: Telegram — cada fila no seu tópico do grupo (sinal, gales e resultado na mesma mensagem) + placar no tópico Avisos · V4: grava o preço de cada tick (para conferir na Deriv) + /agora com os últimos sinais e os ticks ao vivo · V3: fila Sobe / Desce (preço de 1 tick) · V2: fila Differs (diferente do dígito que repetiu) · V1: fila Over 2 / Under 7
P = 'sala_pr:'
MERC = ['R_10', 'R_25', 'R_50', 'R_75', 'R_100']
NOME = {'R_10': 'Vol 10', 'R_25': 'Vol 25', 'R_50': 'Vol 50', 'R_75': 'Vol 75', 'R_100': 'Vol 100'}
WS_URLS = [u for u in [os.environ.get('SALA_WS_URL', '').strip(),
                       'wss://api.derivws.com/trading/v1/options/ws/public',
                       'wss://ws.derivws.com/websockets/v3?app_id=1089'] if u]
BRT = timezone(timedelta(hours=-3))
# pagamento medido pelo App ID da Alpha (28/11/2026): lucro de um acerto sobre $1
PAGA = {'ou': 0.337, 'df': 0.053, 'sd': 0.797, 'o3': 0.547, 'o4': 0.83}
PAGA_PI = 0.83   # V11: Par/Ímpar, pagamento medido no App ID (o rodapé antigo usava 95%)
CHANCE = {'ou': .7, 'df': .9, 'sd': .5, 'o3': .6, 'o4': .5}
TIPOS = {'ou': {'nome': 'Over / Under', 'lados': {'OVER 2': (lambda d: d > 2), 'UNDER 7': (lambda d: d < 7)},
                'contra': {'OVER 2': (lambda d: d <= 2), 'UNDER 7': (lambda d: d >= 7)}, 'gtop': 3},
         # SALA-PRECISAO-V2: Differs — o dígito X saiu (confirma) vezes seguidas → "DIFERENTE DE X" no tick seguinte
         'df': {'nome': 'Differs', 'lados': {('DIFERENTE DE %d' % x): (lambda d, x=x: d != x) for x in range(10)},
                'contra': {('DIFERENTE DE %d' % x): (lambda d, x=x: d == x) for x in range(10)}, 'gtop': 2},
         # SALA-PRECISAO-V3: Sobe / Desce — o preço caiu (confirma) ticks seguidos → SOBE no tick seguinte (e o contrário). Empate (= preço igual) perde.
         'sd': {'nome': 'Sobe / Desce', 'campo': 'up', 'lados': {'SOBE': (lambda v: v == 1), 'DESCE': (lambda v: v == 0)},
                'contra': {'SOBE': (lambda v: v == 0), 'DESCE': (lambda v: v == 1)}, 'gtop': 3},
         # SALA-PRECISAO-V9: Over 3 / Under 6 (60%) — 0–3 seguidos → OVER 3 · 6–9 seguidos → UNDER 6 (4 e 5 ganham nos dois)
         'o3': {'nome': 'Over 3 / Under 6', 'lados': {'OVER 3': (lambda d: d > 3), 'UNDER 6': (lambda d: d < 6)},
                'contra': {'OVER 3': (lambda d: d <= 3), 'UNDER 6': (lambda d: d >= 6)}, 'gtop': 3},
         # SALA-PRECISAO-V9: Over 4 / Under 5 (50%) — 0–4 seguidos → OVER 4 · 5–9 seguidos → UNDER 5
         'o4': {'nome': 'Over 4 / Under 5', 'lados': {'OVER 4': (lambda d: d > 4), 'UNDER 5': (lambda d: d < 5)},
                'contra': {'OVER 4': (lambda d: d <= 4), 'UNDER 5': (lambda d: d >= 5)}, 'gtop': 3}}
CFG0 = {'ou': {'gmax': 2, 'confirma': 3, 'pausa': 300, 'mercados': MERC},
        'df': {'gmax': 1, 'confirma': 3, 'pausa': 300, 'mercados': MERC},
        'sd': {'gmax': 3, 'confirma': 4, 'pausa': 300, 'mercados': MERC},
        'o3': {'gmax': 2, 'confirma': 3, 'pausa': 300, 'mercados': MERC},
        'o4': {'gmax': 3, 'confirma': 4, 'pausa': 300, 'mercados': MERC}}
TICKS = {s: deque(maxlen=60) for s in MERC}
HOOKS = []   # V6: funções chamadas com cada evento do sinal (o robô na nuvem escuta aqui)
ULTQ = {}
PIP = {'R_10': 3, 'R_25': 3, 'R_50': 4, 'R_75': 4, 'R_100': 2}
EST = {'pausa': False, 'ws': '', 'ticks': 0, 'con': 0}


def log(*a):
    _log('[SalaPrecisao]', *a)


def hoje_str():
    return datetime.now(BRT).strftime('%Y-%m-%d')


def sim_ciclo(ciclos, r, gmax0=2, C=2):
    """V11: saldo em unidades ($1) de quem segue a sala com gales + ciclos de recuperação (o ciclo perdido é recuperado no sinal seguinte,
    com a mesma conta do robô: entrada = (perda + 1×paga) / paga). C=1 = sem ciclo."""
    tot, perda, cic = 0.0, 0.0, 0
    for c in sorted([x for x in (ciclos or []) if x.get('res') in ('win', 'loss')], key=lambda x: x.get('t') or 0):
        gm = int(c.get('gmax') if c.get('gmax') is not None else gmax0)
        p = int(c.get('passo') or 0)
        st, acc = [], perda
        for i in range(gm + 1):
            s = 1.0 if (i == 0 and acc <= 0) else math.ceil((acc + r) / r * 100 - 1e-6) / 100.0
            st.append(s)
            acc += s
        if c['res'] == 'win':
            tot += st[min(p, gm)] * r - sum(st[:min(p, gm)])
            perda, cic = 0.0, 0
        else:
            tot -= sum(st)
            cic += 1
            perda = acc if cic < C else 0.0   # recupera no próximo sinal (ou desiste depois do último ciclo)
            if cic >= C:
                cic = 0
    return round(tot, 3)


def escada(gmax, r):
    """entradas da recuperação exata para $1 (SG, G1, G2...)"""
    st, perda = [1.0], 1.0
    for _ in range(gmax):
        s = math.ceil((perda + r) / r * 100 - 1e-6) / 100.0
        st.append(s)
        perda += s
    return st


def emite(ev):
    for h in list(HOOKS):
        try:
            h(ev)
        except Exception as e:
            log('hook', e)


class Fila(object):
    """uma fila de sinais (um tipo de contrato)"""

    def __init__(self, sala, tipo):
        self.sala, self.kv, self.tipo = sala, sala.kv, tipo
        self.T = TIPOS[tipo]
        self.k = P + tipo + ':'
        self.st = {'fase': 'busca', 'ate': 0}
        self.runs = {}          # (sym, lado) -> contra seguidos
        self.ult = {}           # sym -> último epoch visto
        self.hoje = None
        try:   # V8: servidor reiniciou (deploy) no meio da pausa: continua a pausa em vez de soltar sinal antes da hora
            sn = self.kv.jget(self.k + 'snap') or {}
            if sn.get('fase') == 'pausa' and float(sn.get('ate') or 0) > time.time():
                self.st = {'fase': 'pausa', 'ate': float(sn['ate']), 'ult': sn.get('ult')}
        except Exception:
            pass

    def cfg(self):
        c = dict(CFG0[self.tipo])
        c.update(self.kv.jget(self.k + 'cfg') or {})
        c['gmax'] = max(0, min(self.T.get('gtop', 3), int(c.get('gmax', 2))))
        c['confirma'] = max(2, min(6, int(c.get('confirma', 3))))
        c['pausa'] = max(30, min(3600, int(c.get('pausa', 300))))
        c['mercados'] = [s for s in (c.get('mercados') or MERC) if s in MERC] or MERC
        return c

    # ---------- registro do dia ----------
    def dia(self):
        d = hoje_str()
        if not self.hoje or self.hoje.get('dia') != d:
            self.hoje = self.kv.jget(self.k + 'dia:' + d) or {'dia': d, 'win': 0, 'loss': 0, 'abort': 0, 'gale': [0, 0, 0, 0], 'un': 0.0, 'ciclos': []}
        return self.hoje

    def salva_dia(self):
        h = self.hoje
        self.kv.jset(self.k + 'dia:' + h['dia'], h, ex=86400 * 31)
        t = h['win'] + h['loss']
        try:   # V13: o resumo já leva o saldo com ciclo e os últimos sinais (a página não precisa mais ler o dia inteiro a cada consulta)
            un2 = sim_ciclo(h['ciclos'], PAGA[self.tipo], CFG0[self.tipo]['gmax'])
        except Exception:
            un2 = None
        ult = [{k: c.get(k) for k in ('t', 'sym', 'lado', 'res', 'passo', 'dig')} for c in (h.get('ciclos') or [])[:15]]
        self.kv.jset(self.k + 'res:' + h['dia'], {'win': h['win'], 'loss': h['loss'], 'abort': h['abort'], 'gale': h['gale'], 'un': h['un'], 'un2': un2, 'ult': ult,
                                                  'pct': round(h['win'] * 100.0 / t, 1) if t else 0.0}, ex=86400 * 400)

    def snap(self):
        s = dict(self.st)
        s['tipo'], s['t'] = self.tipo, int(time.time())
        self.kv.jset(self.k + 'snap', s, ex=600)

    # ---------- motor ----------
    def novo_tick(self, sym, ep, d, up=None, q=None):
        if self.T.get('campo') == 'up':   # V3: Sobe/Desce olha a direção do preço
            if up is None:
                return
            d = up
        c, st, agora = self.cfg(), self.st, time.time()
        if st['fase'] == 'pausa':
            if agora < st['ate']:
                return
            self.st = st = {'fase': 'busca'}
            self.runs = {}
            self.snap()
        if st['fase'] == 'busca':
            if sym not in c['mercados']:
                return
            for lado, contra in self.T['contra'].items():
                n = self.runs.get((sym, lado), 0) + 1 if contra(d) else 0
                self.runs[(sym, lado)] = n
                if n == c['confirma'] - 1:
                    self.st = {'fase': 'atencao', 'sym': sym, 'lado': lado, 't0': int(ep), 'dig': [d], 'pre': [x for x in list(TICKS[sym])[-(c['confirma'] - 1):]]}
                    self.snap()
                    return
            return
        if sym != st.get('sym'):
            return
        if st['fase'] == 'atencao':
            if self.T['contra'][st['lado']](d):
                st.update({'fase': 'entrada', 'passo': 0, 't_conf': int(ep), 'passos': [], 'conf': {'ep': int(ep), 'q': q}})
                if self.T.get('campo') == 'up':
                    st['pula'] = 1   # V7: no Rise/Fall de 1 tick da Deriv, o tick seguinte é o de ENTRADA; o resultado é o movimento do tick depois dele
                st['k'] = '%s:%s:%s' % (self.tipo, sym, int(ep))
                emite({'ev': 'entra', 'tipo': self.tipo, 'k': st['k'], 'g': 0, 'sym': sym, 'lado': st['lado'], 'gmax': c['gmax'], 't': time.time()})
                self.sala.tg.sinal(self.tipo, st, c)
            else:
                h = self.dia()
                h['abort'] += 1
                self.salva_dia()
                self.st = {'fase': 'busca'}
                self.runs = {}
            self.snap()
            return
        if st['fase'] == 'entrada':
            if st.get('pula'):   # V7: tick de entrada do contrato (Sobe/Desce): só guarda, o resultado vem no próximo
                st['pula'], st['ent'] = 0, {'ep': int(ep), 'q': q}
                self.snap()
                return
            g, ok = st['passo'], self.T['lados'][st['lado']](d)
            st['passos'].append({'g': g, 'ep': int(ep), 'd': ({1: '▲', 0: '▼', -1: '='}.get(d, d) if self.T.get('campo') == 'up' else d), 'q': q})
            emite({'ev': 'res', 'tipo': self.tipo, 'k': st.get('k'), 'g': g, 'ok': bool(ok), 'fim': bool(ok or g >= c['gmax']), 'sym': sym, 'd': st['passos'][-1]['d'], 't': time.time()})
            if not ok and g < c['gmax']:
                emite({'ev': 'entra', 'tipo': self.tipo, 'k': st.get('k'), 'g': g + 1, 'sym': sym, 'lado': st['lado'], 'gmax': c['gmax'], 't': time.time()})
            if ok or g >= c['gmax']:
                self.fecha(ok, c)
            else:
                st['passo'] = g + 1
                if self.T.get('campo') == 'up':
                    st['pula'] = 1   # V7: o gale também entra no tick seguinte e é julgado no próximo
                self.sala.tg.sinal(self.tipo, st, c)
                self.snap()

    def fecha(self, ganhou, c):
        st, h = self.st, self.dia()
        p = st['passo']
        stakes = escada(c['gmax'], PAGA[self.tipo])
        if ganhou:
            un = round(stakes[p] * PAGA[self.tipo] - sum(stakes[:p]), 3)
            h['win'] += 1
            h['gale'][p] += 1
        else:
            un = round(-sum(stakes[:p + 1]), 3)
            h['loss'] += 1
        h['un'] = round(h['un'] + un, 3)
        h['ciclos'].insert(0, {'t': st.get('t_conf') or int(time.time()), 'sym': st['sym'], 'lado': st['lado'], 'res': 'win' if ganhou else 'loss',
                               'passo': p, 'dig': [x['d'] for x in st['passos']], 'un': un, 'passos': st['passos'], 'gmax': c['gmax'],
                               'pre': [{'ep': x[0], 'q': x[2] if len(x) > 2 else None} for x in (st.get('pre') or [])], 'conf': st.get('conf')})
        h['ciclos'] = h['ciclos'][:1000]
        self.salva_dia()
        self.st = {'fase': 'pausa', 'ate': time.time() + c['pausa'], 'ult': {'sym': st['sym'], 'lado': st['lado'], 'res': 'win' if ganhou else 'loss', 'passo': p,
                                                                             'dig': [x['d'] for x in st['passos']], 't': int(time.time())}}
        self.snap()
        log('%s %s %s %s' % (self.tipo, st['sym'], st['lado'], ('WIN G%d' % p) if ganhou else 'LOSS'))
        self.sala.tg.sinal(self.tipo, st, c, fim=ganhou, placar={'win': h['win'], 'loss': h['loss']})


# ---------- SALA-PRECISAO-V5: Telegram (grupo com tópicos; usa o mesmo bot da sala de Par/Ímpar) ----------
TG0 = {'chat': -1005963044454, 'top': {'ou': 2, 'df': 3, 'sd': 4, 'av': 5, 'o3': 357, 'o4': 360}, 'link': 'https://t.me/+p6UQTtUJ5wg0YmIx',
       'pagina': 'https://alphadolar.online/sala-precisao.html'}
CAB = {'ou': '⇅ OVER 2 / UNDER 7', 'df': '≠ DIFFERS', 'sd': '↗ SOBE / DESCE', 'o3': '⇅ OVER 3 / UNDER 6', 'o4': '⚖️ OVER 4 / UNDER 5'}
PLACAR_H = ('10:30', '14:30', '18:30', '22:30')
# SALA-PRECISAO-ES-V1: grupo em espanhol (mesmo robo do Telegram), mensagens traduzidas, cada sala no seu tema
TG_ES = {'chat': -1005866131644, 'top': {'av': 2, 'ou': 4, 'o3': 6, 'o4': 8, 'sd': 10, 'df': 12}, 'link': 'https://t.me/+pENhJ2G_8vhmMDUx',
         'pagina': 'https://alphadolar.online/sala-precisao.html?lang=es'}
# SALA-PRECISAO-IMG-V1: banner em cada postagem (sinal / WIN / LOSS), PT e ES; se a foto falhar vai so o texto
IMG_PR = os.environ.get('SALA_PR_IMG', 'https://alphadolar.online/img/precisao/')
IMG_PR_VER = '1'
_FID_PR = {}
ES_TR = [('SOBE / DESCE', 'SUBE / BAJA'), ('SOBE ▲', 'SUBE ▲'), ('DESCE ▼', 'BAJA ▼'), ('SINAL CONFIRMADO', 'SEÑAL CONFIRMADA'),
         ('WIN DE PRIMEIRA (SG)', 'WIN A LA PRIMERA (SG)'), ('ALPHA SINAIS PRECISÃO', 'ALPHA SEÑALES PRECISIÓN'), ('Alpha Sinais Precisão', 'Alpha Señales Precisión'),
         ('🔁 Até ', '🔁 Hasta '), ('sem gale', 'sin martingala'), ('➡️ Faça a entrada agora', '➡️ Entra ahora'), ('📊 Hoje:', '📊 Hoy:'),
         ('PLACAR DE HOJE', 'MARCADOR DE HOY'), ('Índices sintéticos são sorteados: resultado passado não garante o próximo. Use stop.',
          'Los índices sintéticos son aleatorios: un resultado pasado no garantiza el próximo. Usa stop.'), ('🧪 <b>Teste</b>', '🧪 <b>Prueba</b>'),
         ('Se esta mensagem apareceu neste tópico, o robô consegue postar aqui.', 'Si este mensaje apareció en este tema, el robot puede publicar aquí.')]

# ---------- PREC-FIXADA-V1: boas-vindas fixada no topo + lembrete "chegou agora?" (PT e ES) ----------
CHEGOU_H = ('09:00', '13:00', '17:00', '20:00')   # horario de Brasilia; o lembrete anterior e apagado
LINK_DERIV_PR = os.environ.get('SALA_LINK_DERIV', '').strip() or 'https://t.deriv.link?t=2QKC88VGYBTZ'
LINK_LOGIN_PR = os.environ.get('SALA_LINK_CADASTRO', '').strip() or 'https://alphadolar.online/login'
BV_TXT = {'pt': ('👋 <b>BEM-VINDO À ALPHA SINAIS PRECISÃO</b>\n\n'
                 'Sinais ao vivo nos índices Volatility da Deriv, cada sala no seu tópico:\n'
                 '⇅ Over 2 / Under 7 · ⇅ Over 3 / Under 6 · ⚖️ Over 4 / Under 5 · ↗ Sobe / Desce · ≠ Differs\n'
                 '📢 Avisos: placar do dia e recados\n\n'
                 '<b>Como ler o sinal:</b>\n'
                 '🎯 <b>SINAL CONFIRMADO</b> = entre no lado indicado (contrato de 1 tick)\n'
                 '🔁 <b>G1, G2</b> = se perder, faça o gale que aparece na mesma mensagem\n'
                 '✅ <b>WIN</b> / ❌ <b>LOSS</b> = o resultado fica na própria postagem\n\n'
                 '<b>Como começar:</b>\n'
                 '1️⃣ Crie sua conta grátis na <b>Deriv</b> (a corretora)\n'
                 '2️⃣ Entre na <b>Alpha Dolar</b> com a sua conta Deriv\n'
                 '3️⃣ Abra a <b>Sala Precisão</b> e ligue o robô na conta <b>Demo</b>: ele entra no mesmo tick, faz o gale sozinho e roda na nuvem\n\n'
                 '<i>Índices sintéticos são aleatórios: sinal é estatística, não garantia. Comece na Demo e use sempre limite de perda.</i>'),
          'es': ('👋 <b>BIENVENIDO A ALPHA SEÑALES PRECISIÓN</b>\n\n'
                 'Señales en vivo en los índices Volatility de Deriv, cada sala en su tema:\n'
                 '⇅ Over 2 / Under 7 · ⇅ Over 3 / Under 6 · ⚖️ Over 4 / Under 5 · ↗ Sube / Baja · ≠ Differs\n'
                 '📢 Avisos: marcador del día y novedades\n\n'
                 '<b>Cómo leer la señal:</b>\n'
                 '🎯 <b>SEÑAL CONFIRMADA</b> = entra en el lado indicado (contrato de 1 tick)\n'
                 '🔁 <b>G1, G2</b> = si pierdes, haz la martingala que aparece en el mismo mensaje\n'
                 '✅ <b>WIN</b> / ❌ <b>LOSS</b> = el resultado queda en la misma publicación\n\n'
                 '<b>Cómo empezar:</b>\n'
                 '1️⃣ Crea tu cuenta gratis en <b>Deriv</b> (el bróker)\n'
                 '2️⃣ Entra en <b>Alpha Dolar</b> con tu cuenta Deriv\n'
                 '3️⃣ Abre la <b>Sala Precisión</b> y enciende el robot en la cuenta <b>Demo</b>: entra en el mismo tick, hace la martingala solo y funciona en la nube\n\n'
                 '<i>Los índices sintéticos son aleatorios: una señal es estadística, no garantía. Empieza en Demo y usa siempre límite de pérdida.</i>')}
CHG_TXT = {'pt': ('🆕 <b>CHEGOU AGORA NO GRUPO?</b>\n\n'
                  'Cada sala tem o seu tópico. Quando sair um sinal:\n'
                  '🎯 <b>SINAL CONFIRMADO</b> = entre no lado indicado, contrato de 1 tick\n'
                  '🔁 <b>G1, G2</b> = se perder, faça o gale indicado na mesma mensagem\n'
                  '✅ <b>WIN</b> / ❌ <b>LOSS</b> = o resultado aparece na própria postagem\n\n'
                  '🤖 Prefere no automático? O robô da Sala Precisão entra no mesmo tick e roda na nuvem: pode fechar o celular.\n'
                  '👉 Leia a mensagem fixada no topo e comece pela conta <b>Demo</b>.\n'
                  '<i>Não é garantia de resultado. Use sempre limite de perda.</i>'),
           'es': ('🆕 <b>¿ACABAS DE LLEGAR AL GRUPO?</b>\n\n'
                  'Cada sala tiene su tema. Cuando salga una señal:\n'
                  '🎯 <b>SEÑAL CONFIRMADA</b> = entra en el lado indicado, contrato de 1 tick\n'
                  '🔁 <b>G1, G2</b> = si pierdes, haz la martingala indicada en el mismo mensaje\n'
                  '✅ <b>WIN</b> / ❌ <b>LOSS</b> = el resultado aparece en la misma publicación\n\n'
                  '🤖 ¿Prefieres en automático? El robot de la Sala Precisión entra en el mismo tick y funciona en la nube: puedes cerrar el celular.\n'
                  '👉 Lee el mensaje fijado arriba y empieza en la cuenta <b>Demo</b>.\n'
                  '<i>No es garantía de resultado. Usa siempre límite de pérdida.</i>')}


def _bt_guia(c, es):
    lg = LINK_LOGIN_PR + (('&' if '?' in LINK_LOGIN_PR else '?') + 'lang=es' if es else '')
    return {'inline_keyboard': [[{'text': '1️⃣ Crear cuenta gratis en Deriv' if es else '1️⃣ Criar conta grátis na Deriv', 'url': LINK_DERIV_PR}],
                                [{'text': '2️⃣ Entrar en Alpha Dolar' if es else '2️⃣ Entrar na Alpha Dolar', 'url': lg}],
                                [{'text': '3️⃣ Abrir la Sala Precisión (robot)' if es else '3️⃣ Abrir a Sala Precisão (robô)', 'url': c['pagina']}]]}


def es_txt(t):
    for o, n in ES_TR:
        t = t.replace(o, n)
    t = re.sub(r'NO (\d+)º GALE \((G\d+)\)', r'EN LA \1ª MARTINGALA (\2)', t)
    t = re.sub(r'Faça o (G\d+) agora', r'Haz el \1 ahora', t)
    return t


def _foto_pr(lang, nome):
    k = lang + '/' + nome
    return _FID_PR.get(k) or (IMG_PR + k + '.jpg?v=' + IMG_PR_VER)


def _tg_call(metodo, dados):
    try:
        from sala_digitos import _tg_raw
    except Exception:
        from backend.sala_digitos import _tg_raw   # noqa
    return _tg_raw(metodo, dados)


class Tele(object):
    """fila de envio própria (o Telegram nunca atrasa a leitura dos ticks)"""

    def __init__(self, kv):
        self.kv, self.q, self.ids, self.th, self.erro = kv, queue.Queue(maxsize=600), {}, None, ''
        self.ids_es, self.erro_es = {}, ''   # SALA-PRECISAO-ES-V1

    def cfg(self):
        c = dict(TG0)
        x = self.kv.jget(P + 'tg') or {}
        c.update(x)
        c['top'] = dict(TG0['top'], **(x.get('top') or {}))   # V9: tópicos novos entram mesmo com uma config antiga guardada
        return c

    def ligado(self, tipo):
        return self.kv.get(P + tipo + ':tg') != '0'

    def _vai(self, job):
        if self.th is None or not self.th.is_alive():
            self.th = threading.Thread(target=self._roda, daemon=True)
            self.th.start()
        try:
            self.q.put_nowait(job)
        except queue.Full:
            pass

    def _roda(self):
        while not EST['pausa']:
            try:
                job = self.q.get(timeout=5)
            except queue.Empty:
                continue
            try:
                self._faz(job)
            except Exception as e:
                self.erro = str(e)[:200]
                log('telegram', e)

    def cfg_es(self):   # SALA-PRECISAO-ES-V1
        if self.kv.get(P + 'tg_es_off') == '1':
            return None
        c = dict(TG_ES)
        x = self.kv.jget(P + 'tg_es') or {}
        c.update(x)
        c['top'] = dict(TG_ES['top'], **(x.get('top') or {}))
        return c

    def fotos(self):
        return self.kv.get(P + 'tg_img_off') != '1'

    def _faz(self, job):
        self._um(job, self.cfg(), 'pt')
        ce = self.cfg_es()
        if ce:
            try:
                self._um(job, ce, 'es')
            except Exception as e:
                self.erro_es = str(e)[:200]
                log('telegram es', e)

    def _um(self, job, c, lang):   # SALA-PRECISAO-IMG-V1: foto + legenda (ou texto) em um grupo
        es = lang == 'es'
        if job.get('so') and job['so'] != lang:   # PREC-FIXADA-V1
            return
        if job['op'] == 'fixo':
            return self._fixo(job, c, lang)
        ids = self.ids_es if es else self.ids
        tipo, chave = job.get('tipo'), job.get('chave')
        txt = es_txt(job.get('txt') or '') if es else job.get('txt')
        img = job.get('img') if self.fotos() else None
        bt = {'inline_keyboard': [[{'text': '📺 Ver en vivo · Alpha Señales Precisión' if es else '📺 Ver ao vivo · Alpha Sinais Precisão', 'url': c['pagina']}]]}
        def nota(ok, erro):
            if es:
                self.erro_es = '' if ok else erro
            else:
                self.erro = '' if ok else erro
        if job['op'] == 'manda':
            th = c['top'].get(tipo)
            if img:
                d = {'chat_id': c['chat'], 'message_thread_id': th, 'photo': _foto_pr(lang, img), 'caption': txt[:1024], 'parse_mode': 'HTML'}
                if job.get('botao', True):
                    d['reply_markup'] = bt
                ok, erro, j = _tg_call('sendPhoto', d)
                if ok:
                    r = j.get('result') or {}
                    try:
                        _FID_PR[lang + '/' + img] = r['photo'][-1]['file_id']
                    except Exception:
                        pass
                    if chave:
                        ids[chave] = (r.get('message_id'), 'foto')
                    nota(True, '')
                    return
                _FID_PR.pop(lang + '/' + img, None)
                log('telegram foto %s' % lang, erro)
            d = {'chat_id': c['chat'], 'message_thread_id': th, 'text': txt, 'parse_mode': 'HTML', 'disable_web_page_preview': True}
            if job.get('botao', True):
                d['reply_markup'] = bt
            for tent in range(3):
                ok, erro, j = _tg_call('sendMessage', d)
                if ok:
                    if chave:
                        ids[chave] = ((j.get('result') or {}).get('message_id'), 'texto')
                    nota(True, '')
                    break
                nota(False, erro)
                if 'retry after' in str(erro).lower() or 'too many' in str(erro).lower():
                    time.sleep(3 + tent * 3)
                else:
                    break
            if len(ids) > 200:
                for k in list(ids)[:100]:
                    ids.pop(k, None)
        elif job['op'] == 'edita':
            m = ids.get(chave)
            if not m:
                return
            mid, tp = m if isinstance(m, tuple) else (m, 'texto')
            if tp == 'foto':
                ok, erro = False, ''
                if img:
                    ok, erro, j = _tg_call('editMessageMedia', {'chat_id': c['chat'], 'message_id': mid, 'reply_markup': bt,
                                                                'media': {'type': 'photo', 'media': _foto_pr(lang, img), 'caption': txt[:1024], 'parse_mode': 'HTML'}})
                if not ok:
                    ok, erro, j = _tg_call('editMessageCaption', {'chat_id': c['chat'], 'message_id': mid, 'caption': txt[:1024], 'parse_mode': 'HTML', 'reply_markup': bt})
            else:
                ok, erro, j = _tg_call('editMessageText', {'chat_id': c['chat'], 'message_id': mid, 'text': txt, 'parse_mode': 'HTML',
                                                           'disable_web_page_preview': True, 'reply_markup': bt})
            if not ok and 'not modified' not in str(erro):
                nota(False, erro)
                if 'retry after' in str(erro).lower():
                    time.sleep(3)

    @staticmethod
    def texto(tipo, st, c, fim=None):
        lado, ps = st['lado'], st.get('passos') or []
        lf = {'SOBE': 'SOBE ▲', 'DESCE': 'DESCE ▼'}.get(lado, lado)
        hh = datetime.fromtimestamp(st.get('t_conf') or time.time(), BRT).strftime('%H:%M:%S')
        L = []
        if fim is True:
            p = len(ps) - 1
            L.append('✅ <b>WIN %s</b> ✅' % ('DE PRIMEIRA (SG)' if p == 0 else 'NO %dº GALE (G%d)' % (p, p)))
        elif fim is False:
            L.append('❌ <b>LOSS</b> ❌')
        else:
            L.append('🎯 <b>SINAL CONFIRMADO</b>')
        L += ['', '<b>%s · ALPHA SINAIS PRECISÃO</b>' % CAB[tipo], '📊 Mercado: <b>%s</b>' % NOME.get(st['sym'], st['sym']),
              '🎯 Entrada: <b>%s</b> · 1 tick' % lf, '🔁 Até %s' % (('G%d' % c['gmax']) if c['gmax'] else 'sem gale'), '⏰ %s' % hh]
        if ps:
            L.append('')
            for x in ps:
                ok = TIPOS[tipo]['lados'][lado]({'▲': 1, '▼': 0, '=': -1}.get(x['d'], x['d']) if tipo == 'sd' else x['d'])
                L.append('%s: %s → %s %s' % ('SG' if x['g'] == 0 else 'G%d' % x['g'], lf, x['d'], '✅' if ok else '❌'))
        if fim is None:
            g = len(ps)
            L.append('')
            L.append('➡️ Faça %s agora' % ('a entrada' if g == 0 else 'o G%d' % g))
        return '\n'.join(L)

    def sinal(self, tipo, st, c, fim=None, placar=None):
        if not self.ligado(tipo):
            return
        chave = '%s:%s:%s' % (tipo, st.get('t_conf'), st.get('sym'))
        txt = self.texto(tipo, st, c, fim)
        if fim is not None and placar:
            n = placar['win'] + placar['loss']
            txt += '\n\n📊 Hoje: %d WIN · %d LOSS%s' % (placar['win'], placar['loss'], (' · %.1f%%' % (placar['win'] * 100.0 / n)).replace('.', ',') if n else '')
        self._vai({'op': 'manda' if (fim is None and not st.get('passos')) else 'edita', 'tipo': tipo, 'chave': chave, 'txt': txt,
                   'img': '%s-%s' % (tipo, 'sinal' if fim is None else ('win' if fim else 'loss'))})   # SALA-PRECISAO-IMG-V1

    def aviso(self, txt, botao=False):
        self._vai({'op': 'manda', 'tipo': 'av', 'chave': None, 'txt': txt, 'botao': botao})

    def _fixo(self, job, c, lang):   # PREC-FIXADA-V1: posta, apaga a anterior do mesmo tipo e (boas-vindas) fixa no topo
        es, bv = lang == 'es', job.get('qual') == 'bv'
        txt = (BV_TXT if bv else CHG_TXT)['es' if es else 'pt']
        kk = P + ('bv:' if bv else 'chgmid:') + lang
        foto = bv and self.fotos()
        ok, erro, j = False, '', {}
        for th in ([None, c['top'].get('av')] if bv else [c['top'].get('av')]):   # boas-vindas: no Geral (topo do grupo); se nao der, no Avisos
            x = {'chat_id': c['chat'], 'parse_mode': 'HTML', 'reply_markup': _bt_guia(c, es)}
            if th:
                x['message_thread_id'] = th
            if foto:
                y = dict(x, photo=_foto_pr(lang, 'bv'), caption=txt)
                ok, erro, j = _tg_call('sendPhoto', y)
                if ok:
                    try:
                        _FID_PR[lang + '/bv'] = (j.get('result') or {})['photo'][-1]['file_id']
                    except Exception:
                        pass
                else:
                    _FID_PR.pop(lang + '/bv', None)
            if not ok:
                ok, erro, j = _tg_call('sendMessage', dict(x, text=txt, disable_web_page_preview=True))
            if ok:
                break
        if not ok:
            e = 'mensagem fixa: %s' % erro
            if es:
                self.erro_es = e
            else:
                self.erro = e
            return
        mid = (j.get('result') or {}).get('message_id')
        velho = self.kv.get(kk)
        self.kv.set(kk, str(mid))
        if velho and str(velho) != str(mid):
            try:
                if bv:
                    _tg_call('unpinChatMessage', {'chat_id': c['chat'], 'message_id': int(velho)})
                _tg_call('deleteMessage', {'chat_id': c['chat'], 'message_id': int(velho)})
            except Exception:
                pass
        if bv:
            okp, errp, _j = _tg_call('pinChatMessage', {'chat_id': c['chat'], 'message_id': mid, 'disable_notification': True})
            if not okp:
                e = 'fixar a mensagem: %s (o robô precisa ser admin com "Fixar mensagens")' % errp
                if es:
                    self.erro_es = e
                else:
                    self.erro = e

    def guia(self, sala):   # PREC-FIXADA-V1: boas-vindas uma vez em cada grupo + "chegou agora?" nos horarios
        if not any(self.ligado(t) and sala.ligada(t) for t in TIPOS):
            return
        for lang, c in (('pt', self.cfg()), ('es', self.cfg_es())):
            if c and not self.kv.get(P + 'bv:' + lang) and self.kv.setnx(P + 'bvtenta:' + lang, '1', 1800):
                self._vai({'op': 'fixo', 'qual': 'bv', 'so': lang})
        agora = datetime.now(BRT)
        for hm in CHEGOU_H:
            hh, mm = int(hm[:2]), int(hm[3:])
            alvo = agora.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if 0 <= (agora - alvo).total_seconds() < 600 and self.kv.setnx(P + 'chg:' + alvo.strftime('%Y-%m-%d-%H%M'), '1', 86400):
                self._vai({'op': 'fixo', 'qual': 'chg'})

    def placar(self, sala):
        agora = datetime.now(BRT)
        hm = agora.strftime('%H:%M')
        if hm not in PLACAR_H or not any(self.ligado(t) and sala.ligada(t) for t in TIPOS):
            return
        if not self.kv.setnx(P + 'tgpl:' + agora.strftime('%Y-%m-%d ') + hm, '1', 7200):
            return
        L = ['📊 <b>PLACAR DE HOJE · ALPHA SINAIS PRECISÃO</b>', '']
        for t in TIPOS:
            h = self.kv.jget(P + t + ':dia:' + agora.strftime('%Y-%m-%d')) or {}
            n = h.get('win', 0) + h.get('loss', 0)
            if not n:
                continue
            L.append('%s: <b>%d WIN · %d LOSS</b> (%s%%) · %s' % (CAB[t], h['win'], h['loss'], ('%.1f' % (h['win'] * 100.0 / n)).replace('.', ','),
                                                               ' / '.join(str(x) for x in (h.get('gale') or [])[:sala.filas[t].cfg()['gmax'] + 1])))
        if len(L) > 2:
            L += ['', 'Índices sintéticos são sorteados: resultado passado não garante o próximo. Use stop.']
            self.aviso('\n'.join(L), botao=True)


class Sala(object):
    def __init__(self, kv):
        self.kv = kv
        self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
        self.pid = None
        self.lock = threading.Lock()
        self.filas = {t: Fila(self, t) for t in TIPOS}
        self.tg = Tele(kv)

    def ligada(self, tipo='ou'):
        return self.kv.get(P + tipo + ':on') == '1'

    def alguma(self):
        return any(self.ligada(t) for t in TIPOS)

    def sou_lider(self):
        v = self.kv.get(P + 'lider')
        if v == self.eu:
            self.kv.set(P + 'lider', self.eu, ex=20)
            return True
        if v in (None, ''):
            return self.kv.setnx(P + 'lider', self.eu, 20)
        return False

    def garante(self):
        if os.environ.get('SALAS_FORA'):   # SERVICO-SALAS-V1: com SALAS_FORA as salas rodam no servico separado
            return
        if self.pid == os.getpid():
            return
        with self.lock:
            if self.pid == os.getpid():
                return
            self.pid = os.getpid()
            self.eu = '%d-%s' % (os.getpid(), uuid.uuid4().hex[:6])
            threading.Thread(target=self.leitor, daemon=True).start()
            log('%s: leitor no processo %s' % (VERSAO, self.pid))

    def leitor(self):
        import websocket
        idx = 0
        while not EST['pausa'] and self.pid == os.getpid():
            if not self.alguma() or not self.sou_lider():
                time.sleep(5)
                continue
            url = WS_URLS[idx % len(WS_URLS)]
            ws = None
            try:
                ws = websocket.create_connection(url, timeout=15, origin='https://alphadolar.online', header=['User-Agent: Mozilla/5.0 (AlphaSalaPrecisao)'])
                mapa = {}
                for i, s in enumerate(MERC):
                    mapa[i + 1] = s
                    ws.send(json.dumps({'ticks': s, 'subscribe': 1, 'req_id': i + 1}))
                ws.settimeout(10)
                EST['con'], EST['ws'] = time.time(), ''
                ult_ping, sem, ult_lider = time.time(), time.time(), time.time()
                while not EST['pausa']:
                    if time.time() - ult_ping > 25:
                        ws.send('{"ping": 1}')
                        ult_ping = time.time()
                    if time.time() - ult_lider > 8:
                        ult_lider = time.time()
                        if not self.alguma() or not self.sou_lider():
                            break
                        self.kv.set(P + 'hb', str(int(time.time())), ex=60)
                        try:
                            self.tg.placar(self)
                            self.tg.guia(self)   # PREC-FIXADA-V1
                        except Exception as e:
                            log('placar', e)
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
                    ep = int(t.get('epoch') or time.time())
                    T = TICKS[sym]
                    if T and T[-1][0] >= ep:
                        continue
                    dec = int(t.get('pip_size') or PIP.get(sym, 2))
                    q = float(t['quote'])
                    qs = '%.*f' % (dec, q)
                    d = int(qs[-1])
                    q0 = ULTQ.get(sym)
                    ULTQ[sym] = q
                    up = None if q0 is None else (1 if q > q0 else 0 if q < q0 else -1)
                    T.append((ep, d, qs))
                    EST['ticks'] += 1
                    for tipo, f in self.filas.items():
                        if self.ligada(tipo):
                            try:
                                f.novo_tick(sym, ep, d, up, qs)
                            except Exception as e:
                                log('motor', tipo, e)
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


def register_sala_precisao(app):
    from flask import request, jsonify
    kv = KV()
    sala = Sala(kv)

    def solta():
        EST['pausa'] = True
        try:
            if kv.get(P + 'lider') == sala.eu:
                kv.set(P + 'lider', '', ex=1)
        except Exception:
            pass
    atexit.register(solta)

    @app.before_request
    def _spr_garante():
        try:
            if sala.pid == os.getpid() or time.time() - getattr(sala, '_chk', 0) < 10:
                return
            sala._chk = time.time()
            if sala.alguma():
                sala.garante()
        except Exception:
            pass

    def ok_admin():
        s = os.environ.get('ADMIN_SENHA', '')
        return bool(s) and (request.headers.get('X-Admin-Token') or request.args.get('senha', '')) == s

    def negado():
        return jsonify({'ok': False, 'erro': 'sem acesso'}), 401

    def tipo_req():
        t = (request.args.get('tipo') or (request.get_json(silent=True) or {}).get('tipo') or 'ou')
        return t if t in TIPOS else 'ou'

    RES_C = {}

    def resumo(tipo, d):
        r = kv.jget(P + tipo + ':res:' + d)
        if r and r.get('un2') is None and d == hoje_str():   # V13: hoje sem o saldo pronto: calcula no máximo 1 vez por minuto (antes: a cada consulta da página)
            c = RES_C.get(tipo)
            if c and c[1] == d and time.time() - c[0] < 60:
                r['un2'] = c[2]
            else:
                h0 = kv.jget(P + tipo + ':dia:' + d) or {}
                r['un2'] = sim_ciclo(h0.get('ciclos'), PAGA[tipo], CFG0[tipo]['gmax'])
                h0 = None
                RES_C[tipo] = (time.time(), d, r['un2'])
        if r and r.get('un2') is None:   # V11: saldo com +1 ciclo de recuperação
            h0 = kv.jget(P + tipo + ':dia:' + d) or {}
            r['un2'] = sim_ciclo(h0.get('ciclos'), PAGA[tipo], CFG0[tipo]['gmax'])
            if d != hoje_str():
                kv.jset(P + tipo + ':res:' + d, r, ex=86400 * 400)
        if not r:
            h = kv.jget(P + tipo + ':dia:' + d)
            if h:
                t = h['win'] + h['loss']
                r = {'win': h['win'], 'loss': h['loss'], 'abort': h.get('abort', 0), 'gale': h.get('gale', [0, 0, 0, 0]), 'un': h.get('un', 0),
                     'un2': sim_ciclo(h.get('ciclos'), PAGA[tipo], CFG0[tipo]['gmax']), 'pct': round(h['win'] * 100.0 / t, 1) if t else 0.0}
        if r:
            r['dia'] = d
        return r

    @app.route('/api/admin/sala-precisao/status', methods=['GET'])
    def _spr_status():
        if not ok_admin():
            return negado()
        tipo = tipo_req()
        f = sala.filas[tipo]
        h = kv.jget(P + tipo + ':dia:' + hoje_str()) or {'win': 0, 'loss': 0, 'abort': 0, 'gale': [0, 0, 0, 0], 'un': 0.0, 'ciclos': []}
        t = h['win'] + h['loss']
        h['pct'] = round(h['win'] * 100.0 / t, 1) if t else 0.0
        h['un2'] = sim_ciclo(h.get('ciclos'), PAGA[tipo], f.cfg()['gmax'])   # V11
        hb = kv.get(P + 'hb')
        if sala.ligada(tipo):
            sala.garante()
        return jsonify({'ok': True, 'versao': VERSAO, 'tipo': tipo, 'nome': TIPOS[tipo]['nome'], 'ligada': sala.ligada(tipo), 'cfg': f.cfg(),
                        'paga': PAGA[tipo], 'chance': CHANCE[tipo], 'ligadas': {k: sala.ligada(k) for k in TIPOS}, 'snap': kv.jget(P + tipo + ':snap'), 'hoje': h,
                        'motor': bool(hb) and time.time() - float(hb) < 40, 'ws': EST['ws'], 'ticks': EST['ticks'], 'pid': os.getpid()})

    @app.route('/api/admin/sala-precisao/ligar', methods=['POST'])
    def _spr_ligar():
        if not ok_admin():
            return negado()
        tipo = tipo_req()
        kv.set(P + tipo + ':on', '1')
        sala.garante()
        if sala.tg.ligado(tipo):
            sala.tg.aviso('🟢 <b>%s</b> ligada · Alpha Sinais Precisão\nOs sinais saem no tópico %s.' % (CAB[tipo], CAB[tipo]))
        log('%s ligada' % tipo)
        return jsonify({'ok': True, 'ligada': True})

    @app.route('/api/admin/sala-precisao/desligar', methods=['POST'])
    def _spr_desligar():
        if not ok_admin():
            return negado()
        tipo = tipo_req()
        kv.set(P + tipo + ':on', '0')
        if sala.tg.ligado(tipo):
            sala.tg.aviso('⏸ <b>%s</b> pausada por agora · Alpha Sinais Precisão' % CAB[tipo])
        f = sala.filas[tipo]
        f.st, f.runs = {'fase': 'busca'}, {}
        kv.jset(P + tipo + ':snap', {'fase': 'desligada', 't': int(time.time())}, ex=600)
        return jsonify({'ok': True, 'ligada': False})

    @app.route('/api/admin/sala-precisao/config', methods=['POST'])
    def _spr_config():
        if not ok_admin():
            return negado()
        tipo = tipo_req()
        d = (request.get_json(silent=True) or {}).get('cfg') or {}
        c = kv.jget(P + tipo + ':cfg') or {}
        for k in ('gmax', 'confirma', 'pausa'):
            if k in d:
                try:
                    c[k] = int(d[k])
                except Exception:
                    pass
        if isinstance(d.get('mercados'), list):
            c['mercados'] = [s for s in d['mercados'] if s in MERC] or MERC
        kv.jset(P + tipo + ':cfg', c)
        return jsonify({'ok': True, 'cfg': sala.filas[tipo].cfg()})

    def cmp_dia(tp, d):   # V14: o dia em forma curta [t, 'w'/'l', passo, mercado]; dias passados ficam prontos no Redis
        hj = hoje_str()
        ck = P + 'cmp:' + tp + ':' + d
        if d != hj:
            x = kv.jget(ck)
            if x is not None:
                return x
        h = (kv.jget('sala_dig:dia:' + d) if tp == 'pi' else kv.jget(P + tp + ':dia:' + d)) or {}
        L = [[int(c.get('t') or 0), 'w' if c.get('res') == 'win' else 'l', int(c.get('passo') or 0), str(c.get('sym') or '')]
             for c in (h.get('ciclos') or []) if c.get('res') in ('win', 'loss')]
        gm = max([int(c.get('gmax') or 0) for c in (h.get('ciclos') or [])[:50]] + [0])
        h = None
        L.sort(key=lambda z: z[0])
        x = {'L': L, 'gm': gm}
        if d != hj:
            kv.jset(ck, x, ex=86400 * 100)
        return x

    def sim_robo(sinais, r, G, Gr, C, pula, esp_l, comeca):   # V14: o robô com a configuração escolhida (unidades, entrada = 1)
        tot, perda, cic, pul, vl, seq, mx_st, pior, pico = 0.0, 0.0, 0, 0, 0, 0, 0.0, 0.0, 0.0
        por_dia, ciclos_perdidos, perdeu_tudo = {}, 0, 0
        for (t, res, passo, sym, dia) in sinais:
            ganhou_sala = res == 'w'
            if perda > 0 and cic > 0:   # esperando para recuperar
                if pul < pula:
                    pul += 1
                    if not ganhou_sala:
                        vl += 1
                    seq = 0 if ganhou_sala else seq + 1
                    continue
                if esp_l and vl < esp_l:
                    if not ganhou_sala:
                        vl += 1
                    seq = 0 if ganhou_sala else seq + 1
                    continue
            elif comeca and seq < comeca:
                seq = 0 if ganhou_sala else seq + 1
                continue
            gm = G if cic == 0 else Gr
            st, acc = [], perda
            for i in range(gm + 1):
                v = 1.0 if (i == 0 and acc <= 0) else (acc + r) / r
                st.append(v); acc += v
            mx_st = max(mx_st, max(st))
            if ganhou_sala and passo <= gm:
                ganho = st[passo] * r - sum(st[:passo]) - perda
                tot += ganho + perda if perda > 0 else ganho
                d0 = st[passo] * r - sum(st[:passo])
                por_dia[dia] = por_dia.get(dia, 0.0) + d0
                perda, cic, pul, vl = 0.0, 0, 0, 0
            else:
                gasto = sum(st)
                tot -= gasto
                por_dia[dia] = por_dia.get(dia, 0.0) - gasto
                ciclos_perdidos += 1
                if cic + 1 < C:
                    perda, cic, pul, vl = acc, cic + 1, 0, 0
                else:
                    perda, cic, pul, vl = 0.0, 0, 0, 0
                    perdeu_tudo += 1
            seq = 0 if ganhou_sala else seq + 1
            pico = max(pico, tot)
            pior = min(pior, tot - pico)
        return {'unid': round(tot, 2), 'por_dia': {k: round(v, 2) for k, v in por_dia.items()}, 'maior_entrada': round(mx_st, 2),
                'pior_queda': round(pior, 2), 'ciclos_perdidos': ciclos_perdidos, 'perdeu_tudo': perdeu_tudo}

    @app.route('/api/admin/salas/loss-mapa', methods=['GET'])
    def _spr_loss_mapa():   # V14: mapa dos LOSS (horários, dias, LOSS seguidos) + simulação do robô com a configuração escolhida
        if not ok_admin():
            return negado()
        tp = request.args.get('tipo') or 'ou'
        if tp != 'pi' and tp not in TIPOS:
            tp = 'ou'
        def ia(k, d, lo, hi):
            try:
                return max(lo, min(hi, int(request.args.get(k, d))))
            except Exception:
                return d
        n = ia('dias', 7, 1, 60)
        hj = datetime.now(BRT).date()
        dias, sinais, gm0 = [], [], 0
        for i in range(n - 1, -1, -1):
            d = (hj - timedelta(days=i)).strftime('%Y-%m-%d')
            x = cmp_dia(tp, d)
            gm0 = max(gm0, int(x.get('gm') or 0))
            L = x.get('L') or []
            if not L:
                continue
            seq = mx = 0
            runs = []
            for (t, res, passo, sym) in L:
                if res == 'l':
                    seq += 1
                    if seq == 2:
                        runs.append({'t': t, 'n': 2})
                    elif seq > 2:
                        runs[-1]['n'] = seq
                else:
                    seq = 0
                mx = max(mx, seq)
                sinais.append((t, res, passo, sym, d))
            perdas = [{'t': t, 'sym': sym} for (t, res, passo, sym) in L if res == 'l']
            dias.append({'dia': d, 'sinais': len(L), 'loss': len(perdas), 'perdas': perdas, 'max_seguidos': mx, 'seguidos': runs})
        horas = [{'h': h, 'sinais': 0, 'loss': 0} for h in range(24)]
        mapa = {}
        for (t, res, passo, sym, d) in sinais:
            hh = datetime.fromtimestamp(t, BRT).hour
            horas[hh]['sinais'] += 1
            if res == 'l':
                horas[hh]['loss'] += 1
                mapa.setdefault(d, [0] * 24)[hh] += 1
        r = PAGA_PI if tp == 'pi' else PAGA[tp]
        gm = gm0 or (3 if tp == 'pi' else CFG0[tp]['gmax'])
        G = ia('G', gm, 0, gm)
        Gr = ia('Gr', G, 0, gm)
        sim = sim_robo(sinais, r, G, Gr, ia('C', 2, 1, 2), ia('pula', 0, 0, 6), ia('esp', 0, 0, 6), ia('comeca', 0, 0, 6))
        return jsonify({'ok': True, 'tipo': tp, 'dias': dias, 'horas': horas, 'mapa': mapa, 'gmax': gm, 'paga': r, 'sim': sim})

    @app.route('/api/admin/sala-precisao/ciclo-pi', methods=['GET'])
    def _spr_ciclo_pi():   # V11: sala de Par/Ímpar — saldo em unidades com o pagamento real (83%), sem e com +1 ciclo de recuperação
        if not ok_admin():
            return negado()
        try:
            n = max(1, min(90, int(request.args.get('dias', 1))))
        except Exception:
            n = 1
        dia = (request.args.get('dia') or '').strip()
        hj = datetime.now(BRT).date()
        ds = [dia] if re.match(r'^\d{4}-\d{2}-\d{2}$', dia) else [(hj - timedelta(days=i)).strftime('%Y-%m-%d') for i in range(n)]
        sem = com = 0.0
        ns = 0
        hj_s = hj.strftime('%Y-%m-%d')
        for d in ds:
            ck = P + 'cpi:' + d   # V12: dia passado já calculado fica guardado (antes 90 dias eram carregados inteiros a cada clique)
            x = kv.jget(ck) if d != hj_s else None
            if not x:
                h = kv.jget('sala_dig:dia:' + d) or {}
                cc = [{k: c.get(k) for k in ('t', 'res', 'passo', 'gmax')} for c in (h.get('ciclos') or [])]
                h = None
                gm = max([int(c.get('passo') or 0) for c in cc] + [3])
                x = {'sem': sim_ciclo(cc, PAGA_PI, gm, 1), 'com': sim_ciclo(cc, PAGA_PI, gm, 2), 'n': len(cc)}
                cc = None
                if d != hj_s:
                    kv.jset(ck, x, ex=86400 * 100)
            sem += x['sem']
            com += x['com']
            ns += x['n']
        return jsonify({'ok': True, 'dias': ds, 'sinais': ns, 'paga': PAGA_PI, 'sem': round(sem, 2), 'com': round(com, 2)})

    @app.route('/api/admin/sala-precisao/historico', methods=['GET'])
    def _spr_hist():
        if not ok_admin():
            return negado()
        tipo = tipo_req()
        dia = (request.args.get('dia') or '').strip()
        if dia:
            h = kv.jget(P + tipo + ':dia:' + dia) or {'win': 0, 'loss': 0, 'abort': 0, 'gale': [0, 0, 0, 0], 'un': 0.0, 'ciclos': []}
            t = h['win'] + h['loss']
            h['pct'] = round(h['win'] * 100.0 / t, 1) if t else 0.0
            h['un2'] = sim_ciclo(h.get('ciclos'), PAGA[tipo], CFG0[tipo]['gmax'])   # V11
            return jsonify({'ok': True, 'dia': dia, 'hoje': h})
        try:
            n = max(1, min(365, int(request.args.get('dias', 7))))
        except Exception:
            n = 7
        hj = datetime.now(BRT).date()
        dias, tot = [], {'win': 0, 'loss': 0, 'abort': 0, 'gale': [0, 0, 0, 0], 'un': 0.0, 'un2': 0.0}
        for i in range(n):
            r = resumo(tipo, (hj - timedelta(days=i)).strftime('%Y-%m-%d'))
            if not r:
                continue
            dias.append(r)
            for k in ('win', 'loss', 'abort'):
                tot[k] += r.get(k, 0)
            tot['gale'] = [a + b for a, b in zip(tot['gale'], (r.get('gale') or [0, 0, 0, 0]) + [0] * 4)]
            tot['un'] = round(tot['un'] + float(r.get('un') or 0), 3)
            tot['un2'] = round(tot['un2'] + float(r.get('un2') or 0), 3)
        t = tot['win'] + tot['loss']
        tot['pct'] = round(tot['win'] * 100.0 / t, 1) if t else 0.0
        return jsonify({'ok': True, 'dias': dias, 'total': tot, 'n': n})

    @app.route('/api/admin/sala-precisao/analise', methods=['GET'])
    def _spr_analise():
        if not ok_admin():
            return negado()
        tipo = tipo_req()
        try:
            n = max(1, min(90, int(request.args.get('dias', 30))))
        except Exception:
            n = 30
        hj = datetime.now(BRT).date()
        cic = []
        for i in range(n):
            h = kv.jget(P + tipo + ':dia:' + (hj - timedelta(days=i)).strftime('%Y-%m-%d')) or {}
            cic.extend(c for c in (h.get('ciclos') or []) if c.get('res') in ('win', 'loss'))
        cic.sort(key=lambda c: c['t'])
        p = CHANCE.get(tipo, .5)

        def novo():
            return {'sinais': 0, 'win': 0, 'loss': 0, 'sg': 0, 'entradas': 0, 'acertos': 0}

        def soma(b, c):
            b['sinais'] += 1
            b['entradas'] += len(c.get('passos') or []) or int(c.get('passo') or 0) + 1
            if c['res'] == 'win':
                b['win'] += 1
                b['acertos'] += 1
                b['sg'] += 1 if int(c.get('passo') or 0) == 0 else 0
            else:
                b['loss'] += 1

        def fecha(b):
            e = b['entradas']
            b['pct'] = round(b['acertos'] * 100.0 / e, 1) if e else None
            b['margem'] = round(196.0 * (p * (1 - p) / e) ** 0.5, 1) if e else None
            b['pct_sg'] = round(b['sg'] * 100.0 / b['sinais'], 1) if b['sinais'] else None
            b['assert'] = round(b['win'] * 100.0 / b['sinais'], 1) if b['sinais'] else None
            return b

        hora = {('%02d' % k): novo() for k in range(24)}
        depois = {'0': novo(), '1': novo(), '2': novo(), '3+': novo()}
        merc, lado, tot, seq = {}, {}, novo(), 0
        for c in cic:
            soma(hora[datetime.fromtimestamp(c['t'], BRT).strftime('%H')], c)
            soma(depois['3+' if seq >= 3 else str(seq)], c)
            soma(merc.setdefault(str(c.get('sym')), novo()), c)
            soma(lado.setdefault(str(c.get('lado')), novo()), c)
            soma(tot, c)
            seq = seq + 1 if c['res'] == 'loss' else 0
        return jsonify({'ok': True, 'dias': n, 'chance': p, 'total': fecha(tot), 'hora': {k: fecha(v) for k, v in hora.items()},
                        'depois_loss': {k: fecha(v) for k, v in depois.items()}, 'mercado': {k: fecha(v) for k, v in sorted(merc.items())},
                        'lado': {k: fecha(v) for k, v in sorted(lado.items())}})

    @app.route('/api/admin/sala-precisao/telegram', methods=['GET', 'POST'])
    def _spr_tg():   # SALA-PRECISAO-V5
        if not ok_admin():
            return negado()
        if request.method == 'POST':
            d = request.get_json(silent=True) or {}
            tipo, ac = d.get('tipo') if d.get('tipo') in TIPOS else 'ou', d.get('acao')
            if ac in ('liga', 'desliga'):
                kv.set(P + tipo + ':tg', '1' if ac == 'liga' else '0')
            elif ac == 'teste':
                c = sala.tg.cfg()
                ok, erro, j = _tg_call('sendMessage', {'chat_id': c['chat'], 'message_thread_id': c['top'].get(tipo), 'parse_mode': 'HTML',
                                                       'text': '🧪 <b>Teste</b> · %s · Alpha Sinais Precisão\nSe esta mensagem apareceu neste tópico, o robô consegue postar aqui.' % CAB.get(tipo, tipo)})
                ce = sala.tg.cfg_es()   # SALA-PRECISAO-ES-V1
                if ce:
                    ok2, erro2, j2 = _tg_call('sendMessage', {'chat_id': ce['chat'], 'message_thread_id': ce['top'].get(tipo), 'parse_mode': 'HTML',
                                                              'text': es_txt('🧪 <b>Teste</b> · %s · Alpha Sinais Precisão\nSe esta mensagem apareceu neste tópico, o robô consegue postar aqui.' % CAB.get(tipo, tipo)).replace('SOBE / DESCE', 'SUBE / BAJA')})
                    return jsonify({'ok': ok and ok2, 'erro': erro, 'erro_es': erro2})
                return jsonify({'ok': ok, 'erro': erro})
            elif ac in ('es_liga', 'es_desliga'):
                kv.set(P + 'tg_es_off', '0' if ac == 'es_liga' else '1')
            elif ac in ('bv', 'chegou'):   # PREC-FIXADA-V1: reposta e fixa a boas-vindas / manda o lembrete agora (PT e ES)
                sala.tg._vai({'op': 'fixo', 'qual': 'bv' if ac == 'bv' else 'chg'})
            elif ac in ('img_liga', 'img_desliga'):
                kv.set(P + 'tg_img_off', '0' if ac == 'img_liga' else '1')
        c = sala.tg.cfg()
        return jsonify({'ok': True, 'cfg': c, 'tg': {k: sala.tg.ligado(k) for k in TIPOS}, 'erro': sala.tg.erro, 'es': sala.tg.cfg_es(), 'erro_es': sala.tg.erro_es, 'fotos': sala.tg.fotos()})

    DIA_C = {}

    @app.route('/api/sala-precisao/dia', methods=['GET'])
    def _spr_dia():   # SALA-PRECISAO-V10: todos os sinais de hoje (página da Precisão e Sinais VIP de Par/Ímpar)
        tp = request.args.get('tipo') or 'ou'
        if tp != 'pi' and tp not in TIPOS:
            tp = 'ou'
        d = hoje_str()
        c = DIA_C.get(tp)
        if c and time.time() - c[0] < 8 and c[1] == d:
            return jsonify(c[2])
        h = (kv.jget('sala_dig:dia:' + d) if tp == 'pi' else kv.jget(P + tp + ':dia:' + d)) or {}
        cic = [{k: x.get(k) for k in ('t', 'sym', 'lado', 'res', 'passo')} for x in (h.get('ciclos') or []) if x.get('res') in ('win', 'loss')]
        r = {'ok': True, 'tipo': tp, 'dia': d, 'win': h.get('win', 0), 'loss': h.get('loss', 0), 'ciclos': cic}
        DIA_C[tp] = (time.time(), d, r)
        return jsonify(r)

    ULT_C = {}

    @app.route('/api/sala-precisao/agora', methods=['GET'])
    def _spr_agora():
        tipo = tipo_req()
        s = kv.jget(P + tipo + ':snap') or {'fase': 'desligada'}
        if not sala.ligada(tipo):
            s = {'fase': 'desligada'}
        r = resumo(tipo, hoje_str()) or {'win': 0, 'loss': 0, 'gale': [0, 0, 0, 0], 'pct': 0.0}
        ult = r.get('ult')
        if ult is None:   # V13: resumo antigo (sem os últimos sinais): lê o dia no máximo a cada 20 s
            c = ULT_C.get(tipo)
            if c and c[1] == hoje_str() and time.time() - c[0] < 20:
                ult = c[2]
            else:
                h = kv.jget(P + tipo + ':dia:' + hoje_str()) or {}
                ult = [{k: c.get(k) for k in ('t', 'sym', 'lado', 'res', 'passo', 'dig')} for c in (h.get('ciclos') or [])[:15]]
                h = None
                ULT_C[tipo] = (time.time(), hoje_str(), ult)
        return jsonify({'ok': True, 'tipo': tipo, 'nome': TIPOS[tipo]['nome'], 'agora': s, 'placar': {k: r.get(k) for k in ('win', 'loss', 'gale', 'pct', 'abort')},
                        'ult': ult, 'cfg': {k: v for k, v in sala.filas[tipo].cfg().items() if k in ('gmax', 'confirma')}, 'ligadas': {k: sala.ligada(k) for k in TIPOS}})

    if sala.alguma():
        sala.garante()
    log('%s registrada (processo %s)' % (VERSAO, os.getpid()))
    return sala
