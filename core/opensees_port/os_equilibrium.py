"""Independent global equilibrium of accepted static states, in N and N m."""
import math
import numpy as np

COMPONENTS = ("Fx","Fy","Fz","Mx","My","Mz")
POLICY = {"version":1,"absolute_force_N":1., "absolute_moment_Nm":1.,
          "relative":1e-4,"scale":"absolute signed applied component; zero uses the absolute tolerance"}

def check(applied,reaction,count,**where):
    for k in range(count):
        a,r=float(applied[k]),float(reaction[k])
        residual=a+r
        threshold=(POLICY["absolute_force_N"] if k<3 else POLICY["absolute_moment_Nm"])+POLICY["relative"]*abs(a)
        if not (math.isfinite(a) and math.isfinite(r) and math.isfinite(residual)) or abs(residual)>threshold:
            def number(v): return v if math.isfinite(v) else str(v)
            return dict(**where,outcome="invalid_equilibrium",component=COMPONENTS[k],
                        applied=number(a),reaction=number(r),residual=number(residual),
                        units="N" if k<3 else "N m",threshold=number(threshold))
    return None

class StaticBalance:
    def __init__(self,conv,ops):
        self.ops,self.conv=ops,conv
        self.linear=conv._transf_kind=="Linear"
        self.report=dict(policy=POLICY,checked_components=list(COMPONENTS[:6 if self.linear else 3]),
                         moment_basis="about global origin, initial geometry" if self.linear else
                         "global forces only: finite-rotation / P-Delta moments are not initial-geometry resultants",
                         checked_increments=0,max_absolute_residual=[0.]*(6 if self.linear else 3),status="unchecked")
    def prepare(self):
        o=self.ops; self.patterns={}
        for tag in o.getPatterns():
            value=np.zeros(6)
            nodes=o.getNodeLoadTags(tag); loads=o.getNodeLoadData(tag)
            if len(loads)!=6*len(nodes): raise ValueError("unsupported nodal load dimension")
            for i,node in enumerate(nodes):
                f=np.array(loads[i*6:i*6+6])
                if not self.linear and any(f[3:]):
                    raise ValueError("finite-rotation balance for an applied nodal couple is not supported")
                value+=f
                value[3:]+=np.cross(o.nodeCoord(node),f[:3])
            tags=o.getEleLoadTags(tag); classes=o.getEleLoadClassTags(tag); data=o.getEleLoadData(tag)
            if any(k!=5 for k in classes) or len(data)!=3*len(tags):
                raise ValueError("unsupported element load; only emitted 3D beamUniform loads can be balanced")
            for i,el in enumerate(tags):
                ni,nj=o.eleNodes(el); a,b=np.array(o.nodeCoord(ni)),np.array(o.nodeCoord(nj))
                wy,wz,wx=data[3*i:3*i+3]; axes=self.conv.segment_axes[el]
                f=(wx*axes[0]-wy*axes[2]+wz*axes[1])*np.linalg.norm(b-a)
                value[:3]+=f; value[3:]+=np.cross((a+b)/2,f)
            self.patterns[tag]=value
        self.supports=[]
        for tag in o.getFixedNodes():
            fixed=set(o.getFixedDOFs(tag)); mask=np.array([i+1 in fixed for i in range(6)])
            self.supports.append((tag,mask,tuple(map(float,o.nodeCoord(tag)))))
    def reactions(self):
        self.ops.reactions()
        r=np.zeros(6)
        for tag,mask,(x,y,z) in self.supports:
            q=np.where(mask,self.conv._node_reaction(tag),0.)
            fx,fy,fz=q[:3].tolist()
            # Same x × F about the global origin, without array broadcasting.
            r+=q
            r[3:]+=(y*fz-z*fy,z*fx-x*fz,x*fy-y*fx)
        return r
    def increment(self,**where):
        applied=sum((float(self.ops.getLoadFactor(t))*v for t,v in self.patterns.items()),start=np.zeros(6))
        reactions=self.reactions()
        n=len(self.report["checked_components"])
        failure=check(applied,reactions,n,**where)
        self.report["checked_increments"]+=1
        if failure:
            failure["pattern_factors"]={str(t):self.ops.getLoadFactor(t) for t in self.patterns}
            self.report.update(status="invalid_equilibrium",failure=failure)
        else:
            self.report["max_absolute_residual"]=np.maximum(self.report["max_absolute_residual"],np.abs(applied[:n]+reactions[:n])).tolist()
            self.report["status"]="balanced"
        return reactions.tolist(),failure
