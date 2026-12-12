"""Wire format of a raw vibration block, shared by the sensor and the analytics.

One MQTT message carries one block: an 18-byte header followed by the samples
as little-endian 16-bit integers, the way an ADC delivers them.

    header  uint32   block sequence number
            float64  block start time, seconds on the sensor's own clock
            uint16   sample rate, Hz
            float32  scale, m/s^2 per integer step
    samples int16 x n
"""

import struct

import numpy as np

HEADER = struct.Struct("<IdHf")  # little-endian, no padding: 4 + 8 + 2 + 4 = 18 bytes
FULL_SCALE_M_S2 = 50.0  # synthetic accelerometer range, +/-50 m/s^2
SCALE = FULL_SCALE_M_S2 / 32767

TOPIC_ROOT = "edgelab/site1/vib"


def raw_topic(sensor: str) -> str:
    return f"{TOPIC_ROOT}/{sensor}/raw"


def features_topic(sensor: str) -> str:
    return f"{TOPIC_ROOT}/{sensor}/features"


def encode_block(seq: int, t0: float, sample_rate: int, samples: np.ndarray) -> bytes:
    """Quantise to int16 (clipping like an ADC at full scale) and pack header plus samples."""
    counts = np.clip(np.round(samples / SCALE), -32768, 32767).astype("<i2")
    return HEADER.pack(seq, t0, sample_rate, SCALE) + counts.tobytes()


def decode_block(payload: bytes) -> tuple[int, float, int, np.ndarray]:
    """Return (seq, t0, sample_rate, samples in m/s^2)."""
    seq, t0, sample_rate, scale = HEADER.unpack_from(payload)
    counts = np.frombuffer(payload, dtype="<i2", offset=HEADER.size)
    return seq, t0, sample_rate, counts.astype(np.float64) * scale
