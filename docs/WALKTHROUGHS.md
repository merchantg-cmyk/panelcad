# PanelCAD Walkthroughs

Hands-on, runnable demos across all three shipped industrial example panels. Each walkthrough progresses from **Build** -> **Capture** -> **Troubleshoot** (altered-reality focus views and fault diagnosis).

Set headless environment variables first when running without a display:

```bash
export QT_QPA_PLATFORM=offscreen
export PANELCAD_BUG_REPORTS=off
export PANELCAD_WEB_ACCESS=off
```

Every command below is executed verbatim by automated verification against a scratch output directory `out/`.

---

## Walkthrough 1: DOL Motor Starter (480V / 120V)

Project: `examples/panels/01_dol_motor_starter.pcad.yaml`  
Pre-built manifest: `examples/panels/01_dol_motor_starter.twin.json`

### 1. Build — copy, validate, check, and export print package

```bash
python -m panelcad.cli.main example 01_dol_motor_starter --out out/ex01_dol.pcad.yaml --json
python -m panelcad.cli.main validate out/ex01_dol.pcad.yaml
python -m panelcad.cli.main check out/ex01_dol.pcad.yaml --json
python -m panelcad.cli.main package out/ex01_dol.pcad.yaml --pdf out/ex01_dol_package.pdf --json
python -m panelcad.cli.main bom export out/ex01_dol.pcad.yaml --out out/ex01_bom.csv --grouped --json
python -m panelcad.cli.main electrical wire-list out/ex01_dol.pcad.yaml --out out/ex01_wires.csv --json
```

### 2. Capture — inspect layout spec and export digital-twin manifest

```bash
python -m panelcad.cli.main camera-check spec --project out/ex01_dol.pcad.yaml --sheet enclosure --stage before
python -m panelcad.cli.main twin-manifest out/ex01_dol.pcad.yaml --out out/ex01_dol.twin.json --example-id 01_dol_motor_starter --json
```

### 3. Troubleshoot — altered-reality focus views and fault diagnosis

```bash
python -m panelcad.cli.main electrical troubleshoot circuit out/ex01_dol.pcad.yaml --ref K1
python -m panelcad.cli.main electrical troubleshoot guide out/ex01_dol.pcad.yaml --ref M1 --symptom motor_wont_start
python -m panelcad.cli.main focus-view out/ex01_dol.pcad.yaml --wire 104 --fault motor_wont_start --mode fault_path --sheet control --out out/ex01_focus_wire.png --json
python -m panelcad.cli.main focus-view out/ex01_dol.pcad.yaml --device K1 --fault motor_wont_start --mode fault_path --sheet enclosure --out out/ex01_focus_layout.png --json
```

---

## Walkthrough 2: VFD + PLC Conveyor Panel (480V / 24VDC)

Project: `examples/panels/02_vfd_plc_conveyor_panel.pcad.yaml`  
Pre-built manifest: `examples/panels/02_vfd_plc_conveyor_panel.twin.json`

### 1. Build — copy, validate, check, and export multi-sheet package

```bash
python -m panelcad.cli.main example 02_vfd_plc_conveyor_panel --out out/ex02_vfd_plc.pcad.yaml --json
python -m panelcad.cli.main validate out/ex02_vfd_plc.pcad.yaml
python -m panelcad.cli.main check out/ex02_vfd_plc.pcad.yaml --json
python -m panelcad.cli.main package out/ex02_vfd_plc.pcad.yaml --pdf out/ex02_vfd_plc_package.pdf --json
python -m panelcad.cli.main electrical from-to out/ex02_vfd_plc.pcad.yaml --out out/ex02_from_to.csv
```

### 2. Capture — inspect layout spec and export digital-twin manifest

```bash
python -m panelcad.cli.main camera-check spec --project out/ex02_vfd_plc.pcad.yaml --sheet enclosure --stage after
python -m panelcad.cli.main twin-manifest out/ex02_vfd_plc.pcad.yaml --out out/ex02_vfd_plc.twin.json --example-id 02_vfd_plc_conveyor_panel --json
```

### 3. Troubleshoot — isolate VFD circuit and diagnose fault

```bash
python -m panelcad.cli.main electrical troubleshoot circuit out/ex02_vfd_plc.pcad.yaml --ref U1
python -m panelcad.cli.main electrical troubleshoot checkpoints out/ex02_vfd_plc.pcad.yaml --ref U1 --symptom vfd_faulted
python -m panelcad.cli.main focus-view out/ex02_vfd_plc.pcad.yaml --device U1 --fault vfd_faulted --mode isolate_circuit --sheet power --out out/ex02_focus_vfd.png --json
python -m panelcad.cli.main focus-view out/ex02_vfd_plc.pcad.yaml --device A1 --fault plc_input_not_seen --mode dim_others --sheet enclosure --out out/ex02_focus_plc_layout.png --json
```

---

## Walkthrough 3: Dual Booster Pump Control Panel (480V / 120V / 24VDC)

Project: `examples/panels/03_booster_pump_control_panel.pcad.yaml`  
Pre-built manifest: `examples/panels/03_booster_pump_control_panel.twin.json`

### 1. Build — copy, validate, check, and export package

```bash
python -m panelcad.cli.main example 03_booster_pump_control_panel --out out/ex03_pump.pcad.yaml --json
python -m panelcad.cli.main validate out/ex03_pump.pcad.yaml
python -m panelcad.cli.main check out/ex03_pump.pcad.yaml --json
python -m panelcad.cli.main package out/ex03_pump.pcad.yaml --pdf out/ex03_pump_package.pdf --json
```

### 2. Capture — inspect layout spec and export digital-twin manifest

```bash
python -m panelcad.cli.main camera-check spec --project out/ex03_pump.pcad.yaml --sheet enclosure --stage before
python -m panelcad.cli.main twin-manifest out/ex03_pump.pcad.yaml --out out/ex03_pump.twin.json --example-id 03_booster_pump_control_panel --json
```

### 3. Troubleshoot — focus Pump 1 / Pump 2 control circuits

```bash
python -m panelcad.cli.main electrical troubleshoot circuit out/ex03_pump.pcad.yaml --ref M1
python -m panelcad.cli.main electrical troubleshoot guide out/ex03_pump.pcad.yaml --ref M2 --symptom motor_wont_start
python -m panelcad.cli.main focus-view out/ex03_pump.pcad.yaml --wire 113 --fault motor_wont_start --mode fault_path --sheet control --out out/ex03_focus_pump1.png --json
python -m panelcad.cli.main focus-view out/ex03_pump.pcad.yaml --device K2 --fault motor_trips --mode fault_path --sheet enclosure --out out/ex03_focus_pump2_layout.png --json
```
