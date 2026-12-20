"""
os_nonlinear.py

Converts OpenCivil reinforced-concrete frame sections (reinforcement +
nonlinear material data, as saved by StructuralModel.save_to_file()) into
OpenSees fiber sections, for use by OS_OP.py.

Everything that is pure geometry / parameter extraction is separate from
the code that talks to OpenSees, so the plan for every section can be
built and inspected WITHOUT openseespy:

    builder = NonlinearSectionBuilder(oc_data, ops=None)
    plan = builder.plan_section("C1")        # pure Python, no OpenSees
    print(builder.describe(plan))

and only build_section()/add_element() need a real (or stub) `ops`.

----------------------------------------------------------------------
WHAT IS CONVERTED (v1)
----------------------------------------------------------------------
  * Rectangular and circular sections carrying a `reinforcement` block,
    design_type "column" or (rectangular only) "beam".
  * Column: cover concrete (unconfined Mander) + core concrete (selected
    OpenSees confinement calculator, rebuilt PER SECTION from sec.reinforcement like
    ManderDataDialog._on_frame_sec_changed, NOT from the material's own
    single `mander` snapshot, which can only describe one section).
  * Beam: whole section unconfined concrete; top/bottom bars as saved.
  * Longitudinal bars as individual fibers, laid out with the same rule
    the section dialog preview uses.
  * Concrete/rebar -> the selected OpenSees catalog law, hysteresis_type
    mapped where a real equivalent exists (see HYSTERESIS notes below).
  * Shear and torsion added elastically (G*As2, G*As3, G*J) with a
    Section Aggregator, since a bare 3D fiber section has neither.

NOT CONVERTED (section stays elastic, a warning is recorded):
  trapezoidal / other section types with reinforcement, circular "beam"
  design type, nonlinear "User Defined" curve mode, materials without
  nonlinear data.

----------------------------------------------------------------------
KNOWN APPROXIMATIONS (by design, reported not hidden)
----------------------------------------------------------------------
  * Concrete04 compression is the same Popovics equation your Mander code
    uses, so the ascending/descending branch up to eps_cu matches. What
    Concrete04 cannot reproduce: your post-eps_cu residual tail (confined)
    and the linear spall segment from 2*eps_c0 to eps_cu (unconfined).
  * ReinforcingSteel's hardening curve has a different shape family than
    your Park/Simple curves. Esh is FITTED (least squares over the
    hardening branch) and the max fit error is reported per material.
  * Displaced concrete under the bars is not subtracted (standard practice).
  * The seven concrete laws consume calculated confinement properties with
    their own envelopes; the opt-in ConfinementEnvelope is reversible.
    All three calculators/laws/layouts are exercised by the actual-material
    compatibility matrix. See CONFINEMENT.md for mapping and geometry limits.

----------------------------------------------------------------------
AXES
----------------------------------------------------------------------
OpenCivil section coordinates: y = local axis 2 (b direction),
z = local axis 3 (h direction, +z is "up" in the section preview).
OS_OP.py builds geomTransf with vecxz = OC local-2, which makes OpenSees
local z = OC local-2 and OpenSees local y = -OC local-3. A point at
OC section coords (y, z) therefore lands at OpenSees fiber coords
(y_os, z_os) = (-z, y). See _to_os(). Column layouts are symmetric so
only the swap matters there; beams (different top/bottom steel) need the
sign too, and get it.
"""
import math
import copy

from core import mander_model as mm
from core.reinforcement_geometry import (RJ_LAYOUT, RJ_NOTE, OPEN_TIE_LAYOUT, OPEN_TIE_NOTE, opensees_rectangular_bar_stations,
                                         rectangular_covers, uses_longitudinal_bar_gaps)
from core.opensees_port import os_materials as osm
from core.opensees_port import os_confinement as osc
from core.opensees_port.os_fiber_mesh import resolve_mesh_policy
from core.properties import (NonlinearMaterialData, ManderConfinementData,
                             ReinforcementData, tee_geometry_from_dict)

class ConversionError(Exception):
    """A section/material cannot be converted; caller keeps it elastic."""


class ConfinementError(ConversionError):
    """Requested confinement cannot be built; analysis must stop visibly."""


class MissingUltimateStrengthError(ConversionError):
    """A requested steel effect needs the unreported ultimate strength."""


MISSING_FU_CONVENTION = (
    "Longitudinal fu is missing (fu=0 retained): emit ElasticPP with the measured "
    "+/-fy plateau, Esh=0 and b=0; no positive stability hardening or invented "
    "ultimate strength. Stored steel catalog selection is retained; active "
    "incompatible catalog effects and bar slip are unavailable. Automatic "
    "HingeRadau, when selected, uses the existing 0.08L convention without strain penetration; "
    "a supplied hinge length and selected eps_su rupture cutoff remain explicit choices."
)

DEBUG_CORE_EPSCU = None

def _hyst_plan(kind, hyst):
    """kind: 'concrete' | 'rebar'.  Returns (wrap_path_independent, note|None)."""
    h = hyst or "Takeda"
    if kind == "concrete":
        if h in ("Takeda", "Concrete"):
            return False, None
        if h == "Elastic":
            return True, None
        if h in ("Kinematic", "Isotropic"):
            return False, (f"hysteresis '{h}' is not defined for concrete -> "
                           f"using Concrete04's built-in unload/reload rules")
        return False, (f"hysteresis '{h}' has no OpenSees equivalent with the stored data -> "
                       f"using Concrete04's built-in unload/reload rules")
           
    if h == "Kinematic":
        return False, None
    if h == "Elastic":
        return True, None
    if h == "Takeda":
        return False, "hysteresis 'Takeda' (default) on rebar -> ReinforcingSteel's kinematic model"
    if h == "Isotropic":
        return False, ("hysteresis 'Isotropic' -> ReinforcingSteel kinematic model; isotropic-hardening "
                       "option NOT switched on (no parameters are stored for it)")
    return False, (f"hysteresis '{h}' has no OpenSees equivalent with the stored data -> "
                   f"ReinforcingSteel's kinematic model")

def rebar_tables(oc_data):
    """({id: area_m2}, {id: diameter_m}, warning|None) from data['rebar_sizes']."""
    sizes = oc_data.get("rebar_sizes") or []
    if sizes:
        return ({b["id"]: b["area"] for b in sizes},
                {b["id"]: b["diameter"] for b in sizes}, None)
    area = {k: v * 1e-6 for k, v in mm.BAR_AREAS_MM2.items()}
    dia = {k: math.sqrt(4.0 * a / math.pi) for k, a in area.items()}
    return area, dia, ("model has no rebar_sizes catalog; using built-in CSA metric bars only "
                       "(imperial ids like '#9' will fail)")

def build_mander_for_section(sec, r, dia_lookup, tie_mat, tie_nl, warnings,
                             confinement_model="Mander"):
    """
    Same mapping ManderDataDialog._on_frame_sec_changed performs, as a pure
    function. Returns a ManderConfinementData for a column section.
    """
    if r.tie_bar_size not in dia_lookup:
        raise ConversionError(f"tie bar size '{r.tie_bar_size}' not in rebar catalog")
    td = dia_lookup[r.tie_bar_size]
    c = r.clear_cover
    m = ManderConfinementData()
    m.source_mode = "frame"
    m.frame_section_name = sec["name"]
    m.bar_size_mode = "size"
    m.bar_size = r.tie_bar_size
    m.tie_spacing = r.tie_spacing
    m.tie_bar_material = r.tie_bar_material

    if sec["type"] == "rectangular":
        m.mander_type = "Confined_Rect"
        c2, c3 = rectangular_covers(r)
        m.x_leg_spacing = max(0.0, sec["b"] - 2.0 * c2 - td)
        m.y_leg_spacing = max(0.0, sec["h"] - 2.0 * c3 - td)
        m.num_x_legs = r.num_ties_3dir
        m.num_y_legs = r.num_ties_2dir
        m.num_long_x = r.num_bars_3dir
        m.num_long_y = r.num_bars_2dir
        m.long_bar_size_rect = r.long_bar_size
        m.intermediate_bar_size = r.intermediate_bar_size or ""
        m.tie_layout = getattr(r, "tie_layout", "rect") or "rect"
        m.tie_paths = copy.deepcopy(getattr(r, "tie_paths", []))
        m.tie_supported_x = list(getattr(r, "tie_supported_x", []))
        m.tie_supported_y = list(getattr(r, "tie_supported_y", []))
        if uses_longitudinal_bar_gaps(r):
            if m.tie_layout == "rect_octagonal" and (confinement_model == "Mander" or not m.tie_paths):
                raise ConfinementError("RO with custom bar gaps needs explicit hoop paths and Modified Kent-Park or Saatcioglu-Razvi")
            try:
                ld = dia_lookup[r.long_bar_size]
                m.long_bar_stations_local2, m.long_bar_stations_local3 = opensees_rectangular_bar_stations(
                    sec["b"], sec["h"], r, td, ld)
                m.long_bar_diameter = ld
            except (KeyError, ValueError) as exc:
                raise ConfinementError(f"section '{sec['name']}': invalid longitudinal bar spacing: {exc}") from exc
        if (confinement_model == "Mander" and m.tie_layout == "rect_octagonal"
                and (r.num_bars_3dir < 3 or r.num_bars_2dir < 3)):
            warnings.append(f"section '{sec['name']}': octagonal ties need >= 3 longitudinal bars per face "
                            f"-> falling back to plain rectangular legs")
            m.tie_layout = "rect"
    else:
        m.mander_type = "Confined_Circ_Spiral" if r.confinement_type == "spiral" else "Confined_Circ_Hoop"
        m.core_diameter = max(0.0, sec["d"] - 2.0 * c - td)
        m.num_long_bars = r.num_bars_circ
        m.long_bar_size = r.long_bar_size
        m.long_bar_mode = "count"

    scale = getattr(r, "rho_s_scale", 1.0)
    if confinement_model == "Unconfined":
        m.mander_type, m.rho_s_scale = "Unconfined", 0.0
    else:
        m.rho_s_scale = float(scale or 1.0) if confinement_model == "Mander" else scale
    m.confinement_fyh = float(tie_mat.get("fy", 0.0) or 0.0)
    m.confinement_fu = float(tie_mat.get("fu", 0.0) or 0.0)
    m.confinement_E = float(tie_mat.get("E", 0.0) or 0.0)
    if tie_nl is not None and str(tie_mat.get("type", "")).lower() == "rebar":
        m.confinement_eps_sh = float(tie_nl.rebar_eps_sh or 0.0)
        m.confinement_eps_su = float(tie_nl.rebar_eps_su or 0.0)
        m.confinement_curve_model = tie_nl.rebar_parametric_model or "Park"
    elif confinement_model == "Mander":
        warnings.append(f"section '{sec['name']}': tie material '{r.tie_bar_material}' has no rebar "
                        f"nonlinear data -> confined eps_cu falls back to 2*eps_c0 (mander_model's own fallback)")
    return m

def concrete04_params(mat, nl, mander, area_lookup, dia_lookup=None):
    """
    Shared concrete property context for preview and section emission.
    Default Mander control points are preserved; independent confined cores
    replace only compression properties. Compression values are negative.
    """
    fc = float(mat["fy"])                                              
    E = float(mat["E"])
    if fc <= 0 or E <= 0:
        raise ConversionError(f"concrete '{mat['name']}': need fy(=f'c) > 0 and E > 0")
    confinement_model = str(getattr(nl, "os_confinement_model", "Mander") or "Mander")
    concrete_model = str(getattr(nl, "os_concrete_model", "Concrete04") or "Concrete04")
    if mander and getattr(mander, "tie_layout", "") == RJ_LAYOUT and confinement_model != "ModifiedKentPark":
        raise ConfinementError("RJ requires Modified Kent–Park; unknown hook anchorage cannot establish lateral pressure")
    if mander and mander.tie_layout == OPEN_TIE_LAYOUT and confinement_model not in ("ModifiedKentPark", "Unconfined"):
        raise ConfinementError(OPEN_TIE_NOTE)
    if confinement_model not in osc.MODELS:
        raise ConversionError(f"unknown OpenSees confinement model '{confinement_model}'")
    independent_core = (mander is not None and
                        getattr(mander, "mander_type", "Unconfined") != "Unconfined" and
                        confinement_model != "Mander")
    unconfined_core = mander is not None and confinement_model == "Unconfined"
    if unconfined_core:
        mander = None  # Use exactly the cover backbone, including its strain limits.
    if independent_core and (not math.isfinite(fc) or not math.isfinite(E)):
        raise ConversionError("confined concrete strength and elastic modulus must be finite")
    pts, res = mm.get_control_points(fc, nl.eps_c0, nl.eps_cu, nl.final_slope_mult, E,
                                     mander=None if independent_core else mander,
                                     area_lookup=area_lookup, effective_legs=True)
    cp = {label: (s, f) for (s, f, label) in pts}
    eps_ult, _ = cp["-E"]
    eps_peak, f_peak = cp["-C"]
    if independent_core:
        try:
            res = osc.calculate_confinement(confinement_model, fc, mander, area_lookup, dia_lookup,
                                            eps_c0=float(nl.eps_c0))
        except ValueError as exc:
            raise ConversionError(f"concrete '{mat['name']}': {exc}") from exc
        eps_peak, f_peak = -res["eps_peak"], -res["fcc"]
        eps_ult = -res["epscu"]
    mapped_eps20 = -res["eps20"] if independent_core else None
    if DEBUG_CORE_EPSCU is not None and mander is not None:                 
        print(f"[DEBUG_CORE_EPSCU] core epscu {eps_ult:.5f} -> {DEBUG_CORE_EPSCU:.5f}")
        eps_ult = float(DEBUG_CORE_EPSCU)
        if independent_core:
            mapped_eps20 = eps_ult
    if (mander is not None and getattr(nl, "core_eps_cu_mode", "Mander") == "User"
            and (not independent_core or concrete_model in ("Concrete01", "Concrete02", "Concrete04"))):
        eps_ult = -abs(float(getattr(nl, "core_eps_cu_user", -0.035)))
        if independent_core:
            mapped_eps20 = eps_ult
    if independent_core and (not math.isfinite(eps_ult) or eps_ult >= eps_peak
                             or not math.isfinite(mapped_eps20) or mapped_eps20 >= eps_peak):
        raise ConversionError("confined core endpoint strain must be finite and beyond peak compression")
    _, ft = cp["B"]
    eps_t_end, _ = cp["E"]
    result = {
        "fpc": f_peak,                           
        "epsc0": eps_peak,                       
        "epscu": eps_ult,                        
        "Ec": E,
        "fct": ft,
        "et": eps_t_end,
        "fcc_ratio": res.get("fcc_ratio", 1.0),
        "confinement": res,
        "confinement_model": confinement_model if independent_core or unconfined_core else "Mander",
        "os_model": concrete_model,
        "user": _concrete_user_params(nl),
    }
    if concrete_model == "Concrete04" and result["user"].get("et") not in (None, ""):
        # An explicit cutoff can preserve the tension softening range when
        # Ec changes. Use the resolved pair so the catalog's ft shortcut
        # does not reset the requested cutoff to 11 ft/Ec.
        user = result["user"]
        ft_override = user.pop("ft", None)
        ft = ft if ft_override in (None, "") else float(ft_override)
        et = float(user.pop("et"))
        if not math.isfinite(ft) or ft < 0 or not math.isfinite(et) or et <= ft / E:
            raise ConversionError(f"concrete '{mat['name']}': Concrete04 et must exceed ft/Ec")
        result.update(fct=ft, et=et)
    if independent_core:
        result["eps20"] = mapped_eps20
        if result["os_model"] in ("ConcreteCM", "Concrete06", "Concrete07") and E <= f_peak / eps_peak:
            raise ConversionError(f"{result['os_model']} needs Ec greater than the confined peak secant modulus fcc/eps_peak")
    if result["os_model"] == "ConfinementEnvelope":
        if independent_core:
            points = osc.sampled_compression_envelope(res)
            tension = [(0.0, 0.0), (ft / E, ft), (eps_t_end, 0.0)]
            points = points[:-1] + tension
        else:
            points, _ = mm.generate_mander_curve(fc, nl.eps_c0, nl.eps_cu,
                                                 nl.final_slope_mult, E, mander,
                                                 n=512, area_lookup=area_lookup, effective_legs=True)
        points.append((2.0 * eps_t_end, 0.0))
        result["envelope_points"] = points
    return result

def _concrete_user_params(nl):
    """os_params overrides for the chosen concrete model; legacy cm_* fields still honoured for ConcreteCM."""
    user = dict(getattr(nl, "os_params", None) or {})
    if str(getattr(nl, "os_concrete_model", "")) == "ConcreteCM":
        user.setdefault("xcrn", float(getattr(nl, "cm_xcrn", 2.3)))
        user.setdefault("rt", float(getattr(nl, "cm_rt", 1.2)))
        user.setdefault("xcrp", float(getattr(nl, "cm_xcrp", 10000.0)))
    return user

def _cm_hardening(e, fy, fu, esh, esu, P):
    """Chang-Mander hardening branch (ReinforcingSteel's shape family)."""
    t = min(max((esu - e) / (esu - esh), 0.0), 1.0)
    return fu + (fy - fu) * t ** P

def rebar_params(mat, nl):
    """ReinforcingSteel arguments; Esh fitted to your Park/Simple hardening branch."""
    kind = str(mat.get("type", "")).lower()
    fy, fu, E = float(mat["fy"]), float(mat["fu"]), float(mat["E"])
    if kind == "rebar":
        esh, esu, model = nl.rebar_eps_sh, nl.rebar_eps_su, (nl.rebar_parametric_model or "Park")
    else:
        esh, esu, model = nl.steel_eps_sh, nl.steel_eps_su, "Simple"
    if fu == 0:
        if not all(math.isfinite(value) for value in (fy, E, esh, esu)) or fy <= 0 or E <= 0:
            raise MissingUltimateStrengthError(f"rebar '{mat['name']}': need finite fy > 0 and E > 0")
        if esu <= esh or esu <= fy / E:
            raise MissingUltimateStrengthError(f"rebar '{mat['name']}': eps_su must exceed eps_sh and yield strain")
        selected = str(getattr(nl, "os_steel_model", "ReinforcingSteel") or "ReinforcingSteel")
        user = dict(getattr(nl, "os_params", None) or {})
        reason = osm.missing_fu_option_reason(selected, user)
        if reason:
            raise MissingUltimateStrengthError(f"rebar '{mat['name']}': {reason}")
        return {"fy": fy, "fu": 0.0, "Es": E, "Esh": 0.0,
                "esh": esh, "eu": esu, "P": None, "fit_err_rel": 0.0,
                "model": model, "note": MISSING_FU_CONVENTION,
                "os_model": selected, "emitted_model": "ElasticPP", "fu_missing": True,
                "user": user, "rupture": bool(getattr(nl, "os_rupture", False))}
    if fy <= 0 or E <= 0 or fu <= fy:
        raise ConversionError(f"rebar '{mat['name']}': need fy > 0, E > 0, fu > fy")
    if esu <= esh:
        raise ConversionError(f"rebar '{mat['name']}': eps_su must exceed eps_sh")
    note = None
    ey = fy / E
    if esh <= ey:
        note = f"eps_sh <= yield strain for '{mat['name']}'; nudged to 1.001*eps_y (no plateau)"
        esh = 1.001 * ey
        if esu <= esh:
            raise ConversionError(f"rebar '{mat['name']}': eps_su <= yield strain")

    n = 80
    es = [esh + (esu - esh) * i / n for i in range(n + 1)]
    target = [mm.rebar_stress_at(e, fy, fu, E, esh, esu, model) for e in es]

    def sse(P):
        return sum((_cm_hardening(e, fy, fu, esh, esu, P) - t) ** 2 for e, t in zip(es, target))

    best_P = min((0.2 * 1.04 ** k for k in range(0, 200)), key=sse)                         
    lo, hi = best_P / 1.04, best_P * 1.04                                                    
    g = (math.sqrt(5) - 1) / 2
    for _ in range(60):
        a, b = hi - g * (hi - lo), lo + g * (hi - lo)
        lo, hi = (lo, b) if sse(a) < sse(b) else (a, hi)
    P = 0.5 * (lo + hi)
    fit_err = max(abs(_cm_hardening(e, fy, fu, esh, esu, P) - t) for e, t in zip(es, target)) / (fu - fy)
    return {"fy": fy, "fu": fu, "Es": E, "Esh": P * (fu - fy) / (esu - esh),
            "esh": esh, "eu": esu, "P": P, "fit_err_rel": fit_err, "model": model, "note": note,
            "os_model": str(getattr(nl, "os_steel_model", "ReinforcingSteel") or "ReinforcingSteel"),
            "user": dict(getattr(nl, "os_params", None) or {}),
            "rupture": bool(getattr(nl, "os_rupture", False))}

from core.opensees_port.os_bond import parameters as bond_slip_params

def hinge_length(L, fy, fu):
    """
    Plastic-hinge length for the FIBER ELEMENT when bar slip is modelled separately
    (Priestley/Paulay): Lp = k*L, k = 0.2*(fu/fy - 1) <= 0.08.  The strain-penetration term
    0.022*fy*db is deliberately NOT included -- the slip section supplies that rotation.
    L = shear span (cantilever length, or distance to the point of contraflexure).
    """
    k = min(0.2 * (fu / fy - 1.0), 0.08)
    return k * L

class SectionPlan:
    def __init__(self, name):
        self.name = name
        self.shape = None                             
        self.design = None                              
        self.patches = []                                                      
        self.bars = []                             
        self.concrete = {}                                                 
        self.rebar = None                                          
        self.intermediate_rebar = None
        self.intermediate_bars = set()
        self.intermediate_slip = None
        self.slab_rebar = None
        self.slab_bars = set()
        self.slab_slip = None
        self.bar_meta = []
        self.G = self.J = self.As2 = self.As3 = 0.0
        self.notes = []
        self.slip = None                                                         

def _linspace(a, b, n):
    return [a] if n == 1 else [a + (b - a) * i / (n - 1) for i in range(n)]

class _MaterialReceipt:
    """Record successful material definitions without hiding engine capabilities."""
    def __init__(self, engine, commands):
        self.engine = engine
        self.commands = commands

    def __getattr__(self, name):
        return getattr(self.engine, name)

    def uniaxialMaterial(self, *args):
        result = self.engine.uniaxialMaterial(*args)
        self.commands.append(list(args))
        return result


class NonlinearSectionBuilder:
    def __init__(self, oc_data, ops=None, fiber_size_ratio=16, n_int_pts=5,
                 first_mat_tag=1, first_sec_tag=1, first_int_tag=1,
                 fiber_mesh_mode="grid", strip_bending_depth="local3"):
        self.d = oc_data
        self.material_commands = []
        self.ops = _MaterialReceipt(ops, self.material_commands) if ops is not None else None
        self.materials = {m["name"]: m for m in oc_data.get("materials", [])}
        self.sections = {s["name"]: s for s in oc_data.get("sections", [])}
        try:
            self.area, self.dia, w = rebar_tables(oc_data)
        except (KeyError, TypeError) as exc:
            if any(section.get("type") == "octagonal" for section in self.sections.values()):
                raise ConversionError("octagonal section requires an explicit bar catalog with areas and diameters") from exc
            raise
        self.warnings = []
        if w:
            self.warnings.append(w)
        self.fiber_size_ratio = fiber_size_ratio
        if fiber_mesh_mode not in ("grid", "uniaxial"):
            raise ValueError("Fiber mesh mode must be grid or uniaxial")
        if strip_bending_depth not in ("local2", "local3"):
            raise ValueError("Strip bending depth must be local2 or local3")
        self.fiber_mesh_mode = fiber_mesh_mode
        self.strip_bending_depth = strip_bending_depth
        self.slip_b, self.slip_R, self.slip_su_mult, self.slip_sy_mult = 0.3, 0.5, 35.0, 1.0                                             
        self.slip_concrete = "stiff"                                                                                                                                                                                           
        self.fbc_iter = (50, 1e-12)                                                                                                      
        self.shear_spring = None                                                                               
        self.n_int_pts = n_int_pts
        self._next_mat, self._next_sec, self._next_int = first_mat_tag, first_sec_tag, first_int_tag
        self._plans = {}
        self._built = {}
        self._built_variants = {}
        self.hinge_lengths={}
        self.integration_receipts = {}
        self._element_sections = {}
        self._mat_cache = {}

    def _warn(self, msg):
        if msg not in self.warnings:
            self.warnings.append(msg)

    def _bar(self, bar_id):
        if bar_id not in self.area or bar_id not in self.dia:
            raise ConversionError(f"bar size '{bar_id}' not in rebar catalog")
        return self.area[bar_id], self.dia[bar_id]

    def _material(self, name, role):
        if name not in self.materials:
            raise ConversionError(f"{role} material '{name}' not found")
        return self.materials[name]

    def _nl(self, mat):
        nl = NonlinearMaterialData.from_dict(mat.get("nonlinear"))
        if nl is None:
            raise ConversionError(f"material '{mat['name']}' has no nonlinear data")
        if nl.curve_mode == "User Defined":
            raise ConversionError(f"material '{mat['name']}': 'User Defined' curve mode not converted in v1")
        return nl

    def preflight_confinement(self):
        """Validate requested calculators on used sections before solver mutation."""
        names = {element.get("sec_name") for element in self.d.get("elements", []) if element.get("sec_name")}
        for name in sorted(names):
            sec = self.sections.get(name) or {}
            material = self.materials.get(sec.get("mat_name")) or {}
            nonlinear = material.get("nonlinear") or {}
            if ((sec.get("reinforcement") or {}).get("tie_layout") == RJ_LAYOUT or
                    sec.get("type") == "octagonal" or nonlinear.get("os_confinement_model", "Mander") != "Mander" or
                    nonlinear.get("os_concrete_model") == "ConfinementEnvelope"):
                self.plan_section(name)

    def plan_section(self, sec_name):
        """Pure-Python plan for one section, or None (reason in self.warnings)."""
        if sec_name in self._plans:
            return self._plans[sec_name]
        try:
            plan = self._plan(sec_name)
        except (MissingUltimateStrengthError, ConfinementError):
            raise
        except ConversionError as e:
            sec = self.sections.get(sec_name) or {}
            material = self.materials.get(sec.get("mat_name")) or {}
            nonlinear = material.get("nonlinear") or {}
            choice = nonlinear.get("os_confinement_model", "Mander")
            if (sec.get("type") == "octagonal" or (choice != "Mander" and (sec.get("reinforcement") or {}).get("design_type", "column") == "column")
                    or nonlinear.get("os_concrete_model") == "ConfinementEnvelope"):
                raise ConfinementError(f"section '{sec_name}': {e}. Correct the section reinforcement "
                                       "or select a compatible confinement calculator.") from e
            self._warn(f"section '{sec_name}': not converted to fiber ({e}); stays elastic")
            plan = None
        self._plans[sec_name] = plan
        return plan

    def _plan(self, sec_name):
        sec = self.sections.get(sec_name)
        if sec is None:
            raise ConversionError("section not found")
        if sec.get("type") == "nonprismatic":
            raise ConversionError("nonlinear fiber sections are not supported for nonprismatic frame sections")
        r = ReinforcementData.from_dict(sec.get("reinforcement"))
        if r is None:
            raise ConversionError("no reinforcement data")
        stype = sec.get("type")
        if stype not in ("rectangular", "circular", "octagonal", "tee"):
            raise ConversionError(f"section type '{stype}' with reinforcement is not supported yet")
        if stype in ("circular", "octagonal") and r.design_type != "column":
            raise ConversionError("circular section with 'beam' design type is not supported")
        if stype == "tee" and r.design_type != "beam":
            raise ConversionError("T/L flanged section with 'column' design type is not supported")
        has_slab_bars = (r.slab_top_bar_count > 0 or r.slab_bottom_bar_count > 0)
        if has_slab_bars and stype != "tee":
            raise ConversionError("slab flange reinforcement applies only to T/L flanged sections")
        if uses_longitudinal_bar_gaps(r) and (stype != "rectangular" or r.design_type != "column"):
            raise ConfinementError("Custom longitudinal bar gaps apply only to reinforced rectangular columns")
        mixed = bool(r.intermediate_bar_size or r.intermediate_bar_material)
        if mixed and (stype != "rectangular" or r.design_type != "column"):
            raise ConversionError("Intermediate bars apply only to rectangular perimeter columns")

        if stype == "octagonal":
            raw = sec.get("reinforcement") or {}
            required = ("design_type", "config", "confinement_type", "clear_cover", "tie_spacing",
                        "num_bars_circ", "long_bar_size", "tie_bar_size", "long_bar_material", "tie_bar_material")
            if any(key not in raw or raw[key] is None for key in required) or "d" not in sec:
                raise ConversionError("octagonal section requires explicit depth, cover, pitch, bar count, sizes and materials")
            if any(isinstance(value, bool) or not isinstance(value, (int, float))
                   for value in (sec["d"], raw["clear_cover"], raw["tie_spacing"], raw["num_bars_circ"])):
                raise ConversionError("octagonal depth, cover, pitch and bar count must be numeric")
            try:
                depth, cover, pitch, count = map(float, (sec["d"], raw["clear_cover"], raw["tie_spacing"], raw["num_bars_circ"]))
            except (TypeError, ValueError):
                raise ConversionError("octagonal section requires finite depth, cover, pitch and integer bar count")
            if (not all(map(math.isfinite, (depth, cover, pitch, count))) or depth <= 0 or cover < 0
                    or pitch <= 0 or not count.is_integer() or count < 2):
                raise ConversionError("octagonal section requires positive depth/pitch, nonnegative cover and integer bar count >= 2")
            if raw["design_type"] != "column" or not all(raw[key] for key in required[-4:]):
                raise ConversionError("octagonal section requires a column cage with explicit sizes and materials")
            if r.config != "circular" or r.confinement_type not in ("spiral", "hoops", "ties"):
                raise ConversionError("octagonal section requires circular hoop/spiral reinforcement inputs")
            props = sec.get("properties") or {}
            if not all(key in props and not isinstance(props[key], bool)
                       and isinstance(props[key], (int, float)) and math.isfinite(props[key]) and props[key] > 0
                       for key in ("J", "As2", "As3")):
                raise ConversionError("octagonal section requires stored FEM torsion and shear properties")
            sizes = {item["id"]: item for item in self.d.get("rebar_sizes", [])}
            for bar_id in (r.long_bar_size, r.tie_bar_size):
                bar = sizes.get(bar_id) or {}
                if not all(key in bar and not isinstance(bar[key], bool)
                           and isinstance(bar[key], (int, float)) and math.isfinite(bar[key]) and bar[key] > 0
                           for key in ("area", "diameter")):
                    raise ConversionError("octagonal section requires explicit positive finite bar areas and diameters")
            # Integer-valued JSON numbers may be stored as floats; keep the
            # model dictionary unchanged while using a discrete bar-ring count.
            r.num_bars_circ = int(count)

        plan = SectionPlan(sec_name)
        plan.shape = ("rect" if stype == "rectangular"
                      else "tee" if stype == "tee"
                      else "oct" if stype == "octagonal"
                      else "circ")
        plan.design = r.design_type

        conc_mat = self._material(sec["mat_name"], "concrete")
        if str(conc_mat.get("type", "")).lower() != "concrete":
            raise ConversionError(f"section material '{conc_mat['name']}' is not Concrete type")
        conc_nl = self._nl(conc_mat)
        long_mat = self._material(r.long_bar_material, "longitudinal rebar")
        long_nl = self._nl(long_mat)

        props = sec["properties"]
        plan.G = float(conc_mat["G"]) if conc_mat.get("G") else conc_mat["E"] / (2 * (1 + conc_mat["nu"]))
        plan.J = props["J"]
        plan.As2 = props.get("As2", props["A"])
        plan.As3 = props.get("As3", props["A"])

        rp = rebar_params(long_mat, long_nl)
        ref_bar_size = (
            r.long_bar_size
            if r.design_type == "column"
            else (r.long_bar_size or r.bottom_bar_size or r.top_bar_size
                  or r.slab_top_bar_size or r.slab_bottom_bar_size)
        )
        if rp.get("fu_missing"):
            plan.slip = None
            plan.notes.append(MISSING_FU_CONVENTION)
        elif ref_bar_size:
            plan.slip = {"db": self._bar(ref_bar_size)[1], "fy": float(long_mat["fy"]),
                         "fu": float(long_mat["fu"])}
        wrap, hnote = _hyst_plan("rebar", long_nl.hysteresis_type)
        if hnote and not rp.get("fu_missing") and getattr(long_nl, "os_steel_model", "ReinforcingSteel") == "ReinforcingSteel":
            self._warn(f"rebar '{long_mat['name']}': {hnote}")
        if rp["note"]:
            self._warn(rp["note"])
        plan.rebar = {"key": ("rebar", long_mat["name"]), "kind": "ReinforcingSteel", "params": rp, "wrap": wrap}
        if mixed:
            mid_mat = self._material(r.intermediate_bar_material or r.long_bar_material, "intermediate longitudinal rebar")
            mid_nl = self._nl(mid_mat)
            mid = rebar_params(mid_mat, mid_nl)
            mid_wrap, _ = _hyst_plan("rebar", mid_nl.hysteresis_type)
            plan.intermediate_rebar = {"key": ("rebar", mid_mat["name"]), "kind": "ReinforcingSteel",
                                       "params": mid, "wrap": mid_wrap}
            _, mid_d = self._bar(r.intermediate_bar_size or r.long_bar_size)
            if not mid.get("fu_missing"):
                plan.intermediate_slip = dict(db=mid_d, fy=float(mid_mat["fy"]), fu=float(mid_mat["fu"]))
            if mid["note"]:
                self._warn(mid["note"])
        if has_slab_bars and r.slab_bar_material and r.slab_bar_material != r.long_bar_material:
            slab_mat = self._material(r.slab_bar_material, "slab rebar")
            slab_nl = self._nl(slab_mat)
            sp = rebar_params(slab_mat, slab_nl)
            swrap, shnote = _hyst_plan("rebar", slab_nl.hysteresis_type)
            if shnote and not sp.get("fu_missing") and getattr(slab_nl, "os_steel_model", "ReinforcingSteel") == "ReinforcingSteel":
                self._warn(f"rebar '{slab_mat['name']}': {shnote}")
            if sp["note"]:
                self._warn(sp["note"])
            plan.slab_rebar = {"key": ("rebar", slab_mat["name"]), "kind": "ReinforcingSteel",
                               "params": sp, "wrap": swrap}

        cover_key = ("conc-unconf", conc_mat["name"])
        cover_params = concrete04_params(conc_mat, conc_nl, None, self.area)
        cwrap, cnote = _hyst_plan("concrete", conc_nl.hysteresis_type)
        if cnote:
            self._warn(f"concrete '{conc_mat['name']}': {cnote}")
        plan.concrete["cover"] = {"key": cover_key, "kind": "Concrete04", "params": cover_params, "wrap": cwrap}

        if r.design_type == "column":
            tie_mat = self._material(r.tie_bar_material, "tie rebar")
            tie_nl = None
            try:
                tie_nl = self._nl(tie_mat)
            except ConversionError:
                tie_nl = None
            warns = []
            mander = build_mander_for_section(sec, r, self.dia, tie_mat, tie_nl, warns,
                                             conc_nl.os_confinement_model)
            for w in warns:
                self._warn(w)
            core_params = concrete04_params(conc_mat, conc_nl, mander, self.area, self.dia)
            if mander.tie_layout == RJ_LAYOUT:
                plan.notes.append(RJ_NOTE)
            if mander.tie_layout == OPEN_TIE_LAYOUT:
                plan.notes.append(OPEN_TIE_NOTE)
            plan.notes.append(osc.compatibility_note(conc_nl.os_confinement_model, core_params["os_model"]))
            if conc_nl.os_confinement_model == "Mander" and (mander.tie_paths or mander.tie_supported_x or mander.tie_supported_y):
                plan.notes.append("Mander ignores explicit hoop paths and support stations; uses tie layout and counts.")
            if uses_longitudinal_bar_gaps(r):
                plan.notes.append("Custom longitudinal bar gaps applied on opposing faces.")
                if conc_nl.os_confinement_model == "Mander":
                    plan.notes.append("Mander uses the actual clear gaps between longitudinal bars for arching.")
            if core_params["fcc_ratio"] <= 1.001 and conc_nl.os_confinement_model != "Unconfined":
                suffix = ("; core uses unconfined properties" if conc_nl.os_confinement_model == "Mander"
                          else "; retaining the selected calculator's core strain properties")
                self._warn(f"section '{sec_name}': confinement gives no strength gain "
                           f"(check tie legs/spacing){suffix}")
            plan.concrete["core"] = {"key": ("conc-conf", sec_name), "kind": "Concrete04",
                                     "params": core_params, "wrap": cwrap}
            self._layout_column(plan, sec, r)
        else:
            plan.concrete["core"] = None
            if plan.shape == "tee":
                self._layout_tee_beam(plan, sec, r)
            else:
                self._layout_beam(plan, sec, r)
        return plan

    def _layout_column(self, plan, sec, r):
        a_l, d_l = self._bar(r.long_bar_size)
        _, d_t = self._bar(r.tie_bar_size)
        c = r.clear_cover
        eff = c + d_t + d_l / 2.0                                                           
        if plan.shape == "rect":
            b, h = sec["b"], sec["h"]
            c2, c3 = rectangular_covers(r)
            yb, zh = b / 2 - c2 - d_t / 2, h / 2 - c3 - d_t / 2
            if yb <= 0 or zh <= 0:
                raise ConversionError("cover + tie leave no core")
            plan.patches.append({"kind": "rect", "role": "core", "geom": (-yb, -zh, yb, zh)})
            plan.patches += [
                {"kind": "rect", "role": "cover", "geom": (-b / 2, zh, b / 2, h / 2)},           
                {"kind": "rect", "role": "cover", "geom": (-b / 2, -h / 2, b / 2, -zh)},            
                {"kind": "rect", "role": "cover", "geom": (-b / 2, -zh, -yb, zh)},                
                {"kind": "rect", "role": "cover", "geom": (yb, -zh, b / 2, zh)},                   
            ]
            n3, n2 = r.num_bars_3dir, r.num_bars_2dir
            if n3 < 2 or n2 < 2:
                raise ConversionError("need >= 2 bars per face (num_bars_2dir / num_bars_3dir)")
            eff2, eff3 = c2 + d_t + d_l / 2, c3 + d_t + d_l / 2
            y0, y1, z0, z1 = -b / 2 + eff2, b / 2 - eff2, -h / 2 + eff3, h / 2 - eff3
            if y1 <= y0 or z1 <= z0:
                raise ConversionError("cover leaves no room for longitudinal bars")
            if uses_longitudinal_bar_gaps(r):
                along2, along3 = opensees_rectangular_bar_stations(b, h, r, d_t, d_l)
            else:
                along2 = _linspace(y0, y1, n2)
                along3 = _linspace(z0, z1, n3)
            am, dm = self._bar(r.intermediate_bar_size or r.long_bar_size) if plan.intermediate_rebar else (a_l, d_l)
            shift = (dm - d_l) / 2
            if z1 <= shift or y1 <= shift:
                raise ConversionError("cover leaves no room for intermediate bars")
            for i, y in enumerate(along2):
                if plan.intermediate_rebar and 0 < i < len(along2) - 1:
                    plan.intermediate_bars.update((len(plan.bars), len(plan.bars) + 1))
                    plan.bars += [(y, z1 - shift, am), (y, z0 + shift, am)]
                else:
                    plan.bars += [(y, z1, a_l), (y, z0, a_l)]
            for z in along3[1:-1]:
                if plan.intermediate_rebar:
                    plan.intermediate_bars.update((len(plan.bars), len(plan.bars) + 1))
                plan.bars += [(y0 + shift, z, am), (y1 - shift, z, am)]
        else:
            d = sec["d"]
            rc = d / 2 - c - d_t / 2
            if rc <= 0:
                raise ConversionError("cover + tie leave no core")
            plan.patches.append({"kind": "circ", "role": "core", "geom": (0.0, rc)})
            plan.patches.append({"kind": "circ", "role": "cover", "geom": (rc, d / 2)})
            if plan.shape == "oct":
                from core.octagonal_geometry import octagon_cap_cells
                plan.cap_cells = octagon_cap_cells(d, d / self.fiber_size_ratio)
            n = r.num_bars_circ
            if n < 2:
                raise ConversionError("need >= 2 longitudinal bars (num_bars_circ)")
            rb = d / 2 - eff
            if rb <= 0:
                raise ConversionError("cover leaves no room for longitudinal bars")
            for i in range(n):
                th = 2.0 * math.pi * i / n
                plan.bars.append((rb * math.cos(th), rb * math.sin(th), a_l))

    def _layout_beam(self, plan, sec, r):
        b, h = sec["b"], sec["h"]
        plan.patches.append({"kind": "rect", "role": "cover", "geom": (-b / 2, -h / 2, b / 2, h / 2)})
        y_edge = b / 2 - r.cover_side
        for count, size, z, role in ((r.top_bar_count, r.top_bar_size, h / 2 - r.cover_top, "beam_top"),
                                     (r.bottom_bar_count, r.bottom_bar_size, -(h / 2 - r.cover_bottom), "beam_bottom")):
            if count <= 0:
                continue
            a_bar, _ = self._bar(size)
            ys = [0.0] if count == 1 else _linspace(-y_edge, y_edge, count)
            for y in ys:
                plan.bars.append((y, z, a_bar))
                plan.bar_meta.append({"size": size, "role": role, "material": r.long_bar_material})
        if not plan.bars:
            raise ConversionError("beam has no longitudinal bars")
        plan.notes.append("beam: whole section unconfined concrete (no stirrup confinement path yet)")

    def _layout_tee_beam(self, plan, sec, r):
        try:
            g = tee_geometry_from_dict(sec)
        except ValueError as exc:
            raise ConversionError(str(exc)) from exc

        h = g["h"]
        tf = g["t_flange"]
        bw = g["b_web"]
        bl = g["b_left"]
        br = g["b_right"]
        yc = g["y_c"]
        zc = g["z_c"]

        # Non-overlapping rectangular concrete patches centered at the gross centroid (yc, zc)
        plan.patches.append({
            "kind": "rect",
            "role": "cover",
            "geom": (-0.5 * bw - yc, -zc, 0.5 * bw - yc, h - zc),
        })
        if bl > 0.0:
            plan.patches.append({
                "kind": "rect",
                "role": "cover",
                "geom": (-0.5 * bw - bl - yc, h - tf - zc, -0.5 * bw - yc, h - zc),
            })
        if br > 0.0:
            plan.patches.append({
                "kind": "rect",
                "role": "cover",
                "geom": (0.5 * bw - yc, h - tf - zc, 0.5 * bw + br - yc, h - zc),
            })

        y_web_lo = -0.5 * bw + r.cover_side - yc
        y_web_hi = 0.5 * bw - r.cover_side - yc
        if (r.top_bar_count > 1 or r.bottom_bar_count > 1) and y_web_hi < y_web_lo:
            raise ConversionError("cover_side leaves no room for beam web bars")

        for count, size, z_ref, role in (
            (r.top_bar_count, r.top_bar_size, h - r.cover_top, "beam_top"),
            (r.bottom_bar_count, r.bottom_bar_size, r.cover_bottom, "beam_bottom"),
        ):
            if count <= 0:
                continue
            if not (0.0 < z_ref < h):
                raise ConversionError(f"beam cover places {role} bars outside section depth")
            a_bar, _ = self._bar(size)
            ys = [-yc] if count == 1 else _linspace(y_web_lo, y_web_hi, count)
            for y in ys:
                plan.bars.append((y, z_ref - zc, a_bar))
                plan.bar_meta.append({"size": size, "role": role, "material": r.long_bar_material})

        c_slab_top = r.cover_top if r.slab_cover_top is None else r.slab_cover_top
        c_slab_bot = min(r.cover_top, 0.5 * tf) if r.slab_cover_bottom is None else r.slab_cover_bottom

        wings = []
        if bl > 0.0:
            wings.append(("L", -0.5 * bw - bl, -0.5 * bw, bl))
        if br > 0.0:
            wings.append(("R", 0.5 * bw, 0.5 * bw + br, br))

        def _wing_ys(count):
            if not wings:
                raise ConversionError("slab flange bars require positive flange overhang (b_flange > b_web)")
            intervals = []
            for _side, w_lo, w_hi, w_len in wings:
                margin = min(r.cover_side, 0.25 * w_len)
                intervals.append((w_lo + margin, w_hi - margin, w_len))
            if len(intervals) == 1:
                lo, hi, _ = intervals[0]
                ys_ref = [0.5 * (lo + hi)] if count == 1 else _linspace(lo, hi, count)
            else:
                (lo_l, hi_l, len_l), (lo_r, hi_r, len_r) = intervals
                if count == 1:
                    lo, hi = (lo_r, hi_r) if len_r >= len_l else (lo_l, hi_l)
                    ys_ref = [0.5 * (lo + hi)]
                else:
                    n_l = round(count * len_l / (len_l + len_r))
                    n_l = max(1, min(count - 1, n_l))
                    n_r = count - n_l
                    ys_l = [0.5 * (lo_l + hi_l)] if n_l == 1 else _linspace(lo_l, hi_l, n_l)
                    ys_r = [0.5 * (lo_r + hi_r)] if n_r == 1 else _linspace(lo_r, hi_r, n_r)
                    ys_ref = ys_l + ys_r
            return [y_ref - yc for y_ref in ys_ref]

        slab_mat_name = r.slab_bar_material or r.long_bar_material
        for count, size, z_ref, role in (
            (r.slab_top_bar_count, r.slab_top_bar_size, h - c_slab_top, "slab_top"),
            (r.slab_bottom_bar_count, r.slab_bottom_bar_size, h - tf + c_slab_bot, "slab_bottom"),
        ):
            if count <= 0:
                continue
            if not (h - tf < z_ref < h):
                raise ConversionError(f"slab cover places {role} bars outside flange thickness")
            a_bar, _ = self._bar(size)
            for y in _wing_ys(count):
                plan.slab_bars.add(len(plan.bars))
                plan.bars.append((y, z_ref - zc, a_bar))
                plan.bar_meta.append({"size": size, "role": role, "material": slab_mat_name})

        if not plan.bars:
            raise ConversionError("beam has no longitudinal bars")
        plan.notes.append("T/L beam: unconfined web and flange concrete patches (centroid-centered)")

    def describe(self, plan, local_axes=None):
        if plan is None:
            return "(not converted)"
        lines = [f"section {plan.name}: {plan.shape} {plan.design}, {len(plan.bars)} bars, "
                 f"As={sum(b[2] for b in plan.bars) * 1e4:.2f} cm2"]
        for role in ("core", "cover"):
            c = plan.concrete.get(role)
            if c:
                p = c["params"]
                lines.append(f"  {role:5s} {p.get('os_model', 'Concrete04')} "
                             f"[{p.get('confinement_model', 'Mander')}]  "
                             f"fpc={p['fpc']/1e6:.2f} MPa  ec0={p['epsc0']:.5f}  "
                             f"ecu={p['epscu']:.5f}  ft={p['fct']/1e6:.2f} MPa  et={p['et']:.5f}"
                             + ("  [PathIndependent]" if c["wrap"] else ""))
        rp = plan.rebar["params"]
        if rp.get("fu_missing"):
            lines.append(f"  rebar {rp['os_model']} -> ElasticPP: fu missing, exact +/-fy plateau; Esh=0, b=0")
        else:
            lines.append(f"  rebar {rp.get('os_model','ReinforcingSteel')} fy={rp['fy']/1e6:.0f} fu={rp['fu']/1e6:.0f} MPa "
                     f"Esh={rp['Esh']/1e9:.2f} GPa esh={rp['esh']:.4f} eu={rp['eu']:.4f}  "
                     f"(hardening fit err {rp['fit_err_rel']*100:.1f}% of fu-fy, {rp['model']})")
        if plan.slab_rebar:
            sp = plan.slab_rebar["params"]
            lines.append(
                f"  slab rebar {sp.get('os_model', 'ReinforcingSteel')} "
                f"fy={sp['fy']/1e6:.0f} fu={sp['fu']/1e6:.0f} MPa"
            )
        lines += [f"  note: {n}" for n in plan.notes]
        if self.fiber_mesh_mode == "uniaxial":
            mesh = self.mesh_summary(plan, local_axes)
            lines.append(f"  mesh: {mesh['concrete_count']} concrete fibers "
                         f"(grid: {mesh['default_concrete_count']}), {mesh['fiber_count']} total")
            lines.append(f"  mesh policy: {mesh['policy']['reason']}")
            for patch in mesh["patches"]:
                counts = (f"{patch['ny']} x {patch['nz']}" if patch['kind'] == 'rect'
                          else f"32 x {patch['nrad']}")
                lines.append(f"  {patch['role']} patch: {counts}, bounds={patch['geom']}")
        return "\n".join(lines)

    @staticmethod
    def _to_os(y, z):
        """OpenCivil section (y=local2, z=local3) -> OpenSees fiber (y_os, z_os)."""
        return -z, y

    def _new(self, which):
        tag = getattr(self, f"_next_{which}")
        setattr(self, f"_next_{which}", tag + 1)
        return tag

    def _emit_material(self, spec):
        if spec["key"] in self._mat_cache:
            return self._mat_cache[spec["key"]]
        ops, p = self.ops, spec["params"]
        tag = self._new("mat")
        if spec["kind"] == "Concrete04":
            ctx = {k: p[k] for k in ("fpc", "epsc0", "epscu", "Ec", "fct", "et")}
            if "eps20" in p:
                ctx["eps20"] = p["eps20"]
            if "envelope_points" in p:
                ctx["envelope_points"] = p["envelope_points"]
            out = osm.emit_material(ops, "concrete", p.get("os_model", "Concrete04"), tag, ctx, p.get("user"))
        else:
            out = osm.emit_material(ops, "steel", p.get("os_model", "ReinforcingSteel"), tag, p, p.get("user"),
                                    rupture=p.get("rupture", False), next_tag=lambda: self._new("mat"))
        tag = out
        if spec["wrap"]:
            inner, tag = tag, self._new("mat")
            ops.uniaxialMaterial("PathIndependent", tag, inner)
        self._mat_cache[spec["key"]] = tag
        return tag

    def _ndiv(self, length, size, minimum=1):
        return max(minimum, int(round(length / size)))

    def mesh_summary(self, plan, local_axes=None):
        """Plan exact patch counts/bounds without emitting or changing the model."""
        if isinstance(plan, str):
            plan = self.plan_section(plan)
        if plan is None:
            return None
        policy = {"mode": "grid", "plane": None, "bending_depth": None,
                  "transverse_axis": None, "transverse_count": None,
                  "reason": "Existing 2D grid discretization."}
        if self.fiber_mesh_mode == "uniaxial" and plan.shape in ("rect", "tee"):
            policy = resolve_mesh_policy((self.d.get("info") or {}).get("active_dofs"),
                                         local_axes, self.strip_bending_depth)
        elif self.fiber_mesh_mode == "uniaxial":
            policy["reason"] = "Uniaxial strips apply to rectangular and T/L flanged sections only; existing mesh retained."
        size = max(self._extent(plan)) / self.fiber_size_ratio
        patches, count, default_count = [], 0, 0
        for patch in plan.patches:
            item = {"kind": patch["kind"], "role": patch["role"]}
            if patch["kind"] == "rect":
                y0, z0, y1, z1 = patch["geom"]
                (ya, za), (yb, zb) = self._to_os(y0, z0), self._to_os(y1, z1)
                ylo, yhi, zlo, zhi = min(ya, yb), max(ya, yb), min(za, zb), max(za, zb)
                thin = 2 if patch["role"] == "cover" and plan.design == "column" else 1
                ny = self._ndiv(yhi - ylo, size, thin if (yhi - ylo) < (zhi - zlo) else 1)
                nz = self._ndiv(zhi - zlo, size, thin if (zhi - zlo) < (yhi - ylo) else 1)
                item.update(geom=[ylo, zlo, yhi, zhi], existing_ny=ny, existing_nz=nz)
                default_count += ny * nz
                if policy["mode"] == "uniaxial":
                    # local2 -> OS z; local3 -> OS y. Keep the depth's exact
                    # legacy subdivision, including thin cover minima.
                    transverse = nz if policy["transverse_axis"] == "local2" else ny
                    reduced = min(transverse, policy["transverse_count"])
                    # Covers retain their existing off-centre partition and are
                    # never increased. A centred core/whole beam needs two
                    # centroids in 3D even when the legacy mesh was very coarse.
                    if policy["transverse_count"] == 2 and (patch["role"] == "core" or plan.design == "beam"):
                        reduced = max(2, reduced)
                    if policy["transverse_axis"] == "local2":
                        nz = reduced
                    else:
                        ny = reduced
                    if policy["transverse_count"] == 2 and (patch["role"] == "core" or plan.design == "beam"):
                        # Coarse input ratios must not leave the other active
                        # 3D bending axis with zero concrete centroid inertia.
                        ny, nz = max(2, ny), max(2, nz)
                item.update(ny=ny, nz=nz)
                count += ny * nz
            else:
                r_in, r_out = patch["geom"]
                nrad = self._ndiv(r_out - r_in, size, 2 if patch["role"] == "cover" else 4)
                item.update(geom=[r_in, r_out], ncirc=32, nrad=nrad)
                count += 32 * nrad
                default_count += 32 * nrad
            patches.append(item)
        caps = len(getattr(plan, "cap_cells", []))
        if (policy["mode"] == "uniaxial" and policy["transverse_count"] == 2
                and any(patch["kind"] == "rect" and
                        (patch["role"] == "core" or plan.design == "beam") and
                        ((policy["bending_depth"] == "local3" and patch["existing_ny"] < 2) or
                         (policy["bending_depth"] == "local2" and patch["existing_nz"] < 2))
                        for patch in patches)):
            policy["reason"] += " Coarse bending-depth subdivision raised to 2 in the centered concrete patch to retain inertia about both active axes."
        return {"policy": policy, "patches": patches, "concrete_count": count + caps,
                "default_concrete_count": default_count + caps,
                "fiber_count": count + caps + len(plan.bars)}

    def _mesh_key(self, sec_name, mesh):
        if self.fiber_mesh_mode != "uniaxial" or self.sections[sec_name].get("type") not in ("rectangular", "tee"):
            return sec_name
        policy = mesh["policy"]
        return (sec_name, policy["mode"], policy["plane"], policy["bending_depth"],
                policy["transverse_count"], tuple((p["ny"], p["nz"]) for p in mesh["patches"]))

    def _mesh_warning(self, sec_name, mesh):
        if self.fiber_mesh_mode == "uniaxial" and self.sections[sec_name].get("type") in ("rectangular", "tee"):
            policy = mesh["policy"]
            if policy["transverse_count"] != 1:
                self._warn(f"section '{sec_name}': {policy['reason']}")

    def _emit_patches(self, mesh, mat_tag):
        for patch in mesh["patches"]:
            role_tag = mat_tag["core"] if (patch["role"] == "core" and "core" in mat_tag) else mat_tag["cover"]
            if patch["kind"] == "rect":
                self.ops.patch("rect", role_tag, patch["ny"], patch["nz"], *patch["geom"])
            else:
                r_in, r_out = patch["geom"]
                self.ops.patch("circ", role_tag, 32, patch["nrad"], 0.0, 0.0, r_in, r_out, 0.0, 360.0)

    def built_for_element(self, ele_tag):
        return self._element_sections.get(ele_tag)

    def fiber_cells_for_built(self, info):
        """Concrete cells in OpenSees rect-patch order, including singleton covers."""
        cells = []
        for patch in info["mesh"]["patches"]:
            if patch["kind"] != "rect":
                return []
            ylo, zlo, yhi, zhi = patch["geom"]
            dy, dz = (yhi - ylo) / patch["ny"], (zhi - zlo) / patch["nz"]
            for j in range(patch["nz"]):
                for i in range(patch["ny"]):
                    ya, za = ylo + i * dy, zlo + j * dz
                    cells.append({"y": ya + dy / 2., "z": za + dz / 2., "area": dy * dz,
                                  "role": patch["role"],
                                  "polygon": [[ya, za], [ya+dy, za], [ya+dy, za+dz], [ya, za+dz]]})
        return cells

    def preview_section(self, sec_name, local_axes=None):
        """Exact planned fiber geometry for the map; never emit solver commands.

        Preview material keys identify regions, not OpenSees numerical tags.
        Circular annular-sector centroids follow OpenSees CircPatch; polygon
        arcs are tessellated only for drawing.
        """
        plan = self.plan_section(sec_name)
        if plan is None:
            return None
        mesh = self.mesh_summary(plan, local_axes)
        source = self.sections[sec_name]
        fibers = []
        if plan.shape in ("rect", "tee"):
            fibers = self.fiber_cells_for_built({"mesh": mesh})
        else:
            for patch in mesh["patches"]:
                r0, r1 = patch["geom"]
                radial_step = (r1 - r0) / patch["nrad"]
                delta = 2 * math.pi / patch["ncirc"]
                for j in range(patch["nrad"]):
                    inner, outer = r0 + j * radial_step, r0 + (j + 1) * radial_step
                    for i in range(patch["ncirc"]):
                        theta = (i + .5) * delta
                        steps = max(8, int(math.ceil(delta / (math.pi / 128))))
                        angles = [i * delta + k * delta / steps for k in range(steps + 1)]
                        area = delta * (outer * outer - inner * inner) / 2.
                        radius = (4 * math.sin(delta / 2) * (outer**3 - inner**3)
                                  / (3 * delta * (outer**2 - inner**2)))
                        polygon = ([[outer * math.cos(a), outer * math.sin(a)] for a in angles]
                                   + ([[inner * math.cos(a), inner * math.sin(a)] for a in reversed(angles)]
                                      if inner else [[0., 0.]]))
                        fibers.append({"y": radius * math.cos(theta), "z": radius * math.sin(theta),
                                       "area": area, "polygon": polygon, "role": patch["role"]})
            for cell in getattr(plan, "cap_cells", []):
                y, z = self._to_os(cell["y"], cell["z"])
                fibers.append({"y": y, "z": z, "area": cell["area"], "role": "cover",
                               "polygon": [list(self._to_os(a, b)) for a, b in cell["polygon"]]})
        for fiber in fibers:
            role = fiber["role"]
            fiber.update(kind="Core concrete" if role == "core" else "Cover concrete",
                         material_tag=role,
                         material_name=f"{source['mat_name']} ({role})")
        reinforcement = source.get("reinforcement") or {}
        rebars = []
        bar_meta = getattr(plan, "bar_meta", ())
        for i, (y, z, area) in enumerate(plan.bars):
            intermediate = i in plan.intermediate_bars
            slab_bar = i in getattr(plan, "slab_bars", ())
            if i < len(bar_meta):
                bar = bar_meta[i].get("size")
            else:
                field = ("top_bar_size" if i < reinforcement.get("top_bar_count", 0) else "bottom_bar_size") if plan.design == "beam" else "long_bar_size"
                if intermediate and reinforcement.get("intermediate_bar_size"):
                    field = "intermediate_bar_size"
                bar = reinforcement.get(field)
            dia = (self.dia[bar] if bar in self.dia and bar in self.area
                   and math.isclose(area, self.area[bar], rel_tol=1e-12)
                   else math.sqrt(4 * area / math.pi))
            rebars.append([y, z, dia])
            y_os, z_os = self._to_os(y, z)
            if slab_bar and getattr(plan, "slab_rebar", None):
                mtag = "rebar-slab"
                mname = reinforcement.get("slab_bar_material") or reinforcement.get("long_bar_material", "Rebar")
            elif intermediate:
                mtag = "rebar-intermediate"
                mname = reinforcement.get("intermediate_bar_material") or reinforcement.get("long_bar_material", "Rebar")
            else:
                mtag = "rebar"
                mname = reinforcement.get("long_bar_material", "Rebar")
            fibers.append({"y": y_os, "z": z_os, "area": area, "kind": "Rebar",
                           "role": "rebar", "material_tag": mtag,
                           "material_name": mname})
        if plan.shape == "rect":
            b, h = source["b"], source["h"]
            outline = [[-b/2, -h/2], [b/2, -h/2], [b/2, h/2], [-b/2, h/2]]
        elif plan.shape == "tee":
            outline = tee_geometry_from_dict(source)["outline"]
        elif plan.shape == "oct":
            from core.octagonal_geometry import octagon_vertices
            outline = [list(point) for point in octagon_vertices(source["d"])]
        else:
            radius = source["d"] / 2
            outline = [[radius * math.cos(i * math.pi / 48), radius * math.sin(i * math.pi / 48)]
                       for i in range(96)]
        from core.reinforcement_geometry import section_tie_geometry
        context = (plan.concrete.get("core") or plan.concrete.get("cover") or {}).get("params") or {}
        return {"section_name": sec_name, "fibers": fibers, "fiber_mesh": mesh,
                "reinforcement_geometry": {
                    "outline": outline, "rebars": rebars,
                    "ties": section_tie_geometry(source, reinforcement, self.dia),
                    "confinement_model": context.get("confinement_model", ""),
                    "concrete_model": context.get("os_model", "")}}

    def build_section(self, sec_name, local_axes=None):
        """Emit materials + fiber section + aggregator + integration. Returns dict or None."""
        if self.fiber_mesh_mode == "grid" and sec_name in self._built:
            cached = self._built[sec_name]
            if cached is None or cached["mesh"]["policy"]["mode"] == "grid":
                return cached
        plan = self.plan_section(sec_name)
        if plan is None:
            self._built[sec_name] = None
            return None
        mesh = self.mesh_summary(plan, local_axes)
        self._mesh_warning(sec_name, mesh)
        key = self._mesh_key(sec_name, mesh)
        if key in self._built_variants:
            return self._built_variants[key]
        ops = self.ops
        mat_tag = {role: self._emit_material(spec) for role, spec in plan.concrete.items() if spec}
        steel_tag = self._emit_material(plan.rebar)
        intermediate_tag = self._emit_material(plan.intermediate_rebar) if plan.intermediate_bars else steel_tag
        slab_tag = self._emit_material(plan.slab_rebar) if (plan.slab_bars and plan.slab_rebar) else steel_tag

        fiber_tag, agg_tag, int_tag = self._new("sec"), self._new("sec"), self._new("int")
        ops.section("Fiber", fiber_tag, "-GJ", plan.G * plan.J)

        self._emit_patches(mesh, mat_tag)
        for cell in getattr(plan, "cap_cells", []):
            y_os, z_os = self._to_os(cell["y"], cell["z"])
            ops.fiber(y_os, z_os, cell["area"], mat_tag["cover"])
        for i, (y, z, a) in enumerate(plan.bars):
            y_os, z_os = self._to_os(y, z)
            bar_tag = (slab_tag if i in plan.slab_bars
                       else intermediate_tag if i in plan.intermediate_bars
                       else steel_tag)
            ops.fiber(y_os, z_os, a, bar_tag)

        vy, vz = self._new("mat"), self._new("mat")
        ops.uniaxialMaterial("Elastic", vy, plan.G * plan.As3)
        ops.uniaxialMaterial("Elastic", vz, plan.G * plan.As2)
        ops.section("Aggregator", agg_tag, vy, "Vy", vz, "Vz", "-section", fiber_tag)
        command = ["Lobatto", int_tag, agg_tag, self.n_int_pts]
        ops.beamIntegration(*command)

        info = {"section_tag": agg_tag, "fiber_tag": fiber_tag, "steel_tag": steel_tag, "concrete_tags": mat_tag,
                "int_tag": int_tag, "integration_command": command, "plan": plan}
        if plan.intermediate_bars:
            info["intermediate_steel_tag"] = intermediate_tag
        if plan.slab_bars and plan.slab_rebar:
            info["slab_steel_tag"] = slab_tag
        info["mesh"] = mesh
        self._built_variants[key] = info
        self._built.setdefault(sec_name, info)
        return info

    @staticmethod
    def _extent(plan):
        xs = []
        y0s, y1s, z0s, z1s = [], [], [], []
        for p in plan.patches:
            g = p["geom"]
            if p["kind"] == "rect":
                y0s.append(min(g[0], g[2]))
                y1s.append(max(g[0], g[2]))
                z0s.append(min(g[1], g[3]))
                z1s.append(max(g[1], g[3]))
            else:
                xs.append(abs(g[1]) * 2)
        if y0s:
            xs += [max(y1s) - min(y0s), max(z1s) - min(z0s)]
        return xs or [1.0]

    def _slip_scaled_spec(self, role, spec, lsp):
        """Member concrete re-expressed for the UNIT-GAUGE slip section ("scaled" mode).

        Real strain over the strain-penetration length Lsp is eps = delta/Lsp, but the zero-length section
        reports eps_u = delta/1 m = eps*Lsp.  So the same physical stress-strain law is, in unit-gauge strain:
            strains (epsc0, epscu, et, epsU)  ->  x Lsp
            moduli  (Ec, Ets)                 ->  / Lsp
            stresses and dimensionless shape parameters unchanged.
        The concrete then peaks / crushes at the REAL strains, so it neither crushes at ~0.7% drift ("full")
        nor needs a stiff elastic stand-in ("stiff").  User overrides of strain-like / modulus-like parameters
        are scaled too (epsU, et -> x Lsp ; Ets -> / Lsp)."""
        p = dict(spec["params"])
        for k in ("epsc0", "epscu", "et"):
            p[k] = float(p[k]) * lsp
        if "eps20" in p:
            p["eps20"] = float(p["eps20"]) * lsp
        if "envelope_points" in p:
            p["envelope_points"] = [(strain * lsp, stress) for strain, stress in p["envelope_points"]]
        p["Ec"] = float(p["Ec"]) / lsp
        user = dict(p.get("user") or {})
        for k in ("epsU", "et"):
            if user.get(k) not in (None, ""):
                user[k] = float(user[k]) * lsp
        if user.get("Ets") not in (None, ""):
            user["Ets"] = float(user["Ets"]) / lsp
        p["user"] = user
        return {"key": ("slip-conc", role, spec["key"], round(lsp, 6)), "kind": spec["kind"], "params": p,
                "wrap": spec["wrap"]}

    def build_slip_section(self, sec_name, local_axes=None):
        """
        Zero-length fiber section for a zeroLengthSection at a fixed end: same fiber layout
        as the member section. Zero-stress bars preserve its fiber centroid.
        add_slip_spring places the active native bond bars in parallel via unit gauges.
        With a zero-length element the section 'strain' is the relative displacement, so a bar
        fibre's strain IS its slip and curvature IS the fixed-end rotation.  Returns the aggregator
        tag, or None if the section isn't convertible / has no slip data.
        """
        plan = self.plan_section(sec_name)
        if plan is not None and (plan.rebar["params"].get("fu_missing")
                                 or (plan.intermediate_bars and plan.intermediate_slip is None)):
            raise MissingUltimateStrengthError(f"section '{sec_name}': bar slip unavailable: longitudinal fu is missing")
        if plan is None or plan.slip is None:
            return None
        mesh = self.mesh_summary(plan, local_axes)
        self._mesh_warning(sec_name, mesh)
        key = ("slip", self._mesh_key(sec_name, mesh))
        if key in self._built_variants:
            return self._built_variants[key]
        ops = self.ops
        if self.slip_concrete == "full":
            mat_tag = {role: self._emit_material(spec) for role, spec in plan.concrete.items() if spec}
        elif self.slip_concrete == "scaled":
            lsp = max(0.022 * plan.slip["fy"] * 1e-6 * plan.slip["db"], 1e-3)                            
            mat_tag = {role: self._emit_material(self._slip_scaled_spec(role, spec, lsp))
                       for role, spec in plan.concrete.items() if spec}
        else:
            ec = float(plan.concrete["cover"]["params"]["Ec"])
            lsp = max(0.022 * plan.slip["fy"] * 1e-6 * plan.slip["db"], 1e-3)
            # Bearing against the adjoining block is short and stiff in
            # compression. ENT leaves the opening face to the bond bars.
            bearing_length = max(0.05 * lsp, 5e-3)
            ent = self._new("mat")
            ops.uniaxialMaterial("ENT", ent, ec / bearing_length)
            mat_tag = {"cover": ent, "core": ent}
        # Zero-stress placeholders preserve the full section centroid; the
        # native bond bars act in parallel through their own unit gauges.
        bond = self._new("mat")
        ops.uniaxialMaterial("Elastic", bond, 0.)
        fiber_tag, agg_tag = self._new("sec"), self._new("sec")
        # The spring receives relative translations and rotations directly.
        # Convert member rigidities to thin joint spring stiffnesses; keeping
        # them in the section avoids chained constraints on the bond bar links.
        h_joint = 1e-3  # m
        ops.section("Fiber", fiber_tag, "-GJ", plan.G * plan.J / h_joint)
        self._emit_patches(mesh, mat_tag)
        for cell in getattr(plan, "cap_cells", []):
            y_os, z_os = self._to_os(cell["y"], cell["z"])
            ops.fiber(y_os, z_os, cell["area"], mat_tag["cover"])
        for (y, z, a) in plan.bars:
            y_os, z_os = self._to_os(y, z)
            ops.fiber(y_os, z_os, a, bond)
        vy, vz = self._new("mat"), self._new("mat")
        ops.uniaxialMaterial("Elastic", vy, plan.G * plan.As3 / h_joint)
        ops.uniaxialMaterial("Elastic", vz, plan.G * plan.As2 / h_joint)
        ops.section("Aggregator", agg_tag, vy, "Vy", vz, "Vz", "-section", fiber_tag)
        self._built_variants[key] = agg_tag
        self._built.setdefault(("slip", sec_name), agg_tag)
        return agg_tag

    def add_slip_spring(self, conv, ele_tag, ni, nj, sec_name, local_axes, assignment):
        from core.opensees_port.os_bond import interface
        tag = self.build_slip_section(sec_name, local_axes)
        if tag is None:
            raise ValueError("bar slip needs a convertible longitudinal bar section")
        x, _, z = local_axes
        self.ops.element("zeroLengthSection",ele_tag,ni,nj,tag,"-orient",*x,*(-v for v in z))
        return interface(conv,self,ni,nj,sec_name,local_axes,assignment,ele_tag)

    SHEAR_REQUIRED = ("shear_stiffness", "alpha", "pinchX", "pinchY", "damage1", "damage2", "beta", "e3_mult")

    def derive_shear_spring(self, sec_name, L, N=0.0):
        """AUTO values for k0 and Vy, from the section/material/geometry only (nothing fitted to any test):
          k0 = G*As/L                                   uncracked shear stiffness of the member (N/m)
          Vy = Vc + Vs  (ACI 318-19 nominal shear strength, SI):
               Vc = 0.17*(1 + N/(14*Ag))*sqrt(f'c[MPa])*bw*d   [N, mm],   Vs = Av*fyt*d/s
        N = axial compression (N), passed from the UI/load case (0 if unknown -> warning).
        Code nominal strength is a design (lower-bound) value, so the UI must let the user override or scale it."""
        plan = self.plan_section(sec_name)
        sec = self.sections[sec_name]; r = ReinforcementData.from_dict(sec.get("reinforcement"))
        conc = self._material(sec["mat_name"], "concrete"); tie = self._material(r.tie_bar_material, "tie rebar")
        if sec.get("type") not in ("rectangular", "tee"):
            raise ConversionError(f"section '{sec_name}': auto shear derivation implemented for rectangular and T/L sections only")
        b = sec["b_web"] if sec.get("type") == "tee" else sec["b"]
        h = sec["h"]
        bar_id = (r.long_bar_size if r.design_type == "column"
                  else (r.long_bar_size or r.bottom_bar_size or r.top_bar_size
                        or r.slab_top_bar_size or r.slab_bottom_bar_size))
        td = self.dia[r.tie_bar_size]; db = self.dia[bar_id]
        cover = r.cover_bottom if r.design_type == "beam" else rectangular_covers(r)[1]
        d = h - cover - td - 0.5 * db
        Ag = float(sec.get("properties", {}).get("A", b * h)) if sec.get("type") == "tee" else b * h
        fc = float(conc["fy"]) / 1e6
        legs = max(int(r.num_ties_3dir), int(r.num_ties_2dir), 2)
        Av = legs * self.area[r.tie_bar_size]; fyt = float(tie["fy"])
                                                           
        Vc = 0.17 * (1.0 + N / (14.0 * Ag * 1e6)) * math.sqrt(fc) * (b * 1e3) * (d * 1e3)             
        Vs = Av * fyt * d / r.tie_spacing if r.tie_spacing > 0 else 0.0
        if N == 0.0:
            self._warn(f"section '{sec_name}': shear spring auto-Vy assumes N=0; pass axial load N in shear_spring")
        k_unc = plan.G * plan.As2 / L
                                                                                                                                     
        Es = float(tie.get("E", 2.0e11))
        k_cr = min(Av * Es * d / (2.0 * r.tie_spacing * L), k_unc) if r.tie_spacing > 0 else k_unc
        return {"k0": k_unc, "k_cr": k_cr, "Vcr": Vc, "Vy": Vc + Vs, "Vc": Vc, "Vs": Vs}

    def shear_spring_params(self, sec_name, L):
        q = dict(self.shear_spring or {})
        missing = [k for k in self.SHEAR_REQUIRED if k not in q]
        if missing:
            raise ConversionError("shear_spring is missing UI-supplied parameters: " + ", ".join(missing))
        auto = self.derive_shear_spring(sec_name, L, float(q.get("N", 0.0)))
        sk, sv = float(q.get("k0_scale", 1.0)), float(q.get("Vy_scale", 1.0))
        q["k_unc"] = auto["k0"] * sk
        q["k_cr"] = (auto["k_cr"] if q["shear_stiffness"] == "cracked" else auto["k0"]) * sk
        q["Vy"] = auto["Vy"] * sv
        q["Vcr"] = min(auto["Vcr"] * sv, 0.999 * q["Vy"])
        q["_auto"] = auto
        return q

    def build_shear_material(self, sec_name, L):
        """Hysteretic (pinched, symmetric) lateral force-deformation material for the in-series shear/slip spring."""
        key = ("shear", sec_name, round(L, 9))
        if key in self._built:
            return self._built[key]
        q = self.shear_spring_params(sec_name, L)
                                                                                                       
        e1, s1 = q["Vcr"] / q["k_unc"], q["Vcr"]
        e2 = e1 + (q["Vy"] - q["Vcr"]) / q["k_cr"]; s2 = q["Vy"]
        e3 = q["e3_mult"] * e2
        s3 = s2 + q["alpha"] * q["k_cr"] * (e3 - e2)
        tag = self._new("mat")
        self.ops.uniaxialMaterial("Hysteretic", tag, s1, e1, s2, e2, s3, e3, -s1, -e1, -s2, -e2, -s3, -e3,
                                  q["pinchX"], q["pinchY"], q["damage1"], q["damage2"], q["beta"])
        if getattr(self, "_shear_rigid", None) is None:
            self._shear_rigid = self._new("mat")
            self.ops.uniaxialMaterial("Elastic", self._shear_rigid, 1.0e12)
        self._built[key] = tag
        return tag

    def add_shear_spring(self, ele_tag, node_a, node_b, sec_name, L, orient):
        """zeroLength between coincident nodes: pinched Hysteretic in local y and z (shear), rigid in axial and rotations,
        orient as add_slip_spring.  Series with the fibre member -> total drift = flexure + spring."""
        if not self.shear_spring:
            return False
        m = self.build_shear_material(sec_name, L); r = self._shear_rigid
        self.ops.element("zeroLength", ele_tag, node_a, node_b, "-mat", r, m, m, r, r, r,
                         "-dir", 1, 2, 3, 4, 5, 6, "-orient", *orient)
        return True

    def _direct_frame(self, tag, ni, nj, transf, sec, axes, rule, lengths):
        from core.opensees_port.os_integration import emit
        L=math.dist(self.ops.nodeCoord(ni),self.ops.nodeCoord(nj))
        receipt=dict(member=tag,element=tag,member_nodes=[ni,nj],segment_nodes=[ni,nj],
                     segment_length_m=L,requested_rule=rule,emitted_rule=rule,hinge_lengths_m=lengths)
        return emit(self,tag,ni,nj,transf,sec,axes,receipt,2)

    def add_element(self, ele_tag, node_i, node_j, transf_tag, sec_name, local_axes=None):
        return self._direct_frame(ele_tag,node_i,node_j,transf_tag,sec_name,local_axes,"Lobatto",[0.,0.])

    def add_hinge_element(self, ele_tag,node_i,node_j,transf_tag,sec_name,length,lp_i=None,lp_j=None,local_axes=None):
        plan=self.plan_section(sec_name)
        if plan is None:return False
        default=hinge_length(length,plan.slip["fy"],plan.slip["fu"]) if plan.slip else .08*length
        if plan.slip and getattr(self,"hinge_add_sp",False):default+=.022*plan.slip["fy"]/1.e6*plan.slip["db"]
        lengths=[default if v is None else v for v in (lp_i,lp_j)]
        ok=self._direct_frame(ele_tag,node_i,node_j,transf_tag,sec_name,local_axes,"HingeRadau",lengths)
        if ok:self.hinge_lengths[ele_tag]=tuple(lengths)
        return ok

def main(path):
    import json
    with open(path, "r") as f:
        data = json.load(f)
    b = NonlinearSectionBuilder(data, ops=None)
    for name, sec in b.sections.items():
        if sec.get("reinforcement"):
            print(b.describe(b.plan_section(name)))
    if b.warnings:
        print("\nWarnings:")
        for w in b.warnings:
            print(" -", w)

if __name__ == "__main__":
    import sys
    main(sys.argv[1])
