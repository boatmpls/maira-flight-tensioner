<p align="center">
  <img src="docs/assets/icon.png" alt="MAIRA FlightTensioner Icon" width="110" />
</p>

# MAIRA FlightTensioner

**A dedicated, low-latency DCS World flight-simulator controller for the DIY [MAIRA G-Tensioner](https://mairapp.com/home/maira-g-tensioner/) seatbelt tensioner — built specifically for WWII warbirds and VR.**

[![Project Website](https://img.shields.io/badge/Docs%20%26%20Build%20Guide-GitHub%20Pages-f59e0b?style=flat-square)](https://boatmpls.github.io/maira-flight-tensioner/)
[![Tests](https://github.com/boatmpls/maira-flight-tensioner/actions/workflows/tests.yml/badge.svg)](https://github.com/boatmpls/maira-flight-tensioner/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-22c55e?style=flat-square)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-38bdf8?style=flat-square)](https://www.python.org/)

> **Zero Arduino firmware changes required.** MAIRA FlightTensioner speaks natively to Marvin Herbold's stock `SBT.ino` firmware over USB serial (`115200` baud) and reads DCS World telemetry directly via `Export.lua` — no SimHub required.

![MAIRA FlightTensioner Dashboard — G-Load & Stall Buffet](docs/assets/dashboard-gload.png)

<details>
<summary>More screenshots (Harness Release Modifier, Calibration &amp; Virtual Sandbox)</summary>

![MAIRA FlightTensioner — Harness Release Keybind Modifier & Calibration](docs/assets/dashboard-release.png)

</details>

---

## Why a Dedicated Flight-Sim Controller?

Sim-racing belt tensioner plugins (such as SimHub's racing plugins) assume a car on a flat track: symmetric `±MaxG` heave centered at `0G`, heavy cornering sway, and vibration driven only by car ABS. In a DCS World warbird, flight physics behave very differently:

| Sensation | Sim-Racing Plugin | MAIRA FlightTensioner (DCS Flight-Native) |
| :--- | :--- | :--- |
| **Straight & Level** | Centered around `0G` | Anchored at **`+1.0G`**, with asymmetric `+1G → +6.5G` pull and `<1G` unloading |
| **Coordinated Turns** | Expects lateral Sway (almost `0` in a coordinated aircraft turn!) | Sustained vertical G (`Ny`) pulls you into the seat; roll rate & slip ball drive subtle L/R cues |
| **Stall Warning** | None | **High-AoA accelerated stall buffet** using the Arduino's built-in 50 Hz sine generator + max-angle headroom protection |
| **Runway vs. Air** | Single surge scale (too weak in air or slams on wheel braking) | Automatic **Weight-on-Wheels crossfade**: braking surge, touchdown sink-rate thump, and runway rumble |
| **Weapons & Harness** | Car ABS only | `.50 cal` gunfire recoil, ordnance release thump, engine idle hum, and **cross-device Harness Release + Modifier keybind** |

---

## Key Features

- **5-Layer Warbird Cue Engine (100 Hz):**
  1. **Asymmetric 1G-Referenced Vertical G** with 3 live-switchable modes (`+G Tighten / <1G Relax`, `Both +G & Neg-G Tighten`, `Neg-G / Pushover Only`) and an interactive live G-curve graph.
  2. **High-AoA / Accelerated Stall Buffet** gated by IAS & airborne state, with optional slip-based wing-drop asymmetry and automatic headroom protection so buffet stays crisp at 5–6G.
  3. **Roll-Rate & Sideslip Differential** (Left/Right shoulder cues, Tighten-Only or Push-Pull).
  4. **Ground & Landing Cues** (braking surge, touchdown impact thump scaled to sink rate, speed-scaled runway rumble).
  5. **Gunfire Recoil, Ordnance Release & Engine Idle** with phase-safe vibration priority arbitration (`Gunfire > Stall Buffet > Runway Rumble > Engine Idle`).
- **Cross-Device Harness Release Keybind + Modifier:**
  - Hold any button on one controller (e.g., a pinky button on your HOTAS) and press any button on another device (e.g., a Gear-Falcon BB9 button box or keyboard key) to smoothly release your harness for checking six or flipping cockpit switches in VR.
  - Adjustable **Release Angle** can unwind *below* your normal flight `Min` angle with zero EEPROM wear on toggles, supports **Toggle** or **Hold** mode, resolves friendly Windows device names & VID/PIDs, and includes a live **`MODIFIER HELD`** indicator.
- **Preloaded Warbird Presets & Auto-Switching:**
  - Includes real-airfoil starter presets for **P-51D Mustang** (`11.5°–15.5°` AoA buffet), **P-47D Thunderbolt** (`13.5°–18.5°` AoA buffet), and **Default Warbird**, plus one-click profile cloning for Spitfire, Bf 109, Fw 190, Mosquito, Corsair, etc.
- **VR-Friendly Dashboard & System Tray:**
  - Dark-mode web UI at `http://127.0.0.1:8765` (with `--lan` option for phone/tablet tuning), **Virtual Flight Sandbox** sliders to test sensations without launching DCS, and a Windows system tray icon.
- **One-Click Safe DCS `Export.lua` Installer:**
  - Uses standard ownship export only (`allow_ownship_export`, multiplayer server friendly), backs up `Export.lua`, and safely chains onto SRS, Tacview, SimHub, and SimShaker.

---

## Hardware Build Guide & Estimated Cost

Want to build the physical G-Tensioner rig from scratch?
Read the full **[Parts List, Wiring & Flashing Guide](docs/hardware-build.md)** (or view it on the **[GitHub Pages site](https://boatmpls.github.io/maira-flight-tensioner/#hardware)**).

| WWII Cockpit & Custom 2-Point Canvas Harness | Under-Seat MAIRA G-Tensioner (`DS51150-12V`) |
| :---: | :---: |
| <img src="docs/assets/rig-cockpit-harness.jpg" alt="WWII Cockpit with 2-point tan canvas harness" width="420" /> | <img src="docs/assets/rig-tensioner-closeup.jpg" alt="Under-seat MAIRA G-Tensioner close-up" width="420" /> |

- **2-Point WWII Harness Tip:** For flight sims, a simple **2-point shoulder harness** works great — making your own out of tan canvas webbing keeps the setup simple and gives the pit an authentic WWII warbird aesthetic (no bulky 4/5-point racing harness required).
- **Estimated DIY Build Cost:** **~$183 – $335 USD** complete (or **~$168 – $270 USD** without harness, assuming 3D printer access) — compared to $1,000–$2,000+ for commercial active belt tensioners.
- **Core Electronics:** **Arduino Nano** + **2× DS51150 12V 150kg·cm servos** (`D10` Left, `D9` Right) + **12V 20A+ DC power supply** (with common ground tied to Arduino `GND`).
- **Mechanical Design & Firmware Credit:** 3D-print files, mechanical assembly, and `SBT.ino` Arduino firmware are created by **Marvin Herbold** at **[mairapp.com/home/maira-g-tensioner](https://mairapp.com/home/maira-g-tensioner/)**.

---

## Software Installation & Quick Start (Windows)

### Prerequisites
- **Windows 10 / 11**
- **Python 3.10+** ([python.org](https://www.python.org/downloads/) — check *"Add Python to PATH"* during install)
- Built MAIRA G-Tensioner flashed with `SBT.ino` (connected via USB)

### 1. Download & Install Dependencies
```powershell
git clone https://github.com/boatmpls/maira-flight-tensioner.git
cd maira-flight-tensioner
python -m pip install --user -r requirements.txt
```

### 2. Launch FlightTensioner (or Create a Desktop Shortcut)
Make sure SimHub / MAIRA isn't holding the Arduino's COM port, then double-click:
- **`launch_flight_tensioner.bat`** (auto-minimizes console, opens dashboard at `http://127.0.0.1:8765`, sits in Windows system tray)
- or **`launch_tray_silent.vbs`** (tray-only, no console window)
- Optional: run `powershell -ExecutionPolicy Bypass -File create_desktop_shortcut.ps1` to create a Desktop shortcut with the vintage WWII cockpit G-meter icon.

Command-line flags:
```powershell
python -m flight_tensioner.main --lan       # Accessible from a phone/tablet on your local Wi-Fi
python -m flight_tensioner.main --no-tray   # Run in terminal without system tray icon
python -m flight_tensioner.main --mock      # Dry-run without hardware attached
```

### 3. Calibrate & Bench Test (Before Launching DCS)
1. Confirm the top-right status pill turns green (`SBT: COMx`).
2. Open **Calibration & Sandbox Test**:
   - Verify **Minimum**, **Neutral**, and **Maximum** angles (safe starter defaults: `60° / 90° / 120°`, `180°/s`).
   - Click **Calibration Sweep**, **Test Stall Buffet**, or enable **Virtual Flight Sandbox** to compare all 3 Vertical G modes while seated in your rig.
   - Optionally bind a **Modifier** (e.g., HOTAS pinky button) + **Trigger** (e.g., button-box switch) for **Harness Release** and dial in your **Release Angle**.

### 4. Connect DCS World (One Click)
1. Open the **DCS Export Setup** tab.
2. Click **Install Hook** next to your `Saved Games\DCS` (or `DCS.openbeta`) folder.
   - Automatically backs up your existing `Export.lua` and preserves SRS, Tacview, SimHub, and SimShaker.
3. Launch DCS World in a warbird (e.g., P-51D or P-47D) and fly!

---

## Running Automated Tests

```powershell
python -m pytest -v
```

---

## Credits & License

- **MAIRA G-Tensioner Hardware & `SBT.ino` Firmware:** Created by **Marvin Herbold** — visit **[mairapp.com/home/maira-g-tensioner](https://mairapp.com/home/maira-g-tensioner/)** for the official mechanical build instructions, 3D-printable parts, and `SBT.ino` sketch.
- **MAIRA FlightTensioner Software:** Licensed under the **[MIT License](LICENSE)**.
