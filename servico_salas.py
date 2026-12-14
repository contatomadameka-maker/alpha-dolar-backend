# -*- coding: utf-8 -*-
"""SERVICO-SALAS-V1 — serviço separado no Render só com as salas de sinais e os robôs que seguem sala.

Roda: Sala de Sinais Par/Ímpar (sala_digitos) + robô Sinais VIP na nuvem (nuvem_digitos),
Salas Precisão (sala_precisao) + robô da Precisão (nuvem_precisao) + Alpha Guardião (nuvem_guardiao)
e os avisos no celular desses robôs (push_alpha).
Os outros robôs da nuvem (Prisma, Espectro, Degrau, Ponte, Clique...) ficam no serviço principal: assim uma
conta pesada deles não segura mais o tick das salas.
O site continua falando com o serviço principal: tudo passa pelo Redis (configuração, ligar/desligar, placar).
Start command no Render:
  gunicorn servico_salas:app --bind 0.0.0.0:$PORT --workers 1 --threads 8 --worker-class gthread --timeout 120
"""
import os
import sys
import time
import threading

os.environ.pop('SALAS_FORA', None)   # aqui as salas sempre podem rodar

from flask import Flask, jsonify, request

app = Flask(__name__)
try:
    from flask_cors import CORS
    CORS(app)
except Exception:
    pass

VERSAO = 'SERVICO-SALAS-V1.1'   # V1.1: os ganhos na conta real voltam para o feed publico (tabela feed_ganhos)
INI = time.time()
OK = {}
OBJ = {}


def log(*a):
    try:
        print('[Salas]', *a, flush=True)
    except Exception:
        pass


def reg(nome, fn):
    try:
        r = fn()
        OK[nome] = True
        if r is not None:
            OBJ[nome] = r
        log(nome, 'ok')
    except Exception as e:
        OK[nome] = 'erro: %s' % str(e)[:160]
        log(nome, 'NAO registrou:', e)


# V1.1 FEED-SALAS: os robôs procuram _feed_registrar no app principal; aqui grava direto na mesma tabela do feed (só ganho na conta real)
_FEED_VISTOS = []


def _feed_registrar(deriv_id, nome, bot, mercado, lucro, stake, conta, contract_id=None):
    try:
        if conta != 'real':
            return False
        lucro, stake = round(float(lucro), 2), round(float(stake or 0), 2)
        if lucro <= 0 or lucro > 5000:
            return False
        if contract_id and str(contract_id) in _FEED_VISTOS:
            return False
        if contract_id:
            _FEED_VISTOS.append(str(contract_id))
            del _FEED_VISTOS[:-300]
        row = {'deriv_id': str(deriv_id or '')[:30], 'nome': str(nome or '')[:60], 'bot': str(bot or '')[:40], 'mercado': str(mercado or '')[:40],
               'lucro': lucro, 'stake': stake, 'conta': 'real', 'contract_id': str(contract_id) if contract_id else None}
        cli = OBJ.get('supabase')
        if cli is None:
            from supabase import create_client
            k = os.environ.get('SUPABASE_KEY', '')
            if not k:
                return False
            cli = OBJ['supabase'] = create_client(os.environ.get('SUPABASE_URL', 'https://urlthgicnomfbyklesou.supabase.co'), k)
        cli.table('feed_ganhos').insert(row).execute()
        return True
    except Exception as e:
        log('feed', str(e)[:120])
        return False


try:
    setattr(sys.modules['__main__'], '_feed_registrar', _feed_registrar)
except Exception as _e_feed:
    log('feed: nao consegui ligar', _e_feed)

reg('sala_digitos', lambda: __import__('sala_digitos').register_sala_digitos(app, get_redis=None, parar_antigo=None))
reg('nuvem_digitos', lambda: __import__('nuvem_digitos').register_nuvem_digitos(app))


def _precisao():
    import sala_precisao
    s = sala_precisao.register_sala_precisao(app)
    OBJ['sala_precisao'] = s
    reg('nuvem_precisao', lambda: __import__('nuvem_precisao').register_nuvem_precisao(app, s))
    reg('nuvem_guardiao', lambda: __import__('nuvem_guardiao').register_nuvem_guardiao(app, s))
    return s


reg('sala_precisao', _precisao)
reg('sala_acumulador', lambda: __import__('sala_acumulador').register_sala_acumulador(app))   # SALA-ACU-V1
reg('sala_pico', lambda: __import__('sala_pico').register_sala_pico(app))   # SALA-PICO-V1
reg('push', lambda: __import__('push_alpha').register_push(app))


def _rss():
    try:
        for l in open('/proc/self/status'):
            if l.startswith('VmRSS'):
                return round(int(l.split()[1]) / 1024.0, 1)
    except Exception:
        return None


@app.route('/')
@app.route('/api/health')
def _salas_ok():
    return jsonify({'ok': True, 'servico': 'salas', 'versao': VERSAO, 'no_ar_min': round((time.time() - INI) / 60.0, 1)})


@app.route('/api/salas/status')
def _salas_status():
    s = os.environ.get('ADMIN_SENHA', '')
    if not s or (request.headers.get('X-Admin-Token') or request.args.get('senha', '')) != s:
        return jsonify({'ok': False, 'erro': 'sem acesso'}), 403
    out = {'ok': True, 'versao': VERSAO, 'no_ar_min': round((time.time() - INI) / 60.0, 1), 'memoria_mb': _rss(),
           'threads': threading.active_count(), 'registrados': OK}
    try:
        sd = OBJ.get('sala_digitos')
        if sd is not None:
            import sala_digitos as SD
            out['par_impar'] = {'dono_aqui': bool(sd.rodando), 'ws': dict(sd.ws), 'fase': sd.st.get('fase')}
    except Exception as e:
        out['par_impar'] = 'erro: %s' % e
    try:
        sp = OBJ.get('sala_precisao')
        if sp is not None:
            import sala_precisao as SP
            out['precisao'] = {'lider_aqui': sp.pid == os.getpid() and sp.kv.get(SP.P + 'lider') == sp.eu, 'ws': SP.EST.get('ws'), 'ticks': SP.EST.get('ticks')}
    except Exception as e:
        out['precisao'] = 'erro: %s' % e
    try:
        import nuvem_digitos as ND
        v = sorted(ND.ATRASO['v']) if hasattr(ND, 'ATRASO') else []
        out['atraso_ticks'] = {'n': len(v), 'media': round(sum(v) / len(v), 2) if v else None, 'p90': v[int(len(v) * .9)] if v else None,
                               'max': v[-1] if v else None, 'acima_1s': sum(1 for x in v if x > 1), 'ultimos': (ND.ATRASO.get('ult') or [])[:30]}
    except Exception as e:
        out['atraso_ticks'] = 'erro: %s' % e
    return jsonify(out)


def _acorda():
    """as salas ligam o motor no primeiro pedido que chega; aqui quase não chega pedido: cutuca a cada 15 s"""
    time.sleep(5)
    c = app.test_client()
    while True:
        try:
            c.get('/api/health')
        except Exception as e:
            log('acorda', e)
        time.sleep(15)


threading.Thread(target=_acorda, name='salas-acorda', daemon=True).start()
log(VERSAO, 'pronto · processo', os.getpid())
