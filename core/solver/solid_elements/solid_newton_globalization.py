"""Opt-in safeguarded cubic search, energy weighting and correction stabilization."""
import math
import numpy as np
from scipy.sparse import diags


class CubicBacktracking:
    def __init__(self, initial_value, initial_slope):
        if not math.isfinite(initial_value) or initial_value < 0:
            raise ValueError('Invalid initial line-search objective')
        self.initial=float(initial_value)
        self.slope=(float(initial_slope) if math.isfinite(initial_slope) and initial_slope<0
                    else -max(2*self.initial,np.finfo(float).tiny))
        self.previous=None

    def next(self, alpha, value):
        alpha=float(alpha)
        if not math.isfinite(alpha) or alpha<=0:
            raise ValueError('Line-search alpha must be finite and positive')
        proposal=.5*alpha
        if math.isfinite(value):
            residual=float(value)-self.initial-self.slope*alpha
            if self.previous is None:
                denominator=2*residual
                if denominator>0:
                    proposal=-self.slope*alpha*alpha/denominator
            else:
                old_alpha,old_value=self.previous
                difference=alpha-old_alpha
                if difference != 0:
                    first=residual/(alpha*alpha)
                    second=(old_value-self.initial-self.slope*old_alpha)/(old_alpha*old_alpha)
                    a=(first-second)/difference
                    b=first-a*alpha
                    candidates=[]
                    if abs(a)<=np.finfo(float).eps*max(abs(b),1.):
                        if b>0: candidates=[-self.slope/(2*b)]
                    else:
                        discriminant=b*b-3*a*self.slope
                        if discriminant>=0:
                            root=math.sqrt(discriminant)
                            candidates=[(-b+root)/(3*a),(-b-root)/(3*a)]
                    candidates=[item for item in candidates if math.isfinite(item) and 0<item<alpha]
                    if candidates:
                        proposal=min(candidates)
            self.previous=(alpha,float(value))
        return min(.5*alpha,max(.1*alpha,proposal))


class ResidualMerit:
    """Positive residual norm; energy mode uses diagonal compliance weights.

    Energy weighting is a correction-scale approximation, not a new material
    potential or a replacement for physical force/control acceptance criteria.
    Weights remain fixed throughout a line search.
    """
    def __init__(self, mode, tangent, reference, force_scale, control_scale=None):
        if mode not in ('legacy','energy'):
            raise ValueError('Unsupported solid residual merit')
        if mode=='legacy':
            self.weights=np.full(tangent.shape[0],1./float(force_scale)**2)
        else:
            diagonal=np.abs(tangent.diagonal())
            floor=max(float(np.max(diagonal)),1.)*1e-12
            compliance=1./np.maximum(diagonal,floor)
            energy=float(np.asarray(reference) @ (compliance*np.asarray(reference)))
            fallback=float(force_scale)**2*float(np.mean(compliance))*1e-12
            self.weights=compliance/max(energy,fallback,np.finfo(float).tiny)
        self.control_scale=control_scale

    def value(self, residual, control_error=0.):
        residual=np.asarray(residual)
        squared=float(residual @ (self.weights*residual))
        if self.control_scale is not None:
            squared+=(float(control_error)/self.control_scale)**2
        return math.sqrt(max(squared,0.))

    def slope(self, residual, force_direction, control_error=0., control_direction=0.):
        slope=-float(np.asarray(residual) @ (self.weights*np.asarray(force_direction)))
        if self.control_scale is not None:
            slope-=float(control_error)*float(control_direction)/self.control_scale**2
        return slope


def extra_convergence(criterion, iteration, correction_norm, displacement_tolerance,
                      energy_error, energy_tolerance):
    """Called only AFTER mandatory physical force/control equilibrium succeeds."""
    if criterion=='force':
        return True
    if criterion in ('legacy','displacement_increment'):
        return iteration==0 or correction_norm<=displacement_tolerance
    if criterion=='energy':
        return iteration==0 or energy_error<=energy_tolerance
    raise ValueError('Unsupported solid convergence criterion')


def stabilized_secant_tangent(tangent):
    """Stabilize in diagonal-normalized coordinates; physical forces unchanged.

    The returned shift is dimensionless. Congruently mapping the normalized
    Gershgorin shift back adds shift*abs(K_ii) to each physical diagonal, so
    penalty stiffness and changes in individual DOF units do not impose a
    uniform physical-unit shift on unrelated rows. An exactly zero diagonal
    lacks this scale and is rejected for the caller's full-Newton/cutback path.
    """
    symmetric=((tangent+tangent.T)*.5).tocsc()
    if not np.all(np.isfinite(symmetric.data)):
        raise ValueError('Cannot stabilize a nonfinite correction tangent')
    diagonal_scale=np.abs(symmetric.diagonal())
    if diagonal_scale.size==0 or np.any(diagonal_scale==0.):
        raise ValueError('Normalized secant correction requires nonzero diagonal scales')
    inverse=1./np.sqrt(diagonal_scale)
    D=diags(inverse)
    normalized=(D @ symmetric @ D).tocsc()
    if not np.all(np.isfinite(normalized.data)):
        raise ValueError('Nonfinite diagonal-normalized correction tangent')
    diagonal=normalized.diagonal()
    row_sum=np.asarray(abs(normalized).sum(axis=1)).ravel()
    lower=diagonal-(row_sum-np.abs(diagonal))
    shift=max(0.,.1-float(np.min(lower)))
    stabilized=symmetric+diags(shift*diagonal_scale)
    if not np.all(np.isfinite(stabilized.data)):
        raise ValueError('Nonfinite mapped normalized secant correction')
    return stabilized.tocsc(),shift


def requested_newton_changes(options):
    return (getattr(options,'newton_method','full')!='full' or
            getattr(options,'line_search_scheme','legacy')!='legacy' or
            getattr(options,'residual_merit','legacy')!='legacy' or
            getattr(options,'convergence_criterion','legacy')!='legacy' or
            bool(getattr(options,'secant_fallback',False)))
