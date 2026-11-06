"""Conservative frame-load transfer onto the generated, straight-sided Tet10 mesh.

The .mf load records remain the input. A source force and moment are represented
by a uniform plus linear traction over the member's actual cut section. Integrals
of the quadratic shape functions give consistent nodal forces, including negative
corner weights. This is a load introduction convention (a section resultant), not
a contact/point-bearing model. No node snapping or arbitrary tributary shares are
used. Curved isoparametric cuts require a different integration and are rejected.
"""

from dataclasses import dataclass
import numpy as np

if __package__:
    from .tet10 import EDGES, shape_functions
    from ..linear_static.element_library import get_rotation_matrix
else:
    from tet10 import EDGES, shape_functions
    from linear_static.element_library import get_rotation_matrix


def _rectangle(y0, y1, z0, z1):
    return np.array(((y0,z0),(y1,z0),(y1,z1),(y0,z1)), dtype=float)


def _cross2(a, b):
    return a[0]*b[1]-a[1]*b[0]


def _convex_parts(section, cardinal_offset):
    """Nonoverlapping convex polygons matching SolidMesher's section geometry."""
    kind = section.get('type', 'rectangular')
    if kind in ('circular', 'pipe'):
        raise ValueError('Solid section-load transfer requires straight-sided polygon sections; '
                         'curved circular/pipe section integration is not implemented.')
    if kind == 'i_section':
        h=float(section['h']); wt=float(section.get('w_top',.2)); wb=float(section.get('w_bot',.2))
        tt=float(section.get('t_top',.012)); tb=float(section.get('t_bot',.012)); tw=float(section.get('t_web',.008))
        parts=[_rectangle(-wb/2,wb/2,-h/2,-h/2+tb),
               _rectangle(-tw/2,tw/2,-h/2+tb,h/2-tt),
               _rectangle(-wt/2,wt/2,h/2-tt,h/2)]
    elif kind == 'tube':
        b=float(section.get('b',.15)); h=float(section.get('d',.2))
        tf=float(section.get('tf',.01)); tw=float(section.get('tw',.01))
        parts=[_rectangle(-b/2,b/2,-h/2,-h/2+tf),
               _rectangle(-b/2,b/2,h/2-tf,h/2),
               _rectangle(-b/2,-b/2+tw,-h/2+tf,h/2-tf),
               _rectangle(b/2-tw,b/2,-h/2+tf,h/2-tf)]
    elif kind == 'trapezoidal':
        h=float(section['d']); wt=float(section.get('w_top',.2)); wb=float(section.get('w_bot',.3))
        parts=[np.array(((-wb/2,-h/2),(wb/2,-h/2),(wt/2,h/2),(-wt/2,h/2)))]
    elif kind == 'arbitrary':
        polygon=np.asarray(section.get('vertices', []), dtype=float)
        if polygon.ndim != 2 or polygon.shape[1] != 2 or len(polygon) < 3:
            raise ValueError('Invalid arbitrary section polygon for solid load transfer.')
        # Ear clipping preserves concave outlines; a centroid fan would not.
        area=sum(_cross2(polygon[i],polygon[(i+1)%len(polygon)]) for i in range(len(polygon)))
        polygon=polygon if area > 0 else polygon[::-1]
        remaining=list(range(len(polygon))); parts=[]
        while len(remaining) > 3:
            for k, j in enumerate(remaining):
                i=remaining[k-1]; m=remaining[(k+1)%len(remaining)]
                tri=polygon[[i,j,m]]
                if _cross2(tri[1]-tri[0],tri[2]-tri[1]) <= 0:
                    continue
                def inside(p):
                    return all(_cross2(tri[(a+1)%3]-tri[a],p-tri[a]) >= -1e-14 for a in range(3))
                if any(inside(polygon[q]) for q in remaining if q not in (i,j,m)):
                    continue
                parts.append(tri); remaining.pop(k); break
            else:
                raise ValueError('Arbitrary solid section polygon is degenerate or self-intersecting.')
        parts.append(polygon[remaining])
    else:
        b=float(section.get('b', .3)); h=float(section.get('h', .3))
        parts=[_rectangle(-b/2,b/2,-h/2,h/2)]
    return [part + np.asarray(cardinal_offset) for part in parts]


def _clip(polygon, boundary, tolerance):
    """Clip a convex cut polygon against a CCW convex section polygon."""
    result=list(polygon)
    for a, b in zip(boundary, np.roll(boundary,-1,axis=0)):
        source=result; result=[]
        if not source:
            break
        previous=source[-1]; dp=_cross2(b-a,previous-a)
        for current in source:
            dc=_cross2(b-a,current-a)
            if (dc >= -tolerance) != (dp >= -tolerance):
                result.append(previous + (current-previous)*dp/(dp-dc))
            if dc >= -tolerance:
                result.append(current)
            previous=current; dp=dc
    return np.asarray(result)


# Positive degree-four triangle rule (weights sum to one).
_TRI=[]
for _a, _b, _w in ((.445948490915965,.108103018168070,.223381589678011),
                   (.091576213509771,.816847572980459,.109951743655322)):
    _TRI.extend(((np.array(q),_w) for q in ((_a,_a,_b),(_a,_b,_a),(_b,_a,_a))))


@dataclass
class _Section:
    indices: np.ndarray
    weights: np.ndarray
    first_moments: np.ndarray
    centroid: np.ndarray
    inertia_inverse: np.ndarray

    def forces(self, force, moment, application_point):
        moment_centroid = moment + np.cross(application_point-self.centroid, force)
        omega = self.inertia_inverse @ moment_centroid
        return self.weights[:,None]*force + np.cross(omega,self.first_moments)


class _Member:
    def __init__(self, dm, raw, section, cardinal_offset):
        self.raw=raw; self.id=raw['id']; self.dm=dm
        nodes={node['id']:node for node in dm.raw['nodes']}
        xyz=lambda n: np.array((n['x'],n['y'],n['z']), dtype=float)
        self.joint_i=xyz(nodes[raw['n1_id']]); self.joint_j=xyz(nodes[raw['n2_id']])
        self.p1=self.joint_i+np.asarray(raw.get('off_i',[0.,0.,0.]))
        self.p2=self.joint_j+np.asarray(raw.get('off_j',[0.,0.,0.]))
        self.length=float(np.linalg.norm(self.p2-self.p1))
        if self.length <= 0:
            raise ValueError(f'Solid load transfer: zero-length member {self.id}.')
        self.rotation=get_rotation_matrix(self.p1,self.p2,raw.get('beta',0.))
        self.parts=_convex_parts(section, cardinal_offset)
        self.coords=np.asarray([element['coords'] for element in dm.elements])
        self.local=(self.coords-self.p1) @ self.rotation.T
        self.ranges=np.stack((self.local[:,:4,0].min(axis=1),self.local[:,:4,0].max(axis=1)),axis=1)
        self.tolerance=max(self.length,np.linalg.norm(np.ptp(self.coords.reshape(-1,3),axis=0)))*1e-10
        midpoints=np.stack([(self.coords[:,a]+self.coords[:,b])/2 for a,b in EDGES],axis=1)
        self.affine=np.max(np.abs(self.coords[:,4:]-midpoints),axis=(1,2)) <= self.tolerance
        self.inverse=np.linalg.inv(np.stack((self.coords[:,0]-self.coords[:,3],
                                           self.coords[:,1]-self.coords[:,3],
                                           self.coords[:,2]-self.coords[:,3]),axis=2))
        self.cache={}

    def point(self, station):
        return self.p1 + station*self.rotation[0]

    def section(self, station):
        station=float(station)
        if station in self.cache:
            return self.cache[station]
        tol=self.tolerance
        if station < -tol or station > self.length+tol:
            raise ValueError(f'Solid point load on member {self.id} is outside its span.')
        # Half-open choice avoids counting coincident interior tetra faces twice.
        candidates=np.flatnonzero((self.ranges[:,0] <= station+tol) &
                                 (self.ranges[:,1] >= station-tol))
        sums={}; area=0.; first=np.zeros(3); inertia=np.zeros((3,3))
        for e in candidates:
            corners=self.local[e,:4]; lo,hi=self.ranges[e]
            if hi-station <= tol and station < self.length-tol:
                continue
            if station-lo <= tol and station >= self.length-tol:
                continue
            points=[]
            for a,b in EDGES:
                sa,sb=corners[a,0]-station,corners[b,0]-station
                if abs(sa) <= tol:
                    points.append(corners[a,1:])
                if abs(sb) <= tol:
                    points.append(corners[b,1:])
                if sa*sb < 0:
                    points.append((corners[a]+(corners[b]-corners[a])*(-sa)/(sb-sa))[1:])
            unique=[]
            for point in points:
                if not any(np.linalg.norm(point-other) <= tol for other in unique):
                    unique.append(point)
            if len(unique) < 3:
                continue
            polygon=np.asarray(unique); center=polygon.mean(axis=0)
            polygon=polygon[np.argsort(np.arctan2(polygon[:,1]-center[1],polygon[:,0]-center[0]))]
            for part in self.parts:
                clipped=_clip(polygon,part,tol*max(np.linalg.norm(np.ptp(part,axis=0)),tol))
                if len(clipped) < 3:
                    continue
                for k in range(1,len(clipped)-1):
                    triangle=clipped[[0,k,k+1]]
                    triangle_area=abs(_cross2(triangle[1]-triangle[0],triangle[2]-triangle[0]))/2
                    if triangle_area <= tol**2:
                        continue
                    if not self.affine[e]:
                        raise ValueError('Solid section-load transfer encountered a curved Tet10; '
                                         'curved section integration is not implemented.')
                    for barycentric,w in _TRI:
                        yz=barycentric @ triangle
                        point=self.p1 + np.array((station,*yz)) @ self.rotation
                        relative=point-self.point(station)
                        shape=shape_functions(self.inverse[e] @ (point-self.coords[e,3]))
                        dA=triangle_area*w
                        area+=dA; first+=relative*dA
                        inertia+=(np.dot(relative,relative)*np.eye(3)-np.outer(relative,relative))*dA
                        for index,N in zip(self.dm.elements[e]['node_indices'],shape):
                            values=sums.setdefault(index,np.zeros(4))
                            values[0]+=N*dA; values[1:]+=N*dA*relative
        if area <= tol**2:
            raise ValueError(f'Solid load transfer found no mesh section on member {self.id} at {station:g} m.')
        center=first/area
        inertia-=area*(np.dot(center,center)*np.eye(3)-np.outer(center,center))
        if np.linalg.eigvalsh(inertia).min() <= area*tol**2:
            raise ValueError(f'Solid load section on member {self.id} cannot transmit its moment.')
        indices=np.array(sorted(sums)); values=np.array([sums[i] for i in indices])
        result=_Section(indices,values[:,0]/area,values[:,1:]-values[:,0,None]*center,
                        self.point(station)+center,np.linalg.inv(inertia))
        self.cache[station]=result
        return result


class SolidFrameLoadTransfer:
    """Load records → Tet10 equivalent forces; load factors are applied once."""
    def __init__(self, dm, frame_elements, bbox, cardinal_offset):
        self.dm=dm; self.members={}; self.report=[]
        self.all_member_ids={element['id'] for element in dm.raw.get('elements',[])}
        sections={section['name']:section for section in dm.raw.get('sections',[])}
        # Build geometry lazily so an unloaded curved member can still be meshed.
        self.frame_elements={element['id']:element for element in frame_elements}
        self.sections=sections; self.bbox=bbox; self.cardinal_offset=cardinal_offset

    def member(self, uid):
        if uid not in self.frame_elements:
            if uid in self.all_member_ids:
                return None  # Member outside the requested submodel.
            raise ValueError(f'Solid load references unknown frame member {uid}.')
        if uid not in self.members:
            raw=self.frame_elements[uid]; sec=self.sections[raw['sec_name']]
            b,h=self.bbox(sec)
            self.members[uid]=_Member(self.dm,raw,sec,self.cardinal_offset(raw.get('cardinal',10),b,h))
        return self.members[uid]

    @staticmethod
    def _direction(direction, value, rotation, coord, point=False):
        d=str(direction).upper(); vector=np.zeros(3)
        if 'GRAVITY' in d:
            vector[2]=(-value if point else value)
            coord='Global'
        elif 'X' in d or '1' in d: vector[0]=value
        elif 'Y' in d or '2' in d: vector[1]=value
        elif 'Z' in d or '3' in d: vector[2]=value
        else: raise ValueError(f'Unknown solid member-load direction {direction!r}.')
        return vector if str(coord).upper() == 'GLOBAL' else rotation.T @ vector

    def _apply(self, result, section, force, moment, point, factor=1.):
        nodal=section.forces(np.asarray(force),np.asarray(moment),np.asarray(point))*factor
        np.add.at(result.reshape(-1,3),section.indices,nodal)

    def _member_load(self, result, load, scale):
        member=self.member(load['element_id'])
        if member is None:
            return
        zero=np.zeros(3); coord=load.get('coord','Global')
        if str(coord).upper() not in ('GLOBAL','LOCAL'):
            raise ValueError(f'Unknown solid load coordinates {coord!r}.')
        if load['type'] == 'member_point':
            station=float(load['dist'])*(member.length if load.get('is_rel',True) else 1.)
            vector=self._direction(load['dir'],float(load['force'])*scale,member.rotation,coord,point=True)
            kind=load.get('l_type','Force')
            if kind not in ('Force','Moment'):
                raise ValueError(f'Unsupported solid member point-load type {kind!r}.')
            self._apply(result,member.section(station),vector if kind=='Force' else zero,
                        vector if kind=='Moment' else zero,member.point(station))
            return
        kind=load.get('load_type','Force')
        if kind not in ('Force','Moment'):
            raise ValueError(f'Unsupported solid distributed-load type {kind!r}.')
        magnitudes=np.asarray(load.get('magnitudes',[0.,0.,0.,0.]),dtype=float)
        varying=np.any(magnitudes != 0.)
        if varying:
            knots=np.asarray(load.get('distances',[0.,.25,.75,1.]),dtype=float)
            if load.get('is_relative',True): knots=knots*member.length
            if knots.shape != magnitudes.shape or len(knots)<2 or np.any(np.diff(knots)<0) or not np.all(np.isfinite(knots)):
                raise ValueError('Solid distributed load requires matching ordered distances/magnitudes.')
            if knots[0]<-member.tolerance or knots[-1]>member.length+member.tolerance:
                raise ValueError('Solid distributed-load distances are outside the member span.')
            # Repeated distances describe jumps. Integrate each nonzero interval.
            intervals=[(a,b,ma,mb) for a,b,ma,mb in zip(knots[:-1],knots[1:],magnitudes[:-1],magnitudes[1:]) if b>a]
        else:
            defined=np.array([load.get('wx',0.),load.get('wy',0.),load.get('wz',0.)],dtype=float)*scale
            uniform=defined if str(coord).upper()=='GLOBAL' else member.rotation.T @ defined
            intervals=[(0.,member.length,0.,0.)]
        projection=1.
        if load.get('projected',False) and str(coord).upper()=='GLOBAL':
            delta=member.p2-member.p1
            projection=np.linalg.norm(delta[:2])/member.length
        stations=np.unique(member.local[:,:4,0])
        xi,wi=np.polynomial.legendre.leggauss(3)
        for a,b,ma,mb in intervals:
            breaks=np.r_[a,stations[(stations>a+member.tolerance)&(stations<b-member.tolerance)],b]
            breaks=np.unique(breaks)
            for left,right in zip(breaks[:-1],breaks[1:]):
                for x,w in zip(xi,wi):
                    s=(left+right)/2+(right-left)*x/2
                    if varying:
                        value=(ma+(mb-ma)*(s-a)/(b-a))*scale
                        vector=self._direction(load.get('load_direction','Gravity'),value,member.rotation,coord)
                    else:
                        vector=uniform
                    vector=vector*projection
                    self._apply(result,member.section(s),vector if kind=='Force' else zero,
                                vector if kind=='Moment' else zero,member.point(s),w*(right-left)/2)

    def _nodal_load(self, result, load, scale):
        if load.get('_solid_self_weight') or load.get('_solid_mesh_load'):
            index=self.dm.node_id_to_idx.get(load['node_id'])
            if index is None: raise ValueError('Generated solid nodal load references a missing mesh node.')
            result[index*3:index*3+3]+=np.array([load.get(k,0.) for k in ('fx','fy','fz')])*scale
            return
        uid=load['node_id']
        connected=[raw for raw in self.frame_elements.values() if uid in (raw['n1_id'],raw['n2_id'])]
        if not connected:
            all_connected=any(uid in (raw['n1_id'],raw['n2_id']) for raw in self.dm.raw.get('elements',[]))
            if all_connected: return  # Outside a selected submodel.
            raise ValueError(f'Solid nodal load references joint {uid} with no meshed member; cannot snap it.')
        force=np.array([load.get(k,0.) for k in ('fx','fy','fz')],dtype=float)*scale
        moment=np.array([load.get(k,0.) for k in ('mx','my','mz')],dtype=float)*scale
        # The original end section convention selects the member most aligned
        # with the resultant. Unlike the old heuristic, it integrates the exact
        # cap and accounts for force eccentricity relative to the source joint.
        direction=force/np.linalg.norm(force) if np.linalg.norm(force)>0 else np.zeros(3)
        members=[self.member(raw['id']) for raw in connected]
        member=max(members,key=lambda m:abs(np.dot(m.rotation[0],direction)))
        at_i=uid==member.raw['n1_id']; station=0. if at_i else member.length
        point=member.joint_i if at_i else member.joint_j
        self._apply(result,member.section(station),force,moment,point)

    def unit_nodal_load(self, node_id, component):
        """A unit original-joint force defines its conjugate average displacement."""
        if isinstance(component,bool) or component not in (0,1,2):
            raise ValueError('Solid joint displacement control supports U1, U2 or U3')
        result=np.zeros(self.dm.total_dofs)
        load={'type':'nodal','node_id':node_id,'pattern':'',('fx','fy','fz')[component]:1.}
        self._nodal_load(result,load,1.)
        if not np.any(result):
            raise ValueError('Controlled joint is outside the selected solid submodel')
        return result

    def build(self, active_patterns, include_self_weight=True):
        result=np.zeros(self.dm.total_dofs)
        self.report=[]
        coordinates=np.array([node['coords'] for node in self.dm.nodes])
        for load in self.dm.raw.get('loads',[]):
            if load.get('_solid_self_weight') and not include_self_weight:
                continue
            if load.get('pattern','') not in active_patterns:
                continue
            scale=float(active_patterns[load['pattern']])
            if scale==0.: continue
            kind=load.get('type')
            generated=load.get('_solid_self_weight') or load.get('_solid_mesh_load')
            before=result.copy() if not generated else None
            if kind=='nodal': self._nodal_load(result,load,scale)
            elif kind in ('member','member_dist','member_point'): self._member_load(result,load,scale)
            else:
                raise ValueError(f'Active load type {kind!r} is unsupported by frame-to-solid transfer.')
            if not generated:
                added=(result-before)[:len(self.dm.nodes)*3].reshape(-1,3)
                self.report.append({'type':kind,'pattern':load['pattern'],
                                    'element_id':load.get('element_id'), 'node_id':load.get('node_id'),
                                    'force':added.sum(axis=0).tolist(),
                                    'moment_about_origin':np.cross(coordinates,added).sum(axis=0).tolist()})
        if not np.all(np.isfinite(result)):
            raise ValueError('Solid load transfer produced non-finite forces.')
        self.dm.load_transfer_report=self.report
        return result
