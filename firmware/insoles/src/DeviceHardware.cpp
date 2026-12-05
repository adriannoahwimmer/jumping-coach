#include "DeviceHardware.h"

#include <Wire.h>

namespace {
constexpr uint8_t BLUE_LED_PIN = 32;
constexpr uint8_t GREEN_LED_PIN = 17;
constexpr uint8_t RED_LED_PIN = 16;
constexpr uint8_t BUZZER_LOW_PIN = 25;
constexpr uint8_t BUZZER_HIGH_PIN = 26;
constexpr int SDA_PIN = 21;
constexpr int SCL_PIN = 22;
constexpr uint8_t MPU6050_ADDRESS = 0x69;
constexpr uint8_t DS3231_ADDRESS = 0x68;

bool mpuAvailable = false;
bool rtcAvailable = false;
bool buzzerActive = false;
unsigned long buzzerStopAt = 0;
DeviceHardware::LedOverrideColor overrideColor = DeviceHardware::LedOverrideColor::None;
DeviceHardware::LedOverrideMode overrideMode = DeviceHardware::LedOverrideMode::Off;
uint32_t overridePeriodMs = 500;
unsigned long overrideStartedAt = 0;

uint8_t fromBcd(uint8_t value) {
  return ((value >> 4) * 10) + (value & 0x0F);
}

void setLed(uint8_t pin, bool on) {
  digitalWrite(pin, on ? HIGH : LOW);
}

uint8_t toBcd(uint8_t value) {
  return static_cast<uint8_t>(((value / 10) << 4) | (value % 10));
}

bool writeRegister(uint8_t address, uint8_t reg, uint8_t value) {
  Wire.beginTransmission(address);
  Wire.write(reg);
  Wire.write(value);
  return Wire.endTransmission() == 0;
}

bool readRegisters(uint8_t address, uint8_t reg, uint8_t *buffer, size_t length) {
  Wire.beginTransmission(address);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) {
    return false;
  }
  if (Wire.requestFrom(static_cast<int>(address), static_cast<int>(length)) != length) {
    return false;
  }
  for (size_t i = 0; i < length; ++i) {
    buffer[i] = Wire.read();
  }
  return true;
}

void startTonePair(unsigned int lowFrequency, unsigned int highFrequency,
                   unsigned long duration) {
  if (lowFrequency > 0) {
    tone(BUZZER_LOW_PIN, lowFrequency);
  } else {
    noTone(BUZZER_LOW_PIN);
  }
  if (highFrequency > 0) {
    tone(BUZZER_HIGH_PIN, highFrequency);
  } else {
    noTone(BUZZER_HIGH_PIN);
  }
  buzzerActive = duration > 0;
  buzzerStopAt = millis() + duration;
}

bool isLeap(uint16_t year) {
  return (year % 4 == 0) && ((year % 100 != 0) || (year % 400 == 0));
}

uint8_t daysInMonth(uint16_t year, uint8_t month) {
  static const uint8_t days[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
  return days[month - 1] + (month == 2 && isLeap(year) ? 1 : 0);
}

void civilFromDays(int64_t days, uint16_t &year, uint8_t &month, uint8_t &day) {
  days += 719468;
  const int64_t era = (days >= 0 ? days : days - 146096) / 146097;
  const uint32_t dayOfEra = static_cast<uint32_t>(days - era * 146097);
  const uint32_t yearOfEra = (dayOfEra - dayOfEra / 1460 + dayOfEra / 36524 - dayOfEra / 146096) / 365;
  const int32_t yearValue = static_cast<int32_t>(yearOfEra) + static_cast<int32_t>(era) * 400;
  const uint32_t dayOfYear = dayOfEra - (365 * yearOfEra + yearOfEra / 4 - yearOfEra / 100);
  const uint32_t monthPart = (5 * dayOfYear + 2) / 153;
  month = static_cast<uint8_t>(monthPart + (monthPart < 10 ? 3 : -9));
  day = static_cast<uint8_t>(dayOfYear - (153 * monthPart + 2) / 5 + 1);
  year = static_cast<uint16_t>(yearValue + (month <= 2));
}
}

namespace DeviceHardware {

void begin() {
  pinMode(BLUE_LED_PIN, OUTPUT);
  pinMode(GREEN_LED_PIN, OUTPUT);
  pinMode(RED_LED_PIN, OUTPUT);
  pinMode(BUZZER_LOW_PIN, OUTPUT);
  pinMode(BUZZER_HIGH_PIN, OUTPUT);
  setLed(BLUE_LED_PIN, false);
  setLed(GREEN_LED_PIN, false);
  setLed(RED_LED_PIN, false);

  Wire.begin(SDA_PIN, SCL_PIN);
  Wire.setClock(400000);

  uint8_t whoAmI = 0;
  mpuAvailable = readRegisters(MPU6050_ADDRESS, 0x75, &whoAmI, 1) &&
                 (whoAmI == 0x68 || whoAmI == 0x69);
  if (mpuAvailable) {
    mpuAvailable = writeRegister(MPU6050_ADDRESS, 0x6B, 0x00) &&
                   writeRegister(MPU6050_ADDRESS, 0x6C, 0x00) &&
                   writeRegister(MPU6050_ADDRESS, 0x1B, 0x00) && // +/-250 degrees/s
                   writeRegister(MPU6050_ADDRESS, 0x1C, 0x00);   // +/-2 g
  }

  uint8_t seconds = 0;
  rtcAvailable = readRegisters(DS3231_ADDRESS, 0x00, &seconds, 1);

  if (!mpuAvailable) {
    Serial.println("MPU-6050 not found at 0x69; set AD0 HIGH");
  }
  if (!rtcAvailable) {
    Serial.println("DS3231 not found at 0x68");
  }
}

void updateStatus(bool bluetoothConnected, bool recording) {
  static unsigned long lastChange = 0;
  static bool phase = false;
  unsigned long now = millis();
  updateBuzzer();
  if (overrideColor != LedOverrideColor::None) {
    bool on = overrideMode == LedOverrideMode::On;
    if (overrideMode == LedOverrideMode::Blink) {
      on = ((millis() - overrideStartedAt) / overridePeriodMs) % 2 == 0;
    }
    setLed(GREEN_LED_PIN, on && (overrideColor == LedOverrideColor::Green || overrideColor == LedOverrideColor::All));
    setLed(BLUE_LED_PIN, on && (overrideColor == LedOverrideColor::Blue || overrideColor == LedOverrideColor::All));
    setLed(RED_LED_PIN, on && (overrideColor == LedOverrideColor::Red || overrideColor == LedOverrideColor::All));
    return;
  }

  unsigned long interval = bluetoothConnected ? 500 : 125;
  if (now - lastChange >= interval) {
    lastChange = now;
    phase = !phase;
  }

  if (!bluetoothConnected) {
    setLed(GREEN_LED_PIN, true);
    setLed(BLUE_LED_PIN, phase);
    setLed(RED_LED_PIN, false);
    return;
  }

  if (recording) {
    setLed(GREEN_LED_PIN, false);
    setLed(BLUE_LED_PIN, phase);
    setLed(RED_LED_PIN, !phase);
    return;
  }

  setLed(GREEN_LED_PIN, !phase);
  setLed(BLUE_LED_PIN, phase);
  setLed(RED_LED_PIN, false);
}

void setRecording(bool recording) {
  (void)recording;
}

void setLedOverride(LedOverrideColor color, LedOverrideMode mode, uint32_t periodMs) {
  overrideColor = color;
  overrideMode = mode;
  overridePeriodMs = periodMs == 0 ? 500 : periodMs;
  overrideStartedAt = millis();
}

void clearLedOverride() {
  overrideColor = LedOverrideColor::None;
  overrideMode = LedOverrideMode::Off;
}

bool hasLedOverride() { return overrideColor != LedOverrideColor::None; }
LedOverrideColor ledOverrideColor() { return overrideColor; }
LedOverrideMode ledOverrideMode() { return overrideMode; }
uint32_t ledOverridePeriodMs() { return overridePeriodMs; }

void updateBuzzer() {
  if (buzzerActive && static_cast<long>(millis() - buzzerStopAt) >= 0) {
    noTone(BUZZER_LOW_PIN);
    noTone(BUZZER_HIGH_PIN);
    buzzerActive = false;
  }
}

void playCommandTone(uint16_t lowFrequency, uint16_t highFrequency, uint16_t durationMs) {
  startTonePair(lowFrequency, highFrequency, durationMs);
}

void playBluetoothConnectedTone() {
  startTonePair(50, 1000, 250);
}

void playBluetoothDisconnectedTone() {
  startTonePair(1000, 50, 250);
}

bool mpu6050Available() {
  return mpuAvailable;
}

void silenceOutputs() {
  setLed(BLUE_LED_PIN, false);
  setLed(GREEN_LED_PIN, false);
  setLed(RED_LED_PIN, false);
  noTone(BUZZER_LOW_PIN);
  noTone(BUZZER_HIGH_PIN);
  buzzerActive = false;
}

bool setImuLowPower(bool enabled) {
  if (!mpuAvailable) return false;
  // 5 Hz accelerometer cycle mode; gyros and temperature off.
  if (enabled) {
    return writeRegister(MPU6050_ADDRESS, 0x6C, 0x47) &&
           writeRegister(MPU6050_ADDRESS, 0x6B, 0x28);
  }
  const bool powerRestored = writeRegister(MPU6050_ADDRESS, 0x6B, 0x00);
  const bool axesRestored = writeRegister(MPU6050_ADDRESS, 0x6C, 0x00);
  delay(50); // Allow the gyroscope to settle.
  if (!powerRestored || !axesRestored) {
    mpuAvailable = false;
    Serial.println("MPU-6050 restore failed; keeping pressure sampling enabled");
  }
  return powerRestored && axesRestored;
}

bool readMpu6050(Mpu6050Sample &sample) {
  uint8_t buffer[14];
  if (!mpuAvailable || !readRegisters(MPU6050_ADDRESS, 0x3B, buffer, sizeof(buffer))) {
    return false;
  }
  sample.accelerationX = (static_cast<int16_t>(buffer[0]) << 8) | buffer[1];
  sample.accelerationY = (static_cast<int16_t>(buffer[2]) << 8) | buffer[3];
  sample.accelerationZ = (static_cast<int16_t>(buffer[4]) << 8) | buffer[5];
  sample.temperature = (static_cast<int16_t>(buffer[6]) << 8) | buffer[7];
  sample.rotationX = (static_cast<int16_t>(buffer[8]) << 8) | buffer[9];
  sample.rotationY = (static_cast<int16_t>(buffer[10]) << 8) | buffer[11];
  sample.rotationZ = (static_cast<int16_t>(buffer[12]) << 8) | buffer[13];
  return true;
}

bool ds3231Available() {
  return rtcAvailable;
}

bool readDs3231(Ds3231DateTime &dateTime) {
  uint8_t buffer[7];
  if (!rtcAvailable || !readRegisters(DS3231_ADDRESS, 0x00, buffer, sizeof(buffer))) {
    return false;
  }
  dateTime.second = fromBcd(buffer[0] & 0x7F);
  dateTime.minute = fromBcd(buffer[1] & 0x7F);
  dateTime.hour = fromBcd(buffer[2] & 0x3F);
  dateTime.day = fromBcd(buffer[3] & 0x07);
  dateTime.date = fromBcd(buffer[4] & 0x3F);
  dateTime.month = fromBcd(buffer[5] & 0x1F);
  dateTime.year = 2000 + fromBcd(buffer[6]);
  return true;
}

uint64_t dateTimeToUnixMs(const Ds3231DateTime &dateTime) {
  int64_t days = 0;
  for (uint16_t year = 1970; year < dateTime.year; ++year) {
    days += isLeap(year) ? 366 : 365;
  }
  for (uint8_t month = 1; month < dateTime.month; ++month) {
    days += daysInMonth(dateTime.year, month);
  }
  days += dateTime.date - 1;
  return static_cast<uint64_t>((days * 86400LL + dateTime.hour * 3600LL + dateTime.minute * 60LL + dateTime.second) * 1000LL);
}

bool writeDs3231UnixMs(uint64_t unixMs) {
  uint64_t totalSeconds = unixMs / 1000;
  int64_t days = static_cast<int64_t>(totalSeconds / 86400);
  uint32_t seconds = static_cast<uint32_t>(totalSeconds % 86400);
  uint16_t year;
  uint8_t month;
  uint8_t date;
  civilFromDays(days, year, month, date);
  Ds3231DateTime dateTime = {
    static_cast<uint8_t>(seconds % 60),
    static_cast<uint8_t>((seconds / 60) % 60),
    static_cast<uint8_t>(seconds / 3600),
    static_cast<uint8_t>((days + 4) % 7 + 1),
    date, month, year
  };
  if (dateTime.year < 2000 || dateTime.year > 2099) {
    return false;
  }
  Wire.beginTransmission(DS3231_ADDRESS);
  Wire.write(0x00);
  Wire.write(toBcd(dateTime.second));
  Wire.write(toBcd(dateTime.minute));
  Wire.write(toBcd(dateTime.hour));
  Wire.write(toBcd(dateTime.day));
  Wire.write(toBcd(dateTime.date));
  Wire.write(toBcd(dateTime.month));
  Wire.write(toBcd(static_cast<uint8_t>(dateTime.year - 2000)));
  return Wire.endTransmission() == 0;
}

}
