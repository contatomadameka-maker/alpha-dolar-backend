# -*- coding: utf-8 -*-
"""ROBOS-RANKING-V1 — robôs mais usados nos últimos 7 dias (para a página Robôs de IA).

Conta, por ferramenta, quantas operações foram gravadas em `operacoes` (demo e real) e quantas contas diferentes operaram.
Só números somados: nenhuma conta, nome ou valor sai na resposta. Guarda o resultado por 10 min.
Rota: GET /api/robos/ranking?dias=7
"""
import os, time, threading
from datetime import datetime, timedelta, timezone

URL = os.environ.get('SUPABASE_URL', 'https://urlthgicnomfbyklesou.supabase.co').rstrip('/')
_CACHE = {}
_LOCK = threading.Lock()


def _chave():
    k = os.environ.get('SUPABASE_KEY', '')
    if not k:
        p = os.path.expanduser('~/.alpha_supabase_key')
        if os.path.exists(p):
            k = open(p).read().strip()
    return k


def calcula(dias):
    import requests
    k = _chave()
    h = {'apikey': k, 'Authorization': 'Bearer ' + k}
    desde = (datetime.now(timezone.utc) - timedelta(days=dias)).strftime('%Y-%m-%dT%H:%M:%S')
    agg, off, lote = {}, 0, 1000
    while off < 200000:
        r = requests.get(URL + '/rest/v1/operacoes', params={'select': 'ferramenta,deriv_id', 'criado_em': 'gte.' + desde, 'order': 'criado_em.desc', 'limit': lote, 'offset': off}, headers=h, timeout=15)
        if r.status_code >= 300:
            raise Exception('supabase %s' % r.status_code)
        L = r.json() or []
        for x in L:
            f = (x.get('ferramenta') or 'manual').strip().lower()
            a = agg.setdefault(f, {'ops': 0, 'contas': set()})
            a['ops'] += 1
            if x.get('deriv_id'):
                a['contas'].add(x['deriv_id'])
        if len(L) < lote:
            break
        off += lote
    rows = [{'f': f, 'ops': a['ops'], 'pessoas': len(a['contas'])} for f, a in agg.items()]
    rows.sort(key=lambda r: (-r['pessoas'], -r['ops']))
    return rows


def register_robos_ranking(app):
    from flask import request, jsonify

    @app.route('/api/robos/ranking', methods=['GET'])
    def _robos_ranking():
        try:
            dias = max(1, min(int(request.args.get('dias', 7)), 30))
        except Exception:
            dias = 7
        c = _CACHE.get(dias)
        if not c or time.time() - c['t'] > 600:
            with _LOCK:
                c = _CACHE.get(dias)
                if not c or time.time() - c['t'] > 600:
                    try:
                        c = {'t': time.time(), 'rows': calcula(dias), 'erro': None}
                    except Exception as e:
                        c = {'t': time.time() - 480, 'rows': (c or {}).get('rows') or [], 'erro': str(e)[:120]}
                    _CACHE[dias] = c
        r = jsonify({'ok': True, 'dias': dias, 'rows': c['rows'], 'erro': c.get('erro'), 'em': int(c['t'])})
        r.headers['Cache-Control'] = 'public, max-age=120'
        return r

    print('[Robos ranking] ROBOS-RANKING-V1 registrada')
