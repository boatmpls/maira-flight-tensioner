# Hardware Build, Wiring & Flashing Guide

MAIRA FlightTensioner is a DCS World flight-sim software controller designed for **Marvin Herbold's DIY MAIRA G-Tensioner** hardware.

> **Official Hardware Design Credit:**  
> All mechanical CAD / 3D-printable parts, harness mounting instructions, and the `SBT.ino` Arduino firmware come from Marvin Herbold's official MAIRA project at **[mairapp.com/home/maira-g-tensioner](https://mairapp.com/home/maira-g-tensioner/)**. Follow Marvin's official guide for mechanical assembly and to obtain `SBT.ino`.

This document summarizes the electronics bill of materials, wiring pinout, firmware flashing steps, serial protocol, and safe first-time calibration for flight-sim use.

---

## 1. Bill of Materials (Electronics Overview)

| Component | Specification | Notes |
| :--- | :--- | :--- |
| **Microcontroller** | 1× Arduino Nano (ATmega328P) | USB-Serial CH340 or FTDI clone works cleanly (`115200` baud). |
| **Servos** | 2× DS51150 12V Digital Servos | 180° range (`500–2500 µs` pulse width, `1500 µs` center), high-torque metal gear. |
| **Power Supply** | 1× 12V DC Power Supply (20A+ recommended) | Dual DS51150 servos draw high peak current under sustained 5–6G loads. **Never power servos from the Arduino 5V pin.** |
| **Harness** | 4-point or 5-point shoulder harness | Mount shoulder straps behind the seat backrest routed over the tensioner arms. |
| **Mechanical / Mounts** | 3D-printed arms, brackets & enclosure | Download from [mairapp.com/home/maira-g-tensioner](https://mairapp.com/home/maira-g-tensioner/). |
| **Cooling & Cabling** | Optional 12V cooling fan + USB cable + 14–16 AWG power wire | Use sufficiently thick power leads between the 12V PSU and servo power rail. |

---

## 2. Wiring & Pinout

`SBT.ino` drives the two DS51150 servos from pins **`D10`** (Left) and **`D9`** (Right).

```mermaid
flowchart LR
    PC["PC USB Port"] -->|"5V USB Serial<br/>115200 baud"| NANO["Arduino Nano"]
    PSU["12V DC Power Supply<br/>(20A+)"] -->|"+12V Power"| LSERVO["Left DS51150 Servo"]
    PSU -->|"+12V Power"| RSERVO["Right DS51150 Servo"]
    PSU -.->|"COMMON GND<br/>(Critical!)"| GND["Shared Ground Bus"]
    GND -.-> NANO
    GND -.-> LSERVO
    GND -.-> RSERVO
    NANO -->|"Signal Pin D10"| LSERVO
    NANO -->|"Signal Pin D9"| RSERVO
```

### Pin Reference

| Arduino Nano Pin | Connection |
| :--- | :--- |
| **`D10`** | Left DS51150 signal wire (yellow/white) |
| **`D9`** | Right DS51150 signal wire (yellow/white) |
| **`GND`** | Common ground tied to **12V PSU `-` (GND)** and both servo ground wires (black/brown) |
| **USB Port** | Connects to PC for 5V Arduino logic power and `115200` baud serial data |

> [!CAUTION]
> **Always connect a Common Ground (`GND`)** between the Arduino Nano and the 12V servo power supply, and **never** connect `+12V` to the Arduino `5V` or signal pins. Without a shared ground reference, PWM servo signals will jitter erratically.

---

## 3. Flashing `SBT.ino` to the Arduino Nano

1. Install **MAIRA** (or download the official `SBT.ino` sketch from [mairapp.com/home/maira-g-tensioner](https://mairapp.com/home/maira-g-tensioner/)).
2. Open **`SBT.ino`** in the **Arduino IDE**.
3. Check the servo mirror constant near line 159 if your physical mounting differs:
   ```cpp
   const ServoInversionMode servoInversionMode = ServoInversionMode_Left;
   ```
   *(FlightTensioner also supports the runtime **Inverted Arms** toggle for upside-down mounting.)*
4. Select **Tools → Board → Arduino Nano**.
   - For CH340 Arduino Nano clones, select **Tools → Processor → ATmega328P (Old Bootloader)** if uploading fails with the standard bootloader.
5. Select the Arduino's **COM Port** and click **Upload**.
6. **Verify via Serial Monitor:**
   - Open **Tools → Serial Monitor**, set baud rate to **`115200`** and line ending to **Newline**.
   - Type `WHAT ARE YOU?` and press Enter.
   - Confirm the Nano replies: `MAIRA SBT`.

---

## 4. Safe First-Time Mechanical Setup & Calibration

> [!WARNING]
> **Center the servos BEFORE attaching the belt arms!**  
> If an arm is bolted on while rotated near its mechanical stop, powering up or commanding `90°` can bind the servo or damage 3D-printed brackets.

1. With the servo horns/arms **removed**, power on the 12V supply and connect FlightTensioner (`Calibration & Sandbox Test` tab).
2. Set conservative limits first:
   - **Minimum Angle:** `60°`
   - **Neutral Angle:** `90°`
   - **Maximum Angle:** `120°`
   - **Max Servo Speed:** `180°/s`
3. Enable **Virtual Flight Sandbox** at `1.0G` (so both servos hold `90°` Neutral), then attach the tensioner arms in their centered neutral geometry.
4. Click **Calibration Sweep** *before* strapping into the harness to verify smooth, unobstructed travel from `Min` to `Max` and confirm both arms move in the same tightening direction (if left/right are swapped, toggle **Inverted Arms**).
5. Strap in and fine-tune:
   - **`Neutral` (`1.0G`):** Snug, comfortable cruise tension.
   - **`Max` (`+6G`):** Firm pull into the seat without discomfort.
   - **`Min` (`<1G` unloading):** Light slack for floating/pushover feel.
   - **`Release Angle`:** Optional deeper slack (e.g., `35°–45°`) triggered by your Harness Release keybind/modifier so you can lean forward or check six in VR.

---

## 5. `SBT.ino` Serial Protocol Reference

FlightTensioner communicates with stock `SBT.ino` over `115200` baud, `8N1`, newline-delimited ASCII:

| Command | Format | Description |
| :--- | :--- | :--- |
| Handshake | `WHAT ARE YOU?` | Arduino replies `MAIRA SBT` |
| Set Target | `SLxxxxRyyyy` | Left/Right target in tenths of a degree (`0000`–`1800` = `0.0°`–`180.0°`) |
| Set Vibration | `ELXXxxRYYyy` | Per-arm sine overlay (`XX` = `00–50` Hz, `xx` = `00–60°` peak-to-peak amplitude) |
| Set Min Limit | `ALxxxxRyyyy` | Minimum limit (EEPROM persisted). FlightTensioner sets `AL = min(min_deg, release_deg)` so Harness Release never writes EEPROM on toggles. |
| Set Max Limit | `BLxxxxRyyyy` | Maximum limit (EEPROM persisted) |
| Set Neutral | `NLxxxxRyyyy` | Neutral position (EEPROM persisted) |
| Set Max Speed | `MLxxxxRyyyy` | Velocity limiter in tenths-deg/s (`0050`–`5000`, EEPROM persisted) |
| Inverted Arms | `IL0001R0001` / `IL0000R0000` | Swaps physical L/R mounting orientation (EEPROM persisted) |

If no `S` command arrives for `1000 ms`, `SBT.ino` automatically disables vibration and moves both servos smoothly to their saved minimum position.
