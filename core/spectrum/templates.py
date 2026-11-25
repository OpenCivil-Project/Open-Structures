"""
Code-family templates for the "General" spectrum type.

A template is just a locked set of named parameters, derived values and
segments written in the same expression language the Arbitrary type uses.
The user only supplies the parameter values (computed from their own code).

Parameter kinds:
  accel   -> acceleration. Stored in m/s^2 (SI). `default` is given in g.
  time    -> seconds
  dimless -> no unit
"""

TEMPLATES = {
    "TBDY-style (SDS, SD1, TL)": {
        "description": "Horizontal elastic design spectrum in the TBDY-2018 "
                       "shape. You enter SDS, SD1 and TL directly.",
        "params": [
            {"key": "SDS", "label": "Short-period design accel., SDS", "kind": "accel", "default": 0.55},
            {"key": "SD1", "label": "1 s design accel., SD1", "kind": "accel", "default": 0.22},
            {"key": "TL", "label": "Long-period transition, TL (s)", "kind": "time", "default": 6.0},
        ],
        "derived": [
            {"key": "TB", "expr": "SD1/SDS", "label": "TB = SD1/SDS", "kind": "time"},
            {"key": "TA", "expr": "0.2*TB", "label": "TA = 0.2 TB", "kind": "time"},
        ],
        "segments": [
            {"t_min": "0",  "t_max": "TA", "expr": "(0.4 + 0.6*T/TA)*SDS"},
            {"t_min": "TA", "t_max": "TB", "expr": "SDS"},
            {"t_min": "TB", "t_max": "TL", "expr": "SD1/T"},
            {"t_min": "TL", "t_max": "inf", "expr": "SD1*TL/T**2"},
        ],
    },
    "EC8-style (ag, S, TB, TC, TD, eta)": {
        "description": "Eurocode 8 type horizontal elastic response spectrum "
                       "shape. You enter ag, S, TB, TC, TD and eta.",
        "params": [
            {"key": "ag",  "label": "Design ground accel., ag", "kind": "accel", "default": 0.25},
            {"key": "S",   "label": "Soil factor, S", "kind": "dimless", "default": 1.2},
            {"key": "TB",  "label": "TB (s)", "kind": "time", "default": 0.15},
            {"key": "TC",  "label": "TC (s)", "kind": "time", "default": 0.5},
            {"key": "TD",  "label": "TD (s)", "kind": "time", "default": 2.0},
            {"key": "eta", "label": "Damping correction, eta", "kind": "dimless", "default": 1.0},
        ],
        "derived": [],
        "segments": [
            {"t_min": "0",  "t_max": "TB", "expr": "ag*S*(1 + T/TB*(eta*2.5 - 1))"},
            {"t_min": "TB", "t_max": "TC", "expr": "ag*S*eta*2.5"},
            {"t_min": "TC", "t_max": "TD", "expr": "ag*S*eta*2.5*TC/T"},
            {"t_min": "TD", "t_max": "inf", "expr": "ag*S*eta*2.5*TC*TD/T**2"},
        ],
    },
}


def template_names():
    return list(TEMPLATES.keys())
