import numpy as np
import pytest
from core.opensees_port.os_integration import cantilever_support, joint_spring_stiffness

def test_tip_spring_consistency_including_nonzero_and_partial_restraints():
    nodes={1:dict(x=0,y=0,z=0,restraints=[True]*6),2:dict(x=0,y=0,z=1,restraints=[False]*6)}
    frame=dict(id=1,n1_id=1,n2_id=2)
    root=lambda: cantilever_support(frame,nodes,{1:frame},[True,False,True,False,True,False])
    zeros=np.zeros((6,6))
    for value in (None,zeros.tolist()):
        nodes[2]["spring_matrix"]=value
        assert joint_spring_stiffness(value) is None and root()[:2]==("I",1)
    nodes[2]["spring_matrix"]=(np.eye(6)*1e-20).tolist()
    with pytest.raises(ValueError,match="partial restraint, spring"):root()
    nodes[2].update(spring_matrix=None,restraints=[True,False,False,False,False,False])
    with pytest.raises(ValueError,match="partial restraint, spring"):root()
    with pytest.raises(ValueError,match="6 by 6"):joint_spring_stiffness([])
