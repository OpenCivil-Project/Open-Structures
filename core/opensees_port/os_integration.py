"""Frame integration in physical metres. Receipts come from the constructed element."""
import math
import numpy as np

RULES = ("Lobatto", "HingeRadau", "CantileverRadau")
class MechanismError(ValueError):
    def __init__(self, outcome, reason, **record):
        self.record = dict(outcome=outcome, reason=reason, **record)
        where = ", ".join(f"{k} {record[k]}" for k in ("member", "element") if k in record)
        super().__init__(f"{where.capitalize()}: {reason}" if where else str(reason))

def canonical(rule):
    for name in RULES:
        if str(rule).lower() == name.lower():
            return name
    # Old projects used both spellings for the same stock OpenSees command.
    # Their lengths and emitted weights must pass the same checks as any other project.
    if str(rule).lower() in ("radau", "hingeradau (legacy replay)"):
        return "HingeRadau"
    raise ValueError(f"Unsupported fiber integration {rule!r}")

def signed_hinge_option(options):
    value = options.get("allow_signed_hinge_radau", False)
    if type(value) is not bool:
        raise ValueError("allow_signed_hinge_radau must be true or false")
    return value

def quadrature(rule, length, n, li=0., lj=0., interior=2, *, allow_signed_hinge_radau=False):
    if not math.isfinite(length) or length <= 0:
        raise ValueError("effective segment length must be positive")
    if rule == "Lobatto":
        if type(n) is not int or not 2 <= n <= 10:
            raise ValueError("OpenSees Lobatto supports 2 to 10 stations")
        p = np.polynomial.legendre.Legendre.basis(n-1)
        r = np.array([-1., *p.deriv().roots(), 1.])
        return (r+1)*length/2, length/(n*(n-1)*p(r)**2)
    if not all(math.isfinite(v) and v >= 0 for v in (li, lj)):
        raise ValueError("hinge lengths must be finite and nonnegative")
    both = rule == "HingeRadau"
    if (not both and rule != "CantileverRadau") or (both and min(li,lj) <= 0) or (not both and (li>0)==(lj>0)):
        raise ValueError(f"{rule} requires {'two positive hinge lengths' if both else 'one positive supported-end hinge length'}")
    footprint = 4*(li+lj)
    rem = length - footprint
    if type(allow_signed_hinge_radau) is not bool:
        raise ValueError("allow_signed_hinge_radau must be true or false")
    if not math.isfinite(rem) or abs(rem) <= 8 * math.ulp(length):
        raise ValueError(f"hinge regions consume the segment or leave no resolvable interior span: L={length:g} m, 4*(LpI+LpJ)={footprint:g} m")
    if rem < 0 and not both:
        raise ValueError(f"cantilever hinge consumes the segment: L={length:g} m, 4*Lp={footprint:g} m")
    if not both and (type(interior) is not int or not 1 <= interior <= 8):
        raise ValueError("choose 1 to 8 interior Gauss stations")
    x, w = np.polynomial.legendre.leggauss(2 if both else interior)
    x, w = list(4*li+(x+1)*rem/2), list(w*rem/2)
    if li:
        x[:0], w[:0] = [0., 8*li/3], [li,3*li]
    if lj:
        x.extend([length-8*lj/3,length]); w.extend([3*lj,lj])
    if min(x) < 0 or max(x) > length:
        raise ValueError(f"HingeRadau station outside the segment: stations span {min(x):g} to {max(x):g} m; member segment spans 0 to {length:g} m")
    return np.array(x), np.array(w)

def check_emission(receipt, expected_points, expected_weights):
    length = receipt["segment_length_m"]
    x, w = np.asarray(receipt["stations_m"]), np.asarray(receipt["weights_m"])
    tol = max(1e-14, length*2e-9)
    if (x.ndim != 1 or w.ndim != 1 or not len(x) or len(x)!=len(w)
            or len(x)!=len(expected_points) or len(w)!=len(expected_weights)):
        raise ValueError("missing or mismatched emitted station/weight counts")
    if not np.all(np.isfinite(x)) or not np.all(np.isfinite(w)):
        raise ValueError("nonfinite integration station or weight")
    if min(x) < -tol or max(x) > length + tol:
        raise ValueError("emitted integration station outside the segment")
    signed_hinge_option(receipt)  # Validate the legacy key without requiring an opt-in.
    signed = (receipt.get("emitted_rule") == "HingeRadau"
              and 4*sum(receipt["hinge_lengths_m"]) > length)
    if signed:
        # Only the stock command's two interior weights may be negative. Its
        # Gauss pair runs from right to left on the signed remaining interval.
        expected_points, expected_weights = quadrature("HingeRadau", length, 6, *receipt["hinge_lengths_m"],
                                                       allow_signed_hinge_radau=True)
        if np.sign(w).tolist() != [1, 1, -1, -1, 1, 1] or x[2] <= x[3]:
            raise ValueError("emitted integration does not match the stock signed six-point HingeRadau rule")
    else:
        if min(w) <= 0:
            raise ValueError("emitted integration weight is zero or negative")
        if any(np.diff(x) <= 0):
            raise ValueError("emitted integration stations are not strictly ordered")
    if abs(float(sum(w))-length)>tol:
        raise ValueError("weights do not sum to the effective segment length")
    if not (np.allclose(x,expected_points,atol=tol,rtol=0) and np.allclose(w,expected_weights,atol=tol,rtol=0)):
        raise ValueError("actual endpoints, stations or weights differ from the requested rule")

def emit(builder, tag, ni, nj, transf, sec_name, axes, receipt, interior):
    ops = builder.ops
    info = builder.build_section(sec_name, axes)
    if info is None:
        return False
    try:
        rule = receipt["emitted_rule"]
        L = receipt["segment_length_m"]
        li, lj = receipt["hinge_lengths_m"]
        x,w = quadrature(rule,L,builder.n_int_pts,li,lj,interior,
                         allow_signed_hinge_radau=signed_hinge_option(receipt))
        s = info["section_tag"]
        integ = info["int_tag"]
        command = info["integration_command"]
        if rule == "HingeRadau":
            integ = builder._new("int")
            command = [rule,integ,s,li,s,lj,s]
            ops.beamIntegration(*command)
        elif rule == "CantileverRadau":
            integ = builder._new("int")
            command = ["UserDefined",integ,len(x),*([s]*len(x)),*(x/L).tolist(),*(w/L).tolist()]
            ops.beamIntegration(*command)
        receipt.update(beam_integration_command=command,section=sec_name,section_tag=s,
                       fiber_section_tag=info["fiber_tag"],integration_tag=integ)
        ops.element("forceBeamColumn",tag,ni,nj,transf,integ,"-iter",*builder.fbc_iter)
        receipt["element_emitted"] = True
        receipt.update(stations_m=list(ops.eleResponse(tag,"integrationPoints")),
                       weights_m=list(ops.eleResponse(tag,"integrationWeights")))
        check_emission(receipt,x,w)
        receipt["signed_interior_weights"] = min(receipt["weights_m"]) < 0
        if receipt["signed_interior_weights"]:
            overlap = 4*(li+lj)-L
            receipt.update(signed_interior_weights=True, hinge_region_overlap_m=overlap)
            builder.warnings.append(f"Member {receipt['member']}, element {tag}: HingeRadau end regions overlap by "
                                    f"{overlap:g} m. Both interior weights are {receipt['weights_m'][2]:g} m; these negative weights subtract interior flexibility.")
    except Exception as exc:
        receipt["attempted_rule"] = receipt["emitted_rule"]
        if not receipt.get("element_emitted"):
            receipt.update(element_emitted=False, emitted_rule=None)
        raise MechanismError("invalid_integration",str(exc),**receipt) from exc
    if li or lj: builder.hinge_lengths[tag]=(li,lj)
    receipt["verified"] = True
    builder.integration_receipts[tag] = receipt
    builder._element_sections[tag] = info
    return True


def joint_spring_stiffness(matrix):
    """Effective symmetric joint stiffness, shared by topology and zeroLength emission."""
    if matrix is None:
        return None
    k = np.asarray(matrix, dtype=float)
    if k.shape != (6, 6) or not np.isfinite(k).all():
        raise ValueError("Joint spring stiffness must be a finite 6 by 6 matrix")
    k = (k + k.T) * .5
    return k if np.any(k != 0.) else None


def cantilever_support(el, nodes, elements, active_dofs):
    """Find the support direction, physical root node and length beyond this frame."""
    # An explicit cantilever selection may span a collinear chain of
    # frame objects. Trace only unambiguous interior joints. A free-end
    # scaffold still needs independent physical justification by the user.
    ids=(el["n1_id"],el["n2_id"])
    def xyz(n): return np.array([nodes[n][axis] for axis in "xyz"])
    def trace(start,opposite):
        n,previous,last=start,opposite,el
        visited={el["id"]}; distance=0.
        while True:
            if any(last.get("rel_i",[])) or any(last.get("rel_j",[])):
                raise ValueError("single hinge does not support released members")
            node=nodes[n]; mask=node.get("restraints",[False]*6)
            if all(r or not a for r,a in zip(mask,active_dofs)): return n,True,distance
            if any(r and a for r,a in zip(mask,active_dofs)) or node.get("diaphragm") or joint_spring_stiffness(node.get("spring_matrix")) is not None:
                raise ValueError(f"joint {n} has a partial restraint, spring or diaphragm; a rigid-base free-tip cantilever is required")
            rest=[e for e in elements.values() if e["id"]!=last["id"] and n in (e["n1_id"],e["n2_id"])]
            if not rest:return n,False,distance
            if len(rest)!=1 or rest[0]["id"] in visited:raise ValueError("ambiguous branch or loop in cantilever subdivision")
            e=rest[0]; following=e["n2_id"] if e["n1_id"]==n else e["n1_id"]
            u,v=xyz(n)-xyz(previous),xyz(following)-xyz(n)
            if np.dot(u,v)<=0 or np.linalg.norm(np.cross(u,v))>1e-9*np.linalg.norm(u)*np.linalg.norm(v):
                raise ValueError("cantilever subdivision must form one straight member")
            if any(np.any(ee.get("off_"+side,[0]*3)) or ee.get("end_off_"+side,0)*ee.get("rz_factor",0)
                   for ee in (last,e) for side in ("i","j")):
                raise ValueError("explicitly subdivided cantilevers with rigid offsets require a supplied continuous member geometry")
            visited.add(e["id"]);distance+=float(np.linalg.norm(v));n,previous,last=following,n,e
    i,j=trace(*ids),trace(*reversed(ids))
    if i[1]==j[1]:raise ValueError("single hinge requires one rigid support and one free end")
    end="I" if i[1] else "J"; support=i[0] if i[1] else j[0]
    return end,support,i[2]+j[2]


def cantilever_end(el, selection, nodes, elements, active_dofs, clear_length):
    end,support,extra = cantilever_support(el,nodes,elements,active_dofs)
    if selection not in (end,"Supported"):
        if selection not in ("I","J"):
            raise ValueError(f"Unknown cantilever hinge end {selection!r}; choose Supported, I or J.")
        node = el["n1_id" if selection=="I" else "n2_id"]
        location = (f"at {end} (node {support})" if el["n1_id" if end=="I" else "n2_id"]==support
                    else f"toward {end} (root node {support})")
        raise ValueError(f"{selection} (node {node}) is not the supported end. Support is {location}. Choose Supported or {end}.")
    return end,support,clear_length+extra

