"""Independent Timoshenko reference for the existing clamped/propped RC beam.

This is a beam-theory comparison for the additive concrete/axial-bar model,
not an experimental concrete fracture benchmark. No solid assembly code is used.
"""


def reference_parameters():
    # Exact scalar geometry/material/catalogue from the unchanged acceptance
    # model (also preserved in tests/fixtures/solid_existing_beam.mf).
    L,b,h=12.,.3,.6
    Ec,nu,Es=31999999999.999996,.2,199900000000.
    bar_area,bar_diameter,tie_diameter,cover=.0006452,.028575,.0127,.05
    z=h/2-cover-tie_diameter-bar_diameter/2
    # Three bars each along top/bottom; four along each side including corners.
    # The ten unique bar centres have z=±z (six), ±z/3 (four).
    EI=Ec*b*h**3/12+Es*bar_area*(6*z*z+4*(z/3)**2)
    kGA=Ec/(2*(1+nu))*(5/6)*b*h
    # Propped cantilever compatibility: A is the cantilever point compliance,
    # D point-to-tip reciprocity, B tip compliance. Eliminate the right prop.
    A=L**3/(24*EI)+L/(2*kGA)
    D=5*L**3/(48*EI)+L/(2*kGA)
    B=L**3/(3*EI)+L/kGA
    return {'length_m':L,'width_m':b,'height_m':h,'concrete_E_Pa':Ec,
            'concrete_nu':nu,'steel_E_Pa':Es,'bar_area_m2':bar_area,
            'unique_bars_per_section':10,'extreme_bar_z_m':z,
            'EI_Nm2':EI,'kGA_N':kGA,'compliance_m_per_N':A-D*D/B,
            'formula':'C=A-D^2/B; A=L^3/(24EI)+L/(2kGA); D=5L^3/(48EI)+L/(2kGA); B=L^3/(3EI)+L/kGA',
            'convention':'Additive concrete and axial steel; concrete replaced by bars is not subtracted.'}


def relative_force_error(displacement,force):
    expected=displacement/reference_parameters()['compliance_m_per_N']
    return (force/expected-1.) if expected else 0.
