"""Independent force and work checks in relative coordinates (N, m, s)."""
import numpy as np
import openseespy.opensees as ops


class DynamicBalance:
    def __init__(self, conv, masses, modal, alpha_m, hht_alpha=None, preload_held=True):
        self.conv, self.modal, self.alpha_m = conv, modal, alpha_m
        self.preload_held = bool(preload_held)
        self.tags = list(ops.getNodeTags())
        self.index = {tag: i for i, tag in enumerate(self.tags)}
        self.physical = [self.index[n] for n in masses]
        self.mass = np.array([masses.get(n, np.zeros(6)) for n in self.tags])
        self.supports = []
        # Converter joint springs have a coincident fixed ground node. Report
        # its OpenSees reaction at the physical joint, including spring-only supports.
        spring_owner = {}
        for tag in conv._ground_nodes:
            for e in ops.getEleTags():
                ends = ops.eleNodes(e)
                if tag in ends:
                    owner = next((n for n in ends if n != tag and n in conv.nodes), None)
                    if owner is not None:
                        spring_owner[tag] = owner
                        break
        for tag in ops.getFixedNodes():
            fixed = np.isin(np.arange(1,7), ops.getFixedDOFs(tag))
            self.supports.append((tag, spring_owner.get(tag, tag), fixed, np.array(ops.nodeCoord(tag))))
        # Translational ground load carried directly by fixed DOFs also includes
        # those MP-constrained DOFs whose residual the converter transfers there.
        self.support_mass = np.zeros(3)
        axes = {"Z": (0,1), "X": (1,2), "Y": (2,0)}
        for tag, _, fixed, _ in self.supports:
            carried = self.mass[self.index[tag], :3].copy()
            for n in conv.rigid_slaves.get(tag, []):
                carried += self.mass[self.index[n], :3]
            for n, dofs in conv.eq_slaves.get(tag, []):
                for d in dofs:
                    if d < 3:
                        carried[d] += self.mass[self.index[n], d]
            if tag in conv.diaphragm_slave_map:
                axis, slaves = conv.diaphragm_slave_map[tag]
                constrained = getattr(conv, "diaphragm_constrained_dofs", {}).get(tag, axes[axis])
                for d in constrained:
                    if d < 3:
                        carried[d] += sum(self.mass[self.index[n], d] for n in slaves)
            self.support_mass += np.where(fixed[:3], carried, 0.)
        self.energy = np.zeros(3)  # input, damping, internal work relative to the preload
        self.previous = None
        self.alpha = 1. if hht_alpha is None else hht_alpha
        self.report = dict(status="unchecked", checked_increments=0, max_residual_N=[0.]*3,
                           max_residual_time_s=[0.]*3, absolute_tolerance_N=1., relative_tolerance=1.e-4,
                           peak_demand_N=[0.]*3, basis="change in support reactions vs absolute inertia and nodal damping",
                           integrator="HHT" if hht_alpha is not None else "Newmark")

    def reactions(self, *flags):
        ops.reactions(*flags)
        return np.array([ops.nodeReaction(n) for n in self.tags])

    def supports_now(self):
        nodes, base = {}, np.zeros(6)
        for tag, owner, fixed, xyz in self.supports:
            q = np.where(fixed, self.conv._node_reaction(tag), 0.)
            nodes[owner] = nodes.get(owner, 0.) + q
            base += q
            base[3:] += np.cross(xyz, q[:3])
        return nodes, base

    def capture(self, ground, force_ground, ext_force=None, force_ext_total=None, member_fef=None):
        u,v,a = (np.array([get(n) for n in self.tags]) for get in (ops.nodeDisp, ops.nodeVel, ops.nodeAccel))
        seismic = -self.mass * ground
        ext_arr = np.zeros_like(v) if ext_force is None else np.asarray(ext_force, dtype=float)
        external_input = seismic + ext_arr
        ext_total = np.sum(ext_arr, axis=0)[:3]
        force_ext_tot = ext_total if force_ext_total is None else np.asarray(force_ext_total, dtype=float)[:3]
        nodal_damping = self.alpha_m * self.mass*v
        # OpenSees 3.8 flag 2 returns ONLY Rayleigh damping. Flag 1 returns
        # dynamic residuals and includes inertia and the effective earthquake load.
        ops.reactions("-dynamic")
        _, total = self.supports_now()
        rayleigh = self.reactions("-rayleigh")
        _, base_damp = self.supports_now()
        modal_force = np.zeros_like(v)
        if self.modal is not None:
            mphi, coefficients = self.modal
            qdot = np.einsum("mij,ij->m", mphi, v[self.physical])
            modal_force[self.physical] = np.einsum("m,mij->ij", coefficients*qdot, mphi)
        # Element forces for the work integral are the actual global resisting
        # responses. Separate discrete viscous link/spring dashpots so their work
        # enters energy_damping rather than strain energy.
        if self.previous is None:
            visc_tags = getattr(self.conv, "_viscous_ele_tags", ())
            self.structural_eles = []
            self.viscous_eles = []
            for e in ops.getEleTags():
                pair = (e, [self.index[n] for n in ops.eleNodes(e)])
                if e in visc_tags:
                    self.viscous_eles.append(pair)
                else:
                    self.structural_eles.append(pair)
            self._support_by_tag = {tag: (fixed, xyz) for tag, _, fixed, xyz in self.supports}
        internal = np.zeros_like(v)
        for e, ii in self.structural_eles:
            internal[ii] += np.asarray(ops.eleForce(e)).reshape(-1, 6)
        if member_fef is not None:
            internal = internal + np.asarray(member_fef, dtype=float)
        visc_force = np.zeros_like(v)
        for e, ii in self.viscous_eles:
            fe = np.asarray(ops.eleForce(e)).reshape(-1, 6)
            visc_force[ii] += fe
            for row_k, idx_k in enumerate(ii):
                sup = self._support_by_tag.get(self.tags[idx_k])
                if sup is not None:
                    fixed, xyz = sup
                    qv = np.where(fixed, fe[row_k], 0.0)
                    base_damp = base_damp + qv
                    base_damp[3:] = base_damp[3:] + np.cross(xyz, qv[:3])
        damp = rayleigh + modal_force + visc_force
        ops.reactions()
        reactions, base = self.supports_now()
        kinetic = .5 * np.sum(self.mass*v*v)
        inertia = np.sum(self.mass*a, axis=0)[:3]
        other_demand = np.sum(self.mass*ground + nodal_damping + modal_force, axis=0)[:3]
        net_support = total[:3] + ext_total - other_demand
        if self.previous is None:
            self.initial_internal = internal.copy() if self.preload_held else np.zeros_like(internal)
            self.initial_kinetic = kinetic
            self.preload = (net_support - inertia) if self.preload_held else np.zeros(3)
        else:
            old_u,old_p,old_d,old_f = self.previous
            du = u-old_u
            self.energy += [.5*np.sum((external_input+old_p)*du), .5*np.sum((damp+old_d)*du),
                            np.sum((.5*(internal+old_f)-self.initial_internal)*du)]
            # Element stiffness/viscous damping forces are self-equilibrating
            # internally and included in support reactions at fixed ends.
            # HHT weights force and velocity, with unweighted new acceleration.
            # Newmark is the endpoint case, alpha=1.
            weighted = self.alpha*net_support + (1-self.alpha)*self.last_net_support
            demand = inertia + other_demand - ext_total
            residual = weighted-self.preload-inertia
            # HHT samples Path at t_n + alpha*dt. At a kink/cutoff this
            # differs from interpolating the two end loads of the increment.
            endpoint_ground = self.alpha*ground + (1-self.alpha)*self.last_ground
            residual -= (self.mass[:, :3].sum(axis=0) - self.support_mass) * (force_ground-endpoint_ground)[:3]
            endpoint_ext = self.alpha*ext_total + (1-self.alpha)*self.last_ext_total
            residual += (force_ext_tot - endpoint_ext)
            r = self.report
            r["max_residual_time_s"] = np.where(np.abs(residual) > r["max_residual_N"],
                                                 ops.getTime(), r["max_residual_time_s"]).tolist()
            r["max_residual_N"] = np.maximum(r["max_residual_N"], np.abs(residual)).tolist()
            peak_ref = np.maximum(np.abs(demand), np.abs(ext_total) + np.abs(inertia))
            r["peak_demand_N"] = np.maximum(r["peak_demand_N"], peak_ref).tolist()
            r["checked_increments"] += 1
            r["status"] = ("balanced" if np.all(np.array(r["max_residual_N"]) <=
                            r["absolute_tolerance_N"] + r["relative_tolerance"]*np.array(r["peak_demand_N"]))
                           else "exceeds_tolerance")
        self.previous = u,external_input,damp,internal
        self.last_net_support = net_support
        self.last_ground = ground
        self.last_ext_total = ext_total
        ei,ed,es = self.energy
        return (u[self.physical],v[self.physical],a[self.physical],reactions,base,base_damp,total,
                dict(energy_input=ei,energy_kinetic=kinetic,energy_damping=ed,energy_strain=es,
                     energy_residual=ei-(kinetic-self.initial_kinetic)-ed-es))

