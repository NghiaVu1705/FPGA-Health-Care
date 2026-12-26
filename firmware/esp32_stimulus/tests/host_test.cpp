#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <algorithm>
#include <random>
#include "../stimulus_node/stimulus.h"
#include "../stimulus_node/config.h"
#include "../stimulus_node/samples.h"
using namespace stimulus;

static void codecs() {
  for (int n = -32768; n <= 32767; ++n) {
    for (Channel c : {EEG, ECG}) {
      uint8_t b[2] = {0x5a, 0xa5};
      const bool ok = spiEncode(c, n, b);
      assert(ok == (n >= -2048 && n <= 2047));
      if (ok) {
        const unsigned word = unsigned(b[0])*256 + b[1];
        assert((word >> 12) == (c == EEG ? 0 : 8));
        assert(int(word & 4095) - 2048 == n);
      } else { assert(b[0] == 0x5a && b[1] == 0xa5); }
    }
    uint8_t b[4]; assert(uartEncode(n, b));
    assert(b[0] == 0xaa && b[3] == (b[1] ^ b[2]));
    int decoded = int(b[1])*256 + b[2]; if (decoded >= 32768) decoded -= 65536;
    assert(decoded == n);
  }
  uint8_t b[4]; assert(!spiEncode(EMG, 0, b));
  assert(!uartEncode(-32769, b)); assert(!uartEncode(32768, b));
  for (unsigned reg = 0; reg <= 255; ++reg) for (unsigned value = 0; value <= 256; ++value) {
    assert(i2cEncode(reg, value, b) == (reg <= 1 && value <= (reg == 0 ? 100u : 255u)));
    if (reg <= 1 && value <= (reg == 0 ? 100u : 255u)) assert(b[0] == reg && b[1] == value);
  }
  assert(spiEncode(EEG, 0, b) && b[0] == 0x08 && b[1] == 0);
  assert(spiEncode(ECG, 2047, b) && b[0] == 0x8f && b[1] == 0xff);
  assert(uartEncode(-1, b) && b[0] == 0xaa && b[1] == 255 && b[2] == 255 && b[3] == 0);
  printf("PASS codecs: exhaustive INT16/SPI reject and UART, I2C register/value matrix\n");
}
static void simulation(bool jitter) {
  Schedule s(config::FAST_LATE_US, config::VITAL_LATE_US, config::I2C_GAP_US);
  const uint64_t epoch = (uint64_t(1) << 40) + 123; // Beyond 32-bit micros rollover.
  const uint64_t duration = 3600ull * 1000000, end = epoch + duration;
  assert(s.begin(epoch)); uint64_t now = epoch, transfers = 0;
  std::mt19937 random(20260911);
  uint64_t previous[CHANNELS] = {};
  while (now < end && s.fault == OK) {
    int c = s.pick(now);
    if (c < 0) {
      const uint64_t wake = s.nextWake(now); assert(wake > now);
      now = wake + (jitter ? random()%41 : 0); continue;
    }
    assert(now >= s.lane[c].deadline);
    if (c < SPO2 && previous[c])
      assert(now - previous[c] >= 1000000u/RATES[c] - config::FAST_LATE_US);
    previous[c] = now;
    assert(s.lane[c].deadline == epoch + PHASE_US[c] + (s.lane[c].sent*1000000)/RATES[c]);
    assert(s.lane[c].index() == s.lane[c].sent % 6144);
    uint32_t cost = c < EMG ? 36 : c == EMG ? 10 : 290;
    if (jitter) cost = c < EMG ? 36 + random()%45 : c == EMG ? 10 + random()%31 : 290 + random()%131;
    const uint32_t budget = c < EMG ? config::SPI_BUDGET_US : c == EMG ? config::UART_BUDGET_US : config::I2C_BUDGET_US;
    assert(s.complete(unsigned(c), now, now + cost, budget));
    now += cost; ++transfers;
  }
  assert(s.fault == OK);
  for (unsigned c = 0; c < CHANNELS; ++c) {
    assert(s.lane[c].sent == uint64_t(RATES[c])*3600);
    assert(s.lane[c].deadline == epoch + PHASE_US[c] + duration);
    assert(s.lane[c].max_late <= (c < SPO2 ? config::FAST_LATE_US : config::VITAL_LATE_US));
    printf("%s channel=%u sent=%llu wraps=%llu max_late=%llu max_service=%llu\n", jitter ? "jitter" : "nominal", c,
           (unsigned long long)s.lane[c].sent, (unsigned long long)(s.lane[c].sent/6144),
           (unsigned long long)s.lane[c].max_late, (unsigned long long)s.lane[c].max_service);
  }
  assert(transfers == uint64_t(1758)*3600);
}
static Schedule fresh(uint64_t epoch=10000) {
  Schedule s(200, 10000, 500); assert(s.begin(epoch)); return s;
}
static void boundaries() {
  // Isolate exact guard edge from other lanes; no forced FSM or copied scheduler.
  auto s = fresh(); for (int c=1;c<CHANNELS;++c) s.lane[c].deadline=20000;
  assert(s.pick(10200) == EEG); assert(s.complete(EEG,10200,10201,100));
  s=fresh(); for(int c=1;c<CHANNELS;++c)s.lane[c].deadline=20000;
  assert(s.pick(10201)==-1 && s.fault==LATE && s.lane[EEG].sent==0);
  const uint64_t stopped=s.fault_time; assert(s.pick(20000)==-1 && !s.begin(30000));
  assert(s.fault_time==stopped && s.lane[EEG].sent==0);
  s=fresh(); assert(s.pick(20000)==-1 && s.fault==LATE); // no catchup burst
  s=fresh(); assert(s.pick(10000)==EEG); assert(!s.check(9999) && s.fault==CLOCK_REVERSED);
  s=fresh(); assert(s.complete(EEG,10000,10100,100));
  s=fresh(); assert(!s.complete(EEG,10000,10101,100) && s.fault==SERVICE_OVERRUN && s.lane[EEG].sent==1);
  s=fresh(); s.stop(BUS_ERROR,ECG,10000); assert(!s.complete(EEG,10000,10001,100));
  assert(s.lane[EEG].sent==0 && s.fault==BUS_ERROR);
  s=fresh(); s.lane[EEG].sent=6143; assert(s.lane[EEG].index()==6143);
  assert(s.complete(EEG,10000,10001,100) && s.lane[EEG].index()==0);
  Schedule overflow(200,10000,500); assert(!overflow.begin(UINT64_MAX-999) && overflow.fault==TIME_OVERFLOW);
  s=fresh(); s.lane[EEG].sent=UINT64_MAX; assert(!s.complete(EEG,10000,10001,100) && s.fault==TIME_OVERFLOW);
  // Vital cannot block an imminent sample. At exactly the gap it is permitted.
  s=fresh(); for(int c=0;c<3;++c)s.lane[c].deadline=11500;
  assert(s.pick(11000)==SPO2);
  s.lane[EEG].deadline=11499; assert(s.pick(11000)==-1 && s.nextWake(11000)==11499);
  s=fresh(); s.stop(USER_STOP,-1,10001); assert(!s.check(10002) && s.fault==USER_STOP);
  printf("PASS guards: exact lateness/service boundaries, sticky fault, backward clock, no catchup, wrap, I2C gap, overflow\n");
}
static void roms(const char *path) {
  const int16_t *arrays[3]={samples::eeg,samples::ecg,samples::emg};
  const uint32_t crcs[3]={samples::eeg_crc,samples::ecg_crc,samples::emg_crc};
  FILE *f=fopen(path,"wb"); assert(f);
  for(unsigned c=0;c<3;++c) {
    assert(sampleCrc(arrays[c],6144)==crcs[c]);
    for(unsigned i=0;i<6144;++i) {
      uint16_t n=uint16_t(arrays[c][i]); fputc(n&255,f); fputc(n>>8,f);
    }
  }
  assert(fclose(f)==0);
  int16_t changed[2]={400,-400}; const auto crc=sampleCrc(changed,2); changed[1]^=1;
  assert(sampleCrc(changed,2)!=crc);
  printf("PASS generated ROM CRC and single-bit corruption detection\n");
}
int main(int argc,char **argv) {
  assert(argc==2); codecs(); boundaries(); roms(argv[1]); simulation(false); simulation(true);
  puts("PASS all host pure-code tests; timing costs are explicit synthetic assumptions, not hardware measurements");
}
