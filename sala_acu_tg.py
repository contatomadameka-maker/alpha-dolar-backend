# -*- coding: utf-8 -*-
"""SALA-ACU-TG-V1 — Telegram da Sala do Acumulador (Alpha Colheita).

- Cada sinal da sala vira uma postagem com banner (ENTRAR AGORA / GALE 1 / GALE 2) e o valor da entrada por $1.
  Quando o sinal termina, a MESMA postagem é editada para COLHIDO (WIN) ou TOCOU A PAREDE (LOSS).
- Mensagem fixada no topo (boas-vindas + como começar, com botões).
- Placar do dia 4x (10:30, 14:30, 18:30, 22:30 de Brasília) e "como funciona" 4x (09:00, 13:00, 17:00, 20:30; apaga o anterior).
- Usa o mesmo robô do Telegram das outras salas (sala_digitos._tg_raw). Fila própria: o Telegram nunca atrasa os ticks.
- O chat do grupo fica no Redis (sala_acu:tg). Rotas de admin (X-Admin-Token = ADMIN_SENHA):
    GET  /api/admin/sala-acu/telegram?acao=status|descobrir
    POST /api/admin/sala-acu/telegram {acao: chat|teste|fixar|placar|guia|liga|desliga, chat?}
"""
import os, json, time, threading, queue
from datetime import datetime, timezone, timedelta

try:
    import sala_acumulador as SA
except Exception:   # noqa
    from backend import sala_acumulador as SA   # noqa

VERSAO = 'SALA-ACU-TG-V1'
P = 'sala_acu:'
BRT = timezone(timedelta(hours=-3))
LINK = 'https://t.me/+L2KWWwhEcrIxMTMx'
PAGINA = 'https://alphadolar.online/sala-acumulador.html'
NOME = 'Alpha Colheita'
IMG = os.environ.get('SALA_ACU_IMG', 'https://alphadolar.online/img/acu/')
IMG_VER = '1'
LINK_DERIV = os.environ.get('SALA_LINK_DERIV', '').strip() or 'https://t.deriv.link?t=2QKC88VGYBTZ'
LINK_LOGIN = os.environ.get('SALA_LINK_CADASTRO', '').strip() or 'https://alphadolar.online/login'
PLACAR_H = ('10:30', '14:30', '18:30', '22:30')
GUIA_H = ('09:00', '13:00', '17:00', '20:30')
AVISO = '<i>Índices sintéticos são aleatórios: resultado passado não garante o próximo. Comece na Demo e use stop.</i>'
EST = {'env': 0, 'erro': '', 'ult': None}


_UMA = set()


def _uma(kv, k, ttl):   # True só na primeira vez (entre todos os processos, pelo Redis)
    r = getattr(kv, '_r', None)
    if r is not None:
        try:
            return bool(r.set(k, '1', nx=True, ex=ttl))
        except Exception:
            pass
    if k in _UMA:
        return False
    _UMA.add(k)
    return True


def log(*a):
    try:
        print('[SalaAcuTG]', *a, flush=True)
    except Exception:
        pass


def _tg(metodo, dados):
    try:
        from sala_digitos import _tg_raw
    except Exception:
        from backend.sala_digitos import _tg_raw   # noqa
    return _tg_raw(metodo, dados)


def d2(v):
    return ('$%.2f' % float(v)).replace('.', ',')


def tp_de(st):   # take profit (para a Deriv vender no 5º tick), arredondado para baixo
    import math
    return math.floor(st * SA.ganho() * 0.97 * 100 + 1e-6) / 100.0


def bt_sala():
    return {'inline_keyboard': [[{'text': '🤖 Robô no mesmo tick · abrir a sala', 'url': PAGINA}]]}


def bt_guia():
    return {'inline_keyboard': [[{'text': '1️⃣ Criar conta grátis na Deriv', 'url': LINK_DERIV}],
                                [{'text': '2️⃣ Entrar na Alpha Dolar', 'url': LINK_LOGIN}],
                                [{'text': '3️⃣ Abrir a sala e ligar o robô (Demo)', 'url': PAGINA}]]}


def txt_fixo():
    st = SA.stakes()
    return ('🌾 <b>BEM-VINDO À ALPHA COLHEITA · SALA DO ACUMULADOR</b>\n\n'
            'Sinais ao vivo de <b>Accumulators 3%</b> no <b>Volatility 25 (1s)</b> da Deriv.\n'
            'A sala só dá sinal com o mercado <b>calmo</b> e colhe em <b>5 ticks</b>.\n\n'
            '<b>Como ler o sinal:</b>\n'
            '🚨 <b>ENTRAR AGORA</b> = compre Accumulator 3% com take profit de <b>$0,15 por $1</b>\n'
            '🔁 <b>GALE 1 / GALE 2</b> = tocou a parede: entre com o valor da mensagem (por $1 de base: __G1__ · __G2__)\n'
            '✅ <b>COLHIDO</b> / ❌ <b>TOCOU A PAREDE</b> = o resultado aparece na própria postagem\n\n'
            '<b>Como começar:</b>\n'
            '1️⃣ Crie sua conta grátis na <b>Deriv</b>\n'
            '2️⃣ Entre na <b>Alpha Dolar</b> com a sua conta Deriv\n'
            '3️⃣ Abra a sala e ligue o <b>robô na nuvem</b> na conta <b>Demo</b>: ele entra no mesmo tick do sinal, faz o gale sozinho e você pode fechar o celular\n\n'
            '⚠️ Cada WIN paga pouco (cerca de 15% da entrada) e um ciclo perdido leva todas as entradas dele. '
            'Quem entra na mão, depois de ver a mensagem, pega outros ticks. ' + AVISO).replace('__G1__', d2(st[1]) if len(st) > 1 else '—').replace('__G2__', d2(st[2]) if len(st) > 2 else '—')


def txt_guia():
    return ('📘 <b>COMO FUNCIONA A ALPHA COLHEITA</b>\n\n'
            '• Contrato: <b>Accumulators</b>, crescimento <b>3%</b>, <b>Volatility 25 (1s)</b>\n'
            '• A cada tick o valor cresce 3%. Se o preço andar demais num tick (<b>tocar a parede</b>), perde a entrada\n'
            '• A sala espera o mercado ficar calmo, manda <b>ENTRAR AGORA</b> e colhe em 5 ticks (take profit $0,15 por $1)\n'
            '• Perdeu? Vem o <b>GALE 1</b> e depois o <b>GALE 2</b>. WIN em qualquer um fecha o ciclo\n\n'
            '🤖 <b>Robô na nuvem:</b> entra no mesmo tick do sinal, com meta, stop, trava de degrau, teto e recuperação configurável. Liga uma vez e pode fechar o celular.\n'
            '👉 Leia a mensagem fixada e comece pela conta <b>Demo</b>.\n' + AVISO)


def txt_placar(p):
    cw = p.get('cw') or []
    sg = p.get('sem_gale') or {}
    R = float(p.get('R') or 0)
    return ('📊 <b>PLACAR DE HOJE · ALPHA COLHEITA</b>\n\n'
            'Ciclos: <b>%d</b> · ✅ %d · ❌ %d%s\n'
            'WIN %s\n'
            'Com <b>$1</b> de base: <b>%s%s</b> com gale · %s%s só a entrada\n\n%s') % (
        p.get('ciclos') or 0, (p.get('ciclos') or 0) - (p.get('cl') or 0), p.get('cl') or 0,
        (' (%s%% de acerto)' % str(p.get('acerto_ciclo')).replace('.', ',')) if p.get('acerto_ciclo') is not None else '',
        ' · '.join('%d %s' % (x, 'na entrada' if i == 0 else 'no G%d' % i) for i, x in enumerate(cw)),
        '+' if R >= 0 else '−', d2(abs(R)), '+' if float(sg.get('R') or 0) >= 0 else '−', d2(abs(float(sg.get('R') or 0))), AVISO)


class TG(object):
    def __init__(self, kv):
        self.kv, self.q, self.ids, self.fid, self.th = kv, queue.Queue(maxsize=300), {}, {}, None

    def cfg(self):
        c = {'chat': None, 'link': LINK, 'on': True}
        c.update(self.kv.jget(P + 'tg') or {})
        return c

    def salva(self, c):
        self.kv.jset(P + 'tg', c)

    # ---------- ganchos da sala (rodam no tick: só põem na fila) ----------
    def on_sinal(self, s):
        self._vai({'op': 'sinal', 's': s})

    def on_res(self, r):
        self._vai({'op': 'res', 'r': r})

    def _vai(self, job):
        if self.th is None or not self.th.is_alive():
            self.th = threading.Thread(target=self._roda, name='sala-acu-tg', daemon=True)
            self.th.start()
        try:
            self.q.put_nowait(job)
        except queue.Full:
            pass

    def _roda(self):
        ult_ag = 0
        while True:
            try:
                job = self.q.get(timeout=20)
            except queue.Empty:
                job = None
            try:
                if job:
                    self._faz(job)
                if time.time() - ult_ag > 20:
                    ult_ag = time.time()
                    self._agenda()
            except Exception as e:
                EST['erro'] = str(e)[:200]
                log('erro', e)

    # ---------- envio ----------
    def _foto(self, nome):
        return self.fid.get(nome) or (IMG + nome + '.jpg?v=' + IMG_VER)

    def _guarda(self, nome, j):
        try:
            self.fid[nome] = j['result']['photo'][-1]['file_id']
        except Exception:
            pass

    def posta(self, c, txt, img=None, bt=None, avisa=True):
        d = {'chat_id': c['chat'], 'parse_mode': 'HTML'}
        if bt:
            d['reply_markup'] = bt
        if not avisa:
            d['disable_notification'] = True
        if img:
            x = dict(d, photo=self._foto(img), caption=txt[:1024])
            ok, erro, j = _tg('sendPhoto', x)
            if ok:
                self._guarda(img, j)
                EST['env'] += 1
                return (j.get('result') or {}).get('message_id'), 'foto', ''
            self.fid.pop(img, None)
            log('foto falhou, vai texto:', erro)
        ok, erro, j = _tg('sendMessage', dict(d, text=txt, disable_web_page_preview=True))
        if ok:
            EST['env'] += 1
            return (j.get('result') or {}).get('message_id'), 'texto', ''
        EST['erro'] = erro[:200]
        return None, None, erro

    def edita(self, c, mid, tipo, txt, img, bt):
        if tipo == 'foto' and img:
            ok, erro, j = _tg('editMessageMedia', {'chat_id': c['chat'], 'message_id': mid, 'reply_markup': bt,
                                                   'media': {'type': 'photo', 'media': self._foto(img), 'caption': txt[:1024], 'parse_mode': 'HTML'}})
            if ok:
                return True
            ok, erro, j = _tg('editMessageCaption', {'chat_id': c['chat'], 'message_id': mid, 'caption': txt[:1024], 'parse_mode': 'HTML', 'reply_markup': bt})
            return ok
        ok, erro, j = _tg('editMessageText', {'chat_id': c['chat'], 'message_id': mid, 'text': txt, 'parse_mode': 'HTML', 'reply_markup': bt, 'disable_web_page_preview': True})
        return ok

    def _faz(self, job):
        c = self.cfg()
        if not c.get('chat') or not c.get('on'):
            return
        op = job['op']
        if op == 'sinal':
            s = job['s']
            lv = int(s.get('lvl') or 0)
            st = SA.stakes()
            k = st[min(lv, len(st) - 1)]
            txt = ('🚨 <b>ENTRAR AGORA%s</b>\n'
                   '🌾 %s · Accumulator <b>3%%</b> · <b>%s</b>\n'
                   '💵 Entrada: <b>%s</b> para cada $1 de base\n'
                   '🎯 Take profit: <b>%s</b> para cada $1 de base · colhe em %d ticks\n'
                   '⚡ Vale só para agora: quem entra depois pega outros ticks') % (
                ' · GALE %d' % lv if lv else '', NOME, SA.NOMES.get(s.get('mk') or SA.MK, SA.MK), d2(k), d2(tp_de(k)), int(s.get('N') or SA.N))
            mid, tipo, erro = self.posta(c, txt, 'g%d' % lv if lv else 'sinal', bt_sala())
            if mid:
                self.ids[s['id']] = (mid, tipo, txt)
                if len(self.ids) > 200:
                    for kk in list(self.ids)[:80]:
                        self.ids.pop(kk, None)
        elif op == 'res':
            r = job['r']
            x = self.ids.pop(r.get('id'), None)
            if not x:
                return
            mid, tipo, txt0 = x
            lv = int(r.get('lvl') or 0)
            try:
                p = SA.placar(self.kv.jget(P + 'dia:' + SA.hoje(), []) or [])
                hj = '\n📊 Hoje: ✅ %d · ❌ %d ciclos' % ((p.get('ciclos') or 0) - (p.get('cl') or 0), p.get('cl') or 0)
            except Exception:
                hj = ''
            if r.get('win'):
                cab = '✅ <b>COLHIDO%s</b> em %d ticks · WIN' % (' NO GALE %d' % lv if lv else '', int(r.get('n') or SA.N))
                img = 'win'
            else:
                cab = '❌ <b>TOCOU A PAREDE</b> no tick %d · LOSS%s' % (int(r.get('n') or 0), (' · ciclo perdido' if r.get('fim') else ' · vem o GALE %d' % (lv + 1)))
                img = 'loss'
            linhas = txt0.split('\n')
            txt = cab + '\n' + '\n'.join(linhas[1:4]) + hj
            self.edita(c, mid, tipo, txt, img, bt_sala())
        elif op == 'fixo':
            self.fixa(c)
        elif op == 'placar':
            self.placar(c, job.get('forca'))
        elif op == 'guia':
            self.guia(c)
        elif op == 'teste':
            mid, tipo, erro = self.posta(c, '🧪 <b>Teste</b> · Se esta mensagem apareceu, o robô consegue postar no grupo da ' + NOME + '.', 'sinal', bt_sala(), avisa=False)
            EST['ult'] = {'teste': bool(mid), 'erro': erro}

    def fixa(self, c):
        mid, tipo, erro = self.posta(c, txt_fixo(), 'guia', bt_guia(), avisa=False)
        if not mid:
            EST['ult'] = {'fixo': False, 'erro': erro}
            return
        velho = self.kv.get(P + 'tg:fixo')
        if velho:
            _tg('unpinChatMessage', {'chat_id': c['chat'], 'message_id': int(velho)})
            _tg('deleteMessage', {'chat_id': c['chat'], 'message_id': int(velho)})
        ok, erro, j = _tg('pinChatMessage', {'chat_id': c['chat'], 'message_id': mid, 'disable_notification': True})
        self.kv.set(P + 'tg:fixo', str(mid))
        EST['ult'] = {'fixo': True, 'fixou': ok, 'erro': erro}

    def placar(self, c, forca=False):
        L = self.kv.jget(P + 'dia:' + SA.hoje(), []) or []
        p = SA.placar(L)
        if not p.get('ciclos') and not forca:
            return
        self.posta(c, txt_placar(p), 'placar', bt_sala())

    def guia(self, c):
        mid, tipo, erro = self.posta(c, txt_guia(), 'guia', bt_guia(), avisa=False)
        if mid:
            velho = self.kv.get(P + 'tg:guia')
            if velho:
                _tg('deleteMessage', {'chat_id': c['chat'], 'message_id': int(velho)})
            self.kv.set(P + 'tg:guia', str(mid))

    def _agenda(self):
        c = self.cfg()
        if not c.get('chat') or not c.get('on'):
            return
        agora = datetime.now(BRT)
        hm, dia = agora.strftime('%H:%M'), agora.strftime('%Y-%m-%d')
        for lista, op in ((PLACAR_H, 'placar'), (GUIA_H, 'guia')):
            for h in lista:
                h0 = datetime.strptime(dia + ' ' + h, '%Y-%m-%d %H:%M').replace(tzinfo=BRT)
                if 0 <= (agora - h0).total_seconds() < 600 and _uma(self.kv, P + 'tg:%s:%s:%s' % (op, dia, h), 86400 * 2):
                    getattr(self, op)(c)
        if not self.kv.get(P + 'tg:fixo') and _uma(self.kv, P + 'tg:fixo_auto', 3600):
            self.fixa(c)


def register_sala_acu_tg(app):
    from flask import request, jsonify
    kv = SA.KV()
    tg = TG(kv)
    if tg.on_sinal not in SA.OUVINTES:
        SA.OUVINTES.append(tg.on_sinal)
    if isinstance(getattr(SA, 'OUVINTES_RES', None), list) and tg.on_res not in SA.OUVINTES_RES:
        SA.OUVINTES_RES.append(tg.on_res)

    def admin_ok():
        s = os.environ.get('ADMIN_SENHA', '')
        return bool(s) and (request.headers.get('X-Admin-Token') or request.args.get('senha', '')) == s

    @app.route('/api/admin/sala-acu/telegram', methods=['GET', 'POST'])
    def _sacu_tg():
        if not admin_ok():
            return jsonify({'ok': False, 'erro': 'sem acesso'}), 403
        d = request.get_json(silent=True) or {}
        acao = (d.get('acao') or request.args.get('acao') or 'status').strip()
        c = tg.cfg()
        if acao == 'status':
            ok, erro, j = _tg('getMe', {})
            return jsonify({'ok': True, 'versao': VERSAO, 'cfg': c, 'robo': (j.get('result') or {}).get('username') if ok else None, 'erro_robo': erro,
                            'est': EST, 'fixo': kv.get(P + 'tg:fixo')})
        if acao == 'descobrir':   # lê as mensagens pendentes do robô SEM marcar como lidas
            off = 0
            try:
                off = int(kv.get('sala_dig:tgoff') or 0)
            except Exception:
                pass
            ok, erro, j = _tg('getUpdates', {'offset': off, 'timeout': 0, 'allowed_updates': ['message', 'my_chat_member']})
            vistos = {}
            for u in (j.get('result') or []) if ok else []:
                for k in ('message', 'my_chat_member'):
                    ch = (u.get(k) or {}).get('chat') or {}
                    if ch.get('type') in ('group', 'supergroup') and ch.get('id'):
                        vistos[str(ch['id'])] = {'id': ch['id'], 'titulo': ch.get('title'), 'tipo': ch.get('type')}
            return jsonify({'ok': ok, 'erro': erro, 'grupos': list(vistos.values())})
        if acao == 'chat':
            try:
                chat = int(d.get('chat'))
            except Exception:
                return jsonify({'ok': False, 'erro': 'chat inválido'}), 400
            ok, erro, j = _tg('getChat', {'chat_id': chat})
            if not ok:
                return jsonify({'ok': False, 'erro': 'o robô não acessa esse grupo: ' + erro}), 400
            c['chat'] = chat
            c['titulo'] = (j.get('result') or {}).get('title')
            tg.salva(c)
            return jsonify({'ok': True, 'cfg': c})
        if acao in ('liga', 'desliga'):
            c['on'] = acao == 'liga'
            tg.salva(c)
            return jsonify({'ok': True, 'cfg': c})
        if acao in ('teste', 'fixar', 'placar', 'guia'):
            if not c.get('chat'):
                return jsonify({'ok': False, 'erro': 'grupo ainda não configurado'}), 400
            if acao == 'fixar':
                tg._vai({'op': 'fixo'})
            elif acao == 'placar':
                tg._vai({'op': 'placar', 'forca': True})
            else:
                tg._vai({'op': acao})
            time.sleep(4)
            return jsonify({'ok': True, 'est': EST})
        return jsonify({'ok': False, 'erro': 'ação desconhecida'}), 400

    log('%s registrada' % VERSAO)
    return tg
