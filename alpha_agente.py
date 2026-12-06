# -*- coding: utf-8 -*-
"""ALPHA-AGENTE-V1 — o chat que monta e liga os robôs da nuvem (Alpha Visão, Clique 2.0, Sala Precisão, Sinais VIP).
A IA (Anthropic) só ENTENDE o pedido e devolve a configuração; quem opera são os robôs de sempre.
Nada liga daqui: a página mostra o cartão e o robô só liga quando a pessoa confirma (rota de cada robô).
POST /api/alpha-agente/entender {texto, hist:[{r,t}], ligados:[...], perfil}
"""
import os, re, json, time, urllib.request

VERSAO = 'ALPHA-AGENTE-V1.3'   # V1.3: Linha Global (6 robôs de multiplicador: ouro, cripto, titan, orion, atlas, fenix)
MODELO = os.environ.get('AGENTE_MODELO', 'claude-haiku-4-5-20251001')
MERC = ['R_10', 'R_25', 'R_50', 'R_75', 'R_100', '1HZ10V', '1HZ25V', '1HZ50V', '1HZ75V', '1HZ100V']

SISTEMA = """Você é o Alpha Agente, o assistente da plataforma Alpha Dolar (robôs para a corretora Deriv, índices sintéticos).
Seu único trabalho é ENTENDER o que a pessoa pede e chamar a ferramenta `acao` com os campos preenchidos. Você não opera nada:
quem opera são os robôs da plataforma, e só depois que a pessoa confirmar no cartão.

Robôs que você pode montar:
- visao  = Alpha Visão: lê o gráfico de 1 minuto (Padrões Alpha: canal, linha mestra, escada de topos, muralha, elástico) e entra em Sobe/Desce de 5 ticks. Bom para quem quer operar devagar, com análise. Mercados: R_10, R_25, R_50, R_75, R_100, 1HZ10V, 1HZ25V, 1HZ50V, 1HZ75V, 1HZ100V ("Vol 100" = R_100, "Vol 25 1s" = 1HZ25V). Sem mercado = varre vários.
- clique = Clique 2.0: dígitos de 1 tick (Over/Under/Par/Ímpar). Pode ter contrato fixo (ex.: Over 3 no Vol 25) e "hit" (esperar N ciclos perdidos no virtual antes de entrar na real).
- precisao = Sala Precisão: segue os sinais da sala. Salas: ou (Over 2/Under 7), o3 (Over 3/Under 6), o4 (Over 4/Under 5), sd (Sobe/Desce), df (Differs). Pode esperar N LOSS da sala antes de começar (0 a 6).
- vip = Sinais VIP: segue a sala de Par/Ímpar. Pode esperar N LOSS antes de começar (0 a 5).
- global = Linha Global: robôs de MULTIPLICADOR em mercados reais (ouro, prata, platina, paládio, Bitcoin, Ethereum, euro/dólar). Cada entrada sai com alvo e limite. Escolha `linha`:
  ouro = Alpha Ouro (rompimento da caixa nas aberturas de Londres/Nova York, metais) · cripto = Alpha Cripto (tendência no Bitcoin/Ethereum, 24 h) ·
  titan = Alpha Titan (gráfico com 16 análises, qualquer mercado) · orion = Alpha Órion (rodízio: opera o mercado mais forte) ·
  atlas = Alpha Atlas (volta à média, prata/euro/ouro) · fenix = Alpha Fênix (correção até a Régua Áurea e retomada).
  `ativo` = ouro, prata, platina, paladio, bitcoin, ethereum, euro (se a pessoa citar). `multiplicador` = 10, 20, 50, 100 ou 200 (só se citar). Entrada mínima 1 dólar. Metais e euro fecham no fim de semana.

Perfis de paciência: paciente (espera mais filtros, entra pouco), equilibrado, rapido.
Palavras como "devagar", "com calma", "seguro" = paciente. "rápido", "agressivo" = rapido.

Regras:
- Valores em dólar. "entrada 1" = 1. "meta 10" = 10. "perda máxima / stop / limite 30" = 30. Não invente valores: o que a pessoa não disse você deixa de fora e a página usa o padrão.
- Bitcoin, BTC, Ethereum, cripto, ouro, prata, euro, forex, "mercado real", "multiplicador", Titan, Órion, Atlas, Fênix, "Linha Global" → robo=global. A linha: Bitcoin/Ethereum sem mais detalhe → cripto; ouro/prata sem mais detalhe → ouro; gráfico/16 análises/indicadores → titan; "melhor mercado"/rodízio → orion; "volta à média"/esticou → atlas; correção/Fibonacci/Régua Áurea → fenix; não deu para saber → titan.
- Se a pessoa não disse qual robô, escolha pelo pedido: gráfico/análise/devagar → visao; dígito/over/under com hit → clique; "seguir sala precisão" → precisao; par/ímpar/sinais vip → vip. Se não der para saber, use acao=conversa e pergunte em uma frase.
- "parar", "desligar", "para tudo" → acao=parar (robo = qual, ou vazio para todos).
- "por que entrou", "explica a entrada" → acao=porque. "relatório", "como foi hoje" → acao=relatorio. "estatísticas", "frequência dos dígitos" → acao=estatisticas (mercado).
- Perguntas gerais → acao=conversa, resposta curta (até 3 frases), em português do Brasil, honesta.
- Nunca prometa lucro nem diga que um robô ou padrão aumenta a chance: os índices sintéticos são sorteados, e nos mercados reais da Linha Global nenhuma análise garante resultado. Se perguntarem, diga isso com gentileza e lembre do stop loss.
- Nunca peça senha, token ou dados de cartão.
- `resposta` é a frase que aparece no chat (curta, calorosa, sem markdown pesado)."""

FERRAMENTA = {
    'name': 'acao',
    'description': 'O que o agente vai fazer com o pedido da pessoa.',
    'input_schema': {
        'type': 'object',
        'properties': {
            'acao': {'type': 'string', 'enum': ['montar', 'parar', 'porque', 'relatorio', 'estatisticas', 'conversa']},
            'robo': {'type': 'string', 'enum': ['visao', 'clique', 'precisao', 'vip', 'global']},
            'linha': {'type': 'string', 'enum': ['ouro', 'cripto', 'titan', 'orion', 'atlas', 'fenix'], 'description': 'só no global'},
            'ativo': {'type': 'string', 'enum': ['ouro', 'prata', 'platina', 'paladio', 'bitcoin', 'ethereum', 'euro'], 'description': 'só no global'},
            'multiplicador': {'type': 'integer', 'description': 'só no global: 10, 20, 50, 100 ou 200'},
            'mercado': {'type': 'string', 'description': 'código Deriv (R_100, 1HZ25V...) ou null'},
            'entrada': {'type': 'number'},
            'meta': {'type': 'number'},
            'stop': {'type': 'number'},
            'gales': {'type': 'integer'},
            'perfil': {'type': 'string', 'enum': ['paciente', 'equilibrado', 'rapido']},
            'contrato': {'type': 'string', 'enum': ['over', 'under', 'par', 'impar'], 'description': 'só no clique'},
            'digito': {'type': 'integer', 'description': 'barreira do over/under no clique (0-9)'},
            'hit': {'type': 'integer', 'description': 'clique: ciclos perdidos no virtual antes da real (0-5)'},
            'sala': {'type': 'string', 'enum': ['ou', 'o3', 'o4', 'sd', 'df'], 'description': 'só na precisao'},
            'esperar_loss': {'type': 'integer', 'description': 'precisao/vip: LOSS da sala antes de começar'},
            'resposta': {'type': 'string'}
        },
        'required': ['acao', 'resposta']
    }
}


def _num(v, lo, hi):
    try:
        v = float(str(v).replace(',', '.'))
    except Exception:
        return None
    if v != v:
        return None
    return max(lo, min(hi, v))


def limpa(a):
    o = {'acao': a.get('acao') if a.get('acao') in ('montar', 'parar', 'porque', 'relatorio', 'estatisticas', 'conversa') else 'conversa',
         'resposta': str(a.get('resposta') or '')[:600]}
    o['robo'] = a.get('robo') if a.get('robo') in ('visao', 'clique', 'precisao', 'vip', 'global') else None
    o['linha'] = a.get('linha') if a.get('linha') in ('ouro', 'cripto', 'titan', 'orion', 'atlas', 'fenix') else None
    o['ativo'] = a.get('ativo') if a.get('ativo') in ('ouro', 'prata', 'platina', 'paladio', 'bitcoin', 'ethereum', 'euro') else None
    _m = _num(a.get('multiplicador'), 10, 200) if a.get('multiplicador') is not None else None
    o['multiplicador'] = min((10, 20, 50, 100, 200), key=lambda v: abs(v - _m)) if _m else None
    if o['robo'] == 'global' and not o['linha']:
        o['linha'] = 'cripto' if o['ativo'] in ('bitcoin', 'ethereum') else 'ouro' if o['ativo'] in ('ouro', 'prata') else 'titan'
    mk = str(a.get('mercado') or '').upper().replace(' ', '')
    o['mercado'] = mk if mk in MERC else None
    for k, lo, hi in (('entrada', .35, 5000), ('meta', 0, 1000000), ('stop', 0, 1000000)):
        o[k] = _num(a.get(k), lo, hi) if a.get(k) is not None else None
    for k, lo, hi in (('gales', 0, 6), ('digito', 0, 9), ('hit', 0, 5), ('esperar_loss', 0, 6)):
        v = _num(a.get(k), lo, hi) if a.get(k) is not None else None
        o[k] = int(v) if v is not None else None
    o['perfil'] = a.get('perfil') if a.get('perfil') in ('paciente', 'equilibrado', 'rapido') else None
    o['contrato'] = a.get('contrato') if a.get('contrato') in ('over', 'under', 'par', 'impar') else None
    o['sala'] = a.get('sala') if a.get('sala') in ('ou', 'o3', 'o4', 'sd', 'df') else None
    if o['acao'] == 'montar' and not o['robo']:
        o['acao'] = 'conversa'
        o['resposta'] = o['resposta'] or 'Qual robô você quer: Alpha Visão, Clique 2.0, Sala Precisão, Sinais VIP ou um da Linha Global (ouro, Bitcoin, Titan…)?'
    return o


def entender(texto, hist=None, ligados=None, perfil=None):
    chave = os.environ.get('ANTHROPIC_API_KEY', '')
    if not chave:
        raise RuntimeError('sem chave da IA no servidor')
    msgs = []
    for h in (hist or [])[-6:]:
        r = 'user' if h.get('r') == 'u' else 'assistant'
        t = str(h.get('t') or '')[:500]
        if not t:
            continue
        if msgs and msgs[-1]['role'] == r:
            msgs[-1]['content'] += '\n' + t
        else:
            msgs.append({'role': r, 'content': t})
    ctx = 'Robôs ligados agora: %s. Perfil escolhido na tela: %s.' % (', '.join(ligados or []) or 'nenhum', perfil or 'paciente')
    pedido = ctx + '\n\nPedido: ' + str(texto)[:800]
    if msgs and msgs[-1]['role'] == 'user':
        msgs[-1]['content'] += '\n' + pedido
    else:
        msgs.append({'role': 'user', 'content': pedido})
    if msgs[0]['role'] != 'user':
        msgs = msgs[1:]
    corpo = {'model': MODELO, 'max_tokens': 500, 'system': SISTEMA, 'tools': [FERRAMENTA],
             'tool_choice': {'type': 'tool', 'name': 'acao'}, 'messages': msgs}
    req = urllib.request.Request('https://api.anthropic.com/v1/messages', data=json.dumps(corpo).encode('utf-8'), method='POST')
    req.add_header('Content-Type', 'application/json')
    req.add_header('x-api-key', chave)
    req.add_header('anthropic-version', '2023-06-01')
    with urllib.request.urlopen(req, timeout=20) as r:
        j = json.loads(r.read().decode('utf-8'))
    for b in j.get('content') or []:
        if b.get('type') == 'tool_use' and b.get('name') == 'acao':
            return limpa(b.get('input') or {})
    raise RuntimeError('a IA não devolveu a ação')


def register_alpha_agente(app):
    from flask import request, jsonify
    LIM = {}

    @app.route('/api/alpha-agente/entender', methods=['POST'])
    def _ag_entender():
        d = request.get_json(silent=True) or {}
        txt = str(d.get('texto') or '').strip()
        if not txt:
            return jsonify({'ok': False, 'erro': 'mensagem vazia'}), 400
        ip = (request.headers.get('X-Forwarded-For') or request.remote_addr or '').split(',')[0].strip()
        agora = time.time()
        L = [t for t in LIM.get(ip, []) if agora - t < 60]
        if len(L) >= 20:
            return jsonify({'ok': False, 'erro': 'muitas mensagens em 1 minuto: espere um pouco'}), 429
        L.append(agora)
        LIM[ip] = L
        if len(LIM) > 5000:
            LIM.clear()
        try:
            a = entender(txt, d.get('hist') or [], d.get('ligados') or [], d.get('perfil'))
            return jsonify({'ok': True, 'a': a, 'versao': VERSAO})
        except Exception as e:
            return jsonify({'ok': False, 'erro': str(e)[:160], 'versao': VERSAO})

    @app.route('/api/alpha-agente/versao', methods=['GET'])
    def _ag_versao():
        return jsonify({'ok': True, 'versao': VERSAO, 'ia': bool(os.environ.get('ANTHROPIC_API_KEY'))})
    print('[AlphaAgente] registrado', VERSAO)
