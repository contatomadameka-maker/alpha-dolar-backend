# -*- coding: utf-8 -*-
"""ADMIN-OPERANDO-V1 — "👀 Operando agora" no admin: quem está com robô ligado AGORA e com qual configuração.

- Robôs na nuvem: lê direto de cada robô (nuvem_*.py) quem está ligado, a configuração e a sessão.
- Robôs do navegador: a página do robô manda um "estou rodando" a cada 30 s (js/operando-ping.js) com a conta,
  a configuração que está na tela e o resultado. Some do admin 90 s depois que para de mandar.
Rotas: POST /api/operando/ping  ·  GET /api/admin/operando (X-Admin-Token)
"""
import os, re, sys, json, time, gc, threading

VERSAO = 'ADMIN-OPERANDO-V1'
NAV_TTL = 150
NOMES = {
    'nuvem_acu': ('Sala do Acumulador', '/sala-acumulador.html'), 'nuvem_double': ('Alpha Double', '/bot-double.html'),
    'nuvem_clique': ('Alpha Clique', '/alpha-clique.html'), 'nuvem_clique2': ('Alpha Clique 2.0', '/bot-clique2.html'),
    'nuvem_orbita': ('Alpha Órbita', '/bot-orbita.html'), 'nuvem_visao': ('Alpha Visão', '/bot-visao.html'),
    'nuvem_pulso': ('Alpha Pulso', '/bot-pulso.html'), 'nuvem_auto': ('Alpha Automação', '/bot-automacao.html'),
    'nuvem_digitos': ('Sinais VIP', '/bot-sinais-vip.html'), 'nuvem_precisao': ('Sinais Precisão', '/sala-precisao.html'),
    'nuvem_guardiao': ('Alpha Guardião', '/bot-guardiao.html'), 'nuvem_global': ('Linha Global', '/linha-global.html'),
    'nuvem_prisma': ('Alpha Prisma', '/bot-prisma.html'), 'nuvem_alphadegrau': ('Alpha Degrau', '/bot-degrau.html'),
    'nuvem_ponte': ('Alpha Ponte', '/bot-ponte.html'), 'nuvem_sentinelas': ('Alpha Sentinelas', '/bot-sentinelas.html'),
    'nuvem_espectro': ('Alpha Espectro', '/bot-espectro.html'),
    'nuvem_cacador': ('Alpha Caçador', '/bot-cacador.html'),   # OPERANDO-CACADOR-V1
    'nuvem_iav': ('Alpha IA Avançado', '/bot-ia-avancado.html'),   # OPERANDO-IAV-V1
    'nuvem_ipro': ('Alpha IA Pro', '/bot-ia-pro.html'),   # OPERANDO-IPRO-V1
    'nuvem_turbo': ('Alpha Turbo', '/bot-turbo.html'),   # OPERANDO-TURBO-V1
    'nuvem_stouch': ('Sala do Touch', '/sala-touch.html'), 'nuvem_spico': ('Sala do Pico', '/sala-pico.html'),   # OPERANDO-SALATP-V1
    'nuvem_sniper': ('Alpha Sniper', '/bot-sniper.html'),   # ADMIN-SNIPER-V1
    'nuvem_dgt': ('Alpha Dígitos', '/bot-digitos.html'),   # ADMIN-DGT-V1
}
ROTULO = {   # nomes amigáveis das chaves de configuração mais comuns
    'ent': 'Entrada', 'E': 'Entrada', 'stake': 'Entrada', 'base': 'Entrada', 'gm': 'Gales', 'G': 'Gales', 'gales': 'Gales', 'gmax': 'Gales',
    'meta': 'Meta', 'W': 'Meta', 'stop': 'Stop', 'L': 'Stop', 'deg': 'Degrau', 'D': 'Degrau', 'cic': 'Ciclos de recuperação', 'C': 'Ciclos',
    'gr': 'Gales na recuperação', 'pulo': 'Pular sinais', 'espL': 'Esperar LOSS da sala', 'teto': 'Teto', 'k': 'Esperar (HIT)', 'km': 'Seguidos de',
    'H': 'Entrar após hit', 'Hm': 'Contar no virtual', 'tv': 'Pausa', 'pct': '% da banca', 'modo': 'Modo', 'mk': 'Mercado', 'mercado': 'Mercado',
    'contrato': 'Contrato', 'ct': 'Contrato', 'est': 'Estratégia', 'estrategia': 'Estratégia', 'fx': 'Estratégia do catalogador', 'tipo': 'Conta',
}
FORA = re.compile(r'tok|token|otp|senha|key|^pm$|^_|^G_$|^esp$|^ab$|^J$|^alvo$|^ops|hist|^vh|^an_t|^prox|^sess|^sessao|^aberto|^saldo|^moeda|^conta$|^t_|^erros|^fu$|^ult|^pessoa|^lista|^dg$|^gen|^tipo$', re.I)
_R = {'r': None, 'ok': False}
_MEM = {}
_INST = {'t': 0, 'L': []}
_CLI = {}


def log(*a):
    try:
        print('[Operando]', *a, flush=True)
    except Exception:
        pass


def _redis():
    if _R['ok']:
        return _R['r']
    _R['ok'] = True
    url = os.environ.get('REDIS_URL', '').strip()
    if url:
        try:
            import redis as _m
            _R['r'] = _m.from_url(url, decode_responses=True, socket_timeout=4)
        except Exception as e:
            log('sem Redis', e)
    return _R['r']


def _instancias():
    """os objetos dos robôs na nuvem que já estão rodando neste processo (procura uma vez a cada 10 min)"""
    if _INST['L'] and time.time() - _INST['t'] < 600:
        return _INST['L']
    achados = {}
    try:
        for o in gc.get_objects():
            try:
                cls = type(o)
                mod = getattr(cls, '__module__', '') or ''
                base = mod.split('.')[-1]
                if not base.startswith('nuvem_') or base in achados:
                    continue
                if all(callable(getattr(o, m, None)) for m in ('lista', 'cfg', 'ligado')) and hasattr(o, 'kv'):
                    achados[base] = o
            except Exception:
                continue
    except Exception as e:
        log('instancias', e)
    _INST['t'], _INST['L'] = time.time(), list(achados.items())
    return _INST['L']


def _cliente(conta):
    c = _CLI.get(conta)
    if c and time.time() - c[0] < 1800:
        return c[1]
    nome = ''
    try:
        try:
            from nuvem_digitos import _nop_cliente
        except Exception:
            from backend.nuvem_digitos import _nop_cliente   # noqa
        nome = (_nop_cliente(conta) or {}).get('bot_name') or ''
    except Exception:
        pass
    _CLI[conta] = (time.time(), nome)
    return nome


def _valor(v):
    if isinstance(v, bool):
        return 'sim' if v else 'não'
    if isinstance(v, float):
        return ('%.2f' % v).rstrip('0').rstrip('.') if abs(v) < 1e9 else str(v)
    if isinstance(v, (int, str)):
        return str(v)[:60]
    if isinstance(v, dict):   # ex.: estratégia do catalogador
        partes = [str(v.get(k)) for k in ('c', 'm', 'nome') if v.get(k) not in (None, '', 0)]
        if v.get('seq'):
            partes.append('sequência ' + ' '.join(str(v['seq'])))
        elif v.get('k'):
            partes.append('após %s %s' % (v['k'], 'a favor' if v.get('km') == 'favor' else 'contra'))
        return ' · '.join(partes)[:80] if partes else None
    if isinstance(v, list) and len(v) <= 8 and all(isinstance(x, (int, float, str)) for x in v):
        return ' '.join(str(x) for x in v)[:60]
    return None


def _cfg_lista(u):
    out = []
    for k, v in u.items():
        if FORA.search(str(k)) or k in ('ligado', 'parado', 'fase', 'motivo'):
            continue
        tx = _valor(v)
        if tx is None or tx == '':
            continue
        out.append([ROTULO.get(k, k), tx])
    out.sort(key=lambda x: (0 if x[0] in ROTULO.values() else 1, x[0]))
    return out[:40]


def _sess(u):
    s = u.get('sess') or u.get('sessao') or {}
    if not isinstance(s, dict):
        s = {}
    try:
        pl = float(s.get('pl') or 0)
    except Exception:
        pl = 0.0
    n = s.get('n') if s.get('n') is not None else s.get('ops')
    return {'pl': round(pl, 2), 'n': n, 'w': s.get('w'), 'l': s.get('l')}


def nuvem_agora():
    robos = {}
    for base, o in _instancias():
        nome, url = NOMES.get(base, (base.replace('nuvem_', '').title(), ''))
        try:
            contas = list(o.lista() or [])[:400]
        except Exception:
            continue
        mod = sys.modules.get(type(o).__module__)
        sub = list((getattr(mod, 'ROBOS', None) or {}).keys()) if base == 'nuvem_global' else [None]
        for conta in contas:
            for rb in sub:
                try:
                    on = o.ligado(conta, rb) if rb else o.ligado(conta)
                    if not on:
                        continue
                    u = (o.cfg(conta, rb) if rb else o.cfg(conta)) or {}
                    if not isinstance(u, dict):
                        u = getattr(u, '__dict__', {}) or {}
                except Exception:
                    continue
                tp = str(u.get('tipo') or u.get('tipo_conta') or u.get('conta_tipo') or ('real' if str(conta).startswith(('ROT', 'CR', 'MF')) else 'demo')).lower()
                r = robos.setdefault(base + (':' + rb if rb else ''), {'id': base + (':' + rb if rb else ''), 'nome': nome + (' · ' + rb if rb else ''), 'url': url, 'onde': 'nuvem', 'pessoas': []})
                r['pessoas'].append({'conta': conta, 'real': tp == 'real', 'cliente': _cliente(conta), 'desde': u.get('t_lig'), 'fase': str(u.get('fase') or '')[:120],
                                     'sess': _sess(u), 'cfg': _cfg_lista(u)})
    return robos


# ---------- robôs do navegador ----------
def _nav_grava(chave, item):
    r = _redis()
    if r is not None:
        try:
            r.hset('oper:nav', chave, json.dumps(item))
            return
        except Exception:
            pass
    _MEM[chave] = item


def _nav_le():
    agora, out, velhas = time.time(), [], []
    r = _redis()
    dados = {}
    if r is not None:
        try:
            dados = r.hgetall('oper:nav') or {}
        except Exception:
            dados = {}
    else:
        dados = {k: json.dumps(v) for k, v in _MEM.items()}
    for k, v in dados.items():
        try:
            x = json.loads(v)
        except Exception:
            velhas.append(k)
            continue
        if agora - float(x.get('t') or 0) > NAV_TTL:
            velhas.append(k)
            continue
        out.append(x)
    if velhas:
        try:
            if r is not None:
                r.hdel('oper:nav', *velhas)
            else:
                for k in velhas:
                    _MEM.pop(k, None)
        except Exception:
            pass
    return out


def register_admin_operando(app):
    from flask import request, jsonify

    def ok_admin():
        s = os.environ.get('ADMIN_SENHA', '')
        return bool(s) and (request.headers.get('X-Admin-Token') or request.args.get('senha', '')) == s

    @app.route('/api/operando/ping', methods=['POST', 'OPTIONS'])
    def _oper_ping():
        if request.method == 'OPTIONS':
            return ('', 204)
        d = request.get_json(silent=True) or {}
        conta = str(d.get('conta') or '')
        pag = str(d.get('pag') or '')
        if not re.match(r'^[A-Za-z]{2,5}\d{3,14}$', conta) or not re.match(r'^/[A-Za-z0-9_./-]{1,80}$', pag):
            return jsonify({'ok': False}), 400
        cfg = []
        for x in (d.get('cfg') or [])[:40]:
            try:
                a, b = str(x[0])[:60].strip(), str(x[1])[:80].strip()
                if a and b and not re.search(r'token|senha|e-?mail|password', a, re.I):
                    cfg.append([a, b])
            except Exception:
                pass
        s = d.get('sess') or {}
        try:
            pl = round(float(s.get('pl')), 2) if s.get('pl') is not None else None
        except Exception:
            pl = None
        item = {'t': time.time(), 'conta': conta, 'pag': pag, 'nome': str(d.get('nome') or '')[:50], 'real': bool(d.get('real')),
                'cfg': cfg, 'sess': {'pl': pl, 'n': s.get('n'), 'w': s.get('w'), 'l': s.get('l')}, 'desde': d.get('desde'), 'fase': str(d.get('fase') or '')[:120]}
        _nav_grava(conta + '|' + pag, item)
        return jsonify({'ok': True})

    @app.route('/api/admin/operando', methods=['GET'])
    def _oper_admin():
        if not ok_admin():
            return jsonify({'ok': False, 'erro': 'sem acesso'}), 401
        robos = nuvem_agora()
        urls_nuvem = {}
        for r in robos.values():
            for p in r['pessoas']:
                urls_nuvem.setdefault(r['url'], set()).add(p['conta'])
        for x in _nav_le():
            if x['conta'] in urls_nuvem.get(x['pag'], set()):
                continue   # a página do robô na nuvem também manda o ping: já aparece como nuvem
            k = 'nav:' + x['pag']
            r = robos.setdefault(k, {'id': k, 'nome': x.get('nome') or x['pag'], 'url': x['pag'], 'onde': 'navegador', 'pessoas': []})
            r['pessoas'].append({'conta': x['conta'], 'real': x.get('real'), 'cliente': _cliente(x['conta']), 'desde': x.get('desde'), 'fase': x.get('fase'),
                                 'sess': x.get('sess') or {}, 'cfg': x.get('cfg') or [], 'visto': int(time.time() - float(x.get('t') or 0))})
        L = sorted(robos.values(), key=lambda r: (-len(r['pessoas']), r['nome']))
        res = jsonify({'ok': True, 'v': VERSAO, 'robos': L, 'total': sum(len(r['pessoas']) for r in L), 't': time.time()})
        res.headers['Cache-Control'] = 'no-store'
        return res

    log('%s registrado' % VERSAO)
