#pragma once
#include <stdint.h>
#include <stddef.h>
#include <limits.h>

namespace stimulus {
enum Channel : uint8_t { EEG, ECG, EMG, SPO2, TEMP, CHANNELS };
enum Fault : uint8_t { OK, LATE, CLOCK_REVERSED, TIME_OVERFLOW, BUS_ERROR,
                       SERVICE_OVERRUN, SOURCE_RANGE, SOURCE_CRC, USER_STOP, INIT_ERROR };
constexpr uint32_t RATES[CHANNELS] = {256, 500, 1000, 1, 1};
constexpr uint32_t PHASE_US[CHANNELS] = {0, 125, 500, 1000, 1000};
constexpr size_t SAMPLE_COUNT = 6144;

inline bool spiEncode(Channel ch, int32_t sample, uint8_t out[2]) {
  if ((ch != EEG && ch != ECG) || sample < -2048 || sample > 2047) return false;
  const uint16_t word = uint16_t(sample + 2048) | (ch == ECG ? 0x8000u : 0u);
  out[0] = uint8_t(word >> 8); out[1] = uint8_t(word);
  return true;
}
inline bool uartEncode(int32_t sample, uint8_t out[4]) {
  if (sample < -32768 || sample > 32767) return false;
  const uint16_t word = uint16_t(sample);
  out[0] = 0xAA; out[1] = uint8_t(word >> 8); out[2] = uint8_t(word);
  out[3] = out[1] ^ out[2]; return true;
}
inline bool i2cEncode(unsigned reg, unsigned value, uint8_t out[2]) {
  if (reg > 1 || value > (reg == 0 ? 100u : 255u)) return false;
  out[0] = uint8_t(reg); out[1] = uint8_t(value); return true;
}
inline uint32_t crcByte(uint32_t crc, uint8_t b) {
  crc ^= b;
  for (unsigned i = 0; i < 8; ++i) crc = (crc >> 1) ^ (0xedb88320u & (0u - (crc & 1u)));
  return crc;
}
inline uint32_t sampleCrc(const int16_t *data, size_t length) {
  uint32_t crc = 0xffffffffu;
  for (size_t i = 0; i < length; ++i) {
    const uint16_t n = uint16_t(data[i]);
    crc = crcByte(crc, uint8_t(n)); crc = crcByte(crc, uint8_t(n >> 8));
  }
  return ~crc;
}

struct Lane {
  uint64_t deadline = 0, sent = 0, max_late = 0, max_service = 0;
  uint32_t fraction = 0;
  size_t index() const { return size_t(sent % SAMPLE_COUNT); }
};
// Same code is compiled for host tests and ESP32. No Arduino dependency.
class Schedule {
 public:
  Lane lane[CHANNELS];
  Fault fault = OK;
  int fault_channel = -1;
  uint64_t fault_time = 0;
  uint32_t fast_late, vital_late, vital_gap;
  Schedule(uint32_t fast, uint32_t vital, uint32_t gap)
      : fast_late(fast), vital_late(vital), vital_gap(gap) {}
  void stop(Fault why, int channel, uint64_t now) {
    if (fault == OK) { fault = why; fault_channel = channel; fault_time = now; }
  }
  bool begin(uint64_t epoch) {
    if (fault != OK) return false;  // Reset, not an automatic local retry.
    if (epoch > UINT64_MAX - 1000) { stop(TIME_OVERFLOW, -1, epoch); return false; }
    for (unsigned c = 0; c < CHANNELS; ++c) {
      lane[c] = Lane{}; lane[c].deadline = epoch + PHASE_US[c];
    }
    last_now = 0; return true;
  }
  bool check(uint64_t now) {
    if (fault != OK) return false;
    if (now < last_now) { stop(CLOCK_REVERSED, -1, now); return false; }
    last_now = now;
    for (unsigned c = 0; c < CHANNELS; ++c) {
      const uint64_t d = lane[c].deadline;
      if (now > d && now - d > (c < SPO2 ? fast_late : vital_late)) {
        stop(LATE, int(c), now); return false;
      }
    }
    return true;
  }
  int pick(uint64_t now) {
    if (!check(now)) return -1;
    int selected = -1;
    for (int c = EEG; c <= EMG; ++c)
      if (lane[c].deadline <= now && (selected < 0 || lane[c].deadline < lane[selected].deadline)) selected = c;
    if (selected >= 0) return selected;
    const uint64_t fast = nextFast();
    if (fast - now < vital_gap) return -1;
    for (int c = SPO2; c <= TEMP; ++c)
      if (lane[c].deadline <= now && (selected < 0 || lane[c].deadline < lane[selected].deadline)) selected = c;
    return selected;
  }
  uint64_t nextWake(uint64_t now) const {
    uint64_t next = nextFast();
    for (unsigned c = SPO2; c <= TEMP; ++c) {
      // A due vital is deferred to the next fast service when no safe gap exists.
      if (lane[c].deadline > now && lane[c].deadline < next) next = lane[c].deadline;
    }
    return next;
  }
  bool complete(unsigned c, uint64_t started, uint64_t finished, uint32_t budget) {
    if (fault != OK) return false;
    if (c >= CHANNELS || finished < started || started < lane[c].deadline) {
      stop(CLOCK_REVERSED, int(c), finished); return false;
    }
    Lane &l = lane[c];
    const uint64_t late = started - l.deadline, service = finished - started;
    if (late > l.max_late) l.max_late = late;
    if (service > l.max_service) l.max_service = service;
    // Count a transfer that physically completed even when its service overran.
    if (l.sent == UINT64_MAX) { stop(TIME_OVERFLOW, int(c), finished); return false; }
    ++l.sent;
    const uint32_t rate = RATES[c];
    uint32_t step = 1000000u / rate;
    l.fraction += 1000000u % rate;
    if (l.fraction >= rate) { ++step; l.fraction -= rate; }
    if (l.deadline > UINT64_MAX - step) { stop(TIME_OVERFLOW, int(c), finished); return false; }
    l.deadline += step;  // Absolute rational schedule, never finished+period.
    if (service > budget) { stop(SERVICE_OVERRUN, int(c), finished); return false; }
    // Never emit a second copy to catch up. Any missed guard ends this run.
    return check(finished);
  }
 private:
  uint64_t last_now = 0;
  uint64_t nextFast() const {
    uint64_t d = lane[EEG].deadline;
    for (unsigned c = ECG; c <= EMG; ++c) if (lane[c].deadline < d) d = lane[c].deadline;
    return d;
  }
};
}  // namespace stimulus
