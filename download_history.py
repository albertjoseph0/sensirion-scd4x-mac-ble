import argparse
import asyncio
import csv
import math
import struct
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from bleak import BleakClient, BleakScanner
from bleak.backends.device import BLEDevice

SENSIRION_COMPANY_ID = 0x06D5  # 1749

# Sensirion BLE Data Logger GATT characteristics
UUID_LOGGING_INTERVAL = "00008001-b38d-4985-720e-0f993a68ee41"  # uint32 LE [ms]
UUID_AVAILABLE_SAMPLES = "00008002-b38d-4985-720e-0f993a68ee41"  # uint16 LE
UUID_REQUESTED_SAMPLES = "00008003-b38d-4985-720e-0f993a68ee41"  # uint16 LE
UUID_DATA_TRANSFER = "00008004-b38d-4985-720e-0f993a68ee41"  # notify (20-byte packets)

# Live sensor characteristics (for --info)
UUID_LIVE_CO2 = "00007001-b38d-4985-720e-0f993a68ee41"  # uint16 LE [ppm]
UUID_LIVE_HUMIDITY = "00001235-b38d-4985-720e-0f993a68ee41"  # float32 LE [%RH]
UUID_LIVE_TEMP_C = "00002235-b38d-4985-720e-0f993a68ee41"  # float32 LE [°C]

# Supported Sensirion UPT download types: download_type -> (name, sample_size_bytes, samples_per_packet)
DOWNLOAD_TYPES = {
    7: ("T_RH_CO2_ALT", 8, 2),
    9: ("T_RH_CO2", 6, 3),
}

# Approximate onboard ring-buffer capacity on MyCO2 / SCD4x Gadget
ESTIMATED_BUFFER_CAPACITY = 8192


@dataclass
class Sample:
    timestamp: datetime
    temp_c: float
    temp_f: float
    humidity_pct: float
    co2_ppm: int


def decode_temp_c(raw: int) -> float:
    return -45.0 + (175.0 * raw / 65535.0)


def c_to_f(celsius: float) -> float:
    return (celsius * 1.8) + 32.0


def decode_humidity(raw: int) -> float:
    return 100.0 * raw / 65535.0


def format_duration(seconds: float) -> str:
    total = int(round(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if mins:
        parts.append(f"{mins}m")
    if secs or not parts:
        parts.append(f"{secs}s")
    return " ".join(parts)


async def find_gadget(
    device_id_filter: Optional[str] = None,
    timeout: float = 15.0,
) -> Tuple[BLEDevice, str, str]:
    """Scan for a Sensirion BLE gadget and return (BLEDevice, name, device_id)."""
    found_info: Dict[str, str] = {}
    want_id = device_id_filter.upper().replace(":", "") if device_id_filter else None

    def match_sensirion(device, adv_data) -> bool:
        mfg = adv_data.manufacturer_data.get(SENSIRION_COMPANY_ID)
        if not mfg or len(mfg) < 4:
            return False
        dev_id = mfg[2:4].hex().upper()
        if want_id and dev_id != want_id:
            return False
        found_info["name"] = device.name or "SCD4x"
        found_info["device_id"] = dev_id
        return True

    print("Scanning for Sensirion MyCO2 / SCD4x gadget...", flush=True)
    device = await BleakScanner.find_device_by_filter(match_sensirion, timeout=timeout)
    if device is None:
        raise RuntimeError(
            f"No Sensirion gadget found within {timeout:.0f}s. "
            "Make sure the sensor is powered on, nearby, not actively connected to MyAmbience on your phone, "
            "and that your terminal has Bluetooth permission."
        )

    return device, found_info["name"], found_info["device_id"]


async def read_info(client: BleakClient, name: str, device_id: str) -> None:
    interval_ms = struct.unpack("<I", await client.read_gatt_char(UUID_LOGGING_INTERVAL))[0]
    available = struct.unpack("<H", await client.read_gatt_char(UUID_AVAILABLE_SAMPLES))[0]

    print(f"\nDevice:           {name} (ID: {device_id})")
    print(f"Logging interval: {interval_ms / 1000:.1f} s ({interval_ms} ms)")
    print(f"Buffered samples: {available} (~{format_duration(available * interval_ms / 1000)} recorded)")
    print(
        f"Max retention:    ~{format_duration(ESTIMATED_BUFFER_CAPACITY * interval_ms / 1000)} "
        f"(at ~{ESTIMATED_BUFFER_CAPACITY} sample capacity)"
    )

    try:
        co2 = struct.unpack("<H", await client.read_gatt_char(UUID_LIVE_CO2))[0]
        rh = struct.unpack("<f", await client.read_gatt_char(UUID_LIVE_HUMIDITY))[0]
        temp_c = struct.unpack("<f", await client.read_gatt_char(UUID_LIVE_TEMP_C))[0]
        print(
            f"Live reading:     {rh:.2f} % RH | {c_to_f(temp_c):.2f} °F ({temp_c:.2f} °C) | {co2} ppm CO2"
        )
    except Exception:
        pass


async def set_logging_interval(client: BleakClient, interval_seconds: int) -> None:
    if interval_seconds < 5 or interval_seconds > 3600:
        raise ValueError("Interval must be between 5 and 3600 seconds.")
    interval_ms = interval_seconds * 1000
    old_ms = struct.unpack("<I", await client.read_gatt_char(UUID_LOGGING_INTERVAL))[0]
    old_avail = struct.unpack("<H", await client.read_gatt_char(UUID_AVAILABLE_SAMPLES))[0]

    print(f"Current interval: {old_ms / 1000:.1f} s ({old_avail} buffered samples)")
    print(f"Setting logging interval to {interval_seconds} s ({interval_ms} ms)...")
    await client.write_gatt_char(UUID_LOGGING_INTERVAL, struct.pack("<I", interval_ms), response=True)

    new_ms = struct.unpack("<I", await client.read_gatt_char(UUID_LOGGING_INTERVAL))[0]
    new_avail = struct.unpack("<H", await client.read_gatt_char(UUID_AVAILABLE_SAMPLES))[0]
    print(f"Updated interval: {new_ms / 1000:.1f} s (buffered samples now: {new_avail})")
    print(
        f"Estimated retention at {new_ms / 1000:.0f}s interval: "
        f"~{format_duration(ESTIMATED_BUFFER_CAPACITY * new_ms / 1000)}"
    )


async def download_samples(
    client: BleakClient,
    last_n: Optional[int] = None,
    last_hours: Optional[float] = None,
    idle_timeout: float = 5.0,
) -> Tuple[List[Sample], dict]:
    interval_ms_char = struct.unpack("<I", await client.read_gatt_char(UUID_LOGGING_INTERVAL))[0]
    available = struct.unpack("<H", await client.read_gatt_char(UUID_AVAILABLE_SAMPLES))[0]

    print(
        f"Onboard buffer: {available} samples "
        f"(interval: {interval_ms_char / 1000:.1f}s, ~{format_duration(available * interval_ms_char / 1000)})"
    )
    if available == 0:
        return [], {"interval_ms": interval_ms_char, "expected_samples": 0, "missing_packets": 0}

    # Determine how many samples to request
    requested = 0xFFFF  # 65535 = all available samples
    if last_hours is not None:
        needed = math.ceil((last_hours * 3600.0 * 1000.0) / max(interval_ms_char, 1))
        requested = max(1, min(needed, available, 0xFFFE))
    if last_n is not None:
        n_clamped = max(1, min(last_n, available, 0xFFFE))
        requested = n_clamped if requested == 0xFFFF else min(requested, n_clamped)

    await client.write_gatt_char(UUID_REQUESTED_SAMPLES, struct.pack("<H", requested), response=True)

    loop = asyncio.get_running_loop()
    done_event = asyncio.Event()
    last_pkt_time = loop.time()

    header_info: Dict[str, object] = {}
    data_packets: Dict[int, bytes] = {}
    expected_packets: Optional[int] = None
    last_progress_print = 0.0

    def on_notify(_sender, raw_data: bytearray):
        nonlocal last_pkt_time, expected_packets, last_progress_print
        data = bytes(raw_data)
        last_pkt_time = loop.time()
        if len(data) < 2:
            return

        seq = struct.unpack_from("<H", data, 0)[0]
        if seq == 0:
            if len(data) < 16:
                return
            download_type = struct.unpack_from("<H", data, 4)[0]
            interval_ms = struct.unpack_from("<I", data, 6)[0]
            age_ms = struct.unpack_from("<I", data, 10)[0]
            sample_count = struct.unpack_from("<H", data, 14)[0]
            header_info.update(
                {
                    "download_time": datetime.now(),
                    "download_type": download_type,
                    "interval_ms": interval_ms,
                    "age_ms": age_ms,
                    "sample_count": sample_count,
                    "raw_header": data.hex(),
                }
            )
            if download_type in DOWNLOAD_TYPES:
                _, _, spp = DOWNLOAD_TYPES[download_type]
                expected_packets = math.ceil(sample_count / spp) if sample_count > 0 else 0
                if expected_packets == 0:
                    done_event.set()
            else:
                done_event.set()
            return

        data_packets[seq] = data
        if expected_packets:
            now = loop.time()
            if len(data_packets) >= expected_packets or (now - last_progress_print) >= 0.25:
                pct = min(100.0, 100.0 * len(data_packets) / expected_packets)
                sys.stdout.write(
                    f"\rDownloading packets: {len(data_packets)}/{expected_packets} ({pct:5.1f}%)"
                )
                sys.stdout.flush()
                last_progress_print = now
            if len(data_packets) >= expected_packets:
                done_event.set()

    await client.start_notify(UUID_DATA_TRANSFER, on_notify)
    try:
        while not done_event.is_set():
            try:
                await asyncio.wait_for(done_event.wait(), timeout=0.5)
            except asyncio.TimeoutError:
                if (loop.time() - last_pkt_time) >= idle_timeout:
                    break
    finally:
        await client.stop_notify(UUID_DATA_TRANSFER)
        if expected_packets:
            print()

    if not header_info:
        raise RuntimeError("Did not receive download header packet from sensor.")

    download_type = int(header_info["download_type"])
    if download_type not in DOWNLOAD_TYPES:
        raise RuntimeError(
            f"Unsupported Sensirion download_type={download_type} (header={header_info['raw_header']})."
        )

    type_name, sample_size, samples_per_packet = DOWNLOAD_TYPES[download_type]
    interval_ms = int(header_info["interval_ms"])
    age_ms = int(header_info["age_ms"])
    sample_count = int(header_info["sample_count"])
    download_time: datetime = header_info["download_time"]  # type: ignore[assignment]
    latest_sample_time = download_time - timedelta(milliseconds=age_ms)

    expected_pkts = math.ceil(sample_count / samples_per_packet) if sample_count > 0 else 0
    missing_packets = [seq for seq in range(1, expected_pkts + 1) if seq not in data_packets]

    samples: List[Sample] = []
    for seq in range(1, expected_pkts + 1):
        pkt = data_packets.get(seq)
        if pkt is None:
            continue
        payload = pkt[2:]
        for slot in range(samples_per_packet):
            idx = (seq - 1) * samples_per_packet + slot
            if idx >= sample_count:
                break
            offset = slot * sample_size
            if offset + 6 > len(payload):
                break
            raw_temp, raw_rh, raw_co2 = struct.unpack_from("<HHH", payload, offset)
            temp_c = decode_temp_c(raw_temp)
            temp_f = c_to_f(temp_c)
            rh = decode_humidity(raw_rh)
            ts = latest_sample_time - timedelta(milliseconds=(sample_count - 1 - idx) * interval_ms)
            samples.append(
                Sample(
                    timestamp=ts,
                    temp_c=temp_c,
                    temp_f=temp_f,
                    humidity_pct=rh,
                    co2_ppm=raw_co2,
                )
            )

    meta = {
        "type_name": type_name,
        "download_type": download_type,
        "interval_ms": interval_ms,
        "age_ms": age_ms,
        "expected_samples": sample_count,
        "received_samples": len(samples),
        "expected_packets": expected_pkts,
        "missing_packets": len(missing_packets),
    }
    return samples, meta


def save_csv(samples: List[Sample], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["timestamp", "humidity_pct", "temp_f", "temp_c", "co2_ppm"])
        for s in samples:
            writer.writerow(
                [
                    s.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
                    f"{s.humidity_pct:.2f}",
                    f"{s.temp_f:.2f}",
                    f"{s.temp_c:.2f}",
                    s.co2_ppm,
                ]
            )


def print_summary(samples: List[Sample], meta: dict, out_path: Path) -> None:
    if not samples:
        print("No samples downloaded.")
        return

    first_ts = samples[0].timestamp
    last_ts = samples[-1].timestamp
    span_s = (last_ts - first_ts).total_seconds()

    min_rh = min(samples, key=lambda s: s.humidity_pct)
    max_rh = max(samples, key=lambda s: s.humidity_pct)
    avg_rh = sum(s.humidity_pct for s in samples) / len(samples)

    min_tf = min(samples, key=lambda s: s.temp_f)
    max_tf = max(samples, key=lambda s: s.temp_f)
    avg_tf = sum(s.temp_f for s in samples) / len(samples)

    min_co2 = min(samples, key=lambda s: s.co2_ppm)
    max_co2 = max(samples, key=lambda s: s.co2_ppm)
    avg_co2 = sum(s.co2_ppm for s in samples) / len(samples)

    print("\n================ Download Summary ================")
    print(f"Saved CSV:   {out_path}")
    print(
        f"Samples:     {meta['received_samples']}/{meta['expected_samples']} "
        f"(interval: {meta['interval_ms'] / 1000:.1f}s, format: {meta['type_name']})"
    )
    if meta["missing_packets"]:
        print(f"WARNING:     {meta['missing_packets']} BLE packet(s) dropped during transfer.")
    print(
        f"Time range:  {first_ts:%Y-%m-%d %H:%M:%S} -> {last_ts:%Y-%m-%d %H:%M:%S} "
        f"({format_duration(span_s)})"
    )
    print(
        f"Humidity:    avg {avg_rh:5.2f} % | "
        f"min {min_rh.humidity_pct:5.2f} % ({min_rh.timestamp:%H:%M}) | "
        f"max {max_rh.humidity_pct:5.2f} % ({max_rh.timestamp:%H:%M})"
    )
    print(
        f"Temperature: avg {avg_tf:5.2f} °F | "
        f"min {min_tf.temp_f:5.2f} °F ({min_tf.timestamp:%H:%M}) | "
        f"max {max_tf.temp_f:5.2f} °F ({max_tf.timestamp:%H:%M})"
    )
    print(
        f"CO2:         avg {avg_co2:6.0f} ppm | "
        f"min {min_co2.co2_ppm:4d} ppm ({min_co2.timestamp:%H:%M}) | "
        f"max {max_co2.co2_ppm:4d} ppm ({max_co2.timestamp:%H:%M})"
    )

    # Hourly breakdown
    buckets: Dict[str, List[Sample]] = defaultdict(list)
    for s in samples:
        buckets[s.timestamp.strftime("%Y-%m-%d %H:00")].append(s)

    print("\n---------------- Hourly Breakdown ----------------")
    print(f"{'Hour':<17} {'N':>4}  {'Humidity avg (min-max)':<24} {'Temp °F':>8}  {'CO2 ppm':>8}")
    for hour in sorted(buckets.keys()):
        b = buckets[hour]
        h_avg = sum(x.humidity_pct for x in b) / len(b)
        h_min = min(x.humidity_pct for x in b)
        h_max = max(x.humidity_pct for x in b)
        t_avg = sum(x.temp_f for x in b) / len(b)
        c_avg = sum(x.co2_ppm for x in b) / len(b)
        rh_str = f"{h_avg:5.1f}% ({h_min:4.1f}-{h_max:4.1f}%)"
        print(f"{hour:<17} {len(b):>4}  {rh_str:<24} {t_avg:8.1f}  {c_avg:8.0f}")
    print("==================================================")


async def run(args: argparse.Namespace) -> None:
    if args.address:
        target: object = args.address
        addr_label = args.address
        name = "SCD4x"
        device_id = args.device_id or "UNKNOWN"
    else:
        device, name, device_id = await find_gadget(
            device_id_filter=args.device_id,
            timeout=args.scan_timeout,
        )
        target = device
        addr_label = device.address

    print(f"Connecting to {name} (ID: {device_id}) [{addr_label}]...", flush=True)
    async with BleakClient(target, timeout=15.0) as client:
        if args.info:
            await read_info(client, name, device_id)
            return

        if args.set_interval is not None:
            await set_logging_interval(client, args.set_interval)
            return

        samples, meta = await download_samples(
            client,
            last_n=args.last,
            last_hours=args.hours,
        )

    if not samples:
        print("No samples in onboard buffer.")
        return

    if args.output:
        out_path = Path(args.output)
    else:
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        out_path = Path("logs") / f"scd4x_{device_id}_{stamp}.csv"

    save_csv(samples, out_path)
    print_summary(samples, meta, out_path)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Download onboard logged history (Humidity, Temperature, CO2) "
            "from a Sensirion MyCO2 / SCD4x BLE Gadget."
        )
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Output CSV path (default: logs/scd4x_<ID>_<timestamp>.csv)",
    )
    parser.add_argument(
        "--last",
        type=int,
        help="Download only the most recent N samples",
    )
    parser.add_argument(
        "--hours",
        type=float,
        help="Download approximately the last H hours of samples",
    )
    parser.add_argument(
        "--info",
        action="store_true",
        help="Show gadget status, logging interval, buffer count, and live reading without downloading",
    )
    parser.add_argument(
        "--set-interval",
        type=int,
        metavar="SECONDS",
        help=(
            "Set onboard logging interval in seconds (5-3600). "
            "NOTE: Changing the interval clears the sensor's existing onboard buffer."
        ),
    )
    parser.add_argument(
        "--device-id",
        help="Optional 4-hex-char Gadget ID filter (e.g. 8D6D)",
    )
    parser.add_argument(
        "--address",
        help="Optional BLE address/UUID to connect directly without scanning",
    )
    parser.add_argument(
        "--scan-timeout",
        type=float,
        default=15.0,
        help="BLE scan timeout in seconds (default: 15)",
    )
    return parser.parse_args()


if __name__ == "__main__":
    try:
        asyncio.run(run(parse_args()))
    except KeyboardInterrupt:
        print("\nCancelled.", flush=True)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
