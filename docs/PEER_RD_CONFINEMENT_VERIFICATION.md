# RD confinement and fractional legs: source verification - 2026-11-14

This is a read-only source audit. No application code, model, parameter or analysis was changed or run. The earlier [37-row fractional-leg table](PEER_I04_FRACTIONAL_LEGS.csv) retains the reported3.4 values. Their geometric explanation is conditional on an actual outer square plus midface diamond; RD text alone does not establish every fabricated path.

The audit below records the pre-feature implementation. Task 3 subsequently
added real effective leg quantities to the general OpenSees dialogs and importer:
directional steel ratios use the reported real values, while support-gap geometry
uses the nearest integer (half values to even). Native and shear conventions are
unchanged. All 37 reported 3.4 values were checked without rewriting their records.
For ID 41, using 3.4 instead of 3 raises f'cc from 37.4105896 to 39.1237758 MPa
(4.579%) and leaves ke = 0.554803608 unchanged. 110 focused checks and fixed
Gill 3/B7 replays passed with exact existing mechanics. See
[current conventions](../core/opensees_port/CONFINEMENT.md).

**Current automatic RD route**

`validation/peer/build_peer_models_v2.py:217` requests an integer shear-leg count. Its `integer()` at69-73 rejects3.4, so the37 affected specimens stop before this route can construct a section. The broad description mapper at219 maps RD wording (“Rectangular and Diagonal ties”) to `rect`: there is no named RD branch.

`validation/peer/build_peer_models.py:318` copies the single accepted shear-leg count into both section directions. `core/opensees_port/os_nonlinear.py:144` transfers those to `ManderConfinementData.num_x_legs/num_y_legs`; the directional core-centerline dimensions are `bc=b-2c-dt`, `dc=h-2c-dt` at142-143. Counts are integer-annotated in `core/properties.py:53` and208. The reinforcement editor parses `int(text)` at `app/dialogs/reinforcement_dialog.py:755`; the material editor uses `int(float_value)` at `app/dialogs/material_dialog.py:1573`. The latter would truncate a typed fractional value rather than preserve it.

**Mander effectiveness**

`core/mander_model.py:276` implements rectangular confinement. It explicitly casts both input counts with `int()` at279-280, so injecting a float into JSON is not enough:3.4 would become3 here, even if an importer were to accept it.

For its ordinary rectangular/count branch, with transverse bar area `At`, pitch `s`, core-centerline dimensions `bc,dc`, and directional counts `nx,ny`:

\[
\rho_x=\frac{n_x A_t}{s d_c},\qquad
\rho_y=\frac{n_y A_t}{s b_c},\qquad
f_{lx}=k_e\rho_xf_{yh},\qquad f_{ly}=k_e\rho_yf_{yh}.
\]

These are source lines331-338. A chosen positive `rho_s_scale` multiplies both ratios; total `rho_s=rho_x+rho_y` also enters the transverse-energy-based ultimate strain calculation (`calc_mander_eps_cu`, target energy at558).

The current efficiency factor is:

\[
k_e=\operatorname{clip}_{[0,1]}\left[
\frac{\left(1-\frac{S}{6b_cd_c}\right)
\left(1-\frac{s'}{2b_c}\right)
\left(1-\frac{s'}{2d_c}\right)}{\max(1-\rho_{long},10^{-6})}
\right],\quad s'=\max(s-d_t,0).
\]

Source lines292-323 define `dt=sqrt(4At/pi)` and use that transverse diameter as the longitudinal clear-gap surrogate. For each face, `face_sum(w,n)=(n-1)*max(w/(n-1)-dt,0)^2`, and `S=2*face_sum(bc,ny)+2*face_sum(dc,nx)`. The same integer leg inputs therefore determine the current horizontal arching-gap sum as well as steel amount. `rho_long` is the uniform longitudinal-bar count/area divided by `bc*dc`, capped between0 and0.5.

RD receives no distinct efficiency/anchorage factor. Mander ignores explicit `tie_paths` and support-station lists. Its only special path-like ratio branch is `rect_octagonal`/RO at327-329, using the analytic path-length routine at207-230. Three longitudinal bars per face collapse the inner octagon to a diamond; the shared geometric constructor explicitly documents this (`core/reinforcement_geometry.py:27`). That is an existing geometric special case, not evidence that every RD specimen has been mapped or validated.

**Where a real-valued effective leg count belongs**

A real-valued confinement equivalent would enter the steel-amount terms only:

\[
\rho_x=\frac{n_{eff,x}A_t}{s d_c},\qquad
\rho_y=\frac{n_{eff,y}A_t}{s b_c}.
\]

It must remain separate from physical supported-bar counts/coordinates used to determine clear gaps and anchorage effectiveness. Simply allowing floats in the current count fields would also place3.4 into a “number of support intervals” calculation. That does not reconstruct a physical hoop layout. All importer/UI/calculator integer assumptions would have to be considered for a later implementation; none is changed here.

For an actual square core of centerline side `a` with one outer square and one midface diamond, same `At` and `s`, the existing directional path-volume convention gives:

\[
\rho_x=\rho_y=\frac{(2+\sqrt2)A_t}{a s},\qquad
\rho_s=\frac{(4+2\sqrt2)A_t}{a s},\qquad
n_{eff}=2+\sqrt2=3.41421356\ldots\approx3.4.
\]

Each segment contributes `At*length*cos²(theta)/(bc*dc*s)` in x and `At*length*sin²(theta)/(bc*dc*s)` in y. The outer square contributes directional equivalent length2a; the four diamond sides together contribute directional equivalent length√2a. The physical support stations are three per face, not3.4. The manual's Figure2.1 supports the square-plus-diamond schematic; neither the manual nor the metadata documents an exact per-specimen3.4 rounding rule.

The section's separate nonlinear shear derivation also currently does `max(int(num_ties_3dir),int(num_ties_2dir),2)` before `Av=legs*At` (`core/opensees_port/os_nonlinear.py:812`). A confinement equivalent is not automatically a faithful shear/anchorage topology. Any later real-valued field must state its intended convention instead of silently sharing one count across those mechanisms.

**Independent MKP and SR routes**

`core/opensees_port/os_confinement.py:201` already sums actual closed paths without an effective integer steel-count requirement:

\[
\rho_x=\frac{A_t\sum(dx^2/\ell)}{b_cd_cs},\qquad
\rho_y=\frac{A_t\sum(dy^2/\ell)}{b_cd_cs},\qquad
\rho_s=\frac{A_t\sum\ell}{b_cd_cs}.
\]

Thus diagonal paths naturally produce fractional equivalent steel amount. Paths must be closed, valid, balanced and include every hoop; no outer rectangle is implicitly added when explicit paths are supplied. The layout gate at265 still accepts only `rect`, `rect_octagonal`, `rect_interlocking`; actual balanced RD closed geometry can be represented through the existing custom path interface, when source geometry is supplied.

- Modified Kent-Park uses actual total transverse steel volume directly: `K=1+rho_s*fyh/fc`, and rectangular `h_core=min(bc,dc)` (`os_confinement.py:100`,345). It does not use Mander's `ke`.
- Saatcioglu-Razvi forms `fl_i=rho_i*fyh`, then `k2_i=min(1,0.26*sqrt((dim_i/s)*(dim_i/sl_i)/(fl_i/MPa)))` and `fle_i=k2_i*fl_i` (`os_confinement.py:120`). It uses the largest actual unsupported support gap at317 and face-width weighted mean pressure at360. For explicit paths it requires integer supported-bar index lists on both faces, separate from steel volume (`os_confinement.py:307`).

These existing routes separate actual geometry, steel volume and support effectiveness more directly. They still require sufficient source topology and do not supply open-hook anchorage, tie fracture, or evolving confinement-loss physics.
