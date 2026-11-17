# Regular octagonal sections

The general section editor supports a regular octagonal gross section. Depth is
the distance between opposite flats, in the dialog's selected length unit. Area
and centroidal inertias use the exact polygon. Torsion and shear properties reuse
the existing Section Designer FEM and persist with the section; saved-section
OpenSees conversion never recalculates them or imports the GUI/FEM machinery.
FEM failure or a fallback calculation leaves creation unavailable with a reason.

Column reinforcement uses the existing circular cage inputs. If the outside-tie
clear cover is c and the tie diameter is dt, cover to hoop centre is c + dt/2 and
the circular core diameter is depth − 2(c + dt/2). For longitudinal diameter db,
the bar-circle radius is depth/2 − c − dt − db/2. Explicit catalog sizes,
diameters, areas, materials, pitch, cover and bar count are required.

OpenSees uses circular patches for the core and the cover annulus inside the
gross incircle, then unconfined cover fibers for the eight outer caps. Cap areas
and centroids are integrated analytically; their drawn curved edges are
tessellated. The same geometry is included in strain-penetration sections.
Concrete/bar area accounting retains the existing gross-concrete-plus-bars
convention. Mander and Saatcioglu–Razvi use the circular core; Modified Kent–Park
remains unavailable for circular confinement. Automatic native fibers and the
existing automatic circular shear-spring route remain unavailable for this shape
with a visible reason; the existing supplied-custom-fiber route is unchanged.

The PEER importer maps reported “Octagonal” records to this section and stores
the regularity and flat-to-flat depth assumptions in specimen metadata and the
reference configuration. A concentric circular cage and a single bar circle are
also recorded. Missing cage inputs still block import. No saved specimen or
trial is rewritten, and no existing material or analysis default is changed.

Verification covers polygon area/inertia, independently integrated cap
centroids, selected units, editor preview, save/load, required-input rejection,
FEM failures, member/slip emission, diagnostics and export source closure.
A real OpenSees domain build without analysis confirms the gross concrete area,
each cap fiber and the bar circle. 30 new octagonal tests passed; 147 relevant
tests passed across the focused runs. Fixed Gill 3/B7 replays match the frozen
pre-feature mechanical result/state/history trees exactly, and original model
and result file hashes are unchanged. B7's diagnostic marks step 1244.
