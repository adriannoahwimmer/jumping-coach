#ifndef SMOLES_DEVICE_HARDWARE_H
#define SMOLES_DEVICE_HARDWARE_H

#include <Arduino.h>

namespace DeviceHardware {

struct Mpu6050Sample {
  int16_t accelerationX;
  int16_t accelerationY;
  int16_t accelerationZ;
  int16_t temperature;
  int16_t rotationX;
  int16_t rotationY;
  int16_t rotationZ;
};

struct Ds3231DateTime {
  uint8_t second;
  uint8_t minute;
  uint8_t hour;
  uint8_t day;
  uint8_t date;
  uint8_t month;
  uint16_t year;
};

enum class LedOverrideColor : uint8_t {
  None,
  Green,
  Blue,
  Red,
  All
};

enum class LedOverrideMode : uint8_t {
  Off,
  On,
  Blink
};

void begin();
void updateStatus(bool bluetoothConnected, bool recording);
void setRecording(bool recording);
void setLedOverride(LedOverrideColor color, LedOverrideMode mode, uint32_t periodMs);
void clearLedOverride();
bool hasLedOverride();
LedOverrideColor ledOverrideColor();
LedOverrideMode ledOverrideMode();
uint32_t ledOverridePeriodMs();
void updateBuzzer();
void playCommandTone(uint16_t lowFrequency, uint16_t highFrequency, uint16_t durationMs);
void playBluetoothConnectedTone();
void playBluetoothDisconnectedTone();

bool mpu6050Available();
bool readMpu6050(Mpu6050Sample &sample);
bool setImuLowPower(bool enabled);
void silenceOutputs();
bool ds3231Available();
bool readDs3231(Ds3231DateTime &dateTime);
bool writeDs3231UnixMs(uint64_t unixMs);
uint64_t dateTimeToUnixMs(const Ds3231DateTime &dateTime);

}

#endif
