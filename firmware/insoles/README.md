# Firmware For SMOLES

Initial Prototype Firmware 

## Features

- Bluetooth
- Power Management
- JSON DB
- Real Time Pressure Sensing/Normalization
- MUX


## Hardware pinning

    ESP32 Pins      <->     peripherals

Sensor MUX

    pin04                   MUX in/out
    pin05                   MUX S0
    pin18                   MUX S1
    pin19                   MUX S2
    pin23                   MUX S3
    pin02                   MUX enable

    pin33                   switch [GND/3v3, via pull-up/down]
                            (for labeling or other functions)

on board1 direct wired, without resistor (take care!)

    pin32                   RGB-blue
    pin17                   RGB-green
    pin16                   RGB-red

on-board & off-board via pin header

    pin25                   buzzer1-THT-top
    pin26                   buzzer2-SMD-bottom

for IMU, RTC, (1x free slot)

    pin21                   I2C-SDA
    pin22                   I2C-SCL
    pin15                   I2C-enable/reset    // mb. not required

for microSD card

    pin12                   SPI-MISO
    pin13                   SPI-MOSI
    pin14                   SPI-CLK
    pin27                   SPI-CS/SS

    rest                    unsused


## Sensor Channel Mapping 
    |        L         |        R         |
    | Sensor | Channel | Sensor | Channel |
    |--------|---------|--------|---------|
    | S1     | Ch06    | S1     | Ch07    |
    | S2     | Ch07    | S2     | Ch06    |
    | S3     | Ch05    | S3     | Ch15    |
    | S4     | Ch08    | S4     | Ch08    |
    | S5     | Ch15    | S5     | Ch05    |
    | S6     | Ch04    | S6     | Ch14    |
    | S7     | Ch11    | S7     | Ch11    |
    | S8     | Ch14    | S8     | Ch04    |
    | S9     | Ch00    | S9     | Ch13    |
    | S10    | Ch10    | S10    | Ch10    |
    | S11    | Ch13    | S11    | Ch00    |
    | S12    | Ch01    | S12    | Ch12    |
    | S13    | Ch09    | S13    | Ch09    |
    | S14    | Ch12    | S14    | Ch01    |
    | S15    | Ch03    | S15    | Ch02    |
    | S16    | Ch02    | S16    | Ch03    |


## Uploading firmware to the ESP32

### Left and right foot builds

Flash each board with its matching PlatformIO environment (replace the port):

```text
pio run -e left --target upload --upload-port COM18
pio run -e right --target upload --upload-port COM19
```

The boards advertise as `SMOLEsDevice-Left` and `SMOLEsDevice-Right`.
`get_status` also returns `status.foot`. The `esp32dev` environment remains a
right-foot build. Both builds retain the same BLE service, data format, and
MUX channel order (0 through 15). The receiving app must connect to both
devices and associate each stream with its foot. If the two insoles have
different channel-to-sensor wiring, map that explicitly in the app; selecting
left does not reverse the pressure channels.

### Inactivity and energy saving

GPIO2 is connected to the CD74HC4067 active-low enable input on all boards.
The firmware disables the MUX between pressure scans and stops scanning after
30 seconds without IMU motion. LEDs and buzzers turn off, and recording data
frames pause until motion returns; timestamps therefore contain an idle gap.
The recording command state is retained. A missing/unreadable IMU keeps pressure
sampling enabled so an IMU fault cannot permanently suspend measurements.

With a phone connected, BLE remains available for commands while idle. When
disconnected and idle, advertising and the Bluetooth radio stop, the MPU-6050
switches to 5 Hz accelerometer-only cycle mode, and the ESP32 enters light sleep
between timer wakeups every 500 ms. Movement restores the IMU and advertising;
the phone must reconnect. The DS3231 remains powered and keeps time. This uses
the existing I2C wiring without an IMU interrupt wire. Brief movement between
wake checks can be missed. Motion thresholds and the idle timeout are defined
in `src/Constants.h` (~0.05 g acceleration change or ~5 degrees/s rotation).

MUX disable disconnects its signal path; it does not switch off sensor supply
rails. Cutting power to pressure dividers, SD modules, or other peripherals
requires a controllable supply/load switch. Board regulators, USB circuitry,
and module LEDs can also dominate idle consumption. GPIO15 is not toggled,
because the IMU and RTC must remain powered. For immediate motion-triggered
wake or deeper sleep, connect the MPU-6050 INT output to a suitable free ESP32
RTC-capable GPIO and implement latched motion-interrupt wake.

Before using recordings, test each board: connect and verify the foot via
`get_status`; start recording and check all 16 channels; leave it still for
30 seconds and verify frames/LEDs stop; move it and verify frames resume.
Then disconnect, leave it still, move it, and verify it advertises and reconnects
again. Repeat the sleep/wake cycle and measure battery current to validate the
actual energy saving on the assembled boards.

Select `left` or `right` for the matching foot (`esp32dev` defaults to right).
The configured serial monitor port is `COM18`, but each board can have a
different COM number. `monitor_port` does not select the upload port when
`--upload-port` is supplied.

### Normal upload

1. Connect the ESP32 to the computer with a USB data cable.
2. Close Serial Monitor and any other program using the ESP32 serial port.
3. In VS Code, select the matching `left` or `right` PlatformIO environment.
4. Start **PlatformIO: Upload**, or run this command from the project folder:

    ```text
    pio run -e left --target upload --upload-port COM18
    ```

Replace `COM18` with the port shown by Windows Device Manager or PlatformIO.

### Fix: `No serial data received`

```text
Failed to connect to ESP32: No serial data received.
```

The upload failed before writing flash: esptool received no usable response
from the ESP32 ROM bootloader. Check the USB/serial connection and download
mode first. Changing the left/right build or motion thresholds cannot fix a
ROM bootloader handshake. Resetting into download mode bypasses running
firmware, including any sleep behavior.

1. Connect only the board you intend to flash. Close Serial Monitor and other
   serial applications. In Windows Device Manager, expand **Ports (COM & LPT)**.
   Unplug and reconnect the board and identify the entry that disappears and
   returns. Use that COM port; `COM18` and `COM19` above are examples.
2. Retry the matching upload command. As soon as `Connecting...` appears,
   hold **BOOT** (GPIO0), press and release **EN/RESET**, and keep holding
   **BOOT until esptool identifies the chip or starts writing**. Then release
   BOOT. If there is no EN button, hold BOOT while reconnecting USB, keep it
   held, and start the upload.
3. Check the newly connected **GPIO2 / MUX enable** wire. On a classic ESP32,
   GPIO2 must be LOW or floating at reset for serial download mode. A pull-up
   or another circuit driving it HIGH can prevent entry. With power removed,
   temporarily disconnect the GPIO2-to-MUX-enable wire, restore power, and
   repeat the BOOT/EN upload. Do not short GPIO2 to GND while another circuit
   could be driving it HIGH. The MUX enable input is active-low, but its
   normal firmware-controlled HIGH level is separate from its reset strap.
4. If that fails, remove power and disconnect external peripherals, especially
   circuits attached to GPIO0, GPIO2, GPIO12, GPIO15, EN, and UART0 GPIO1/TX0
   or GPIO3/RX0. Test the bare ESP32 with a known USB data cable and a direct
   USB port. Restore power and repeat step 2. Reconnect wiring with power off.
5. To distinguish a dead serial path from a boot-mode problem, open Serial
   Monitor at 115200 baud and press EN/RESET. A normal classic ESP32 ROM boot
   message contains `rst:` and `boot:`; manual download mode normally reports
   `DOWNLOAD_BOOT` / `waiting for download`. If there is no boot text, check
   the port, cable, power, USB-to-serial driver, EN level, and UART wiring.
   GPIO15 held LOW at reset can also suppress ROM boot text; an empty monitor
   alone does not prove that the ESP32 is dead.
   Close Serial Monitor before retrying the upload.

After success, release BOOT, remove any temporary GPIO0 jumper, and press
EN/RESET. If only the bare-board test works, reconnect one peripheral at a
time with power off to identify the circuit interfering with boot.

See Espressif's [upload troubleshooting](https://docs.espressif.com/projects/esptool/en/latest/esp32/troubleshooting.html)
and [ESP32 boot-mode selection](https://docs.espressif.com/projects/esptool/en/latest/esp32/advanced-topics/boot-mode-selection.html).

### Flashes outside the PCB, but fails when installed

If the same ESP32, USB cable, and computer can flash with the ESP32 removed,
focus on the carrier PCB's power nets and reset/strap connections. Do not
change firmware to compensate for a hardware boot-strap problem.

The supplied schematic screenshot suggests these specific checks; confirm
them against the actual PCB because the screenshot is not a verified netlist:

1. **Check VIN versus 3V3 before powering the assembled board.** The wire
   above the ESP32 symbol appears to join its 3V3 pin to VIN and the charge
   module OUT net. These must not be directly tied on a normal DevKit board:
   VIN is the regulator input, while 3V3 is its regulated output/3.3 V rail.
   Disconnect USB and the battery, remove the ESP32, and measure resistance
   between the carrier's VIN and 3V3 sockets. A steady near-zero resistance
   confirms a direct connection; a momentary continuity beep can instead be
   capacitor charging. Verify the copper/netlist before modifying the board.
   If tied, correct the power routing before another assembled USB test.
   Use a properly regulated 3.3 V supply on 3V3, or the appropriate supply on
   VIN for the exact DevKit variant, with the rails separated. The charge
   module is unidentified: do not assume OUT is regulated 3.3 V or connect
   its battery output directly to 3V3. Verify USB/external-source isolation
   for the actual DevKit and charger before combining power sources.
2. **Isolate GPIO2 from MUX E for one upload test**, after verifying power
   routing. GPIO2 must be LOW or floating at reset to enter serial download.
   The CD74HC4067 E pin is an input, so the connection alone does not prove
   a problem. Check for a breakout pull-up, solder bridge, incorrect header
   pin, or an unexpected HIGH level at reset. Do not add a pull-up on this
   net while it also serves as the GPIO2 download strap.
3. **Disconnect the SD module from JP7 for a second test.** The drawing
   connects GPIO12 to that header (SD MISO in the firmware). GPIO12 HIGH
   at reset selects 1.8 V flash supply, which can prevent boot/flashing on
   modules using 3.3 V flash. A connected SD module/pull-up can cause this;
   an empty header by itself does not establish a fault.
4. If needed, check the 3V3 rail and EN during reset: the rail should remain
   near 3.3 V, and EN should rise after releasing reset. Inspect header
   alignment and solder bridges. GPIO15 LOW suppresses ROM boot messages,
   so missing boot text alone does not identify the failed connection.

Change one connection at a time with all power removed. Once supply routing
is safe, power from USB alone for the isolation tests and use BOOT/EN as
described above. Record which isolated connection makes flashing work.

References: [ESP32 boot straps](https://docs.espressif.com/projects/esptool/en/latest/esp32/advanced-topics/boot-mode-selection.html),
[DevKit power-supply options](https://docs.espressif.com/projects/esp-dev-kits/en/latest/esp32/esp32-devkitc/user_guide.html),
and [CD74HC4067 datasheet](https://www.ti.com/lit/ds/symlink/cd74hc4067.pdf).

### Fix: `Wrong boot mode detected`

An error such as:

```text
Failed to connect to ESP32: Wrong boot mode detected (0x13)!
The chip needs to be in download mode.
```

means that the ESP32 started normally instead of entering its serial download
mode. Put it into download mode manually while PlatformIO is connecting:

1. Start the PlatformIO upload command.
2. When the terminal displays `Connecting...`, press and hold the **BOOT**
    button. On most ESP32 boards, BOOT is connected to GPIO0.
3. While holding **BOOT**, press and release the **EN**, **RST**, or **RESET**
    button.
4. Keep holding **BOOT** until esptool identifies the chip or starts writing,
    then release it.
5. The upload should continue. If it does not, repeat the sequence beginning
    just before `Connecting...` appears.

Some boards require the buttons to be used in this order instead:

1. Hold **BOOT**.
2. Press and release **EN/RESET**.
3. Release **BOOT**.
4. Start the upload again.

### Boards without BOOT and RESET buttons

Use a temporary jumper to connect GPIO0 to GND, then reset the board:

1. Connect GPIO0 to GND.
2. Press and release EN/RESET, or briefly remove and restore power.
3. Start the upload.
4. Remove the GPIO0-to-GND connection after the upload finishes.

Do not connect GPIO0 permanently to GND. The ESP32 will remain in download
mode and will not run the uploaded firmware.

### Check the wiring and connected peripherals

Disconnect external sensors, the MUX, SD card, and other peripherals while
troubleshooting. ESP32 boot-strapping pins must have the correct levels during
reset:

- GPIO0 must be LOW to enter download mode.
- GPIO2 must be LOW or floating during reset for serial download mode.
- GPIO12 (MTDI) can change the flash voltage selection on some ESP32 boards.
- GPIO15 is also a boot-strapping pin on classic ESP32 boards.

This project uses GPIO12 for SD-card MISO, GPIO15 for the I2C enable/reset
signal if that optional wire is fitted, and GPIO2 is connected to MUX enable
on all boards. With power removed, disconnect wiring that interferes with
the required reset strap levels, then retest. Reconnect peripherals with
power off after resolving the wiring issue.

### If upload still fails

1. Try a different USB data cable and USB port.
2. Confirm that `COM18` is the ESP32 port, not another serial device.
3. Unplug and reconnect the board, then repeat the BOOT/EN sequence.
4. Lower the upload speed in `platformio.ini` if the connection is unstable:

    ```ini
    upload_port = COM18
    upload_speed = 115200
    ```

    Use the actual COM port assigned by Windows.
5. Check that the USB-serial driver for the board (often CP210x or CH340) is
    installed and that the board has a stable power supply.
6. If using an external USB-to-serial adapter, connect TX to RX, RX to TX,
    and GND to GND. Use a 3.3 V logic-level adapter, hold GPIO0 LOW, and reset
    the ESP32 before uploading.

After a successful upload, remove any GPIO0 jumper and press EN/RESET once so
the ESP32 boots the new firmware.

## MPU-6050 and DS3231 wiring

The MPU-6050 and DS3231 both use the same I2C bus:

| Signal | ESP32 | MPU-6050 | DS3231 |
| --- | ---: | --- | --- |
| SDA | GPIO21 | SDA | SDA |
| SCL | GPIO22 | SCL | SCL |
| 3.3 V | 3V3 | VCC | VCC |
| Ground | GND | GND | GND |

Both modules may share SDA and SCL. Their I2C addresses must be different:

- MPU-6050: `0x69` in this firmware. Connect its AD0 pin to 3.3 V.
- DS3231: `0x68`.

The firmware initializes both devices and provides `readMpu6050()` and
`readDs3231()` in `src/DeviceHardware.h`.

## Status LEDs and buzzers

The requested status mapping is:

- Green: device active.
- Blue: fast blinking while waiting for a BLE connection; slower blinking
    when connected.
- Red: data recording.
- Connected but not recording: green and blue alternate.
- Connected and recording: blue and red alternate.

The buzzers on GPIO25 and GPIO26 are driven with square-wave AC signals. A
connect event plays approximately 50 Hz and 1000 Hz together; a disconnect
event reverses the two frequencies.

Important: on a classic ESP32, GPIO34 and GPIO35 are input-only. They cannot
drive the requested red and green LEDs, even though the firmware pin map lists
them as LED pins. GPIO32 (blue) and both buzzer pins are output-capable. To
make all three LED indicators work, move the red and green LED wires to
output-capable GPIOs and update the constants in `src/DeviceHardware.cpp`.
