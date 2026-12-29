from dataclasses import dataclass, field
import copy
import math

@dataclass
class MaterialDamping:
    """
    Material-level damping definition (Modal + Rayleigh Proportional).
    modal_ratio is a plain damping ratio (0-1). The mass/stiffness
    coefficients are in SI base: visc/hyst_mass_coeff in 1/sec,
    visc/hyst_stiff_coeff in sec.
    """
    modal_ratio: float = 0.0

    visc_mass_coeff: float = 0.0
    visc_stiff_coeff: float = 0.0

    hyst_mass_coeff: float = 0.0
    hyst_stiff_coeff: float = 0.0

    def to_dict(self):
        return dict(self.__dict__)

    @staticmethod
    def from_dict(d):
        if not d:
            return None
        known = MaterialDamping.__dataclass_fields__.keys()
        clean = {k: v for k, v in d.items() if k in known}
        return MaterialDamping(**clean)

@dataclass
class ManderConfinementData:
    """
    Confinement geometry/reinforcement shared by the native Mander model and
    OpenSees confinement calculators. Two data sources: "User Defined"
    (typed in manually here) or "Frame Section Property" (source_mode ==
    "frame"), which pulls geometry and the confinement_* fields below
    from a real Section's own ReinforcementData and its assigned tie
    Rebar Material -- see ManderDataDialog._on_frame_sec_changed in
    material_dialog.py. All geometric fields are SI base (metres, Pa,
    m^2).
    """
    mander_type: str = "Unconfined"                                                                                  

    source_mode: str = "user"                                  
    frame_section_name: str = ""

    bar_size_mode: str = "size"                               
    bar_size: str = "15M"
    bar_area: float = 0.0                                                            

    num_x_legs: float = 2  # Effective steel quantity with OpenSees; native remains integer.
    x_leg_spacing: float = 0.0                                                          
    num_y_legs: float = 2
    y_leg_spacing: float = 0.0                                                          

    num_long_x: int = 0
    num_long_y: int = 0
    long_bar_size_rect: str = "30M"

    core_diameter: float = 0.0                                                  
    long_bar_mode: str = "count"                               
    num_long_bars: int = 0
    long_bar_size: str = "30M"
    total_long_area: float = 0.0                                                     

    confinement_fyh: float = 4.0e8                                             
    tie_spacing: float = 0.0                                                                     

    tie_bar_material: str = ""                                                    
    confinement_fu: float = 0.0                                                       
    confinement_E: float = 0.0                                                              
    confinement_eps_sh: float = 0.0                                                         
    confinement_eps_su: float = 0.0                                                        
    confinement_curve_model: str = "Park"                                                             

    tie_layout: str = "rect"
    rho_s_scale: float = 1.0
    # Closed hoop centerlines [x,y] in metres from core lower-left; station
    # lists index face bars (0-based). Used by independent OpenSees calculators.
    tie_paths: list = field(default_factory=list)
    tie_supported_x: list = field(default_factory=list)
    tie_supported_y: list = field(default_factory=list)
    # Used by the OpenSees frame adapter when a face has explicit bar gaps.
    long_bar_stations_local2: list[float] = field(default_factory=list)
    long_bar_stations_local3: list[float] = field(default_factory=list)
    long_bar_diameter: float = 0.0
    intermediate_bar_size: str = ""

    def to_dict(self):
        data = dict(self.__dict__)
        for key in ("long_bar_stations_local2", "long_bar_stations_local3", "long_bar_diameter", "intermediate_bar_size"):
            if not data[key]:
                del data[key]
        return data

    @staticmethod
    def from_dict(d):
        if not d:
            return None
        known = ManderConfinementData.__dataclass_fields__.keys()
        clean = {k: v for k, v in d.items() if k in known}
        return ManderConfinementData(**clean)

@dataclass
class NonlinearMaterialData:
    hysteresis_type: str = "Takeda"
                                                                             
    native_hysteresis_backup: str | None = None

    friction_angle: float = 0.0
    dilatational_angle: float = 0.0

    curve_mode: str = "Parametric"                                          
    parametric_model: str = "Mander (Exact)"

    eps_c0: float = 2.0e-3                   
    eps_cu: float = 5.0e-3                   
    
    rebar_parametric_model: str = "Park"                        
    rebar_eps_sh: float = 0.015
    rebar_eps_su: float = 0.090

    steel_eps_sh: float = 0.015
    steel_eps_su: float = 0.110
    steel_eps_rupture: float = 0.170

    final_slope_mult: float = -0.1         

    core_eps_cu_mode: str = "Mander"
    core_eps_cu_user: float = -0.035

    os_concrete_model: str = "Concrete04"
    os_confinement_model: str = "Mander"
    cm_xcrn: float = 2.3
    cm_rt: float = 1.2
    cm_xcrp: float = 10000.0

    os_steel_model: str = "ReinforcingSteel"
    os_rupture: bool = False
    os_params: dict = field(default_factory=dict)

    mander: ManderConfinementData = field(default_factory=ManderConfinementData)
    user_points: list = field(default_factory=list)

    def to_dict(self):
        d = dict(self.__dict__)
        d["mander"] = self.mander.to_dict() if self.mander else None
        d["user_points"] = [list(p) for p in self.user_points]
        d["os_params"] = dict(self.os_params or {})
        return d

    @staticmethod
    def from_dict(d):
        if not d:
            return None
        known = NonlinearMaterialData.__dataclass_fields__.keys()
        clean = {k: v for k, v in d.items() if k in known and k not in ("mander", "user_points", "os_params")}
        obj = NonlinearMaterialData(**clean)
        obj.mander = ManderConfinementData.from_dict(d.get("mander")) or ManderConfinementData()
        obj.user_points = [tuple(p) for p in d.get("user_points", [])]
        obj.os_params = dict(d.get("os_params") or {})
        return obj

@dataclass
class Material:
    """Structural Material definition."""
    name: str
    E: float                                                 
    nu: float                        
    density: float                         
    mat_type: str                        
    fy: float = 0.0                  
    fu: float = 0.0
    fye: float = 0.0                                                                                            
    fue: float = 0.0                                                     
    grade: str = ""                                                     
    nonlinear: "NonlinearMaterialData | None" = None
    damping: "MaterialDamping | None" = None
                                                                             
    derived_from: str = ""

    @property
    def G(self):
        return self.E / (2 * (1 + self.nu))

    def get_fye(self):
        """Expected yield for nonlinear analysis. Falls back to 1.1*fy (common
        default overstrength factor for Gr60 rebar) if fye was never set."""
        return self.fye if self.fye > 0.0 else self.fy * 1.1

    def get_fue(self):
        return self.fue if self.fue > 0.0 else self.fu * 1.1

@dataclass
class ReinforcementData:
    """
    Reinforcement definition attached to a Rectangular, Circular, or
    Trapezoidal frame Section. Data-only for now — no fiber generation,
    no visualization. Populated fields depend on design_type/config;
    unused fields for a given combination are simply left at default.
    """
    long_bar_material: str = ""                                           
    tie_bar_material: str = ""
    design_type: str = "column"                         
    config: str = "rectangular"                                  
    confinement_type: str = "ties"                      

    clear_cover: float = 0.0
    num_bars_3dir: int = 0                                    
    num_bars_2dir: int = 0                                    
    num_bars_circ: int = 0                                 
    long_bar_size: str = ""
    tie_bar_size: str = ""
    tie_spacing: float = 0.0
    num_ties_3dir: float = 0  # OpenSees directional equivalent steel legs.
    num_ties_2dir: float = 0

    tie_layout: str = "rect"
    rho_s_scale: float = 1.0
    # Actual closed hoop paths and supported face-bar indices, same convention
    # as ManderConfinementData; needed to resolve interlocking tie geometry.
    tie_paths: list = field(default_factory=list)
    tie_supported_x: list = field(default_factory=list)
    tie_supported_y: list = field(default_factory=list)

    cover_top: float = 0.0
    cover_bottom: float = 0.0
    cover_side: float = 0.0
    top_bar_size: str = ""
    top_bar_count: int = 0
    bottom_bar_size: str = ""
    bottom_bar_count: int = 0

    # OpenSees rectangular columns: clear_cover is measured inward along local
    # 2 (width b). An absent local-3 override shares that cover on all faces.
    # Both distances end at the OUTSIDE of the tie. Native uses clear_cover.
    clear_cover_local3: float | None = None
    # OpenSees rectangular columns: centre-to-centre gaps in metres. Each
    # list applies to both opposite faces, starting at the negative local end.
    long_bar_gaps_local2: list[float] = field(default_factory=list)
    long_bar_gaps_local3: list[float] = field(default_factory=list)
    # An empty value inherits the corner bar size or material on rectangular columns.
    intermediate_bar_size: str = ""
    intermediate_bar_material: str | None = None

    # Slab flange reinforcement (T/L beams); omitted from to_dict() when at defaults.
    slab_bar_material: str = ""
    slab_top_bar_size: str = ""
    slab_top_bar_count: int = 0
    slab_bottom_bar_size: str = ""
    slab_bottom_bar_count: int = 0
    slab_cover_top: float | None = None
    slab_cover_bottom: float | None = None

    def to_dict(self):
        data = dict(self.__dict__)
        if self.clear_cover_local3 is None:
            del data["clear_cover_local3"]
        for key in ("long_bar_gaps_local2", "long_bar_gaps_local3"):
            if data[key] == []:
                del data[key]
        for key in ("intermediate_bar_size", "intermediate_bar_material"):
            if not data[key]:
                del data[key]
        for key in ("slab_bar_material", "slab_top_bar_size", "slab_top_bar_count",
                    "slab_bottom_bar_size", "slab_bottom_bar_count"):
            if not data[key]:
                del data[key]
        for key in ("slab_cover_top", "slab_cover_bottom"):
            if data[key] is None:
                del data[key]
        return data

    @staticmethod
    def from_dict(d):
        if not d:
            return None
                                                             
        known = ReinforcementData.__dataclass_fields__.keys()
        clean = {k: v for k, v in d.items() if k in known}
        return ReinforcementData(**clean)

@dataclass
class HingeProperty:
    """
    Frame Hinge Property definition. Scope (today) is deliberately narrow:
    Fiber P-M2-M3 hinges only, fibers always generated from the assigned
    frame Section's own reinforcement/material data at analysis time
    (never a User Defined fiber layout typed in here). This class stores
    the DEFINITION only -- no fiber coordinates/areas are computed or
    cached here, since those depend on whatever section a hinge ends up
    assigned to later, and would go stale if stored eagerly.
    """
    name: str
    hinge_type: str = "Fiber P-M2-M3"                                                    
    behavior: str = "Deformation Controlled"                                                 
    fiber_option: str = "Default From Section"                                       
    hinge_length: float = 0.1
    hinge_length_relative: bool = True                                    

    fibers: list = field(default_factory=list)

    preview_section: str = ""

    cover_material: str = ""

    def to_dict(self):
        d = dict(self.__dict__)
        d["fibers"] = [dict(f) for f in self.fibers]
        return d

    @staticmethod
    def from_dict(d):
        if not d:
            return None
        known = HingeProperty.__dataclass_fields__.keys()
        clean = {k: v for k, v in d.items() if k in known and k != "fibers"}
        obj = HingeProperty(**clean)
        obj.fibers = [dict(f) for f in d.get("fibers", [])]
        return obj

def is_confined_concrete(material):
    """True if the material's Mander data is confined. Deliberately ignores
    curve_mode: fiber_section.get_material_backbone() always builds the concrete
    backbone from the Mander data, so this must agree with what the solver does."""
    nl = getattr(material, "nonlinear", None)
    if nl is None:
        return False
    mander = getattr(nl, "mander", None)
    return str(getattr(mander, "mander_type", "Unconfined")).startswith("Confined")

def build_unconfined_twin(parent_mat, name=None):
    """Exact copy of parent_mat (same f'c, E, strains, damping...) with only the
    Mander type switched to Unconfined, tagged so it can be refreshed later."""
    twin = copy.deepcopy(parent_mat)
    twin.name = name or f"{parent_mat.name}_unconfined"
    twin.derived_from = parent_mat.name
    if twin.nonlinear is not None:
        if twin.nonlinear.mander is None:
            twin.nonlinear.mander = ManderConfinementData()
        twin.nonlinear.mander.mander_type = "Unconfined"
        twin.nonlinear.mander.source_mode = "user"                                       
        twin.nonlinear.mander.frame_section_name = ""
    return twin

def derived_materials(model, parent_name):
    """Auto-generated copies of the named parent material."""
    return [m for m in model.materials.values() if getattr(m, "derived_from", "") == parent_name]

def hinge_fiber_users(model, mat_name):
    """Names of hinge properties whose stored fibers reference this material."""
    return sorted(
        hp.name for hp in getattr(model, "hinge_properties", {}).values()
        if any(f.get("material") == mat_name for f in hp.fibers)
    )

def ensure_unconfined_twin(model, parent_mat):
    """Returns (twin, status): "created", "refreshed" (an existing auto copy was
    rebuilt from the parent, keeping its name), or "existing" (a user-made
    '<parent>_unconfined' is used as-is, never overwritten).
    Raises ValueError if that user-made material still has confinement."""
    existing = derived_materials(model, parent_mat.name)
    if existing:
        name = existing[0].name                                                        
        model.add_material(build_unconfined_twin(parent_mat, name))
        return model.materials[name], "refreshed"

    name = f"{parent_mat.name}_unconfined"
    current = model.materials.get(name)
    if current is not None:
        if is_confined_concrete(current):
            raise ValueError(
                f"A material named '{name}' already exists, was not auto-generated, and "
                f"still has confinement defined, so it can't be used as the unconfined "
                f"cover. Rename or fix it, or pick a Cover material manually."
            )
        return current, "existing"

    twin = build_unconfined_twin(parent_mat, name)
    model.add_material(twin)
    return twin, "created"

def refresh_derived_twins(model, parent_name):
    """Rebuild every auto copy of parent_name from the parent's current data
    (same names, so hinge fibers keep resolving). Returns the refreshed names."""
    parent = model.materials.get(parent_name)
    if parent is None:
        return []
    names = []
    for tw in derived_materials(model, parent_name):
        model.add_material(build_unconfined_twin(parent, tw.name))
        names.append(tw.name)
    return names

def compute_rebar_positions(section, rebar_sizes):
    """
    Longitudinal rebar dot positions for a section's assigned
    ReinforcementData, as (y, z, diameter) tuples in the same generic
    horizontal/vertical local-coordinate space as get_shape_coords()
    (y = local axis 3 / horizontal, z = local axis 2 / vertical).

    Shared by the Section preview (app/dialogs/section_dialog.py, which
    has its own long-standing inline copy of this same math -- left as
    is, not routed through here) and the Hinge Property preview
    (app/dialogs/hinge_dialog.py). Keep this the single source of truth
    for any NEW caller of this geometry so the two previews can't drift
    out of sync the way the hinge fiber axes once did.

    Returns [] if the section has no reinforcement, or the reinforcement
    config doesn't match a shape this function knows how to place bars
    on (currently: rectangular columns and circular columns -- same
    scope as the existing section_dialog.py preview; trapezoidal is not
    handled here either, matching that file's current behavior).
    """
    reinf = getattr(section, "reinforcement", None)
    if reinf is None:
        return []

    def get_dia(bar_id, fallback):
        for r in rebar_sizes or []:
            if r["id"] == bar_id:
                return r.get("diameter") if isinstance(section, OctagonalSection) else r["diameter"]
        return fallback

    def _lin(lo, hi, n):
        return [0.5 * (lo + hi)] if n == 1 else [lo + (hi - lo) * i / (n - 1) for i in range(n)]

    if reinf.design_type == "beam":
        rebars = []
        if isinstance(section, RectangularSection):
            b, h = section.b, section.h
            y_lo = -b / 2 + reinf.cover_side
            y_hi = b / 2 - reinf.cover_side
            for count, size, z in (
                (reinf.top_bar_count, reinf.top_bar_size, h / 2 - reinf.cover_top),
                (reinf.bottom_bar_count, reinf.bottom_bar_size, -(h / 2 - reinf.cover_bottom)),
            ):
                if count > 0 and y_hi >= y_lo:
                    dia = get_dia(size, 0.016)
                    for y in ([0.0] if count == 1 else _lin(y_lo, y_hi, count)):
                        rebars.append((y, z, dia))
            return rebars

        if isinstance(section, TeeSection):
            try:
                g = tee_geometry(section.h, section.b_flange, section.t_flange, section.b_web, section.flange_offset)
            except ValueError:
                return []
            h, tf, bw = g["h"], g["t_flange"], g["b_web"]
            bl, br, yc, zc = g["b_left"], g["b_right"], g["y_c"], g["z_c"]
            y_lo = -0.5 * bw + reinf.cover_side - yc
            y_hi = 0.5 * bw - reinf.cover_side - yc
            for count, size, z_ref in (
                (reinf.top_bar_count, reinf.top_bar_size, h - reinf.cover_top),
                (reinf.bottom_bar_count, reinf.bottom_bar_size, reinf.cover_bottom),
            ):
                if count > 0 and 0.0 < z_ref < h and (count == 1 or y_hi >= y_lo):
                    dia = get_dia(size, 0.016)
                    ys = [-yc] if count == 1 else _lin(y_lo, y_hi, count)
                    for y in ys:
                        rebars.append((y, z_ref - zc, dia))

            wings = []
            if bl > 0.0:
                wings.append((-0.5 * bw - bl, -0.5 * bw, bl))
            if br > 0.0:
                wings.append((0.5 * bw, 0.5 * bw + br, br))
            if wings:
                c_slab_top = reinf.cover_top if reinf.slab_cover_top is None else reinf.slab_cover_top
                c_slab_bot = (
                    min(reinf.cover_top, 0.5 * tf) if reinf.slab_cover_bottom is None else reinf.slab_cover_bottom
                )
                intervals = []
                for w_lo, w_hi, w_len in wings:
                    margin = min(reinf.cover_side, 0.25 * w_len)
                    intervals.append((w_lo + margin, w_hi - margin, w_len))
                for count, size, z_ref in (
                    (reinf.slab_top_bar_count, reinf.slab_top_bar_size, h - c_slab_top),
                    (reinf.slab_bottom_bar_count, reinf.slab_bottom_bar_size, h - tf + c_slab_bot),
                ):
                    if count <= 0 or not (h - tf < z_ref < h):
                        continue
                    dia = get_dia(size, 0.010)
                    if len(intervals) == 1:
                        lo, hi, _ = intervals[0]
                        ys_ref = _lin(lo, hi, count)
                    else:
                        (lo_l, hi_l, len_l), (lo_r, hi_r, len_r) = intervals
                        if count == 1:
                            lo, hi = (lo_r, hi_r) if len_r >= len_l else (lo_l, hi_l)
                            ys_ref = [0.5 * (lo + hi)]
                        else:
                            n_l = max(1, min(count - 1, round(count * len_l / (len_l + len_r))))
                            n_r = count - n_l
                            ys_ref = _lin(lo_l, hi_l, n_l) + _lin(lo_r, hi_r, n_r)
                    for y_ref in ys_ref:
                        rebars.append((y_ref - yc, z_ref - zc, dia))
            return rebars

    if reinf.design_type != "column":
        return []

    is_octagon = isinstance(section, OctagonalSection)
    long_dia = get_dia(reinf.long_bar_size, None if is_octagon else 0.02)
    tie_dia = get_dia(reinf.tie_bar_size, None if is_octagon else 0.01)
    if is_octagon:
        values = (long_dia, tie_dia, reinf.clear_cover, reinf.num_bars_circ)
        if (not all(isinstance(value, (int, float)) and not isinstance(value, bool)
                    and math.isfinite(value) for value in values)
                or long_dia <= 0 or tie_dia <= 0 or reinf.clear_cover < 0
                or reinf.num_bars_circ < 2 or not float(reinf.num_bars_circ).is_integer()):
            return []
    eff_cover = reinf.clear_cover + tie_dia + (long_dia / 2.0)

    rebars = []

    if reinf.config == "rectangular" and isinstance(section, RectangularSection):
        b, h = section.b, section.h
        y_min, y_max = -b / 2 + eff_cover, b / 2 - eff_cover
        z_min, z_max = -h / 2 + eff_cover, h / 2 - eff_cover

        n3, n2 = reinf.num_bars_3dir, reinf.num_bars_2dir
        if n3 >= 2 and n2 >= 2 and b > 2 * eff_cover and h > 2 * eff_cover:
            for i in range(n3):
                y = y_min + i * (y_max - y_min) / (n3 - 1)
                rebars.append((y, z_max, long_dia))
                rebars.append((y, z_min, long_dia))

            for i in range(1, n2 - 1):
                z = z_min + i * (z_max - z_min) / (n2 - 1)
                rebars.append((y_min, z, long_dia))
                rebars.append((y_max, z, long_dia))

    elif reinf.config == "circular" and isinstance(section, (CircularSection, OctagonalSection)):
        d = section.d
        n = int(reinf.num_bars_circ) if is_octagon else reinf.num_bars_circ
        if n >= 2 and d > 2 * eff_cover:
            r_reinf = d / 2 - eff_cover
            for i in range(n):
                theta = 2.0 * math.pi * i / n
                rebars.append((r_reinf * math.cos(theta), r_reinf * math.sin(theta), long_dia))

    return rebars

class Section:
    """Base class for cross-sections."""
    
    def __init__(self, name, material: Material, color=None):
        self.name = name
        self.material = material
        self.color = color if color else (0.75, 0.75, 0.75, 1.0)
        
        self.A = 0.0
        self.J = 0.0
        self.I33 = 0.0                      
        self.I22 = 0.0                      
        self.Asy = 0.0                      
        self.Asz = 0.0                      
        
        self.S33 = 0.0; self.S22 = 0.0
        self.Z33 = 0.0; self.Z22 = 0.0
        self.r33 = 0.0; self.r22 = 0.0

        self.modifiers = {
            "A": 1.0,    "As2": 1.0, "As3": 1.0, "J": 1.0,
            "I2": 1.0,   "I3": 1.0,  "Mass": 1.0, "Weight": 1.0
        }

        self.reinforcement = None                                                                   

    def get_insertion_point_shift(self, cardinal_point):
        return 0.0, 0.0

    def get_shape_coords(self):
        """Override in subclasses. Returns list of (y, z) tuples, centroid-centered."""
        return []

    def get_bbox_offsets(self):
        """
        Returns (y_left, y_right, z_bot, z_top) — all positive distances
        from the centroid to each edge in local 2-3 coords.
        Derived from get_shape_coords(), which must be centroid-centered.
        Used by get_cardinal_offsets() in FrameElement.
        """
        coords = self.get_shape_coords()
        if not coords:
            return 0.0, 0.0, 0.0, 0.0
        ys = [p[0] for p in coords]
        zs = [p[1] for p in coords]
        return -min(ys), max(ys), -min(zs), max(zs)

    def __repr__(self):
        return f"Section({self.name})"
    
class RectangularSection(Section):
    def __init__(self, name, material: Material, b, h):
        super().__init__(name, material)
        self.b = float(b)
        self.h = float(h)
        self._calculate_properties()
    
    def get_shape_coords(self):
        """Returns list of (y, z) tuples for the perimeter in local coords."""
        dy = self.b / 2
        dz = self.h / 2
        return [
            (dy, dz),              
            (-dy, dz),            
            (-dy, -dz),           
            (dy, -dz)              
        ]

    def _calculate_properties(self):
        b, h = self.b, self.h
        self.A = b * h
        if self.A == 0: return
        
        self.Asy = (5/6) * self.A 
        self.Asz = (5/6) * self.A 

        self.I33 = (h * b**3) / 12 
        self.I22 = (b * h**3) / 12

        long = max(b, h)
        short = min(b, h)
        ratio = short / long
        factor = (1.0 / 3.0) - 0.21 * ratio * (1.0 - (ratio**4) / 12.0)
        self.J = factor * long * (short**3) 
        
        self.S33 = self.I33 / (h / 2)
        self.S22 = self.I22 / (b / 2)
        self.Z33 = (b * h**2) / 4
        self.Z22 = (h * b**2) / 4
        self.r33 = math.sqrt(self.I33 / self.A)
        self.r22 = math.sqrt(self.I22 / self.A)

class ISection(Section):
    def __init__(self, name, material: Material, h, w_top, t_top, w_bot, t_bot, t_web, props=None):
        super().__init__(name, material)
        self.h = float(h); self.w_top = float(w_top); self.t_top = float(t_top)
        self.w_bot = float(w_bot); self.t_bot = float(t_bot); self.t_web = float(t_web)
        
        self._calculate_centroid()

        if props:
            self._set_exact_properties(props)
        else:
            self._calculate_properties()

    def _calculate_centroid(self):
        """Calculates y_bar (distance from bottom to centroid) for VISUALS."""
        H = self.h
        B_t, T_t = self.w_top, self.t_top
        B_b, T_b = self.w_bot, self.t_bot
        t_w = self.t_web
        h_web = H - T_t - T_b
        
        A_top = B_t * T_t
        A_bot = B_b * T_b
        A_web = h_web * t_w
        total_area = A_top + A_bot + A_web
        
        if total_area == 0:
            self.y_bar = H / 2
        else:
            y_bot_c = T_b / 2
            y_web_c = T_b + h_web / 2
            y_top_c = H - T_t / 2
            self.y_bar = (A_bot*y_bot_c + A_web*y_web_c + A_top*y_top_c) / total_area

    def _set_exact_properties(self, p):
        """Uses exact values from AISC section table."""
        self.A = float(p.get('A', 0.0))
        self.J = float(p.get('J', 0.0))
        self.I22 = float(p.get('I22', 0.0)) 
        self.I33 = float(p.get('I33', 0.0))
        self.Asy = float(p.get('As2', 0.0))
        self.Asz = float(p.get('As3', 0.0))
        
        self.S33 = float(p.get('S33', 0.0))
        self.S22 = float(p.get('S22', 0.0))
        self.Z33 = float(p.get('Z33', 0.0))
        self.Z22 = float(p.get('Z22', 0.0))
        self.r33 = float(p.get('r33', 0.0))
        self.r22 = float(p.get('r22', 0.0))

    def get_shape_coords(self):
        """Returns 12 points defining the I-Beam perimeter."""
                                               
        if not hasattr(self, 'y_bar'): self._calculate_centroid()

        H = self.h
        W_top = self.w_top
        W_bot = self.w_bot
        t_top = self.t_top
        t_bot = self.t_bot
        t_web = self.t_web
        
        y_top = H - self.y_bar   
        y_bot = -self.y_bar  
        
        tr_x = W_top / 2; tl_x = -W_top / 2
        br_x = W_bot / 2; bl_x = -W_bot / 2
        wr_x = t_web / 2; wl_x = -t_web / 2
        y_web_top = y_top - t_top
        y_web_bot = y_bot + t_bot
        
        return [
            (tr_x, y_top),      (tl_x, y_top),                      
            (tl_x, y_web_top),  (wl_x, y_web_top),                         
            (wl_x, y_web_bot),  (bl_x, y_web_bot),                         
            (bl_x, y_bot),      (br_x, y_bot),                      
            (br_x, y_web_bot),  (wr_x, y_web_bot),                         
            (wr_x, y_web_top),  (tr_x, y_web_top)                          
        ]
    
    def _calculate_properties(self):
        """Fallback calculation if no exact props provided."""
        H = self.h
        B_t, T_t = self.w_top, self.t_top
        B_b, T_b = self.w_bot, self.t_bot
        t_w = self.t_web
        h_web = H - T_t - T_b
        
        A_top = B_t * T_t
        A_bot = B_b * T_b
        A_web = h_web * t_w
        self.A = A_top + A_bot + A_web
        
        if self.A == 0: return

        y_bot_c = T_b / 2
        y_web_c = T_b + h_web / 2
        y_top_c = H - T_t / 2
        self.y_bar = (A_bot*y_bot_c + A_web*y_web_c + A_top*y_top_c) / self.A
        
        I2_bot = (B_b * T_b**3)/12 + A_bot*(y_bot_c - self.y_bar)**2
        I2_web = (t_w * h_web**3)/12 + A_web*(y_web_c - self.y_bar)**2
        I2_top = (B_t * T_t**3)/12 + A_top*(y_top_c - self.y_bar)**2
        self.I22 = I2_bot + I2_web + I2_top

        I3_bot = (T_b * B_b**3)/12
        I3_web = (h_web * t_w**3)/12
        I3_top = (T_t * B_t**3)/12
        self.I33 = I3_bot + I3_web + I3_top

        self.Asy = B_t * T_t + B_b * T_b 
        self.Asz = h_web * self.t_web 

        self.J = (1/3) * (B_b * T_b**3 + h_web * t_w**3 + B_t * T_t**3)

        c_top = H - self.y_bar; c_bot = self.y_bar
        self.S33 = self.I33 / max(c_top, c_bot)
        max_width = max(B_t, B_b)
        self.S22 = self.I22 / (max_width / 2)
        
        self.Z33 = max_width * T_t * (H - T_t) + t_w * (h_web**2) / 4
        self.Z22 = (2 * T_t * B_t**2) / 4 + (h_web * t_w**2) / 4

        self.r33 = math.sqrt(self.I33 / self.A)
        self.r22 = math.sqrt(self.I22 / self.A)

class CircularSection(Section):
    def __init__(self, name, material: Material, d):
        super().__init__(name, material)
        self.d = float(d)
        self._calculate_properties()

    def _calculate_properties(self):
        d = self.d
        if d == 0: return
        
        self.A = math.pi * d**2 / 4
        self.I33 = math.pi * d**4 / 64
        self.I22 = self.I33
        self.J = math.pi * d**4 / 32
        
        self.Asy = 0.9 * self.A
        self.Asz = 0.9 * self.A
        
        self.S33 = self.I33 / (d / 2)
        self.S22 = self.S33
        self.Z33 = d**3 / 6
        self.Z22 = self.Z33
        self.r33 = math.sqrt(self.I33 / self.A)
        self.r22 = self.r33

    def get_shape_coords(self):
        """Generates a 16-sided polygon to approximate the circle in 3D."""
        pts = []
        segments = 32
        for i in range(segments):
            theta = 2.0 * math.pi * i / segments
            pts.append(( (self.d/2)*math.cos(theta), (self.d/2)*math.sin(theta) ))
        return pts

class OctagonalSection(Section):
    """Regular gross octagon; d is its flat-to-flat depth, in metres.

    Area/inertias are exact polygon values. Torsion and shear reuse the existing
    polygon SectionWorker FEM and are stored on save. A supplied saved property
    set is used unchanged; analysis does not rebuild a section FEM.
    """

    def __init__(self, name, material: Material, d, props=None):
        super().__init__(name, material)
        from core.octagonal_geometry import octagon_fem_properties, octagon_properties
        self.d = float(d)
        geometric = octagon_properties(self.d)
        for key, value in geometric.items():
            setattr(self, key, value)
        structural = props if props is not None else octagon_fem_properties(self.d, material.nu)
        for key in ("J", "As2", "As3"):
            if key not in structural or not math.isfinite(float(structural[key])) or float(structural[key]) <= 0:
                raise ValueError("Octagonal section requires positive finite FEM torsion and shear properties.")
        self.J = float(structural["J"])
        self.Asy = float(structural["As2"])
        self.Asz = float(structural["As3"])

    def get_shape_coords(self):
        from core.octagonal_geometry import octagon_vertices
        return octagon_vertices(self.d)

class PipeSection(Section):
    def __init__(self, name, material: Material, d, t):
        super().__init__(name, material)
        self.d = float(d)
        self.t = float(t)
        self._calculate_properties()

    def _calculate_properties(self):
        d, t = self.d, self.t
        d_in = max(0, d - 2*t)
        if d == 0: return
        
        self.A = (math.pi / 4) * (d**2 - d_in**2)
        if self.A == 0: return
        
        self.I33 = (math.pi / 64) * (d**4 - d_in**4)
        self.I22 = self.I33
        self.J = (math.pi / 32) * (d**4 - d_in**4)
        
        self.Asy = self.A / 2.0
        self.Asz = self.A / 2.0
        
        self.S33 = self.I33 / (d / 2)
        self.S22 = self.S33
        self.Z33 = (d**3 - d_in**3) / 6
        self.Z22 = self.Z33
        self.r33 = math.sqrt(self.I33 / self.A)
        self.r22 = self.r33

    def get_shape_coords(self):
        """Draws outer circle, cuts inward, and draws inner circle backward to create a hollow extrusion."""
        pts = []
        segments = 32
        d_in = self.d - 2*self.t
        
        for i in range(segments + 1):
            theta = 2.0 * math.pi * i / segments
            pts.append(( (self.d/2)*math.cos(theta), (self.d/2)*math.sin(theta) ))
            
        for i in range(segments, -1, -1):
            theta = 2.0 * math.pi * i / segments
            pts.append(( (d_in/2)*math.cos(theta), (d_in/2)*math.sin(theta) ))
        return pts

class TubeSection(Section):
    def __init__(self, name, material: Material, d, b, tf, tw):
        super().__init__(name, material)
        self.d = float(d)
        self.b = float(b)
        self.tf = float(tf)
        self.tw = float(tw)
        self._calculate_properties()

    def _calculate_properties(self):
        d, b, tf, tw = self.d, self.b, self.tf, self.tw
        h_in = max(0, d - 2*tf)
        b_in = max(0, b - 2*tw)
        
        self.A = b*d - b_in*h_in
        if self.A == 0: return
        
        self.I22 = (b * d**3)/12 - (b_in * h_in**3)/12
        self.I33 = (d * b**3)/12 - (h_in * b_in**3)/12
        
        Am = (b - tw) * (d - tf)
        perimeter_integral = 2*(b - tw)/tf + 2*(d - tf)/tw
        if perimeter_integral > 0:
            self.J = (4 * Am**2) / perimeter_integral
        else:
            self.J = 0.0
            
        self.Asy = 2 * b * tf
        self.Asz = 2 * d * tw
        
        self.S33 = self.I33 / (d / 2)
        self.S22 = self.I22 / (b / 2)
        self.Z33 = (b * d**2)/4 - (b_in * h_in**2)/4
        self.Z22 = (d * b**2)/4 - (h_in * b_in**2)/4
        self.r33 = math.sqrt(self.I33 / self.A)
        self.r22 = math.sqrt(self.I22 / self.A)

    def get_shape_coords(self):
        """Draws outer box, cuts inward, and draws inner box backward to create a hollow extrusion."""
        d_out, b_out = self.d/2, self.b/2
        d_in, b_in = d_out - self.tf, b_out - self.tw
        
        return [
            (b_out, d_out), (-b_out, d_out), (-b_out, -d_out), (b_out, -d_out), (b_out, d_out),        
            (b_in, d_in), (b_in, -d_in), (-b_in, -d_in), (-b_in, d_in), (b_in, d_in)                  
        ]

class TrapezoidalSection(Section):
    def __init__(self, name, material: Material, d, w_top, w_bot):
        super().__init__(name, material)
        self.d = float(d)
        self.w_top = float(w_top)
        self.w_bot = float(w_bot)
        self._calculate_properties()

    def _calculate_properties(self):
        d, a, b = self.d, self.w_top, self.w_bot
        self.A = (a + b) * d / 2
        if self.A == 0: return
        
        self.y_bar = (d / 3) * (2*a + b) / (a + b)
        
        self.I22 = (d**3 / 36) * (a**2 + 4*a*b + b**2) / (a + b)
        self.I33 = (d / 48) * (a + b) * (a**2 + b**2)
        
        w_avg = (a + b) / 2.0
        h_eff = max(d, w_avg)
        t_eff = min(d, w_avg)
        roark_factor = (1.0 / 3.0) - 0.21 * (t_eff / h_eff) * (1.0 - (t_eff**4) / (12.0 * h_eff**4))
        self.J = roark_factor * h_eff * (t_eff**3)
        
        taper_ratio = min(a, b) / max(a, b)
        
        factor_z = 0.83333 + 0.035 * (1.0 - taper_ratio) - 0.008 * (1.0 - taper_ratio)**2
        self.Asz = factor_z * self.A
        
        factor_y = 0.83333 + 0.155 * (1.0 - taper_ratio) - 0.025 * (1.0 - taper_ratio)**2
        self.Asy = factor_y * self.A
        
        c_top = d - self.y_bar
        c_bot = self.y_bar
        self.S33 = self.I33 / max(c_top, c_bot)
        self.S22 = self.I22 / (max(a, b) / 2)
        
        self.Z33 = 0.0                                      
        self.Z22 = 0.0
        self.r33 = math.sqrt(self.I33 / self.A)
        self.r22 = math.sqrt(self.I22 / self.A)

    def get_shape_coords(self):
        y_top = self.d - self.y_bar
        y_bot = -self.y_bar
        return [
            (self.w_top/2, y_top),
            (-self.w_top/2, y_top),
            (-self.w_bot/2, y_bot),
            (self.w_bot/2, y_bot)
        ]


def _rect_torsion_j(w: float, d: float) -> float:
    """Roark St. Venant torsion constant J for a solid rectangle of sides w x d."""
    if w <= 0.0 or d <= 0.0:
        return 0.0
    long_s = max(w, d)
    short_s = min(w, d)
    ratio = short_s / long_s
    factor = (1.0 / 3.0) - 0.21 * ratio * (1.0 - (ratio ** 4) / 12.0)
    return factor * long_s * (short_s ** 3)


def tee_geometry(h: float, b_flange: float, t_flange: float, b_web: float, flange_offset: float = 0.0) -> dict:
    """Pure-Python centroid-centered geometry for T-beams and L-beams.

    Reference axes before centroid centering: y_ref = 0 at web centerline,
    z_ref = 0 at bottom soffit of web (z_ref = h at top of slab flange).
    flange_offset > 0 shifts the flange toward +y_ref (right overhang);
    flange_offset = -(b_flange - b_web)/2 gives a left-side L-beam;
    flange_offset = +(b_flange - b_web)/2 gives a right-side L-beam.
    """
    vals = (h, b_flange, t_flange, b_web, flange_offset)
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) for v in vals):
        raise ValueError("TeeSection dimensions must be finite numbers.")
    h = float(h)
    b_flange = float(b_flange)
    t_flange = float(t_flange)
    b_web = float(b_web)
    flange_offset = float(flange_offset)

    if h <= 0.0 or b_web <= 0.0 or b_flange <= 0.0 or t_flange <= 0.0:
        raise ValueError("TeeSection dimensions (h, b_flange, t_flange, b_web) must be positive.")
    if t_flange >= h:
        raise ValueError("TeeSection flange thickness (t_flange) must be less than total depth (h).")
    if b_flange < b_web - 1e-12:
        raise ValueError("TeeSection effective flange width (b_flange) must be at least web width (b_web).")
    if b_flange < b_web:
        b_flange = b_web

    max_off = 0.5 * (b_flange - b_web)
    if abs(flange_offset) > max_off + 1e-12:
        raise ValueError(
            f"TeeSection flange_offset ({flange_offset}) exceeds overhang capacity (+/-{max_off})."
        )

    b_left = max(0.0, max_off - flange_offset)
    b_right = max(0.0, max_off + flange_offset)
    if b_left < 1e-12:
        b_left = 0.0
    if b_right < 1e-12:
        b_right = 0.0

    a_web = b_web * h
    a_left = b_left * t_flange
    a_right = b_right * t_flange
    area = a_web + a_left + a_right

    yc_left = -0.5 * b_web - 0.5 * b_left
    yc_right = 0.5 * b_web + 0.5 * b_right
    zc_web = 0.5 * h
    zc_flange = h - 0.5 * t_flange

    y_c = (a_left * yc_left + a_right * yc_right) / area
    z_c = (a_web * zc_web + (a_left + a_right) * zc_flange) / area

    half_bw = 0.5 * b_web
    z_top = h - z_c
    z_bot = -z_c
    z_soffit = h - t_flange - z_c

    outline = [
        [half_bw + b_right - y_c, z_top],
        [-half_bw - b_left - y_c, z_top],
    ]
    if b_left > 0.0:
        outline.append([-half_bw - b_left - y_c, z_soffit])
        outline.append([-half_bw - y_c, z_soffit])
    outline.append([-half_bw - y_c, z_bot])
    outline.append([half_bw - y_c, z_bot])
    if b_right > 0.0:
        outline.append([half_bw - y_c, z_soffit])
        outline.append([half_bw + b_right - y_c, z_soffit])

    return {
        "h": h,
        "b_flange": b_flange,
        "t_flange": t_flange,
        "b_web": b_web,
        "flange_offset": flange_offset,
        "b_left": b_left,
        "b_right": b_right,
        "A": area,
        "y_c": y_c,
        "z_c": z_c,
        "outline": outline,
    }


def tee_geometry_from_dict(sec: dict) -> dict:
    """Compute tee_geometry() from a serialized section dict."""
    required = ("h", "b_flange", "t_flange", "b_web")
    if any(k not in sec for k in required):
        missing = [k for k in required if k not in sec]
        raise ValueError(f"T/L section missing dimensions: {', '.join(missing)}")
    return tee_geometry(
        sec["h"],
        sec["b_flange"],
        sec["t_flange"],
        sec["b_web"],
        sec.get("flange_offset", 0.0),
    )


class TeeSection(Section):
    """Monolithic RC T-beam or L-beam section (flange on top +z face)."""

    def __init__(self, name, material: Material, h, b_flange, t_flange, b_web, flange_offset=0.0):
        super().__init__(name, material)
        self.h = float(h)
        self.b_flange = float(b_flange)
        self.t_flange = float(t_flange)
        self.b_web = float(b_web)
        self.flange_offset = float(flange_offset)
        self._calculate_properties()

    @classmethod
    def from_overhangs(cls, name, material: Material, h, b_web, t_flange, b_left, b_right=0.0):
        """Construct a T- or L-beam directly from left and right slab overhang widths."""
        for label, val in (("b_left", b_left), ("b_right", b_right)):
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or float(val) < 0.0:
                raise ValueError(f"TeeSection {label} must be finite and nonnegative.")
        b_left = float(b_left)
        b_right = float(b_right)
        b_web_f = float(b_web)
        b_flange = b_web_f + b_left + b_right
        flange_offset = 0.5 * (b_right - b_left)
        return cls(name, material, h=h, b_flange=b_flange, t_flange=t_flange, b_web=b_web_f, flange_offset=flange_offset)

    @property
    def b_left(self) -> float:
        return self._b_left

    @property
    def b_right(self) -> float:
        return self._b_right

    def _calculate_properties(self):
        g = tee_geometry(self.h, self.b_flange, self.t_flange, self.b_web, self.flange_offset)
        h = g["h"]
        bf = g["b_flange"]
        tf = g["t_flange"]
        bw = g["b_web"]
        bl = g["b_left"]
        br = g["b_right"]
        y_c = g["y_c"]
        z_c = g["z_c"]

        self._b_left = bl
        self._b_right = br
        self._y_c = y_c
        self._z_c = z_c
        self.y_bar = z_c
        self._outline = g["outline"]
        self.A = g["A"]

        # Decomposition into non-overlapping web + left overhang + right overhang
        rects = [
            (bw, h, 0.0, 0.5 * h),
        ]
        if bl > 0.0:
            rects.append((bl, tf, -0.5 * bw - 0.5 * bl, h - 0.5 * tf))
        if br > 0.0:
            rects.append((br, tf, 0.5 * bw + 0.5 * br, h - 0.5 * tf))

        i22 = 0.0
        i33 = 0.0
        for rw, rd, ryc, rzc in rects:
            ra = rw * rd
            i22 += (rw * rd ** 3) / 12.0 + ra * (rzc - z_c) ** 2
            i33 += (rd * rw ** 3) / 12.0 + ra * (ryc - y_c) ** 2
        self.I22 = i22
        self.I33 = i33

        if bl == 0.0 and br == 0.0:
            self.J = _rect_torsion_j(bw, h)
            self.Asz = (5.0 / 6.0) * self.A
            self.Asy = (5.0 / 6.0) * self.A
        else:
            self.J = _rect_torsion_j(bw, h) + _rect_torsion_j(bl, tf) + _rect_torsion_j(br, tf)
            self.Asz = (5.0 / 6.0) * (bw * h)
            self.Asy = (5.0 / 6.0) * (bf * tf + ((bw / bf) ** 2) * bw * (h - tf))

        c_top = h - z_c
        c_bot = z_c
        c_left = 0.5 * bw + bl + y_c
        c_right = 0.5 * bw + br - y_c
        self.S22 = self.I22 / max(c_top, c_bot)
        self.S33 = self.I33 / max(c_left, c_right)

        # Plastic section modulus Z22 (horizontal PNA along z_ref splitting area A/2)
        half_a = 0.5 * self.A
        a_stem = bw * (h - tf)
        if a_stem >= half_a:
            z_pna = half_a / bw
            a_below = bw * z_pna
            z_c_below = 0.5 * z_pna
            a_web_above = bw * ((h - tf) - z_pna)
            z_c_web_above = 0.5 * (z_pna + (h - tf))
            a_fl = bf * tf
            z_c_fl = h - 0.5 * tf
            self.Z22 = (
                a_below * (z_pna - z_c_below)
                + a_web_above * (z_c_web_above - z_pna)
                + a_fl * (z_c_fl - z_pna)
            )
        else:
            z_pna = h - half_a / bf
            a_above = bf * (h - z_pna)
            z_c_above = 0.5 * (z_pna + h)
            a_fl_below = bf * (z_pna - (h - tf))
            z_c_fl_below = 0.5 * ((h - tf) + z_pna)
            z_c_stem = 0.5 * (h - tf)
            self.Z22 = (
                a_above * (z_c_above - z_pna)
                + a_fl_below * (z_pna - z_c_fl_below)
                + a_stem * (z_pna - z_c_stem)
            )

        # Plastic section modulus Z33 (vertical PNA along y_ref splitting area A/2)
        strips = []
        if bl > 0.0:
            strips.append((-0.5 * bw - bl, -0.5 * bw, tf))
        strips.append((-0.5 * bw, 0.5 * bw, h))
        if br > 0.0:
            strips.append((0.5 * bw, 0.5 * bw + br, tf))
        cum = 0.0
        y_pna = 0.0
        for y0, y1, depth_y in strips:
            sa = (y1 - y0) * depth_y
            if cum + sa >= half_a:
                y_pna = y0 + (half_a - cum) / depth_y
                break
            cum += sa
        z33 = 0.0
        for y0, y1, depth_y in strips:
            if y1 <= y_pna:
                z33 += (y1 - y0) * depth_y * (y_pna - 0.5 * (y0 + y1))
            elif y0 >= y_pna:
                z33 += (y1 - y0) * depth_y * (0.5 * (y0 + y1) - y_pna)
            else:
                z33 += (y_pna - y0) * depth_y * (0.5 * (y_pna - y0))
                z33 += (y1 - y_pna) * depth_y * (0.5 * (y1 - y_pna))
        self.Z33 = z33

        self.r22 = math.sqrt(self.I22 / self.A)
        self.r33 = math.sqrt(self.I33 / self.A)

    def get_shape_coords(self):
        return [tuple(p) for p in self._outline]

class GeneralSection(Section):
    def __init__(self, name, material, props_dict, color=None):
        super().__init__(name, material, color)
                                                     
        self.A = float(props_dict.get('A', 0.0))
        self.J = float(props_dict.get('J', 0.0))
        self.I33 = float(props_dict.get('I33', 0.0))
        self.I22 = float(props_dict.get('I22', 0.0))
        
        self.Asy = float(props_dict.get('As2', props_dict.get('Asy', 0.0)))
        self.Asz = float(props_dict.get('As3', props_dict.get('Asz', 0.0)))
        
        self.theta_p = float(props_dict.get('theta_p', 0.0))
        
        self.S33 = 0.0; self.S22 = 0.0; self.Z33 = 0.0; self.Z22 = 0.0
        self.r33 = 0.0; self.r22 = 0.0

    def get_shape_coords(self):
        """Returns empty list so no 3D extrusion is drawn."""
        return []

    def get_insertion_point_shift(self, cardinal_point):
        return 0.0, 0.0

class ArbitrarySection(GeneralSection):
    """
    A user-drawn arbitrary polygon section.
    Stores the original vertices so the Section Designer can re-open
    and edit them. Props are computed by SectionAnalyzer and passed in
    as a dict — same contract as GeneralSection.
    Inherits get_insertion_point_shift from GeneralSection (returns 0,0).
    """

    def __init__(self, name, material, vertices, props_dict, color=None):
        """
        Parameters
        ----------
        vertices : list of (y, z) tuples in base SI units (metres).
                   Same coordinate convention as every other get_shape_coords().
        props_dict : dict with keys A, J, I33, I22, Asy, Asz, y_c, z_c
                     (all in base SI — metres / Newtons).
        """
        super().__init__(name, material, props_dict, color)
        self.vertices = list(vertices)
                                                                                      
        self._y_c = float(props_dict.get('y_c', 0.0))
        self._z_c = float(props_dict.get('z_c', 0.0))

    def get_shape_coords(self):
        """
        Return the drawn polygon shifted to centroid-centered coords.
        This keeps the same contract as all other Section types, so
        get_bbox_offsets() and the 3D extrusion work correctly.
        """
        return [(y - self._y_c, z - self._z_c) for y, z in self.vertices]


@dataclass
class NonprismaticSegment:
    """One segment of a NonprismaticSection."""
    start_section: str
    end_section: str
    length: float = 1.0
    length_type: str = "Absolute"
    ei33_variation: str = "Linear"
    ei22_variation: str = "Linear"

    def to_dict(self):
        return {
            "start_section": str(self.start_section),
            "end_section": str(self.end_section),
            "length": float(self.length),
            "length_type": str(self.length_type),
            "ei33_variation": str(self.ei33_variation),
            "ei22_variation": str(self.ei22_variation),
        }

    @staticmethod
    def from_dict(d):
        if not d:
            return None
        known = NonprismaticSegment.__dataclass_fields__.keys()
        clean = {k: v for k, v in d.items() if k in known}
        return NonprismaticSegment(
            start_section=str(clean.get("start_section", "")),
            end_section=str(clean.get("end_section", "")),
            length=float(clean.get("length", 1.0)),
            length_type=str(clean.get("length_type", "Absolute")),
            ei33_variation=str(clean.get("ei33_variation", "Linear")),
            ei22_variation=str(clean.get("ei22_variation", "Linear")),
        )


class NonprismaticSection(Section):
    """Multi-segment tapered/stepped frame section."""
    is_nonprismatic = True

    def __init__(self, name, material, segments=None, color=None, notes="", sections_map=None):
        super().__init__(name, material, color)
        self.segments = [
            s if isinstance(s, NonprismaticSegment) else NonprismaticSegment.from_dict(s)
            for s in (segments or [])
        ]
        self.notes = str(notes or "")
        self._preview_coords = []
        self._bbox_start = (0.0, 0.0, 0.0, 0.0)
        self._bbox_end = (0.0, 0.0, 0.0, 0.0)
        if sections_map is not None:
            self.sync_summary(sections_map)

    def referenced_section_names(self):
        names = set()
        for seg in self.segments:
            if seg.start_section:
                names.add(seg.start_section)
            if seg.end_section:
                names.add(seg.end_section)
        return names

    def sync_summary(self, sections_map):
        """Sync display fallback properties and cached end bboxes from referenced sections."""
        if not self.segments or not sections_map:
            return
        start_sec = sections_map.get(self.segments[0].start_section)
        end_sec = sections_map.get(self.segments[-1].end_section)
        if start_sec is not None:
            if getattr(start_sec, "material", None) is not None:
                self.material = start_sec.material
            # Display fallbacks only; solver always integrates segment-by-segment.
            for attr in ("A", "J", "I33", "I22", "Asy", "Asz",
                         "S33", "S22", "Z33", "Z22", "r33", "r22"):
                setattr(self, attr, float(getattr(start_sec, attr, 0.0)))
            self._preview_coords = list(start_sec.get_shape_coords())
            self._bbox_start = tuple(start_sec.get_bbox_offsets())
        if end_sec is not None:
            self._bbox_end = tuple(end_sec.get_bbox_offsets())

    def get_shape_coords(self):
        """Display fallback polygon (start section); nonprismatic-aware callers sample per station."""
        return list(self._preview_coords)

    def get_bbox_offsets(self, end="start"):
        """Return cached (y_left, y_right, z_bot, z_top) at 'start' (i-end) or 'end' (j-end)."""
        return tuple(self._bbox_end if end == "end" else self._bbox_start)

    def __repr__(self):
        return f"NonprismaticSection({self.name}, {len(self.segments)} segs)"


class AreaSection:
    """
    Base class for 2D area element sections (Shell, Plane, Asolid).
    Intentionally separate from the frame Section class — area sections
    have no A, I33, J etc.  Stored in model.area_sections (not model.sections).
    """
    section_category = "area"

    def __init__(self, name, material, material_angle=0.0, display_color="#FF00FF"):
        self.name            = str(name)
        self.material        = material                                   
        self.material_angle  = float(material_angle)
        self.display_color   = display_color or "#FF00FF"
                                                                                  
        self.stiffness_modifiers = {
            "f11": 1.0, "f22": 1.0, "f12": 1.0,
            "m11": 1.0, "m22": 1.0, "m12": 1.0,
            "v13": 1.0, "v23": 1.0,
            "mass": 1.0, "weight": 1.0,
        }

    def __repr__(self):
        return f"{self.__class__.__name__}({self.name})"

class ShellSection(AreaSection):
    """
    Shell / Plate / Membrane area section.
    Covers all six shell types, plus TS 500 Code-Based "Ghost" slabs.
    """
    TYPES = [
        "Shell - Thin",
        "Shell - Thick",
        "Plate - Thin",
        "Plate Thick",
        "Membrane",
        "Shell - Layered/Nonlinear",
    ]

    def __init__(self, name, material,
                 shell_type="Shell - Thin",
                 membrane_thickness=0.1,
                 bending_thickness=0.1,
                 material_angle=0.0,
                 display_color="#FF00FF",
                 load_distribution="Two-Way"):
        super().__init__(name, material, material_angle, display_color)
        self.shell_type         = shell_type
        self.membrane_thickness = float(membrane_thickness)
        self.bending_thickness  = float(bending_thickness)
        
        self.modeling_type      = "True FEM (Shell)"
        self.load_distribution  = (
            "One-Way" if str(load_distribution or "Two-Way").strip().lower().startswith("one")
            else "Two-Way"
        )
        
class PlaneSection(AreaSection):
    """
    2-D Plane-Stress or Plane-Strain section.
    No stiffness computation yet — placeholder.
    """
    def __init__(self, name, material,
                 plane_type="Plane-Stress",
                 incompatible_modes=True,
                 thickness=0.1,
                 material_angle=0.0,
                 display_color="#FF00FF"):
        super().__init__(name, material, material_angle, display_color)
        self.plane_type         = plane_type                                           
        self.incompatible_modes = bool(incompatible_modes)
        self.thickness          = float(thickness)

class AsolidSection(AreaSection):
    """
    Axisymmetric Solid (Asolid) section.
    arc_degrees=0 means 1 radian by convention.
    No stiffness computation yet — placeholder.
    """
    def __init__(self, name, material,
                 incompatible_modes=True,
                 coord_system="GLOBAL",
                 arc_degrees=0.0,
                 material_angle=0.0,
                 display_color="#FFFF00"):
        super().__init__(name, material, material_angle, display_color)
        self.incompatible_modes = bool(incompatible_modes)
        self.coord_system       = str(coord_system)
        self.arc_degrees        = float(arc_degrees)

class TendonSection:
    """Stores geometric and modeling properties for a Tendon."""
    def __init__(self, name, material, modeling_option="Loads", prestress_type="Prestress",
                 is_dia=False, dia=0.0, area=0.0, J=0.0, I=0.0, As=0.0, color=None):
        self.name = name
        self.material = material
        self.modeling_option = modeling_option                         
        self.prestress_type = prestress_type                                   
        self.is_dia = is_dia
        self.dia = float(dia)
        self.area = float(area)
        self.J = float(J)
        self.I = float(I)
        self.As = float(As)
        self.color = color if color else (0.0, 1.0, 1.0, 1.0)

    def __repr__(self):
        return f"TendonSection({self.name})"

class CableSection:
    """Stores geometric and material properties for a Cable."""
    def __init__(self, name, material, is_dia=False, dia=0.0, area=0.0, J=0.0, I=0.0, As=0.0, color=None):
        self.name = name
        self.material = material
        self.is_dia = is_dia
        self.dia = float(dia)
        self.area = float(area)
        self.J = float(J)
        self.I = float(I)
        self.As = float(As)
        self.color = color if color else (1.0, 0.0, 0.0, 1.0)
        
        self.modifiers = {
            "A": 1.0, 
            "Mass": 1.0, 
            "Weight": 1.0
        }

    def __repr__(self):
        return f"CableSection({self.name})"


DEFAULT_LINK_COLOR = (0.0, 0.0, 0.0, 1.0)


def normalize_link_color(color=None):
    """Normalize a link color (RGBA/RGB floats, 0-255 ints, or #RRGGBB hex) to [r, g, b, 1.0]."""
    if color is None:
        return list(DEFAULT_LINK_COLOR)
    if isinstance(color, str):
        s = color.strip().lstrip("#")
        if len(s) in (6, 8):
            try:
                r = int(s[0:2], 16) / 255.0
                g = int(s[2:4], 16) / 255.0
                b = int(s[4:6], 16) / 255.0
                return [r, g, b, 1.0]
            except ValueError:
                return list(DEFAULT_LINK_COLOR)
        return list(DEFAULT_LINK_COLOR)
    try:
        vals = [float(v) for v in color]
    except (TypeError, ValueError):
        return list(DEFAULT_LINK_COLOR)
    if len(vals) < 3:
        return list(DEFAULT_LINK_COLOR)
    rgb = vals[:3]
    if any(v > 1.0 for v in rgb):
        rgb = [v / 255.0 for v in rgb]
    rgb = [max(0.0, min(1.0, v)) for v in rgb]
    return [rgb[0], rgb[1], rgb[2], 1.0]


def resolve_link_color(link=None, prop=None):
    """Resolve display RGBA [r, g, b, 1.0] for a link: per-link override -> property color -> black."""
    if isinstance(link, dict) and link.get("color") is not None:
        return normalize_link_color(link.get("color"))
    if isinstance(prop, dict) and prop.get("color") is not None:
        return normalize_link_color(prop.get("color"))
    return list(DEFAULT_LINK_COLOR)
