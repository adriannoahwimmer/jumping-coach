#ifndef SMOLES_CONSTANTS_H
#define SMOLES_CONSTANTS_H

#define NUMBER_OF_PRESSURE_SENSORS 16

#ifndef SMOLES_LEFT_FOOT
#define SMOLES_LEFT_FOOT 0
#endif
#if SMOLES_LEFT_FOOT != 0 && SMOLES_LEFT_FOOT != 1
#error "SMOLES_LEFT_FOOT must be 0 (right) or 1 (left)"
#endif

constexpr unsigned long MOTION_IDLE_TIMEOUT_MS = 30000;
constexpr uint64_t IDLE_WAKE_INTERVAL_US = 500000;
constexpr int MOTION_ACCEL_DELTA = 820; // ~0.05 g at +/-2 g
constexpr int MOTION_GYRO_THRESHOLD = 655; // ~5 degrees/s at +/-250 degrees/s

// See the following for generating UUIDs:
// https://www.uuidgenerator.net/
#define SERVICE_UUID   "ab0828b1-198e-4351-b779-901fa0e0371e"
#define CHARACTERISTIC_UUID_RX  "4ac8a682-9736-4e5d-932b-e9b31405049c"
#define CHARACTERISTIC_UUID_TX  "0972EF8C-7613-4075-AD52-756F33D4DA91"

#define initialTimestamp 1719824489

#define DATA_FRAME_MAGIC 0x534D
#define DATA_FRAME_VERSION 1
#define DATA_FRAME_TYPE 1
#define DATA_FRAME_SIZE 74
#define DATA_CHUNK_MAGIC 0x4348
#define DATA_CHUNK_VERSION 1
#define DATA_CHUNK_TYPE 2
#define DATA_CHUNK_HEADER_SIZE 12
#define DATA_CHUNK_PAYLOAD_SIZE 8

#define DATA_FLAG_IMU_UNAVAILABLE 0x01
#define DATA_FLAG_RTC_UNAVAILABLE 0x02

#endif
