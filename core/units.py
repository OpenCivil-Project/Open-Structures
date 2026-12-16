FORCE_SCALES = {
    "N":    1.0,
    "kN":   1.0 / 1_000.0,
    "kgf":  1.0 / 9.80665,
    "Tonf": 1.0 / 9_806.65,
    "kip":  1.0 / 4_448.2216152605,
}
_EXTRA_FORCE_SCALES = {
    "lbf":  1.0 / 4.4482216152605,
    "lb":   1.0 / 4.4482216152605,
}
LENGTH_SCALES = {
    "m":  1.0,
    "cm": 100.0,
    "mm": 1_000.0,
    "ft": 1.0 / 0.3048,
    "in": 1.0 / 0.0254,
}


def stress_unit_label(force_unit: str, length_unit: str) -> str:
    """Standard display stress/pressure label for a (force, length) pair."""
    if force_unit == "kip" and length_unit == "in":
        return "ksi"
    if force_unit in ("lb", "lbf") and length_unit == "in":
        return "psi"
    return f"{force_unit}/{length_unit}\u00b2"


class UnitConverter:
    def __init__(self):
                                                                          
        self.force_scale = 0.001                                  
        self.length_scale = 1.0                 
        self.temp_scale = 1.0                   
        
        self.current_unit_label = "kN, m, C"

    def set_unit_system(self, unit_string):
        """
        Parses string like "kN, mm, C" and sets scaling factors.
        """
        self.current_unit_label = unit_string
        parts = unit_string.replace(" ", "").split(",")
        force_unit = parts[0]
        length_unit = parts[1]

        if force_unit in FORCE_SCALES:
            self.force_scale = FORCE_SCALES[force_unit]
        elif force_unit in _EXTRA_FORCE_SCALES:
            self.force_scale = _EXTRA_FORCE_SCALES[force_unit]

        if length_unit in LENGTH_SCALES:
            self.length_scale = LENGTH_SCALES[length_unit]

    def to_display_force(self, base_val):
        """Convert SI force (N) → display units (e.g. kN)."""
        return base_val * self.force_scale

    def from_display_force(self, disp_val):
        """Convert display force → SI (N)."""
        return disp_val / self.force_scale

    def to_display_length(self, base_val):
        """Convert SI length (m) → display units (e.g. mm)."""
        return base_val * self.length_scale
        
    def from_display_length(self, disp_val):
        """Convert display length → SI (m)."""
        return disp_val / self.length_scale

    def to_display_pressure(self, base_val):
        """Convert SI pressure (N/m²) → display units (e.g. kN/m²)."""
        return base_val * self.force_scale / (self.length_scale ** 2)

    def from_display_pressure(self, disp_val):
        """Convert display pressure (force/length²) → SI (N/m²)."""
        return disp_val * (self.length_scale ** 2) / self.force_scale

    def to_display_acceleration(self, base_val):
        """Convert SI acceleration (m/s²) -> display units (e.g. mm/s²)."""
        return base_val * self.length_scale

    def from_display_acceleration(self, disp_val):
        """Convert display acceleration -> SI (m/s²)."""
        return disp_val / self.length_scale

    def to_display_area(self, base_val):
        """Convert SI area (m²) → display units (e.g. mm²)."""
        return base_val * (self.length_scale ** 2)

    def from_display_area(self, disp_val):
        """Convert display area → SI (m²)."""
        return disp_val / (self.length_scale ** 2)

    def to_display_mass(self, base_val):
        """Convert SI mass (kg = N·s²/m) -> display consistent mass (F_disp·s²/L_disp)."""
        return base_val * (self.force_scale / self.length_scale)

    def from_display_mass(self, disp_val):
        """Convert display consistent mass -> SI (kg)."""
        return disp_val * (self.length_scale / self.force_scale)

    def to_display_rot_inertia(self, base_val):
        """Convert SI rotational inertia (kg·m² = N·m·s²) -> display (F_disp·L_disp·s²)."""
        return base_val * (self.force_scale * self.length_scale)

    def from_display_rot_inertia(self, disp_val):
        """Convert display rotational inertia -> SI (kg·m²)."""
        return disp_val / (self.force_scale * self.length_scale)

    @property
    def acceleration_unit(self):
        """Returns length/s² unit label (e.g., 'm/s²', 'mm/s²')"""
        return f"{self.length_unit_name}/s\u00b2"

    @property
    def mass_unit(self):
        """Consistent mass unit label (e.g., 'kg', 'kN·s²/m', 'kip·s²/in')."""
        if self.force_unit_name == "N" and self.length_unit_name == "m":
            return "kg"
        return f"{self.force_unit_name}\u00b7s\u00b2/{self.length_unit_name}"

    @property
    def rot_inertia_unit(self):
        """Consistent rotational inertia label (e.g., 'kg·m²', 'kip·in·s²')."""
        if self.force_unit_name == "N" and self.length_unit_name == "m":
            return "kg\u00b7m\u00b2"
        return f"{self.force_unit_name}\u00b7{self.length_unit_name}\u00b7s\u00b2"

    @property
    def force_unit_name(self):
        """Returns just the force unit (e.g., 'kN', 'N', 'kip')"""
        parts = self.current_unit_label.replace(" ", "").split(",")
        return parts[0]
    
    @property
    def length_unit_name(self):
        """Returns just the length unit (e.g., 'm', 'mm', 'ft')"""
        parts = self.current_unit_label.replace(" ", "").split(",")
        return parts[1]
    
    @property
    def distributed_load_unit(self):
        """Returns force/length unit (e.g., 'kN/m', 'kip/ft')"""
        return f"{self.force_unit_name}/{self.length_unit_name}"

    @property
    def pressure_unit(self):
        """Returns force/length² unit label (e.g., 'kN/m²', 'kip/ft²', 'ksi')"""
        return stress_unit_label(self.force_unit_name, self.length_unit_name)

unit_registry = UnitConverter()

UNIT_SYSTEMS = [
    "kN, m, C",
    "N, m, C",
    "N, mm, C",
    "kN, mm, C",
    "Tonf, m, C",
    "kgf, m, C",
    "kip, ft, F",
    "kip, in, F",
]

MODEL_DISPLAY_UNITS = "Model display units"

def make_unit_converter(label=MODEL_DISPLAY_UNITS):
    """
    Returns an INDEPENDENT UnitConverter for `label` (e.g. "kN, mm, C").
    If `label` is empty or MODEL_DISPLAY_UNITS it reads (read-only) the
    current global unit label. Never mutates `unit_registry`, so a dialog
    that uses its own units can't flip the units of the rest of the app.
    """
    conv = UnitConverter()
    if not label or label == MODEL_DISPLAY_UNITS:
        label = unit_registry.current_unit_label
    conv.set_unit_system(label)
    return conv
