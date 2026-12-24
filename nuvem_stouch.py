# -*- coding: utf-8 -*-
"""NUVEM-STOUCH-V1 — robô da Sala do Touch na nuvem (Toca / Não toca com a barreira da sala). Ver salatp_nuvem.py."""
try:
    from salatp_nuvem import BaseSalaTP, registra
except Exception:   # noqa
    from backend.salatp_nuvem import BaseSalaTP, registra   # noqa
try:
    import sala_touch as _SALA
except Exception:   # noqa
    from backend import sala_touch as _SALA   # noqa


class NuvemSTouch(BaseSalaTP):
    P = 'nuvem_stc:'
    SALA = _SALA
    NOME = 'Sala do Touch'
    FERR = 'sala-touch'
    SLUG = 'stouch'

    def parametros(self, s):
        dec = int(s.get('dec') if s.get('dec') is not None else 2)
        D = float(s.get('D') or 0)
        if D <= 0:
            return None
        bar = ('+' if s.get('ld') == 'up' else '-') + ('%.' + str(dec) + 'f') % max(D, 10 ** -dec)
        return {'contract_type': 'ONETOUCH' if s.get('tp') == 'touch' else 'NOTOUCH', 'duration': int(self.SALA.N), 'duration_unit': 't', 'barrier': bar}

    def tipo_txt(self, s):
        return self.SALA.nome_op(s.get('tp'), s.get('ld'), float(s.get('k') or 1))


def register_nuvem_stouch(app):
    return registra(app, NuvemSTouch())
