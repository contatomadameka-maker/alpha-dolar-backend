# -*- coding: utf-8 -*-
"""NUVEM-SPICO-V1 — robô da Sala do Pico na nuvem (Maior / Menor tick no tick da sala). Ver salatp_nuvem.py."""
try:
    from salatp_nuvem import BaseSalaTP, registra
except Exception:   # noqa
    from backend.salatp_nuvem import BaseSalaTP, registra   # noqa
try:
    import sala_pico as _SALA
except Exception:   # noqa
    from backend import sala_pico as _SALA   # noqa


class NuvemSPico(BaseSalaTP):
    P = 'nuvem_spc:'
    SALA = _SALA
    NOME = 'Sala do Pico'
    FERR = 'sala-pico'
    SLUG = 'spico'

    def parametros(self, s):
        t = int(s.get('t_') or 0)
        if not 1 <= t <= 5:
            return None
        return {'contract_type': 'TICKHIGH' if s.get('lado') == 'max' else 'TICKLOW', 'duration': 5, 'duration_unit': 't', 'selected_tick': t}

    def tipo_txt(self, s):
        return ('Maior' if s.get('lado') == 'max' else 'Menor') + ' tick T%s' % s.get('t_')


def register_nuvem_spico(app):
    return registra(app, NuvemSPico())
