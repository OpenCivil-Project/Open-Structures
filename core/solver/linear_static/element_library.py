import numpy as np

def get_local_stiffness_matrix(E, G, A, J, I22, I33, As2, As3, L, L_tor=None):
    """
    Calculates the complete 12x12 Timoshenko 3D Frame stiffness matrix.
    Includes Axial, Torsion, and bi-axial Bending with Shear Deformation.
    """
    """
    L      : Clear Length (for Bending/Shear/Axial)
    L_tor  : Torsional Length (usually Center-to-Center to match SAP2000)
    """
    if L == 0: return np.eye(12) * 1e12                         
    if L_tor is None:
        L_tor = L
                                      
    phi_y = (12 * E * I33) / (G * As2 * L**2) if As2 > 0 else 0.0
    phi_z = (12 * E * I22) / (G * As3 * L**2) if As3 > 0 else 0.0
    
    k = np.zeros((12, 12))
    
    EA_L = E * A / (L_tor if L_tor else L)
    k[0, 0] =  EA_L;  k[0, 6] = -EA_L
    k[6, 0] = -EA_L;  k[6, 6] =  EA_L
    
    GJ_L = G * J / L_tor
    k[3, 3] =  GJ_L;  k[3, 9] = -GJ_L
    k[9, 3] = -GJ_L;  k[9, 9] =  GJ_L
    
    EI33 = E * I33
    L2 = L * L
    L3 = L * L * L
    Py = 1 + phi_y
    
    k1_z = (12 * EI33) / (L3 * Py)                    
    k2_z = (6 * EI33) / (L2 * Py)                    
    k3_z = ((4 + phi_y) * EI33) / (L * Py)          
    k4_z = ((2 - phi_y) * EI33) / (L * Py)          
    
    k[1, 1] =  k1_z
    k[1, 5] =  k2_z
    k[1, 7] = -k1_z
    k[1, 11]=  k2_z
    
    k[5, 1] =  k2_z
    k[5, 5] =  k3_z
    k[5, 7] = -k2_z
    k[5, 11]=  k4_z                            
    
    k[7, 1] = -k1_z
    k[7, 5] = -k2_z
    k[7, 7] =  k1_z
    k[7, 11]= -k2_z
    
    k[11, 1] =  k2_z
    k[11, 5] =  k4_z
    k[11, 7] = -k2_z
    k[11, 11]=  k3_z

    EI22 = E * I22
    Pz = 1 + phi_z
    
    k1_y = (12 * EI22) / (L3 * Pz)
    k2_y = (6 * EI22) / (L2 * Pz)
    k3_y = ((4 + phi_z) * EI22) / (L * Pz)
    k4_y = ((2 - phi_z) * EI22) / (L * Pz)
    
    k[2, 2] =  k1_y
    k[2, 4] = -k2_y                      
    k[2, 8] = -k1_y
    k[2, 10]= -k2_y
    
    k[4, 2] = -k2_y
    k[4, 4] =  k3_y
    k[4, 8] =  k2_y
    k[4, 10]=  k4_y
    
    k[8, 2] = -k1_y
    k[8, 4] =  k2_y
    k[8, 8] =  k1_y
    k[8, 10]=  k2_y
    
    k[10, 2]= -k2_y
    k[10, 4]=  k4_y
    k[10, 8]=  k2_y
    k[10, 10]= k3_y
    
    return k

def _planar_timoshenko_mass(m_trans, rho_rot, I_bend, phi, L):
    """4x4 consistent mass of a Timoshenko beam in one bending plane.

    DOF order [v_i, theta_i, v_j, theta_j] with theta = +dv/dx (Euler-Bernoulli limit).
    Translational part uses the shear-corrected Hermitian shape functions (Archer 1965 /
    Przemieniecki 1968, eq. 11.55); rotary part (rho*I) eq. 11.57. phi = 12EI/(kGAL^2).
    For phi = 0 and rho_rot = 0 this is exactly the classic (mL/420)[156, 22L, 54, -13L, ...].
    """
    P = 1.0 + phi
    c_t = m_trans * L / (420.0 * P * P)
    m11 = (156.0 + 294.0 * phi + 140.0 * phi ** 2) * c_t
    m12 = (22.0 + 38.5 * phi + 17.5 * phi ** 2) * L * c_t
    m13 = (54.0 + 126.0 * phi + 70.0 * phi ** 2) * c_t
    m14 = (-13.0 - 31.5 * phi - 17.5 * phi ** 2) * L * c_t
    m22 = (4.0 + 7.0 * phi + 3.5 * phi ** 2) * L * L * c_t
    m23 = (13.0 + 31.5 * phi + 17.5 * phi ** 2) * L * c_t
    m24 = (-3.0 - 7.0 * phi - 3.5 * phi ** 2) * L * L * c_t
    Mp = np.array([
        [m11, m12, m13, m14],
        [m12, m22, m23, m24],
        [m13, m23, m11, -m12],
        [m14, m24, -m12, m22],
    ])
    if rho_rot > 0.0 and I_bend > 0.0:
        c_r = rho_rot * I_bend / (30.0 * L * P * P)
        r11 = 36.0 * c_r
        r12 = (3.0 - 15.0 * phi) * L * c_r
        r22 = (4.0 + 5.0 * phi + 10.0 * phi ** 2) * L * L * c_r
        r24 = (-1.0 - 5.0 * phi + 5.0 * phi ** 2) * L * L * c_r
        Mp = Mp + np.array([
            [r11, r12, -r11, r12],
            [r12, r22, -r12, r24],
            [-r11, -r12, r11, -r12],
            [r12, r24, -r12, r22],
        ])
    return Mp


def get_local_consistent_mass_matrix(m_trans, rho_rot, E, G, I22, I33, As2, As3, L, L_tor=None):
    """
    12x12 consistent (distributed) mass matrix of the 3D Timoshenko frame element, in the same
    local DOF order and sign convention as get_local_stiffness_matrix():
    [u1, u2, u3, r1, r2, r3] at node i, then node j.

    m_trans : translational mass per unit length (kg/m) -- self mass + converted uniform load w/g
    rho_rot : mass density (kg/m^3) used for rotary/torsional inertia; self mass only (0 = none)
    E, G, I22, I33, As2, As3, L : same values as the stiffness matrix (L = clear length), so
              the shear parameter phi = 12EI/(G As L^2) is identical to the stiffness one.
    L_tor   : accepted for signature symmetry with the stiffness matrix (unused; the mass is
              distributed over the flexible length L).
    """
    M = np.zeros((12, 12))
    if L is None or L <= 1e-12:
        return M
    m_trans = float(m_trans)
    rho_rot = max(float(rho_rot or 0.0), 0.0)

    phi_y = (12.0 * E * I33) / (G * As2 * L ** 2) if (G > 0 and As2 > 0) else 0.0
    phi_z = (12.0 * E * I22) / (G * As3 * L ** 2) if (G > 0 and As3 > 0) else 0.0

    ma = m_trans * L / 6.0
    M[0, 0] = M[6, 6] = 2.0 * ma
    M[0, 6] = M[6, 0] = ma

    if rho_rot > 0.0:
        mt = rho_rot * (I22 + I33) * L / 6.0
        M[3, 3] = M[9, 9] = 2.0 * mt
        M[3, 9] = M[9, 3] = mt

    # Bending in the local 1-2 plane: u2 with r3 = +du2/dx1.
    ix_y = [1, 5, 7, 11]
    M[np.ix_(ix_y, ix_y)] = _planar_timoshenko_mass(m_trans, rho_rot, I33, phi_y, L)

    # Bending in the local 1-3 plane: u3 with r2 = -du3/dx1 (see the k[2,4] = -k2 sign above).
    ix_z = [2, 4, 8, 10]
    D = np.diag([1.0, -1.0, 1.0, -1.0])
    M[np.ix_(ix_z, ix_z)] = D @ _planar_timoshenko_mass(m_trans, rho_rot, I22, phi_z, L) @ D
    return M


def condense_mass_matrix(k_local, m_local, releases):
    """Guyan-condense the element mass consistently with released end DOFs.

    The released DOFs follow the retained ones through the static recovery
    u_c = -K_cc^+ K_ck u_k, so the condensed mass is G^T M G. Rows/columns of the released
    DOFs are returned as zero, matching the condensed stiffness layout.
    """
    rel_vec = list(releases[0]) + list(releases[1])
    idx_c = [i for i, r in enumerate(rel_vec) if r]
    if not idx_c:
        return m_local
    idx_k = [i for i, r in enumerate(rel_vec) if not r]
    K_cc = k_local[np.ix_(idx_c, idx_c)]
    K_ck = k_local[np.ix_(idx_c, idx_k)]
    R = -np.linalg.pinv(K_cc, hermitian=True) @ K_ck
    Gm = np.zeros((12, len(idx_k)))
    Gm[idx_k, :] = np.eye(len(idx_k))
    Gm[idx_c, :] = R
    m_out = np.zeros((12, 12))
    m_out[np.ix_(idx_k, idx_k)] = Gm.T @ m_local @ Gm
    return 0.5 * (m_out + m_out.T)


def get_rotation_matrix(p1, p2, beta_deg):
    V_x = p2 - p1
    L = np.linalg.norm(V_x)
    if L == 0: return np.eye(3)
    vx = V_x / L 

    if np.abs(vx[2]) > 0.999:
        temp_v = np.array([1.0, 0.0, 0.0])
    else:
        temp_v = np.array([0.0, 0.0, 1.0])

    vy = np.cross(temp_v, vx)
    vy /= np.linalg.norm(vy)
    vz = np.cross(vx, vy)

    beta_rad = np.radians(beta_deg)
    c, s = np.cos(beta_rad), np.sin(beta_rad)
    
    vy_final = vy * c + vz * s
    vz_final = -vy * s + vz * c
    
    R = np.array([vx, vy_final, vz_final])
    
    return R

def get_eccentricity_matrix(off_i, off_j):
    Te = np.eye(12)
    def apply_offset(node_idx, offset):
        ex, ey, ez = offset
        block = np.eye(6)
        block[0, 4] = ez;  block[0, 5] = -ey
        block[1, 3] = -ez; block[1, 5] = ex
        block[2, 3] = ey;  block[2, 4] = -ex
        return block

    Te[0:6, 0:6] = apply_offset(0, off_i)
    Te[6:12, 6:12] = apply_offset(1, off_j)
    return Te

def get_geometric_stiffness_matrix(P_axial, L, phi_y=0.0, phi_z=0.0, A=1.0, I22=0.0, I33=0.0):
    
    kg = np.zeros((12, 12))
    if L <= 1e-9: return kg

    P_c = -P_axial                          
    
    cy = P_c / (30 * L * (1 + phi_y)**2)
    ky_11 = 36 + 60*phi_y + 30*phi_y**2
    ky_12 = 3*L                                                    
    ky_22 = 4*L**2 + 5*L**2*phi_y + 2.5*L**2*phi_y**2
    ky_24 = -L**2 - 5*L**2*phi_y - 2.5*L**2*phi_y**2

    kg[1, 1] =  ky_11 * cy
    kg[1, 5] =  ky_12 * cy
    kg[1, 7] = -ky_11 * cy
    kg[1, 11] = ky_12 * cy

    kg[5, 1] =  ky_12 * cy
    kg[5, 5] =  ky_22 * cy
    kg[5, 7] = -ky_12 * cy
    kg[5, 11] = ky_24 * cy

    kg[7, 1] = -ky_11 * cy
    kg[7, 5] = -ky_12 * cy
    kg[7, 7] =  ky_11 * cy
    kg[7, 11] = -ky_12 * cy

    kg[11, 1] =  ky_12 * cy
    kg[11, 5] =  ky_24 * cy
    kg[11, 7] = -ky_12 * cy
    kg[11, 11] = ky_22 * cy

    cz = P_c / (30 * L * (1 + phi_z)**2)
    kz_11 = 36 + 60*phi_z + 30*phi_z**2
    kz_12 = 3*L                   
    kz_22 = 4*L**2 + 5*L**2*phi_z + 2.5*L**2*phi_z**2
    kz_24 = -L**2 - 5*L**2*phi_z - 2.5*L**2*phi_z**2

    kg[2, 2]  =  kz_11 * cz
    kg[2, 4]  = -kz_12 * cz
    kg[2, 8]  = -kz_11 * cz
    kg[2, 10] = -kz_12 * cz

    kg[4, 2]  = -kz_12 * cz
    kg[4, 4]  =  kz_22 * cz
    kg[4, 8]  =  kz_12 * cz
    kg[4, 10] =  kz_24 * cz

    kg[8, 2]  = -kz_11 * cz
    kg[8, 4]  =  kz_12 * cz
    kg[8, 8]  =  kz_11 * cz
    kg[8, 10] =  kz_12 * cz

    kg[10, 2]  = -kz_12 * cz
    kg[10, 4]  =  kz_24 * cz
    kg[10, 8]  =  kz_12 * cz
    kg[10, 10] =  kz_22 * cz

    if A > 1e-12:
        Ip = I22 + I33
        wagner = P_c * (Ip / A) / L
        
        kg[3, 3] = wagner
        kg[3, 9] = -wagner
        kg[9, 3] = -wagner
        kg[9, 9] = wagner

    return kg

def get_exact_fef_via_stiffness(L, a, P_vec_local, mat, sec, M_vec_local=None):
    """
    Calculates EXACT FEF by treating the member as two sub-elements 
    connected at the load point. This guarantees Timoshenko consistency.
    """
    if L <= 1e-9: return np.zeros(12)
    
    b = L - a
    if a <= 1e-9: a = 1e-9
    if b <= 1e-9: b = 1e-9
  
    k_left = get_local_stiffness_matrix(
        E=mat['E'], G=mat['G'], A=sec['A'], J=sec['J'],
        I22=sec['I22'], I33=sec['I33'], As2=sec['As2'], As3=sec['As3'], L=a, L_tor=a
    )
    
    k_right = get_local_stiffness_matrix(
        E=mat['E'], G=mat['G'], A=sec['A'], J=sec['J'],
        I22=sec['I22'], I33=sec['I33'], As2=sec['As2'], As3=sec['As3'], L=b, L_tor=b
    )
    
    K_mid = k_left[6:12, 6:12] + k_right[0:6, 0:6]
    
    F_mid = np.zeros(6)
    F_mid[0:3] = P_vec_local
    if M_vec_local is not None:
        F_mid[3:6] = M_vec_local
    
    try:
        U_mid = np.linalg.solve(K_mid, F_mid)
    except np.linalg.LinAlgError:
        return np.zeros(12)
        
    R_start = k_left[0:6, 6:12] @ U_mid
    R_end = k_right[6:12, 0:6] @ U_mid
    
    fef_combined = np.zeros(12)
    fef_combined[0:6] = R_start
    fef_combined[6:12] = R_end
    
    return fef_combined

def condense_fef(k_local, fef_local, releases):
    """
    Adjusts the Fixed End Forces (FEF) to account for member releases.
    """
    rel_vec = releases[0] + releases[1]                      
    idx_c = [i for i, r in enumerate(rel_vec) if r]           
    idx_k = [i for i, r in enumerate(rel_vec) if not r]                  
    
    if not idx_c: return fef_local
        
    K_cc = k_local[np.ix_(idx_c, idx_c)]
    K_kc = k_local[np.ix_(idx_k, idx_c)]
    
    F_k = fef_local[idx_k]                      
    F_c = fef_local[idx_c]                                          
    
    try:
        K_cc_inv = np.linalg.inv(K_cc)
        correction = K_kc @ (K_cc_inv @ F_c)
        F_k_new = F_k - correction
        
        fef_new = np.zeros(12)
        fef_new[idx_k] = F_k_new
        fef_new[idx_c] = 0.0                                        
        return fef_new
    except np.linalg.LinAlgError:
        print("Warning: Unstable release configuration in load condensation.")
        return fef_local

def get_varying_fef_via_integration(L_clear, L_total, ri, rj, distances, w_vectors_local, mat, sec):
    fef_local = np.zeros(12)
    F_ri = np.zeros(3)
    M_ri_cent = np.zeros(3)
    F_rj = np.zeros(3)
    M_rj_cent = np.zeros(3)
    
    gauss_pts = np.array([-0.9061798459, -0.5384693101, 0.0, 0.5384693101, 0.9061798459])
    gauss_wts = np.array([0.2369268850, 0.4786286705, 0.5688888889, 0.4786286705, 0.2369268850])
    
    rj_start = L_total - rj
    
    for i in range(len(distances) - 1):
        x_A = distances[i]
        x_B = distances[i+1]
        w_A = w_vectors_local[i]
        w_B = w_vectors_local[i+1]
        
        if x_B - x_A <= 1e-9:
            continue
            
        boundaries = [0.0, ri, rj_start, L_total]
        break_points = [x_A, x_B]
        for b in boundaries:
            if b > x_A + 1e-9 and b < x_B - 1e-9:
                break_points.append(b)
                
        break_points = sorted(list(set(break_points)))
        
        for j in range(len(break_points) - 1):
            s_start = break_points[j]
            s_end = break_points[j+1]
            L_seg = s_end - s_start
            if L_seg <= 1e-9: continue
            
            t_start = (s_start - x_A) / (x_B - x_A)
            t_end = (s_end - x_A) / (x_B - x_A)
            w_s = w_A + t_start * (w_B - w_A)
            w_e = w_A + t_end * (w_B - w_A)
            
            mid_zone = 0.5 * (s_start + s_end)
            
            for pt, wt in zip(gauss_pts, gauss_wts):
                x_mapped = 0.5 * L_seg * pt + 0.5 * (s_start + s_end)
                t = (x_mapped - s_start) / L_seg
                w_x = w_s + t * (w_e - w_s)
                
                dP_vec = w_x * (0.5 * L_seg * wt)
                
                if mid_zone <= ri + 1e-9:
                    F_ri += dP_vec
                    M_ri_cent += np.cross(np.array([x_mapped, 0.0, 0.0]), dP_vec)
                elif mid_zone >= rj_start - 1e-9:
                    F_rj += dP_vec
                    M_rj_cent += np.cross(np.array([-(L_total - x_mapped), 0.0, 0.0]), dP_vec)
                else:
                    a_dist = x_mapped - ri
                                                                           
                    dP_fef = get_analytical_timoshenko_fef(L_clear, a_dist, dP_vec, mat, sec)
                    fef_local += dP_fef
                    
    return fef_local, F_ri, M_ri_cent, F_rj, M_rj_cent

def get_analytical_timoshenko_fef(L, a, P_vec_local, mat, sec):
    """
    Returns the EXACT Timoshenko fixed end reactions for a point load 
    using pure analytical shape functions (Consistent Shear Deformation).
    """
    if L <= 1e-9: return np.zeros(12)
    xi = a / L
    
    E = mat['E']
    G = mat['G']
    As2 = sec['As2']
    As3 = sec['As3']
    I22 = sec['I22']
    I33 = sec['I33']
    
    phi_y = (12 * E * I33) / (G * As2 * L**2) if As2 > 0 else 0.0
    phi_z = (12 * E * I22) / (G * As3 * L**2) if As3 > 0 else 0.0
    
    Px, Py, Pz = P_vec_local
    fef = np.zeros(12)
    
    N1_x = 1 - xi
    N2_x = xi
    fef[0] = -Px * N1_x
    fef[6] = -Px * N2_x
    
    Py_denom = 1 + phi_y
    N1_y = (1 - 3*xi**2 + 2*xi**3 + phi_y*(1 - xi)) / Py_denom
    N2_y = L * (xi - 2*xi**2 + xi**3 + 0.5*phi_y*(xi - xi**2)) / Py_denom
    N3_y = (3*xi**2 - 2*xi**3 + phi_y*xi) / Py_denom
    N4_y = L * (-xi**2 + xi**3 - 0.5*phi_y*(xi - xi**2)) / Py_denom
    
    fef[1] = -Py * N1_y
    fef[5] = -Py * N2_y
    fef[7] = -Py * N3_y
    fef[11] = -Py * N4_y
    
    Pz_denom = 1 + phi_z
    N1_z = (1 - 3*xi**2 + 2*xi**3 + phi_z*(1 - xi)) / Pz_denom
    N2_z = L * (xi - 2*xi**2 + xi**3 + 0.5*phi_z*(xi - xi**2)) / Pz_denom
    N3_z = (3*xi**2 - 2*xi**3 + phi_z*xi) / Pz_denom
    N4_z = L * (-xi**2 + xi**3 - 0.5*phi_z*(xi - xi**2)) / Pz_denom
    
    fef[2] = -Pz * N1_z
    fef[4] =  Pz * N2_z
    fef[8] = -Pz * N3_z
    fef[10] = Pz * N4_z
    
    return fef

def get_link_stiffness_matrix(k_user_6x6, is_fixed, num_joints=1):
    """
    Builds the local stiffness matrix for a Link or Spring element,
    injecting penalty stiffness for Fixed DOFs.
    """
    k_local = np.array(k_user_6x6, dtype=float)
    
    if k_local.shape != (6, 6):
        raise ValueError("Link/Spring stiffness must be a 6x6 matrix.")

    penalty = 1e14
    for i in range(6):
        if is_fixed[i]:
            k_local[i, i] = penalty

    if num_joints == 1:
                               
        return k_local

    elif num_joints == 2:
                               
        k_expanded = np.zeros((12, 12))
        k_expanded[0:6, 0:6]   =  k_local        
        k_expanded[0:6, 6:12]  = -k_local        
        k_expanded[6:12, 0:6]  = -k_local        
        k_expanded[6:12, 6:12] =  k_local        
        return k_expanded
        
    else:
        raise ValueError("Link element must have either 1 or 2 joints.")

def get_local_stiffness_matrix_batch(E, G, A, J, I22, I33, As2, As3, L, L_tor=None):
    """
    All inputs: (N,) arrays. Returns (N,12,12), row i identical to
    get_local_stiffness_matrix(E[i], G[i], ..., L[i], L_tor[i]).
    """
    E, G, A, J, I22, I33, As2, As3, L = (np.asarray(x, dtype=float)
        for x in (E, G, A, J, I22, I33, As2, As3, L))
    N = L.shape[0]
    if L_tor is None:
        L_tor = L.copy()
    else:
        L_tor = np.asarray(L_tor, dtype=float)

    zero_L = (L == 0)
    L_safe = np.where(zero_L, 1.0, L)                                                                    
    L_tor_safe = np.where(L_tor == 0, np.where(zero_L, 1.0, L_safe), L_tor)

    As2_safe = np.where(As2 > 0, As2, 1.0)
    As3_safe = np.where(As3 > 0, As3, 1.0)
    phi_y = np.where(As2 > 0, (12 * E * I33) / (G * As2_safe * L_safe**2), 0.0)
    phi_z = np.where(As3 > 0, (12 * E * I22) / (G * As3_safe * L_safe**2), 0.0)

    k = np.zeros((N, 12, 12))

    EA_L = E * A / L_tor_safe
    k[:, 0, 0] =  EA_L; k[:, 0, 6] = -EA_L
    k[:, 6, 0] = -EA_L; k[:, 6, 6] =  EA_L

    GJ_L = G * J / L_tor_safe
    k[:, 3, 3] =  GJ_L; k[:, 3, 9] = -GJ_L
    k[:, 9, 3] = -GJ_L; k[:, 9, 9] =  GJ_L

    EI33 = E * I33
    L2 = L_safe * L_safe
    L3 = L2 * L_safe
    Py = 1 + phi_y

    k1_z = (12 * EI33) / (L3 * Py)
    k2_z = (6 * EI33) / (L2 * Py)
    k3_z = ((4 + phi_y) * EI33) / (L_safe * Py)
    k4_z = ((2 - phi_y) * EI33) / (L_safe * Py)

    k[:, 1, 1] =  k1_z; k[:, 1, 5] =  k2_z; k[:, 1, 7] = -k1_z; k[:, 1, 11] =  k2_z
    k[:, 5, 1] =  k2_z; k[:, 5, 5] =  k3_z; k[:, 5, 7] = -k2_z; k[:, 5, 11] =  k4_z
    k[:, 7, 1] = -k1_z; k[:, 7, 5] = -k2_z; k[:, 7, 7] =  k1_z; k[:, 7, 11] = -k2_z
    k[:, 11, 1] =  k2_z; k[:, 11, 5] =  k4_z; k[:, 11, 7] = -k2_z; k[:, 11, 11] =  k3_z

    EI22 = E * I22
    Pz = 1 + phi_z

    k1_y = (12 * EI22) / (L3 * Pz)
    k2_y = (6 * EI22) / (L2 * Pz)
    k3_y = ((4 + phi_z) * EI22) / (L_safe * Pz)
    k4_y = ((2 - phi_z) * EI22) / (L_safe * Pz)

    k[:, 2, 2] =  k1_y; k[:, 2, 4] = -k2_y; k[:, 2, 8] = -k1_y; k[:, 2, 10] = -k2_y
    k[:, 4, 2] = -k2_y; k[:, 4, 4] =  k3_y; k[:, 4, 8] =  k2_y; k[:, 4, 10] =  k4_y
    k[:, 8, 2] = -k1_y; k[:, 8, 4] =  k2_y; k[:, 8, 8] =  k1_y; k[:, 8, 10] =  k2_y
    k[:, 10, 2] = -k2_y; k[:, 10, 4] =  k4_y; k[:, 10, 8] =  k2_y; k[:, 10, 10] =  k3_y

    if np.any(zero_L):
        k[zero_L] = np.eye(12) * 1e12

    return k

def get_rotation_matrix_batch(p1, p2, beta_deg):
    """
    Batched version of get_rotation_matrix(). p1, p2: (N,3) arrays.
    beta_deg: (N,) array. Returns R: (N,3,3), row n identical to
    get_rotation_matrix(p1[n], p2[n], beta_deg[n]) - same branch
    (abs(vx[2])>0.999 picks temp_v=[1,0,0] else [0,0,1]), same L==0 guard.
    """
    p1 = np.asarray(p1, dtype=float)
    p2 = np.asarray(p2, dtype=float)
    beta_deg = np.asarray(beta_deg, dtype=float)
    N = p1.shape[0]

    V_x = p2 - p1
    L = np.linalg.norm(V_x, axis=1)
    zero_L = L == 0
    L_safe = np.where(zero_L, 1.0, L)
    vx = V_x / L_safe[:, None]

    use_x_temp = np.abs(vx[:, 2]) > 0.999
    temp_v = np.where(use_x_temp[:, None],
                       np.array([1.0, 0.0, 0.0]),
                       np.array([0.0, 0.0, 1.0]))

    vy = np.cross(temp_v, vx)
    vy_norm = np.linalg.norm(vy, axis=1)
    vy_norm_safe = np.where(vy_norm == 0, 1.0, vy_norm)
    vy = vy / vy_norm_safe[:, None]
    vz = np.cross(vx, vy)

    beta_rad = np.radians(beta_deg)
    c = np.cos(beta_rad)
    s = np.sin(beta_rad)

    vy_final = vy * c[:, None] + vz * s[:, None]
    vz_final = -vy * s[:, None] + vz * c[:, None]

    R = np.stack([vx, vy_final, vz_final], axis=1)

    if np.any(zero_L):
        R[zero_L] = np.eye(3)

    return R

def get_eccentricity_matrix_batch(off_i, off_j):
    """
    Batched version of get_eccentricity_matrix(). off_i, off_j: (N,3)
    arrays. Returns Te: (N,12,12), row n identical to
    get_eccentricity_matrix(off_i[n], off_j[n]).
    """
    off_i = np.asarray(off_i, dtype=float)
    off_j = np.asarray(off_j, dtype=float)
    N = off_i.shape[0]

    Te = np.broadcast_to(np.eye(12), (N, 12, 12)).copy()

    def apply_offset_batch(offset):
        ex, ey, ez = offset[:, 0], offset[:, 1], offset[:, 2]
        block = np.broadcast_to(np.eye(6), (N, 6, 6)).copy()
        block[:, 0, 4] = ez;  block[:, 0, 5] = -ey
        block[:, 1, 3] = -ez; block[:, 1, 5] = ex
        block[:, 2, 3] = ey;  block[:, 2, 4] = -ex
        return block

    Te[:, 0:6, 0:6] = apply_offset_batch(off_i)
    Te[:, 6:12, 6:12] = apply_offset_batch(off_j)
    return Te

def get_geometric_stiffness_matrix_batch(P_axial, L, phi_y=None, phi_z=None, A=None, I22=None, I33=None):
    """
    All inputs except phi_y/phi_z/A/I22/I33 required: (N,) arrays.
    Returns (N,12,12), row i identical to
    get_geometric_stiffness_matrix(P_axial[i], L[i], phi_y[i], phi_z[i], A[i], I22[i], I33[i]).
    """
    P_axial = np.asarray(P_axial, dtype=float)
    L = np.asarray(L, dtype=float)
    N = L.shape[0]
    phi_y = np.zeros(N) if phi_y is None else np.asarray(phi_y, dtype=float)
    phi_z = np.zeros(N) if phi_z is None else np.asarray(phi_z, dtype=float)
    A = np.ones(N) if A is None else np.asarray(A, dtype=float)
    I22 = np.zeros(N) if I22 is None else np.asarray(I22, dtype=float)
    I33 = np.zeros(N) if I33 is None else np.asarray(I33, dtype=float)

    kg = np.zeros((N, 12, 12))
    valid = L > 1e-9
    L_safe = np.where(valid, L, 1.0)

    P_c = -P_axial

    cy = P_c / (30 * L_safe * (1 + phi_y)**2)
    ky_11 = 36 + 60*phi_y + 30*phi_y**2
    ky_12 = 3*L_safe
    ky_22 = 4*L_safe**2 + 5*L_safe**2*phi_y + 2.5*L_safe**2*phi_y**2
    ky_24 = -L_safe**2 - 5*L_safe**2*phi_y - 2.5*L_safe**2*phi_y**2

    kg[:, 1, 1] =  ky_11 * cy; kg[:, 1, 5] =  ky_12 * cy; kg[:, 1, 7] = -ky_11 * cy; kg[:, 1, 11] =  ky_12 * cy
    kg[:, 5, 1] =  ky_12 * cy; kg[:, 5, 5] =  ky_22 * cy; kg[:, 5, 7] = -ky_12 * cy; kg[:, 5, 11] =  ky_24 * cy
    kg[:, 7, 1] = -ky_11 * cy; kg[:, 7, 5] = -ky_12 * cy; kg[:, 7, 7] =  ky_11 * cy; kg[:, 7, 11] = -ky_12 * cy
    kg[:, 11, 1] =  ky_12 * cy; kg[:, 11, 5] =  ky_24 * cy; kg[:, 11, 7] = -ky_12 * cy; kg[:, 11, 11] =  ky_22 * cy

    cz = P_c / (30 * L_safe * (1 + phi_z)**2)
    kz_11 = 36 + 60*phi_z + 30*phi_z**2
    kz_12 = 3*L_safe
    kz_22 = 4*L_safe**2 + 5*L_safe**2*phi_z + 2.5*L_safe**2*phi_z**2
    kz_24 = -L_safe**2 - 5*L_safe**2*phi_z - 2.5*L_safe**2*phi_z**2

    kg[:, 2, 2]  =  kz_11 * cz; kg[:, 2, 4]  = -kz_12 * cz; kg[:, 2, 8]  = -kz_11 * cz; kg[:, 2, 10] = -kz_12 * cz
    kg[:, 4, 2]  = -kz_12 * cz; kg[:, 4, 4]  =  kz_22 * cz; kg[:, 4, 8]  =  kz_12 * cz; kg[:, 4, 10] =  kz_24 * cz
    kg[:, 8, 2]  = -kz_11 * cz; kg[:, 8, 4]  =  kz_12 * cz; kg[:, 8, 8]  =  kz_11 * cz; kg[:, 8, 10] =  kz_12 * cz
    kg[:, 10, 2]  = -kz_12 * cz; kg[:, 10, 4]  =  kz_24 * cz; kg[:, 10, 8]  =  kz_12 * cz; kg[:, 10, 10] =  kz_22 * cz

    A_ok = A > 1e-12
    Ip = I22 + I33
    A_safe = np.where(A_ok, A, 1.0)
    wagner = np.where(A_ok, P_c * (Ip / A_safe) / L_safe, 0.0)

    kg[:, 3, 3] = wagner; kg[:, 3, 9] = -wagner
    kg[:, 9, 3] = -wagner; kg[:, 9, 9] = wagner

    kg[~valid] = 0.0
    return kg
