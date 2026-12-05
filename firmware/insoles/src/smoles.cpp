#include <smoles.h>

#include "CD74HC4067.h"
#include "DeviceHardware.h"
#include "utils.h"
#include <esp_sleep.h>

CD74HC4067 mux(5, 18, 19, 23, 2); // Active-low MUX enable on every board.

Smoles::Smoles(bool _use_json_output, bool _use_left_foot) : use_json_output(_use_json_output),
                                                             use_left_foot(_use_left_foot)
{
  measurement_values = std::vector<int>(16, 0);
  labeling_value = 0;
}

void Smoles::setup()
{
  // Actuals Pins for the sensors in esp32.
  // Last pin used twice because we cannot read 16 values so far.
  // analog_pin_config = {36,39,34,35,32,33,25,26,27,14,12,13,4,2,15,15};
  // labeling_pin_config = 23;

  DeviceHardware::begin();
  bluetooth_connection.setup();
  lastMotionAt = millis();
}

bool Smoles::updateMotion(const DeviceHardware::Mpu6050Sample &sample, bool valid) {
  // An unavailable IMU must never leave the pressure sensors stuck off.
  const bool moving = !valid || !haveMotionSample ||
      abs(int(sample.accelerationX) - int(previousImu.accelerationX)) > MOTION_ACCEL_DELTA ||
      abs(int(sample.accelerationY) - int(previousImu.accelerationY)) > MOTION_ACCEL_DELTA ||
      abs(int(sample.accelerationZ) - int(previousImu.accelerationZ)) > MOTION_ACCEL_DELTA ||
      (!powerSaving && (abs(int(sample.rotationX)) > MOTION_GYRO_THRESHOLD ||
                        abs(int(sample.rotationY)) > MOTION_GYRO_THRESHOLD ||
                        abs(int(sample.rotationZ)) > MOTION_GYRO_THRESHOLD));
  if (moving) lastMotionAt = millis();
  if (valid) previousImu = sample;
  haveMotionSample = valid;
  return millis() - lastMotionAt < MOTION_IDLE_TIMEOUT_MS;
}

void Smoles::loop(const SamplingConfig &config) {
  DeviceHardware::Mpu6050Sample imu{};
  bool imuAvailable = DeviceHardware::readMpu6050(imu);
  const bool motionActive = updateMotion(imu, imuAvailable) || config.keepAwake;
  if (!motionActive) {
    mux.setEnabled(false);
    DeviceHardware::silenceOutputs();
    // Keep a connected phone responsive; sleep only when disconnected.
    if (!bluetooth_device_connected && !powerSaving) {
      if (DeviceHardware::setImuLowPower(true)) {
        powerSaving = bluetooth_connection.suspendRadio();
      }
      if (!powerSaving) DeviceHardware::setImuLowPower(false);
    }
    if (powerSaving) {
      esp_sleep_enable_timer_wakeup(IDLE_WAKE_INTERVAL_US);
      esp_light_sleep_start();
    }
    return; // No pressure reads or data frames while idle.
  }
  if (powerSaving) {
    // An IMU fault must not prevent radio recovery or pressure sampling.
    DeviceHardware::setImuLowPower(false);
    if (!bluetooth_connection.resumeRadio()) return;
    powerSaving = false;
    haveMotionSample = false;
    imuAvailable = DeviceHardware::readMpu6050(imu);
  }
  measure(config);
  DeviceHardware::updateStatus(bluetooth_device_connected, recording_active);
  if (!recording_active || !bluetooth_device_connected) {
    return;
  }

  DeviceHardware::Ds3231DateTime dateTime{};
  const bool rtcAvailable = DeviceHardware::readDs3231(dateTime);
  DataFrame frame{};
  frame.flags = 0;
  frame.monotonicUs = micros();
  if (imuAvailable) {
    frame.accelerationX = imu.accelerationX;
    frame.accelerationY = imu.accelerationY;
    frame.accelerationZ = imu.accelerationZ;
    frame.rotationX = imu.rotationX;
    frame.rotationY = imu.rotationY;
    frame.rotationZ = imu.rotationZ;
    frame.imuTemperature = imu.temperature;
  } else {
    frame.flags |= DATA_FLAG_IMU_UNAVAILABLE;
    frame.accelerationX = 0x7FFF;
    frame.accelerationY = 0x7FFF;
    frame.accelerationZ = 0x7FFF;
    frame.rotationX = 0x7FFF;
    frame.rotationY = 0x7FFF;
    frame.rotationZ = 0x7FFF;
    frame.imuTemperature = 0x7FFF;
  }
  if (rtcAvailable) {
    frame.rtcUnixMs = DeviceHardware::dateTimeToUnixMs(dateTime);
  } else {
    frame.flags |= DATA_FLAG_RTC_UNAVAILABLE;
    frame.rtcUnixMs = 0;
  }
  int16_t pressure[NUMBER_OF_PRESSURE_SENSORS];
  for (uint8_t i = 0; i < NUMBER_OF_PRESSURE_SENSORS; ++i) {
    pressure[i] = static_cast<int16_t>(measurement_values[i]);
  }
  bluetooth_connection.notifyData(pressure, frame);
}

void Smoles::measure(const SamplingConfig &config)
{
  // labeling_value = digitalRead(labeling_pin_config);
  for (int i = 0; i < analog_pin_config.size(); ++i)
  {
    // Direct read
    // measurement_values.at(i) = analogRead(analog_pin_config.at(i));

    // MUX read
    mux.setChannel(i);
    if (config.settleUs >= 1000) delay(config.settleUs / 1000);
    delayMicroseconds(config.settleUs % 1000);
    measurement_values.at(i) = analogRead(4);
    if (config.postReadUs >= 1000) delay(config.postReadUs / 1000);
    delayMicroseconds(config.postReadUs % 1000);

#ifdef SMOLES_SERIAL_DIAGNOSTICS
    Serial.print(measurement_values.at(i));
    Serial.print(',');
#endif
  }
  mux.setEnabled(false);
#ifdef SMOLES_SERIAL_DIAGNOSTICS
  Serial.println();
#endif
}

