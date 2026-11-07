"""Read existing editable-frame static cases for the independent solid solver.

No frame formulation is called and no .mf record is changed. A saved P-Delta
request uses objective total-Lagrangian continuum kinematics, rather than a
frame geometric-stiffness approximation. Joint displacement control is the
work-conjugate average of the existing consistent unit joint-force transfer.
"""

from dataclasses import dataclass,field
import numpy as np

from .nonlinear_solver import NewtonOptions
from .tet10 import EDGES,Tet10Kinematics


@dataclass
class SolidCasePlan:
    name: str
    case_type: str
    patterns: dict
    options: NewtonOptions
    load_factors: np.ndarray
    reference_load: np.ndarray
    load_application: str = 'Full Load'
    control_vector: np.ndarray = None
    target_displacement: float = None
    control_tolerance: float = None
    continue_from_case: str = None
    requested_geometry: str = 'None'
    geometric_nonlinearity: bool = False
    kinematics: str = 'small_strain'
    results_saved: str = 'Final State Only'
    min_saved_states: int = 1
    max_saved_states: int = 100
    save_positive_disp_only: bool = False
    notes: list = field(default_factory=list)


def _cases(raw):
    cases=raw.get('load_cases',[])
    by_name={case['name']:case for case in cases}
    if len(by_name)!=len(cases): raise ValueError('Solid case names must be unique')
    return by_name


def _initial_case(case):
    return case.get('nl_params',{}).get('continue_from_case',case.get('continue_from_case')) or None


def resolve_case_chain(raw,case_name):
    """Existing cases, predecessor first; reject missing cases and cycles."""
    cases=_cases(raw); chain=[]; visiting=set()
    def visit(name):
        if name in visiting: raise ValueError(f'Cyclic solid case continuation at {name!r}')
        if name not in cases: raise ValueError(f'Unknown solid load case {name!r}; combinations are not supported')
        case=cases[name]
        if case.get('type','Linear Static') not in ('Linear Static','Nonlinear Static'):
            raise ValueError(f'Solid continuum statics do not support case type {case.get("type")!r}')
        visiting.add(name)
        predecessor=_initial_case(case)
        if predecessor: visit(predecessor)
        visiting.remove(name); chain.append(case)
    visit(case_name)
    geometry=[]
    for case in chain:
        requested=case.get('geom_nonlin','None')
        if requested not in ('None','P-Delta','Large Displacements','Corotational'):
            raise ValueError(f'Unsupported continuum geometric request {requested!r}')
        geometry.append(requested!='None')
    if len(set(geometry))>1:
        raise ValueError('Solid case continuation mixes small-strain and total-Lagrangian states')
    return chain


def _positive_integer(value,name):
    if isinstance(value,(bool,np.bool_)) or int(value)!=value or value<1:
        raise ValueError(f'{name} must be a positive integer')
    return int(value)


def _positive(value,name):
    value=float(value)
    if not np.isfinite(value) or value<=0: raise ValueError(f'{name} must be finite and positive')
    return value


def _saved_limit(value):
    if isinstance(value,(bool,np.bool_)) or int(value)!=value:
        raise ValueError('max_saved_states must be an integer')
    return int(value)


def select_saved_steps(plan,steps):
    """Choose existing accepted states; never manufacture minimum-count states.

    Return the selected existing records in their original order, without
    mutating them. Caller must retain full accepted diagnostics separately.
    Positive maximums bound saved states; zero/negative means keep all. For a
    one-state limit the final accepted state takes priority. Larger limits
    retain both endpoints and evenly sample intervening accepted records.
    A Final State Only caller can attach its actual final result snapshot to
    the last diagnostic record before selection; no constitutive re-evaluation
    or interpolation is performed here.
    """
    if plan.save_positive_disp_only:
        raise ValueError('Positive-only solid history filtering is not implemented')
    states=list(steps)
    if not states: return []
    if plan.results_saved=='Final State Only': return [states[-1]]
    if plan.results_saved!='Multiple States':
        raise ValueError(f'Unsupported solid result storage setting {plan.results_saved!r}')
    maximum=_saved_limit(plan.max_saved_states)
    if maximum<=0 or len(states)<=maximum: return states
    if maximum==1: return [states[-1]]
    indices=np.rint(np.linspace(0,len(states)-1,maximum)).astype(int)
    return [states[index] for index in indices]


def _case_patterns(raw,case):
    defined={pattern['name'] for pattern in raw.get('load_patterns',[])}
    factors={}
    for item in case.get('loads',[]):
        if not isinstance(item,(list,tuple)) or len(item)!=2:
            raise ValueError('Solid static cases require existing [pattern,factor] load records')
        name,factor=item; factor=float(factor)
        if name not in defined: raise ValueError(f'Unknown load pattern {name!r} in solid case')
        if not np.isfinite(factor): raise ValueError('Solid load-pattern factors must be finite')
        factors[name]=factors.get(name,0.)+factor
    return factors


def _case_load_vector(dm,patterns):
    transfer=getattr(dm,'solid_load_transfer',None)
    if transfer is None:
        raise ValueError('Existing frame cases require a generated mesh with solid load transfer')
    vector=transfer.build(patterns,include_self_weight=False)
    multiplier=sum(float(pattern.get('sw_mult',0.))*patterns.get(pattern['name'],0.)
                   for pattern in dm.raw.get('load_patterns',[]))
    if multiplier:
        for element in dm.elements:
            material=element['material']
            density=float(material.get('rho',0.)) if isinstance(material,dict) else float(getattr(material,'rho',0.))
            if not np.isfinite(density) or density<0:
                raise ValueError('Solid self-weight density must be finite and nonnegative')
            if density==0: continue
            coordinates=np.asarray(element['coords'])
            if element.get('element_type') == 'Hex8 B-bar':
                from .hex8 import Hex8Kinematics
                body=Hex8Kinematics(coordinates).body_force([0.,0.,-density*multiplier])
            else:
                midpoints=np.array([(coordinates[a]+coordinates[b])/2 for a,b in EDGES])
                scale=np.linalg.norm(np.ptp(coordinates,axis=0))
                affine=np.allclose(coordinates[4:],midpoints,rtol=0,atol=scale*1e-12)
                body=Tet10Kinematics(coordinates,quadrature='four' if affine else 'duffy4').body_force([0.,0.,-density*multiplier])
            dofs=(np.array(element['node_indices'])[:,None]*3+np.arange(3)).ravel()
            np.add.at(vector,dofs,body)
    return vector


def plan_solid_case(dm,case_name):
    """Translate saved case parameters and assemble its actual reference vector."""
    chain=resolve_case_chain(dm.raw,case_name); case=chain[-1]
    nonlinear=case.get('type','Linear Static')=='Nonlinear Static'
    parameters=case.get('nl_params',{})
    if not isinstance(parameters,dict): raise ValueError('nl_params must be an existing case parameter dictionary')
    mode=parameters.get('load_application',case.get('load_application','Full Load'))
    if mode not in ('Full Load','Displacement Control'):
        raise ValueError(f'Unsupported solid load application {mode!r}')
    if not nonlinear and mode!='Full Load':
        raise ValueError('Solid displacement control requires a Nonlinear Static case')
    predecessor=_initial_case(case)
    if predecessor and mode=='Full Load':
        raise ValueError('Full-load solid case continuation is not implemented; it must not reset the previous material state')
    geometry=case.get('geom_nonlin','None')
    if geometry not in ('None','P-Delta','Large Displacements','Corotational'):
        raise ValueError(f'Unsupported continuum geometric request {geometry!r}')
    geometric=geometry!='None'
    if geometric and not nonlinear:
        raise ValueError('Continuum geometric nonlinearity requires a Nonlinear Static case')
    increments=_positive_integer(parameters.get('max_total_steps',200),'max_total_steps') if nonlinear else 1
    max_iterations=_positive_integer(parameters.get('max_nr_iter',40),'max_nr_iter')
    convergence=_positive(parameters.get('iter_conv_tol',1e-4),'iter_conv_tol')
    if nonlinear and not parameters.get('use_iteration',True):
        raise ValueError('Nonlinear solid equilibrium requires Newton iterations')
    minimum=_positive(parameters.get('min_step_frac',1e-4),'min_step_frac')
    if minimum>1: raise ValueError('min_step_frac must not exceed one')
    results_saved=parameters.get('results_saved','Final State Only')
    if results_saved not in ('Final State Only','Multiple States'):
        raise ValueError(f'Unsupported solid result storage setting {results_saved!r}')
    options=NewtonOptions(max_iterations=max_iterations,relative_force_tolerance=convergence,
                          line_search=bool(parameters.get('use_line_search',False)),
                          line_search_steps=12 if parameters.get('use_line_search',False) else 1,
                          max_cutbacks=12 if parameters.get('auto_cutback',True) else 0,
                          minimum_step=minimum,store_history=results_saved=='Multiple States')
    patterns=_case_patterns(dm.raw,case)
    plan=SolidCasePlan(name=case['name'],case_type=case.get('type','Linear Static'),
                       patterns=patterns,options=options,load_factors=np.arange(1,increments+1,dtype=float)/increments,
                       reference_load=_case_load_vector(dm,patterns),load_application=mode,
                       continue_from_case=predecessor,requested_geometry=geometry,
                       geometric_nonlinearity=geometric,kinematics='total_lagrangian' if geometric else 'small_strain',
                       results_saved=results_saved,
                       min_saved_states=_positive_integer(parameters.get('min_saved_states',1),'min_saved_states'),
                       max_saved_states=_saved_limit(parameters.get('max_saved_states',100)),
                       save_positive_disp_only=bool(parameters.get('save_positive_disp_only',False)))
    if plan.max_saved_states>0 and plan.min_saved_states>plan.max_saved_states:
        raise ValueError('Minimum saved solid states exceed the maximum')
    if plan.save_positive_disp_only:
        raise ValueError('Positive-only solid history filtering is not implemented')
    if geometric:
        plan.notes.append(f'Saved {geometry} request uses total-Lagrangian Tet10 continuum kinematics, '
                          'not the protected frame formulation. Reference-strain material laws retain their stated limits.')
    if nonlinear:
        plan.notes.append('Frame hinge/event/fiber settings do not define continuum materials; '
                          'the saved increment count and Newton force tolerance are retained.')
    if mode=='Displacement Control':
        node=parameters.get('disp_control_node_id',case.get('disp_control_node_id'))
        direction=parameters.get('disp_control_dof',case.get('disp_control_dof','U1'))
        if direction not in ('U1','U2','U3'):
            raise ValueError('Solid joint displacement control currently supports U1, U2 or U3')
        if node is None: raise ValueError('Solid displacement control requires the existing monitored joint ID')
        target=float(parameters.get('disp_control_magnitude',case.get('disp_control_magnitude',0.1)))
        if not np.isfinite(target): raise ValueError('Monitored joint displacement must be finite')
        plan.control_vector=dm.solid_load_transfer.unit_nodal_load(node,int(direction[1])-1)
        plan.target_displacement=target
        plan.control_tolerance=_positive(parameters.get('disp_control_tol',case.get('disp_control_tol',1e-6)),'disp_control_tol')
        if not np.any(plan.reference_load):
            raise ValueError('Solid displacement control requires a nonzero reference case load')
        plan.notes.append('Displacement target is absolute. The conjugate joint section average is controlled; '
                          'the actual case load multiplier is solved independently of path progress.')
    return plan
