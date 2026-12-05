#ifndef SMOLES_SAMPLING_CONFIG_H
#define SMOLES_SAMPLING_CONFIG_H

#include <atomic>
#include <stdint.h>

struct SamplingConfig {
  uint16_t rateHz = 0; // 0 preserves the legacy 44 ms delay after each scan/send.
  uint16_t settleUs = 1000;
  uint16_t postReadUs = 1000;
  bool keepAwake = false;
};

// One atomic word prevents BLE callbacks changing half a scan's configuration.
inline uint32_t packSamplingConfig(const SamplingConfig &config) {
  return uint32_t(config.rateHz) | (uint32_t(config.settleUs) << 9) |
         (uint32_t(config.postReadUs) << 20) | (uint32_t(config.keepAwake) << 31);
}

inline SamplingConfig unpackSamplingConfig(uint32_t value) {
  SamplingConfig config;
  config.rateHz = value & 0x1FF;
  config.settleUs = (value >> 9) & 0x7FF;
  config.postReadUs = (value >> 20) & 0x7FF;
  config.keepAwake = (value >> 31) != 0;
  return config;
}

extern std::atomic<uint32_t> samplingConfigWord;

inline SamplingConfig currentSamplingConfig() {
  return unpackSamplingConfig(samplingConfigWord.load());
}

#endif
