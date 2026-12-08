"""SI interface to OpenSees Bond_SP01, whose native stress/slip law uses ksi/inch."""
import math
import numpy as np

INCH = .0254
PSI = 6894.757293168361
KSI = 1000 * PSI
FORMULATION = "Bond_SP01 ksi/in; unit-gauge truss, v1"

_MEMBER_KEYS = {"integration", "hinge_end", "hinge_interior_points", "hinge_length",
                "shear_span_m", "length_source", "allow_signed_hinge_radau", "ends"}
_END_KEYS = {"enabled", "anchorage", "source", "fc_source", "fc_adj_Pa", "sy_m", "su_m"}


def _keys(value, allowed, path):
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be an object")
    unexpected = set(value) - allowed
    if unexpected:
        raise ValueError(f"Unknown {path} key(s): {', '.join(sorted(map(str, unexpected)))}")


def validate_member_settings(block):
    if not isinstance(block, dict):
        raise ValueError("OpenSees settings must be an object")
    from core.opensees_port.os_rung_worker import rung_seconds, watchdog_settings
    rung_seconds(block)
    watchdog_settings(block)
    for name in ("bar_slip", "safety_check", "relax_on_fail", "equilibrium_recovery"):
        if name in block and type(block[name]) is not bool:
            raise ValueError(f"{name} must be true or false")
    options = block.get("member_options", {})
    if not isinstance(options, dict):
        raise ValueError("member_options must be an object")
    for key, member in options.items():
        label = f"member_options.{key}"
        _keys(member, _MEMBER_KEYS, label)
        if "allow_signed_hinge_radau" in member and type(member["allow_signed_hinge_radau"]) is not bool:
            raise ValueError(f"{label}.allow_signed_hinge_radau must be true or false")
        if "hinge_interior_points" in member and (type(member["hinge_interior_points"]) is not int or
                not 1 <= member["hinge_interior_points"] <= 8):
            raise ValueError(f"{label}.hinge_interior_points must be an integer from 1 to 8")
        for name in ("shear_span_m", "hinge_length"):
            if name in member:
                val = member[name]
                if type(val) not in (int, float) or not math.isfinite(val) or val < 0 or (val == 0 and name == "shear_span_m"):
                    raise ValueError(f"{label}.{name} must be a valid length in metres")
        ends = member.get("ends", {})
        _keys(ends, {"I", "J"}, label + ".ends")
        for side, entry in ends.items():
            _keys(entry, _END_KEYS, f"{label}.ends.{side}")
            if "enabled" in entry and type(entry["enabled"]) is not bool:
                raise ValueError(f"{label}.ends.{side}.enabled must be true or false")


def assigned_ends(member):
    """Only these I/J connections participate in construction and hinge estimation."""
    return {end: data for end, data in (member.get("ends") or {}).items()
            if data.get("enabled", True)}


def connection_settings(block):
    """Read the old case switch without activating dormant connection data."""
    validate_member_settings(block)
    settings = dict(block)
    old = settings.pop("bar_slip", None)
    options = settings.get("member_options") or {}
    if old is False and any(member.get("ends") for member in options.values()):
        settings["member_options"] = {
            key: {**member, "ends": {end: {**data, "enabled": False}
                                     for end, data in member["ends"].items()}}
            if member.get("ends") else member for key, member in options.items()
        }
    elif old is True and not any(assigned_ends(member) for member in options.values()):
        # An old global request with no physical location cannot be reconstructed.
        # Preserve it until the user reviews the connections in the member editor.
        settings["bar_slip"] = True
    return settings


def parameters(db, fy, fu, fc_adj=None, b=.3, R=.5, su_mult=35., sy_mult=1., *, sy_m=None, su_m=None):
    if not all(isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) and v>0
               for v in (db,fy,fu,b,R,sy_mult,su_mult)) or fu<=fy:
        raise ValueError("Bond_SP01 requires positive inputs and measured fu above fy")
    if sy_m is None:
        if not isinstance(fc_adj,(int,float)) or not math.isfinite(fc_adj) or fc_adj<=0:
            raise ValueError("provide adjoining footing/joint fc or a measured yield slip; column fc is not substituted")
        alpha = .4
        sy_m = sy_mult*INCH*(.1*((db/INCH)*(fy/PSI)*(2*alpha+1)/(4000*math.sqrt(fc_adj/PSI)))**(1/alpha)+.013)
    su = su_m if su_m is not None else sy_m*su_mult
    if not (math.isfinite(sy_m) and math.isfinite(su) and 0<sy_m<su):
        raise ValueError("Bond_SP01 requires 0 < yield slip < ultimate slip")
    return dict(fy=fy,fu=fu,sy=sy_m,su=su,b=b,R=R)

def native_command(tag, p):
    return ["Bond_SP01",tag,p["fy"]/KSI,p["sy"]/INCH,p["fu"]/KSI,p["su"]/INCH,p["b"],p["R"]]

def interface(conv, builder, ni, nj, sec_name, axes, assignment, concrete_tag):
    """Each axial truss is a unit transformer, not an added physical bar length.
    Rigid arms put the bar at its section ordinate. The truss' initial chord is
    one inch; its small-displacement strain is thus slip_m/INCH. Its numerical
    area is A_m2*KSI, so N=A*sigma_Pa, dN/dslip=A*KSI/INCH*Et_native.
    The extra chord lies along the force and adds no moment arm. Rigid arms
    transfer bar forces and moments to the two coincident section nodes.
    """
    ops = builder.ops
    plan = builder.plan_section(sec_name)
    if plan.design != "column" or not plan.slip or (plan.intermediate_bars and not plan.intermediate_slip):
        raise ValueError("fully anchored longitudinal column bars with known fy/fu for every group are required")
    if assignment.get("anchorage") not in ("measured","assumed") or not str(assignment.get("source","")).strip():
        raise ValueError("identify the fully anchored connection and its source/assumption")
    fc, fc_source = assignment.get("fc_adj_Pa"), assignment.get("fc_source","missing")
    if (fc is None and fc_source!="missing") or (fc is not None and
            (fc_source not in ("measured","assumed") or not math.isfinite(fc) or fc<=0)):
        raise ValueError("adjoining concrete strength must have a positive value and measured/assumed source, or be missing")
    def emit(bar):
        p = parameters(**bar,fc_adj=fc,b=builder.slip_b,R=builder.slip_R,
                       sy_mult=builder.slip_sy_mult,su_mult=builder.slip_su_mult,
                       sy_m=assignment.get("sy_m"),su_m=assignment.get("su_m"))
        tag = builder._new("mat")
        command = native_command(tag, p)
        ops.uniaxialMaterial(*command)
        return tag, command, p
    bond, command, p = emit(plan.slip)
    if plan.intermediate_bars:
        mid_bond, mid_command, mid_params = emit(plan.intermediate_slip)
    x, y, z = np.asarray(axes[0]), -np.asarray(axes[2]), np.asarray(axes[1])
    # Concrete and (zero-stress) bar areas share the original fiber centroid.
    mesh=builder.mesh_summary(plan,axes)
    area=sy=sz=0.
    for patch in mesh["patches"]:
        if patch["kind"]=="rect":
            yl,zl,yh,zh=patch["geom"]; a=abs((yh-yl)*(zh-zl))
            sy+=a*(yh+yl)/2; sz+=a*(zh+zl)/2
        else:
            ri,ro=patch["geom"]; a=math.pi*(ro*ro-ri*ri)
        area+=a
    for cy,cz,a in [(c["y"],c["z"],c["area"]) for c in getattr(plan,"cap_cells",[])]+list(plan.bars):
        by,bz=builder._to_os(cy,cz); area+=a; sy+=a*by; sz+=a*bz
    center=(sy/area,sz/area)
    bars=[]
    for i, (cy,cz,a) in enumerate(plan.bars):
        by,bz=builder._to_os(cy,cz)
        arm=(by-center[0])*y+(bz-center[1])*z
        ends=[]
        for master,offset in ((ni,arm),(nj,arm+INCH*x)):
            aux=conv._next_free_node_tag; conv._next_free_node_tag+=1
            ops.node(aux,*(np.asarray(ops.nodeCoord(master))+offset).tolist())
            ops.rigidLink("beam",master,aux)
            conv.rigid_slaves.setdefault(master,[]).append(aux)
            ends.append(aux)
        tag=conv._next_free_ele_tag; conv._next_free_ele_tag+=1
        ops.element("truss",tag,*ends,a*KSI,mid_bond if i in plan.intermediate_bars else bond)
        bars.append(dict(element=tag,area_m2=a,y_m=by,z_m=bz,unit_gauge_nodes=ends))
        if plan.intermediate_bars:
            bars[-1]["bar_group"] = "intermediate" if i in plan.intermediate_bars else "corner"
    result = dict(formulation=FORMULATION,assignment=dict(assignment),parameters_SI=p,
                yield_slip_source="measured override" if assignment.get("sy_m") is not None else "published equation; alpha=0.4",
                ultimate_slip_source="measured override" if assignment.get("su_m") is not None else "ultimate/yield ratio",
                command_ksi_in=command,concrete_element=concrete_tag,bars=bars,centroid_yz_m=center)
    if plan.intermediate_bars:
        result.update(intermediate_parameters_SI=mid_params, intermediate_command_ksi_in=mid_command)
    return result
