"""Opt-in frozen Newton and limited-memory inverse-Broyden corrections.

This module changes correction models only. The caller must evaluate physical
forces/material trials and enforce equilibrium independently on every iteration.
"""
import numpy as np
from scipy.sparse import bmat, csc_matrix, diags
from scipy.sparse.linalg import splu

from core.solver.solid_elements.solid_run_control import measure


class InvalidBroydenUpdate(ValueError):
    pass


class InverseBroyden:
    """Second inverse Broyden update: H += (s-Hy) y.T / (y.T y).

    Rank-one pairs are limited in count and applied in insertion order. The
    method requires no transposed solve from an optional sparse backend.
    """
    def __init__(self, base_solve, memory=5):
        if isinstance(memory, bool) or not isinstance(memory, int) or memory < 1:
            raise ValueError('Broyden memory must be a positive integer')
        self.base_solve = base_solve
        self.memory = memory
        self.updates = []

    def solve(self, rhs):
        rhs = np.asarray(rhs, dtype=float)
        answer = np.asarray(self.base_solve(rhs), dtype=float).copy()
        for left, right in self.updates:
            answer += np.outer(left, right @ rhs) if rhs.ndim == 2 else left*(right @ rhs)
        if not np.all(np.isfinite(answer)):
            raise InvalidBroydenUpdate('Nonfinite inverse-Broyden correction')
        return answer

    def update(self, displacement_change, equation_change):
        s,y = np.asarray(displacement_change,dtype=float), np.asarray(equation_change,dtype=float)
        if s.ndim != 1 or y.shape != s.shape or not np.all(np.isfinite(s)) or not np.all(np.isfinite(y)):
            raise InvalidBroydenUpdate('Invalid inverse-Broyden secant vectors')
        denominator = float(y @ y)
        if denominator <= np.finfo(float).tiny or np.linalg.norm(s) <= np.finfo(float).tiny:
            raise InvalidBroydenUpdate('Degenerate inverse-Broyden secant update')
        if len(self.updates) >= self.memory:
            self.updates.pop(0)
        hy = self.solve(y)
        left, right = s-hy, y/denominator
        # Huge rank corrections indicate an unreliable secant, commonly after
        # near-zero force changes or a badly scaled/invalid update.
        amplification = np.linalg.norm(left)*np.linalg.norm(right)
        base_amplification = max(np.linalg.norm(hy)/np.linalg.norm(y), 1e-30)
        if not np.isfinite(amplification) or amplification > 1e6*base_amplification:
            raise InvalidBroydenUpdate('Unbounded inverse-Broyden secant update')
        self.updates.append((left.copy(),right.copy()))

    def clear(self):
        self.updates.clear()


class NewtonCorrectionModel:
    def __init__(self, method='full', refresh_interval=3, memory=5, backend=None, log=None):
        if method not in ('full','modified','broyden'):
            raise ValueError('Unsupported solid Newton correction model')
        if isinstance(refresh_interval,bool) or not isinstance(refresh_interval,int) or refresh_interval < 1:
            raise ValueError('Newton refresh interval must be a positive integer')
        self.method=method
        self.refresh_interval=refresh_interval
        self.memory=memory
        self.backend=backend
        self.log=log or (lambda message:None)
        self.last_refresh=None
        self.inverse=None
        self.inverse_scale=None
        self.reference_scale=None
        self.control_scale=None
        self.bordered=False
        self.factorizations=0
        self.restarts=0
        self._force_refresh=True

    def needs_refresh(self, iteration):
        return (self._force_refresh or self.inverse is None or self.method=='full' or
                iteration-self.last_refresh >= self.refresh_interval)

    def restart_full(self, reason):
        self.log(f'Newton correction restart: full Newton; {reason}')
        self.method='full'
        self.inverse=None
        self._force_refresh=True
        self.restarts+=1

    def _factor(self, matrix, boundary_key):
        with measure('factorization'):
            if self.backend is not None:
                self.backend.numeric_factorization(matrix,boundary_key)
                factor=self.backend
            else:
                factor=splu(matrix.tocsc())
        def solve(rhs):
            with measure('back_substitution'):
                return factor.solve(rhs)
        return solve

    def refresh(self, tangent, iteration, reference=None, control=None, boundary_key=None):
        tangent=tangent.tocsc()
        diagonal=np.abs(tangent.diagonal())
        inverse=1./np.sqrt(np.maximum(diagonal,max(float(diagonal.max()),1.)*1e-12))
        D=diags(inverse)
        scaled=(D @ tangent @ D).tocsc()
        self.inverse_scale=inverse
        self.bordered=reference is not None
        if not self.bordered:
            base=self._factor(scaled,boundary_key)
        else:
            reference=np.asarray(reference,dtype=float)
            control=np.asarray(control,dtype=float)
            p,c=reference*inverse,control*inverse
            pn,cn=float(np.linalg.norm(p)),float(np.linalg.norm(c))
            if not np.isfinite(pn) or not np.isfinite(cn) or pn==0 or cn==0:
                raise ValueError('Displacement control requires nonzero free reference and control vectors')
            p,c=p/pn,c/cn
            self.reference_scale,self.control_scale=pn,cn
            try:
                solve=self._factor(scaled,boundary_key)
                b=solve(p)
                denominator=float(c @ b)
                threshold=100*np.finfo(float).eps*np.linalg.norm(c)*np.linalg.norm(b)
                if not np.all(np.isfinite(b)) or abs(denominator)<=threshold:
                    raise ValueError('Singular frozen displacement-control denominator')
                def base(rhs):
                    a=solve(rhs[:-1])
                    delta=(rhs[-1]-c @ a)/denominator
                    return np.r_[a+b*delta,delta] if rhs.ndim==1 else np.vstack((a+b[:,None]*delta,delta))
            except (RuntimeError,ValueError) as failure:
                self.log(f'Frozen correction fallback: pivot-checked scaled bordered SciPy solve; {failure}')
                augmented=bmat([[scaled,csc_matrix((-p)[:,None])],
                                [csc_matrix(c[None,:]),csc_matrix((1,1))]],format='csc')
                with measure('factorization'):
                    lu=splu(augmented)
                    pivots=np.abs(lu.U.diagonal())
                    if not np.all(np.isfinite(pivots)) or pivots.min()<=100*np.finfo(float).eps*pivots.max():
                        raise ValueError('Rank-deficient frozen bordered tangent')
                def base(rhs):
                    with measure('back_substitution'):
                        return lu.solve(rhs)
        self.inverse=InverseBroyden(base,self.memory)
        self.last_refresh=iteration
        self._force_refresh=False
        self.factorizations+=1

    def correction(self, residual, control_error=None):
        rhs=np.asarray(residual,dtype=float)*self.inverse_scale
        if self.bordered:
            rhs=np.r_[rhs,float(control_error)/self.control_scale]
        answer=self.inverse.solve(rhs)
        return (answer[:-1]*self.inverse_scale,float(answer[-1]/self.reference_scale)) if self.bordered else (
            answer*self.inverse_scale,0.)

    def accepted_trial(self, correction, delta_factor, force_change, reference=None, control=None):
        if self.method!='broyden':
            return
        s=np.asarray(correction)/self.inverse_scale
        y=np.asarray(force_change)*self.inverse_scale
        if self.bordered:
            y=(np.asarray(force_change)-float(delta_factor)*reference)*self.inverse_scale
            s=np.r_[s,float(delta_factor)*self.reference_scale]
            y=np.r_[y,float(control @ correction)/self.control_scale]
        try:
            self.inverse.update(s,y)
        except InvalidBroydenUpdate as failure:
            self.restart_full(str(failure))
