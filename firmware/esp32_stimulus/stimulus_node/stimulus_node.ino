#include <Arduino.h>
#include <atomic>
#include <SPI.h>
#include <Wire.h>
#include <esp_timer.h>
#include <driver/uart.h>
#include "config.h"
#include "stimulus.h"
#include "samples.h"

#if !CONFIG_IDF_TARGET_ESP32S3
#error This sketch is compiled and configured for ESP32-S3 only.
#endif
#if !ARDUINO_USB_CDC_ON_BOOT || ARDUINO_USB_MODE != 1
#error Select Hardware CDC and JTAG with USB CDC On Boot enabled for independent USB logging.
#endif

using namespace stimulus;
HardwareSerial Emg(1);  // Full duplex: TX stimulus, RX optional FPGA telemetry.
SPIClass SampleSpi(FSPI);
Schedule schedule(config::FAST_LATE_US, config::VITAL_LATE_US, config::I2C_GAP_US);
TaskHandle_t producer = nullptr;
esp_timer_handle_t wakeTimer = nullptr;
portMUX_TYPE statusLock = portMUX_INITIALIZER_UNLOCKED;
struct Status {
  Lane lane[CHANNELS];
  Fault fault = stimulus::OK;
  int channel = -1;
  uint64_t at = 0, clips[2] = {0, 0};
  bool running = false;
} published;
uint64_t clips[2] = {0, 0};
std::atomic<bool> stopRequested{false};
std::atomic<uint32_t> telemetryErrors{0};
bool serialReady = false;

static uint64_t nowUs() { return uint64_t(esp_timer_get_time()); }
static void publish(bool running) {
  portENTER_CRITICAL(&statusLock);
  for (unsigned c = 0; c < CHANNELS; ++c) published.lane[c] = schedule.lane[c];
  published.fault = schedule.fault; published.channel = schedule.fault_channel;
  published.at = schedule.fault_time; published.running = running;
  published.clips[0] = clips[0]; published.clips[1] = clips[1];
  portEXIT_CRITICAL(&statusLock);
}
static void wakeProducer(void *) { xTaskNotifyGive(producer); }
static bool waitUntil(uint64_t deadline) {
  const uint64_t now = nowUs();
  if (deadline <= now) return true;
  if (deadline - now <= 30) { delayMicroseconds(uint32_t(deadline - now)); return true; }
  if (esp_timer_start_once(wakeTimer, deadline - now) != ESP_OK) {
    schedule.stop(INIT_ERROR, -1, now); return false;
  }
  ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
  return true;
}
static bool preflightSamples() {
  const int16_t *data[3] = {samples::eeg, samples::ecg, samples::emg};
  const uint32_t crc[3] = {samples::eeg_crc, samples::ecg_crc, samples::emg_crc};
  for (unsigned c = 0; c < 3; ++c) {
    if (sampleCrc(data[c], samples::COUNT) != crc[c]) {
      schedule.stop(SOURCE_CRC, int(c), nowUs()); return false;
    }
  }
  for (unsigned c = 0; c < 2; ++c)
    for (unsigned i = 0; i < samples::COUNT; ++i)
      if (data[c][i] < -2048 || data[c][i] > 2047) ++clips[c];
  if (clips[0] || clips[1]) { schedule.stop(SOURCE_RANGE, clips[0] ? 0 : 1, nowUs()); return false; }
  return true;
}
static bool transmit(unsigned channel) {
  const size_t index = schedule.lane[channel].index();
  uint8_t bytes[4];
  if (channel == EEG || channel == ECG) {
    const int16_t value = channel == EEG ? samples::eeg[index] : samples::ecg[index];
    if (!spiEncode(Channel(channel), value, bytes)) {
      ++clips[channel]; schedule.stop(SOURCE_RANGE, int(channel), nowUs()); return false;
    }
    SampleSpi.beginTransaction(SPISettings(config::SPI_HZ, MSBFIRST, SPI_MODE0));
    digitalWrite(config::CS, LOW); delayMicroseconds(2);
    SampleSpi.transferBytes(bytes, nullptr, 2);  // Explicit high byte, low byte; 16 clocks under one CS.
    delayMicroseconds(2); digitalWrite(config::CS, HIGH);
    SampleSpi.endTransaction(); return true;
  }
  if (channel == EMG) {
    if (!uartEncode(samples::emg[index], bytes)) {
      schedule.stop(SOURCE_RANGE, EMG, nowUs()); return false;
    }
    // No queued frames/backlog: a new frame requires the previous UART TX idle.
    if (uart_wait_tx_done(UART_NUM_1, 0) != ESP_OK || Emg.availableForWrite() < 4) return false;
    return Emg.write(bytes, 4) == 4;
  }
  const unsigned reg = channel == SPO2 ? 0 : 1;
  const unsigned value = channel == SPO2 ? config::SPO2 : config::TEMP_HALF_C;
  if (!i2cEncode(reg, value, bytes)) return false;
  Wire.beginTransmission(0x48);
  if (Wire.write(bytes, 2) != 2) return false;
  return Wire.endTransmission(true) == 0;  // Separate START/address/reg/data/STOP per vital.
}
static void runProducer(void *) {
  const uint64_t epoch = nowUs() + uint64_t(config::START_DELAY_MS) * 1000u;
  if (!schedule.begin(epoch) || !waitUntil(epoch)) { publish(false); vTaskDelete(nullptr); return; }
  publish(true);
  while (schedule.fault == stimulus::OK) {
    if (stopRequested) { schedule.stop(USER_STOP, -1, nowUs()); break; }
    const uint64_t observed = nowUs();
    const int channel = schedule.pick(observed);
    if (schedule.fault != stimulus::OK) break;
    if (channel < 0) {
      if (!waitUntil(schedule.nextWake(observed))) break;
      continue;
    }
    // Recheck actual start time after task wake/selection before touching a bus.
    const uint64_t start = nowUs();
    if (!schedule.check(start)) break;
    if (!transmit(unsigned(channel))) {
      schedule.stop(BUS_ERROR, channel, nowUs()); break;
    }
    const uint64_t finish = nowUs();
    const uint32_t budget = channel < EMG ? config::SPI_BUDGET_US :
                            channel == EMG ? config::UART_BUDGET_US : config::I2C_BUDGET_US;
    schedule.complete(unsigned(channel), start, finish, budget);
    publish(schedule.fault == stimulus::OK);
  }
  digitalWrite(config::CS, HIGH);
  publish(false);  // Sticky until MCU reset; no catch-up, skipped samples, or auto-retry.
  vTaskDelete(nullptr);
}

// USB is deliberately outside the timing task. Partial writes are retained;
// full log-ring rejection is counted. It never blocks the producer on USB/host.
char usbRing[4096];
size_t usbHead = 0, usbTail = 0;
uint64_t logDrops = 0, telemetryBytes = 0;
static void queueLine(const char *line) {
  const size_t n = strlen(line), used = (usbHead + sizeof(usbRing) - usbTail) % sizeof(usbRing);
  if (n >= sizeof(usbRing) - used) { ++logDrops; return; }
  for (size_t i = 0; i < n; ++i) { usbRing[usbHead] = line[i]; usbHead = (usbHead + 1) % sizeof(usbRing); }
}
static void drainUsb() {
  if (!Serial || usbHead == usbTail) return;
  const int capacity = Serial.availableForWrite();
  if (capacity <= 0) return;
  size_t n = usbHead > usbTail ? usbHead - usbTail : sizeof(usbRing) - usbTail;
  if (n > 64) n = 64;
  if (n > size_t(capacity)) n = size_t(capacity);
  usbTail = (usbTail + Serial.write(reinterpret_cast<uint8_t *>(usbRing + usbTail), n)) % sizeof(usbRing);
}
static void statusLines() {
  Status s;
  portENTER_CRITICAL(&statusLock); s = published; portEXIT_CRITICAL(&statusLock);
  char line[320];
  snprintf(line, sizeof(line), "{\"type\":\"status\",\"t_us\":%llu,\"running\":%s,\"fault\":%u,\"fault_channel\":%d,\"fault_us\":%llu,\"spi_clip_candidates\":[%llu,%llu],\"log_drops\":%llu,\"telemetry_bytes\":%llu,\"telemetry_rx_errors\":%u}\n",
           (unsigned long long)nowUs(), s.running ? "true" : "false", unsigned(s.fault), s.channel,
           (unsigned long long)s.at, (unsigned long long)s.clips[0], (unsigned long long)s.clips[1],
           (unsigned long long)logDrops, (unsigned long long)telemetryBytes, unsigned(telemetryErrors.load()));
  queueLine(line);
  for (unsigned c = 0; c < CHANNELS; ++c) {
    snprintf(line, sizeof(line), "{\"type\":\"lane\",\"channel\":%u,\"sent\":%llu,\"next_index\":%u,\"next_deadline_us\":%llu,\"max_late_us\":%llu,\"max_service_us\":%llu}\n",
             c, (unsigned long long)s.lane[c].sent, unsigned(s.lane[c].index()),
             (unsigned long long)s.lane[c].deadline, (unsigned long long)s.lane[c].max_late,
             (unsigned long long)s.lane[c].max_service);
    queueLine(line);
  }
}

void setup() {
  Serial.begin(115200); Serial.setTxTimeoutMs(0);
  pinMode(config::CS, OUTPUT); digitalWrite(config::CS, HIGH);
  if (!preflightSamples()) { publish(false); return; }
  if (!SampleSpi.begin(config::SCK, -1, config::MOSI, config::CS)) {
    schedule.stop(INIT_ERROR, -1, nowUs()); publish(false); return;
  }
  Emg.setRxBufferSize(4096); Emg.setTxBufferSize(256);
  Emg.onReceiveError([](hardwareSerial_error_t) { ++telemetryErrors; });
  Emg.begin(config::UART_BAUD, SERIAL_8N1, config::RX_TELEMETRY, config::TX_EMG);
  serialReady = bool(Emg);
  if (!serialReady || !Wire.begin(config::SDA, config::SCL, config::I2C_HZ)) {
    schedule.stop(INIT_ERROR, -1, nowUs()); publish(false); return;
  }
  Wire.setTimeOut(1);  // A stuck/NAK bus stops the run; no retry.
  esp_timer_create_args_t args = {};
  args.callback = wakeProducer; args.name = "sample-deadline";
  if (esp_timer_create(&args, &wakeTimer) != ESP_OK ||
      xTaskCreatePinnedToCore(runProducer, "sample-producer", 6144, nullptr, 4, &producer, 1) != pdPASS) {
    schedule.stop(INIT_ERROR, -1, nowUs()); publish(false);
  }
}
void loop() {
  static bool boot = false;
  static uint64_t statusAt = 0;
  if (!boot) {
    queueLine("{\"type\":\"boot\",\"schema\":\"healthcare.esp32.v1\",\"profile\":\"S3-J24-3V3\",\"sample_count\":6144,\"rates_hz\":[256,500,1000,1,1],\"firmware_wire_verified\":false}\n");
    char line[220];
    const char *hashes[3] = {samples::eeg_sha256, samples::ecg_sha256, samples::emg_sha256};
    for (unsigned c = 0; c < 3; ++c) {
      snprintf(line, sizeof(line), "{\"type\":\"source\",\"channel\":%u,\"sha256\":\"%s\"}\n", c, hashes[c]); queueLine(line);
    }
    boot = true;
  }
  while (Serial.available()) if (Serial.read() == 'x') stopRequested = true;
  if (config::CAPTURE_TELEMETRY && serialReady && Emg.available()) {
    char line[180], hex[65]; unsigned count = 0;
    while (count < 32 && Emg.available()) {
      const int byte = Emg.read();
      if (byte < 0) break;
      const char digits[] = "0123456789abcdef";
      hex[2 * count] = digits[(byte >> 4) & 15]; hex[2 * count + 1] = digits[byte & 15]; ++count;
    }
    hex[2 * count] = 0; telemetryBytes += count;
    snprintf(line, sizeof(line), "{\"type\":\"telemetry\",\"rx_us\":%llu,\"hex\":\"%s\"}\n", (unsigned long long)nowUs(), hex);
    queueLine(line);
  }
  if (nowUs() >= statusAt) { statusLines(); statusAt = nowUs() + 1000000u; }
  drainUsb(); delay(1);
}
