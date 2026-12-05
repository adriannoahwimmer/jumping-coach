#ifndef SMOLES_BLUETOOTH_CONNECTION_H
#define SMOLES_BLUETOOTH_CONNECTION_H

#include <Arduino.h>
#include <BLEDevice.h>
#include <BLEUtils.h>
#include <BLEServer.h>
#include <BLE2902.h>
#include <Constants.h>
#include <Globals.h>
#include <freertos/semphr.h>

struct __attribute__((packed)) DataFrame {
  uint16_t magic;
  uint8_t version;
  uint8_t type;
  uint8_t flags;
  uint8_t reserved;
  uint32_t sequence;
  uint64_t monotonicUs;
  uint64_t rtcUnixMs;
  int16_t pressure[NUMBER_OF_PRESSURE_SENSORS];
  int16_t accelerationX;
  int16_t accelerationY;
  int16_t accelerationZ;
  int16_t rotationX;
  int16_t rotationY;
  int16_t rotationZ;
  int16_t imuTemperature;
  uint16_t crc16;
};

static_assert(sizeof(DataFrame) == DATA_FRAME_SIZE, "Unexpected DATA frame size");

class BluetoothConnection
{
  private:
    BLECharacteristic *characteristicTX;
    std::string rxBuffer;
    uint32_t sequence;
    SemaphoreHandle_t txMutex = nullptr;

    void handleCommand(const std::string &line);
    void notifyJson(const char *json);

  public:
    void setup();
    void notify(const char *message);
    void notify(const std::string &_message);
    void notifyData(const int16_t *pressure, const DataFrame &frameWithoutCrc);
    bool isConnected() const;
    bool suspendRadio();
    bool resumeRadio();
    void onReceived(const std::string &value);

};

#endif
