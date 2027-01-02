"""Native integration acceptance is independent of legacy member permissions."""
import copy
import unittest
import numpy as np

from core.opensees_port.os_integration import quadrature, check_emission
from validation.peerV3.mechanism_policy import require_positive_integration


class TestPhysicalIntegration(unittest.TestCase):
    def test_in_span_signed_radau_including_legacy_permission(self):
        for options in ({}, {"allow_signed_hinge_radau": False},
                        {"allow_signed_hinge_radau": True}):
            x,w=quadrature("HingeRadau",1.2,6,.294,.294,**options)
            np.testing.assert_allclose(w,[.294,.882,-.576,-.576,.882,.294],rtol=0,atol=1e-14)
            r=dict(segment_length_m=1.2,emitted_rule="HingeRadau",hinge_lengths_m=[.294,.294],
                   stations_m=x.tolist(),weights_m=w.tolist(),verified=True,**options)
            check_emission(r,x,w)
            with self.assertRaisesRegex(ValueError,"positive"):require_positive_integration([r])
            for k,index,value in [('weights_m',1,-w[1]),('weights_m',3,w[3]+.001),
                                  ('stations_m',3,-.01),('stations_m',4,float('nan')),
                                  ('stations_m',0,.01)]:
                bad=copy.deepcopy(r);bad[k][index]=value
                with self.assertRaises(ValueError):check_emission(bad,x,w)

    def test_outside_and_zero_interior_span_are_rejected(self):
        for flag in (False,True):
            with self.assertRaisesRegex(ValueError,"outside"):
                quadrature("HingeRadau",1.2,6,.51,.51,allow_signed_hinge_radau=flag)
            with self.assertRaisesRegex(ValueError,"interior span"):
                quadrature("HingeRadau",1.2,6,.15,.15,allow_signed_hinge_radau=flag)
            with self.assertRaises(ValueError):
                quadrature("CantileverRadau",1.2,3,.35,0,1,allow_signed_hinge_radau=flag)
