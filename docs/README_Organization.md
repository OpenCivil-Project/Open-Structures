<div align="center">

<!-- Autoplay looping demo banner hosted in Open-Structures (or swap to profile/Home1.gif if uploaded to .github/profile/) -->
<img src="https://raw.githubusercontent.com/OpenCivil-Project/Open-Structures/main/images/demo.gif" alt="Open//Structures v0.8.60 Interactive 3D Workspace" width="100%"/>
<br/>

# Open//Structures

### *3D Structural Analysis & Nonlinear Finite Element Platform for Engineering Education and Research*

[![License: Educational Use](https://img.shields.io/badge/License-Educational%20Use-blue.svg)](https://github.com/OpenCivil-Project/Open-Structures/blob/main/LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%2064--bit-blue.svg)](https://github.com/OpenCivil-Project/Open-Structures/releases/latest)
[![Version](https://img.shields.io/badge/Version-v0.8.60%20Beta-orange.svg)](https://github.com/OpenCivil-Project/Open-Structures/releases/latest)
[![Solvers](https://img.shields.io/badge/Solvers-Native%20FEM%20%2B%20OpenSees%203.8-teal.svg)](https://github.com/OpenCivil-Project/Open-Structures)
[![METU](https://img.shields.io/badge/METU-Civil%20Engineering-red.svg)](https://ce.metu.edu.tr)
[![Website](https://img.shields.io/badge/Website-opencivil--project.github.io-brightgreen.svg)](https://opencivil-project.github.io/)

</div>

---

## 👋 Welcome to the OpenCivil Project

**Open//Structures** is an interactive 3D structural modeling and finite element analysis platform developed at Middle East Technical University (METU). Built for civil engineering students, educators, and earthquake engineering researchers, it brings together an inspectable **Native 3D FEM Solver** and integrated **OpenSees 3.8** nonlinear/dynamic analysis — uniting full element-matrix visibility, modern 3D OpenGL visualization, and experimentally validated cyclic nonlinear response in a single desktop environment.

> *"From element stiffness matrices to nonlinear cyclic RC hysteresis — verifiable structural engineering from first principles."*

---

## 📦 Repositories & Resources

| Resource | Description | Status |
| :--- | :--- | :---: |
| [**Open-Structures**](https://github.com/OpenCivil-Project/Open-Structures) | Flagship 3D structural analysis & nonlinear FEM desktop application (GUI, Native FEM, OpenSees 3.8 integration, CLI) | 🔵 v0.8.60 Beta |
| [**opencivil-project.github.io**](https://opencivil-project.github.io/) | Project overview, documentation portal, and release highlights | 🟢 Live |

---

## 🖼️ Visual Highlights (`v0.8.60`)

| Dark Mode — 6-Story RC Building (`7,647` Joints · `6,092` Shells) | Smooth Shell Bending Contours (`M11`) & Project Tabs |
| :---: | :---: |
| ![Open//Structures 6-Story RC Building in Dark Mode](https://raw.githubusercontent.com/OpenCivil-Project/Open-Structures/main/images/hero-dark-3d.jpg) | ![Open//Structures Shell M11 Contours and Multi-Project Tabs](https://raw.githubusercontent.com/OpenCivil-Project/Open-Structures/main/images/shell-contours-m11.jpg) |
| **Dual Viewports with 3D Translucent Ghost Context** | **Story & Floor Plane Isolation (`XY` Slice)** |
| ![Synchronized Dual Viewport with 3D Ghost Structure](https://raw.githubusercontent.com/OpenCivil-Project/Open-Structures/main/images/dual-viewport-ghost.jpg) | ![XY Floor Plane Isolation View](https://raw.githubusercontent.com/OpenCivil-Project/Open-Structures/main/images/story-isolation.jpg) |

---

## ✨ What's Inside

### 🔬 Dual-Engine Solver & Inspectable Matrix Architecture
- **Native 3D FEM Engine**: Direct on-canvas inspection and JSON export of `12×12` local stiffness matrices `[k]`, transformation matrices `[T]`, condensed release matrices, fixed-end forces (`FEF`), and element Free Body Diagrams.
- **OpenSees 3.8 Integration & Python Exporter**: Execute distributed-plasticity fiber, cyclic pushover, and nonlinear time-history analyses directly inside the desktop app — or export any model to a standalone reproducible OpenSeesPy script package via `File > Export OpenSees Python...`.

### 🧱 Comprehensive Element Library
- **3D Timoshenko Frames**: Shear deformation, 11 cardinal insertion points, rigid end offsets, static-condensation releases, **nonprismatic tapered/stepped sections**, and force/moment limits.
- **4-Node Shells & Tributary Slabs**: Thick/thin plate-shell bending & membrane (`DKQ` / `MITC4`), local axis rotation, smooth joint-averaged force/moment contours (`M11`, `M22`, `M12`, `F11`, `F22`, `V13`, `V23`), and **1-Way / 2-Way Tributary Slabs**.
- **Links, Springs, Cables & Coupled Solids**: Multi-DOF links with customizable per-link display colors, joint springs, **joint local coordinate axes**, catenary cables, rigid diaphragms, and **Tet10 Quadratic Solid FEM** with 3D Von Mises stress contours.

### 📊 Full Linear, Nonlinear & Dynamic Analysis Suite

| Analysis Type | Highlights |
| :--- | :--- |
| **Linear Static & Staged Construction** | Full 3D frame, shell, link & solid analysis · Self-weight · Load combinations · Multi-step construction sequences |
| **Nonlinear Static (Pushover & Cyclic)** | `P–Δ` & Full Corotational geometry · Concentrated plastic hinges (Takeda / bilinear) · Fiber sections (`Mander`, `Saatcioglu–Razvi`, `Modified Kent–Park`; 8 concrete & 8 steel cyclic models) · Fiber stress–strain recorders |
| **Modal (Eigenvalue)** | Shift-invert eigensolver · Mass participation ratios · 3D mode-shape animation & grid export |
| **Response Spectrum (TBDY 2018)** | Built-in Turkish Seismic Code horizontal & vertical spectra (`ZA–ZE`, `CQC`/`SRSS`) · Ground-motion spectrum generator |
| **Linear & Nonlinear Time History** | Modal Superposition, Newmark-β & HHT-α direct integration · Dynamic load patterns · Free vibration · 3D seismic playback |
| **Linear Buckling** | Elastic critical buckling load factors & 3D buckled mode shapes |

### 🖥️ Modern Tabbed GUI + Embedded `OC>` Terminal
Work visually in a **multi-project tabbed workspace** (with live Recent Project thumbnails, Crash-Recovery Autosave, branching `.history.sqlite3` Model History, synchronized Dual Viewports, and Light/Dark themes) or drive the model directly from the embedded `OC>` CLI panel and standalone `python cli.py` REPL:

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

## ✅ Experimental & Analytical Validation

### PEER Structural Performance Database — Cyclic RC Column Campaign (`N = 27`)

Nonlinear fiber-section column models built in **Open//Structures / OpenSees** (`forceBeamColumn`, `HingeRadau` plastic-hinge integration `Lp = 0.08L + 0.022 fy db`, Corotational `P–Δ` aligned with PEER Cases I–III) were validated across **27 rectangular flexural RC columns** from the **PEER Structural Performance Database** (Berry et al., 2004) over their complete chronological reversed-cyclic displacement protocols:

- **Mean Normalized Force-Curve RMSE (`e_c`)**: **`9.89%`** (Median `9.83%`, SD `2.37 pp`)
- **Mean Cycle-by-Cycle Energy Error (`e_E`)**: **`8.36%`** (Median `8.43%`, SD `3.01 pp`)
- **Confinement & Material Breadth**: **Mander** (`63.0%`), **Saatcioglu–Razvi** (`29.6%`), and **Modified Kent–Park** (`7.4%`) across 8 concrete laws and 8 reinforcing steel cyclic laws.

#### Spotlight Benchmark — Gill, Park & Priestley (1979), Specimen No. 3
`550 × 550 mm` cantilever (`L = 1,200 mm`, `P = 2,719 kN`, axial load ratio `0.42`, `f'c = 21.4 MPa` → confined `f'cc = 32.5 MPa`, `12Ø24 mm` bars, `Ø10 @ 75 mm` 4-leg ties, `588` fibers, `Mander + Concrete02 + ReinforcingSteel`, `701`-point cyclic history): **`e_c = 5.28%`** force-curve RMSE and **`e_E = 4.72%`** cycle energy error.

![Gill et al. 1979 No. 3 Cyclic Force-Displacement Hysteresis Comparison](https://raw.githubusercontent.com/OpenCivil-Project/Open-Structures/main/images/peer/gill3_cyclic_fh_comparison.png)

![Gill et al. 1979 No. 3 Fiber Section Mesh and Rebar Stress-Strain Hysteresis](https://raw.githubusercontent.com/OpenCivil-Project/Open-Structures/main/images/peer/gill3_fiber_rebar_hysteresis.png)

| Rank | PEER Specimen | Confinement | Concrete Law | Steel Law | Force Error (`e_c`) | Energy Error (`e_E`) |
| :---: | :--- | :--- | :--- | :--- | :---: | :---: |
| **1** | **Gill et al. (1979), No. 3** | Mander | `Concrete02` | `ReinforcingSteel` | **5.28%** | **4.72%** |
| **2** | **Ang et al. (1981), No. 3** | Mander | `Concrete02` | `Steel4` | **5.48%** | **3.08%** |
| **3** | **Atalay & Penzien (1975), No. 5S1** | Saatcioglu–Razvi | `Concrete01` | `ReinforcingSteel` | **6.70%** | **7.87%** |
| **4** | **Gill et al. (1979), No. 2** | Mander | `Concrete02` | `ReinforcingSteel` | **6.93%** | **7.97%** |
| **5** | **Ang et al. (1981), No. 4** | Mander | `Concrete02` | `Steel02` | **7.26%** | **7.13%** |

### Linear Static, Modal & TBDY 2018 Seismic Benchmark Accuracy

| Analysis Type | Benchmark Agreement |
| :--- | :--- |
| **Linear Static** — nodal displacements, support reactions, internal forces, Timoshenko shear, offsets & releases | ✅ 6+ decimal places / machine precision |
| **Modal Analysis** — natural periods, normalized mode shapes, modal mass participation | ✅ 7+ decimal places |
| **Response Spectrum (TBDY 2018)** — spectral accelerations, `CQC`/`SRSS` modal combination, base shear | ✅ 6+ decimal places |

---

## 🚀 Getting Started

**Windows Desktop Installer (No Python Required):**
Download `OpenStructures_Setup_v0.8.60.exe` from [Latest Releases](https://github.com/OpenCivil-Project/Open-Structures/releases/latest) — includes the bundled runtime and OpenSees 3.8 engine.

**Run from Source:**
```bash
git clone https://github.com/OpenCivil-Project/Open-Structures.git
cd Open-Structures
pip install -r requirements.txt
python app/main.py
```

**Standalone Terminal REPL:**
```bash
python cli.py               # blank model
python cli.py model.mf      # open an existing project
```

---

## 👨‍💻 About the Developer

**Shaikh Ahmed Azad** — Civil Engineering student at [Middle East Technical University (METU)](https://metu.edu.tr), Ankara, Turkey.

Specializing in computational structural engineering and earthquake engineering. Published researcher (INTER 2026, Norway) and national finalist in the DASK Earthquake Resistant Building Design Competition (2026).

📧 [ahmed.azad@metu.edu.tr](mailto:ahmed.azad@metu.edu.tr) · 🌐 [opencivil-project.github.io](https://opencivil-project.github.io/) · 💻 [GitHub](https://github.com/ShaikhAhmedAzad)

---

## 📄 Citation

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

**⭐ If Open//Structures helped you learn or research FEM, star the flagship repository!**

[📥 Download v0.8.60](https://github.com/OpenCivil-Project/Open-Structures/releases/latest) · [🐛 Issues](https://github.com/OpenCivil-Project/Open-Structures/issues) · [💡 Discussions](https://github.com/OpenCivil-Project/Open-Structures/discussions) · [🌐 Website](https://opencivil-project.github.io/)

<br/>

*[OpenCivil Educational Use Terms](https://github.com/OpenCivil-Project/Open-Structures/blob/main/LICENSE) · Free for Personal Noncommercial Education · Built at METU, Ankara*

</div>
