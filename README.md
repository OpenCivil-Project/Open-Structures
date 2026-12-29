<div align="center">

# Open//Structures

### *3D Structural Analysis & Nonlinear Finite Element Platform for Engineering Education and Research*

[![License: Educational Use](https://img.shields.io/badge/License-Educational%20Use-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%2064--bit-blue.svg)](https://github.com/OpenCivil-Project/Open-Structures/releases/latest)
[![Version](https://img.shields.io/badge/Version-v0.8.60%20Beta-orange.svg)](https://github.com/OpenCivil-Project/Open-Structures/releases/latest)
[![Solvers](https://img.shields.io/badge/Solvers-Native%20FEM%20%2B%20OpenSees%203.8-teal.svg)](https://github.com/OpenCivil-Project/Open-Structures/releases/latest)
[![METU](https://img.shields.io/badge/METU-Civil%20Engineering-red.svg)](https://ce.metu.edu.tr)
[![Website](https://img.shields.io/badge/Website-opencivil--project.github.io-brightgreen.svg)](https://opencivil-project.github.io/)

<br/>

<img src="images/demo.gif" alt="Open//Structures v0.8.60 Interactive 3D Workspace Demo" width="100%"/>

</div>

**Open//Structures** is an interactive 3D structural modeling and finite element analysis platform developed at Middle East Technical University (METU). It pairs an inspectable **Native 3D FEM Engine** with integrated **OpenSees 3.8** nonlinear and dynamic analysis capabilities — giving civil engineering students, educators, and researchers direct access to element stiffness formulations, distributed-plasticity fiber sections, 3D shell contours, and experimentally verified cyclic response in one desktop application.

---

## 🖼️ Workspace & Visualization Showcase

### Full 3D Structural Modeling — Dark & Light Themes
*6-story reinforced-concrete building (`7,647` joints · `4,146` frame elements · `6,092` shell elements) rendered with hardware-accelerated OpenGL extrusions and consistent Dark and Light UI themes.*

| Dark Mode — 3D Extruded Building | Light Mode — 3D Extruded Building |
| :---: | :---: |
| ![Dark Mode 3D Extruded 6-Story Building](images/hero-dark-3d.jpg) | ![Light Mode 3D Extruded 6-Story Building](images/hero-light-3d.jpg) |

### Multi-Viewport Navigation, Isolation & Shell Result Contours

| Shell Bending Moment Contours (`M11`, Joint-Averaged `2×2`) | Story & Floor Plane Isolation (`XY` Slice) |
| :---: | :---: |
| ![Shell M11 Moment Contours and Multi-Project Tabs](images/shell-contours-m11.jpg) | ![XY Floor Plane Isolation View](images/story-isolation.jpg) |
| **Synchronized Dual Viewports (Plan + Linked Elevation Cut)** | **Dual Viewports with 3D Translucent Ghost Context** |
| ![Synchronized Dual Viewport with Elevation Cut Plane](images/dual-viewport-cut.jpg) | ![Dual Viewport with 3D Ghost Structure Highlight](images/dual-viewport-ghost.jpg) |

---

## ✨ Core Capabilities (`v0.8.60`)

### 🔬 Dual-Engine Solver & Inspectable FEM Architecture
- **Native 3D FEM Solver**: Inspect and export element-level mathematics directly from the canvas — `12×12` local stiffness matrices `[k]`, coordinate transformation matrices `[T]`, static-condensation release matrices, fixed-end force vectors (`FEF`), JSON matrix exports, and interactive element Free Body Diagrams.
- **Integrated OpenSees 3.8 Solver**: Run nonlinear static pushover, reversed cyclic displacement control, fiber-section plasticity, and nonlinear time-history analyses seamlessly through OpenSeesPy (`3.8.0`).
- **Standalone OpenSees Python Exporter**: Export any model via `File > Export OpenSees Python...` into a self-contained, reproducible Python package for batch research, verification, or headless HPC runs.

### 🧱 Structural Element & Constraint Library
- **3D Timoshenko Frame Elements**: Shear deformation effects, 11 cardinal insertion points, rigid end offsets, eccentric joint offsets, partial/full member end releases via static condensation, **nonprismatic tapered and stepped sections** (linear, parabolic, and cubic variation), and axial/flexural/torsional capacity limits.
- **4-Node Area / Shell Elements & Tributary Slabs**: Thick and thin plate-shell bending + membrane formulations (`DKQ` / `MITC4`), automatic and manual sub-meshing, **area local axis rotation**, smooth joint-averaged force & moment contour maps (`F11`, `F22`, `F12`, `M11`, `M22`, `M12`, `V13`, `V23`), plus **1-Way and 2-Way Tributary Area Slabs** with visual load-distribution paths.
- **Links, Springs, Cables & Joint Local Axes**: Multi-DOF structural link elements with **customizable per-link display colors**, elastic/nonlinear joint springs, **joint local coordinate axes** with 3D `1-2-3` triads, and tension/catenary cable elements.
- **Coupled Tet10 Quadratic Solid FEM**: 10-node quadratic tetrahedral meshing with full 3D stress recovery, Von Mises stress contours, and rigid-link coupling to frame elements.
- **Constraints & Mass Modeling**: Rigid floor diaphragms, body/equal/weld constraints, and configurable mass sources (self-weight + load pattern combinations).

### 📊 Analysis Suite

| Analysis Type | Capabilities |
| :--- | :--- |
| **Linear Static & Staged Construction** | Full 3D frame/shell/link/solid static analysis, distributed & point loads, self-weight, load combinations, multi-step and staged construction sequences |
| **Nonlinear Static (Pushover & Cyclic)** | Geometric nonlinearity (`P–Δ` and Full Corotational), concentrated plastic hinges (Takeda / bilinear hysteresis), distributed-plasticity **Fiber Sections** (`Mander`, `Modified Kent–Park`, `Saatcioglu–Razvi` confined concrete; 8 concrete & 8 steel cyclic constitutive laws), fiber-level stress–strain recorders, and 3D plastic-hinge station overlays |
| **Modal (Eigenvalue)** | Shift-invert eigensolver, natural periods/frequencies, modal participation factors (`Γx`, `Γy`, `Γz`), mass participation ratios, 3D animated mode shapes, and structured mode-shape grid export |
| **Response Spectrum (TBDY 2018 & Custom)** | Built-in **Turkish Seismic Code (TBDY 2018)** horizontal & vertical design spectra (`ZA–ZE` site classes, `CQC`/`SRSS` modal and directional combinations, damping correction), ground-motion record-to-spectrum generation, and user-defined spectra |
| **Linear & Nonlinear Time History** | Modal Superposition, Newmark-β, and HHT-α direct integration, dynamic load patterns, free-vibration response, and real-time 3D seismic response animation |
| **Linear Buckling** | Elastic critical buckling load factors and 3D buckled mode shapes |

### 🖥️ Multi-Project Workspace, Model History & CLI
- **Tabbed Multi-Project Workspace**: Open and switch between multiple models simultaneously with a visual **Start Page**, automatic live **Recent Project thumbnails**, and background **Crash-Recovery Autosave**.
- **Branching Model History (`Ctrl+Alt+H`)**: Git-style local version control (`.history.sqlite3`) with named snapshots, branching, visual DAG inspection, and one-click restore.
- **Dual GUI + Embedded `OC>` Terminal**: Live bottom CLI panel inside the desktop interface plus a standalone `python cli.py` REPL — every command immediately updates the 3D OpenGL scene with full undo/redo history.
- **Human-Readable `.mf` Format & Units**: Projects save as clean JSON with live unit switching (`kN, m, °C` · `N, mm, °C` · `kip, ft, °F` · `Tonf, m, °C`).

---

## ✅ Experimental & Analytical Validation

### 1. PEER Structural Performance Database — Cyclic RC Column Campaign (`N = 27`)

To verify nonlinear distributed-plasticity modeling against real laboratory earthquake experiments, **27 rectangular reinforced-concrete flexural columns** from the **PEER Structural Performance Database** (Berry, Parrish & Eberhard, 2004) were modeled and validated in **Open//Structures / OpenSees** through their complete chronological reversed-cyclic displacement histories under constant axial load.

- **Element & P–Δ Formulation**: Distributed-plasticity `forceBeamColumn` with `HingeRadau` plastic-hinge integration (Paulay & Priestley plastic hinge length `Lp = 0.08L + 0.022 fy db`) and Corotational `P–Δ` transformation aligned with PEER Manual Section 3.3 Cases I–III lateral force reporting conventions.
- **Constitutive Models Evaluated**: **3 confinement models** (**Mander** `63.0%`, **Saatcioglu–Razvi** `29.6%`, **Modified Kent–Park** `7.4%`) paired across **8 concrete laws** (`Concrete01`, `Concrete02`, `Concrete04`, `Concrete07`, `ConcreteD`, etc.) and **8 reinforcing steel laws** (`ReinforcingSteel`, `Hysteretic`, `Steel4`, `SteelMPF`, `Steel02`, `Steel01`, `EPP`).

| Campaign Metric (`N = 27` Cyclic RC Columns) | Mean | Median | Std. Dev. |
| :--- | :---: | :---: | :---: |
| **Normalized Force-Curve RMSE (`e_c`)** | **9.89%** | 9.83% | 2.37 pp |
| **Cycle-by-Cycle Dissipated Energy Error (`e_E`)** | **8.36%** | 8.43% | 3.01 pp |

| Error Distributions Across 27 PEER Flexural Models | Selected Confinement & Material Constitutive Laws |
| :---: | :---: |
| ![PEER 27-Column Error Distributions](images/peer/peer_27_error_distributions.png) | ![PEER 27-Column Confinement and Material Law Selections](images/peer/peer_27_material_laws.png) |

#### Spotlight Case Study — Gill, Park & Priestley (1979), Specimen No. 3

| Specimen Parameter | PEER Reported / Modeled Value |
| :--- | :--- |
| **Geometry & Cantilever Span** | `550 × 550 mm` rectangular column · `L = 1,200 mm` (`L / H = 2.18`) |
| **Constant Axial Load & P–Δ Case** | `P = 2,719 kN` (`P / (Ag f'c) = 0.42`) · PEER Case II (shear reported directly) |
| **Concrete & Confinement** | Unconfined `f'c = 21.4 MPa` · Mander confined core `f'cc = 32.5 MPa` (`f'cc / f'c = 1.52`) |
| **Reinforcement** | `12Ø24 mm` longitudinal bars (`fy = 375 MPa`, `fu = 635.6 MPa`) · `Ø10 @ 75 mm` 4-leg hoops (`40 mm` clear cover) |
| **Fiber Discretization & Protocol** | `588` fibers (`400` core + `176` cover + `12` rebar) · `Mander + Concrete02 + ReinforcingSteel` · `701`-point cyclic protocol (`±21.07 mm`) |
| **Validation Accuracy** | **Force-Curve RMSE `e_c = 5.28%`** · **Cycle Energy Error `e_E = 4.72%`** |

| 3D Cantilever Model Setup (`P = 2,719 kN`) | 3D Plastic-Hinge (`Lp`) & Fiber Station Overlay |
| :---: | :---: |
| ![Gill et al. 1979 No. 3 3D Cantilever Model](images/peer/gill3_cantilever_3d.png) | ![3D Fiber Section and Plastic Hinge Station Overlay](images/peer/fiber_stations_3d_overlay.png) |

**Section-Level Fiber Verification (`588` Fibers & Corner `Ø24` Rebar Cyclic Stress–Strain Hysteresis):**
![Gill et al. 1979 No. 3 Fiber Mesh and Rebar Stress-Strain Hysteresis](images/peer/gill3_fiber_rebar_hysteresis.png)

**Member-Level Cyclic Force–Displacement Comparison (`Gill et al. 1979, No. 3` Experiment vs. Open//Structures):**
![Gill et al. 1979 No. 3 Cyclic Force-Displacement Hysteresis Comparison](images/peer/gill3_cyclic_fh_comparison.png)

#### Top 5 Validated PEER Flexural Column Specimens

| Rank | PEER Specimen | Confinement Model | Concrete Law | Steel Law | Force-Curve Error (`e_c`) | Cycle Energy Error (`e_E`) |
| :---: | :--- | :--- | :--- | :--- | :---: | :---: |
| **1** | **Gill et al. (1979), No. 3** | Mander | `Concrete02` | `ReinforcingSteel` | **5.28%** | **4.72%** |
| **2** | **Ang et al. (1981), No. 3** | Mander | `Concrete02` | `Steel4` | **5.48%** | **3.08%** |
| **3** | **Atalay & Penzien (1975), No. 5S1** | Saatcioglu–Razvi | `Concrete01` | `ReinforcingSteel` | **6.70%** | **7.87%** |
| **4** | **Gill et al. (1979), No. 2** | Mander | `Concrete02` | `ReinforcingSteel` | **6.93%** | **7.97%** |
| **5** | **Ang et al. (1981), No. 4** | Mander | `Concrete02` | `Steel02` | **7.26%** | **7.13%** |

---

### 2. Linear Static, Modal & Seismic Benchmark Accuracy

All linear elastic, modal eigenvalue, and TBDY 2018 response spectrum formulations have been independently verified against closed-form analytical solutions and established finite element benchmarks, achieving **6–7 decimal place agreement**.

| Analysis Type | Verified Quantities | Agreement |
| :--- | :--- | :--- |
| **Linear Static** | Nodal displacements, support reactions, internal member forces, Timoshenko shear deformation, rigid offsets, cardinal insertion points, static-condensation releases | ✅ 6+ decimal places / machine precision |
| **Modal (Eigenvalue)** | Natural periods, circular frequencies, normalized mode shapes, modal mass participation ratios | ✅ 7+ decimal places |
| **Response Spectrum (TBDY 2018)** | Horizontal/vertical spectral accelerations, `CQC`/`SRSS` modal combination, directional combination, base shear | ✅ 6+ decimal places |

**3-Story Space Frame Benchmark (200+ Nodes) — Natural Periods & TBDY 2018 Spectral Accelerations:**

| Mode | Reference Period (s) | Open//Structures Period (s) | Period Diff. | Reference `Sa` (m/s²) | Open//Structures `Sa` (m/s²) | `Sa` Diff. |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 1 | 0.919124 | 0.919124 | `0.000000` | 1.573690 | 1.573692 | `0.000002` |
| 2 | 0.692762 | 0.692762 | `0.000000` | 2.105810 | 2.105812 | `0.000002` |
| 3 | 0.580158 | 0.580158 | `0.000000` | 2.514940 | 2.514942 | `0.000002` |
| 4 | 0.430003 | 0.430003 | `0.000000` | 3.520890 | 3.520891 | `0.000001` |
| 5 | 0.365274 | 0.365274 | `0.000000` | 3.954540 | 3.954535 | `0.000005` |

---

## 🖥️ System Requirements

- **OS**: Windows 10 / 11 (64-bit)
- **RAM**: 4 GB minimum (8 GB+ recommended for large multi-story shell/fiber models)
- **Graphics**: OpenGL 3.3+ capable GPU
- **Disk**: ~600 MB free space (includes bundled Python runtime and OpenSees 3.8 engine)

---

## 📥 Installation

### Option 1: Windows Installer (Recommended)
1. Download `OpenStructures_Setup_v0.8.60.exe` from [Latest Releases](https://github.com/OpenCivil-Project/Open-Structures/releases/latest).
2. Run the setup wizard — **no separate Python or OpenSees installation is required**.
3. Launch **Open//Structures** from the Start Menu or Desktop shortcut.

### Option 2: Run from Source (Developers)
```bash
git clone https://github.com/OpenCivil-Project/Open-Structures.git
cd Open-Structures
pip install -r requirements.txt
python app/main.py
```

**Core Dependencies:** Python 3.10+, PyQt6, NumPy, SciPy, PyOpenGL, PyQtGraph, Matplotlib, OpenSeesPy (`3.8.0`).

### Option 3: Standalone CLI REPL
```bash
python cli.py               # start a blank structural model
python cli.py model.mf      # open an existing .mf project in the terminal
```

---

## 🚀 Quick Start

### Visual Workflow (GUI)
1. **Create a Model**: `File > New Model...` and define 3D grid lines (`X`, `Y`, `Z`), or open an example from the **Start Page**.
2. **Define Properties**: `Define > Material Properties...` (elastic or nonlinear confined concrete/steel), `Define > Section Properties...` (prismatic, nonprismatic, fiber sections, area/shell sections, link properties).
3. **Draw & Assign**: Draw frames, 4-node shells, tributary slabs, or links; assign restraints, local axes, rigid offsets, diaphragms, and static/dynamic loads.
4. **Run Analysis (`F5`)**: Select **Native FEM** or **OpenSees** for Linear Static, Modal, TBDY 2018 Response Spectrum, Nonlinear Pushover/Cyclic, Time History, or Buckling.
5. **Inspect & Export**: View deformed shapes, shell contours (`M11`, `M22`, `V13`, etc.), fiber stress–strain histories, element stiffness matrices (`[k]`, `[T]`, `FEF`), or export a standalone OpenSees script via `File > Export OpenSees Python...`.

### Interactive Command-Line Workflow (`OC>` Embedded or Standalone Terminal)
```text
OC> node 0 0 0
OC> node 5 0 0
OC> mat Steel 2.1e8 0.3 7850 Steel
OC> sec S1 Steel rect 0.3 0.5
OC> frame 1 2 S1
OC> support 1 1 1 1 1 1 1
OC> solve
```

---

## 🗺️ Roadmap

- [x] Linear Static Analysis (3D Timoshenko frames, releases, rigid offsets, cardinal points)
- [x] Modal Eigenvalue Analysis & 3D Mode-Shape Animation / Grid Export
- [x] Response Spectrum Analysis (TBDY 2018 & Ground-Motion Spectrum Generator)
- [x] Nonlinear Static Pushover & Reversed Cyclic Fiber-Section Analysis (`P–Δ` & Corotational)
- [x] Linear & Nonlinear Time-History Analysis (Modal Superposition, Newmark-β, HHT-α)
- [x] 4-Node Shell Elements with Smooth Force/Moment Contours & 1-Way / 2-Way Tributary Slabs
- [x] Nonprismatic Tapered/Stepped Frame Sections, Links & Joint/Area Local Axes
- [x] Coupled Tet10 Quadratic Solid FEM with Von Mises Contours
- [x] Multi-Project Tabbed Workspace, Live Thumbnails, Autosave & Branching Model History
- [x] Embedded GUI Terminal, Standalone CLI & Standalone OpenSees Python Package Export
- [x] PEER Structural Performance Database Validation (`N = 27` Cyclic Flexural RC Columns)
- [ ] Reinforced concrete & steel design code checks (ACI 318 / AISC / Eurocode / TBDY 2018)
- [ ] IFC / DXF BIM geometry import & export
- [ ] Extended PEER validation for shear-flexure columns and beam–column joints

---

## ❓ FAQ

**Q: Does Open//Structures support plate/shell elements and slabs?**  
A: Yes. Open//Structures includes 4-node thick/thin shell elements (`DKQ` / `MITC4`) with automatic sub-meshing, local axis rotation, and smooth joint-averaged force/moment contours (`M11`, `M22`, `M12`, `F11`, `F22`, `V13`, `V23`), as well as 1-way and 2-way tributary load-distribution slabs.

**Q: Does it support nonlinear cyclic fiber modeling and time-history analysis?**  
A: Yes. Both concentrated plastic hinges and distributed-plasticity fiber sections (with Mander, Saatcioglu–Razvi, and Modified Kent–Park confinement models) are built in via the integrated OpenSees 3.8 engine, alongside Modal Superposition, Newmark-β, and HHT-α time-history analysis.

**Q: Is this intended for commercial structural design?**  
A: No. Open//Structures is an **educational and research platform**. While its linear, modal, seismic, and PEER cyclic formulations are rigorously validated, licensed engineering design workflows should follow local statutory practice and commercial software requirements.

**Q: Can I use Open//Structures for my coursework, thesis, or academic paper?**  
A: Yes — you may download and run Open//Structures locally at no cost for personal, noncommercial education, including coursework and student theses. Please cite the software if you publish results, and contact the author for research or distribution outside those terms.

**Q: Can I reproduce my model outside the GUI?**  
A: Yes. Project files (`.mf`) are human-readable JSON, element stiffness/transformation matrices export directly to JSON, and `File > Export OpenSees Python...` generates a self-contained OpenSeesPy script package.

---

## ⚖️ License

OpenCivil (**Open//Structures**) makes its source code available to read. You can download and run it for free on your own computer for personal, noncommercial education. Modifying, redistributing, sublicensing, or using OpenCivil's own code commercially requires the author's permission. See the [OpenCivil Educational Use Terms](LICENSE).

**Analysis Engines:** OpenCivil includes a native 3D FEM solver and also supports **OpenSees 3.8.0** via **OpenSeesPy 3.8.0.0** for supported analyses. OpenSeesPy is free for education, research, and internal use; redistribution of the solver carries separate upstream conditions — see the [OpenSees Copyright](https://github.com/OpenSees/OpenSees/blob/v3.8.0/COPYRIGHT) and [OpenSeesPy Documentation](https://openseespydoc.readthedocs.io/en/latest/).

---

## 👨‍💻 Author & Feedback

**Shaikh Ahmed Azad** — Civil Engineering, Middle East Technical University (METU), Ankara, Turkey.

- 🐛 **Bug Reports**: [Open an Issue](https://github.com/OpenCivil-Project/Open-Structures/issues)
- 💡 **Feature Requests & Questions**: [Start a Discussion](https://github.com/OpenCivil-Project/Open-Structures/discussions)
- 🌐 **Website**: [opencivil-project.github.io](https://opencivil-project.github.io/)
- 📧 **Contact**: [ahmed.azad@metu.edu.tr](mailto:ahmed.azad@metu.edu.tr) · [GitHub Profile](https://github.com/ShaikhAhmedAzad)

---

## 📄 Citation

If you use **Open//Structures** in academic coursework, a thesis, or a publication, please cite:

```text
Azad, S. A. (2026). Open//Structures: A 3D Structural Analysis and Nonlinear
Finite Element Platform for Engineering Education and Research (Version 0.8.60)
[Computer software]. https://github.com/OpenCivil-Project/Open-Structures
```

```bibtex
@software{azad2026openstructures,
  author  = {Azad, Shaikh Ahmed},
  title   = {Open//Structures: A 3D Structural Analysis and Nonlinear Finite Element Platform for Engineering Education and Research},
  year    = {2026},
  version = {0.8.60},
  url     = {https://github.com/OpenCivil-Project/Open-Structures}
}
```

---

<div align="center">

**⭐ If Open//Structures helped you learn or research structural analysis, star the repository!**

[📥 Download v0.8.60](https://github.com/OpenCivil-Project/Open-Structures/releases/latest) · [🐛 Report Bug](https://github.com/OpenCivil-Project/Open-Structures/issues) · [🌐 Website](https://opencivil-project.github.io/) · [🏢 Organization](https://github.com/OpenCivil-Project)

</div>
