# -*- coding: utf-8 -*-
"""SMC-CHAT-V1 — Assistente IA do Alpha Sinais SMC: a pessoa pergunta sobre o gráfico e a IA responde lendo o resumo das velas
(preço, médias, RSI, ATR, topos/fundos, rompimento, bloco de ordens, sinal aberto e a posição dela) e pode marcar níveis no gráfico.

  POST /api/smc-ia/chat {token, conta, pergunta, leitura:{...}, hist:[{q, r}]}
       -> {ok, texto, niveis:[{p, r}], restam}
Limite por conta por dia: SMC_CHAT_LIMITE (padrão 40). Modelo: SMC_CHAT_MODELO (padrão claude-haiku-4-5-20251001).
"""
import os, re, json, time, hashlib, urllib.request
from datetime import datetime, timedelta, timezone

try:
    from nuvem_digitos import KV, contas_do_token
except Exception:   # pragma: no cover
    from backend.nuvem_digitos import KV, contas_do_token   # noqa

VERSAO = 'SMC-CHAT-V1'
BRT = timezone(timedelta(hours=-3))
SISTEMA = ('Voce e o Assistente IA do Alpha Sinais SMC, dentro de um grafico de velas de 5 minutos (ouro, prata, euro/dolar, bitcoin, ethereum, '
           'operados como Multiplicadores da Deriv). Voce recebe um resumo do grafico calculado pela pagina e a pergunta da pessoa. '
           'Responda em portugues do Brasil, direto, em no maximo 6 frases curtas, usando os numeros do resumo (precos com as casas que vieram). '
           'Fale de leitura tecnica: tendencia (medias 20/50), estrutura (topos, fundos, rompimento BOS), bloco de ordens, RSI, ATR e onde ficaria '
           'uma invalidacao. Nunca prometa lucro nem diga que algo vai acontecer com certeza; diga "e leitura, nao recomendacao" quando a pessoa pedir '
           'para entrar. Se perguntarem da posicao aberta, comente o risco (onde esta o limite, se vale proteger o lucro) sem mandar aumentar. '
           'Se for util marcar precos no grafico (suporte, resistencia, zona, invalidacao, alvo), devolva-os em "niveis" (no maximo 5), '
           'com precos que estejam perto da faixa do resumo. '
           'Responda SO com JSON valido, sem markdown: {"texto":"...","niveis":[{"p":1234.5,"r":"rotulo curto"}]}')


def log(*a):
    print('[SmcChat]', *a, flush=True)


def limpa(v, n=120):
    return re.sub(r'[^\w\s.,:/%+\-()·=<>$]', '', str(v if v is not None else ''))[:n]


def register_smc_chat(app):
    from flask import request, jsonify
    kv = KV()
    cache = {}

    def dono(d):
        tok, conta = str(d.get('token') or '').strip(), str(d.get('conta') or '').strip()
        if not tok or not conta:
            return None, 'faltou token ou conta'
        h = hashlib.sha256((tok + '|' + conta).encode()).hexdigest()
        c = cache.get(h)
        if c and time.time() - c[0] < 600:
            return c[1], None
        try:
            ac = [a for a in contas_do_token(tok) if str(a.get('account_id')) == conta]
        except PermissionError:
            return None, 'sua sessão na Deriv expirou: entre de novo'
        except Exception as e:
            return None, 'Deriv não respondeu (%s)' % str(e)[:60]
        if not ac:
            return None, 'essa conta não é deste login'
        info = {'tipo': ac[0].get('account_type')}
        cache[h] = (time.time(), info)
        return info, None

    @app.route('/api/smc-ia/chat', methods=['POST'])
    def _smc_chat():
        d = request.get_json(silent=True) or {}
        info, err = dono(d)
        if err:
            return jsonify({'ok': False, 'erro': err}), 403
        key = os.environ.get('ANTHROPIC_API_KEY', '')
        if not key:
            return jsonify({'ok': False, 'erro': 'o assistente está sem a chave da IA no servidor'}), 200
        conta = str(d['conta']).strip()
        q = limpa(d.get('pergunta'), 300).strip()
        if not q:
            return jsonify({'ok': False, 'erro': 'escreva a pergunta'}), 400
        dia = datetime.now(BRT).strftime('%Y-%m-%d')
        kq = 'smcchat:n:%s:%s' % (conta, dia)
        lim = int(os.environ.get('SMC_CHAT_LIMITE', '40'))
        if conta in [x.strip() for x in os.environ.get('ANALISE_IA_SEM_LIMITE', '').split(',') if x.strip()]:
            lim = 9999
        try:
            n = int(kv.get(kq) or 0)
        except Exception:
            n = 0
        if n >= lim:
            return jsonify({'ok': False, 'erro': 'você usou as %d perguntas de hoje. Amanhã libera de novo.' % lim, 'restam': 0}), 200
        L = d.get('leitura') or {}
        resumo = ('Mercado %s · preco agora %s · ATR(14) %s · media20 %s · media50 %s · RSI(14) %s\nFaixa: %s\nEstrutura: %s · %s\nTopos/fundos recentes: %s\n'
                  'Sinal SMC aberto: %s\nPosicao aberta da pessoa: %s\nUltimas 48 velas (abertura/maxima/minima/fechamento, da mais antiga a mais nova): %s') % (
            limpa(L.get('mk'), 20), limpa(L.get('px'), 16), limpa(L.get('atr'), 14), limpa(L.get('e20'), 16), limpa(L.get('e50'), 16), limpa(L.get('rsi'), 5),
            limpa(L.get('faixa'), 80), limpa(L.get('bos'), 80), limpa(L.get('ob'), 80), limpa(L.get('sw'), 240), limpa(L.get('sinal'), 120),
            limpa(L.get('pos'), 400), limpa(L.get('velas'), 2600))
        msgs = []
        for h in (d.get('hist') or [])[-6:]:
            if isinstance(h, dict) and h.get('q') and h.get('r'):
                msgs.append({'role': 'user', 'content': limpa(h['q'], 300)})
                msgs.append({'role': 'assistant', 'content': json.dumps({'texto': limpa(h['r'], 900), 'niveis': []}, ensure_ascii=False)})
        msgs.append({'role': 'user', 'content': 'RESUMO DO GRAFICO AGORA:\n' + resumo + '\n\nPERGUNTA: ' + q})
        body = json.dumps({'model': os.environ.get('SMC_CHAT_MODELO', 'claude-haiku-4-5-20251001'), 'max_tokens': 500, 'system': SISTEMA, 'messages': msgs}).encode()
        rq = urllib.request.Request('https://api.anthropic.com/v1/messages', data=body, method='POST',
                                    headers={'Content-Type': 'application/json', 'x-api-key': key, 'anthropic-version': '2023-06-01'})
        try:
            with urllib.request.urlopen(rq, timeout=25) as r:
                resp = json.loads(r.read())
            txt = (resp.get('content') or [{}])[0].get('text', '')
        except Exception as e:
            log('erro', str(e)[:120])
            return jsonify({'ok': False, 'erro': 'a IA não respondeu agora (%s)' % str(e)[:60]}), 200
        texto, niveis = txt.strip(), []
        try:
            m = re.search(r'\{.*\}', txt, re.S)
            j = json.loads(m.group(0)) if m else {}
            if j.get('texto'):
                texto = str(j['texto'])
            for nv in (j.get('niveis') or [])[:5]:
                try:
                    niveis.append({'p': float(nv.get('p')), 'r': limpa(nv.get('r'), 28)})
                except Exception:
                    pass
        except Exception:
            pass
        try:
            kv.set(kq, str(n + 1), ex=86400 * 2)
        except Exception:
            pass
        return jsonify({'ok': True, 'versao': VERSAO, 'texto': texto[:1500], 'niveis': niveis, 'restam': max(0, lim - n - 1)})

    log(VERSAO, 'registrada')
