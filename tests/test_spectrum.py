import os, sys, math, itertools
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
import pytest

from core.spectrum import build_spectrum, ExprError, G
from core.spectrum.expr import Expr
from core.solver.RSA.tsc2018_generator import TSC2018SpectrumGenerator

GEN = TSC2018SpectrumGenerator()
TSC_CASES = [
    dict(Ss=0.55, S1=0.22, TL=6.0, R=8.0, D=3.0, I=1.0, SiteClass="ZC"),
    dict(Ss=1.1, S1=0.45, TL=6.0, R=4.0, D=2.5, I=1.2, SiteClass="ZD"),
    dict(Ss=0.3, S1=0.1, TL=3.0, R=6.0, D=2.5, I=1.5, SiteClass="ZE"),
]
PERIODS = [0.0, 0.01, 0.1, 0.2, 0.37, 0.5, 0.8, 1.0, 2.3, 4.0, 6.5, 9.0, 12.0]


def old_engine_value(p, direction, interp, T):
    """Verbatim copy of the old rsa_engine lookup."""
    spec_T, spec_Sa, params = GEN.generate_spectrum_curve(
        ss=p['Ss'], s1=p['S1'], site_class=p['SiteClass'], R=p['R'], D=p['D'],
        I=p['I'], tl=p['TL'], direction=direction, t_max=10.0)
    if interp == "Exact":
        if direction == "Horizontal":
            if T == 0:
                return (0.4 * params["SDS"]) / p['D']
            sae = GEN.calculate_horizontal_sa(T, params["SDS"], params["SD1"], params["TA"], params["TB"], p['TL'])
            ra = GEN.calculate_reduction_factor(T, p['R'], p['D'], p['I'], params["TB"])
            return sae / ra
        if T == 0:
            return 0.32 * params["SDS"]
        return GEN.calculate_vertical_sa(T, params["SDS"], params["TA"], params["TB"], p['TL'])
    return np.interp(T, spec_T, spec_Sa)


@pytest.mark.parametrize("case,direction,interp",
                         list(itertools.product(range(3), ["Horizontal", "Vertical"], ["Linear", "Exact"])))
def test_tsc_bit_exact(case, direction, interp):
    p = dict(TSC_CASES[case], type="TSC-2018", Direction=direction, Interpolation=interp, Damping=0.05)
    sp = build_spectrum(p)
    for T in PERIODS:
        assert sp.design_sa(T) == old_engine_value(p, direction, interp, T)  # bit-exact


def test_missing_type_is_tsc():
    p = dict(TSC_CASES[0], Direction="Horizontal")
    assert type(build_spectrum(p)).__name__ == "TSCSpectrum"


def test_tsc_damping_old_formula():
    sp = build_spectrum(dict(TSC_CASES[0], type="TSC-2018"))
    assert sp.damping_eta(0.05) == 1.0
    old = (2.31 - 0.41 * np.log(2.0)) / (2.31 - 0.41 * np.log(5.0))
    assert sp.damping_eta(0.02) == old


@pytest.mark.parametrize("case", range(3))
def test_general_tbdy_matches_tsc_elastic(case):
    c = TSC_CASES[case]
    fs, f1 = GEN.get_coeffs(c["Ss"], c["S1"], c["SiteClass"])
    sds, sd1 = c["Ss"] * fs, c["S1"] * f1
    ta, tb, tl = GEN.calculate_corner_periods(sds, sd1, c["TL"])
    sp = build_spectrum({"type": "General", "Template": "TBDY-style (SDS, SD1, TL)",
                         "Params": {"SDS": sds * G, "SD1": sd1 * G, "TL": c["TL"]}})
    for T in np.concatenate([np.linspace(0.01, 10, 400), [ta, tb, tl]]):
        assert sp.elastic_sa(T) == pytest.approx(GEN.calculate_horizontal_sa(T, sds, sd1, ta, tb, tl), rel=1e-9)
        assert sp.design_sa(T) == sp.elastic_sa(T)  # no reduction
    assert not sp.validate() or all(l == "warning" for l, _ in sp.validate())


def test_general_with_reduction_matches_tsc_design():
    c = TSC_CASES[0]
    fs, f1 = GEN.get_coeffs(c["Ss"], c["S1"], c["SiteClass"])
    sds, sd1 = c["Ss"] * fs, c["S1"] * f1
    tb = sd1 / sds
    sp = build_spectrum({
        "type": "General", "Template": "TBDY-style (SDS, SD1, TL)",
        "Params": {"SDS": sds * G, "SD1": sd1 * G, "TL": c["TL"]},
        "Reduction": {"Mode": "Segments", "Params": {"R": c["R"], "D": c["D"], "I": c["I"]},
                      "Segments": [{"t_min": 0, "t_max": "TB", "expr": "D + (R/I - D)*T/TB"},
                                   {"t_min": "TB", "t_max": "inf", "expr": "R/I"}]}})
    for T in np.linspace(0.02, 9, 200):
        ref = GEN.calculate_horizontal_sa(T, sds, sd1, 0.2 * tb, tb, c["TL"]) / \
              GEN.calculate_reduction_factor(T, c["R"], c["D"], c["I"], tb)
        assert sp.design_sa(T) == pytest.approx(ref, rel=1e-9)


def test_ec8_plateau_and_tail():
    sp = build_spectrum({"type": "General", "Template": "EC8-style (ag, S, TB, TC, TD, eta)",
                         "Params": {"ag": 0.25 * G, "S": 1.2, "TB": 0.15, "TC": 0.5, "TD": 2.0, "eta": 1.0}})
    assert sp.elastic_sa(0.3) == pytest.approx(0.25 * 1.2 * 2.5)
    assert sp.elastic_sa(1.0) == pytest.approx(0.25 * 1.2 * 2.5 * 0.5)
    assert sp.elastic_sa(4.0) == pytest.approx(0.25 * 1.2 * 2.5 * 0.5 * 2.0 / 16)
    assert sp.elastic_sa(0.0) == pytest.approx(0.25 * 1.2)


def test_arbitrary_segments_hold_and_range():
    sp = build_spectrum({"type": "Arbitrary", "Params": {"A": 2.0},
                         "Segments": [{"t_min": 0, "t_max": 1, "expr": "A*T"},
                                      {"t_min": 1, "t_max": 3, "expr": "A/T"}]})
    assert sp.elastic_sa(0.5) == pytest.approx(1.0 / G)
    assert sp.elastic_sa(2.0) == pytest.approx(1.0 / G)
    assert not sp.out_of_range(2.0)
    assert sp.out_of_range(5.0)
    assert sp.elastic_sa(5.0) == pytest.approx((2.0 / 3.0) / G)  # held end value


def test_table_linear_and_loglog():
    pts = [[0, 1.0], [0.5, 2.5], [1.0, 2.5], [2.0, 1.25]]
    lin = build_spectrum({"type": "Arbitrary", "Mode": "Table", "Table": pts})
    assert lin.elastic_sa(0.25) == pytest.approx(1.75 / G)
    assert lin.elastic_sa(9.0) == pytest.approx(1.25 / G)
    assert lin.out_of_range(9.0) and not lin.out_of_range(1.5)
    ll = build_spectrum({"type": "Arbitrary", "Mode": "Table", "Table": pts, "Interp": "loglog"})
    assert ll.elastic_sa(1.5) == pytest.approx(2.5 * (1.25 / 2.5) ** (math.log(1.5) / math.log(2)) / G)


def test_damping_correction():
    base = {"type": "Arbitrary", "Mode": "Table", "Table": [[0, 1], [1, 1]]}
    assert build_spectrum(base).damping_eta(0.02) == 1.0
    nh = build_spectrum(dict(base, Correction="Newmark-Hall", Xi0=0.05))
    assert nh.damping_eta(0.05) == pytest.approx(1.0)
    assert nh.damping_eta(0.02) == pytest.approx((2.31 - 0.41 * math.log(2)) / (2.31 - 0.41 * math.log(5)))
    ec = build_spectrum(dict(base, Correction="EC8", Xi0=0.05))
    assert ec.damping_eta(0.02) == pytest.approx(math.sqrt(10 / 7) / 1.0)
    assert ec.damping_eta(0.30) == pytest.approx(0.55)  # floor
    assert ec.default_damping() == 0.05


def test_validation_messages():
    sp = build_spectrum({"type": "Arbitrary", "Params": {},
                         "Segments": [{"t_min": 0, "t_max": 1, "expr": "T"},
                                      {"t_min": 0.5, "t_max": 2, "expr": "1/(T-1.5)"}]})
    msgs = " ".join(m for _, m in sp.validate())
    assert "overlap" in msgs


@pytest.mark.parametrize("bad", [
    "__import__('os').system('x')", "().__class__", "open('f')", "lambda: 1",
    "[x for x in range(3)]", "'abc'", "T.real", "a[0]", "exec('1')", "unknown+1",
    "T if T else 'x'", "1 if 1 else __x__", "sqrt(T)(1)", "True", "T@T", "T//1", "~T",
])
def test_evaluator_rejects(bad):
    with pytest.raises(ExprError):
        Expr(bad, ["T"])


def test_evaluator_ok():
    f = Expr("2*sqrt(T)^2 + max(1, 2) + (T>1 if T<5 else 0)", ["T"])
    assert f({"T": 4.0}) == pytest.approx(8 + 2 + 1)
    with pytest.raises(ExprError):
        Expr("1/T", ["T"])({"T": 0.0})
    with pytest.raises(ExprError):
        Expr("log(T)", ["T"])({"T": -1.0})
    with pytest.raises(ExprError):
        Expr("9**9**9", ["T"])({"T": 1.0})


def test_bad_params_and_types():
    with pytest.raises(ExprError):
        build_spectrum({"type": "Nope"})
    with pytest.raises(ExprError):
        build_spectrum({"type": "Arbitrary", "Params": {"T": 1}, "Segments": [{"t_min": 0, "t_max": "inf", "expr": "1"}]})
    with pytest.raises(ExprError):
        build_spectrum({"type": "General", "Template": "TBDY-style (SDS, SD1, TL)", "Params": {"SDS": 1}})


def test_curve_json_safe_roundtrip():
    import json
    d = {"type": "General", "Template": "EC8-style (ag, S, TB, TC, TD, eta)",
         "Params": {"ag": 2.0, "S": 1.2, "TB": 0.15, "TC": 0.5, "TD": 2.0, "eta": 1.0}}
    sp = build_spectrum(json.loads(json.dumps(d)))
    T, S, info = sp.curve(10.0)
    assert len(T) == len(S) == len(info["elastic"]) > 400 and np.all(np.isfinite(S))


def test_user_param_can_shadow_e_and_pi():
    sp = build_spectrum({"type": "Arbitrary", "Params": {"e": 2.0, "pi": 3.0},
                         "OrdinateScale": G,
                         "Segments": [{"t_min": 0, "t_max": "inf", "expr": "e*pi + e^T^2"}]})
    assert sp.elastic_sa(0.0) == pytest.approx(6.0 + 1.0)
    assert sp.elastic_sa(1.0) == pytest.approx(6.0 + 2.0)
    # without a user parameter, e is still Euler's number
    f = Expr("e", ["T"]); assert f({"T": 0}) == pytest.approx(math.e)
    with pytest.raises(ExprError):
        build_spectrum({"type": "Arbitrary", "Params": {"inf": 1},
                        "Segments": [{"t_min": 0, "t_max": "inf", "expr": "1"}]})
