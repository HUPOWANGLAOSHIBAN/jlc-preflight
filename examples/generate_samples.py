"""Generate deterministic .eprj3 sample projects for JLC-PreFlight."""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path
from typing import Any, Sequence


def part(
    designator: str,
    name: str,
    footprint: str,
    lcsc: str,
    mpn: str,
    manufacturer: str,
    category: str,
    description: str,
    quantity: int = 1,
) -> dict[str, Any]:
    return {
        "designator": designator,
        "name": name,
        "footprint": footprint,
        "lcsc": lcsc,
        "quantity": quantity,
        "library": "LCSC",
        "mpn": mpn,
        "manufacturer": manufacturer,
        "category": category,
        "description": description,
    }


def bom(*pairs: tuple[str, int]) -> list[dict[str, Any]]:
    return [{"designator": designator, "quantity": quantity} for designator, quantity in pairs]


def case1_stm32_minimal() -> dict[str, Any]:
    components = [
        part("U1", "STM32F103C8T6", "LQFP-48_L7.0-W7.0-P0.50-LS9.0-BL", "C8734", "STM32F103C8T6", "STMicroelectronics", "MCU", "ARM Cortex-M3 72MHz 64KB Flash, 20KB SRAM"),
        part("C1", "100nF", "C0603", "C14663", "CL10B104KB8NNNC", "Samsung", "Capacitor", "Decoupling capacitor"),
        part("C2", "10uF", "C0805", "C15850", "CL21A106KAYNNNE", "Samsung", "Capacitor", "Bulk capacitor"),
        part("C3", "100nF", "C0603", "C14663", "CL10B104KB8NNNC", "Samsung", "Capacitor", "Reset capacitor"),
        part("R1", "10k", "R0603", "C25804", "RC0603FR-0710KL", "YAGEO", "Resistor", "BOOT0 pulldown"),
        part("R2", "10k", "R0603", "C25804", "RC0603FR-0710KL", "YAGEO", "Resistor", "NRST pullup"),
        part("R3", "330R", "R0603", "C23138", "RC0603FR-07330RL", "YAGEO", "Resistor", "LED current limiting"),
        part("D1", "LED_Green", "LED0603-RD", "C72043", "KT-0603G", "KENTO", "LED", "Power indicator LED"),
        part("SW1", "SW_Push", "SW-SMD_4P-L5.1-W5.1-P3.70-LS6.5-TL", "C139154", "TS-1187A-B-A-B", "XKB", "Switch", "Reset tactile switch"),
        part("J1", "Header_1x04", "HDR-TH_4P-P2.54-V", "C27193", "PZ254V-11-04P", "XKB", "Connector", "SWD programming header"),
        part("J2", "Header_1x02", "HDR-TH_2P-P2.54-V", "C124378", "PZ254V-11-02P", "XKB", "Connector", "Power header"),
    ]
    bom_items = bom(
        ("U1", 1), ("C1", 1), ("C2", 1), ("C3", 1), ("R1", 1), ("R2", 1),
        ("R3", 1), ("D1", 1), ("SW1", 1), ("J1", 1), ("J2", 1),
    )
    nets = [
        {"name": "3V3", "pins": ["U1.1", "C1.1", "C2.1", "R2.1", "J1.1", "J2.1"]},
        {"name": "GND", "pins": ["U1.2", "C1.2", "C2.2", "C3.2", "R1.2", "D1.2", "SW1.2", "J1.2", "J2.2"]},
        {"name": "NRST", "pins": ["U1.7", "C3.1", "R2.2", "SW1.1"]},
        {"name": "BOOT0", "pins": ["U1.44", "R1.1"]},
        {"name": "LED_CTRL", "pins": ["U1.10", "R3.1"]},
        {"name": "LED_A", "pins": ["R3.2", "D1.1"]},
        {"name": "SWDIO", "pins": ["U1.34", "J1.3"]},
        {"name": "SWCLK", "pins": ["U1.37", "J1.4"]},
    ]
    return {
        "project": {
            "name": "STM32F103C8T6 Minimal Board", "board": "STM32-Minimal",
            "revision": "1.0", "author": "JLC-PreFlight Team",
        },
        "generator": "JLC-PreFlight sample generator",
        "components": components,
        "bom": bom_items,
        "nets": nets,
    }


def case2_buck_power() -> dict[str, Any]:
    components = [
        part("U1", "TPS5430DDA", "SOIC-8_L4.9-W3.9-P1.27-LS6.0-BL", "C47881", "TPS5430DDA", "Texas Instruments", "Power", "5.5V-36V 3A step-down converter"),
        part("L1", "22uH", "IND-SMD_4P-L7.0-W6.6-L7.0", "C408409", "CDRH5D28NP-220NC", "Sumida", "Inductor", "Power inductor"),
        part("D1", "SS34", "SMA_L4.3-W2.6-LS5.2-RD", "C8678", "SS34", "MDD", "Diode", "3A 40V Schottky diode"),
        part("C1", "10uF", "C1206", "C15850", "CL31A106KAHNNNE", "Samsung", "Capacitor", "Output capacitor"),
        part("C2", "100nF", "C0603", "C14663", "CL10B104KB8NNNC", "Samsung", "Capacitor", "Bootstrap capacitor"),
        part("C3", "47pF", "C0603", "", "CL10C470JB8NNNC", "Samsung", "Capacitor", "Feed-forward capacitor"),
        part("C4", "220uF", "CAP-SMD_6.3x7.7", "C96927", "EEE-FK1A221P", "Panasonic", "Capacitor", "Input bulk capacitor"),
        part("R1", "10k", "R0603", "C25804", "RC0603FR-0710KL", "YAGEO", "Resistor", "Feedback divider top"),
        part("R2", "3.24k", "R0603", "C4190", "RC0603FR-073K24L", "YAGEO", "Resistor", "Feedback divider bottom"),
        part("R3", "100k", "R0603", "", "RC0603FR-07100KL", "YAGEO", "Resistor", "Enable pull-up"),
        part("R4", "10k", "R0603", "C25804", "RC0603FR-0710KL", "YAGEO", "Resistor", "Frequency setting"),
        part("J1", "Header_1x02", "HDR-TH_2P-P2.54-V", "C124378", "PZ254V-11-02P", "XKB", "Connector", "Input power header"),
        part("J2", "Header_1x02", "HDR-TH_2P-P2.54-V", "C124378", "PZ254V-11-02P", "XKB", "Connector", "Output power header"),
        part("J3", "Header_1x02", "HDR-TH_2P-P2.54-V", "C124378", "PZ254V-11-02P", "XKB", "Connector", "Control header"),
    ]
    bom_items = bom(
        ("U1", 1), ("L1", 1), ("D1", 1), ("C1", 1), ("C2", 1), ("C3", 1), ("C4", 1),
        ("R1", 1), ("R2", 1), ("R3", 1), ("R4", 1), ("J1", 1), ("J2", 1), ("J3", 1),
    )
    nets = [
        {"name": "+5V", "pins": ["J1.1", "C4.1", "U1.2"]},
        {"name": "GND", "pins": ["J1.2", "C4.2", "U1.5", "D1.1", "C1.2", "R2.1", "C3.2", "J2.2", "J3.2", "R4.2"]},
        {"name": "PH", "pins": ["U1.8", "L1.1", "D1.2", "C2.2"]},
        {"name": "BOOT", "pins": ["U1.1", "C2.1"]},
        {"name": "3V3", "pins": ["L1.2", "C1.1", "R1.1", "J2.1"]},
        {"name": "VCC_3V3", "pins": ["J3.1", "R3.1"]},
        {"name": "+3.3V", "pins": ["C3.1", "R4.1"]},
        {"name": "EN", "pins": ["U1.3", "R3.2"]},
        {"name": "FB", "pins": ["U1.4", "R1.2", "R2.2"]},
    ]
    return {
        "project": {
            "name": "TPS5430 Buck Power Module", "board": "BUCK-3V3",
            "revision": "1.1", "author": "JLC-PreFlight Team",
        },
        "generator": "JLC-PreFlight sample generator",
        "components": components,
        "bom": bom_items,
        "nets": nets,
    }


def case3_defective_iot() -> dict[str, Any]:
    components = [
        part("U1", "STM32F103C8T6", "LQFP-48", "C8734", "STM32F103C8T6", "STMicroelectronics", "MCU", "Main controller"),
        part("U1", "ESP32-WROOM-32D", "MODULE-38P", "C701342", "ESP32-WROOM-32D", "Espressif", "Wireless", "Duplicate designator on purpose"),
        part("U?", "CH340C", "SOP-16", "C84681", "CH340C", "WCH", "Interface", "Unannotated designator"),
        part("R1", "10k", "", "C25804", "RC0603FR-0710KL", "YAGEO", "Resistor", "Missing footprint"),
        part("C1", "100nF", "C0603", "", "CL10B104KB8NNNC", "Samsung", "Capacitor", "Missing LCSC code"),
        part("C2", "10uF", "C0805", "C15850", "CL21A106KAYNNNE", "Samsung", "Capacitor", "Invalid quantity zero", quantity=0),
        part("L1", "10uH", "IND-SMD_4P", "C408409", "", "", "Inductor", "Missing MPN"),
        part("D1", "TVS 5V", "SOD-323", "C1234", "PESD5V0S1BA", "Nexperia", "Protection", "ESD protection"),
    ]
    bom_items = [
        {"designator": "U1", "quantity": 1},
        {"designator": "R1", "quantity": 2},
        {"designator": "C1", "quantity": 1},
        {"designator": "X9", "quantity": 1},
        {"quantity": 1},
    ]
    nets = [
        {"name": "3V3", "pins": ["U1.1", "C1.1", "C2.1"]},
        {"name": "VCC_3V3", "pins": ["U1.2", "D1.1"]},
        {"name": "GND", "pins": ["U1.3", "C1.2", "C2.2", "D1.2"]},
        {"name": "I2C_SDA", "pins": ["U1.4"]},
        {"name": "BOOT", "pins": []},
    ]
    return {
        "project": {
            "name": "Defective IoT Node Board", "board": "DEFECTIVE-IOT",
            "revision": "draft", "author": "JLC-PreFlight Team",
        },
        "generator": "JLC-PreFlight sample generator",
        "components": components,
        "bom": bom_items,
        "nets": nets,
    }


def json_bytes(data: Any) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def write_zip(path: Path, members: dict[str, bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, data)


def generate_samples(output_dir: str | Path | None = None) -> list[Path]:
    directory = Path(output_dir).expanduser() if output_dir is not None else Path(__file__).resolve().parent
    directory.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []

    case1_path = directory / "case1_stm32_minimal.eprj3"
    write_zip(case1_path, {
        "manifest.json": json_bytes({"format": "jlc-preflight-sample", "version": 1}),
        "project/project.json": json_bytes(case1_stm32_minimal()),
    })
    paths.append(case1_path)

    case2_path = directory / "case2_buck_power.eprj3"
    write_zip(case2_path, {
        "project/project.json": json_bytes(case2_buck_power()),
        "notes/readme.txt": b"Non-JSON archive member; the parser must ignore this file.",
    })
    paths.append(case2_path)

    case3_path = directory / "case3_defective_iot.eprj3"
    case3_path.write_text(
        json.dumps(case3_defective_iot(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n",
    )
    paths.append(case3_path)

    case4_path = directory / "case4_corrupted.eprj3"
    case4_path.write_bytes(b"PK\x03\x04\x00\x00\x00\x00" + b"JLC-PreFlight intentionally corrupted sample")
    paths.append(case4_path)
    return paths


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 JLC-PreFlight 标准样例文件。")
    parser.add_argument("--output-dir", type=Path, default=None, help="输出目录；默认写入 examples/ 当前目录。")
    args = parser.parse_args(argv)
    try:
        paths = generate_samples(args.output_dir)
    except OSError as exc:
        print(f"样例生成失败：{exc}", file=sys.stderr)
        return 1
    for path in paths:
        print(path)
    print(f"已生成 {len(paths)} 个样例文件。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
