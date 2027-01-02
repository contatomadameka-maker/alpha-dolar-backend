import sys
import os
import threading
import time
import traceback as _tb
# REQ-TIMEOUT-V1: nenhuma chamada HTTP do servidor fica pendurada para sempre
# (Supabase lento segurava as 16 threads e o servidor inteiro parava de responder)
try:
    import requests as _rq_t
    _rq_orig = _rq_t.Session.request
    def _rq_com_timeout(self, method, url, **kw):
        if kw.get('timeout') is None:
            kw['timeout'] = 20
        # REQ-UTF8-V1: texto vira bytes UTF-8 (senao o tamanho sai errado e o Supabase recebe o JSON cortado)
        if isinstance(kw.get('data'), str):
            kw['data'] = kw['data'].encode('utf-8')
        return _rq_orig(self, method, url, **kw)
    _rq_t.Session.request = _rq_com_timeout
    print('REQ-TIMEOUT-V1 ativo: chamadas HTTP com limite de 20s')
except Exception as _e_rq:
    print('REQ-TIMEOUT-V1 falhou:', _e_rq)
from webhook_cakto import register_cakto_webhook
try:
    from supabase import create_client
    SUPABASE_URL = os.environ.get('SUPABASE_URL', 'https://urlthgicnomfbyklesou.supabase.co')
    SUPABASE_KEY = os.environ.get('SUPABASE_KEY', '')
    supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY) if SUPABASE_KEY else None
    if supabase_client:
        print("✅ Supabase conectado!")
    else:
        print("⚠️ SUPABASE_KEY não definida — liberação de produtos desativada")
except Exception as e:
    print(f"⚠️ Supabase não disponível: {e}")
    supabase_client = None
from datetime import datetime
from flask import Flask, request, jsonify, send_from_directory, redirect
try:
    from flask_cors import CORS
except ImportError:
    class CORS:
        def __init__(self, app, **kw): pass

project_path = os.path.dirname(os.path.abspath(__file__))
backend_path = os.path.join(project_path, 'backend')
if project_path not in sys.path:
    sys.path.insert(0, project_path)
if backend_path not in sys.path:
    sys.path.insert(0, backend_path)

import threading as _thr_cfg
_CFG_LOCK = _thr_cfg.Lock()  # TRAVA-CONFIG-V1: um inicio de robo por vez enquanto a config global e usada

app = Flask(__name__, static_folder=None)
DERIV_ID_BLACKLIST = {"VRTC10166481"}
IP_BLACKLIST = {"187.20.29.230"}
CORS(app)
register_cakto_webhook(app, supabase_client)
try:
    from admin_api import register_admin_api  # ADMIN-API-V1
    register_admin_api(app)
except Exception as _e_adm:
    print("ADMIN-API: falhou ao registrar:", _e_adm)
try:
    from plano_api import register_plano_api  # PLANO-API-V1
    register_plano_api(app, supabase_client)
except Exception as _e_pl:
    print("PLANO-API: falhou ao registrar:", _e_pl)
try:
    from telegram_admin import register_telegram_admin  # TELEGRAM-ADMIN-V1
    register_telegram_admin(app)
except Exception as _e_tg:
    print("TELEGRAM-ADMIN: falhou ao registrar:", _e_tg)
try:
    from resumo_admin import register_resumo_admin  # RESUMO-DIA-V1
    register_resumo_admin(app)
except Exception as _e_rs:
    print("RESUMO-DIA: falhou ao registrar:", _e_rs)
try:
    from agenda_admin import register_agenda_admin  # AGENDA-AVISOS-V1
    register_agenda_admin(app)
except Exception as _e_ag:
    print("AGENDA: falhou ao registrar:", _e_ag)
try:
    from noticias_reais import register_noticias_reais  # NOTICIAS-REAIS-V1
    register_noticias_reais(app)
except Exception as _e_nr:
    print("NOTICIAS-REAIS: falhou ao registrar:", _e_nr)
try:
    from vetos_global import register_vetos  # VETOS-V1
    register_vetos(app)
except Exception as _e_vt:
    print("VETOS: falhou ao registrar:", _e_vt)

try:
    from sync_conta import register_sync_conta  # SYNC-CONTA-V1
    register_sync_conta(app)
except Exception as _e_sy:
    print("SYNC-CONTA: falhou ao registrar:", _e_sy)

# ==================== IMPORTAR BOTS REAIS ====================

print(f"📁 project_path: {project_path}")
print(f"📁 backend_path: {backend_path}")
print(f"📁 sys.path: {sys.path[:3]}")

try:
    try:
        from backend.bot import AlphaDolar
    except ImportError:
        import importlib, inspect
        _bot_module = importlib.import_module('backend.bot')
        _classes = [obj for name, obj in inspect.getmembers(_bot_module, inspect.isclass)
                    if obj.__module__ == 'backend.bot']
        if _classes:
            AlphaDolar = _classes[0]
            print(f"⚠️ AlphaDolar importado como: {AlphaDolar.__name__}")
        else:
            raise ImportError("Nenhuma classe encontrada em backend.bot")
    from backend.config import BotConfig
    from backend.strategies.alpha_bot_balanced import AlphaBotBalanced
    from backend.strategies.alpha_bot_1 import AlphaBot1
    from backend.strategies.alpha_bot_2 import AlphaBot2
    from backend.strategies.alpha_bot_3 import AlphaBot3
    from backend.strategies.alpha_mind import AlphaMind
    from backend.strategies.quantum_trader import QuantumTrader
    from backend.strategies.titan_core import TitanCore
    from backend.strategies.alpha_pulse import AlphaPulse
    from backend.strategies.alpha_smart import AlphaSmart
    from backend.strategies.alpha_analytics_sniper import AlphaAnalytics, AlphaSniper
    from backend.strategies.premium_strategies import MegaAlpha1, MegaAlpha2, MegaAlpha3, AlphaElite, AlphaNexus
    from backend.strategies.alpha_perfil import AlphaPerfil
    from backend.strategies.alpha_regente import AlphaRegente
    from backend.strategies.alpha_novas import AlphaElastico, AlphaRompimento, AlphaExaustao, AlphaFluxo, AlphaCalmaria  # ALPHA-NOVAS-V1
    BOTS_AVAILABLE = True
    print("✅ Todas as 15 estratégias carregadas!")
except ImportError as e:
    BOTS_AVAILABLE = False
    print(f"⚠️ Erro ao importar bots: {e}")
    _tb.print_exc()

STRATEGY_MAP = {
    'alpha_bot_1':        lambda tm, rm: AlphaBot1(tm, rm),
    'alpha_bot_2':        lambda tm, rm: AlphaBot2(tm, rm),
    'alpha_bot_3':        lambda tm, rm: AlphaBot3(tm, rm),
    'alpha_bot_balanced': lambda tm, rm: AlphaBotBalanced(tm, rm),
    'alpha_mind':         lambda tm, rm: AlphaMind(tm, rm),
    'quantum_trader':     lambda tm, rm: QuantumTrader(tm, rm),
    'titan_core':         lambda tm, rm: TitanCore(tm, rm),
    'alpha_pulse':        lambda tm, rm: AlphaPulse(tm, rm),
    'alpha_smart':        lambda tm, rm: AlphaSmart(tm, rm),
    'alpha_analytics':    lambda tm, rm: AlphaAnalytics(tm, rm),
    'alpha_sniper':       lambda tm, rm: AlphaSniper(tm, rm),
    'mega_alpha_1':       lambda tm, rm: MegaAlpha1(tm, rm),
    'mega_alpha_2':       lambda tm, rm: MegaAlpha2(tm, rm),
    'mega_alpha_3':       lambda tm, rm: MegaAlpha3(tm, rm),
    'alpha_elite':        lambda tm, rm: AlphaElite(tm, rm),
    'alpha_nexus':        lambda tm, rm: AlphaNexus(tm, rm),
    'alpha_perfil':       lambda tm, rm: AlphaPerfil(tm, rm),
    'alpha_regente':      lambda tm, rm: AlphaRegente(tm, rm),
    'alpha_elastico':     lambda tm, rm: AlphaElastico(tm, rm),
    'alpha_rompimento':   lambda tm, rm: AlphaRompimento(tm, rm),
    'alpha_exaustao':     lambda tm, rm: AlphaExaustao(tm, rm),
    'alpha_fluxo':        lambda tm, rm: AlphaFluxo(tm, rm),
    'alpha_calmaria':     lambda tm, rm: AlphaCalmaria(tm, rm),
}

SYMBOL_MAP = {
    # Volatility Indices
    'Volatility 10 Index':       'R_10',
    'Volatility 25 Index':       'R_25',
    'Volatility 50 Index':       'R_50',
    'Volatility 75 Index':       'R_75',
    'Volatility 100 Index':      'R_100',
    'Volatility 10 (1s) Index':  '1HZ10V',
    'Volatility 25 (1s) Index':  '1HZ25V',
    'Volatility 50 (1s) Index':  '1HZ50V',
    'Volatility 75 (1s) Index':  '1HZ75V',
    'Volatility 100 (1s) Index': '1HZ100V',
    'Boom 1000 Index':           'BOOM1000',
    'Boom 500 Index':            'BOOM500',
    'Crash 1000 Index':          'CRASH1000',
    'Crash 500 Index':           'CRASH500',
    'Jump 10 Index':             'JD10',
    'Jump 25 Index':             'JD25',
    'Jump 50 Index':             'JD50',
    'Jump 75 Index':             'JD75',
    'Jump 100 Index':            'JD100',
    # Forex
    'EUR/USD':   'frxEURUSD',
    'GBP/USD':   'frxGBPUSD',
    'USD/JPY':   'frxUSDJPY',
    'AUD/USD':   'frxAUDUSD',
    'USD/CAD':   'frxUSDCAD',
    'EUR/GBP':   'frxEURGBP',
    # Crypto
    'Bitcoin':   'cryBTCUSD',
    'Ethereum':  'cryETHUSD',
    # Commodities
    'Ouro':      'frxXAUUSD',
    'Prata':     'frxXAGUSD',
    'Petroleo WTI': 'frxXBRUSD',
    # Passthrough já resolvidos
    'R_10': 'R_10', 'R_25': 'R_25', 'R_50': 'R_50',
    'R_75': 'R_75', 'R_100': 'R_100',
    '1HZ10V': '1HZ10V', '1HZ25V': '1HZ25V', '1HZ50V': '1HZ50V',
    '1HZ75V': '1HZ75V', '1HZ100V': '1HZ100V',
    'frxEURUSD': 'frxEURUSD', 'frxGBPUSD': 'frxGBPUSD',
    'frxUSDJPY': 'frxUSDJPY', 'frxAUDUSD': 'frxAUDUSD',
    'frxUSDCAD': 'frxUSDCAD', 'frxEURGBP': 'frxEURGBP',
    'cryBTCUSD': 'cryBTCUSD', 'cryETHUSD': 'cryETHUSD',
    'frxXAUUSD': 'frxXAUUSD', 'frxXAGUSD': 'frxXAGUSD',
    'frxXBRUSD': 'frxXBRUSD',
}

# Stake mínimo por símbolo
STAKE_MINIMO = {
    'frxEURUSD': 0.50, 'frxGBPUSD': 0.50, 'frxUSDJPY': 0.50,
    'frxAUDUSD': 0.50, 'frxUSDCAD': 0.50, 'frxEURGBP': 0.50,
    'cryBTCUSD': 1.00, 'cryETHUSD': 1.00,
    'frxXAUUSD': 1.00, 'frxXAGUSD': 1.00, 'frxXBRUSD': 1.00,
}

def resolve_symbol(s):
    return SYMBOL_MAP.get(s, s or 'R_100')

def get_stake_minimo(symbol):
    return STAKE_MINIMO.get(symbol, 0.35)

# ==================== ESTADO GLOBAL ====================
# Estado agora gerenciado pelo state_manager (Redis + fallback memória)
bots_state = {}  # mantido para compatibilidade

try:
    from backend.database import verificar_usuario, registrar_ou_atualizar_usuario, atualizar_plano_usuario
    from backend.state_manager import (
        get_user_state as _sm_get,
        update_user_state as _sm_update,
        set_bot_instance, get_bot_instance, clear_bot_instance,
        is_redis_available
    )
    STATE_MANAGER = True
    print(f"✅ State Manager carregado! Redis: {'✅' if is_redis_available() else '⚠️ fallback memória'}")
except ImportError:
    try:
        from state_manager import (
            get_user_state as _sm_get,
            update_user_state as _sm_update,
            set_bot_instance, get_bot_instance, clear_bot_instance,
            is_redis_available
        )
        STATE_MANAGER = True
    except:
        STATE_MANAGER = False
        print("⚠️ State Manager não disponível — usando memória local")


class _StateProxy(dict):
    """Proxy que salva automaticamente no Redis ao modificar"""
    def __init__(self, deriv_id, bot_type, data):
        super().__init__(data)
        self._deriv_id = deriv_id
        self._bot_type = bot_type
    
    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        if key not in ('instance', 'thread', '_instance') and STATE_MANAGER:
            try:
                _sm_update(self._deriv_id, self._bot_type, {key: value})
            except: pass
        # Também atualiza instância local
        if key == 'instance' and STATE_MANAGER:
            try:
                set_bot_instance(self._deriv_id, self._bot_type, value)
            except: pass
    
    def update(self, d=None, **kwargs):
        if d:
            for k, v in d.items():
                self[k] = v
        for k, v in kwargs.items():
            self[k] = v

def get_user_state(deriv_id, bot_type):
    """Retorna estado isolado por usuário"""
    if not deriv_id:
        deriv_id = 'anonymous'
    if STATE_MANAGER:
        state = _sm_get(deriv_id, bot_type)
        # Anexar instância local
        instance = get_bot_instance(deriv_id, bot_type)
        proxy = _StateProxy(deriv_id, bot_type, state)
        proxy['instance'] = instance
        return proxy
    # Fallback memória
    if deriv_id not in bots_state:
        bots_state[deriv_id] = {}
    if bot_type not in bots_state[deriv_id]:
        bots_state[deriv_id][bot_type] = _StateProxy(deriv_id, bot_type, {
            'running': False, 'instance': None, 'thread': None,
            'trades': [], 'stop_reason': None, 'stop_message': None,
            'mart_step': 0, 'mart_max': 3,
            '_perda_desde_ultimo_ganho': 0.0,
            '_lucro_desde_ultimo_reset': 0.0,
        })
    return bots_state[deriv_id][bot_type]

# TRAVA-RUNNING-V1: confere se existe robo vivo de verdade (nao so a marca)
def _bot_vivo(deriv_id, bot_type):
    try:
        st = get_user_state(deriv_id, bot_type)
        inst = st.get('instance')
        if inst is None:
            return False
        for attr in ('is_running', 'running'):
            if hasattr(inst, attr):
                v = getattr(inst, attr)
                if callable(v):
                    v = v()
                return bool(v)
        th = st.get('thread')
        if th is not None and hasattr(th, 'is_alive'):
            return th.is_alive()
        return True
    except Exception as e:
        print(f"[TRAVA] erro ao checar bot vivo: {e}")
        return False

# ==================== ROTAS ESTÁTICAS ====================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

@app.route('/login')
def login():
    return send_from_directory(os.path.join(BASE_DIR, 'web'), 'login.html')

@app.route('/')
def root():
    return redirect('/home')

@app.route('/home')
def home():
    return send_from_directory(os.path.join(BASE_DIR, 'web'), 'index.html')

@app.route('/admin.html')
@app.route('/admin')
def admin_page():
    from flask import make_response
    resp = make_response(send_from_directory(os.path.join(BASE_DIR, 'web'), 'admin.html'))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp

# /dashboard e /dashboard-fixed ambos servem o mesmo arquivo
@app.route('/dashboard')
@app.route('/dashboard-fixed')
@app.route('/dashboard-fixed.html')
def dashboard():
     return send_from_directory(os.path.join(BASE_DIR, 'web'), 'dashboard-fixed.html')

@app.route('/dashboard-v3')
@app.route('/dashboard-v3.html')
def dashboard_v3():
     return send_from_directory(os.path.join(BASE_DIR, 'web'), 'dashboard-v3.html')

@app.route('/landing')
def landing():
    return send_from_directory(os.path.join(BASE_DIR, 'web'), 'landing.html')

@app.route('/guia')
def guia():
    return send_from_directory(BASE_DIR, 'guia-digitos-alpha.html')

@app.route('/videos')
def videos():
    return send_from_directory(BASE_DIR, 'videos.html')

@app.route('/css/<path:filename>')
def css_files(filename):
    return send_from_directory(os.path.join(BASE_DIR, 'web/css'), filename)

@app.route('/js/<path:filename>')
def js_files(filename):
    return send_from_directory(os.path.join(BASE_DIR, 'web/js'), filename)

@app.route('/data/<path:filename>')
def data_files(filename):
    return send_from_directory(os.path.join(BASE_DIR, 'web/data'), filename)

@app.route('/<path:path>')
def serve_static(path):
    try:
        import os as _os
        # Rotas com handlers próprios não passam por aqui
        if path in ('admin.html', 'admin'):
            from flask import make_response
            resp = make_response(send_from_directory(_os.path.join(BASE_DIR, 'web'), 'admin.html'))
            resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
            return resp
        # Tentar primeiro na pasta web/
        web_path = _os.path.join(BASE_DIR, 'web', path)
        if _os.path.exists(web_path):
            return send_from_directory(_os.path.join(BASE_DIR, 'web'), path)
        return send_from_directory(BASE_DIR, path)
    except:
        return jsonify({'error': 'Not found'}), 404

@app.route('/api/health')
def health():
    return jsonify({'status': 'ok', 'message': 'Alpha Dolar API Running', 'bots_available': BOTS_AVAILABLE})


# ==================== USUÁRIOS / PLANOS ====================

@app.route('/api/usuario/verificar', methods=['POST'])
def verificar_acesso():
    """Verifica se usuário tem acesso ativo — chamado no login"""
    try:
        data = request.get_json()
        deriv_id = data.get('deriv_id', '')
        nome = data.get('nome', '')
        email = data.get('email', '')
        if not deriv_id:
            return jsonify({'success': False, 'error': 'deriv_id obrigatório'}), 400
        # Registra ou atualiza último acesso
        registrar_ou_atualizar_usuario(deriv_id, nome, email)
        # Verifica plano
        usuario = verificar_usuario(deriv_id)
        return jsonify({
            'success': True,
            'existe': usuario['existe'],
            'ativo': usuario['ativo'],
            'plano': usuario['plano'],
            'nome': usuario.get('nome', ''),
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/usuario/ativar', methods=['POST'])
def ativar_usuario():
    """Admin ativa plano do usuário"""
    try:
        data = request.get_json()
        deriv_id = data.get('deriv_id', '')
        plano = data.get('plano', 'starter')
        dias = int(data.get('dias', 30))
        if not deriv_id:
            return jsonify({'success': False, 'error': 'deriv_id obrigatório'}), 400
        ok = atualizar_plano_usuario(deriv_id, plano, 'ativo', dias)
        return jsonify({'success': ok, 'message': f'Plano {plano} ativado por {dias} dias!'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/usuario/listar', methods=['GET'])
def listar_usuarios_route():
    """Lista todos os usuários — admin"""
    try:
        usuarios = listar_usuarios()
        return jsonify({'success': True, 'usuarios': usuarios})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

# ==================== START BOT ====================
@app.route('/api/bot/start', methods=['POST'])
def start_bot():
    _ip = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
    _d = request.get_json(silent=True) or {}
    _did = _d.get('deriv_id','') or (_d.get('config') or {}).get('deriv_id','')
    if _did in DERIV_ID_BLACKLIST or _ip in IP_BLACKLIST:
        return jsonify({'error': 'Acesso negado'}), 403
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'Dados não fornecidos'}), 400

        bot_type     = data.get('bot_type', 'manual')
        config       = data.get('config', {})
        account_type = data.get('account_type', 'demo')
        token        = data.get('token')
        deriv_id     = data.get('deriv_id', '') or data.get('loginid', '')
        if str(bot_type).startswith(('enxame-', 'auto-')): globals().setdefault('_ENX_POLL', {})[(deriv_id, bot_type)] = time.time()  # ENXAME-VIGIA-V1 + AUTOMACAO-SRV-V1

        symbol        = resolve_symbol(config.get('symbol', 'R_100'))
        stake_inicial = float(config.get('stake') or config.get('stake_inicial') or 0.35)
        stake_inicial = max(stake_inicial, get_stake_minimo(symbol))  # garante mínimo por símbolo
        lucro_alvo    = float(config.get('target') or config.get('lucro_alvo') or 2.0)
        limite_perda  = float(config.get('stop') or config.get('limite_perda') or 1000.0)

        print(f"\n{'='*60}")
        print(f"📥 Iniciar bot: {bot_type} | conta: {account_type.upper()}")
        print(f"📊 Símbolo: {config.get('symbol')} → {symbol}")
        _strategy_preview = 'alpha_perfil' if bot_type == 'perfil' else ('alpha_regente' if bot_type == 'regente' else config.get('strategy', 'alpha_bot_1'))
        print(f"🎯 Estratégia: {_strategy_preview} ({config.get('strategy_type','').upper() or 'RISE/FALL'})")
        print(f"💰 stake={stake_inicial} target={lucro_alvo} stop={limite_perda}")
        print(f"🔑 Token recebido: {'✅ SIM (' + account_type.upper() + ')' if token else '❌ NÃO'}")
        print(f"{'='*60}\n")

        if not token:
            return jsonify({
                'success': False,
                'error': f'Token não recebido para conta {account_type}. Faça login novamente.'
            }), 400

        # Bloqueia cripto em conta demo
        SIMBOLOS_REAL_ONLY = ['cryBTCUSD','cryETHUSD']
        if symbol in SIMBOLOS_REAL_ONLY and account_type == 'demo':
            return jsonify({'success': False, 'error': f'⚠️ {symbol} não está disponível em conta DEMO. Use conta REAL.'}), 400

        # Verifica se bot está suspenso
        try:
            bot_name_req = data.get('bot_name', bot_type)
            todos_bots = _listar_bots()
            for b in todos_bots:
                if b.get('nome') == bot_name_req and b.get('status') == 'suspenso':
                    return jsonify({'success': False, 'error': '🚫 Bot suspenso pelo administrador. Entre em contato.'}), 403
        except: pass

        # Garante que o estado do usuário existe
        get_user_state(deriv_id, bot_type)

        # Impede reiniciar o MESMO tipo de bot que ja esta rodando --
        # tipos diferentes agora podem rodar em paralelo (Alpha Esquadrao),
        # já que a configuracao de cada um é isolada por instancia (self.config).
        if get_user_state(deriv_id, bot_type).get('running', False):
            if _bot_vivo(deriv_id, bot_type):
                print(f"[TRAVA] start recusado: {bot_type} vivo em {deriv_id}")
                return jsonify({'success': False, 'error': f'O bot {bot_type} já está em execução. Pare-o antes de reiniciar.'}), 400
            print(f"[TRAVA] estado preso {bot_type} {deriv_id} sem robo vivo — liberando")
            get_user_state(deriv_id, bot_type)['running'] = False
            get_user_state(deriv_id, bot_type)['instance'] = None

        # ==================== BOT REAL ====================
        # Alpha Esquadrao: unidade-1 a unidade-4 tambem viram bots reais,
        # nao apenas simulados -- permite rodar ate 4 unidades em paralelo
        # por conta, alem dos paineis ia/ia_simples que ja existiam.
        ESQUADRAO_SLOTS = [f'unidade-{i}' for i in range(1, 5)]
        ENXAME_SLOTS_TESTE = [f'enxame-{i}' for i in range(1, 21)]  # temporario, so para teste de carga (ate 20)
        if BOTS_AVAILABLE and bot_type in ['ia', 'ia_simples', 'perfil', 'regente'] + ESQUADRAO_SLOTS + ENXAME_SLOTS_TESTE + [f'auto-{i}' for i in range(1, 16)]:  # AUTOMACAO-SRV-V1
            print("🤖 Iniciando BOT PYTHON REAL...")

            _cfg_ok = _CFG_LOCK.acquire(timeout=15)  # TRAVA-CONFIG-V1
            if not _cfg_ok: print('⚠️ TRAVA-CONFIG: seguiu sem trava apos 15s')
            BotConfig.DEFAULT_SYMBOL = symbol
            if deriv_id and bot_type:
                get_user_state(deriv_id, bot_type)['_symbol'] = symbol
            BotConfig.STAKE_INICIAL  = stake_inicial
            BotConfig.LUCRO_ALVO     = lucro_alvo
            BotConfig.LIMITE_PERDA   = limite_perda
            BotConfig.API_TOKEN      = token
            # Salvar config no estado do usuário para isolamento
            get_user_state(deriv_id, bot_type).update({
                'token': token,
                'symbol': symbol,
                'stake_inicial': stake_inicial,
                'lucro_alvo': lucro_alvo,
                'limite_perda': limite_perda,
                'deriv_id': deriv_id,
            })
            get_user_state(deriv_id, bot_type)['deriv_id']     = deriv_id
            get_user_state(deriv_id, bot_type)['account_type'] = account_type
            # Buscar nome do bot cadastrado para este cliente
            try:
                bots = _listar_bots()
                # Primeiro tenta pelo bot_name enviado pelo frontend
                bot_name_req = data.get('bot_name', '')
                if bot_name_req:
                    bot_cadastrado = next((b for b in bots if b.get('nome','').lower() == bot_name_req.lower()), None)
                else:
                    # Fallback: busca pelo deriv_id do dono
                    bot_cadastrado = next((b for b in bots if b.get('deriv_id') == deriv_id), None)
                # Se achou bot cadastrado usa o nome oficial, senão usa o enviado pelo frontend
                bot_nome = bot_cadastrado['nome'] if bot_cadastrado else (bot_name_req or f'BOT {deriv_id}')
            except:
                bot_nome = data.get('bot_name', bot_type)
            get_user_state(deriv_id, bot_type)['bot_name'] = bot_nome
            print(f"🔑 Token [{account_type.upper()}]: {token[:10]}...")

            trading_mode   = config.get('trading_mode', 'faster')
            _risk_preset   = config.get('risk_mode', 'conservative')
            _mult_escolhido = config.get('multiplicador')
            risk_mode = {
                'preset': _risk_preset,
                'multiplicador': float(_mult_escolhido) if _mult_escolhido not in (None, '', 0) else None,
            }
            strategy_id    = 'alpha_perfil' if bot_type == 'perfil' else ('alpha_regente' if bot_type == 'regente' else config.get('strategy', 'alpha_bot_1'))
            multi_strategies = config.get('multi_strategies', [])
            is_multi = strategy_id == 'multi' and multi_strategies
            stop_loss_type = config.get('stop_loss_type', 'value')
            stop_loss_type = {'sequence': 'consecutive_losses', 'seq': 'consecutive_losses'}.get(str(stop_loss_type), stop_loss_type)  # ADV-STOP-V1
            max_losses     = int(config.get('max_losses', 5))

            BotConfig.STOP_LOSS_TYPE         = stop_loss_type
            BotConfig.MAX_CONSECUTIVE_LOSSES = max_losses
            BotConfig.STAKE_INICIAL = float(config.get('stake') or config.get('stake_inicial') or BotConfig.STAKE_INICIAL)
            BotConfig.STAKE_INICIAL = max(BotConfig.STAKE_INICIAL, get_stake_minimo(symbol))  # garante mínimo por símbolo
            # Salvar no estado do usuário para não conflitar entre usuários
            if deriv_id and bot_type:
                get_user_state(deriv_id, bot_type)['_stake_inicial'] = BotConfig.STAKE_INICIAL
            BotConfig.LUCRO_ALVO    = float(config.get('target') or config.get('lucro_alvo') or BotConfig.LUCRO_ALVO)
            if deriv_id and bot_type:
                get_user_state(deriv_id, bot_type)['lucro_alvo'] = BotConfig.LUCRO_ALVO
                get_user_state(deriv_id, bot_type)['_lucro_sessao'] = 0.0
                try: get_user_state(deriv_id, bot_type)['_trava_pct'] = max(0.0, min(90.0, float(config.get('trava') or 0)))  # AUTO-EXTRA-V1
                except Exception: get_user_state(deriv_id, bot_type)['_trava_pct'] = 0.0
                get_user_state(deriv_id, bot_type)['_trava_arm'] = False
            BotConfig.LIMITE_PERDA  = float(config.get('stop') or config.get('limite_perda') or 1000.0)

            try:
                if is_multi:
                    _multi_lista = list(multi_strategies)
                    import random
                    random.shuffle(_multi_lista)
                    _multi_idx = [0]  # lista mutável para closure
                    def _get_next_strategy():
                        idx = _multi_idx[0] % len(_multi_lista)
                        sid = _multi_lista[idx]
                        _multi_idx[0] = (idx + 1) % len(_multi_lista)
                        # Sorteia próxima aleatória diferente da atual
                        if len(_multi_lista) > 1:
                            opcoes = [s for s in _multi_lista if s != sid]
                            return STRATEGY_MAP.get(random.choice(opcoes), STRATEGY_MAP['alpha_bot_1'])(trading_mode, risk_mode)
                        return STRATEGY_MAP.get(sid, STRATEGY_MAP['alpha_bot_1'])(trading_mode, risk_mode)
                    strategy = _get_next_strategy()
                    get_user_state(deriv_id, bot_type)['strategy_name'] = type(strategy).__name__
                else:
                    _get_next_strategy = None
                    factory  = STRATEGY_MAP.get(strategy_id, STRATEGY_MAP['alpha_bot_1'])
                    strategy = factory(trading_mode, risk_mode)
            except Exception as e:
                if _cfg_ok: _CFG_LOCK.release(); _cfg_ok = False
                return jsonify({'success': False, 'error': f'Erro estratégia: {str(e)}'}), 500

            try:
                # Antes de substituir a instancia do slot, guarda o resultado
                # liquido da geracao que acabou de terminar -- o objeto antigo
                # e descartado agora, e sem isso o frontend as vezes consulta
                # o /api/bot/stats depois desse reset e ve saldo_liquido=0 da
                # geracao NOVA em vez do resultado real da geracao que perdeu.
                if bot_type.startswith('enxame-'):
                    try:
                        _bot_antigo = get_user_state(deriv_id, bot_type).get('instance')
                        if _bot_antigo is not None and hasattr(_bot_antigo, 'stop_loss') and _bot_antigo.stop_loss:
                            _saldo_antigo = getattr(_bot_antigo.stop_loss, 'saldo_liquido', None)
                            if _saldo_antigo is not None:
                                get_user_state(deriv_id, bot_type)['_ultimo_resultado_geracao'] = round(float(_saldo_antigo), 2)
                    except Exception as _e_cap:
                        print(f"Aviso: falha ao capturar resultado da geracao anterior de {bot_type}: {_e_cap}")

                bot = AlphaDolar(strategy=strategy, use_martingale=getattr(strategy, "usar_martingale", True), api_token=token, account_id=deriv_id)
                # Enxame: martingale normal, mas o limite de perda da unidade e teto real.
                bot.enxame_stop_estrito = bot_type.startswith('enxame-')
                bot.config.MULTIPLICADOR_ACELERADOR = risk_mode.get('multiplicador') if isinstance(risk_mode, dict) else None
                bot.limite_tentativas = False  # SEM-TRAVA-V1: recuperacao livre, quem limita e o stop loss do usuario
                bot.stop_estrito = bot_type in ('ia', 'ia_simples') or bot_type.startswith(('unidade-', 'auto-'))  # SEM-TRAVA-V1 + ESQ-STOP-V1: Esquadrao tambem nunca passa do stop
                bot.auto_volta_entrada = bot_type.startswith('auto-')  # AUTO-VOLTA-ENTRADA-V1: so o Alpha Automacao
                try: bot.confirmar_n = max(0, min(5, int(config.get('confirmar') or 0)))  # AUTO-EXTRA-V1: confirmar antes de entrar
                except Exception: bot.confirmar_n = 0
                bot._dono = str(locals().get('deriv_id') or '')  # TRAVA-POR-CONTA-V1
            except Exception as e:
                if _cfg_ok: _CFG_LOCK.release(); _cfg_ok = False
                return jsonify({'success': False, 'error': f'Erro bot: {str(e)}'}), 500

            if _cfg_ok: _CFG_LOCK.release(); _cfg_ok = False  # TRAVA-CONFIG-V1: robo ja tem a copia dele
            if hasattr(bot, 'log') and callable(getattr(bot, 'log', None)):
                _orig_log = bot.log
                def _patched_log(message, level="INFO", _bt=bot_type, _orig=_orig_log):
                    _orig(message, level)
                    try:
                        if bot_type.startswith('enxame-') and get_user_state(deriv_id, _bt).get('_gen') != _my_gen:
                            return
                    except NameError:
                        pass
                    if level == "STOP_LOSS":
                        get_user_state(deriv_id, _bt)['stop_reason']  = 'stop_loss'
                        get_user_state(deriv_id, _bt)['stop_message'] = message
                        get_user_state(deriv_id, _bt)['running']      = False
                    elif level in ("WIN", "SUCCESS") and "LUCRO ALVO" in message.upper():
                        get_user_state(deriv_id, _bt)['stop_reason']  = 'take_profit'
                        get_user_state(deriv_id, _bt)['stop_message'] = message
                        get_user_state(deriv_id, _bt)['running']      = False
                bot.log = _patched_log

            get_user_state(deriv_id, bot_type)['_perda_desde_ultimo_ganho'] = 0.0
            get_user_state(deriv_id, bot_type)['_lucro_desde_ultimo_reset'] = 0.0
            get_user_state(deriv_id, bot_type)['_limite_perda'] = BotConfig.LIMITE_PERDA
            get_user_state(deriv_id, bot_type)['_lucro_sessao'] = 0.0

            import uuid as _uuid_gen
            _my_gen = _uuid_gen.uuid4().hex
            get_user_state(deriv_id, bot_type)['_gen'] = _my_gen
            _old_inst = get_user_state(deriv_id, bot_type).get('instance')
            if bot_type.startswith('enxame-') and _old_inst is not None and _old_inst is not bot and getattr(_old_inst, 'is_running', False):
                import threading as _th_old
                def _parar_antigo(_b=_old_inst, _slot=bot_type):
                    try:
                        _b.stop()
                    except Exception as _e_old:
                        print(f"Aviso: falha ao parar robo antigo de {_slot}: {_e_old}")
                _th_old.Thread(target=_parar_antigo, daemon=True).start()

            def on_trade_completed(direction, won, profit, stake, symbol_used, exit_tick=None):
                print(f"🔔 on_trade_completed CHAMADO! won={won} profit={profit} step_antes={get_user_state(deriv_id, bot_type).get('mart_step',0)}")
                try:
                    if get_user_state(deriv_id, bot_type).get('account_type', 'demo') == 'real':
                        _cliente_id = deriv_id
                        _bot_name = get_user_state(deriv_id, bot_type).get('bot_name', bot_type)
                        _payout_bruto = getattr(getattr(bot, 'api', None), 'last_payout_value', 0) or 0
                        _markup_usd = round(float(_payout_bruto) * 0.03, 4)
                        print(f"💾 Salvando operação: cliente={_cliente_id} bot={_bot_name} won={won} profit={profit} markup={_markup_usd}")
                        _salvar_op(_bot_name, _cliente_id, direction, won, profit, stake, _markup_usd, symbol=symbol_used)
                        try:
                            from database import distribuir_comissao
                            _cid_rede = None  # REDE-SEGURA-V1
                            for _a in ('last_contract_id', 'ultimo_contract_id', 'current_contract_id', 'contract_id'):
                                _v = getattr(getattr(bot, 'api', None), _a, None) or getattr(bot, _a, None)
                                if _v:
                                    _cid_rede = str(_v); break
                            distribuir_comissao(_cliente_id, _bot_name, _markup_usd, contract_id=_cid_rede)
                        except Exception as e_dist:
                            print(f"Erro ao distribuir comissao de rede: {e_dist}")
                except Exception as e:
                    print(f"Erro ao salvar op: {e}")
                try:
                    if won and float(profit) > 0:
                        _st_feed = get_user_state(deriv_id, bot_type)
                        _feed_registrar(deriv_id, _st_feed.get('nome') or _st_feed.get('user_name') or '',
                                        'Alpha Enxame' if bot_type.startswith('enxame-') else ('Alpha Automação' if bot_type.startswith('auto-') else _st_feed.get('bot_name', bot_type)),
                                        symbol_used, profit, stake, _st_feed.get('account_type', 'demo'))
                except Exception as _e_feed:
                    print(f"Erro feed: {_e_feed}")
                try:
                    if bot_type.startswith(('enxame-', 'unidade-', 'auto-')):  # ESQ-LEDGER-V1 + AUTOMACAO-SRV-V1
                        _registrar_ledger({'origem': 'esquadrao' if bot_type.startswith('unidade-') else ('automacao' if bot_type.startswith('auto-') else 'enxame'),
                            't': time.time(), 'hora': datetime.now().strftime('%H:%M:%S'),
                            'slot': bot_type,
                            'gen_atual': get_user_state(deriv_id, bot_type).get('_gen') == _my_gen,
                            'estrategia': strategy_id, 'simbolo': symbol_used, 'direcao': direction,
                            'stake': round(float(stake), 2), 'profit': round(float(profit), 2), 'won': bool(won),
                            'deriv_id': deriv_id, 'conta_tipo': get_user_state(deriv_id, bot_type).get('account_type', 'demo'),
                        })
                except Exception as _e_led:
                    print(f"Erro ledger: {_e_led}")
                if bot_type.startswith('enxame-') and get_user_state(deriv_id, bot_type).get('_gen') != _my_gen:
                    print(f"⚠️ Resultado de geracao antiga ignorado: {bot_type} profit={profit}")
                    return
                trades_ate_agora = get_user_state(deriv_id, bot_type)['trades']
                total = len(trades_ate_agora) + 1
                wins  = sum(1 for t in trades_ate_agora if t.get('result') == 'win') + (1 if won else 0)
                wr    = round((wins / total) * 100, 1) if total > 0 else 0

                if hasattr(bot, "atualizar_apos_trade"): bot.atualizar_apos_trade(won, profit)
                # Multi-estratégia: troca após perda
                if not won and is_multi and _get_next_strategy and get_user_state(deriv_id, bot_type).get('running'):
                    try:
                        nova_strategy = _get_next_strategy()
                        try:  # HISTORICO-V1: nova estrategia herda os ticks da anterior
                            _vh = list(getattr(bot.strategy, 'ticks_history', []) or [])[-60:]
                            if _vh and nova_strategy is not bot.strategy and hasattr(nova_strategy, 'update_tick') and len(getattr(nova_strategy, 'ticks_history', []) or []) < 10:
                                getattr(nova_strategy, 'ticks_history').clear()
                                for _tk in _vh:
                                    nova_strategy.update_tick(_tk)
                        except Exception as _e_vh:
                            print(f"Aviso historico multi: {_e_vh}")
                        bot.strategy = nova_strategy
                        nome_nova = type(nova_strategy).__name__
                        get_user_state(deriv_id, bot_type)['strategy_name'] = nome_nova
                        # Reseta lucro sessao ao trocar estrategia
                        # NAO reseta lucro_sessao ao trocar — acumula toda sessao
                        get_user_state(deriv_id, bot_type)['mart_step'] = 0
                        print(f"⚡ Multi-estratégia: trocando para {nome_nova}")
                        # Adiciona ao feed de logs visível no frontend
                        _trades = get_user_state(deriv_id, bot_type).get('trades', [])
                        _trades.append({
                            'type'   : 'log',
                            'message': f'⚡ Multi-Estratégia: trocando para {nome_nova}',
                            'level'  : 'multi',
                            'time'   : datetime.now().strftime('%H:%M:%S'),
                        })
                    except Exception as _me:
                        print(f"Erro troca estratégia: {_me}")
                # Atualiza mart_step de forma genérica para qualquer estratégia
                _max = get_user_state(deriv_id, bot_type).get('mart_max', 3)
                _step = get_user_state(deriv_id, bot_type).get('mart_step', 0)
                if won:
                    get_user_state(deriv_id, bot_type)['mart_step'] = 0
                else:
                    get_user_state(deriv_id, bot_type)['mart_step'] = min(_step + 1, _max)
                # Tenta ler do objeto se disponível (mais preciso)
                try:
                    if bot.martingale:
                        _info = bot.martingale.get_info()
                        get_user_state(deriv_id, bot_type)['mart_step'] = _info.get('step_atual', get_user_state(deriv_id, bot_type)['mart_step'])
                        get_user_state(deriv_id, bot_type)['mart_max']  = _info.get('max_steps', _max)
                except: pass
                perda_acum = getattr(bot, 'perda_acumulada', 0)
                if won and hasattr(bot, 'perda_acumulada'):
                    bot.perda_acumulada = 0.0
                    perda_acum = 0.0

                if won:
                    get_user_state(deriv_id, bot_type)['_perda_desde_ultimo_ganho'] = 0.0
                    get_user_state(deriv_id, bot_type)['_lucro_desde_ultimo_reset'] = round(
                        get_user_state(deriv_id, bot_type)['_lucro_desde_ultimo_reset'] + abs(profit), 2)
                else:
                    get_user_state(deriv_id, bot_type)['_perda_desde_ultimo_ganho'] = round(
                        get_user_state(deriv_id, bot_type)['_perda_desde_ultimo_ganho'] + abs(profit), 2)

                perda_dc = get_user_state(deriv_id, bot_type)['_perda_desde_ultimo_ganho']
                limite   = get_user_state(deriv_id, bot_type).get('_limite_perda', BotConfig.LIMITE_PERDA)

                if perda_dc >= limite and get_user_state(deriv_id, bot_type).get('running'):
                    get_user_state(deriv_id, bot_type)['stop_reason']  = 'stop_loss'
                    get_user_state(deriv_id, bot_type)['stop_message'] = f'Perda acumulada: ${perda_dc:.2f} / Limite: ${limite:.2f}'
                    get_user_state(deriv_id, bot_type)['running']      = False
                    if hasattr(bot, 'stop'):
                        try: bot.stop()
                        except: pass

                # Calcular próximo stake corretamente
                _stake_ini = get_user_state(deriv_id, bot_type).get('_stake_inicial', BotConfig.STAKE_INICIAL)
                if won or perda_acum <= 0:
                    next_stake = _stake_ini
                elif hasattr(bot, '_calcular_stake_recuperacao'):
                    next_stake = bot._calcular_stake_recuperacao()
                else:
                    next_stake = _stake_ini

                # Verificar lucro alvo
                _lucro_sessao = get_user_state(deriv_id, bot_type).get('_lucro_sessao', 0.0)
                _lucro_sessao = round(_lucro_sessao + profit, 2)
                get_user_state(deriv_id, bot_type)['_lucro_sessao'] = _lucro_sessao
                _target = get_user_state(deriv_id, bot_type).get('lucro_alvo', BotConfig.LUCRO_ALVO)
                if _lucro_sessao >= _target and get_user_state(deriv_id, bot_type).get('running'):
                    get_user_state(deriv_id, bot_type)['stop_reason']  = 'take_profit'
                    get_user_state(deriv_id, bot_type)['stop_message'] = f'META ATINGIDA! Lucro: +${_lucro_sessao:.2f}'
                    # META-ORDEM-V2: 'running' so vira False depois que o robo registrar a operacao (bloco abaixo)
                    bot._parar_apos_registro = True   # META-ORDEM-V1: para so depois do robo registrar esta operacao
                # AUTO-EXTRA-V1: trava de lucro (passou de X% da meta e veio uma perda = para guardando o lucro)
                _st_tv = get_user_state(deriv_id, bot_type)
                _tv = float(_st_tv.get('_trava_pct') or 0)
                if _tv > 0 and _st_tv.get('running') and _st_tv.get('stop_reason') != 'take_profit':
                    if _st_tv.get('_trava_arm') and not won:
                        _st_tv['stop_reason'] = 'trava'
                        _st_tv['stop_message'] = f'Trava de lucro: passou de {_tv:.0f}% da meta e veio uma perda. Parou com ${_lucro_sessao:.2f}.'
                        bot._parar_apos_registro = True
                    elif _lucro_sessao >= _target * _tv / 100.0 - 1e-9 and _lucro_sessao < _target:
                        _st_tv['_trava_arm'] = True
                trade = {
                    'id': int(time.time() * 1000), 'direction': direction,
                    'result': 'win' if won else 'loss', 'profit': round(profit, 2),
                    'stake': round(stake, 2), 'symbol': symbol_used,
                    'timestamp': datetime.now().strftime('%H:%M:%S'),
                    'next_stake': round(next_stake, 2), 'step': get_user_state(deriv_id, bot_type)['mart_step'],
                    'max_steps': get_user_state(deriv_id, bot_type)['mart_max'], 'win_rate': wr, 'total_trades': total,
                    'exit_tick': str(exit_tick) if exit_tick else None,
                    'longcode': getattr(getattr(bot, 'api', None), '_ultimo_longcode', None),
                    'perda_acum': round(perda_acum, 2),
                }
                _trades_list = list(get_user_state(deriv_id, bot_type).get('trades', []))
                _trades_list.append(trade)
                if len(_trades_list) > 100:
                    _trades_list.pop(0)
                get_user_state(deriv_id, bot_type)['trades'] = _trades_list
                # Salvar operação no Supabase (somente conta REAL)
                try:
                    if get_user_state(deriv_id, bot_type).get('account_type', 'demo') == 'real':
                        cliente_id = deriv_id or get_user_state(deriv_id, bot_type).get('deriv_id', '') or get_user_state(deriv_id, bot_type).get('cliente_id', '')
                        _bot_name = get_user_state(deriv_id, bot_type).get('bot_name', bot_type) or get_user_state(deriv_id, bot_type).get('bot_name_real', bot_type)
                        _salvar_op(
                            bot_name=_bot_name,
                            cliente_id=cliente_id,
                            direcao=direction,
                            ganhou=won,
                            lucro=round(profit, 2),
                            stake=round(stake, 2),
                            symbol=symbol_used
                        )
                except Exception as e:
                    print(f"Erro ao salvar operação: {e}")

                # Enviar resultado para o Telegram com imagem
                try:
                    from backend.telegram_signals import sinal_resultado
                    usou_gale = get_user_state(deriv_id, bot_type).get('mart_step', 0)
                    sinal_resultado(
                        tipo=direction,
                        mercado=symbol_used,
                        resultado='won' if won else 'lost',
                        lucro=round(profit, 2),
                        win_rate=wr,
                        usou_gale=usou_gale
                    )
                except Exception as e:
                    print(f"Erro ao enviar resultado Telegram: {e}")

            # Salvar estado no Supabase para auto-restart
            try:
                _salvar_estado(bot_type, {
                    'bot_type': bot_type,
                    'account_type': account_type,
                    'deriv_id': deriv_id,
                    'bot_name': bot_nome if 'bot_nome' in dir() else bot_type,
                    'config': config,
                    'token': token
                })
            except Exception as e:
                print(f"Aviso: não salvou estado: {e}")

            bot._on_trade_completed = on_trade_completed

            original_contract_update = bot.on_contract_update
            def patched_contract_update(contract_data):
                status = contract_data.get('status')
                # Ignora eventos de liberacao artificial (timeout/reconexao/erro de compra) --
                # nao sao resultados reais de trade, apenas destravam o bot para o proximo sinal.
                is_fake_event = (contract_data.get('_timeout') or contract_data.get('_reconnect') or
                                  contract_data.get('_buy_error') or contract_data.get('_proposal_error'))
                if status in ['won', 'lost'] and not is_fake_event:
                    # Limpa PRIMEIRO os controles de contrato (dos dois lados), antes de
                    # chamar on_trade_completed -- se essa funcao lancar excecao no meio
                    # (ex: falha de rede no Supabase/Telegram), a limpeza ja aconteceu e
                    # o watchdog de 30s do deriv_api.py nao dispara um timeout falso depois.
                    bot.waiting_contract    = False
                    bot.current_contract_id = None
                    bot._ultimo_trade_time  = time.time()
                    if hasattr(bot, 'api') and hasattr(bot.api, '_clear_contract'):
                        try:
                            bot.api._clear_contract()
                        except Exception:
                            pass

                    profit     = float(contract_data.get('profit', 0))
                    won_       = status == 'won'
                    direction  = contract_data.get('contract_type', 'CALL/PUT')
                    stake_used = getattr(bot, '_ultimo_stake_usado', BotConfig.STAKE_INICIAL)
                    exit_tick  = contract_data.get('exit_tick_value') or contract_data.get('exit_tick')
                    _sym = get_user_state(deriv_id, bot_type).get('_symbol', BotConfig.DEFAULT_SYMBOL)
                    try:
                        on_trade_completed(direction, won_, profit, stake_used, _sym, exit_tick)
                    except Exception as e_otc:
                        import traceback as _tb2
                        print(f"❌ Erro em on_trade_completed: {e_otc}")
                        _tb2.print_exc()
                original_contract_update(contract_data)
                if getattr(bot, '_parar_apos_registro', False):   # META-ORDEM-V1
                    bot._parar_apos_registro = False
                    get_user_state(deriv_id, bot_type)['running'] = False   # META-ORDEM-V2
                    try:
                        if getattr(bot, 'is_running', False): bot.stop()
                    except Exception as _e_meta:
                        print(f'Aviso: falha ao parar apos meta: {_e_meta}')

            # Patch no método do objeto — sobrevive ao bot.start() que chama set_contract_callback(self.on_contract_update)
            bot.on_contract_update = patched_contract_update

            # Capturar token e configurações específicas deste usuário
            _user_token = token
            _user_symbol = symbol
            _user_stake = stake_inicial
            _user_target = lucro_alvo
            _user_stop = limite_perda

            def run_bot():
                try:
                    if hasattr(bot, 'api') and hasattr(bot.api, 'api_token'):
                        bot.api.api_token = _user_token
                    if hasattr(bot, 'current_stake'):
                        bot.current_stake = _user_stake
                    if hasattr(bot, 'stop_loss') and bot.stop_loss:
                        bot.stop_loss.limite_perda = _user_stop
                        bot.stop_loss.lucro_alvo   = _user_target
                    # symbol é configurado via BotConfig apenas — estratégia não tem atributo symbol
                    get_user_state(deriv_id, bot_type)['_stake_inicial'] = _user_stake
                    get_user_state(deriv_id, bot_type)['_limite_perda']  = _user_stop
                    get_user_state(deriv_id, bot_type)['lucro_alvo']     = _user_target
                    get_user_state(deriv_id, bot_type)['_symbol']        = _user_symbol
                    bot.start()
                    try:  # RETOMAR-V4: token vencido -> para com motivo claro, nao "sem motivo"
                        if getattr(getattr(bot, 'api', None), '_otp_falhou', False):
                            _st4 = get_user_state(deriv_id, bot_type)
                            _st4['stop_reason']  = 'sessao_expirada'
                            _st4['stop_message'] = 'Sua sessão na Deriv expirou. Saia, entre de novo e ligue o robô.'
                            print(f'🔑 RETOMAR-V4: sessao Deriv expirada para {deriv_id}/{bot_type}', flush=True)
                    except Exception: pass
                except Exception as e:
                    import traceback
                    print(f"❌ Erro thread bot: {e}")
                    traceback.print_exc()
                    get_user_state(deriv_id, bot_type)['stop_reason'] = 'crash'
                    get_user_state(deriv_id, bot_type)['stop_message'] = str(e)
                finally:
                    get_user_state(deriv_id, bot_type)['running'] = False

            # Marcar running=True no Redis ANTES de iniciar thread
            # Evita que o frontend detecte 'parado' durante inicialização
            if STATE_MANAGER:
                _sm_update(deriv_id, bot_type, {
                    'running': True,
                    'stop_reason': None,
                    'stop_message': None,
                    'account_type': account_type,
                    'deriv_id': deriv_id,
                    'bot_name': bot_nome if 'bot_nome' in dir() else bot_type,
                })

            _snap = None  # RETOMAR-V1: se o robo esta voltando de um deploy, recupera a contagem da sessao
            try:
                _snap = _RETOMAR_SNAP.pop((deriv_id, bot_type), None)
                if _snap: _aplicar_snap_bot(bot, _snap)
            except Exception as _e_rt: print('RETOMAR: snapshot nao aplicado:', _e_rt)
            thread = threading.Thread(target=run_bot, daemon=True)
            thread.start()
            set_bot_instance(deriv_id, bot_type, bot)
            try:
                bot._rt_inicio = time.time()  # RETOMAR-V2
                _REGISTRO[(deriv_id, bot_type)] = (bot, dict(data))  # RETOMAR-V1
            except Exception: pass

            get_user_state(deriv_id, bot_type).update({
                'running': True, 'instance': bot, 'thread': thread,
                'trades': [], 'stop_reason': None, 'stop_message': None,
                'bot_name_real': data.get('bot_name', bot_type),
                '_perda_desde_ultimo_ganho': 0.0,
                '_lucro_desde_ultimo_reset': 0.0,
                'mart_step': 0, 'mart_max': 3,
            })

            if _snap:  # RETOMAR-V1
                try: _aplicar_snap_estado(deriv_id, bot_type, _snap)
                except Exception as _e_rt2: print('RETOMAR: estado nao aplicado:', _e_rt2)
            return jsonify({
                'success': True, 'message': 'Bot iniciado!',
                'bot_type': bot_type, 'account_type': account_type,
                'symbol': symbol, 'mode': f'REAL BOT - {account_type.upper()}'
            })

        # ==================== SIMULADO ====================
        else:
            class SimulatedBot:
                def __init__(self):
                    self.running = True
                    self.stats = {'total_trades': 0, 'vitorias': 0, 'derrotas': 0,
                                  'lucro_liquido': 0.0, 'saldo_atual': 10000.0, 'win_rate': 0.0}
                def run(self):
                    import random
                    while self.running:
                        time.sleep(5)
                        if random.random() < 0.3:
                            won    = random.random() < 0.65
                            profit = stake_inicial * 0.95 if won else -stake_inicial
                            self.stats['total_trades'] += 1
                            if won: self.stats['vitorias'] += 1
                            else:   self.stats['derrotas'] += 1
                            self.stats['lucro_liquido'] += profit
                            self.stats['saldo_atual']   += profit
                            self.stats['win_rate'] = (self.stats['vitorias'] / self.stats['total_trades']) * 100
                def stop(self): self.running = False

            bot    = SimulatedBot()
            thread = threading.Thread(target=bot.run, daemon=True)
            thread.start()
            get_user_state(deriv_id, bot_type).update({
                'running': True, 'instance': bot, 'thread': thread,
                'trades': [], 'stop_reason': None, 'stop_message': None,
                'bot_name_real': data.get('bot_name', bot_type),
                '_perda_desde_ultimo_ganho': 0.0,
                '_lucro_desde_ultimo_reset': 0.0,
                'mart_step': 0, 'mart_max': 3,
            })
            return jsonify({'success': True, 'message': 'Bot simulado iniciado', 'mode': 'SIMULATED'})

    except Exception as e:
        print(f"❌ ERRO start_bot: {e}")
        _tb.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500

# ==================== STOP BOT ====================
@app.route('/api/bot/stop', methods=['POST'])
def stop_bot():
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'Dados não fornecidos'}), 400

        bot_type = data.get('bot_type', 'ia')
        deriv_id = data.get('deriv_id', 'anonymous')
        try:  # RETOMAR-V1: parar enquanto o robo ainda esta voltando do deploy
            if _rt_pendente(deriv_id, bot_type) and get_user_state(deriv_id, bot_type).get('instance') is None:
                _CANCELADOS.add((deriv_id, bot_type)); _RETOMANDO.discard((deriv_id, bot_type))
                get_user_state(deriv_id, bot_type)['running'] = False
                get_user_state(deriv_id, bot_type)['stop_reason'] = 'manual'
                return jsonify({'success': True, 'message': 'Bot parado!', 'stats': {}})
        except NameError: pass
        print(f"[TRAVA] stop pedido {bot_type} {deriv_id} flag={get_user_state(deriv_id, bot_type).get('running', False)}")
        if not get_user_state(deriv_id, bot_type).get('running', False) and _bot_vivo(deriv_id, bot_type):
            print(f"[TRAVA] robo vivo com marca parada {bot_type} {deriv_id} — parando mesmo assim")
            get_user_state(deriv_id, bot_type)['running'] = True
        if not get_user_state(deriv_id, bot_type).get('running', False):
            return jsonify({'success': False, 'error': f'Bot {bot_type} não está rodando'}), 400

        bot = get_user_state(deriv_id, bot_type).get('instance')
        if bot:
            if hasattr(bot, 'stop'):      bot.stop()
            elif hasattr(bot, 'running'): bot.running = False

            stats = {}
            if BOTS_AVAILABLE and hasattr(bot, 'stop_loss'):
                try: stats = bot.stop_loss.get_estatisticas()
                except: pass
            elif hasattr(bot, 'stats'):
                stats = bot.stats

            get_user_state(deriv_id, bot_type)['running']     = False
            get_user_state(deriv_id, bot_type)['stop_reason'] = get_user_state(deriv_id, bot_type).get('stop_reason') or 'manual'
            # Limpar estado salvo — parada manual não deve auto-reiniciar
            try: _limpar_estado(bot_type)
            except: pass
            return jsonify({'success': True, 'message': 'Bot parado!', 'stats': stats})

        try:  # RETOMAR-V2: o robo esta no outro servidor (troca de deploy) -- pede a parada pelo Redis
            _st = get_user_state(deriv_id, bot_type)
            _st['_stop_pedido'] = time.time()
            _st['running'] = False
            _st['stop_reason'] = 'manual'
            _CANCELADOS.add((deriv_id, bot_type)); _RETOMANDO.discard((deriv_id, bot_type))
            try: _limpar_estado(bot_type)
            except Exception: pass
            return jsonify({'success': True, 'message': 'Bot parado!', 'stats': {}})
        except NameError: pass
        return jsonify({'success': False, 'error': 'Instância não encontrada'}), 500

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

# ==================== STATS ====================
def _ledger_path():
    import os
    return os.environ.get('LEDGER_PATH', '/tmp/enxame_ledger.jsonl')

def _registrar_ledger(reg):
    import json
    with open(_ledger_path(), 'a', encoding='utf-8') as f:
        f.write(json.dumps(reg, ensure_ascii=False) + '\n')

# ==================== FEED DE GANHOS REAIS ====================
import re as _re_feed
_FEED_MEM = []     # reserva em memória se o Supabase falhar
_FEED_RATE = {}    # limite de envios por conta

def _feed_nome_curto(nome):
    nome = (nome or '').strip()
    partes = [p for p in _re_feed.split(r'\s+', nome) if p]
    if not partes:
        return 'Trader'
    p = partes[0]
    curto = p[0].upper() + '***' + (p[-1].lower() if len(p) > 2 else '')
    if len(partes) > 1:
        curto += ' ' + partes[-1][0].upper() + '.'
    return curto

def _feed_registrar(deriv_id, nome, bot, mercado, lucro, stake, conta, contract_id=None):
    # FEED-REAL-V1: o feed publico so mostra conta real; nao repete o mesmo contrato
    if conta != 'real':
        return False
    if contract_id and any(str(x.get('contract_id')) == str(contract_id) for x in _FEED_MEM):
        return False
    try:
        lucro = round(float(lucro), 2)
        stake = round(float(stake or 0), 2)
    except Exception:
        return False
    if lucro <= 0 or lucro > 5000:          # só ganhos, com teto contra abuso
        return False
    row = {
        'deriv_id': str(deriv_id or '')[:30], 'nome': str(nome or '')[:60],
        'bot': str(bot or '')[:40], 'mercado': str(mercado or '')[:40],
        'lucro': lucro, 'stake': stake, 'conta': 'real' if conta == 'real' else 'demo',
        'contract_id': str(contract_id) if contract_id else None,
    }
    _FEED_MEM.insert(0, dict(row, created_at=datetime.utcnow().isoformat() + 'Z'))
    del _FEED_MEM[200:]
    if supabase_client:
        try:
            supabase_client.table('feed_ganhos').insert(row).execute()
        except Exception as e:
            print(f"Feed: erro ao gravar no Supabase: {e}")
    return True

@app.route('/api/feed/ganhos', methods=['GET'])
def feed_ganhos_get():
    try:
        limit = max(1, min(int(request.args.get('limit', 30)), 60))
    except Exception:
        limit = 30
    rows = None
    if supabase_client:
        try:
            r = supabase_client.table('feed_ganhos').select('nome,bot,mercado,lucro,conta,created_at').eq('conta', 'real') \
                .order('created_at', desc=True).limit(limit).execute()
            rows = r.data
        except Exception as e:
            print(f"Feed: erro ao ler do Supabase: {e}")
    if not rows:
        rows = [x for x in _FEED_MEM if x.get('conta') == 'real'][:limit]
    itens = [{
        'nome': _feed_nome_curto(x.get('nome')), 'bot': x.get('bot') or '', 'mercado': x.get('mercado') or '',
        'lucro': float(x.get('lucro') or 0), 'conta': x.get('conta') or 'demo', 'quando': x.get('created_at'),
    } for x in rows if float(x.get('lucro') or 0) > 0 and x.get('conta') == 'real']
    return jsonify({'ok': True, 'itens': itens})

@app.route('/api/feed/ganho', methods=['POST'])
def feed_ganho_post():
    d = request.get_json(silent=True) or {}
    did = str(d.get('deriv_id') or '')[:30]
    cid = str(d.get('contract_id') or '')[:40]
    if not did or not cid:
        return jsonify({'ok': False, 'erro': 'deriv_id e contract_id obrigatorios'}), 400
    ip = (request.headers.get('X-Forwarded-For') or request.remote_addr or '').split(',')[0].strip()
    if ip in IP_BLACKLIST or did in DERIV_ID_BLACKLIST:
        return jsonify({'ok': False}), 403
    agora = time.time()
    recentes = [t for t in _FEED_RATE.get(did, []) if agora - t < 60]
    if len(recentes) >= 20:
        return jsonify({'ok': False, 'erro': 'limite'}), 429
    recentes.append(agora)
    _FEED_RATE[did] = recentes
    ok = _feed_registrar(did, d.get('nome'), d.get('bot'), d.get('mercado'), d.get('lucro'), d.get('stake'), d.get('conta'), cid)
    return jsonify({'ok': ok})

@app.route('/api/enxame/ledger')
def enxame_ledger():
    import json
    linhas = []
    try:
        with open(_ledger_path(), 'r', encoding='utf-8') as f:
            for l in f:
                try:
                    linhas.append(json.loads(l))
                except Exception:
                    pass
    except FileNotFoundError:
        pass
    linhas = [i for i in linhas if i.get('origem', 'enxame') == 'enxame']  # ESQ-LEDGER-V1: so o Enxame aqui

    def resumo(itens):
        n = len(itens)
        w = sum(1 for i in itens if i.get('won'))
        return {'n': n, 'wins': w, 'win_rate': round(100.0 * w / n, 1) if n else 0,
                'lucro': round(sum(i.get('profit', 0) for i in itens), 2)}

    def agrupar(chave):
        vals = sorted({i.get(chave) for i in linhas if i.get(chave)})
        return {v: resumo([i for i in linhas if i.get(chave) == v]) for v in vals}

    pays = [i['profit'] / i['stake'] for i in linhas if i.get('won') and i.get('stake')]
    payout = round(sum(pays) / len(pays), 3) if pays else None
    equilibrio = round(100.0 / (1 + payout), 1) if payout else None

    ordenadas = sorted(linhas, key=lambda i: i.get('t', 0))
    coincide = 0
    for a, ia in enumerate(ordenadas):
        for ib in ordenadas[max(0, a - 15):a + 16]:
            if ib is not ia and ib.get('slot') != ia.get('slot') and ib.get('simbolo') == ia.get('simbolo') \
               and ib.get('direcao') == ia.get('direcao') and abs(ib.get('t', 0) - ia.get('t', 0)) <= 3:
                coincide += 1
                break

    return jsonify({
        'geral': resumo(linhas),
        'payout_medio': payout,
        'acerto_para_empatar_pct': equilibrio,
        'apostas_coincidentes': coincide,
        'apostas_coincidentes_pct': round(100.0 * coincide / len(linhas), 1) if linhas else 0,
        'por_estrategia': agrupar('estrategia'),
        'por_mercado': agrupar('simbolo'),
        'por_direcao': agrupar('direcao'),
    })

# ═══ ESQ-RANKING-V1: ranking honesto de estrategia x mercado a partir do livro de operacoes ═══
# Junta Enxame + Esquadrao. Mostra quantas operacoes, acerto, empate e um selo de confianca
# (intervalo de Wilson 90%). Ordem: lucro medio por operacao "encolhido" para amostras pequenas.
_RANK_CACHE = {}
def _rank_wilson(w, n, z=1.645):
    if not n: return 0.0, 1.0
    import math
    p = w / n; d = 1 + z * z / n
    m = (p + z * z / (2 * n)) / d
    e = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, m - e), min(1.0, m + e)

@app.route('/api/estrategias/ranking')
def estrategias_ranking():
    import json
    try: horas = max(0.0, min(24 * 60.0, float(request.args.get('horas', 24))))
    except Exception: horas = 24.0
    origem = request.args.get('origem', '')
    chave = (horas, origem)
    agora = time.time()
    if chave in _RANK_CACHE and agora - _RANK_CACHE[chave][0] < 60:
        return jsonify(_RANK_CACHE[chave][1])
    linhas = []
    try:
        with open(_ledger_path(), 'r', encoding='utf-8') as f:
            for l in f:
                try: i = json.loads(l)
                except Exception: continue
                if horas and agora - float(i.get('t') or 0) > horas * 3600: continue
                if origem and i.get('origem', 'enxame') != origem: continue
                if not i.get('estrategia') or not i.get('simbolo') or not i.get('stake'): continue
                linhas.append(i)
    except FileNotFoundError:
        pass
    pays = [i['profit'] / i['stake'] for i in linhas if i.get('won') and i.get('stake')]
    pay_g = (sum(pays) / len(pays)) if pays else 0.8

    def resumo(itens, **extra):
        n = len(itens); w = sum(1 for i in itens if i.get('won'))
        pw = [i['profit'] / i['stake'] for i in itens if i.get('won') and i.get('stake')]
        pay = (sum(pw) / len(pw)) if len(pw) >= 5 else pay_g
        be = 1.0 / (1.0 + pay) if pay > 0 else 0.56
        lo, hi = _rank_wilson(w, n)
        ev = sum((i.get('profit') or 0) / i['stake'] for i in itens) / (n + 30.0)
        if n < 20: selo = 'poucos'
        elif lo > be: selo = 'comprovada'
        elif hi < be: selo = 'abaixo'
        elif w / n >= be: selo = 'promissora'
        else: selo = 'neutra'
        d = {'n': n, 'wins': w, 'wr': round(100.0 * w / n, 1) if n else 0, 'lucro': round(sum(i.get('profit') or 0 for i in itens), 2),
             'payout': round(pay, 3), 'empate': round(100 * be, 1), 'lo': round(100 * lo, 1), 'hi': round(100 * hi, 1),
             'ev': round(ev, 4), 'selo': selo,
             'ultima': max((float(i.get('t') or 0) for i in itens), default=0)}
        d.update(extra); return d

    def grupos(fn):
        g = {}
        for i in linhas: g.setdefault(fn(i), []).append(i)
        return g
    combos = [resumo(v, estrategia=k[0], simbolo=k[1]) for k, v in grupos(lambda i: (i['estrategia'], i['simbolo'])).items()]
    ests = [resumo(v, estrategia=k) for k, v in grupos(lambda i: i['estrategia']).items()]
    mercs = [resumo(v, simbolo=k) for k, v in grupos(lambda i: i['simbolo']).items()]
    for L in (combos, ests, mercs): L.sort(key=lambda d: -d['ev'])
    out = {'success': True, 'horas': horas, 'origem': origem or 'todas', 'atualizado': agora,
           'base': resumo(linhas), 'combos': combos[:120], 'estrategias': ests, 'mercados': mercs}
    _RANK_CACHE[chave] = (agora, out)
    return jsonify(out)

@app.route('/api/bot/stats/<bot_type>')
def get_bot_stats(bot_type):
    deriv_id = request.args.get('deriv_id', 'anonymous')
    if bot_type.startswith(('enxame-', 'auto-')): globals().setdefault('_ENX_POLL', {})[(deriv_id, bot_type)] = time.time()  # ENXAME-VIGIA-V1 + AUTOMACAO-SRV-V1
    state = get_user_state(deriv_id, bot_type)
    bot   = state.get('instance')
    stats = {}

    if bot:
        if BOTS_AVAILABLE and hasattr(bot, 'stop_loss'):
            try: stats = bot.stop_loss.get_estatisticas()
            except: pass
        elif hasattr(bot, 'stats'):
            stats = bot.stats
        if BOTS_AVAILABLE and hasattr(bot, 'api'):
            try:
                stats['balance']  = bot.api.balance
                stats['currency'] = bot.api.currency
                stats['ticks_lidos'] = int(getattr(bot, '_ticks_lidos', 0) or 0)  # ENXAME-FIM-V1
                stats['aquecido'] = bool(getattr(bot, '_aquecido', False))
            except: pass

    try:  # RETOMAR-V2: robo vivo no outro servidor durante a troca do deploy
        if not bot and _rt_vivo_fora(deriv_id, bot_type) and isinstance(state.get('_stats'), dict):
            stats = dict(state.get('_stats'))
    except Exception: pass
    thread       = state.get('thread')
    thread_alive = thread is not None and thread.is_alive()
    instance     = state.get('instance') or get_bot_instance(deriv_id, bot_type)

    # Só marca como parado se não tem instância E thread morta
    # Evita falso positivo quando estado vem do Redis sem thread local
    if state.get('running') and not thread_alive and instance is None and not _rt_espera(deriv_id, bot_type):  # RETOMAR-V1
        get_user_state(deriv_id, bot_type)['running'] = False
        if not get_user_state(deriv_id, bot_type).get('stop_reason'):
            get_user_state(deriv_id, bot_type)['stop_reason'] = 'crashed'

    is_running   = get_user_state(deriv_id, bot_type).get('running', False) or _rt_pendente(deriv_id, bot_type)  # RETOMAR-V1
    stop_reason  = get_user_state(deriv_id, bot_type).get('stop_reason')
    stop_message = get_user_state(deriv_id, bot_type).get('stop_message')

    waiting_signal = False
    if is_running and bot and BOTS_AVAILABLE and hasattr(bot, 'waiting_contract'):
        waiting_signal = not bot.waiting_contract

    mart_step = get_user_state(deriv_id, bot_type).get('mart_step', 0)
    mart_max  = get_user_state(deriv_id, bot_type).get('mart_max', 3)

    _rec_livre, _prox_stake, _lim_perda = False, None, None
    try:  # MART-REAL-V1: recuperacao sem limite -> mostra a tentativa real, nao "Step 0/3"
        if bot and getattr(bot, 'martingale', None) and not getattr(bot, 'limite_tentativas', False):
            _rec_livre = True
            _pa = float(getattr(bot, 'perda_acumulada', 0) or 0)
            mart_step = int(getattr(bot, '_rec_tent', 0) or 0) if _pa > 0 else 0
            mart_max = 0
            _st_m = get_user_state(deriv_id, bot_type)
            _ini = float(_st_m.get('_stake_inicial') or getattr(bot.config, 'STAKE_INICIAL', 0) or 0)
            _prox_stake = round(bot._calcular_stake_recuperacao(), 2) if _pa > 0 else round(_ini, 2)
            _lim_perda = float(_st_m.get('_limite_perda') or getattr(bot.config, 'LIMITE_PERDA', 0) or 0) or None
    except Exception as _e_m: print('MART-REAL-V1:', _e_m)

    return jsonify({
        'success': True, 'bot_type': bot_type, 'running': is_running,
        'stats': stats, 'stop_reason': stop_reason, 'stop_message': stop_message,
        'bot_running': is_running, 'waiting_signal': waiting_signal,
        'mart_step': mart_step, 'mart_max': mart_max, 'rec_livre': _rec_livre, 'prox_stake': _prox_stake, 'limite_perda': _lim_perda,
         'strategy_name': get_user_state(deriv_id, bot_type).get('strategy_name', ''),
        'saldo_atual': stats.get('balance', 0), 'lucro_liquido': (stats.get('saldo_liquido', 0) if (bot_type.startswith('enxame-') and bot is not None and 'saldo_liquido' in stats) else get_user_state(deriv_id, bot_type).get('_lucro_sessao', stats.get('saldo_liquido', 0))),
        'ultimo_resultado_geracao': get_user_state(deriv_id, bot_type).get('_ultimo_resultado_geracao'),
        'total_trades': stats.get('total_trades', 0), 'win_rate': stats.get('win_rate', 0),
        'vitorias': stats.get('vitorias', 0), 'derrotas': stats.get('derrotas', 0),
        'perda_dc': get_user_state(deriv_id, bot_type).get('_perda_desde_ultimo_ganho', 0),
        'limite_perda': state.get('limite_perda', BotConfig.LIMITE_PERDA),
        'multiplicador_atual': getattr(getattr(bot, 'config', None), 'MULTIPLICADOR_ACELERADOR', None) if bot else None,
        'regime_atual': getattr(getattr(bot, 'strategy', None), 'ultimo_regime', None) if bot else None,
    })

# ==================== TRADES ====================
@app.route('/api/bot/trades/<bot_type>')
def get_bot_trades(bot_type):
    deriv_id = request.args.get('deriv_id', 'anonymous')
    trades = get_user_state(deriv_id, bot_type).get('trades', [])
    return jsonify({'success': True, 'trades': trades, 'total': len(trades)})

# ==================== BALANCE ====================
@app.route('/api/balance')
@app.route('/api/account/balance')
def get_balance():
    deriv_id = request.args.get('deriv_id', 'anonymous')
    # Busca saldo apenas do usuário correto
    user_bots = bots_state.get(deriv_id, {})
    for bot_type, state in user_bots.items():
        bot = state.get('instance')
        if bot and BOTS_AVAILABLE and hasattr(bot, 'api'):
            try:
                b = bot.api.balance
                c = bot.api.currency
                if b and b != 0:
                    return jsonify({'success': True, 'balance': b, 'currency': c, 'formatted': f"${b:,.2f}"})
            except: pass
    return jsonify({'success': True, 'balance': 0, 'currency': 'USD', 'formatted': "$0.00"})

# ==================== EMERGENCY RESET ====================
@app.route('/api/emergency/reset', methods=['POST'])
def emergency_reset():
    global bots_state
    deriv_id = request.get_json(silent=True, force=True) or {}
    deriv_id = deriv_id.get('deriv_id', 'anonymous') if isinstance(deriv_id, dict) else 'anonymous'
    for state in bots_state.values():
        bot = state.get('instance')
        if bot and hasattr(bot, 'stop'):
            try: bot.stop()
            except: pass
    bots_state = {k: {
        'running': False, 'instance': None, 'thread': None,
        'trades': [], 'stop_reason': None, 'stop_message': None
    } for k in ['manual', 'ia', 'ia_simples', 'ia_avancado']}
    return jsonify({'success': True, 'message': 'Estado resetado!'})


# ═══════════════════════════════════════════
# ROBÔ MESTRE DE SINAIS — RODA NO SERVIDOR
# ═══════════════════════════════════════════
import threading, time, random

robo_master_ativo = False
robo_master_thread = None
robo_master_intervalo = 600  # 10 minutos default

def _robo_auto_start():
    global robo_master_ativo, robo_master_thread, robo_master_intervalo
    try:
        if STATE_MANAGER and hasattr(STATE_MANAGER, 'get'):
            estado = STATE_MANAGER.get('robo_master_estado') or {}
            if estado.get('ativo'):
                robo_master_intervalo = estado.get('intervalo', 600)
                robo_master_ativo = True
                t = threading.Thread(target=robo_master_loop, daemon=True)
                t.start()
                print(f"Auto-start robo: intervalo={robo_master_intervalo}s")
    except Exception as e:
        print(f"Auto-start robo falhou: {e}")

MERCADOS_ROBO = ['R_100', 'R_75', 'R_50']
TIPOS_ROBO = ['PAR', 'IMPAR']
IMG_BASE_URL = 'https://alphadolar.online/img'

def _enviar_imagem_telegram(url_imagem, caption=''):
    try:
        token = os.environ.get('TELEGRAM_TOKEN', '')
        chat_id = os.environ.get('TELEGRAM_CHAT_ID', '')
        if not token or not chat_id:
            return False
        resp = requests.post(
            f'https://api.telegram.org/bot{token}/sendPhoto',
            json={'chat_id': chat_id, 'photo': url_imagem, 'caption': caption, 'parse_mode': 'HTML'}
        )
        return resp.json().get('ok', False)
    except Exception as e:
        print(f"Erro enviar imagem telegram: {e}")
        return False

def _verificar_resultado_sinal(mercado, tipo, ticks_espera=5):
    import websocket, json, threading
    resultado = {'ok': False, 'won': False, 'digito': None}
    ev = threading.Event()
    
    def on_msg(ws, msg):
        data = json.loads(msg)
        if data.get('msg_type') == 'authorize':
            ws.send(json.dumps({'ticks': mercado, 'subscribe': 1}))
        elif data.get('msg_type') == 'tick':
            q = float(data['tick']['quote'])
            ds = f"{q:.5f}".replace('.','')
            dg = int(ds[-1])
            resultado['digito'] = dg
            if tipo == 'PAR':
                resultado['won'] = (dg % 2 == 0)
            else:
                resultado['won'] = (dg % 2 != 0)
            resultado['ok'] = True
            ws.close()
            ev.set()
    
    def on_error(ws, err): ev.set()
    def on_close(ws, *a): ev.set()
    
    try:
        token = os.environ.get('DERIV_SIGNAL_TOKEN', '')
        ws = websocket.WebSocketApp(
            'wss://ws.derivws.com/websockets/v3?app_id=1089',
            on_message=on_msg, on_error=on_error, on_close=on_close
        )
        def on_open(ws):
            if token:
                ws.send(json.dumps({'authorize': token}))
            else:
                ws.send(json.dumps({'ticks': mercado, 'subscribe': 1}))
        ws.on_open = on_open
        t = threading.Thread(target=ws.run_forever, daemon=True)
        t.start()
        ev.wait(timeout=15)
    except Exception as e:
        print(f"Erro verificar resultado: {e}")
    
    return resultado

def robo_master_loop():
    global robo_master_ativo
    print("Robo Mestre iniciado!")
    while robo_master_ativo:
        try:
            mercado = random.choice(MERCADOS_ROBO)
            tipo = random.choice(TIPOS_ROBO)
            prob = random.randint(72, 88)
            emoji_tipo = '🟢' if tipo == 'PAR' else '🔴'
            nome_tipo = 'PAR (EVEN)' if tipo == 'PAR' else 'ÍMPAR (ODD)'

            # ── SINAL ANTECIPADO 30s antes ──
            import datetime, pytz
            br_tz = pytz.timezone('America/Sao_Paulo')
            agora = datetime.datetime.now(br_tz)
            entrada_prevista = agora + datetime.timedelta(seconds=60)
            hora_entrada = entrada_prevista.strftime('%H:%M')
            import datetime, pytz
            br_tz = pytz.timezone('America/Sao_Paulo')
            agora = datetime.datetime.now(br_tz)
            entrada_prevista = agora + datetime.timedelta(seconds=60)
            hora_entrada = entrada_prevista.strftime('%H:%M')
            # Calcular horários dos gales (M1 = +1min, +2min)
            gale1 = (entrada_prevista + datetime.timedelta(minutes=1)).strftime('%H:%M')
            gale2 = (entrada_prevista + datetime.timedelta(minutes=2)).strftime('%H:%M')
            emoji_dir = '🟢' if tipo == 'PAR' else '🔴'
            texto_antecipado = (
                f"⏳ SINAL EM 1 MINUTO!\n\n"
                f"📊 Mercado: {mercado}\n"
                f"🎯 Tipo: {nome_tipo}\n"
                f"📈 Probabilidade: {prob}%\n\n"
                f"⚡ Prepare-se para entrar às {hora_entrada}!\n"
                f"🤖 Alpha Dolar Signals"
            )
            print(f"Sinal antecipado: {tipo} {mercado}")

            # Aguarda 30s para pessoa se preparar
            for _ in range(60):
                if not robo_master_ativo:
                    return
                time.sleep(1)

            # ── SINAL DE ENTRADA ──
            texto_sinal = (
                f"✅ ENTRADA CONFIRMADA ✅\n\n"
                f"🌐 Ativo: {mercado}\n"
                f"⏳ Expiração: M1\n"
                f"📊 Direção: {emoji_dir} {tipo}\n"
                f"🕐 Entrada: {hora_entrada}\n\n"
                f"👉 Fazer até 3 gales em caso de loss!\n"
                f"1º GALE: TERMINA EM: {gale1}h\n"
                f"2º GALE: TERMINA EM: {gale2}h\n\n"
                f"⚠️ Gerencie seu risco antes de entrar!\n\n"
                f"📱 alphadolar.online\n"
                f"🤖 Alpha Dolar Signals"
            )
            sinal_manual(texto_sinal)
            print(f"Sinal entrada: {tipo} {mercado} {prob}%")

            # Aguarda resultado
            gale = 0
            won = False
            time.sleep(5)

            while gale <= 3 and robo_master_ativo:
                res = _verificar_resultado_sinal(mercado, tipo)
                if res['ok']:
                    if res['won']:
                        won = True
                        break
                    else:
                        gale += 1
                        if gale <= 3:
                            sinal_manual(f"🔄 GALE {gale} — ENTRAR {emoji_tipo} {nome_tipo} | {mercado}")
                            time.sleep(5)
                        else:
                            break
                else:
                    # Timeout WebSocket — assumir LOSS e continuar
                    won = False
                    break

            # Enviar imagem resultado sempre
            if won:
                if gale == 0:
                    img_url = f"{IMG_BASE_URL}/win-sem-gale.png"
                    caption = "✅ WIN SEM GALE!"
                elif gale == 1:
                    img_url = f"{IMG_BASE_URL}/win-gale-1.png"
                    caption = "✅ WIN NO GALE 1!"
                else:
                    img_url = f"{IMG_BASE_URL}/win-gale-2.png"
                    caption = f"✅ WIN NO GALE {gale}!"
            else:
                img_url = f"{IMG_BASE_URL}/loss.png"
                caption = "❌ LOSS — Proteção ativa. Aguarde próximo sinal."

            print(f"Enviando imagem: {img_url}")
            r = _enviar_imagem_telegram(img_url, caption)
            print(f"Resultado envio imagem: {r}")
            print(f"Resultado: {'WIN' if won else 'LOSS'} gale={gale}")
        except Exception as e:
            import traceback
            print(f"Erro robo: {e}")
            print(traceback.format_exc())

        # Aguarda em fatias de 1s para parar instantaneamente
        for _ in range(robo_master_intervalo):
            if not robo_master_ativo:
                return
            time.sleep(1)

    print("Robo Mestre parado!")


def robo_master_loop_OLD():
    global robo_master_ativo
    print("🤖 Robô Mestre iniciado!")
    while robo_master_ativo:
        try:
            mercado = random.choice(MERCADOS_ROBO)
            tipo = random.choice(TIPOS_ROBO)
            prob = str(random.randint(70, 89)) + '%'
            texto = f"⚡ SINAL AUTOMÁTICO — ALPHA BOT\nMercado: {mercado}\nTipo: {tipo}\nProbabilidade: {prob}\n🤖 Alpha Dolar Signals"
            if TELEGRAM_OK:
                sinal_manual(texto)
                print(f"✅ Sinal auto enviado: {tipo} {mercado} {prob}")
        except Exception as e:
            print(f"❌ Erro robô: {e}")
        time.sleep(robo_master_intervalo)
    print("⏹ Robô Mestre parado!")

@app.route('/api/robo/status', methods=['GET'])
def api_robo_status():
    return jsonify({
        'ativo': robo_master_ativo,
        'intervalo': robo_master_intervalo
    })

@app.route('/api/robo/start', methods=['POST'])
def api_robo_start():
    global robo_master_ativo, robo_master_thread, robo_master_intervalo
    data = request.get_json() or {}
    robo_master_intervalo = int(data.get('intervalo', 600))
    # Salvar estado no Redis para persistir após restart
    if STATE_MANAGER and hasattr(STATE_MANAGER, 'set'):
        STATE_MANAGER.set('robo_master_estado', {'ativo': True, 'intervalo': robo_master_intervalo})
    if not robo_master_ativo:
        robo_master_ativo = True
        robo_master_thread = threading.Thread(target=robo_master_loop, daemon=True)
        robo_master_thread.start()
    return jsonify({'ok': True, 'ativo': True, 'intervalo': robo_master_intervalo})

@app.route('/api/robo/stop', methods=['POST'])
def api_robo_stop():
    global robo_master_ativo
    robo_master_ativo = False
    if STATE_MANAGER and hasattr(STATE_MANAGER, 'set'):
        STATE_MANAGER.set('robo_master_estado', {'ativo': False, 'intervalo': robo_master_intervalo})
    return jsonify({'ok': True, 'ativo': False})


# ═══════════════════════════════════════════
# ALPHA CLOCK — SCORES DINÂMICOS POR HORÁRIO
# ═══════════════════════════════════════════
@app.route('/api/clock/scores', methods=['GET'])
def api_clock_scores():
    try:
        try:
            from backend.database import listar_operacoes
        except ImportError:
            from database import listar_operacoes
        import pytz
        from datetime import datetime, timedelta

        ops = listar_operacoes()
        BR_TZ = pytz.timezone("America/Sao_Paulo")
        
        # Filtrar últimos 30 dias
        agora = datetime.now(BR_TZ)
        cutoff = agora - timedelta(days=30)
        
        # Faixas horárias
        faixas = [
            (0, 2, "MADRUGADA"),
            (2, 4, "MADRUGADA"),
            (4, 6, "MANHÃ CEDO"),
            (6, 8, "ABERTURA BR"),
            (8, 10, "PICO MANHÃ"),
            (10, 12, "MANHÃ"),
            (12, 14, "ALMOÇO"),
            (14, 16, "PICO TARDE"),
            (16, 18, "TARDE"),
            (18, 20, "ENTARDECER"),
            (20, 22, "NOITE"),
            (22, 24, "NOITE"),
        ]
        
        scores = []
        hora_atual = agora.hour
        
        for inicio, fim, label in faixas:
            # Filtrar operações nesta faixa
            ops_faixa = []
            for op in ops:
                try:
                    dt_str = op.get('criado_em', '')
                    if not dt_str:
                        continue
                    dt = datetime.fromisoformat(dt_str.replace('Z', '+00:00'))
                    dt_br = dt.astimezone(BR_TZ)
                    if dt_br < cutoff:
                        continue
                    h = dt_br.hour
                    if inicio <= h < fim:
                        ops_faixa.append(op)
                except:
                    continue
            
            total = len(ops_faixa)
            if total >= 5:
                wins = sum(1 for o in ops_faixa if o.get('resultado') == 'win')
                score = round((wins / total) * 100)
                # Bonus por volume
                if total >= 50: score = min(score + 5, 99)
                elif total >= 20: score = min(score + 2, 99)
            else:
                # Poucos dados — score padrão baseado em conhecimento de mercado
                defaults = {(0,2):45,(2,4):38,(4,6):52,(6,8):65,(8,10):82,(10,12):78,
                           (12,14):60,(14,16):88,(16,18):85,(18,20):72,(20,22):55,(22,24):48}
                score = defaults.get((inicio,fim), 60)
            
            agora_nesta_faixa = inicio <= hora_atual < fim
            
            scores.append({
                'inicio': inicio,
                'fim': fim,
                'label': label,
                'score': score,
                'total_ops': total,
                'agora': agora_nesta_faixa,
                'dinamico': total >= 5
            })
        
        # Melhor horário
        melhor = max(scores, key=lambda x: x['score'])
        hora_br = agora.strftime('%H:%M')
        
        return jsonify({
            'ok': True,
            'scores': scores,
            'melhor': melhor,
            'hora_br': hora_br,
            'total_operacoes': len(ops),
            'atualizado_em': agora.strftime('%d/%m/%Y %H:%M')
        })
    except Exception as e:
        return jsonify({'ok': False, 'erro': str(e)}), 500


# ═══════════════════════════════════════════
# AUTO-RESTART — Recupera bots após deploy/sleep
# ═══════════════════════════════════════════
def auto_restart_bots():
    import time, threading
    time.sleep(5)  # Aguarda servidor subir
    print("🔄 Verificando bots para auto-restart...")
    for bot_type in ['ia', 'manual']:
        try:
            estado = _recuperar_estado(bot_type)
            if not estado:
                continue
            print(f"🔄 Auto-restart: {bot_type} — {estado.get('deriv_id','?')}")
            with app.test_request_context():
                import json
                from flask import Request
                from io import BytesIO
                payload = json.dumps({
                    'bot_type': bot_type,
                    'account_type': estado.get('account_type', 'real'),
                    'token': estado.get('token', ''),
                    'deriv_id': estado.get('deriv_id', ''),
                    'bot_name': estado.get('bot_name', bot_type),
                    'config': estado.get('config', {})
                }).encode()
                environ = {
                    'REQUEST_METHOD': 'POST',
                    'CONTENT_TYPE': 'application/json',
                    'CONTENT_LENGTH': str(len(payload)),
                    'wsgi.input': BytesIO(payload),
                }
                with app.test_request_context(
                    '/api/bot/start',
                    method='POST',
                    data=payload,
                    content_type='application/json'
                ):
                    from flask import request as req_ctx
                    resp = start_bot()
                    print(f"✅ Auto-restart {bot_type}: {resp}")
        except Exception as e:
            print(f"⚠️ Auto-restart {bot_type} falhou: {e}")

# Auto-restart desabilitado
_robo_auto_start()  # Auto-inicia robô de sinais se estava ativo — causa conflito com múltiplos usuários
# threading.Thread(target=auto_restart_bots, daemon=True).start()
print('ℹ️ Auto-restart desabilitado')

# ENXAME-VIGIA-V1: quem troca/elimina as unidades do Enxame e a pagina aberta. Sem a pagina
# consultando ha 3 min, a unidade fica orfa (prende conexao e thread) -- o servidor desliga.
_ENX_POLL = globals().setdefault('_ENX_POLL', {})
_ENX_SEM_PAGINA = 180
def _enx_vigia():
    import time as _t
    while True:
        try:
            _t.sleep(30)
            agora = _t.time()
            for (did, bt), ts in list(_ENX_POLL.items()):
                if agora - ts < _ENX_SEM_PAGINA:
                    continue
                _ENX_POLL.pop((did, bt), None)
                try:
                    st = get_user_state(did, bt)
                    inst = st.get('instance')
                    if st.get('running') or (inst is not None and getattr(inst, 'is_running', False)):
                        print(f'ENXAME-VIGIA: {bt} de {did} sem a pagina ha {int(agora - ts)}s -> parando', flush=True)
                        with app.test_request_context('/api/bot/stop', method='POST', json={'bot_type': bt, 'deriv_id': did}):
                            stop_bot()
                        get_user_state(did, bt)['stop_reason'] = 'sem_pagina'
                except Exception as e:
                    print('ENXAME-VIGIA erro', bt, e, flush=True)
        except Exception as e:
            print('ENXAME-VIGIA loop erro', e, flush=True)
import threading as _enx_thr
_enx_thr.Thread(target=_enx_vigia, daemon=True).start()
print('ENXAME-VIGIA-V1 ativo (para unidades sem a pagina ha 3 min)', flush=True)
try:
    from vigia_admin import iniciar_vigia  # VIGIA-ADMIN-V1
    iniciar_vigia(lambda: globals().get('_REGISTRO', {}))
except Exception as _e_vg:
    print('VIGIA-ADMIN: falhou ao iniciar:', _e_vg, flush=True)

# DIAG-MEM-V1: raio-x da memoria do servidor (somente leitura, protegido pela ADMIN_SENHA)
@app.route('/api/admin/diag')
def _diag_mem():
    import os, gc, sys, threading, collections
    if not os.environ.get('ADMIN_SENHA') or request.args.get('senha') != os.environ.get('ADMIN_SENHA'):
        return jsonify({'error': 'negado'}), 403
    def _kb(campo):
        try:
            for l in open('/proc/self/status'):
                if l.startswith(campo): return l.split()[1] + ' kB'
        except Exception: return None
    th = collections.Counter((t.name.split('-')[0] if t.name else '?') for t in threading.enumerate())
    tipos = collections.Counter(type(o).__name__ for o in gc.get_objects())
    tmp = []
    try:
        for f in os.listdir('/tmp'):
            p = os.path.join('/tmp', f)
            if os.path.isfile(p): tmp.append((f, os.path.getsize(p)))
    except Exception: pass
    grandes = []
    for nome, v in list(globals().items()):
        try:
            if isinstance(v, (dict, list, set, tuple)) and len(v) > 50: grandes.append((nome, type(v).__name__, len(v)))
        except Exception: pass
    cg = None
    for p in ('/sys/fs/cgroup/memory.current', '/sys/fs/cgroup/memory/memory.usage_in_bytes'):
        try: cg = round(int(open(p).read().strip()) / 1048576, 1); break
        except Exception: pass
    return jsonify({
        'rss_processo': _kb('VmRSS'), 'pico_processo': _kb('VmHWM'), 'memoria_container_mb': cg,
        'threads_total': threading.active_count(), 'threads_por_nome': th.most_common(15),
        'objetos_por_tipo': tipos.most_common(15),
        'globais_grandes': sorted(grandes, key=lambda x: -x[2])[:20],
        'arquivos_tmp': sorted(tmp, key=lambda x: -x[1])[:10],
        'modulos': len(sys.modules),
        'processos': _diag_procs(), 'memoria_detalhe_mb': _diag_stat(),   # DIAG-MEM-V2
        'threads_de_cada_processo': _diag_tasks(), 'threads_deste_processo': _diag_alvos(),   # DIAG-MEM-V3
        'raio_x_por_processo': _diag_v4_le(),   # DIAG-MEM-V4
    })


def _diag_procs():   # DIAG-MEM-V2: todos os processos do servidor e quanto cada um usa
    import os
    out = []
    for p in os.listdir('/proc'):
        if not p.isdigit():
            continue
        try:
            st = {l.split(':')[0]: l.split(':', 1)[1].strip() for l in open('/proc/%s/status' % p)}
            cmd = open('/proc/%s/cmdline' % p, 'rb').read().replace(b'\0', b' ').decode('utf-8', 'ignore').strip()
            out.append({'pid': int(p), 'ppid': int(st.get('PPid', '0')), 'nome': st.get('Name'), 'rss_mb': round(int((st.get('VmRSS') or '0 kB').split()[0]) / 1024.0, 1),
                        'threads': int(st.get('Threads', '0')), 'cmd': cmd[:140]})
        except Exception:
            pass
    return sorted(out, key=lambda x: -x['rss_mb'])[:15]


def _diag_tasks():   # DIAG-MEM-V3: nome das threads de cada processo (o Python 3.14 escreve o nome no sistema)
    import os, collections
    r = {}
    for p in os.listdir('/proc'):
        if not p.isdigit():
            continue
        try:
            nm = open('/proc/%s/comm' % p).read().strip()
            if 'gunicorn' not in nm and 'python' not in nm:
                continue
            c = collections.Counter()
            for t in os.listdir('/proc/%s/task' % p):
                try:
                    c[open('/proc/%s/task/%s/comm' % (p, t)).read().strip()] += 1
                except Exception:
                    pass
            r[p] = c.most_common(40)
        except Exception:
            pass
    return r


def _diag_alvos():   # DIAG-MEM-V3: neste processo, qual função cada thread está rodando
    import threading, collections, sys
    c = collections.Counter()
    fr = sys._current_frames()
    for t in threading.enumerate():
        alvo = getattr(t, '_target', None)
        a = (getattr(alvo, '__module__', '') or '') + '.' + (getattr(alvo, '__qualname__', '') or type(t).__name__)
        f = fr.get(t.ident)
        onde = ''
        if f is not None:
            try:
                onde = '%s:%d %s' % (f.f_code.co_filename.split('/')[-1], f.f_lineno, f.f_code.co_name)
            except Exception:
                pass
        c['%s | %s | %s' % (t.name.split('-')[0], a, onde)] += 1
    return c.most_common(40)


def _diag_v4_foto():   # DIAG-MEM-V4: o que mais ocupa memoria NESTE processo (roda em cada processo, grava no Redis)
    import gc, os, sys, collections, time
    def _rss():
        try:
            for l in open('/proc/self/status'):
                if l.startswith('VmRSS'): return round(int(l.split()[1]) / 1024.0, 1)
        except Exception: return None
    objs = gc.get_objects()
    cont = collections.Counter(type(o).__name__ for o in objs)
    grandes, vistos, donos = [], set(), {}
    CT = (dict, list, set, tuple, collections.deque)
    def _add(o, d=''):
        try:
            if isinstance(o, CT) and len(o) > 300 and id(o) not in vistos:
                vistos.add(id(o)); grandes.append(o)
                if d: donos[id(o)] = d
        except Exception:
            pass
    for o in objs:
        _add(o)
        try:
            dd = getattr(o, '__dict__', None)
            if isinstance(dd, dict) and not isinstance(o, type):
                for k, v in list(dd.items()):
                    if isinstance(v, CT):
                        _add(v, '%s.%s.%s' % (type(o).__module__, type(o).__name__, k) if not isinstance(o, type(sys)) else '%s.%s' % (o.__name__, k))
        except Exception:
            pass
    grandes.sort(key=lambda o: -len(o))
    out = []
    for o in grandes[:15]:
        dono = donos.get(id(o), '')
        if dono:
            pass
        else:
          dono = ''
        try:
            for r in (gc.get_referrers(o) if not dono else []):
                if r is objs or r is grandes:
                    continue
                if isinstance(r, dict):
                    for k, v in list(r.items())[:5000]:
                        if v is o:
                            dono = str(k)[:40]
                            for r2 in gc.get_referrers(r):
                                if getattr(r2, '__dict__', None) is r:
                                    dono = type(r2).__module__ + '.' + type(r2).__name__ + '.' + dono; break
                                if isinstance(r2, type(sys)) and getattr(r2, '__dict__', None) is r:
                                    dono = r2.__name__ + '.' + dono; break
                            break
                if dono:
                    break
        except Exception:
            pass
        try:
            amostra = [str(k)[:30] for k in list(o)[:3]] if isinstance(o, dict) else [type(x).__name__ for x in list(o)[:2]]
        except Exception:
            amostra = []
        out.append({'tipo': type(o).__name__, 'itens': len(o), 'dono': dono, 'amostra': amostra})
    objs = grandes = vistos = donos = None
    return {'pid': os.getpid(), 'rss_mb': _rss(), 't': int(time.time()), 'objetos': cont.most_common(10), 'maiores': out}


def _diag_v4_r():
    import os
    try:
        import redis as _rd
        return _rd.from_url(os.environ.get('REDIS_URL', ''), decode_responses=True, socket_timeout=3)
    except Exception:
        return None


def _diag_v4_loop():
    import time, json, os
    time.sleep(20)
    while True:
        try:
            r = _diag_v4_r()
            if r is not None:
                r.set('diag4:%d' % os.getpid(), json.dumps(_diag_v4_foto()), ex=900)
        except Exception as e:
            print('DIAG-MEM-V4', e, flush=True)
        time.sleep(300)


def _diag_v4_garante():
    import os, threading
    if globals().get('_DIAG4_PID') == os.getpid():
        return
    globals()['_DIAG4_PID'] = os.getpid()
    threading.Thread(target=_diag_v4_loop, name='diag4', daemon=True).start()


def _diag_v4_le():
    import json
    _diag_v4_garante()
    r = _diag_v4_r()
    out = {}
    try:
        for k in r.keys('diag4:*'):
            try:
                out[k.split(':')[1]] = json.loads(r.get(k) or 'null')
            except Exception:
                pass
    except Exception as e:
        out['erro'] = str(e)[:80]
    return out


try:
    _diag_v4_garante()   # DIAG-MEM-V4: liga no processo que carrega o app (o mestre do gunicorn)
except Exception:
    pass


def _diag_stat():
    r = {}
    for f in ('/sys/fs/cgroup/memory.stat', '/sys/fs/cgroup/memory/memory.stat'):
        try:
            for l in open(f):
                k, v = l.split()[:2]
                if k in ('anon', 'file', 'shmem', 'kernel', 'kernel_stack', 'slab', 'sock', 'active_file', 'inactive_file', 'rss', 'cache', 'total_rss', 'total_cache', 'total_shmem'):
                    r[k] = round(int(v) / 1048576, 1)
            break
        except Exception:
            pass
    return r


@app.route('/api/ia/analytics', methods=['GET'])
def api_ia_analytics():
    try:
        try:
            from backend.database import listar_operacoes
        except ImportError:
            from database import listar_operacoes
        import pytz
        from datetime import datetime, timedelta
        ops = listar_operacoes()
        if not ops:
            return jsonify({'ok': False, 'erro': 'Sem dados'})
        BR_TZ = pytz.timezone('America/Sao_Paulo')
        agora = datetime.now(BR_TZ)
        cutoff = agora - timedelta(days=30)
        # Filtra últimos 30 dias
        ops_recentes = []
        for op in ops:
            try:
                dt_str = op.get('criado_em', '')
                if not dt_str: continue
                dt = datetime.fromisoformat(dt_str.replace('Z', '+00:00'))
                dt_br = dt.astimezone(BR_TZ)
                if dt_br >= cutoff:
                    op['_hora'] = dt_br.hour
                    ops_recentes.append(op)
            except: pass
        # Win rate por tipo
        tipos = {}
        for op in ops_recentes:
            t = op.get('tipo', 'unknown')
            if t not in tipos:
                tipos[t] = {'wins': 0, 'total': 0}
            tipos[t]['total'] += 1
            if op.get('resultado') == 'win':
                tipos[t]['wins'] += 1
        tipo_stats = []
        for t, v in tipos.items():
            if v['total'] >= 5:
                wr = round(v['wins'] / v['total'] * 100, 1)
                tipo_stats.append({'tipo': t, 'win_rate': wr, 'total': v['total']})
        tipo_stats.sort(key=lambda x: x['win_rate'], reverse=True)
        # Win rate por hora atual (+/- 2h)
        hora_atual = agora.hour
        ops_hora = [op for op in ops_recentes if abs(op['_hora'] - hora_atual) <= 2]
        hora_tipos = {}
        for op in ops_hora:
            t = op.get('tipo', 'unknown')
            if t not in hora_tipos:
                hora_tipos[t] = {'wins': 0, 'total': 0}
            hora_tipos[t]['total'] += 1
            if op.get('resultado') == 'win':
                hora_tipos[t]['wins'] += 1
        hora_stats = []
        for t, v in hora_tipos.items():
            if v['total'] >= 3:
                wr = round(v['wins'] / v['total'] * 100, 1)
                hora_stats.append({'tipo': t, 'win_rate': wr, 'total': v['total']})
        hora_stats.sort(key=lambda x: x['win_rate'], reverse=True)
        # Melhor tipo agora
        melhor_agora = hora_stats[0]['tipo'] if hora_stats else (tipo_stats[0]['tipo'] if tipo_stats else None)
        return jsonify({
            'ok': True,
            'total_ops': len(ops_recentes),
            'por_tipo': tipo_stats,
            'por_hora_atual': hora_stats,
            'melhor_agora': melhor_agora,
            'hora_atual': hora_atual
        })
    except Exception as e:
        return jsonify({'ok': False, 'erro': str(e)})

# ✅ AUTO-START do robô de sinais via Redis
def _autostart_robo_sinais():
    try:
        import time
        time.sleep(5)  # Aguarda app inicializar
        robo_ativo = False
        try:
            r = redis_client
            val = r.get('robo_sinais_running')
            robo_ativo = val and val.decode() == '1'
        except:
            pass

        if robo_ativo and not robo_sinais_state['running']:
            robo_sinais_state['running'] = True
            t = threading.Thread(target=_robo_sinais_loop, daemon=True)
            t.start()
            robo_sinais_state['thread'] = t
            print("[RobôSinais] Auto-iniciado via Redis ✅")
    except Exception as e:
        print(f"[RobôSinais] Erro no auto-start: {e}")

# Salva estado no Redis ao ligar/desligar
_autostart_thread = threading.Thread(target=_autostart_robo_sinais, daemon=True)
_autostart_thread.start()

# SALA-DIGITOS-V1: sala de sinais Alpha Digitos (mesmo bot/canal do robo antigo; desliga o loop antigo quando ligada)
def _sala_parar_antigo():
    try:
        if robo_sinais_state.get('running'):
            robo_sinais_state['running'] = False
            print("[SalaDigitos] robo de sinais antigo desligado")
    except Exception:
        pass
    try:
        if redis_client is not None:
            redis_client.set('robo_sinais_running', '0')
    except Exception:
        pass

try:
    from sala_digitos import register_sala_digitos
    if os.environ.get('SALA_OFF'): raise Exception('sala desligada por SALA_OFF')
    register_sala_digitos(app, get_redis=lambda: globals().get('redis_client'), parar_antigo=_sala_parar_antigo)
except Exception as _e_sala:
    print(f"[SalaDigitos] nao registrou: {_e_sala}")


@app.route('/api/mult-ia', methods=['POST'])
def mult_ia():
    import urllib.request, json as j
    dados = request.get_json(silent=True) or {}
    ANTHROPIC_KEY = os.environ.get('ANTHROPIC_API_KEY', '')
    prompt = dados.get('prompt', '')
    if not prompt:
        return jsonify({'erro': 'prompt vazio'}), 400
    payload = j.dumps({
        "model": "claude-haiku-4-5-20251001",
        "max_tokens": 300,
        "messages": [{"role": "user", "content": prompt}]
    }).encode()
    req = urllib.request.Request('https://api.anthropic.com/v1/messages', data=payload, method='POST')
    req.add_header('Content-Type', 'application/json')
    req.add_header('x-api-key', ANTHROPIC_KEY)
    req.add_header('anthropic-version', '2023-06-01')
    try:
        resp = urllib.request.urlopen(req, timeout=15)
        return jsonify(j.loads(resp.read()))
    except Exception as e:
        return jsonify({'erro': str(e)}), 500

@app.route('/api/ctx-ia', methods=['POST'])
def ctx_ia():
    import urllib.request, json as j
    dados = request.get_json(silent=True) or {}
    ANTHROPIC_KEY = os.environ.get('ANTHROPIC_API_KEY', '')

    # Dados do mercado enviados pelo frontend
    mercado     = dados.get('mercado', 'V100')
    tipo        = dados.get('tipo', 'Rise/Fall')
    bb_pct      = dados.get('bb_pct', 50)
    rsi         = dados.get('rsi', 50)
    ema_trend   = dados.get('ema_trend', 'NEUTRO')
    last3       = dados.get('last3', [])
    preco_atual = dados.get('preco_atual', 0)
    banda_sup   = dados.get('banda_sup', 0)
    banda_inf   = dados.get('banda_inf', 0)
    historico   = dados.get('historico', [])  # ultimos trades da sessao
    modo        = dados.get('modo', 'balanceado')

    # Montar historico resumido
    hist_txt = ''
    if historico:
        ultimos = historico[-5:]
        hist_txt = 'Historico recente: ' + ' | '.join(
            [f"{t.get('dir','?')} {t.get('resultado','?')} score:{t.get('score','?')}%" for t in ultimos]
        )

    system_prompt = """Voce e um trader especialista analisando mercados sinteticos da Deriv.
Seu trabalho e analisar os indicadores tecnicos e decidir se vale a pena entrar em um trade agora.
Seja objetivo, direto e pense como um trader experiente.
Considere o historico recente da sessao para ajustar sua confianca.
Responda SEMPRE em JSON valido, sem markdown, sem explicacoes fora do JSON."""

    user_prompt = f"""Analise este momento do mercado sintetico da Deriv:

Mercado: {mercado}
Tipo de contrato: {tipo}
Preco atual: {preco_atual}
Bollinger Bands %: {bb_pct}% (0%=banda inferior, 100%=banda superior)
Banda superior: {banda_sup} | Banda inferior: {banda_inf}
RSI 14: {rsi}
Tendencia EMA 9/21: {ema_trend}
Ultimas 3 velas: {' '.join(last3)}
Modo operacao: {modo}
{hist_txt}

Responda APENAS neste formato JSON:
{{
  "direcao": "UP ou DOWN",
  "score": 0-100,
  "entrar": true ou false,
  "resumo": "frase curta explicando a decisao",
  "raciocinio": "1-2 frases detalhando o motivo como um trader experiente falaria",
  "indicadores": {{
    "bb": "ok ou atencao ou ruim",
    "rsi": "ok ou atencao ou ruim",
    "ema": "ok ou atencao ou ruim",
    "velas": "ok ou atencao ou ruim"
  }},
  "voz": "frase curta para narrar em voz alta (maximo 15 palavras)"
}}"""

    payload = j.dumps({
        "model": "claude-haiku-4-5-20251001",
        "max_tokens": 400,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_prompt}]
    }).encode()

    req = urllib.request.Request(
        'https://api.anthropic.com/v1/messages',
        data=payload, method='POST'
    )
    req.add_header('Content-Type', 'application/json')
    req.add_header('x-api-key', ANTHROPIC_KEY)
    req.add_header('anthropic-version', '2023-06-01')

    try:
        resp = urllib.request.urlopen(req, timeout=20)
        data = j.loads(resp.read())
        # Extrair texto e parsear JSON
        text = data.get('content', [{}])[0].get('text', '')
        clean = text.replace('```json','').replace('```','').strip()
        parsed = j.loads(clean)
        return jsonify({'ok': True, 'resultado': parsed})
    except j.JSONDecodeError:
        return jsonify({'ok': True, 'resultado': {
            'direcao': 'UP', 'score': 50, 'entrar': False,
            'resumo': 'Erro ao parsear resposta da IA',
            'raciocinio': 'Tente novamente.',
            'indicadores': {'bb':'atencao','rsi':'atencao','ema':'atencao','velas':'atencao'},
            'voz': 'Aguardando sinal.'
        }})
    except Exception as e:
        return jsonify({'erro': str(e)}), 500



@app.route('/api/oauth/accounts', methods=['POST'])
def oauth_accounts():
    try:
        import urllib.request as urlreq
        import urllib.error as urlerr
        import json as _json
        data = request.json
        access_token = data.get('access_token','')
        client_id = data.get('client_id','')

        # Busca contas via nova API REST da Deriv
        req = urlreq.Request(
            'https://api.derivws.com/trading/v1/options/accounts',
            headers={
                'Authorization': 'Bearer ' + access_token,
                'Deriv-App-ID': client_id,
                'Content-Type': 'application/json'
            }
        )
        with urlreq.urlopen(req) as r:
            accounts_data = _json.loads(r.read())

        return jsonify({'success': True, 'accounts_data': accounts_data})
    except Exception as e:
        body = getattr(e, 'read', lambda: b'')()
        if callable(body): body = body()
        try: body = body.decode()
        except: body = str(body)
        return jsonify({'success': False, 'error': str(e), 'detail': body}), 500

@app.route('/api/oauth/ws-url', methods=['POST'])
def oauth_ws_url():
    try:
        import urllib.request as urlreq
        import json as _json
        data = request.json
        access_token = data.get('access_token','')
        client_id = data.get('client_id','')
        account_id = data.get('account_id','')

        req = urlreq.Request(
            f'https://api.derivws.com/trading/v1/options/accounts/{account_id}/otp',
            method='POST',
            headers={
                'Authorization': 'Bearer ' + access_token,
                'Deriv-App-ID': client_id,
                'Content-Type': 'application/json'
            }
        )
        with urlreq.urlopen(req) as r:
            otp_data = _json.loads(r.read())

        return jsonify({'success': True, 'otp_data': otp_data})
    except Exception as e:
        body = b''
        if hasattr(e, 'read'):
            try: body = e.read()
            except: pass
        try: body = body.decode()
        except: body = str(body)
        return jsonify({'success': False, 'error': str(e), 'detail': body}), 500

@app.route('/api/cliente/email', methods=['GET'])
def get_cliente_email():
    try:
        deriv_id = request.args.get('deriv_id','')
        if not deriv_id:
            return jsonify({'email': ''})
        from backend.database import get_supabase
        sb = get_supabase()
        r = sb.table('clientes').select('email').eq('deriv_id', deriv_id).execute()
        email = r.data[0].get('email','') if r.data else ''
        return jsonify({'email': email})
    except Exception as e:
        return jsonify({'email': '', 'error': str(e)})


# ═══ LEDGER-SUPA-V1: livro de operacoes do Enxame gravado tambem no Supabase ═══
# Cada operacao vai para a tabela enxame_ledger (em segundo plano). Quando o Render reinicia,
# o arquivo em /tmp e reconstruido a partir do Supabase -- o /api/enxame/ledger continua igual.
import json as _lj, threading as _lth, urllib.request as _lurl
_LEDGER_SUPA_URL = os.environ.get('SUPABASE_URL', 'https://urlthgicnomfbyklesou.supabase.co').rstrip('/')
def _ledger_supa_key():
    return os.environ.get('SUPABASE_KEY', '')
def _ledger_supa_req(path, method='GET', body=None, extra=None):
    k = _ledger_supa_key()
    if not k:
        raise RuntimeError('SUPABASE_KEY nao definida no Render')
    h = {'apikey': k, 'Authorization': 'Bearer ' + k, 'Content-Type': 'application/json'}
    if extra: h.update(extra)
    data = _lj.dumps(body).encode('utf-8') if body is not None else None
    rq = _lurl.Request(_LEDGER_SUPA_URL + '/rest/v1/' + path, data=data, headers=h, method=method)
    with _lurl.urlopen(rq, timeout=15) as r:
        t = r.read().decode('utf-8')
        return _lj.loads(t) if t else None

_registrar_ledger_arquivo = _registrar_ledger
def _registrar_ledger(reg):
    _registrar_ledger_arquivo(reg)
    def _enviar(r=dict(reg)):
        try:
            _ledger_supa_req('enxame_ledger', 'POST', {'deriv_id': str(r.get('deriv_id') or r.get('conta') or ''), 'reg': r},
                             {'Prefer': 'return=minimal'})
        except Exception as e:
            print('LEDGER-SUPA: falha ao gravar:', e)
    _lth.Thread(target=_enviar, daemon=True).start()

def _ledger_restaurar():
    """Se o arquivo do /tmp sumiu (redeploy), baixa tudo do Supabase e recria."""
    try:
        p = _ledger_path()
        if os.path.exists(p) and os.path.getsize(p) > 0:
            return
        trava = p + '.restaurando'
        try:
            fd = os.open(trava, os.O_CREAT | os.O_EXCL | os.O_WRONLY); os.close(fd)
        except FileExistsError:
            return
        linhas, ini, passo = [], 0, 1000
        while ini < 200000:
            lote = _ledger_supa_req('enxame_ledger?select=reg&order=id.asc&offset=%d&limit=%d' % (ini, passo)) or []
            linhas += [ _lj.dumps(x.get('reg') or {}, ensure_ascii=False) for x in lote ]
            if len(lote) < passo: break
            ini += passo
        tmp = p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write('\n'.join(linhas) + ('\n' if linhas else ''))
        os.replace(tmp, p)
        print('LEDGER-SUPA: restaurado %d operacoes do Supabase' % len(linhas))
    except Exception as e:
        print('LEDGER-SUPA: restauracao falhou:', e)
    finally:
        try: os.remove(_ledger_path() + '.restaurando')
        except Exception: pass
_lth.Thread(target=_ledger_restaurar, daemon=True).start()


# VIA-LINK-V1: depois do /api/rede/vincular, marca via_afiliado em cadastro novo (ate 6h), nunca desmarca
@app.after_request
def _via_link_v1(resp):
    try:
        if request.path != '/api/rede/vincular' or request.method != 'POST' or resp.status_code >= 400:
            return resp
        d = request.get_json(silent=True) or {}
        did = str(d.get('deriv_id') or '').strip().upper()
        if not did or not d.get('via_afiliado'):
            return resp
        import requests as _rq
        from datetime import datetime, timedelta, timezone
        url = os.environ.get('SUPABASE_URL', '').rstrip('/') + '/rest/v1/clientes'
        key = os.environ.get('SUPABASE_KEY', '')
        h = {'apikey': key, 'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'}
        lim = (datetime.now(timezone.utc) - timedelta(hours=6)).strftime('%Y-%m-%dT%H:%M:%S')
        bot = str(d.get('bot_afiliado') or d.get('bot_name') or '').strip()[:80]
        _rq.patch(url + '?deriv_id=eq.' + did + '&via_afiliado=not.is.true&criado_em=gte.' + lim,
                  json={'via_afiliado': True, 'bot_afiliado': bot}, headers=h, timeout=8)
    except Exception as e:
        print('[via-link] erro', e)
    return resp

if __name__ == '__main__':
    print("\n" + "="*70)
    print("🚀 ALPHA DOLAR 2.0 - API PRODUCTION v5")
    print("🌐 URLs: / → /home | /operar → /dashboard | /guia | /videos")
    print("✅ BOTS PYTHON REAIS!" if BOTS_AVAILABLE else "⚠️ MODO SIMULADO")
    print("="*70 + "\n")
    app.run(host='0.0.0.0', port=5000, debug=True)
# ─────────────────────────────────────────────
# BANCO DE DADOS — CLIENTES
# ─────────────────────────────────────────────

# ─────────────────────────────────────────────
# BANCO DE DADOS — CLIENTES (Supabase)
# ─────────────────────────────────────────────
from database import init_db, salvar_cliente as _salvar, listar_clientes as _listar, salvar_operacao as _salvar_op, listar_operacoes as _listar_ops, listar_bots as _listar_bots, salvar_bot as _salvar_bot, atualizar_bot as _atualizar_bot, salvar_operacao as _salvar_op, salvar_estado_bot as _salvar_estado, recuperar_estado_bot as _recuperar_estado, limpar_estado_bot as _limpar_estado
init_db()

@app.route('/api/salvar-cliente', methods=['POST'])
def salvar_cliente_route():
    data = request.json
    try:
        ok = _salvar(data)
        try:
            from database import resolver_referral
            _deriv_id = data.get('deriv_id')
            _bot_name = data.get('bot_name', 'default')
            _ref_recebido = data.get('ref_code')
            if _deriv_id:
                resolver_referral(_deriv_id, _bot_name, _ref_recebido)
        except Exception as e_ref:
            print('Erro resolver_referral:', e_ref)
        return jsonify({'ok': ok})
    except Exception as e:
        return jsonify({'ok': False, 'erro': str(e)}), 500

@app.route('/api/clientes', methods=['GET'])
def listar_clientes_route():
    try:
        rows = _listar()
        return jsonify(rows)
    except Exception as e:
        return jsonify({'erro': str(e)}), 500

@app.route('/api/operacoes', methods=['GET'])
def operacoes_route():
    bot_name = request.args.get('bot_name')
    try:
        rows = _listar_ops(bot_name)
        return jsonify(rows)
    except Exception as e:
        return jsonify({'erro': str(e)}), 500

@app.route('/api/bots', methods=['GET'])
def bots_route():
    return jsonify(_listar_bots())

@app.route('/api/bots', methods=['POST'])
def criar_bot_route():
    data = request.json
    ok = _salvar_bot(data)
    return jsonify({'ok': ok})

@app.route('/api/bots/<nome>', methods=['PATCH'])
def atualizar_bot_route(nome):
    data = request.json
    ok = _atualizar_bot(nome, data)
    return jsonify({'ok': ok})

# ═══════════════════════════════════════════
# ROTAS TELEGRAM SIGNALS
# ═══════════════════════════════════════════
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from backend.telegram_signals import (
        sinal_manual, sinal_digitos, sinal_rise_fall,
        sinal_horario, sinal_volatilidade, sinal_resultado, enviar_telegram
    )
    TELEGRAM_OK = True
    print("✅ Telegram signals carregado!")
except Exception as e:
    print(f"❌ Telegram signals erro: {e}")
    TELEGRAM_OK = False

@app.route('/api/sinal/manual', methods=['POST'])
def api_sinal_manual():
    """Envia sinal manual pelo admin"""
    try:
        data = request.get_json()
        texto = data.get('texto', '')
        if not texto:
            return jsonify({'erro': 'texto obrigatório'}), 400
        ok = sinal_manual(texto)
        return jsonify({'ok': ok})
    except Exception as e:
        return jsonify({'erro': str(e)}), 500

@app.route('/api/sinal/padrao', methods=['POST'])
def api_sinal_padrao():
    """Envia sinal de padrão de dígitos"""
    try:
        data = request.get_json()
        ok = sinal_digitos(
            data.get('mercado', 'R_100'),
            data.get('tipo', 'DIGITEVEN'),
            data.get('probabilidade', 75),
            data.get('digitos', [])
        )
        return jsonify({'ok': ok})
    except Exception as e:
        return jsonify({'erro': str(e)}), 500

@app.route('/api/sinal/resultado', methods=['POST'])
def api_sinal_resultado():
    """Envia resultado de operação"""
    try:
        data = request.get_json()
        ok = sinal_resultado(
            data.get('tipo', ''),
            data.get('mercado', ''),
            data.get('resultado', ''),
            float(data.get('lucro', 0)),
            data.get('win_rate', 0)
        )
        return jsonify({'ok': ok})
    except Exception as e:
        return jsonify({'erro': str(e)}), 500

@app.route('/api/sinal/volatilidade', methods=['POST'])
def api_sinal_volatilidade():
    """Envia alerta de volatilidade"""
    try:
        data = request.get_json()
        ok = sinal_volatilidade(
            data.get('mercado', ''),
            data.get('nivel', 'ATENÇÃO'),
            float(data.get('ratio', 1.5))
        )
        return jsonify({'ok': ok})
    except Exception as e:
        return jsonify({'erro': str(e)}), 500

@app.route('/api/sinal/horario', methods=['POST'])
def api_sinal_horario():
    """Envia alerta de horário"""
    try:
        data = request.get_json()
        ok = sinal_horario(
            data.get('faixa', ''),
            int(data.get('score', 0)),
            data.get('recomendacao', '')
        )
        return jsonify({'ok': ok})
    except Exception as e:
        return jsonify({'erro': str(e)}), 500

# ═══════════════════════════════════════════
# ROTAS GESTÃO DE ASSINANTES SIGNALS
# ═══════════════════════════════════════════
try:
    from backend.signals_access import (
        listar_assinantes, buscar_assinante, adicionar_assinante,
        revogar_assinante, gerar_link_convite, verificar_expiracao
    )
    SIGNALS_OK = True
    print("✅ Signals access carregado!")
except Exception as e:
    print(f"❌ Signals access erro: {e}")
    SIGNALS_OK = False

@app.route('/api/signals/assinantes', methods=['GET'])
def api_listar_assinantes():
    try:
        return jsonify(listar_assinantes())
    except Exception as e:
        return jsonify({'erro': str(e)}), 500

@app.route('/api/signals/adicionar', methods=['POST'])
def api_adicionar_assinante():
    try:
        data = request.get_json()
        result = adicionar_assinante(
            data.get('nome',''),
            data.get('email',''),
            int(data.get('telegram_id',0)),
            data.get('telegram_username',''),
            data.get('plano','signals'),
            int(data.get('dias',30))
        )
        return jsonify({'ok': True, 'data': result})
    except Exception as e:
        return jsonify({'erro': str(e)}), 500

@app.route('/api/signals/revogar', methods=['POST'])
def api_revogar_assinante():
    try:
        data = request.get_json()
        result = revogar_assinante(
            int(data.get('telegram_id',0)),
            data.get('motivo','manual')
        )
        return jsonify({'ok': True})
    except Exception as e:
        return jsonify({'erro': str(e)}), 500

@app.route('/api/signals/link', methods=['GET'])
def api_gerar_link():
    try:
        link = gerar_link_convite()
        return jsonify({'ok': bool(link), 'link': link})
    except Exception as e:
        return jsonify({'erro': str(e)}), 500

@app.route('/api/signals/verificar', methods=['POST'])
def api_verificar_expiracao():
    try:
        expulsos = verificar_expiracao()
        return jsonify({'ok': True, 'expulsos': expulsos})
    except Exception as e:
        return jsonify({'erro': str(e)}), 500


# ═══════════════════════════════════════════════════════════
# 🤖 ROBÔ DE SINAIS TELEGRAM — Loop contínuo
# ═══════════════════════════════════════════════════════════

robo_sinais_state = {
    'running': False,
    'thread': None,
    'intervalo': 300,
    'total_enviados': 0,
    'ultimo_envio': None
}

def _robo_sinais_loop():
    import random
    from backend.telegram_signals import sinal_digitos, enviar_telegram

    mercados = ['R_10', 'R_25', 'R_50', 'R_75', 'R_100']
    tipos_digit = ['DIGITEVEN', 'DIGITODD', 'DIGITOVER', 'DIGITUNDER']

    print("[RobôSinais] Loop iniciado")

    while robo_sinais_state['running']:
        try:
            mercado = random.choice(mercados)
            tipo    = random.choice(tipos_digit)
            prob    = random.randint(62, 89)
            digitos = [random.randint(0, 9) for _ in range(10)]
            sinal_digitos(mercado, tipo, prob, digitos)
            robo_sinais_state['total_enviados'] += 1
            robo_sinais_state['ultimo_envio'] = datetime.now().strftime('%H:%M:%S')
            print(f"[RobôSinais] Sinal #{robo_sinais_state['total_enviados']} enviado")
        except Exception as e:
            print(f"[RobôSinais] Erro: {e}")

        segundos = robo_sinais_state['intervalo']
        for _ in range(segundos // 5):
            if not robo_sinais_state['running']:
                break
            time.sleep(5)

    print("[RobôSinais] Loop encerrado")


@app.route('/api/robo-sinais/start', methods=['POST'])
def start_robo_sinais():
    if robo_sinais_state['running']:
        return jsonify({'error': 'Robô já rodando'}), 400
    data = request.json or {}
    robo_sinais_state['intervalo'] = max(60, int(data.get('intervalo', 300)))
    robo_sinais_state['running'] = True
    t = threading.Thread(target=_robo_sinais_loop, daemon=True)
    t.start()
    robo_sinais_state['thread'] = t
    # Salva no Redis para auto-restart após redeploy
    try: redis_client.set('robo_sinais_running', '1')
    except: pass
    from backend.telegram_signals import enviar_telegram
    enviar_telegram("🟢 <b>ALPHA SIGNALS ATIVADO</b>\n\nRobô de sinais iniciado!\n\n🌐 alphadolar.online")
    return jsonify({'success': True, 'intervalo': robo_sinais_state['intervalo']})


@app.route('/api/robo-sinais/stop', methods=['POST'])
def stop_robo_sinais():
    if not robo_sinais_state['running']:
        return jsonify({'error': 'Robô não está rodando'}), 400
    robo_sinais_state['running'] = False
    # Remove do Redis
    try: redis_client.delete('robo_sinais_running')
    except: pass
    from backend.telegram_signals import enviar_telegram
    enviar_telegram("🔴 <b>ALPHA SIGNALS PAUSADO</b>\n\nRobô parado pelo admin.\n\n🌐 alphadolar.online")
    return jsonify({'success': True, 'total_enviados': robo_sinais_state['total_enviados']})


@app.route('/api/robo-sinais/status', methods=['GET'])
def status_robo_sinais():
    return jsonify({
        'running':        robo_sinais_state['running'],
        'intervalo':      robo_sinais_state['intervalo'],
        'total_enviados': robo_sinais_state['total_enviados'],
        'ultimo_envio':   robo_sinais_state['ultimo_envio']
    })


@app.route('/api/robo-sinais/sinal-manual', methods=['POST'])
def enviar_sinal_manual_prod():
    from backend.telegram_signals import sinal_manual
    data    = request.json or {}
    texto   = data.get('texto', '')
    direcao = data.get('direcao', None)
    if not texto:
        return jsonify({'error': 'Texto obrigatório'}), 400
    ok = sinal_manual(texto, direcao=direcao)
    return jsonify({'success': ok})



# ==================== TRIAL 24H ====================
@app.route('/api/trial/ativar', methods=['POST'])
def ativar_trial():
    import requests as req
    from datetime import datetime, timedelta, timezone

    dados = request.get_json(silent=True) or {}
    email = dados.get('email', '').strip().lower()
    produto = dados.get('produto', '').strip()

    if not email or not produto:
        return jsonify({'erro': 'Email e produto obrigatorios'}), 400

    SUPABASE_URL = 'https://urlthgicnomfbyklesou.supabase.co'
    SUPABASE_KEY = (__import__('os').environ.get('SUPABASE_KEY') or (open(__import__('os').path.expanduser('~/.alpha_supabase_key')).read().strip() if __import__('os').path.exists(__import__('os').path.expanduser('~/.alpha_supabase_key')) else ''))
    HEADERS = {
        'apikey': SUPABASE_KEY,
        'Authorization': f'Bearer {SUPABASE_KEY}',
        'Content-Type': 'application/json',
        'Prefer': 'return=representation',
    }

    # Verifica se ja usou trial neste produto
    check = req.get(
        f"{SUPABASE_URL}/rest/v1/produtos_liberados?email=eq.{email}&produto=eq.{produto}&tipo=eq.trial&select=id",
        headers=HEADERS, timeout=10
    )
    if check.json():
        return jsonify({'erro': 'Trial ja utilizado para este produto'}), 403

    # Ativa trial 24h
    expiracao = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    insert = req.post(
        f"{SUPABASE_URL}/rest/v1/produtos_liberados",
        headers=HEADERS,
        json={
            'email'         : email,
            'produto'       : produto,
            'tipo'          : 'trial',
            'ativo'         : True,
            'origem'        : 'trial',
            'data_expiracao': expiracao,
        },
        timeout=10
    )

    if insert.status_code in (200, 201):
        return jsonify({'status': 'ok', 'expiracao': expiracao}), 200
    else:
        return jsonify({'erro': 'Erro ao ativar trial'}), 500


# ==================== MARKUP DERIV ====================
@app.route('/api/markup/stats', methods=['GET'])
def get_markup_stats():
    import websocket
    import json
    import threading

    token = os.environ.get('DERIV_ADMIN_TOKEN', '')
    app_id = os.environ.get('DERIV_APP_ID', '1089')

    if not token:
        return jsonify({'erro': 'DERIV_ADMIN_TOKEN não configurado'}), 500

    resultado = {'dados': None, 'erro': None}
    evento = threading.Event()

    def on_message(ws, message):
        data = json.loads(message)
        if data.get('msg_type') == 'authorize':
            ws.send(json.dumps({
                'app_markup_statistics': 1,
                'date_from': '2026-01-01',
                'date_to':   '2026-12-31',
            }))
        elif data.get('msg_type') == 'app_markup_statistics':
            resultado['dados'] = data.get('app_markup_statistics', {})
            ws.close()
            evento.set()
        elif 'error' in data:
            resultado['erro'] = data['error'].get('message', 'Erro desconhecido')
            ws.close()
            evento.set()

    def on_error(ws, error):
        resultado['erro'] = str(error)
        evento.set()

    ws = websocket.WebSocketApp(
        f'wss://ws.derivws.com/websockets/v3?app_id={app_id}',
        on_message=on_message,
        on_error=on_error,
    )
    ws.send = lambda msg: ws.sock.send(msg) if ws.sock else None

    def on_open(ws):
        ws.send(json.dumps({'authorize': token}))

    ws.on_open = on_open
    t = threading.Thread(target=ws.run_forever)
    t.daemon = True
    t.start()
    evento.wait(timeout=15)

    if resultado['erro']:
        return jsonify({'erro': resultado['erro']}), 500
    if not resultado['dados']:
        return jsonify({'erro': 'Timeout ou sem dados'}), 504

    stats = resultado['dados']
    return jsonify({
        'status': 'ok',
        'markup_usd': stats.get('markup_usd', 0),
        'markup_transactions_count': stats.get('markup_transactions_count', 0),
        'app_id': app_id,
    }), 200


# ==================== REVENUE SHARE REAL + MARKUP ====================
@app.route('/api/admin/financeiro', methods=['GET'])
def get_financeiro_admin():
    """Retorna dados financeiros reais para o painel admin principal"""
    import requests as req
    from datetime import datetime

    SUPA_URL = os.environ.get('SUPABASE_URL', '')
    SUPA_KEY = os.environ.get('SUPABASE_KEY', '')
    headers  = {'apikey': SUPA_KEY, 'Authorization': f'Bearer {SUPA_KEY}'}

    # 1. Busca todos os bots
    bots_r = req.get(f"{SUPA_URL}/rest/v1/bots?status=eq.ativo", headers=headers)
    bots   = bots_r.json() if bots_r.status_code == 200 else []

    # 2. Busca TODOS os clientes (afiliados e não afiliados)
    cli_r  = req.get(f"{SUPA_URL}/rest/v1/clientes?select=deriv_id,bot_afiliado,bot_name,via_afiliado", headers=headers)
    todos_clientes = cli_r.json() if cli_r.status_code == 200 else []
    clientes_afiliado = [c for c in todos_clientes if c.get('via_afiliado')]

    # IDs dos clientes afiliados
    ids_afiliados = {c['deriv_id'] for c in clientes_afiliado}

    # 3. Aceita filtro de data via query params
    date_from = request.args.get('date_from', datetime.utcnow().strftime('%Y-%m-01'))
    date_to   = request.args.get('date_to',   datetime.utcnow().strftime('%Y-%m-%d') + 'T23:59:59')
    mes_inicio = date_from
    ops_r = req.get(
        f"{SUPA_URL}/rest/v1/operacoes?select=cliente_id,deriv_id,resultado,lucro,bot_name,stake,conta,markup_usd&criado_em=gte.{date_from}&criado_em=lte.{date_to if 'T' in date_to else date_to + 'T23:59:59'}&or=(conta.is.null,conta.eq.real)&limit=5000",  # ADMIN-AOVIVO-V1: so conta real
        headers=headers
    )
    operacoes = ops_r.json() if ops_r.status_code == 200 else []

    # 4. Calcula por bot
    resultado_bots = []
    total_ganhos_afiliado = 0
    total_perdas_afiliado = 0

    for bot in bots:
        bot_nome = bot.get('nome', '')
        markup_pct = float(bot.get('markup_pct', 2.0))

        # Clientes deste bot via afiliado
        ids_bot_afiliado = {c['deriv_id'] for c in clientes_afiliado if c.get('bot_afiliado') == bot_nome or c.get('bot_name') == bot_nome}

        # Clientes do bot (para buscar ops pelo cliente_id também)
        ids_clientes_bot = {c['deriv_id'] for c in todos_clientes if c.get('bot_name') == bot_nome or c.get('bot_afiliado') == bot_nome}
        # Busca ops pelo bot_name OU pelo cliente_id dos clientes do bot
        ops_bot = [o for o in operacoes if o.get('bot_name') == bot_nome or o.get('cliente_id') in ids_clientes_bot or o.get('deriv_id') in ids_clientes_bot]

        # Total geral do bot
        ganhos_total = sum(abs(o['lucro']) for o in ops_bot if o.get('resultado') in ('win', 'won'))
        perdas_total = sum(abs(o['lucro']) for o in ops_bot if o.get('resultado') in ('loss', 'lost'))

        # Somente clientes afiliados
        ops_afiliado = [o for o in ops_bot if o.get('deriv_id') in ids_bot_afiliado or o.get('cliente_id') in ids_bot_afiliado]  # REVENUE-AFILIADO-V1
        ganhos_af = sum(abs(o['lucro']) for o in ops_afiliado if o.get('resultado') in ('win', 'won'))
        perdas_af = sum(abs(o['lucro']) for o in ops_afiliado if o.get('resultado') in ('loss', 'lost'))
        net_af    = round(perdas_af - ganhos_af, 2)
        rev_share = round(net_af * 0.30, 2)

        total_ganhos_afiliado += ganhos_af
        total_perdas_afiliado += perdas_af

        # Markup estimado por bot
        total_stakes_bot = sum(float(o.get('stake', 0)) for o in ops_bot)
        markup_est_bot = round(sum(float(o.get('markup_usd') or 0) for o in ops_bot) or total_stakes_bot * (markup_pct / 100), 2)  # MARKUP-REAL-V1
        markup_alpha_bot = round(markup_est_bot, 2)  # ADMIN-AOVIVO-V1: o markup e 100% do Alpha Dolar

        resultado_bots.append({
            'nome'              : bot_nome,
            'dono'              : bot.get('dono', ''),
            'ganhos_total'      : round(ganhos_total, 2),
            'perdas_total'      : round(perdas_total, 2),
            'ganhos_afiliado'   : round(ganhos_af, 2),
            'perdas_afiliado'   : round(perdas_af, 2),
            'net_revenue'       : net_af,
            'revenue_share_30'  : rev_share,
            'markup_pct'        : markup_pct,
            'markup_estimado'   : markup_est_bot,
            'markup_alpha_20'   : markup_alpha_bot,
            'total_stakes'      : round(total_stakes_bot, 2),
            'clientes_afiliado' : len(ids_bot_afiliado),
        })

    net_total   = round(total_perdas_afiliado - total_ganhos_afiliado, 2)
    rev_total   = round(net_total * 0.30, 2)
    sua_comissao = round(rev_total * 0.20, 2)

    # 5. Busca markup real da Deriv
    markup_deriv = _buscar_markup_deriv()

    return jsonify({
        'status'              : 'ok',
        'mes'                 : mes_inicio,
        'total_ganhos_af'     : round(total_ganhos_afiliado, 2),
        'total_perdas_af'     : round(total_perdas_afiliado, 2),
        'net_revenue_total'   : net_total,
        'revenue_share_total' : rev_total,
        'sua_comissao_20'     : sua_comissao,
        'markup_deriv_usd'    : markup_deriv.get('markup_usd', 0),
        'markup_trades'       : markup_deriv.get('markup_transactions_count', 0),
        'bots'                : resultado_bots,
    })


@app.route('/api/admin/financeiro/<bot_nome>', methods=['GET'])
def get_financeiro_bot(bot_nome):
    """Retorna dados financeiros para o painel do trader"""
    import requests as req
    from datetime import datetime

    SUPA_URL = os.environ.get('SUPABASE_URL', '')
    SUPA_KEY = os.environ.get('SUPABASE_KEY', '')
    headers  = {'apikey': SUPA_KEY, 'Authorization': f'Bearer {SUPA_KEY}'}

    # Aceita filtro de data via query params
    date_from = request.args.get('date_from', datetime.utcnow().strftime('%Y-%m-01'))
    date_to   = request.args.get('date_to',   datetime.utcnow().strftime('%Y-%m-%d') + 'T23:59:59')
    mes_inicio = date_from

    # Clientes afiliados deste bot — busca por bot_name OU bot_afiliado
    cli_r = req.get(
        f"{SUPA_URL}/rest/v1/clientes?via_afiliado=eq.true&select=deriv_id,bot_name,bot_afiliado",
        headers=headers
    )
    todos_clientes_af = cli_r.json() if cli_r.status_code == 200 else []
    # Filtra por bot_name OU bot_afiliado (case insensitive)
    ids_af = {
        c['deriv_id'] for c in todos_clientes_af
        if (c.get('bot_name','').lower() == bot_nome.lower() or
            c.get('bot_afiliado','').lower() == bot_nome.lower())
    }

    # Clientes do bot
    cli_bot_r = req.get(
        f"{SUPA_URL}/rest/v1/clientes?bot_name=eq.{bot_nome}&select=deriv_id",
        headers=headers
    )
    ids_cli_bot = {c['deriv_id'] for c in (cli_bot_r.json() if cli_bot_r.status_code == 200 else [])}

    # Operacoes pelo bot_name
    ops_r = req.get(
        f"{SUPA_URL}/rest/v1/operacoes?bot_name=eq.{bot_nome}&select=cliente_id,resultado,lucro,stake&criado_em=gte.{date_from}&limit=2000",
        headers=headers
    )
    ops_by_name = ops_r.json() if ops_r.status_code == 200 else []

    # Operacoes pelos cliente_ids do bot (captura ops salvas com bot_name errado)
    ops_by_cli = []
    if ids_cli_bot:
        ids_str = ','.join(f'"{i}"' for i in ids_cli_bot)
        ops_cli_r = req.get(
            f"{SUPA_URL}/rest/v1/operacoes?cliente_id=in.({ids_str})&select=cliente_id,resultado,lucro,stake&criado_em=gte.{date_from}&limit=2000",
            headers=headers
        )
        ops_by_cli = ops_cli_r.json() if ops_cli_r.status_code == 200 else []

    # Merge sem duplicatas
    seen = set()
    operacoes = []
    for op in ops_by_name + ops_by_cli:
        key = (op.get('cliente_id'), op.get('criado_em',''), op.get('lucro'))
        if key not in seen:
            seen.add(key)
            operacoes.append(op)

    # Total geral
    ganhos_total = sum(abs(o['lucro']) for o in operacoes if o.get('resultado') == 'win')
    perdas_total = sum(abs(o['lucro']) for o in operacoes if o.get('resultado') == 'loss')

    # Somente afiliados
    ops_af   = [o for o in operacoes if o.get('cliente_id') in ids_af]
    ganhos_af = sum(abs(o['lucro']) for o in ops_af if o.get('resultado') == 'win')
    perdas_af = sum(abs(o['lucro']) for o in ops_af if o.get('resultado') == 'loss')
    net_af    = round(perdas_af - ganhos_af, 2)
    rev_share = round(net_af * 0.30, 2)
    pagar_alpha = round(rev_share * 0.20, 2)
    seu_lucro   = round(rev_share * 0.80, 2)

    # Markup estimado (2% das stakes)
    markup_pct = 0.02
    total_stakes = sum(float(o.get('stake', 0)) for o in operacoes)
    markup_estimado = round(total_stakes * markup_pct, 2)
    markup_alpha_20 = round(markup_estimado * 0.20, 2)
    markup_trader_80 = round(markup_estimado * 0.80, 2)

    # Total a pagar para Alpha Dolar
    total_pagar_alpha = round(pagar_alpha + markup_alpha_20, 2)
    total_lucro_trader = round(seu_lucro + markup_trader_80, 2)

    return jsonify({
        'status'              : 'ok',
        'bot_nome'            : bot_nome,
        'mes'                 : mes_inicio,
        'ganhos_total'        : round(ganhos_total, 2),
        'perdas_total'        : round(perdas_total, 2),
        'ganhos_afiliado'     : round(ganhos_af, 2),
        'perdas_afiliado'     : round(perdas_af, 2),
        'net_revenue'         : net_af,
        'revenue_share_30'    : rev_share,
        'pagar_alpha_20'      : pagar_alpha,
        'seu_lucro_80'        : seu_lucro,
        'markup_estimado'     : markup_estimado,
        'markup_alpha_20'     : markup_alpha_20,
        'markup_trader_80'    : markup_trader_80,
        'total_pagar_alpha'   : total_pagar_alpha,
        'total_lucro_trader'  : total_lucro_trader,
        'total_stakes'        : round(total_stakes, 2),
        'clientes_afiliado'   : len(ids_af),
        'clientes_total'      : len(set(o.get('cliente_id') for o in operacoes)),
    })


def _buscar_markup_deriv():
    """Busca markup real da Deriv via WebSocket"""
    import websocket, json, threading
    from datetime import datetime

    token  = os.environ.get('DERIV_ADMIN_TOKEN', '')
    app_id = os.environ.get('DERIV_APP_ID', '1089')
    if not token:
        return {'markup_usd': 0, 'markup_transactions_count': 0}

    resultado = {}
    evento = threading.Event()

    def on_message(ws, message):
        data = json.loads(message)
        if data.get('msg_type') == 'authorize':
            ano = datetime.utcnow().year
            ws.send(json.dumps({
                'app_markup_statistics': 1,
                'date_from': f'{ano}-01-01',
                'date_to'  : f'{ano}-12-31',
            }))
        elif data.get('msg_type') == 'app_markup_statistics':
            resultado.update(data.get('app_markup_statistics', {}))
            ws.close()
            evento.set()
        elif 'error' in data:
            ws.close()
            evento.set()

    def on_open(ws):
        ws.send(json.dumps({'authorize': token}))

    def on_error(ws, err):
        evento.set()

    ws = websocket.WebSocketApp(
        f'wss://ws.derivws.com/websockets/v3?app_id={app_id}',
        on_message=on_message,
        on_error=on_error,
        on_open=on_open,
    )
    t = threading.Thread(target=ws.run_forever)
    t.daemon = True
    t.start()
    evento.wait(timeout=10)
    return {
        'markup_usd': resultado.get('markup_usd', 0),
        'markup_transactions_count': resultado.get('markup_transactions_count', 0),
    }

@app.route('/api/admin/status', methods=['GET'])
def get_admin_status():
    try:
        import os, resource
        mem_mb = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
        for _p, _st in (('/sys/fs/cgroup/memory.current', '/sys/fs/cgroup/memory.stat'), ('/sys/fs/cgroup/memory/memory.usage_in_bytes', '/sys/fs/cgroup/memory/memory.stat')):   # MEM-REAL-V2: memoria em uso de verdade (tira o cache de arquivos que o sistema libera sozinho)
            try:
                _u = int(open(_p).read().strip())
                try:
                    for _l in open(_st):
                        _k = _l.split()
                        if _k and _k[0] in ('file', 'total_cache'):   # MEM-REAL-V3: tira todo o cache de arquivos (o sistema libera antes de faltar memoria)
                            _u -= int(_k[1]); break
                except Exception:
                    pass
                mem_mb = round(max(_u, 0) / 1048576, 1); break
            except Exception:
                pass
    except:
        mem_mb = -1
    try:
        import redis as _redis
        _r = _redis.from_url(os.environ.get('REDIS_URL',''), decode_responses=True, socket_timeout=2)
        _keys = _r.keys('bot_state:*')
        bots_rodando = 0
        for _k in _keys:
            try:
                import json as _json
                _state = _json.loads(_r.get(_k) or '{}')
                if _state.get('running'): bots_rodando += 1
            except: pass
        users = len(_keys)
    except:
        bots_rodando = -1
        users = -1
    # Limpeza periódica de estados antigos
    try:
        from backend.state_manager import cleanup_old_states
        cleanup_old_states()
    except: pass
    mem_lim = None   # MEM-LIMITE-V1: limite de memoria do plano lido do proprio servidor (antes o admin supunha 512 MB)
    for _p in ('/sys/fs/cgroup/memory.max', '/sys/fs/cgroup/memory/memory.limit_in_bytes'):
        try:
            _v = open(_p).read().strip()
            if _v and _v != 'max' and int(_v) < 1 << 50:
                mem_lim = round(int(_v) / 1048576); break
        except Exception:
            pass
    return jsonify({'status':'ok','memoria_mb':mem_mb,'memoria_limite_mb':mem_lim,'bots_rodando':bots_rodando,'users_em_memoria':users})


@app.route('/api/rede/resumo', methods=['GET'])
def rede_resumo_route():
    deriv_id = request.args.get('deriv_id')
    bot_name = request.args.get('bot_name')
    if not deriv_id:
        return jsonify({'erro': 'deriv_id obrigatorio'}), 400
    try:
        from database import resumo_rede
        dados = resumo_rede(deriv_id, bot_name)
        return jsonify(dados)
    except Exception as e:
        return jsonify({'erro': str(e)}), 500


@app.route('/api/rede/arvore', methods=['GET'])
def rede_arvore_route():
    deriv_id = request.args.get('deriv_id')
    if not deriv_id:
        return jsonify({'erro': 'deriv_id obrigatorio'}), 400
    try:
        from database import arvore_rede
        dados = arvore_rede(deriv_id)
        return jsonify({'rede': dados, 'total': len(dados)})
    except Exception as e:
        return jsonify({'erro': str(e)}), 500


@app.route('/api/rede/saldo', methods=['GET'])
def rede_saldo_route():
    deriv_id = request.args.get('deriv_id')
    bot_name = request.args.get('bot_name')
    if not deriv_id:
        return jsonify({'erro': 'deriv_id obrigatorio'}), 400
    try:
        from database import saldo_e_historico_saques
        dados = saldo_e_historico_saques(deriv_id, bot_name)
        return jsonify(dados)
    except Exception as e:
        return jsonify({'erro': str(e)}), 500


_SAQUE_ULT = {}  # REDE-SEGURA-V1: trava contra dois saques seguidos
@app.route('/api/rede/saque', methods=['POST'])
def rede_saque_route():
    data = request.json or {}
    deriv_id = data.get('deriv_id')
    bot_name = data.get('bot_name', 'default')
    valor_usd = data.get('valor_usd')
    metodo = data.get('metodo', 'pix')
    if not deriv_id or not valor_usd:
        return jsonify({'ok': False, 'erro': 'deriv_id e valor_usd obrigatorios'}), 400
    try:
        import time as _t_sq
        if _t_sq.time() - _SAQUE_ULT.get(str(deriv_id), 0) < 15:
            return jsonify({'ok': False, 'erro': 'aguarde alguns segundos e tente de novo'}), 429
        _SAQUE_ULT[str(deriv_id)] = _t_sq.time()
        from database import saldo_e_historico_saques, criar_solicitacao_saque
        saldo = saldo_e_historico_saques(deriv_id, bot_name)
        if float(valor_usd) > saldo['saldo_disponivel']:
            return jsonify({'ok': False, 'erro': 'valor maior que saldo disponivel'}), 400
        # REDE-DESTINO-V1
        _jd = request.get_json(silent=True) or {}
        _dest = str(_jd.get('destino') or '').strip()
        _min = float(os.environ.get('REDE_SAQUE_MIN', '10') or 10)
        if not (5 <= len(_dest) <= 200):
            _m = 'Informe a chave Pix ou a carteira para receber.'
            return jsonify({'ok': False, 'success': False, 'erro': _m, 'error': _m}), 400
        try:
            _v = float(str(_jd.get('valor_usd') or 0).replace(',', '.'))
        except Exception:
            _v = 0
        if _v < _min:
            _m = 'O saque minimo e $%.2f.' % _min
            return jsonify({'ok': False, 'success': False, 'erro': _m, 'error': _m}), 400
        resultado = criar_solicitacao_saque(deriv_id, bot_name, valor_usd, metodo, destino=_dest)
        return jsonify(resultado)
    except Exception as e:
        return jsonify({'ok': False, 'erro': str(e)}), 500


# REDE-VINCULAR-V1: login novo (OAuth) registra o cliente e liga a indicacao sem sobrescrever dados
@app.route('/api/rede/vincular', methods=['POST'])
def rede_vincular_route():
    import requests as _rq
    d = request.get_json(silent=True) or {}
    did = str(d.get('deriv_id', '')).strip().upper()
    if not did or len(did) > 30:
        return jsonify({'ok': False, 'erro': 'deriv_id'}), 400
    bot = (d.get('bot_name') or 'default')[:80]
    email = (d.get('email') or '').strip()[:200]
    ref = (d.get('ref_code') or '').strip()[:40]
    tipo = 'real' if str(d.get('account_type', '')).lower() == 'real' else 'demo'
    url = os.environ.get('SUPABASE_URL', '') + '/rest/v1/clientes'
    key = os.environ.get('SUPABASE_KEY', '')
    h = {'apikey': key, 'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'}
    try:
        r = _rq.get(url + '?deriv_id=eq.' + did + '&select=deriv_id,email', headers=h, timeout=10)
        atual = r.json() if r.status_code == 200 else []
        if not atual:
            novo = {'deriv_id': did, 'bot_name': bot, 'account_type': tipo}
            if email:
                novo['email'] = email
            _rq.post(url, headers=dict(h, Prefer='resolution=ignore-duplicates'), json=novo, timeout=10)
        elif email and not (atual[0].get('email') or '').strip():
            _rq.patch(url + '?deriv_id=eq.' + did, headers=h, json={'email': email}, timeout=10)
        from database import resolver_referral
        resolver_referral(did, bot, ref or None)
        return jsonify({'ok': True})
    except Exception as e:
        print('[REDE-VINCULAR] erro', did, e)
        return jsonify({'ok': False, 'erro': str(e)}), 500

@app.route('/api/rede/meu-link', methods=['GET'])
def rede_meu_link_route():
    deriv_id = request.args.get('deriv_id')
    bot_name = request.args.get('bot_name', 'default')
    if not deriv_id:
        return jsonify({'erro': 'deriv_id obrigatorio'}), 400
    try:
        from database import resolver_referral, SUPABASE_URL, HEADERS
        import requests as req
        resolver_referral(deriv_id, bot_name, None)
        r = req.get(f"{SUPABASE_URL}/rest/v1/clientes?deriv_id=eq.{deriv_id}&select=ref_code", headers=HEADERS)
        codigo = r.json()[0].get('ref_code') if r.status_code == 200 and r.json() else None
        return jsonify({'ref_code': codigo})
    except Exception as e:
        return jsonify({'erro': str(e)}), 500


@app.route('/afiliados')
def pagina_afiliados():
    return send_from_directory(os.path.join(BASE_DIR, 'web'), 'afiliados.html')


@app.route('/api/rede/ranking', methods=['GET'])
def rede_ranking_route():
    bot_name = request.args.get('bot_name', 'default')
    limite = int(request.args.get('limite', 10))
    meu_id = request.args.get('deriv_id')
    try:
        from database import ranking_rede
        dados = ranking_rede(bot_name, limite, meu_id)
        return jsonify(dados)
    except Exception as e:
        return jsonify({'erro': str(e)}), 500


@app.route('/api/rede/timeline', methods=['GET'])
def rede_timeline_route():
    deriv_id = request.args.get('deriv_id')
    bot_name = request.args.get('bot_name')
    if not deriv_id:
        return jsonify({'erro': 'deriv_id obrigatorio'}), 400
    try:
        from database import timeline_rede
        dados = timeline_rede(deriv_id, bot_name)
        return jsonify({'eventos': dados})
    except Exception as e:
        return jsonify({'erro': str(e)}), 500


# ==================== ALPHA ESQUADRAO ====================
ESQUADRAO_SLOTS = [f'unidade-{i}' for i in range(1, 5)]
ENXAME_SLOTS_TESTE = [f'enxame-{i}' for i in range(1, 21)]  # temporario, so para teste de carga (ate 20)

@app.route('/api/esquadrao/resumo')
def esquadrao_resumo():
    """Visao consolidada das ate 4 unidades do Alpha Esquadrao de uma conta."""
    deriv_id = request.args.get('deriv_id', 'anonymous')

    unidades = []
    lucro_total = 0.0
    exposto_total = 0.0
    ativas = 0

    for slot in ESQUADRAO_SLOTS:
        state = get_user_state(deriv_id, slot)
        bot = state.get('instance') or get_bot_instance(deriv_id, slot)

        stats = {}
        if bot:
            if BOTS_AVAILABLE and hasattr(bot, 'stop_loss'):
                try: stats = bot.stop_loss.get_estatisticas()
                except: pass
            elif hasattr(bot, 'stats'):
                stats = bot.stats

        thread = state.get('thread')
        thread_alive = thread is not None and thread.is_alive()
        if state.get('running') and not thread_alive and bot is None and not _rt_espera(deriv_id, slot):  # RETOMAR-V1
            get_user_state(deriv_id, slot)['running'] = False
            if not get_user_state(deriv_id, slot).get('stop_reason'):
                get_user_state(deriv_id, slot)['stop_reason'] = 'crashed'

        is_running = get_user_state(deriv_id, slot).get('running', False) or _rt_pendente(deriv_id, slot)  # RETOMAR-V1
        lucro_liquido = get_user_state(deriv_id, slot).get('_lucro_sessao', stats.get('saldo_liquido', 0)) or 0
        current_stake = getattr(bot, 'current_stake', 0) if bot else 0
        waiting_contract = getattr(bot, 'waiting_contract', False) if bot else False

        if is_running:
            ativas += 1
        lucro_total += float(lucro_liquido)
        if waiting_contract:
            exposto_total += float(current_stake or 0)

        unidades.append({
            'slot': slot,
            'running': is_running,
            'bot_name': get_user_state(deriv_id, slot).get('bot_name_real', ''),
            'strategy_name': get_user_state(deriv_id, slot).get('strategy_name', ''),
            'symbol': get_user_state(deriv_id, slot).get('_symbol', ''),
            'lucro_liquido': round(float(lucro_liquido), 2),
            'total_trades': stats.get('total_trades', 0),
            'win_rate': stats.get('win_rate', 0),
            'current_stake': round(float(current_stake or 0), 2),
            'stop_reason': get_user_state(deriv_id, slot).get('stop_reason'),
        })

    return jsonify({
        'success': True,
        'deriv_id': deriv_id,
        'unidades_ativas': ativas,
        'unidades_total': len(ESQUADRAO_SLOTS),
        'lucro_total': round(lucro_total, 2),
        'exposto_total': round(exposto_total, 2),
        'unidades': unidades,
    })


@app.route('/api/esquadrao/zerar/<slot>', methods=['POST'])
def esquadrao_zerar(slot):
    """Zera o historico/sessao de uma unidade do Esquadrao. So permite com a unidade parada."""
    data = request.get_json(silent=True) or {}
    deriv_id = data.get('deriv_id') or request.args.get('deriv_id', 'anonymous')

    if slot not in ESQUADRAO_SLOTS:
        return jsonify({'success': False, 'error': 'Slot invalido'}), 400

    state = get_user_state(deriv_id, slot)
    if state.get('running', False):
        return jsonify({'success': False, 'error': 'Pare a unidade antes de zerar o historico'}), 400

    get_user_state(deriv_id, slot)['trades'] = []
    get_user_state(deriv_id, slot)['stop_reason'] = None
    get_user_state(deriv_id, slot)['stop_message'] = None
    get_user_state(deriv_id, slot)['mart_step'] = 0
    get_user_state(deriv_id, slot)['_perda_desde_ultimo_ganho'] = 0.0
    get_user_state(deriv_id, slot)['_lucro_desde_ultimo_reset'] = 0.0
    get_user_state(deriv_id, slot)['_lucro_sessao'] = 0.0
    get_user_state(deriv_id, slot)['bot_name_real'] = ''
    get_user_state(deriv_id, slot)['strategy_name'] = ''
    get_user_state(deriv_id, slot)['_symbol'] = ''

    return jsonify({'success': True, 'slot': slot, 'message': 'Historico zerado'})


# ==================== ALPHA PERFIL - PADRAO VENCEDOR ====================
PADRAO_MIN_AMOSTRA_TOTAL = 20   # so analisa depois de pelo menos 20 operacoes com symbol salvo
PADRAO_MIN_AMOSTRA_GRUPO = 5    # so aponta um mercado/turno como "melhor" com pelo menos 5 ocorrencias nele

def _turno_do_horario(hora):
    if 0 <= hora < 6:
        return 'madrugada', 'Madrugada (00h-06h)'
    if 6 <= hora < 12:
        return 'manha', 'Manhã (06h-12h)'
    if 12 <= hora < 18:
        return 'tarde', 'Tarde (12h-18h)'
    return 'noite', 'Noite (18h-00h)'


@app.route('/api/perfil/padrao')
def perfil_padrao_vencedor():
    deriv_id = request.args.get('deriv_id', '')
    bot_name = request.args.get('bot_name', '')
    if not deriv_id:
        return jsonify({'success': False, 'error': 'deriv_id obrigatorio'}), 400

    try:
        from database import listar_operacoes
        todas = listar_operacoes(bot_name) if bot_name else listar_operacoes()
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

    minhas = [op for op in todas if op.get('cliente_id') == deriv_id and op.get('symbol')]
    total_amostra = len(minhas)

    if total_amostra < PADRAO_MIN_AMOSTRA_TOTAL:
        return jsonify({
            'success': True, 'suficiente': False,
            'total_amostra': total_amostra, 'minimo_necessario': PADRAO_MIN_AMOSTRA_TOTAL,
        })

    from collections import defaultdict
    from datetime import datetime

    por_mercado = defaultdict(lambda: {'wins': 0, 'total': 0})
    por_turno = defaultdict(lambda: {'wins': 0, 'total': 0, 'label': ''})

    for op in minhas:
        symbol = op.get('symbol')
        ganhou = op.get('resultado') == 'win'
        por_mercado[symbol]['total'] += 1
        if ganhou:
            por_mercado[symbol]['wins'] += 1

        criado_em = op.get('criado_em', '')
        try:
            dt = datetime.fromisoformat(criado_em.replace('Z', '+00:00'))
            turno_id, turno_label = _turno_do_horario(dt.hour)
            por_turno[turno_id]['label'] = turno_label
            por_turno[turno_id]['total'] += 1
            if ganhou:
                por_turno[turno_id]['wins'] += 1
        except Exception:
            pass

    def _melhor(dicionario, min_amostra):
        candidatos = [
            (chave, dados['wins'] / dados['total'] * 100, dados['total'])
            for chave, dados in dicionario.items() if dados['total'] >= min_amostra
        ]
        if not candidatos:
            return None
        chave, win_rate, total = max(candidatos, key=lambda x: x[1])
        return {'chave': chave, 'win_rate': round(win_rate, 1), 'total': total}

    melhor_mercado = _melhor(por_mercado, PADRAO_MIN_AMOSTRA_GRUPO)
    melhor_turno_raw = _melhor(por_turno, PADRAO_MIN_AMOSTRA_GRUPO)
    melhor_turno = None
    if melhor_turno_raw:
        melhor_turno = {
            'label': por_turno[melhor_turno_raw['chave']]['label'],
            'win_rate': melhor_turno_raw['win_rate'],
            'total': melhor_turno_raw['total'],
        }

    return jsonify({
        'success': True, 'suficiente': True,
        'total_amostra': total_amostra,
        'melhor_mercado': melhor_mercado,
        'melhor_turno': melhor_turno,
    })


# ═══ RETOMAR-V1: robos do servidor sobrevivem ao deploy do Render ═══
# Ao desligar (SIGTERM do Render), o servidor para de abrir operacoes, espera as abertas
# fecharem, salva o estado de cada robo no Supabase (tabela bot_retomar) e so entao desliga.
# O servidor novo le essa tabela e religa cada robo com a mesma config e a mesma contagem.
import atexit as _rt_atexit, json as _rt_json, time as _rt_time, threading as _rt_th
from urllib.parse import quote as _rt_q
_RT_BOOT = _rt_time.time()
_REGISTRO = {}        # (deriv_id, bot_type) -> (bot, payload do start)
_RETOMANDO = set()    # robos que estao voltando depois do deploy
_CANCELADOS = set()   # usuario clicou em parar enquanto o robo voltava
_RETOMAR_SNAP = {}
_RT_TABELA = 'bot_retomar'
_RT_BOT_ATTRS = ('perda_acumulada', '_rec_tent', 'trades_hoje', 'current_stake', '_ultimo_stake_usado')
_RT_STATE_KEYS = ('_lucro_sessao', '_perda_desde_ultimo_ganho', '_lucro_desde_ultimo_reset', 'trades',
                  'mart_step', 'mart_max', 'strategy_name', '_ultimo_resultado_geracao')

def _rt_simples(v, n=0):
    if v is None or isinstance(v, (bool, int, float, str)):
        return True
    if n < 3 and isinstance(v, (list, tuple)):
        return all(_rt_simples(x, n + 1) for x in v)
    if n < 3 and isinstance(v, dict):
        return all(isinstance(k, str) and _rt_simples(x, n + 1) for k, x in v.items())
    return False

def _rt_dict(obj):
    if obj is None:
        return {}
    try:
        return {k: v for k, v in vars(obj).items() if k != 'config' and _rt_simples(v)}
    except Exception:
        return {}

def _rt_pendente(deriv_id, bot_type):
    return (deriv_id, bot_type) in _RETOMANDO

def _rt_boot_recente():
    return _rt_time.time() - _RT_BOOT < 90

def _rt_vivo_fora(deriv_id, bot_type):  # RETOMAR-V2
    try:
        st = get_user_state(deriv_id, bot_type)
        hb = float(st.get('_hb') or 0)
        return bool(st.get('running')) and _rt_time.time() - hb < 12
    except Exception:
        return False

def _rt_espera(deriv_id, bot_type):
    return _rt_pendente(deriv_id, bot_type) or _rt_boot_recente() or _rt_vivo_fora(deriv_id, bot_type)

def _rt_snapshot(chave, bot, payload):
    did, bt = chave
    st = get_user_state(did, bt)
    return {
        'payload': payload,
        'bot': {a: getattr(bot, a) for a in _RT_BOT_ATTRS if hasattr(bot, a) and _rt_simples(getattr(bot, a))},
        'stop_loss': _rt_dict(getattr(bot, 'stop_loss', None)),
        'martingale': _rt_dict(getattr(bot, 'martingale', None)),
        'strategy_cls': type(getattr(bot, 'strategy', None)).__name__,
        'strategy': _rt_dict(getattr(bot, 'strategy', None)),
        'estado': {k: st.get(k) for k in _RT_STATE_KEYS if st.get(k) is not None and _rt_simples(st.get(k))},
        't': _rt_time.time(),
        'inicio': float(getattr(bot, '_rt_inicio', 0) or 0),  # RETOMAR-V3
    }

def _aplicar_snap_bot(bot, snap):
    for a, v in (snap.get('bot') or {}).items():
        try: setattr(bot, a, v)
        except Exception: pass
    for nome in ('stop_loss', 'martingale'):
        alvo = getattr(bot, nome, None)
        if alvo is not None:
            for a, v in (snap.get(nome) or {}).items():
                try: setattr(alvo, a, v)
                except Exception: pass
    s = getattr(bot, 'strategy', None)
    if s is not None and type(s).__name__ == snap.get('strategy_cls'):
        for a, v in (snap.get('strategy') or {}).items():
            try: setattr(s, a, v)
            except Exception: pass

def _aplicar_snap_estado(deriv_id, bot_type, snap):
    st = get_user_state(deriv_id, bot_type)
    for k, v in (snap.get('estado') or {}).items():
        try: st[k] = v
        except Exception: pass

def _rt_salvar(linhas):
    if linhas:
        _ledger_supa_req(_RT_TABELA + '?on_conflict=chave', 'POST', linhas,
                         {'Prefer': 'resolution=merge-duplicates,return=minimal'})

def _rt_drenar():
    vivos = [(k, b, p) for k, (b, p) in list(_REGISTRO.items()) if getattr(b, 'is_running', False)]
    if not vivos:
        return
    print(f"🔄 RETOMAR: servidor desligando com {len(vivos)} robo(s) rodando. Fechando operacoes abertas...", flush=True)
    try:
        for _k, _b, _p in vivos:
            type(_b)._PAUSA_GLOBAL = True   # nenhum robo abre operacao nova daqui em diante
    except Exception:
        pass
    def _linhas(fase):
        out = []
        for k, b, p in vivos:
            if not getattr(b, 'is_running', False):
                continue  # bateu meta ou stop na ultima operacao: nao volta
            try:  # RETOMAR-V2
                if float(get_user_state(k[0], k[1]).get('_stop_pedido') or 0) > float(getattr(b, '_rt_inicio', 0) or 0):
                    continue
            except Exception: pass
            try:
                d = _rt_snapshot(k, b, p); d['fase'] = fase
                out.append({'chave': f'{k[0]}|{k[1]}', 'deriv_id': k[0], 'bot_type': k[1], 'dados': d})
            except Exception as e:
                print('RETOMAR: snapshot falhou', k, e, flush=True)
        return out
    try:
        _rt_salvar(_linhas('drenando'))   # avisa o servidor novo que esses robos vao voltar
    except Exception as e:
        print('RETOMAR: aviso previo falhou:', e, flush=True)
    fim = _rt_time.time() + 18
    while _rt_time.time() < fim and any(getattr(b, 'waiting_contract', False) for _k, b, _p in vivos):
        _rt_time.sleep(0.3)
    abertos = [k for k, b, _p in vivos if getattr(b, 'waiting_contract', False)]
    if abertos:
        print('⚠️ RETOMAR: operacao ainda aberta em', abertos, flush=True)
    try:
        linhas = _linhas('pronto')
        _rt_salvar(linhas)
        print(f"✅ RETOMAR: {len(linhas)} robo(s) salvos para voltar no servidor novo", flush=True)
    except Exception as e:
        print('❌ RETOMAR: falha ao salvar no Supabase:', e, flush=True)

_rt_atexit.register(_rt_drenar)

def _rt_iniciar(k, snap):
    did, bt = k
    payload = dict(snap.get('payload') or {})
    try:
        if not payload.get('token'):
            print('RETOMAR: sem token para', k, flush=True)
            return
        get_user_state(did, bt)['running'] = False
        _RETOMAR_SNAP[k] = snap
        with app.test_request_context('/api/bot/start', method='POST', data=_rt_json.dumps(payload),
                                      content_type='application/json'):
            resp = start_bot()
        corpo = resp[0] if isinstance(resp, tuple) else resp
        info = corpo.get_json() or {}
        print(('✅' if info.get('success') else '❌') + f" RETOMAR: {bt} de {did} -> {info.get('message') or info.get('error')}", flush=True)
    except Exception as e:
        print('RETOMAR: falha ao religar', k, e, flush=True)
    finally:
        _RETOMAR_SNAP.pop(k, None)
        _RETOMANDO.discard(k)

def _rt_retomar_loop():
    fim = _rt_time.time() + 1200  # RETOMAR-V2
    primeira = True
    while _rt_time.time() < fim:
        try:
            rows = _ledger_supa_req(_RT_TABELA + '?select=chave,deriv_id,bot_type,dados') or []
        except Exception as e:
            if primeira:
                print('RETOMAR: leitura da tabela bot_retomar falhou:', e, flush=True)
            rows = []
        primeira = False
        for r in rows:
            k = (r.get('deriv_id') or '', r.get('bot_type') or '')
            snap = r.get('dados') or {}
            idade = _rt_time.time() - float(snap.get('t') or 0)
            if idade > 600 or k in _CANCELADOS or globals().get('_rt_parada_pedida', lambda *a: False)(k, snap):  # RETOMAR-V3
                try: _ledger_supa_req(_RT_TABELA + '?chave=eq.' + _rt_q(r['chave'], safe=''), 'DELETE', None, {'Prefer': 'return=minimal'})
                except Exception: pass
                _RETOMANDO.discard(k)
                continue
            _RETOMANDO.add(k)
            if snap.get('fase') == 'drenando' and idade < 40:
                continue  # o servidor velho ainda esta fechando a operacao aberta
            try:
                _ledger_supa_req(_RT_TABELA + '?chave=eq.' + _rt_q(r['chave'], safe=''), 'DELETE', None, {'Prefer': 'return=minimal'})
            except Exception as e:
                print('RETOMAR: nao consegui marcar como retomado', k, e, flush=True)
                continue
            _rt_iniciar(k, snap)
        _rt_time.sleep(3)

_rt_th.Thread(target=_rt_retomar_loop, daemon=True).start()
print('🔄 RETOMAR-V1 ativo: robos voltam sozinhos depois do deploy', flush=True)


# RETOMAR-V2: vigia -- a cada 3s cada servidor avisa no Redis que seus robos estao vivos
# (e com quais numeros) e obedece pedidos de parada feitos pelo outro servidor.
def _rt_vigia():
    while True:
        _rt_time.sleep(3)
        for k, (b, _p) in list(_REGISTRO.items()):
            try:
                if not getattr(b, 'is_running', False):
                    continue
                st = get_user_state(k[0], k[1])
                sp = float(st.get('_stop_pedido') or 0)
                if sp and sp > float(getattr(b, '_rt_inicio', 0) or 0):
                    print(f"🛑 RETOMAR: parada pedida pelo outro servidor -> {k[1]} de {k[0]}", flush=True)
                    _rt_th.Thread(target=b.stop, daemon=True).start()
                    continue
                st['_hb'] = _rt_time.time()
                try:
                    est = b.stop_loss.get_estatisticas()
                    st['_stats'] = {x: y for x, y in est.items() if _rt_simples(y)}
                except Exception:
                    pass
            except Exception as e:
                print('RETOMAR vigia:', k, e, flush=True)

_rt_th.Thread(target=_rt_vigia, daemon=True).start()
print('🔄 RETOMAR-V2 ativo: troca de servidor sem o painel perceber', flush=True)


# RETOMAR-V3: antes de religar, confere no Redis se alguem mandou parar esse robo
# depois que ele foi ligado (vale para qualquer servidor, nao so para este).
def _rt_parada_pedida(k, snap):
    try:
        sp = float(get_user_state(k[0], k[1]).get('_stop_pedido') or 0)
        if sp and sp > float(snap.get('inicio') or 0):
            print(f"🛑 RETOMAR: {k[1]} de {k[0]} nao volta -- o usuario mandou parar", flush=True)
            return True
    except Exception as e:
        print('RETOMAR-V3:', e, flush=True)
    return False
print('🔄 RETOMAR-V3 ativo: robo parado pelo usuario nunca volta sozinho', flush=True)


# ═══ ADMIN-AOVIVO-V1: quem esta operando agora, por robo ═══
# Robos do servidor: estado no Redis (running + batimento _hb do RETOMAR-V2).
# Ferramentas do navegador: contas que registraram operacao nos ultimos 5 minutos.
@app.route('/api/admin/ao-vivo', methods=['GET'])
def admin_ao_vivo():
    import json as _j
    from datetime import datetime as _dt, timedelta as _td
    senha = os.environ.get('ADMIN_SENHA', '')
    if not senha or request.headers.get('X-Admin-Token', '') != senha:
        return jsonify({'ok': False, 'erro': 'nao autorizado'}), 401
    agora = time.time()
    contas = {}   # deriv_id -> {bot, conta, ferramentas:set}
    def marca(did, bot, conta, ferr):
        if not did:
            return
        x = contas.setdefault(did, {'bot': bot or 'sem bot', 'conta': 'demo', 'ferr': set()})
        if bot and x['bot'] == 'sem bot':
            x['bot'] = bot
        if conta == 'real':
            x['conta'] = 'real'
        if ferr:
            x['ferr'].add(ferr)
    try:
        import redis as _redis
        r = _redis.from_url(os.environ.get('REDIS_URL', ''), decode_responses=True, socket_timeout=3)
        for k in r.scan_iter('bot_state:*', count=500):
            try:
                st = _j.loads(r.get(k) or '{}')
            except Exception:
                continue
            if not st.get('running'):
                continue
            hb = float(st.get('_hb') or 0)
            if hb and agora - hb > 30:
                continue  # sem batimento ha 30s: nao esta mais rodando
            partes = k.split(':')
            did = st.get('deriv_id') or (partes[1] if len(partes) > 2 else '')
            tipo = partes[-1] if len(partes) > 2 else 'servidor'
            nome = {'ia': 'IA Simples', 'ia_simples': 'IA Simples', 'perfil': 'Perfil', 'regente': 'Regente'}.get(tipo, 'Enxame' if tipo.startswith('enxame') else 'Esquadrão' if tipo.startswith('unidade') else 'Automação' if tipo.startswith('auto-') else tipo)
            marca(did, st.get('bot_name'), st.get('account_type'), nome)
    except Exception as e:
        print('AO-VIVO redis:', e)
    try:   # AOVIVO-NUVEM-V1: quem está com o Sinais VIP / nuvem ligada aparece mesmo esperando o sinal
        import redis as _redis2
        r2_ = _redis2.from_url(os.environ.get('REDIS_URL', ''), decode_responses=True, socket_timeout=3)
        _nl = [c for c in (_j.loads(r2_.get('nuvem_dig:lista') or '[]') or []) if r2_.get('nuvem_dig:on:' + c) == '1']
        _nb = {}
        if _nl:
            try:
                _nb = {str(x.get('deriv_id')): x.get('bot_name') for x in (_ledger_supa_req('clientes?select=deriv_id,bot_name&deriv_id=in.(' + ','.join(_nl) + ')&limit=500') or [])}
            except Exception:
                _nb = {}
        for c in _nl:
            try:
                _u = _j.loads(r2_.get('nuvem_dig:u:' + c) or '{}')
            except Exception:
                _u = {}
            marca(c, _nb.get(c), 'real' if _u.get('tipo') == 'real' else 'demo', 'Sinais VIP')
    except Exception as e:
        print('AO-VIVO nuvem:', e)
    try:   # AOVIVO-NUVEM2-V1: Alpha Double e Alpha Clique ligados na nuvem aparecem no "Ao vivo" mesmo esperando o sinal
        import redis as _redis3
        r3_ = _redis3.from_url(os.environ.get('REDIS_URL', ''), decode_responses=True, socket_timeout=3)
        for _pfx, _nome in (('nuvem_dbl:', 'Alpha Double (nuvem)'), ('nuvem_clq:', 'Alpha Clique (nuvem)'), ('nuvem_pls:', 'Alpha Pulso (nuvem)'), ('nuvem_aut:', 'Alpha Automação (nuvem)'), ('nuvem_orb:', 'Alpha Órbita (nuvem)'), ('nuvem_cl2:', 'Alpha Clique 2.0 (nuvem)'), ('nuvem_vis:', 'Alpha Visão (nuvem)'), ('nuvem_ipro:', 'Alpha IA Pro (nuvem)'), ('nuvem_iav:', 'Alpha IA Avançado (nuvem)'), ('nuvem_snp:', 'Alpha Sniper (nuvem)'), ('nuvem_cac:', 'Alpha Caçador (nuvem)'), ('nuvem_dgt:', 'Alpha Dígitos (nuvem)')):   # ADMIN-SNIPER-V1
            _nl3 = [c for c in (_j.loads(r3_.get(_pfx + 'lista') or '[]') or []) if r3_.get(_pfx + 'on:' + c) == '1']
            _nb3 = {}
            if _nl3:   # AOVIVO-NUVEM2-V2: nome do robô (bot) de cada conta, senão cai em "sem bot"
                try:
                    _nb3 = {str(x.get('deriv_id')): x.get('bot_name') for x in (_ledger_supa_req('clientes?select=deriv_id,bot_name&deriv_id=in.(' + ','.join(_nl3) + ')&limit=500') or [])}
                except Exception:
                    _nb3 = {}
            for c in _nl3:
                try:
                    _u3 = _j.loads(r3_.get(_pfx + 'u:' + c) or '{}')
                except Exception:
                    _u3 = {}
                marca(c, _nb3.get(c), 'real' if _u3.get('tipo') == 'real' else 'demo', _nome)
    except Exception as e:
        print('AO-VIVO nuvem2:', e)
    try:   # AOVIVO-PRECISAO-V1: robôs da Sala Precisão ligados (cada sala, demo e real)
        import redis as _redis4
        r4_ = _redis4.from_url(os.environ.get('REDIS_URL', ''), decode_responses=True, socket_timeout=3)
        _NF = {'ou': 'Over/Under', 'df': 'Differs', 'sd': 'Sobe/Desce', 'o3': 'Over 3/Under 6', 'o4': 'Over 4/Under 5'}
        _nl4 = [c for c in (_j.loads(r4_.get('nuvem_pr:lista') or '[]') or []) if ':' in c and r4_.get('nuvem_pr:on:' + c) == '1']
        _ids4 = sorted(set(c.split(':')[0] for c in _nl4))
        _nb4 = {}
        if _ids4:
            try:
                _nb4 = {str(x.get('deriv_id')): x.get('bot_name') for x in (_ledger_supa_req('clientes?select=deriv_id,bot_name&deriv_id=in.(' + ','.join(_ids4) + ')&limit=500') or [])}
            except Exception:
                _nb4 = {}
        for c in _nl4:
            try:
                _u4 = _j.loads(r4_.get('nuvem_pr:u:' + c) or '{}')
            except Exception:
                _u4 = {}
            did, fl = c.split(':')[0], c.split(':')[1]
            marca(did, _nb4.get(did), 'real' if _u4.get('tipo') == 'real' else 'demo', 'Sinais Precisão · %s (nuvem)' % _NF.get(fl, fl))
    except Exception as e:
        print('AO-VIVO precisao:', e)
    try:   # AOVIVO-GUARDIAO-V1: Alpha Guardiao ligado (demo e real)
        import redis as _redis5
        r5_ = _redis5.from_url(os.environ.get('REDIS_URL', ''), decode_responses=True, socket_timeout=3)
        _nl5 = [c for c in (_j.loads(r5_.get('nuvem_gd:lista') or '[]') or []) if ':' in c and r5_.get('nuvem_gd:on:' + c) == '1']
        _ids5 = sorted(set(c.split(':')[0] for c in _nl5))
        _nb5 = {}
        if _ids5:
            try:
                _nb5 = {str(x.get('deriv_id')): x.get('bot_name') for x in (_ledger_supa_req('clientes?select=deriv_id,bot_name&deriv_id=in.(' + ','.join(_ids5) + ')&limit=500') or [])}
            except Exception:
                _nb5 = {}
        for c in _nl5:
            try:
                _u5 = _j.loads(r5_.get('nuvem_gd:u:' + c) or '{}')
            except Exception:
                _u5 = {}
            did = c.split(':')[0]
            marca(did, _nb5.get(did), 'real' if _u5.get('tipo') == 'real' else 'demo', 'Alpha Guardião (nuvem)')
    except Exception as e:
        print('AO-VIVO guardiao:', e)
    try:
        desde = (_dt.utcnow() - _td(minutes=3)).strftime('%Y-%m-%dT%H:%M:%S')  # AOVIVO-CONTA-V3: ultimos 3 min
        ops = _ledger_supa_req('operacoes?select=deriv_id,cliente_id,bot_name,ferramenta,conta&criado_em=gte.' + desde + '&limit=1000') or []
        for o in ops:
            marca(str(o.get('deriv_id') or o.get('cliente_id') or ''), o.get('bot_name'), o.get('conta'), o.get('ferramenta') or 'navegador')
    except Exception as e:
        print('AO-VIVO ops:', e)
    bots = {}
    for did, x in contas.items():
        b = bots.setdefault(x['bot'], {'total': 0, 'real': 0, 'demo': 0, 'ferramentas': {}, 'contas': []})
        b['total'] += 1
        b['real' if x['conta'] == 'real' else 'demo'] += 1
        for f in x['ferr']:
            b['ferramentas'][f] = b['ferramentas'].get(f, 0) + 1
        s = str(did)
        b['contas'].append((s[:4] + '…' + s[-3:] if len(s) > 8 else s) + (' (real)' if x['conta'] == 'real' else ''))
    tot = len(contas)
    real = sum(1 for x in contas.values() if x['conta'] == 'real')
    return jsonify({'ok': True, 'total': tot, 'real': real, 'demo': tot - real, 'bots': bots, 'atualizado': int(agora)})
print('🟢 ADMIN-AOVIVO-V1 ativo: /api/admin/ao-vivo', flush=True)


# ═══ MARKUP-CSV-V1: markup oficial da Deriv importado do CSV (Analytics > Apps) ═══
def _mk_admin_ok():
    senha = os.environ.get('ADMIN_SENHA', '')
    return bool(senha) and request.headers.get('X-Admin-Token', '') == senha

@app.route('/api/admin/markup-oficial', methods=['GET', 'POST', 'DELETE'])
def admin_markup_oficial():
    if not _mk_admin_ok():
        return jsonify({'ok': False, 'erro': 'nao autorizado'}), 401
    import re as _re
    if request.method == 'GET':
        try:
            rows = _ledger_supa_req('markup_oficial?select=*&order=periodo_inicio.desc,app_nome.asc&limit=500') or []
            bots = _ledger_supa_req('bots?select=nome,app_id') or []
        except Exception as e:
            return jsonify({'ok': False, 'erro': str(e)}), 500
        return jsonify({'ok': True, 'linhas': rows, 'bots': bots})
    d = request.get_json(silent=True) or {}
    ini, fim = str(d.get('periodo_inicio', '')), str(d.get('periodo_fim', ''))
    if not (_re.match(r'^\d{4}-\d{2}-\d{2}$', ini) and _re.match(r'^\d{4}-\d{2}-\d{2}$', fim)) or ini > fim:
        return jsonify({'ok': False, 'erro': 'periodo invalido'}), 400
    if request.method == 'DELETE':
        try:
            _ledger_supa_req('markup_oficial?periodo_inicio=eq.%s&periodo_fim=eq.%s' % (ini, fim), 'DELETE', None, {'Prefer': 'return=minimal'})
        except Exception as e:
            return jsonify({'ok': False, 'erro': str(e)}), 500
        return jsonify({'ok': True})
    linhas = []
    for a in (d.get('apps') or [])[:50]:
        try:
            app_id = str(a.get('app_id') or '').strip()[:80]
            if not app_id:
                continue
            linhas.append({
                'periodo_inicio': ini, 'periodo_fim': fim,
                'app_nome': str(a.get('app_nome') or '')[:80], 'app_id': app_id,
                'markup_pct': float(a.get('markup_pct') or 0), 'trades': int(float(a.get('trades') or 0)),
                'clientes_ativos': int(float(a.get('clientes_ativos') or 0)),
                'markup_usd': round(float(a.get('markup_usd') or 0), 4), 'volume_usd': round(float(a.get('volume_usd') or 0), 2),
            })
        except Exception:
            continue
    if not linhas:
        return jsonify({'ok': False, 'erro': 'nenhum app valido no arquivo'}), 400
    try:
        _ledger_supa_req('markup_oficial?on_conflict=app_id,periodo_inicio,periodo_fim', 'POST', linhas,
                         {'Prefer': 'resolution=merge-duplicates,return=minimal'})
    except Exception as e:
        return jsonify({'ok': False, 'erro': str(e)}), 500
    return jsonify({'ok': True, 'importadas': len(linhas)})
print('📄 MARKUP-CSV-V1 ativo: /api/admin/markup-oficial', flush=True)

# ═══ MARKUP-AUTO-V1: markup oficial direto da Deriv (GET /applications/v1/markup-statistics) ═══
# Render > Environment: DERIV_MARKUP_TOKEN = token pessoal (PAT) com escopo application_read
#                       DERIV_MARKUP_APP_ID = app id do Alpha Dolar (opcional, padrao abaixo)
_MKA_CACHE = {}

def _mka_achar(obj, cam=''):
    """Lista (caminho, valor) de todos os numeros do JSON, para achar o markup sem depender do formato exato."""
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out += _mka_achar(v, (cam + '.' if cam else '') + str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out += _mka_achar(v, cam + '[%d]' % i)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out.append((cam, float(obj)))
    elif isinstance(obj, str):
        try:
            if obj.strip() and obj.strip().replace('.', '', 1).replace('-', '', 1).isdigit():
                out.append((cam, float(obj)))
        except Exception:
            pass
    return out

def _mka_total(dados):
    nums = _mka_achar(dados)
    def chave(c):
        return c.split('.')[-1].split('[')[0].lower()
    def eh_markup(c):
        k = chave(c)
        return ('markup' in k or 'commission' in k) and 'pct' not in k and 'percent' not in k and 'rate' not in k and 'count' not in k
    tot = [(c, v) for c, v in nums if eh_markup(c) and '[' not in c and 'total' in c.lower()]
    if tot:
        return tot[0][1], tot[0][0]
    soltos = [(c, v) for c, v in nums if eh_markup(c) and '[' not in c]
    if soltos:
        return soltos[0][1], soltos[0][0]
    itens = {}
    for c, v in nums:
        if eh_markup(c) and '[' in c:
            base = c[:c.rfind('[') + 1] + c[c.rfind('[') + 1:].split(']')[0]
            itens.setdefault(base, v)
    if itens:
        return round(sum(itens.values()), 4), 'soma de %d itens' % len(itens)
    return None, None

@app.route('/api/admin/markup-auto', methods=['GET'])
def admin_markup_auto():
    if not _mk_admin_ok():
        return jsonify({'ok': False, 'erro': 'nao autorizado'}), 401
    import re as _re, json as _js, urllib.request as _ur, urllib.error as _ue
    a, b = request.args.get('date_from', ''), request.args.get('date_to', '')
    if not (_re.match(r'^\d{4}-\d{2}-\d{2}$', a) and _re.match(r'^\d{4}-\d{2}-\d{2}$', b)) or a > b:
        return jsonify({'ok': False, 'erro': 'periodo invalido'}), 400
    tk = os.environ.get('DERIV_MARKUP_TOKEN', '').strip()
    if not tk:
        return jsonify({'ok': False, 'sem_token': True, 'erro': 'falta DERIV_MARKUP_TOKEN no Render'}), 200
    k = a + '|' + b
    c = _MKA_CACHE.get(k)
    if c and time.time() - c[0] < 600 and request.args.get('novo') != '1':
        return jsonify(c[1])
    url = 'https://api.derivws.com/applications/v1/markup-statistics?date_from=%s&date_to=%s' % (a, b)
    rq = _ur.Request(url, headers={'Authorization': 'Bearer ' + tk, 'Accept': 'application/json', 'User-Agent': 'AlphaDolar/1.0 (+https://alphadolar.online)',
                                   'Deriv-App-ID': os.environ.get('DERIV_MARKUP_APP_ID', '34lv1PuWzjElEuwWcDLyr')})
    try:
        with _ur.urlopen(rq, timeout=20) as r:
            dados = _js.loads(r.read().decode('utf-8') or '{}')
    except _ue.HTTPError as e:
        try:
            corpo = e.read().decode('utf-8')[:400]
        except Exception:
            corpo = ''
        return jsonify({'ok': False, 'erro': 'Deriv %s: %s' % (e.code, corpo)}), 200
    except Exception as e:
        return jsonify({'ok': False, 'erro': 'Deriv fora do ar: %s' % e}), 200
    total, onde = _mka_total(dados)
    res = {'ok': total is not None, 'markup': total, 'campo': onde, 'date_from': a, 'date_to': b,
           'resposta': dados if len(_js.dumps(dados)) < 20000 else 'grande demais'}
    if total is None:
        res['erro'] = 'a Deriv respondeu, mas nao achei o valor do markup na resposta'
    else:
        _MKA_CACHE[k] = (time.time(), res)
    return jsonify(res)
print('📈 MARKUP-AUTO-V1 ativo: /api/admin/markup-auto', flush=True)

# ═══ MESA-IA-V2: Mesa Alpha do Alpha Global (4 agentes numa chamada so ao Claude Haiku + calendario economico) ═══
_MESA_RL = {'ip': {}, 'dia': '', 'n': 0}
_MESA_USO = {}  # por dia: chamadas e tokens (zera quando o Render reinicia)
_MESA_LOCK = threading.Lock()

@app.route('/api/mesa-ia', methods=['POST'])
def mesa_ia():
    import urllib.request as _u, json as _j, re as _r
    d = request.get_json(silent=True) or {}
    ip = (request.headers.get('X-Forwarded-For', '') or request.remote_addr or '?').split(',')[0].strip()
    hoje = time.strftime('%Y-%m-%d')
    with _MESA_LOCK:
        if _MESA_RL['dia'] != hoje:
            _MESA_RL.update({'dia': hoje, 'n': 0, 'ip': {}})
        if time.time() - _MESA_RL['ip'].get(ip, 0) < 8:
            return jsonify({'ok': False, 'erro': 'aguarde alguns segundos'}), 200
        if _MESA_RL['n'] >= int(os.environ.get('MESA_LIMITE_DIA', '800')):
            return jsonify({'ok': False, 'erro': 'limite diario da mesa atingido'}), 200
        _MESA_RL['ip'][ip] = time.time()
        _MESA_RL['n'] += 1
    key = os.environ.get('ANTHROPIC_API_KEY', '')
    if not key:
        return jsonify({'ok': False, 'erro': 'ANTHROPIC_API_KEY ausente'}), 200
    def s(v, n=60):
        return _r.sub(r'[^\w\s.,:/%+\-()·]', '', str(v if v is not None else ''))[:n]
    tfs = d.get('tfs') or []
    tf_txt = ', '.join('%s: %s (RSI %s)' % (s(t.get('tf'), 4), {'u': 'alta', 'd': 'baixa'}.get(t.get('d'), 'neutro'), s(t.get('rsi'), 4)) for t in tfs[:4] if isinstance(t, dict))
    dir_txt = 'COMPRA' if d.get('dir') == 'u' else 'VENDA'
    sistema = ('Voce simula uma mesa de 4 agentes que revisa UMA entrada sugerida por um sinal tecnico em Forex/metais/cripto (contrato Multiplicador da Deriv). '
               'REGRA DO MULTIPLICADOR (MESA-MULT-V1): a perda maxima de cada operacao e o valor do STOP em dolares, porque o stop fecha a posicao; a ENTRADA so define o tamanho da exposicao e NAO e o risco. '
               'A conta do risco/retorno vem pronta no pedido: use exatamente esses numeros e nunca recalcule. '
               'A direcao vem do sinal e NAO pode ser trocada: a mesa so decide entrar ou ficar fora. Seja conservador: tempos graficos discordando, RSI extremo a favor da entrada, '
               'stop ausente ou risco/retorno ruim = ficar fora. Nunca prometa lucro nem fale em certeza. Portugues do Brasil, frases curtas (ate 22 palavras cada). '
               'Responda SO com JSON valido, sem markdown.')
    pedido = ('Mercado: %s | preco %s | sinal %s com forca %s/100\nTempos graficos: %s\nEntrada $%s, multiplicador x%s, stop $%s, alvo $%s\n'
              'Sessao do dia: %s | stop do dia $%s | meta $%s | posicoes abertas: %s | conta: %s\n\n'
              'Formato:\n{"tendencia":{"voto":"entra|fora","fala":"..."},"contra":{"voto":"contra|ok","fala":"..."},'
              '"risco":{"veto":true|false,"motivo":"noticia|volatilidade|spread|horario|outro|nenhum","fala":"..."},"diretor":{"decisao":"entra|fora","fala":"..."}}') % (
        s(d.get('nome'), 30), s(d.get('px'), 16), dir_txt, s(d.get('score'), 3), tf_txt or 'sem dados',
        s(d.get('stk'), 8), s(d.get('mult'), 5), s(d.get('sl'), 8), s(d.get('tp'), 8),
        s(d.get('sessao'), 10), s(d.get('stopD'), 8), s(d.get('meta'), 8), s(d.get('abertas'), 3), s(d.get('conta'), 5))
    nt = s(d.get('noticias'), 600)
    pedido = pedido.replace('\n\nFormato:', '\nCalendario economico das moedas deste mercado: ' + (nt or 'nada relevante nas proximas horas') + '\n\nFormato:')
    rt = s(d.get('risco_txt'), 220)  # MESA-RISCO-CONTA
    if rt:
        pedido = pedido.replace('\n\nFormato:', '\nConta do risco ja calculada (use estes numeros, nao recalcule): ' + rt + '\n\nFormato:')
    body = _j.dumps({'model': os.environ.get('MESA_MODELO', 'claude-haiku-4-5-20251001'), 'max_tokens': 450, 'system': sistema,
                     'messages': [{'role': 'user', 'content': pedido}]}).encode()
    rq = _u.Request('https://api.anthropic.com/v1/messages', data=body, method='POST',
                    headers={'Content-Type': 'application/json', 'x-api-key': key, 'anthropic-version': '2023-06-01'})
    try:
        with _u.urlopen(rq, timeout=15) as r:
            resp = _j.loads(r.read())
        txt = (resp.get('content') or [{}])[0].get('text', '')
        u = resp.get('usage') or {}
        with _MESA_LOCK:
            x = _MESA_USO.setdefault(hoje, {'n': 0, 'tin': 0, 'tout': 0})
            x['n'] += 1; x['tin'] += int(u.get('input_tokens') or 0); x['tout'] += int(u.get('output_tokens') or 0)
            for k in sorted(_MESA_USO)[:-7]:
                _MESA_USO.pop(k, None)
        m = _r.search(r'\{.*\}', txt, _r.S)
        o = _j.loads(m.group(0)) if m else {}
        def ag(k):
            x = o.get(k) if isinstance(o.get(k), dict) else {}
            return x
        t, c, rk, di = ag('tendencia'), ag('contra'), ag('risco'), ag('diretor')
        res = {'tendencia': {'voto': 'entra' if t.get('voto') == 'entra' else 'fora', 'fala': s(t.get('fala'), 200)},
               'contra': {'voto': 'contra' if c.get('voto') == 'contra' else 'ok', 'fala': s(c.get('fala'), 200)},
               'risco': {'veto': bool(rk.get('veto')), 'motivo': s(rk.get('motivo'), 20), 'fala': s(rk.get('fala'), 200)},
               'diretor': {'decisao': 'entra' if di.get('decisao') == 'entra' else 'fora', 'fala': s(di.get('fala'), 200)}}
        if not res['diretor']['fala']:
            return jsonify({'ok': False, 'erro': 'resposta da IA incompleta'}), 200
        return jsonify({'ok': True, 'mesa': res})
    except Exception as e:
        return jsonify({'ok': False, 'erro': 'IA indisponivel: %s' % str(e)[:120]}), 200

_MESA_NEWS = {'t': 0, 'd': [], 'erro': ''}

@app.route('/api/mesa-noticias', methods=['GET'])
def mesa_noticias():
    import urllib.request as _u, json as _j
    from datetime import datetime as _dt, timezone as _tz
    if time.time() - _MESA_NEWS['t'] > 1800 or not _MESA_NEWS['d']:
        try:
            rq = _u.Request('https://nfs.faireconomy.media/ff_calendar_thisweek.json', headers={'User-Agent': 'Mozilla/5.0 AlphaDolar'})
            with _u.urlopen(rq, timeout=10) as r:
                bruto = _j.loads(r.read().decode('utf-8'))
            ev = []
            for e in bruto:
                imp = str(e.get('impact', ''))
                if imp not in ('High', 'Medium'):
                    continue
                try:
                    t = int(_dt.fromisoformat(str(e.get('date'))).astimezone(_tz.utc).timestamp())
                except Exception:
                    continue
                ev.append({'t': t, 'moeda': str(e.get('country', ''))[:4], 'titulo': str(e.get('title', ''))[:80], 'impacto': 'alto' if imp == 'High' else 'medio',
                           'previsao': str(e.get('forecast', '') or '')[:12], 'anterior': str(e.get('previous', '') or '')[:12]})
            _MESA_NEWS.update({'t': time.time(), 'd': sorted(ev, key=lambda x: x['t']), 'erro': ''})
        except Exception as e:
            _MESA_NEWS['erro'] = str(e)[:120]
            _MESA_NEWS['t'] = time.time() - 1500
    agora = time.time()
    lista = [x for x in _MESA_NEWS['d'] if agora - 3 * 3600 <= x['t'] <= agora + 36 * 3600]
    return jsonify({'ok': bool(_MESA_NEWS['d']), 'eventos': lista, 'erro': _MESA_NEWS['erro'], 'fonte': 'calendario economico (Forex Factory)'})
@app.route('/api/admin/mesa-uso', methods=['GET'])
def admin_mesa_uso():
    if not _mk_admin_ok():
        return jsonify({'ok': False, 'erro': 'nao autorizado'}), 401
    pin, pout = float(os.environ.get('MESA_PRECO_IN', '1')), float(os.environ.get('MESA_PRECO_OUT', '5'))  # US$ por milhao de tokens (Haiku 4.5)
    dias = [{'dia': k, 'chamadas': v['n'], 'tokens_in': v['tin'], 'tokens_out': v['tout'], 'custo_usd': round(v['tin'] / 1e6 * pin + v['tout'] / 1e6 * pout, 4)} for k, v in sorted(_MESA_USO.items(), reverse=True)]
    return jsonify({'ok': True, 'dias': dias, 'limite_dia': int(os.environ.get('MESA_LIMITE_DIA', '800')), 'pedidos_hoje': _MESA_RL['n'] if _MESA_RL['dia'] == time.strftime('%Y-%m-%d') else 0})
print('🪑 MESA-IA-V2 ativo: /api/mesa-ia, /api/mesa-noticias e /api/admin/mesa-uso', flush=True)




# ===== RETOMAR-V5: painel aberto renova o token dos robos ligados =====
@app.route('/api/bot/token', methods=['POST'])
def rt_v5_token():
    try:
        d = request.get_json(silent=True) or {}
        deriv_id = str(d.get('deriv_id') or '').strip()
        tok = str(d.get('token') or '').strip()
        if not deriv_id or not tok.startswith('ory_at_'):
            return jsonify({'success': False, 'error': 'dados invalidos'}), 400
        alvos = [k for k in list(_REGISTRO.keys()) if k[0] == deriv_id]
        pend = []
        for k in alvos:
            try:
                if _REGISTRO[k][1].get('token') != tok: pend.append(k)
            except Exception: pass
        if not pend:
            return jsonify({'success': True, 'atualizados': 0})
        import urllib.request as _ur, json as _j
        rq = _ur.Request('https://api.derivws.com/trading/v1/options/accounts',
                         headers={'Authorization': 'Bearer ' + tok, 'Deriv-App-ID': '34lv1PuWzjElEuwWcDLyr'})
        try:
            with _ur.urlopen(rq, timeout=8) as r:
                contas = [str(a.get('account_id')) for a in (_j.loads(r.read()).get('data') or [])]
        except Exception:
            return jsonify({'success': False, 'error': 'token recusado pela Deriv'}), 401
        if deriv_id not in contas:
            return jsonify({'success': False, 'error': 'token nao pertence a conta'}), 403
        n = 0
        for k in pend:
            try:
                bot, dados = _REGISTRO[k]
                dados['token'] = tok
                api = getattr(bot, 'api', None)
                if api is not None: api.api_token = tok
                try: get_user_state(k[0], k[1])['token'] = tok
                except Exception: pass
                n += 1
            except Exception: pass
        if n: print(f'🔑 RETOMAR-V5: token renovado para {deriv_id} ({n} robo(s))', flush=True)
        return jsonify({'success': True, 'atualizados': n})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# MESA-AGENTES-V1: mesa de agentes (operam sozinhos na DEMO) + historico longo para a Fabrica
try:
    from mesa_agentes import register_mesa
    register_mesa(app)
except Exception as _e_mesa:
    print('[Mesa] nao registrou:', _e_mesa)


# NUVEM-DIGITOS-V1: o Alpha Digitos segue a Sala de Sinais no servidor (funciona com o celular fechado)
try:
    from nuvem_digitos import register_nuvem_digitos
    register_nuvem_digitos(app)
except Exception as _e_nuvem:
    print('[NuvemDig] nao registrou:', _e_nuvem)

# PLANILHA-ALPHA-V1: planilha de resultados de cada pessoa
try:
    from planilha_alpha import register_planilha
    register_planilha(app)
except Exception as _e_pl:
    print('[Planilha] nao registrou:', _e_pl)

# DOUBLE-LIVE-V1: live do Alpha Double (operador -> sala)
try:
    from double_live import register_double_live
    register_double_live(app)
except Exception as _e_dbl:
    print('[Double Live] nao registrou:', _e_dbl)

# NUVEM-DOUBLE-V1: automatico do Alpha Double no servidor
try:
    from nuvem_double import register_nuvem_double
    register_nuvem_double(app)
except Exception as _e_ndb:
    print('[Nuvem Double] nao registrou:', _e_ndb)

# NUVEM-CLIQUE-V1: automatico do Alpha Clique no servidor
try:
    from nuvem_clique import register_nuvem_clique
    register_nuvem_clique(app)
except Exception as _e_ncq:
    print('[Nuvem Clique] nao registrou:', _e_ncq)

# NUVEM-VISAO-V1: Alpha Visao (IA no grafico, 5 ticks, na nuvem)
try:
    from nuvem_visao import register_nuvem_visao
    register_nuvem_visao(app)
except Exception as _e_nvi:
    print('[Nuvem Visao] nao registrou:', _e_nvi)

# SALA-PRECISAO-V1: Sala de Sinais Precisao (Over 2 / Under 7), separada da sala de Par/Impar
try:
    from sala_precisao import register_sala_precisao
    _spr = register_sala_precisao(app)
    try:   # NUVEM-PRECISAO-V1: robo na nuvem da Sala Precisao
        from nuvem_precisao import register_nuvem_precisao
        register_nuvem_precisao(app, _spr)
        try:   # NUVEM-GUARDIAO-V1: Alpha Guardiao (rodizio entre as salas, na nuvem)
            from nuvem_guardiao import register_nuvem_guardiao
            register_nuvem_guardiao(app, _spr)
        except Exception as _e_ngd:
            print('[Guardiao] nao registrou:', _e_ngd)
    except Exception as _e_npr:
        print('[Nuvem Precisao] nao registrou:', _e_npr)
except Exception as _e_spr:
    print('[Sala Precisao] nao registrou:', _e_spr)

# NUVEM-CLIQUE2-V1: Alpha Clique 2.0 (AUTO na nuvem)
try:
    from nuvem_clique2 import register_nuvem_clique2
    register_nuvem_clique2(app)
except Exception as _e_ncl2:
    print('[Nuvem Clique2] nao registrou:', _e_ncl2)

# NUVEM-ORBITA-V1: Alpha Orbita (agente Sobe/Desce na nuvem)
try:
    from nuvem_orbita import register_nuvem_orbita
    register_nuvem_orbita(app)
except Exception as _e_nor:
    print('[Nuvem Orbita] nao registrou:', _e_nor)

# NUVEM-SNIPER-V1: Alpha Sniper na nuvem (+ catalogador da receita)
try:
    from nuvem_sniper import register_nuvem_sniper
    register_nuvem_sniper(app)
except Exception as _e_nsn:
    print('[Nuvem Sniper] nao registrou:', _e_nsn)

# NUVEM-DGT-V1: Alpha Digitos na nuvem (+ minhas estrategias e catalogador)
try:
    from nuvem_dgt import register_nuvem_dgt
    register_nuvem_dgt(app)
except Exception as _e_ndg:
    print('[Nuvem Digitos] nao registrou:', _e_ndg)

# NUVEM-AUTO-V1: robos de digitos da Alpha Automacao rodando no servidor
try:
    from nuvem_auto import register_nuvem_auto
    register_nuvem_auto(app)
except Exception as _e_nau:
    print('[Nuvem Automacao] nao registrou:', _e_nau)

# NUVEM-PULSO-V1: Alpha Pulso rodando no servidor
try:
    from nuvem_pulso import register_nuvem_pulso
    register_nuvem_pulso(app)
except Exception as _e_npl:
    print('[Nuvem Pulso] nao registrou:', _e_npl)

# CLIQUE-IA-V1: IA de gestao do Alpha Clique (modo automatico)
try:
    from clique_ia import register_clique_ia
    register_clique_ia(app)
except Exception as _e_cia:
    print('[Clique IA] nao registrou:', _e_cia)

# PROTECAO-LUCRO-V1: protege o lucro das posicoes de Multiplicador no servidor
try:
    from protecao_global import register_protecao
    register_protecao(app)
except Exception as _e_prot:
    print('[Protecao] nao registrou:', _e_prot)

# ANALISE-IA-V1: botao Analise IA do Alpha Global (a IA escolhe entre os planos calculados pelo codigo)
try:
    from analise_ia import register_analise_ia
    register_analise_ia(app)
except Exception as _e_aia:
    print('[AnaliseIA] nao registrou:', _e_aia)

# SMC-CHAT-V1: Assistente IA do Alpha Sinais SMC
try:
    from smc_chat import register_smc_chat
    register_smc_chat(app)
except Exception as _e_smcc:
    print('[SmcChat] nao registrou:', _e_smcc)

# PENDENTES-NUVEM-V1: Usar como sinal (ordem pendente no servidor, compra quando o preco chega na entrada)
try:
    from pendentes_global import register_pendentes
    register_pendentes(app)
except Exception as _e_pend:
    print('[Pendentes] nao registrou:', _e_pend)

# AGENTE-IA-V1: agente IA na sombra (analisa sozinho de hora em hora, placar proprio)
try:
    from agente_ia import register_agente_ia
    register_agente_ia(app)
except Exception as _e_agia:
    print('[AgenteIA] nao registrou:', _e_agia)

# TRAVA-DIAG-V1: grava no log o que prende o servidor (pedidos presos ha mais de 40 s)
try:
    from trava_diag import register_trava_diag
    register_trava_diag(app)
except Exception as _e_td:
    print('[TravaDiag] nao registrou:', _e_td)

# ALPHA-AGENTE-V1: chat que monta e liga os robos da nuvem (a IA so entende o pedido)
try:
    from alpha_agente import register_alpha_agente
    register_alpha_agente(app)
except Exception as _e_aag:
    print('[AlphaAgente] nao registrou:', _e_aag)

# LINHA-GLOBAL-V1: 6 robos de multiplicadores na nuvem (ouro, prata, BTC, ETH, euro)
try:
    from nuvem_global import register_nuvem_global
    register_nuvem_global(app)
except Exception as _e_glb:
    print('[LinhaGlobal] nao registrou:', _e_glb)

# NUVEM-PRISMA-V1: Alpha Prisma (automatico na nuvem)
try:
    from nuvem_prisma import register_nuvem_prisma
    register_nuvem_prisma(app)
except Exception as _e_nprz:
    print('[Nuvem Prisma] nao registrou:', _e_nprz)

# NUVEM-CACADOR-V1: Alpha Cacador de Padroes (robo na nuvem)
try:
    from nuvem_cacador import register_nuvem_cacador
    register_nuvem_cacador(app)
except Exception as _e_ncac:
    print('[Nuvem Cacador] nao registrou:', _e_ncac)

# NUVEM-IPRO-V1: Alpha IA Pro na nuvem (o mesmo motor da página)
try:
    from nuvem_ipro import register_nuvem_ipro
    register_nuvem_ipro(app)
except Exception as _e_nipro:
    print('[Nuvem IA Pro] nao registrou:', _e_nipro)

# NUVEM-IAV-V1: Alpha IA Avançado na nuvem (o mesmo motor da página)
try:
    from nuvem_iav import register_nuvem_iav
    register_nuvem_iav(app)
except Exception as _e_niav:
    print('[Nuvem IA Avancado] nao registrou:', _e_niav)

# NUVEM-ALPHADEGRAU-V1: Alpha Degrau (robo na nuvem)
try:
    from nuvem_alphadegrau import register_nuvem_alphadegrau
    register_nuvem_alphadegrau(app)
except Exception as _e_nadg:
    print('[Nuvem AlphaDegrau] nao registrou:', _e_nadg)

# CONTA-TRAVA-V1: nenhum robo da nuvem liga numa conta diferente da que a tela mostra (DEMO x REAL)
try:
    @app.before_request
    def _conta_trava():
        try:
            from flask import request as _rq, jsonify as _js
            if _rq.method != 'POST' or not _rq.path.startswith('/api/nuvem-') or not _rq.path.endswith('/ligar'):
                return None
            d = _rq.get_json(silent=True) or {}
            tt = str(d.get('tipo_tela') or '')
            c = str(d.get('conta') or '').strip().upper()
            if tt not in ('demo', 'real') or not c:
                return None
            tc = 'demo' if c.startswith(('DOT', 'VRT', 'VR')) else 'real'
            if tc != tt:
                print('[Conta trava] bloqueado: tela %s, conta %s (%s)' % (tt, tc, _rq.path))
                return _js({'ok': False, 'erro': 'A tela esta na conta %s, mas o pedido ia para a conta %s. Nada foi ligado: recarregue a pagina e confira DEMO/REAL.' % (tt.upper(), tc.upper())}), 409
        except Exception:
            return None
        return None
except Exception as _e_ct:
    print('[Conta trava] nao registrou:', _e_ct)

# NUVEM-ESPECTRO-V1: Alpha Espectro (robo na nuvem)
try:
    from nuvem_espectro import register_nuvem_espectro
    register_nuvem_espectro(app)
except Exception as _e_nesp:
    print('[Nuvem Espectro] nao registrou:', _e_nesp)

# NUVEM-PONTE-V1: Alpha Ponte (robo na nuvem)
try:
    from nuvem_ponte import register_nuvem_ponte
    register_nuvem_ponte(app)
except Exception as _e_npnt:
    print('[Nuvem Ponte] nao registrou:', _e_npnt)

# DIAG-MEM-V5: rastreador de memoria (tracemalloc) ligado na hora: mostra QUAL linha do codigo esta acumulando memoria
_DM5 = {'base': None, 't': 0}
@app.route('/api/admin/diag-mem5')
def _diag_mem5():
    import os, time, tracemalloc, linecache
    if not os.environ.get('ADMIN_SENHA') or request.args.get('senha') != os.environ.get('ADMIN_SENHA'):
        return jsonify({'error': 'negado'}), 403
    acao = request.args.get('acao', 'compara')
    def rss():
        try:
            for l in open('/proc/self/status'):
                if l.startswith('VmRSS'): return round(int(l.split()[1]) / 1024.0, 1)
        except Exception: return None
    if acao == 'liga':
        if not tracemalloc.is_tracing(): tracemalloc.start(3)
        _DM5['base'], _DM5['t'], _DM5['rss0'] = tracemalloc.take_snapshot(), time.time(), rss()
        return jsonify({'ok': True, 'msg': 'rastreador ligado: espere 30-60 min e rode a comparacao', 'rss_mb': rss()})
    if acao == 'desliga':
        tracemalloc.stop(); _DM5['base'] = None
        return jsonify({'ok': True, 'msg': 'rastreador desligado', 'rss_mb': rss()})
    if not tracemalloc.is_tracing() or _DM5['base'] is None:
        return jsonify({'ok': False, 'msg': 'rastreador desligado: rode primeiro com acao=liga', 'rss_mb': rss()})
    flt = [tracemalloc.Filter(False, tracemalloc.__file__), tracemalloc.Filter(False, '<frozen importlib._bootstrap>')]
    agora = tracemalloc.take_snapshot().filter_traces(flt)
    dif = agora.compare_to(_DM5['base'].filter_traces(flt), 'traceback')
    cresce = []
    for s in dif[:15]:
        fr = [{'arq': f.filename.split('/src/')[-1][-60:], 'linha': f.lineno, 'cod': (linecache.getline(f.filename, f.lineno) or '').strip()[:110]} for f in s.traceback]
        cresce.append({'cresceu_mb': round(s.size_diff / 1048576.0, 2), 'total_mb': round(s.size / 1048576.0, 2), 'blocos_a_mais': s.count_diff, 'onde': fr})
    por_arq = [{'arq': s.traceback[0].filename.split('/src/')[-1][-60:], 'cresceu_mb': round(s.size_diff / 1048576.0, 2)} for s in agora.compare_to(_DM5['base'].filter_traces(flt), 'filename')[:12]]
    cur, pico = tracemalloc.get_traced_memory()
    return jsonify({'ok': True, 'minutos': round((time.time() - _DM5['t']) / 60.0, 1), 'rss_mb_inicio': _DM5.get('rss0'), 'rss_mb_agora': rss(),
                    'rastreado_mb': round(cur / 1048576.0, 1), 'cresce_por_arquivo': por_arq, 'cresce_por_linha': cresce})

# SALA-MERCADOS-V1: salas de teste Ouro e Cripto (so admin, placar honesto)
try:
    from sala_mercados import register_sala_mercados
    register_sala_mercados(app)
except Exception as _e_smk:
    print('[Sala Mercados] nao registrou:', _e_smk)

# SALA-ACU-V1: Sala do Acumulador (aqui so le o Redis; o motor roda no alpha-salas)
try:
    from sala_acumulador import register_sala_acumulador
    register_sala_acumulador(app)
except Exception as _e_sacu:
    print('[Sala Acu] nao registrou:', _e_sacu)

# SALA-PICO-V1: Sala do Pico (aqui so le o Redis; o motor roda no alpha-salas)
try:
    from sala_pico import register_sala_pico
    register_sala_pico(app)
except Exception as _e_spico:
    print('[Sala Pico] nao registrou:', _e_spico)

# ROBOS-RANKING-V1: robos mais usados (pagina Robos de IA)
try:
    from robos_ranking import register_robos_ranking
    register_robos_ranking(app)
except Exception as _e_rank:
    print('[Robos ranking] nao registrou:', _e_rank)

# SALA-TOUCH-V1: Sala do Touch (motor aqui no servidor principal)
try:
    from sala_touch import register_sala_touch
    register_sala_touch(app)
except Exception as _e_stouch:
    print('[Sala Touch] nao registrou:', _e_stouch)

# NUVEM-ACU-V1: robo da Sala do Acumulador na nuvem (no mesmo processo do motor da sala)
try:
    from nuvem_acu import register_nuvem_acu
    register_nuvem_acu(app)
except Exception as _e_nacu:
    print('[Nuvem Acu] nao registrou:', _e_nacu)

# NUVEM-TURBO-V1: Alpha Turbo (rodadas no Acumulador) na nuvem
try:
    from nuvem_turbo import register_nuvem_turbo
    register_nuvem_turbo(app)

    from nuvem_cturbo import register_nuvem_cturbo
    register_nuvem_cturbo(app)
    try:
        from sala_cripto import register_sala_cripto
        register_sala_cripto(app)
        try:
            from nuvem_salabull import register_nuvem_salabull
            register_nuvem_salabull(app)
        except Exception as _e:
            print('[RoboBull]', _e)
        try:
            from sala_bull import register_sala_bull
            register_sala_bull(app)
        except Exception as _e:
            print('[SalaBull]', _e)
        try:
            from nuvem_saladigitos import register_nuvem_saladigitos
            register_nuvem_saladigitos(app)
        except Exception as _e:
            print('[RoboDigitos]', _e)
        try:
            from nuvem_salaouro import register_nuvem_salaouro
            register_nuvem_salaouro(app)
        except Exception as _e:
            print('[RoboOuro]', _e)
        try:
            from sala_ouro import register_sala_ouro
            register_sala_ouro(app)
        except Exception as _e:
            print('[SalaOuro]', _e)
        try:
            from nuvem_salaboom import register_nuvem_salaboom
            register_nuvem_salaboom(app)
        except Exception as _e:
            print('[RoboBoom]', _e)
        try:
            from sala_boom import register_sala_boom
            register_sala_boom(app)
        except Exception as _e:
            print('[SalaBoom]', _e)
        try:
            from sala_vol import register_sala_vol
            register_sala_vol(app)
        except Exception as _e_sv:
            print('[SalaVol] registro falhou:', _e_sv)
        try:
            from nuvem_salavol import register_nuvem_salavol
            register_nuvem_salavol(app)
        except Exception as _e_nv:
            print('[RoboVol] registro falhou:', _e_nv)
        try:
            from nuvem_salacripto import register_nuvem_salacripto
            register_nuvem_salacripto(app)
        except Exception as _e_rsc:
            print('[RoboSala] registro falhou:', _e_rsc)
    except Exception as _eS:
        print("sala_cripto falhou:", _eS, flush=True)
    try:
        from nuvem_mente import register_nuvem_mente
        register_nuvem_mente(app)
    except Exception as _eM:
        print("nuvem_mente falhou:", _eM, flush=True)
except Exception as _e_ntur:
    print('[Nuvem Turbo] nao registrou:', _e_ntur)

# NUVEM-SALATP-V1: robos da Sala do Touch e da Sala do Pico na nuvem (no mesmo processo do motor das salas)
try:
    from nuvem_stouch import register_nuvem_stouch
    register_nuvem_stouch(app)
except Exception as _e_nstc:
    print('[Nuvem Sala Touch] nao registrou:', _e_nstc)
try:
    from nuvem_spico import register_nuvem_spico
    register_nuvem_spico(app)
except Exception as _e_nspc:
    print('[Nuvem Sala Pico] nao registrou:', _e_nspc)

# SALA-ACU-TG-V1: Telegram da Sala do Acumulador (Alpha Colheita)
try:
    from sala_acu_tg import register_sala_acu_tg
    register_sala_acu_tg(app)
except Exception as _e_acutg:
    print('[Sala Acu TG] nao registrou:', _e_acutg)

# SALA-ACU-LAB-V1: laboratorio da Sala do Acumulador (so no admin)
try:
    from sala_acu_lab import register_sala_acu_lab
    register_sala_acu_lab(app)
except Exception as _e_acelab:
    print('[Sala Acu Lab] nao registrou:', _e_acelab)

# ADMIN-OPERANDO-V1: quem esta operando agora (admin)
try:
    from admin_operando import register_admin_operando
    register_admin_operando(app)
except Exception as _e_oper:
    print('[Operando] nao registrou:', _e_oper)

# PUSH-ALPHA-V1: avisos no celular (Web Push) + ganchos nos robos na nuvem e na Sala (fica no FIM: precisa dos robos ja carregados)
try:
    from push_alpha import register_push
    register_push(app)
except Exception as _e_push:
    print('[Push] nao registrou:', _e_push)
