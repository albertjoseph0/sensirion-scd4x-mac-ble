# macOS Sensirion SCD4x BLE Receiver

A lightweight, wire-free Python receiver that listens to Bluetooth Low Energy (BLE) advertisements from a **Sensirion SCD4x CO₂ Gadget** on macOS. 

This script works from first principles by parsing the raw manufacturer-specific advertisement data broadcasted by the gadget. It prints real-time $CO_2$, Temperature, and Relative Humidity measurements **without establishing a Bluetooth connection**.

## How It Works Under the Hood

The SCD4x Gadget constantly broadcasts BLE advertising packets containing a Manufacturer Specific Data field (AD Type `0xFF`) starting with Sensirion's registered Company ID `0x06D5` (1749). 

The remaining bytes of the manufacturer payload are decoded as follows:
- **Byte 0**: Advertisement type (`0x00`)
- **Byte 1**: Sample type (`10` / `0x0A` or `8` / `0x08`)
- **Bytes 2-3**: Unique Device ID
- **Bytes 4-5**: Temperature (16-bit unsigned, Little-Endian). Decoded using the Sensirion formula: $T = -45.0 + 175.0 \times (raw / 65535)$ and converted to Fahrenheit.
- **Bytes 6-7**: Relative Humidity (16-bit unsigned, Little-Endian). Decoded using the Sensirion formula: $RH = 100.0 \times (raw / 65535)$
- **Bytes 8-9**: $CO_2$ Concentration (16-bit unsigned, Little-Endian). Represents direct PPM value.

## Prerequisites

- **macOS** with Bluetooth enabled.
- **Python 3.7+**
- **Terminal Permissions**: Your terminal emulator (e.g. Terminal, iTerm2, VS Code) must have Bluetooth permission granted under macOS **System Settings > Privacy & Security > Bluetooth**.

## Installation

1. Clone this repository:
   ```bash
   git clone https://github.com/albertjoseph0/sensirion-scd4x-mac-ble.git
   cd sensirion-scd4x-mac-ble
   ```

2. (Optional but recommended) Create and activate a Python virtual environment:
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   ```

3. Install dependencies:
   ```bash
   pip install bleak
   ```

## Usage

Run the receiver script:
```bash
python scd4x_receiver.py
```

It will scan continuously in the background and output the readings in real-time as they are broadcasted (approximately every 5 seconds):

```text
Scanning for Sensirion CO2 Gadget advertisements... (Ctrl+C to stop)
Gadget ID: 8D6D (MyCO2)
  CO2:         726 ppm
  Temperature: 80.62 °F
  Humidity:    47.59 %
----------------------------------------
```

Press `Ctrl+C` at any time to stop scanning.

## Credits & References

This implementation was reverse-engineered and built based on the official Sensirion libraries:
- [Sensirion / arduino-ble-gadget](https://github.com/Sensirion/arduino-ble-gadget) – The firmware codebase running on the ESP32 that broadcasts the sensor data.
- [Sensirion / arduino-upt-core](https://github.com/Sensirion/arduino-upt-core) – The core library containing the shared layouts and decoding formulas for the Sensirion UPT ecosystem.

## License

This project is licensed under the MIT License.
