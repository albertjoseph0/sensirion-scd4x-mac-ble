import asyncio
from datetime import datetime
from bleak import BleakScanner

SENSIRION_COMPANY_ID = 1749  # 0x06D5

def decode_temperature(raw):
    celsius = -45.0 + (175.0 * raw / 65535.0)
    return (celsius * 1.8) + 32.0

def decode_humidity(raw):
    return 100.0 * raw / 65535.0

def detection_callback(device, advertisement_data):
    if SENSIRION_COMPANY_ID in advertisement_data.manufacturer_data:
        data = advertisement_data.manufacturer_data[SENSIRION_COMPANY_ID]
        
        if len(data) >= 10:
            sample_type = data[1]
            device_id = data[2:4].hex().upper()
            
            # Check if this is a CO2 Gadget sample type (10 = T_RH_CO2, 8 = T_RH_CO2_ALT)
            if sample_type in (8, 10):
                raw_temp = int.from_bytes(data[4:6], byteorder='little')
                raw_humidity = int.from_bytes(data[6:8], byteorder='little')
                raw_co2 = int.from_bytes(data[8:10], byteorder='little')
                
                temp = decode_temperature(raw_temp)
                humidity = decode_humidity(raw_humidity)
                co2 = raw_co2
                
                timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                print(f"[{timestamp}] Gadget ID: {device_id} ({device.name or 'SCD4x'})")
                print(f"  CO2:         {co2} ppm")
                print(f"  Temperature: {temp:.2f} °F")
                print(f"  Humidity:    {humidity:.2f} %")
                print("-" * 40, flush=True)

async def main():
    print("Scanning for Sensirion CO2 Gadget advertisements... (Ctrl+C to stop)", flush=True)
    scanner = BleakScanner(detection_callback)
    await scanner.start()
    while True:
        await asyncio.sleep(1)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nScanning stopped.", flush=True)
