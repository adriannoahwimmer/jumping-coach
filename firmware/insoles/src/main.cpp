#include <smoles.h>
#include <BluetoothConnection.h>

bool use_json_output = false;
bool use_left_foot = SMOLES_LEFT_FOOT != 0;
Smoles smoles_manager(use_json_output, use_left_foot);

void setup()
{
  Serial.begin(115200);
  smoles_manager.setup();
}

void loop()
{
  const SamplingConfig config = currentSamplingConfig();
  const uint32_t startedAt = micros();
  smoles_manager.loop(config);
  if (config.rateHz == 0) {
    delay(44);
  } else {
    const uint32_t periodUs = 1000000UL / config.rateHz;
    const uint32_t elapsedUs = micros() - startedAt;
    if (elapsedUs < periodUs) {
      const uint32_t remainingUs = periodUs - elapsedUs;
      delay(remainingUs / 1000);
      delayMicroseconds(remainingUs % 1000);
    } else {
      delay(1); // Yield to BLE/RTOS; never burst to catch up missed deadlines.
    }
  }
}
