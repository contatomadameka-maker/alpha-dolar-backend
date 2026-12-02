# -*- coding: utf-8 -*-
"""PLANILHA-ALPHA-V1 — planilha de resultados de cada pessoa (todos os robôs), guardada no Redis.

A pessoa prova que é dona pelo token da Deriv do próprio navegador. A chave é o menor id de conta do login
(o mesmo "pessoa" que a Sala de Sinais usa), então o celular e o computador veem a mesma planilha.

Rotas (POST, corpo JSON com "token"):
  /api/planilha/estado   -> {ok, cfg, itens}
  /api/planilha/add      {item}   -> registra um resultado / saque / depósito
  /api/planilha/del      {id}
  /api/planilha/cfg      {cfg}    -> banca inicial (demo/real), meta do mês, cotação manual
"""
import os, json, time, hashlib, uuid, threading, urllib.parse
from datetime import datetime, timezone, timedelta

BRT = timezone(timedelta(hours=-3))
MAX_ITENS = 6000


def register_planilha(app):
    from flask import request, jsonify
    try:
        from nuvem_digitos import KV, contas_do_token
    except Exception:
        from backend.nuvem_digitos import KV, contas_do_token   # noqa
    kv = KV()
    cache = {}
    trava = threading.Lock()
    # PLANILHA-DURAVEL-V1: a planilha também fica guardada no Supabase (tabela planilha_alpha). O Redis pode perder chaves
    # (falta de memória / reinício); quando a chave some, ela volta do Supabase. Cada gravação vai para os dois.
    try:
        from nuvem_digitos import _nop_supa as _sb
    except Exception:
        try:
            from backend.nuvem_digitos import _nop_supa as _sb   # noqa
        except Exception:
            _sb = None
    DUR = {'ok': 0, 'erro': 0, 'ult_erro': '', 'restaurou': 0, 'sem': {}}
    _jget0, _jset0 = kv.jget, kv.jset
    def _qual(k):
        for pre in ('planilha:itens:', 'planilha:cfg:'):
            if k.startswith(pre):
                return pre, k[len(pre):]
        return None, None
    def _sb_le(p):
        if _sb is None:
            return None
        rs = _sb('planilha_alpha?pessoa=eq.%s&select=itens,cfg' % urllib.parse.quote(p)) or []
        return rs[0] if rs else None
    def _sb_grava(p):
        if _sb is None:
            return
        try:
            _sb('planilha_alpha?on_conflict=pessoa', 'POST', {'pessoa': p, 'itens': _jget0('planilha:itens:' + p, []) or [], 'cfg': _jget0('planilha:cfg:' + p, {}) or {},
                                                          'atualizado': datetime.now(timezone.utc).isoformat()},
                {'Prefer': 'resolution=merge-duplicates,return=minimal'})
            DUR['ok'] += 1
        except Exception as e:
            DUR['erro'] += 1; DUR['ult_erro'] = str(e)[:200]
            print('[Planilha] Supabase nao gravou:', e, flush=True)
    def _jget(k, d=None):
        v = _jget0(k, None)
        if v is not None:
            return v
        pre, p = _qual(k)
        if not pre or time.time() - DUR['sem'].get(p, 0) < 600:
            return d
        try:
            row = _sb_le(p)
        except Exception as e:
            DUR['ult_erro'] = str(e)[:200]
            return d
        if not row:
            DUR['sem'][p] = time.time()
            if len(DUR['sem']) > 5000:
                DUR['sem'].clear()
            return d
        _jset0('planilha:itens:' + p, row.get('itens') or [])
        _jset0('planilha:cfg:' + p, row.get('cfg') or {})
        DUR['restaurou'] += 1
        print('[Planilha] restaurada do Supabase:', p[-4:], len(row.get('itens') or []), 'itens', flush=True)
        return (row.get('itens') if pre == 'planilha:itens:' else row.get('cfg')) or d
    def _jset(k, v, ex=None):
        _jset0(k, v, ex)
        pre, p = _qual(k)
        if pre:
            DUR['sem'].pop(p, None)
            threading.Thread(target=_sb_grava, args=(p,), daemon=True).start()
    kv.jget, kv.jset = _jget, _jset

    def pessoa(d):
        tok = str(d.get('token') or '').strip()
        if not tok:
            return None, 'entre com a sua conta Deriv'
        h = hashlib.sha256(tok.encode()).hexdigest()
        c = cache.get(h)
        if c and time.time() - c[0] < 900:
            return c[1], None
        try:
            ids = sorted(str(a.get('account_id')) for a in contas_do_token(tok) if a.get('account_id'))
        except PermissionError:
            return None, 'sua sessão na Deriv expirou: entre de novo'
        except Exception as e:
            if c:
                return c[1], None
            return None, 'a Deriv não respondeu agora (%s)' % str(e)[:60]
        if not ids:
            return None, 'nenhuma conta neste login'
        cache[h] = (time.time(), ids[0])
        if len(cache) > 5000:
            cache.clear()
        return ids[0], None

    def le(p):
        return kv.jget('planilha:itens:' + p, []) or [], kv.jget('planilha:cfg:' + p, {}) or {}

    def num(v, d=0.0):
        try:
            return float(str(v).replace(',', '.'))
        except Exception:
            return d

    def limpo(it):
        k = it.get('k') if it.get('k') in ('res', 'saque', 'dep') else 'res'
        v = round(num(it.get('v')), 2)
        if k in ('saque', 'dep'):
            v = abs(v)
        dia = str(it.get('d') or '')[:10]
        try:
            datetime.strptime(dia, '%Y-%m-%d')
        except Exception:
            dia = datetime.now(BRT).strftime('%Y-%m-%d')
        out = {'id': str(it.get('id') or uuid.uuid4().hex[:12])[:40], 'd': dia, 'v': v, 'k': k,
               'r': str(it.get('r') or ('Manual' if k == 'res' else ''))[:40], 'c': 'demo' if it.get('c') == 'demo' else 'real',
               'n': str(it.get('n') or '')[:140], 'a': bool(it.get('a')), 't': int(time.time())}
        for x in ('ops', 'w', 'l'):
            if it.get(x) is not None:
                out[x] = int(num(it.get(x)))
        if it.get('sid'):
            out['sid'] = str(it['sid'])[:60]
        return out

    @app.route('/api/planilha/estado', methods=['POST'])
    def _pl_estado():
        d = request.get_json(silent=True) or {}
        p, err = pessoa(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        itens, cfg = le(p)
        return jsonify({'ok': True, 'cfg': cfg, 'itens': itens})

    @app.route('/api/planilha/add', methods=['POST'])
    def _pl_add():
        d = request.get_json(silent=True) or {}
        p, err = pessoa(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        it = limpo(d.get('item') or {})
        with trava:
            itens, _ = le(p)
            if it.get('sid') and any(x.get('sid') == it['sid'] for x in itens):
                return jsonify({'ok': True, 'repetido': True, 'itens': itens})
            itens.append(it)
            itens = itens[-MAX_ITENS:]
            kv.jset('planilha:itens:' + p, itens)
        return jsonify({'ok': True, 'item': it, 'itens': itens})

    @app.route('/api/planilha/oferta', methods=['POST'])
    def _pl_oferta():   # PLANILHA-OFERTA-V1: o aviso "aplicar na planilha" de uma sessão aparece uma vez só por conta (PC ou celular, o primeiro que abrir)
        d = request.get_json(silent=True) or {}
        p, err = pessoa(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        sid = str(d.get('sid') or '').strip()[:160]
        if not sid:
            return jsonify({'ok': True, 'mostrar': True})
        itens, _ = le(p)
        if any(x.get('sid') == sid for x in itens):
            return jsonify({'ok': True, 'mostrar': False, 'motivo': 'ja_na_planilha'})
        novo = kv.setnx('planilha:oferta:%s:%s' % (p, hashlib.sha1(sid.encode()).hexdigest()), '1', 86400 * 30)
        return jsonify({'ok': True, 'mostrar': bool(novo), 'motivo': '' if novo else 'ja_oferecido'})

    @app.route('/api/planilha/del', methods=['POST'])
    def _pl_del():
        d = request.get_json(silent=True) or {}
        p, err = pessoa(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        with trava:
            itens, _ = le(p)
            itens = [x for x in itens if x.get('id') != str(d.get('id'))]
            kv.jset('planilha:itens:' + p, itens)
        return jsonify({'ok': True, 'itens': itens})

    @app.route('/api/planilha/cfg', methods=['POST'])
    def _pl_cfg():
        d = request.get_json(silent=True) or {}
        p, err = pessoa(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        c = d.get('cfg') or {}
        with trava:
            _, cfg = le(p)
            for k in ('banca_real', 'banca_demo', 'meta_real', 'meta_demo', 'cot'):
                if k in c:
                    cfg[k] = max(0.0, round(num(c[k]), 4))
            kv.jset('planilha:cfg:' + p, cfg)
        return jsonify({'ok': True, 'cfg': cfg})

    @app.route('/api/planilha/zerar', methods=['POST'])
    def _pl_zerar():
        d = request.get_json(silent=True) or {}
        p, err = pessoa(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        c = 'demo' if d.get('c') == 'demo' else 'real'
        with trava:
            itens, _ = le(p)
            kv.jset('planilha:apagados:' + p, [x for x in itens if x.get('c') == c][-MAX_ITENS:], 86400 * 30)   # guarda 30 dias por segurança
            itens = [x for x in itens if x.get('c') != c]
            kv.jset('planilha:itens:' + p, itens)
        return jsonify({'ok': True, 'itens': itens})

    @app.route('/api/admin/planilha/diag', methods=['GET'])
    def _pl_diag():   # PLANILHA-DURAVEL-V1: onde a planilha está guardada (só com a senha do admin)
        if not os.environ.get('ADMIN_SENHA') or request.args.get('senha') != os.environ.get('ADMIN_SENHA'):
            return jsonify({'ok': False}), 403
        r = {'ok': True, 'redis': kv._r is not None, 'supabase_gravou': DUR['ok'], 'supabase_erros': DUR['erro'], 'supabase_ult_erro': DUR['ult_erro'], 'restauradas': DUR['restaurou']}
        if kv._r is not None:
            try:
                im = kv._r.info('memory'); ist = kv._r.info('stats')
                r.update({'redis_usado_mb': round(im.get('used_memory', 0) / 1048576, 1), 'redis_max_mb': round(im.get('maxmemory', 0) / 1048576, 1),
                          'redis_politica': im.get('maxmemory_policy'), 'redis_chaves_expulsas': ist.get('evicted_keys'), 'redis_chaves_vencidas': ist.get('expired_keys')})
            except Exception as e:
                r['redis_info_erro'] = str(e)[:120]
            try:
                n = 0
                for _k in kv._r.scan_iter('planilha:itens:*', count=500):
                    n += 1
                r['planilhas_no_redis'] = n
            except Exception as e:
                r['scan_erro'] = str(e)[:120]
        try:
            rs = _sb('planilha_alpha?select=pessoa&limit=1000') if _sb else None
            r['planilhas_no_supabase'] = len(rs or [])
        except Exception as e:
            r['supabase_tabela'] = 'ERRO: ' + str(e)[:160]
        return jsonify(r)

    @app.route('/api/admin/planilha/copiar', methods=['POST'])
    def _pl_copiar():   # PLANILHA-DURAVEL-V1: copia para o Supabase todas as planilhas que estão no Redis agora
        if not os.environ.get('ADMIN_SENHA') or request.args.get('senha') != os.environ.get('ADMIN_SENHA'):
            return jsonify({'ok': False}), 403
        n = 0
        if kv._r is not None:
            for _k in kv._r.scan_iter('planilha:itens:*', count=500):
                _sb_grava(_k[len('planilha:itens:'):]); n += 1
        return jsonify({'ok': True, 'copiadas': n, 'erros': DUR['erro'], 'ult_erro': DUR['ult_erro']})

    print('🟢 PLANILHA-ALPHA-V1 ativa: /api/planilha/* · PLANILHA-DURAVEL-V1 (Supabase)', flush=True)
