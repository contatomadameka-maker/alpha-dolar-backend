# -*- coding: utf-8 -*-
"""SYNC-CONTA-V1 — configurações e estratégias dos robôs guardadas na conta (login Deriv), para abrir iguais no PC e no celular.
A página manda o token da Deriv; o servidor descobre o login (a menor conta do token) e guarda as chaves de configuração dele.
Rotas: POST /api/sync-conta/ler {token} · POST /api/sync-conta/grava {token, itens: {chave: {v: texto|null, t: ms}}}
"""
import re, time, json, hashlib, threading

VERSAO = 'SYNC-CONTA-V1'
P = 'sync_conta:'
CHAVE_OK = re.compile(r'(cfg|_cf$|ests|estrat|config|catal)', re.I)
CHAVE_NAO = re.compile(r'(token|pkce|account|conta_|otp|senha|session|bearer|admin|an_tok|login|auth|cookie)', re.I)
MAX_V, MAX_K, MAX_TOT = 60000, 120, 800000


def chave_ok(k):
    k = str(k or '')
    return 0 < len(k) <= 80 and bool(CHAVE_OK.search(k)) and not CHAVE_NAO.search(k)


def register_sync_conta(app):
    from flask import request, jsonify
    try:
        from nuvem_digitos import KV, contas_do_token
    except Exception:
        from backend.nuvem_digitos import KV, contas_do_token   # noqa
    kv = KV()
    cache, lock = {}, threading.Lock()

    def pessoa(tok):
        tok = str(tok or '').strip()
        if not tok or len(tok) > 4000:
            return None, 'faltou o login da Deriv'
        h = hashlib.sha256(tok.encode()).hexdigest()
        c = cache.get(h)
        if c and time.time() - c[0] < 900:
            return c[1], None
        try:
            ids = sorted(str(a.get('account_id')) for a in contas_do_token(tok) if a.get('account_id'))
        except PermissionError:
            return None, 'sessão da Deriv expirou'
        except Exception as e:
            return None, 'Deriv não respondeu (%s)' % str(e)[:50]
        if not ids:
            return None, 'login sem contas'
        if len(cache) > 3000:
            cache.clear()
        cache[h] = (time.time(), ids[0])
        return ids[0], None

    @app.route('/api/sync-conta/ler', methods=['POST'])
    def _sync_ler():
        d = request.get_json(silent=True) or {}
        p, err = pessoa(d.get('token'))
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        return jsonify({'ok': True, 'pessoa': p, 'itens': kv.jget(P + p, {}) or {}, 'versao': VERSAO})

    @app.route('/api/sync-conta/grava', methods=['POST'])
    def _sync_grava():
        d = request.get_json(silent=True) or {}
        p, err = pessoa(d.get('token'))
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        novos = d.get('itens') or {}
        if not isinstance(novos, dict):
            return jsonify({'ok': False, 'erro': 'formato'}), 400
        with lock:
            M = kv.jget(P + p, {}) or {}
            mud = 0
            for k, x in list(novos.items())[:MAX_K]:
                if not chave_ok(k) or not isinstance(x, dict):
                    continue
                v, t = x.get('v'), x.get('t')
                try:
                    t = int(t)
                except Exception:
                    continue
                if v is not None and (not isinstance(v, str) or len(v) > MAX_V):
                    continue
                if t <= int((M.get(k) or {}).get('t') or 0):
                    continue   # o servidor já tem uma versão mais nova
                M[k] = {'v': v, 't': t}
                mud += 1
            if len(M) > MAX_K:
                for k in sorted(M, key=lambda z: M[z].get('t') or 0)[:len(M) - MAX_K]:
                    M.pop(k, None)
            if len(json.dumps(M)) > MAX_TOT:
                return jsonify({'ok': False, 'erro': 'configurações grandes demais'}), 413
            if mud:
                kv.jset(P + p, M, ex=86400 * 400)
        return jsonify({'ok': True, 'pessoa': p, 'gravou': mud, 'itens': M})

    print('[%s] registrado' % VERSAO, flush=True)
