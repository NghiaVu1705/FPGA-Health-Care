"""Encode Spec v2 serial stimulus using only the Python standard library."""
import argparse
import csv
import hashlib
import json
from pathlib import Path

CHANNELS = ("EEG", "ECG", "EMG")
RATES = {"EEG": 256, "ECG": 500, "EMG": 1000}


def integer(value, lo, hi, name):
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError("{} must be an integer in [{}, {}]".format(name, lo, hi))
    return value


def encode_sample(modality, sample):
    """SPI bytes are MSB first, one CS transaction per word; UART is 8N1."""
    if modality in ("EEG", "ECG"):
        integer(sample, -2048, 2047, "SPI sample (no implicit clipping)")
        word = (sample + 2048) | (0x8000 if modality == "ECG" else 0)
        return word.to_bytes(2, "big")
    if modality == "EMG":
        integer(sample, -32768, 32767, "EMG sample")
        hi, lo = (sample & 0xffff).to_bytes(2, "big")
        return bytes((0xaa, hi, lo, hi ^ lo))
    raise ValueError("unknown modality: {}".format(modality))


def decode_sample(modality, data):
    if modality in ("EEG", "ECG"):
        if len(data) != 2 or data[0] >> 4 != (8 if modality == "ECG" else 0):
            raise ValueError("invalid SPI length/type")
        return (int.from_bytes(data, "big") & 0xfff) - 2048
    if modality == "EMG":
        if len(data) != 4 or data[0] != 0xaa or data[3] != data[1] ^ data[2]:
            raise ValueError("invalid UART frame/checksum")
        n = int.from_bytes(data[1:3], "big")
        return n - 65536 if n & 32768 else n
    raise ValueError("unknown modality")


def i2c_write(register, value):
    """Return address+W, register, value; START/ACK/STOP are bus operations."""
    integer(register, 0, 1, "register")
    integer(value, 0, 100 if register == 0 else 255, "value")
    return bytes((0x90, register, value))


def encode_csv(path):
    frames, by_key = [], {}
    with Path(path).open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != ["modality", "epoch", "frame_id", "index", "sample"]:
            raise ValueError("invalid stimulus CSV header")
        for row in reader:
            modality = row["modality"]
            epoch = integer(int(row["epoch"]), 0, 2**32-1, "epoch")
            fid = integer(int(row["frame_id"]), 0, 2**32-1, "frame_id")
            key = (modality, epoch, fid)
            if key not in by_key:
                by_key[key] = {"modality": modality, "epoch": epoch, "frame_id": fid,
                               "samples": [], "wire_hex": []}
                frames.append(by_key[key])
            frame = by_key[key]
            if int(row["index"]) != len(frame["samples"]):
                raise ValueError("duplicate, missing or reordered sample index")
            packet = encode_sample(modality, int(row["sample"]))
            frame["wire_hex"].append(packet.hex())
            frame["samples"].append(decode_sample(modality, packet))
    if not frames or any(len(f["samples"]) != 2048 for f in frames):
        raise ValueError("each stimulus frame must contain exactly 2048 samples")
    for modality in CHANNELS:
        keys = [(f["epoch"], f["frame_id"]) for f in frames if f["modality"] == modality]
        if keys != sorted(set(keys)):
            raise ValueError("frame order must increase within each modality")
    return {"schema": "healthcare.stimulus.v1", "evidence_kind": "PREPARED_STIMULUS",
            "source_csv_sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest(),
            "rates_hz": RATES, "spi_mode": 0, "spi_max_hz": 1000000,
            "uart_baud": 115200, "uart_format": "8N1", "frames": frames}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("samples_csv", type=Path)
    p.add_argument("out_json", type=Path)
    args = p.parse_args()
    try:
        result = encode_csv(args.samples_csv)
        with args.out_json.open("x", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
            f.write("\n")
    except (ValueError, OSError, KeyError, TypeError) as e:
        p.exit(2, "stimulus error: {}\n".format(e))


if __name__ == "__main__":
    main()
