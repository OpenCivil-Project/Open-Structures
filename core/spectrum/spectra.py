"""
Spectrum objects used by the RSA engine.

Common interface (all types):
    design_sa(T)          reduced design spectrum ordinate, in g
    elastic_sa(T)         elastic ordinate, in g
    curve(t_max)          (periods, design_sa_g, info) for plots / CSV
    damping_eta(zeta)     correction factor for load-case damping
    default_damping()     damping used when the load case gives none
    out_of_range(T)       True if T lies outside the defined range
    summary()             short text for the run log
    correction_name       label for the run log

Types:
    "TSC-2018"   wraps the untouched TSC2018SpectrumGenerator (missing type = this)
    "General"    code-family template, locked formulas, user parameters
    "Arbitrary"  user segments (range in T + expression) or a (T, Sa) table

New types store everything in SI (ordinates in m/s^2); the engine gets g.
"""
import math
import numpy as np

from core.spectrum.expr import Expr, ExprError, check_param_name, RESERVED
from core.spectrum.templates import TEMPLATES

G = 9.80665
TSC_TYPE = "TSC-2018"
GENERAL_TYPE = "General"
ARBITRARY_TYPE = "Arbitrary"
SPECTRUM_TYPES = [TSC_TYPE, GENERAL_TYPE, ARBITRARY_TYPE]

CORRECTION_METHODS = ["None", "Newmark-Hall", "EC8"]


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _num(v, what):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ExprError(f"{what}: '{v}' is not a number.") from None
    if not math.isfinite(x):
        raise ExprError(f"{what}: value must be finite.")
    return x


def resolve_env(params, derived=()):
    """params {name: number}; derived [{key, expr}] evaluated in order."""
    env = {}
    for k, v in (params or {}).items():
        check_param_name(k)
        env[k] = _num(v, f"Parameter {k}")
    for d in derived or ():
        check_param_name(d["key"])
        env[d["key"]] = Expr(d["expr"], list(env)) (env)
    return env


def _bound(src, env, default):
    if src is None or (isinstance(src, str) and src.strip().lower() in ("inf", "")):
        return default
    return Expr(src, list(env))(env)


# --------------------------------------------------------------------------
# damping correction (single place)
# --------------------------------------------------------------------------
def _nh_f(zeta_pct):
    z = max(zeta_pct, 0.1)
    return 2.31 - 0.41 * math.log(z)


def _ec8_f(zeta_pct):
    return max(math.sqrt(10.0 / (5.0 + zeta_pct)), 0.55)


def correction_factor(method, zeta, xi0):
    """Ratio f(zeta)/f(xi0); zeta, xi0 as ratios (0.05 = 5 %)."""
    if method == "Newmark-Hall":
        f = _nh_f
    elif method == "EC8":
        f = _ec8_f
    else:
        return 1.0
    return f(zeta * 100.0) / f(xi0 * 100.0)


# --------------------------------------------------------------------------
# elastic sources
# --------------------------------------------------------------------------
class SegmentSet:
    """Piecewise expressions in T. Evaluates in m/s^2 (or dimensionless)."""

    def __init__(self, segments, env):
        if not segments:
            raise ExprError("At least one segment is required.")
        self.env = dict(env)
        names = list(env) + ["T"]
        self.segs = []
        for i, s in enumerate(segments, 1):
            lo = _bound(s.get("t_min"), env, 0.0) if s.get("t_min") not in (None, "") else 0.0
            hi = _bound(s.get("t_max"), env, math.inf)
            try:
                f = Expr(s.get("expr"), names)
            except ExprError as exc:
                raise ExprError(f"Segment {i}: {exc}") from None
            self.segs.append((lo, hi, f, i))
        self.segs.sort(key=lambda x: x[0])

    def _pick(self, T):
        chosen = self.segs[0]
        for s in self.segs:
            if s[0] <= T:
                chosen = s
        return chosen

    def value(self, T):
        """Returns (value, in_range). Holds end values outside / in gaps."""
        lo, hi, f, _ = self._pick(T)
        inr = (T >= self.segs[0][0]) and (T <= hi)
        te = min(max(T, lo), hi)
        env = dict(self.env)
        env["T"] = te
        return f(env), inr

    def breakpoints(self, t_max):
        pts = []
        for lo, hi, _, _ in self.segs:
            for v in (lo, hi):
                if math.isfinite(v) and 0.0 <= v <= t_max:
                    pts.append(v)
        return pts

    def validate(self):
        """List of (level, message); level 'error' or 'warning'."""
        out = []
        sg = self.segs
        for lo, hi, f, i in sg:
            if not hi > lo:
                out.append(("error", f"Segment {i}: end must be greater than start."))
        for a, b in zip(sg, sg[1:]):
            if b[0] < a[1] - 1e-9:
                out.append(("error", f"Segments {a[3]} and {b[3]} overlap."))
            elif b[0] > a[1] + 1e-9:
                out.append(("warning", f"Gap between segments {a[3]} and {b[3]}; "
                                       f"value is held across the gap."))
        if sg[0][0] > 1e-9:
            out.append(("warning", f"Spectrum starts at T = {sg[0][0]:g} s; "
                                   f"shorter periods use the first value."))
        if math.isfinite(sg[-1][1]):
            out.append(("warning", f"Spectrum ends at T = {sg[-1][1]:g} s; "
                                   f"longer periods use the last value."))
        for lo, hi, f, i in sg:
            hi_s = hi if math.isfinite(hi) else max(lo + 10.0, 10.0)
            for T in np.linspace(lo, hi_s, 21):
                try:
                    v, _ = self.value(float(T))
                except ExprError as exc:
                    out.append(("error", f"Segment {i} at T = {T:.3g}: {exc}"))
                    break
                if not math.isfinite(v):
                    out.append(("error", f"Segment {i} is not finite at T = {T:.3g}."))
                    break
                if v < 0:
                    out.append(("error", f"Segment {i} is negative at T = {T:.3g}."))
                    break
        # continuity (warning only)
        for a, b in zip(sg, sg[1:]):
            if abs(b[0] - a[1]) <= 1e-9 and math.isfinite(a[1]):
                try:
                    va = a[2]({**self.env, "T": a[1]})
                    vb = b[2]({**self.env, "T": b[0]})
                except ExprError:
                    continue
                if abs(va - vb) > 1e-3 * max(abs(va), abs(vb), 1e-12):
                    out.append(("warning", f"Jump at T = {a[1]:g} s between "
                                           f"segments {a[3]} and {b[3]}."))
        return out


class Table:
    """(T, Sa) table. Linear interpolation, or log-log where possible."""

    def __init__(self, points, interp="linear"):
        pts = []
        for r in points or []:
            try:
                pts.append((_num(r[0], "Period"), _num(r[1], "Sa")))
            except (IndexError, TypeError):
                raise ExprError("Table rows must be (T, Sa).") from None
        if len(pts) < 2:
            raise ExprError("The table needs at least two points.")
        pts.sort()
        for (t0, _), (t1, _) in zip(pts, pts[1:]):
            if t1 - t0 <= 0:
                raise ExprError(f"Duplicate period T = {t1:g} s in the table.")
        if pts[0][0] < 0 or any(s < 0 for _, s in pts):
            raise ExprError("Periods and Sa must be non-negative.")
        self.T = np.array([p[0] for p in pts])
        self.S = np.array([p[1] for p in pts])
        self.loglog = str(interp).lower().startswith("log")

    def value(self, T):
        inr = self.T[0] <= T <= self.T[-1]
        if T <= self.T[0]:
            return float(self.S[0]), inr
        if T >= self.T[-1]:
            return float(self.S[-1]), inr
        i = int(np.searchsorted(self.T, T, side="right")) - 1
        t0, t1, s0, s1 = self.T[i], self.T[i + 1], self.S[i], self.S[i + 1]
        if self.loglog and t0 > 0 and s0 > 0 and s1 > 0:
            w = (math.log(T) - math.log(t0)) / (math.log(t1) - math.log(t0))
            return float(math.exp(math.log(s0) + w * (math.log(s1) - math.log(s0)))), inr
        return float(np.interp(T, self.T, self.S)), inr

    def breakpoints(self, t_max):
        return [float(t) for t in self.T if t <= t_max]

    def validate(self):
        return []


# --------------------------------------------------------------------------
# spectrum base + implementations
# --------------------------------------------------------------------------
class SpectrumBase:
    direction = "Horizontal"
    correction_name = ""

    def out_of_range(self, T):
        return False

    def default_damping(self):
        return 0.05


class TSCSpectrum(SpectrumBase):
    """Bit-identical wrapper of the existing TSC-2018 path."""
    correction_name = "Newmark & Hall"

    def __init__(self, p):
        from core.solver.RSA.tsc2018_generator import TSC2018SpectrumGenerator
        self.p = p
        self.generator = TSC2018SpectrumGenerator()
        self.direction = p.get("Direction", "Horizontal")
        self.interp = p.get("Interpolation", "Linear")
        self.spec_T, self.spec_Sa, self.params = self.generator.generate_spectrum_curve(
            ss=p['Ss'], s1=p['S1'], site_class=p['SiteClass'],
            R=p['R'], D=p['D'], I=p['I'], tl=p['TL'],
            direction=self.direction, t_max=10.0)

    def summary(self):
        return f"R={self.p['R']}, I={self.p['I']}"

    def default_damping(self):
        return self.p.get("Damping", 0.05)

    def design_sa(self, T):
        p, g, prm = self.p, self.generator, self.params
        if self.interp == "Exact":
            if self.direction == "Horizontal":
                if T == 0:
                    return (0.4 * prm["SDS"]) / p['D']
                sae = g.calculate_horizontal_sa(T, prm["SDS"], prm["SD1"], prm["TA"], prm["TB"], p['TL'])
                ra = g.calculate_reduction_factor(T, p['R'], p['D'], p['I'], prm["TB"])
                return sae / ra
            if T == 0:
                return 0.32 * prm["SDS"]
            return g.calculate_vertical_sa(T, prm["SDS"], prm["TA"], prm["TB"], p['TL'])
        return np.interp(T, self.spec_T, self.spec_Sa)

    def elastic_sa(self, T):
        prm = self.params
        if self.direction == "Horizontal":
            if T == 0:
                return 0.4 * prm["SDS"]
            return self.generator.calculate_horizontal_sa(
                T, prm["SDS"], prm["SD1"], prm["TA"], prm["TB"], self.p['TL'])
        return self.design_sa(T)

    def damping_eta(self, zeta):
        if zeta == 0.05:
            return 1.0
        denom = 2.31 - 0.41 * np.log(5.0)
        num = 2.31 - 0.41 * np.log(zeta * 100.0)
        return num / denom

    def curve(self, t_max=10.0):
        p = self.p
        T, S, info = self.generator.generate_spectrum_curve(
            ss=p['Ss'], s1=p['S1'], site_class=p['SiteClass'], R=p['R'], D=p['D'],
            I=p['I'], tl=p['TL'], direction=self.direction, t_max=t_max)
        return T, S, info


class UserSpectrum(SpectrumBase):
    """General (template) and Arbitrary (segments / table) spectra."""

    def __init__(self, p):
        self.p = p
        self.type = p.get("type")
        self.direction = p.get("Direction", "Horizontal")
        self.correction = p.get("Correction", "None")
        if self.correction not in CORRECTION_METHODS:
            raise ExprError(f"Unknown damping correction '{self.correction}'.")
        self.xi0 = _num(p.get("Xi0", 0.05), "Xi0")
        if not 0.0 < self.xi0 < 1.0:
            raise ExprError("Xi0 must be between 0 and 1 (e.g. 0.05).")
        self.correction_name = self.correction
        # Arbitrary spectra may be entered in g or any acceleration unit;
        # OrdinateScale converts that unit to m/s^2 (General: always 1).
        self.ord_scale = _num(p.get("OrdinateScale", 1.0), "OrdinateScale")
        if self.ord_scale <= 0:
            raise ExprError("OrdinateScale must be positive.")

        if self.type == GENERAL_TYPE:
            key = p.get("Template")
            if key not in TEMPLATES:
                raise ExprError(f"Unknown template '{key}'.")
            tpl = TEMPLATES[key]
            self.env = resolve_env(p.get("Params", {}), tpl["derived"])
            missing = [q["key"] for q in tpl["params"] if q["key"] not in self.env]
            if missing:
                raise ExprError("Missing parameters: " + ", ".join(missing))
            self.source = SegmentSet(tpl["segments"], self.env)
            self.label = key
        elif self.type == ARBITRARY_TYPE:
            mode = p.get("Mode", "Segments")
            if mode == "Table":
                self.env = {}
                self.source = Table(p.get("Table"), p.get("Interp", "linear"))
                self.label = "Table"
            else:
                self.env = resolve_env(p.get("Params", {}))
                self.source = SegmentSet(p.get("Segments"), self.env)
                self.label = "Segments"
        else:
            raise ExprError(f"Unknown spectrum type '{self.type}'.")

        self._build_reduction(p.get("Reduction") or {"Mode": "None"})

    # reduction ---------------------------------------------------------
    def _build_reduction(self, r):
        mode = r.get("Mode", "None")
        self.red_mode = mode
        self.red = None
        self.red_const = 1.0
        if mode == "Constant":
            self.red_const = _num(r.get("Value", 1.0), "Reduction value")
            if self.red_const <= 0:
                raise ExprError("Reduction factor must be positive.")
        elif mode == "Segments":
            env = dict(self.env)
            env.update(resolve_env(r.get("Params", {})))
            self.red = SegmentSet(r.get("Segments"), env)
        elif mode != "None":
            raise ExprError(f"Unknown reduction mode '{mode}'.")

    def _ra(self, T):
        if self.red_mode == "Segments":
            v, _ = self.red.value(T)
            if v <= 0:
                raise ExprError(f"Reduction factor is not positive at T = {T:g} s.")
            return v
        return self.red_const

    # interface ---------------------------------------------------------
    def _elastic_ms2(self, T):
        return self.source.value(float(T))[0] * self.ord_scale

    def elastic_sa(self, T):
        return self._elastic_ms2(T) / G

    def design_sa(self, T):
        return self._elastic_ms2(T) / G / self._ra(float(T))

    def out_of_range(self, T):
        return not self.source.value(float(T))[1]

    def damping_eta(self, zeta):
        return correction_factor(self.correction, zeta, self.xi0)

    def default_damping(self):
        return self.xi0 if self.correction != "None" else 0.05

    def summary(self):
        red = {"None": "no reduction",
               "Constant": f"Ra={self.red_const:g}",
               "Segments": "Ra(T) by expression"}[self.red_mode]
        return f"{self.type}: {self.label}, {red}, correction: {self.correction}"

    def validate(self):
        out = list(self.source.validate())
        if self.red is not None:
            out += [(lv, "Reduction: " + m) for lv, m in self.red.validate()]
        return out

    def curve(self, t_max=10.0):
        grid = list(np.arange(0.0, t_max + 1e-9, 0.02))
        grid += self.source.breakpoints(t_max)
        periods = np.unique(np.round(grid, 6))
        T_ok, S_des, S_el = [], [], []
        for T in periods:
            try:
                d = self.design_sa(T)
                e = self.elastic_sa(T)
            except ExprError:
                continue
            if math.isfinite(d) and math.isfinite(e):
                T_ok.append(T); S_des.append(d); S_el.append(e)
        return np.array(T_ok), np.array(S_des), {"elastic": np.array(S_el)}


def build_spectrum(func_params):
    """Factory. A function dict without 'type' is TSC-2018."""
    t = func_params.get("type", TSC_TYPE)
    if t == TSC_TYPE:
        return TSCSpectrum(func_params)
    if t in (GENERAL_TYPE, ARBITRARY_TYPE):
        return UserSpectrum(func_params)
    raise ExprError(f"Unknown spectrum type '{t}'.")
