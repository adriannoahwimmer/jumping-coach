#include "SamplingConfig.h"

std::atomic<uint32_t> samplingConfigWord{packSamplingConfig(SamplingConfig{})};
