#include <BluetoothConnection.h>
#include "DeviceHardware.h"
#include <ArduinoJson.h>
#include <esp_bt.h>
#include <esp_bt_main.h>
#include "SamplingConfig.h"

bool bluetooth_device_connected;
volatile bool recording_active = false;
static BluetoothConnection *activeConnection = nullptr;

namespace {
std::atomic<bool> wholeFrameTransport{false};
BLEServer *activeServer = nullptr;

uint16_t negotiatedMtu() {
  if (activeServer == nullptr) return 23;
  const auto peers = activeServer->getPeerDevices(false);
  if (peers.empty()) return 23;
  uint16_t mtu = 517;
  for (const auto &peer : peers) {
    if (peer.second.mtu < mtu) mtu = peer.second.mtu;
  }
  return mtu;
}

uint16_t crc16Ccitt(const uint8_t *data, size_t length) {
  uint16_t crc = 0xFFFF;
  for (size_t i = 0; i < length; ++i) {
    crc ^= static_cast<uint16_t>(data[i]) << 8;
    for (uint8_t bit = 0; bit < 8; ++bit) {
      crc = (crc & 0x8000) ? static_cast<uint16_t>((crc << 1) ^ 0x1021) : static_cast<uint16_t>(crc << 1);
    }
  }
  return crc;
}

bool validId(JsonVariantConst id) {
  return id.is<const char *>() || id.is<int>() || id.is<unsigned long>();
}

void setError(JsonDocument &response, JsonVariantConst id, const char *code, const char *message) {
  response["id"] = id;
  response["ok"] = false;
  response["error"]["code"] = code;
  response["error"]["message"] = message;
}
}

class CharacteristicCallbacks: public BLECharacteristicCallbacks
{
  void onWrite(BLECharacteristic *characteristic)
  {
    std::string rxValue = characteristic->getValue(); 
    if (rxValue.length() > 0)
    {
      if (activeConnection != nullptr) {
        activeConnection->onReceived(rxValue);
      }
    }
  }
};

class ServerCallbacks: public BLEServerCallbacks {
  void onConnect(BLEServer* pServer)
  {
    bluetooth_device_connected = true;
    DeviceHardware::playBluetoothConnectedTone();
  };
 
  void onDisconnect(BLEServer* pServer)
  {
    bluetooth_device_connected = false;
    wholeFrameTransport.store(false);
    samplingConfigWord.store(packSamplingConfig(SamplingConfig{}));
    DeviceHardware::playBluetoothDisconnectedTone();
    pServer->startAdvertising();
  }
};

void BluetoothConnection::setup()
{
  activeConnection = this;
  txMutex = xSemaphoreCreateMutex();
  configASSERT(txMutex != nullptr);
  sequence = 0;
  BLEDevice::init(SMOLES_LEFT_FOOT ? "SMOLEsDevice-Left" : "SMOLEsDevice-Right");

  // https://github.com/nkolban/esp32-snippets/issues/945
  BLEDevice::setMTU(517);

  BLEServer *server = BLEDevice::createServer();
  activeServer = server;
  server->setCallbacks(new ServerCallbacks());

  BLEService *service = server->createService(SERVICE_UUID);
  characteristicTX = service->createCharacteristic(
                      CHARACTERISTIC_UUID_TX,
                      BLECharacteristic::PROPERTY_NOTIFY
                    );

  characteristicTX->addDescriptor(new BLE2902());

  BLECharacteristic *characteristic = service->createCharacteristic(
                                                    CHARACTERISTIC_UUID_RX,
                                                    BLECharacteristic::PROPERTY_WRITE
                                                  );

  characteristic->setCallbacks(new CharacteristicCallbacks());

  service->start();
  server->getAdvertising()->start();
}

void BluetoothConnection::notify(const char *message)
{
  if (bluetooth_device_connected)
  {
    // Serial.println(message);
    characteristicTX->setValue(message);
    characteristicTX->notify();
    // Serial.println("char* message sent");
  }
}

void BluetoothConnection::notify(const std::string &_message)
{
  if (bluetooth_device_connected)
  {
    // Serial.println(_message.c_str());
    characteristicTX->setValue(_message);
    characteristicTX->notify();
    // Serial.println("string message sent");
  }
}

bool BluetoothConnection::isConnected() const {
  return bluetooth_device_connected && characteristicTX != nullptr;
}

bool BluetoothConnection::suspendRadio() {
  if (bluetooth_device_connected) return false;
  BLEDevice::getAdvertising()->stop();
  if (esp_bluedroid_disable() != ESP_OK) {
    BLEDevice::getAdvertising()->start();
    return false;
  }
  if (esp_bt_controller_disable() != ESP_OK) {
    esp_bluedroid_enable();
    BLEDevice::getAdvertising()->start();
    return false;
  }
  return true;
}

bool BluetoothConnection::resumeRadio() {
  if (esp_bt_controller_get_status() == ESP_BT_CONTROLLER_STATUS_INITED &&
      esp_bt_controller_enable(ESP_BT_MODE_BLE) != ESP_OK) return false;
  if (esp_bluedroid_get_status() == ESP_BLUEDROID_STATUS_INITIALIZED &&
      esp_bluedroid_enable() != ESP_OK) return false;
  BLEDevice::getAdvertising()->start();
  return true;
}

void BluetoothConnection::notifyJson(const char *json) {
  xSemaphoreTake(txMutex, portMAX_DELAY);
  // JSON is a newline-delimited byte stream too: fit even the minimum ATT MTU.
  const size_t length = strlen(json);
  for (size_t offset = 0; offset < length; offset += 20) {
    const size_t count = (length - offset > 20) ? 20 : length - offset;
    notify(std::string(json + offset, count));
  }
  xSemaphoreGive(txMutex);
}

void BluetoothConnection::onReceived(const std::string &value) {
  rxBuffer += value;
  size_t newline;
  while ((newline = rxBuffer.find('\n')) != std::string::npos) {
    std::string line = rxBuffer.substr(0, newline);
    rxBuffer.erase(0, newline + 1);
    if (!line.empty() && line.back() == '\r') {
      line.pop_back();
    }
    if (!line.empty()) {
      handleCommand(line);
    }
  }
  if (rxBuffer.size() > 512) {
    rxBuffer.clear();
    notifyJson("{\"ok\":false,\"error\":{\"code\":\"line_too_long\",\"message\":\"Command exceeds 512 bytes\"}}\n");
  }
}

void BluetoothConnection::handleCommand(const std::string &line) {
  JsonDocument command;
  DeserializationError parseError = deserializeJson(command, line);
  JsonDocument response;
  JsonVariantConst id = command["id"];
  response["id"] = id;
  if (parseError || !command["cmd"].is<const char *>() || !validId(id)) {
    setError(response, id, "invalid_command", "Expected JSON with id and cmd");
    std::string output;
    serializeJson(response, output);
    output += '\n';
    notifyJson(output.c_str());
    return;
  }

  const char *cmd = command["cmd"];
  bool success = true;
  const char *errorCode = nullptr;
  const char *errorMessage = nullptr;
  if (strcmp(cmd, "start_recording") == 0) {
    sequence = 0;
    recording_active = true;
    DeviceHardware::setRecording(true);
  } else if (strcmp(cmd, "stop_recording") == 0) {
    recording_active = false;
    DeviceHardware::setRecording(false);
  } else if (strcmp(cmd, "get_status") == 0) {
    response["status"]["recording"] = recording_active;
    response["status"]["connected"] = bluetooth_device_connected;
    response["status"]["imu_available"] = DeviceHardware::mpu6050Available();
    response["status"]["rtc_available"] = DeviceHardware::ds3231Available();
    response["status"]["foot"] = SMOLES_LEFT_FOOT ? "left" : "right";
    response["status"]["transport"] = wholeFrameTransport.load() ? "frame" : "chunks";
    response["status"]["mtu"] = negotiatedMtu();
    const SamplingConfig config = currentSamplingConfig();
    response["status"]["sampling"]["rate_hz"] = config.rateHz;
    response["status"]["sampling"]["settle_us"] = config.settleUs;
    response["status"]["sampling"]["post_read_us"] = config.postReadUs;
    response["status"]["sampling"]["keep_awake"] = config.keepAwake;
  } else if (strcmp(cmd, "set_transport") == 0) {
    const char *mode = command["mode"] | "";
    if (recording_active) {
      success = false; errorCode = "recording_active";
      errorMessage = "Stop recording before changing transport";
    } else if (strcmp(mode, "chunks") != 0 && strcmp(mode, "frame") != 0) {
      success = false; errorCode = "invalid_transport";
      errorMessage = "mode must be chunks or frame";
    } else if (strcmp(mode, "frame") == 0 && negotiatedMtu() < DATA_FRAME_SIZE + 3) {
      success = false; errorCode = "mtu_too_small";
      errorMessage = "frame mode requires negotiated ATT MTU >= 77";
    } else {
      wholeFrameTransport.store(strcmp(mode, "frame") == 0);
      response["transport"] = mode;
      response["mtu"] = negotiatedMtu();
    }
  } else if (strcmp(cmd, "set_sampling") == 0) {
    SamplingConfig config = currentSamplingConfig();
    if (recording_active) {
      success = false; errorCode = "recording_active";
      errorMessage = "Stop recording before changing sampling";
    } else if (!command["rate_hz"].is<int>() ||
               command["rate_hz"].as<int>() < 0 || command["rate_hz"].as<int>() > 500 ||
               (!command["settle_us"].isNull() && (!command["settle_us"].is<int>() ||
                 command["settle_us"].as<int>() < 50 || command["settle_us"].as<int>() > 2000)) ||
               (!command["post_read_us"].isNull() && (!command["post_read_us"].is<int>() ||
                 command["post_read_us"].as<int>() < 0 || command["post_read_us"].as<int>() > 2000)) ||
               (!command["keep_awake"].isNull() && !command["keep_awake"].is<bool>())) {
      success = false; errorCode = "invalid_sampling";
      errorMessage = "rate_hz: 0..500; settle_us: 50..2000; post_read_us: 0..2000; keep_awake: boolean";
    } else {
      config.rateHz = command["rate_hz"].as<uint16_t>();
      config.settleUs = command["settle_us"] | config.settleUs;
      config.postReadUs = command["post_read_us"] | config.postReadUs;
      config.keepAwake = command["keep_awake"] | config.keepAwake;
      samplingConfigWord.store(packSamplingConfig(config));
      response["sampling"]["rate_hz"] = config.rateHz;
      response["sampling"]["settle_us"] = config.settleUs;
      response["sampling"]["post_read_us"] = config.postReadUs;
      response["sampling"]["keep_awake"] = config.keepAwake;
    }
  } else if (strcmp(cmd, "get_time") == 0) {
    DeviceHardware::Ds3231DateTime dateTime;
    if (!DeviceHardware::readDs3231(dateTime)) {
      success = false;
      errorCode = "rtc_unavailable";
      errorMessage = "DS3231 is not available";
    } else {
      response["unix_ms"] = DeviceHardware::dateTimeToUnixMs(dateTime);
    }
  } else if (strcmp(cmd, "set_time") == 0 || strcmp(cmd, "sync_time") == 0) {
    uint64_t unixMs = command["unix_ms"] | command["phone_unix_ms"] | 0ULL;
    if (unixMs < 946684800000ULL || unixMs > 4102444800000ULL || !DeviceHardware::writeDs3231UnixMs(unixMs)) {
      success = false;
      errorCode = "invalid_time";
      errorMessage = "unix_ms must be a valid UTC time from 2000 through 2100";
    }
  } else if (strcmp(cmd, "set_led") == 0) {
    const char *color = command["color"] | "";
    const char *mode = command["mode"] | "";
    DeviceHardware::LedOverrideColor ledColor = DeviceHardware::LedOverrideColor::None;
    if (strcmp(color, "green") == 0) ledColor = DeviceHardware::LedOverrideColor::Green;
    else if (strcmp(color, "blue") == 0) ledColor = DeviceHardware::LedOverrideColor::Blue;
    else if (strcmp(color, "red") == 0) ledColor = DeviceHardware::LedOverrideColor::Red;
    else if (strcmp(color, "all") == 0) ledColor = DeviceHardware::LedOverrideColor::All;
    else { success = false; errorCode = "invalid_led_color"; errorMessage = "color must be green, blue, red, or all"; }
    DeviceHardware::LedOverrideMode ledMode = DeviceHardware::LedOverrideMode::Off;
    if (success && strcmp(mode, "on") == 0) ledMode = DeviceHardware::LedOverrideMode::On;
    else if (success && strcmp(mode, "blink") == 0) ledMode = DeviceHardware::LedOverrideMode::Blink;
    else if (success && strcmp(mode, "off") != 0) { success = false; errorCode = "invalid_led_mode"; errorMessage = "mode must be off, on, or blink"; }
    uint32_t period = command["period_ms"] | 500U;
    if (success && (period < 50 || period > 10000)) { success = false; errorCode = "invalid_period"; errorMessage = "period_ms must be 50..10000"; }
    if (success) {
      if (ledMode == DeviceHardware::LedOverrideMode::Off) DeviceHardware::clearLedOverride();
      else DeviceHardware::setLedOverride(ledColor, ledMode, period);
    }
  } else if (strcmp(cmd, "buzzer") == 0) {
    uint16_t low = command["low_hz"] | 0U;
    uint16_t high = command["high_hz"] | 0U;
    uint16_t duration = command["duration_ms"] | 0U;
    if (low > 10000 || high > 10000 || duration == 0 || duration > 5000 || (low == 0 && high == 0)) {
      success = false; errorCode = "invalid_buzzer"; errorMessage = "frequencies must be 0..10000, one nonzero, duration 1..5000";
    } else {
      DeviceHardware::playCommandTone(low, high, duration);
    }
  } else {
    success = false;
    errorCode = "unknown_command";
    errorMessage = "Unsupported cmd";
  }

  if (success) {
    response["ok"] = true;
    if (!response["status"] && strcmp(cmd, "get_status") == 0) response["status"]["recording"] = recording_active;
  } else {
    setError(response, id, errorCode, errorMessage);
  }
  std::string output;
  serializeJson(response, output);
  output += '\n';
  notifyJson(output.c_str());
}

void BluetoothConnection::notifyData(const int16_t *pressure, const DataFrame &frameWithoutCrc) {
  if (!isConnected()) return;
  xSemaphoreTake(txMutex, portMAX_DELAY);
  DataFrame frame = frameWithoutCrc;
  frame.magic = DATA_FRAME_MAGIC;
  frame.version = DATA_FRAME_VERSION;
  frame.type = DATA_FRAME_TYPE;
  frame.sequence = sequence++;
  for (uint8_t i = 0; i < NUMBER_OF_PRESSURE_SENSORS; ++i) frame.pressure[i] = pressure[i];
  frame.crc16 = crc16Ccitt(reinterpret_cast<const uint8_t *>(&frame), DATA_FRAME_SIZE - sizeof(frame.crc16));

  const uint8_t *bytes = reinterpret_cast<const uint8_t *>(&frame);
  if (wholeFrameTransport.load()) {
    // Opt-in wire format: the same 74-byte frame/CRC, without CH envelopes.
    // Never submit an oversized notification or silently change formats.
    if (negotiatedMtu() >= DATA_FRAME_SIZE + 3) {
      characteristicTX->setValue(const_cast<uint8_t *>(bytes), DATA_FRAME_SIZE);
      characteristicTX->notify();
    }
    xSemaphoreGive(txMutex);
    return;
  }
  const uint16_t chunkCount = (DATA_FRAME_SIZE + DATA_CHUNK_PAYLOAD_SIZE - 1) / DATA_CHUNK_PAYLOAD_SIZE;
  for (uint16_t chunk = 0; chunk < chunkCount; ++chunk) {
    uint8_t packet[DATA_CHUNK_HEADER_SIZE + DATA_CHUNK_PAYLOAD_SIZE] = {};
    packet[0] = DATA_CHUNK_MAGIC & 0xFF;
    packet[1] = DATA_CHUNK_MAGIC >> 8;
    packet[2] = DATA_CHUNK_VERSION;
    packet[3] = DATA_CHUNK_TYPE;
    memcpy(packet + 4, &frame.sequence, sizeof(frame.sequence));
    packet[8] = chunk & 0xFF;
    packet[9] = chunk >> 8;
    packet[10] = chunkCount & 0xFF;
    packet[11] = chunkCount >> 8;
    uint16_t offset = chunk * DATA_CHUNK_PAYLOAD_SIZE;
    uint16_t count = DATA_FRAME_SIZE - offset;
    if (count > DATA_CHUNK_PAYLOAD_SIZE) count = DATA_CHUNK_PAYLOAD_SIZE;
    memcpy(packet + DATA_CHUNK_HEADER_SIZE, bytes + offset, count);
    characteristicTX->setValue(packet, DATA_CHUNK_HEADER_SIZE + count);
    characteristicTX->notify();
  }
  xSemaphoreGive(txMutex);
}
